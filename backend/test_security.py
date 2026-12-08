"""Security regression tests for source/media allowlists and URL routes."""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402
from url_security import (  # noqa: E402
    MediaValidationError,
    SourceValidationError,
    classify_source_platform,
    sanitize_source_url,
    validate_media_redirect,
    validate_media_url,
)


class SourceURLValidationTests(unittest.TestCase):
    def test_accepts_every_allowed_host(self):
        hosts = {
            "instagram.com": "instagram",
            "www.instagram.com": "instagram",
            "x.com": "twitter",
            "www.x.com": "twitter",
            "twitter.com": "twitter",
            "www.twitter.com": "twitter",
            "mobile.twitter.com": "twitter",
        }
        for host, platform in hosts.items():
            with self.subTest(host=host):
                normalized = sanitize_source_url(f"https://{host}/user/status/1")
                self.assertEqual(normalized, f"https://{host}/user/status/1")
                self.assertEqual(classify_source_platform(normalized), platform)

    def test_scheme_less_input_is_normalized_to_https(self):
        self.assertEqual(
            sanitize_source_url("www.instagram.com/reel/abc123"),
            "https://www.instagram.com/reel/abc123",
        )
        self.assertEqual(
            sanitize_source_url("x.com/example/status/1"),
            "https://x.com/example/status/1",
        )

    def test_reels_path_is_canonicalized(self):
        self.assertEqual(
            sanitize_source_url("https://www.instagram.com/reels/abc123/"),
            "https://www.instagram.com/reel/abc123/",
        )

    def test_uppercase_hostnames_are_normalized(self):
        self.assertEqual(
            sanitize_source_url("HTTPS://WWW.INSTAGRAM.COM/reel/abc123"),
            "https://www.instagram.com/reel/abc123",
        )
        self.assertEqual(
            classify_source_platform("HTTPS://MOBILE.TWITTER.COM/user/status/1"),
            "twitter",
        )

    def test_rejects_other_platforms(self):
        for url in (
            "https://www.youtube.com/watch?v=abc",
            "https://youtu.be/abc",
            "https://www.tiktok.com/@user/video/1",
            "https://www.facebook.com/reel/1",
            "https://vimeo.com/1",
            "https://example.com/reel/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_rejects_lookalike_and_subdomain_hosts(self):
        for url in (
            "https://evilinstagram.com/reel/1",
            "https://notinstagram.com/reel/1",
            "https://instagram.com.evil.com/reel/1",
            "https://www.instagram.com.evil.com/reel/1",
            "https://instagram.co/reel/1",
            "https://cdninstagram.com/reel/1",
            "https://a.instagram.com/reel/1",
            "https://attacker.example/?next=instagram.com",
            "https://attacker.example/#instagram.com",
            "https://eviltwitter.com/status/1",
            "https://twitter.com.evil.com/status/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_rejects_credentials_and_host_confusion(self):
        for url in (
            "https://user:pass@www.instagram.com/reel/1",
            "https://user@www.instagram.com/reel/1",
            "https://www.instagram.com@evil.com/reel/1",
            "https://evil.com@www.instagram.com/reel/1",
            "https://evil.com#@www.instagram.com/reel/1",
            "https://evil.com?@www.instagram.com/reel/1",
            "https://www.instagram.com\\@evil.com/reel/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_rejects_non_https_schemes(self):
        for url in (
            "http://www.instagram.com/reel/1",
            "ftp://www.instagram.com/reel/1",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,hello",
            "//www.instagram.com/reel/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_rejects_unexpected_ports(self):
        for url in (
            "https://www.instagram.com:8443/reel/1",
            "https://www.instagram.com:80/reel/1",
            "https://www.instagram.com:0/reel/1",
            "https://www.instagram.com:99999/reel/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)
        self.assertEqual(
            sanitize_source_url("https://www.instagram.com:443/reel/1"),
            "https://www.instagram.com/reel/1",
        )

    def test_rejects_ip_and_loopback_destinations(self):
        for url in (
            "https://127.0.0.1/reel/1",
            "https://127.1.2.3/reel/1",
            "https://[::1]/reel/1",
            "https://192.168.1.10/reel/1",
            "https://10.0.0.1/reel/1",
            "https://0.0.0.0/reel/1",
            "https://localhost/reel/1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_rejects_whitespace_control_and_encoding_tricks(self):
        for url in (
            "https://www.instagram.com/reel/ab c123",
            "https://www.instagram.com/reel/abc\t123",
            "https://www.instagram.com/reel/abc\n123",
            "https://www.instagram.com/reel/abc\x00123",
            "https://www.instagram.com./reel/1",
            "https://www%2einstagram%2ecom/reel/1",
            "https://www.instagr\u0430m.com/reel/1",
            "https://www_instagram.com/reel/1",
            "",
            "   ",
            "https://",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceValidationError):
                    sanitize_source_url(url)

    def test_fragment_is_removed_from_normalized_url(self):
        self.assertEqual(
            sanitize_source_url("https://www.instagram.com/reel/abc123/#comments"),
            "https://www.instagram.com/reel/abc123/",
        )


class MediaURLValidationTests(unittest.TestCase):
    def test_instagram_cdn_hosts_are_allowed(self):
        for url in (
            "https://scontent.cdninstagram.com/v/t51/video.mp4",
            "https://video.cdninstagram.com/v/video.mp4",
            "https://cdninstagram.com/video.mp4",
            "https://scontent.xx.fbcdn.net/v/video.mp4",
            "https://fbcdn.net/video.mp4",
        ):
            with self.subTest(url=url):
                self.assertTrue(validate_media_url(url, "instagram").startswith("https://"))

    def test_twitter_cdn_hosts_are_allowed(self):
        for url in (
            "https://video.twimg.com/ext_tw_video/1/video.mp4",
            "https://pbs.twimg.com/media/abc.jpg",
            "https://twimg.com/media/abc.jpg",
        ):
            with self.subTest(url=url):
                self.assertTrue(validate_media_url(url, "twitter").startswith("https://"))

    def test_cross_platform_media_is_rejected(self):
        cases = {
            "https://video.twimg.com/video.mp4": "twitter",
            "https://pbs.twimg.com/media/abc.jpg": "twitter",
            "https://scontent.cdninstagram.com/video.mp4": "instagram",
            "https://scontent.xx.fbcdn.net/video.mp4": "instagram",
        }
        for url, owner in cases.items():
            other = "instagram" if owner == "twitter" else "twitter"
            with self.subTest(url=url):
                with self.assertRaises(MediaValidationError):
                    validate_media_url(url, other)

    def test_lookalike_media_hosts_are_rejected(self):
        for url in (
            "https://notcdninstagram.com/video.mp4",
            "https://cdninstagram.com.evil.com/video.mp4",
            "https://evilcdninstagram.com/video.mp4",
            "https://cdninstagram.com@evil.com/video.mp4",
            "https://video.twimg.com.evil.com/video.mp4",
            "https://eviltwimg.com/video.mp4",
            "https://evil.com/?cdninstagram.com",
            "https://evil.com/#twimg.com",
        ):
            with self.subTest(url=url):
                allowed_platform = (
                    "instagram" if "twimg" not in url else "twitter"
                )
                with self.assertRaises(MediaValidationError):
                    validate_media_url(url, allowed_platform)

    def test_media_rejects_insecure_schemes_ports_and_local_destinations(self):
        for url in (
            "http://scontent.cdninstagram.com/video.mp4",
            "https://scontent.cdninstagram.com:8443/video.mp4",
            "https://127.0.0.1/video.mp4",
            "https://localhost/video.mp4",
            "https://[::1]/video.mp4",
            "https://192.168.1.1/video.mp4",
            "ftp://scontent.cdninstagram.com/video.mp4",
            "scontent.cdninstagram.com/video\n.mp4",
            "https://user:pass@scontent.cdninstagram.com/video.mp4",
        ):
            with self.subTest(url=url):
                with self.assertRaises(MediaValidationError):
                    validate_media_url(url, "instagram")

    def test_unknown_source_platform_is_rejected(self):
        with self.assertRaises(MediaValidationError):
            validate_media_url("https://video.twimg.com/v.mp4", "youtube")


class MediaRedirectValidationTests(unittest.TestCase):
    base = "https://scontent.cdninstagram.com/v/t51/video.mp4"

    def test_relative_redirect_stays_on_same_validated_host(self):
        self.assertEqual(
            validate_media_redirect(self.base, "/v/t51/next.mp4", "instagram"),
            "https://scontent.cdninstagram.com/v/t51/next.mp4",
        )

    def test_absolute_redirect_to_allowed_host_is_accepted(self):
        self.assertEqual(
            validate_media_redirect(
                self.base,
                "https://video.cdninstagram.com/v/next.mp4",
                "instagram",
            ),
            "https://video.cdninstagram.com/v/next.mp4",
        )

    def test_disallowed_redirect_destinations_are_rejected(self):
        for location in (
            "https://evil.com/next.mp4",
            "//evil.com/next.mp4",
            "http://video.cdninstagram.com/next.mp4",
            "https://127.0.0.1/next.mp4",
            "https://cdninstagram.com.evil.com/next.mp4",
            "https://video.twimg.com/next.mp4",
            "",
            "   ",
        ):
            with self.subTest(location=location):
                with self.assertRaises(MediaValidationError):
                    validate_media_redirect(self.base, location, "instagram")


class EndpointSourceValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_fetch_request_model_rejects_unsupported_source(self):
        with self.assertRaises(ValueError):
            main.FetchRequest(url="https://www.youtube.com/watch?v=abc")

    async def test_fetch_info_revalidates_even_if_model_validation_is_bypassed(self):
        bypassed = main.FetchRequest.model_construct(url="https://example.com/reel/1")
        with mock.patch.object(main, "run_yt_dlp") as run:
            with self.assertRaises(main.HTTPException) as raised:
                await main.fetch_info(bypassed)
        self.assertEqual(raised.exception.status_code, 400)
        run.assert_not_called()

    async def test_prefetch_rejects_valid_but_non_instagram_source(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager):
            with self.assertRaises(main.HTTPException) as raised:
                await main.prefetch_instagram(
                    main.PrefetchRequest(
                        source_url="https://x.com/example/status/1",
                        media_index=0,
                    )
                )
        self.assertEqual(raised.exception.status_code, 400)
        manager.request_prefetch.assert_not_called()

    async def test_download_instagram_rejects_valid_but_non_instagram_source(self):
        manager = mock.Mock()
        with mock.patch.object(main, "prefetch_manager", manager), \
             mock.patch.object(main, "prepare_instagram_video") as pipeline:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_instagram(
                    "https://x.com/example/status/1", None, 0
                )
        self.assertEqual(raised.exception.status_code, 400)
        manager.user_download_started.assert_not_called()
        pipeline.assert_not_called()


class MergeEndpointSecurityTests(unittest.IsolatedAsyncioTestCase):
    instagram_source = "https://www.instagram.com/reel/abc123/"

    async def _assert_rejected_without_processing(self, video_url, audio_url, source_url):
        with mock.patch.object(main.shutil, "which") as which, \
             mock.patch.object(main.subprocess, "run") as run:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_merge(
                    video_url=video_url,
                    audio_url=audio_url,
                    source_url=source_url,
                    filename="clip.mp4",
                    media_index=0,
                )
        self.assertEqual(raised.exception.status_code, 400)
        which.assert_not_called()
        run.assert_not_called()

    async def test_rejects_unsupported_source(self):
        await self._assert_rejected_without_processing(
            "https://video.cdninstagram.com/v.mp4",
            "https://audio.cdninstagram.com/a.m4a",
            "https://example.com/reel/1",
        )

    async def test_rejects_cross_platform_media(self):
        await self._assert_rejected_without_processing(
            "https://video.twimg.com/v.mp4",
            "https://audio.cdninstagram.com/a.m4a",
            self.instagram_source,
        )

    async def test_rejects_insecure_and_local_media(self):
        for video_url, audio_url in (
            ("http://video.cdninstagram.com/v.mp4", "https://a.cdninstagram.com/a.m4a"),
            ("https://video.cdninstagram.com/v.mp4", "http://a.cdninstagram.com/a.m4a"),
            ("https://127.0.0.1/v.mp4", "https://a.cdninstagram.com/a.m4a"),
            ("https://video.cdninstagram.com/v.mp4", "https://localhost/a.m4a"),
            ("https://evil.com/v.mp4", "https://a.cdninstagram.com/a.m4a"),
        ):
            with self.subTest(video_url=video_url, audio_url=audio_url):
                await self._assert_rejected_without_processing(
                    video_url, audio_url, self.instagram_source
                )

    async def test_ffmpeg_only_receives_validated_media_and_protocol_whitelist(self):
        root = tempfile.mkdtemp(prefix="reelpanda-security-merge-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        commands = []

        def fake_run(command, **_kwargs):
            commands.append(command)
            with open(command[-1], "wb") as handle:
                handle.write(b"merged")
            return mock.Mock(returncode=0)

        with mock.patch.object(main, "prefetch_manager", mock.Mock()), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp", return_value=root), \
             mock.patch.object(main, "_resolve_media_redirects", new=mock.AsyncMock(side_effect=lambda url, platform, headers: url)), \
             mock.patch.object(main.subprocess, "run", side_effect=fake_run):
            response = await main.download_merge(
                video_url="https://video.cdninstagram.com/v.mp4",
                audio_url="https://audio.cdninstagram.com/a.m4a",
                source_url=self.instagram_source,
                filename="clip.mp4",
                media_index=0,
            )
            await response.background()

        self.assertEqual(len(commands), 1)
        command = commands[0]
        self.assertIn("https://video.cdninstagram.com/v.mp4", command)
        self.assertIn("https://audio.cdninstagram.com/a.m4a", command)
        self.assertEqual(command.count("-protocol_whitelist"), 2)
        self.assertEqual(command.count("-max_redirects"), 2)
        max_redirect_indexes = [
            index for index, part in enumerate(command) if part == "-max_redirects"
        ]
        for index in max_redirect_indexes:
            self.assertEqual(command[index + 1], "0")
        self.assertNotIn(self.instagram_source, command)
        self.assertFalse(any("evil" in part for part in command))

    @staticmethod
    def _redirect_response(status_code, location=None):
        response = mock.Mock()
        response.status_code = status_code
        response.headers = {"location": location} if location else {}
        response.aclose = mock.AsyncMock()
        return response

    def _redirect_client(self, responses):
        client = mock.Mock()
        client.build_request = mock.Mock(return_value=mock.Mock())
        client.send = mock.AsyncMock(side_effect=responses)
        client.aclose = mock.AsyncMock()
        return client

    async def test_merge_rejects_untrusted_redirect_before_ffmpeg(self):
        client = self._redirect_client(
            [self._redirect_response(302, "https://evil.example/v.mp4")]
        )
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp") as mkdtemp, \
             mock.patch.object(main.subprocess, "run") as run:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_merge(
                    video_url="https://video.cdninstagram.com/v.mp4",
                    audio_url="https://audio.cdninstagram.com/a.m4a",
                    source_url=self.instagram_source,
                    filename="clip.mp4",
                    media_index=0,
                )
        self.assertEqual(raised.exception.status_code, 400)
        mkdtemp.assert_not_called()
        run.assert_not_called()

    async def test_merge_uses_resolved_redirect_in_ffmpeg_command(self):
        root = tempfile.mkdtemp(prefix="reelpanda-security-merge-redirect-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        commands = []

        def fake_run(command, **_kwargs):
            commands.append(command)
            with open(command[-1], "wb") as handle:
                handle.write(b"merged")
            return mock.Mock(returncode=0)

        resolved_video = "https://redirected.cdninstagram.com/v.mp4"
        client = self._redirect_client([
            self._redirect_response(302, resolved_video),
            self._redirect_response(206),
            self._redirect_response(206),
        ])
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client), \
             mock.patch.object(main, "prefetch_manager", mock.Mock()), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp", return_value=root), \
             mock.patch.object(main.subprocess, "run", side_effect=fake_run):
            response = await main.download_merge(
                video_url="https://video.cdninstagram.com/v.mp4",
                audio_url="https://audio.cdninstagram.com/a.m4a",
                source_url=self.instagram_source,
                filename="clip.mp4",
                media_index=0,
            )
            await response.background()

        self.assertEqual(len(commands), 1)
        self.assertIn(resolved_video, commands[0])
        self.assertNotIn("https://video.cdninstagram.com/v.mp4", commands[0])

    async def test_merge_rejects_redirect_loop_before_ffmpeg(self):
        client = self._redirect_client([
            self._redirect_response(302, "https://a.cdninstagram.com/v.mp4"),
            self._redirect_response(302, "https://video.cdninstagram.com/v.mp4"),
        ])
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp") as mkdtemp, \
             mock.patch.object(main.subprocess, "run") as run:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_merge(
                    video_url="https://video.cdninstagram.com/v.mp4",
                    audio_url="https://audio.cdninstagram.com/a.m4a",
                    source_url=self.instagram_source,
                    filename="clip.mp4",
                    media_index=0,
                )
        self.assertEqual(raised.exception.status_code, 502)
        mkdtemp.assert_not_called()
        run.assert_not_called()

    async def test_merge_rejects_excessive_redirects_before_ffmpeg(self):
        responses = [
            self._redirect_response(
                302, f"https://hop{index}.cdninstagram.com/v.mp4"
            )
            for index in range(6)
        ]
        client = self._redirect_client(responses)
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client), \
             mock.patch.object(main.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(main.tempfile, "mkdtemp") as mkdtemp, \
             mock.patch.object(main.subprocess, "run") as run:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_merge(
                    video_url="https://video.cdninstagram.com/v.mp4",
                    audio_url="https://audio.cdninstagram.com/a.m4a",
                    source_url=self.instagram_source,
                    filename="clip.mp4",
                    media_index=0,
                )
        self.assertEqual(raised.exception.status_code, 502)
        mkdtemp.assert_not_called()
        run.assert_not_called()


class ProxyEndpointSecurityTests(unittest.IsolatedAsyncioTestCase):
    instagram_source = "https://www.instagram.com/reel/abc123/"

    async def _assert_rejected_without_upstream_request(
        self, media_url, source_url
    ):
        with mock.patch.object(main.httpx, "AsyncClient") as client_cls:
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    media_url,
                    source_url,
                    None,
                    False,
                )
        self.assertEqual(raised.exception.status_code, 400)
        client_cls.assert_not_called()

    async def test_rejects_unsupported_source(self):
        await self._assert_rejected_without_upstream_request(
            "https://video.cdninstagram.com/v.mp4",
            "https://example.com/reel/1",
        )

    async def test_rejects_cross_platform_and_insecure_media(self):
        for media_url in (
            "https://video.twimg.com/v.mp4",
            "http://video.cdninstagram.com/v.mp4",
            "https://127.0.0.1/v.mp4",
            "https://localhost/v.mp4",
            "https://evil.com/v.mp4",
            "https://cdninstagram.com.evil.com/v.mp4",
        ):
            with self.subTest(media_url=media_url):
                await self._assert_rejected_without_upstream_request(
                    media_url, self.instagram_source
                )

    async def test_twitter_media_is_proxied_with_platform_referer(self):
        captured = {}

        class FakeResponse:
            status_code = 200
            headers = {"content-type": "video/mp4", "content-length": "3"}

            async def aiter_raw(self, chunk_size):
                yield b"abc"

            async def aclose(self):
                pass

        class FakeClient:
            def build_request(self, method, url, headers=None):
                captured["method"] = method
                captured["url"] = url
                captured["headers"] = headers or {}
                return (method, url, headers)

            async def send(self, request, stream=True):
                return FakeResponse()

            async def aclose(self):
                pass

        with mock.patch.object(main.httpx, "AsyncClient", return_value=FakeClient()):
            response = await main.download_proxy(
                mock.Mock(headers={}),
                "https://video.twimg.com/ext_tw_video/1/video.mp4",
                "https://x.com/example/status/1",
                None,
                False,
            )
            stream = response.body_iterator
            self.assertEqual(await anext(stream), b"abc")
            await stream.aclose()
            await response.background()

        self.assertEqual(
            captured["url"], "https://video.twimg.com/ext_tw_video/1/video.mp4"
        )
        self.assertEqual(captured["headers"]["Referer"], "https://x.com/")

    async def test_range_request_is_forwarded_and_206_headers_preserved(self):
        captured = {}

        class FakeResponse:
            status_code = 206
            headers = {
                "content-type": "video/mp4",
                "content-length": "3",
                "content-range": "bytes 0-2/10",
                "accept-ranges": "bytes",
            }

            async def aiter_raw(self, chunk_size):
                yield b"abc"

            async def aclose(self):
                pass

        class FakeClient:
            def build_request(self, method, url, headers=None):
                captured["headers"] = headers or {}
                return (method, url, headers)

            async def send(self, request, stream=True):
                return FakeResponse()

            async def aclose(self):
                pass

        with mock.patch.object(main.httpx, "AsyncClient", return_value=FakeClient()):
            response = await main.download_proxy(
                mock.Mock(headers={"range": "bytes=0-2"}),
                "https://video.cdninstagram.com/v.mp4",
                self.instagram_source,
                None,
                False,
            )
            stream = response.body_iterator
            self.assertEqual(await anext(stream), b"abc")
            await stream.aclose()
            await response.background()

        self.assertEqual(captured["headers"]["Range"], "bytes=0-2")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.headers.get("content-range"), "bytes 0-2/10")
        self.assertEqual(response.headers.get("accept-ranges"), "bytes")

    async def test_allowed_redirect_hop_is_followed_and_streamed(self):
        class FakeResponse:
            def __init__(self, status_code, headers, body=b""):
                self.status_code = status_code
                self.headers = headers
                self.body = body
                self.closed = False

            async def aiter_raw(self, chunk_size):
                yield self.body

            async def aclose(self):
                self.closed = True

        class FakeClient:
            def __init__(self):
                self.sent = []
                self.responses = [
                    FakeResponse(
                        302,
                        {"location": "https://video.cdninstagram.com/next.mp4"},
                    ),
                    FakeResponse(
                        200,
                        {"content-type": "video/mp4", "content-length": "3"},
                        b"abc",
                    ),
                ]

            def build_request(self, method, url, headers=None):
                self.sent.append(url)
                return (method, url, headers)

            async def send(self, request, stream=True):
                return self.responses.pop(0)

            async def aclose(self):
                pass

        client = FakeClient()
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            response = await main.download_proxy(
                mock.Mock(headers={}),
                "https://video.cdninstagram.com/v.mp4",
                self.instagram_source,
                None,
                False,
            )
            stream = response.body_iterator
            self.assertEqual(await anext(stream), b"abc")
            await stream.aclose()
            await response.background()

        self.assertEqual(
            client.sent,
            [
                "https://video.cdninstagram.com/v.mp4",
                "https://video.cdninstagram.com/next.mp4",
            ],
        )

    async def _redirect_client(self, locations):
        class FakeResponse:
            status_code = 302

            def __init__(self, location):
                self.headers = {"location": location}
                self.closed = False

            async def aclose(self):
                self.closed = True

        class FakeClient:
            def __init__(self):
                self.locations = list(locations)
                self.sent = []
                self.closed = False

            def build_request(self, method, url, headers=None):
                self.sent.append(url)
                return (method, url, headers)

            async def send(self, request, stream=True):
                return FakeResponse(self.locations.pop(0))

            async def aclose(self):
                self.closed = True

        return FakeClient()

    async def test_redirect_loop_is_rejected_before_second_request(self):
        loop_url = "https://video.cdninstagram.com/v.mp4"
        client = await self._redirect_client([loop_url])
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    loop_url,
                    self.instagram_source,
                    None,
                    False,
                )
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(len(client.sent), 1)
        self.assertTrue(client.closed)

    async def test_excessive_redirect_chain_is_rejected(self):
        locations = [
            f"https://video.cdninstagram.com/v/{index}.mp4"
            for index in range(1, 7)
        ]
        client = await self._redirect_client(locations)
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    "https://video.cdninstagram.com/v.mp4",
                    self.instagram_source,
                    None,
                    False,
                )
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(len(client.sent), 6)

    async def test_cross_platform_redirect_is_rejected(self):
        client = await self._redirect_client(["https://video.twimg.com/next.mp4"])
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    "https://video.cdninstagram.com/v.mp4",
                    self.instagram_source,
                    None,
                    False,
                )
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(len(client.sent), 1)

    async def test_untrusted_redirect_is_not_followed(self):
        class FakeResponse:
            status_code = 302
            headers = {"location": "https://evil.com/next.mp4"}
            closed = False

            async def aclose(self):
                self.closed = True

        class FakeClient:
            def __init__(self):
                self.response = FakeResponse()
                self.sent = []
                self.closed = False

            def build_request(self, method, url, headers=None):
                return (method, url, headers)

            async def send(self, request, stream=True):
                self.sent.append(request)
                return self.response

            async def aclose(self):
                self.closed = True

        client = FakeClient()
        with mock.patch.object(main.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(main.HTTPException) as raised:
                await main.download_proxy(
                    mock.Mock(headers={}),
                    "https://video.cdninstagram.com/v.mp4",
                    self.instagram_source,
                    None,
                    False,
                )
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(len(client.sent), 1)
        self.assertTrue(client.response.closed)
        self.assertTrue(client.closed)


class InfrastructureEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_endpoint_remains_available(self):
        payload = await main.health()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["service"], "ReelPanda API")

    async def test_ping_endpoint_remains_available(self):
        payload = await main.ping(mock.Mock(method="GET"))
        self.assertEqual(payload["status"], "pong")
        head = await main.ping(mock.Mock(method="HEAD"))
        self.assertEqual(head.status_code, 200)


