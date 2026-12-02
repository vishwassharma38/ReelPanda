# ReelPanda: Project Status & Architecture

## 📌 Project Overview

**ReelPanda** is a lightweight, focused web application designed exclusively to download publicly accessible media from **Instagram and Twitter/X**.

The application supports a streamlined workflow for extracting and downloading supported media without requiring users to install additional software, browser extensions, or third-party applications.

The project is built around two distinct layers: a web-based frontend and a Python backend. This architecture handles media extraction and delivery while minimizing reliance on expensive third-party APIs and infrastructure.

---

## 🏗️ Architecture (Current State)

### Frontend (Client-Side)

- **Tech Stack:** Vanilla HTML, CSS, JavaScript (No frameworks, no Tailwind).
- **Role:** Provides a responsive interface with dark/light mode support. It accepts Instagram and Twitter/X URLs, sends extraction requests to the backend, and displays the resulting media cards.
- **Platform Scope:** ReelPanda is exclusively intended for Instagram and Twitter/X. URLs belonging to other platforms are outside the application's supported scope.
- **Download Mechanism:** Instead of downloading directly from the source (which can be blocked by CORS), the frontend directs Download buttons to the backend's `/api/download-proxy` endpoint, using dynamically generated filenames (e.g., `.mp4`, `.jpg`).

### Backend (Server-Side)

- **Tech Stack:** Python, FastAPI, `yt-dlp`, `httpx`, `curl_cffi`, `instaloader`.
- **Media Extraction (`/api/fetch-info`):**
  - Extracts media information from supported Instagram and Twitter/X URLs.
  - Uses `yt-dlp` where appropriate to extract available media URLs.
  - **Request Compatibility:** Uses `curl_cffi` to impersonate a Google Chrome browser (`impersonate: "chrome"`) where necessary to improve compatibility with servers that employ browser or request fingerprint checks.
  - **Instagram Extraction:** Uses the available Instagram-specific extraction mechanisms, including `instaloader`, where applicable.
  - **Format Filtering:** Filters out unsupported chunked streams (HLS/DASH) when selecting downloadable media, prioritizing direct media files such as MP4.
  - **URL Restrictions:** Media extraction should be limited to Instagram and Twitter/X. Other platforms must not be presented or treated as supported services.

- **Media Proxy (`/api/download-proxy`):**
  - Streams remote media files through the backend directly to the user's browser.
  - Passes client HTTP `Range` headers to the source server, allowing native HTML5 video playback to seek and buffer.
  - Helps prevent CORS-related download problems.
  - Forwards appropriate `Referer` headers when required by the source server.

---

## 🚧 Current Limitations (Optimized for Free Hosting)

The current architecture is intentionally optimized for **proxying direct media files (MP4/JPG)** to remain viable on free hosting tiers (e.g., Render, Railway, Vercel).

**What it is designed to support:**

- Downloading publicly accessible Instagram media supported by the current extraction implementation.
- Downloading publicly accessible Twitter/X media supported by the current extraction implementation.
- Proxying direct media files without requiring the backend to permanently store downloaded files.
- Operating with relatively low CPU and RAM requirements.

**What it currently cannot reliably support:**

- Live streams and chunked playlists (HLS/`m3u8` or DASH/`mpd`) that require additional processing.
- DRM-protected or otherwise inaccessible media.
- Private or restricted content that requires authenticated user sessions.
- Instagram Stories where extraction requires authentication that is unavailable to the backend.
- Media formats or extraction methods that are incompatible with the current hosting environment.

**Important:** Successful extraction depends on the source platform, media accessibility, and compatibility of the extraction mechanisms. Download availability and quality cannot be guaranteed for every public post.

---

## 🚀 Future Updates

### 1. Improved Media Extraction and FFmpeg Integration

Future improvements will focus on increasing media compatibility and download reliability for **Instagram and Twitter/X**, particularly when source media is provided through chunked streams.

**Detailed Implementation Plan:**

1. **Infrastructure Upgrade:**
   - Containerize the backend using a `Dockerfile`.
   - Install the `ffmpeg` binary at the operating-system level inside the Docker container.
   - Evaluate the hosting requirements before deploying FFmpeg-based processing.

2. **Stream Detection:**
   - Improve media format detection.
   - Allow supported HLS (`.m3u8`) and DASH (`.mpd`) streams to be identified when direct media files are unavailable.
   - Ensure that stream processing is only applied to supported Instagram and Twitter/X media.

3. **On-the-Fly Media Processing:**
   - When the `/api/download-proxy` endpoint receives a supported chunked media stream, route it through an appropriate FFmpeg processing pipeline.
   - Use stream copying (`-c copy`) where compatible to avoid unnecessary video and audio re-encoding.
   - Support suitable output formats for browser downloads.

4. **Streaming Response:**
   - FastAPI manages the FFmpeg subprocess.
   - Returns a `StreamingResponse` that forwards processed media to the user's browser.
   - Implements appropriate error handling and subprocess cleanup.

5. **Minimize Disk Storage:**
   - Prefer streaming processed media directly to the user's browser.
   - Avoid permanent media storage on the backend.
   - Account for temporary buffering and hosting resource limitations.

_The objective of this upgrade is to improve Instagram and Twitter/X media compatibility without expanding ReelPanda into a general-purpose media extraction service._

### 2. Instagram Story Downloader Improvements

To improve Instagram Story downloading without maintaining fleets of burner accounts or relying on expensive third-party scraping APIs:

- **Explore a Browser Extension / Bookmarklet:** Investigate a client-side approach that can use the user's existing authenticated Instagram browser session, subject to browser security restrictions and Instagram's access controls.
- **Session-Based Requests:** Evaluate whether authenticated requests can retrieve accessible Story media without exposing session credentials to the backend.
- **Privacy and Security:** Avoid collecting or transmitting users' Instagram passwords, session cookies, or authentication tokens to ReelPanda's servers.
- **Resource Efficiency:** Keep the solution lightweight and minimize additional backend infrastructure requirements.

This remains an exploratory feature and is not a currently supported capability.
