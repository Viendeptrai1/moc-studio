"""Track editing commands: single-edit, seamless-loop, and speed-up."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import soundfile as sf
from scipy.signal import correlate

from .analyze import analyze_file, print_analysis_report
from .common import (
    FFMPEG_BIN,
    TMP_DIR,
    compute_true_peak_db,
    ensure_dirs,
    format_time,
    load_audio,
    master_loudness_and_limit,
    measure_integrated_lufs,
    parse_time,
    resolve_output_path,
    save_mp3,
)


def _snap_to_zero_crossing(audio: np.ndarray, idx: int, sr: int, window_ms: float = 15.0) -> int:
    """Find the sample near idx with minimum stereo amplitude (cleanest zero-crossing)."""
    half = int(sr * window_ms / 1000.0)
    lo = max(0, idx - half)
    hi = min(len(audio) - 1, idx + half)
    if hi <= lo:
        return max(0, min(len(audio) - 1, idx))
    seg = audio[lo : hi + 1]
    energy = np.abs(seg[:, 0]) + np.abs(seg[:, 1])
    best = int(np.argmin(energy))
    return lo + best


def _snap_to_beat(mono: np.ndarray, sr: int, target_sec: float, window_sec: float = 0.35) -> float:
    """Snap a timestamp to the nearest detected beat within +/- window_sec."""
    # Analyze local 16s slice around target_sec for speed and local accuracy
    margin = 10.0
    s0 = max(0.0, target_sec - margin)
    s1 = min(len(mono) / sr, target_sec + margin)
    seg = mono[int(s0 * sr) : int(s1 * sr)]
    if len(seg) < sr * 2:
        return target_sec

    y22 = librosa.resample(seg, orig_sr=sr, target_sr=22050) if sr != 22050 else seg
    onset_env = librosa.onset.onset_strength(y=y22, sr=22050)
    _, beats = librosa.beat.beat_track(onset_envelope=onset_env, sr=22050, start_bpm=140.0)
    if len(beats) == 0:
        return target_sec

    beat_times = librosa.frames_to_time(beats, sr=22050) + s0
    diffs = np.abs(beat_times - target_sec)
    nearest_idx = int(np.argmin(diffs))
    if diffs[nearest_idx] <= window_sec:
        return float(beat_times[nearest_idx])
    return target_sec


def _apply_smooth_fades(audio: np.ndarray, sr: int, fade_in_sec: float, fade_out_sec: float) -> np.ndarray:
    """Apply smooth raised-cosine (Hann) intro/outro fades."""
    out = audio.copy()
    n = len(out)
    if fade_in_sec > 0:
        fi = min(int(round(fade_in_sec * sr)), n // 2)
        if fi > 1:
            curve = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fi)))[:, None]
            out[:fi] *= curve
    if fade_out_sec > 0:
        fo = min(int(round(fade_out_sec * sr)), n // 2)
        if fo > 1:
            curve = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fo)))[:, None]
            out[-fo:] *= curve
    return out


def run_single_edit(
    input_path: str,
    start: str | float | None = None,
    end: str | float | None = None,
    output_path: str | None = None,
    fade_in: float = 0.03,
    fade_out: float = 0.25,
    snap_beat: bool = True,
    snap_window: float = 0.35,
    declip: bool = True,
    target_lufs: float | None = None,
    ceiling_db: float = -1.0,
    title: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Cut a track cleanly on beat & zero-crossing, smooth fades, remove clipping, export MP3 320k."""
    src = Path(input_path).expanduser().resolve()
    audio, sr = load_audio(src, target_sr=44100)
    mono = 0.5 * (audio[:, 0] + audio[:, 1])
    total_sec = len(audio) / sr

    start_sec = parse_time(start) if start is not None else 0.0
    end_sec = parse_time(end) if end is not None else total_sec
    if start_sec < 0 or end_sec > total_sec + 0.05 or start_sec >= end_sec:
        raise ValueError(f"Invalid cut range: start={start_sec:.2f}s, end={end_sec:.2f}s (track={total_sec:.2f}s)")
    end_sec = min(end_sec, total_sec)

    if snap_beat:
        if start is not None and start_sec > 0.1:
            start_sec = _snap_to_beat(mono, sr, start_sec, window_sec=snap_window)
        if end is not None and end_sec < total_sec - 0.1:
            end_sec = _snap_to_beat(mono, sr, end_sec, window_sec=snap_window)

    i0 = _snap_to_zero_crossing(audio, int(round(start_sec * sr)), sr)
    i1 = _snap_to_zero_crossing(audio, int(round(end_sec * sr)), sr)
    if i1 <= i0:
        raise ValueError("Cut segment is empty after beat/zero-crossing snap.")

    segment = audio[i0:i1].copy()
    segment = _apply_smooth_fades(segment, sr, fade_in, fade_out)

    # Clean clipping / optional loudness match
    tp_before = compute_true_peak_db(segment)
    clipped_before = int(np.sum(np.abs(segment) >= 0.999))
    if target_lufs is not None:
        segment = master_loudness_and_limit(segment, sr, target_lufs=target_lufs, ceiling_db=ceiling_db)
    elif declip and (clipped_before > 0 or tp_before > ceiling_db):
        current_lufs = measure_integrated_lufs(segment, sr)
        safe_target = min(current_lufs, -7.5) if np.isfinite(current_lufs) else -8.5
        segment = master_loudness_and_limit(segment, sr, target_lufs=safe_target, ceiling_db=ceiling_db)

    suffix = f"Single Edit ({format_time(i0/sr).replace(':', 'm').split('.')[0]}-{format_time(i1/sr).replace(':', 'm').split('.')[0]})"
    out = resolve_output_path(output_path, src, suffix=suffix, overwrite=overwrite)
    save_mp3(
        segment,
        sr,
        out,
        source_path=src,
        title=title or out.stem,
        comment=f"Single Edit {format_time(i0/sr)}-{format_time(i1/sr)}",
    )

    print(f"\n[single-edit] Cut: {format_time(i0/sr)} -> {format_time(i1/sr)} ({(i1-i0)/sr:.2f}s)")
    print(f"[single-edit] Saved: {out}")
    report = analyze_file(out, include_structure=False)
    print_analysis_report(report)
    return out


