"""Focused regression tests for yt-dlp option construction and error handling."""

import copy
import asyncio
import json
import os
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yt_dlp  # noqa: E402

import main  # noqa: E402
from instagram_download import (  # noqa: E402
    PreparedVideo,
    PrefetchIneligible,
    PrefetchSizeExceeded,
    _AggregateSizeGuard,
    prepare_instagram_video,
)


class FakeYoutubeDL:
    """Records constructor options and replays a scripted sequence of results."""

    instances: list = []
    behaviour: list = []

    def __init__(self, opts):
        self.opts = copy.deepcopy(opts)
        self.instances.append(self.opts)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url, download=False):
        action = self.behaviour.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


class RunYtDlpTests(unittest.TestCase):
    def setUp(self):
        FakeYoutubeDL.instances = []
        FakeYoutubeDL.behaviour = []
        patcher = mock.patch.object(main.yt_dlp, "YoutubeDL", FakeYoutubeDL)
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_instagram_uses_extractor_headers_and_keeps_impersonation(self):
        FakeYoutubeDL.behaviour.append({"id": "ig"})

        info = main.run_yt_dlp("https://www.instagram.com/reel/abc123/")

        self.assertEqual(info, {"id": "ig"})
        opts = FakeYoutubeDL.instances[0]
        self.assertNotIn("http_headers", opts)
        # Browser impersonation is required by yt-dlp's logged-out Polaris
        # GraphQL path. Preserve it when curl-cffi support is available.
        self.assertEqual(opts.get("impersonate"), main.YDL_OPTS_BASE.get("impersonate"))
        self.assertEqual(opts.get("source_address"), "0.0.0.0")
        self.assertNotIn("instagram", opts["extractor_args"])
        # Other platforms' extractor args must survive untouched.
        self.assertEqual(
            opts["extractor_args"].get("youtube"),
            main.YDL_OPTS_BASE["extractor_args"]["youtube"],
        )
        self.assertEqual(
            opts["extractor_args"].get("facebook"),
            main.YDL_OPTS_BASE["extractor_args"]["facebook"],
        )
        # The shared base config must not be mutated by the call.
        self.assertEqual(
            main.YDL_OPTS_BASE["extractor_args"]["instagram"],
            {"max_comments": ["0"]},
        )
        self.assertIn("http_headers", main.YDL_OPTS_BASE)

    def test_instagram_retries_without_ipv4_when_ipv4_fails(self):
        FakeYoutubeDL.behaviour.extend([
            yt_dlp.utils.DownloadError("network unreachable"),
            {"id": "ig-fallback"},
        ])

        info = main.run_yt_dlp("https://www.instagram.com/reel/abc123/")

        self.assertEqual(info, {"id": "ig-fallback"})
        self.assertEqual(FakeYoutubeDL.instances[0].get("source_address"), "0.0.0.0")
        self.assertNotIn("source_address", FakeYoutubeDL.instances[1])

    def test_instagram_extractor_error_does_not_retry_without_impersonation(self):
        error = yt_dlp.utils.ExtractorError("Polaris extraction failed")
        FakeYoutubeDL.behaviour.append(error)

        with self.assertRaises(yt_dlp.utils.ExtractorError):
            main.run_yt_dlp("https://www.instagram.com/reel/abc123/")

        self.assertEqual(len(FakeYoutubeDL.instances), 1)
        self.assertEqual(
            FakeYoutubeDL.instances[0].get("impersonate"),
            main.YDL_OPTS_BASE.get("impersonate"),
        )

    def test_youtube_keeps_custom_headers_and_configuration(self):
        url = "https://www.youtube.com/watch?v=abc"
        FakeYoutubeDL.behaviour.append({"id": "yt"})

        main.run_yt_dlp(url)

        opts = FakeYoutubeDL.instances[0]
        self.assertEqual(opts["http_headers"], main._make_headers_for_url(url))
        self.assertEqual(
            opts["extractor_args"]["youtube"],
            main.YDL_OPTS_BASE["extractor_args"]["youtube"],
        )
        self.assertEqual(
            opts.get("impersonate"), main.YDL_OPTS_BASE.get("impersonate")
        )

    def test_download_error_reaches_dedicated_handler_and_retries_clients(self):
        error = yt_dlp.utils.DownloadError("player response failed")
        FakeYoutubeDL.behaviour.extend(
            [error] + [yt_dlp.utils.DownloadError("still failing")]
            * len(main._YT_PLAYER_CLIENTS)
        )

        with self.assertRaises(yt_dlp.utils.DownloadError):
            main.run_yt_dlp("https://www.youtube.com/watch?v=abc")

        # One initial attempt plus one per YouTube client fallback.
        self.assertEqual(
            len(FakeYoutubeDL.instances), 1 + len(main._YT_PLAYER_CLIENTS)
        )
        for client, opts in zip(
            main._YT_PLAYER_CLIENTS, FakeYoutubeDL.instances[1:]
        ):
            self.assertEqual(
                opts["extractor_args"]["youtube"]["player_client"], [client]
            )

    def test_non_download_youtube_error_reaches_broader_handler(self):
        error = yt_dlp.utils.ExtractorError("unsupported extraction")
        FakeYoutubeDL.behaviour.extend([error, {"id": "fallback"}])

        info = main.run_yt_dlp("https://www.youtube.com/watch?v=abc")

        self.assertEqual(info, {"id": "fallback"})
        self.assertEqual(len(FakeYoutubeDL.instances), 2)
        self.assertNotIn("impersonate", FakeYoutubeDL.instances[1])



