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
