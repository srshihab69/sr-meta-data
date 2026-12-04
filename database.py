import logging
import re
import time
from urllib.parse import quote

import config
from telegram_api import get_session, send_message

logger = logging.getLogger("nexusmeta")


def fb_key(raw: str) -> str:
    return re.sub(r"[.$#\[\]/]", "_", str(raw))


def fb_url(path: str) -> str:
    base = f"{config.FIREBASE_DB_URL}/{path.lstrip('/')}.json"
    if config.FIREBASE_DB_SECRET:
        return f"{base}?auth={quote(config.FIREBASE_DB_SECRET, safe='')}"
    return base


def is_db_enabled() -> bool:
    return bool(config.FIREBASE_DB_URL)


async def fb_request(method: str, path: str, data=None):
    session = get_session()
    if not is_db_enabled() or session is None:
        return None
    try:
        async with session.request(method, fb_url(path), json=data) as resp:
            if resp.status in (200, 201, 204):
                if resp.content_length == 0:
                    return None
                return await resp.json()
            logger.warning("Firebase %s %s status %s", method, path, resp.status)
    except Exception as exc:
        logger.warning("Firebase %s error: %s", method, config.redact_secret(str(exc)))
    return None


def cache_user_memory(user_obj: dict):
    if not user_obj:
        return
    uid = user_obj.get("id") or user_obj.get("user_id")
    if uid:
        try:
            uid_int = int(uid)
        except Exception:
            return
        config.active_users.add(uid_int)
        existing = config.user_id_cache.get(uid_int, {})
        merged = {**existing, **{k: v for k, v in user_obj.items() if v is not None}}
        if len(config.user_id_cache) >= 10000 and uid_int not in config.user_id_cache:
            config.user_id_cache.pop(next(iter(config.user_id_cache)))
        config.user_id_cache[uid_int] = merged
        uname = merged.get("username")
        if uname:
            key = f"@{uname.lower()}"
            if len(config.username_cache) >= 10000 and key not in config.username_cache:
                config.username_cache.pop(next(iter(config.username_cache)))
            config.username_cache[key] = merged
    elif user_obj.get("username"):
        key = f"@{user_obj['username'].lower()}"
        config.username_cache[key] = user_obj


async def save_user(user_obj: dict, log_to_group_text: str = ""):
    if not user_obj:
        return
    cache_user_memory(user_obj)
    uid = user_obj.get("id") or user_obj.get("user_id")
    if uid and is_db_enabled():
        payload = {
            "id": int(uid),
            "first_name": user_obj.get("first_name", ""),
            "last_name": user_obj.get("last_name", ""),
            "username": user_obj.get("username", ""),
            "is_premium": user_obj.get("is_premium"),
            "is_bot": user_obj.get("is_bot"),
            "bio": user_obj.get("bio", ""),
            "type": user_obj.get("type", "private"),
            "updated_at": int(time.time()),
        }
        clean_payload = {k: v for k, v in payload.items() if v is not None and v != ""}
        await fb_request("PATCH", f"users/{fb_key(uid)}", clean_payload)
        if user_obj.get("username"):
            uname_clean = fb_key(user_obj["username"].lower())
            await fb_request("PUT", f"usernames/{uname_clean}", int(uid))

    if log_to_group_text and config.LOG_GROUP_ID:
        try:
            group_id = int(config.LOG_GROUP_ID) if config.LOG_GROUP_ID.lstrip("-").isdigit() else config.LOG_GROUP_ID
            await send_message(group_id, log_to_group_text, parse_mode="HTML")
        except Exception:
            pass


async def lookup_user_by_username(target: str) -> dict:
    key = target.lower() if target.startswith("@") else f"@{target.lower()}"
    if key in config.username_cache:
        return config.username_cache[key]
    if not is_db_enabled():
        return None
    uname_clean = fb_key(key.lstrip("@"))
    uid = await fb_request("GET", f"usernames/{uname_clean}")
    if uid:
        data = await fb_request("GET", f"users/{fb_key(uid)}")
        if isinstance(data, dict):
            cache_user_memory(data)
            return data
    return None


async def lookup_user_by_id(uid: int) -> dict:
    if uid in config.user_id_cache:
        return config.user_id_cache[uid]
    if not is_db_enabled():
        return None
    data = await fb_request("GET", f"users/{fb_key(uid)}")
    if isinstance(data, dict):
        cache_user_memory(data)
        return data
    return None


async def save_media(key: str, media_obj: dict):
    config.media_store[key] = media_obj
    if is_db_enabled():
        user = media_obj.get("user") or {}
        compact_user = {
            "id": user.get("id"),
            "first_name": user.get("first_name", ""),
            "username": user.get("username", ""),
        }
        db_obj = {
            "type": media_obj.get("type", "media"),
            "filePath": media_obj.get("filePath", ""),
            "fileId": media_obj.get("fileId", ""),
            "fileType": media_obj.get("fileType", "file"),
            "size": media_obj.get("size", "N/A"),
            "user": compact_user,
            "created_at": int(time.time()),
        }
        await fb_request("PUT", f"media/{fb_key(key)}", db_obj)


async def get_media(key: str) -> dict:
    item = config.media_store.get(key)
    if item:
        return item
    if not is_db_enabled():
        return None
    data = await fb_request("GET", f"media/{fb_key(key)}")
    if isinstance(data, dict) and data.get("fileId"):
        config.media_store[key] = data
        return data
    return None


async def sync_stats():
    if not is_db_enabled():
        return
    await fb_request(
        "PATCH",
        "stats/counters",
        {
            "requests": config.bot_stats["requests"],
            "tiktok_downloads": config.bot_stats["tiktok_downloads"],
            "media_generated": config.bot_stats["media_generated"],
            "updated_at": int(time.time()),
        },
    )


async def load_initial_state():
    if not is_db_enabled():
        logger.info("FIREBASE_DB_URL not set; running with in-memory storage")
        return

    users_data = await fb_request("GET", "users")
    if isinstance(users_data, dict):
        for _, u_obj in users_data.items():
            if isinstance(u_obj, dict):
                cache_user_memory(u_obj)
        logger.info("Loaded %d users from Firebase RTDB", len(config.active_users))

    stats_data = await fb_request("GET", "stats/counters")
    if isinstance(stats_data, dict):
        config.bot_stats["requests"] = max(config.bot_stats["requests"], int(stats_data.get("requests", 0)))
        config.bot_stats["tiktok_downloads"] = max(
            config.bot_stats["tiktok_downloads"], int(stats_data.get("tiktok_downloads", 0))
        )
        config.bot_stats["media_generated"] = max(
            config.bot_stats["media_generated"], int(stats_data.get("media_generated", 0))
        )