class InstagramMediaSelectionTests(unittest.TestCase):
    def test_plural_reels_path_is_normalized_for_ytdlp(self):
        self.assertEqual(
            main.sanitize_url("https://www.instagram.com/reels/DgYCqnHImP1/"),
            "https://www.instagram.com/reel/DgYCqnHImP1/",
        )

    def test_audio_preserving_route_accepts_instagram_video_permalink_types(self):
        supported = [
            "https://www.instagram.com/p/Df7UdHHzgnl/",
            "https://www.instagram.com/reel/DgYCqnHImP1/",
            "https://www.instagram.com/reels/DgYCqnHImP1/",
            "https://www.instagram.com/tv/AbCdEf12345/",
        ]
        for url in supported:
            with self.subTest(url=url):
                self.assertTrue(main._is_supported_instagram_video_url(main.sanitize_url(url)))

    def test_audio_preserving_route_rejects_non_video_instagram_pages(self):
        unsupported = [
            "https://www.instagram.com/stories/example/123456/",
            "https://www.instagram.com/example/",
            "https://example.com/p/Df7UdHHzgnl/",
        ]
        for url in unsupported:
            with self.subTest(url=url):
                self.assertFalse(main._is_supported_instagram_video_url(url))

    def test_extracts_separate_video_and_audio_streams(self):
        formats = [
            {
                "format_id": "video-1080",
                "url": "https://cdn.example/video-1080.mp4",
                "protocol": "https",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 1080,
                "fps": 30,
            },
            {
                "format_id": "video-720",
                "url": "https://cdn.example/video-720.mp4",
                "protocol": "https",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 720,
                "fps": 30,
            },
            {
                "format_id": "audio",
                "url": "https://cdn.example/audio.m4a",
                "protocol": "https",
                "vcodec": "none",
                "acodec": "mp4a",
                "abr": 128,
            },
        ]

        self.assertEqual(
            main.extract_best_formats(formats),
            (
                "https://cdn.example/video-1080.mp4",
                "https://cdn.example/audio.m4a",
            ),
        )

    def test_unknown_codec_is_not_treated_as_verified_audio(self):
        self.assertFalse(main._has_codec("unknown"))
        self.assertFalse(main._has_codec("UNKNOWN"))
        self.assertFalse(main._has_codec("none"))
        self.assertTrue(main._has_codec("mp4a.40.2"))

    def test_unknown_instagram_format_is_not_classified_as_muxed(self):
        formats = [
            {
                "format_id": "unknown",
                "url": "https://cdn.example/silent.mp4",
                "protocol": "https",
                "vcodec": "unknown",
                "acodec": "unknown",
                "height": 1080,
            },
        ]

        self.assertEqual(
            main.extract_best_formats(formats),
            ("https://cdn.example/silent.mp4", None),
        )

    def test_progressive_format_does_not_require_merge(self):
        formats = [
            {
                "format_id": "combined",
                "url": "https://cdn.example/combined.mp4",
                "protocol": "https",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 720,
            },
        ]

        self.assertEqual(
            main.extract_best_formats(formats),
            ("https://cdn.example/combined.mp4", None),
        )

    def test_suitable_combined_mp4_beats_separate_streams(self):
        formats = [
            {"url": "https://cdn.example/video-1080.mp4", "ext": "mp4", "protocol": "https",
             "vcodec": "avc1", "acodec": "none", "height": 1080},
            {"url": "https://cdn.example/audio.m4a", "ext": "m4a", "protocol": "https",
             "vcodec": "none", "acodec": "mp4a", "abr": 128},
            {"url": "https://cdn.example/combined-720.mp4", "ext": "mp4", "protocol": "https",
             "vcodec": "avc1", "acodec": "mp4a", "height": 720},
        ]
        self.assertEqual(main.extract_best_formats(formats), (formats[2]["url"], None))

    def test_unreasonably_lower_combined_format_keeps_separate_streams(self):
        formats = [
            {"url": "https://cdn.example/video-2160.mp4", "ext": "mp4", "protocol": "https",
             "vcodec": "avc1", "acodec": "none", "height": 2160},
            {"url": "https://cdn.example/audio.m4a", "ext": "m4a", "protocol": "https",
             "vcodec": "none", "acodec": "mp4a", "abr": 128},
            {"url": "https://cdn.example/combined-720.mp4", "ext": "mp4", "protocol": "https",
             "vcodec": "avc1", "acodec": "mp4a", "height": 720},
        ]
        self.assertEqual(main.extract_best_formats(formats), (formats[0]["url"], formats[1]["url"]))

    def test_direct_format_selector_rejects_dash_fragments_and_handles_empty_metadata(self):
        good = {"url": "https://cdn.example/direct.mp4", "protocol": "https",
                "vcodec": "avc1", "acodec": "mp4a", "height": 720}
        fragmented = {"url": "https://cdn.example/segments", "protocol": "https",
                      "fragments": [{"url": "segment.m4s"}], "vcodec": "avc1",
                      "acodec": "none", "height": 2160}
        dash = {"url": "https://cdn.example/dash", "protocol": "http_dash_segments",
                "vcodec": "avc1", "acodec": "none", "height": 4320}
        self.assertEqual(main.extract_best_formats([dash, fragmented, good]), (good["url"], None))
        self.assertEqual(main.extract_best_formats([dash, fragmented]), (None, None))
        self.assertEqual(main.extract_best_formats([{}, None]), (None, None))
        self.assertEqual(main.extract_best_formats([]), (None, None))

    def test_media_item_includes_audio_url(self):
        entry = {
            "formats": [
                {"url": "https://cdn.example/video.mp4", "vcodec": "avc1", "acodec": "none", "height": 1080},
                {"url": "https://cdn.example/audio.m4a", "vcodec": "none", "acodec": "mp4a", "abr": 128},
            ],
            "duration": 12,
        }
        item = main._build_media_item_from_entry(entry)
        self.assertEqual(item.type, "video")
        self.assertEqual(item.url, "https://cdn.example/video.mp4")
        self.assertEqual(item.audio_url, "https://cdn.example/audio.m4a")
        self.assertIs(item.has_audio, False)

    def test_media_item_has_audio_is_unknown_when_codec_is_unknown(self):
        item = main._build_media_item_from_entry({"formats": [
            {"url": "https://cdn.example/video.mp4", "vcodec": "avc1", "acodec": "unknown", "height": 720},
        ]})
        self.assertIsNone(item.has_audio)

    def test_fetch_info_preserves_original_carousel_positions_when_entries_are_skipped(self):
        valid = lambda name: {"url": f"https://cdn.example/{name}.mp4", "vcodec": "avc1"}
        cases = [
            ([valid("first"), valid("second")], [0, 1]),
            ([{"id": "unparseable"}, valid("second"), valid("third")], [1, 2]),
            ([valid("first"), {"id": "unparseable"}, valid("third")], [0, 2]),
            ([valid("first"), {}, valid("third"), None, valid("fifth")], [0, 2, 4]),
        ]
        for entries, expected_indices in cases:
            with self.subTest(expected_indices=expected_indices):
                with mock.patch.object(main, "run_yt_dlp", return_value={"entries": entries, "title": "Carousel"}):
                    response = asyncio.run(main.fetch_info(main.FetchRequest(url="https://www.instagram.com/p/abc123/")))
                self.assertEqual([item.original_index for item in response.media], expected_indices)


