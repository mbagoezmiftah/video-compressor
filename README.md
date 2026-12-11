# vidcomp

> **Status: v0.1, eksperimental.** Teruji di Linux dengan Python 3.12 dan video sintetis. Windows, macOS, dan video nyata belum diverifikasi (lihat CI dan bagian Batasan). Laporkan hasil yang aneh lewat Issues.

Pembungkus [FFmpeg](https://ffmpeg.org) untuk mengompres video dengan dua mode:

- **`quality`**: kompres dengan CRF; ukuran mengikuti kualitas.
- **`size`**: kompres ke **target ukuran** (mis. maksimal 5 MB) lewat two-pass encoding, dengan percobaan ulang otomatis jika hasil meleset, plus penilaian apakah target itu realistis.

Ada juga `info` (cek video) dan `measure` (ukur kualitas hasil vs sumber).

## Batasan yang perlu dipahami

**Tidak ada kompresi video yang "kecil banget tapi kualitas sama persis".** Ukuran akhir ditentukan oleh *durasi × bitrate*, bukan ukuran awal. Contoh: 5 MB untuk video 10 menit hanya ~67 kbps, yang tidak mungkin terlihat bagus. Karena itu `size` selalu menampilkan penilaian kelayakan sebelum encoding.

Mode ini bersifat **lossy** (H.264/H.265/AV1). "Kualitas terjaga" di sini berarti *hampir tidak terbedakan oleh mata* pada bitrate yang cukup, dan itu diverifikasi dengan angka lewat `--verify` / `measure`, bukan diklaim.

Ambang kelayakan (bit per piksel per frame) adalah **heuristik yang belum dikalibrasi**. Hasil nyata sangat bergantung pada isi video (rekaman layar statis jauh lebih toleran daripada video olahraga). Anggap sebagai peringatan dini, bukan kebenaran.

## Instalasi

Butuh Python 3.9+ dan FFmpeg (dengan `libx264`, `libx265`; `libsvtav1` opsional untuk AV1; `libvmaf` opsional untuk skor VMAF).

```bash
git clone https://github.com/mbagoezmiftah/video-compressor && cd video-compressor
pip install -e .
vidcomp info video.mp4
```

Tanpa install: `python -m vidcomp ...`

## Pemakaian

```bash
# Lihat info video
vidcomp info video.mp4

# Mode target ukuran: cek dulu kelayakannya tanpa encoding
vidcomp size video.mp4 -t 5MB --dry-run

# Jalankan; turunkan resolusi otomatis jika bitrate tidak cukup
vidcomp size video.mp4 -t 5MB --auto-scale --max-fps 30 --verify

# Mode kualitas (CRF): makin kecil CRF makin bagus dan besar
vidcomp quality video.mp4 --codec h265 --crf 26 --verify

# Bandingkan hasil dengan sumber
vidcomp measure video.mp4 video.compressed.mp4
```

Opsi umum: `-o`, `--force`, `--codec {h264,h265,av1}`, `--preset`, `--max-fps`, `--no-audio`, `--audio-kbps`, `--verify`, `--metric {auto,vmaf,ssim,psnr}`.
Khusus `size`: `-t/--target`, `--auto-scale`, `--retries`, `--dry-run`, `--allow-bad`. (`av1` baru tersedia di mode `quality`.)

Catatan: `MB` = 1.000.000 byte (bukan MiB), sehingga file hasil juga aman terhadap batas 5 MiB.

Kode keluar: `0` sukses, `1` error, `2` dibatalkan karena target dinilai tidak layak (gunakan `--allow-bad` untuk memaksa).

## Cara kerja mode `size`

1. `ffprobe` membaca durasi, resolusi, fps.
2. Bitrate video = (target × 8 × 0.96 − audio) ÷ durasi. 4% disisihkan untuk overhead container.
3. Bitrate dinilai terhadap resolusi (bpp). Dengan `--auto-scale`, resolusi turun sampai bitrate cukup.
4. Two-pass encode. Jika hasil masih di atas target, bitrate diturunkan sebanding lalu diulang (default 2 kali).
5. Output ditulis ke file `.partial` dulu, baru di-rename, jadi tidak ada file setengah jadi.

## Tentang `--verify`

- **VMAF** (butuh FFmpeg dengan `libvmaf`) paling mendekati persepsi manusia. Panduan kasar: ≥ 93 biasanya sulit dibedakan dari sumber; < 80 biasanya terlihat turun.
- Tanpa libvmaf, otomatis jatuh ke **SSIM**. Skor SSIM tinggi tidak otomatis berarti bagus secara visual.
- Jika fps atau resolusi diubah saat kompres, skor bersifat pendekatan (frame disamakan ke sumber sebelum dibandingkan).

## Tes

```bash
pip install -e ".[dev]"
pytest
```

Tes perencanaan berjalan tanpa FFmpeg. Tes integrasi (`tests/test_integration.py`) memakai FFmpeg dan otomatis di-skip jika tidak ada.

## Ide pengembangan

- Kalibrasi ambang kelayakan dengan VMAF pada berbagai jenis konten
- Two-pass untuk AV1
- Batch/folder, GUI, akselerasi hardware (NVENC/VideoToolbox)
- Tes integrasi dengan video sampel kecil
