"""Client flow2api v2 — gambar (dengan referensi), enhance, video dari storyboard."""
import asyncio
import base64
import json
import urllib.error
import time
import urllib.request


def _upstream_detail(body: bytes) -> str:
    """Ambil pesan error upstream yang bermakna dari body HTTP error.

    flow2api/Google mengembalikan penyebab asli (mis. AUDIO_FILTERED) di
    body, bukan di status line — kalau body dibuang, user cuma lihat
    'HTTP Error 502' generik dan penyebab asli hilang. Potong ke 500
    karakter supaya pesan Telegram tetap pendek.
    """
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return text[:500]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            # Pertahankan KEDUANYA: status (mis. AUDIO_FILTERED) + pesan,
            # karena status-lah token yang dikenali saat menelusur penyebab.
            if err.get("status") and err.get("message"):
                return f"{err['status']}: {err['message']}"[:500]
            for key in ("message", "status", "code"):
                if err.get(key):
                    return str(err[key])[:500]
        for key in ("message", "error", "detail", "status"):
            if data.get(key):
                return str(data[key])[:500]
    return text[:500]


def _mime(path: str) -> str:
    p = path.lower()
    if p.endswith(".png"):
        return "image/png"
    if p.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _download(uri: str, timeout: int = 360) -> bytes:
    # curl -C - resume: unduhan lewat tunnel/CF kadang putus di tengah dan
    # urllib gagal resume (Range diabaikan cache) — curl terbukti beres.
    import os
    import subprocess
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".bin")
    os.close(fd)
    try:
        last = None
        for attempt in range(8):
            r = subprocess.run(
                ["curl", "-sL", "-C", "-", "--max-time", str(timeout),
                 "-o", path, uri],
                capture_output=True)
            if r.returncode == 0 and os.path.getsize(path) > 0:
                with open(path, "rb") as f:
                    return f.read()
            last = RuntimeError(
                f"curl gagal ({r.returncode}): {r.stderr.decode('utf-8','ignore')[:200]}")
            time.sleep(3)
        raise last
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


