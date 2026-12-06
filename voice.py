"""Voiceover Bahasa Indonesia via edge-tts (gratis, suara neural)."""
import asyncio
import edge_tts

# id-ID-ArdiNeural (pria) / id-ID-GadisNeural (wanita)
VOICE = "id-ID-ArdiNeural"


async def make_voiceover(text: str, out_path: str, voice: str = VOICE):
    tts = edge_tts.Communicate(text, voice, rate="+5%")
    await tts.save(out_path)


def make_voiceover_sync(text: str, out_path: str, voice: str = VOICE):
    asyncio.run(make_voiceover(text, out_path, voice))