def _best_stereo_match(
    audio: np.ndarray,
    ref_start: int,
    xfade_samples: int,
    search_start: int,
    search_end: int,
) -> tuple[int, float]:
    """Find exact sample offset in [search_start, search_end] maximizing stereo normalized correlation r."""
    A = audio[ref_start : ref_start + xfade_samples]
    energy_A = float(np.sum(A * A))
    if energy_A < 1e-12:
        return search_start, 0.0

    # Window in audio that covers all candidate starts j in [search_start, search_end]
    s_lo = max(0, search_start)
    s_hi = min(len(audio) - xfade_samples, search_end)
    if s_hi < s_lo:
        return s_lo, 0.0

    S = audio[s_lo : s_hi + xfade_samples]
    # Exact stereo dot product via FFT cross-correlation
    dot_L = correlate(S[:, 0], A[:, 0], mode="valid", method="fft")
    dot_R = correlate(S[:, 1], A[:, 1], mode="valid", method="fft")
    dot = dot_L + dot_R

    # Exact rolling stereo energy of S over windows of length xfade_samples
    sq = S[:, 0] * S[:, 0] + S[:, 1] * S[:, 1]
    csum = np.concatenate(([0.0], np.cumsum(sq)))
    energy_B = csum[xfade_samples:] - csum[:-xfade_samples]

    denom = np.sqrt(np.maximum(energy_A * energy_B, 1e-20))
    corr = dot / denom

    best_rel = int(np.argmax(corr))
    return s_lo + best_rel, float(corr[best_rel])


