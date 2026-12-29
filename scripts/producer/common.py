"""Shared paths, audio I/O, metadata preservation, and safety utilities."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[2]
FILE_MP3_DIR = REPO_ROOT / "file_mp3"
DOWNLOADS_DIR = FILE_MP3_DIR / "Downloads"
TMP_DIR = REPO_ROOT / ".producer-tmp"

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else (shutil.which("ffmpeg") or "ffmpeg")
FFPROBE_BIN = "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else (shutil.which("ffprobe") or "ffprobe")
NODE_BIN = "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else (shutil.which("node") or "node")

REF_TRACKS: dict[str, Path] = {
    "vutke8": FILE_MP3_DIR / "Downloads" / "Vụt Ke 8 - Single Edit (35m00-38m35).mp3",
    "giongto": FILE_MP3_DIR / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "TH - LIP x Giông Tố.mp3",
}


def ensure_dirs() -> None:
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)


def parse_time(value: str | float | int) -> float:
    """Parse timestamps like '35:00', '1:02:15.5', '35m00', '35m00s', or '125.4' into seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().lower()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(\d+(?:\.\d+)?)s?", s)
    if m and (m.group(1) is not None or m.group(2) is not None):
        hours = int(m.group(1) or 0)
        mins = int(m.group(2) or 0)
        secs = float(m.group(3) or 0.0)
        return hours * 3600.0 + mins * 60.0 + secs
    parts = s.split(":")
    if len(parts) == 2:
        return int(parts[0]) * 60.0 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
    raise ValueError(f"Unsupported timestamp format: {value!r}")


