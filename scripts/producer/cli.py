#!/usr/bin/env python3
"""Unified CLI for Moc (MusicApp) Audio Producer Toolkit."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Support running as `python scripts/producer/cli.py ...` or `python -m scripts.producer ...`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.producer.analyze import run_analyze
from scripts.producer.download import run_download
from scripts.producer.edit import run_seamless_loop, run_single_edit, run_speed_up
from scripts.producer.master import run_ref_master, run_stem_master


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="producer",
        description="Moc (MusicApp) Audio Producer Toolkit — Download, Analyze, Edit, Loop, Speed-Up, Stem Master & Ref Master",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. download
    p_dl = sub.add_parser("download", help="Download YouTube/SoundCloud track into file_mp3/Downloads/ with cover & metadata")
    p_dl.add_argument("url", help="YouTube or SoundCloud URL")
    p_dl.add_argument("--subdir", default=None, help="Optional subfolder inside file_mp3/ (default: Downloads)")
    p_dl.add_argument("--filename", default=None, help="Custom output filename (without extension)")
    p_dl.add_argument("--cookies-from-browser", default=None, help="Browser name for cookies (e.g. chrome, safari)")
    p_dl.add_argument("--no-analyze", action="store_true", help="Skip automatic post-download analysis")

    # 2. analyze
    p_an = sub.add_parser("analyze", help="Inspect BPM, Key, Stereo, Bandwidth, LUFS/TP/LRA, Clipping & Structure")
    p_an.add_argument("input", help="Path to audio file")
    p_an.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_an.add_argument("--no-structure", action="store_true", help="Skip drop/breakdown structure map")

    # 3. single-edit
    p_ed = sub.add_parser("single-edit", help="Beat & zero-crossing cut, smooth fades, declip, MP3 320k with cover")
    p_ed.add_argument("input", help="Source audio file")
    p_ed.add_argument("--start", default=None, help="Start timestamp (e.g. 35:00, 35m00, 2100)")
    p_ed.add_argument("--end", default=None, help="End timestamp (e.g. 38:35, 38m35, 2315)")
    p_ed.add_argument("-o", "--output", default=None, help="Output MP3 path (defaults to file_mp3/Downloads/)")
    p_ed.add_argument("--fade-in", type=float, default=0.03, help="Intro fade-in seconds (default: 0.03)")
    p_ed.add_argument("--fade-out", type=float, default=0.25, help="Outro fade-out seconds (default: 0.25)")
    p_ed.add_argument("--no-snap-beat", action="store_true", help="Disable snapping cut points to nearest beat")
    p_ed.add_argument("--snap-window", type=float, default=0.35, help="Beat snap search window in seconds (default: 0.35)")
    p_ed.add_argument("--no-declip", action="store_true", help="Disable automatic clipping cleanup")
    p_ed.add_argument("--target-lufs", type=float, default=None, help="Optional target LUFS (e.g. -8.5)")
    p_ed.add_argument("--ceiling", type=float, default=-1.0, help="True Peak ceiling dBTP (default: -1.0)")
    p_ed.add_argument("--title", default=None, help="Override ID3 track title")
    p_ed.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")

    # 4. seamless-loop
    p_lp = sub.add_parser("seamless-loop", help="Sample-locked stereo phase-aligned loop + gapless MP3 (0-sample delta)")
    p_lp.add_argument("input", help="Source audio file")
    p_lp.add_argument("--start", default=None, help="Approximate loop start timestamp")
    p_lp.add_argument("--end", default=None, help="Approximate loop end timestamp")
    p_lp.add_argument("--crossfade", type=float, default=2.0, help="Linear in-phase crossfade duration in seconds (default: 2.0)")
    p_lp.add_argument("--search-window", type=float, default=4.0, help="Phase-lock search radius around end in seconds (default: 4.0)")
    p_lp.add_argument("-o", "--output", default=None, help="Output MP3 path (defaults to file_mp3/Downloads/)")
    p_lp.add_argument("--target-lufs", type=float, default=None, help="Optional target LUFS")
    p_lp.add_argument("--ceiling", type=float, default=-1.0, help="True Peak ceiling dBTP (default: -1.0)")
    p_lp.add_argument("--title", default=None, help="Override ID3 track title")
    p_lp.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")

    # 5. speed-up
    p_sp = sub.add_parser("speed-up", help="Change BPM via ffmpeg rubberband (percussive/formant) or CDJ pitch-up")
    p_sp.add_argument("input", help="Source audio file")
    p_sp.add_argument("--target-bpm", type=float, default=None, help="Target BPM (e.g. 142.5)")
    p_sp.add_argument("--source-bpm", type=float, default=None, help="Override detected source BPM")
    p_sp.add_argument("--rate", type=float, default=None, help="Direct speed multiplier (e.g. 1.05)")
    p_sp.add_argument("--mode", choices=["rubberband", "cdj"], default="rubberband", help="Tempo engine (default: rubberband)")
    p_sp.add_argument("-o", "--output", default=None, help="Output MP3 path (defaults to file_mp3/Downloads/)")
    p_sp.add_argument("--target-lufs", type=float, default=None, help="Optional target LUFS")
    p_sp.add_argument("--ceiling", type=float, default=-1.0, help="True Peak ceiling dBTP (default: -1.0)")
    p_sp.add_argument("--title", default=None, help="Override ID3 track title")
    p_sp.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")

    # 6. stem-master
    p_sm = sub.add_parser("stem-master", help="Demucs 4-stem AI separation + Vinahouse sub/hi-hat master with clean vocals")
    p_sm.add_argument("input", help="Source audio file")
    p_sm.add_argument("-o", "--output", default=None, help="Output MP3 path (defaults to file_mp3/Downloads/)")
    p_sm.add_argument("--model", choices=["htdemucs", "htdemucs_ft"], default="htdemucs", help="Demucs model (default: htdemucs)")
    p_sm.add_argument("--device", choices=["auto", "mps", "cpu"], default="auto", help="Inference device (default: auto -> MPS)")
    p_sm.add_argument("--shifts", type=int, default=1, help="Demucs random shift passes (1=fast, 2=higher quality)")
    p_sm.add_argument("--target-lufs", type=float, default=-8.5, help="Target integrated LUFS (default: -8.5)")
    p_sm.add_argument("--ceiling", type=float, default=-1.0, help="True Peak ceiling dBTP (default: -1.0)")
    p_sm.add_argument("--sub-boost", type=float, default=2.5, help="Sub-bass boost dB on bass stem 35-110Hz (default: 2.5)")
    p_sm.add_argument("--kick-boost", type=float, default=1.8, help="Kick punch boost dB on drums stem 55-100Hz (default: 1.8)")
    p_sm.add_argument("--hihat-boost", type=float, default=2.2, help="Hi-hat air/sparkle dB on drums 6.5-15kHz (default: 2.2)")
    p_sm.add_argument("--vocal-gain", type=float, default=0.5, help="Clean vocal stem gain dB (default: 0.5)")
    p_sm.add_argument("--widen-mono", action="store_true", help="Add clean stereo room ONLY to other & drum highs (keeps vocals/bass/kick centered)")
    p_sm.add_argument("--stereo-space", type=float, default=0.0, help="Stereo room intensity 0.0-1.5 on other/drum highs")
    p_sm.add_argument("--keep-stems", action="store_true", help="Save separated WAV stems into .producer-tmp/stems/")
    p_sm.add_argument("--title", default=None, help="Override ID3 track title")
    p_sm.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")

    # 7. ref-master
    p_rm = sub.add_parser("ref-master", help="Reference master using Matchering + Pedalboard")
    p_rm.add_argument("input", help="Source audio file")
    p_rm.add_argument("--ref", default="vutke8", help="Reference preset ('vutke8', 'giongto') or custom audio path")
    p_rm.add_argument("-o", "--output", default=None, help="Output MP3 path (defaults to file_mp3/Downloads/)")
    p_rm.add_argument("--mix", type=float, default=1.0, help="Dry/wet blend with Matchering result 0.0-1.0 (default: 1.0)")
    p_rm.add_argument("--target-lufs", type=float, default=None, help="Optional final LUFS override (e.g. -8.5)")
    p_rm.add_argument("--ceiling", type=float, default=-1.0, help="True Peak ceiling dBTP (default: -1.0)")
    p_rm.add_argument("--sub-boost", type=float, default=0.0, help="Optional post-match sub shelf dB")
    p_rm.add_argument("--hihat-boost", type=float, default=0.0, help="Optional post-match hi-hat shelf dB")
    p_rm.add_argument("--title", default=None, help="Override ID3 track title")
    p_rm.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "download":
        run_download(
            url=args.url,
            subdir=args.subdir,
            filename=args.filename,
            cookies_from_browser=args.cookies_from_browser,
            no_analyze=args.no_analyze,
        )
    elif args.command == "analyze":
        run_analyze(args.input, json_out=args.json, no_structure=args.no_structure)
    elif args.command == "single-edit":
        run_single_edit(
            input_path=args.input,
            start=args.start,
            end=args.end,
            output_path=args.output,
            fade_in=args.fade_in,
            fade_out=args.fade_out,
            snap_beat=not args.no_snap_beat,
            snap_window=args.snap_window,
            declip=not args.no_declip,
            target_lufs=args.target_lufs,
            ceiling_db=args.ceiling,
            title=args.title,
            overwrite=args.overwrite,
        )
    elif args.command == "seamless-loop":
        run_seamless_loop(
            input_path=args.input,
            start=args.start,
            end=args.end,
            crossfade=args.crossfade,
            search_window=args.search_window,
            output_path=args.output,
            target_lufs=args.target_lufs,
            ceiling_db=args.ceiling,
            title=args.title,
            overwrite=args.overwrite,
        )
    elif args.command == "speed-up":
        run_speed_up(
            input_path=args.input,
            target_bpm=args.target_bpm,
            source_bpm=args.source_bpm,
            rate=args.rate,
            mode=args.mode,
            output_path=args.output,
            target_lufs=args.target_lufs,
            ceiling_db=args.ceiling,
            title=args.title,
            overwrite=args.overwrite,
        )
    elif args.command == "stem-master":
        run_stem_master(
            input_path=args.input,
            output_path=args.output,
            model_name=args.model,
            device=args.device,
            shifts=args.shifts,
            target_lufs=args.target_lufs,
            ceiling_db=args.ceiling,
            sub_boost=args.sub_boost,
            kick_boost=args.kick_boost,
            hihat_boost=args.hihat_boost,
            vocal_gain=args.vocal_gain,
            widen_mono=args.widen_mono,
            stereo_space=args.stereo_space,
            keep_stems=args.keep_stems,
            title=args.title,
            overwrite=args.overwrite,
        )
    elif args.command == "ref-master":
        run_ref_master(
            input_path=args.input,
            ref=args.ref,
            output_path=args.output,
            mix=args.mix,
            target_lufs=args.target_lufs,
            ceiling_db=args.ceiling,
            sub_boost=args.sub_boost,
            hihat_boost=args.hihat_boost,
            title=args.title,
            overwrite=args.overwrite,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
