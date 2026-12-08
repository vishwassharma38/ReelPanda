"""
ReelPanda Backend - FastAPI + yt-dlp media downloader proxy
"""

import asyncio
import datetime
import logging
import json
import os
import re
import mimetypes
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from typing import Optional

import httpx
import yt_dlp
try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
    _IMPERSONATE_TARGET = ImpersonateTarget.from_str("chrome")
except Exception:
    _IMPERSONATE_TARGET = None
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse, Response
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field, field_validator

from instagram_download import (
    InstagramDownloadError,
    PreparedVideo,
    prepare_instagram_video,
)
from prefetch import PrefetchManager, PrefetchSettings
from url_security import (
    MediaValidationError,
    PLATFORM_REFERERS,
    SourceValidationError,
    classify_source_platform,
    sanitize_source_url,
    validate_media_redirect,
    validate_media_url,
)

logger = logging.getLogger("reelpanda")


def _is_production() -> bool:
    """
    Treat the deployment as production unless explicitly told otherwise.

    This is deliberately fail-safe: an operator who forgets to set
    ``REELPANDA_ENV`` on Debian or Render still gets production CORS and
    disabled API documentation rather than an unrestricted public surface.
    """
    raw = os.getenv("REELPANDA_ENV") or os.getenv("ENVIRONMENT")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in {"development", "dev", "local", "test", "testing"}


_PRODUCTION = _is_production()

# ─────────────────────────────────────────────
# App bootstrap
# ─────────────────────────────────────────────
app = FastAPI(
    title="ReelPanda API",
    description="Proxy media downloader for Instagram and Twitter/X.",
    version="1.0.0",
    docs_url=None if _PRODUCTION else "/docs",
    redoc_url=None if _PRODUCTION else "/redoc",
    openapi_url=None if _PRODUCTION else "/openapi.json",
)

# ─────────────────────────────────────────────
# Keep-alive self-pinger (prevents Render free-tier spin-down)
# ─────────────────────────────────────────────
_PING_INTERVAL_SECONDS = 10 * 60  # 10 minutes — well under Render's 15-min idle timeout
_ping_task: Optional[asyncio.Task] = None
_last_ping: Optional[datetime.datetime] = None


async def _self_ping_loop() -> None:
    """
    Background coroutine that pings /ping on this server every 10 minutes.
    This prevents Render's free-tier from spinning down the instance due to inactivity.
    The loop is intentionally resilient: network errors are swallowed and retried
    on the next interval so a transient failure never kills the loop.
    """
    global _last_ping
    # Give the server a few seconds to fully start before the first ping
    await asyncio.sleep(30)

    # Determine our own URL: Render injects RENDER_EXTERNAL_URL automatically
    base_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not base_url:
        # Fallback for local dev — just skip pinging
        logger.info("[keep-alive] RENDER_EXTERNAL_URL not set; self-ping disabled.")
        return

    ping_url = f"{base_url}/ping"
    logger.info("[keep-alive] Self-ping loop started → %s (every %ds)", ping_url, _PING_INTERVAL_SECONDS)

    async with httpx.AsyncClient(timeout=15) as client:
        while True:
            try:
                resp = await client.get(ping_url)
                _last_ping = datetime.datetime.utcnow()
                logger.info("[keep-alive] Ping OK (%d) at %s", resp.status_code, _last_ping.isoformat())
            except Exception as exc:  # noqa: BLE001
                logger.warning("[keep-alive] Ping failed (will retry): %s", exc)

            await asyncio.sleep(_PING_INTERVAL_SECONDS)


@app.on_event("startup")
async def start_keep_alive() -> None:
    global _ping_task
    _ping_task = asyncio.create_task(_self_ping_loop())


@app.on_event("shutdown")
async def stop_keep_alive() -> None:
    if _ping_task and not _ping_task.done():
        _ping_task.cancel()

# ─────────────────────────────────────────────
# CORS
# ─────────────────────────────────────────────
# Production serves the frontend from https://reelpanda.online (Cloudflare
# Workers) and proxies /api/* to the backend. Local development uses the two
# loopback origins started by dev.ps1. An explicit ALLOWED_ORIGINS list may be
# supplied, but a wildcard is never honored in production.
_PRODUCTION_ORIGINS = ["https://reelpanda.online"]
_DEVELOPMENT_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]


def _resolve_cors_origins() -> list[str]:
    raw = os.getenv("ALLOWED_ORIGINS", "").strip()
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    if "*" in origins:
        logger.warning(
            "[security] ALLOWED_ORIGINS wildcard is not honored; using %s origins",
            "production" if _PRODUCTION else "development",
        )
        origins = [origin for origin in origins if origin != "*"]
    if origins:
        return origins
    return _PRODUCTION_ORIGINS if _PRODUCTION else _DEVELOPMENT_ORIGINS


_cors_origins = _resolve_cors_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Range"],
    expose_headers=["X-ReelPanda-Audio-Available"],
)


# ─────────────────────────────────────────────
# Static frontend (served by Cloudflare Pages — no mount needed here)
# ─────────────────────────────────────────────
SEO_PAGES = {
    "youtube-downloader": {
        "title": "YouTube Video Downloader Free Online - ReelPanda",
        "description": "Download YouTube videos free online in HD. No app, no login, no watermark. Supports YouTube Shorts, 1080p & 4K. The fastest YouTube video downloader.",
        "og_title": "YouTube Video Downloader - ReelPanda",
        "og_desc": "Download YouTube videos free in HD. YouTube Shorts, 1080p & 4K supported. No watermark, no app.",
        "tw_title": "YouTube Video Downloader Free - ReelPanda",
        "tw_desc": "Download any YouTube video free in HD. Shorts, 1080p & 4K. No login needed.",
        "h1": "YouTube Video Downloader &mdash; HD, No Watermark, Free",
        "hero_sub": "Paste any YouTube link below and download in seconds. Works with YouTube Shorts, playlists and regular videos. 1080p HD &amp; 4K supported.",
        "placeholder": "Paste YouTube video or Shorts URL here...",
        "breadcrumb": "YouTube Downloader",
    },
    "instagram-downloader": {
        "title": "Instagram Video & Photo Downloader Free - ReelPanda",
        "description": "Download Instagram Reels, posts, carousels & photos free online. No watermark, no login. Save any Instagram content in original quality instantly.",
        "og_title": "Instagram Downloader - ReelPanda",
        "og_desc": "Download Instagram Reels, posts & photos free. No watermark, no login. Save any IG content instantly.",
        "tw_title": "Instagram Downloader Free - ReelPanda",
        "tw_desc": "Download Instagram Reels & posts free. No watermark. Save any IG content instantly.",
        "h1": "Instagram Video &amp; Photo Downloader &mdash; No Watermark",
        "hero_sub": "Paste any Instagram link below. Works with Reels, posts, carousels and IGTV. Download in original quality with zero watermark.",
        "placeholder": "Paste Instagram Reel or Post URL here...",
        "breadcrumb": "Instagram Downloader",
    },
    "online-video-downloader": {
        "title": "Online Video Downloader Free - ReelPanda | Download Any Video from Any Website",
        "description": "Free online video downloader for YouTube, Instagram, Facebook, Pinterest, TikTok & 1800+ sites. Download any video from any website in HD. No app, no login, no watermark.",
        "og_title": "Online Video Downloader - ReelPanda | Any Website",
        "og_desc": "Download any video from 1800+ sites free. YouTube, Instagram, Facebook, TikTok & more. HD quality, no watermark, no login.",
        "tw_title": "Online Video Downloader - ReelPanda",
        "tw_desc": "Free online video downloader for 1800+ sites. HD quality, no watermark, no login. Download any video from any website.",
        "h1": "Free Online Video Downloader &mdash; Download Any Video from 1800+ Sites",
        "hero_sub": "The best <strong>any video downloader</strong> — works with YouTube, Instagram, Facebook, Pinterest, TikTok, Twitter/X, Kuaishou and <strong>1800+ sites</strong>. HD quality, no watermark, no login.",
        "placeholder": "Paste any video URL from any website...",
        "breadcrumb": "Any Video Downloader",
    },
    "facebook-video-downloader": {
        "title": "Facebook Video Downloader Free Online - ReelPanda",
        "description": "Download Facebook videos and Reels free online in HD. No watermark, no login. Save Facebook Watch videos, Reels & Stories instantly to your device.",
        "og_title": "Facebook Video Downloader - ReelPanda",
        "og_desc": "Download Facebook videos & Reels free in HD. No watermark, no login. Save any FB video instantly.",
        "tw_title": "Facebook Video Downloader - ReelPanda",
        "tw_desc": "Download Facebook videos & Reels free. HD quality, no watermark.",
        "h1": "Facebook Video Downloader &mdash; Download Reels &amp; Videos in HD",
        "hero_sub": "Paste any Facebook link below. Works with Reels, Watch videos, Stories and regular posts. Download in HD with no watermark.",
        "placeholder": "Paste Facebook video or Reel URL here...",
        "breadcrumb": "Facebook Downloader",
    },
    "pinterest-video-downloader": {
        "title": "Pinterest Video Downloader Free Online - ReelPanda",
        "description": "Download Pinterest videos and video pins free online in HD. No watermark, no login. Save any Pinterest video directly to your device instantly.",
        "og_title": "Pinterest Video Downloader - ReelPanda",
        "og_desc": "Download Pinterest videos free in HD. No watermark, no login. Save any Pinterest pin video.",
        "tw_title": "Pinterest Video Downloader - ReelPanda",
        "tw_desc": "Download Pinterest videos free. HD quality, no watermark.",
        "h1": "Pinterest Video Downloader &mdash; Save Pinterest Videos in HD",
        "hero_sub": "Paste any Pinterest link below. Works with video pins and idea pins. Download in original HD quality with no watermark.",
        "placeholder": "Paste Pinterest video URL here...",
        "breadcrumb": "Pinterest Downloader",
    },
}