def format_time(seconds: float) -> str:
    """Format seconds as mm:ss.cc or mm:ss."""
    seconds = max(0.0, float(seconds))
    mins = int(seconds // 60)
    rem = seconds - mins * 60
    return f"{mins:02d}:{rem:05.2f}"


def format_mmss(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    mins = int(seconds // 60)
    secs = int(round(seconds - mins * 60))
    if secs == 60:
        mins += 1
        secs = 0
    return f"{mins:02d}:{secs:02d}"


def resolve_output_path(
    output: str | Path | None,
    source_path: Path,
    suffix: str,
    default_dir: Path | None = None,
    overwrite: bool = False,
    ext: str = ".mp3",
) -> Path:
    """Resolve output path safely without overwriting previous versions unless explicitly requested."""
    target_dir = default_dir or DOWNLOADS_DIR
    if output is not None:
        out_path = Path(output).expanduser()
        if not out_path.is_absolute():
            out_path = (REPO_ROOT / out_path).resolve()
        if out_path.exists() and not overwrite:
            raise FileExistsError(
                f"Output file already exists: {out_path}. "
                "Per producer safety rules, previous versions are never overwritten without --overwrite."
            )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        return out_path

    target_dir.mkdir(parents=True, exist_ok=True)
    stem = source_path.stem
    candidate = target_dir / f"{stem} - {suffix}{ext}"
    if not candidate.exists() or overwrite:
        return candidate

    idx = 2
    while True:
        candidate = target_dir / f"{stem} - {suffix} (v{idx}){ext}"
        if not candidate.exists():
            return candidate
        idx += 1


def probe_audio_info(path: str | Path) -> dict[str, Any]:
    """Return basic stream/format info via ffprobe."""
    import json

    cmd = [
        FFPROBE_BIN,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    audio_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = data.get("format", {})
    return {
        "codec": audio_stream.get("codec_name", "unknown"),
        "sample_rate": int(audio_stream.get("sample_rate", 44100)),
        "channels": int(audio_stream.get("channels", 2)),
        "bit_rate": int(audio_stream.get("bit_rate") or fmt.get("bit_rate") or 0),
        "duration": float(fmt.get("duration") or audio_stream.get("duration") or 0.0),
    }


def load_audio(path: str | Path, target_sr: int | None = 44100) -> tuple[np.ndarray, int]:
    """Decode any audio file via ffmpeg into float64 stereo array of shape (N, 2).

    Using ffmpeg guarantees consistent gapless MP3 decoding (respecting LAME Xing delay/padding)
    and handles MP3, M4A, FLAC, WAV, OGG, OPUS uniformly.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Audio file not found: {p}")

    # Fast exact path for uncompressed WAV/FLAC at matching sample rate
    if p.suffix.lower() in {".wav", ".flac"}:
        audio, sr = sf.read(str(p), dtype="float64", always_2d=True)
        if audio.shape[1] == 1:
            audio = np.repeat(audio, 2, axis=1)
        elif audio.shape[1] > 2:
            audio = audio[:, :2]
        if target_sr is None or sr == target_sr:
            return audio, sr

    info = probe_audio_info(p)
    sr = target_sr or info["sample_rate"] or 44100
    cmd = [
        FFMPEG_BIN,
        "-v",
        "error",
        "-i",
        str(p),
        "-vn",
        "-ac",
        "2",
        "-ar",
        str(sr),
        "-f",
        "f64le",
        "-acodec",
        "pcm_f64le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True)
    audio = np.frombuffer(res.stdout, dtype=np.float64)
    n_frames = len(audio) // 2
    audio = audio[: n_frames * 2].reshape(n_frames, 2).copy()
    return audio, sr


def copy_id3_metadata(
    source_path: str | Path | None,
    dest_path: str | Path,
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    comment: str | None = None,
) -> None:
    """Copy ID3 tags & cover art (APIC) from source to dest MP3 without breaking Xing gapless header."""
    from mutagen import File as MutagenFile
    from mutagen.id3 import APIC, COMM, ID3, ID3NoHeaderError, TALB, TIT2, TPE1

    dest = Path(dest_path)
    try:
        dest_tags = ID3(str(dest))
    except ID3NoHeaderError:
        dest_tags = ID3()

    if source_path is not None and Path(source_path).exists():
        src = Path(source_path)
        try:
            src_id3 = ID3(str(src))
            for key, frame in src_id3.items():
                # Skip LAME/gapless technical comments that may conflict
                if key.startswith(("TIT2", "TPE1", "TPE2", "TALB", "TCON", "TDRC", "TYER", "TRCK", "APIC")):
                    dest_tags.add(frame)
        except Exception:
            # Try generic mutagen extraction (e.g. M4A/FLAC)
            try:
                m = MutagenFile(str(src))
                if m is not None and m.tags is not None:
                    for tag_name, frame_cls in [("title", TIT2), ("artist", TPE1), ("album", TALB)]:
                        val = m.tags.get(tag_name)
                        if val:
                            dest_tags.add(frame_cls(encoding=3, text=str(val[0] if isinstance(val, list) else val)))
                    # FLAC pictures
                    if hasattr(m, "pictures") and m.pictures:
                        pic = m.pictures[0]
                        dest_tags.add(APIC(encoding=3, mime=pic.mime, type=3, desc="Cover", data=pic.data))
            except Exception:
                pass

    if title:
        dest_tags.delall("TIT2")
        dest_tags.add(TIT2(encoding=3, text=title))
    if artist:
        dest_tags.delall("TPE1")
        dest_tags.add(TPE1(encoding=3, text=artist))
    if album:
        dest_tags.delall("TALB")
        dest_tags.add(TALB(encoding=3, text=album))
    if comment:
        dest_tags.add(COMM(encoding=3, lang="eng", desc="Producer", text=comment))

    dest_tags.save(str(dest), v2_version=3)


def save_mp3(
    audio: np.ndarray,
    sr: int,
    output_path: str | Path,
    source_path: str | Path | None = None,
    bitrate: str = "320k",
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    comment: str | None = None,
) -> Path:
    """Encode stereo float audio to gapless 320kbps CBR MP3 via ffmpeg stdin (0 MB temp disk) and preserve ID3."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ensure_dirs()

    audio = np.ascontiguousarray(audio, dtype=np.float32)
    if audio.ndim == 1:
        audio = np.ascontiguousarray(np.stack([audio, audio], axis=1), dtype=np.float32)

    cmd = [
        FFMPEG_BIN,
        "-y",
        "-v",
        "error",
        "-f",
        "f32le",
        "-ar",
        str(sr),
        "-ac",
        "2",
        "-i",
        "pipe:0",
        "-c:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        "-compression_level",
        "0",
        "-write_xing",
        "1",
        str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    # Stream in chunks to keep memory flat
    chunk_frames = sr * 10
    for start in range(0, len(audio), chunk_frames):
        proc.stdin.write(audio[start : start + chunk_frames].tobytes())
    proc.stdin.close()
    stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg MP3 encode failed (code {ret}): {stderr}")

    copy_id3_metadata(
        source_path=source_path,
        dest_path=out,
        title=title,
        artist=artist,
        album=album,
        comment=comment,
    )
    return out


def compute_true_peak_db(audio: np.ndarray, oversample: int = 4) -> float:
    """Estimate True Peak (dBTP) via 4x polyphase oversampling."""
    from scipy.signal import resample_poly

    if len(audio) == 0:
        return -120.0
    # Process in chunks to keep memory small on long tracks
    chunk_size = 44100 * 30
    max_val = 0.0
    for start in range(0, len(audio), chunk_size):
        chunk = audio[start : start + chunk_size]
        up = resample_poly(chunk, oversample, 1, axis=0)
        peak = float(np.max(np.abs(up)))
        if peak > max_val:
            max_val = peak
    return 20.0 * np.log10(max(max_val, 1e-12))


def measure_integrated_lufs(audio: np.ndarray, sr: int) -> float:
    """Measure EBU R128 / ITU-R BS.1770-4 integrated loudness in LUFS."""
    import pyloudnorm as pyln

    meter = pyln.Meter(sr)
    return float(meter.integrated_loudness(np.asarray(audio, dtype=np.float64)))


def _ffmpeg_true_peak_limit(audio: np.ndarray, sr: int, ceiling_db: float, release_ms: float = 50.0) -> np.ndarray:
    """Apply clean 4x-oversampled lookahead brickwall limiting via ffmpeg alimiter over stdin/stdout (0 temp disk)."""
    arr = np.ascontiguousarray(audio, dtype=np.float32)
    limit_lin = min(0.999, 10.0 ** (ceiling_db / 20.0))
    os_sr = sr * 4
    af = (
        f"aresample={os_sr}:resampler=soxr:precision=24,"
        f"alimiter=level_in=1:level_out=1:limit={limit_lin:.6f}:attack=3:release={release_ms:.1f}:level=disabled:asc=1,"
        f"aresample={sr}:resampler=soxr:precision=24"
    )
    cmd = [
        FFMPEG_BIN,
        "-v",
        "error",
        "-f",
        "f32le",
        "-ar",
        str(sr),
        "-ac",
        "2",
        "-i",
        "pipe:0",
        "-af",
        af,
        "-f",
        "f32le",
        "-ar",
        str(sr),
        "-ac",
        "2",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, input=arr.tobytes(), capture_output=True, check=True)
    out = np.frombuffer(proc.stdout, dtype=np.float32)
    n = len(out) // 2
    out = out[: n * 2].reshape(n, 2).copy()
    # Preserve exact sample length
    if len(out) > len(arr):
        out = out[: len(arr)]
    elif len(out) < len(arr):
        out = np.pad(out, ((0, len(arr) - len(out)), (0, 0)))
    return out


def master_loudness_and_limit(
    audio: np.ndarray,
    sr: int,
    target_lufs: float = -8.5,
    ceiling_db: float = -1.0,
    release_ms: float = 65.0,
) -> np.ndarray:
    """Fast & exact LUFS mastering: quick 44.1kHz gain convergence + single final 4x-oversampled alimiter pass."""
    from pedalboard import Gain, Limiter, Pedalboard

    x = np.asarray(audio, dtype=np.float32)
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)

    current_lufs = measure_integrated_lufs(x, sr)
    drive_db = (target_lufs - current_lufs) if (np.isfinite(current_lufs) and current_lufs > -70.0) else 0.0

    # Small headroom margin so MP3 320k CBR inter-sample peaks stay <= ceiling_db
    safe_ceiling = ceiling_db - 0.15

    # Fast 44.1 kHz gain calibration (~1-2s total) to land right near target_lufs
    y_pre = x
    for _ in range(3):
        board = Pedalboard([
            Gain(gain_db=float(drive_db)),
            Limiter(threshold_db=float(safe_ceiling), release_ms=float(release_ms)),
        ])
        y_pre = board(x.T, sr).T
        measured = measure_integrated_lufs(y_pre, sr)
        if not np.isfinite(measured) or abs(target_lufs - measured) < 0.12:
            break
        drive_db += (target_lufs - measured) * 1.15

    # Single final 4x-oversampled ffmpeg alimiter pass for exact brickwall True Peak ceiling
    board_final = Pedalboard([
        Gain(gain_db=float(drive_db)),
        Limiter(threshold_db=float(safe_ceiling + 0.35), release_ms=float(release_ms)),
    ])
    y_final = _ffmpeg_true_peak_limit(board_final(x.T, sr).T, sr, ceiling_db=safe_ceiling, release_ms=release_ms)

    # One quick correction pass ONLY if alimiter shifted LUFS by > 0.25 LU
    final_lufs = measure_integrated_lufs(y_final, sr)
    if np.isfinite(final_lufs) and abs(target_lufs - final_lufs) > 0.25:
        drive_db += (target_lufs - final_lufs) * 1.25
        board_corr = Pedalboard([
            Gain(gain_db=float(drive_db)),
            Limiter(threshold_db=float(safe_ceiling + 0.35), release_ms=float(release_ms)),
        ])
        y_final = _ffmpeg_true_peak_limit(board_corr(x.T, sr).T, sr, ceiling_db=safe_ceiling, release_ms=release_ms)

    return np.asarray(y_final, dtype=np.float64)
