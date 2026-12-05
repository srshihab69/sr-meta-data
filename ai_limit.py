import datetime
import os

import config
import database

DAILY_AI_LIMIT = int(os.environ.get("AI_DAILY_LIMIT", 30))
DAILY_TTS_LIMIT = int(os.environ.get("TTS_DAILY_LIMIT", 20))

_BD_TZ = datetime.timezone(datetime.timedelta(hours=6))
_usage_cache = {}


def _today_key() -> str:
    return datetime.datetime.now(_BD_TZ).strftime("%Y-%m-%d")


def _is_unlimited(user_id: int) -> bool:
    return bool(config.ADMIN_IDS and int(user_id) in config.ADMIN_IDS)


async def _load_user_usage(user_id: int, date_key: str) -> dict:
    mem_key = f"{date_key}:{user_id}"
    if mem_key in _usage_cache:
        return _usage_cache[mem_key]

    data = {"ai": 0, "tts": 0}
    if database.is_db_enabled():
        fetched = await database.fb_request("GET", f"ai_limits/{date_key}/{database.fb_key(user_id)}")
        if isinstance(fetched, dict):
            data["ai"] = int(fetched.get("ai") or 0)
            data["tts"] = int(fetched.get("tts") or 0)

    if len(_usage_cache) > 5000:
        _usage_cache.clear()
    _usage_cache[mem_key] = data
    return data


async def _save_user_usage(user_id: int, date_key: str, data: dict):
    _usage_cache[f"{date_key}:{user_id}"] = data
    if database.is_db_enabled():
        await database.fb_request("PUT", f"ai_limits/{date_key}/{database.fb_key(user_id)}", data)


async def get_usage(user_id: int) -> dict:
    if _is_unlimited(user_id):
        return {
            "is_admin": True,
            "ai_used": 0,
            "ai_limit": 0,
            "tts_used": 0,
            "tts_limit": 0,
        }
    date_key = _today_key()
    data = await _load_user_usage(user_id, date_key)
    return {
        "is_admin": False,
        "ai_used": data["ai"],
        "ai_limit": DAILY_AI_LIMIT,
        "tts_used": data["tts"],
        "tts_limit": DAILY_TTS_LIMIT,
    }


async def check_and_consume(user_id: int, kind: str) -> tuple:
    if _is_unlimited(user_id):
        return True, 0, 9999

    limit = DAILY_AI_LIMIT if kind == "ai" else DAILY_TTS_LIMIT
    date_key = _today_key()
    data = await _load_user_usage(user_id, date_key)
    used = int(data.get(kind) or 0)

    if used >= limit:
        return False, used, limit

    data[kind] = used + 1
    await _save_user_usage(user_id, date_key, data)
    return True, data[kind], limit