SEO_PAGE_ORDER = [
    "online-video-downloader",
    "youtube-downloader",
    "instagram-downloader",
    "pinterest-video-downloader",
    "facebook-video-downloader",
]


# ─────────────────────────────────────────────
# Redirect middleware — www→non-www, http→https, HSTS
# ─────────────────────────────────────────────
@app.middleware("http")
async def seo_redirect_middleware(request: Request, call_next):
    url = request.url
    host = url.hostname or ""

    # Redirect www.reelpanda.online → reelpanda.online
    if host.startswith("www."):
        canonical = url.replace(hostname=host.removeprefix("www."))
        return RedirectResponse(str(canonical), status_code=301)

    # Redirect HTTP → HTTPS (for Render or behind proxy)
    if url.scheme == "http" and not host.startswith("localhost") and not host.startswith("127.0.0.1"):
        canonical = url.replace(scheme="https")
        return RedirectResponse(str(canonical), status_code=301)

    response = await call_next(request)
    # Add HSTS header for HTTPS enforcement
    if url.scheme == "https" or os.getenv("RENDER_EXTERNAL_URL"):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    response.headers["Content-Language"] = "en"
    return response


# ─────────────────────────────────────────────
# Constants & helpers
# ─────────────────────────────────────────────
SPOOF_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Fetch-Dest": "video",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "cross-site",
}


def _make_headers_for_url(url: str) -> dict:
    """Return a copy of SPOOF_HEADERS with a Referer matching the target site."""
    headers = dict(SPOOF_HEADERS)
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
    except Exception:
        headers["Referer"] = "https://www.google.com/"
    return headers

# Compatibility aliases for callers/tests that predate the centralized
# validator. Both delegate to url_security, so there is exactly one allowlist.
def sanitize_url(raw: str) -> str:
    """Validate and normalize a source URL via the centralized validator."""
    return sanitize_source_url(raw)


def classify_url(url: str) -> str:
    """Return the validated platform for a source URL (instagram or twitter)."""
    return classify_source_platform(url)


def _is_supported_instagram_video_url(url: str) -> bool:
    """Return True for Instagram post, Reel, and legacy IGTV video permalinks."""
    try:
        normalized = sanitize_source_url(url)
    except SourceValidationError:
        return False
    if classify_source_platform(normalized) != "instagram":
        return False
    parsed = urllib.parse.urlsplit(normalized)
    return bool(
        re.fullmatch(r"/(?:reel|p|tv)/[A-Za-z0-9_-]+/?", parsed.path, re.IGNORECASE)
    )

YDL_OPTS_BASE: dict = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "noplaylist": False,
    "http_headers": SPOOF_HEADERS,
    "extractor_args": {
        "instagram": {"max_comments": ["0"]},
        "facebook": {},
        "youtube": {
            "skip": ["webpage"],
            "player_client": ["android,ios,tv_embedded,web_creator"],
        },
    },
}

# Browser impersonation: use curl-cffi to mimic Chrome's TLS fingerprint.
# This is the single most effective way to bypass bot detection on datacenter IPs
# without needing cookies. Only enabled if curl-cffi + yt-dlp support it.
if _IMPERSONATE_TARGET is not None:
    YDL_OPTS_BASE["impersonate"] = _IMPERSONATE_TARGET
    logger.info("[yt-dlp] Browser impersonation enabled (chrome)")
else:
    logger.info("[yt-dlp] Browser impersonation not available — curl-cffi may be missing")

# Apply cookies to bypass age restrictions and bot detection
if os.path.exists("cookies.txt"):
    YDL_OPTS_BASE["cookiefile"] = "cookies.txt"

# Apply proxy if configured via environment variable (good for scaling)
_proxy = os.getenv("REELPANDA_PROXY")
if _proxy:
    YDL_OPTS_BASE["proxy"] = _proxy

# YouTube player client preference order retained for the internal retry path.
# YouTube source URLs are rejected by the allowlist before extraction.
_YT_PLAYER_CLIENTS = ["tv_embedded", "ios", "web_creator", "android"]


def guess_filename(url: str, content_type: Optional[str]) -> str:
    """Derive a safe filename from the URL or content-type."""
    parsed_path = urllib.parse.urlparse(url).path
    name = parsed_path.split("/")[-1].split("?")[0] or "media"
    if "." not in name and content_type:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip()) or ""
        name += ext
    return name or "download"


def ensure_media_extension(filename: str, url: str, content_type: str) -> str:
    """Append the extension advertised by a proxied media response when absent."""
    if os.path.splitext(filename)[1]:
        return filename
    normalized_type = content_type.split(";")[0].strip().lower()
    content_extension = "" if normalized_type == "application/octet-stream" else (
        mimetypes.guess_extension(normalized_type) or ""
    )
    source_extension = os.path.splitext(urllib.parse.urlsplit(url).path)[1]
    return f"{filename}{content_extension or source_extension}"


def _has_codec(value: Optional[str]) -> bool:
    """
    Return True only when yt-dlp positively identifies a codec.

    Instagram sometimes reports both vcodec and acodec as "unknown" for a
    video-only MP4. Treating "unknown" as present made ReelPanda mistake a
    silent source file for a muxed audio/video file.
    """
    return isinstance(value, str) and value.strip().lower() not in {
        "", "none", "unknown",
    }


