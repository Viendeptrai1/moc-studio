"""Download tracks from YouTube / SoundCloud into file_mp3/Downloads with cover art & metadata."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .analyze import run_analyze
from .common import DOWNLOADS_DIR, FFMPEG_BIN, FILE_MP3_DIR, NODE_BIN, ensure_dirs


def _yt_dlp_bin() -> str:
    candidate = Path(sys.executable).parent / "yt-dlp"
    if candidate.exists():
        return str(candidate)
    return "yt-dlp"


def run_download(
    url: str,
    subdir: str | None = None,
    filename: str | None = None,
    cookies_from_browser: str | None = None,
    no_analyze: bool = False,
) -> list[Path]:
    """Download audio from YouTube / SoundCloud directly into file_mp3/Downloads (or subdir inside file_mp3/)."""
    ensure_dirs()
    out_dir = (FILE_MP3_DIR / subdir) if subdir else DOWNLOADS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    if filename:
        # Strip extension if user provided .mp3
        clean_name = Path(filename).stem
        out_template = str(out_dir / f"{clean_name}.%(ext)s")
    else:
        out_template = str(out_dir / "%(title)s.%(ext)s")

    ffmpeg_dir = str(Path(FFMPEG_BIN).parent)
    cmd = [
        _yt_dlp_bin(),
        "--js-runtimes",
        f"node:{NODE_BIN}",
        "--ffmpeg-location",
        ffmpeg_dir,
        "-f",
        "bestaudio/best",
        "-x",
        "--audio-format",
        "mp3",
        "--audio-quality",
        "320K",
        "--embed-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "--add-metadata",
        "--no-mtime",
        "--print",
        "after_move:filepath",
        "-o",
        out_template,
    ]
    if cookies_from_browser:
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    cmd.append(url)

    print(f"[download] Target directory: {out_dir}")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        raise RuntimeError(f"yt-dlp failed with exit code {proc.returncode}")

    downloaded: list[Path] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        p = Path(line)
        if p.exists():
            downloaded.append(p)
        else:
            print(line)

    if not downloaded:
        print("[download] Completed, but no output filepath was printed by yt-dlp.")
        return []

    for p in downloaded:
        print(f"[download] Saved: {p}")
        if not no_analyze:
            run_analyze(str(p))

    return downloaded
