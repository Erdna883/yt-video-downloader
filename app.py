import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

from flask import Flask, after_this_request, jsonify, render_template, request, send_file
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from yt_dlp import YoutubeDL

app = Flask(__name__)

# Rate limiting to reduce abuse for a public-facing service.
limiter = Limiter(get_remote_address, app=app, default_limits=["60 per hour"])

# In-memory job state for progress polling.
JOBS = {}
JOBS_LOCK = threading.Lock()

SUPPORTED_FORMATS = {"mp4", "mp3"}
SUPPORTED_QUALITY = {
    "mp4": {"2160", "1080", "720", "480", "360"},
    "mp3": {"128", "320"},
}
ANSI_ESCAPE_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
RETRYABLE_DOWNLOAD_ERRORS = (
    "downloaded file is empty",
    "http error 403",
    "unable to download",
    "remote end closed connection",
    "timed out",
    "requested format is not available",
)
INFO_RETRYABLE_ERRORS = RETRYABLE_DOWNLOAD_ERRORS + (
    "unable to extract initial data",
    "video unavailable",
)
BROWSER_COOKIE_PATHS = {
    "brave": "~/Library/Application Support/BraveSoftware/Brave-Browser",
    "chrome": "~/Library/Application Support/Google/Chrome",
    "chromium": "~/Library/Application Support/Chromium",
}


def is_valid_youtube_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.netloc or "").lower()
    if host.endswith("youtube.com") or host == "youtu.be" or host.endswith("youtu.be"):
        return True
    return False


