import asyncio
import hashlib
import hmac
import html
import re
import time
from urllib.parse import quote

from aiohttp import web

import config
import database
from telegram_api import (
    answer_callback_query,
    delete_message,
    edit_message_text,
    handle_media_payload,
    send_message,
    tg_api,
)

vault_cache = {}
vault_locks = {}
pending_inputs = {}
pending_pw_unlock = {}


def _get_lock(vault_id: str) -> asyncio.Lock:
    if vault_id not in vault_locks:
        vault_locks[vault_id] = asyncio.Lock()
    return vault_locks[vault_id]


def _secret_bytes() -> bytes:
    raw = config.WEBHOOK_SECRET or config.BOT_TOKEN or "nexusmeta-vault-secret"
    return raw.encode("utf-8")


def _hash_password(vault_id: str, password: str) -> str:
    return hashlib.sha256(f"{vault_id}:{password}".encode("utf-8")).hexdigest()


def _sign_value(payload: str) -> str:
    sig = hmac.new(_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{payload}.{sig}"


def _verify_signed(token: str) -> str:
    if not token or "." not in token:
        return ""
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    if hmac.compare_digest(sig, expected):
        return payload
    return ""


def make_stream_token(filename: str, vault_id: str, ttl: int = 900) -> str:
    exp = int(time.time()) + ttl
    return _sign_value(f"{filename}|{vault_id}|{exp}")


def verify_stream_token(token: str, filename: str, vault_id: str) -> bool:
    payload = _verify_signed(token)
    if not payload:
        return False
    parts = payload.split("|")
    if len(parts) != 3:
        return False
    fn, vid, exp_str = parts
    if fn != filename or vid != vault_id:
        return False
    try:
        return int(exp_str) >= int(time.time())
    except Exception:
        return False


def _make_cookie_token(kind: str, vault_id: str, ttl: int = 900) -> str:
    exp = int(time.time()) + ttl
    return _sign_value(f"{kind}|{vault_id}|{exp}")


def _verify_cookie_token(token: str, kind: str, vault_id: str) -> bool:
    payload = _verify_signed(token)
    if not payload:
        return False
    parts = payload.split("|")
    if len(parts) != 3:
        return False
    k, vid, exp_str = parts
    if k != kind or vid != vault_id:
        return False
    try:
        return int(exp_str) >= int(time.time())
    except Exception:
        return False


def parse_duration(raw: str) -> int:
    text = (raw or "").strip().lower()
    m = re.match(r"^(\d+)\s*([smhdw]?)$", text)
    if not m:
        return 0
    val = int(m.group(1))
    unit = m.group(2) or "m"
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    secs = val * mult
    if secs < 10:
        return 0
    return min(secs, 365 * 86400)


def format_remaining(expires_at: int) -> str:
    if not expires_at:
        return "♾️ Permanent"
    rem = int(expires_at) - int(time.time())
    if rem <= 0:
        return "⌛ Expired"
    days, r = divmod(rem, 86400)
    hours, r = divmod(r, 3600)
    mins, secs = divmod(r, 60)
    if days > 0:
        return f"{days}d {hours}h left"
    if hours > 0:
        return f"{hours}h {mins}m left"
    if mins > 0:
        return f"{mins}m {secs}s left"
    return f"{secs}s left"


def _normalize_rule(rule: dict) -> dict:
    vu = rule.get("viewed_users")
    if not isinstance(vu, dict):
        rule["viewed_users"] = {}
    rule["owner_id"] = int(rule.get("owner_id") or 0)
    rule["expires_at"] = int(rule.get("expires_at") or 0)
    rule["max_views"] = int(rule.get("max_views") or 0)
    rule["view_count"] = int(rule.get("view_count") or 0)
    rule["allowed_user_id"] = int(rule.get("allowed_user_id") or 0)
    rule["revoked"] = bool(rule.get("revoked", False))
    rule["access_mode"] = rule.get("access_mode") or "public"
    rule["password_hash"] = rule.get("password_hash") or ""
    rule["allowed_username"] = rule.get("allowed_username") or ""
    return rule


async def register_media_vault(vault_id: str, browser_key: str, share_key: str, owner_id: int, file_type: str):
    rule = _normalize_rule(
        {
            "vault_id": vault_id,
            "browser_key": browser_key,
            "share_key": share_key,
            "owner_id": owner_id or 0,
            "file_type": file_type or "file",
            "password_hash": "",
            "expires_at": 0,
            "max_views": 0,
            "view_count": 0,
            "viewed_users": {},
            "access_mode": "public",
            "allowed_user_id": 0,
            "allowed_username": "",
            "revoked": False,
            "created_at": int(time.time()),
        }
    )
    vault_cache[vault_id] = rule
    if database.is_db_enabled():
        await database.fb_request("PUT", f"vault/{database.fb_key(vault_id)}", rule)
    return rule


async def get_vault(vault_id: str, media_data: dict = None) -> dict:
    if not vault_id:
        return None
    if vault_id in vault_cache:
        return _normalize_rule(vault_cache[vault_id])
    if database.is_db_enabled():
        fetched = await database.fb_request("GET", f"vault/{database.fb_key(vault_id)}")
        if isinstance(fetched, dict):
            rule = _normalize_rule(fetched)
            vault_cache[vault_id] = rule
            return rule
    if media_data:
        owner_id = (media_data.get("user") or {}).get("id") or 0
        b_key = media_data.get("browserKey") or (vault_id if vault_id.startswith("sr-") else "")
        s_key = media_data.get("shareKey") or (vault_id if vault_id.startswith("srmeta_") else vault_id)
        return await register_media_vault(vault_id, b_key, s_key, owner_id, media_data.get("fileType", "file"))
    return None


async def save_vault(rule: dict):
    _normalize_rule(rule)
    vault_cache[rule["vault_id"]] = rule
    if database.is_db_enabled():
        await database.fb_request("PUT", f"vault/{database.fb_key(rule['vault_id'])}", rule)


async def revoke_vault(rule: dict):
    rule["revoked"] = True
    await save_vault(rule)
    keys_to_del = {k for k in (rule.get("vault_id"), rule.get("browser_key"), rule.get("share_key")) if k}
    for k in keys_to_del:
        config.media_store.pop(k, None)
        if database.is_db_enabled():
            await database.fb_request("DELETE", f"media/{database.fb_key(k)}")


async def resolve_media_and_vault(key: str):
    if not key:
        return None, None
    media_data = await database.get_media(key)
    vault_id = (media_data.get("vaultId") if media_data else None) or key
    rule = await get_vault(vault_id, media_data)
    if not media_data and rule:
        for alt in (rule.get("share_key"), rule.get("browser_key")):
            if alt and alt != key:
                media_data = await database.get_media(alt)
                if media_data:
                    break
    return media_data, rule


async def is_media_restricted(key: str, media_item: dict = None) -> bool:
    vault_id = (media_item.get("vaultId") if media_item else None) or key
    rule = await get_vault(vault_id, media_item)
    if not rule:
        return False
    if rule["revoked"]:
        return True
    if rule["password_hash"]:
        return True
    if rule["expires_at"] > 0:
        return True
    if rule["max_views"] > 0:
        return True
    if rule["access_mode"] != "public":
        return True
    return False


def _is_owner(rule: dict, user_id: int) -> bool:
    if not rule or not user_id:
        return False
    if rule.get("owner_id") and int(rule["owner_id"]) == int(user_id):
        return True
    if config.ADMIN_IDS and int(user_id) in config.ADMIN_IDS:
        return True
    return False


def _panel_text(rule: dict, host_url: str = "") -> str:
    vid = rule["vault_id"]
    ftype = str(rule.get("file_type") or "file").title()
    pw_status = "🔒 Protected" if rule["password_hash"] else "🔓 Off"
    exp_status = format_remaining(rule["expires_at"])
    if rule["max_views"] > 0:
        view_status = f"{rule['view_count']} / {rule['max_views']}"
    else:
        view_status = f"{rule['view_count']} / ♾️"

    mode = rule["access_mode"]
    if mode == "only_me":
        acc_status = "👤 Personal (Only Me)"
    elif mode == "specific":
        lbl = f"@{rule['allowed_username']}" if rule["allowed_username"] else str(rule["allowed_user_id"])
        acc_status = f"🎯 Specific ({lbl})"
    else:
        acc_status = "🌍 Public"

    if rule["revoked"]:
        status_str = "🔴 Removed"
    elif rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        status_str = "🟡 Expired"
    elif rule["max_views"] > 0 and rule["view_count"] >= rule["max_views"]:
        status_str = "🟡 Limit Reached"
    else:
        status_str = "🟢 Active"

    links_block = ""
    b_key = rule.get("browser_key")
    s_key = rule.get("share_key")
    bot_u = config.bot_state.get("username") or ""
    lines = []
    if host_url and b_key:
        lines.append(f"🌐 Direct: <code>{html.escape(host_url)}/sr/{html.escape(b_key)}</code>")
    if bot_u and s_key:
        lines.append(f"🤖 Bot: <code>https://t.me/{html.escape(bot_u)}?start={html.escape(s_key)}</code>")
    if lines:
        links_block = "\n<blockquote>" + "\n".join(lines) + "</blockquote>"

    return (
        f"<blockquote>🔐 <b>Vault Link Controls</b></blockquote>\n"
        f"<blockquote>┌─ 📁 Type: <code>{html.escape(ftype)}</code>\n"
        f"├─ 🔑 Password: <code>{pw_status}</code>\n"
        f"├─ ⏳ Expiry: <code>{html.escape(exp_status)}</code>\n"
        f"├─ 👁️ Views: <code>{view_status}</code>\n"
        f"├─ 👤 Access: <code>{html.escape(acc_status)}</code>\n"
        f"└─ 📡 Status: <code>{status_str}</code></blockquote>"
        f"{links_block}"
    )


def _panel_markup(rule: dict) -> dict:
    vid = rule["vault_id"]
    if rule["password_hash"]:
        pw_row = [
            {"text": "🔑 Change Password", "callback_data": f"vault_pw_ask:{vid}", "style": "primary"},
            {"text": "🔓 Remove Pass", "callback_data": f"vault_pw_del:{vid}", "style": "danger"},
        ]
    else:
        pw_row = [
            {"text": "🔑 Set Password", "callback_data": f"vault_pw_ask:{vid}", "style": "primary"},
        ]

    acc_style = "success" if rule["access_mode"] == "public" else "primary"
    return {
        "inline_keyboard": [
            pw_row,
            [
                {"text": "⏳ Expiry Time", "callback_data": f"vault_exp_menu:{vid}", "style": "primary"},
                {"text": "👁️ View Limit", "callback_data": f"vault_view_menu:{vid}", "style": "primary"},
            ],
            [
                {"text": "👤 Access Mode", "callback_data": f"vault_acc_menu:{vid}", "style": acc_style},
                {"text": "👁️ Preview Media", "callback_data": f"vault_preview:{vid}", "style": "success"},
            ],
            [
                {"text": "🗑️ Remove Link", "callback_data": f"vault_rev_ask:{vid}", "style": "danger"},
                config.CLOSE_BUTTON,
            ],
        ]
    }


def _expiry_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "⏱️ 1 Hour", "callback_data": f"vault_exp_set:{vid}:3600", "style": "primary"},
                {"text": "⏱️ 6 Hours", "callback_data": f"vault_exp_set:{vid}:21600", "style": "primary"},
            ],
            [
                {"text": "📅 24 Hours", "callback_data": f"vault_exp_set:{vid}:86400", "style": "primary"},
                {"text": "📅 7 Days", "callback_data": f"vault_exp_set:{vid}:604800", "style": "primary"},
            ],
            [
                {"text": "✏️ Custom Time", "callback_data": f"vault_exp_ask:{vid}", "style": "success"},
                {"text": "♾️ Permanent", "callback_data": f"vault_exp_set:{vid}:0", "style": "success"},
            ],
            [
                {"text": "🔙 Back", "callback_data": f"vault_menu:{vid}", "style": "danger"},
            ],
        ]
    }


