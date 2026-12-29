"""Studio mastering commands: stem-master (Demucs 4-stem + Pedalboard) and ref-master (Matchering + Pedalboard)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from .analyze import analyze_file, print_analysis_report
from .common import (
    REF_TRACKS,
    TMP_DIR,
    compute_true_peak_db,
    ensure_dirs,
    load_audio,
    master_loudness_and_limit,
    resolve_output_path,
    save_mp3,
)


def _mono_below(audio: np.ndarray, sr: int, cutoff_hz: float = 140.0) -> np.ndarray:
    """Force frequencies below cutoff_hz strictly mono while preserving stereo above cutoff_hz."""
    nyq = sr * 0.5
    sos_lp = butter(4, cutoff_hz / nyq, btype="lowpass", output="sos")
    low = sosfiltfilt(sos_lp, audio, axis=0)
    high = audio - low
    low_mono = 0.5 * (low[:, 0] + low[:, 1])
    return np.stack([low_mono, low_mono], axis=1) + high


def _highpass_np(audio: np.ndarray, sr: int, cutoff_hz: float) -> np.ndarray:
    nyq = sr * 0.5
    sos = butter(4, cutoff_hz / nyq, btype="highpass", output="sos")
    return sosfiltfilt(sos, audio, axis=0)


def _run_pb(board: Any, audio: np.ndarray, sr: int) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32)
    out = board(arr.T, sr).T
    return np.asarray(out, dtype=np.float64)


def separate_stems(
    audio: np.ndarray,
    sr: int,
    model_name: str = "htdemucs",
    device: str = "auto",
    shifts: int = 1,
    overlap: float = 0.25,
) -> tuple[dict[str, np.ndarray], str]:
    """Separate stereo audio into 4 stems (drums, bass, other, vocals) via Demucs on MPS/CPU."""
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    model = get_model(model_name)
    model.eval()
    model_sr = int(model.samplerate)
    if sr != model_sr:
        import librosa

        l_ch = librosa.resample(audio[:, 0], orig_sr=sr, target_sr=model_sr)
        r_ch = librosa.resample(audio[:, 1], orig_sr=sr, target_sr=model_sr)
        work_audio = np.stack([l_ch, r_ch], axis=1)
    else:
        work_audio = audio

    if device == "auto":
        selected_device = "mps" if torch.backends.mps.is_available() else "cpu"
    else:
        selected_device = device

    # Prepare tensor shape (channels=2, samples)
    wav = torch.from_numpy(work_audio.T.astype(np.float32))
    ref = wav.mean(0)
    ref_mean = ref.mean()
    ref_std = ref.std() + 1e-8
    wav_norm = (wav - ref_mean) / ref_std

    def _infer(dev: str) -> torch.Tensor:
        model.to(dev)
        with torch.no_grad():
            sources = apply_model(
                model,
                wav_norm[None].to(dev),
                shifts=shifts,
                split=True,
                overlap=overlap,
                progress=True,
                device=dev,
            )[0]
        return sources.cpu()

    used_device = selected_device
    try:
        sources = _infer(selected_device)
    except RuntimeError as exc:
        if selected_device == "mps":
            print(f"[demucs] MPS runtime issue ({exc}); falling back cleanly to CPU...")
            used_device = "cpu"
            sources = _infer("cpu")
        else:
            raise

    sources = sources * ref_std + ref_mean
    stems: dict[str, np.ndarray] = {}
    for idx, name in enumerate(model.sources):
        stem_np = sources[idx].numpy().T.astype(np.float64)
        if sr != model_sr:
            import librosa

            l_ch = librosa.resample(stem_np[:, 0], orig_sr=model_sr, target_sr=sr)
            r_ch = librosa.resample(stem_np[:, 1], orig_sr=model_sr, target_sr=sr)
            stem_np = np.stack([l_ch, r_ch], axis=1)
            # Match original length exactly
            if len(stem_np) > len(audio):
                stem_np = stem_np[: len(audio)]
            elif len(stem_np) < len(audio):
                stem_np = np.pad(stem_np, ((0, len(audio) - len(stem_np)), (0, 0)))
        stems[name] = stem_np

    return stems, used_device


def run_stem_master(
    input_path: str,
    output_path: str | None = None,
    model_name: str = "htdemucs",
    device: str = "auto",
    shifts: int = 1,
    target_lufs: float = -8.5,
    ceiling_db: float = -1.0,
    sub_boost: float = 2.5,
    kick_boost: float = 1.8,
    hihat_boost: float = 2.2,
    vocal_gain: float = 0.5,
    widen_mono: bool = False,
    stereo_space: float = 0.0,
    keep_stems: bool = False,
    title: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """4-stem Demucs mastering: punchy sub/kick & crisp hi-hats with 100% clean vocals and safe stereo space."""
    from pedalboard import (
        Compressor,
        Gain,
        HighShelfFilter,
        HighpassFilter,
        LowShelfFilter,
        PeakFilter,
        Pedalboard,
        Reverb,
    )

    src = Path(input_path).expanduser().resolve()
    ensure_dirs()
    audio, sr = load_audio(src, target_sr=44100)

    # Check source stereo profile
    pre_corr = float(
        np.sum(audio[:, 0] * audio[:, 1])
        / max(np.sqrt(np.sum(audio[:, 0] ** 2) * np.sum(audio[:, 1] ** 2)), 1e-12)
    )
    is_mono_source = pre_corr > 0.995

    print(f"[stem-master] Separating 4 stems using {model_name} (device={device})...")
    stems, used_device = separate_stems(audio, sr, model_name=model_name, device=device, shifts=shifts)
    print(f"[stem-master] Demucs completed on {used_device.upper()} -> stems: {list(stems.keys())}")

    if keep_stems:
        stem_dir = TMP_DIR / "stems" / src.stem
        stem_dir.mkdir(parents=True, exist_ok=True)
        for name, data in stems.items():
            sf.write(str(stem_dir / f"{name}.wav"), data.astype(np.float32), sr, subtype="PCM_24")
        print(f"[stem-master] Saved separated stems to: {stem_dir}")

    # 1. BASS STEM: thick chest-hitting sub (35-110 Hz), tight control, dead-center mono below 140 Hz
    bass_board = Pedalboard([
        HighpassFilter(cutoff_frequency_hz=30.0),
        LowShelfFilter(cutoff_frequency_hz=95.0, gain_db=float(sub_boost), q=0.75),
        PeakFilter(cutoff_frequency_hz=58.0, gain_db=float(sub_boost * 0.45), q=1.1),
        Compressor(threshold_db=-16.0, ratio=2.4, attack_ms=15.0, release_ms=90.0),
    ])
    bass = _mono_below(_run_pb(bass_board, stems["bass"], sr), sr, cutoff_hz=140.0)

    # 2. DRUMS STEM: punchy kick (55-100 Hz) + crisp "trap trap" hi-hat sheen (6.5-15 kHz)
    drums_board = Pedalboard([
        HighpassFilter(cutoff_frequency_hz=32.0),
        PeakFilter(cutoff_frequency_hz=68.0, gain_db=float(kick_boost), q=1.0),
        HighShelfFilter(cutoff_frequency_hz=7200.0, gain_db=float(hihat_boost), q=0.707),
        PeakFilter(cutoff_frequency_hz=10500.0, gain_db=float(hihat_boost * 0.45), q=1.2),
    ])
    drums = _mono_below(_run_pb(drums_board, stems["drums"], sr), sr, cutoff_hz=140.0)

    # 3. VOCALS STEM: strictly clean, zero bass pumping, zero squashing, centered naturally
    vocals_board = Pedalboard([
        HighpassFilter(cutoff_frequency_hz=90.0),
        Gain(gain_db=float(vocal_gain)),
    ])
    vocals = _run_pb(vocals_board, stems["vocals"], sr)

    # 4. OTHER STEM (synths/chords/leads): carve sub space, clean upper sparkle
    other_board = Pedalboard([
        HighpassFilter(cutoff_frequency_hz=115.0),
        HighShelfFilter(cutoff_frequency_hz=8500.0, gain_db=float(hihat_boost * 0.35), q=0.707),
    ])
    other = _run_pb(other_board, stems["other"], sr)

    # 5. SAFE STEREO SPACE FOR MONO SOURCES (Rule #1: NEVER all-pass/Haas on full mix;
    #    keep vocals + bass + kick dead-center, add subtle natural stereo room ONLY to other & drums highs)
    space_amt = stereo_space if stereo_space > 0 else (1.0 if widen_mono else 0.0)
    if space_amt > 0:
        if not is_mono_source and widen_mono and stereo_space == 0.0:
            print(f"[stem-master] Source already stereo (r={pre_corr:+.3f}); applying gentle space={space_amt:.2f} to other/hi-hats only.")
        else:
            print(f"[stem-master] Adding clean stereo space ({space_amt:.2f}) to other (>250Hz) & drum highs (>3.5kHz); vocals+bass+kick stay dead-center.")

        other_hi = _highpass_np(other, sr, 250.0)
        other_room = _run_pb(
            Pedalboard([
                Reverb(
                    room_size=0.32,
                    damping=0.65,
                    wet_level=float(min(0.25, 0.14 * space_amt)),
                    dry_level=0.0,
                    width=1.0,
                )
            ]),
            other_hi,
            sr,
        )
        # Keep only stereo side + subtle wet from room so center doesn't get muddy
        other = other + other_room

        drums_hi = _highpass_np(drums, sr, 3500.0)
        drums_room = _run_pb(
            Pedalboard([
                Reverb(
                    room_size=0.20,
                    damping=0.55,
                    wet_level=float(min(0.20, 0.10 * space_amt)),
                    dry_level=0.0,
                    width=1.0,
                )
            ]),
            drums_hi,
            sr,
        )
        drums = drums + drums_room

    # Sum stems cleanly + master bus sub-rumble filter + loudness/true-peak limiter
    mix = bass + drums + vocals + other
    mix = _run_pb(Pedalboard([HighpassFilter(cutoff_frequency_hz=28.0)]), mix, sr)
    mastered = master_loudness_and_limit(mix, sr, target_lufs=target_lufs, ceiling_db=ceiling_db)

    out = resolve_output_path(output_path, src, suffix="Stem Master", overwrite=overwrite)
    save_mp3(
        mastered,
        sr,
        out,
        source_path=src,
        title=title or out.stem,
        comment=f"Stem Master ({model_name}/{used_device}) target={target_lufs}LUFS",
    )

    print(f"\n[stem-master] Saved: {out}")
    report = analyze_file(out, include_structure=False)
    print_analysis_report(report)
    return {"output": str(out), "device": used_device, "analysis": report}


def run_ref_master(
    input_path: str,
    ref: str = "vutke8",
    output_path: str | None = None,
    mix: float = 1.0,
    target_lufs: float | None = None,
    ceiling_db: float = -1.0,
    sub_boost: float = 0.0,
    hihat_boost: float = 0.0,
    title: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Reference mastering using Matchering + Pedalboard finishing pass."""
    import matchering as mg
    from pedalboard import HighShelfFilter, HighpassFilter, LowShelfFilter, Pedalboard

    src = Path(input_path).expanduser().resolve()
    ensure_dirs()

    if ref.lower() in REF_TRACKS:
        ref_path = REF_TRACKS[ref.lower()]
    else:
        ref_path = Path(ref).expanduser().resolve()
    if not ref_path.exists():
        raise FileNotFoundError(f"Reference track not found: {ref_path}")

    print(f"[ref-master] Target   : {src.name}")
    print(f"[ref-master] Reference: {ref_path.name}")

    # Decode both to clean 44.1kHz stereo WAV so matchering works on any format/encoding
    tgt_audio, sr = load_audio(src, target_sr=44100)
    ref_audio, _ = load_audio(ref_path, target_sr=44100)

    with tempfile.TemporaryDirectory(dir=TMP_DIR) as td:
        td_path = Path(td)
        tgt_wav = td_path / "target.wav"
        ref_wav = td_path / "reference.wav"
        out_wav = td_path / "matched.wav"

        sf.write(str(tgt_wav), tgt_audio.astype(np.float32), sr, subtype="PCM_24")
        sf.write(str(ref_wav), ref_audio.astype(np.float32), sr, subtype="PCM_24")

        mg.process(
            target=str(tgt_wav),
            reference=str(ref_wav),
            results=[mg.pcm24(str(out_wav))],
        )
        matched, out_sr = sf.read(str(out_wav), dtype="float64", always_2d=True)

    # Optional parallel blend with original (useful when reference is extreme)
    if 0.0 < mix < 1.0:
        min_len = min(len(matched), len(tgt_audio))
        # Gain-match original to matched RMS before blending
        rms_m = float(np.sqrt(np.mean(matched[:min_len] ** 2))) + 1e-12
        rms_t = float(np.sqrt(np.mean(tgt_audio[:min_len] ** 2))) + 1e-12
        tgt_scaled = tgt_audio[:min_len] * (rms_m / rms_t)
        matched = mix * matched[:min_len] + (1.0 - mix) * tgt_scaled

    # Optional Pedalboard polish
    plugins: list[Any] = [HighpassFilter(cutoff_frequency_hz=28.0)]
    if abs(sub_boost) > 0.01:
        plugins.append(LowShelfFilter(cutoff_frequency_hz=95.0, gain_db=float(sub_boost), q=0.75))
    if abs(hihat_boost) > 0.01:
        plugins.append(HighShelfFilter(cutoff_frequency_hz=7200.0, gain_db=float(hihat_boost), q=0.707))
    if len(plugins) > 1:
        matched = _run_pb(Pedalboard(plugins), matched, out_sr)

    # Loudness & True Peak ceiling enforcement
    tp = compute_true_peak_db(matched)
    if target_lufs is not None:
        matched = master_loudness_and_limit(matched, out_sr, target_lufs=target_lufs, ceiling_db=ceiling_db)
    elif tp > ceiling_db:
        trim = 10.0 ** ((ceiling_db - tp - 0.05) / 20.0)
        matched = matched * trim

    ref_tag = ref if ref.lower() in REF_TRACKS else ref_path.stem[:20]
    out = resolve_output_path(output_path, src, suffix=f"Ref Master ({ref_tag})", overwrite=overwrite)
    save_mp3(
        matched,
        out_sr,
        out,
        source_path=src,
        title=title or out.stem,
        comment=f"Ref Master via Matchering ref={ref_path.name}",
    )

    print(f"\n[ref-master] Saved: {out}")
    report = analyze_file(out, include_structure=False)
    print_analysis_report(report)
    return {"output": str(out), "reference": str(ref_path), "analysis": report}
