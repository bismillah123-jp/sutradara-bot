"""Storyboard v2 — dari gambar produk yang sudah di-enhance.
Prompt ala SUTRADARA AI + kunci anti-anomali + kunci konsistensi.
"""
import json
import os
import re
import time
import urllib.request
import urllib.error

OMNI_BASE = os.environ.get("OMNI_BASE", "http://192.168.1.7:20128/v1")
OMNI_KEY = os.environ.get("OMNI_API_KEY", "")
OMNI_MODEL = os.environ.get("OMNI_TEXT_MODEL", "bima")

# ---------- KUNCI WAJIB (ditanam di semua prompt) ----------
ANOMALY_LOCK = (
    "ANATOMY LOCK: anatomically correct human body, each hand has exactly five fingers, "
    "no extra limbs, no extra fingers, no merged fingers, no distorted face, no morphing, "
    "no warped product shape, clean stable motion."
)
CONSISTENCY_LOCK = (
    "CONSISTENCY LOCK: the product keeps the EXACT same shape, color, material and details "
    "as the reference image in every scene. Same character, same face, same outfit, same "
    "hairstyle, same lighting style throughout the whole video."
)
LANGUAGE_LOCK = (
    "LANGUAGE LOCK: all spoken words and any on-screen text must be in Bahasa Indonesia only. "
    "Minimal on-screen text, do not overload the frame with text."
)
MOTION_LOCK = (
    "MOTION CONTROL: follow the Camera line of each beat EXACTLY — one single camera "
    "movement per beat, at the written speed and direction, smooth and steady as if shot "
    "on a gimbal. No sudden jerks, no random zoom, no camera shake (unless the beat "
    "explicitly says handheld), no drifting, and NO movement that is not written in the "
    "beats. The subject performs ONLY the written action — nothing more, nothing less. "
    "Motion flows continuously; changes happen only at beat boundaries."
)

FRAME_HINT = {
    "fullbody": "full body shot, the person is visible head to toe",
    "setengah": "half body shot, waist up",
    "tangan": "close-up of hands only holding and using the product, no face visible",
    "produk": "product-only shot, no people, hands may hold the product at the edges",
    "flatlay": "top-down flat lay shot of the product arrangement",
}

AUDIO_HINT = {
    "vo": "AUDIO: cheerful Indonesian voiceover speaking the exact narration lines provided, natural UGC tone.",
    "asmr": "AUDIO: ASMR style — no voiceover narration, only crisp amplified product sounds (tapping, pouring, clicking, packaging), soft and satisfying.",
    "asmr_vo": "AUDIO: ASMR style — no voiceover narration in the video (the voiceover will be recorded and added manually afterwards), only crisp amplified product sounds (tapping, pouring, clicking, packaging), soft and satisfying.",
    "musik": "AUDIO: upbeat trendy background music only, no speech, no voiceover.",
}

AUDIO_LABEL = {
    "vo": "voice over Bahasa Indonesia (narasi diucapkan di dalam video)",
    "asmr": "ASMR, tanpa voice over",
    "musik": "musik saja, tanpa voice over, tanpa narasi lisan",
    "asmr_vo": "ASMR di video + voice over ditambah manual setelahnya (TETAP tulis narasi per beat sebagai skrip VO)",
}


def validate_audio(audio: str) -> str:
    """Guard mode audio: mode tak dikenal WAJIB gagal di sini, bukan diam-diam
    mengirim prompt video tanpa instruksi audio (dulu AUDIO_HINT.get(audio, "")
    mengosongkan blok audio begitu saja). Mode sah: vo, asmr, musik, asmr_vo.
    'otomatis' bukan mode — itu picker di bot, dan harus sudah dipetakan ke
    salah satu mode sah sebelum sampai ke sini."""
    if audio not in AUDIO_HINT:
        raise ValueError(
            f"Mode audio tidak dikenal: {audio!r} "
            f"(yang sah: {', '.join(sorted(AUDIO_HINT))})")
    return audio

