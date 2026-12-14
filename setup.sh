#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
command -v ffmpeg >/dev/null 2>&1 || { echo 'Install FFmpeg first (macOS: brew install ffmpeg).'; exit 1; }
command -v ffprobe >/dev/null 2>&1 || { echo 'ffprobe is required (included with FFmpeg).'; exit 1; }
command -v node >/dev/null 2>&1 || { echo 'Node.js 22 or newer is required.'; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm ci
echo 'Ready. Run npm start, then open http://127.0.0.1:3048.'
