"""Antarmuka command-line vidcomp."""
from __future__ import annotations

import sys
import argparse
from pathlib import Path

from . import __version__
from .core import (
    CODECS,
    PRESETS,
    VidcompError,
    compress_quality,
    compress_size,
    format_size,
    measure,
    parse_size,
    plan_size,
    probe,
)

VERDICT_TEXT = {
    "ok": "layak (menurut heuristik bitrate; verifikasi dengan --verify)",
    "degraded": "kualitas turun terlihat pada konten yang bergerak banyak",
    "infeasible": "TIDAK LAYAK: bitrate terlalu rendah untuk resolusi ini, hasil kemungkinan blur/blocky",
}


class Progress:
    def __init__(self) -> None:
        self.active = False

    def __call__(self, frac: float, stage: str) -> None:
        sys.stderr.write(f"\r[{stage}] {frac * 100:5.1f}%   ")
        sys.stderr.flush()
        self.active = True

    def done(self) -> None:
        if self.active:
            sys.stderr.write("\n")
            self.active = False


def _fmt_dur(sec: float) -> str:
    m, s = divmod(int(round(sec)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _resolve_output(args, src: Path) -> Path:
    out = Path(args.output) if args.output else src.with_name(f"{src.stem}.compressed.mp4")
    out = out.resolve()
    if out == src.resolve():
        raise VidcompError("File output tidak boleh sama dengan input.")
    if out.exists() and not args.force:
        raise VidcompError(f"Output sudah ada: {out}. Pakai --force untuk menimpa.")
    return out


def _report(src_size: int, out_size: int, out: Path) -> None:
    print(f"Selesai: {out}")
    print(f"  {format_size(src_size)} -> {format_size(out_size)}  (rasio {src_size / out_size:.1f}:1, hemat {100 * (1 - out_size / src_size):.1f}%)")


def _verify(src: Path, out: Path, metric: str) -> None:
    print("Mengukur kualitas (bisa lama untuk video panjang)...")
    r = measure(src, out, metric)
    print(f"  {r.metric.upper()}: {r.value:.2f}")
    if r.metric == "vmaf":
        print("  Panduan kasar: >= 93 biasanya sulit dibedakan dari sumber; < 80 biasanya terlihat jelas turun.")


def cmd_info(args) -> int:
    info = probe(args.input)
    print(f"File     : {info.path}")
    print(f"Ukuran   : {format_size(info.size_bytes)}")
    print(f"Durasi   : {_fmt_dur(info.duration)} ({info.duration:.1f} dtk)")
    print(f"Video    : {info.codec} {info.width}x{info.height} @ {info.fps:.2f} fps")
    print(f"Audio    : {'ada' if info.has_audio else 'tidak ada'}")
    print(f"Bitrate  : ~{info.avg_kbps:.0f} kbps (rata-rata total)")
    return 0


def cmd_quality(args) -> int:
    src = Path(args.input)
    info = probe(src)
    out = _resolve_output(args, src)
    prog = Progress()
    try:
        size = compress_quality(
            info, out, codec=args.codec, crf=args.crf, preset=args.preset, height=args.height,
            max_fps=args.max_fps, keep_audio=not args.no_audio, audio_kbps=args.audio_kbps, on_progress=prog,
        )
    finally:
        prog.done()
    _report(info.size_bytes, size, out)
    if args.verify:
        _verify(src, out, args.metric)
    return 0


def cmd_size(args) -> int:
    src = Path(args.input)
    info = probe(src)
    target = parse_size(args.target)
    plan = plan_size(
        info, target, codec=args.codec, audio_kbps=args.audio_kbps,
        keep_audio=not args.no_audio, auto_scale=args.auto_scale, max_fps=args.max_fps,
    )
    print(f"Sumber   : {info.width}x{info.height} @ {info.fps:.2f} fps, {_fmt_dur(info.duration)}, {format_size(info.size_bytes)}")
    print(f"Target   : {format_size(target)}  ({args.codec})")
    print(f"Rencana  : {plan.width}x{plan.height} @ {plan.fps:.2f} fps, video ~{plan.video_kbps} kbps"
          + (f", audio {plan.audio_kbps} kbps" if plan.audio_kbps else ", tanpa audio"))
    print(f"Penilaian: {plan.bpp:.4f} bit/piksel/frame -> {VERDICT_TEXT[plan.verdict]}")
    if plan.scaled:
        print(f"           resolusi diturunkan dari {info.height}p ke {plan.height}p "
              "(kualitas relatif terhadap sumber ikut turun)")
    if args.dry_run:
        return 0
    if info.size_bytes <= target:
        print("Sumber sudah <= target; tidak ada yang perlu dikompres.")
        return 0
    if plan.verdict == "infeasible" and not args.allow_bad:
        print("\nDibatalkan. Opsi: --auto-scale, --max-fps 24, --no-audio, target lebih besar,\n"
              "atau --allow-bad untuk tetap lanjut.", file=sys.stderr)
        return 2
    out = _resolve_output(args, src)
    prog = Progress()
    try:
        size, retried = compress_size(
            info, out, target, plan, codec=args.codec, preset=args.preset,
            keep_audio=not args.no_audio, retries=args.retries, on_progress=prog,
        )
    finally:
        prog.done()
    _report(info.size_bytes, size, out)
    if retried:
        print(f"  (butuh {retried} percobaan ulang agar masuk target)")
    if args.verify:
        _verify(src, out, args.metric)
    return 0


def cmd_measure(args) -> int:
    r = measure(args.reference, args.distorted, args.metric, args.subsample)
    print(f"{r.metric.upper()}: {r.value:.2f}")
    return 0


def _common(p: argparse.ArgumentParser, audio_default: int) -> None:
    p.add_argument("input", help="File video sumber")
    p.add_argument("-o", "--output", help="File output (default: <nama>.compressed.mp4)")
    p.add_argument("--force", action="store_true", help="Timpa output jika sudah ada")
    p.add_argument("--codec", choices=list(CODECS), default="h265")
    p.add_argument("--preset", choices=PRESETS, default="medium", help="Lebih lambat = lebih efisien")
    p.add_argument("--max-fps", type=float, help="Batasi fps (mis. 24 atau 30)")
    p.add_argument("--no-audio", action="store_true", help="Buang audio")
    p.add_argument("--audio-kbps", type=int, default=audio_default)
    p.add_argument("--verify", action="store_true", help="Ukur kualitas hasil setelah selesai")
    p.add_argument("--metric", choices=("auto", "vmaf", "ssim", "psnr"), default="auto")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vidcomp", description="Kompres video dengan FFmpeg.")
    p.add_argument("--version", action="version", version=f"vidcomp {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("info", help="Tampilkan info video")
    s.add_argument("input")
    s.set_defaults(func=cmd_info)

    s = sub.add_parser("quality", help="Kompres dengan CRF; ukuran mengikuti kualitas")
    _common(s, 128)
    s.add_argument("--crf", type=int, help="Makin kecil makin bagus/besar (default: h264=23, h265=28, av1=32)")
    s.add_argument("--height", type=int, help="Turunkan resolusi ke tinggi ini (mis. 720)")
    s.set_defaults(func=cmd_quality)

    s = sub.add_parser("size", help="Kompres ke target ukuran (two-pass)")
    _common(s, 64)
    s.add_argument("-t", "--target", required=True, help="Ukuran maksimal, mis. 5MB, 800KB (MB = 1.000.000 byte)")
    s.add_argument("--auto-scale", action="store_true", help="Turunkan resolusi otomatis agar bitrate cukup")
    s.add_argument("--retries", type=int, default=2, help="Percobaan ulang jika hasil melebihi target")
    s.add_argument("--dry-run", action="store_true", help="Hanya tampilkan rencana dan penilaian kelayakan")
    s.add_argument("--allow-bad", action="store_true", help="Tetap lanjut walau dinilai tidak layak")
    s.set_defaults(func=cmd_size, codec="h265")

    s = sub.add_parser("measure", help="Ukur kualitas: bandingkan hasil dengan sumber")
    s.add_argument("reference", help="Video asli")
    s.add_argument("distorted", help="Video hasil kompres")
    s.add_argument("--metric", choices=("auto", "vmaf", "ssim", "psnr"), default="auto")
    s.add_argument("--subsample", type=int, default=1, help="VMAF: hitung tiap N frame (lebih cepat)")
    s.set_defaults(func=cmd_measure)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "codec", None) == "av1" and args.command == "size":
            raise VidcompError("Mode size belum mendukung av1 (two-pass SVT-AV1 belum diimplementasi). Pakai h265/h264, atau mode quality.")
        return args.func(args)
    except VidcompError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nDibatalkan.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