SYSTEM_BOARD = """Kamu adalah sutradara senior video affiliate TikTok Indonesia.

SACRED FLOW:
1. MIND READING: tangkap produk, keunggulan, target penonton, emosi yang menjual.
2. TREATMENT: hook ekstrem di beat pertama, demo yang memuaskan, CTA di beat terakhir.
3. CONTINUITY BIBLE: kunci karakter (usia, wajah, outfit, gaya rambut), kunci produk (bentuk, warna, detail persis gambar referensi), kunci lokasi & cahaya.
4. PRODUCTION: tulis beat per beat.

ATURAN:
- marketing_angle: SATU kalimat tagline catchy Bahasa Indonesia (gaya headline iklan).
- selling_points: 4 poin keunggulan singkat Bahasa Indonesia (maks 7 kata per poin).
- Visual prompt Bahasa Inggris, SATU momen konkret per beat, produk persis seperti deskripsi & gambar referensi.
- visual_id / camera_id / action_id: Bahasa Indonesia, untuk sheet storyboard. camera_id sebutkan angle & gerakan (misal "Close up, push in perlahan").
- MOTION CONTROL (camera_en): arahan kamera PRESISI Bahasa Inggris per beat, format: [shot size] + [SATU gerakan kamera] + [kecepatan] + [arah]. Shot size pilih satu: extreme close-up / close-up / medium shot / wide shot. Gerakan pilih SATU saja: static / slow push in / slow pull out / pan left / pan right / tilt up / tilt down / slow orbit / tracking shot / handheld. DILARANG menggabungkan dua gerakan dalam satu beat, dilarang gerakan yang bertabrakan dengan action subjek.
- action: HANYA aksi subjek/produk (Bahasa Inggris), TANPA gerakan kamera (kamera urusan camera_en).
- Narasi Bahasa Indonesia gaya UGC santai, max 12 kata per beat.
- Beat 1 = hook penahan scroll. Beat terakhir = CTA beli (cek keranjang kuning / checkout sekarang).

OUTPUT JSON SAJA:
{"title": "judul video",
 "marketing_angle": "tagline catchy Bahasa Indonesia",
 "selling_points": ["poin 1", "poin 2", "poin 3", "poin 4"],
 "target_audience": "target penonton Bahasa Indonesia",
 "objective": "tujuan video Bahasa Indonesia, 1 kalimat",
 "character_lock": "deskripsi karakter yang dikunci (Bahasa Inggris)",
 "scenes": [
   {"judul": "judul beat",
    "visual_prompt": "English image prompt for this storyboard frame",
    "action": "English: subject/product action ONLY, no camera movement",
    "camera_en": "English: [shot size], [one camera movement], [speed], e.g. 'Close-up, slow push in, very slow and steady'",
    "visual_id": "deskripsi visual Bahasa Indonesia",
    "camera_id": "angle & gerakan kamera Bahasa Indonesia",
    "action_id": "aksi Bahasa Indonesia",
    "narasi": "kalimat Bahasa Indonesia max 12 kata"}
 ]}"""


def _sse_to_text(raw: str) -> str:
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            d = json.loads(payload)
        except json.JSONDecodeError:
            continue
        for ch in d.get("choices", []):
            delta = ch.get("delta", {}) or {}
            c = delta.get("content")
            if c:
                out.append(c)
    return "".join(out)


def _call_omni(system: str, user: str) -> str:
    url = f"{OMNI_BASE}/chat/completions"
    body = json.dumps({
        "model": OMNI_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.9,
        "response_format": {"type": "json_object"},
    }).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
    if OMNI_KEY:
        headers["Authorization"] = f"Bearer {OMNI_KEY}"
    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=180) as r:
                raw = r.read().decode("utf-8", "replace")
            ctype = r.headers.get("Content-Type", "")
            if "text/event-stream" in ctype or raw.lstrip().startswith("data:"):
                text = _sse_to_text(raw)
            else:
                d = json.loads(raw)
                text = d["choices"][0]["message"]["content"]
            if text.strip():
                return text
            last_err = RuntimeError("respons kosong dari model")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (403, 429, 500, 502, 503) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise last_err or RuntimeError("omni API gagal")