def _format_number(fmt: dict, key: str) -> float:
    try:
        return float(fmt.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def _selected_video_has_audio(formats: list[dict], video_url: Optional[str]) -> Optional[bool]:
    """Return codec-backed audio status for the selected video URL, if known."""
    if not video_url:
        return None
    selected = next((fmt for fmt in formats or [] if isinstance(fmt, dict) and fmt.get("url") == video_url), None)
    if not selected:
        return None
    if _has_codec(selected.get("acodec")):
        return True
    if isinstance(selected.get("acodec"), str) and selected["acodec"].strip().lower() == "none":
        return False
    return None


def extract_best_formats(formats: list[dict]) -> tuple[Optional[str], Optional[str]]:
    """
    Select a video URL and, when needed, a separate audio URL.

    Prefer a compatible progressive combined format when it is within 360p of
    the best video-only option (720p remains the practical target). Never
    choose manifest/fragment formats for this direct-download selector.
    """
    if not formats:
        return None, None

    usable = [fmt for fmt in formats if isinstance(fmt, dict) and fmt.get("url")]
    if not usable:
        return None, None

    # DASH segment manifests are not directly usable media URLs. Keep normal
    # progressive HTTP formats, while excluding both yt-dlp's explicit DASH
    # protocol and fragment-based representations.
    usable = [
        fmt for fmt in usable
        if str(fmt.get("protocol") or "").lower() != "http_dash_segments"
        and not fmt.get("fragments")
    ]
    if not usable:
        return None, None

    # Prefer direct formats, but do not throw away all alternatives if the
    # extractor exposes only a manifest URL.
    direct = [
        fmt for fmt in usable
        if "m3u8" not in str(fmt.get("protocol", "")).lower()
        and ".m3u8" not in str(fmt.get("url", "")).lower()
    ]
    candidates = direct or usable

    video_only = [
        fmt for fmt in candidates
        if _has_codec(fmt.get("vcodec")) and not _has_codec(fmt.get("acodec"))
    ]
    audio_only = [
        fmt for fmt in candidates
        if _has_codec(fmt.get("acodec")) and not _has_codec(fmt.get("vcodec"))
    ]
    combined = [
        fmt for fmt in candidates
        if _has_codec(fmt.get("vcodec")) and _has_codec(fmt.get("acodec"))
        and str(fmt.get("ext") or urllib.parse.urlsplit(str(fmt.get("url"))).path.rsplit(".", 1)[-1]).lower() in {"mp4", "m4v"}
        and str(fmt.get("protocol") or "https").lower() in {"https", "http"}
    ]

    if combined:
        compatible_combined = [fmt for fmt in combined if
            str(fmt.get("vcodec") or "").lower().startswith(("avc1", "avc3", "h264"))
            and str(fmt.get("acodec") or "").lower().startswith(("mp4a", "aac"))
        ]
        best_combined = max(compatible_combined, key=lambda fmt: (
            _format_number(fmt, "height"), _format_number(fmt, "fps"),
            _format_number(fmt, "tbr"),
            _format_number(fmt, "filesize") or _format_number(fmt, "filesize_approx"),
        )) if compatible_combined else None
        best_video = max(video_only, key=lambda fmt: (
            _format_number(fmt, "height"), _format_number(fmt, "fps"),
            _format_number(fmt, "tbr"),
        )) if video_only else None
        combined_height = _format_number(best_combined, "height") if best_combined else 0
        # Don't trade away a substantial amount of resolution to avoid a merge.
        if best_combined and (
            not best_video
            or (combined_height >= 720 and _format_number(best_video, "height") - combined_height <= 360)
        ):
            return best_combined["url"], None

    if video_only and audio_only:
        best_video = max(
            video_only,
            key=lambda fmt: (
                _format_number(fmt, "height"),
                _format_number(fmt, "fps"),
                _format_number(fmt, "tbr"),
                _format_number(fmt, "filesize") or _format_number(fmt, "filesize_approx"),
            ),
        )
        best_audio = max(
            audio_only,
            key=lambda fmt: (
                _format_number(fmt, "abr"),
                _format_number(fmt, "asr"),
                _format_number(fmt, "tbr"),
                _format_number(fmt, "filesize") or _format_number(fmt, "filesize_approx"),
            ),
        )
        return best_video["url"], best_audio["url"]

    if combined:
        best = max(
            combined,
            key=lambda fmt: (
                _format_number(fmt, "height"),
                _format_number(fmt, "fps"),
                _format_number(fmt, "tbr"),
                _format_number(fmt, "filesize") or _format_number(fmt, "filesize_approx"),
            ),
        )
        return best["url"], None

    if video_only:
        best = max(
            video_only,
            key=lambda fmt: (
                _format_number(fmt, "height"),
                _format_number(fmt, "fps"),
                _format_number(fmt, "tbr"),
                _format_number(fmt, "filesize") or _format_number(fmt, "filesize_approx"),
            ),
        )
        return best["url"], None

    # Audio-only and unusual extractor formats retain the previous fallback
    # behavior rather than making the entire post disappear.
    best = max(candidates, key=lambda fmt: _format_number(fmt, "tbr"))
    return best["url"], None


def _flatten_entries(info: dict) -> list[dict]:
    """
    Recursively collect all leaf entries from a yt-dlp info dict.
    yt-dlp sometimes nests entries (e.g. Instagram profile → posts → slides).
    Returns a flat list of dicts that each represent one media asset.
    """
    if "entries" in info:
        entries = info.get("entries") or []
        leaves = []
        for entry in entries:
            if not entry:
                continue
            leaves.extend(_flatten_entries(entry))
        return leaves
    
    # This node is a leaf (no entries array)
    return [info]


# ─────────────────────────────────────────────
# Schemas
# ─────────────────────────────────────────────
class FetchRequest(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        try:
            return sanitize_url(v)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc


class PrefetchRequest(BaseModel):
    """
    Only the original Instagram permalink and media index are accepted.

    Arbitrary CDN media URLs, filesystem paths, and platform names are
    deliberately not part of this API. The frontend decides whether the
    metadata warrants the yt-dlp fallback; the backend independently validates
    the permalink shape before scheduling work.
    """

    source_url: str
    media_index: int = Field(0, ge=0, le=100)

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, v: str) -> str:
        try:
            return sanitize_url(v)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc


class MediaItem(BaseModel):
    type: str          # "image" | "video"
    url: str
    thumbnail: Optional[str] = None
    title: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration: Optional[float] = None
    original_index: Optional[int] = None
    # Present when the extractor exposes separate video-only and audio-only streams.
    audio_url: Optional[str] = None
    # None means the extractor did not report enough codec information.
    has_audio: Optional[bool] = None


class FetchResponse(BaseModel):
    platform: str
    title: Optional[str]
    thumbnail: Optional[str]
    media: list[MediaItem]


# ─────────────────────────────────────────────
# Info extraction helpers
# ─────────────────────────────────────────────
def _has_video_formats(formats: list[dict]) -> bool:
    """Check if any format in the list has a video codec."""
    return any(
        f.get("vcodec") not in (None, "none", "") and f.get("url")
        for f in formats
    )


def _build_media_item_from_entry(entry: dict) -> MediaItem:
    """
    Convert a single yt-dlp info dict into a MediaItem.
    Tries multiple strategies to locate a usable media URL:
      1. formats[]          – standard video with quality options
      2. requested_formats[]– yt-dlp pre-selected best formats
      3. url                – direct media URL (images, simple videos)
      4. thumbnails[]       – last-resort image fallback
    """
    media_type = "image"
    media_url: Optional[str] = None
    media_audio_url: Optional[str] = None
    media_has_audio: Optional[bool] = None

    # ── Strategy 1: formats array (most videos) ──────────────
    if entry.get("formats"):
        if _has_video_formats(entry["formats"]):
            media_type = "video"
        elif any(f.get("acodec") not in (None, "none", "") for f in entry["formats"] if f.get("url")):
            media_type = "video"
        media_url, media_audio_url = extract_best_formats(entry["formats"])
        media_has_audio = _selected_video_has_audio(entry["formats"], media_url)

    # ── Strategy 2: requested_formats (yt-dlp best-pick) ─────
    # A previous strategy may have selected a video-only URL. Still inspect
    # requested_formats so we can fill in a missing companion audio stream.
    if entry.get("requested_formats") and (not media_url or not media_audio_url):
        if _has_video_formats(entry["requested_formats"]) or any(
            f.get("acodec") not in (None, "none", "") for f in entry["requested_formats"] if f.get("url")
        ):
            media_type = "video"
        requested_url, requested_audio_url = extract_best_formats(entry["requested_formats"])
        requested_has_audio = _selected_video_has_audio(entry["requested_formats"], requested_url)
        if not media_url:
            media_url = requested_url
            media_has_audio = requested_has_audio
        if not media_audio_url:
            media_audio_url = requested_audio_url

    # ── Strategy 3: direct url field ─────────────────────────
    if not media_url and entry.get("url"):
        media_url = entry["url"]
        if entry.get("duration") or entry.get("vcodec") not in (None, "none", ""):
            media_type = "video"
        else:
            media_type = "image"

    # ── Strategy 4: thumbnails array ─────────────────────────
    if not media_url:
        thumbs = entry.get("thumbnails") or []
        valid = [t for t in thumbs if t.get("url")]
        if valid:
            best_thumb = max(valid, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
            media_url = best_thumb["url"]
            media_type = "image"

    # ── Strategy 5: thumbnail string ─────────────────────────
    if not media_url and entry.get("thumbnail"):
        media_url = entry["thumbnail"]
        media_type = "image"

    if not media_url:
        raise ValueError("No usable URL found in entry.")

    if media_type == "image" and re.search(r'\.(mp4|webm|mkv|avi|mov|flv|wmv|3gp|m4v|ts)([/?#&]|$)', media_url, re.I):
        media_type = "video"

    return MediaItem(
        type=media_type,
        url=media_url,
        thumbnail=entry.get("thumbnail") or (entry.get("thumbnails") or [{}])[-1].get("url"),
        title=entry.get("title") or entry.get("description"),
        width=entry.get("width"),
        height=entry.get("height"),
        duration=entry.get("duration"),
        audio_url=media_audio_url,
        has_audio=media_has_audio,
    )


def _flatten_indexed_entries(info: dict) -> list[tuple[int, dict]]:
    """Flatten playlist leaves while retaining their original playlist position."""
    indexed: list[tuple[int, dict]] = []
    next_index = 0

    def visit(node: dict) -> None:
        nonlocal next_index
        if "entries" in node:
            for child in node.get("entries") or []:
                if isinstance(child, dict) and "entries" in child:
                    visit(child)
                else:
                    index = next_index
                    next_index += 1
                    if isinstance(child, dict):
                        indexed.append((index, child))
            return
        index = next_index
        next_index += 1
        indexed.append((index, node))

    visit(info)
    return indexed


def run_yt_dlp(url: str) -> dict:
    """
    Run yt-dlp extraction and return raw info dict.

    The source URL is validated here as defense in depth even though every API
    route validates it first. YouTube's retry path is retained for historical
    compatibility, but YouTube source URLs can no longer reach this function.
    """
    platform = classify_source_platform(url)
    opts = dict(YDL_OPTS_BASE)
    # Deep-copy extractor_args so mutations don't bleed between calls
    opts["extractor_args"] = {
        k: dict(v) for k, v in YDL_OPTS_BASE.get("extractor_args", {}).items()
    }

    is_instagram = platform == "instagram"
    is_youtube = platform == "youtube"  # never true under the source allowlist

    if is_instagram:
        # Let yt-dlp's Instagram extractor manage its own headers. Binding
        # requests to IPv4 can make Instagram expose the separate DASH audio
        # format that is missing on some IPv6 paths.
        opts.pop("http_headers", None)
        # Keep yt-dlp's browser impersonation enabled. Its current logged-out
        # Instagram extractor only runs the Polaris GraphQL request when
        # impersonation is available; removing this option disables the
        # DASH-manifest path that can expose separate audio.
        opts["extractor_args"].pop("instagram", None)
        opts["source_address"] = "0.0.0.0"
    else:
        # Set dynamic Referer header matching the target site
        opts["http_headers"] = _make_headers_for_url(url)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return info or {}
    except yt_dlp.utils.DownloadError as exc:
        err_str = str(exc)

        # If IPv4 cannot reach the source on this host, retry once using the
        # system's default address selection rather than failing extraction.
        if is_instagram and opts.get("source_address"):
            fallback_opts = dict(opts)
            fallback_opts.pop("source_address", None)
            try:
                with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                return info or {}
            except yt_dlp.utils.YoutubeDLError:
                pass

        # ── YouTube retry with individual clients ──────────────────────
        if not is_youtube or "player response" not in err_str.lower():
            raise

        last_exc = exc
        for client in _YT_PLAYER_CLIENTS:
            retry_opts = dict(opts)
            retry_opts["extractor_args"] = {
                **opts["extractor_args"],
                "youtube": {"player_client": [client], "skip": ["hls", "dash"]},
            }
            try:
                with yt_dlp.YoutubeDL(retry_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                if info:
                    return info
            except yt_dlp.utils.DownloadError as retry_exc:
                last_exc = retry_exc
                continue

        # All clients exhausted
        raise last_exc
    except yt_dlp.utils.YoutubeDLError:
        # Instagram's current logged-out extractor requires impersonation to
        # reach its Polaris GraphQL/DASH path. Do not silently retry it without
        # that capability after a non-DownloadError exception.
        if is_instagram:
            raise
        opts.pop("impersonate", None)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return info or {}


# ─────────────────────────────────────────────
# Shared Instagram preparation + speculative prefetch manager
# ─────────────────────────────────────────────
def _prepare_instagram_video(
    source_url: str,
    media_index: int,
    temp_root: str,
    *,
    max_bytes: Optional[int] = None,
    cancel_event=None,
    stage_callback=None,
    ffprobe_path: Optional[str] = None,
) -> PreparedVideo:
    """Bind the shared pipeline to this process's yt-dlp configuration."""
    return prepare_instagram_video(
        source_url,
        media_index,
        temp_root,
        ydl_opts_base=YDL_OPTS_BASE,
        ffprobe_path=ffprobe_path,
        max_bytes=max_bytes,
        cancel_event=cancel_event,
        stage_callback=stage_callback,
    )


prefetch_manager = PrefetchManager(
    _prepare_instagram_video,
    settings=PrefetchSettings.from_env(),
)


class _UserDownloadTurn:
    """
    Owns one user-download priority notification for a single route invocation.

    ``begin()`` is idempotent. A streaming response calls ``hand_to_background``
    so its route-level ``finally`` block does not release early; the response
    background task then calls ``release()``. Every error path calls ``end()``
    so the priority count is always released exactly once. Failures here are
    logged but never allowed to break a download.
    """

    def __init__(self, media_id: Optional[str] = None) -> None:
        self._media_id = media_id
        self._owned = False
        self._handed_off = False

    def begin(self) -> None:
        if self._owned or self._handed_off:
            return
        try:
            prefetch_manager.user_download_started(self._media_id)
        except Exception:  # noqa: BLE001 - priority is best effort
            logger.warning("[prefetch] could not start user-download priority", exc_info=True)
            return
        self._owned = True

    def hand_to_background(self) -> None:
        # Ownership moves to the response background task. Keep ``_owned`` set
        # so that the task can release the count once the body has streamed.
        self._handed_off = True

    def end(self) -> None:
        """Release on a synchronous error path, unless the body was handed off."""
        if self._handed_off:
            return
        self._release()

    def release(self) -> None:
        """Release from the response background task; safe to call repeatedly."""
        self._handed_off = False
        self._release()

    def _release(self) -> None:
        if not self._owned:
            return
        self._owned = False
        try:
            prefetch_manager.user_download_finished()
        except Exception:  # noqa: BLE001 - priority is best effort
            logger.warning("[prefetch] could not finish user-download priority", exc_info=True)


@app.on_event("startup")
async def start_prefetch_manager() -> None:
    await prefetch_manager.startup()


@app.on_event("shutdown")
async def stop_prefetch_manager() -> None:
    await prefetch_manager.shutdown()


# ─────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
@app.post("/api/fetch-info", response_model=FetchResponse)
async def fetch_info(payload: FetchRequest):
    """
    Parse a URL and return structured media metadata.
    Handles Instagram and Twitter/X source URLs only.
    """
    url = payload.url
    try:
        platform = classify_source_platform(url)
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    request_started = time.perf_counter()
    try:
        extraction_started = time.perf_counter()
        info = await asyncio.to_thread(run_yt_dlp, url)
        logger.info("[media] stage=metadata_extraction duration_ms=%.1f platform=%s", (time.perf_counter() - extraction_started) * 1000, platform)
    except yt_dlp.utils.DownloadError as exc:
        detail = str(exc).lower()

        # ── All messages here are plain English, user-facing — no dev jargon ──

        # Login / private content → try Hydra fallback first (for Instagram)
        # "logged" matches "logged-in" / "logged in"
        # "empty media" matches "instagram sent an empty media response"
        if any(kw in detail for kw in [
            "private", "login", "logged", "sign in", "sign-in",
            "authentication", "cookies", "account", "members only",
            "empty media",
        ]):
            info = {}  # let the empty-results path trigger Hydra for Instagram

        elif any(kw in detail for kw in ["player response", "playerresponse", "nsig"]):
            info = {}  # fall through to Hydra fallback (Invidious/Cobalt)

        elif any(kw in detail for kw in ["geo", "not available in your country", "region"]):
            raise HTTPException(status_code=451, detail={
                "code": "geo_blocked",
                "message": "This video isn't available in your region.",
                "hint": "The uploader has restricted this content to certain countries.",
            })

        elif any(kw in detail for kw in ["copyright", "removed", "has been terminated", "account has been"]):
            raise HTTPException(status_code=410, detail={
                "code": "removed",
                "message": "This video has been removed or taken down.",
                "hint": "The content may have been deleted by the uploader or removed for policy reasons.",
            })

        elif "age" in detail and any(kw in detail for kw in ["restrict", "gate", "confirm"]):
            raise HTTPException(status_code=403, detail={
                "code": "age_restricted",
                "message": "This video is age-restricted and can't be downloaded without a login.",
                "hint": "Age-gated content requires an account to access.",
            })

        elif "drm" in detail or "widevine" in detail or "encrypted" in detail:
            raise HTTPException(status_code=403, detail={
                "code": "drm",
                "message": "This video is DRM-protected and can't be downloaded.",
                "hint": "DRM-protected videos (like Netflix, Disney+) are encrypted and can't be saved.",
            })

        elif any(kw in detail for kw in ["premium", "subscription", "paid", "paywalled"]):
            raise HTTPException(status_code=403, detail={
                "code": "premium",
                "message": "This content is behind a paywall or requires a paid subscription.",
                "hint": "Only free, publicly accessible content can be downloaded.",
            })

        elif any(kw in detail for kw in ["404", "not found", "video unavailable", "no video", "deleted"]):
            raise HTTPException(status_code=404, detail={
                "code": "not_found",
                "message": "We couldn't find that video. It may have been deleted.",
                "hint": "Double-check the link — the post or video may no longer exist.",
            })

        elif any(kw in detail for kw in [
            "unsupported url", "no suitable", "unable to extract", "extractor"
        ]):
            raise HTTPException(status_code=400, detail={
                "code": "unsupported",
                "message": "This link or website isn't supported yet.",
                "hint": "Make sure the link points directly to a video or photo post, not a profile page or home feed.",
            })

        elif any(kw in detail for kw in ["captcha", "bot check", "robot", "challenge"]):
            raise HTTPException(status_code=503, detail={
                "code": "captcha",
                "message": "The website is blocking automated requests right now.",
                "hint": "Try again in a few minutes — the block is usually temporary.",
            })

        elif any(kw in detail for kw in ["429", "too many requests", "rate limit", "ratelimit"]):
            raise HTTPException(status_code=429, detail={
                "code": "rate_limited",
                "message": "Too many requests — the website is throttling us.",
                "hint": "Wait a minute and try again.",
            })

        elif any(kw in detail for kw in [
            "timeout", "timed out", "connection aborted", "connection reset",
            "network", "unreachable", "ssl", "certificate"
        ]):
            raise HTTPException(status_code=503, detail={
                "code": "network_error",
                "message": "Couldn't connect to the website.",
                "hint": "The site may be down, slow, or blocking our server. Try again shortly.",
            })

        elif any(kw in detail for kw in ["live", "is live", "livestream"]):
            raise HTTPException(status_code=400, detail={
                "code": "live_stream",
                "message": "Live streams can't be downloaded while they're airing.",
                "hint": "Wait until the stream ends and a replay is available, then try again.",
            })

        else:
            # Generic — do NOT expose the raw yt-dlp message
            raise HTTPException(status_code=422, detail={
                "code": "extraction_failed",
                "message": "Couldn't extract media from this link.",
                "hint": "Make sure the link points to a public video or photo post and try again.",
            })

    except HTTPException:
        raise  # re-raise our own structured errors unchanged
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        logger.error("Unhandled exception in fetch_info: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail={
            "code": "server_error",
            "message": "Something went wrong on our end.",
            "hint": "Please try again in a moment.",
        })

    # ── Flatten nested entries (handles carousels, playlists, nested posts)
    try:
        media_items: list[MediaItem] = []

        if info:
            leaves = _flatten_indexed_entries(info)
            last_exc: Optional[Exception] = None

            for original_index, leaf in leaves:
                try:
                    item = _build_media_item_from_entry(leaf)
                    item.original_index = original_index
                    media_items.append(item)
                except Exception as exc:
                    last_exc = exc
                    continue  # skip unparseable entries gracefully

            # If we got zero items and there was only one leaf, surface a clean error
            if not media_items and last_exc is not None and len(leaves) == 1:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "extraction_failed",
                        "message": "Found the post but couldn't extract any downloadable media.",
                        "hint": "The post may contain only text, a live stream, or a format we can't download yet.",
                    },
                )

        if not media_items:
            # ── Hydra Fallback Network ──
            # Try third-party scrapers for ALL platforms, not just Instagram.
            # This is critical on datacenter IPs (like Render) where platforms
            # aggressively block direct yt-dlp requests.
            from scrapers import hydra_fetch
            hydra_items = await hydra_fetch(url, platform=platform)
            if hydra_items:
                # Convert dicts to MediaItems
                media_objects = [MediaItem(**i) for i in hydra_items]
                return FetchResponse(
                    platform=platform,
                    title=media_objects[0].title or "Media",
                    thumbnail=media_objects[0].thumbnail,
                    media=media_objects,
                )

            if platform == "instagram":
                raise HTTPException(
                    status_code=404,
                    detail={
                        "code": "no_media",
                        "message": "We couldn't retrieve this Instagram post.",
                        "hint": "The post may be private or unavailable, or Instagram may be temporarily restricting automated access. Check that it is public and try again later.",
                    },
                )

            raise HTTPException(
                status_code=404,
                detail={
                    "code": "no_media",
                    "message": "No downloadable media was found in this post.",
                    "hint": "The post might be private, contain only text, or be from a section we can't access yet.",
                },
            )

        logger.info("[media] stage=fetch_info_total duration_ms=%.1f platform=%s", (time.perf_counter() - request_started) * 1000, platform)
        return FetchResponse(
            platform=platform,
            title=info.get("title") or info.get("description"),
            thumbnail=info.get("thumbnail"),
            media=media_items,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Unhandled exception in fetch_info (processing): %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail={
            "code": "server_error",
            "message": "Something went wrong on our end.",
            "hint": "Please try again in a moment.",
        })