def normalize_youtube_url(url: str) -> str:
    """Canonicalize supported YouTube URLs to reduce extractor edge cases."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url

    host = (parsed.netloc or "").lower()
    video_id = ""
    if "youtu.be" in host:
        video_id = parsed.path.lstrip("/").split("/")[0]
    elif "youtube.com" in host:
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        elif parsed.path.startswith("/shorts/"):
            video_id = parsed.path.split("/shorts/", 1)[1].split("/")[0]
        elif parsed.path.startswith("/embed/"):
            video_id = parsed.path.split("/embed/", 1)[1].split("/")[0]

    video_id = (video_id or "").strip()
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return url


def safe_percent(value: float) -> int:
    try:
        pct = int(max(0, min(100, value)))
    except (TypeError, ValueError):
        pct = 0
    return pct


def update_job(job_id: str, **kwargs) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(kwargs)


def find_output_file(temp_dir: str, ext: str) -> str | None:
    candidates = [
        name
        for name in os.listdir(temp_dir)
        if name.lower().endswith(f".{ext.lower()}")
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda name: os.path.getmtime(os.path.join(temp_dir, name)), reverse=True
    )
    return os.path.join(temp_dir, candidates[0])


def is_non_empty_file(filepath: str) -> bool:
    try:
        return os.path.getsize(filepath) > 0
    except OSError:
        return False


def clear_temp_dir(temp_dir: str) -> None:
    for name in os.listdir(temp_dir):
        path = os.path.join(temp_dir, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass


def sanitize_error_message(message: str) -> str:
    clean = ANSI_ESCAPE_RE.sub("", message or "")
    clean = " ".join(clean.split())
    clean = re.sub(r"^error:\s*", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"^\[[^\]]+\]\s*", "", clean)
    return clean or "Download failed."


def should_retry_download(error_message: str) -> bool:
    lowered = (error_message or "").lower()
    return any(token in lowered for token in RETRYABLE_DOWNLOAD_ERRORS)


def should_retry_info(error_message: str) -> bool:
    lowered = (error_message or "").lower()
    return any(token in lowered for token in INFO_RETRYABLE_ERRORS)


def get_cookie_browser_candidates() -> list[str]:
    explicit_browser = os.environ.get("YTDLP_COOKIES_FROM_BROWSER", "").strip()
    if explicit_browser:
        return [explicit_browser]

    candidates: list[str] = []
    for browser_name, cookie_path in BROWSER_COOKIE_PATHS.items():
        resolved_path = os.path.expanduser(cookie_path)
        if os.path.exists(resolved_path):
            candidates.append(browser_name)
    return candidates


def build_attempt_configs() -> list[tuple[bool, str | None]]:
    # Start without cookies, then retry with looser selectors and browser cookies.
    configs: list[tuple[bool, str | None]] = [(False, None), (True, None)]
    for browser in get_cookie_browser_candidates():
        configs.append((False, browser))
        configs.append((True, browser))

    unique_configs: list[tuple[bool, str | None]] = []
    for config in configs:
        if config not in unique_configs:
            unique_configs.append(config)
    return unique_configs


def progress_hook(job_id: str):
    def _hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            downloaded = d.get("downloaded_bytes")
            percent = 0.0
            if total and downloaded:
                percent = (downloaded / total) * 100
            else:
                percent_str = (d.get("_percent_str") or "").strip().replace("%", "")
                try:
                    percent = float(percent_str)
                except ValueError:
                    percent = 0.0
            update_job(job_id, status="downloading", progress=safe_percent(percent))
        elif d.get("status") == "finished":
            update_job(job_id, status="processing", progress=100)

    return _hook


def build_ydl_opts(
    fmt: str,
    quality: str,
    temp_dir: str,
    job_id: str,
    fallback: bool = False,
    cookies_browser: str | None = None,
) -> dict:
    outtmpl = os.path.join(temp_dir, "%(title).80s-%(id)s.%(ext)s")
    opts = {
        "outtmpl": outtmpl,
        "progress_hooks": [progress_hook(job_id)],
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 15,
    }
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)

    if fmt == "mp4":
        if fallback:
            height = int(quality)
            format_selector = "best[height<={h}]/best".format(h=height)
        else:
            height = int(quality)
            format_selector = (
                "bestvideo[height<={h}]+bestaudio/"
                "best[height<={h}]/best"
            ).format(h=height)
        opts.update(
            {
                "format": format_selector,
                "merge_output_format": "mp4",
                "postprocessors": [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}],
            }
        )
    else:
        # Keep MP3 download selection broad, then let FFmpeg do the codec conversion.
        format_selector = "bestaudio/best" if not fallback else "best"
        opts.update(
            {
                "format": format_selector,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": quality,
                    }
                ],
            }
        )

    return opts


def build_info_ydl_opts(
    fallback: bool = False, cookies_browser: str | None = None
) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 2,
        "socket_timeout": 15,
    }
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    return opts


def fetch_video_info(url: str) -> tuple[dict | None, str | None]:
    last_error = "Unable to fetch video info."
    attempt_configs = build_attempt_configs()
    for attempt_index, (use_fallback, cookies_browser) in enumerate(
        attempt_configs, start=1
    ):
        try:
            with YoutubeDL(
                build_info_ydl_opts(
                    fallback=use_fallback, cookies_browser=cookies_browser
                )
            ) as ydl:
                info = ydl.extract_info(url, download=False)
            if not info:
                raise RuntimeError("Video metadata is unavailable.")
            return info, None
        except Exception as exc:  # noqa: BLE001
            last_error = sanitize_error_message(str(exc))
            can_retry = attempt_index < len(attempt_configs)
            if not can_retry or not should_retry_info(last_error):
                break

    lower_error = last_error.lower()
    if "sign in to confirm you're not a bot" in lower_error or "cookies" in lower_error:
        return None, (
            "YouTube requires browser session cookies for this video. "
            "Set YTDLP_COOKIES_FROM_BROWSER=brave (or chrome), restart the server, and retry."
        )
    if "video unavailable" in lower_error:
        return None, "Video is unavailable, private, or restricted in your region/account."
    return None, f"Unable to fetch video info. {last_error}"


def download_job(job_id: str, url: str, fmt: str, quality: str, temp_dir: str) -> None:
    try:
        update_job(job_id, status="starting", progress=0)
        if fmt == "mp3" and shutil.which("ffmpeg") is None:
            raise RuntimeError("FFmpeg not found. Install FFmpeg to enable MP3 output.")
        ext = "mp3" if fmt == "mp3" else "mp4"
        last_error = "Download failed."

        attempt_configs = build_attempt_configs()
        for attempt_index, (use_fallback, cookies_browser) in enumerate(
            attempt_configs, start=1
        ):
            if attempt_index > 1:
                update_job(job_id, status="retrying", progress=0)
            clear_temp_dir(temp_dir)
            ydl_opts = build_ydl_opts(
                fmt,
                quality,
                temp_dir,
                job_id,
                fallback=use_fallback,
                cookies_browser=cookies_browser,
            )

            try:
                with YoutubeDL(ydl_opts) as ydl:
                    ydl.extract_info(url, download=True)

                filepath = find_output_file(temp_dir, ext)
                if not filepath:
                    raise RuntimeError("Download completed but output file was not found.")
                if not is_non_empty_file(filepath):
                    raise RuntimeError("The downloaded file is empty.")

                filename = os.path.basename(filepath)
                update_job(
                    job_id,
                    status="finished",
                    progress=100,
                    filepath=filepath,
                    filename=filename,
                    error=None,
                )
                return
            except Exception as attempt_exc:  # noqa: BLE001
                last_error = sanitize_error_message(str(attempt_exc))
                can_retry = attempt_index < len(attempt_configs)
                if not can_retry or not should_retry_download(last_error):
                    break

        lower_error = last_error.lower()
        if "downloaded file is empty" in lower_error:
            last_error = (
                "YouTube returned an empty media stream for this request. "
                "Try again, update yt-dlp, or try another video/format."
            )
        elif "requested format is not available" in lower_error:
            last_error = (
                "Requested stream is unavailable for this video right now. "
                "Try MP3 128kbps, MP4, or retry in a moment."
            )
        raise RuntimeError(last_error)
    except Exception as exc:  # noqa: BLE001 - surface readable error to user
        error_message = sanitize_error_message(str(exc))
        update_job(job_id, status="error", error=error_message, progress=0)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/info", methods=["POST"])
@limiter.limit("20 per minute")
def api_info():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not is_valid_youtube_url(url):
        return jsonify({"error": "Please provide a valid YouTube URL."}), 400
    normalized_url = normalize_youtube_url(url)

    info, error = fetch_video_info(normalized_url)
    if error:
        return jsonify({"error": error}), 400

    return jsonify(
        {
            "title": info.get("title"),
            "duration": info.get("duration"),
            "thumbnail": info.get("thumbnail"),
            "webpage_url": info.get("webpage_url"),
        }
    )


@app.route("/api/start", methods=["POST"])
@limiter.limit("6 per minute")
def api_start():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    fmt = (data.get("format") or "").lower()
    quality = str(data.get("quality") or "").strip()

    if not is_valid_youtube_url(url):
        return jsonify({"error": "Please provide a valid YouTube URL."}), 400
    if fmt not in SUPPORTED_FORMATS:
        return jsonify({"error": "Unsupported format."}), 400
    if quality not in SUPPORTED_QUALITY.get(fmt, set()):
        return jsonify({"error": "Unsupported quality."}), 400

    normalized_url = normalize_youtube_url(url)
    job_id = uuid.uuid4().hex
    temp_dir = tempfile.mkdtemp(prefix=f"yt_{job_id}_")

    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "queued",
            "progress": 0,
            "error": None,
            "filepath": None,
            "filename": None,
            "created_at": time.time(),
            "temp_dir": temp_dir,
        }

    thread = threading.Thread(
        target=download_job,
        args=(job_id, normalized_url, fmt, quality, temp_dir),
        daemon=True,
    )
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/progress/<job_id>")
@limiter.limit("60 per minute")
def api_progress(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job not found."}), 404

    return jsonify(
        {
            "status": job["status"],
            "progress": job["progress"],
            "error": job["error"],
        }
    )


def cleanup_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.pop(job_id, None)
    if not job:
        return
    temp_dir = job.get("temp_dir")
    if temp_dir and os.path.isdir(temp_dir):
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.route("/download/<job_id>")
@limiter.limit("10 per minute")
def download(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job not found."}), 404
    if job.get("status") != "finished" or not job.get("filepath"):
        return jsonify({"error": "File not ready."}), 400

    filepath = job["filepath"]
    filename = job["filename"] or os.path.basename(filepath)

    @after_this_request
    def _cleanup(response):
        cleanup_job(job_id)
        return response

    return send_file(filepath, as_attachment=True, download_name=filename)


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    # Debug should be off in production.
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=True)
