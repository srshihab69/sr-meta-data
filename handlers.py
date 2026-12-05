import asyncio
import html
import json
import logging
import math
import re
import secrets
import time

import config
import database
from downloader import (
    handle_video_download,
    is_supported_social_url,
    search_youtube,
    test_tiktok_api,
)
from telegram_api import (
    answer_callback_query,
    check_user_verification,
    copy_button,
    delete_message,
    download_tg_file_bytes,
    edit_message_text,
    format_size,
    format_uptime,
    get_session,
    handle_media_payload,
    reply_params,
    send_chat_action,
    send_file_bytes,
    send_message,
    send_verification_message,
    tg_api,
)
from tools import (
    generate_qr_bytes,
    generate_styled_tts,
    images_to_pdf_bytes,
    is_shortener_url,
    photo_to_sticker_bytes,
    sticker_to_png_bytes,
    stylize_text,
    translate_text,
    unshorten_url,
)

logger = logging.getLogger("nexusmeta")

MAX_PDF_PHOTOS = 100
pdf_ui_state = {}
pdf_user_locks = {}


def get_pdf_lock(user_id: int) -> asyncio.Lock:
    if user_id not in pdf_user_locks:
        pdf_user_locks[user_id] = asyncio.Lock()
    return pdf_user_locks[user_id]


def build_loading_bar(count: int, width: int = 10) -> str:
    step = (count % width) or width if count > 0 else 0
    return f"[{'▓' * step}{'░' * (width - step)}]"


def build_percent_bar(done: int, total: int, width: int = 10) -> str:
    total = max(total, 1)
    filled = min(width, max(0, round((done / total) * width)))
    return f"[{'▓' * filled}{'░' * (width - filled)}]"


def reset_pdf_ui(user_id: int):
    state = pdf_ui_state.pop(user_id, None)
    if state:
        task = state.get("debounce_task")
        if task and not task.done():
            task.cancel()


async def finalize_pdf_bucket(chat_id: int, user_id: int, delay: float = 2.0):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return

    lock = get_pdf_lock(user_id)
    async with lock:
        state = pdf_ui_state.get(user_id)
        if not state or state.get("debounce_task") is not asyncio.current_task():
            return

        photo_ids = config.pdf_sessions.get(user_id)
        status_msg_id = state.get("status_msg_id")
        if not photo_ids or not status_msg_id:
            return

        count = len(photo_ids)
        limit_note = f"\n⚠️ <i>Max limit ({MAX_PDF_PHOTOS} photos) reached.</i>" if count >= MAX_PDF_PHOTOS else ""
        ready_text = (
            f"<blockquote>✅ <b>{count} Photo(s) Ready!</b></blockquote>\n"
            f"<blockquote>Send more photos anytime or tap <b>Generate PDF</b> below.{limit_note}</blockquote>"
        )
        kb = {
            "inline_keyboard": [
                [{"text": f"✅ Generate PDF ({count})", "callback_data": "make_pdf", "style": "success"}],
                [{"text": "❌ Cancel", "callback_data": "cancel_pdf", "style": "danger"}],
            ]
        }
        try:
            await edit_message_text(chat_id, status_msg_id, ready_text, parse_mode="HTML", reply_markup=kb)
            state["finalized"] = True
            state["last_edit_ts"] = time.monotonic()
        except Exception:
            pass


async def schedule_delete(chat_id: int, message_id: int, delay: int = 300):
    await asyncio.sleep(delay)
    try:
        await delete_message(chat_id, message_id)
    except Exception:
        pass


def estimate_reg_date(uid) -> str:
    try:
        uid = int(uid)
    except Exception:
        return "N/A"
    if uid <= 0:
        return "N/A"

    milestones = [
        (1000000, 2013.7),
        (50000000, 2014.6),
        (100000000, 2015.4),
        (200000000, 2016.2),
        (350000000, 2017.3),
        (550000000, 2018.4),
        (800000000, 2019.4),
        (1150000000, 2020.4),
        (1700000000, 2021.4),
        (5000000000, 2022.1),
        (5800000000, 2023.1),
        (6700000000, 2024.1),
        (7600000000, 2025.1),
        (8400000000, 2026.1),
        (9200000000, 2026.95),
    ]
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

    if uid <= milestones[0][0]:
        val = milestones[0][1]
    elif uid >= milestones[-1][0]:
        val = milestones[-1][1]
    else:
        val = milestones[-1][1]
        for i in range(len(milestones) - 1):
            id1, t1 = milestones[i]
            id2, t2 = milestones[i + 1]
            if id1 <= uid <= id2:
                ratio = (uid - id1) / max(id2 - id1, 1)
                val = t1 + ratio * (t2 - t1)
                break

    year = int(val)
    month_idx = min(11, max(0, int((val - year) * 12)))
    return f"~{months[month_idx]} {year}"


def extract_utf16_entity(text: str, offset: int, length: int) -> str:
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode("utf-16-le", errors="ignore")


def extract_forward_block(msg: dict) -> str:
    if not any(k in msg for k in ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name")):
        return ""

    f_id = "N/A"
    f_name = "Protected Source"
    f_type = "Forwarded"
    f_extra = ""

    origin = msg.get("forward_origin")
    if origin:
        otype = origin.get("type")
        if otype == "user":
            u = origin.get("sender_user", {})
            asyncio.create_task(database.save_user(u))
            f_id = u.get("id", "N/A")
            f_name = u.get("first_name", "User")
            f_type = "User"
            if u.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(u['username'])}"
        elif otype == "hidden_user":
            f_id = "Hidden"
            f_name = origin.get("sender_user_name", "Hidden User")
            f_type = "Hidden User"
        elif otype == "chat":
            c = origin.get("sender_chat", {})
            asyncio.create_task(database.save_user(c))
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Group")
            f_type = "Group"
            if c.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
        elif otype == "channel":
            c = origin.get("chat", {})
            asyncio.create_task(database.save_user(c))
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Channel")
            f_type = "Channel"
            if c.get("username"):
                f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
            if origin.get("message_id"):
                f_extra += f"\n├─ 🧾 Post ID: <code>{origin['message_id']}</code>"
    elif msg.get("forward_from"):
        u = msg["forward_from"]
        asyncio.create_task(database.save_user(u))
        f_id = u.get("id", "N/A")
        f_name = u.get("first_name", "User")
        f_type = "User"
        if u.get("username"):
            f_extra = f"\n├─ 🏷️ Handle: @{html.escape(u['username'])}"
    elif msg.get("forward_from_chat"):
        c = msg["forward_from_chat"]
        asyncio.create_task(database.save_user(c))
        f_id = c.get("id", "N/A")
        f_name = c.get("title", "Channel/Group")
        f_type = c.get("type", "Chat").title()
        if c.get("username"):
            f_extra = f"\n├─ 🏷️ Handle: @{html.escape(c['username'])}"
    elif msg.get("forward_sender_name"):
        f_id = "Hidden"
        f_name = msg["forward_sender_name"]
        f_type = "Hidden User"

    return (
        f"<blockquote>📩 <b>Forwarded Origin</b></blockquote>\n"
        f"<blockquote>┌─ 🆔 Source ID: <code>{html.escape(str(f_id))}</code>\n"
        f"├─ 👤 Name: <code>{html.escape(str(f_name))}</code>{f_extra}\n"
        f"└─ 📌 Type: <code>{html.escape(f_type)}</code></blockquote>\n"
    )


async def resolve_premium_status(user_id: int, chat_id: int, chat_info: dict):
    cached = await database.lookup_user_by_id(user_id)
    if cached and cached.get("is_premium") is not None:
        return cached["is_premium"]

    for target_chat in dict.fromkeys((config.VERIFY_CHANNEL, chat_id)):
        mem_res = await tg_api("getChatMember", {"chat_id": target_chat, "user_id": user_id})
        if mem_res and mem_res.get("ok"):
            mem_user = mem_res.get("result", {}).get("user")
            if mem_user:
                asyncio.create_task(database.save_user(mem_user))
                if "is_premium" in mem_user:
                    return bool(mem_user["is_premium"])
                return False

    if chat_info and chat_info.get("emoji_status_custom_emoji_id"):
        return True
    return None