class InstagramDownloadPipelineTests(unittest.TestCase):
    valid_probe = json.dumps({"streams": [{"codec_type": "video"}, {"codec_type": "audio"}]})

    def run_download(self, outputs, probes=None, media_index=0):
        root = tempfile.mkdtemp(prefix="reelpanda-test-")
        actions = list(outputs)
        opts_seen = []

        class DownloadYDL:
            def __init__(self, opts):
                self.opts = copy.deepcopy(opts)
                opts_seen.append(self.opts)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def extract_info(self, url, download=False):
                action = actions.pop(0)
                target = os.path.join(os.path.dirname(self.opts["outtmpl"]), "result.mp4")
                if action == "missing":
                    return {"filepath": target}
                with open(target, "wb") as output:
                    output.write(b"media" if action != "empty" else b"")
                if action == "merge_failure":
                    raise yt_dlp.utils.DownloadError("audio merge failed")
                # Return metadata for the selected entry, like yt-dlp does.
                return {"filepath": target, "requested_downloads": [{"format_id": "v+bestaudio"}]}

        probe_actions = list(probes or [self.valid_probe] * len(outputs))
        def fake_probe(*args, **kwargs):
            action = probe_actions.pop(0)
            if isinstance(action, Exception):
                raise action
            return mock.Mock(returncode=0, stdout=action, stderr="")

        patches = [
            mock.patch.object(main.tempfile, "mkdtemp", return_value=root),
            mock.patch.object(main.shutil, "which", return_value="ffprobe"),
            mock.patch.object(main.yt_dlp, "YoutubeDL", DownloadYDL),
            mock.patch.object(main.subprocess, "run", side_effect=fake_probe),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        return root, opts_seen, asyncio.run(main.download_instagram(
            "https://www.instagram.com/reel/abc123/", "sample.mp4", media_index
        ))

    def test_valid_output_is_returned_and_response_completion_cleans_temp_tree(self):
        root, opts, response = self.run_download(["valid"])
        self.assertTrue(os.path.isfile(response.path))
        self.assertEqual(opts[0]["format"], "bv+ba/b/bv")
        self.assertEqual(opts[0]["merge_output_format"], "mp4")
        self.assertEqual(opts[0]["playlist_items"], "1")
        self.assertEqual(opts[0].get("impersonate"), main.YDL_OPTS_BASE.get("impersonate"))
        self.assertEqual(opts[0].get("source_address"), "0.0.0.0")
        self.assertEqual(response.headers["X-ReelPanda-Audio-Available"], "true")
        self.assertTrue(os.path.exists(root))
        asyncio.run(response.background())
        self.assertFalse(os.path.exists(root))

    def test_files_without_a_verified_video_stream_are_rejected(self):
        invalid_probes = [
            json.dumps({"streams": [{"codec_type": "audio"}]}),
            "not json",
            subprocess.TimeoutExpired("ffprobe", 30),
            mock.Mock(returncode=1, stdout="", stderr="probe failed"),
        ]
        for probe in invalid_probes:
            with self.subTest(probe=probe):
                root = tempfile.mkdtemp(prefix="reelpanda-test-")
                with mock.patch.object(main.tempfile, "mkdtemp", return_value=root), \
                     mock.patch.object(main.shutil, "which", return_value="ffprobe"), \
                     mock.patch.object(main.yt_dlp, "YoutubeDL", self._ydl_for("valid")), \
                     mock.patch.object(main.subprocess, "run", side_effect=[
                         probe if isinstance(probe, Exception) else probe
                         if hasattr(probe, "returncode") else mock.Mock(returncode=0, stdout=probe, stderr=""),
                         probe if isinstance(probe, Exception) else probe
                         if hasattr(probe, "returncode") else mock.Mock(returncode=0, stdout=probe, stderr=""),
                     ]):
                    with self.assertRaises(main.HTTPException) as raised:
                        asyncio.run(main.download_instagram("https://www.instagram.com/p/abc123/", None, 0))
                self.assertEqual(raised.exception.status_code, 422)
                self.assertFalse(os.path.exists(root))

    def test_frontend_download_url_uses_preserved_original_index(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "frontend", "app.js"), encoding="utf-8") as source:
            app_js = source.read()
        self.assertRegex(
    app_js,
    r"buildInstagramDownloadUrl\(\s*sourceUrl,\s*fileName,\s*item\.original_index\s*\?\?\s*index,\s*\)",
)
        self.assertIn("`ReelPanda_Video_${index + 1}`", app_js)
        self.assertIn("if (!isVideo) dlBtn.download = fileName", app_js)
        self.assertIn("media_index: String(mediaIndex)", app_js)

    def test_proxy_video_filename_preserves_response_extension(self):
        self.assertEqual(
            main.ensure_media_extension("ReelPanda_Video_2", "https://cdn.example/video?id=1", "video/webm"),
            "ReelPanda_Video_2.webm",
        )
        self.assertEqual(
            main.ensure_media_extension("ReelPanda_Video_3", "https://cdn.example/video.mp4?token=x", "application/octet-stream"),
            "ReelPanda_Video_3.mp4",
        )

    @staticmethod
    def _ydl_for(action):
        class YDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def extract_info(self, *_args, **_kwargs):
                path = os.path.join(os.path.dirname(self.opts["outtmpl"]), "result.mp4")
                if action != "missing":
                    with open(path, "wb") as f: f.write(b"" if action == "empty" else b"media")
                return {"filepath": path}
        return YDL

    def test_retry_rejects_first_file_and_accepts_verified_second_attempt(self):
        root, opts, response = self.run_download(
            ["valid", "valid"],
            [json.dumps({"streams": [{"codec_type": "audio"}]}), self.valid_probe],
            media_index=2,
        )
        self.assertEqual(len(opts), 2)
        self.assertTrue(all(o["format"] == "bv+ba/b/bv" for o in opts))
        self.assertTrue(all(o["playlist_items"] == "3" for o in opts))
        self.assertNotIn("source_address", opts[1])
        self.assertTrue(response.path.startswith(os.path.join(root, "default-route")))
        asyncio.run(response.background())
        self.assertFalse(os.path.exists(root))

    def test_video_only_result_is_success_and_does_not_retry(self):
        video_only_probe = json.dumps({"streams": [{"codec_type": "video"}]})
        root, opts, response = self.run_download(["valid", "valid"], [video_only_probe])
        self.assertEqual(len(opts), 1)
        self.assertTrue(os.path.isfile(response.path))
        self.assertEqual(response.headers["X-ReelPanda-Audio-Available"], "false")
        asyncio.run(response.background())
        self.assertFalse(os.path.exists(root))

    def test_audio_merge_failure_falls_back_to_verified_video_file(self):
        video_only_probe = json.dumps({"streams": [{"codec_type": "video"}]})
        root, opts, response = self.run_download(["merge_failure"], [video_only_probe])
        self.assertEqual(len(opts), 1)
        self.assertTrue(os.path.isfile(response.path))
        asyncio.run(response.background())
        self.assertFalse(os.path.exists(root))

    def test_missing_and_empty_outputs_fail_and_cleanup(self):
        for output in ("missing", "empty"):
            root = tempfile.mkdtemp(prefix="reelpanda-test-")
            with mock.patch.object(main.tempfile, "mkdtemp", return_value=root), \
                 mock.patch.object(main.shutil, "which", return_value="ffprobe"), \
                 mock.patch.object(main.yt_dlp, "YoutubeDL", self._ydl_for(output)):
                with self.assertRaises(main.HTTPException):
                    asyncio.run(main.download_instagram("https://www.instagram.com/reel/abc123/", None, 0))
            self.assertFalse(os.path.exists(root))


