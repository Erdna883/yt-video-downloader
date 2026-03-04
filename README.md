# Open YouTube Converter

An ad-free, open-source YouTube to MP3/MP4 converter built with Flask, yt-dlp, and FFmpeg.

## Features
- MP4 downloads in 4K (2160p), 1080p, 720p, 480p, or 360p
- MP3 audio extraction in 128 kbps or 320 kbps
- Shows title, duration, and thumbnail before download
- Live progress updates
- Rate limiting to reduce abuse
- No analytics, tracking, or ads

## Requirements
- Python 3.10+
- FFmpeg installed and available on your PATH

## Setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m pip install -U yt-dlp
```

## Run locally
```bash
python3 app.py
```
Then open `http://localhost:5000` in your browser.
To use a different port:
```bash
PORT=5050 python3 app.py
```

## Self-hosting notes
- Run behind a reverse proxy (Nginx/Caddy) for HTTPS.
- Consider a process manager (systemd, supervisor) for long-running deployments.
- Update rate limits in `app.py` to match your traffic needs.

## Troubleshooting
- If MP3 fails, verify FFmpeg: `ffmpeg -version`
- If downloads fail with empty stream errors, update yt-dlp:
  `python3 -m pip install --upgrade yt-dlp`
- On macOS, the app automatically tries Brave/Chrome cookies if found.
- Some videos require logged-in cookies. Optional:
  `YTDLP_COOKIES_FROM_BROWSER=brave python3 app.py`

## Legal and Terms of Service
This project is provided for educational and personal-use purposes. You are responsible for complying with YouTube's Terms of Service and all applicable laws in your jurisdiction. Do not use this tool to download copyrighted content without permission.

## License
MIT License. See `LICENSE`.
