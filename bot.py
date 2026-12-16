"""Sutradara Bot v3 — storyboard format sheet, UX edit-pesan (chat nggak numpuk)."""
import asyncio
import logging
import os
import time
import uuid
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)

from research import research_products, riset_caption
from webcatalog import cari_kandidat_katalog, bedah_link, unduh_gambar
from admin import (
    ft, FOOTER, ADMIN_IDS, users_db, is_admin, catat_user, cek_ban,
    ban_user, unban_user, boleh_produksi, catat_produksi,
    get_meta, set_meta, stats, daftar_user,
)
from storyboard import (
    generate_storyboard, build_video_prompt, ENHANCE_PROMPT, catalog_prompt,
    ANOMALY_LOCK, CONSISTENCY_LOCK,
)
from flowclient import FlowClient
from motion import (MOTION_FRAME_PROMPT, MOTION_VIDEO_PROMPT,
                    OUTFIT_PROMPT, extract_keyframes, video_duration)
from sheet import compose_sheet

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("sutradara-bot")

BOT_TOKEN = os.environ.get("SUTRADARA_BOT_TOKEN", "")
FLOW_BASE = os.environ.get("FLOW2API_BASE", "http://127.0.0.1:8090")
FLOW_KEY = os.environ.get("FLOW2API_KEY", "sirihsan")
WORKDIR = Path(os.environ.get("SUTRADARA_WORKDIR", "/home/ihsan/sutradara-bot/work"))
ALLOWED_USERS = {u.strip() for u in os.environ.get("SUTRADARA_ALLOWED", "").split(",") if u.strip()}

(MENU, RISET_KAT, PILIH_PRODUK, MANUAL_NAMA, MANUAL_DESK,
 OPSI_STYLE, OPSI_AUDIO, OPSI_FRAME, OPSI_DURASI, FOTO) = range(10)
(APPEAL_TULIS, BC_TULIS, BC_KONFIRM) = range(10, 13)
(MOTION_VIDEO, MOTION_FOTO, OUTFIT_MODEL, OUTFIT_PRODUK) = range(13, 17)

job_lock = asyncio.Lock()
sessions: dict[int, dict] = {}

STYLES = {"ugc": "📱 UGC Natural", "sinematik": "🎬 Sinematik",
          "studio": "✨ Studio Iklan Clean", "aesthetic": "🌸 Aesthetic Pastel"}
AUDIOS = {"vo": "🎙️ Voice Over Indonesia", "asmr": "🎧 ASMR (Suara Produk)",
          "musik": "🎵 Musik Aja",
          "asmr_vo": "🎧🎙️ ASMR + VO ElevenLabs (Edit Manual)"}
FRAMES = {"fullbody": "🧍 Full Body", "setengah": "🧑 Setengah Badan",
          "tangan": "🙌 Tangan Aja", "produk": "📦 Produk Aja",
          "flatlay": "🔽 Flat Lay"}


def new_session(uid: int) -> dict:
    s = {"produk": "", "deskripsi": "", "kandidat": [],
         "style": "ugc", "audio": "vo", "framing": "tangan",
         "durasi": 10, "board": None, "frames": [],
         "status_id": None, "workdir": None, "katalog": None}
    sessions[uid] = s
    return s


def allowed(update: Update) -> bool:
    if not ALLOWED_USERS:
        return True
    u = update.effective_user
    return str(u.id) in ALLOWED_USERS or (u.username or "") in ALLOWED_USERS