class InstagramDashScraperTests(unittest.TestCase):
    def test_fragmented_dash_audio_is_not_passed_as_a_direct_url(self):
        from scrapers import InstagramDirectScraper

        scraper = InstagramDirectScraper()
        scraper._parse_dash_formats = mock.Mock(return_value=[
            {
                "url": "https://cdn.example/manifest-base",
                "protocol": "http_dash_segments",
                "fragments": [{"url": "segment-1.m4a"}],
                "vcodec": "none",
                "acodec": "mp4a.40.2",
            },
        ])
        item = scraper._product_media_to_item(
            {
                "video_codec": "avc1",
                "has_audio": False,
                "video_versions": [
                    {
                        "url": "https://cdn.example/progressive-video.mp4",
                        "width": 1080,
                        "height": 1920,
                    },
                ],
                "video_dash_manifest": "<MPD/>",
            },
            "DgYCqnHImP1",
        )

        self.assertEqual(item["url"], "https://cdn.example/progressive-video.mp4")
        self.assertNotIn("audio_url", item)


class ProxyStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_proxy_yields_upstream_chunks_incrementally_and_closes_resources(self):
        yielded = []

        class FakeResponse:
            status_code = 200
            headers = {"content-type": "video/mp4", "content-length": "6"}
            closed = False

            async def aiter_raw(self, chunk_size):
                yielded.append("first requested")
                yield b"abc"
                yielded.append("second requested")
                yield b"def"

            async def aclose(self):
                self.closed = True

        class FakeClient:
            closed = False

            def __init__(self):
                self.response = FakeResponse()

            def build_request(self, *args, **kwargs):
                return (args, kwargs)

            async def send(self, *args, **kwargs):
                return self.response

            async def aclose(self):
                self.closed = True

        client = FakeClient()
        request = mock.Mock(headers={})
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            result = await main.download_proxy(
                request,
                "https://video.cdninstagram.com/media.mp4",
                "clip.mp4",
                "https://www.instagram.com/reel/abc123/",
            )
            stream = result.body_iterator
            self.assertEqual(await anext(stream), b"abc")
            self.assertEqual(yielded, ["first requested"])
            await stream.aclose()

        self.assertTrue(client.response.closed)
        self.assertTrue(client.closed)

    async def test_proxy_rejects_untrusted_redirect_without_following_it(self):
        class FakeResponse:
            status_code = 302
            headers = {"location": "http://127.0.0.1/admin"}
            closed = False

            async def aclose(self):
                self.closed = True

        class FakeClient:
            def __init__(self):
                self.response = FakeResponse()
                self.closed = False

            def build_request(self, *args, **kwargs):
                return None

            async def send(self, *args, **kwargs):
                return self.response

            async def aclose(self):
                self.closed = True

        client = FakeClient()
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    "https://video.cdninstagram.com/media.mp4",
                    None,
                    None,
                )
        self.assertEqual(raised.exception.status_code, 400)
        self.assertTrue(client.response.closed)
        self.assertTrue(client.closed)