@app.post("/api/prefetch")
async def prefetch_instagram(payload: PrefetchRequest):
    """
    Best-effort speculative prefetch for one individual Instagram video.

    The endpoint returns promptly; it never waits for the download. Client
    input is limited to a sanitized Instagram permalink and media index, and
    unsupported platforms or malformed permalinks are rejected before any
    background work is scheduled.
    """
    try:
        platform = classify_source_platform(payload.source_url)
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if platform != "instagram" or not _is_supported_instagram_video_url(payload.source_url):
        raise HTTPException(
            status_code=400,
            detail="Only individual Instagram video posts, Reels, and IGTV links can be prefetched.",
        )

    if not prefetch_manager.settings.enabled:
        logger.info("[prefetch] skipped reason=disabled media_index=%d", payload.media_index)
        return JSONResponse({"status": "skipped", "reason": "disabled"}, status_code=200)

    if not shutil.which("ffprobe"):
        logger.info("[prefetch] skipped reason=ffprobe_unavailable media_index=%d", payload.media_index)
        return JSONResponse({"status": "skipped", "reason": "verification_unavailable"}, status_code=200)

    try:
        decision = await prefetch_manager.request_prefetch(
            source_url=payload.source_url,
            media_index=payload.media_index,
        )
    except Exception as exc:  # noqa: BLE001 - prefetch must never 500 the frontend
        logger.error("[prefetch] scheduling failed: %s", exc, exc_info=True)
        return JSONResponse({"status": "skipped", "reason": "internal_error"}, status_code=200)

    if decision.status == "scheduled":
        return JSONResponse({"status": "scheduled"}, status_code=202)
    if decision.status == "existing":
        return JSONResponse({"status": "existing"}, status_code=200)

    logger.info(
        "[prefetch] request skipped reason=%s media_index=%d",
        decision.reason,
        payload.media_index,
    )
    return JSONResponse(
        {"status": "skipped", "reason": decision.reason or "unavailable"},
        status_code=200,
    )