async def tolak_kalau_ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return True kalau user sedang di-ban (pesan ban + tombol banding dikirim)."""
    d = cek_ban(update.effective_user.id)
    if not d:
        return False
    bu = d.get("banned_until", 0)
    kapan = "permanen" if bu == -1 else time.strftime("%d-%m-%Y %H:%M",
                                                      time.localtime(bu))
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("📩 Ajukan Banding", callback_data="appeal:ajukan")]])
    await context.bot.send_message(
        update.effective_chat.id,
        ft(f"🚫 *Kamu di-ban{' permanen' if bu == -1 else ' sementara'}*\n\n"
           + (f"⏳ Sampai: *{kapan}*\n" if bu != -1 else "")
           + f"📝 Alasan: {d.get('ban_reason') or '-'}\n\n"
           "Kalau merasa ini salah, ajukan banding ke admin 👇"),
        parse_mode="Markdown", reply_markup=kb)
    return True


def _mode_admin_aktif(update: Update) -> bool:
    s = sessions.get(update.effective_user.id, {})
    return bool(s.get("mode_admin"))


async def _boleh_masuk_produksi(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                s: dict, chat_id: int) -> bool:
    """Ban check + anti-spam flow2api. True kalau boleh lanjut produksi."""
    if await tolak_kalau_ban(update, context):
        return False
    ok, msg = boleh_produksi(update.effective_user.id)
    if not ok:
        await say(context, chat_id, s, msg, fresh=True)
        return False
    catat_produksi(update.effective_user.id)
    return True


def kb_grid(items: dict, prefix: str, cols: int = 2,
            back: bool = False) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(label, callback_data=f"{prefix}:{k}")
            for k, label in items.items()]
    rows = [btns[i:i + cols] for i in range(0, len(btns), cols)]
    if back:
        rows.append([InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")])
    return InlineKeyboardMarkup(rows)


def kb_back_only() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")]])


def kb_opsi_foto(s: dict) -> InlineKeyboardMarkup:
    rows = []
    if s.get("katalog"):
        rows.append([InlineKeyboardButton("✅ Pake Katalog dari Link",
                                          callback_data="foto:keep")])
    rows.append([InlineKeyboardButton("✨ Generate Katalog AI",
                                      callback_data="foto:ai")])
    rows.append([InlineKeyboardButton("🔍 Cari Katalog Mirip di Web",
                                      callback_data="foto:web")])
    rows.append([InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")])
    return InlineKeyboardMarkup(rows)


def teks_opsi_foto(s: dict) -> str:
    t = "📸 "
    if s.get("katalog"):
        t += ("Katalognya udah ada (dari link yang lo kirim tadi 👌) — "
              "mau pake itu, kirim foto sendiri, atau pilih salah satu:")
    else:
        t += ("Kirim *foto produknya* (yang jelas produknya ya), "
              "atau pilih salah satu:")
    return t


DISCLAIMER_AI = (
    "⚠️ *Disclaimer dulu ya*\n\n"
    "Katalog AI ini gw *generate dari deskripsi produk* — jadi hasilnya "
    "*nggak 100% sama persis* sama barang aslinya. Bisa beda dikit di "
    "warna, detail, atau bentuknya.\n\n"
    "Buat bahan video affiliate sih aman, tapi jangan dipake buat katalog "
    "jualan beneran ya 🙏\n\n"
    "Lanjut generate?")


def kb_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔥 Riset Otomatis (Produk Viral)", callback_data="menu:riset")],
        [InlineKeyboardButton("✍️ Manual (Produk Sendiri)", callback_data="menu:manual")],
        [InlineKeyboardButton("🎭 Motion Control (Transfer Gerakan)", callback_data="menu:motion")],
        [InlineKeyboardButton("👗 Ganti Baju AI (Prompt Ajaib)", callback_data="menu:outfit")],
    ])


MENU_TEXT = ("🎬✨ *SUTRADARA BOT* ✨🎬\n\n"
             "Halo, San! 👋\n"
             "Gw studio video AI lo — dari riset produk, storyboard, sampe jadi "
             "video affiliate 10 detik, semua otomatis. Lo tinggal pilih-pilih aja.\n\n"
             "Produknya mau dari mana nih? 👇")


async def say(context: ContextTypes.DEFAULT_TYPE, chat_id: int, s: dict,
              text: str, reply_markup=None, parse_mode: str | None = None,
              fresh: bool = False):
    """Edit pesan status yang sama. fresh=True: hapus status lama & buat pesan
    baru — dipakai setelah user kirim pesan, biar status selalu muncul DI BAWAH
    pesan terakhir user (user nggak ngira pesannya belum diproses).
    Hasil (foto/video) TIDAK lewat sini — selalu pesan baru."""
    text = ft(text)
    mid = s.get("status_id")
    if fresh and mid:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass
        s["status_id"] = None
        mid = None
    if mid:
        try:
            await context.bot.edit_message_text(
                text, chat_id=chat_id, message_id=mid,
                reply_markup=reply_markup, parse_mode=parse_mode)
            return
        except Exception:
            pass
    m = await context.bot.send_message(chat_id, text,
                                       reply_markup=reply_markup,
                                       parse_mode=parse_mode)
    s["status_id"] = m.message_id


# ============================ MULAI ============================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        await update.message.reply_text(ft("Maaf, bot ini privat."))
        return ConversationHandler.END
    catat_user(update.effective_user)
    if get_meta("maintenance", False) and not is_admin(update.effective_user.id):
        await update.message.reply_text(
            ft("🔧 Bot lagi maintenance bentar ya. Coba lagi nanti 🙏"))
        return ConversationHandler.END
    if await tolak_kalau_ban(update, context):
        return ConversationHandler.END
    s = new_session(update.effective_user.id)
    m = await update.message.reply_text(
        ft(MENU_TEXT), parse_mode="Markdown", reply_markup=kb_menu())
    s["status_id"] = m.message_id
    return MENU


async def menu_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if await tolak_kalau_ban(update, context):
        return
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    if q.data == "menu:riset":
        await q.edit_message_text(
            ft("🔥 *Riset Otomatis*\n\nMau riset kategori apa nih? Ketik aja kategorinya "
            "(misal: *dapur*, *skincare*, *gadget*) atau ketik *bebas* biar gw yang mikir:"),
            parse_mode="Markdown", reply_markup=kb_back_only())
        return RISET_KAT
    if q.data == "menu:motion":
        await q.edit_message_text(
            ft("🎭 *Motion Control*\n\nKirim *video referensi* gerakannya "
               "(ideal 5–8 detik, gerakan sederhana, satu orang, badan "
               "kelihatan jelas). Nanti orangnya gw ganti pakai karakter "
               "dari foto lo, gerakannya tetap sama persis 👇"),
            parse_mode="Markdown", reply_markup=kb_back_only())
        return MOTION_VIDEO
    if q.data == "menu:outfit":
        await q.edit_message_text(
            ft("👗 *Ganti Baju AI*\n\nKirim dulu *foto modelnya* "
               "(wajah & pose yang mau dipertahankan) 👇"),
            parse_mode="Markdown", reply_markup=kb_back_only())
        return OUTFIT_MODEL
    await q.edit_message_text(
        ft("✍️ *Mode Manual*\n\nSiap! Kirim *nama produk* yang mau lo buat videonya:"),
        parse_mode="Markdown", reply_markup=kb_back_only())
    return MANUAL_NAMA


# ============================ RISET ============================
async def riset_kategori(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _mode_admin_aktif(update) or await tolak_kalau_ban(update, context):
        return None
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    kat = update.message.text.strip()
    if kat.lower() == "bebas":
        kat = ""
    await say(context, chat_id, s, "🔍 Bentar ya, lagi gw risetin produk paling laris & berpotensi rame...",
              fresh=True)
    try:
        kandidat = await research_products(kat)
    except Exception as e:
        await say(context, chat_id, s, f"😅 Risetnya gagal nih: {e}\nCoba /start lagi ya.")
        return ConversationHandler.END
    s["kandidat"] = kandidat
    btns = [[InlineKeyboardButton(f"{i+1}. {k['nama'][:40]}", callback_data=f"prod:{i}")]
            for i, k in enumerate(kandidat)]
    btns.append([InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")])
    teks = "🔥 *Hasil riset — produk yang berpotensi rame:*\n"
    for i, k in enumerate(kandidat):
        teks += (f"\n*{i+1}. {k['nama']}* ({k.get('harga_kisaran','')})\n"
                 f"_{k.get('alasan','')}_")
    teks += "\n\n👇 Tap produk yang lo mau ya:"
    await say(context, chat_id, s, teks, reply_markup=InlineKeyboardMarkup(btns),
              parse_mode="Markdown")
    return PILIH_PRODUK


async def produk_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    k = s["kandidat"][int(q.data.split(":")[1])]
    s["produk"] = k["nama"]
    s["deskripsi"] = k.get("deskripsi", "")
    await q.edit_message_text(
        ft(f"✅ Oke, produknya: *{k['nama']}*\n\n🎨 Sekarang pilih *style video*:"),
        parse_mode="Markdown", reply_markup=kb_grid(STYLES, "style", back=True))
    return OPSI_STYLE


# ============================ MANUAL ============================
async def manual_nama(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _mode_admin_aktif(update) or await tolak_kalau_ban(update, context):
        return None
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    teks = update.message.text.strip()
    if teks.lower().startswith(("http://", "https://")):
        s["produk"] = ""
        return await manual_link(update, context, s, chat_id, teks)
    s["produk"] = teks
    await say(context, chat_id, s,
              f"✅ Produk: *{s['produk']}*\n\nCeritain produknya dikit ya — "
              "*deskripsi produknya* "
              "(bentuk, warna, bahan, fungsi, keunggulan — makin detail makin akurat hasilnya).\n\n"
              "Atau *paste link produknya* langsung (Shopee / TikTok Shop / Tokopedia / link apa aja) — "
              "biar gw yang bedah + ambil gambarnya sekalian 🔗",
              parse_mode="Markdown", reply_markup=kb_back_only(), fresh=True)
    return MANUAL_DESK


async def manual_deskripsi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _mode_admin_aktif(update) or await tolak_kalau_ban(update, context):
        return None
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    teks = update.message.text.strip()
    if teks.lower().startswith(("http://", "https://")):
        return await manual_link(update, context, s, chat_id, teks)
    s["deskripsi"] = teks
    await say(context, chat_id, s, "🎨 Pilih *style video*:",
              reply_markup=kb_grid(STYLES, "style", back=True), parse_mode="Markdown",
              fresh=True)
    return OPSI_STYLE


async def manual_link(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      s: dict, chat_id: int, url: str):
    """Bedah link produk: ambil info + gambar jadi katalog."""
    await say(context, chat_id, s,
              "🔗 Link diterima! Bentar, gw bedah dulu isinya...",
              fresh=True)
    try:
        info = await asyncio.to_thread(bedah_link, url)
    except Exception as e:
        log.exception("bedah link gagal")
        await say(context, chat_id, s,
                  f"😅 Linknya nggak bisa gw bedah ({e}).\n"
                  "Ketik *deskripsi produknya* manual aja ya "
                  "(bentuk, warna, bahan, fungsi, keunggulan):",
                  parse_mode="Markdown", reply_markup=kb_back_only())
        return MANUAL_DESK
    if info.get("nama"):
        s["produk"] = info["nama"]
    s["deskripsi"] = info.get("deskripsi", "")
    workdir = _siapkan_workdir(s)
    if info.get("image_url"):
        try:
            dest = workdir / "katalog_link.jpg"
            await asyncio.to_thread(unduh_gambar, info["image_url"], str(dest))
            s["katalog"] = str(dest)
        except Exception:
            log.exception("unduh gambar link gagal")
            s["katalog"] = None
    else:
        s["katalog"] = None
    ringkas = (f"✅ *Link kebedah!*\n\n📦 *{s['produk']}*\n"
               + (f"💰 {info['harga']}\n" if info.get("harga") else "")
               + f"📝 {s['deskripsi']}\n")
    if s.get("katalog"):
        await context.bot.send_photo(
            chat_id, photo=open(s["katalog"], "rb"),
            caption=ft("🖼️ Gambar produknya udah gw ambil dari linknya 👆"))
        ringkas += "\n🖼️ Gambar katalog udah aman — nanti bisa lo ganti juga di langkah katalog."
    else:
        ringkas += "\n🖼️ Gambarnya nggak ketemu di linknya — nanti pilih katalog di langkah foto ya."
    await say(context, chat_id, s, ringkas + "\n🎨 Pilih *style video*:",
              reply_markup=kb_grid(STYLES, "style", back=True),
              parse_mode="Markdown", fresh=True)
    return OPSI_STYLE


# ============================ OPSI ============================
async def style_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    s["style"] = q.data.split(":")[1]
    await q.edit_message_text(
        ft(f"🎨 Style: *{STYLES[s['style']]}*\n\n🔊 Audionya mau yang gimana?"),
        parse_mode="Markdown", reply_markup=kb_grid(AUDIOS, "audio", cols=1, back=True))
    return OPSI_AUDIO


async def audio_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    s["audio"] = q.data.split(":")[1]
    await q.edit_message_text(
        ft(f"🔊 Audio: *{AUDIOS[s['audio']]}*\n\n🎥 Framing-nya (yang keliatan di video) mau apa?"),
        parse_mode="Markdown", reply_markup=kb_grid(FRAMES, "frame", back=True))
    return OPSI_FRAME


async def frame_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    s["framing"] = q.data.split(":")[1]
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("⏱️ 6 dtk", callback_data="dur:6"),
        InlineKeyboardButton("⏱️ 8 dtk", callback_data="dur:8"),
        InlineKeyboardButton("⏱️ 10 dtk", callback_data="dur:10"),
    ], [InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")]])
    await q.edit_message_text(
        ft(f"🎥 Framing: *{FRAMES[s['framing']]}*\n\n⏱️ Terakhir, durasinya berapa detik?"),
        parse_mode="Markdown", reply_markup=kb)
    return OPSI_DURASI


async def durasi_picked(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    s["durasi"] = int(q.data.split(":")[1])
    await q.edit_message_text(
        ft(f"⏱️ Durasi: *{s['durasi']} detik*, sip!\n\n" + teks_opsi_foto(s)),
        parse_mode="Markdown", reply_markup=kb_opsi_foto(s))
    return FOTO


# ============================ FOTO ============================
def _siapkan_workdir(s: dict) -> Path:
    workdir = WORKDIR / uuid.uuid4().hex[:8]
    workdir.mkdir(parents=True, exist_ok=True)
    s["workdir"] = str(workdir)
    return workdir


async def foto_diterima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    if not await _boleh_masuk_produksi(update, context, s, chat_id):
        return None
    workdir = _siapkan_workdir(s)
    photo = update.message.photo[-1]
    f = await context.bot.get_file(photo.file_id)
    path = workdir / "katalog_user.jpg"
    await f.download_to_drive(str(path))
    s["katalog"] = str(path)
    await say(context, chat_id, s, "📸 Foto diterima! Mulai produksi ya, pantau di sini 👇", fresh=True)
    asyncio.create_task(produksi_awal(context, chat_id, s))
    return ConversationHandler.END


async def foto_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Tombol Generate Katalog AI -> tampilkan disclaimer dulu."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Lanjut, Generate", callback_data="foto:ai_ok")],
        [InlineKeyboardButton("⬅️ Kembali", callback_data="foto:ai_back")],
    ])
    await q.edit_message_text(ft(DISCLAIMER_AI), parse_mode="Markdown",
                              reply_markup=kb)


async def foto_ai_ok(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User setuju disclaimer -> generate katalog AI."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    if not await _boleh_masuk_produksi(update, context, s, q.message.chat_id):
        return None
    _siapkan_workdir(s)
    s["katalog"] = None
    asyncio.create_task(produksi_awal(context, q.message.chat_id, s))
    return ConversationHandler.END


async def foto_kembali_opsi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Kembali dari disclaimer ke opsi katalog."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(ft(teks_opsi_foto(s)), parse_mode="Markdown",
                              reply_markup=kb_opsi_foto(s))


async def opsi_foto_baru(context: ContextTypes.DEFAULT_TYPE, chat_id: int, s: dict):
    """Tampilkan ulang opsi katalog sebagai pesan baru (buat setelah hapus foto kandidat)."""
    await say(context, chat_id, s, teks_opsi_foto(s), parse_mode="Markdown",
              reply_markup=kb_opsi_foto(s), fresh=True)


async def foto_keep(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Pake katalog yang udah ada dari link -> langsung produksi."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    chat_id = q.message.chat_id
    if not await _boleh_masuk_produksi(update, context, s, chat_id):
        return None
    await say(context, chat_id, s,
              "📸 Oke, pake katalog dari link! Mulai produksi ya, pantau di sini 👇",
              fresh=True)
    asyncio.create_task(produksi_awal(context, chat_id, s))
    return ConversationHandler.END


async def foto_web(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cari katalog yang mirip di web (Shopee/Tokopedia/dll)."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    chat_id = q.message.chat_id
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("🔍 Oke, gw cariin katalog yang mirip di web "
        "(Shopee / Tokopedia / TikTok Shop / dll)... bentar ya ⏳"))
    _siapkan_workdir(s)
    try:
        cands = await asyncio.to_thread(cari_kandidat_katalog,
                                        s["produk"], s["deskripsi"])
    except Exception as e:
        log.exception("cari katalog web gagal")
        await say(context, chat_id, s,
                  f"😅 Gagal nyari di web ({e}).\n\n" + teks_opsi_foto(s),
                  parse_mode="Markdown", reply_markup=kb_opsi_foto(s))
        return
    s["webcands"] = cands
    s["webidx"] = 0
    await kirim_kandidat_web(context, chat_id, s)


async def kirim_kandidat_web(context: ContextTypes.DEFAULT_TYPE,
                             chat_id: int, s: dict,
                             hapus_msg_id: int | None = None):
    """Unduh & kirim kandidat gambar berikutnya. Habis -> kembali ke opsi foto."""
    cands = s.get("webcands", [])
    idx = s.get("webidx", 0)
    dest = None
    while idx < len(cands):
        dest = Path(s["workdir"]) / f"webcand{idx}.jpg"
        try:
            await asyncio.to_thread(unduh_gambar, cands[idx]["img"], str(dest))
            break
        except Exception:
            log.warning("unduh kandidat %d gagal: %s", idx, cands[idx]["img"][:80])
            idx += 1
    s["webidx"] = idx
    if hapus_msg_id:
        try:
            await context.bot.delete_message(chat_id=chat_id,
                                             message_id=hapus_msg_id)
        except Exception:
            pass
    if idx >= len(cands):
        await say(context, chat_id, s,
                  "😅 Kandidat gambarnya habis / nggak ada yang bisa diunduh.\n\n"
                  + teks_opsi_foto(s),
                  parse_mode="Markdown", reply_markup=kb_opsi_foto(s), fresh=True)
        return
    c = cands[idx]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Gunakan Katalog Ini",
                              callback_data="webcat:use")],
        [InlineKeyboardButton("🔍 Cari Lagi", callback_data="webcat:next")],
        [InlineKeyboardButton("❌ Batal", callback_data="webcat:cancel"),
         InlineKeyboardButton("⬅️ Kembali", callback_data="webcat:back")],
    ])
    m = await context.bot.send_photo(
        chat_id, photo=open(dest, "rb"),
        caption=ft(f"🖼️ *Kandidat {idx + 1}/{len(cands)}*\n"
                f"📍 {(c['title'] or '-')[:60]}\n🔗 {c['domain']}"),
        parse_mode="Markdown", reply_markup=kb)
    s["webcand_msg"] = m.message_id


async def webcat_use(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User setuju kandidat -> pake sebagai katalog, lanjut produksi."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    chat_id = q.message.chat_id
    if not await _boleh_masuk_produksi(update, context, s, chat_id):
        return None
    idx = s.get("webidx", 0)
    s["katalog"] = str(Path(s["workdir"]) / f"webcand{idx}.jpg")
    try:
        await q.edit_message_caption(caption=ft("✅ Katalog dipilih!"),
                                     reply_markup=None)
    except Exception:
        pass
    await say(context, chat_id, s,
              "📸 Katalog dari web diterima! Mulai produksi ya, pantau di sini 👇",
              fresh=True)
    asyncio.create_task(produksi_awal(context, chat_id, s))
    return ConversationHandler.END


async def webcat_next(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cari lagi -> kandidat berikutnya."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["webidx"] = s.get("webidx", 0) + 1
    await kirim_kandidat_web(context, q.message.chat_id, s,
                             hapus_msg_id=q.message.message_id)


async def webcat_batal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Batal / Kembali dari kandidat web -> opsi katalog."""
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    chat_id = q.message.chat_id
    try:
        await context.bot.delete_message(chat_id=chat_id,
                                         message_id=q.message.message_id)
    except Exception:
        pass
    await opsi_foto_baru(context, chat_id, s)