VALID_MEDIA_PROBE = json.dumps(
    {"streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}
)


def _ydl_factory(extract):
    """Build a fake YoutubeDL whose extract_info delegates to ``extract``."""

    class FakeDL:
        instances = []

        def __init__(self, opts):
            self.opts = copy.deepcopy(opts)
            FakeDL.instances.append(self.opts)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def extract_info(self, _url, download=False):
            return extract(self)

    return FakeDL


class AggregateSizeGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="reelpanda-size-guard-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _write(self, name, size):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        return path

    def test_one_file_exceeding_the_limit_is_rejected(self):
        self._write("video.mp4", 150)
        guard = _AggregateSizeGuard(self.root, 100)
        with self.assertRaises(PrefetchSizeExceeded):
            guard.check()

    def test_multiple_files_below_limit_but_aggregate_over_limit(self):
        self._write("video.mp4", 60)
        self._write("audio.m4a", 60)
        guard = _AggregateSizeGuard(self.root, 100)
        self.assertEqual(guard.total(), 120)
        with self.assertRaises(PrefetchSizeExceeded):
            guard.check()

    def test_representative_separate_av_components_exceed_aggregate(self):
        mib = 1024 * 1024
        guard = _AggregateSizeGuard(self.root, 512 * mib)
        guard.note({"filename": "video.mp4", "downloaded_bytes": 400 * mib})
        guard.note({"filename": "audio.m4a", "downloaded_bytes": 200 * mib})
        self.assertEqual(guard.total(), 600 * mib)
        with self.assertRaises(PrefetchSizeExceeded):
            guard.check()

    def test_repeated_progress_for_same_file_is_not_double_counted(self):
        guard = _AggregateSizeGuard(self.root, 250)
        for value in (100, 200, 300):
            guard.note({"filename": "video.mp4", "downloaded_bytes": value})
        self.assertEqual(guard.total(), 300)

    def test_separate_component_progress_is_combined(self):
        guard = _AggregateSizeGuard(self.root, 250)
        guard.note({"filename": "video.mp4", "downloaded_bytes": 150})
        guard.note({"filename": "audio.m4a", "downloaded_bytes": 150})
        self.assertEqual(guard.total(), 300)
        with self.assertRaises(PrefetchSizeExceeded):
            guard.check()

    def test_unknown_or_missing_estimates_are_ignored(self):
        guard = _AggregateSizeGuard(self.root, 100)
        guard.note({"filename": "video.mp4", "downloaded_bytes": None})
        guard.note({"filename": "video.mp4", "downloaded_bytes": "unknown"})
        guard.note({"downloaded_bytes": 500})
        guard.note({})
        self.assertEqual(guard.total(), 0)
        guard.check()

    def test_part_rename_transition_is_not_double_counted(self):
        guard = _AggregateSizeGuard(self.root, 1000)
        guard.note({"filename": "video.mp4.part", "downloaded_bytes": 100})
        guard.note({"filename": "video.mp4", "downloaded_bytes": 100})
        self.assertEqual(guard.total(), 100)

    def test_boundary_is_allowed_and_one_byte_over_is_rejected(self):
        self._write("video.mp4", 100)
        guard = _AggregateSizeGuard(self.root, 100)
        guard.check()
        self._write("extra.bin", 1)
        with self.assertRaises(PrefetchSizeExceeded):
            guard.check()

    def test_two_concurrent_jobs_have_independent_accounting(self):
        other_root = tempfile.mkdtemp(prefix="reelpanda-size-guard-other-")
        self.addCleanup(shutil.rmtree, other_root, ignore_errors=True)
        first = _AggregateSizeGuard(self.root, 1000)
        second = _AggregateSizeGuard(other_root, 1000)
        first.note({"filename": os.path.join(self.root, "v.mp4"), "downloaded_bytes": 700})
        second.note({"filename": os.path.join(other_root, "v.mp4"), "downloaded_bytes": 20})
        self.assertEqual(first.total(), 700)
        self.assertEqual(second.total(), 20)
        second.check()

    def test_disabled_guard_is_a_noop(self):
        guard = _AggregateSizeGuard(self.root, None)
        guard.note({"filename": "video.mp4", "downloaded_bytes": 10 * 1024 * 1024})
        guard.check()
        self.assertEqual(guard.total(), 0)


class InstagramPipelineSizeTests(unittest.TestCase):
    instagram_url = "https://www.instagram.com/reel/abc123/"

    def _prepare(self, fake_ydl, *, max_bytes, media_index=0):
        root = tempfile.mkdtemp(prefix="reelpanda-pipeline-size-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        with mock.patch.object(main.yt_dlp, "YoutubeDL", fake_ydl), \
             mock.patch.object(
                 main.subprocess,
                 "run",
                 return_value=mock.Mock(
                     returncode=0, stdout=VALID_MEDIA_PROBE, stderr=""
                 ),
             ):
            return prepare_instagram_video(
                self.instagram_url,
                media_index,
                root,
                ydl_opts_base=main.YDL_OPTS_BASE,
                ffprobe_path="ffprobe",
                max_bytes=max_bytes,
            )

    def test_progress_crossing_aggregate_limit_aborts_without_retry(self):
        calls = []

        def extract(fake):
            calls.append(1)
            target = os.path.join(os.path.dirname(fake.opts["outtmpl"]), "stream.mp4")
            try:
                fake.opts["progress_hooks"][0]({
                    "status": "downloading",
                    "filename": target,
                    "downloaded_bytes": 150,
                    "info_dict": {"format_id": "v"},
                })
            except Exception:
                # Match yt-dlp wrapping a progress-hook failure.
                raise yt_dlp.utils.DownloadError("progress hook failed")
            return {"filepath": target}

        fake = _ydl_factory(extract)
        with self.assertRaises(PrefetchSizeExceeded):
            self._prepare(fake, max_bytes=100)
        self.assertEqual(len(calls), 1)

    def test_postprocessing_peak_is_checked_before_merging(self):
        def extract(fake):
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            for name, size in (("video.mp4", 60), ("audio.m4a", 60)):
                with open(os.path.join(directory, name), "wb") as handle:
                    handle.write(b"x" * size)
            try:
                fake.opts["postprocessor_hooks"][0]({"status": "started"})
            except Exception:
                raise yt_dlp.utils.DownloadError("postprocessor hook failed")
            return {"filepath": os.path.join(directory, "video.mp4")}

        fake = _ydl_factory(extract)
        with self.assertRaises(PrefetchSizeExceeded):
            self._prepare(fake, max_bytes=100)
        self.assertIn("postprocessor_hooks", fake.instances[0])

    def test_final_prepared_video_size_check_still_applies(self):
        def extract(fake):
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"x" * 150)
            return {"filepath": path}

        fake = _ydl_factory(extract)
        with self.assertRaises(PrefetchSizeExceeded):
            self._prepare(fake, max_bytes=100)

    def test_normal_download_does_not_add_speculative_options_or_limits(self):
        def extract(fake):
            self.assertNotIn("match_filter", fake.opts)
            self.assertNotIn("postprocessor_hooks", fake.opts)
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"x" * 150)
            return {"filepath": path}

        fake = _ydl_factory(extract)
        result = self._prepare(fake, max_bytes=None)
        self.assertIsInstance(result, PreparedVideo)
        self.assertTrue(result.has_audio)


