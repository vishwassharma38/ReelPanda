"""
Backend-local speculative prefetch manager for Instagram videos.

The manager owns one shared yt-dlp preparation task per canonical media
identity. Explicit downloads either consume a ready file, attach to a running
job, or fall back to the normal pipeline. The registry is intentionally
in-memory: the production backend runs a single uvicorn process, so this
provides deduplication within that process. It is never treated as
cross-process or cross-host coordination.

Resource protection:
  * only ``PREFETCH_MAX_CONCURRENT`` speculative jobs may be scheduled at once
  * a user-requested download pauses new speculation and cooperatively cancels
    unrelated speculative jobs through a progress-hook cancellation event
  * finished files expire after ``PREFETCH_TTL_SECONDS``
  * each file and the aggregate ready cache are size bounded
  * temp directories carry a marker so startup cleanup only removes ours
"""

from __future__ import annotations

import asyncio
import enum
import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

from instagram_download import (
    PrefetchAborted,
    PrefetchIneligible,
    PrefetchSizeExceeded,
    PreparedVideo,
    safe_error_message,
)

logger = logging.getLogger("reelpanda")

PREFETCH_DIR_PREFIX = "reelpanda-prefetch-"
PREFETCH_MARKER = ".reelpanda-prefetch"

_DEFAULT_MAX_FILE_BYTES = 512 * 1024 * 1024
_DEFAULT_MAX_CACHE_BYTES = 1024 * 1024 * 1024
_DEFAULT_TTL_SECONDS = 180
_DEFAULT_MAX_CONCURRENT = 1
_DEFAULT_CLEANUP_INTERVAL_SECONDS = 20
_DEFAULT_MAX_READY_JOBS = 3


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    logger.warning("[prefetch] Invalid %s=%r; using default %s", name, raw, default)
    return default


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        logger.warning("[prefetch] Invalid %s=%r; using default %d", name, raw, default)
        return default
    if value < minimum or value > maximum:
        clamped = min(max(value, minimum), maximum)
        logger.warning(
            "[prefetch] %s=%d is outside %d..%d; using %d",
            name, value, minimum, maximum, clamped,
        )
        return clamped
    return value


@dataclass(frozen=True)
class PrefetchSettings:
    enabled: bool = True
    ttl_seconds: int = _DEFAULT_TTL_SECONDS
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT
    max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES
    cleanup_interval_seconds: int = _DEFAULT_CLEANUP_INTERVAL_SECONDS
    max_cache_bytes: int = _DEFAULT_MAX_CACHE_BYTES
    max_ready_jobs: int = _DEFAULT_MAX_READY_JOBS

    @classmethod
    def from_env(cls) -> "PrefetchSettings":
        return cls(
            enabled=_env_bool("REELPANDA_PREFETCH_ENABLED", True),
            ttl_seconds=_env_int("PREFETCH_TTL_SECONDS", _DEFAULT_TTL_SECONDS, 30, 900),
            max_concurrent=_env_int("PREFETCH_MAX_CONCURRENT", _DEFAULT_MAX_CONCURRENT, 1, 10),
            max_file_bytes=_env_int(
                "PREFETCH_MAX_FILE_BYTES", _DEFAULT_MAX_FILE_BYTES, 1024 * 1024, 8 * 1024 * 1024 * 1024
            ),
            cleanup_interval_seconds=_env_int(
                "PREFETCH_CLEANUP_INTERVAL_SECONDS", _DEFAULT_CLEANUP_INTERVAL_SECONDS, 5, 300
            ),
            max_cache_bytes=_env_int(
                "PREFETCH_MAX_CACHE_BYTES", _DEFAULT_MAX_CACHE_BYTES, 16 * 1024 * 1024, 16 * 1024 * 1024 * 1024
            ),
            max_ready_jobs=_env_int("PREFETCH_MAX_READY_JOBS", _DEFAULT_MAX_READY_JOBS, 1, 20),
        )