# ============================ PRODUKSI ============================
async def produksi_awal(context: ContextTypes.DEFAULT_TYPE, chat_id: int, s: dict):
    """Katalog -> enhance -> storyboard -> frame -> sheet. Berhenti di tombol approve."""
    workdir = Path(s["workdir"])
    flow = FlowClient(FLOW_BASE, FLOW_KEY)
    async with job_lock:
        try:
            if not s.get("katalog"):
                await say(context, chat_id, s, "⏳ *Tahap 1/5* — Generate gambar katalog...",
                          parse_mode="Markdown")
                img = await flow.generate_image(
                    catalog_prompt(s["produk"], s["deskripsi"]), "9:16")
                p = workdir / "katalog.jpg"
                p.write_bytes(img)
                s["katalog"] = str(p)
            await context.bot.send_photo(chat_id, photo=open(s["katalog"], "rb"),
                                         caption=ft("📸 Gambar Katalog"))

            await say(context, chat_id, s,
                      "⏳ *Tahap 2/5* — Enhance ke HD (produk tajam, bagian nggak penting dibuang)...",
                      parse_mode="Markdown")
            img = await flow.generate_image(ENHANCE_PROMPT, "9:16",
                                            ref_paths=[s["katalog"]])
            p = workdir / "katalog_hd.jpg"
            p.write_bytes(img)
            s["katalog_hd"] = str(p)
            await context.bot.send_photo(chat_id, photo=open(p, "rb"),
                                         caption=ft("✨ Katalog HD"))

            await say(context, chat_id, s, "⏳ *Tahap 3/5* — Nyusun storyboard...",
                      parse_mode="Markdown")
            board = await generate_storyboard(
                s["produk"], s["deskripsi"], s["durasi"],
                s["style"], s["audio"], s["framing"])
            s["board"] = board
            scenes = board["scenes"]

            await say(context, chat_id, s, "⏳ *Tahap 4/5* — Gambar frame storyboard...",
                      parse_mode="Markdown")
            frames = []
            for i, sc in enumerate(scenes):
                await say(context, chat_id, s,
                          f"⏳ *Tahap 4/5* — Frame {i+1}/{len(scenes)}: {sc['judul']}...",
                          parse_mode="Markdown")
                prompt = f"{sc['visual_prompt']}\n{CONSISTENCY_LOCK}\n{ANOMALY_LOCK}"
                img = await flow.generate_image(prompt, "9:16",
                                                ref_paths=[s["katalog_hd"]])
                fp = workdir / f"frame{i+1}.jpg"
                fp.write_bytes(img)
                frames.append(str(fp))
            s["frames"] = frames

            sheet_path = workdir / "storyboard_sheet.jpg"
            compose_sheet(board, s["produk"], "Promosi", s["durasi"],
                          s["katalog_hd"], frames, str(sheet_path))
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🚀 Gas Bikin Video", callback_data="gas:video")],
                [InlineKeyboardButton("❌ Batal", callback_data="gas:batal")],
            ])
            await context.bot.send_photo(
                chat_id, photo=open(sheet_path, "rb"),
                caption=ft(f"🎞️ *Storyboard: {board['title']}*\nCek dulu — kalau oke, gas bikin video."),
                parse_mode="Markdown", reply_markup=kb)
            await say(context, chat_id, s,
                      "✅ Storyboard selesai. Menunggu persetujuan kamu di sheet di atas 👆")
        except Exception as e:
            log.exception("produksi_awal gagal")
            await say(context, chat_id, s, f"❌ Gagal: {e}\n/start untuk ulangi.")


