"""Logika inti vidcomp: probe, perencanaan bitrate, encoding, dan pengukuran kualitas.

Semua encoding dilakukan oleh FFmpeg. Modul ini hanya menyusun argumen,
menghitung bitrate, dan memverifikasi hasil.
"""
from __future__ import annotations

import os
import re
import json
import shutil
import tempfile
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, Optional

ProgressFn = Callable[[float, str], None]


class VidcompError(RuntimeError):
    """Error yang aman ditampilkan ke pengguna tanpa traceback."""


# --------------------------------------------------------------------------
# Ukuran file
# --------------------------------------------------------------------------
# "MB" = 1.000.000 byte (bukan MiB). Sengaja konservatif: file <= 5 MB desimal
# otomatis juga <= 5 MiB.
SIZE_UNITS = {
    "b": 1,
    "kb": 1_000,
    "mb": 1_000_000,
    "gb": 1_000_000_000,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
}


def parse_size(text: str) -> int:
    m = re.fullmatch(r"\s*([\d.]+)\s*([a-zA-Z]*)\s*", text or "")
    if not m:
        raise VidcompError(f"Format ukuran tidak dikenali: {text!r} (contoh: 5MB, 800KB, 1.5GiB)")
    unit = (m.group(2) or "mb").lower()
    if unit not in SIZE_UNITS:
        raise VidcompError(f"Satuan tidak dikenali: {m.group(2)!r}")
    try:
        value = float(m.group(1))
    except ValueError:
        raise VidcompError(f"Angka tidak valid: {m.group(1)!r}")
    size = int(value * SIZE_UNITS[unit])
    if size <= 0:
        raise VidcompError("Ukuran target harus lebih dari 0.")
    return size


def format_size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB"):
        if abs(n) < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1000
    return f"{n:.2f} GB"


# --------------------------------------------------------------------------
# FFmpeg / ffprobe
# --------------------------------------------------------------------------
def require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise VidcompError(
            f"'{name}' tidak ditemukan di PATH. Install FFmpeg dulu: https://ffmpeg.org/download.html"
        )


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    size_bytes: int
    codec: str

    @property
    def avg_kbps(self) -> float:
        return self.size_bytes * 8 / self.duration / 1000


def _parse_fps(text) -> float:
    try:
        value = float(Fraction(text))
    except (TypeError, ValueError, ZeroDivisionError):
        return 30.0
    return value if value > 0 else 30.0


def _rotation(stream: dict) -> int:
    rot = (stream.get("tags") or {}).get("rotate")
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            rot = side["rotation"]
    try:
        return int(float(rot)) % 360
    except (TypeError, ValueError):
        return 0


def probe(path) -> VideoInfo:
    require_tool("ffprobe")
    # Selalu absolut: encoding dijalankan dengan cwd=tempdir, path relatif akan rusak.
    path = Path(path).resolve()
    if not path.is_file():
        raise VidcompError(f"File tidak ditemukan: {path}")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise VidcompError(f"ffprobe gagal membaca file:\n{proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise VidcompError("File ini tidak punya stream video.")
    duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise VidcompError("Durasi video tidak terbaca; tidak bisa menghitung bitrate.")
    width, height = int(video["width"]), int(video["height"])
    if _rotation(video) in (90, 270):  # video HP yang disimpan miring
        width, height = height, width
    return VideoInfo(
        path=path,
        duration=duration,
        width=width,
        height=height,
        fps=_parse_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
        size_bytes=path.stat().st_size,
        codec=video.get("codec_name", "?"),
    )


def run_ffmpeg(
    args: list[str],
    duration: float,
    on_progress: Optional[Callable[[float], None]] = None,
    cwd: Optional[str] = None,
) -> None:
    require_tool("ffmpeg")
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args]
    with tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, cwd=cwd)
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                key, _, val = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and val.lstrip("-").isdigit() and on_progress:
                    on_progress(min(1.0, max(0.0, int(val) / 1e6 / duration)))
            code = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if code != 0:
            err.seek(0)
            raise VidcompError(f"ffmpeg gagal (kode {code}):\n{err.read().strip()}")