async def generate_storyboard(produk: str, deskripsi: str, durasi: int,
                              style: str, audio: str, framing: str) -> dict:
    validate_audio(audio)
    n_scene = max(2, durasi // 2)
    user = (
        f"Produk: {produk}\nDeskripsi produk: {deskripsi}\n"
        f"Durasi total video: {durasi} detik. Tulis TEPAT {n_scene} beat.\n"
        f"Style visual: {style}. Framing: {FRAME_HINT.get(framing, '')}. "
        f"Mode audio: {AUDIO_LABEL.get(audio, audio)}."
    )
    raw = _call_omni(SYSTEM_BOARD, user)
    raw = re.sub(r"^```[a-z]*\n?", "", raw.strip())
    raw = re.sub(r"\n?```$", "", raw.strip())
    m = re.search(r"\{.*\}", raw, re.S)
    board = json.loads(m.group(0) if m else raw)
    assert board.get("scenes"), "AI tidak menghasilkan scene"
    board.setdefault("character_lock", "")
    board.setdefault("marketing_angle", board.get("title", ""))
    board.setdefault("selling_points", [])
    board.setdefault("target_audience", "Pengguna TikTok Indonesia")
    board.setdefault("objective", "Meningkatkan penjualan produk")
    for sc in board["scenes"]:
        for k in ("visual_prompt", "action", "narasi", "judul",
                  "visual_id", "camera_id", "action_id", "camera_en"):
            sc.setdefault(k, "")
        if not sc["visual_id"]:
            sc["visual_id"] = sc["judul"]
        if not sc["action_id"]:
            sc["action_id"] = sc["narasi"]
        if not sc["camera_id"]:
            sc["camera_id"] = "Close up"
        if not sc["camera_en"]:
            sc["camera_en"] = "Close-up, static camera, perfectly steady"
    return board


def build_video_prompt(board: dict, produk: str, durasi: int,
                       style: str, audio: str, framing: str) -> str:
    """Prompt master untuk generate video dari frame storyboard."""
    validate_audio(audio)
    scenes = board["scenes"]
    n = len(scenes)
    seg = max(1, durasi // n)
    beats = []
    t = 0
    for i, sc in enumerate(scenes):
        t2 = durasi if i == n - 1 else t + seg
        beats.append(f"Beat {i+1} ({t}-{t2}s): {sc['visual_prompt']} "
                     f"Action: {sc['action']} Camera: {sc['camera_en']}")
        t = t2
    narasi = " ".join(sc["narasi"] for sc in scenes if sc["narasi"])
    parts = [
        f"Create a {durasi}-second vertical 9:16 TikTok product video for: {produk}.",
        f"Visual style: {style}. Framing: {FRAME_HINT.get(framing, '')}.",
        "Follow the attached storyboard frames in exact order:",
        *beats,
        AUDIO_HINT.get(audio, ""),
    ]
    if audio == "vo" and narasi:
        parts.append(f'The voiceover says exactly, in Bahasa Indonesia: "{narasi}"')
    if board.get("character_lock"):
        parts.append(f"Character: {board['character_lock']}")
    parts += [MOTION_LOCK, CONSISTENCY_LOCK, ANOMALY_LOCK, LANGUAGE_LOCK,
              "Make it eye-catching and satisfying to watch, clean transitions exactly at the beat boundaries."]
    return "\n".join(parts)


ENHANCE_PROMPT = (
    "Enhance this product photo into a clean HD e-commerce catalog image: "
    "the product is razor sharp and exactly identical in shape, color and details, "
    "studio lighting, clean simple background, remove all clutter and unimportant objects, "
    "no people, no text, no watermark. Vertical 9:16."
)


def catalog_prompt(produk: str, deskripsi: str) -> str:
    return (
        f"Clean HD e-commerce catalog product photo of: {produk}. {deskripsi} "
        "Studio lighting, simple clean background, product centered and razor sharp, "
        "no people, no text, no watermark. Vertical 9:16."
    )
