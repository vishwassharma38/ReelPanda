#!/bin/bash
echo "yt-dlp version: $(python -c 'import yt_dlp; print(yt_dlp.version.__version__)')"
echo "FFmpeg: $(command -v ffmpeg || echo unavailable)"
echo "FFprobe: $(command -v ffprobe || echo unavailable)"
echo "Starting Uvicorn..."
# Port is read from the PORT environment variable injected by Render
uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}