# --------------------------------------------------------------------------
# Perencanaan bitrate (mode target ukuran)
# --------------------------------------------------------------------------
LADDER = (2160, 1440, 1080, 720, 480, 360, 240)  # tinggi video, menurun
SAFETY = 0.04  # sisihkan 4% untuk overhead container + meleset-nya rate control

# HEURISTIK, belum dikalibrasi: ambang bits-per-pixel-per-frame (poor, ok).
# Di bawah `poor` hampir pasti blur/blocky; di antara poor dan ok biasanya
# turun kualitas terlihat; di atas `ok` biasanya layak. Sangat bergantung pada
# konten (rekaman layar statis jauh lebih toleran daripada video olahraga).
# Kalibrasi sungguhan lewat `vidcomp measure` (VMAF) pada video milik sendiri.
BPP_THRESHOLDS = {"h265": (0.02, 0.05), "h264": (0.03, 0.075)}


@dataclass(frozen=True)
class SizePlan:
    video_kbps: int
    audio_kbps: int
    width: int
    height: int
    fps: float
    bpp: float
    verdict: str  # "ok" | "degraded" | "infeasible"
    scaled: bool


def scaled_width(src_w: int, src_h: int, new_h: int) -> int:
    w = round(src_w * new_h / src_h)
    return max(2, w - (w % 2))  # lebar harus genap untuk yuv420p


def _assess(bpp: float, codec: str) -> str:
    poor, ok = BPP_THRESHOLDS[codec]
    if bpp < poor:
        return "infeasible"
    if bpp < ok:
        return "degraded"
    return "ok"


def plan_size(
    info: VideoInfo,
    target_bytes: int,
    codec: str = "h265",
    audio_kbps: int = 64,
    keep_audio: bool = True,
    auto_scale: bool = False,
    max_fps: Optional[float] = None,
    safety: float = SAFETY,
) -> SizePlan:
    if codec not in BPP_THRESHOLDS:
        raise VidcompError("Mode size hanya mendukung codec h264 atau h265.")
    audio = audio_kbps if (keep_audio and info.has_audio) else 0
    total_bits = target_bytes * 8 * (1 - safety)
    video_bps = (total_bits - audio * 1000 * info.duration) / info.duration
    if video_bps < 10_000:
        raise VidcompError(
            f"Target {format_size(target_bytes)} terlalu kecil untuk durasi {info.duration:.0f} detik "
            f"(sisa bitrate video < 10 kbps). Perbesar target, potong video, atau pakai --no-audio."
        )
    fps = min(info.fps, max_fps) if max_fps else info.fps

    heights = [info.height] + [h for h in LADDER if h < info.height]
    if not auto_scale:
        heights = heights[:1]

    # Auto-scale hanya menurunkan resolusi selama bitrate masih di bawah ambang "poor"
    # (tidak layak), dan berhenti di resolusi tertinggi yang melewatinya.
    # Kalibrasi awal (1 video, VMAF): menurunkan 720p -> 480p demi bpp yang tampak
    # lebih baik justru lebih buruk (VMAF 79,3) daripada tetap 720p dengan bitrate
    # rendah (VMAF 82,5), karena hilangnya resolusi ikut dihitung terhadap sumber.
    # Jika tak ada yang memenuhi, ambil resolusi terkecil.
    poor, _ok = BPP_THRESHOLDS[codec]
    chosen = None
    for h in heights:
        w = info.width if h == info.height else scaled_width(info.width, info.height, h)
        bpp = video_bps / (w * h * fps)
        chosen = (w, h, bpp, _assess(bpp, codec))
        if bpp >= poor:
            break

    w, h, bpp, verdict = chosen
    return SizePlan(
        video_kbps=int(video_bps / 1000),
        audio_kbps=audio,
        width=w,
        height=h,
        fps=fps,
        bpp=bpp,
        verdict=verdict,
        scaled=h != info.height,
    )


