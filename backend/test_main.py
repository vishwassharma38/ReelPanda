"""Focused regression tests for yt-dlp option construction and error handling."""

import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yt_dlp  # noqa: E402

import main  # noqa: E402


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

    def test_instagram_skips_custom_headers_impersonation_and_extractor_args(self):
        FakeYoutubeDL.behaviour.append({"id": "ig"})

        info = main.run_yt_dlp("https://www.instagram.com/reel/abc123/")

        self.assertEqual(info, {"id": "ig"})
        opts = FakeYoutubeDL.instances[0]
        self.assertNotIn("http_headers", opts)
        self.assertNotIn("impersonate", opts)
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


if __name__ == "__main__":
    unittest.main()