async def _release_prefetched_job(job, turn: "_UserDownloadTurn") -> None:
    """Response background hook: release the reader lease, then the turn."""
    try:
        await prefetch_manager.release(job)
    finally:
        turn.release()


async def _finish_fallback_download(turn: "_UserDownloadTurn", temp_root: str) -> None:
    """Response background hook for a normal (non-prefetched) download."""
    turn.release()
    await asyncio.to_thread(shutil.rmtree, temp_root, ignore_errors=True)


def _finish_merge_download(turn: "_UserDownloadTurn", temp_dir: str) -> None:
    """Response background hook for an FFmpeg merge download."""
    turn.release()
    shutil.rmtree(temp_dir, ignore_errors=True)


async def _resolve_media_redirects(
    media_url: str, platform: str, headers: dict[str, str]
) -> str:
    """
    Resolve remote media redirects before FFmpeg sees the URL.

    FFmpeg is then invoked with redirects disabled, so every destination in the
    chain has already passed the same platform CDN allowlist as the proxy route.
    """
    client = httpx.AsyncClient(
        follow_redirects=False, timeout=httpx.Timeout(30.0, read=30.0)
    )
    response = None
    try:
        current_url = media_url
        visited: set[str] = set()
        for _ in range(6):
            if current_url in visited:
                raise HTTPException(status_code=502, detail="Media server redirect loop.")
            visited.add(current_url)
            try:
                current_url = validate_media_url(current_url, platform)
            except MediaValidationError as exc:
                raise HTTPException(
                    status_code=400, detail="Media redirect host is not supported."
                ) from exc

            request = client.build_request(
                "GET",
                current_url,
                headers={**headers, "Range": "bytes=0-0"},
            )
            response = await client.send(request, stream=True)
            if response.status_code not in {301, 302, 303, 307, 308}:
                return current_url

            location = response.headers.get("location")
            await response.aclose()
            response = None
            try:
                current_url = validate_media_redirect(
                    current_url, location or "", platform
                )
            except MediaValidationError as exc:
                raise HTTPException(
                    status_code=400, detail="Media redirect host is not supported."
                ) from exc

        raise HTTPException(status_code=502, detail="Media server redirected too many times.")
    except HTTPException:
        raise
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="Failed to reach media server.") from exc
    finally:
        if response is not None:
            await response.aclose()
        await client.aclose()


