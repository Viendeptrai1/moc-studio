"""Studio-grade track analyzer: BPM, Key, Stereo, Bandwidth, LUFS/TP/LRA, Clipping, and Structure."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import pyloudnorm as pyln
from scipy.signal import butter, sosfilt

from .common import (
    FFMPEG_BIN,
    compute_true_peak_db,
    format_mmss,
    load_audio,
    probe_audio_info,
)

# Krumhansl-Schmuckler key profiles
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_PITCH_CLASSES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

_CAMELOT_MAJOR = ["8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B"]
_CAMELOT_MINOR = ["5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A"]


def _bandpass(audio: np.ndarray, sr: int, low: float | None, high: float | None) -> np.ndarray:
    nyq = sr * 0.5
    if low is not None and high is not None:
        sos = butter(4, [max(1.0, low) / nyq, min(nyq * 0.99, high) / nyq], btype="bandpass", output="sos")
    elif low is not None:
        sos = butter(4, max(1.0, low) / nyq, btype="highpass", output="sos")
    elif high is not None:
        sos = butter(4, min(nyq * 0.99, high) / nyq, btype="lowpass", output="sos")
    else:
        return audio
    return sosfilt(sos, audio, axis=0)


def _stereo_metrics(audio: np.ndarray, sr: int) -> dict[str, Any]:
    L = audio[:, 0]
    R = audio[:, 1]
    denom = float(np.sqrt(np.sum(L * L) * np.sum(R * R)))
    corr = float(np.sum(L * R) / denom) if denom > 1e-12 else 1.0

    mid = 0.5 * (L + R)
    side = 0.5 * (L - R)
    rms_mid = float(np.sqrt(np.mean(mid * mid)))
    rms_side = float(np.sqrt(np.mean(side * side)))
    side_minus_mid_db = 20.0 * np.log10(max(rms_side, 1e-12) / max(rms_mid, 1e-12))

    # Per-band correlation
    def _band_corr(lo: float | None, hi: float | None) -> float:
        b = _bandpass(audio, sr, lo, hi)
        bL, bR = b[:, 0], b[:, 1]
        d = float(np.sqrt(np.sum(bL * bL) * np.sum(bR * bR)))
        return float(np.sum(bL * bR) / d) if d > 1e-12 else 1.0

    corr_sub = _band_corr(20.0, 120.0)
    corr_mid = _band_corr(120.0, 4000.0)
    corr_high = _band_corr(4000.0, 16000.0)

    is_mono = corr > 0.995 or side_minus_mid_db < -32.0
    if is_mono:
        verdict = "MONO (effectively single-channel)"
    elif corr < 0.0:
        verdict = "PHASE ISSUE (negative correlation)"
    elif corr < 0.45:
        verdict = "VERY WIDE (check mono compatibility)"
    elif corr <= 0.85:
        verdict = "TRUE STEREO (club/headphone sweet spot)"
    else:
        verdict = "NARROW STEREO"

    return {
        "lr_correlation": round(corr, 3),
        "side_minus_mid_db": round(side_minus_mid_db, 2),
        "corr_sub_20_120hz": round(corr_sub, 3),
        "corr_mid_120_4khz": round(corr_mid, 3),
        "corr_high_4_16khz": round(corr_high, 3),
        "is_mono": bool(is_mono),
        "verdict": verdict,
    }


def _estimate_bpm(mono: np.ndarray, sr: int) -> dict[str, Any]:
    # Downsample to 22050 for fast, accurate onset/tempo tracking
    if sr != 22050:
        y = librosa.resample(mono, orig_sr=sr, target_sr=22050)
        y_sr = 22050
    else:
        y = mono
        y_sr = sr

    onset_env = librosa.onset.onset_strength(y=y, sr=y_sr)
    # Bias prior gently toward electronic/EDM/Vinahouse range (115-160 BPM) when ambiguous
    tempo_default, beats = librosa.beat.beat_track(onset_envelope=onset_env, sr=y_sr, start_bpm=140.0)
    bpm_raw = float(np.atleast_1d(tempo_default)[0])

    # Also compute un-biased tempo estimate from tempogram peak
    tempi = librosa.feature.tempo(onset_envelope=onset_env, sr=y_sr, start_bpm=140.0, aggregate=None)
    bpm_median = float(np.median(tempi)) if len(tempi) > 0 else bpm_raw

    # Normalize half-time detections (e.g., 71 BPM -> 142 BPM for dance/Vinahouse)
    bpm = bpm_raw
    half_time_adjusted = False
    if 60.0 <= bpm < 85.0:
        bpm = bpm * 2.0
        half_time_adjusted = True
    elif bpm > 175.0:
        bpm = bpm * 0.5
        half_time_adjusted = True

    return {
        "bpm": round(bpm, 2),
        "raw_bpm": round(bpm_raw, 2),
        "median_bpm": round(bpm_median, 2),
        "half_time_adjusted": half_time_adjusted,
        "beat_count": int(len(beats)),
    }


def _estimate_key(mono: np.ndarray, sr: int) -> dict[str, Any]:
    if sr != 22050:
        y = librosa.resample(mono, orig_sr=sr, target_sr=22050)
        y_sr = 22050
    else:
        y = mono
        y_sr = sr

    # Use harmonic component for cleaner key estimation on heavy-kick EDM
    y_harm = librosa.effects.harmonic(y)
    chroma = librosa.feature.chroma_cqt(y=y_harm, sr=y_sr)
    chroma_mean = np.mean(chroma, axis=1)
    if np.sum(chroma_mean) < 1e-9:
        return {"key": "Unknown", "camelot": "?", "confidence": 0.0}

    best_score = -2.0
    best_name = "C Major"
    best_camelot = "8B"
    scores = []

    for i in range(12):
        maj_rot = np.roll(_MAJOR_PROFILE, i)
        min_rot = np.roll(_MINOR_PROFILE, i)
        c_maj = float(np.corrcoef(chroma_mean, maj_rot)[0, 1])
        c_min = float(np.corrcoef(chroma_mean, min_rot)[0, 1])
        scores.append((c_maj, f"{_PITCH_CLASSES[i]} Major", _CAMELOT_MAJOR[i]))
        scores.append((c_min, f"{_PITCH_CLASSES[i]} Minor", _CAMELOT_MINOR[i]))

    scores.sort(key=lambda x: x[0], reverse=True)
    best_score, best_name, best_camelot = scores[0]
    second_score, second_name, second_camelot = scores[1]

    return {
        "key": best_name,
        "camelot": best_camelot,
        "confidence": round(best_score, 3),
        "runner_up": f"{second_name} ({second_camelot})",
    }


def _spectral_bandwidth_and_bands(mono: np.ndarray, sr: int) -> dict[str, Any]:
    # Average Welch power spectrum across the track
    from scipy.signal import welch

    nperseg = 8192
    freqs, psd = welch(mono, fs=sr, nperseg=nperseg)
    psd_db = 10.0 * np.log10(np.maximum(psd, 1e-20))
    peak_db = float(np.max(psd_db[freqs >= 30.0])) if np.any(freqs >= 30.0) else float(np.max(psd_db))

    # Effective high-frequency cutoff where average PSD stays above peak - 48 dB
    above = freqs[psd_db >= (peak_db - 48.0)]
    cutoff_hz = float(above[-1]) if len(above) > 0 else 0.0

    # Spectral bands (RMS dBFS)
    bands_def = [
        ("sub_20_60hz", 20.0, 60.0),
        ("bass_60_120hz", 60.0, 120.0),
        ("low_mid_120_400hz", 120.0, 400.0),
        ("mid_400_2500hz", 400.0, 2500.0),
        ("presence_2500_6500hz", 2500.0, 6500.0),
        ("hihat_air_6500_15000hz", 6500.0, 15000.0),
        ("ultra_15000_20000hz", 15000.0, min(20000.0, sr * 0.49)),
    ]
    df = freqs[1] - freqs[0]
    bands_db: dict[str, float] = {}
    for name, lo, hi in bands_def:
        mask = (freqs >= lo) & (freqs < hi)
        if np.any(mask):
            power = float(np.sum(psd[mask]) * df)
            bands_db[name] = round(10.0 * np.log10(max(power, 1e-20)), 2)
        else:
            bands_db[name] = -120.0

    if cutoff_hz >= 19000:
        bw_note = "Full bandwidth (~20 kHz, clean 320kbps/lossless)"
    elif cutoff_hz >= 16500:
        bw_note = f"Good bandwidth (~{cutoff_hz/1000:.1f} kHz, standard streaming/MP3)"
    else:
        bw_note = f"Limited bandwidth (~{cutoff_hz/1000:.1f} kHz, low-bitrate source)"

    return {
        "effective_cutoff_khz": round(cutoff_hz / 1000.0, 2),
        "bandwidth_note": bw_note,
        "bands_dbfs": bands_db,
    }


def _ffmpeg_ebur128(path: Path) -> dict[str, float | None]:
    """Use ffmpeg ebur128 filter to extract official LRA (Loudness Range) and True Peak."""
    cmd = [
        FFMPEG_BIN,
        "-nostats",
        "-i",
        str(path),
        "-filter_complex",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    text = res.stderr

    def _find(pattern: str) -> float | None:
        matches = re.findall(pattern, text)
        return float(matches[-1]) if matches else None

    # Parse Summary block at the end of stderr
    summary_idx = text.rfind("Summary:")
    summary = text[summary_idx:] if summary_idx != -1 else text

    i_match = re.search(r"I:\s*([-\d.]+)\s*LUFS", summary)
    lra_match = re.search(r"LRA:\s*([-\d.]+)\s*LU", summary)
    tp_match = re.search(r"Peak:\s*([-\d.]+)\s*dBFS", summary)

    return {
        "ffmpeg_lufs": float(i_match.group(1)) if i_match else None,
        "lra_lu": float(lra_match.group(1)) if lra_match else None,
        "ffmpeg_true_peak_dbtp": float(tp_match.group(1)) if tp_match else None,
    }


def _clipping_stats(audio: np.ndarray, threshold: float = 0.999) -> dict[str, Any]:
    abs_a = np.abs(audio)
    clipped_mask = abs_a >= threshold
    total_clipped_samples = int(np.sum(clipped_mask))
    # Hard clipping events = >= 3 consecutive clipped samples on any channel
    hard_clip_events = 0
    for ch in range(audio.shape[1]):
        m = clipped_mask[:, ch].astype(np.int8)
        if np.any(m):
            padded = np.concatenate(([0], m, [0]))
            diffs = np.diff(padded)
            starts = np.where(diffs == 1)[0]
            ends = np.where(diffs == -1)[0]
            runs = ends - starts
            hard_clip_events += int(np.sum(runs >= 3))

    return {
        "clipped_samples": total_clipped_samples,
        "hard_clip_runs_ge3": hard_clip_events,
        "clipped_percent": round(100.0 * total_clipped_samples / max(audio.size, 1), 4),
    }


def _structure_map(audio: np.ndarray, sr: int) -> list[dict[str, Any]]:
    """Build a Drop / Breakdown / Intro / Outro energy map in 2-second frames merged into sections."""
    mono = 0.5 * (audio[:, 0] + audio[:, 1])
    sub = _bandpass(mono[:, None], sr, 35.0, 120.0)[:, 0]

    win_sec = 2.0
    win = int(sr * win_sec)
    n_wins = max(1, len(mono) // win)
    if n_wins < 4:
        return [{"start": "00:00", "end": format_mmss(len(mono) / sr), "label": "FULL", "rms_db": -12.0, "sub_db": -15.0}]

    rms_vals = np.zeros(n_wins)
    sub_vals = np.zeros(n_wins)
    for i in range(n_wins):
        seg = mono[i * win : (i + 1) * win]
        s_seg = sub[i * win : (i + 1) * win]
        rms_vals[i] = 20.0 * np.log10(max(float(np.sqrt(np.mean(seg * seg))), 1e-10))
        sub_vals[i] = 20.0 * np.log10(max(float(np.sqrt(np.mean(s_seg * s_seg))), 1e-10))

    # Smooth over 3 windows (6 seconds) to avoid single-beat flicker
    kernel = np.ones(3) / 3.0
    rms_smooth = np.convolve(rms_vals, kernel, mode="same")
    sub_smooth = np.convolve(sub_vals, kernel, mode="same")

    # Classify relative to track's top-20% energy (drop reference)
    drop_rms_ref = float(np.percentile(rms_smooth, 82))
    drop_sub_ref = float(np.percentile(sub_smooth, 82))

    labels = []
    for i in range(n_wins):
        t = i * win_sec
        dur = len(mono) / sr
        r = rms_smooth[i]
        sb = sub_smooth[i]
        is_heavy = (r >= drop_rms_ref - 2.2) and (sb >= drop_sub_ref - 3.0)
        is_low = (r < drop_rms_ref - 5.5) or (sb < drop_sub_ref - 7.5)

        if i < max(2, int(0.08 * n_wins)) and not is_heavy:
            lbl = "INTRO"
        elif i >= n_wins - max(2, int(0.08 * n_wins)) and not is_heavy:
            lbl = "OUTRO"
        elif is_heavy:
            lbl = "DROP"
        elif is_low:
            lbl = "BREAKDOWN"
        else:
            lbl = "BUILD/GROOVE"
        labels.append(lbl)

    # Merge contiguous identical labels, swallowing tiny 1-window blips
    for i in range(1, len(labels) - 1):
        if labels[i - 1] == labels[i + 1] and labels[i] != labels[i - 1]:
            labels[i] = labels[i - 1]

    sections: list[dict[str, Any]] = []
    start_idx = 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start_idx]:
            end_sec = min(len(mono) / sr, i * win_sec)
            sections.append({
                "start": format_mmss(start_idx * win_sec),
                "end": format_mmss(end_sec),
                "start_sec": round(start_idx * win_sec, 1),
                "end_sec": round(end_sec, 1),
                "label": labels[start_idx],
                "rms_db": round(float(np.mean(rms_vals[start_idx:i])), 1),
                "sub_db": round(float(np.mean(sub_vals[start_idx:i])), 1),
            })
            start_idx = i

    return sections


def analyze_file(path: str | Path, include_structure: bool = True) -> dict[str, Any]:
    """Run full audio producer diagnostics on a file and return structured metrics."""
    p = Path(path)
    info = probe_audio_info(p)
    audio, sr = load_audio(p, target_sr=44100)
    mono = 0.5 * (audio[:, 0] + audio[:, 1])
    duration_sec = len(audio) / sr

    # Loudness & Peaks
    meter = pyln.Meter(sr)
    lufs = float(meter.integrated_loudness(audio))
    ebur = _ffmpeg_ebur128(p)
    sample_peak_db = 20.0 * np.log10(max(float(np.max(np.abs(audio))), 1e-12))
    rms_db = 20.0 * np.log10(max(float(np.sqrt(np.mean(audio * audio))), 1e-12))
    true_peak_db = ebur["ffmpeg_true_peak_dbtp"]
    if true_peak_db is None:
        true_peak_db = compute_true_peak_db(audio)

    result: dict[str, Any] = {
        "file": str(p),
        "filename": p.name,
        "duration_sec": round(duration_sec, 3),
        "duration_mmss": format_mmss(duration_sec),
        "samples": int(len(audio)),
        "sample_rate": sr,
        "source_codec": info["codec"],
        "source_bitrate_kbps": round(info["bit_rate"] / 1000.0, 1) if info["bit_rate"] else None,
        "tempo": _estimate_bpm(mono, sr),
        "key": _estimate_key(mono, sr),
        "loudness": {
            "integrated_lufs": round(lufs, 2),
            "ffmpeg_lufs": round(ebur["ffmpeg_lufs"], 2) if ebur["ffmpeg_lufs"] is not None else None,
            "lra_lu": round(ebur["lra_lu"], 2) if ebur["lra_lu"] is not None else None,
            "true_peak_dbtp": round(float(true_peak_db), 2),
            "sample_peak_dbfs": round(sample_peak_db, 2),
            "crest_factor_db": round(sample_peak_db - rms_db, 2),
        },
        "clipping": _clipping_stats(audio),
        "stereo": _stereo_metrics(audio, sr),
        "spectrum": _spectral_bandwidth_and_bands(mono, sr),
    }
    if include_structure:
        result["structure"] = _structure_map(audio, sr)
    return result


def print_analysis_report(report: dict[str, Any]) -> None:
    """Pretty-print studio diagnostics to stdout."""
    t = report["tempo"]
    k = report["key"]
    ld = report["loudness"]
    cl = report["clipping"]
    st = report["stereo"]
    sp = report["spectrum"]

    print(f"\n=== AUDIO ANALYSIS: {report['filename']} ===")
    print(f"Duration   : {report['duration_mmss']} ({report['duration_sec']:.2f}s, {report['samples']} samples @ {report['sample_rate']} Hz)")
    if report.get("source_bitrate_kbps"):
        print(f"Format     : {report['source_codec'].upper()} ~{report['source_bitrate_kbps']:.0f} kbps")
    print(f"Tempo      : {t['bpm']} BPM (raw={t['raw_bpm']}, median={t['median_bpm']})")
    print(f"Key        : {k['key']} [{k['camelot']}] (conf={k['confidence']}, alt={k.get('runner_up', '-')})")
    print(
        f"Loudness   : {ld['integrated_lufs']} LUFS | True Peak: {ld['true_peak_dbtp']} dBTP | "
        f"Sample Peak: {ld['sample_peak_dbfs']} dBFS | LRA: {ld['lra_lu']} LU | Crest: {ld['crest_factor_db']} dB"
    )
    print(
        f"Clipping   : {cl['clipped_samples']} samples ({cl['clipped_percent']}%) | "
        f"Hard clip runs (>=3): {cl['hard_clip_runs_ge3']}"
    )
    print(
        f"Stereo     : L/R r = {st['lr_correlation']:+.3f} | Side - Mid = {st['side_minus_mid_db']:+.2f} dB | "
        f"Sub r={st['corr_sub_20_120hz']:+.2f}, Mid r={st['corr_mid_120_4khz']:+.2f}, Hi r={st['corr_high_4_16khz']:+.2f} -> {st['verdict']}"
    )
    print(f"Bandwidth  : ~{sp['effective_cutoff_khz']} kHz ({sp['bandwidth_note']})")
    b = sp["bands_dbfs"]
    print(
        f"Bands dBFS : Sub(20-60)={b['sub_20_60hz']} | Bass(60-120)={b['bass_60_120hz']} | "
        f"LowMid={b['low_mid_120_400hz']} | Mid={b['mid_400_2500hz']} | "
        f"Pres={b['presence_2500_6500hz']} | HiHat(6.5-15k)={b['hihat_air_6500_15000hz']}"
    )
    if "structure" in report:
        print("Structure  :")
        for sec in report["structure"]:
            print(
                f"  {sec['start']} - {sec['end']}  {sec['label']:<13} "
                f"(RMS {sec['rms_db']:+5.1f} dB, Sub {sec['sub_db']:+5.1f} dB)"
            )


def run_analyze(path: str, json_out: bool = False, no_structure: bool = False) -> dict[str, Any]:
    report = analyze_file(path, include_structure=not no_structure)
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_analysis_report(report)
    return report