# --------------------------------------------------------------------------
# Argumen encoding
# --------------------------------------------------------------------------
CODECS = {
    "h264": {"lib": "libx264", "default_crf": 23},
    "h265": {"lib": "libx265", "default_crf": 28},
    "av1": {"lib": "libsvtav1", "default_crf": 32},
}
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
_SVT_PRESET = dict(zip(PRESETS, (12, 11, 10, 9, 8, 6, 4, 3, 2)))
MP4_FAMILY = {".mp4", ".m4v", ".mov"}


def build_filters(src_height: int, src_fps: float, height: Optional[int] = None, max_fps: Optional[float] = None) -> str:
    parts = []
    if height and height < src_height:
        parts.append(f"scale=-2:{height}")
    if max_fps and src_fps > max_fps + 0.01:
        parts.append(f"fps={max_fps:g}")
    return ",".join(parts)


def _video_args(codec, preset, *, crf=None, bitrate_kbps=None, pass_no=None, mp4=True) -> list[str]:
    args = ["-c:v", CODECS[codec]["lib"], "-pix_fmt", "yuv420p"]
    args += ["-preset", str(_SVT_PRESET[preset]) if codec == "av1" else preset]
    if crf is not None:
        args += ["-crf", str(crf)]
    if bitrate_kbps is not None:
        args += ["-b:v", f"{bitrate_kbps}k"]
    # File log pass-nya relatif ("pass"), jalan dengan cwd=tempdir. Ini menghindari
    # tanda ':' di path Windows yang merusak parsing -x265-params.
    if pass_no and codec == "h264":
        args += ["-pass", str(pass_no), "-passlogfile", "pass"]
    elif pass_no and codec == "h265":
        args += ["-x265-params", f"pass={pass_no}:stats=pass.stats:log-level=error"]
    if codec == "h265" and mp4:
        args += ["-tag:v", "hvc1"]  # supaya bisa diputar di perangkat Apple
    return args


def _audio_args(has_audio: bool, keep: bool, kbps: int) -> list[str]:
    if not (has_audio and keep):
        return ["-an"]
    args = ["-c:a", "aac", "-b:a", f"{kbps}k"]
    if kbps < 64:
        args += ["-ac", "1"]
    return args


def _partial(out: Path) -> Path:
    return out.with_name(f"{out.stem}.partial{out.suffix}")


# --------------------------------------------------------------------------
# Mode kualitas (CRF)
# --------------------------------------------------------------------------
def compress_quality(
    info: VideoInfo,
    out: Path,
    codec: str = "h265",
    crf: Optional[int] = None,
    preset: str = "medium",
    height: Optional[int] = None,
    max_fps: Optional[float] = None,
    keep_audio: bool = True,
    audio_kbps: int = 128,
    on_progress: Optional[ProgressFn] = None,
) -> int:
    crf = CODECS[codec]["default_crf"] if crf is None else crf
    mp4 = out.suffix.lower() in MP4_FAMILY
    vf = build_filters(info.height, info.fps, height, max_fps)
    part = _partial(out)
    args = ["-i", str(info.path)]
    if vf:
        args += ["-vf", vf]
    args += _video_args(codec, preset, crf=crf, mp4=mp4)
    args += _audio_args(info.has_audio, keep_audio, audio_kbps)
    if mp4:
        args += ["-movflags", "+faststart"]
    args.append(str(part))
    try:
        run_ffmpeg(args, info.duration, (lambda f: on_progress(f, "encode")) if on_progress else None)
        os.replace(part, out)
    finally:
        part.unlink(missing_ok=True)
    return out.stat().st_size


