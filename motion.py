"""Motion Control + Ganti Baju — prompt lock anti-anomali (Omni 1.2).

Riset 16 Des 2026: flow2api API menolak inlineData video/mp4, jadi motion
transfer dilakukan lewat 3 keyframe video referensi (awal-tengah-akhir):
tiap keyframe di-edit ganti orangnya dengan karakter referensi (pose,
background, kamera dipertahankan), lalu 3 frame hasil edit jadi referensi
video Omni 1.2 yang menginterpolasi gerakannya. Konsistensi dijaga oleh
identity lock di tiap langkah + satu gerakan kontinu tanpa cut.
"""
import re
import subprocess
from pathlib import Path

IDENTITY_LOCK = (
    "The character in the second image is the ONLY person allowed in the "
    "output: exactly the same face, skin tone, hair/hijab, body shape, age "
    "and outfit as that character reference. Never blend with, morph into, "
    "or keep any feature of the original person. One person only, no extra "
    "people, no duplicate limbs, natural hands with five fingers each.")

MOTION_FRAME_PROMPT = (
    "Replace only the original person in the first image with the character "
    "shown in the second image. Preserve the exact pose, body position, "
    "gesture, facial expression direction, camera angle, framing, "
    "background, environment, lighting and shadows of the first image. "
    "Keep all other visual elements unchanged. Photorealistic, sharp, "
    "natural proportions. " + IDENTITY_LOCK)

MOTION_VIDEO_PROMPT = (
    "Animate these three reference frames in order as one continuous "
    "silent video with no cuts: start exactly at frame 1, move smoothly "
    "through the pose in frame 2, and end at the pose in frame 3. "
    "Preserve the original motion, timing, body gestures, facial "
    "expressions, camera movement, framing, background, environment and "
    "lighting. The same single character performs the movement naturally "
    "and physically correctly. Do not add new actions, dialogue, objects, "
    "people or text. No morphing, no face change, no outfit change, no "
    "extra limbs, no jump cuts. Output a silent video with no audio. "
    + IDENTITY_LOCK)

# Prompt ajaib ganti baju (dari San, via Threads 16 Des 2026) + lock teknis.
OUTFIT_PROMPT = (
    "Ganti baju, celana, dan hijab model sesuai gambar produk referensi "
    "(gambar kedua). Pertahankan wajah, identitas, bentuk tubuh, pose, dan "
    "background asli dari gambar pertama. Pastikan warna, motif, bahan, "
    "serta detail produk akurat dan terlihat realistis. Jangan mengubah "
    "bagian lain dari foto. Satu orang saja, tangan natural lima jari, "
    "tanpa teks atau watermark tambahan.")


def _ffmpeg() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def video_duration(path: str) -> float:
    out = subprocess.run([_ffmpeg(), "-i", path], capture_output=True,
                         text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def extract_keyframes(video_path: str, workdir: Path,
                      fractions=(0.08, 0.5, 0.92)) -> list[str]:
    """Ambil 3 keyframe (awal/tengah/akhir) dari video referensi."""
    dur = video_duration(video_path)
    if dur <= 0:
        raise RuntimeError("Video referensi nggak bisa dibaca.")
    frames = []
    for i, frac in enumerate(fractions):
        out = workdir / f"motion_ref_{i}.jpg"
        subprocess.run(
            [_ffmpeg(), "-y", "-v", "error", "-ss", str(dur * frac),
             "-i", video_path, "-frames:v", "1", "-q:v", "2", str(out)],
            check=True, capture_output=True, timeout=120)
        if not out.exists() or out.stat().st_size == 0:
            raise RuntimeError("Gagal ambil frame dari video referensi.")
        frames.append(str(out))
    return frames
