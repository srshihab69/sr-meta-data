import ai_studio
import config
from telegram_api import delete_message, send_message
import vault


async def clear_all_modes(chat_id: int, user_id: int, reset_pdf_fn=None):
    if not user_id:
        return

    ai_sess = ai_studio.ai_sessions.pop(user_id, None)
    if ai_sess and ai_sess.get("last_btn_msg_id"):
        await ai_studio._hide_buttons(chat_id, ai_sess["last_btn_msg_id"])

    tts_sess = ai_studio.tts_sessions.pop(user_id, None)
    if tts_sess and tts_sess.get("prompt_msg_id"):
        try:
            await delete_message(chat_id, tts_sess["prompt_msg_id"])
        except Exception:
            pass

    tr_sess = ai_studio.tr_sessions.pop(user_id, None)
    if tr_sess:
        if tr_sess.get("prompt_msg_id"):
            try:
                await delete_message(chat_id, tr_sess["prompt_msg_id"])
            except Exception:
                pass
        if tr_sess.get("last_btn_msg_id"):
            await ai_studio._hide_buttons(chat_id, tr_sess["last_btn_msg_id"])

    gif_sess = ai_studio.gif_sessions.pop(user_id, None)
    if gif_sess and gif_sess.get("prompt_msg_id"):
        try:
            await delete_message(chat_id, gif_sess["prompt_msg_id"])
        except Exception:
            pass

    if user_id in config.pdf_sessions:
        config.pdf_sessions.pop(user_id, None)
        if reset_pdf_fn:
            reset_pdf_fn(user_id)

    vault.pending_inputs.pop(user_id, None)
    vault.pending_pw_unlock.pop(user_id, None)


def get_active_mode(user_id: int) -> str:
    if user_id in ai_studio.ai_sessions:
        return "ai"
    if user_id in ai_studio.tts_sessions:
        return "tts"
    if user_id in ai_studio.tr_sessions and ai_studio.tr_sessions[user_id].get("target_lang"):
        return "tr"
    if user_id in ai_studio.gif_sessions:
        return "gif"
    if user_id in config.pdf_sessions:
        return "pdf"
    if user_id in vault.pending_inputs or user_id in vault.pending_pw_unlock:
        return "vault"
    return ""


async def guard_active_mode(chat_id: int, msg_id: int, user_id: int) -> bool:
    mode = get_active_mode(user_id)
    if not mode:
        return False

    hints = {
        "ai": ("🤖 <b>AI ChatBox Active</b>\nSend text or a photo, or tap Exit AI Chat.", "ais_ai_exit", "❌ Exit AI Chat"),
        "tts": ("🎙️ <b>Voice Studio Active</b>\nPlease send text to generate audio, or tap Cancel.", "ais_tts_cancel", "❌ Cancel"),
        "tr": ("🌐 <b>Translator Active</b>\nPlease send text to translate, or tap Cancel.", "ais_tr_cancel", "❌ Cancel"),
        "gif": ("🎞️ <b>GIF Studio Active</b>\nPlease send a video (under 20MB), or tap Cancel.", "ais_gif_cancel", "❌ Cancel"),
        "pdf": ("📄 <b>PDF Mode Active</b>\nPlease send photos to merge, or tap Cancel.", "cancel_pdf", "❌ Cancel"),
        "vault": ("🔐 <b>Vault Input Active</b>\nPlease type your value in text, or tap Cancel.", "vault_guest_cancel", "❌ Cancel"),
    }
    msg_txt, cb_data, btn_lbl = hints[mode]
    await send_message(
        chat_id,
        f"<blockquote>{msg_txt}</blockquote>",
        parse_mode="HTML",
        reply_markup={"inline_keyboard": [[{"text": btn_lbl, "callback_data": cb_data, "style": "danger"}]]},
        reply_to_message_id=msg_id,
    )
    return True
