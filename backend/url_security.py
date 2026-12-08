"""
Centralized source and media URL validation.

Source URLs are restricted to Instagram and Twitter/X. Media URLs are checked
against platform-specific CDN allowlists, using parsed hostnames and exact (or
DNS-label-boundary suffix) matching only. String containment is never used to
decide whether a URL belongs to a platform.

These checks are security boundaries, not extractor hints. Callers must reject
a URL when validation raises; they must not continue with a best-effort parse.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import urllib.parse

logger = logging.getLogger("reelpanda")

# ─────────────────────────────────────────────
# Public errors
# ─────────────────────────────────────────────
class URLValidationError(ValueError):
    """Base class for a rejected user-controlled URL."""


class SourceValidationError(URLValidationError):
    """A submitted source URL is malformed or not an approved platform."""


class MediaValidationError(URLValidationError):
    """A media URL is malformed or not on the approved platform CDN."""


# ─────────────────────────────────────────────
# Allowlists
# ─────────────────────────────────────────────
# Exact hostname -> platform identity. There is deliberately no fallback.
SOURCE_HOSTS: dict[str, str] = {
    "instagram.com": "instagram",
    "www.instagram.com": "instagram",
    "x.com": "twitter",
    "www.x.com": "twitter",
    "twitter.com": "twitter",
    "www.twitter.com": "twitter",
    "mobile.twitter.com": "twitter",
}

# Platform-specific media CDN domain families. Suffixes are matched only on a
# DNS label boundary, so ``cdninstagram.com`` matches
# ``scontent.cdninstagram.com`` but not ``cdninstagram.com.attacker.example``.
#
# These lists reflect the hosts actually returned by the Instagram and
# Twitter/X extractors used by ReelPanda:
#   * Instagram media: scontent*.cdninstagram.com, *.fbcdn.net
#   * Twitter/X media: video.twimg.com, pbs.twimg.com (and other *.twimg.com)
MEDIA_SUFFIXES: dict[str, tuple[str, ...]] = {
    "instagram": ("cdninstagram.com", "fbcdn.net"),
    "twitter": ("twimg.com",),
}

# Referer used for outbound media requests, keyed by validated platform.
PLATFORM_REFERERS: dict[str, str] = {
    "instagram": "https://www.instagram.com/",
    "twitter": "https://x.com/",
}

_ALLOWED_PORTS = {None, 443}
_MAX_HOST_LENGTH = 253
_HOST_RE = re.compile(r"^[a-z0-9.-]+$")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_INSTAGRAM_REELS_RE = re.compile(r"^/reels(?=/|$)", re.IGNORECASE)


# ─────────────────────────────────────────────
# Parsing helpers
# ─────────────────────────────────────────────
def _preprocess(raw: str, error_cls: type[URLValidationError]) -> str:
    """Reject ambiguous input and return the stripped value."""
    if not isinstance(raw, str):
        raise error_cls("URL must be a string.")
    value = raw.strip()
    if not value:
        raise error_cls("A URL is required.")
    for char in value:
        if char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F:
            raise error_cls("URL contains whitespace or control characters.")
    if "\\" in value:
        raise error_cls("URL contains an invalid backslash.")
    return value


def _normalize_hostname(host: str, error_cls: type[URLValidationError]) -> str:
    """Lowercase and validate a hostname; reject IPs and odd encodings."""
    if not host or not host.isascii():
        raise error_cls("URL hostname is invalid.")
    host = host.lower()
    if host.endswith("."):
        raise error_cls("URL hostname must not end with a dot.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise error_cls("IP address destinations are not supported.")
    if len(host) > _MAX_HOST_LENGTH or "." not in host:
        raise error_cls("URL hostname is invalid.")
    if not _HOST_RE.fullmatch(host):
        raise error_cls("URL hostname contains invalid characters.")
    for label in host.split("."):
        if not label or len(label) > 63 or not _LABEL_RE.fullmatch(label):
            raise error_cls("URL hostname has an invalid DNS label.")
    return host


def _parse_https(
    raw: str, error_cls: type[URLValidationError]
) -> tuple[urllib.parse.SplitResult, str, int | None]:
    """
    Parse a URL, require HTTPS, reject credentials/ports, and validate host.

    Scheme-less input keeps the existing user-facing convenience of pasting a
    bare domain, but it is normalized to HTTPS. HTTP and every other scheme are
    rejected rather than upgraded silently.
    """
    value = _preprocess(raw, error_cls)

    # Protocol-relative URLs are ambiguous and not part of the product's input
    # contract. Reject them before scheme normalization.
    if value.startswith("//"):
        raise error_cls("Protocol-relative URLs are not supported.")

    if "://" not in value:
        value = "https://" + value

    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise error_cls("URL is malformed.") from exc

    if parsed.scheme.lower() != "https":
        raise error_cls("Only HTTPS URLs are supported.")
    if not parsed.netloc:
        raise error_cls("URL must include a hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise error_cls("URLs with embedded credentials are not supported.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise error_cls("URL has an invalid port.") from exc
    if port not in _ALLOWED_PORTS:
        raise error_cls("URLs may only use the default HTTPS port.")

    host = _normalize_hostname(parsed.hostname or "", error_cls)
    return parsed, host, port


def _rebuild(parsed: urllib.parse.SplitResult, host: str, port: int | None) -> str:
    """Return a stable HTTPS URL with lowercased host and no fragment."""
    netloc = host if port in (None, 443) else f"{host}:{port}"
    return urllib.parse.urlunsplit(
        ("https", netloc, parsed.path, parsed.query, "")
    )


def _host_matches_suffix(host: str, suffixes: tuple[str, ...]) -> bool:
    return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


# ─────────────────────────────────────────────
# Source URL validation
# ─────────────────────────────────────────────
def sanitize_source_url(raw: str) -> str:
    """
    Validate and normalize a user-submitted source URL.

    Returns a canonical HTTPS URL for Instagram or Twitter/X. Raises
    :class:`SourceValidationError` for every other destination.
    """
    try:
        parsed, host, port = _parse_https(raw, SourceValidationError)
        platform = SOURCE_HOSTS.get(host)
        if platform is None:
            raise SourceValidationError(
                "Only Instagram and Twitter/X links are supported."
            )

        # Instagram links are commonly shared with /reels/; yt-dlp's extractor
        # expects the singular path. Preserve the existing canonicalization.
        if platform == "instagram" and _INSTAGRAM_REELS_RE.match(parsed.path):
            parsed = parsed._replace(
                path=_INSTAGRAM_REELS_RE.sub("/reel", parsed.path, count=1)
            )

        return _rebuild(parsed, host, port)
    except SourceValidationError as exc:
        logger.warning("[security] rejected source URL reason=%s", str(exc))
        raise


def classify_source_platform(url: str) -> str:
    """Return ``"instagram"`` or ``"twitter"`` for a validated source URL."""
    normalized = sanitize_source_url(url)
    parsed = urllib.parse.urlsplit(normalized)
    platform = SOURCE_HOSTS.get((parsed.hostname or "").lower())
    if platform is None:
        # Unreachable after sanitize, but never fall back to a guessed platform.
        raise SourceValidationError("Unsupported source platform.")
    return platform


# ─────────────────────────────────────────────
# Media URL validation
# ─────────────────────────────────────────────
def _validate_media_url(media_url: str, source_platform: str) -> str:
    if source_platform not in MEDIA_SUFFIXES:
        raise MediaValidationError("Unsupported source platform.")
    parsed, host, port = _parse_https(media_url, MediaValidationError)
    if not _host_matches_suffix(host, MEDIA_SUFFIXES[source_platform]):
        raise MediaValidationError(
            "Media host is not on the approved CDN for this platform."
        )
    return _rebuild(parsed, host, port)


def validate_media_url(media_url: str, source_platform: str) -> str:
    """
    Validate a media URL against the CDN allowlist for ``source_platform``.

    The platform comes from the already-validated source URL. A valid source
    never authorizes an arbitrary media destination.
    """
    try:
        return _validate_media_url(media_url, source_platform)
    except MediaValidationError as exc:
        logger.warning(
            "[security] rejected media URL platform=%s reason=%s",
            source_platform,
            str(exc),
        )
        raise


def validate_media_redirect(
    current_url: str, location: str, source_platform: str
) -> str:
    """Resolve a redirect Location and validate the destination."""
    if not location or not location.strip():
        raise MediaValidationError("Media server returned an empty redirect.")
    target = urllib.parse.urljoin(current_url, location.strip())
    return validate_media_url(target, source_platform)
