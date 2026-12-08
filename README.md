 <div align="center">

# ReelPanda 🐼

**Free Instagram & Twitter/X video and photo downloader.**

Download publicly accessible Reels, videos, photos and carousels.  
No watermark · No login · No app · Free downloads.

[![FastAPI](https://img.shields.io/badge/FastAPI-0.111+-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![yt-dlp](https://img.shields.io/badge/yt--dlp-2026.3+-FF0000?style=flat-square)](https://github.com/yt-dlp/yt-dlp)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](LICENSE)
[![Deploy to Render](https://img.shields.io/badge/Deploy%20to-Render-46E3B7?style=flat-square&logo=render&logoColor=white)](https://render.com)

</div>

---

## What is ReelPanda?

ReelPanda is a self-hosted, open-source media downloader with a clean web interface, exclusively focused on **Instagram and Twitter/X**.

It extracts and proxies publicly accessible media directly from supported source platforms. Separate audio/video streams are temporarily staged for FFmpeg merging, then removed after the download response. ReelPanda does not maintain a permanent media library.

**Powered by [yt-dlp](https://github.com/yt-dlp/yt-dlp)** for compatible media extraction, alongside platform-specific extraction mechanisms.

ReelPanda's product scope is intentionally limited to Instagram and Twitter/X, regardless of the broader platform compatibility offered by its underlying dependencies.

---

## Features

- ✅ **Instagram** — Reels, videos, photos, posts and carousels (individual slide extraction).
- ✅ **Twitter/X** — Public videos and GIF media from supported posts.
- ✅ **High-quality downloads** — Selects the highest compatible quality available from the source.
- ✅ **Hydra fallback** — Multiple scraper engines for Instagram when yt-dlp is blocked.
- ✅ **Streaming proxy** — Progressive files stream directly; separate audio/video tracks are temporarily staged and deleted after merging.
- ✅ **HTTP Range support** — Video player scrubbing works correctly.
- ✅ **Clean error messages** — No unnecessary developer jargon exposed to users.
- ✅ **Dark / light theme** — Includes system preference detection.
- ✅ **Fully responsive** — Works on iPhone, Android and desktop.
- ✅ **SEO-optimized frontend** — JSON-LD, Open Graph and semantic HTML5.

**Content limitations:** Private, restricted, age-gated, DRM-protected and otherwise inaccessible media cannot be guaranteed. Instagram Stories are not guaranteed where authenticated access is required.

---

## Hosting Architecture

- **Frontend:** Cloudflare Workers Static Assets.
- **API routing:** The frontend sends production API requests to same-origin `/api/*` routes.
- **Primary backend:** The Debian home server, exposed through Cloudflare Tunnel.
- **Fallback backend:** The Render web service, used when the home backend cannot be reached or returns a server error.
- **Backend identification:** API responses include `X-ReelPanda-Backend: home` or `X-ReelPanda-Backend: render`.

The current Quick Tunnel hostname is temporary and intended for testing. For a stable production setup, use a named Cloudflare Tunnel hostname on a domain managed by Cloudflare DNS.

---

## Speculative Prefetching (Instagram, Phase 1)

When metadata extraction succeeds for an eligible individual Instagram video, the frontend sends a fire-and-forget `POST /api/prefetch` request. The backend quietly starts the same yt-dlp download/merge/verification pipeline it would run on a normal download, while the user is still looking at the preview.

When the user clicks **Download Video**:

- a ready prepared file is served immediately (no second yt-dlp run);
- a preparation that is still running is attached to and awaited;
- a miss, failure, expiry, or a request routed to a different backend uses the normal download pipeline exactly as before.

This is a best-effort optimization. A download never depends on a prefetch existing or succeeding.

### Eligible media

Prefetching is requested only when **all** of these are true:

1. The submitted URL is an individual Instagram permalink (`/reel/`, `/reels/`, `/p/`, or `/tv/`).
2. Metadata extraction succeeded and exactly **one** media item was returned.
3. That item is a video.
4. The shared frontend strategy selector routes it to `/api/download-instagram` (the yt-dlp fallback pipeline).

Phase 1 deliberately does **not** prefetch photos, carousels/multi-media posts, Twitter/X media, direct-proxy streams, or separate audio/video downloads that use `/api/download-merge`.

### Job lifecycle and cache

- Jobs are deduplicated by sanitized Instagram permalink + media index **within one backend process**.
- A job moves through `queued → downloading → verifying → ready`, or ends in `failed`, `cancelled`, or `expired`. A served entry becomes `consumed`.
- Ready files live in a marked temporary directory (never in the repo or a public static folder) for at most `PREFETCH_TTL_SECONDS` after successful verification.
- A running job can be attached to by the download request; a ready file supports multiple concurrent readers.
- A file is deleted after the final response reading it finishes, on expiry, on failure or cancellation, and during shutdown.
- Cleanup runs periodically. At startup, only directories carrying ReelPanda's prefetch marker are removed; unrelated temp files are untouched.

### Priority and protection

- Only `PREFETCH_MAX_CONCURRENT` speculative jobs (default 1) may be scheduled.
- New speculation is skipped while a real user download is active.
- When a real download starts for different media, unrelated speculative jobs receive a cooperative cancellation signal checked inside yt-dlp progress hooks. Cancelling an `asyncio` task alone is never assumed to stop the worker thread.
- Speculative downloads are size limited during download and re-checked against the final verified file. Oversized attempts are aborted and their temp files removed.
- The ready cache is bounded by both a per-file and aggregate byte budget.

### Configuration

| Variable                            | Default      | Description                                                     |
| ----------------------------------- | ------------ | --------------------------------------------------------------- |
| `REELPANDA_PREFETCH_ENABLED`        | `true`       | Set to `false` to disable speculative work without code changes |
| `PREFETCH_TTL_SECONDS`              | `180`        | Seconds a verified file remains available (30–900)              |
| `PREFETCH_MAX_CONCURRENT`           | `1`          | Maximum simultaneously scheduled speculative jobs (1–10)        |
| `PREFETCH_MAX_FILE_BYTES`           | `536870912`  | Maximum size of one prepared video (512 MiB)                    |
| `PREFETCH_CLEANUP_INTERVAL_SECONDS` | `20`         | Periodic cleanup interval (5–300)                               |
| `PREFETCH_MAX_CACHE_BYTES`          | `1073741824` | Aggregate ready-cache budget (1 GiB)                            |
| `PREFETCH_MAX_READY_JOBS`           | `3`          | Maximum ready cache entries held at once                        |

Invalid or out-of-range values are clamped or ignored with a warning; the service keeps running with safe defaults.

To disable the feature:

```bash
REELPANDA_PREFETCH_ENABLED=false
```

### Known limitations

- **Backend-local cache.** The Debian home server and Render have separate filesystems and memory. If Cloudflare sends the prefetch to one backend and the download to the other, the download is a normal cache miss and runs the existing pipeline. No cross-host cache is attempted.
- **Single process.** The registry is in-memory, matching the current `uvicorn` single-process deployment. Multiple worker processes would each keep their own registry and would not deduplicate work across processes.
- **Phase 1 scope.** FFmpeg merge prefetching and disk-usage-based LRU eviction are planned for Phase 2. Phase 1 uses TTL, concurrency, per-file, and aggregate cache caps instead.

---

## Project Structure

```text
ReelPanda/
├── backend/
│   ├── main.py               # FastAPI app — media extraction + streaming proxy
│   ├── instagram_download.py # Shared yt-dlp download/verify pipeline
│   ├── prefetch.py           # Speculative prefetch job manager + temp cache
│   ├── scrapers.py           # Hydra fallback scraper network (Cobalt, SnapInsta)
│   └── requirements.txt
├── frontend/
│   ├── index.html       # Homepage (SEO, JSON-LD, Open Graph)
│   ├── instagram.html   # Instagram downloader
│   ├── style.css        # Vanilla CSS design system — dark/light themes
│   └── app.js           # State machine, fetch logic, media renderer
├── render.yaml          # One-click Render.com deployment blueprint
└── README.md
```

---

## Quick Start (Local)

### Prerequisites

- Python **3.11+**
- `pip`
- FFmpeg available on your system PATH (required only when a source provides separate audio and video streams).

### 1 · Run the backend

```powershell
cd backend

# Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux

pip install -r requirements.txt

# Local API docs and loopback CORS are development-only.
$env:REELPANDA_ENV = "development"

uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

The API is now live at **http://localhost:8000**. The root `dev.ps1` launcher sets `REELPANDA_ENV=development` for you.

FFmpeg merges separate video and audio tracks into a single MP4. ReelPanda binds Instagram metadata extraction to IPv4 because some Instagram routes omit the audio format over IPv6. On Windows, install FFmpeg and ensure `ffmpeg.exe` is available on PATH. Render's native Python runtime includes FFmpeg, so no extra system package is required there.

| Endpoint                  | Method | Description                                                                     |
| ------------------------- | ------ | ------------------------------------------------------------------------------- |
| `/api/fetch-info`         | `POST` | Extract media metadata from a supported Instagram or Twitter/X URL              |
| `/api/prefetch`           | `POST` | Best-effort background preparation of one eligible Instagram video              |
| `/api/download-proxy`     | `GET`  | Stream a progressive media file to the client                                   |
| `/api/download-merge`     | `GET`  | Merge separate video/audio streams into an MP4 download                         |
| `/api/download-instagram` | `GET`  | Download an individual Instagram Reel through yt-dlp and verify its audio track |
| `/health`                 | `GET`  | Health check                                                                    |
| `/docs`                   | `GET`  | Interactive Swagger UI (development only; disabled in production)               |

### 2 · Open the frontend

The frontend is a plain static page — no build step.

```powershell
cd frontend
python -m http.server 3000
# Visit http://localhost:3000
```

> **Note:** When running locally the frontend auto-detects `localhost` and points to port `8000`. No configuration needed.

---

## Deployment (Free)

### Render.com — Recommended ✅

Render is a suitable option for ReelPanda. Unlike Vercel's serverless-only execution model, Render runs FastAPI as a persistent process, which is useful for yt-dlp and streaming downloads.

**Free tier:** 750 hours/month — enough to run one instance 24/7.  
**Cold start:** Approximately 30 seconds after 15 minutes of inactivity on the free plan.

#### Option A — One-click via Blueprint (easiest)

1. Push this repo to GitHub.
2. Go to [render.com](https://render.com) → **New → Blueprint**.
3. Connect your repo — Render reads `render.yaml` and configures everything automatically.
4. Click **Deploy** ✅

#### Option B — Manual setup

1. Go to [render.com](https://render.com) → **New → Web Service**.
2. Connect your GitHub repository.
3. Set the following:

| Setting            | Value                                          |
| ------------------ | ---------------------------------------------- |
| **Root Directory** | `backend`                                      |
| **Build Command**  | `pip install -r requirements.txt`              |
| **Start Command**  | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| **Plan**           | Free                                           |

4. Add environment variables (recommended for production):

| Variable          | Description                                                                 |
| ----------------- | --------------------------------------------------------------------------- |
| `REELPANDA_ENV`   | Set to `production` on deployed servers. Unset is treated as production.    |
| `ALLOWED_ORIGINS` | Comma-separated exact CORS origins (for example `https://reelpanda.online`). A wildcard is never honored in production. |
| `REELPANDA_PROXY` | Optional proxy URL for yt-dlp (e.g. `http://user:pass@host:port`).           |

5. Click **Create Web Service** — your app is live in approximately two minutes.

> The FastAPI backend automatically serves the `frontend/` folder as static files, so **one service hosts both the API and the UI**.

---

## API Reference

### `POST /api/fetch-info`

Extracts downloadable media information from a supported public Instagram or Twitter/X URL.

**Request:**

```json
{
  "url": "https://www.instagram.com/p/ABC123/"
}
```

**Response:**

```json
{
  "platform": "instagram",
  "title": "Post caption",
  "thumbnail": "https://cdn.instagram.com/…",
  "media": [
    {
      "type": "video",
      "url": "https://cdn.instagram.com/…",
      "thumbnail": "https://…",
      "title": null,
      "width": 1080,
      "height": 1920,
      "duration": 15.2,
      "audio_url": "https://cdn.instagram.com/…"
    },
    {
      "type": "image",
      "url": "https://cdn.instagram.com/…",
      "thumbnail": null,
      "title": null,
      "width": 1080,
      "height": 1350,
      "duration": null
    }
  ]
}
```

**Error codes:**

| Code  | Meaning                                                    |
| ----- | ---------------------------------------------------------- |
| `400` | Bad URL or unsupported platform                            |
| `403` | Private, restricted, DRM-protected or inaccessible content |
| `404` | Post deleted or not found                                  |
| `410` | Content removed (copyright / policy)                       |
| `422` | Extraction failed                                          |
| `429` | Rate limited by the source platform                        |
| `451` | Geo-restricted content                                     |
| `503` | Network error or temporary block                           |

---

### `POST /api/prefetch`

Best-effort, fire-and-forget preparation of one eligible Instagram video. The request returns before the download finishes and is safe to ignore.

**Request:**

```json
{
  "source_url": "https://www.instagram.com/reel/ABC123/",
  "media_index": 0
}
```

Only individual Instagram video permalinks are accepted. Arbitrary CDN media URLs, arbitrary filesystem paths, and unsupported platforms are rejected.

**Responses:**

- `202 Accepted` — a new background job was scheduled.
- `200 OK` — `{"status":"existing"}` when an active or ready job already exists, or `{"status":"skipped","reason":"..."}` when prefetching is disabled, at capacity, or storage is unavailable.
- `400 Bad Request` — unsupported platform or permalink.

A download never depends on this endpoint succeeding. See [Speculative Prefetching](#speculative-prefetching-instagram-phase-1) for eligibility and limits.

### `GET /api/download-proxy`

Proxies a remote media file directly to the browser as a download.

| Parameter    | Type     | Required | Description                                      |
| ------------ | -------- | -------- | ------------------------------------------------ |
| `media_url`  | `string` | ✅       | Direct CDN media URL for the source's platform   |
| `source_url` | `string` | ✅       | Original validated Instagram or Twitter/X URL    |
| `filename`   | `string` | ❌       | Override the downloaded filename                 |
| `download`   | `boolean`| ❌       | Set only when the client explicitly downloads    |

`media_url` must be HTTPS and belong to the platform's CDN allowlist (Instagram: `cdninstagram.com`, `fbcdn.net`; Twitter/X: `twimg.com`). Redirects are validated hop by hop.

Supports HTTP **Range** requests — video scrubbing works natively in the browser.

### `GET /api/download-instagram`

Instagram video posts (`/p/`), Reels (`/reel/` and `/reels/`), and legacy IGTV (`/tv/`) links use yt-dlp's full download pipeline rather than proxying the initial metadata URL.

The endpoint tries IPv4 first, retries with the default network route, lets yt-dlp/FFmpeg select and merge the available formats, and uses FFprobe to verify the finished file's video and audio streams. A usable video-only result is returned as a fallback with `X-ReelPanda-Audio-Available: false`; the frontend uses that result to show the missing-audio notice. Retrieval or processing failures still return an error.

| Parameter    | Type     | Required | Description                                  |
| ------------ | -------- | -------- | -------------------------------------------- |
| `source_url` | `string` | ✅       | Original Instagram `/reel/` or `/reels/` URL |
| `filename`   | `string` | ❌       | MP4 download filename                        |

### `GET /api/download-merge`

Used when extraction finds separate video-only and audio-only streams. FFmpeg reads both remote streams, muxes them into one MP4, and stages only the completed output temporarily. ReelPanda deletes that output after the response.

Progressive files that already contain audio continue to use `/api/download-proxy`.

| Parameter    | Type     | Required | Description                                    |
| ------------ | -------- | -------- | ---------------------------------------------- |
| `video_url`  | `string` | ✅       | Direct video-only stream URL on the platform's CDN allowlist |
| `audio_url`  | `string` | ✅       | Direct audio-only stream URL on the same platform's CDN allowlist |
| `source_url` | `string` | ✅       | Original validated post URL, used to classify the platform and set `Referer` |
| `filename`   | `string` | ❌       | MP4 download filename                          |

The merge endpoint validates both media URLs and the source URL before FFmpeg runs, and limits the resulting MP4 to 512 MiB by default. This can be adjusted with `MAX_MERGE_OUTPUT_BYTES`.

---

## Supported Platforms

ReelPanda is intentionally focused on two platforms.

| Platform        | Videos | Photos | Carousels | Stories   | Reels |
| --------------- | ------ | ------ | --------- | --------- | ----- |
| **Instagram**   | ✅     | ✅     | ✅        | Limited\* | ✅    |
| **Twitter / X** | ✅     | —      | —         | —         | —     |

\* Instagram Story downloads depend on public accessibility and the available extraction mechanism. Stories requiring authenticated access are not guaranteed.

> Only publicly accessible content is intended to be supported. Private, age-gated, DRM-protected or paywalled content cannot be guaranteed.

URLs from platforms outside Instagram and Twitter/X are outside ReelPanda's supported scope.

---

## Environment Variables

| Variable          | Default                  | Description                                  |
| ----------------- | ------------------------ | -------------------------------------------- |
| `REELPANDA_ENV`   | `production`             | `development` enables `/docs`, `/redoc`, and `/openapi.json`; any other value (or unset) is production. |
| `REELPANDA_PROXY` | _(unset)_                | HTTP/SOCKS proxy passed to yt-dlp            |
| `ALLOWED_ORIGINS` | `https://reelpanda.online` | Comma-separated exact CORS origins. A wildcard is never honored in production; development falls back to loopback origins. |

Source URLs are restricted to Instagram and Twitter/X. Media URLs must be HTTPS and on the platform-specific CDN allowlist. See `backend/url_security.py` for the single centralized implementation.

Speculative prefetching adds `REELPANDA_PREFETCH_ENABLED`, `PREFETCH_TTL_SECONDS`, `PREFETCH_MAX_CONCURRENT`, `PREFETCH_MAX_FILE_BYTES`, `PREFETCH_CLEANUP_INTERVAL_SECONDS`, `PREFETCH_MAX_CACHE_BYTES`, and `PREFETCH_MAX_READY_JOBS`. Their defaults and validation ranges are documented in [Speculative Prefetching](#speculative-prefetching-instagram-phase-1).

**Cookie support:** A `cookies.txt` file in Netscape format can be placed inside `backend/` when required for supported extraction workflows. Cookie support does not imply that private or restricted content is supported. Handle authentication cookies securely and never expose them publicly.

---

## Tech Stack

| Layer       | Technology                                                                   |
| ----------- | ---------------------------------------------------------------------------- |
| Backend     | [FastAPI](https://fastapi.tiangolo.com) + [uvicorn](https://www.uvicorn.org) |
| Extraction  | [yt-dlp](https://github.com/yt-dlp/yt-dlp)                                   |
| HTTP client | [httpx](https://www.python-httpx.org) (async, streaming)                     |
| Frontend    | Vanilla HTML + CSS + JavaScript (no framework, no build step)                |
| Fonts       | [Geist](https://vercel.com/font) via Google Fonts                            |
| Deployment  | [Render.com](https://render.com)                                             |

---

## License

[MIT](LICENSE) — free for personal and commercial use.

---

<div align="center">
  Built with ❤️ · by G's Bro
</div>