@app.get("/api/download-instagram")
async def download_instagram(
    source_url: str = Query(..., description="Original Instagram post, Reel, or IGTV URL"),
    filename: Optional[str] = Query(None, description="MP4 download filename"),
    media_index: int = Query(0, ge=0, le=100, description="Zero-based media position for Instagram carousels"),
):
    """
    Download an Instagram video post, Reel, or IGTV item through the shared
    yt-dlp preparation pipeline.

    A matching ready prefetch is served immediately. A matching running
    prefetch is awaited rather than starting a second yt-dlp process. Any
    miss, failure, expiry, or a request that reaches a different backend falls
    through to the normal pipeline exactly as before.
    """
    try:
        normalized_url = sanitize_source_url(source_url)
        platform = classify_source_platform(normalized_url)
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if platform != "instagram":
        raise HTTPException(status_code=400, detail="Only Instagram URLs are accepted by this download route.")
    if not _is_supported_instagram_video_url(normalized_url):
        raise HTTPException(
            status_code=400,
            detail="This audio-preserving download route supports Instagram video posts, Reels, and IGTV links.",
        )

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise HTTPException(
            status_code=503,
            detail="Audio verification is unavailable because FFprobe is not installed on this server.",
        )

    output_name = os.path.basename(filename or "reelpanda_instagram_reel.mp4").strip()
    output_name = re.sub(r"[^A-Za-z0-9._ -]", "_", output_name)
    if not output_name.lower().endswith(".mp4"):
        output_name = f"{os.path.splitext(output_name)[0]}.mp4"

    request_started = time.perf_counter()
    media_id = prefetch_manager.media_id(normalized_url, media_index)
    turn = _UserDownloadTurn(media_id)

    def prefetched_response(job) -> FileResponse:
        logger.info(
            "[prefetch] cached file served job=%s media_index=%d wait_ms=%.1f size_bytes=%d",
            job.short_id,
            media_index,
            (time.perf_counter() - request_started) * 1000,
            job.file_size,
        )
        return FileResponse(
            job.video_path,
            media_type=mimetypes.guess_type(job.video_path)[0] or "video/mp4",
            filename=output_name,
            headers={"X-ReelPanda-Audio-Available": "true" if job.has_audio else "false"},
            background=BackgroundTask(_release_prefetched_job, job, turn),
        )

    try:
        # ── Case A: a verified prefetched file is ready on this process ──
        try:
            ready_job = prefetch_manager.try_acquire_ready(media_id)
        except Exception as exc:  # noqa: BLE001 - cache must never break downloads
            logger.warning("[prefetch] ready lookup failed; using normal pipeline: %s", exc)
            ready_job = None
        if ready_job is not None:
            turn.begin()
            response = prefetched_response(ready_job)
            turn.hand_to_background()
            return response

        # ── Case B: a matching prefetch is still running ──
        active_job = prefetch_manager.get_active_job(media_id)
        if active_job is not None:
            turn.begin()
            wait_started = time.perf_counter()
            logger.info(
                "[prefetch] download request waiting for running job job=%s media_index=%d",
                active_job.short_id,
                media_index,
            )
            await active_job.done.wait()
            wait_ms = (time.perf_counter() - wait_started) * 1000
            ready_job = None
            try:
                ready_job = prefetch_manager.try_acquire_ready(media_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[prefetch] post-wait lookup failed: %s", exc)
            if ready_job is not None:
                logger.info(
                    "[prefetch] job finished while waiting job=%s wait_ms=%.1f",
                    ready_job.short_id,
                    wait_ms,
                )
                response = prefetched_response(ready_job)
                turn.hand_to_background()
                return response
            logger.info(
                "[prefetch] cache miss after waiting job=%s wait_ms=%.1f; using normal pipeline",
                active_job.short_id,
                wait_ms,
            )

        # ── Cases C/D/E: no usable entry on this backend ──
        # Keep the user turn active so unrelated speculative work is paused.
        turn.begin()
        temp_root = tempfile.mkdtemp(prefix="reelpanda-instagram-")
        try:
            result = await asyncio.to_thread(
                _prepare_instagram_video,
                normalized_url,
                media_index,
                temp_root,
                ffprobe_path=ffprobe,
            )
        except InstagramDownloadError as exc:
            shutil.rmtree(temp_root, ignore_errors=True)
            logger.info(
                "[prefetch] normal download pipeline used as fallback reason=%s duration_ms=%.1f",
                exc.__class__.__name__,
                (time.perf_counter() - request_started) * 1000,
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception:
            shutil.rmtree(temp_root, ignore_errors=True)
            raise

        response = FileResponse(
            result.path,
            media_type=mimetypes.guess_type(result.path)[0] or "video/mp4",
            filename=output_name,
            headers={"X-ReelPanda-Audio-Available": "true" if result.has_audio else "false"},
            background=BackgroundTask(_finish_fallback_download, turn, temp_root),
        )
        turn.hand_to_background()
        return response

    except HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("Instagram download pipeline failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Instagram video processing failed unexpectedly.")
    finally:
        turn.end()


@app.get("/api/download-merge")
async def download_merge(
    video_url: str = Query(..., description="Direct video-only media URL"),
    audio_url: str = Query(..., description="Direct audio-only media URL"),
    source_url: str = Query(..., description="Original validated source URL"),
    filename: Optional[str] = Query(None, description="MP4 download filename"),
    media_index: int = Query(0, ge=0, le=100, description="Zero-based Instagram carousel position for fallback"),
):
    """
    Mux separate source streams into one MP4 with FFmpeg.

    Both media URLs must belong to the CDN allowlist for the platform of the
    validated source URL. FFmpeg never receives a browser-controlled host that
    has not passed that check.
    """
    try:
        platform = classify_source_platform(source_url)
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        video_url = validate_media_url(video_url, platform)
        audio_url = validate_media_url(audio_url, platform)
    except MediaValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(
            status_code=503,
            detail="Audio merging is unavailable because FFmpeg is not installed on this server.",
        )

    output_name = os.path.basename(filename or "reelpanda_video.mp4").strip()
    output_name = re.sub(r"[^A-Za-z0-9._ -]", "_", output_name)
    if not output_name.lower().endswith(".mp4"):
        output_name = f"{os.path.splitext(output_name)[0]}.mp4"

    referer = PLATFORM_REFERERS[platform]
    preflight_headers = {
        **SPOOF_HEADERS,
        "Referer": referer,
        "Accept-Encoding": "identity",
    }

    # Resolve every redirect before FFmpeg runs. FFmpeg is then invoked with
    # -max_redirects 0, so it cannot follow a destination that was not checked
    # against the same platform CDN allowlist as the proxy route.
    video_url = await _resolve_media_redirects(video_url, platform, preflight_headers)
    audio_url = await _resolve_media_redirects(audio_url, platform, preflight_headers)

    # FFmpeg's HTTP input protocol accepts CRLF-delimited custom headers.
    request_headers = (
        f"User-Agent: {SPOOF_HEADERS['User-Agent']}\r\n"
        "Accept: */*\r\n"
        f"Accept-Language: {SPOOF_HEADERS['Accept-Language']}\r\n"
        f"Referer: {referer}\r\n"
    )

    temp_dir = tempfile.mkdtemp(prefix="reelpanda-merge-")
    output_path = os.path.join(temp_dir, "merged.mp4")
    max_output_bytes = int(os.getenv("MAX_MERGE_OUTPUT_BYTES", str(512 * 1024 * 1024)))

    # This route is only reached from the explicit merge download button, so a
    # validated request is a real user download. Apply priority before FFmpeg.
    turn = _UserDownloadTurn()
    turn.begin()

    base_command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-protocol_whitelist", "http,https,tcp,tls,crypto",
        "-max_redirects", "0",
        "-rw_timeout", "120000000",
        "-headers", request_headers,
        "-i", video_url,
        "-protocol_whitelist", "http,https,tcp,tls,crypto",
        "-max_redirects", "0",
        "-rw_timeout", "120000000",
        "-headers", request_headers,
        "-i", audio_url,
        "-map", "0:v:0",
        "-map", "1:a:0",
    ]

    def run_ffmpeg_merge() -> subprocess.CompletedProcess:
        # First attempt a lossless stream copy. If the source audio codec is
        # not MP4-compatible, retry with AAC while copying the video unchanged.
        lossless_command = [
            *base_command,
            "-c", "copy",
            "-movflags", "+faststart",
            "-fs", str(max_output_bytes),
            output_path,
        ]
        merge_started = time.perf_counter()
        result = subprocess.run(
            lossless_command,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if result.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
            logger.info("[download] strategy=audio_video_merge stage=ffmpeg_stream_copy duration_ms=%.1f", (time.perf_counter() - merge_started) * 1000)
            return result

        try:
            os.remove(output_path)
        except FileNotFoundError:
            pass

        compatible_command = [
            *base_command,
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-fs", str(max_output_bytes),
            output_path,
        ]
        result = subprocess.run(
            compatible_command,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        logger.info("[download] strategy=audio_video_merge stage=ffmpeg_copy_video_aac_audio duration_ms=%.1f", (time.perf_counter() - merge_started) * 1000)
        return result

    try:
        merge_started = time.perf_counter()
        result = await asyncio.to_thread(run_ffmpeg_merge)
        logger.info("[download] strategy=audio_video_merge stage=total duration_ms=%.1f", (time.perf_counter() - merge_started) * 1000)
        output_size = os.path.getsize(output_path) if os.path.isfile(output_path) else 0
        if output_size >= max_output_bytes:
            raise HTTPException(status_code=413, detail="The merged MP4 exceeds the configured output size limit.")
        if result.returncode != 0 or output_size == 0:
            # FFmpeg diagnostics may include signed input URLs; log status only.
            logger.error("FFmpeg merge failed (exit=%s)", result.returncode)
            if platform == "instagram" and _is_supported_instagram_video_url(source_url):
                fallback_params = urllib.parse.urlencode({
                    "source_url": source_url,
                    "filename": filename or output_name,
                    "media_index": media_index,
                })
                logger.info("[download] strategy=yt_dlp_fallback reason=merge_upstream_failure")
                shutil.rmtree(temp_dir, ignore_errors=True)
                # The redirected Instagram route takes its own turn.
                turn.end()
                return RedirectResponse(f"/api/download-instagram?{fallback_params}", status_code=307)
            raise HTTPException(
                status_code=502,
                detail="The video and audio streams were retrieved, but could not be combined into an MP4.",
            )

        response = FileResponse(
            output_path,
            media_type="video/mp4",
            filename=output_name,
            background=BackgroundTask(_finish_merge_download, turn, temp_dir),
        )
        turn.hand_to_background()
        return response

    except HTTPException:
        turn.end()
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        turn.end()
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Combining the audio and video streams took too long.")
    except Exception as exc:
        turn.end()
        shutil.rmtree(temp_dir, ignore_errors=True)
        logger.error("Unexpected audio merge failure: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Something went wrong while combining the audio and video streams.")


@app.get("/api/download-proxy")
async def download_proxy(
    request: Request,
    media_url: str = Query(..., description="Direct media URL to proxy-stream to client"),
    source_url: str = Query(..., description="Original validated source URL"),
    filename: Optional[str] = Query(None, description="Override filename for download"),
    download: bool = Query(False, description="Set only when the client explicitly downloads this media"),
):
    """
    Proxy-stream a remote media file to the client.
    Spoofs browser headers to bypass CORS, referer checks, and signed URL restrictions.
    Supports HTTP Range requests so video players can scrub and buffer correctly.

    The same endpoint serves the preview video element, so user-download
    priority is applied only when the request explicitly marks download intent.
    """
    try:
        platform = classify_source_platform(source_url)
    except SourceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        media_url = validate_media_url(media_url, platform)
    except MediaValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Preview playback (including Range requests) omits download intent and
    # must never cancel speculative work.
    turn = _UserDownloadTurn()

    referer = PLATFORM_REFERERS[platform]

    headers = {**SPOOF_HEADERS, "Referer": referer}
    # Avoid HTTPX transparently decoding a compressed media representation;
    # Content-Length and byte ranges must describe the exact bytes forwarded.
    headers["Accept-Encoding"] = "identity"
    
    # Forward the client's Range header to support video buffering/seeking
    client_range = request.headers.get("range")
    if client_range:
        headers["Range"] = client_range

    started = time.perf_counter()
    client = httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(30.0, read=120.0))
    response = None
    # Apply priority only for an explicit download, immediately before the
    # upstream request begins.
    if download:
        turn.begin()
    try:
        current_url = media_url
        visited: set[str] = set()
        # Allow at most five redirect hops and validate every destination
        # against the same platform CDN allowlist before requesting it.
        for _ in range(6):
            if current_url in visited:
                raise HTTPException(status_code=502, detail="Media server redirect loop.")
            visited.add(current_url)
            try:
                current_url = validate_media_url(current_url, platform)
            except MediaValidationError as exc:
                raise HTTPException(status_code=400, detail="Media redirect host is not supported.") from exc
            req = client.build_request("GET", current_url, headers=headers)
            response = await client.send(req, stream=True)
            if response.status_code not in {301, 302, 303, 307, 308}:
                break
            location = response.headers.get("location")
            await response.aclose()
            try:
                current_url = validate_media_redirect(current_url, location or "", platform)
            except MediaValidationError as exc:
                raise HTTPException(status_code=400, detail="Media redirect host is not supported.") from exc
        else:
            raise HTTPException(status_code=502, detail="Media server redirected too many times.")

        assert response is not None

        if response.status_code >= 400:
            await response.aclose()
            await client.aclose()
            if (
                response.status_code in {403, 404, 410, 416, 429, 500, 502, 503}
                and platform == "instagram"
                and _is_supported_instagram_video_url(source_url)
            ):
                fallback_params = urllib.parse.urlencode({"source_url": source_url, "filename": filename or "ReelPanda_Video.mp4"})
                logger.info("[download] strategy=yt_dlp_fallback reason=proxy_upstream_%d", response.status_code)
                # The redirected Instagram route takes its own turn.
                turn.end()
                return RedirectResponse(f"/api/download-instagram?{fallback_params}", status_code=307)
            raise HTTPException(
                status_code=response.status_code,
                detail=f"Remote server returned {response.status_code}.",
            )

        content_type = response.headers.get("content-type", "application/octet-stream")
        dl_filename = os.path.basename(filename or guess_filename(media_url, content_type))
        if filename:
            dl_filename = ensure_media_extension(dl_filename, media_url, content_type)
        dl_filename = re.sub(r'[\r\n"\\]', "_", dl_filename) or "download"

        async def streamer():
            first = True
            try:
                async for chunk in response.aiter_raw(chunk_size=65536):
                    if first:
                        first = False
                        logger.info("[download] strategy=direct_proxy first_byte_ms=%.1f", (time.perf_counter() - started) * 1000)
                    yield chunk
                logger.info("[download] strategy=direct_proxy total_ms=%.1f", (time.perf_counter() - started) * 1000)
            except (httpx.RequestError, asyncio.CancelledError):
                logger.warning("[download] strategy=direct_proxy stream_interrupted elapsed_ms=%.1f", (time.perf_counter() - started) * 1000)
                raise
            finally:
                await response.aclose()
                await client.aclose()

        # Pass through range and length headers for the browser video player
        resp_headers = {
            "Content-Disposition": f'attachment; filename="{dl_filename}"',
            "X-Content-Type-Options": "nosniff",
        }
        
        if "content-length" in response.headers:
            resp_headers["Content-Length"] = response.headers["content-length"]
        if response.headers.get("content-encoding"):
            resp_headers["Content-Encoding"] = response.headers["content-encoding"]
        if response.status_code == 206 and "content-range" in response.headers:
            resp_headers["Content-Range"] = response.headers["content-range"]
            resp_headers["Accept-Ranges"] = response.headers.get("accept-ranges", "bytes")
        elif response.status_code != 206:
            resp_headers.pop("Content-Length", None) if response.status_code in {301, 302, 303, 307, 308} else None
        if response.status_code == 206 and "content-range" not in response.headers:
            await response.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail="Media server returned an invalid range response.")

        result = StreamingResponse(
            streamer(),
            status_code=response.status_code,
            media_type=content_type,
            headers=resp_headers,
            background=BackgroundTask(turn.release),
        )
        turn.hand_to_background()
        return result

    except HTTPException:
        turn.end()
        if response is not None:
            await response.aclose()
        await client.aclose()
        raise
    except httpx.RequestError:
        turn.end()
        if response is not None:
            await response.aclose()
        await client.aclose()
        logger.warning("[download] strategy=direct_proxy upstream_error elapsed_ms=%.1f", (time.perf_counter() - started) * 1000)
        raise HTTPException(status_code=502, detail="Failed to reach media server.")
    except Exception:
        turn.end()
        if response is not None:
            await response.aclose()
        await client.aclose()
        raise


@app.api_route("/ping", methods=["GET", "HEAD"])
async def ping(request: Request):
    if request.method == "HEAD":
        return Response(status_code=200)

    return {
        "status": "pong",
        "ts": datetime.datetime.utcnow().isoformat() + "Z"
    }


@app.get("/health")
async def health():
    """Health-check endpoint (also referenced in render.yaml as healthCheckPath)."""
    return {
        "status": "ok",
        "service": "ReelPanda API",
        "last_self_ping": _last_ping.isoformat() + "Z" if _last_ping else None,
    }

 
# ─────────────────────────────────────────────
# Static frontend (served by Cloudflare Pages)
# ─────────────────────────────────────────────