class FlowClient:
    def __init__(self, base: str, api_key: str):
        self.base = base.rstrip("/")
        self.key = api_key

    def _post(self, path: str, body: dict, timeout: int = 180) -> dict:
        req = urllib.request.Request(
            f"{self.base}{path}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.key}"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.load(r)
            except Exception as e:
                # IncompleteRead / koneksi putus di tengah: retry sekali-dua
                import http.client
                if isinstance(e, urllib.error.HTTPError) or attempt == 2:
                    break
                time.sleep(3)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            # JANGAN buang body: di sinilah penyebab asli (mis. AUDIO_FILTERED)
            # berada. Sebelum fix ini, user cuma lihat 'HTTP Error 502'.
            try:
                detail = _upstream_detail(e.read())
            except Exception:
                detail = ""
            msg = f"Upstream {e.code}" + (f": {detail}" if detail else "")
            raise RuntimeError(msg) from e

    def _post_stream(self, path: str, body: dict, timeout: int = 900) -> dict:
        """POST streamGenerateContent (SSE). Koneksi tetap hidup selama
        generate jalan (chunk progres), jadi tidak kena timeout Cloudflare
        524 seperti generateContent biasa di proses >100 detik.
        Return payload terakhir yang punya candidates."""
        req = urllib.request.Request(
            f"{self.base}{path}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.key}",
                     "Accept": "text/event-stream"})
        last = None
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                for raw in r:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        payload = json.loads(data)
                    except Exception:
                        continue
                    if isinstance(payload, dict) and payload.get("error"):
                        err = payload["error"]
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise RuntimeError(f"Upstream: {msg}")
                    if isinstance(payload, dict) and payload.get("candidates"):
                        last = payload
        except urllib.error.HTTPError as e:
            try:
                detail = _upstream_detail(e.read())
            except Exception:
                detail = ""
            raise RuntimeError(f"Upstream {e.code}" + (f": {detail}" if detail else "")) from e
        if last is None:
            raise RuntimeError("Respons stream kosong")
        return last

    @staticmethod
    def _extract_image(res: dict) -> bytes:
        parts = res["candidates"][0]["content"]["parts"]
        img = next((p for p in parts if p.get("inlineData") or p.get("inline_data")), None)
        if img:
            return base64.b64decode((img.get("inlineData") or img.get("inline_data"))["data"])
        f = next((p for p in parts if (p.get("fileData") or {}).get("fileUri") or (p.get("file_data") or {}).get("file_uri")), None)
        if f:
            uri = (f.get("fileData") or {}).get("fileUri") or f["file_data"]["file_uri"]
            return _download(uri)
        raise RuntimeError("Respons gambar kosong: " + str(res)[:300])

    async def generate_image(self, prompt: str, aspect: str = "9:16",
                             ref_paths: list[str] | None = None) -> bytes:
        """Generate gambar; kalau ref_paths diisi, gambar referensi ikut dikirim
        (buat enhance & konsistensi produk/karakter)."""
        ratio = "portrait" if aspect == "9:16" else "landscape"
        model = f"gemini-3.1-flash-image-{ratio}"
        parts: list[dict] = [{"text": prompt}]
        for rp in (ref_paths or [])[:3]:
            with open(rp, "rb") as f:
                parts.append({"inlineData": {
                    "mimeType": _mime(rp),
                    "data": base64.b64encode(f.read()).decode()}})
        res = await asyncio.wait_for(
            asyncio.to_thread(self._post,
                f"/v1beta/models/{model}:generateContent",
                {"contents": [{"parts": parts}]}, 300),
            timeout=360)
        return self._extract_image(res)

    async def generate_video(self, prompt: str, frame_paths: list[str],
                             seconds: int = 10, aspect: str = "9:16") -> bytes:
        """Generate video dari frame storyboard (frame pertama = frame awal,
        sisanya referensi urutan adegan). Audio native dari Flow."""
        ratio = "portrait" if aspect == "9:16" else "landscape"
        slot = next((s for s in (4, 6, 8, 10) if s >= max(1, seconds)), 10)
        model = f"omni-1.2-flash-{slot}s-{ratio}"
        parts: list[dict] = [{"text": prompt}]
        for fp in frame_paths[:3]:
            with open(fp, "rb") as f:
                parts.append({"inlineData": {
                    "mimeType": _mime(fp),
                    "data": base64.b64encode(f.read()).decode()}})
        res = await asyncio.wait_for(
            asyncio.to_thread(self._post_stream,
                f"/v1beta/models/{model}:streamGenerateContent",
                {"contents": [{"parts": parts}]}, 900),
            timeout=900)
        cparts = res["candidates"][0]["content"]["parts"]
        f = next((p for p in cparts
                 if (p.get("fileData") or {}).get("fileUri")
                 or (p.get("file_data") or {}).get("file_uri")), None)
        if not f:
            raise RuntimeError("Respons video kosong: " + str(res)[:300])
        uri = (f.get("fileData") or {}).get("fileUri") or f["file_data"]["file_uri"]
        return _download(uri)

    async def generate_motion(self, prompt: str, video_path: str,
                              char_path: str, seconds: int = 6,
                              aspect: str = "9:16") -> bytes:
        """Motion control asli: video referensi utuh + foto karakter ->
        Omni 1.2 video edit di flow2api (gerakan sama awal-akhir)."""
        ratio = "portrait" if aspect == "9:16" else "landscape"
        slot = max(3, min(15, int(seconds) or 6))
        model = f"omni-1.2-flash-{slot}s-{ratio}"
        with open(video_path, "rb") as f:
            video_b64 = base64.b64encode(f.read()).decode()
        with open(char_path, "rb") as f:
            char_b64 = base64.b64encode(f.read()).decode()
        parts = [
            {"text": prompt},
            {"inlineData": {"mimeType": "video/mp4", "data": video_b64}},
            {"inlineData": {"mimeType": _mime(char_path), "data": char_b64}},
        ]
        # RPC edit kadang ditolak sesaat (code=[3]) — retry otomatis 3x
        last = None
        for attempt in range(3):
            try:
                res = await asyncio.wait_for(
                    asyncio.to_thread(self._post_stream,
                        f"/v1beta/models/{model}:streamGenerateContent",
                        {"contents": [{"parts": parts}]}, 900),
                    timeout=900)
                break
            except RuntimeError as e:
                last = e
                if attempt == 2:
                    raise
                await asyncio.sleep(10)
        cparts = res["candidates"][0]["content"]["parts"]
        f = next((p for p in cparts
                  if (p.get("fileData") or {}).get("fileUri")
                  or (p.get("file_data") or {}).get("file_uri")), None)
        if not f:
            raise RuntimeError("Respons motion kosong: " + str(res)[:300])
        uri = (f.get("fileData") or {}).get("fileUri") or f["file_data"]["file_uri"]
        return _download(uri)
