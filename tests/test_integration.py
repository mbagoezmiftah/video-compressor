"""Tes integrasi: butuh ffmpeg + libx264/libx265. Otomatis di-skip jika tidak ada."""
import shutil
import subprocess

import pytest

from vidcomp.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe tidak tersedia",
)


@pytest.fixture()
def sample(tmp_path):
    out = tmp_path / "sample.mp4"
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
         "-f", "lavfi", "-i", "sine=frequency=440",
         "-t", "4", "-c:v", "libx264", "-crf", "14", "-c:a", "aac", str(out)],
        capture_output=True,
    )
    if proc.returncode != 0:
        pytest.skip("ffmpeg tanpa libx264/aac")
    return out


def test_size_mode_with_relative_paths(sample, monkeypatch):
    """Regresi: path relatif pernah gagal karena encoding berjalan dengan cwd=tempdir."""
    monkeypatch.chdir(sample.parent)
    target = 300_000
    code = main(["size", "sample.mp4", "-t", "300KB", "--auto-scale", "--preset", "ultrafast", "-o", "out.mp4"])
    assert code == 0
    assert (sample.parent / "out.mp4").stat().st_size <= target
    assert not list(sample.parent.glob("*.partial*"))


def test_quality_mode_relative_paths(sample, monkeypatch):
    monkeypatch.chdir(sample.parent)
    assert main(["quality", "sample.mp4", "--preset", "ultrafast", "-o", "q.mp4"]) == 0
    assert (sample.parent / "q.mp4").exists()


def test_refuses_overwrite_without_force(sample, monkeypatch):
    monkeypatch.chdir(sample.parent)
    (sample.parent / "exists.mp4").write_bytes(b"x")
    assert main(["quality", "sample.mp4", "-o", "exists.mp4"]) == 1
    assert (sample.parent / "exists.mp4").read_bytes() == b"x"