# --------------------------------------------------------------------------
# Mode target ukuran (two-pass + retry)
# --------------------------------------------------------------------------
def compress_size(
    info: VideoInfo,
    out: Path,
    target_bytes: int,
    plan: SizePlan,
    codec: str = "h265",
    preset: str = "medium",
    keep_audio: bool = True,
    retries: int = 2,
    on_progress: Optional[ProgressFn] = None,
) -> tuple[int, int]:
    """Kembalikan (ukuran_akhir, jumlah_retry). Raise jika tetap melebihi target."""
    mp4 = out.suffix.lower() in MP4_FAMILY
    vf = build_filters(info.height, info.fps, plan.height, plan.fps)
    part = _partial(out)
    kbps = plan.video_kbps
    size = 0

    def cb(lo: float, hi: float, stage: str):
        if on_progress is None:
            return None
        return lambda f: on_progress(lo + f * (hi - lo), stage)

    try:
        for attempt in range(retries + 1):
            tag = f"percobaan {attempt + 1}" if attempt else ""
            base = ["-i", str(info.path)] + (["-vf", vf] if vf else [])
            with tempfile.TemporaryDirectory() as tmp:
                run_ffmpeg(
                    base + _video_args(codec, preset, bitrate_kbps=kbps, pass_no=1, mp4=mp4)
                    + ["-an", "-f", "null", os.devnull],
                    info.duration, cb(0.0, 0.5, f"pass 1/2 {tag}".strip()), cwd=tmp,
                )
                args = base + _video_args(codec, preset, bitrate_kbps=kbps, pass_no=2, mp4=mp4)
                args += _audio_args(info.has_audio, keep_audio, plan.audio_kbps or 64)
                if mp4:
                    args += ["-movflags", "+faststart"]
                args.append(str(part))
                run_ffmpeg(args, info.duration, cb(0.5, 1.0, f"pass 2/2 {tag}".strip()), cwd=tmp)
            size = part.stat().st_size
            if size <= target_bytes:
                os.replace(part, out)
                return size, attempt
            # Meleset: turunkan bitrate sebanding, plus margin 3%.
            kbps = max(1, int(kbps * (target_bytes / size) * 0.97))
        raise VidcompError(
            f"Hasil {format_size(size)} masih di atas target {format_size(target_bytes)} setelah "
            f"{retries + 1} percobaan. Coba --auto-scale, --max-fps 24, --no-audio, atau target lebih besar."
        )
    finally:
        part.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Pengukuran kualitas
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class MetricResult:
    metric: str
    value: float


def has_filter(name: str) -> bool:
    require_tool("ffmpeg")
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    return re.search(rf"\b{re.escape(name)}\b", proc.stdout) is not None


def measure(reference, distorted, metric: str = "auto", subsample: int = 1) -> MetricResult:
    """Bandingkan `distorted` dengan `reference`. Hasil di-scale/fps-match ke reference.

    Catatan: jika fps atau resolusi diubah saat kompres, skor bersifat pendekatan.
    """
    ref, dist = probe(reference), probe(distorted)
    if metric == "auto":
        metric = "vmaf" if has_filter("libvmaf") else "ssim"
    if metric == "vmaf" and not has_filter("libvmaf"):
        raise VidcompError("Build FFmpeg ini tidak punya libvmaf. Pakai --metric ssim, atau install build FFmpeg yang menyertakan libvmaf.")
    pre = (
        f"[0:v]fps={ref.fps:.5f},scale={ref.width}:{ref.height}:flags=bicubic,setpts=PTS-STARTPTS[d];"
        f"[1:v]setpts=PTS-STARTPTS[r];"
    )
    if metric == "vmaf":
        graph, pattern = pre + f"[d][r]libvmaf=n_subsample={max(1, subsample)}", r"VMAF score:\s*([\d.]+)"
    elif metric == "ssim":
        graph, pattern = pre + "[d][r]ssim", r"All:\s*([\d.]+)"
    elif metric == "psnr":
        graph, pattern = pre + "[d][r]psnr", r"average:\s*([\d.]+|inf)"
    else:
        raise VidcompError(f"Metrik tidak dikenal: {metric}")
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-i", str(dist.path), "-i", str(ref.path), "-lavfi", graph, "-f", "null", os.devnull],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise VidcompError(f"Pengukuran gagal:\n{proc.stderr.strip()[-800:]}")
    m = re.search(pattern, proc.stderr)
    if not m:
        raise VidcompError("Skor tidak ditemukan pada output ffmpeg.")
    return MetricResult(metric, float("inf") if m.group(1) == "inf" else float(m.group(1)))
