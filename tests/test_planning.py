from pathlib import Path

import pytest

from vidcomp.core import (
    VidcompError,
    VideoInfo,
    build_filters,
    format_size,
    parse_size,
    plan_size,
    scaled_width,
)


def make_info(duration=30.0, w=1920, h=1080, fps=30.0, audio=True, size=1_000_000_000):
    return VideoInfo(Path("x.mp4"), duration, w, h, fps, audio, size, "h264")


def test_parse_size():
    assert parse_size("5MB") == 5_000_000
    assert parse_size("5") == 5_000_000
    assert parse_size("800kb") == 800_000
    assert parse_size("1GiB") == 1024**3
    assert parse_size("1.5 MB") == 1_500_000


@pytest.mark.parametrize("bad", ["", "abc", "5XB", "0MB"])
def test_parse_size_invalid(bad):
    with pytest.raises(VidcompError):
        parse_size(bad)


def test_format_size():
    assert format_size(999) == "999 B"
    assert format_size(5_000_000) == "5.00 MB"


def test_plan_never_exceeds_target_budget():
    info = make_info(duration=60)
    target = 5_000_000
    plan = plan_size(info, target)
    total_bits = plan.video_kbps * 1000 * info.duration + plan.audio_kbps * 1000 * info.duration
    assert total_bits / 8 < target  # margin keamanan harus tersisa


def test_no_audio_gives_more_video_bitrate():
    info = make_info()
    with_audio = plan_size(info, 5_000_000)
    without = plan_size(info, 5_000_000, keep_audio=False)
    assert without.video_kbps > with_audio.video_kbps
    assert without.audio_kbps == 0


def test_source_without_audio_has_zero_audio():
    assert plan_size(make_info(audio=False), 5_000_000).audio_kbps == 0


def test_auto_scale_lowers_height_and_improves_bpp():
    info = make_info(duration=60)
    fixed = plan_size(info, 5_000_000)
    scaled = plan_size(info, 5_000_000, auto_scale=True)
    assert fixed.height == 1080 and not fixed.scaled
    assert scaled.height < 1080 and scaled.scaled
    assert scaled.bpp > fixed.bpp
    assert scaled.width % 2 == 0


def test_long_video_is_infeasible():
    plan = plan_size(make_info(duration=1800), 50_000_000)  # 30 menit ke 50 MB
    assert plan.verdict == "infeasible"


def test_target_too_small_raises():
    with pytest.raises(VidcompError):
        plan_size(make_info(duration=3600), 1_000_000)


def test_max_fps_caps_fps():
    plan = plan_size(make_info(fps=60.0), 5_000_000, max_fps=30)
    assert plan.fps == 30


def test_scaled_width_even():
    assert scaled_width(1920, 1080, 720) == 1280
    assert scaled_width(1080, 1920, 720) % 2 == 0


def test_build_filters():
    assert build_filters(1080, 30) == ""
    assert build_filters(1080, 30, height=720) == "scale=-2:720"
    assert build_filters(1080, 60, height=720, max_fps=30) == "scale=-2:720,fps=30"
    assert build_filters(720, 30, height=1080) == ""  # tidak pernah upscale


def test_auto_scale_keeps_native_when_not_infeasible():
    """Regresi dari pengukuran VMAF: 720p@1MB (VMAF 82,5) lebih baik daripada
    480p@1MB (VMAF 79,3), jadi auto-scale tidak boleh menurunkan resolusi
    selama bitrate belum di bawah ambang 'tidak layak'."""
    info = make_info(duration=10.0, w=1280, h=720, fps=24.0)
    plan = plan_size(info, 1_000_000, auto_scale=True)
    assert plan.height == 720 and not plan.scaled
    assert plan.verdict == "degraded"
