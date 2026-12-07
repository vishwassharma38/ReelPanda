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
                main.PrefetchRequest(source_url="https://example.com/reel/abc123", media_index=0)
            )
        self.assertEqual(raised.exception.status_code, 400)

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
        self.assertIn("buildProxyUrl(item.url, fileName)", self.app_js)


if __name__ == "__main__":
    unittest.main()