async def gas_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Tombol Batal Bikin Video selama generate video jalan."""
    q = update.callback_query
    await q.answer()
    s = sessions.get(q.from_user.id)
    if not s:
        return
    t = s.get("video_task")
    if t and not t.done():
        t.cancel()
    try:
        await context.bot.edit_message_text(
            ft("⏳ Lagi dibatalkan..."),
            chat_id=q.message.chat_id, message_id=q.message.message_id)
    except Exception:
        pass


async def gas_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lanjutan setelah user approve sheet: generate video dari frame storyboard."""
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    chat_id = q.message.chat_id
    s = sessions.get(uid)
    if await tolak_kalau_ban(update, context):
        return
    if q.data == "gas:batal" or not s or not s.get("frames"):
        try:
            await q.edit_message_caption(caption=ft("❌ Dibatalkan."))
        except Exception:
            pass
        return
    s["video_task"] = asyncio.current_task()
    workdir = Path(s["workdir"])
    flow = FlowClient(FLOW_BASE, FLOW_KEY)
    async with job_lock:
        try:
            kb_stop = InlineKeyboardMarkup([[
                InlineKeyboardButton("❌ Batal Bikin Video", callback_data="gas:stop")]])
            await say(context, chat_id, s,
                      "🚀 Siap, gas! Lagi gw bikinin videonya dari storyboard — "
                      "ini bagian paling lama, sabar dikit ya 🙏",
                      fresh=True, reply_markup=kb_stop)
            board = s["board"]
            vprompt = build_video_prompt(board, s["produk"], s["durasi"],
                                         s["style"], s["audio"], s["framing"])
            frames = s["frames"]
            try:
                mp4 = await flow.generate_video(vprompt, frames,
                                                seconds=s["durasi"], aspect="9:16")
            except Exception:
                # fallback: frame pertama saja
                mp4 = await flow.generate_video(vprompt, frames[:1],
                                                seconds=s["durasi"], aspect="9:16")
            out = workdir / "final.mp4"
            out.write_bytes(mp4)
            s["video_task"] = None
            await say(context, chat_id, s, "🎉 Videonya jadi! Nih hasilnya:")
            await context.bot.send_video(chat_id, video=open(out, "rb"),
                                         caption=ft(f"🎬 {board['title']}"))
            if s["audio"] == "asmr_vo":
                scenes = board["scenes"]
                seg = max(1, s["durasi"] // max(1, len(scenes)))
                lines, t = [], 0
                for i, sc in enumerate(scenes):
                    t2 = s["durasi"] if i == len(scenes) - 1 else t + seg
                    if sc.get("narasi"):
                        lines.append(f"Scene {i+1} ({t}-{t2} dtk): {sc['narasi']}")
                    t = t2
                full = " ".join(sc["narasi"] for sc in scenes if sc.get("narasi"))
                await context.bot.send_message(
                    chat_id,
                    ft("🎙️ *Skrip VO buat ElevenLabs*\n\n"
                    "Video di atas suaranya ASMR aja — VO-nya lo pasang manual "
                    "pas edit, pake skrip ini:\n\n"
                    f"📋 *Teks lengkap — tinggal copy-paste ke ElevenLabs:*\n```\n{full}\n```\n\n"
                    "⏱️ *Rincian per scene:*\n" + "\n".join(lines) + "\n\n"
                    "Cara pakai: buka elevenlabs.io → Text to Speech → paste teks "
                    "lengkapnya → pilih voice Bahasa Indonesia → generate → "
                    "download MP3-nya → gabungin ke video pas ngedit (timing-nya "
                    "ikut rincian per scene di atas)."),
                    parse_mode="Markdown")
            # Caption + hashtag: riset dulu dari tren terkini, kirim di tiap video jadi
            await say(context, chat_id, s,
                      "📝 Videonya udah jadi! Bentar, gw risetin caption + hashtag yang pas dulu...")
            try:
                ch = await asyncio.to_thread(riset_caption, s["produk"],
                                             s["deskripsi"])
                isi = f"{ch['caption']}\n\n{' '.join(ch['hashtags'])}"
                await context.bot.send_message(
                    chat_id,
                    ft("📝 *Caption + hashtag siap posting*\n"
                    "Tinggal copy-paste ke TikTok ya 👇\n"
                    f"```\n{isi}\n```"),
                    parse_mode="Markdown")
                await say(context, chat_id, s,
                          "✅ Beres semua! Videonya di atas 👆 caption + hashtag tinggal copy. "
                          "Mau bikin lagi? /start aja 🚀")
            except Exception:
                log.exception("riset caption gagal")
                await say(context, chat_id, s,
                          "😅 Caption-nya gagal gw riset, tapi videonya udah jadi di atas 👆")
        except asyncio.CancelledError:
            s["video_task"] = None
            await say(context, chat_id, s, "⏹️ Pembuatan video udah dibatalkan.")
        except Exception as e:
            log.exception("gas_video gagal")
            await say(context, chat_id, s, f"😅 Waduh, videonya gagal dibikin: {e}\nCoba /start lagi ya.")


# ============================ MOTION CONTROL ============================
async def motion_video_diterima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    msg = update.message
    media = msg.video or msg.document
    if not media:
        await say(context, chat_id, s, "Kirim videonya ya beb 🎬", fresh=True)
        return MOTION_VIDEO
    if not await _boleh_masuk_produksi(update, context, s, chat_id):
        return ConversationHandler.END
    workdir = _siapkan_workdir(s)
    f = await media.get_file()
    vpath = workdir / "motion_ref.mp4"
    await f.download_to_drive(str(vpath))
    try:
        dur = await asyncio.to_thread(video_duration, str(vpath))
        frames = await asyncio.to_thread(extract_keyframes, str(vpath), workdir)
    except Exception as e:
        log.exception("motion extract gagal")
        await say(context, chat_id, s,
                  f"😅 Video referensinya gagal dibaca: {e}\nCoba kirim video lain ya.",
                  fresh=True, reply_markup=kb_back_only())
        return MOTION_VIDEO
    s["motion_frames"] = frames
    s["motion_durasi"] = max(4, min(10, round(dur) or 6))
    await say(context, chat_id, s,
              "✅ Video referensi diterima! Sekarang kirim *foto karakternya* "
              "(wajah jelas, idealnya character sheet / full body biar "
              "konsisten dan nggak jadi orang lain) 👇",
              fresh=True, parse_mode="Markdown", reply_markup=kb_back_only())
    return MOTION_FOTO


async def motion_foto_diterima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    workdir = Path(s["workdir"])
    f = await update.message.photo[-1].get_file()
    char = workdir / "motion_char.jpg"
    await f.download_to_drive(str(char))
    flow = FlowClient(FLOW_BASE, FLOW_KEY)
    async with job_lock:
        try:
            await say(context, chat_id, s,
                      "🎭 Lagi mindahin karakter ke gerakan "
                      "(3 frame sekaligus, pose & background dikunci)...",
                      fresh=True)
            async def _edit_frame(i, frame):
                img = await flow.generate_image(
                    MOTION_FRAME_PROMPT, aspect="9:16",
                    ref_paths=[frame, str(char)])
                out = workdir / f"motion_edited_{i}.jpg"
                out.write_bytes(img)
                return str(out)
            edited = list(await asyncio.gather(*[
                _edit_frame(i, f) for i, f in enumerate(s["motion_frames"])]))
            await say(context, chat_id, s,
                      "🚀 Frame beres, lagi render videonya (Omni 1.2, "
                      "satu gerakan kontinu tanpa cut)...")
            mp4 = await flow.generate_video(
                MOTION_VIDEO_PROMPT, edited,
                seconds=s.get("motion_durasi", 6), aspect="9:16")
            out = workdir / "motion_final.mp4"
            out.write_bytes(mp4)
            await say(context, chat_id, s, "🎉 Motion control-nya jadi! Nih:")
            await context.bot.send_video(
                chat_id, video=open(out, "rb"),
                caption=ft("🎭 Motion Control — gerakan sama, karakter dari foto lo"))
            await say(context, chat_id, s,
                      "✅ Beres! Mau bikin lagi? /start aja 🚀")
        except Exception as e:
            log.exception("motion control gagal")
            await say(context, chat_id, s,
                      f"😅 Waduh, motion control-nya gagal: {e}\nCoba /start lagi ya.")
    return ConversationHandler.END


# ============================ GANTI BAJU ============================
async def outfit_model_diterima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    if not await _boleh_masuk_produksi(update, context, s, chat_id):
        return ConversationHandler.END
    workdir = _siapkan_workdir(s)
    f = await update.message.photo[-1].get_file()
    model = workdir / "outfit_model.jpg"
    await f.download_to_drive(str(model))
    s["outfit_model"] = str(model)
    await say(context, chat_id, s,
              "✅ Foto model diterima! Sekarang kirim *foto baju/produknya* "
              "(yang mau dipakaikan ke model) 👇",
              fresh=True, parse_mode="Markdown", reply_markup=kb_back_only())
    return OUTFIT_PRODUK


async def outfit_produk_diterima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions[update.effective_user.id]
    chat_id = update.effective_chat.id
    workdir = Path(s["workdir"])
    f = await update.message.photo[-1].get_file()
    produk = workdir / "outfit_produk.jpg"
    await f.download_to_drive(str(produk))
    flow = FlowClient(FLOW_BASE, FLOW_KEY)
    async with job_lock:
        try:
            await say(context, chat_id, s,
                      "👗 Lagi ganti bajunya pakai prompt ajaib "
                      "(wajah, pose & background dikunci)...", fresh=True)
            img = await flow.generate_image(
                OUTFIT_PROMPT, aspect="9:16",
                ref_paths=[s["outfit_model"], str(produk)])
            out = workdir / "outfit_final.jpg"
            out.write_bytes(img)
            await say(context, chat_id, s, "🎉 Jadi! Nih hasilnya:")
            await context.bot.send_photo(
                chat_id, photo=open(out, "rb"),
                caption=ft("👗 Ganti Baju AI — wajah & pose tetap, outfit dari produk"))
            await say(context, chat_id, s,
                      "✅ Beres! Mau bikin lagi? /start aja 🚀")
        except Exception as e:
            log.exception("ganti baju gagal")
            await say(context, chat_id, s,
                      f"😅 Waduh, ganti bajunya gagal: {e}\nCoba /start lagi ya.")
    return ConversationHandler.END



async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(ft("Oke, dibatalkan. /start lagi kalau mau mulai dari awal ya 👋"))
    return ConversationHandler.END


# ============================ NAVIGASI KEMBALI ============================
async def _ke_menu(q, s):
    s["status_id"] = q.message.message_id
    await q.edit_message_text(ft(MENU_TEXT), parse_mode="Markdown",
                              reply_markup=kb_menu())
    return MENU


async def back_to_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await _ke_menu(q, sessions[q.from_user.id])


async def back_dari_produk(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("🔥 *Riset Otomatis*\n\nMau riset kategori apa nih? Ketik aja kategorinya "
        "(misal: *dapur*, *skincare*, *gadget*) atau ketik *bebas* biar gw yang mikir:"),
        parse_mode="Markdown", reply_markup=kb_back_only())
    return RISET_KAT


async def back_dari_desk(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("✍️ *Mode Manual*\n\nSiap! Kirim *nama produk* yang mau lo buat videonya:"),
        parse_mode="Markdown", reply_markup=kb_back_only())
    return MANUAL_NAMA


async def back_dari_style(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    if s.get("kandidat"):
        btns = [[InlineKeyboardButton(f"{i+1}. {k['nama'][:40]}", callback_data=f"prod:{i}")]
                for i, k in enumerate(s["kandidat"])]
        btns.append([InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")])
        teks = "🔥 *Hasil riset — produk yang berpotensi rame:*\n"
        for i, k in enumerate(s["kandidat"]):
            teks += (f"\n*{i+1}. {k['nama']}* ({k.get('harga_kisaran','')})\n"
                     f"_{k.get('alasan','')}_")
        teks += "\n\n👇 Tap produk yang lo mau ya:"
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(btns))
        return PILIH_PRODUK
    return await _ke_menu(q, s)


async def back_dari_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("🎨 Sekarang pilih *style video*:"),
        parse_mode="Markdown", reply_markup=kb_grid(STYLES, "style", back=True))
    return OPSI_STYLE


async def back_dari_frame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("🔊 Audionya mau yang gimana?"),
        parse_mode="Markdown", reply_markup=kb_grid(AUDIOS, "audio", cols=1, back=True))
    return OPSI_AUDIO


async def back_dari_durasi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    await q.edit_message_text(
        ft("🎥 Framing-nya (yang keliatan di video) mau apa?"),
        parse_mode="Markdown", reply_markup=kb_grid(FRAMES, "frame", back=True))
    return OPSI_FRAME


async def back_dari_foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions[q.from_user.id]
    s["status_id"] = q.message.message_id
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("⏱️ 6 dtk", callback_data="dur:6"),
        InlineKeyboardButton("⏱️ 8 dtk", callback_data="dur:8"),
        InlineKeyboardButton("⏱️ 10 dtk", callback_data="dur:10"),
    ], [InlineKeyboardButton("⬅️ Kembali", callback_data="nav:back")]])
    await q.edit_message_text(ft("⏱️ Terakhir, durasinya berapa detik?"),
                              reply_markup=kb)
    return OPSI_DURASI