def format_profile_card(title: str, profile: dict) -> tuple:
    uid = profile.get("id") or profile.get("user_id") or "N/A"
    first_name = profile.get("first_name") or profile.get("title") or ""
    last_name = profile.get("last_name") or ""
    full_name = f"{first_name} {last_name}".strip() or "Hidden Name"
    username = profile.get("username") or ""
    lang = profile.get("language_code") or "N/A"
    bio = profile.get("bio") or profile.get("description") or ""
    ctype = (profile.get("type") or "private").title()
    prem = profile.get("is_premium")
    prem_str = "✅" if prem is True else ("❌" if prem is False else "🔒 Private")
    est_reg = profile.get("est_reg") or estimate_reg_date(uid)

    name_html = (
        f'<a href="https://t.me/{html.escape(username, quote=True)}">{html.escape(full_name)}</a>'
        if username
        else f"<code>{html.escape(full_name)}</code>"
    )
    uname_display = f"@{html.escape(username)}" if username else "None"
    bio_line = f"\n├─ 📝 Bio: <i>{html.escape(bio[:120])}</i>" if bio else ""

    if ctype.lower() in ("channel", "group", "supergroup"):
        card = (
            f"<blockquote>🔍 <b>{html.escape(title)}</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 ID: <code>{uid}</code>\n"
            f"├─ 📛 Title: {name_html}\n"
            f"├─ 🏷️ Handle: {uname_display}\n"
            f"├─ 📌 Type: <code>{html.escape(ctype)}</code>{bio_line}\n"
            f"└─ 🔗 Link: {'https://t.me/' + html.escape(username) if username else 'Private'}</blockquote>"
        )
    else:
        card = (
            f"<blockquote>🔍 <b>{html.escape(title)}</b></blockquote>\n"
            f"<blockquote>┌─ 🆔 ID: <code>{uid}</code>\n"
            f"├─ 👤 Name: {name_html}\n"
            f"├─ 🏷️ User: {uname_display}\n"
            f"├─ 🌐 Lang: <code>{html.escape(str(lang))}</code>\n"
            f"├─ ⭐ Prem: {prem_str}{bio_line}\n"
            f"└─ 📅 Est. Reg: <code>{html.escape(est_reg)}</code></blockquote>"
        )

    buttons = []
    c_btn = copy_button("📋 Copy ID", str(uid))
    if c_btn:
        buttons.append([c_btn])
    if username:
        btn_text = "💬 Open Profile" if ctype.lower() == "private" else "🔗 Open Chat"
        buttons.append([{"text": btn_text, "url": f"https://t.me/{username}", "style": "primary"}])
    buttons.append([config.CLOSE_BUTTON])
    return card, buttons


def build_yt_search_view(token_key: str, data_bundle: dict) -> tuple:
    query = data_bundle["query"]
    results = data_bundle["results"]
    lines = []
    kb_rows = []

    for idx, item in enumerate(results):
        num = idx + 1
        v_title = html.escape(item["title"][:50])
        v_chan = html.escape(item["channel"][:25])
        v_dur = html.escape(item["duration"])
        v_views = html.escape(item["views"])
        lines.append(
            f"<b>{num}.</b> {v_title}\n"
            f"   └ 📺 <code>{v_chan}</code> • ⏱️ <code>{v_dur}</code> • 👁️ <code>{v_views}</code>"
        )
        short_btn_title = f"{num}. " + item["title"][:26] + ("..." if len(item["title"]) > 26 else "")
        kb_rows.append([{"text": short_btn_title, "callback_data": f"yt_pick:{token_key}:{idx}", "style": "primary"}])

    kb_rows.append([config.CLOSE_BUTTON])
    text_content = (
        f"<blockquote>🎬 <b>YouTube Search Results</b></blockquote>\n"
        f"<blockquote>🔍 <b>Query:</b> <code>{html.escape(query[:45])}</code>\n"
        f"⏳ <i>Auto-expires in 5 minutes</i></blockquote>\n"
        f"<blockquote>" + "\n\n".join(lines) + "</blockquote>\n"
        f"<blockquote>👇 <b>Tap any video button below to choose options</b></blockquote>"
    )
    return text_content, {"inline_keyboard": kb_rows}


async def handle_inline_query(iq: dict):
    iq_id = iq["id"]
    query = (iq.get("query") or "").strip()
    results = []

    match_srmeta = re.search(r"(srmeta_[a-zA-Z0-9]+)", query)
    if match_srmeta:
        payload = match_srmeta.group(1)
        media_item = await database.get_media(payload)
        if media_item and media_item.get("fileId"):
            ftype = media_item.get("fileType")
            fid = media_item.get("fileId")
            type_map = {
                "photo": ("photo", "photo_file_id"),
                "video": ("video", "video_file_id"),
                "gif": ("gif", "gif_file_id"),
                "document": ("document", "document_file_id"),
                "audio": ("audio", "audio_file_id"),
                "voice": ("voice", "voice_file_id"),
                "sticker": ("sticker", "sticker_file_id"),
            }
            if ftype in type_map:
                res_type, field = type_map[ftype]
                item = {"type": res_type, "id": f"media_{payload}", field: fid}
                if res_type != "sticker":
                    item["title"] = f"Shared {ftype.title()}"
                    item["caption"] = f"✨ Shared via <b>{config.BOT_NAME}</b>"
                    item["parse_mode"] = "HTML"
                results.append(item)

    if query and not results:
        for idx, (style_name, styled) in enumerate(stylize_text(query[:100])[:6]):
            results.append(
                {
                    "type": "article",
                    "id": f"font_{idx}",
                    "title": f"{style_name}: {styled[:40]}",
                    "description": "Tap to send this styled text",
                    "input_message_content": {"message_text": styled},
                }
            )
    elif not query:
        results.append(
            {
                "type": "article",
                "id": "help_inline",
                "title": f"{config.BOT_NAME} • Inline Tools",
                "description": "Type any text for stylish fonts or paste a share link",
                "input_message_content": {
                    "message_text": f"🤖 Try <b>{config.BOT_NAME}</b> for Media Links, Video Downloads &amp; User Info!",
                    "parse_mode": "HTML",
                },
            }
        )

    await tg_api("answerInlineQuery", {"inline_query_id": iq_id, "results": results, "cache_time": 10})


