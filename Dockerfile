# Build the React preview once. The final image contains only its small production bundle, not Node.
FROM node:22-alpine AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Syno Clips: one image with the web server, the clip pipeline and ffmpeg.
FROM python:3.11-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
# yt-dlp needs a JavaScript runtime for YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Whisper (speech-to-text on this computer, Settings, Models) is optional: build with --build-arg WITH_WHISPER=1
ARG WITH_WHISPER=0
RUN if [ "$WITH_WHISPER" = "1" ]; then pip install --no-cache-dir faster-whisper==1.2.1; fi
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils antiword && rm -rf /var/lib/apt/lists/*
COPY studio studio
COPY web web
COPY --from=frontend /frontend/dist frontend/dist

ENV SYNOFEX_DATA=/data \
    SYNOFEX_HOST=0.0.0.0 \
    SYNOFEX_PORT=8765 \
    SYNOFEX_TRUST_PROXY=1 \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"
# the first start downloads the small face model for "Follow the speaker" into /data/models. Speech models are
# downloaded with a command (Settings, Models shows it): docker compose exec app python -m studio.local_asr fetch parakeet
CMD ["sh", "-c", "python -m studio.fetch_model && python -m studio.server"]
