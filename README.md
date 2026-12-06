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

## Project Structure

```text
ReelPanda/
├── backend/
│   ├── main.py          # FastAPI app — media extraction + streaming proxy
│   ├── scrapers.py      # Hydra fallback scraper network (Cobalt, SnapInsta)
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

uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

The API is now live at **http://localhost:8000**.

FFmpeg merges separate video and audio tracks into a single MP4. ReelPanda binds Instagram metadata extraction to IPv4 because some Instagram routes omit the audio format over IPv6. On Windows, install FFmpeg and ensure `ffmpeg.exe` is available on PATH. Render's native Python runtime includes FFmpeg, so no extra system package is required there.

| Endpoint                  | Method | Description                                                                     |
| ------------------------- | ------ | ------------------------------------------------------------------------------- |
| `/api/fetch-info`         | `POST` | Extract media metadata from a supported Instagram or Twitter/X URL              |
| `/api/download-proxy`     | `GET`  | Stream a progressive media file to the client                                   |
| `/api/download-merge`     | `GET`  | Merge separate video/audio streams into an MP4 download                         |
| `/api/download-instagram` | `GET`  | Download an individual Instagram Reel through yt-dlp and verify its audio track |
| `/health`                 | `GET`  | Health check                                                                    |
| `/docs`                   | `GET`  | Interactive Swagger UI                                                          |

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

4. Add environment variables (optional):

| Variable          | Description                                              |
| ----------------- | -------------------------------------------------------- |
| `REELPANDA_PROXY` | Proxy URL for yt-dlp (e.g. `http://user:pass@host:port`) |
| `ALLOWED_ORIGINS` | CORS origin whitelist. Leave `*` for public use.         |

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

### `GET /api/download-proxy`

Proxies a remote media file directly to the browser as a download.

| Parameter    | Type     | Required | Description                                      |
| ------------ | -------- | -------- | ------------------------------------------------ |
| `media_url`  | `string` | ✅       | Direct CDN media URL                             |
| `filename`   | `string` | ❌       | Override the downloaded filename                 |
| `source_url` | `string` | ❌       | Original page URL (used to set `Referer` header) |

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
| `video_url`  | `string` | ✅       | Direct video-only stream URL                   |
| `audio_url`  | `string` | ✅       | Direct audio-only stream URL                   |
| `filename`   | `string` | ❌       | MP4 download filename                          |
| `source_url` | `string` | ❌       | Original post URL, used as the request Referer |

The merge endpoint limits the resulting MP4 to 512 MiB by default. This can be adjusted with `MAX_MERGE_OUTPUT_BYTES`.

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

| Variable          | Default   | Description                                  |
| ----------------- | --------- | -------------------------------------------- |
| `REELPANDA_PROXY` | _(unset)_ | HTTP/SOCKS proxy passed to yt-dlp            |
| `ALLOWED_ORIGINS` | `*`       | Comma-separated CORS origins, or `*` for all |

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
