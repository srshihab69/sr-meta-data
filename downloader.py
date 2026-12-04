import asyncio
import html
import json
import logging
import re
import time
from urllib.parse import quote

import aiohttp
from aiohttp import web
import yt_dlp

import config
from telegram_api import (
    delete_message,
    edit_message_text,
    format_duration,
    get_session,
    keep_chat_action,
    reply_params,
    send_chat_action,
    send_message,
    tg_api,
    tg_file_url,
)

logger = logging.getLogger("nexusmeta")

SOCIAL_MEDIA_DOMAINS = (
    "instagram.com",
    "instagr.am",
    "facebook.com",
    "fb.watch",
    "fb.com",
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "pinterest.com",
    "pin.it",
    "reddit.com",
    "v.redd.it",
)


def is_supported_social_url(text: str) -> bool:
    low = text.lower()
    if "tiktok.com" in low or "vm.tiktok.com" in low:
        return True
    return any(domain in low for domain in SOCIAL_MEDIA_DOMAINS)


def _extract_ytdlp_info(url: str) -> dict:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "format": "best[filesize<30M][ext=mp4]/best[ext=mp4]/best",
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


async def handle_video_download(chat_id: int, msg: dict, text: str):
    session = get_session()
    msg_id = msg["message_id"]
    status_msg_id = None
    spin_index = 0
    spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    start_ts = time.time()

    def next_loader() -> str:
        nonlocal spin_index
        frame = spinner_frames[spin_index % len(spinner_frames)]
        spin_index += 1
        return frame

    def build_progress_bar(percent: float) -> str:
        safe = max(0, min(100, round(percent)))
        total_segments = 10
        filled = round((safe / 100) * total_segments)
        return "▰" * filled + "▱" * (total_segments - filled)

    async def update_status(title: str, step_text: str, percent: float = None, speed_text: str = ""):
        nonlocal status_msg_id
        loader = next_loader()
        elapsed = f"{time.time() - start_ts:.1f}s"
        status_line = f"<code>{loader}</code> <i>{html.escape(step_text)}</i>"
        speed_part = f" • <code>{html.escape(speed_text)}</code>" if speed_text else ""
        bar_line = (
            f"\n<code>{build_progress_bar(percent)}</code> <b>{round(percent)}%</b>{speed_part} • <code>{elapsed}</code>"
            if percent is not None
            else ""
        )
        content = (
            f"<blockquote>🎬 <b>{html.escape(title)}</b></blockquote>\n"
            f"<blockquote>{status_line}{bar_line}</blockquote>"
        )
        if status_msg_id is None:
            res = await send_message(
                chat_id,
                content,
                parse_mode="HTML",
                reply_to_message_id=msg_id,
            )
            if res and res.get("ok"):
                status_msg_id = res["result"]["message_id"]
        else:
            await edit_message_text(chat_id, status_msg_id, content, parse_mode="HTML")

    stop_action = asyncio.Event()
    action_task = asyncio.create_task(keep_chat_action(chat_id, "upload_video", stop_action))

    try:
        url_matches = re.findall(r"https?://[^\s]+", text)
        target_url = next((u for u in url_matches if "tiktoklite" not in u), None) or (
            url_matches[0] if url_matches else text.strip()
        )
        is_tiktok = "tiktok.com" in target_url.lower() or "vm.tiktok.com" in target_url.lower()
        if is_tiktok and "?" in target_url:
            target_url = target_url.split("?", 1)[0]

        await update_status(f"{config.BOT_NAME} • Media Engine", "Resolving media metadata...", 15)
        await send_chat_action(chat_id, "upload_video")

        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        images = []
        video_download_url = ""
        video_title = "Media Video"
        author_name = "Creator"
        duration_text = "N/A"
        quality_label = "HD Video"
        music_url = ""
        stream_headers = dict(headers)

        if is_tiktok:
            async with session.get(
                f"https://www.tikwm.com/api/?url={quote(target_url, safe='')}",
                headers=headers,
            ) as api_resp:
                api_data = await api_resp.json()
            data = api_data.get("data") if api_data and api_data.get("code") == 0 else None
            if data:
                images = data.get("images") or []
                video_download_url = data.get("hdplay") or data.get("play") or ""
                video_title = (data.get("title") or "TikTok Video").strip()
                author = data.get("author") or {}
                author_name = author.get("nickname") or author.get("unique_id") or "Unknown Creator"
                duration_text = format_duration(data.get("duration"))
                quality_label = "HD Video" if data.get("hdplay") else "Standard Video"
                music_url = data.get("music") or ""

        if not images and not video_download_url:
            info = await asyncio.to_thread(_extract_ytdlp_info, target_url)
            if info:
                if info.get("entries"):
                    info = info["entries"][0]
                video_download_url = info.get("url") or ""
                video_title = (info.get("title") or "Social Media Video").strip()
                author_name = info.get("uploader") or info.get("channel") or "Creator"
                duration_text = format_duration(info.get("duration"))
                height = info.get("height")
                quality_label = f"{height}p" if height else "HD Video"
                if info.get("http_headers"):
                    stream_headers.update(info["http_headers"])

        if not images and not video_download_url:
            if status_msg_id:
                await delete_message(chat_id, status_msg_id)
            await send_message(
                chat_id,
                "<blockquote>⚠️ <b>This link is not supported or private.</b>\n\n🔗 <b>Please send a valid public link and try again.</b> ✅</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        sender = msg.get("from", {})
        if sender.get("first_name"):
            buyer_display = f"{sender['first_name']}{' ' + sender['last_name'] if sender.get('last_name') else ''}"
        elif sender.get("username"):
            buyer_display = f"@{sender['username']}"
        else:
            buyer_display = "User"

        buyer_url = (
            f"https://t.me/{sender['username']}"
            if sender.get("username")
            else f"tg://user?id={sender.get('id')}"
        )

        if images:
            stop_action.set()
            await action_task
            stop_action = asyncio.Event()
            action_task = asyncio.create_task(keep_chat_action(chat_id, "upload_photo", stop_action))

            await update_status(video_title, f"Uploading {len(images)} slideshow photos...", 85)
            await send_chat_action(chat_id, "upload_photo")

            slide_caption = (
                f"<blockquote>🖼️ <b>{html.escape(video_title)}</b></blockquote>\n"
                f"<blockquote>👤 <b>Creator:</b> <code>{html.escape(author_name)}</code>\n"
                f"🖼️ <b>Photos:</b> <code>{len(images)}</code>\n"
                f"📥 <b>Downloaded by:</b> <a href=\"{html.escape(buyer_url, quote=True)}\">{html.escape(buyer_display)}</a></blockquote>"
            )

            for i in range(0, len(images), 10):
                batch = images[i : i + 10]
                media_group = []
                for idx, img_url in enumerate(batch):
                    item = {"type": "photo", "media": img_url}
                    if i == 0 and idx == 0:
                        item["caption"] = slide_caption
                        item["parse_mode"] = "HTML"
                    media_group.append(item)
                await tg_api(
                    "sendMediaGroup",
                    {
                        "chat_id": chat_id,
                        "media": media_group,
                        "reply_parameters": reply_params(msg_id),
                    },
                )

            if status_msg_id:
                await delete_message(chat_id, status_msg_id)

            buttons = [[{"text": "🔗 Watch Original Link", "url": target_url, "style": "primary"}]]
            if music_url:
                buttons.append([{"text": "🎵 Download Audio", "url": music_url, "style": "success"}])
            buttons.append([config.CLOSE_BUTTON])

            await send_message(
                chat_id,
                f"<blockquote>✅ <b>Slideshow Delivered ({len(images)} photos)</b></blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            config.bot_stats["tiktok_downloads"] += 1
            return

        def build_caption(size_label: str) -> str:
            return (
                f"<blockquote>🎬 <b>{html.escape(video_title[:160])}</b></blockquote>\n"
                f"<blockquote>👤 <b>Creator:</b> <code>{html.escape(author_name)}</code>\n"
                f"⏱️ <b>Duration:</b> <code>{duration_text}</code>\n"
                f"🎞️ <b>Quality:</b> <code>{quality_label}</code>\n"
                f"📦 <b>Size:</b> <code>{size_label}</code>\n"
                f"📥 <b>Downloaded by:</b> <a href=\"{html.escape(buyer_url, quote=True)}\">{html.escape(buyer_display)}</a></blockquote>"
            )

        await update_status(video_title[:50], "Connecting to media stream...", 35)
        await send_chat_action(chat_id, "upload_video")

        dl_start = time.time()
        chunks = []
        received_bytes = 0
        oversized = False
        known_mb = None

        async with session.get(video_download_url, headers=stream_headers) as video_resp:
            if video_resp.status not in (200, 206):
                raise RuntimeError(f"Video stream error: {video_resp.status}")

            content_length = int(video_resp.headers.get("Content-Length") or 0)
            if content_length > config.MAX_UPLOAD_BYTES:
                oversized = True
                known_mb = content_length / (1024 * 1024)
            else:
                last_reported = 35.0
                async for chunk in video_resp.content.iter_chunked(65536):
                    received_bytes += len(chunk)
                    if received_bytes > config.MAX_UPLOAD_BYTES:
                        oversized = True
                        known_mb = (content_length or received_bytes) / (1024 * 1024)
                        chunks.clear()
                        break
                    chunks.append(chunk)
                    if content_length > 0:
                        dl_percent = 35.0 + (received_bytes / content_length) * 45.0
                        if dl_percent - last_reported >= 7.0:
                            last_reported = dl_percent
                            cur_mb = received_bytes / (1024 * 1024)
                            tot_mb = content_length / (1024 * 1024)
                            dl_elapsed = max(time.time() - dl_start, 0.1)
                            speed_mb = (received_bytes / (1024 * 1024)) / dl_elapsed
                            await update_status(
                                video_title[:50],
                                f"Downloading ({cur_mb:.1f} / {tot_mb:.1f} MB)...",
                                dl_percent,
                                f"{speed_mb:.1f} MB/s",
                            )
                            await send_chat_action(chat_id, "upload_video")

        if oversized:
            if status_msg_id:
                await delete_message(chat_id, status_msg_id)
            size_label = f"{known_mb:.1f} MB" if known_mb else f">{config.MAX_UPLOAD_MB} MB"
            buttons = [[{"text": f"📥 Download Video ({size_label})", "url": video_download_url, "style": "success"}]]
            if music_url:
                buttons.append([{"text": "🎵 Download Audio", "url": music_url, "style": "primary"}])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                build_caption(size_label)
                + f"\n<blockquote>⚠️ <b>Video is larger than {config.MAX_UPLOAD_MB}MB!</b> Click below to download directly.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            config.bot_stats["tiktok_downloads"] += 1
            return

        video_bytes = b"".join(chunks)
        size_in_mb = len(video_bytes) / (1024 * 1024)

        await update_status(video_title[:50], "Uploading video to Telegram...", 94)
        await send_chat_action(chat_id, "upload_video")

        buttons = [[{"text": "🔗 Watch Original Link", "url": target_url, "style": "primary"}]]
        if music_url:
            buttons.append([{"text": "🎵 Download Audio", "url": music_url, "style": "success"}])
        buttons.append([config.CLOSE_BUTTON])

        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        form.add_field("video", video_bytes, filename="nexusmeta_video.mp4", content_type="video/mp4")
        form.add_field("caption", build_caption(f"{size_in_mb:.2f} MB"))
        form.add_field("parse_mode", "HTML")
        form.add_field("supports_streaming", "true")
        form.add_field("reply_parameters", json.dumps(reply_params(msg_id)))
        form.add_field("reply_markup", json.dumps({"inline_keyboard": buttons}))

        await tg_api("sendVideo", form_data=form)
        config.bot_stats["tiktok_downloads"] += 1

        if status_msg_id:
            await delete_message(chat_id, status_msg_id)

    except Exception as exc:
        logger.warning("Media download error: %s", config.redact_secret(str(exc)))
        if status_msg_id:
            await delete_message(chat_id, status_msg_id)
        await send_message(
            chat_id,
            "<blockquote>⚠️ <b>This link is not supported or private.</b>\n\n🔗 <b>Please send a valid public link and try again.</b> ✅</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
    finally:
        stop_action.set()
        await action_task


async def proxy_telegram_file(request: web.Request, filename: str, media_data: dict) -> web.StreamResponse:
    if not media_data or not media_data.get("fileId"):
        return web.Response(text="Link Expired or Not Found", status=404)

    session = get_session()
    if session is None or not config.BOT_TOKEN:
        return web.Response(text="Service Unavailable", status=503)

    file_path = media_data.get("filePath") or ""
    if not file_path:
        file_res = await tg_api("getFile", {"file_id": media_data["fileId"]})
        if file_res and file_res.get("ok"):
            file_path = file_res["result"].get("file_path") or ""
            media_data["filePath"] = file_path

    if not file_path:
        return web.Response(text="Media Not Available", status=404)

    req_headers = {}
    if request.headers.get("Range"):
        req_headers["Range"] = request.headers["Range"]

    async def open_tg_stream(path: str):
        return await session.get(tg_file_url(path), headers=req_headers)

    tg_resp = await open_tg_stream(file_path)
    if tg_resp.status == 404:
        await tg_resp.release()
        file_res = await tg_api("getFile", {"file_id": media_data["fileId"]})
        if file_res and file_res.get("ok"):
            file_path = file_res["result"].get("file_path") or ""
            media_data["filePath"] = file_path
            if file_path:
                tg_resp = await open_tg_stream(file_path)

    if tg_resp.status not in (200, 206):
        status = tg_resp.status
        await tg_resp.release()
        return web.Response(text="Media Stream Error", status=404 if status == 404 else 502)

    try:
        out_headers = {
            "Content-Type": tg_resp.headers.get("Content-Type", "application/octet-stream"),
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        }
        for header_name in ("Content-Length", "Content-Range", "Accept-Ranges"):
            if tg_resp.headers.get(header_name):
                out_headers[header_name] = tg_resp.headers[header_name]

        if request.query.get("download") == "1":
            ext = file_path.rsplit(".", 1)[-1] if "." in file_path else "bin"
            safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", f"{filename}.{ext}")
            out_headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'

        response = web.StreamResponse(status=tg_resp.status, headers=out_headers)
        await response.prepare(request)

        async for chunk in tg_resp.content.iter_chunked(65536):
            await response.write(chunk)

        await response.write_eof()
        return response
    finally:
        await tg_resp.release()

tools.py

import io
import ipaddress
import socket
from urllib.parse import quote, urljoin, urlparse

from gtts import gTTS
from PIL import Image
import qrcode

from telegram_api import get_session

SHORTENER_DOMAINS = (
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "cutt.ly",
    "is.gd",
    "rb.gy",
    "shorturl.at",
    "ow.ly",
    "rebrand.ly",
    "goo.gl",
)

UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER = "abcdefghijklmnopqrstuvwxyz"
DIGITS = "0123456789"

FONT_MAPS = {
    "Bold": (
        "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙",
        "𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳",
        "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
    ),
    "Italic": (
        "𝐴𝐵𝐶𝐷𝐸𝐹𝐺𝐻𝐼𝐽𝐾𝐿𝑀𝑁𝑂𝑃𝑄𝑅𝑆𝑇𝑈𝑉𝑊𝑋𝑌𝑍",
        "𝑎𝑏𝑐𝑑𝑒𝑓𝑔ℎ𝑖𝑗𝑘𝑙𝑚𝑛𝑜𝑝𝑞𝑟𝑠𝑡𝑢𝑣𝑤𝑥𝑦𝑧",
        DIGITS,
    ),
    "Bold Italic": (
        "𝑨𝑩𝑪𝑫𝑬𝑭𝑮𝑯𝑰𝑱𝑲𝑳𝑴𝑵𝑶𝑷𝑸𝑹𝑺𝑻𝑼𝑽𝑾𝑿𝒀𝒁",
        "𝒂𝒃𝒄𝒅𝒆𝒇𝒈𝒉𝒊𝒋𝒌𝒍𝒎𝒏𝒐𝒑𝒒𝒓𝒔𝒕𝒖𝒗𝒘𝒙𝒚𝒛",
        DIGITS,
    ),
    "Monospace": (
        "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉",
        "𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣",
        "𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿",
    ),
    "Double Struck": (
        "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ",
        "𝕒𝕓𝕔𝕕𝕖𝕗𝕘𝕙𝕚𝕛𝕜𝕝𝕞𝕟𝕠𝕡𝕢𝕣𝕤𝕥𝕦𝕧𝕨𝕩𝕪𝕫",
        "𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡",
    ),
    "Small Caps": (
        UPPER,
        "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
        DIGITS,
    ),
    "Circled": (
        "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏ",
        "ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ",
        "⓪①②③④⑤⑥⑦⑧⑨",
    ),
}


def is_shortener_url(text: str) -> bool:
    low = text.lower()
    return any(f"://{d}/" in low or f".{d}/" in low for d in SHORTENER_DOMAINS)


def stylize_text(text: str) -> list:
    results = []
    for style_name, (u_map, l_map, d_map) in FONT_MAPS.items():
        table = str.maketrans(UPPER + LOWER + DIGITS, u_map + l_map + d_map)
        results.append((style_name, text.translate(table)))
    return results


def generate_qr_bytes(content: str) -> bytes:
    qr = qrcode.QRCode(border=2, box_size=10)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def photo_to_sticker_bytes(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    img.thumbnail((512, 512), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=92)
    return buf.getvalue()


def sticker_to_png_bytes(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def images_to_pdf_bytes(images_bytes: list) -> bytes:
    pil_images = []
    for raw in images_bytes:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        pil_images.append(img)
    buf = io.BytesIO()
    first = pil_images[0]
    rest = pil_images[1:]
    first.save(buf, format="PDF", save_all=True, append_images=rest)
    return buf.getvalue()


def tts_to_mp3_bytes(text: str, lang: str = "en") -> bytes:
    tts = gTTS(text=text, lang=lang)
    buf = io.BytesIO()
    tts.write_to_fp(buf)
    return buf.getvalue()


async def translate_text(text: str, target_lang: str = "bn"):
    session = get_session()
    if session is None:
        return None, None
    url = (
        f"https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl=auto&tl={quote(target_lang)}&dt=t&q={quote(text)}"
    )
    async with session.get(url) as resp:
        if resp.status != 200:
            return None, None
        data = await resp.json()
    translated = "".join(seg[0] for seg in data[0] if seg and seg[0]) if data and data[0] else ""
    src_lang = data[2] if len(data) > 2 else "auto"
    return translated, src_lang


def _is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return False
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


async def unshorten_url(start_url: str, max_hops: int = 10) -> dict:
    session = get_session()
    current = start_url
    hops = 0
    status_code = 0
    if session is None or not _is_safe_public_url(current):
        return {"final_url": current, "hops": 0, "status": 0}

    for _ in range(max_hops):
        async with session.get(
            current,
            allow_redirects=False,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as resp:
            status_code = resp.status
            loc = resp.headers.get("Location")
            if status_code in (301, 302, 303, 307, 308) and loc:
                next_url = urljoin(current, loc)
                if not _is_safe_public_url(next_url):
                    break
                current = next_url
                hops += 1
            else:
                break
    return {"final_url": current, "hops": hops, "status": status_code}

handlers.py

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
from downloader import handle_video_download, is_supported_social_url
from telegram_api import (
    answer_callback_query,
    check_user_verification,
    copy_button,
    delete_message,
    download_tg_file_bytes,
    edit_message_text,
    format_size,
    format_uptime,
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
    images_to_pdf_bytes,
    is_shortener_url,
    photo_to_sticker_bytes,
    sticker_to_png_bytes,
    stylize_text,
    translate_text,
    tts_to_mp3_bytes,
    unshorten_url,
)

logger = logging.getLogger("nexusmeta")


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
                f_extra = f"\n🏷️ User: @{html.escape(u['username'])}"
        elif otype == "hidden_user":
            f_id = "Hidden (Privacy)"
            f_name = origin.get("sender_user_name", "Hidden User")
            f_type = "Hidden User"
        elif otype == "chat":
            c = origin.get("sender_chat", {})
            asyncio.create_task(database.save_user(c))
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Group")
            f_type = "Group/Chat"
            if c.get("username"):
                f_extra = f"\n🏷️ Link: @{html.escape(c['username'])}"
        elif otype == "channel":
            c = origin.get("chat", {})
            asyncio.create_task(database.save_user(c))
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Channel")
            f_type = "Channel"
            if c.get("username"):
                f_extra = f"\n🏷️ Channel: @{html.escape(c['username'])}"
            if origin.get("message_id"):
                f_extra += f"\n🧾 Post ID: <code>{origin['message_id']}</code>"
    elif msg.get("forward_from"):
        u = msg["forward_from"]
        asyncio.create_task(database.save_user(u))
        f_id = u.get("id", "N/A")
        f_name = u.get("first_name", "User")
        f_type = "User"
        if u.get("username"):
            f_extra = f"\n🏷️ User: @{html.escape(u['username'])}"
    elif msg.get("forward_from_chat"):
        c = msg["forward_from_chat"]
        asyncio.create_task(database.save_user(c))
        f_id = c.get("id", "N/A")
        f_name = c.get("title", "Channel/Group")
        f_type = c.get("type", "Chat").title()
        if c.get("username"):
            f_extra = f"\n🏷️ Handle: @{html.escape(c['username'])}"
    elif msg.get("forward_sender_name"):
        f_id = "Hidden"
        f_name = msg["forward_sender_name"]
        f_type = "Hidden User"

    return (
        f"<blockquote>📩 <b>Forwarded Message</b></blockquote>\n"
        f"<blockquote>🆔 Source ID: <code>{html.escape(str(f_id))}</code>\n"
        f"👤 Name: <code>{html.escape(str(f_name))}</code>\n"
        f"📌 Origin Type: <code>{html.escape(f_type)}</code>{f_extra}</blockquote>\n"
    )


async def resolve_premium_status(user_id: int, chat_id: int, chat_info: dict):
    cached = await database.lookup_user_by_id(user_id)
    if cached and "is_premium" in cached:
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
                await answer_callback_query(cq["id"], "❌ PDF session cancelled", show_alert=False)
                await delete_message(chat_id, msg_id)
                return

            if data == "make_pdf" and chat_id and user_id:
                photo_ids = config.pdf_sessions.get(user_id, [])
                if not photo_ids:
                    await answer_callback_query(cq["id"], "⚠️ Send at least 1 photo first!", show_alert=True)
                    return
                await answer_callback_query(cq["id"], "📄 Creating PDF...", show_alert=False)
                await send_chat_action(chat_id, "upload_document")
                raw_list = []
                for fid in photo_ids[:25]:
                    b = await download_tg_file_bytes(fid)
                    if b:
                        raw_list.append(b)
                config.pdf_sessions.pop(user_id, None)
                if raw_list:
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
                    await delete_message(chat_id, msg_id)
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
                        "<blockquote>⚠️ Only static image stickers can be converted to PNG (animated/video stickers are not supported).</blockquote>",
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
            config.pdf_sessions[user_id].append(msg["photo"][-1]["file_id"])
            count = len(config.pdf_sessions[user_id])
            await send_message(
                chat_id,
                f"<blockquote>📸 <b>Photo #{count} added!</b> Send more or click <b>Generate PDF</b>.</blockquote>",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": f"✅ Generate PDF ({count})", "callback_data": "make_pdf", "style": "success"}],
                        [{"text": "❌ Cancel", "callback_data": "cancel_pdf", "style": "danger"}],
                    ]
                },
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/admin" and user_id in config.ADMIN_IDS:
            db_mode = "Firebase RTDB (Connected)" if database.is_db_enabled() else "RAM Only"
            await send_message(
                chat_id,
                (
                    f"<blockquote>🛡️ <b>Owner Admin Panel</b></blockquote>\n"
                    f"<blockquote>🗄️ Storage: <b>{db_mode}</b>\n"
                    f"👥 Total Users: <code>{len(config.active_users)}</code>\n"
                    f"🏷️ Cached Usernames: <code>{len(config.username_cache)}</code>\n"
                    f"📨 Requests: <code>{config.bot_stats['requests']}</code>\n"
                    f"🎬 Downloads: <code>{config.bot_stats['tiktok_downloads']}</code></blockquote>\n"
                    f"<blockquote>📣 Broadcast: Reply to any message with <code>/broadcast</code> or send <code>/broadcast your text</code></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/broadcast" and user_id in config.ADMIN_IDS:
            b_text = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""
            reply_m = msg.get("reply_to_message")
            if not b_text and not reply_m:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Reply to a message or type <code>/broadcast Hello everyone!</code></blockquote>",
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
                f"<blockquote>📤 Delivered: <code>{sent_count}</code>\n"
                f"❌ Failed: <code>{fail_count}</code></blockquote>"
            )
            if s_id:
                await edit_message_text(chat_id, s_id, report, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]})
            else:
                await send_message(chat_id, report, parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
            return

        if cmd == "/user":
            await send_message(
                chat_id,
                (
                    f"<blockquote>👤 <b>User Info Guide</b></blockquote>\n"
                    f"<blockquote>Tap the button below to select any user. Details will be saved in Cloud DB so future @username lookups work automatically! 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.USER_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/chat":
            await send_message(
                chat_id,
                (
                    f"<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n"
                    f"<blockquote>Select any group or channel using the buttons below to view its ID &amp; info. 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.CHAT_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/my":
            full_name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
            uname = f"@{html.escape(sender['username'])}" if sender.get("username") else "N/A"
            lang = html.escape(sender.get("language_code") or "N/A")
            buttons = []
            c_btn = copy_button("📋 Copy My ID", str(sender.get("id", "")))
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                (
                    f"<blockquote>🆔 <b>Your Information</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{sender.get('id')}</code>\n"
                    f"👤 Name: <code>{html.escape(full_name)}</code>\n"
                    f"🏷️ User: {uname}\n"
                    f"🌐 Lang: <code>{lang}</code>\n"
                    f"⭐ Prem: {'✅' if sender.get('is_premium') else '❌'}</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/info":
            target_msg = msg.get("reply_to_message") or msg
            t_from = target_msg.get("from", {})
            t_name = f"{t_from.get('first_name', '')} {t_from.get('last_name', '')}".strip() or "Unknown"
            t_user = f"@{html.escape(t_from['username'])}" if t_from.get("username") else "N/A"
            fwd_block = extract_forward_block(target_msg)
            info_text = (
                f"<blockquote>🔎 <b>Message Inspector</b></blockquote>\n"
                f"<blockquote>🆔 Msg ID: <code>{target_msg.get('message_id')}</code>\n"
                f"👤 Sender ID: <code>{t_from.get('id', 'N/A')}</code>\n"
                f"📛 Name: <code>{html.escape(t_name)}</code>\n"
                f"🏷️ User: {t_user}\n"
                f"🤖 Bot: {'✅' if t_from.get('is_bot') else '❌'}\n"
                f"⭐ Prem: {'✅' if t_from.get('is_premium') else '❌'}</blockquote>"
            )
            if fwd_block:
                info_text = fwd_block + info_text
            buttons = []
            c_btn = copy_button("📋 Copy Sender ID", str(t_from.get("id", "")))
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
            config.pdf_sessions[user_id] = []
            await send_message(
                chat_id,
                "<blockquote>📄 <b>Multi-Photo PDF Mode Started</b></blockquote>\n<blockquote>Send your photos one by one, then click <b>Generate PDF</b> when done!</blockquote>",
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "❌ Cancel", "callback_data": "cancel_pdf", "style": "danger"}]
                    ]
                },
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/tr":
            tokens = text.split(None, 2)
            target_lang = "bn"
            source_text = ""
            r_msg = msg.get("reply_to_message") or {}
            r_text = (r_msg.get("text") or r_msg.get("caption") or "").strip()

            if len(tokens) >= 2 and len(tokens[1]) in (2, 5) and re.match(r"^[a-zA-Z-]+$", tokens[1]):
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
                    "<blockquote>❌ Translation failed. Please check the language code (e.g. <code>bn</code>, <code>en</code>, <code>hi</code>).</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            return

        if cmd == "/tts":
            tokens = text.split(None, 2)
            tts_lang = "en"
            tts_text = ""
            r_msg = msg.get("reply_to_message") or {}
            r_text = (r_msg.get("text") or r_msg.get("caption") or "").strip()

            if len(tokens) >= 2 and len(tokens[1]) == 2 and tokens[1].isalpha():
                tts_lang = tokens[1].lower()
                tts_text = tokens[2].strip() if len(tokens) > 2 else r_text
            else:
                tts_text = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else r_text

            if not tts_text:
                await send_message(
                    chat_id,
                    "<blockquote>🔊 <b>Text to Voice</b></blockquote>\n<blockquote>Send <code>/tts bn আমি ভালো আছি</code> or <code>/tts en Hello</code>, or reply <code>/tts</code> to a message!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            if tts_lang == "en" and any("\u0980" <= ch <= "\u09FF" for ch in tts_text):
                tts_lang = "bn"

            await send_chat_action(chat_id, "record_voice")
            try:
                mp3_bytes = await asyncio.to_thread(tts_to_mp3_bytes, tts_text[:1000], tts_lang)
                await send_chat_action(chat_id, "upload_voice")
                await send_file_bytes(
                    "sendVoice",
                    "voice",
                    chat_id,
                    mp3_bytes,
                    "voice.mp3",
                    "audio/mpeg",
                    caption=f"<blockquote>🔊 <b>Voice ({html.escape(tts_lang)})</b></blockquote>",
                    reply_to_message_id=msg_id,
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                )
            except Exception:
                await send_message(
                    chat_id,
                    "<blockquote>❌ Could not generate voice for this language/text.</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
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
                    f"<blockquote>🛡️ <b>Need help or found a bug?</b></blockquote>\n"
                    f"<blockquote> · If you encounter any issues, have questions, or want to suggest a new feature, feel free to reach out!\n"
                    f" · Contact my developer: <b>@srshihab69</b></blockquote>"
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
                    f"<blockquote>├─ 🤖 This bot supports only links generated by the bot itself:\n"
                    f"├─ 🔗 Direct Media Links\n"
                    f"└─ 🔗 Shared Media Links</blockquote>\n"
                    f"<blockquote>⚠️ Please use a Direct or Share Link.</blockquote>"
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

        if cmd == "/ping":
            t0 = time.perf_counter()
            await tg_api("getMe")
            latency = round((time.perf_counter() - t0) * 1000)
            await send_message(
                chat_id,
                f"<blockquote>🏓 <b>Pong!</b></blockquote>\n<blockquote>⚡ Real-time Telegram API Latency: <code>{latency} ms</code></blockquote>",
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
            db_status = "Firebase RTDB" if database.is_db_enabled() else "RAM Only"
            await send_message(
                chat_id,
                config.STRINGS["stat"](
                    effective_count,
                    latency,
                    uptime_str,
                    config.bot_stats["requests"],
                    config.bot_stats["tiktok_downloads"],
                    len(config.active_users),
                    db_status,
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
                    f"<blockquote>🆔 <b>Sender ID</b></blockquote>\n<blockquote>🆔 User ID: <code>{ruid}</code>\n👤 Name: <code>{rname}</code></blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": buttons},
                    reply_to_message_id=msg_id,
                )
            elif len(args) > 1:
                await send_chat_action(chat_id, "typing")
                target = args[1] if args[1].startswith("@") else f"@{args[1]}"
                res = await tg_api("getChat", {"chat_id": target})
                if res and res.get("ok"):
                    chat = res["result"]
                    asyncio.create_task(database.save_user(chat))
                    c_name = html.escape(chat.get("first_name") or chat.get("title") or "Unknown")
                    c_type = html.escape(chat.get("type", "unknown").title())
                    c_bio = chat.get("bio") or chat.get("description") or ""
                    bio_line = f"\n📝 Bio: <i>{html.escape(c_bio[:120])}</i>" if c_bio else ""
                    buttons = []
                    c_btn = copy_button("📋 Copy ID", str(chat["id"]))
                    if c_btn:
                        buttons.append([c_btn])
                    if chat.get("username"):
                        buttons.append([{"text": "🔗 Open Profile", "url": f"https://t.me/{chat['username']}", "style": "primary"}])
                    buttons.append([config.CLOSE_BUTTON])
                    await send_message(
                        chat_id,
                        (
                            f"<blockquote>🔍 <b>Lookup Result</b></blockquote>\n"
                            f"<blockquote>🆔 ID: <code>{chat['id']}</code>\n"
                            f"👤 Name: <code>{c_name}</code>\n"
                            f"📌 Type: <code>{c_type}</code>{bio_line}</blockquote>"
                        ),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                else:
                    cached = await database.lookup_user_by_username(target)
                    if cached:
                        uid = cached.get("id") or cached.get("user_id")
                        full_n = f"{cached.get('first_name', '')} {cached.get('last_name', '')}".strip() or cached.get("title") or target
                        prem = cached.get("is_premium")
                        prem_str = "✅" if prem is True else ("❌" if prem is False else "🔒 Bot API Limit")
                        buttons = []
                        c_btn = copy_button("📋 Copy ID", str(uid))
                        if c_btn:
                            buttons.append([c_btn])
                        if cached.get("username"):
                            buttons.append([{"text": "💬 Open Profile", "url": f"https://t.me/{cached['username']}", "style": "primary"}])
                        buttons.append([config.CLOSE_BUTTON])
                        await send_message(
                            chat_id,
                            (
                                f"<blockquote>🔍 <b>Saved Lookup Result</b></blockquote>\n"
                                f"<blockquote>🆔 ID: <code>{uid}</code>\n"
                                f"👤 Name: <code>{html.escape(full_n)}</code>\n"
                                f"🏷️ User: {html.escape(target)}\n"
                                f"⭐ Prem: {prem_str}</blockquote>"
                            ),
                            parse_mode="HTML",
                            reply_markup={"inline_keyboard": buttons},
                            reply_to_message_id=msg_id,
                        )
                    else:
                        await send_message(
                            chat_id,
                            (
                                f"<blockquote>❌ <b>Cannot Resolve {html.escape(target)}</b></blockquote>\n"
                                f"<blockquote>Telegram Bot API only allows looking up <b>public channels/groups</b> or users saved via <b>/user</b>.\n"
                                f"💡 Send <b>/user</b> to select &amp; save any private user first!</blockquote>"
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
                "<blockquote>🔎 <b>Fetching &amp; saving user details...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_obj and shared_obj.get("user_id"):
                shared_user_id = shared_obj["user_id"]
                await send_chat_action(chat_id, "typing")
                res = await tg_api("getChat", {"chat_id": shared_user_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}

                first_name = chat_info.get("first_name") or shared_obj.get("first_name") or ""
                last_name = chat_info.get("last_name") or shared_obj.get("last_name") or ""
                full_name = f"{first_name} {last_name}".strip() or "Hidden Name"
                username = chat_info.get("username") or shared_obj.get("username") or ""
                bio = chat_info.get("bio") or ""

                prem_val = await resolve_premium_status(shared_user_id, chat_id, chat_info)
                prem_display = "✅" if prem_val is True else ("❌" if prem_val is False else "🔒 Bot API Limit")

                uname_display = f"@{html.escape(username)}" if username else "None"
                bio_line = f"\n📝 Bio: <i>{html.escape(bio[:120])}</i>" if bio else ""
                profile_link = (
                    f"https://t.me/{html.escape(username, quote=True)}"
                    if username
                    else f"tg://user?id={shared_user_id}"
                )

                info = (
                    f"<blockquote>🔍 <b>Shared User Info</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{shared_user_id}</code>\n"
                    f"👤 Name: <a href=\"{profile_link}\">{html.escape(full_name)}</a>\n"
                    f"🏷️ User: {uname_display}\n"
                    f"⭐ Prem: {prem_display}{bio_line}</blockquote>"
                )

                log_text = (
                    f"<blockquote>📥 <b>Saved User to Cloud DB</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{shared_user_id}</code>\n"
                    f"👤 Name: <code>{html.escape(full_name)}</code>\n"
                    f"🏷️ User: {uname_display}\n"
                    f"⭐ Prem: {prem_display}</blockquote>"
                )
                await database.save_user(
                    {
                        "id": shared_user_id,
                        "first_name": first_name,
                        "last_name": last_name,
                        "username": username or None,
                        "is_premium": prem_val,
                        "bio": bio,
                    },
                    log_to_group_text=log_text,
                )

                buttons = []
                c_btn = copy_button("📋 Copy User ID", str(shared_user_id))
                if c_btn:
                    buttons.append([c_btn])
                if username:
                    buttons.append([{"text": "💬 Open Profile", "url": f"https://t.me/{username}", "style": "primary"}])
                buttons.append([config.CLOSE_BUTTON])

                photo_list = shared_obj.get("photo") or []
                if photo_list:
                    photo_id = photo_list[-1].get("file_id")
                    if photo_id:
                        await send_chat_action(chat_id, "upload_photo")
                        photo_payload = {
                            "chat_id": chat_id,
                            "photo": photo_id,
                            "caption": info,
                            "parse_mode": "HTML",
                            "reply_parameters": reply_params(msg_id),
                            "reply_markup": {"inline_keyboard": buttons},
                        }
                        p_res = await tg_api("sendPhoto", photo_payload)
                        if p_res and p_res.get("ok"):
                            if status_msg_id:
                                await delete_message(chat_id, status_msg_id)
                            return

                if status_msg_id:
                    await edit_message_text(
                        chat_id,
                        status_msg_id,
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        info,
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
                "<blockquote>🔎 <b>Fetching chat details...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_chat_id:
                await send_chat_action(chat_id, "typing")
                res = await tg_api("getChat", {"chat_id": shared_chat_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}
                title = chat_info.get("title") or cs.get("title") or "Hidden Chat"
                username = chat_info.get("username") or cs.get("username") or ""
                ctype = chat_info.get("type") or ("Channel" if cs.get("request_id") == 202 else "Group")
                desc = chat_info.get("description") or ""
                desc_line = f"\n📝 Info: <i>{html.escape(desc[:120])}</i>" if desc else ""
                uname_display = f"@{html.escape(username)}" if username else "Private (No Username)"

                info = (
                    f"<blockquote>💬 <b>Shared Chat Info</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{shared_chat_id}</code>\n"
                    f"📛 Title: <code>{html.escape(title)}</code>\n"
                    f"📌 Type: <code>{html.escape(ctype.title())}</code>\n"
                    f"🏷️ Handle: {uname_display}{desc_line}</blockquote>"
                )

                await database.save_user(
                    {
                        "id": shared_chat_id,
                        "first_name": title,
                        "username": username or None,
                        "type": ctype,
                        "bio": desc,
                    }
                )

                buttons = []
                c_btn = copy_button("📋 Copy Chat ID", str(shared_chat_id))
                if c_btn:
                    buttons.append([c_btn])
                if username:
                    buttons.append([{"text": "🔗 Open Chat", "url": f"https://t.me/{username}", "style": "primary"}])
                buttons.append([config.CLOSE_BUTTON])

                photo_list = cs.get("photo") or []
                if photo_list:
                    photo_id = photo_list[-1].get("file_id")
                    if photo_id:
                        await send_chat_action(chat_id, "upload_photo")
                        p_res = await tg_api(
                            "sendPhoto",
                            {
                                "chat_id": chat_id,
                                "photo": photo_id,
                                "caption": info,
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
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        info,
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
                        f"<blockquote>🔀 Hops: <code>{res_u['hops']}</code>\n"
                        f"📡 Status: <code>{res_u['status']}</code>\n"
                        f"🎯 Final URL:\n<code>{html.escape(final_url)}</code></blockquote>"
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
                m_extra = f"\n📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("video"):
                file_obj = msg["video"]
                m_type = "🎬 Video Detected"
                file_type_name = "video"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>"
                    f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("animation"):
                file_obj = msg["animation"]
                m_type = "🎞️ GIF Detected"
                file_type_name = "gif"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Animation')}</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("sticker"):
                file_obj = msg["sticker"]
                m_type = "🎭 Sticker Detected"
                file_type_name = "sticker"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n📦 Set: <code>{html.escape(file_obj.get('set_name') or 'None')}</code>"
                    f"\n😀 Emoji: <code>{html.escape(file_obj.get('emoji') or 'N/A')}</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("document"):
                file_obj = msg["document"]
                m_type = "📄 File Detected"
                file_type_name = "document"
                size_str = format_size(file_obj.get("file_size"))
                mime = html.escape(file_obj.get("mime_type") or "unknown")
                m_extra = (
                    f"\n📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Document')}</code>"
                    f"\n🧩 MIME: <code>{mime}</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("audio"):
                file_obj = msg["audio"]
                m_type = "🎵 Audio Detected"
                file_type_name = "audio"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("voice"):
                file_obj = msg["voice"]
                m_type = "🎤 Voice Detected"
                file_type_name = "voice"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n📊 Size: <code>{size_str}</code>"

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
                f"<blockquote>🆔 File ID: <code>{html.escape(m_id)}</code>\n"
                f"🔑 Unique ID: <code>{html.escape(m_uid)}</code>{m_extra}\n"
                f"🔗 Direct Link: <code>{html.escape(browser_direct_link)}</code></blockquote>\n"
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
            lookup_results = ""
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
                    if res and res.get("ok"):
                        chat = res["result"]
                        asyncio.create_task(database.save_user(chat))
                        c_name = html.escape(chat.get("first_name") or chat.get("title") or target)
                        c_type = html.escape(chat.get("type", "unknown").title())
                        lookup_results += (
                            f"👤 <b>{c_name}</b>\n"
                            f"🆔 ID: <code>{chat['id']}</code>\n"
                            f"📌 Type: <code>{c_type}</code>\n"
                            f"🏷️ User: {html.escape(target)}\n\n"
                        )
                        if chat.get("username"):
                            if chat.get("type") == "private":
                                is_bot = target.endswith("bot")
                                btn_label = (
                                    f"🤖 Start {chat.get('first_name', 'Bot')}"
                                    if is_bot
                                    else f"💬 Message {chat.get('first_name', 'User')}"
                                )
                                inline_buttons.append(
                                    [{"text": btn_label, "url": f"https://t.me/{chat['username']}", "style": "primary"}]
                                )
                            else:
                                btn_label = "📢 Join Channel" if chat.get("type") == "channel" else "👥 Join Group"
                                inline_buttons.append(
                                    [{"text": btn_label, "url": f"https://t.me/{chat['username']}", "style": "primary"}]
                                )
                    else:
                        cached = await database.lookup_user_by_username(target)
                        if cached:
                            c_name = html.escape(
                                f"{cached.get('first_name', '')} {cached.get('last_name', '')}".strip()
                                or cached.get("title")
                                or target
                            )
                            uid = cached.get("id") or cached.get("user_id")
                            prem_val = cached.get("is_premium")
                            prem_str = "✅" if prem_val is True else ("❌" if prem_val is False else "🔒 Bot API Limit")
                            lookup_results += (
                                f"👤 <b>{c_name}</b>\n"
                                f"🆔 ID: <code>{uid}</code>\n"
                                f"⭐ Prem: {prem_str}\n"
                                f"🏷️ User: {html.escape(target)}\n\n"
                            )
                            if cached.get("username"):
                                is_bot = target.endswith("bot")
                                btn_label = (
                                    f"🤖 Start {cached.get('first_name', 'Bot')}"
                                    if is_bot
                                    else f"💬 Message {cached.get('first_name', 'User')}"
                                )
                                inline_buttons.append(
                                    [{"text": btn_label, "url": f"https://t.me/{cached['username']}", "style": "primary"}]
                                )
                        else:
                            failed_targets.append(target)

            if lookup_results:
                final_message += f"<blockquote>🔍 <b>Auto Lookup</b></blockquote>\n<blockquote expandable>{lookup_results.strip()}</blockquote>\n"
            if failed_targets:
                failed_list = ", ".join(f"<code>{html.escape(t)}</code>" for t in failed_targets)
                final_message += (
                    f"<blockquote>⚠️ <b>Restricted / Not Found:</b> {failed_list}\n"
                    f"ℹ️ Telegram Bot API only allows auto-lookup for <b>public channels, groups</b>, or users saved via <b>/user</b>.\n"
                    f"💡 Send <b>/user</b> to save a private user into Cloud DB first.</blockquote>\n"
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
