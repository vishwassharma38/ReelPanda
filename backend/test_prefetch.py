"""Focused tests for speculative prefetching and its download integration."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402
from instagram_download import (  # noqa: E402
    PreparedVideo,
    PrefetchAborted,
    PrefetchIneligible,
    PrefetchSizeExceeded,
)
from prefetch import (  # noqa: E402
    JobState,
    PrefetchManager,
    PrefetchSettings,
    canonical_media_id,
)

INSTAGRAM_URL = "https://www.instagram.com/reel/abc123/"
OTHER_INSTAGRAM_URL = "https://www.instagram.com/reel/other456/"


def make_settings(**overrides):
    values = {
        "enabled": True,
        "ttl_seconds": 180,
        "max_concurrent": 1,
        "max_file_bytes": 1024 * 1024,
        "cleanup_interval_seconds": 5,
        "max_cache_bytes": 8 * 1024 * 1024,
        "max_ready_jobs": 3,
    }
    values.update(overrides)
    return PrefetchSettings(**values)


class FakePrepare:
    """A controllable stand-in for the real yt-dlp pipeline."""

    def __init__(self, *, content=b"prepared-video", has_audio=True, gate=None, fail=None):
        self.content = content
        self.has_audio = has_audio
        self.gate = gate
        self.fail = fail
        self.started = threading.Event()
        self.calls = []

    def __call__(self, source_url, media_index, temp_dir, *, cancel_event, stage_callback, max_bytes):
        self.calls.append({
            "source_url": source_url,
            "media_index": media_index,
            "temp_dir": temp_dir,
            "max_bytes": max_bytes,
        })
        self.started.set()

        if self.gate is not None:
            while not self.gate.is_set():
                if cancel_event.is_set():
                    raise PrefetchAborted("cancelled")
                time.sleep(0.005)

        if cancel_event.is_set():
            raise PrefetchAborted("cancelled")

        if self.fail is not None:
            with open(os.path.join(temp_dir, "partial.mp4"), "wb") as handle:
                handle.write(b"partial")
            raise self.fail

        if stage_callback is not None:
            stage_callback("verifying")
        path = os.path.join(temp_dir, "video.mp4")
        with open(path, "wb") as handle:
            handle.write(self.content)
        return PreparedVideo(path=path, has_audio=self.has_audio, size_bytes=len(self.content))


class PrefetchManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = tempfile.mkdtemp(prefix="reelpanda-prefetch-test-")
        self.prepare = FakePrepare()
        self.manager = PrefetchManager(
            self.prepare,
            settings=make_settings(),
            temp_root=self.root,
            shutdown_timeout_seconds=2,
        )
        await self.manager.startup()

    async def asyncTearDown(self):
        await self.manager.shutdown()
        shutil.rmtree(self.root, ignore_errors=True)

    async def _wait_ready(self, decision):
        await asyncio.wait_for(decision.job.done.wait(), 2)
        return decision.job

    async def test_duplicate_requests_create_one_job_and_one_download(self):
        first = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        self.assertEqual(first.status, "scheduled")

        second = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        self.assertEqual(second.status, "existing")
        self.assertIs(second.job, first.job)

        job = await self._wait_ready(first)
        self.assertEqual(job.state, JobState.READY)
        self.assertEqual(len(self.prepare.calls), 1)
        self.assertEqual(len(self.manager._jobs), 1)

    async def test_canonical_identity_ignores_share_query_and_trailing_slash(self):
        self.assertEqual(
            canonical_media_id("https://www.instagram.com/reel/abc123/?igsh=xyz", 0),
            canonical_media_id("https://www.instagram.com/reel/abc123", 0),
        )
        self.assertNotEqual(
            canonical_media_id("https://www.instagram.com/reel/abc123", 0),
            canonical_media_id("https://www.instagram.com/reel/abc123", 1),
        )

    async def test_concurrency_limit_skips_a_second_distinct_job(self):
        gate = threading.Event()
        self.prepare.gate = gate

        first = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        self.assertEqual(first.status, "scheduled")
        await asyncio.sleep(0.05)
        self.assertTrue(self.prepare.started.wait(1))

        second = await self.manager.request_prefetch(source_url=OTHER_INSTAGRAM_URL, media_index=0)
        self.assertEqual(second.status, "skipped")
        self.assertEqual(second.reason, "capacity")
        self.assertEqual(len(self.prepare.calls), 1)

        gate.set()
        job = await self._wait_ready(first)
        self.assertEqual(job.state, JobState.READY)

    async def test_user_download_cancels_unrelated_speculative_job(self):
        gate = threading.Event()
        self.prepare.gate = gate
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        temp_dir = decision.job.temp_dir
        await asyncio.sleep(0.05)
        self.assertTrue(self.prepare.started.wait(1))

        self.manager.user_download_started("different-media-id")
        await asyncio.wait_for(decision.job.done.wait(), 2)
        self.manager.user_download_finished()
        await asyncio.sleep(0.05)

        self.assertEqual(decision.job.state, JobState.CANCELLED)
        self.assertFalse(os.path.exists(temp_dir))
        self.assertNotIn(decision.job.media_id, self.manager._jobs)

    async def test_overlapping_user_downloads_do_not_double_cancel_or_leak_counts(self):
        gate = threading.Event()
        self.prepare.gate = gate
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        await asyncio.sleep(0.05)
        self.assertTrue(self.prepare.started.wait(1))

        # Two real downloads (e.g. a merge and a proxy) can overlap.
        self.manager.user_download_started(None)
        self.manager.user_download_started(None)
        self.assertEqual(self.manager._active_user_downloads, 2)
        # No duplicate cancellation: the job is already cancelling.
        self.assertTrue(decision.job.cancel_event.is_set())

        skipped = await self.manager.request_prefetch(source_url=OTHER_INSTAGRAM_URL, media_index=0)
        self.assertEqual(skipped.status, "skipped")
        self.assertEqual(skipped.reason, "user_download_active")

        await asyncio.wait_for(decision.job.done.wait(), 2)
        self.manager.user_download_finished()
        self.manager.user_download_finished()
        self.assertEqual(self.manager._active_user_downloads, 0)
        gate.set()

    async def test_ttl_expiry_removes_cached_entry(self):
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        job = await self._wait_ready(decision)
        temp_dir = job.temp_dir
        self.assertTrue(os.path.isdir(temp_dir))

        job.expires_at = time.time() - 1
        await self.manager.cleanup_now()

        self.assertEqual(job.state, JobState.EXPIRED)
        self.assertFalse(os.path.exists(temp_dir))
        self.assertNotIn(job.media_id, self.manager._jobs)

    async def test_size_limit_failure_cleans_partial_files(self):
        self.prepare.fail = PrefetchSizeExceeded("too large")
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        temp_dir = decision.job.temp_dir
        job = await self._wait_ready(decision)
        await asyncio.sleep(0.05)

        self.assertEqual(job.state, JobState.FAILED)
        self.assertEqual(job.error, "size_limit_exceeded")
        self.assertFalse(os.path.exists(temp_dir))
        self.assertNotIn(job.media_id, self.manager._jobs)

    async def test_ineligible_carousel_fails_and_cleans_temp_directory(self):
        self.prepare.fail = PrefetchIneligible("carousel is not single-media")
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=3)
        temp_dir = decision.job.temp_dir
        job = await self._wait_ready(decision)
        await asyncio.sleep(0.05)

        self.assertEqual(job.state, JobState.FAILED)
        self.assertEqual(job.error, "ineligible_media")
        self.assertFalse(os.path.exists(temp_dir))
        self.assertNotIn(job.media_id, self.manager._jobs)

    async def test_pipeline_failure_cleans_temp_directory(self):
        self.prepare.fail = RuntimeError("upstream https://signed.example/secret")
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        temp_dir = decision.job.temp_dir
        job = await self._wait_ready(decision)
        await asyncio.sleep(0.05)

        self.assertEqual(job.state, JobState.FAILED)
        self.assertEqual(job.error, "pipeline_error")
        self.assertFalse(os.path.exists(temp_dir))

    async def test_release_never_deletes_while_another_reader_is_active(self):
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        job = await self._wait_ready(decision)
        path = job.video_path

        first = self.manager.try_acquire_ready(job.media_id)
        second = self.manager.try_acquire_ready(job.media_id)
        self.assertIs(first, job)
        self.assertIs(second, job)
        self.assertEqual(job.readers, 2)

        await self.manager.release(first)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(job.state, JobState.CONSUMED)

        await self.manager.release(second)
        self.assertFalse(os.path.exists(path))
        self.assertNotIn(job.media_id, self.manager._jobs)

    async def test_shutdown_cooperatively_stops_running_job_and_cleans(self):
        gate = threading.Event()
        self.prepare.gate = gate
        decision = await self.manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        temp_dir = decision.job.temp_dir
        await asyncio.sleep(0.05)
        self.assertTrue(self.prepare.started.wait(1))

        await self.manager.shutdown()

        self.assertTrue(decision.job.cancel_event.is_set())
        self.assertFalse(os.path.exists(temp_dir))
        self.assertIn(decision.job.state, {JobState.CANCELLED, JobState.FAILED})

    async def test_disabled_manager_skips_scheduling(self):
        manager = PrefetchManager(
            FakePrepare(),
            settings=make_settings(enabled=False),
            temp_root=self.root,
        )
        decision = await manager.request_prefetch(source_url=INSTAGRAM_URL, media_index=0)
        self.assertEqual(decision.status, "skipped")
        self.assertEqual(decision.reason, "disabled")
        self.assertEqual(len(manager._jobs), 0)


class PrefetchDownloadIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = tempfile.mkdtemp(prefix="reelpanda-prefetch-integration-")
        self.prepare = FakePrepare()
        self.manager = PrefetchManager(
            self.prepare,
            settings=make_settings(),
            temp_root=self.root,
            shutdown_timeout_seconds=2,
        )
        await self.manager.startup()

        self.patchers = [
            mock.patch.object(main, "prefetch_manager", self.manager),
            mock.patch.object(main.shutil, "which", return_value="ffprobe"),
        ]
        for patcher in self.patchers:
            patcher.start()

    async def asyncTearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        await self.manager.shutdown()
        shutil.rmtree(self.root, ignore_errors=True)

    async def _ready_job(self, source_url=INSTAGRAM_URL, media_index=0):
        decision = await self.manager.request_prefetch(
            source_url=source_url, media_index=media_index
        )
        await asyncio.wait_for(decision.job.done.wait(), 2)
        return decision.job

    async def test_ready_prefetch_is_served_without_running_the_pipeline(self):
        job = await self._ready_job()
        self.assertEqual(job.state, JobState.READY)
        video_path = job.video_path

        with mock.patch.object(main, "_prepare_instagram_video") as pipeline:
            response = await main.download_instagram(INSTAGRAM_URL, "clip.mp4", 0)
            pipeline.assert_not_called()
            self.assertEqual(response.path, video_path)
            self.assertEqual(response.headers["X-ReelPanda-Audio-Available"], "true")
            self.assertIn("clip.mp4", response.headers["content-disposition"])
            await response.background()

        self.assertFalse(os.path.exists(video_path))
        self.assertNotIn(job.media_id, self.manager._jobs)

    async def test_download_attaches_to_running_prefetch_instead_of_starting_another(self):
        gate = threading.Event()
        self.prepare.gate = gate
        decision = await self.manager.request_prefetch(
            source_url=INSTAGRAM_URL, media_index=0
        )
        temp_dir = decision.job.temp_dir
        await asyncio.sleep(0.05)
        self.assertTrue(self.prepare.started.wait(1))

        with mock.patch.object(main, "_prepare_instagram_video") as pipeline:
            task = asyncio.create_task(main.download_instagram(INSTAGRAM_URL, "clip.mp4", 0))
            await asyncio.sleep(0.05)
            self.assertFalse(task.done(), "download should wait for the running prefetch")

            gate.set()
            response = await asyncio.wait_for(task, 2)
            pipeline.assert_not_called()
            served_path = response.path
            self.assertEqual(os.path.dirname(served_path), temp_dir)
            await response.background()

        self.assertEqual(len(self.prepare.calls), 1)
        self.assertFalse(os.path.exists(served_path))

    async def test_failed_prefetch_falls_back_to_normal_pipeline(self):
        self.prepare.fail = RuntimeError("prefetch failed")
        decision = await self.manager.request_prefetch(
            source_url=INSTAGRAM_URL, media_index=0
        )
        await asyncio.wait_for(decision.job.done.wait(), 2)
        self.assertEqual(decision.job.state, JobState.FAILED)

        def fake_pipeline(source_url, media_index, temp_root, **kwargs):
            path = os.path.join(temp_root, "fallback.mp4")
            with open(path, "wb") as handle:
                handle.write(b"fallback")
            return PreparedVideo(path=path, has_audio=False, size_bytes=8)

        with mock.patch.object(main, "_prepare_instagram_video", side_effect=fake_pipeline) as pipeline:
            response = await main.download_instagram(INSTAGRAM_URL, "clip.mp4", 0)
            pipeline.assert_called_once()
            self.assertTrue(os.path.isfile(response.path))
            self.assertEqual(response.headers["X-ReelPanda-Audio-Available"], "false")
            await response.background()

        self.assertFalse(os.path.exists(os.path.dirname(response.path)))

    async def test_both_ready_readers_are_served_before_cleanup(self):
        job = await self._ready_job()

        with mock.patch.object(main, "_prepare_instagram_video") as pipeline:
            first = await main.download_instagram(INSTAGRAM_URL, "one.mp4", 0)
            second = await main.download_instagram(INSTAGRAM_URL, "two.mp4", 0)
            pipeline.assert_not_called()
            self.assertEqual(first.path, second.path)

            await first.background()
            self.assertTrue(os.path.isfile(job.video_path), "second reader still owns the file")
            await second.background()

        self.assertFalse(os.path.exists(job.video_path or ""))
        self.assertNotIn(job.media_id, self.manager._jobs)


class PrefetchEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = tempfile.mkdtemp(prefix="reelpanda-prefetch-endpoint-")
        self.prepare = FakePrepare()
        self.manager = PrefetchManager(
            self.prepare,
            settings=make_settings(),
            temp_root=self.root,
            shutdown_timeout_seconds=2,
        )
        await self.manager.startup()
        self.patchers = [
            mock.patch.object(main, "prefetch_manager", self.manager),
            mock.patch.object(main.shutil, "which", return_value="ffprobe"),
        ]
        for patcher in self.patchers:
            patcher.start()

    async def asyncTearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        await self.manager.shutdown()
        shutil.rmtree(self.root, ignore_errors=True)

    async def test_valid_permalink_is_accepted_with_202(self):
        response = await main.prefetch_instagram(
            main.PrefetchRequest(source_url=INSTAGRAM_URL, media_index=0)
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(json.loads(response.body), {"status": "scheduled"})
        await asyncio.wait_for(next(iter(self.manager._jobs.values())).done.wait(), 2)

    async def test_duplicate_request_reports_existing(self):
        gate = threading.Event()
        self.prepare.gate = gate
        first = await main.prefetch_instagram(
            main.PrefetchRequest(source_url=INSTAGRAM_URL, media_index=0)
        )
        self.assertEqual(first.status_code, 202)
        second = await main.prefetch_instagram(
            main.PrefetchRequest(source_url=INSTAGRAM_URL, media_index=0)
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(json.loads(second.body)["status"], "existing")
        gate.set()
        await asyncio.wait_for(next(iter(self.manager._jobs.values())).done.wait(), 2)

    async def test_non_instagram_url_is_rejected(self):
        with self.assertRaises(main.HTTPException) as raised:
            await main.prefetch_instagram(
                main.PrefetchRequest(
                    source_url="https://x.com/example/status/1234567890",
                    media_index=0,
                )
            )
        self.assertEqual(raised.exception.status_code, 400)

    async def test_unsupported_host_is_rejected_before_scheduling(self):
        with self.assertRaises(ValueError):
            main.PrefetchRequest(
                source_url="https://example.com/reel/abc123", media_index=0
            )
        self.assertEqual(len(self.manager._jobs), 0)

    async def test_instagram_profile_url_is_rejected(self):
        with self.assertRaises(main.HTTPException) as raised:
            await main.prefetch_instagram(
                main.PrefetchRequest(source_url="https://www.instagram.com/example/", media_index=0)
            )
        self.assertEqual(raised.exception.status_code, 400)

    async def test_disabled_prefetch_returns_skipped_without_work(self):
        self.manager.settings = make_settings(enabled=False)
        response = await main.prefetch_instagram(
            main.PrefetchRequest(source_url=INSTAGRAM_URL, media_index=0)
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body), {"status": "skipped", "reason": "disabled"})
        self.assertEqual(len(self.manager._jobs), 0)


class FrontendPrefetchWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(__file__), "..", "frontend", "app.js")
        with open(path, encoding="utf-8") as source:
            cls.app_js = source.read()

    def test_prefetch_endpoint_is_same_origin_api_route(self):
        self.assertIn('`${API_BASE}/api/prefetch`', self.app_js)
        self.assertNotIn("reelpanda-api.onrender.com", self.app_js)
        self.assertNotIn("home-api.reelpanda.online", self.app_js)

    def test_prefetch_is_fire_and_forget(self):
        self.assertIn("function requestPrefetch(data)", self.app_js)
        self.assertIn(".catch(() => {", self.app_js)
        render_index = self.app_js.index("renderResults(data);")
        prefetch_index = self.app_js.index("requestPrefetch(data);")
        self.assertLess(render_index, prefetch_index)

    def test_eligibility_excludes_photos_carousels_and_other_strategies(self):
        self.assertIn("data.media.length !== 1", self.app_js)
        self.assertIn('item.type !== "video"', self.app_js)
        self.assertIn("isInstagramVideoSource(sourceUrl)", self.app_js)
        self.assertIn("selectDownloadStrategy(item, sourceUrl, index).mode", self.app_js)
        self.assertIn("DOWNLOAD_STRATEGY.INSTAGRAM", self.app_js)

    def test_strategy_helper_preserves_existing_download_urls(self):
        self.assertIn("function selectDownloadStrategy(", self.app_js)
        self.assertIn("buildInstagramDownloadUrl(", self.app_js)
        self.assertIn("buildAudioMergeUrl(", self.app_js)
        # Explicit proxy downloads mark intent; preview calls do not.
        self.assertIn("buildProxyUrl(item.url, fileName, true)", self.app_js)
        self.assertIn('params.set("download", "1")', self.app_js)
        # Preview video and photo thumbnails keep the plain preview URL.
        self.assertIn("source.src = buildProxyUrl(item.url)", self.app_js)
        self.assertIn("img.src = buildProxyUrl(item.url)", self.app_js)


class UserDownloadTurnTests(unittest.TestCase):
    def test_begin_and_end_are_idempotent(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            turn = main._UserDownloadTurn("media")
            turn.begin()
            turn.begin()
            manager.user_download_started.assert_called_once_with("media")

            turn.end()
            turn.end()
            manager.user_download_finished.assert_called_once()

    def test_handoff_defers_release_to_background_task(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            turn = main._UserDownloadTurn("media")
            turn.begin()
            turn.hand_to_background()
            # The route's finally block must not release a streaming response.
            turn.end()
            manager.user_download_finished.assert_not_called()

            turn.release()
            turn.release()
            manager.user_download_finished.assert_called_once()

    def test_priority_failures_never_raise(self):
        manager = mock.Mock()
        manager.user_download_started.side_effect = RuntimeError("boom")
        manager.user_download_finished.side_effect = RuntimeError("boom")
        with mock.patch.object(main, "prefetch_manager", manager):
            turn = main._UserDownloadTurn()
            turn.begin()
            turn.end()
            turn.release()


class UserDownloadPriorityRouteTests(unittest.IsolatedAsyncioTestCase):
    def _proxy_client(self, status=200, headers=None):
        class FakeResponse:
            def __init__(self):
                self.status_code = status
                self.headers = headers or {
                    "content-type": "video/mp4",
                    "content-length": "3",
                }
                self.closed = False

            async def aiter_raw(self, chunk_size):
                yield b"abc"

            async def aclose(self):
                self.closed = True

        class FakeClient:
            def __init__(self):
                self.response = FakeResponse()
                self.closed = False

            def build_request(self, *_args, **_kwargs):
                return object()

            async def send(self, *_args, **_kwargs):
                return self.response

            async def aclose(self):
                self.closed = True

        return FakeClient()

    async def _consume(self, response):
        stream = response.body_iterator
        self.assertEqual(await anext(stream), b"abc")
        await stream.aclose()
        await response.background()

    async def test_instagram_download_triggers_priority(self):
        manager = mock.Mock()
        manager.media_id.return_value = "media"
        manager.try_acquire_ready.return_value = None
        manager.get_active_job.return_value = None
        root = tempfile.mkdtemp(prefix="reelpanda-priority-instagram-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def fake_pipeline(source_url, media_index, temp_root, **kwargs):
            path = os.path.join(temp_root, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"video")
            return PreparedVideo(path=path, has_audio=True, size_bytes=5)

        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main, "_prepare_instagram_video", side_effect=fake_pipeline), \
             mock.patch.object(main.shutil, "which", return_value="ffprobe"), \
             mock.patch.object(main.tempfile, "mkdtemp", return_value=root):
            response = await main.download_instagram(INSTAGRAM_URL, "clip.mp4", 0)
            manager.user_download_started.assert_called_once_with("media")
            await response.background()

        manager.user_download_finished.assert_called_once()

    async def test_invalid_instagram_request_does_not_trigger_priority(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            with self.assertRaises(main.HTTPException):
                await main.download_instagram("https://example.com/reel/abc123", None, 0)
        manager.user_download_started.assert_not_called()

    async def test_merge_download_triggers_priority_and_releases(self):
        manager = mock.Mock()
        root = tempfile.mkdtemp(prefix="reelpanda-priority-merge-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def fake_run(command, **_kwargs):
            with open(command[-1], "wb") as handle:
                handle.write(b"merged")
            return mock.Mock(returncode=0)

        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp", return_value=root), \
             mock.patch.object(main, "_resolve_media_redirects", new=mock.AsyncMock(side_effect=lambda url, platform, headers: url)), \
             mock.patch.object(main.subprocess, "run", side_effect=fake_run):
            response = await main.download_merge(
                "https://video.cdninstagram.com/v.mp4",
                "https://audio.cdninstagram.com/a.m4a",
                INSTAGRAM_URL,
                "clip.mp4",
                0,
            )
            manager.user_download_started.assert_called_once_with(None)
            await response.background()

        manager.user_download_finished.assert_called_once()

    async def test_invalid_merge_request_does_not_trigger_priority(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            with self.assertRaises(main.HTTPException):
                await main.download_merge(
                    "http://127.0.0.1/video.mp4",
                    "http://127.0.0.1/audio.m4a",
                    INSTAGRAM_URL,
                    None,
                    0,
                )
        manager.user_download_started.assert_not_called()

    async def test_explicit_proxy_download_triggers_priority(self):
        manager = mock.Mock()
        client = self._proxy_client()
        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            response = await main.download_proxy(
                mock.Mock(headers={"range": "bytes=0-2"}),
                "https://video.cdninstagram.com/media.mp4",
                INSTAGRAM_URL,
                "clip.mp4",
                True,
            )
            manager.user_download_started.assert_called_once_with(None)
            await self._consume(response)
        manager.user_download_finished.assert_called_once()

    async def test_preview_proxy_and_range_requests_do_not_trigger_priority(self):
        manager = mock.Mock()
        for headers in ({}, {"range": "bytes=0-2"}):
            with self.subTest(headers=headers):
                client = self._proxy_client()
                with mock.patch.object(main, "prefetch_manager", manager), \
                     mock.patch.object(main.httpx, "AsyncClient", return_value=client):
                    response = await main.download_proxy(
                        mock.Mock(headers=headers),
                        "https://video.cdninstagram.com/media.mp4",
                        INSTAGRAM_URL,
                        None,
                        False,
                    )
                    manager.user_download_started.assert_not_called()
                    await self._consume(response)
        manager.user_download_finished.assert_not_called()

    async def test_invalid_proxy_request_does_not_trigger_priority(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            with self.assertRaises(main.HTTPException):
                await main.download_proxy(
                    mock.Mock(headers={}),
                    "http://127.0.0.1/media.mp4",
                    INSTAGRAM_URL,
                    None,
                    True,
                )
        manager.user_download_started.assert_not_called()

    async def test_preview_metadata_request_does_not_trigger_priority(self):
        manager = mock.Mock()
        info = {
            "id": "abc",
            "title": "preview",
            "formats": [{
                "url": "https://video.cdninstagram.com/media.mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "ext": "mp4",
                "protocol": "https",
            }],
        }
        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main, "run_yt_dlp", return_value=info):
            await main.fetch_info(main.FetchRequest(url=INSTAGRAM_URL))
        manager.user_download_started.assert_not_called()


class PrefetchEndpointPriorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_prefetch_request_does_not_trigger_user_priority(self):
        root = tempfile.mkdtemp(prefix="reelpanda-prefetch-priority-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        prepare = FakePrepare()
        manager = PrefetchManager(
            prepare,
            settings=make_settings(),
            temp_root=root,
            shutdown_timeout_seconds=2,
        )
        await manager.startup()
        self.addAsyncCleanup(manager.shutdown)

        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main.shutil, "which", return_value="ffprobe"), \
             mock.patch.object(manager, "user_download_started") as started:
            response = await main.prefetch_instagram(
                main.PrefetchRequest(source_url=INSTAGRAM_URL, media_index=0)
            )
            self.assertEqual(response.status_code, 202)
            started.assert_not_called()
            await asyncio.wait_for(next(iter(manager._jobs.values())).done.wait(), 2)


if __name__ == "__main__":
    unittest.main()