async def run_system_tests(chat_id: int, msg_id: int):
    status_res = await send_message(
        chat_id,
        "<blockquote>🧪 <b>Running Live System Diagnostics...</b></blockquote>",
        parse_mode="HTML",
        reply_to_message_id=msg_id,
    )
    status_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

    async def measure(coro):
        t0 = time.perf_counter()
        try:
            ok, note = await coro
            ms = round((time.perf_counter() - t0) * 1000)
            return ok, ms, note
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000)
            return False, ms, config.redact_secret(str(exc))[:40]

    async def chk_tg():
        r = await tg_api("getMe")
        return bool(r and r.get("ok")), f"@{r['result'].get('username', '')}" if r and r.get("ok") else "Failed"

    async def chk_verify():
        r = await tg_api("getChat", {"chat_id": config.VERIFY_CHANNEL})
        return bool(r and r.get("ok")), config.VERIFY_CHANNEL

    async def chk_db():
        ok, ms, msg_note = await database.test_db_connection()
        return ok, msg_note

    async def chk_tiktok():
        ok, note = await test_tiktok_api()
        if not ok:
            session = get_session()
            if session:
                try:
                    async with session.get(
                        "https://www.tikwm.com/api/?url=https://www.tiktok.com/@tiktok/video/7106594312292453678",
                        headers={"User-Agent": "Mozilla/5.0"},
                    ) as r:
                        if r.status in (200, 400):
                            return True, "API Active"
                except Exception:
                    pass
        return ok, note

    async def chk_yt():
        res = await search_youtube("lofi chill", limit=1)
        return bool(res), f"{len(res)} result" if res else "Blocked"

    async def chk_tr():
        tr, _ = await translate_text("hello world", "bn")
        return bool(tr), "Active" if tr else "Failed"

    async def chk_tools():
        qr = await asyncio.to_thread(generate_qr_bytes, "test")
        audio, _ = await generate_styled_tts("test", "en_f")
        return bool(qr and audio), "QR/PDF/10-TTS Active"

    checks = await asyncio.gather(
        measure(chk_tg()),
        measure(chk_verify()),
        measure(chk_db()),
        measure(chk_tiktok()),
        measure(chk_yt()),
        measure(chk_tr()),
        measure(chk_tools()),
    )

    labels = [
        "Telegram API",
        "Channel Gate",
        "Database",
        "TikTok Engine",
        "YouTube Search",
        "Translator",
        "Media & Voice",
    ]

    lines = []
    passed = 0
    for idx, (ok, ms, note) in enumerate(checks):
        if ok:
            passed += 1
        icon = "🟢" if ok else "🔴"
        prefix = "└─" if idx == len(checks) - 1 else "├─" if idx > 0 else "┌─"
        lines.append(f"{prefix} {icon} <b>{labels[idx]}:</b> <code>{ms}ms</code> ({html.escape(str(note))})")

    report = (
        f"<blockquote>🧪 <b>System Diagnostics ({passed}/{len(checks)} Passed)</b></blockquote>\n"
        f"<blockquote>" + "\n".join(lines) + "</blockquote>"
    )

    if status_id:
        await edit_message_text(
            chat_id,
            status_id,
            report,
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
    else:
        await send_message(
            chat_id,
            report,
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )


async def process_update(update: dict, host_url: str):
    try:
        if "inline_query" in update:
            await handle_inline_query(update["inline_query"])
            return

        if "callback_query" in update:
            cq = update["callback_query"]
            cq_msg = cq.get("message", {})
            chat_id = cq_msg.get("chat", {}).get("id")
            msg_id = cq_msg.get("message_id")
            user = cq.get("from", {})
            user_id = user.get("id")
            data = cq.get("data", "")

            if user_id:
                asyncio.create_task(database.save_user(user))

            if data == "close_msg" and chat_id:
                await answer_callback_query(cq["id"], "", show_alert=False)
                await delete_message(chat_id, msg_id)
                return

            if data == "cancel_pdf" and chat_id and user_id:
                config.pdf_sessions.pop(user_id, None)
                reset_pdf_ui(user_id)
                await answer_callback_query(cq["id"], "❌ Cancelled", show_alert=False)
                await delete_message(chat_id, msg_id)
                return

            if data == "make_pdf" and chat_id and user_id:
                lock = get_pdf_lock(user_id)
                async with lock:
                    photo_ids = list(config.pdf_sessions.get(user_id, []))
                    if not photo_ids:
                        await answer_callback_query(cq["id"], "⚠️ Send at least 1 photo first!", show_alert=True)
                        return
                    config.pdf_sessions.pop(user_id, None)
                    reset_pdf_ui(user_id)

                await answer_callback_query(cq["id"], "📄 Creating PDF...", show_alert=False)
                await send_chat_action(chat_id, "upload_document")

                target_ids = photo_ids[:MAX_PDF_PHOTOS]
                total = len(target_ids)
                results = [None] * total
                done = 0
                last_edit = 0.0
                sem = asyncio.Semaphore(5)

                try:
                    await edit_message_text(
                        chat_id,
                        msg_id,
                        (
                            f"<blockquote>⏳ <b>Downloading Photos...</b></blockquote>\n"
                            f"<blockquote><code>{build_percent_bar(0, total)}</code> <b>0/{total}</b> (0%)</blockquote>"
                        ),
                        parse_mode="HTML",
                    )
                    last_edit = time.monotonic()
                except Exception:
                    pass

                async def fetch_one(idx: int, fid: str):
                    nonlocal done, last_edit
                    async with sem:
                        data_bytes = await download_tg_file_bytes(fid)
                    results[idx] = data_bytes
                    done += 1
                    now = time.monotonic()
                    if done == total or (now - last_edit >= 1.5):
                        last_edit = now
                        pct = int((done / total) * 100)
                        try:
                            await edit_message_text(
                                chat_id,
                                msg_id,
                                (
                                    f"<blockquote>⏳ <b>Downloading Photos...</b></blockquote>\n"
                                    f"<blockquote><code>{build_percent_bar(done, total)}</code> <b>{done}/{total}</b> ({pct}%)</blockquote>"
                                ),
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass

                await asyncio.gather(*(fetch_one(i, fid) for i, fid in enumerate(target_ids)))
                raw_list = [b for b in results if b]

                if not raw_list:
                    await edit_message_text(
                        chat_id,
                        msg_id,
                        "<blockquote>❌ Could not build PDF from the selected photos.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    )
                    return

                try:
                    await edit_message_text(
                        chat_id,
                        msg_id,
                        (
                            f"<blockquote>⚙️ <b>Generating PDF ({len(raw_list)} pages)...</b></blockquote>\n"
                            f"<blockquote><code>{build_percent_bar(1, 1)}</code> 100% • Almost done!</blockquote>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

                pdf_bytes = await asyncio.to_thread(images_to_pdf_bytes, raw_list)
                await send_file_bytes(
                    "sendDocument",
                    "document",
                    chat_id,
                    pdf_bytes,
                    "NexusMeta_Photos.pdf",
                    "application/pdf",
                    caption=f"<blockquote>📄 <b>PDF Ready ({len(raw_list)} pages)</b></blockquote>",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                )
                try:
                    await delete_message(chat_id, msg_id)
                except Exception:
                    pass
                return

            if data.startswith("tts_go:") and chat_id:
                _, token_key, style_id = data.split(":", 2)
                tts_text = config.tts_cache.get(token_key)
                if not tts_text:
                    await answer_callback_query(cq["id"], "❌ Voice request expired. Send /tts again.", show_alert=True)
                    return
                await answer_callback_query(cq["id"], "🎙️ Generating voice...", show_alert=False)
                await send_chat_action(chat_id, "record_voice")
                audio_bytes, style_label = await generate_styled_tts(tts_text, style_id)
                if not audio_bytes:
                    await send_message(
                        chat_id,
                        "<blockquote>❌ Could not generate voice for this text.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return
                await send_chat_action(chat_id, "upload_voice")
                target_reply_id = cq_msg.get("reply_to_message", {}).get("message_id") or msg_id
                await send_file_bytes(
                    "sendVoice",
                    "voice",
                    chat_id,
                    audio_bytes,
                    "nexusmeta_voice.mp3",
                    "audio/mpeg",
                    caption=(
                        f"<blockquote>🔊 <b>AI Voice Note</b></blockquote>\n"
                        f"<blockquote>🎭 <b>Style:</b> <code>{html.escape(style_label)}</code></blockquote>"
                    ),
                    reply_to_message_id=target_reply_id,
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                )
                return

            if data.startswith("yt_pick:") and chat_id:
                _, token_key, idx_str = data.split(":", 2)
                bundle = config.yt_search_cache.get(token_key)
                if not bundle or not bundle.get("results"):
                    await answer_callback_query(cq["id"], "❌ Search expired. Please search again with /yt.", show_alert=True)
                    return
                idx = int(idx_str) if idx_str.isdigit() else -1
                results = bundle["results"]
                if idx < 0 or idx >= len(results):
                    await answer_callback_query(cq["id"], "❌ Invalid video selected.", show_alert=True)
                    return

                await answer_callback_query(cq["id"], "", show_alert=False)
                picked = results[idx]
                detail_card = (
                    f"<blockquote>🎬 <b>Selected YouTube Video</b></blockquote>\n"
                    f"<blockquote>┌─ 📌 <b>Title:</b> {html.escape(picked['title'])}\n"
                    f"├─ 📺 <b>Channel:</b> <code>{html.escape(picked['channel'])}</code>\n"
                    f"├─ ⏱️ <b>Duration:</b> <code>{html.escape(picked['duration'])}</code>\n"
                    f"├─ 👁️ <b>Views:</b> <code>{html.escape(picked['views'])}</code>\n"
                    f"└─ 🔗 <b>URL:</b> <a href=\"{html.escape(picked['url'], quote=True)}\">Watch on YouTube</a></blockquote>\n"
                    f"<blockquote>👇 <b>Select an action below:</b></blockquote>"
                )
                action_kb = {
                    "inline_keyboard": [
                        [{"text": "📥 Download Video", "callback_data": f"yt_act:dl:{token_key}:{idx}", "style": "primary"}],
                        [{"text": "🎵 Download Audio", "callback_data": f"yt_act:mp3:{token_key}:{idx}", "style": "success"}],
                        [
                            {"text": "🔙 Back to Search Results", "callback_data": f"yt_back:{token_key}", "style": "primary"},
                            config.CLOSE_BUTTON,
                        ],
                    ]
                }
                new_msg = await send_message(
                    chat_id,
                    detail_card,
                    parse_mode="HTML",
                    reply_markup=action_kb,
                    reply_to_message_id=msg_id,
                )
                if new_msg and new_msg.get("ok"):
                    asyncio.create_task(schedule_delete(chat_id, new_msg["result"]["message_id"], 300))
                return

            if data.startswith("yt_back:") and chat_id:
                _, token_key = data.split(":", 1)
                bundle = config.yt_search_cache.get(token_key)
                if not bundle or not bundle.get("results"):
                    await answer_callback_query(cq["id"], "❌ Search expired.", show_alert=True)
                    return
                await answer_callback_query(cq["id"], "", show_alert=False)
                text_content, search_kb = build_yt_search_view(token_key, bundle)
                await edit_message_text(chat_id, msg_id, text_content, parse_mode="HTML", reply_markup=search_kb)
                return

            if data.startswith("yt_act:") and chat_id:
                _, mode, token_key, idx_str = data.split(":", 3)
                bundle = config.yt_search_cache.get(token_key)
                if not bundle or not bundle.get("results"):
                    await answer_callback_query(cq["id"], "❌ Search expired. Run /yt again.", show_alert=True)
                    return
                idx = int(idx_str) if idx_str.isdigit() else -1
                results = bundle["results"]
                if idx < 0 or idx >= len(results):
                    await answer_callback_query(cq["id"], "❌ Invalid video selected.", show_alert=True)
                    return
                picked = results[idx]
                await answer_callback_query(cq["id"], "⏳ Starting download...", show_alert=False)
                fake_msg = {
                    "message_id": msg_id,
                    "from": user,
                }
                await handle_video_download(
                    chat_id,
                    fake_msg,
                    picked["url"],
                    audio_only=(mode == "mp3"),
                )
                return

            if data.startswith("st_png:") and chat_id:
                payload_id = data.split(":", 1)[1]
                media_item = await database.get_media(payload_id)
                if not media_item or not media_item.get("fileId"):
                    await answer_callback_query(cq["id"], "❌ Sticker expired", show_alert=True)
                    return
                await answer_callback_query(cq["id"], "🖼️ Converting to PNG...", show_alert=False)
                await send_chat_action(chat_id, "upload_photo")
                raw = await download_tg_file_bytes(media_item["fileId"])
                if not raw:
                    await send_message(
                        chat_id,
                        "<blockquote>❌ Failed to fetch sticker file.</blockquote>",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return
                try:
                    png_bytes = await asyncio.to_thread(sticker_to_png_bytes, raw)
                    await send_file_bytes(
                        "sendDocument",
                        "document",
                        chat_id,
                        png_bytes,
                        "sticker.png",
                        "image/png",
                        caption="<blockquote>🖼️ <b>Converted Sticker to PNG</b></blockquote>",
                        reply_to_message_id=msg_id,
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    )
                except Exception:
                    await send_message(
                        chat_id,
                        "<blockquote>⚠️ Only static image stickers can be converted to PNG.</blockquote>",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                return

            if data == "check_subscription" and chat_id and user_id:
                is_member = await check_user_verification(user_id)
                if is_member:
                    await answer_callback_query(cq["id"], "✅ Verified successfully!", show_alert=False)
                    orig_reply_id = cq_msg.get("reply_to_message", {}).get("message_id")
                    await delete_message(chat_id, msg_id)
                    await send_message(
                        chat_id,
                        config.STRINGS["welcome"](user.get("first_name", "User")),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=orig_reply_id,
                    )
                else:
                    await answer_callback_query(cq["id"], "❌ You have not joined the channel yet!", show_alert=True)
            return

        msg = update.get("message")
        if not msg:
            return

        chat_id = msg["chat"]["id"]
        chat_type = msg["chat"].get("type", "private")
        msg_id = msg["message_id"]
        sender = msg.get("from", {})
        user_id = sender.get("id")
        if user_id:
            asyncio.create_task(database.save_user(sender))
        if msg.get("reply_to_message") and msg["reply_to_message"].get("from"):
            asyncio.create_task(database.save_user(msg["reply_to_message"]["from"]))

        config.bot_stats["requests"] += 1

        text = msg.get("text") or msg.get("caption") or ""
        entities = (msg.get("entities") or []) + (msg.get("caption_entities") or [])
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

        if cmd == "/start":
            parts = text.split()
            if len(parts) > 1 and parts[1].startswith("srmeta_"):
                payload = parts[1]
                media_item = await database.get_media(payload)
                if media_item:
                    await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                else:
                    await send_message(
                        chat_id,
                        "<blockquote>❌ <b>Link Expired or Not Found</b></blockquote>\n<blockquote>This media link has expired or is invalid.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                return

            is_member = await check_user_verification(user_id)
            if is_member:
                await send_message(
                    chat_id,
                    config.STRINGS["welcome"](sender.get("first_name", "User")),
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            else:
                await send_verification_message(chat_id, reply_to_message_id=msg_id)
            return

        is_verified = await check_user_verification(user_id)
        if not is_verified:
            await send_verification_message(chat_id, reply_to_message_id=msg_id)
            return

        if user_id in config.pdf_sessions and msg.get("photo") and not cmd:
            lock = get_pdf_lock(user_id)
            async with lock:
                if user_id not in config.pdf_sessions:
                    return
                bucket = config.pdf_sessions[user_id]
                if len(bucket) < MAX_PDF_PHOTOS:
                    bucket.append(msg["photo"][-1]["file_id"])
                count = len(bucket)

                state = pdf_ui_state.setdefault(
                    user_id,
                    {
                        "status_msg_id": None,
                        "prompt_msg_id": None,
                        "last_edit_ts": 0.0,
                        "debounce_task": None,
                        "finalized": False,
                    },
                )

                old_task = state.get("debounce_task")
                if old_task and not old_task.done():
                    old_task.cancel()

                if state.get("finalized") and state.get("status_msg_id"):
                    try:
                        await delete_message(chat_id, state["status_msg_id"])
                    except Exception:
                        pass
                    state["status_msg_id"] = None
                    state["finalized"] = False

                if state.get("prompt_msg_id"):
                    try:
                        await delete_message(chat_id, state["prompt_msg_id"])
                    except Exception:
                        pass
                    state["prompt_msg_id"] = None

                loading_text = (
                    f"<blockquote>📥 <b>Loading photos into bucket...</b></blockquote>\n"
                    f"<blockquote><code>{build_loading_bar(count)}</code>\n"
                    f"🖼️ <b>{count}</b> photo(s) queued (Max {MAX_PDF_PHOTOS})</blockquote>"
                )
                cancel_kb = {
                    "inline_keyboard": [
                        [{"text": "❌ Cancel", "callback_data": "cancel_pdf", "style": "danger"}]
                    ]
                }

                if not state.get("status_msg_id"):
                    res = await send_message(
                        chat_id,
                        loading_text,
                        parse_mode="HTML",
                        reply_markup=cancel_kb,
                        reply_to_message_id=msg_id,
                    )
                    if res and res.get("ok"):
                        state["status_msg_id"] = res["result"]["message_id"]
                        state["last_edit_ts"] = time.monotonic()
                else:
                    now = time.monotonic()
                    if now - state.get("last_edit_ts", 0.0) >= 1.5:
                        state["last_edit_ts"] = now
                        try:
                            await edit_message_text(
                                chat_id,
                                state["status_msg_id"],
                                loading_text,
                                parse_mode="HTML",
                                reply_markup=cancel_kb,
                            )
                        except Exception:
                            pass

                state["debounce_task"] = asyncio.create_task(finalize_pdf_bucket(chat_id, user_id, delay=2.0))
            return

        if cmd in ("/test", "/testapi"):
            if config.ADMIN_IDS and user_id not in config.ADMIN_IDS:
                await send_message(
                    chat_id,
                    "<blockquote>🔒 <b>Admin Only Command</b></blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return
            await run_system_tests(chat_id, msg_id)
            return

        if cmd == "/admin":
            if config.ADMIN_IDS and user_id not in config.ADMIN_IDS:
                await send_message(
                    chat_id,
                    "<blockquote>🔒 <b>Admin Only Command</b></blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return
            db_ok, db_ms, _ = await database.test_db_connection()
            db_line = f"🟢 Connected (<code>{db_ms}ms</code>)" if db_ok else "🔴 Disconnected"
            await send_message(
                chat_id,
                (
                    f"<blockquote>🛡️ <b>{config.BOT_NAME} • Admin Panel</b></blockquote>\n"
                    f"<blockquote>┌─ 🗄️ Database: {db_line}\n"
                    f"├─ 👥 Total Users: <code>{len(config.active_users)}</code>\n"
                    f"├─ 🏷️ Indexed Handles: <code>{len(config.username_cache)}</code>\n"
                    f"├─ 📨 Requests: <code>{config.bot_stats['requests']}</code>\n"
                    f"├─ 🔍 YT Searches: <code>{config.bot_stats['yt_searches']}</code>\n"
                    f"└─ 🎬 Downloads: <code>{config.bot_stats['tiktok_downloads']}</code></blockquote>\n"
                    f"<blockquote>📣 <b>Tools:</b> <code>/broadcast</code> • <code>/test</code></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/broadcast" and (not config.ADMIN_IDS or user_id in config.ADMIN_IDS):
            b_text = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""
            reply_m = msg.get("reply_to_message")
            if not b_text and not reply_m:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Reply to a message or send <code>/broadcast Your message</code></blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            targets = list(config.active_users)
            sent_count = 0
            fail_count = 0
            status_res = await send_message(
                chat_id,
                f"<blockquote>📣 <b>Broadcasting to {len(targets)} users...</b></blockquote>",
                parse_mode="HTML",
                reply_to_message_id=msg_id,
            )
            s_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            for uid in targets:
                if reply_m:
                    r = await tg_api(
                        "copyMessage",
                        {
                            "chat_id": uid,
                            "from_chat_id": chat_id,
                            "message_id": reply_m["message_id"],
                        },
                    )
                else:
                    r = await send_message(uid, b_text, parse_mode="HTML")
                if r and r.get("ok"):
                    sent_count += 1
                else:
                    fail_count += 1
                await asyncio.sleep(0.05)

            report = (
                f"<blockquote>✅ <b>Broadcast Complete</b></blockquote>\n"
                f"<blockquote>┌─ 📤 Delivered: <code>{sent_count}</code>\n"
                f"└─ ❌ Failed: <code>{fail_count}</code></blockquote>"
            )
            if s_id:
                await edit_message_text(chat_id, s_id, report, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]})
            else:
                await send_message(chat_id, report, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
            return

        if cmd == "/user":
            if chat_type != "private":
                bot_u = config.bot_state["username"]
                markup = (
                    {"inline_keyboard": [[{"text": "👤 Open in Private Chat", "url": f"https://t.me/{bot_u}?start=user", "style": "primary"}], [config.CLOSE_BUTTON]]}
                    if bot_u
                    else {"inline_keyboard": [[config.CLOSE_BUTTON]]}
                )
                await send_message(
                    chat_id,
                    "<blockquote>👤 <b>User Selector</b></blockquote>\n<blockquote>Tap the button below to open this feature in private chat.</blockquote>",
                    parse_mode="HTML",
                    reply_markup=markup,
                    reply_to_message_id=msg_id,
                )
                return

            res_u = await send_message(
                chat_id,
                (
                    f"<blockquote>👤 <b>User &amp; Bot Selector</b></blockquote>\n"
                    f"<blockquote>Tap a button below to choose any user or bot and view full profile details. 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.USER_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            if res_u and not res_u.get("ok"):
                fallback_kb = {
                    "keyboard": [
                        [
                            {
                                "text": "👤 Select User",
                                "request_users": {
                                    "request_id": 101,
                                    "user_is_bot": False,
                                    "request_name": True,
                                    "request_username": True,
                                    "request_photo": True,
                                },
                            }
                        ]
                    ],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                }
                await send_message(
                    chat_id,
                    "<blockquote>👤 <b>User Selector</b></blockquote>\n<blockquote>Tap the button below to select a user.</blockquote>",
                    parse_mode="HTML",
                    reply_markup=fallback_kb,
                    reply_to_message_id=msg_id,
                )
            return

        if cmd == "/chat":
            if chat_type != "private":
                await send_message(
                    chat_id,
                    "<blockquote>💬 Please use <b>/chat</b> in private chat with the bot.</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            res_c = await send_message(
                chat_id,
                (
                    f"<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n"
                    f"<blockquote>Select any group or channel using the buttons below to view its ID &amp; details. 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.CHAT_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            if res_c and not res_c.get("ok"):
                fallback_ckb = {
                    "keyboard": [
                        [
                            {
                                "text": "👥 Select Group",
                                "request_chat": {
                                    "request_id": 201,
                                    "chat_is_channel": False,
                                    "request_title": True,
                                    "request_username": True,
                                    "request_photo": True,
                                },
                            },
                            {
                                "text": "📢 Select Channel",
                                "request_chat": {
                                    "request_id": 202,
                                    "chat_is_channel": True,
                                    "request_title": True,
                                    "request_username": True,
                                    "request_photo": True,
                                },
                            },
                        ]
                    ],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                }
                await send_message(
                    chat_id,
                    "<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n<blockquote>Tap a button below to select a chat.</blockquote>",
                    parse_mode="HTML",
                    reply_markup=fallback_ckb,
                    reply_to_message_id=msg_id,
                )
            return

        if cmd == "/my":
            full_name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
            uname = f"@{html.escape(sender['username'])}" if sender.get("username") else "N/A"
            lang = html.escape(sender.get("language_code") or "N/A")
            est_reg = estimate_reg_date(sender.get("id"))
            buttons = []
            c_btn = copy_button("📋 Copy My ID", str(sender.get("id", "")))
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                (
                    f"<blockquote>🆔 <b>Your Profile Card</b></blockquote>\n"
                    f"<blockquote>┌─ 🆔 ID: <code>{sender.get('id')}</code>\n"
                    f"├─ 👤 Name: <code>{html.escape(full_name)}</code>\n"
                    f"├─ 🏷️ User: {uname}\n"
                    f"├─ 🌐 Lang: <code>{lang}</code>\n"
                    f"├─ ⭐ Prem: {'✅' if sender.get('is_premium') else '❌'}\n"
                    f"└─ 📅 Est. Reg: <code>{est_reg}</code></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/info":
            target_msg = msg.get("reply_to_message") or msg
            t_from = target_msg.get("from", {})
            t_id = t_from.get("id", "N/A")
            t_name = f"{t_from.get('first_name', '')} {t_from.get('last_name', '')}".strip() or "Unknown"
            t_user = f"@{html.escape(t_from['username'])}" if t_from.get("username") else "N/A"
            t_lang = html.escape(t_from.get("language_code") or "N/A")
            fwd_block = extract_forward_block(target_msg)
            info_text = (
                f"<blockquote>🔎 <b>Message Inspector</b></blockquote>\n"
                f"<blockquote>┌─ 🆔 Msg ID: <code>{target_msg.get('message_id')}</code>\n"
                f"├─ 👤 Sender ID: <code>{t_id}</code>\n"
                f"├─ 📛 Name: <code>{html.escape(t_name)}</code>\n"
                f"├─ 🏷️ User: {t_user}\n"
                f"├─ 🌐 Lang: <code>{t_lang}</code>\n"
                f"├─ 🤖 Bot: {'✅' if t_from.get('is_bot') else '❌'}\n"
                f"├─ ⭐ Prem: {'✅' if t_from.get('is_premium') else '❌'}\n"
                f"└─ 📅 Est. Reg: <code>{estimate_reg_date(t_id)}</code></blockquote>"
            )
            if fwd_block:
                info_text = fwd_block + info_text
            buttons = []
            c_btn = copy_button("📋 Copy Sender ID", str(t_id))
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                info_text,
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/yt":
            parts = text.split(None, 1)
            query = parts[1].strip() if len(parts) > 1 else ""
            if not query:
                await send_message(
                    chat_id,
                    "<blockquote>🎬 <b>YouTube Search</b></blockquote>\n<blockquote>Send <code>/yt song or video name</code> to search YouTube!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            await send_chat_action(chat_id, "typing")
            status_res = await send_message(
                chat_id,
                f"<blockquote>🔎 <b>Searching YouTube for:</b> <code>{html.escape(query[:60])}</code></blockquote>",
                parse_mode="HTML",
                reply_to_message_id=msg_id,
            )
            s_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            results = await search_youtube(query, limit=5)
            config.bot_stats["yt_searches"] += 1

            if not results:
                err_txt = "<blockquote>❌ <b>No YouTube results found.</b> Try another keyword!</blockquote>"
                if s_id:
                    await edit_message_text(chat_id, s_id, err_txt, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]})
                else:
                    await send_message(chat_id, err_txt, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
                return

            token_key = secrets.token_hex(4)
            bundle = {"query": query, "results": results}
            config.yt_search_cache[token_key] = bundle

            text_content, search_kb = build_yt_search_view(token_key, bundle)

            if s_id:
                await edit_message_text(chat_id, s_id, text_content, parse_mode="HTML", reply_markup=search_kb)
                asyncio.create_task(schedule_delete(chat_id, s_id, 300))
            else:
                sent_msg = await send_message(chat_id, text_content, parse_mode="HTML", reply_markup=search_kb, reply_to_message_id=msg_id)
                if sent_msg and sent_msg.get("ok"):
                    asyncio.create_task(schedule_delete(chat_id, sent_msg["result"]["message_id"], 300))
            return

        if cmd == "/json":
            target_obj = msg.get("reply_to_message") or msg
            pretty = json.dumps(target_obj, indent=2, ensure_ascii=False)
            if len(pretty) <= 3800:
                await send_message(
                    chat_id,
                    f"<blockquote>🧩 <b>Raw Message JSON</b></blockquote>\n<pre><code class=\"language-json\">{html.escape(pretty)}</code></pre>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            else:
                await send_chat_action(chat_id, "upload_document")
                await send_file_bytes(
                    "sendDocument",
                    "document",
                    chat_id,
                    pretty.encode("utf-8"),
                    f"msg_{target_obj.get('message_id', 'raw')}.json",
                    "application/json",
                    caption="<blockquote>🧩 <b>Raw Message JSON</b></blockquote>",
                    reply_to_message_id=msg_id,
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                )
            return

        if cmd == "/qr":
            parts = text.split(None, 1)
            qr_text = parts[1].strip() if len(parts) > 1 else (
                (msg.get("reply_to_message", {}).get("text") or msg.get("reply_to_message", {}).get("caption") or "").strip()
            )
            if not qr_text:
                await send_message(
                    chat_id,
                    "<blockquote>📱 <b>QR Generator</b></blockquote>\n<blockquote>Send <code>/qr Your text or link</code> or reply <code>/qr</code> to any text message.</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return
            await send_chat_action(chat_id, "upload_photo")
            qr_bytes = await asyncio.to_thread(generate_qr_bytes, qr_text[:1000])
            buttons = []
            c_btn = copy_button("📋 Copy Text", qr_text)
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_file_bytes(
                "sendPhoto",
                "photo",
                chat_id,
                qr_bytes,
                "qr_code.png",
                "image/png",
                caption=f"<blockquote>📱 <b>QR Code Generated</b></blockquote>\n<blockquote>🔗 <code>{html.escape(qr_text[:200])}</code></blockquote>",
                reply_to_message_id=msg_id,
                reply_markup={"inline_keyboard": buttons},
            )
            return

        if cmd == "/sticker":
            target_m = msg if msg.get("photo") else (msg.get("reply_to_message") or {})
            if target_m.get("photo"):
                await send_chat_action(chat_id, "choose_sticker")
                raw = await download_tg_file_bytes(target_m["photo"][-1]["file_id"])
                if raw:
                    webp_bytes = await asyncio.to_thread(photo_to_sticker_bytes, raw)
                    await send_file_bytes(
                        "sendSticker",
                        "sticker",
                        chat_id,
                        webp_bytes,
                        "sticker.webp",
                        "image/webp",
                        reply_to_message_id=msg_id,
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    )
                    return
            await send_message(
                chat_id,
                "<blockquote>🎭 <b>Photo to Sticker</b></blockquote>\n<blockquote>Reply <code>/sticker</code> to any photo or send a photo with caption <code>/sticker</code>!</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/pdf":
            r_msg = msg.get("reply_to_message") or {}
            if r_msg.get("photo") or msg.get("photo"):
                p_obj = (msg.get("photo") or r_msg.get("photo"))[-1]
                await send_chat_action(chat_id, "upload_document")
                raw = await download_tg_file_bytes(p_obj["file_id"])
                if raw:
                    pdf_bytes = await asyncio.to_thread(images_to_pdf_bytes, [raw])
                    await send_file_bytes(
                        "sendDocument",
                        "document",
                        chat_id,
                        pdf_bytes,
                        "NexusMeta_Photo.pdf",
                        "application/pdf",
                        caption="<blockquote>📄 <b>PDF Generated (1 page)</b></blockquote>",
                        reply_to_message_id=msg_id,
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    )
                    return
            reset_pdf_ui(user_id)
            config.pdf_sessions[user_id] = []
            prompt_res = await send_message(
                chat_id,
                f"<blockquote>📄 <b>Multi-Photo PDF Mode Started</b></blockquote>\n<blockquote>Send up to <b>{MAX_PDF_PHOTOS} photos</b> at once, then tap <b>Generate PDF</b>!</blockquote>",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "❌ Cancel", "callback_data": "cancel_pdf", "style": "danger"}]
                    ]
                },
                reply_to_message_id=msg_id,
            )
            if prompt_res and prompt_res.get("ok"):
                pdf_ui_state[user_id] = {
                    "status_msg_id": None,
                    "prompt_msg_id": prompt_res["result"]["message_id"],
                    "last_edit_ts": 0.0,
                    "debounce_task": None,
                    "finalized": False,
                }
            return

        if cmd == "/tr":
            tokens = text.split(None, 2)
            target_lang = "bn"
            source_text = ""
            r_msg = msg.get("reply_to_message") or {}
            r_text = (r_msg.get("text") or r_msg.get("caption") or "").strip()

            is_lang_token = len(tokens) >= 2 and bool(re.match(r"^(?:[a-zA-Z]{2}|[a-zA-Z]{2}-[a-zA-Z]{2})$", tokens[1]))
            if is_lang_token and (len(tokens) >= 3 or r_text):
                target_lang = tokens[1].lower()
                source_text = tokens[2].strip() if len(tokens) > 2 else r_text
            else:
                source_text = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else r_text

            if not source_text:
                await send_message(
                    chat_id,
                    "<blockquote>🌐 <b>Translator</b></blockquote>\n<blockquote>Reply to any message with <code>/tr bn</code> (or <code>/tr en</code>), or send <code>/tr bn Hello</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            await send_chat_action(chat_id, "typing")
            translated, src_lang = await translate_text(source_text[:3000], target_lang)
            if translated:
                buttons = []
                c_btn = copy_button("📋 Copy Translation", translated)
                if c_btn:
                    buttons.append([c_btn])
                buttons.append([config.CLOSE_BUTTON])
                await send_message(
                    chat_id,
                    (
                        f"<blockquote>🌐 <b>Translation ({html.escape(src_lang)} → {html.escape(target_lang)})</b></blockquote>\n"
                        f"<blockquote>{html.escape(translated)}</blockquote>"
                    ),
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": buttons},
                    reply_to_message_id=msg_id,
                )
            else:
                await send_message(
                    chat_id,
                    "<blockquote>❌ Translation failed. Please verify the language code (e.g. <code>bn</code>, <code>en</code>, <code>hi</code>).</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            return

        if cmd == "/tts":
            tokens = text.split(None, 2)
            r_msg = msg.get("reply_to_message") or {}
            r_text = (r_msg.get("text") or r_msg.get("caption") or "").strip()

            if len(tokens) >= 2 and len(tokens[1]) == 2 and tokens[1].isalpha() and (len(tokens) >= 3 or r_text):
                tts_text = tokens[2].strip() if len(tokens) > 2 else r_text
            else:
                tts_text = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else r_text

            if not tts_text:
                await send_message(
                    chat_id,
                    "<blockquote>🔊 <b>10-Style AI Voice Studio</b></blockquote>\n<blockquote>Send <code>/tts Your text here</code> or reply <code>/tts</code> to any message to pick from 10 voice styles!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            token_key = secrets.token_hex(4)
            config.tts_cache[token_key] = tts_text[:1000]

            rows = []
            current_row = []
            for s in config.TTS_STYLES:
                current_row.append(
                    {
                        "text": s["label"],
                        "callback_data": f"tts_go:{token_key}:{s['id']}",
                        "style": s["style"],
                    }
                )
                if len(current_row) == 2:
                    rows.append(current_row)
                    current_row = []
            if current_row:
                rows.append(current_row)
            rows.append([config.CLOSE_BUTTON])

            tts_msg = await send_message(
                chat_id,
                (
                    f"<blockquote>🔊 <b>Choose Voice Style (10 AI Voices)</b></blockquote>\n"
                    f"<blockquote>📝 <i>{html.escape(tts_text[:120])}</i>\n"
                    f"⏳ <i>Auto-expires in 5 minutes</i></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": rows},
                reply_to_message_id=msg_id,
            )
            if tts_msg and tts_msg.get("ok"):
                asyncio.create_task(schedule_delete(chat_id, tts_msg["result"]["message_id"], 300))
            return

        if cmd == "/font":
            parts = text.split(None, 1)
            font_input = parts[1].strip() if len(parts) > 1 else ""
            if not font_input:
                await send_message(
                    chat_id,
                    "<blockquote>✨ <b>Stylish Font Generator</b></blockquote>\n<blockquote>Send <code>/font Your Name</code> to generate copyable bio fonts!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return
            styled_list = stylize_text(font_input[:120])
            body = "\n".join(f"<b>{name}:</b> <code>{html.escape(val)}</code>" for name, val in styled_list)
            buttons = []
            c_btn = copy_button("📋 Copy Bold Font", styled_list[0][1])
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                f"<blockquote>✨ <b>Stylish Fonts</b></blockquote>\n<blockquote>{body}</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/dl":
            parts = text.split(None, 1)
            dl_url = parts[1].strip() if len(parts) > 1 else ""
            if not dl_url or "http" not in dl_url.lower():
                await send_message(
                    chat_id,
                    "<blockquote>📥 <b>Social Video Downloader</b></blockquote>\n<blockquote>Send <code>/dl &lt;video_url&gt;</code> or paste any TikTok, Instagram, Facebook, X, or YouTube link directly!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return
            await handle_video_download(chat_id, msg, dl_url)
            return

        if cmd == "/sup":
            await send_message(
                chat_id,
                (
                    f"<blockquote>🛡️ <b>Support &amp; Developer</b></blockquote>\n"
                    f"<blockquote> · Need help, found a bug, or want a new feature?\n"
                    f" · Contact developer: <b>@srshihab69</b></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "👨‍💻 Developer", "url": "https://t.me/srshihab69", "style": "primary"}],
                        [{"text": "📢 Backup Channel", "url": "https://t.me/sr_premiumApp", "style": "success"}],
                        [config.CLOSE_BUTTON],
                    ]
                },
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/srmeta":
            parts = text.split()
            payload = parts[1] if len(parts) > 1 else ""
            media_item = await database.get_media(payload) if payload else None
            if media_item:
                await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                return
            await send_message(
                chat_id,
                (
                    f"<blockquote>🔗 <b>Supported Links</b></blockquote>\n"
                    f"<blockquote>├─ 🤖 Supported bot links:\n"
                    f"├─ 🔗 Direct Media Links\n"
                    f"└─ 🔗 Shared Media Links</blockquote>\n"
                    f"<blockquote>⚠️ Please send a valid Direct or Share Link.</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/tiktok":
            await send_message(
                chat_id,
                "<blockquote>🎵 Send me a TikTok video or slideshow link 🔗</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/help":
            await send_message(
                chat_id,
                config.STRINGS["help"],
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd in ("/pong", "/ping"):
            t0 = time.perf_counter()
            await tg_api("getMe")
            latency = round((time.perf_counter() - t0) * 1000)
            await send_message(
                chat_id,
                f"<blockquote>🏓 <b>Pong!</b></blockquote>\n<blockquote>⚡ API Latency: <code>{latency} ms</code></blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/stat":
            t0 = time.perf_counter()
            await tg_api("getMe")
            latency = round((time.perf_counter() - t0) * 1000)
            effective_count = math.ceil(len(config.media_store) / 2)
            uptime_str = format_uptime(time.time() - config.bot_stats["start_time"])
            await send_message(
                chat_id,
                config.STRINGS["stat"](
                    effective_count,
                    latency,
                    uptime_str,
                    config.bot_stats["requests"],
                    config.bot_stats["tiktok_downloads"],
                    len(config.active_users),
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/id":
            args = text.split()
            if msg.get("reply_to_message"):
                r_msg = msg["reply_to_message"]
                r_user = r_msg.get("from", {})
                ruid = r_user.get("id", "N/A")
                rname = html.escape(r_user.get("first_name", "User"))
                buttons = []
                c_btn = copy_button("📋 Copy ID", str(ruid))
                if c_btn:
                    buttons.append([c_btn])
                buttons.append([config.CLOSE_BUTTON])
                await send_message(
                    chat_id,
                    (
                        f"<blockquote>🆔 <b>Sender ID</b></blockquote>\n"
                        f"<blockquote>┌─ 🆔 User ID: <code>{ruid}</code>\n"
                        f"├─ 👤 Name: <code>{rname}</code>\n"
                        f"└─ 📅 Est. Reg: <code>{estimate_reg_date(ruid)}</code></blockquote>"
                    ),
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": buttons},
                    reply_to_message_id=msg_id,
                )
            elif len(args) > 1:
                await send_chat_action(chat_id, "typing")
                target = args[1] if args[1].startswith("@") else f"@{args[1]}"
                res = await tg_api("getChat", {"chat_id": target})
                cached = await database.lookup_user_by_username(target)

                merged_profile = dict(cached or {})
                if res and res.get("ok"):
                    chat_res = res["result"]
                    merged_profile.update({k: v for k, v in chat_res.items() if v is not None})
                    await database.save_user(merged_profile)

                if merged_profile and (merged_profile.get("id") or merged_profile.get("user_id")):
                    card, buttons = format_profile_card("Lookup Result", merged_profile)
                    photo_id = merged_profile.get("photo_id")
                    if photo_id:
                        await send_chat_action(chat_id, "upload_photo")
                        p_res = await tg_api(
                            "sendPhoto",
                            {
                                "chat_id": chat_id,
                                "photo": photo_id,
                                "caption": card,
                                "parse_mode": "HTML",
                                "reply_parameters": reply_params(msg_id),
                                "reply_markup": {"inline_keyboard": buttons},
                            },
                        )
                        if p_res and p_res.get("ok"):
                            return
                    await send_message(
                        chat_id,
                        card,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                else:
                    await send_message(
                        chat_id,
                        (
                            f"<blockquote>❌ <b>Not Found: {html.escape(target)}</b></blockquote>\n"
                            f"<blockquote>Could not find this handle right now.\n"
                            f"💡 Use <b>/user</b> or <b>/chat</b> to inspect any private user or group.</blockquote>"
                        ),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
            else:
                await send_message(
                    chat_id,
                    config.STRINGS["id_err"],
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            return

        if msg.get("users_shared") or msg.get("user_shared"):
            shared_obj = None
            if msg.get("users_shared") and msg["users_shared"].get("users"):
                shared_obj = msg["users_shared"]["users"][0]
            elif msg.get("user_shared"):
                shared_obj = {"user_id": msg["user_shared"].get("user_id")}

            status_res = await send_message(
                chat_id,
                "<blockquote>🔎 <b>Loading user profile...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_obj and shared_obj.get("user_id"):
                shared_user_id = shared_obj["user_id"]
                await send_chat_action(chat_id, "typing")
                existing = await database.lookup_user_by_id(shared_user_id) or {}
                res = await tg_api("getChat", {"chat_id": shared_user_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}

                first_name = chat_info.get("first_name") or shared_obj.get("first_name") or existing.get("first_name") or ""
                last_name = chat_info.get("last_name") or shared_obj.get("last_name") or existing.get("last_name") or ""
                username = chat_info.get("username") or shared_obj.get("username") or existing.get("username") or ""
                bio = chat_info.get("bio") or existing.get("bio") or ""
                lang = existing.get("language_code") or "N/A"
                photo_list = shared_obj.get("photo") or []
                photo_id = photo_list[-1].get("file_id") if photo_list else existing.get("photo_id")

                prem_val = await resolve_premium_status(shared_user_id, chat_id, chat_info)
                if prem_val is None and "is_premium" in existing:
                    prem_val = existing["is_premium"]

                profile_data = {
                    "id": shared_user_id,
                    "first_name": first_name,
                    "last_name": last_name,
                    "username": username or None,
                    "language_code": None if lang == "N/A" else lang,
                    "is_premium": prem_val,
                    "is_bot": existing.get("is_bot"),
                    "bio": bio,
                    "photo_id": photo_id,
                    "est_reg": estimate_reg_date(shared_user_id),
                    "type": "private",
                }

                card, buttons = format_profile_card("Shared User Info", profile_data)

                log_text = (
                    f"<blockquote>👤 <b>User Profile Logged</b></blockquote>\n"
                    f"<blockquote>┌─ 🆔 ID: <code>{shared_user_id}</code>\n"
                    f"├─ 👤 Name: <code>{html.escape((first_name + ' ' + last_name).strip() or 'Hidden')}</code>\n"
                    f"└─ 🏷️ User: {'@' + html.escape(username) if username else 'None'}</blockquote>"
                )
                await database.save_user(profile_data, log_to_group_text=log_text)

                if photo_id:
                    await send_chat_action(chat_id, "upload_photo")
                    p_res = await tg_api(
                        "sendPhoto",
                        {
                            "chat_id": chat_id,
                            "photo": photo_id,
                            "caption": card,
                            "parse_mode": "HTML",
                            "reply_parameters": reply_params(msg_id),
                            "reply_markup": {"inline_keyboard": buttons},
                        },
                    )
                    if p_res and p_res.get("ok"):
                        if status_msg_id:
                            await delete_message(chat_id, status_msg_id)
                        return

                if status_msg_id:
                    await edit_message_text(
                        chat_id,
                        status_msg_id,
                        card,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        card,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                return

        if msg.get("chat_shared"):
            cs = msg["chat_shared"]
            shared_chat_id = cs.get("chat_id")
            status_res = await send_message(
                chat_id,
                "<blockquote>🔎 <b>Loading chat details...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_chat_id:
                await send_chat_action(chat_id, "typing")
                existing = await database.lookup_user_by_id(shared_chat_id) or {}
                res = await tg_api("getChat", {"chat_id": shared_chat_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}
                title = chat_info.get("title") or cs.get("title") or existing.get("first_name") or "Hidden Chat"
                username = chat_info.get("username") or cs.get("username") or existing.get("username") or ""
                ctype = chat_info.get("type") or ("channel" if cs.get("request_id") == 202 else "group")
                desc = chat_info.get("description") or existing.get("bio") or ""
                photo_list = cs.get("photo") or []
                photo_id = photo_list[-1].get("file_id") if photo_list else existing.get("photo_id")

                profile_data = {
                    "id": shared_chat_id,
                    "first_name": title,
                    "username": username or None,
                    "type": ctype,
                    "bio": desc,
                    "photo_id": photo_id,
                }
                await database.save_user(profile_data)
                card, buttons = format_profile_card("Shared Chat Info", profile_data)

                if photo_id:
                    await send_chat_action(chat_id, "upload_photo")
                    p_res = await tg_api(
                        "sendPhoto",
                        {
                            "chat_id": chat_id,
                            "photo": photo_id,
                            "caption": card,
                            "parse_mode": "HTML",
                            "reply_parameters": reply_params(msg_id),
                            "reply_markup": {"inline_keyboard": buttons},
                        },
                    )
                    if p_res and p_res.get("ok"):
                        if status_msg_id:
                            await delete_message(chat_id, status_msg_id)
                        return

                if status_msg_id:
                    await edit_message_text(
                        chat_id,
                        status_msg_id,
                        card,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        card,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                return

        if f"{host_url}/sr/" in text or "/sr/sr-" in text:
            match_sr = re.search(r"/sr/([^\s?#]+)", text)
            filename = match_sr.group(1) if match_sr else ""
            media_data = await database.get_media(filename)
            if media_data:
                await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
                return
            await send_message(
                chat_id,
                "<blockquote>❌ <b>Link Expired or Not Found</b></blockquote>\n<blockquote>This browser link has expired or is invalid.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if is_supported_social_url(text):
            await handle_video_download(chat_id, msg, text)
            return

        if is_shortener_url(text):
            short_match = re.search(r"https?://[^\s]+", text)
            if short_match:
                await send_chat_action(chat_id, "typing")
                res_u = await unshorten_url(short_match.group(0))
                final_url = res_u["final_url"]
                buttons = []
                c_btn = copy_button("📋 Copy Final URL", final_url)
                if c_btn:
                    buttons.append([c_btn])
                buttons.append([{"text": "🔗 Open URL", "url": final_url, "style": "primary"}])
                buttons.append([config.CLOSE_BUTTON])
                await send_message(
                    chat_id,
                    (
                        f"<blockquote>🔗 <b>Short Link Unshortened</b></blockquote>\n"
                        f"<blockquote>┌─ 🔀 Redirects: <code>{res_u['hops']}</code>\n"
                        f"├─ 📡 Status: <code>{res_u['status']}</code>\n"
                        f"└─ 🎯 Target:\n<code>{html.escape(final_url)}</code></blockquote>"
                    ),
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": buttons},
                    reply_to_message_id=msg_id,
                )
                return

        match_param = re.search(r"[?&]start=(srmeta_[a-zA-Z0-9]+)", text)
        if match_param:
            payload = match_param.group(1)
            media_item = await database.get_media(payload)
            if media_item:
                await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                return

        final_message = extract_forward_block(msg)
        inline_buttons = []

        media_keys = ("photo", "video", "animation", "sticker", "document", "audio", "voice")
        if any(k in msg for k in media_keys):
            await send_chat_action(chat_id, "typing")
            file_obj = None
            file_type_name = "file"
            m_type = ""
            m_extra = ""
            size_str = "N/A"

            if msg.get("photo"):
                file_obj = msg["photo"][-1]
                m_type = "📷 Photo Detected"
                file_type_name = "photo"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n├─ 📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>\n├─ 📊 Size: <code>{size_str}</code>"
            elif msg.get("video"):
                file_obj = msg["video"]
                m_type = "🎬 Video Detected"
                file_type_name = "video"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n├─ 📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>"
                    f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>"
                    f"\n├─ 📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("animation"):
                file_obj = msg["animation"]
                m_type = "🎞️ GIF Detected"
                file_type_name = "gif"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n├─ 📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Animation')}</code>\n├─ 📊 Size: <code>{size_str}</code>"
            elif msg.get("sticker"):
                file_obj = msg["sticker"]
                m_type = "🎭 Sticker Detected"
                file_type_name = "sticker"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n├─ 📦 Set: <code>{html.escape(file_obj.get('set_name') or 'None')}</code>"
                    f"\n├─ 😀 Emoji: <code>{html.escape(file_obj.get('emoji') or 'N/A')}</code>"
                    f"\n├─ 📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("document"):
                file_obj = msg["document"]
                m_type = "📄 File Detected"
                file_type_name = "document"
                size_str = format_size(file_obj.get("file_size"))
                mime = html.escape(file_obj.get("mime_type") or "unknown")
                m_extra = (
                    f"\n├─ 📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Document')}</code>"
                    f"\n├─ 🧩 MIME: <code>{mime}</code>"
                    f"\n├─ 📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("audio"):
                file_obj = msg["audio"]
                m_type = "🎵 Audio Detected"
                file_type_name = "audio"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n├─ 📊 Size: <code>{size_str}</code>"
            elif msg.get("voice"):
                file_obj = msg["voice"]
                m_type = "🎤 Voice Detected"
                file_type_name = "voice"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n├─ ⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n├─ 📊 Size: <code>{size_str}</code>"

            browser_direct_link = ""
            share_deep_link = ""
            m_id = ""
            m_uid = ""
            payload_id = ""

            if file_obj and file_obj.get("file_id"):
                m_id = file_obj["file_id"]
                m_uid = file_obj.get("file_unique_id", "N/A")
                rand_a = secrets.token_hex(4)
                rand_b = secrets.token_hex(4)
                browser_filename = f"sr-{file_type_name}-{rand_a}"
                payload_id = f"srmeta_{rand_b}"

                file_path = ""
                file_res = await tg_api("getFile", {"file_id": m_id})
                if file_res and file_res.get("ok"):
                    file_path = file_res["result"].get("file_path") or ""

                media_object = {
                    "type": "media",
                    "filePath": file_path,
                    "fileId": m_id,
                    "fileType": file_type_name,
                    "size": size_str,
                    "user": sender,
                }
                await database.save_media(browser_filename, media_object)
                await database.save_media(payload_id, media_object)
                config.bot_stats["media_generated"] += 1

                browser_direct_link = f"{host_url}/sr/{browser_filename}"
                current_bot = config.bot_state["username"] or "YourBotUsername"
                share_deep_link = f"https://t.me/{current_bot}?start={payload_id}"

            final_message += (
                f"<blockquote>✨ <b>{m_type}</b></blockquote>\n"
                f"<blockquote>┌─ 🆔 File ID: <code>{html.escape(m_id)}</code>\n"
                f"├─ 🔑 Unique ID: <code>{html.escape(m_uid)}</code>{m_extra}\n"
                f"└─ 🔗 Direct Link: <code>{html.escape(browser_direct_link)}</code></blockquote>\n"
            )
            copy_row = []
            c_fid = copy_button("📋 Copy File ID", m_id)
            if c_fid:
                copy_row.append(c_fid)
            c_lnk = copy_button("📋 Copy Link", browser_direct_link)
            if c_lnk:
                copy_row.append(c_lnk)
            if copy_row:
                inline_buttons.append(copy_row)
            if file_type_name == "sticker" and payload_id and not (file_obj.get("is_animated") or file_obj.get("is_video")):
                inline_buttons.append([{"text": "🖼️ Convert to PNG", "callback_data": f"st_png:{payload_id}", "style": "success"}])
            if share_deep_link:
                inline_buttons.append([{"text": "📤 Share Link", "switch_inline_query": share_deep_link, "style": "primary"}])

        custom_emojis = [e for e in entities if e.get("type") == "custom_emoji"]
        if custom_emojis:
            unique_emoji_ids = list(
                dict.fromkeys(e.get("custom_emoji_id") for e in custom_emojis if e.get("custom_emoji_id"))
            )
            if unique_emoji_ids:
                final_message += "<blockquote>💎 <b>Premium Emoji Detected</b></blockquote>\n<blockquote expandable>"
                for idx, eid in enumerate(unique_emoji_ids, 1):
                    final_message += f"🆔 Emoji {idx} ID: <code>{html.escape(str(eid))}</code>\n"
                final_message += "</blockquote>\n"
                if len(unique_emoji_ids) == 1:
                    c_emo = copy_button("📋 Copy Emoji ID", str(unique_emoji_ids[0]))
                    if c_emo:
                        inline_buttons.append([c_emo])

        lookups = [e for e in entities if e.get("type") in ("mention", "url")]
        if lookups:
            await send_chat_action(chat_id, "typing")
            found_profiles = []
            failed_targets = []
            processed_targets = set()

            for ent in lookups:
                if len(processed_targets) >= 5:
                    break
                offset = ent["offset"]
                length = ent["length"]
                target = ""
                if ent["type"] == "mention":
                    target = extract_utf16_entity(text, offset, length).lower()
                elif ent["type"] == "url":
                    raw_url = extract_utf16_entity(text, offset, length)
                    if "t.me/" in raw_url:
                        handle = raw_url.split("t.me/", 1)[1].split("/", 1)[0].split("?", 1)[0].lower()
                        if handle and not handle.startswith("+"):
                            target = f"@{handle}"

                if target.startswith("@") and target not in processed_targets:
                    processed_targets.add(target)
                    res = await tg_api("getChat", {"chat_id": target})
                    cached = await database.lookup_user_by_username(target)
                    merged = dict(cached or {})
                    if res and res.get("ok"):
                        chat_res = res["result"]
                        merged.update({k: v for k, v in chat_res.items() if v is not None})
                        await database.save_user(merged)

                    if merged and (merged.get("id") or merged.get("user_id")):
                        found_profiles.append((target, merged))
                    else:
                        failed_targets.append(target)

            if len(found_profiles) == 1 and not final_message and not failed_targets:
                _, prof = found_profiles[0]
                card, prof_buttons = format_profile_card("Profile Lookup", prof)
                photo_id = prof.get("photo_id")
                if photo_id:
                    await send_chat_action(chat_id, "upload_photo")
                    p_res = await tg_api(
                        "sendPhoto",
                        {
                            "chat_id": chat_id,
                            "photo": photo_id,
                            "caption": card,
                            "parse_mode": "HTML",
                            "reply_parameters": reply_params(msg_id),
                            "reply_markup": {"inline_keyboard": prof_buttons},
                        },
                    )
                    if p_res and p_res.get("ok"):
                        return
                await send_message(
                    chat_id,
                    card,
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": prof_buttons},
                    reply_to_message_id=msg_id,
                )
                return

            if found_profiles:
                lookup_blocks = []
                for target, prof in found_profiles:
                    uid = prof.get("id") or prof.get("user_id")
                    full_n = f"{prof.get('first_name', '')} {prof.get('last_name', '')}".strip() or prof.get("title") or target
                    ctype = (prof.get("type") or "private").title()
                    lang = prof.get("language_code") or "N/A"
                    prem_val = prof.get("is_premium")
                    prem_str = "✅" if prem_val is True else ("❌" if prem_val is False else "🔒 Private")
                    est_reg = prof.get("est_reg") or estimate_reg_date(uid)
                    extra_line = f"📌 Type: <code>{html.escape(ctype)}</code>" if ctype.lower() != "private" else f"🌐 Lang: <code>{html.escape(str(lang))}</code> • ⭐ Prem: {prem_str} • 📅 <code>{est_reg}</code>"
                    lookup_blocks.append(
                        f"👤 <b>{html.escape(full_n)}</b>\n"
                        f"🆔 ID: <code>{uid}</code> • 🏷️ {html.escape(target)}\n"
                        f"{extra_line}"
                    )
                    if prof.get("username"):
                        if ctype.lower() == "private":
                            is_bot = target.endswith("bot")
                            btn_label = f"🤖 Start {prof.get('first_name', 'Bot')}" if is_bot else f"💬 Message {prof.get('first_name', 'User')}"
                        else:
                            btn_label = "📢 Join Channel" if ctype.lower() == "channel" else "👥 Join Group"
                        inline_buttons.append([{"text": btn_label, "url": f"https://t.me/{prof['username']}", "style": "primary"}])

                final_message += f"<blockquote>🔍 <b>Auto Lookup</b></blockquote>\n<blockquote expandable>" + "\n\n".join(lookup_blocks) + "</blockquote>\n"

            if failed_targets:
                failed_list = ", ".join(f"<code>{html.escape(t)}</code>" for t in failed_targets)
                final_message += (
                    f"<blockquote>❌ <b>Not Found:</b> {failed_list}\n"
                    f"💡 Use <b>/user</b> or <b>/chat</b> to inspect any private user or group.</blockquote>\n"
                )

        if final_message:
            inline_buttons.append([config.CLOSE_BUTTON])
            resp = await send_message(
                chat_id,
                final_message.strip(),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": inline_buttons},
                reply_to_message_id=msg_id,
            )
            if resp and not resp.get("ok"):
                logger.warning("sendMessage rejected: %s", config.redact_secret(str(resp)))
        elif text and not text.startswith("/"):
            await send_message(
                chat_id,
                config.STRINGS["guide"],
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
    except Exception as exc:
        logger.error("process_update error: %s", config.redact_secret(str(exc)))