class ProductionConfigurationTests(unittest.TestCase):
    def test_production_detection_is_fail_safe(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(main._is_production())
        for value in ("production", "prod", "staging", ""):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {"REELPANDA_ENV": value}, clear=True):
                    self.assertTrue(main._is_production())
        for value in ("development", "dev", "local", "test", "testing", "DEV"):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {"REELPANDA_ENV": value}, clear=True):
                    self.assertFalse(main._is_production())

    def test_alternate_environment_variable_is_honored(self):
        with mock.patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=True):
            self.assertFalse(main._is_production())
        with mock.patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=True):
            self.assertTrue(main._is_production())

    def test_wildcard_cors_is_never_used_in_production(self):
        with mock.patch.object(main, "_PRODUCTION", True), \
             mock.patch.dict(os.environ, {"ALLOWED_ORIGINS": "*"}, clear=True):
            self.assertEqual(main._resolve_cors_origins(), ["https://reelpanda.online"])
        with mock.patch.object(main, "_PRODUCTION", True), \
             mock.patch.dict(
                 os.environ,
                 {"ALLOWED_ORIGINS": "https://reelpanda.online, *"},
                 clear=True,
             ):
            self.assertEqual(main._resolve_cors_origins(), ["https://reelpanda.online"])

    def test_explicit_cors_origins_are_used(self):
        with mock.patch.dict(
            os.environ,
            {"ALLOWED_ORIGINS": "https://reelpanda.online,https://www.reelpanda.online"},
            clear=True,
        ):
            self.assertEqual(
                main._resolve_cors_origins(),
                ["https://reelpanda.online", "https://www.reelpanda.online"],
            )

    def test_development_origins_are_loopback_only(self):
        with mock.patch.object(main, "_PRODUCTION", False), \
             mock.patch.dict(os.environ, {}, clear=True):
            origins = main._resolve_cors_origins()
        self.assertEqual(origins, main._DEVELOPMENT_ORIGINS)
        self.assertTrue(all("localhost" in o or "127.0.0.1" in o for o in origins))

    def test_app_documentation_matches_production_mode(self):
        # The app is built once at import time, so assert the live app matches
        # the same production decision the configuration functions use.
        if main._PRODUCTION:
            self.assertIsNone(main.app.docs_url)
            self.assertIsNone(main.app.redoc_url)
            self.assertIsNone(main.app.openapi_url)
        else:
            self.assertEqual(main.app.docs_url, "/docs")
            self.assertEqual(main.app.redoc_url, "/redoc")
            self.assertEqual(main.app.openapi_url, "/openapi.json")


if __name__ == "__main__":
    unittest.main()