def _view_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🔥 1-Time View", "callback_data": f"vault_view_set:{vid}:1", "style": "danger"},
                {"text": "👁️ 5 Views", "callback_data": f"vault_view_set:{vid}:5", "style": "primary"},
            ],
            [
                {"text": "👁️ 10 Views", "callback_data": f"vault_view_set:{vid}:10", "style": "primary"},
                {"text": "👁️ 25 Views", "callback_data": f"vault_view_set:{vid}:25", "style": "primary"},
            ],
            [
                {"text": "✏️ Custom Limit", "callback_data": f"vault_view_ask:{vid}", "style": "success"},
                {"text": "♾️ Unlimited", "callback_data": f"vault_view_set:{vid}:0", "style": "success"},
            ],
            [
                {"text": "🔄 Reset Views", "callback_data": f"vault_view_rst:{vid}", "style": "danger"},
                {"text": "🔙 Back", "callback_data": f"vault_menu:{vid}", "style": "primary"},
            ],
        ]
    }


def _access_markup(vid: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🌍 Public", "callback_data": f"vault_acc_set:{vid}:public", "style": "success"},
                {"text": "👤 Only Me", "callback_data": f"vault_acc_set:{vid}:only_me", "style": "primary"},
            ],
            [
                {"text": "🎯 Specific User (@ / ID)", "callback_data": f"vault_acc_ask:{vid}", "style": "primary"},
            ],
            [
                {"text": "🔙 Back", "callback_data": f"vault_menu:{vid}", "style": "danger"},
            ],
        ]
    }


