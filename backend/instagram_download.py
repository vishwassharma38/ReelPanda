"""
Shared Instagram yt-dlp preparation pipeline.

Both the explicit ``/api/download-instagram`` endpoint and the speculative
prefetch manager call :func:`prepare_instagram_video`. Keeping a single
implementation guarantees that a prefetched file is produced with exactly the
same yt-dlp options, format selection, FFmpeg merge behaviour, FFprobe
verification, and logging as a normal user-requested download.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import yt_dlp

from url_security import SourceValidationError, classify_source_platform

logger = logging.getLogger("reelpanda")

_VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".m4v", ".webm"}
_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)


class InstagramDownloadError(Exception):
    """The shared pipeline could not produce a verified video."""


class PrefetchAborted(InstagramDownloadError):
    """A speculative preparation was cooperatively cancelled."""


class PrefetchSizeExceeded(PrefetchAborted):
    """A speculative download exceeded the configured size budget."""


class PrefetchIneligible(InstagramDownloadError):
    """The post is not a verified single-media item suitable for prefetch."""


@dataclass
class PreparedVideo:
    """A verified MP4/other video file on local disk."""

    path: str
    has_audio: bool
    size_bytes: int


def safe_error_message(exc: BaseException, limit: int = 400) -> str:
    """Return a short diagnostic without signed CDN URLs or credentials."""
    try:
        text = str(exc)
    except Exception:  # noqa: BLE001 - defensively handle exotic exception objects
        text = exc.__class__.__name__
    text = _URL_PATTERN.sub("[url]", text).strip()
    if not text:
        text = exc.__class__.__name__
    return text[:limit]


def _find_downloaded_videos(download_dir: str, info: dict) -> list[str]:
    candidates: list[str] = []
    for path in (info.get("filepath"), info.get("_filename")):
        if path and os.path.isfile(path) and os.path.getsize(path) > 0:
            candidates.append(path)

    for name in os.listdir(download_dir):
        path = os.path.join(download_dir, name)
        if os.path.splitext(name)[1].lower() in _VIDEO_EXTENSIONS:
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                candidates.append(path)

    # Preserve insertion order while removing duplicates; prefer yt-dlp's
    # postprocessed filepath before any intermediate stream files.
    return list(dict.fromkeys(candidates))


def _probe_media(path: str, ffprobe: str) -> tuple[bool, bool, str]:
    if not os.path.isfile(path) or os.path.getsize(path) <= 0:
        return False, False, "Downloaded media is missing or empty"
    try:
        probe_started = time.perf_counter()
        probe = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-show_entries", "stream=codec_type",
                "-of", "json",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        logger.info(
            "[download] stage=ffprobe duration_ms=%.1f",
            (time.perf_counter() - probe_started) * 1000,
        )
        if probe.returncode != 0:
            return False, False, (probe.stderr or "FFprobe could not inspect the downloaded media")[-1000:]
        try:
            result = json.loads(probe.stdout or "")
            streams = result.get("streams") if isinstance(result, dict) else None
            if not isinstance(streams, list):
                return False, False, "FFprobe returned malformed stream data"
            stream_types = {
                stream.get("codec_type") for stream in streams if isinstance(stream, dict)
            }
            if "video" in stream_types:
                return True, "audio" in stream_types, ""
            return False, False, "Downloaded media does not contain a video stream"
        except (TypeError, ValueError):
            return False, False, "FFprobe returned malformed stream data"
    except subprocess.TimeoutExpired:
        return False, False, "FFprobe timed out while checking the downloaded media"


def _describe_formats(info: dict) -> dict:
    def summarize(fmt: dict) -> dict:
        return {
            "format_id": fmt.get("format_id"),
            "ext": fmt.get("ext"),
            "protocol": fmt.get("protocol"),
            "vcodec": fmt.get("vcodec"),
            "acodec": fmt.get("acodec"),
            "height": fmt.get("height"),
            "has_fragments": bool(fmt.get("fragments")),
        }

    requested = info.get("requested_downloads") or []
    return {
        "yt_dlp_version": getattr(yt_dlp, "__version__", "unknown"),
        "formats": [summarize(fmt) for fmt in (info.get("formats") or [])[:30]],
        "selected": [
            summarize(item)
            for item in requested
            if isinstance(item, dict)
        ],
    }


def _enforce_size(value, max_bytes: Optional[int], label: str) -> None:
    """Reject a speculative download as soon as it can exceed its budget."""
    if max_bytes is None or not value:
        return
    try:
        size = int(value)
    except (TypeError, ValueError):
        return
    if size > max_bytes:
        raise PrefetchSizeExceeded(f"{label} exceeds the configured prefetch size limit")


def _progress_file_key(event: dict) -> Optional[str]:
    """
    Return a stable identity for the file a progress event is writing.

    yt-dlp reports cumulative ``downloaded_bytes`` per stream, so the same
    file must always map to the same key. The ``.part`` suffix is stripped so
    a transition from a temporary part file to its final name does not create a
    second accounting entry.
    """
    info_dict = event.get("info_dict") or {}
    for value in (
        event.get("filename"),
        info_dict.get("filepath"),
        info_dict.get("_filename"),
        info_dict.get("filename"),
    ):
        if value:
            path = os.path.normcase(os.path.abspath(str(value)))
            return path[:-5] if path.endswith(".part") else path
    format_id = info_dict.get("format_id")
    if format_id:
        return f"fmt:{format_id}"
    return None


class _AggregateSizeGuard:
    """
    Track the combined temporary footprint of one speculative job.

    Accounting is job-scoped: the guard is created per preparation call and
    only inspects that job's temporary root, so concurrent jobs cannot affect
    one another. Per-file progress maxima are combined with the real on-disk
    footprint, which keeps separate audio/video components from passing the
    limit independently.
    """

    def __init__(self, root: str, max_bytes: Optional[int]) -> None:
        self._root = root
        self._max_bytes = max_bytes
        self._progress: dict[str, int] = {}

    @property
    def enabled(self) -> bool:
        return self._max_bytes is not None

    def note(self, event: dict) -> None:
        if not self.enabled:
            return
        value = event.get("downloaded_bytes")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        key = _progress_file_key(event)
        if key is None:
            return
        size = max(0, int(value))
        if size > self._progress.get(key, 0):
            self._progress[key] = size

    def _disk_bytes(self) -> int:
        total = 0
        for dirpath, _dirnames, filenames in os.walk(self._root):
            for name in filenames:
                path = os.path.join(dirpath, name)
                try:
                    if os.path.isfile(path):
                        total += os.path.getsize(path)
                except OSError:
                    continue
        return total

    def total(self) -> int:
        if not self.enabled:
            return 0
        # Progress values can lead the bytes actually flushed to disk, while
        # the on-disk scan is authoritative for completed components and
        # post-processing artifacts. The larger value is the real peak.
        return max(self._disk_bytes(), sum(self._progress.values()))

    def check(self, label: str = "Speculative download") -> None:
        if not self.enabled:
            return
        if self.total() > self._max_bytes:
            raise PrefetchSizeExceeded(
                f"{label} exceeds the configured prefetch size limit"
            )


def prepare_instagram_video(
    source_url: str,
    media_index: int,
    temp_root: str,
    *,
    ydl_opts_base: dict,
    ffprobe_path: Optional[str] = None,
    max_bytes: Optional[int] = None,
    cancel_event: Optional[threading.Event] = None,
    stage_callback: Optional[Callable[[str], None]] = None,
) -> PreparedVideo:
    """
    Download, merge (when needed), and verify one Instagram video.

    ``source_url`` must already be sanitized and validated as a supported
    Instagram permalink. It is re-validated here as defense in depth so the
    shared pipeline cannot be invoked with an unsupported platform.
    """
    try:
        platform = classify_source_platform(source_url)
    except SourceValidationError as exc:
        raise InstagramDownloadError(str(exc)) from exc
    if platform != "instagram":
        raise InstagramDownloadError("Only Instagram video URLs are supported.")

    ffprobe = ffprobe_path or shutil.which("ffprobe")
    if not ffprobe:
        raise InstagramDownloadError("FFprobe is not installed on this server.")

    def notify(stage: str) -> None:
        if stage_callback is None:
            return
        try:
            stage_callback(stage)
        except Exception:  # noqa: BLE001 - observability must never break downloads
            logger.warning("[instagram-download] prefetch stage callback failed")

    def check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PrefetchAborted("speculative download cancelled")

    # Job-scoped accounting across both retry attempts and their subdirectories.
    size_guard = _AggregateSizeGuard(temp_root, max_bytes)

    def download_attempt(
        download_dir: str,
        source_address: Optional[str],
    ) -> tuple[Optional[str], bool | str]:
        os.makedirs(download_dir, exist_ok=True)
        opts = dict(ydl_opts_base)
        opts["extractor_args"] = {
            key: dict(value) for key, value in ydl_opts_base.get("extractor_args", {}).items()
        }
        opts.pop("http_headers", None)
        # Do not remove impersonate here: the Instagram extractor's
        # logged-out Polaris GraphQL path is gated on this capability.
        opts.pop("skip_download", None)
        opts.pop("cookiefile", None)
        stream_started: dict[str, float] = {}
        # yt-dlp sometimes wraps progress-hook exceptions in DownloadError.
        # Remember the original abort so it can be surfaced accurately.
        abort_state: dict[str, Optional[BaseException]] = {"error": None}
        # Set when yt-dlp reports a playlist/carousel container. Speculative
        # prefetch must support only a verified single media item.
        ineligible: dict[str, Optional[str]] = {"reason": None}

        def guard_size(value, label: str) -> None:
            try:
                _enforce_size(value, max_bytes, label)
            except PrefetchSizeExceeded as exc:
                abort_state["error"] = exc
                raise

        def speculative_match_filter(info: dict, *, incomplete: bool = False) -> Optional[str]:
            # yt-dlp calls this on a playlist container before resolving any
            # entry, which lets a carousel be rejected without downloading it.
            if (
                info.get("_type") in ("playlist", "multi_video")
                or "entries" in info
                or info.get("playlist_id") is not None
                or (
                    isinstance(info.get("playlist_count"), int)
                    and info["playlist_count"] > 1
                )
            ):
                ineligible["reason"] = "single_media_only"
                return "Speculative prefetch supports only single-media Instagram posts"
            return None

        def log_download_timing(event: dict) -> None:
            try:
                check_cancelled()
                info_dict = event.get("info_dict") or {}
                media_stage = (
                    "audio_download"
                    if info_dict.get("vcodec") in (None, "none")
                    else "video_download"
                )
                key = f"{media_stage}:{info_dict.get('format_id', 'unknown')}"
                if event.get("status") == "downloading":
                    stream_started.setdefault(key, time.perf_counter())
                    guard_size(event.get("downloaded_bytes"), "Speculative download")
                    guard_size(event.get("total_bytes"), "Speculative download")
                    guard_size(event.get("total_bytes_estimate"), "Speculative download")
                elif event.get("status") == "finished":
                    guard_size(event.get("downloaded_bytes"), "Speculative download")
                    if key in stream_started:
                        logger.info(
                            "[download] strategy=yt_dlp_fallback stage=%s duration_ms=%.1f",
                            media_stage,
                            (time.perf_counter() - stream_started.pop(key)) * 1000,
                        )
                # Aggregate check: the same file's cumulative progress replaces
                # its previous entry, while separate streams are summed.
                size_guard.note(event)
                size_guard.check("Speculative download")
            except PrefetchAborted as exc:
                abort_state["error"] = exc
                raise

        def log_postprocessor(event: dict) -> None:
            # Called before and after FFmpeg merging. At "finished" the input
            # streams and the merged output coexist, which is the peak disk
            # footprint this guard must protect.
            try:
                check_cancelled()
                size_guard.check("Speculative post-processing")
            except PrefetchAborted as exc:
                abort_state["error"] = exc
                raise

        opts.update({
            "quiet": True,
            "no_warnings": True,
            # Allow Instagram carousel extraction, but download only the
            # selected entry. For a single-video post this option is harmless.
            "noplaylist": False,
            "playlist_items": str(media_index + 1),
            # Prefer separately identified video + audio. Fall back to a
            # single combined format only when yt-dlp cannot form that pair.
            # Prefer a separate A/V pair, then a muxed file, then a video-only
            # stream so Instagram audio omissions do not abort video retrieval.
            "format": "bv+ba/b/bv",
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(download_dir, "%(id)s.%(ext)s"),
            "writethumbnail": False,
            "writeinfojson": False,
            "writesubtitles": False,
            "writeautomaticsub": False,
            "overwrites": True,
            "retries": 2,
            "fragment_retries": 2,
            "progress_hooks": [log_download_timing],
        })
        if max_bytes is not None:
            # Speculative work only: reject carousel containers and enforce the
            # aggregate size limit around expensive post-processing.
            opts["match_filter"] = speculative_match_filter
            opts["postprocessor_hooks"] = [log_postprocessor]
        # Honour the normal cookiefile option when an operator has explicitly
        # supplied one, while never requiring or bundling login credentials.
        cookie_path = os.path.join(os.getcwd(), "cookies.txt")
        if os.path.isfile(cookie_path):
            opts["cookiefile"] = cookie_path
        if source_address:
            opts["source_address"] = source_address

        extraction_error = ""
        info: dict = {}
        check_cancelled()
        notify("downloading")
        try:
            ytdlp_started = time.perf_counter()
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(source_url, download=True) or {}
            if ineligible["reason"]:
                raise PrefetchIneligible(
                    "Speculative prefetch supports only single-media Instagram posts"
                )
            logger.info(
                "[download] strategy=yt_dlp_fallback stage=extract_and_download duration_ms=%.1f",
                (time.perf_counter() - ytdlp_started) * 1000,
            )
            logger.info(
                "[instagram-download] Extraction diagnostics: %s",
                _describe_formats(info),
            )
        except PrefetchAborted:
            raise
        except yt_dlp.utils.DownloadError as exc:
            if abort_state["error"] is not None:
                raise abort_state["error"]
            if cancel_event is not None and cancel_event.is_set():
                raise PrefetchAborted("speculative download cancelled") from exc
            # A failed audio download or merge can leave a usable video-only
            # file behind. Inspect it before deciding the attempt failed.
            extraction_error = safe_error_message(exc)
        except subprocess.TimeoutExpired:
            extraction_error = "FFprobe timed out while checking the downloaded video"

        if abort_state["error"] is not None:
            raise abort_state["error"]
        check_cancelled()
        notify("verifying")

        candidates = _find_downloaded_videos(download_dir, info)
        if not candidates:
            return None, extraction_error or "yt-dlp finished without producing a video file"

        video_only_path = None
        last_probe_error = ""
        for video_path in candidates:
            check_cancelled()
            try:
                _enforce_size(os.path.getsize(video_path), max_bytes, "Downloaded media")
            except OSError:
                pass
            has_video, has_audio, probe_error = _probe_media(video_path, ffprobe)
            if has_video and has_audio:
                return video_path, True
            if has_video and video_only_path is None:
                video_only_path = video_path
            if probe_error:
                last_probe_error = probe_error
        if video_only_path:
            return video_only_path, False
        return None, last_probe_error or extraction_error or (
            "Downloaded media does not contain a usable video stream"
        )

    started = time.perf_counter()
    attempts = [
        ("0.0.0.0", os.path.join(temp_root, "ipv4")),
        (None, os.path.join(temp_root, "default-route")),
    ]
    last_reason = ""
    verified_path: Optional[str] = None
    has_audio = False

    for source_address, attempt_dir in attempts:
        check_cancelled()
        path, result = download_attempt(attempt_dir, source_address)
        if path:
            verified_path = path
            has_audio = bool(result)
            break
        last_reason = str(result)
        logger.warning(
            "[instagram-download] Attempt using %s did not produce verified audio/video",
            source_address or "default route",
        )

    if not verified_path:
        raise InstagramDownloadError(
            last_reason or "Instagram could not retrieve a usable video. Please try again later."
        )

    check_cancelled()
    try:
        size_bytes = os.path.getsize(verified_path)
    except OSError:
        size_bytes = 0
    _enforce_size(size_bytes, max_bytes, "Prepared video")
    # Keep the aggregate/peak check alongside the existing final-file check.
    size_guard.check("Prepared video")
    if size_bytes <= 0:
        raise InstagramDownloadError("Downloaded media is missing or empty")

    logger.info(
        "[download] strategy=yt_dlp_fallback stage=total duration_ms=%.1f has_audio=%s size_bytes=%d",
        (time.perf_counter() - started) * 1000,
        has_audio,
        size_bytes,
    )
    return PreparedVideo(path=verified_path, has_audio=has_audio, size_bytes=size_bytes)
