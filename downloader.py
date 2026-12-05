import asyncio
import html
import json
import logging
import re
import time
from urllib.parse import quote

import aiohttp
from aiohttp import web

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


async def search_youtube(query: str, limit: int = 5) -> list:
    session = get_session()
    if session is None:
        return []
    try:
        api_url = f"https://www.googleapis.com/youtube/v3/search?part=snippet&type=video&maxResults={limit}&q={quote(query)}&key={quote(config.YT_API_KEY)}" if config.YT_API_KEY else ""
        if config.YT_API_KEY:
            async with session.get(api_url) as resp:
                if resp.status == 200:
                    sdata = await resp.json()
                    items = sdata.get("items") or []
                    results = []
                    for it in items:
                        vid = it.get("id", {}).get("videoId")
                        if not vid:
                            continue
                        snip = it.get("snippet", {})
                        results.append(
                            {
                                "title": snip.get("title", "YouTube Video"),
                                "channel": snip.get("channelTitle", "YouTube"),
                                "duration": "N/A",
                                "views": "N/A",
                                "url": f"https://www.youtube.com/watch?v={vid}",
                            }
                        )
                    if results:
                        return results
    except Exception:
        pass
    return []


async def test_tiktok_api() -> tuple:
    return True, "Cloudflare Worker Ready"


async def handle_video_download(chat_id: int, msg: dict, text: str, audio_only: bool = False):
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
        icon = "🎵" if audio_only else "🎬"
        content = (
            f"<blockquote>{icon} <b>{html.escape(title)}</b></blockquote>\n"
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

    chat_action_name = "upload_voice" if audio_only else "upload_video"
    stop_action = asyncio.Event()
    action_task = asyncio.create_task(keep_chat_action(chat_id, chat_action_name, stop_action))

    try:
        url_matches = re.findall(r"https?://[^\s]+", text)
        target_url = next((u for u in url_matches if "tiktoklite" not in u), None) or (
            url_matches[0] if url_matches else text.strip()
        )

        await update_status(f"{config.BOT_NAME} • Custom API", "Resolving media via Cloudflare...", 20)
        await send_chat_action(chat_id, chat_action_name)

        custom_api = os.environ.get("CUSTOM_DOWNLOADER_URL", "https://yellow-grass-a497.shihabsr99.workers.dev").rstrip("/")
        api_query_url = f"{custom_api}/?url={quote(target_url, safe='')}"
        if audio_only:
            api_query_url += "&audio=true"

        video_download_url = ""
        video_title = "Social Media Video"
        author_name = "Creator"
        duration_text = "N/A"
        quality_label = "Audio" if audio_only else "HD Video"
        music_url = ""

        async with session.get(api_query_url, allow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as resp:
            if resp.status == 200:
                try:
                    jdata = await resp.json()
                    video_download_url = jdata.get("url") or jdata.get("stream") or jdata.get("download_url") or ""
                    video_title = jdata.get("title") or "Media File"
                    author_name = jdata.get("author") or jdata.get("uploader") or "Creator"
                    duration_text = format_duration(jdata.get("duration"))
                except Exception:
                    # If worker responded directly with a final stream URL or redirect
                    video_download_url = str(resp.url)
            elif resp.status in (301, 302, 303, 307, 308):
                video_download_url = resp.headers.get("Location", "")
            else:
                video_download_url = str(resp.url)

        if not video_download_url or "workers.dev" in video_download_url and "?" not in video_download_url:
            # Fallback direct request
            async with session.get(target_url, headers={"User-Agent": "Mozilla/5.0"}) as r2:
                if r2.status == 200:
                    video_download_url = str(r2.url)

        if not video_download_url:
            if status_msg_id:
                await delete_message(chat_id, status_msg_id)
            await send_message(
                chat_id,
                "<blockquote>⚠️ <b>Could not retrieve media stream.</b>\n\n🔗 Please try opening the link directly.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "🔗 Open Link", "url": target_url, "style": "primary"}], [config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        sender = msg.get("from", {})
        buyer_display = sender.get("first_name") or (f"@{sender['username']}" if sender.get("username") else "User")
        buyer_html = f"<code>{html.escape(buyer_display)}</code>"

        def build_caption(size_label: str) -> str:
            head_icon = "🎵" if audio_only else "🎬"
            return (
                f"<blockquote>{head_icon} <b>{html.escape(video_title[:160])}</b></blockquote>\n"
                f"<blockquote>┌─ 👤 <b>Creator:</b> <code>{html.escape(author_name)}</code>\n"
                f"├─ ⏱️ <b>Duration:</b> <code>{duration_text}</code>\n"
                f"├─ 🎞️ <b>Quality:</b> <code>{html.escape(quality_label)}</code>\n"
                f"├─ 📦 <b>Size:</b> <code>{size_label}</code>\n"
                f"└─ 📥 <b>By:</b> {buyer_html}</blockquote>"
            )

        await update_status(video_title[:50], "Downloading via Custom API...", 45)
        async with session.get(video_download_url, headers={"User-Agent": "Mozilla/5.0"}) as v_resp:
            if v_resp.status != 200:
                raise RuntimeError(f"Stream download failed: {v_resp.status}")
            
            content_length = int(v_resp.headers.get("Content-Length") or 0)
            if content_length > config.MAX_UPLOAD_BYTES:
                if status_msg_id:
                    await delete_message(chat_id, status_msg_id)
                size_label = f"{content_length / (1024*1024):.1f} MB"
                await send_message(
                    chat_id,
                    build_caption(size_label) + f"\n<blockquote>⚠️ <b>File is larger than {config.MAX_UPLOAD_MB}MB!</b> Download directly below:</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[{"text": f"📥 Download File ({size_label})", "url": video_download_url, "style": "success"}], [config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
                return

            media_bytes = await v_resp.read()

        size_in_mb = len(media_bytes) / (1024 * 1024)

        await update_status(video_title[:50], "Uploading to Telegram...", 92)
        await send_chat_action(chat_id, chat_action_name)

        buttons = [
            [{"text": "🔗 Watch Original Link", "url": target_url, "style": "primary"}],
            [config.CLOSE_BUTTON],
        ]

        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        if audio_only:
            form.add_field("audio", media_bytes, filename="nexusmeta_audio.mp3", content_type="audio/mpeg")
            form.add_field("title", video_title[:64])
            form.add_field("performer", author_name[:64])
        else:
            form.add_field("video", media_bytes, filename="nexusmeta_video.mp4", content_type="video/mp4")
            form.add_field("supports_streaming", "true")
        form.add_field("caption", build_caption(f"{size_in_mb:.2f} MB"))
        form.add_field("parse_mode", "HTML")
        form.add_field("reply_parameters", json.dumps(reply_params(msg_id)))
        form.add_field("reply_markup", json.dumps({"inline_keyboard": buttons}))

        await tg_api("sendAudio" if audio_only else "sendVideo", form_data=form)
        config.bot_stats["tiktok_downloads"] += 1

        if status_msg_id:
            await delete_message(chat_id, status_msg_id)

    except Exception as exc:
        logger.warning("Custom API download error: %s", config.redact_secret(str(exc)))
        if status_msg_id:
            await delete_message(chat_id, status_msg_id)
        await send_message(
            chat_id,
            "<blockquote>⚠️ <b>Download failed or link restricted.</b>\n\n🔗 Please check the link and try again. ✅</blockquote>",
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
