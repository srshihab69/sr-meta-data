import asyncio
import hmac
import html
import logging
import platform
import time

from aiohttp import web

import config
import database
from downloader import proxy_telegram_file
from handlers import process_update
from telegram_api import close_session, format_uptime, init_session, tg_api

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("nexusmeta")

_polling_task = None
_stats_task = None


async def web_index(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "status": "online",
            "bot": config.BOT_NAME,
            "username": f"@{config.bot_state['username']}" if config.bot_state["username"] else "unknown",
            "db": "firebase_rtdb" if database.is_db_enabled() else "memory",
            "uptime": format_uptime(time.time() - config.bot_stats["start_time"]),
            "python": platform.python_version(),
        }
    )


async def web_media_viewer(request: web.Request) -> web.Response:
    filename = request.match_info.get("filename", "")
    media_data = await database.get_media(filename)

    if not media_data or not media_data.get("fileId"):
        expired_html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Link Expired - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        body {{ font-family: 'Segoe UI', Arial, sans-serif; background: radial-gradient(circle at top, #1e293b, #090d16); color: #fff; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; padding: 15px; box-sizing: border-box; }}
        .container {{ text-align: center; max-width: 500px; width: 100%; background: rgba(30, 41, 59, 0.85); backdrop-filter: blur(12px); padding: 28px; border-radius: 16px; border: 1px solid rgba(255,255,255,0.08); box-shadow: 0 10px 30px rgba(0,0,0,0.5); }}
        p {{ color: #94a3b8; font-size: 15px; line-height: 1.6; }}
    </style>
</head>
<body>
    <div class="container">
        <h3>❌ Link Expired or Not Found</h3>
        <p>This media link has expired or is invalid. Please send the link or media to {config.BOT_NAME} again to generate a fresh link.</p>
    </div>
</body>
</html>"""
        return web.Response(text=expired_html, status=404, content_type="text/html")

    file_type = media_data.get("fileType", "file")
    safe_file = html.escape(filename, quote=True)
    stream_url = f"/dl/{safe_file}"
    download_url = f"/dl/{safe_file}?download=1"
    file_size = html.escape(media_data.get("size", "N/A"))

    if file_type in ("photo", "sticker", "gif"):
        media_html = f'<img src="{stream_url}" alt="Media Viewer" style="max-width: 100%; max-height: 60vh; border-radius: 10px; object-fit: contain;" />'
    elif file_type == "video":
        media_html = f'<video src="{stream_url}" controls autoplay playsinline style="max-width: 100%; max-height: 60vh; border-radius: 10px; outline: none;"></video>'
    elif file_type in ("audio", "voice"):
        media_html = f'<audio src="{stream_url}" controls autoplay style="width: 100%; margin: 20px 0;"></audio>'
    else:
        media_html = '<p style="color: #94a3b8;">Document or file ready for download.</p>'

    viewer_html = f"""<!DOCTYPE html>
<html>
<head>
    <title>View Media - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: radial-gradient(circle at top, #1e293b, #090d16); color: #fff; display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 15px; box-sizing: border-box; }}
        .container {{ text-align: center; max-width: 560px; width: 100%; background: rgba(30, 41, 59, 0.85); backdrop-filter: blur(12px); padding: 24px; border-radius: 18px; border: 1px solid rgba(255,255,255,0.08); box-shadow: 0 12px 35px rgba(0,0,0,0.6); }}
        .badge {{ display: inline-block; background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.35); padding: 4px 12px; border-radius: 999px; font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.6px; margin-bottom: 10px; }}
        .media-box {{ margin: 15px 0; display: flex; justify-content: center; align-items: center; background: #090d16; border-radius: 12px; padding: 12px; min-height: 200px; border: 1px solid rgba(255,255,255,0.05); }}
        .download-btn {{ display: inline-block; background: linear-gradient(135deg, #38bdf8, #0284c7); color: #fff; padding: 12px 26px; font-size: 15px; font-weight: bold; text-decoration: none; border-radius: 10px; margin-top: 12px; transition: transform 0.15s, opacity 0.15s; box-shadow: 0 4px 15px rgba(56, 189, 248, 0.35); }}
        .download-btn:hover {{ transform: translateY(-1px); opacity: 0.95; }}
        .footer {{ margin-top: 16px; font-size: 12px; color: #64748b; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="badge">{html.escape(file_type)} • {file_size}</div>
        <h3 style="margin: 4px 0 8px 0; color: #f8fafc;">✨ Media Viewer</h3>
        <div class="media-box">
            {media_html}
        </div>
        <a href="{download_url}" class="download-btn" download>📥 Download File</a>
        <div class="footer">Powered by {config.BOT_NAME}</div>
    </div>
</body>
</html>"""
    return web.Response(text=viewer_html, status=200, content_type="text/html")


async def web_media_proxy(request: web.Request) -> web.StreamResponse:
    filename = request.match_info.get("filename", "")
    media_data = await database.get_media(filename)
    return await proxy_telegram_file(request, filename, media_data)


async def web_webhook(request: web.Request) -> web.Response:
    if config.WEBHOOK_SECRET:
        req_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(req_secret, config.WEBHOOK_SECRET):
            return web.Response(text="Forbidden", status=403)

    try:
        update = await request.json()
        host_url = (
            config.RENDER_EXTERNAL_URL
            or config.APP_URL
            or f"{request.scheme}://{request.host}"
        ).rstrip("/")
        asyncio.create_task(process_update(update, host_url))
    except Exception as exc:
        logger.warning("Webhook parse error: %s", config.redact_secret(str(exc)))
    return web.Response(text="OK", status=200)


async def polling_loop():
    offset = 0
    host_url = (
        config.RENDER_EXTERNAL_URL
        or config.APP_URL
        or f"http://localhost:{config.PORT}"
    ).rstrip("/")
    while True:
        try:
            res = await tg_api("getUpdates", {"offset": offset, "timeout": 25})
            if res and res.get("ok"):
                for update in res.get("result", []):
                    offset = update["update_id"] + 1
                    asyncio.create_task(process_update(update, host_url))
            else:
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Polling error: %s", config.redact_secret(str(exc)))
            await asyncio.sleep(3)


async def periodic_stats_sync():
    while True:
        try:
            await asyncio.sleep(60)
            await database.sync_stats()
        except asyncio.CancelledError:
            break
        except Exception:
            continue


async def on_startup(app: web.Application):
    global _polling_task, _stats_task
    await init_session()
    await database.load_initial_state()
    _stats_task = asyncio.create_task(periodic_stats_sync())

    if not config.BOT_TOKEN:
        logger.error("BOT_TOKEN environment variable is missing")
        return

    me = await tg_api("getMe")
    if me and me.get("ok") and me["result"].get("username"):
        config.bot_state["username"] = me["result"]["username"]
        logger.info("%s loaded: @%s", config.BOT_NAME, config.bot_state["username"])

    cmd_res = await tg_api("setMyCommands", {"commands": config.BOT_COMMANDS})
    if cmd_res and cmd_res.get("ok"):
        await tg_api("setChatMenuButton", {"menu_button": {"type": "commands"}})
        logger.info("Bot commands menu registered (%d commands)", len(config.BOT_COMMANDS))

    if config.USE_POLLING:
        await tg_api("deleteWebhook", {"drop_pending_updates": False})
        _polling_task = asyncio.create_task(polling_loop())
        logger.info("Running in polling mode")
    else:
        base_url = (config.RENDER_EXTERNAL_URL or config.APP_URL).rstrip("/")
        if base_url:
            hook_payload = {
                "url": f"{base_url}/api/webhook",
                "drop_pending_updates": False,
            }
            if config.WEBHOOK_SECRET:
                hook_payload["secret_token"] = config.WEBHOOK_SECRET
            hook_res = await tg_api("setWebhook", hook_payload)
            if hook_res and hook_res.get("ok"):
                logger.info("Webhook registered at %s/api/webhook", base_url)
            else:
                logger.warning("Webhook registration failed")


async def on_cleanup(app: web.Application):
    if _polling_task:
        _polling_task.cancel()
        try:
            await _polling_task
        except asyncio.CancelledError:
            pass
    if _stats_task:
        _stats_task.cancel()
        try:
            await _stats_task
        except asyncio.CancelledError:
            pass
    await database.sync_stats()
    await close_session()


def create_app() -> web.Application:
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", web_index)
    app.router.add_get("/sr/{filename}", web_media_viewer)
    app.router.add_get("/dl/{filename}", web_media_proxy)
    app.router.add_post("/api/webhook", web_webhook)
    return app


if __name__ == "__main__":
    logger.info("%s Active on Port %s", config.BOT_NAME, config.PORT)
    web.run_app(create_app(), host="0.0.0.0", port=config.PORT)