async def open_owner_panel(chat_id: int, reply_to_msg_id: int, rule: dict, host_url: str):
    await send_message(
        chat_id,
        _panel_text(rule, host_url),
        parse_mode="HTML",
        reply_markup=_panel_markup(rule),
        reply_to_message_id=reply_to_msg_id,
    )


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str, host_url: str) -> bool:
    if not data.startswith("vault_"):
        return False

    if data == "vault_guest_cancel":
        pending_pw_unlock.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Cancelled", show_alert=False)
        await delete_message(chat_id, msg_id)
        return True

    parts = data.split(":", 2)
    action = parts[0]
    vid = parts[1] if len(parts) > 1 else ""
    extra = parts[2] if len(parts) > 2 else ""

    _, rule = await resolve_media_and_vault(vid)
    if not rule:
        await answer_callback_query(cq["id"], "❌ Link not found or removed.", show_alert=True)
        return True

    if not _is_owner(rule, user_id):
        await answer_callback_query(cq["id"], "🔒 Only the link creator can change settings!", show_alert=True)
        return True

    if rule["revoked"] and action != "vault_menu":
        await answer_callback_query(cq["id"], "🗑️ This link has already been removed.", show_alert=True)
        return True

    if action == "vault_cancel_in":
        pending_inputs.pop(user_id, None)
        await answer_callback_query(cq["id"], "Cancelled", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_menu":
        pending_inputs.pop(user_id, None)
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_pw_ask":
        pending_inputs[user_id] = {"action": "set_pw", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🔑 <b>Set Link Password</b></blockquote>\n<blockquote>Send the password you want to set in chat now:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_pw_del":
        rule["password_hash"] = ""
        await save_vault(rule)
        await answer_callback_query(cq["id"], "🔓 Password removed!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_exp_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>⏳ <b>Link Expiry Settings</b></blockquote>\n<blockquote>Current: <code>{html.escape(format_remaining(rule['expires_at']))}</code></blockquote>",
            parse_mode="HTML",
            reply_markup=_expiry_markup(vid),
        )
        return True

    if action == "vault_exp_set":
        secs = int(extra) if extra.isdigit() else 0
        rule["expires_at"] = (int(time.time()) + secs) if secs > 0 else 0
        await save_vault(rule)
        await answer_callback_query(cq["id"], "✅ Expiry updated!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_exp_ask":
        pending_inputs[user_id] = {"action": "set_exp", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>✏️ <b>Custom Expiry Time</b></blockquote>\n<blockquote>Send duration such as <code>15m</code>, <code>2h</code>, <code>3d</code>, or <code>30s</code>:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_view_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        lim = str(rule["max_views"]) if rule["max_views"] > 0 else "♾️ Unlimited"
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>👁️ <b>View Limit Settings</b></blockquote>\n<blockquote>Used: <code>{rule['view_count']}</code> • Limit: <code>{lim}</code></blockquote>",
            parse_mode="HTML",
            reply_markup=_view_markup(vid),
        )
        return True

    if action == "vault_view_set":
        limit_val = int(extra) if extra.isdigit() else 0
        rule["max_views"] = limit_val
        await save_vault(rule)
        await answer_callback_query(cq["id"], "✅ View limit updated!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_view_rst":
        rule["view_count"] = 0
        rule["viewed_users"] = {}
        await save_vault(rule)
        await answer_callback_query(cq["id"], "🔄 View counter reset to 0!", show_alert=False)
        await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_view_ask":
        pending_inputs[user_id] = {"action": "set_view", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>✏️ <b>Custom View Limit</b></blockquote>\n<blockquote>Send how many times/people can view this link (e.g. <code>1</code>, <code>10</code>, <code>50</code>):</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_acc_menu":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>👤 <b>Access Control</b></blockquote>\n<blockquote>Choose who is allowed to open this link:</blockquote>",
            parse_mode="HTML",
            reply_markup=_access_markup(vid),
        )
        return True

    if action == "vault_acc_set":
        if extra in ("public", "only_me"):
            rule["access_mode"] = extra
            rule["allowed_user_id"] = 0
            rule["allowed_username"] = ""
            await save_vault(rule)
            await answer_callback_query(cq["id"], "✅ Access updated!", show_alert=False)
            await edit_message_text(chat_id, msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
        return True

    if action == "vault_acc_ask":
        pending_inputs[user_id] = {"action": "set_acc", "vault_id": vid, "chat_id": chat_id, "panel_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🎯 <b>Specific User Lock</b></blockquote>\n<blockquote>Send the allowed user's <code>@username</code> or numeric <code>User ID</code>:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": f"vault_cancel_in:{vid}", "style": "danger"}]]},
        )
        return True

    if action == "vault_preview":
        media_data, _ = await resolve_media_and_vault(vid)
        if not media_data:
            await answer_callback_query(cq["id"], "❌ Media not found.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "👁️ Sending preview...", show_alert=False)
        await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
        return True

    if action == "vault_rev_ask":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>⚠️ <b>Remove Link Permanently?</b></blockquote>\n<blockquote>Both Browser &amp; Telegram links for this file will stop working immediately!</blockquote>",
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "🗑️ Yes, Remove Link", "callback_data": f"vault_rev_ok:{vid}", "style": "danger"}],
                    [{"text": "🔙 Cancel", "callback_data": f"vault_menu:{vid}", "style": "primary"}],
                ]
            },
        )
        return True

    if action == "vault_rev_ok":
        await revoke_vault(rule)
        await answer_callback_query(cq["id"], "🗑️ Link removed permanently!", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🗑️ <b>Link Removed</b></blockquote>\n<blockquote>This media link has been permanently disabled.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    return False


async def _deliver_with_view_check(chat_id: int, msg_id: int, user_id: int, media_data: dict, rule: dict) -> bool:
    lock = _get_lock(rule["vault_id"])
    async with lock:
        fresh = await get_vault(rule["vault_id"], media_data)
        if not fresh or fresh["revoked"]:
            await send_message(
                chat_id,
                "<blockquote>🗑️ <b>Link Removed</b></blockquote>\n<blockquote>This link has been deleted by the owner.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return False

        if fresh["expires_at"] > 0 and time.time() > fresh["expires_at"]:
            await send_message(
                chat_id,
                "<blockquote>⌛ <b>Link Expired</b></blockquote>\n<blockquote>This link has passed its expiration time.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return False

        if not _is_owner(fresh, user_id):
            if fresh["max_views"] > 0:
                uid_str = str(user_id)
                if uid_str in fresh["viewed_users"]:
                    await send_message(
                        chat_id,
                        "<blockquote>👁️ <b>Already Viewed</b></blockquote>\n<blockquote>You can only view this protected link once.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return False
                if fresh["view_count"] >= fresh["max_views"]:
                    await send_message(
                        chat_id,
                        f"<blockquote>🚫 <b>View Limit Reached ({fresh['view_count']}/{fresh['max_views']})</b></blockquote>\n<blockquote>No more views remaining for this link.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                    return False
                fresh["viewed_users"][uid_str] = 1
                fresh["view_count"] += 1
            else:
                fresh["view_count"] += 1
            await save_vault(fresh)

    return await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)


async def handle_text_input(chat_id: int, msg_id: int, user_id: int, text: str, host_url: str) -> bool:
    if user_id in pending_inputs:
        ctx = pending_inputs[user_id]
        vid = ctx["vault_id"]
        panel_msg_id = ctx["panel_msg_id"]
        action = ctx["action"]
        _, rule = await resolve_media_and_vault(vid)
        if not rule or not _is_owner(rule, user_id):
            pending_inputs.pop(user_id, None)
            return False

        val = text.strip()
        if action == "set_pw":
            if len(val) > 64:
                await send_message(chat_id, "<blockquote>⚠️ Password too long (max 64 characters).</blockquote>", parse_mode="HTML", reply_to_message_id=msg_id)
                return True
            rule["password_hash"] = _hash_password(vid, val)
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            try:
                await delete_message(chat_id, msg_id)
            except Exception:
                pass
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
            return True

        if action == "set_exp":
            secs = parse_duration(val)
            if secs <= 0:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Invalid format. Try <code>15m</code>, <code>2h</code>, or <code>3d</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True
            rule["expires_at"] = int(time.time()) + secs
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
            return True

        if action == "set_view":
            if not val.isdigit() or int(val) < 1 or int(val) > 10000:
                await send_message(
                    chat_id,
                    "<blockquote>⚠️ Send a valid number between <code>1</code> and <code>10000</code>.</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True
            rule["max_views"] = int(val)
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
            return True

        if action == "set_acc":
            target_uid = 0
            target_uname = ""
            if val.lstrip("-").isdigit():
                target_uid = int(val)
            else:
                handle = val if val.startswith("@") else f"@{val}"
                cached = await database.lookup_user_by_username(handle)
                if cached and (cached.get("id") or cached.get("user_id")):
                    target_uid = int(cached.get("id") or cached.get("user_id"))
                    target_uname = cached.get("username") or handle.lstrip("@")
                else:
                    res = await tg_api("getChat", {"chat_id": handle})
                    if res and res.get("ok"):
                        target_uid = int(res["result"]["id"])
                        target_uname = res["result"].get("username") or handle.lstrip("@")

            if not target_uid:
                await send_message(
                    chat_id,
                    "<blockquote>❌ Could not find that user. Send a numeric <code>User ID</code> or valid <code>@username</code> (user must have started the bot).</blockquote>",
                    parse_mode="HTML",
                    reply_to_message_id=msg_id,
                )
                return True

            rule["access_mode"] = "specific"
            rule["allowed_user_id"] = target_uid
            rule["allowed_username"] = target_uname
            pending_inputs.pop(user_id, None)
            await save_vault(rule)
            await edit_message_text(ctx["chat_id"], panel_msg_id, _panel_text(rule, host_url), parse_mode="HTML", reply_markup=_panel_markup(rule))
            return True

    if user_id in pending_pw_unlock:
        gctx = pending_pw_unlock[user_id]
        vid = gctx["vault_id"]
        media_data, rule = await resolve_media_and_vault(vid)
        if not media_data or not rule or rule["revoked"]:
            pending_pw_unlock.pop(user_id, None)
            await send_message(chat_id, "<blockquote>❌ Link expired or removed.</blockquote>", parse_mode="HTML", reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]}, reply_to_message_id=msg_id)
            return True

        if _hash_password(vid, text.strip()) != rule["password_hash"]:
            await send_message(
                chat_id,
                "<blockquote>❌ <b>Incorrect Password!</b> Try again or tap Cancel.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "vault_guest_cancel", "style": "danger"}]]},
                reply_to_message_id=msg_id,
            )
            return True

        pending_pw_unlock.pop(user_id, None)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        await _deliver_with_view_check(chat_id, gctx.get("reply_msg_id") or msg_id, user_id, media_data, rule)
        return True

    return False


async def open_tg_link(chat_id: int, msg_id: int, user_id: int, key: str, host_url: str, from_chat_paste: bool = False):
    media_data, rule = await resolve_media_and_vault(key)
    if not media_data or not rule or rule["revoked"]:
        await send_message(
            chat_id,
            "<blockquote>❌ <b>Link Expired or Not Found</b></blockquote>\n<blockquote>This media link has expired, was removed, or is invalid.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if from_chat_paste and _is_owner(rule, user_id):
        await open_owner_panel(chat_id, msg_id, rule, host_url)
        return

    if _is_owner(rule, user_id):
        await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
        return

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await send_message(
            chat_id,
            "<blockquote>⌛ <b>Link Expired</b></blockquote>\n<blockquote>This link has passed its expiration time.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["access_mode"] == "only_me":
        await send_message(
            chat_id,
            "<blockquote>⛔ <b>Private Personal Link</b></blockquote>\n<blockquote>Only the creator of this link can open it.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["access_mode"] == "specific" and int(user_id or 0) != int(rule["allowed_user_id"]):
        await send_message(
            chat_id,
            "<blockquote>⛔ <b>Access Denied</b></blockquote>\n<blockquote>This link is restricted to a specific user.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )
        return

    if rule["max_views"] > 0:
        if str(user_id) in rule["viewed_users"]:
            await send_message(
                chat_id,
                "<blockquote>👁️ <b>Already Viewed</b></blockquote>\n<blockquote>You can only view this protected link once.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return
        if rule["view_count"] >= rule["max_views"]:
            await send_message(
                chat_id,
                f"<blockquote>🚫 <b>View Limit Reached ({rule['view_count']}/{rule['max_views']})</b></blockquote>\n<blockquote>No more views remaining for this link.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

    if rule["password_hash"]:
        pending_pw_unlock[user_id] = {"vault_id": rule["vault_id"], "reply_msg_id": msg_id}
        await send_message(
            chat_id,
            "<blockquote>🔒 <b>Password Required</b></blockquote>\n<blockquote>Please enter the password to unlock and view this media:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "vault_guest_cancel", "style": "danger"}]]},
            reply_to_message_id=msg_id,
        )
        return

    await _deliver_with_view_check(chat_id, msg_id, user_id, media_data, rule)


def _render_status_page(title: str, subtitle: str, status: int = 404, bot_link: str = "") -> web.Response:
    btn_html = (
        f'<a href="{html.escape(bot_link, quote=True)}" class="btn">🤖 Open in Telegram</a>'
        if bot_link
        else ""
    )
    page = f"""<!DOCTYPE html>
<html>
<head>
    <title>{html.escape(title)} - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        body {{ font-family: 'Segoe UI', Arial, sans-serif; background: radial-gradient(circle at top, #1e293b, #090d16); color: #fff; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; padding: 15px; box-sizing: border-box; }}
        .container {{ text-align: center; max-width: 500px; width: 100%; background: rgba(30, 41, 59, 0.85); backdrop-filter: blur(12px); padding: 28px; border-radius: 16px; border: 1px solid rgba(255,255,255,0.08); box-shadow: 0 10px 30px rgba(0,0,0,0.5); }}
        p {{ color: #94a3b8; font-size: 15px; line-height: 1.6; }}
        .btn {{ display: inline-block; background: linear-gradient(135deg, #38bdf8, #0284c7); color: #fff; padding: 11px 22px; font-size: 14px; font-weight: bold; text-decoration: none; border-radius: 10px; margin-top: 12px; }}
    </style>
</head>
<body>
    <div class="container">
        <h3>{html.escape(title)}</h3>
        <p>{html.escape(subtitle)}</p>
        {btn_html}
    </div>
</body>
</html>"""
    return web.Response(text=page, status=status, content_type="text/html")


def _render_password_page(filename: str, error_msg: str = "") -> web.Response:
    safe_file = html.escape(filename, quote=True)
    err_html = f'<p class="err">{html.escape(error_msg)}</p>' if error_msg else ""
    page = f"""<!DOCTYPE html>
<html>
<head>
    <title>Locked Media - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: radial-gradient(circle at top, #1e293b, #090d16); color: #fff; display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 15px; box-sizing: border-box; }}
        .container {{ text-align: center; max-width: 440px; width: 100%; background: rgba(30, 41, 59, 0.85); backdrop-filter: blur(12px); padding: 28px; border-radius: 18px; border: 1px solid rgba(255,255,255,0.08); box-shadow: 0 12px 35px rgba(0,0,0,0.6); }}
        p {{ color: #94a3b8; font-size: 14px; }}
        .err {{ color: #f87171; font-weight: 600; margin-top: 8px; }}
        input {{ width: 100%; box-sizing: border-box; padding: 12px 14px; border-radius: 10px; border: 1px solid rgba(255,255,255,0.15); background: #0f172a; color: #fff; font-size: 15px; margin-top: 14px; outline: none; }}
        button {{ width: 100%; margin-top: 14px; background: linear-gradient(135deg, #22c55e, #16a34a); color: #fff; border: none; padding: 12px; font-size: 15px; font-weight: bold; border-radius: 10px; cursor: pointer; }}
    </style>
</head>
<body>
    <div class="container">
        <h3>🔒 Password Protected Media</h3>
        <p>Enter the password to unlock and view this file.</p>
        {err_html}
        <form method="POST" action="/sr/{safe_file}">
            <input type="password" name="password" placeholder="Enter password..." required autofocus />
            <button type="submit">🔓 Unlock Media</button>
        </form>
    </div>
</body>
</html>"""
    return web.Response(text=page, status=200, content_type="text/html")


def _render_media_response(filename: str, media_data: dict, rule: dict, set_unlock: bool = False, set_seen: bool = False) -> web.Response:
    vid = rule["vault_id"]
    vt = quote(make_stream_token(filename, vid, ttl=900), safe="")
    file_type = media_data.get("fileType", "file")
    safe_file = html.escape(filename, quote=True)
    stream_url = f"/dl/{safe_file}?vt={vt}"
    download_url = f"/dl/{safe_file}?download=1&vt={vt}"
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
    resp = web.Response(text=viewer_html, status=200, content_type="text/html")
    if set_unlock:
        resp.set_cookie(f"nm_unlock_{vid}", _make_cookie_token("unlock", vid, 900), httponly=True, samesite="Lax", max_age=900)
    if set_seen:
        resp.set_cookie(f"nm_seen_{vid}", _make_cookie_token("seen", vid, 86400), httponly=True, samesite="Lax", max_age=86400)
    return resp


async def render_web_viewer(request: web.Request, filename: str, media_data: dict) -> web.Response:
    if not media_data or not media_data.get("fileId"):
        return _render_status_page("❌ Link Expired or Not Found", f"This media link has expired or is invalid. Send the file to {config.BOT_NAME} again.", 404)

    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule["revoked"]:
        return _render_status_page("🗑️ Link Removed", "This link was removed by its creator.", 410)

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        return _render_status_page("⌛ Link Expired", "This media link has passed its expiration time.", 410)

    if rule["access_mode"] in ("only_me", "specific"):
        bot_u = config.bot_state.get("username") or ""
        s_key = rule.get("share_key") or vid
        bot_link = f"https://t.me/{bot_u}?start={s_key}" if bot_u and s_key else ""
        return _render_status_page("🔒 Private Telegram Link", "This link is restricted to specific Telegram user(s) and cannot be opened in a browser.", 403, bot_link=bot_link)

    if rule["password_hash"]:
        unlock_cookie = request.cookies.get(f"nm_unlock_{vid}", "")
        if not _verify_cookie_token(unlock_cookie, "unlock", vid):
            if rule["max_views"] > 0 and rule["view_count"] >= rule["max_views"]:
                return _render_status_page("🚫 View Limit Reached", f"This link has reached its maximum of {rule['max_views']} view(s).", 410)
            return _render_password_page(filename)

    lock = _get_lock(vid)
    set_seen = False
    async with lock:
        fresh = await get_vault(vid, media_data)
        if fresh["max_views"] > 0:
            seen_cookie = request.cookies.get(f"nm_seen_{vid}", "")
            already_seen = fresh["max_views"] > 1 and _verify_cookie_token(seen_cookie, "seen", vid)
            if not already_seen:
                if fresh["view_count"] >= fresh["max_views"]:
                    return _render_status_page("🚫 View Limit Reached", f"This link has reached its maximum of {fresh['max_views']} view(s).", 410)
                fresh["view_count"] += 1
                await save_vault(fresh)
                set_seen = fresh["max_views"] > 1
        else:
            fresh["view_count"] += 1
            await save_vault(fresh)

    return _render_media_response(filename, media_data, fresh, set_seen=set_seen)


async def handle_web_unlock(request: web.Request, filename: str, media_data: dict) -> web.Response:
    if not media_data or not media_data.get("fileId"):
        return _render_status_page("❌ Link Expired or Not Found", "This media link has expired or is invalid.", 404)

    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule["revoked"]:
        return _render_status_page("🗑️ Link Removed", "This link was removed by its creator.", 410)

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        return _render_status_page("⌛ Link Expired", "This media link has passed its expiration time.", 410)

    if rule["access_mode"] in ("only_me", "specific"):
        return _render_status_page("🔒 Private Telegram Link", "This link cannot be opened in a browser.", 403)

    post_data = await request.post()
    submitted_pw = (post_data.get("password") or "").strip()
    if rule["password_hash"] and _hash_password(vid, submitted_pw) != rule["password_hash"]:
        return _render_password_page(filename, "❌ Incorrect password. Please try again.")

    lock = _get_lock(vid)
    set_seen = False
    async with lock:
        fresh = await get_vault(vid, media_data)
        if fresh["max_views"] > 0:
            seen_cookie = request.cookies.get(f"nm_seen_{vid}", "")
            already_seen = fresh["max_views"] > 1 and _verify_cookie_token(seen_cookie, "seen", vid)
            if not already_seen:
                if fresh["view_count"] >= fresh["max_views"]:
                    return _render_status_page("🚫 View Limit Reached", f"This link has reached its maximum of {fresh['max_views']} view(s).", 410)
                fresh["view_count"] += 1
                await save_vault(fresh)
                set_seen = fresh["max_views"] > 1
        else:
            fresh["view_count"] += 1
            await save_vault(fresh)

    return _render_media_response(filename, media_data, fresh, set_unlock=True, set_seen=set_seen)


async def is_web_stream_authorized(request: web.Request, filename: str, media_data: dict) -> bool:
    if not media_data or not media_data.get("fileId"):
        return False
    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule["revoked"]:
        return False
    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        return False
    if rule["access_mode"] in ("only_me", "specific"):
        return False
    vt = request.query.get("vt", "")
    if verify_stream_token(vt, filename, vid):
        return True
    return False