# ============================ ADMIN ============================
DURASI_BAN = [("1 jam", 3600), ("1 hari", 86400), ("7 hari", 604800),
              ("30 hari", 2592000)]


def _teks_panel_admin() -> tuple:
    st = stats()
    maint = "🔴 ON" if get_meta("maintenance", False) else "🟢 OFF"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 Daftar User", callback_data="admin:users"),
         InlineKeyboardButton("📊 Statistik", callback_data="admin:stats")],
        [InlineKeyboardButton("📢 Broadcast", callback_data="admin:bc"),
         InlineKeyboardButton(f"🔧 Maintenance: {maint}",
                              callback_data="admin:maint")],
    ])
    teks = (f"🛠️ *Panel Admin*\n\n👥 User: {st['total_user']} | "
            f"⛔ Banned: {st['banned']}\n"
            f"🎬 Produksi hari ini: {st['prod_hari_ini']} "
            f"(total {st['prod_total']})")
    return teks, kb


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(ft("⛔ Khusus admin."))
        return
    teks, kb = _teks_panel_admin()
    await update.message.reply_text(ft(teks), parse_mode="Markdown",
                                    reply_markup=kb)


def _teks_user(uid: str) -> tuple:
    d = users_db.get(uid, {})
    uname = f"@{d['username']}" if d.get("username") else "(tanpa username)"
    bu = d.get("banned_until", 0)
    if bu == -1:
        status = "⛔ Ban permanen"
    elif bu and bu > time.time():
        status = ("⛔ Ban sampai "
                  + time.strftime("%d-%m-%Y %H:%M", time.localtime(bu)))
    else:
        status = "✅ Aktif"
    gabung = time.strftime("%d-%m-%Y", time.localtime(d.get("first_seen", 0))) \
        if d.get("first_seen") else "-"
    aktif = time.strftime("%d-%m-%Y %H:%M", time.localtime(d.get("last_seen", 0))) \
        if d.get("last_seen") else "-"
    teks = (f"👤 *{uname}* ({d.get('nama') or '-'})\n"
            f"🆔 `{uid}`\n"
            f"🔗 {d.get('link') or '-'}\n"
            f"📅 Gabung: {gabung} | Terakhir aktif: {aktif}\n"
            f"🎬 Produksi: {d.get('productions_total', 0)}x "
            f"(hari ini {d.get('prod_hari_ini', 0)}x)\n"
            f"📝 Alasan ban: {d.get('ban_reason') or '-'}\n\n"
            f"Status: *{status}*")
    rows = [[InlineKeyboardButton(f"⏳ {label}",
                                  callback_data=f"admin:ban:{uid}:{detik}")]
            for label, detik in DURASI_BAN]
    rows.append([InlineKeyboardButton("⛔ Ban Permanen",
                                      callback_data=f"admin:ban:{uid}:perm")])
    rows.append([InlineKeyboardButton("✅ Unban",
                                      callback_data=f"admin:unban:{uid}"),
                 InlineKeyboardButton("⬅️ Kembali",
                                      callback_data="admin:users")])
    return teks, InlineKeyboardMarkup(rows)