class InstagramPipelineEligibilityTests(unittest.TestCase):
    instagram_url = "https://www.instagram.com/reel/abc123/"

    def _prepare(self, fake_ydl, *, max_bytes, media_index=0):
        root = tempfile.mkdtemp(prefix="reelpanda-pipeline-eligible-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        with mock.patch.object(main.yt_dlp, "YoutubeDL", fake_ydl), \
             mock.patch.object(
                 main.subprocess,
                 "run",
                 return_value=mock.Mock(
                     returncode=0, stdout=VALID_MEDIA_PROBE, stderr=""
                 ),
             ):
            return prepare_instagram_video(
                self.instagram_url,
                media_index,
                root,
                ydl_opts_base=main.YDL_OPTS_BASE,
                ffprobe_path="ffprobe",
                max_bytes=max_bytes,
            )

    def test_single_media_video_remains_eligible(self):
        reasons = []

        def extract(fake):
            reasons.append(fake.opts["match_filter"](
                {"id": "v1", "formats": [{"vcodec": "avc1", "acodec": "mp4a"}]},
                incomplete=False,
            ))
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"video")
            return {"filepath": path}

        fake = _ydl_factory(extract)
        result = self._prepare(fake, max_bytes=1024)
        self.assertIsNone(reasons[0])
        self.assertIsInstance(result, PreparedVideo)
        self.assertEqual(len(fake.instances), 1)

    def test_carousel_is_rejected_even_with_caller_media_index(self):
        for media_index in (0, 3):
            with self.subTest(media_index=media_index):
                def extract(fake):
                    reason = fake.opts["match_filter"](
                        {"playlist_id": "abc", "playlist": "Post by someone"},
                        incomplete=True,
                    )
                    self.assertIsNotNone(reason)
                    return {"_type": "playlist", "id": "abc", "entries": []}

                fake = _ydl_factory(extract)
                with self.assertRaises(PrefetchIneligible):
                    self._prepare(fake, max_bytes=1024, media_index=media_index)
                # Rejected before any media download and without a second
                # extraction attempt.
                self.assertEqual(len(fake.instances), 1)

    def test_inconclusive_metadata_does_not_crash_and_stays_safe(self):
        def extract(fake):
            reason = fake.opts["match_filter"]({"id": "v1"}, incomplete=False)
            self.assertIsNone(reason)
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"video")
            return {"filepath": path}

        fake = _ydl_factory(extract)
        result = self._prepare(fake, max_bytes=1024)
        self.assertIsInstance(result, PreparedVideo)

    def test_normal_download_does_not_apply_prefetch_eligibility_filter(self):
        def extract(fake):
            self.assertNotIn("match_filter", fake.opts)
            directory = os.path.dirname(fake.opts["outtmpl"])
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "video.mp4")
            with open(path, "wb") as handle:
                handle.write(b"video")
            return {"_type": "playlist", "filepath": path, "entries": []}

        fake = _ydl_factory(extract)
        result = self._prepare(fake, max_bytes=None)
        self.assertIsInstance(result, PreparedVideo)


if __name__ == "__main__":
    unittest.main()