class JobState(str, enum.Enum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    VERIFYING = "verifying"
    READY = "ready"
    FAILED = "failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    CONSUMED = "consumed"


_ACTIVE_STATES = {JobState.QUEUED, JobState.DOWNLOADING, JobState.VERIFYING}
_CACHED_STATES = {JobState.READY, JobState.CONSUMED}


@dataclass
class PrefetchJob:
    job_id: str
    media_id: str
    source_url: str
    media_index: int
    state: JobState = JobState.QUEUED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    temp_dir: Optional[str] = None
    video_path: Optional[str] = None
    has_audio: bool = False
    file_size: int = 0
    error: Optional[str] = None
    expires_at: Optional[float] = None
    readers: int = 0
    done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: Optional[asyncio.Task] = None

    @property
    def short_id(self) -> str:
        return self.job_id[:8]


@dataclass
class PrefetchDecision:
    status: str  # "scheduled" | "existing" | "skipped"
    reason: Optional[str] = None
    job: Optional[PrefetchJob] = None


def canonical_media_id(normalized_url: str, media_index: int) -> str:
    """
    Derive a stable identity from the sanitized Instagram permalink.

    Query strings (for example Instagram share tracking parameters) and a
    trailing slash are ignored so the same post always maps to one job.
    """
    parsed = urllib.parse.urlsplit(normalized_url)
    path = re.sub(r"/+$", "", parsed.path)
    path = re.sub(r"^/reels(?=/|$)", "/reel", path, flags=re.IGNORECASE)
    key = f"instagram.com{path}#{int(media_index)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class PrefetchManager:
    """Single-process speculative job registry and cache."""

    def __init__(
        self,
        prepare,
        *,
        settings: Optional[PrefetchSettings] = None,
        temp_root: Optional[str] = None,
        shutdown_timeout_seconds: float = 10.0,
    ) -> None:
        self.settings = settings or PrefetchSettings.from_env()
        self._prepare = prepare
        self._temp_root = temp_root
        self._shutdown_timeout_seconds = shutdown_timeout_seconds
        self._jobs: dict[str, PrefetchJob] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: Optional[asyncio.Task] = None
        self._active_jobs = 0
        self._active_user_downloads = 0
        self._started = False
        self._shutting_down = False

    # ── lifecycle ──────────────────────────────────────────────────────────
    async def startup(self) -> None:
        if self._started:
            return
        self._started = True
        self._shutting_down = False
        # A previous process may have left marked directories behind. Only
        # directories carrying our marker are touched.
        await asyncio.to_thread(self._cleanup_stale_directories)
        if self.settings.enabled:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            logger.info(
                "[prefetch] enabled ttl_s=%d max_concurrent=%d max_file_bytes=%d "
                "max_cache_bytes=%d max_ready_jobs=%d cleanup_interval_s=%d",
                self.settings.ttl_seconds,
                self.settings.max_concurrent,
                self.settings.max_file_bytes,
                self.settings.max_cache_bytes,
                self.settings.max_ready_jobs,
                self.settings.cleanup_interval_seconds,
            )
        else:
            logger.info("[prefetch] disabled by REELPANDA_PREFETCH_ENABLED")

    async def shutdown(self) -> None:
        if not self._started:
            return
        self._started = False
        self._shutting_down = True

        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutdown must never crash the app
                logger.warning("[prefetch] cleanup task stopped with an error", exc_info=True)
            self._cleanup_task = None

        jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel_event.set()

        tasks = [
            job.task for job in jobs
            if job.task is not None and not job.task.done()
        ]
        pending: set[asyncio.Task] = set()
        if tasks:
            try:
                _, pending = await asyncio.wait(
                    tasks, timeout=self._shutdown_timeout_seconds
                )
            except Exception:  # noqa: BLE001
                logger.warning("[prefetch] failed while waiting for jobs to stop", exc_info=True)

        for job in jobs:
            if job.task is None or job.task.done():
                await self._dispose_job(job, "shutdown")
            else:
                # The worker thread may still be writing. Leave the marked
                # directory for startup cleanup rather than risk corruption.
                logger.warning(
                    "[prefetch] job=%s did not stop within %.0fs; leaving its temp dir for startup cleanup",
                    job.short_id,
                    self._shutdown_timeout_seconds,
                )
        pending.clear()
        logger.info("[prefetch] shutdown complete")

    # ── public API used by endpoints ───────────────────────────────────────
    @staticmethod
    def media_id(normalized_url: str, media_index: int) -> str:
        return canonical_media_id(normalized_url, media_index)

    def get_active_job(self, media_id: str) -> Optional[PrefetchJob]:
        job = self._jobs.get(media_id)
        if job is not None and job.state in _ACTIVE_STATES:
            return job
        return None

    def try_acquire_ready(self, media_id: str) -> Optional[PrefetchJob]:
        """
        Reserve a ready file for serving. The caller must call ``release``
        from the response background task. Must run on the event loop.
        """
        job = self._jobs.get(media_id)
        if job is None or job.state not in _CACHED_STATES:
            return None
        if job.expires_at is not None and time.time() >= job.expires_at:
            self._mark_expired(job)
            return None
        if not job.video_path or not os.path.isfile(job.video_path):
            logger.warning("[prefetch] job=%s cached file is missing; evicting", job.short_id)
            self._spawn_dispose(job, "missing_file")
            return None
        job.readers += 1
        job.state = JobState.CONSUMED
        return job

    async def release(self, job: PrefetchJob) -> None:
        """Called after a response body has finished reading the file."""
        job.readers = max(0, job.readers - 1)
        if job.readers == 0 and job.state in {JobState.CONSUMED, JobState.EXPIRED}:
            reason = "served" if job.state == JobState.CONSUMED else "expired"
            await self._dispose_job(job, reason)

    async def request_prefetch(
        self,
        *,
        source_url: str,
        media_index: int,
    ) -> PrefetchDecision:
        if not self.settings.enabled:
            logger.info("[prefetch] skipped reason=disabled media_index=%d", media_index)
            return PrefetchDecision("skipped", "disabled")

        media_id = canonical_media_id(source_url, media_index)
        logger.info(
            "[prefetch] request media_index=%d media=%s",
            media_index,
            media_id[:8],
        )

        async with self._lock:
            existing = self._jobs.get(media_id)
            if existing is not None:
                if existing.state in _ACTIVE_STATES:
                    logger.info(
                        "[prefetch] job=%s duplicate request reuses running job state=%s",
                        existing.short_id,
                        existing.state.value,
                    )
                    return PrefetchDecision("existing", None, existing)
                if existing.state in _CACHED_STATES:
                    if existing.expires_at is None or time.time() < existing.expires_at:
                        logger.info(
                            "[prefetch] job=%s duplicate request reuses ready entry",
                            existing.short_id,
                        )
                        return PrefetchDecision("existing", None, existing)
                    self._mark_expired(existing)
                # Failed/cancelled/expired leftovers must not block a retry.
                await self._dispose_job(existing, "replaced")

            if self._active_user_downloads > 0:
                logger.info(
                    "[prefetch] skipped reason=user_download_active media_index=%d",
                    media_index,
                )
                return PrefetchDecision("skipped", "user_download_active")

            if self._active_jobs >= self.settings.max_concurrent:
                logger.info(
                    "[prefetch] skipped reason=capacity active=%d max=%d",
                    self._active_jobs,
                    self.settings.max_concurrent,
                )
                return PrefetchDecision("skipped", "capacity")

            if not self._has_cache_capacity():
                logger.info(
                    "[prefetch] skipped reason=cache_full cached_bytes=%d max=%d",
                    self._cached_bytes(),
                    self.settings.max_cache_bytes,
                )
                return PrefetchDecision("skipped", "cache_full")

            try:
                temp_dir = await asyncio.to_thread(self._create_temp_dir)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[prefetch] skipped reason=storage_unavailable error=%s", safe_error_message(exc))
                return PrefetchDecision("skipped", "storage_unavailable")

            job = PrefetchJob(
                job_id=os.urandom(8).hex(),
                media_id=media_id,
                source_url=source_url,
                media_index=media_index,
                temp_dir=temp_dir,
            )
            self._jobs[media_id] = job
            self._active_jobs += 1
            try:
                job.task = asyncio.create_task(self._run_job(job))
            except Exception:  # noqa: BLE001
                self._active_jobs = max(0, self._active_jobs - 1)
                self._jobs.pop(media_id, None)
                await self._dispose_job(job, "schedule_failed")
                logger.error("[prefetch] could not create background task", exc_info=True)
                return PrefetchDecision("skipped", "schedule_failed")

            logger.info(
                "[prefetch] job=%s scheduled media_index=%d temp_dir_created=true",
                job.short_id,
                media_index,
            )
            return PrefetchDecision("scheduled", None, job)

    def user_download_started(self, media_id: Optional[str] = None) -> None:
        """
        Mark a real download as active. New speculation is blocked and
        unrelated running speculative jobs are asked to stop cooperatively.

        ``media_id`` exempts a matching prefetch job that the download is
        attaching to. Pass ``None`` for download strategies that do not share a
        prefetch identity (FFmpeg merge or direct proxy); all speculative work
        is then deprioritised.
        """
        self._active_user_downloads += 1
        if not self.settings.enabled:
            return
        for job in list(self._jobs.values()):
            if media_id is not None and job.media_id == media_id:
                continue
            if job.state in _ACTIVE_STATES and job.task is not None and not job.task.done():
                if not job.cancel_event.is_set():
                    logger.info(
                        "[prefetch] job=%s cancelling speculative job to prioritise a user download",
                        job.short_id,
                    )
                    job.cancel_event.set()

    def user_download_finished(self) -> None:
        self._active_user_downloads = max(0, self._active_user_downloads - 1)

    async def cleanup_now(self) -> None:
        """Run one deterministic cleanup pass (also used by tests)."""
        now = time.time()
        for job in list(self._jobs.values()):
            try:
                if job.state in _CACHED_STATES:
                    if job.expires_at is not None and now >= job.expires_at:
                        self._mark_expired(job)
                        if job.readers == 0:
                            await self._dispose_job(job, "expired")
                    elif job.state == JobState.CONSUMED and job.readers == 0:
                        await self._dispose_job(job, "served")
                elif job.state in {JobState.FAILED, JobState.CANCELLED, JobState.EXPIRED}:
                    if job.readers == 0:
                        await self._dispose_job(job, "cleanup")
                elif job.state in _ACTIVE_STATES:
                    if job.task is not None and job.task.done():
                        # The runner normally handles this; this is a safety net.
                        if job.state in _ACTIVE_STATES:
                            job.state = JobState.FAILED
                            job.error = "background task ended unexpectedly"
                            job.done.set()
                        await self._dispose_job(job, "orphaned")
            except Exception:  # noqa: BLE001 - cleanup must never crash
                logger.warning("[prefetch] cleanup failed for job=%s", job.short_id, exc_info=True)

        await asyncio.to_thread(self._cleanup_orphan_directories, now)

    # ── job runner ─────────────────────────────────────────────────────────
    async def _run_job(self, job: PrefetchJob) -> None:
        loop = asyncio.get_running_loop()
        job.started_at = time.time()
        self._set_state(job, JobState.DOWNLOADING)
        logger.info(
            "[prefetch] job=%s stage=started media_index=%d",
            job.short_id,
            job.media_index,
        )

        def stage_callback(stage: str) -> None:
            target = {
                "downloading": JobState.DOWNLOADING,
                "verifying": JobState.VERIFYING,
            }.get(stage)
            if target is not None:
                loop.call_soon_threadsafe(self._set_state, job, target)

        try:
            result: PreparedVideo = await asyncio.to_thread(
                self._prepare,
                job.source_url,
                job.media_index,
                job.temp_dir,
                cancel_event=job.cancel_event,
                stage_callback=stage_callback,
                max_bytes=self.settings.max_file_bytes,
            )
            if job.cancel_event.is_set():
                raise PrefetchAborted("speculative download cancelled")
            self._mark_ready(job, result)
        except PrefetchSizeExceeded as exc:
            self._mark_failed(job, "size_limit_exceeded", exc)
        except PrefetchIneligible as exc:
            # The backend verified that the post is not single-media. The
            # normal download path remains available to the user.
            self._mark_failed(job, "ineligible_media", exc)
        except PrefetchAborted as exc:
            self._mark_cancelled(job, exc)
        except Exception as exc:  # noqa: BLE001 - failure is a normal cache miss
            self._mark_failed(job, "pipeline_error", exc)
        finally:
            self._active_jobs = max(0, self._active_jobs - 1)
            # A successful entry stays in the registry until consumed or
            # expired; every other outcome is disposed immediately.
            if job.state not in _CACHED_STATES:
                if not job.done.is_set():
                    job.done.set()
                await self._dispose_job(job, job.state.value)

    def _set_state(self, job: PrefetchJob, state: JobState) -> None:
        if job.state in _ACTIVE_STATES:
            job.state = state
            if state == JobState.VERIFYING:
                logger.info("[prefetch] job=%s stage=verifying", job.short_id)

    def _mark_ready(self, job: PrefetchJob, result: PreparedVideo) -> None:
        now = time.time()
        job.video_path = result.path
        job.has_audio = result.has_audio
        job.file_size = result.size_bytes
        job.completed_at = now
        job.expires_at = now + self.settings.ttl_seconds
        job.state = JobState.READY
        job.done.set()
        duration_ms = (now - job.started_at) * 1000 if job.started_at else 0.0
        logger.info(
            "[prefetch] job=%s stage=ready duration_ms=%.1f size_bytes=%d has_audio=%s ttl_s=%d",
            job.short_id,
            duration_ms,
            job.file_size,
            job.has_audio,
            self.settings.ttl_seconds,
        )

    def _mark_failed(self, job: PrefetchJob, reason: str, exc: BaseException) -> None:
        job.state = JobState.FAILED
        job.error = reason
        job.completed_at = time.time()
        job.done.set()
        duration_ms = (job.completed_at - job.started_at) * 1000 if job.started_at else 0.0
        logger.warning(
            "[prefetch] job=%s stage=failed reason=%s duration_ms=%.1f detail=%s",
            job.short_id,
            reason,
            duration_ms,
            safe_error_message(exc),
        )

    def _mark_cancelled(self, job: PrefetchJob, exc: BaseException) -> None:
        job.state = JobState.CANCELLED
        job.error = "cancelled"
        job.completed_at = time.time()
        job.done.set()
        logger.info(
            "[prefetch] job=%s stage=cancelled detail=%s",
            job.short_id,
            safe_error_message(exc),
        )

    # ── cache bookkeeping ──────────────────────────────────────────────────
    def _cached_bytes(self) -> int:
        return sum(
            job.file_size
            for job in self._jobs.values()
            if job.state in _CACHED_STATES
        )

    def _has_cache_capacity(self) -> bool:
        cached = sum(
            1 for job in self._jobs.values() if job.state in _CACHED_STATES
        )
        if cached >= self.settings.max_ready_jobs:
            return False
        # Conservative: reserve room for one maximum-size file in advance.
        return self._cached_bytes() + self.settings.max_file_bytes <= self.settings.max_cache_bytes

    def _mark_expired(self, job: PrefetchJob) -> None:
        if job.state == JobState.EXPIRED:
            return
        job.state = JobState.EXPIRED
        logger.info(
            "[prefetch] job=%s stage=expired readers=%d",
            job.short_id,
            job.readers,
        )
        if job.readers == 0:
            self._spawn_dispose(job, "expired")

    def _spawn_dispose(self, job: PrefetchJob, reason: str) -> None:
        try:
            asyncio.get_running_loop().create_task(self._dispose_job(job, reason))
        except RuntimeError:
            # No loop (for example during an odd test teardown). Best effort
            # synchronous removal is still safe because readers are zero.
            if job.temp_dir:
                shutil.rmtree(job.temp_dir, ignore_errors=True)
            job.temp_dir = None
            job.video_path = None
            self._jobs.pop(job.media_id, None)

    async def _dispose_job(self, job: PrefetchJob, reason: str) -> None:
        if job.readers > 0:
            return
        if job.task is not None and not job.task.done() and job.state in _ACTIVE_STATES:
            return
        temp_dir = job.temp_dir
        job.temp_dir = None
        job.video_path = None
        if self._jobs.get(job.media_id) is job:
            self._jobs.pop(job.media_id, None)
        if temp_dir:
            try:
                await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)
                logger.info("[prefetch] job=%s temp_files_cleaned reason=%s", job.short_id, reason)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[prefetch] job=%s temp cleanup failed reason=%s",
                    job.short_id,
                    reason,
                    exc_info=True,
                )

    # ── temporary directory management ─────────────────────────────────────
    def _create_temp_dir(self) -> str:
        temp_dir = tempfile.mkdtemp(prefix=PREFETCH_DIR_PREFIX, dir=self._temp_root)
        marker = os.path.join(temp_dir, PREFETCH_MARKER)
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write("reelpanda speculative prefetch\n")
        return temp_dir

    def _iter_marked_dirs(self):
        base = self._temp_root or tempfile.gettempdir()
        try:
            entries = list(os.scandir(base))
        except OSError:
            return
        for entry in entries:
            try:
                if not entry.name.startswith(PREFETCH_DIR_PREFIX) or not entry.is_dir():
                    continue
                if not os.path.isfile(os.path.join(entry.path, PREFETCH_MARKER)):
                    continue
                yield entry
            except OSError:
                continue

    def _cleanup_stale_directories(self) -> None:
        removed = 0
        for entry in self._iter_marked_dirs():
            try:
                shutil.rmtree(entry.path, ignore_errors=True)
                removed += 1
            except Exception:  # noqa: BLE001
                logger.warning("[prefetch] could not remove stale dir %s", entry.name)
        if removed:
            logger.info("[prefetch] startup cleanup removed %d stale director%s", removed, "y" if removed == 1 else "ies")

    def _cleanup_orphan_directories(self, now: float) -> None:
        active = {job.temp_dir for job in self._jobs.values() if job.temp_dir}
        grace = max(self.settings.ttl_seconds, self.settings.cleanup_interval_seconds * 2)
        for entry in self._iter_marked_dirs():
            if entry.path in active:
                continue
            try:
                age = now - entry.stat().st_mtime
            except OSError:
                continue
            if age < grace:
                continue
            try:
                shutil.rmtree(entry.path, ignore_errors=True)
                logger.info(
                    "[prefetch] cache entry evicted reason=orphaned age_s=%.0f",
                    age,
                )
            except Exception:  # noqa: BLE001
                logger.warning("[prefetch] could not remove orphan dir %s", entry.name)

    async def _cleanup_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.settings.cleanup_interval_seconds)
                await self.cleanup_now()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop must survive
                logger.warning("[prefetch] periodic cleanup failed", exc_info=True)