async def admin_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    data = q.data
    if data == "admin:panel":
        teks, kb = _teks_panel_admin()
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=kb)
    elif data == "admin:users":
        users = daftar_user()
        if not users:
            await q.edit_message_text(
                ft("👥 Belum ada user tercatat."),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ Kembali",
                                         callback_data="admin:panel")]]))
            return
        btns = []
        for uid, d in users:
            label = f"@{(d.get('username') or uid)}"
            if d.get("banned_until") == -1 or d.get("banned_until", 0) > time.time():
                label = "⛔ " + label
            btns.append([InlineKeyboardButton(label[:40],
                                              callback_data=f"admin:user:{uid}")])
        btns.append([InlineKeyboardButton("⬅️ Kembali",
                                          callback_data="admin:panel")])
        await q.edit_message_text(ft("👥 *Daftar User* (tap buat detail):"),
                                  parse_mode="Markdown",
                                  reply_markup=InlineKeyboardMarkup(btns))
    elif data.startswith("admin:user:"):
        uid = data.split(":")[2]
        teks, kb = _teks_user(uid)
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=kb)
    elif data.startswith("admin:ban:"):
        _, _, uid, dur = data.split(":")
        label = "permanen" if dur == "perm" else next(
            (l for l, s in DURASI_BAN if str(s) == dur), dur)
        ban_user(uid, None if dur == "perm" else int(dur), reason="by admin")
        try:
            await context.bot.send_message(
                int(uid),
                ft(f"🚫 Kamu di-ban {label} oleh admin.\n"
                   "Kalau merasa salah, ajukan banding 👇"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📩 Ajukan Banding",
                                         callback_data="appeal:ajukan")]]))
        except Exception:
            pass
        teks, kb = _teks_user(uid)
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=kb)
    elif data.startswith("admin:unban:"):
        uid = data.split(":")[2]
        unban_user(uid)
        try:
            await context.bot.send_message(
                int(uid),
                ft("✅ Ban kamu dicabut admin. Silakan /start lagi 🎉"))
        except Exception:
            pass
        teks, kb = _teks_user(uid)
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=kb)
    elif data == "admin:stats":
        st = stats()
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(
            "⬅️ Kembali", callback_data="admin:panel")]])
        await q.edit_message_text(
            ft(f"📊 *Statistik*\n\n👥 Total user: {st['total_user']}\n"
               f"⛔ Sedang di-ban: {st['banned']}\n"
               f"🎬 Produksi hari ini: {st['prod_hari_ini']}\n"
               f"🎬 Total produksi: {st['prod_total']}"),
            parse_mode="Markdown", reply_markup=kb)
    elif data == "admin:maint":
        set_meta("maintenance", not get_meta("maintenance", False))
        teks, kb = _teks_panel_admin()
        await q.edit_message_text(ft(teks), parse_mode="Markdown",
                                  reply_markup=kb)