def run_seamless_loop(
    input_path: str,
    start: str | float | None = None,
    end: str | float | None = None,
    crossfade: float = 2.0,
    search_window: float = 4.0,
    output_path: str | None = None,
    target_lufs: float | None = None,
    ceiling_db: float = -1.0,
    title: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create a sample-accurate phase-locked seamless loop exported as gapless MP3 (0-sample delta)."""
    src = Path(input_path).expanduser().resolve()
    audio, sr = load_audio(src, target_sr=44100)
    total_samples = len(audio)
    total_sec = total_samples / sr

    xfade_samples = max(int(round(crossfade * sr)), int(0.1 * sr))
    if total_samples < xfade_samples * 3:
        raise ValueError("Track is too short for the requested crossfade duration.")

    # Default loop region if omitted: skip first 5% / last 5% (or at least crossfade length)
    if start is not None:
        i0 = int(round(parse_time(start) * sr))
    else:
        i0 = min(max(xfade_samples, int(total_samples * 0.08)), total_samples // 3)

    if end is not None:
        approx_j0 = int(round(parse_time(end) * sr))
    else:
        approx_j0 = max(i0 + xfade_samples * 2, int(total_samples * 0.88))

    i0 = max(0, min(i0, total_samples - xfade_samples * 2))
    approx_j0 = max(i0 + xfade_samples * 2, min(approx_j0, total_samples - xfade_samples))

    # Choose tail-crossfade (preferred when i0 >= xfade_samples, keeps loop start clean)
    # or head-crossfade (when i0 < xfade_samples)
    use_tail_xfade = i0 >= xfade_samples
    search_rad = int(round(search_window * sr))

    if use_tail_xfade:
        # Match pre-roll [i0 - N : i0] against outro approach [j0 - N : j0]
        ref_start = i0 - xfade_samples
        s_start = max(i0 + xfade_samples, approx_j0 - search_rad) - xfade_samples
        s_end = min(total_samples, approx_j0 + search_rad) - xfade_samples
        best_outro_start, best_r = _best_stereo_match(audio, ref_start, xfade_samples, s_start, s_end)
        j0 = best_outro_start + xfade_samples

        loop_audio = audio[i0:j0].copy()
        w = np.linspace(0.0, 1.0, xfade_samples, endpoint=False)[:, None]
        outro_seg = audio[j0 - xfade_samples : j0]
        intro_preroll = audio[i0 - xfade_samples : i0]
        # Linear in-phase crossfade (no volume dip for phase-locked signals)
        loop_audio[-xfade_samples:] = (1.0 - w) * outro_seg + w * intro_preroll
        xfade_mode = "tail (in-phase linear)"
    else:
        # Match head [i0 : i0 + N] against post-roll [j0 : j0 + N]
        ref_start = i0
        s_start = max(i0 + xfade_samples, approx_j0 - search_rad)
        s_end = min(total_samples - xfade_samples, approx_j0 + search_rad)
        j0, best_r = _best_stereo_match(audio, ref_start, xfade_samples, s_start, s_end)

        loop_audio = audio[i0:j0].copy()
        w = np.linspace(0.0, 1.0, xfade_samples, endpoint=False)[:, None]
        post_seg = audio[j0 : j0 + xfade_samples]
        head_seg = audio[i0 : i0 + xfade_samples]
        loop_audio[:xfade_samples] = (1.0 - w) * post_seg + w * head_seg
        xfade_mode = "head (in-phase linear)"

    # Optional loudness / true peak guard (preserving exact sample count!)
    expected_samples = len(loop_audio)
    tp = compute_true_peak_db(loop_audio)
    if target_lufs is not None:
        loop_audio = master_loudness_and_limit(loop_audio, sr, target_lufs=target_lufs, ceiling_db=ceiling_db)
    elif tp > ceiling_db:
        trim = 10.0 ** ((ceiling_db - tp - 0.05) / 20.0)
        loop_audio = loop_audio * trim

    assert len(loop_audio) == expected_samples

    # Check seam continuity (sample delta between end of loop and start of loop)
    seam_jump = float(np.max(np.abs(loop_audio[-1] - loop_audio[0])))

    out = resolve_output_path(output_path, src, suffix="Seamless Loop", overwrite=overwrite)
    save_mp3(
        loop_audio,
        sr,
        out,
        source_path=src,
        title=title or out.stem,
        comment=f"Seamless Loop r={best_r:.4f} xfade={crossfade:.2f}s",
    )

    # Verify gapless decode exact sample length (target: 0 samples delta)
    decoded, dec_sr = load_audio(out, target_sr=sr)
    sample_delta = len(decoded) - expected_samples

    print(f"\n[seamless-loop] Loop range : {format_time(i0/sr)} -> {format_time(j0/sr)} ({expected_samples/sr:.3f}s)")
    print(f"[seamless-loop] Mode       : {xfade_mode}, crossfade={crossfade:.2f}s ({xfade_samples} samples)")
    print(f"[seamless-loop] Phase lock : stereo r = {best_r:+.4f} | seam jump = {seam_jump:.5f}")
    print(f"[seamless-loop] Gapless MP3: expected={expected_samples} samples, decoded={len(decoded)} samples (delta = {sample_delta:+d} samples)")
    print(f"[seamless-loop] Saved      : {out}")

    report = analyze_file(out, include_structure=False)
    print_analysis_report(report)
    return {
        "output": str(out),
        "stereo_phase_r": round(best_r, 4),
        "expected_samples": expected_samples,
        "decoded_samples": len(decoded),
        "sample_delta": sample_delta,
        "seam_jump": round(seam_jump, 6),
        "analysis": report,
    }


def run_speed_up(
    input_path: str,
    target_bpm: float | None = None,
    source_bpm: float | None = None,
    rate: float | None = None,
    mode: str = "rubberband",
    output_path: str | None = None,
    target_lufs: float | None = None,
    ceiling_db: float = -1.0,
    title: str | None = None,
    overwrite: bool = False,
) -> Path:
    """Change BPM using ffmpeg rubberband (percussive/crisp/laminar/formant-preserved) or CDJ pitch-up."""
    src = Path(input_path).expanduser().resolve()
    ensure_dirs()

    if rate is not None:
        ratio = float(rate)
        src_bpm_val = source_bpm
        tgt_bpm_val = round(source_bpm * ratio, 2) if source_bpm else None
    elif target_bpm is not None:
        if source_bpm is None:
            info = analyze_file(src, include_structure=False)
            src_bpm_val = float(info["tempo"]["bpm"])
        else:
            src_bpm_val = float(source_bpm)
        tgt_bpm_val = float(target_bpm)
        ratio = tgt_bpm_val / src_bpm_val
    else:
        raise ValueError("Provide either --target-bpm or --rate.")

    if not (0.5 <= ratio <= 2.0):
        raise ValueError(f"Tempo ratio {ratio:.4f} is outside safe range [0.5, 2.0].")

    sr = 44100
    with tempfile.NamedTemporaryFile(suffix=".wav", dir=TMP_DIR, delete=False) as tf:
        tmp_wav = Path(tf.name)

    try:
        if mode == "rubberband":
            af = (
                f"rubberband=tempo={ratio:.6f}:transients=crisp:"
                f"detector=percussive:phase=laminar:formant=preserved"
            )
            mode_tag = "Rubberband"
        elif mode == "cdj":
            new_sr = int(round(sr * ratio))
            af = f"aresample={sr},asetrate={new_sr},aresample={sr}:resampler=soxr:precision=28"
            mode_tag = "CDJ Pitch-Up"
        else:
            raise ValueError(f"Unsupported mode: {mode!r} (choose 'rubberband' or 'cdj')")

        cmd = [
            FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-vn",
            "-ar",
            str(sr),
            "-ac",
            "2",
            "-af",
            af,
            "-c:a",
            "pcm_f32le",
            str(tmp_wav),
        ]
        subprocess.run(cmd, check=True)
        audio, out_sr = sf.read(str(tmp_wav), dtype="float64", always_2d=True)
    finally:
        if tmp_wav.exists():
            os.unlink(tmp_wav)

    # Prevent transient overshoot clipping from time-stretching
    tp = compute_true_peak_db(audio)
    if target_lufs is not None:
        audio = master_loudness_and_limit(audio, out_sr, target_lufs=target_lufs, ceiling_db=ceiling_db)
    elif tp > ceiling_db:
        cur_lufs = measure_integrated_lufs(audio, out_sr)
        safe_lufs = min(cur_lufs, -7.5) if np.isfinite(cur_lufs) else -8.5
        audio = master_loudness_and_limit(audio, out_sr, target_lufs=safe_lufs, ceiling_db=ceiling_db)

    bpm_label = f"{tgt_bpm_val:.1f}BPM" if tgt_bpm_val else f"x{ratio:.3f}"
    suffix = f"{bpm_label} ({mode_tag})"
    out = resolve_output_path(output_path, src, suffix=suffix, overwrite=overwrite)
    save_mp3(
        audio,
        out_sr,
        out,
        source_path=src,
        title=title or out.stem,
        comment=f"Speed-up {mode_tag} ratio={ratio:.4f}",
    )

    print(f"\n[speed-up] Mode   : {mode_tag} | ratio = {ratio:.5f} (src={src_bpm_val} -> target={tgt_bpm_val})")
    print(f"[speed-up] Saved  : {out}")
    report = analyze_file(out, include_structure=False)
    print_analysis_report(report)
    return out