# ============================ BANDING ============================
async def appeal_mulai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    s = sessions.setdefault(uid, {"status_id": None})
    s["status_id"] = q.message.message_id
    s["mode_admin"] = "appeal"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
        "❌ Batal", callback_data="appeal:batal")]])
    await q.edit_message_text(
        ft("📩 *Ajukan Banding*\n\nTulis alasan kenapa ban kamu harus dicabut:"),
        parse_mode="Markdown", reply_markup=kb)
    return APPEAL_TULIS


async def appeal_tulis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    s = sessions.get(uid, {})
    alasan = update.message.text.strip()
    d = users_db.get(str(uid), {})
    nama = f"@{d['username']}" if d.get("username") else (d.get("nama") or str(uid))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Terima (Unban)",
                              callback_data=f"appeal:terima:{uid}")],
        [InlineKeyboardButton("❌ Tolak",
                              callback_data=f"appeal:tolak:{uid}")],
    ])
    terkirim = 0
    for aid in ADMIN_IDS:
        try:
            await context.bot.send_message(
                int(aid),
                ft(f"📩 *Banding Baru*\n\n👤 {nama} (`{uid}`)\n"
                   f"🔗 {d.get('link') or '-'}\n📝 Alasan:\n{alasan}"),
                parse_mode="Markdown", reply_markup=kb)
            terkirim += 1
        except Exception:
            pass
    s.pop("mode_admin", None)
    if terkirim:
        await update.message.reply_text(
            ft("✅ Banding terkirim ke admin. Tunggu kabar ya 🙏"))
    else:
        await update.message.reply_text(
            ft("😅 Gagal ngirim ke admin. Coba lagi nanti ya."))
    return ConversationHandler.END


async def appeal_batal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    sessions.get(q.from_user.id, {}).pop("mode_admin", None)
    await q.edit_message_text(ft("Dibatalkan."))
    return ConversationHandler.END


async def appeal_putusan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    _, putusan, uid = q.data.split(":")
    if putusan == "terima":
        unban_user(uid)
        hasil = "✅ DITERIMA"
        info = "Banding kamu *diterima* — ban dicabut, silakan /start lagi 🎉"
    else:
        hasil = "❌ DITOLAK"
        info = "Banding kamu *ditolak* admin. Ban tetap berlaku."
    try:
        await context.bot.send_message(int(uid), ft(info),
                                       parse_mode="Markdown")
    except Exception:
        pass
    try:
        await q.edit_message_text(ft(f"{hasil} — banding dari `{uid}`"),
                                  parse_mode="Markdown")
    except Exception:
        pass


# ============================ BROADCAST ============================
async def bc_mulai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return None
    s = sessions.setdefault(q.from_user.id, {"status_id": None})
    s["status_id"] = q.message.message_id
    s["mode_admin"] = "bc"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
        "❌ Batal", callback_data="admin:bc_no")]])
    await q.edit_message_text(
        ft("📢 *Broadcast*\n\nKetik pesan yang mau dikirim ke semua user:"),
        parse_mode="Markdown", reply_markup=kb)
    return BC_TULIS


async def bc_tulis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = sessions.get(update.effective_user.id, {})
    s["bc_draft"] = update.message.text
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Kirim ke Semua User",
                              callback_data="admin:bc_go")],
        [InlineKeyboardButton("❌ Batal", callback_data="admin:bc_no")],
    ])
    try:
        await update.message.reply_text(
            ft(f"📢 *Preview Broadcast:*\n\n{update.message.text}"),
            parse_mode="Markdown", reply_markup=kb)
    except Exception:
        await update.message.reply_text(
            ft(f"📢 Preview Broadcast:\n\n{update.message.text}"),
            reply_markup=kb)
    return BC_KONFIRM


async def bc_kirim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return ConversationHandler.END
    s = sessions.get(q.from_user.id, {})
    draft = s.pop("bc_draft", "")
    s.pop("mode_admin", None)
    if not draft:
        await q.edit_message_text(ft("Draf kosong, dibatalkan."))
        return ConversationHandler.END
    await q.edit_message_text(ft("📤 Mengirim broadcast..."))
    ok = gagal = 0
    for uid, d in list(users_db.items()):
        if uid.startswith("_") or not isinstance(d, dict) or cek_ban(uid):
            continue
        try:
            await context.bot.send_message(int(uid), ft(draft),
                                           parse_mode="Markdown")
            ok += 1
        except Exception:
            try:
                await context.bot.send_message(int(uid), ft(draft))
                ok += 1
            except Exception:
                gagal += 1
    await q.edit_message_text(
        ft(f"✅ Broadcast terkirim: {ok} berhasil, {gagal} gagal."))
    return ConversationHandler.END


async def bc_batal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    s = sessions.get(q.from_user.id, {})
    s.pop("bc_draft", None)
    s.pop("mode_admin", None)
    await q.edit_message_text(ft("Broadcast dibatalkan."))
    return ConversationHandler.END


def main():
    if not BOT_TOKEN:
        raise SystemExit("Set SUTRADARA_BOT_TOKEN dulu")
    app = Application.builder().token(BOT_TOKEN).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            MENU: [CallbackQueryHandler(menu_picked, pattern=r"^menu:")],
            RISET_KAT: [MessageHandler(filters.TEXT & ~filters.COMMAND, riset_kategori),
                        CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
            PILIH_PRODUK: [CallbackQueryHandler(produk_picked, pattern=r"^prod:"),
                           CallbackQueryHandler(back_dari_produk, pattern=r"^nav:back$")],
            MANUAL_NAMA: [MessageHandler(filters.TEXT & ~filters.COMMAND, manual_nama),
                          CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
            MANUAL_DESK: [MessageHandler(filters.TEXT & ~filters.COMMAND, manual_deskripsi),
                          CallbackQueryHandler(back_dari_desk, pattern=r"^nav:back$")],
            OPSI_STYLE: [CallbackQueryHandler(style_picked, pattern=r"^style:"),
                         CallbackQueryHandler(back_dari_style, pattern=r"^nav:back$")],
            OPSI_AUDIO: [CallbackQueryHandler(audio_picked, pattern=r"^audio:"),
                         CallbackQueryHandler(back_dari_audio, pattern=r"^nav:back$")],
            OPSI_FRAME: [CallbackQueryHandler(frame_picked, pattern=r"^frame:"),
                         CallbackQueryHandler(back_dari_frame, pattern=r"^nav:back$")],
            OPSI_DURASI: [CallbackQueryHandler(durasi_picked, pattern=r"^dur:"),
                          CallbackQueryHandler(back_dari_durasi, pattern=r"^nav:back$")],
            FOTO: [
                MessageHandler(filters.PHOTO, foto_diterima),
                CallbackQueryHandler(foto_ai, pattern=r"^foto:ai$"),
                CallbackQueryHandler(foto_ai_ok, pattern=r"^foto:ai_ok$"),
                CallbackQueryHandler(foto_kembali_opsi,
                                      pattern=r"^foto:ai_back$"),
                CallbackQueryHandler(foto_web, pattern=r"^foto:web$"),
                CallbackQueryHandler(foto_keep, pattern=r"^foto:keep$"),
                CallbackQueryHandler(webcat_use, pattern=r"^webcat:use$"),
                CallbackQueryHandler(webcat_next, pattern=r"^webcat:next$"),
                CallbackQueryHandler(webcat_batal,
                                      pattern=r"^webcat:(cancel|back)$"),
                CallbackQueryHandler(back_dari_foto, pattern=r"^nav:back$"),
            ],
            MOTION_VIDEO: [
                MessageHandler(filters.VIDEO | filters.Document.VIDEO,
                               motion_video_diterima),
                CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
            MOTION_FOTO: [
                MessageHandler(filters.PHOTO, motion_foto_diterima),
                CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
            OUTFIT_MODEL: [
                MessageHandler(filters.PHOTO, outfit_model_diterima),
                CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
            OUTFIT_PRODUK: [
                MessageHandler(filters.PHOTO, outfit_produk_diterima),
                CallbackQueryHandler(back_to_menu, pattern=r"^nav:back$")],
        },
        fallbacks=[CommandHandler("cancel", cancel),
                   CommandHandler("start", start)],
    )
    appeal_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(appeal_mulai,
                                           pattern=r"^appeal:ajukan$")],
        states={APPEAL_TULIS: [
            MessageHandler(filters.TEXT & ~filters.COMMAND, appeal_tulis),
            CallbackQueryHandler(appeal_batal, pattern=r"^appeal:batal$")]},
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    bc_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(bc_mulai, pattern=r"^admin:bc$")],
        states={
            BC_TULIS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, bc_tulis),
                CallbackQueryHandler(bc_batal, pattern=r"^admin:bc_no$")],
            BC_KONFIRM: [
                CallbackQueryHandler(bc_kirim, pattern=r"^admin:bc_go$"),
                CallbackQueryHandler(bc_batal, pattern=r"^admin:bc_no$")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(conv)
    app.add_handler(appeal_conv)
    app.add_handler(bc_conv)
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CallbackQueryHandler(
        admin_cb, pattern=r"^admin:(panel|users|user|ban|unban|stats|maint)"))
    app.add_handler(CallbackQueryHandler(
        appeal_putusan, pattern=r"^appeal:(terima|tolak)"))
    app.add_handler(CallbackQueryHandler(gas_stop, pattern=r"^gas:stop$"))
    app.add_handler(CallbackQueryHandler(gas_video, pattern=r"^gas:"))
    log.info("Sutradara Bot v3 jalan...")
    app.run_polling()


if __name__ == "__main__":
    main()
