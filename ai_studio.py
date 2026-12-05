import asyncio
import base64
import glob
import html
import io
import logging
import os
import re
import time
import uuid
from urllib.parse import quote

import edge_tts
from gtts import gTTS

import config
from telegram_api import (
    answer_callback_query,
    delete_message,
    download_tg_file_bytes,
    edit_message_text,
    get_session,
    send_chat_action,
    send_file_bytes,
    send_message,
    tg_api,
)

logger = logging.getLogger("nexusmeta")

ai_sessions = {}
tts_sessions = {}
tr_sessions = {}
gif_sessions = {}
last_ai_replies = {}
last_ai_codes = {}

AI_MODES = {
    "general": {
        "label": "💬 Smart Pro",
        "prompt": (
            "You are NexusMeta AI, an intelligent, friendly, and highly skilled assistant built into NexusMeta X. "
            "If anyone asks your name, who you are, or what AI this is, ALWAYS state clearly that your name is NexusMeta AI. "
            "Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider name. "
            "You are also an expert software developer and coder. Reply in the same language the user uses (Bengali, Banglish, English, etc.). "
            "Provide accurate, clear, well-structured answers."
        ),
    },
    "coding": {
        "label": "👨‍💻 Coding Expert",
        "prompt": (
            "You are NexusMeta AI (Coding Expert Edition), a senior principal software engineer and architect. "
            "If anyone asks your name or identity, ALWAYS answer that you are NexusMeta AI. "
            "Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider name. "
            "Write clean, production-ready, bug-free code with best practices across Python, JavaScript, TypeScript, C++, Go, HTML/CSS, and SQL. "
            "Remember all previous messages in the conversation and debug step-by-step."
        ),
    },
    "writer": {
        "label": "✍️ Writer & Bio",
        "prompt": (
            "You are NexusMeta AI (Creative Writer Edition). "
            "If anyone asks your name or identity, ALWAYS answer that you are NexusMeta AI. "
            "Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider name. "
            "Write engaging social captions, scripts, bios, stories, and professional emails in Bengali, Banglish, or English."
        ),
    },
    "tutor": {
        "label": "📚 Study Tutor",
        "prompt": (
            "You are NexusMeta AI (Study Tutor Edition). "
            "If anyone asks your name or identity, ALWAYS answer that you are NexusMeta AI. "
            "Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider name. "
            "Explain complex topics simply step by step with clear examples."
        ),
    },
}

TTS_LANGS = {
    "bd": {
        "label": "🇧🇩 Bangla",
        "name": "Bangla",
        "fallback": "bn",
        "hint": "বাংলা টেক্সট পাঠান (শুধু বাংলা অক্ষর সাপোর্ট করবে)",
        "voices": [
            {"id": "bd_f", "label": "👩 Bangla Girl", "voice": "bn-BD-NabanitaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "bd_m", "label": "👨 Bangla Boy", "voice": "bn-BD-PradeepNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "bd_in", "label": "🌸 Soft Girl", "voice": "bn-IN-TanishaaNeural", "rate": "+0%", "pitch": "+2Hz", "style": "success"},
            {"id": "bd_deep", "label": "🎙️ Deep Heavy", "voice": "bn-BD-PradeepNeural", "rate": "-8%", "pitch": "-16Hz", "style": "primary"},
            {"id": "bd_cute", "label": "🧸 Sweet Pitch", "voice": "bn-BD-NabanitaNeural", "rate": "+5%", "pitch": "+18Hz", "style": "success"},
            {"id": "bd_calm", "label": "🌙 Calm Story", "voice": "bn-BD-PradeepNeural", "rate": "-16%", "pitch": "-6Hz", "style": "success"},
        ],
    },
    "en": {
        "label": "🇺🇸 English",
        "name": "English",
        "fallback": "en",
        "hint": "Send English text (Latin characters only)",
        "voices": [
            {"id": "en_f", "label": "👩 US Girl", "voice": "en-US-JennyNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "en_m", "label": "👨 US Boy", "voice": "en-US-AndrewMultilingualNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "en_uk", "label": "🇬🇧 UK Girl", "voice": "en-GB-SoniaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
            {"id": "en_deep", "label": "🎙️ Deep Heavy", "voice": "en-US-AndrewMultilingualNeural", "rate": "-8%", "pitch": "-16Hz", "style": "primary"},
            {"id": "en_fast", "label": "⚡ Fast Energy", "voice": "en-US-JennyNeural", "rate": "+24%", "pitch": "+6Hz", "style": "success"},
            {"id": "en_calm", "label": "🌙 Calm Story", "voice": "en-US-AndrewMultilingualNeural", "rate": "-16%", "pitch": "-6Hz", "style": "success"},
        ],
    },
    "hi": {
        "label": "🇮🇳 Hindi",
        "name": "Hindi",
        "fallback": "hi",
        "hint": "हिन्दी टेक्स्ट भेजें (Devanagari script)",
        "voices": [
            {"id": "hi_f", "label": "👩 Hindi Girl", "voice": "hi-IN-SwaraNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "hi_m", "label": "👨 Hindi Boy", "voice": "hi-IN-MadhurNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "hi_deep", "label": "🎙️ Deep Voice", "voice": "hi-IN-MadhurNeural", "rate": "-8%", "pitch": "-14Hz", "style": "success"},
            {"id": "hi_sweet", "label": "🧸 Sweet Voice", "voice": "hi-IN-SwaraNeural", "rate": "+5%", "pitch": "+16Hz", "style": "success"},
        ],
    },
    "ar": {
        "label": "🇸🇦 Arabic",
        "name": "Arabic",
        "fallback": "ar",
        "hint": "أرسل النص العربي الآن",
        "voices": [
            {"id": "ar_f", "label": "👩 Arabic Girl", "voice": "ar-SA-ZariyahNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ar_m", "label": "👨 Arabic Boy", "voice": "ar-SA-HamedNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ar_deep", "label": "🎙️ Deep Voice", "voice": "ar-SA-HamedNeural", "rate": "-8%", "pitch": "-14Hz", "style": "success"},
            {"id": "ar_calm", "label": "🌙 Calm Voice", "voice": "ar-SA-ZariyahNeural", "rate": "-14%", "pitch": "-6Hz", "style": "success"},
        ],
    },
}

TR_LANGS = [
    ("bn", "🇧🇩 Bangla"),
    ("en", "🇺🇸 English"),
    ("hi", "🇮🇳 Hindi"),
    ("ar", "🇸🇦 Arabic"),
    ("ur", "🇵🇰 Urdu"),
    ("es", "🇪🇸 Spanish"),
    ("fr", "🇫🇷 French"),
    ("ja", "🇯🇵 Japanese"),
]

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _get_env(name: str, default: str = "") -> str:
    val = getattr(config, name, None)
    if val:
        return str(val).strip()
    return os.environ.get(name, default).strip()


def _has_bengali(text: str) -> bool:
    return any("\u0980" <= ch <= "\u09FF" for ch in text)


def _has_hindi(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" for ch in text)


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06FF" for ch in text)


def _has_latin(text: str) -> bool:
    return any(("A" <= ch <= "Z") or ("a" <= ch <= "z") for ch in text)


def _validate_tts_language(lang_code: str, text: str) -> bool:
    if lang_code == "bd":
        return _has_bengali(text)
    if lang_code == "hi":
        return _has_hindi(text)
    if lang_code == "ar":
        return _has_arabic(text)
    if lang_code == "en":
        return _has_latin(text) and not _has_bengali(text) and not _has_hindi(text) and not _has_arabic(text)
    return True


async def _hide_buttons(chat_id: int, message_id: int):
    if not message_id:
        return
    try:
        await tg_api(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
            },
        )
    except Exception:
        pass


def _extract_code_blocks(md_text: str) -> list:
    blocks = []
    for m in re.finditer(r"```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```", md_text):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2).strip("\n")
        if code.strip():
            blocks.append((lang, code))
    return blocks


def _build_ai_reply_kb(user_id: int, codes: list) -> dict:
    rows = []
    if codes:
        cur_row = []
        for idx, (_, code) in enumerate(codes[:4]):
            label = "📋 Copy Code" if len(codes) == 1 else f"📋 Copy Code #{idx + 1}"
            if len(code) <= 256:
                btn = {"text": label, "copy_text": {"text": code}, "style": "success"}
            else:
                btn = {"text": label, "callback_data": f"ais_ai_code:{idx}", "style": "success"}
            cur_row.append(btn)
            if len(cur_row) == 2:
                rows.append(cur_row)
                cur_row = []
        if cur_row:
            rows.append(cur_row)

    rows.append(
        [
            {"text": "🔊 Listen Voice", "callback_data": "ais_ai_listen", "style": "success"},
            {"text": "🧹 Clear Memory", "callback_data": "ais_ai_clear", "style": "primary"},
        ]
    )
    rows.append(
        [
            {"text": "❌ Exit AI Chat", "callback_data": "ais_ai_exit", "style": "danger"},
        ]
    )
    return {"inline_keyboard": rows}


def _split_markdown_chunks(text: str, limit: int = 3200) -> list:
    if len(text) <= limit:
        return [text]
    chunks = []
    current = []
    cur_len = 0
    in_fence = False
    fence_header = "```"

    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                in_fence = True
                fence_header = stripped
            else:
                in_fence = False
                fence_header = "```"

        if cur_len + len(line) > limit and current:
            if in_fence:
                current.append("\n```\n")
            chunks.append("".join(current))
            current = [f"{fence_header}\n"] if in_fence else []
            cur_len = sum(len(x) for x in current)

        current.append(line)
        cur_len += len(line)

    if current:
        chunks.append("".join(current))
    return chunks


def md_to_tg_html(md_text: str) -> str:
    code_blocks = []
    inline_codes = []

    def _save_block(m):
        lang = (m.group(1) or "").strip()
        code = m.group(2).strip("\n")
        idx = len(code_blocks)
        code_blocks.append((lang, code))
        return f"\x00CODEBLOCK{idx}\x00"

    def _save_inline(m):
        idx = len(inline_codes)
        inline_codes.append(m.group(1))
        return f"\x00INLINECODE{idx}\x00"

    text = re.sub(r"```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```", _save_block, md_text)
    text = re.sub(r"`([^`\n]+)`", _save_inline, text)
    text = html.escape(text)
    text = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)

    for idx, val in enumerate(inline_codes):
        text = text.replace(f"\x00INLINECODE{idx}\x00", f"<code>{html.escape(val)}</code>")

    for idx, (lang, code) in enumerate(code_blocks):
        safe_code = html.escape(code)
        if lang:
            safe_lang = html.escape(lang)
            block_html = f'<pre><code class="language-{safe_lang}">{safe_code}</code></pre>'
        else:
            block_html = f"<pre><code>{safe_code}</code></pre>"
        text = text.replace(f"\x00CODEBLOCK{idx}\x00", block_html)

    return text


async def _call_gemini(history: list, system_prompt: str, image_bytes: bytes = None) -> str:
    api_key = _get_env("GEMINI_API_KEY")
    session = get_session()
    if not api_key or session is None:
        return ""

    contents = []
    for idx, item in enumerate(history):
        role = "model" if item["role"] == "assistant" else "user"
        parts = [{"text": item["content"]}]
        if image_bytes and idx == len(history) - 1 and role == "user":
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    }
                }
            )
        contents.append({"role": role, "parts": parts})

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.6, "maxOutputTokens": 4096},
    }

    env_model = _get_env("GEMINI_MODEL")
    models = [m for m in (env_model, "gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.0-flash") if m]
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    for model in dict.fromkeys(models):
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    cands = data.get("candidates") or []
                    if cands:
                        parts = cands[0].get("content", {}).get("parts") or []
                        reply = "".join(p.get("text", "") for p in parts).strip()
                        if reply:
                            return reply
                elif resp.status == 404:
                    continue
                else:
                    logger.warning("Primary AI %s status %s", model, resp.status)
                    break
        except Exception as exc:
            logger.warning("Primary AI error: %s", config.redact_secret(str(exc)))
            break
    return ""


async def _call_groq(history: list, system_prompt: str) -> str:
    api_key = _get_env("GROQ_API_KEY") or _get_env("BACKUP_AI_KEY")
    session = get_session()
    if not api_key or session is None:
        return ""

    base_url = _get_env("BACKUP_AI_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    messages = [{"role": "system", "content": system_prompt}]
    for item in history:
        messages.append({"role": "assistant" if item["role"] == "assistant" else "user", "content": item["content"]})

    env_model = _get_env("GROQ_MODEL")
    models = [m for m in (env_model, "openai/gpt-oss-120b", "llama-3.3-70b-versatile", "openai/gpt-oss-20b") if m]
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}

    for model in dict.fromkeys(models):
        try:
            payload = {"model": model, "messages": messages, "temperature": 0.6, "max_tokens": 4096}
            async with session.post(f"{base_url}/chat/completions", json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    choices = data.get("choices") or []
                    if choices:
                        reply = (choices[0].get("message", {}).get("content") or "").strip()
                        if reply:
                            return reply
                elif resp.status == 404:
                    continue
                else:
                    logger.warning("Backup AI %s status %s", model, resp.status)
                    break
        except Exception as exc:
            logger.warning("Backup AI error: %s", config.redact_secret(str(exc)))
            break
    return ""


async def ask_nexus_ai(history: list, system_prompt: str, image_bytes: bytes = None) -> tuple:
    reply = await _call_gemini(history, system_prompt, image_bytes=image_bytes)
    if reply:
        return reply, "NexusMeta AI"
    reply = await _call_groq(history, system_prompt)
    if reply:
        return reply, "NexusMeta AI"
    return "", ""


async def translate_text_pro(text: str, target_lang: str = "bn") -> tuple:
    session = get_session()
    hdrs = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/json"}

    if session is not None:
        try:
            m_url = f"https://translate.google.com/m?sl=auto&tl={quote(target_lang)}&q={quote(text[:3000])}"
            async with session.get(m_url, headers=hdrs) as resp:
                if resp.status == 200:
                    body = await resp.text()
                    m = re.search(r'<div[^>]*class="result-container"[^>]*>(.*?)</div>', body, re.DOTALL)
                    if m:
                        cleaned = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
                        if cleaned:
                            return cleaned, "auto"
        except Exception:
            pass

        try:
            url1 = (
                f"https://translate.googleapis.com/translate_a/single"
                f"?client=gtx&sl=auto&tl={quote(target_lang)}&dt=t&q={quote(text[:3000])}"
            )
            async with session.get(url1, headers=hdrs) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    if data and data[0]:
                        translated = "".join(seg[0] for seg in data[0] if seg and seg[0])
                        src_lang = data[2] if len(data) > 2 else "auto"
                        if translated:
                            return translated, src_lang
        except Exception:
            pass

        try:
            url2 = (
                f"https://clients5.google.com/translate_a/t"
                f"?client=dict-chrome-ex&sl=auto&tl={quote(target_lang)}&q={quote(text[:3000])}"
            )
            async with session.get(url2, headers=hdrs) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    if isinstance(data, list) and data:
                        first = data[0]
                        if isinstance(first, list) and first:
                            return str(first[0]), str(first[1]) if len(first) > 1 else "auto"
                        if isinstance(first, str):
                            return first, "auto"
        except Exception:
            pass

        try:
            short_q = text[:350]
            while len(short_q.encode("utf-8")) > 440 and len(short_q) > 10:
                short_q = short_q[:-15]
            src_guess = "bn" if _has_bengali(short_q) else "en"
            if src_guess == target_lang:
                src_guess = "en" if target_lang != "en" else "bn"
            url3 = f"https://api.mymemory.translated.net/get?q={quote(short_q)}&langpair={quote(src_guess)}|{quote(target_lang)}"
            async with session.get(url3, headers=hdrs) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    if (data or {}).get("responseStatus") == 200:
                        translated = (data or {}).get("responseData", {}).get("translatedText")
                        if translated and "MYMEMORY WARNING" not in translated.upper():
                            return translated, src_guess
        except Exception:
            pass

    ai_prompt = (
        f"You are a professional translator. Translate the user's text naturally and accurately into language code '{target_lang}'. "
        f"Return ONLY the translated text with no extra notes."
    )
    ai_tr, _ = await ask_nexus_ai([{"role": "user", "content": text[:3000]}], ai_prompt)
    if ai_tr:
        return ai_tr, "AI"
    return None, None


async def synthesize_voice(text: str, voice_cfg: dict, fallback_lang: str) -> tuple:
    try:
        comm = edge_tts.Communicate(
            text[:1000],
            voice_cfg["voice"],
            rate=voice_cfg["rate"],
            pitch=voice_cfg["pitch"],
        )
        chunks = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        audio_bytes = b"".join(chunks)
        if audio_bytes:
            return audio_bytes, voice_cfg["label"]
    except Exception:
        pass

    try:
        def _gtts():
            tts = gTTS(text=text[:800], lang=fallback_lang)
            buf = io.BytesIO()
            tts.write_to_fp(buf)
            return buf.getvalue()

        audio_bytes = await asyncio.to_thread(_gtts)
        return audio_bytes, f"{voice_cfg['label']} (Fallback)"
    except Exception:
        return None, voice_cfg["label"]


def _tts_lang_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🇧🇩 Bangla", "callback_data": "ais_tts_lang:bd", "style": "success"},
                {"text": "🇺🇸 English", "callback_data": "ais_tts_lang:en", "style": "primary"},
            ],
            [
                {"text": "🇮🇳 Hindi", "callback_data": "ais_tts_lang:hi", "style": "primary"},
                {"text": "🇸🇦 Arabic", "callback_data": "ais_tts_lang:ar", "style": "primary"},
            ],
            [
                {"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"},
            ],
        ]
    }


def _tts_voice_markup(lang_code: str, selected_voice_id: str) -> dict:
    cfg = TTS_LANGS[lang_code]
    rows = []
    cur = []
    for v in cfg["voices"]:
        prefix = "✅ " if v["id"] == selected_voice_id else ""
        cur.append(
            {
                "text": f"{prefix}{v['label']}",
                "callback_data": f"ais_tts_style:{lang_code}:{v['id']}",
                "style": "success" if v["id"] == selected_voice_id else v["style"],
            }
        )
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    rows.append(
        [
            {"text": "🔄 Switch Language", "callback_data": "ais_tts_home", "style": "primary"},
            {"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"},
        ]
    )
    return {"inline_keyboard": rows}


def _ai_panel_markup(mode: str, voice_on: bool) -> dict:
    mode_rows = []
    cur = []
    for m_key, m_info in AI_MODES.items():
        mark = "✅ " if m_key == mode else ""
        cur.append(
            {
                "text": f"{mark}{m_info['label']}",
                "callback_data": f"ais_ai_mode:{m_key}",
                "style": "success" if m_key == mode else "primary",
            }
        )
        if len(cur) == 2:
            mode_rows.append(cur)
            cur = []
    if cur:
        mode_rows.append(cur)

    v_label = "🔊 Voice Reply: ON" if voice_on else "🔇 Voice Reply: OFF"
    v_style = "success" if voice_on else "primary"
    mode_rows.append(
        [
            {"text": v_label, "callback_data": "ais_ai_voice_toggle", "style": v_style},
            {"text": "🧹 Clear Memory", "callback_data": "ais_ai_clear", "style": "primary"},
        ]
    )
    mode_rows.append([{"text": "❌ Exit AI Chat", "callback_data": "ais_ai_exit", "style": "danger"}])
    return {"inline_keyboard": mode_rows}


def _tr_lang_markup(prefix: str = "ais_tr_lang") -> dict:
    rows = []
    cur = []
    for code, label in TR_LANGS:
        cur.append(
            {
                "text": label,
                "callback_data": f"{prefix}:{code}",
                "style": "success" if code in ("bn", "en") else "primary",
            }
        )
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    rows.append([{"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"}])
    return {"inline_keyboard": rows}


async def start_tts_studio(chat_id: int, msg_id: int, user_id: int):
    ai_sessions.pop(user_id, None)
    tr_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)
    tts_sessions.pop(user_id, None)
    await send_message(
        chat_id,
        (
            f"<blockquote>🎙️ <b>NexusMeta-AI Voice Studio</b></blockquote>\n"
            f"<blockquote>Select a language below to start generating AI voice notes:</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=_tts_lang_markup(),
        reply_to_message_id=msg_id,
    )


async def start_ai_chat(chat_id: int, msg_id: int, user_id: int):
    tts_sessions.pop(user_id, None)
    tr_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)

    sess = ai_sessions.setdefault(user_id, {"mode": "general", "history": [], "voice": False, "last_btn_msg_id": None})
    if sess.get("last_btn_msg_id"):
        await _hide_buttons(chat_id, sess["last_btn_msg_id"])
        sess["last_btn_msg_id"] = None

    mode_label = AI_MODES[sess["mode"]]["label"]
    res = await send_message(
        chat_id,
        (
            f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
            f"<blockquote>┌─ 🧠 Mode: <code>{html.escape(mode_label)}</code>\n"
            f"├─ 💾 Memory: <code>{len(sess['history']) // 2} turns saved</code>\n"
            f"└─ 💡 Send any question, code, or photo right here!</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=_ai_panel_markup(sess["mode"], sess["voice"]),
        reply_to_message_id=msg_id,
    )
    if res and res.get("ok"):
        sess["last_btn_msg_id"] = res["result"]["message_id"]


async def start_tr_studio(chat_id: int, msg_id: int, user_id: int, text: str, reply_msg: dict = None):
    tokens = text.split(None, 2)
    r_text = ((reply_msg or {}).get("text") or (reply_msg or {}).get("caption") or "").strip()

    is_lang_token = len(tokens) >= 2 and bool(re.match(r"^(?:[a-zA-Z]{2}|[a-zA-Z]{2}-[a-zA-Z]{2})$", tokens[1]))
    if is_lang_token and (len(tokens) >= 3 or r_text):
        target_lang = tokens[1].lower()
        source_text = tokens[2].strip() if len(tokens) > 2 else r_text
        await _send_translation_result(chat_id, msg_id, source_text, target_lang)
        return

    inline_text = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
    pending_text = inline_text or r_text

    tts_sessions.pop(user_id, None)
    ai_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)

    if pending_text:
        tr_sessions[user_id] = {"target_lang": "", "pending_text": pending_text[:3000]}
        await send_message(
            chat_id,
            (
                f"<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n"
                f"<blockquote>📝 <i>{html.escape(pending_text[:120])}</i>\n\n"
                f"Select target language below:</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tr_lang_markup("ais_tr_lang"),
            reply_to_message_id=msg_id,
        )
    else:
        tr_sessions[user_id] = {"target_lang": "", "pending_text": ""}
        await send_message(
            chat_id,
            (
                f"<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n"
                f"<blockquote>Select target language below, then send any text to translate:</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tr_lang_markup("ais_tr_lang"),
            reply_to_message_id=msg_id,
        )


async def _send_translation_result(chat_id: int, msg_id: int, source_text: str, target_lang: str, interactive: bool = False):
    await send_chat_action(chat_id, "typing")
    translated, src_lang = await translate_text_pro(source_text[:3000], target_lang)
    if translated:
        kb_rows = []
        if len(translated) <= 256:
            kb_rows.append([{"text": "📋 Copy Translation", "copy_text": {"text": translated}, "style": "success"}])
        if interactive:
            kb_rows.append(
                [
                    {"text": "🔄 Switch Language", "callback_data": "ais_tr_home", "style": "primary"},
                    {"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"},
                ]
            )
        else:
            kb_rows.append([config.CLOSE_BUTTON])
        await send_message(
            chat_id,
            (
                f"<blockquote>🌐 <b>Translation ({html.escape(str(src_lang))} → {html.escape(target_lang)})</b></blockquote>\n"
                f"<blockquote>{html.escape(translated)}</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup={"inline_keyboard": kb_rows},
            reply_to_message_id=msg_id,
        )
    else:
        await send_message(
            chat_id,
            "<blockquote>❌ Translation failed right now. Please try again.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )


async def start_gif_studio(chat_id: int, msg_id: int, user_id: int, msg: dict):
    target_m = msg if (msg.get("video") or msg.get("animation")) else (msg.get("reply_to_message") or {})
    v_obj = target_m.get("video") or target_m.get("animation")
    if v_obj and v_obj.get("file_id"):
        gif_sessions[user_id] = {"file_id": v_obj["file_id"], "duration": v_obj.get("duration") or 0}
        await send_message(
            chat_id,
            (
                f"<blockquote>🎞️ <b>HD Video to GIF Studio</b></blockquote>\n"
                f"<blockquote>Choose output format below:</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "🎬 HD Animation (MP4 720p/1080p)", "callback_data": "ais_gif_go:mp4", "style": "success"}],
                    [{"text": "🖼️ Classic .GIF (High Color)", "callback_data": "ais_gif_go:gif", "style": "primary"}],
                    [{"text": "❌ Cancel", "callback_data": "ais_gif_cancel", "style": "danger"}],
                ]
            },
            reply_to_message_id=msg_id,
        )
        return

    gif_sessions[user_id] = {"awaiting_video": True}
    await send_message(
        chat_id,
        (
            f"<blockquote>🎞️ <b>HD Video to GIF Mode</b></blockquote>\n"
            f"<blockquote>Send any video now to convert it into an HD GIF!</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "ais_gif_cancel", "style": "danger"}]]},
        reply_to_message_id=msg_id,
    )


def _convert_video_sync(video_bytes: bytes, mode: str) -> bytes:
    import subprocess
    import imageio_ffmpeg

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    uid = uuid.uuid4().hex[:10]
    in_path = f"/tmp/gif_in_{uid}.mp4"
    out_ext = "gif" if mode == "gif" else "mp4"
    out_path = f"/tmp/gif_out_{uid}.{out_ext}"
    try:
        with open(in_path, "wb") as f:
            f.write(video_bytes)

        if mode == "gif":
            cmd = [
                ffmpeg_exe,
                "-y",
                "-t",
                "12",
                "-i",
                in_path,
                "-vf",
                "fps=15,scale=720:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
                "-loop",
                "0",
                out_path,
            ]
        else:
            cmd = [
                ffmpeg_exe,
                "-y",
                "-t",
                "20",
                "-i",
                in_path,
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-vf",
                "scale='min(1280,iw)':-2",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                out_path,
            ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, check=True)
        if os.path.exists(out_path) and os.path.getsize(out_path) <= config.MAX_UPLOAD_BYTES:
            with open(out_path, "rb") as f:
                return f.read()
    except Exception:
        return b""
    finally:
        for p in glob.glob(f"/tmp/gif_*_{uid}.*"):
            try:
                os.remove(p)
            except Exception:
                pass
    return b""


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str) -> bool:
    if not data.startswith("ais_"):
        return False

    if data == "ais_tts_cancel":
        tts_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Voice Studio Closed", show_alert=False)
        await delete_message(chat_id, msg_id)
        return True

    if data == "ais_tts_home":
        tts_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🎙️ <b>NexusMeta-AI Voice Studio</b></blockquote>\n<blockquote>Select a language below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_lang_markup(),
        )
        return True

    if data.startswith("ais_tts_lang:"):
        lang_code = data.split(":", 1)[1]
        if lang_code not in TTS_LANGS:
            return True
        cfg = TTS_LANGS[lang_code]
        default_vid = cfg["voices"][0]["id"]
        tts_sessions[user_id] = {"lang": lang_code, "voice_id": default_vid}
        await answer_callback_query(cq["id"], f"✅ {cfg['name']} selected", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🎙️ <b>NexusMeta-AI • {cfg['label']} Mode</b></blockquote>\n"
                f"<blockquote>📌 <i>{html.escape(cfg['hint'])}</i>\n"
                f"🎭 Active Style: <code>{html.escape(cfg['voices'][0]['label'])}</code></blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tts_voice_markup(lang_code, default_vid),
        )
        return True

    if data.startswith("ais_tts_style:"):
        _, lang_code, voice_id = data.split(":", 2)
        if lang_code not in TTS_LANGS:
            return True
        cfg = TTS_LANGS[lang_code]
        v_obj = next((v for v in cfg["voices"] if v["id"] == voice_id), cfg["voices"][0])
        tts_sessions[user_id] = {"lang": lang_code, "voice_id": v_obj["id"]}
        await answer_callback_query(cq["id"], f"🎭 {v_obj['label']}", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🎙️ <b>NexusMeta-AI • {cfg['label']} Mode</b></blockquote>\n"
                f"<blockquote>📌 <i>{html.escape(cfg['hint'])}</i>\n"
                f"🎭 Active Style: <code>{html.escape(v_obj['label'])}</code></blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tts_voice_markup(lang_code, v_obj["id"]),
        )
        return True

    if data == "ais_ai_exit":
        sess = ai_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "👋 Exited AI ChatBox", show_alert=False)
        await _hide_buttons(chat_id, msg_id)
        if sess and sess.get("last_btn_msg_id") and sess["last_btn_msg_id"] != msg_id:
            await _hide_buttons(chat_id, sess["last_btn_msg_id"])
        await send_message(
            chat_id,
            "<blockquote>👋 <b>Exited NexusMeta AI ChatBox.</b>\nSend <code>/ai</code> anytime to chat again!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_ai_clear":
        sess = ai_sessions.setdefault(user_id, {"mode": "general", "history": [], "voice": False, "last_btn_msg_id": msg_id})
        sess["history"] = []
        await answer_callback_query(cq["id"], "🧹 Memory cleared!", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
                f"<blockquote>┌─ 🧠 Mode: <code>{html.escape(AI_MODES[sess['mode']]['label'])}</code>\n"
                f"├─ 💾 Memory: <code>Cleared (0 turns)</code>\n"
                f"└─ 💡 Send a new question or code anytime!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_ai_panel_markup(sess["mode"], sess["voice"]),
        )
        sess["last_btn_msg_id"] = msg_id
        return True

    if data == "ais_ai_voice_toggle":
        sess = ai_sessions.setdefault(user_id, {"mode": "general", "history": [], "voice": False, "last_btn_msg_id": msg_id})
        sess["voice"] = not sess["voice"]
        await answer_callback_query(cq["id"], f"🔊 Voice Reply {'ON' if sess['voice'] else 'OFF'}", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
                f"<blockquote>┌─ 🧠 Mode: <code>{html.escape(AI_MODES[sess['mode']]['label'])}</code>\n"
                f"├─ 💾 Memory: <code>{len(sess['history']) // 2} turns saved</code>\n"
                f"└─ 🔊 Voice Reply: <code>{'ON' if sess['voice'] else 'OFF'}</code></blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_ai_panel_markup(sess["mode"], sess["voice"]),
        )
        sess["last_btn_msg_id"] = msg_id
        return True

    if data.startswith("ais_ai_mode:"):
        mode_key = data.split(":", 1)[1]
        if mode_key not in AI_MODES:
            return True
        sess = ai_sessions.setdefault(user_id, {"mode": "general", "history": [], "voice": False, "last_btn_msg_id": msg_id})
        sess["mode"] = mode_key
        await answer_callback_query(cq["id"], f"✅ {AI_MODES[mode_key]['label']}", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
                f"<blockquote>┌─ 🧠 Mode: <code>{html.escape(AI_MODES[mode_key]['label'])}</code>\n"
                f"├─ 💾 Memory: <code>{len(sess['history']) // 2} turns saved</code>\n"
                f"└─ 💡 Send your message below!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_ai_panel_markup(mode_key, sess["voice"]),
        )
        sess["last_btn_msg_id"] = msg_id
        return True

    if data.startswith("ais_ai_code:"):
        idx_str = data.split(":", 1)[1]
        codes = last_ai_codes.get(user_id) or []
        idx = int(idx_str) if idx_str.isdigit() else -1
        if idx < 0 or idx >= len(codes):
            await answer_callback_query(cq["id"], "⚠️ Code expired or unavailable.", show_alert=True)
            return True
        lang, code = codes[idx]
        await answer_callback_query(cq["id"], "📋 Sending copyable code...", show_alert=False)
        if len(code) <= 3800:
            safe_code = html.escape(code)
            code_html = f'<pre><code class="language-{html.escape(lang)}">{safe_code}</code></pre>' if lang else f"<pre><code>{safe_code}</code></pre>"
            res = await send_message(
                chat_id,
                code_html,
                parse_mode="HTML",
                reply_to_message_id=msg_id,
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
            if res and res.get("ok"):
                return True
        ext_map = {
            "python": "py",
            "py": "py",
            "javascript": "js",
            "js": "js",
            "typescript": "ts",
            "ts": "ts",
            "html": "html",
            "css": "css",
            "json": "json",
            "bash": "sh",
            "sh": "sh",
            "sql": "sql",
            "cpp": "cpp",
            "c": "c",
        }
        ext = ext_map.get(lang, "txt")
        await send_file_bytes(
            "sendDocument",
            "document",
            chat_id,
            code.encode("utf-8"),
            f"nexusmeta_code_{idx + 1}.{ext}",
            "text/plain",
            caption=f"<blockquote>📄 <b>Raw Code #{idx + 1}</b></blockquote>",
            reply_to_message_id=msg_id,
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_ai_listen":
        raw_reply = last_ai_replies.get(user_id)
        if not raw_reply:
            await answer_callback_query(cq["id"], "⚠️ No recent reply to speak.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "🎙️ Generating NexusMeta-AI voice...", show_alert=False)
        await send_chat_action(chat_id, "record_voice")
        clean_txt = re.sub(r"```[\s\S]*?```", " code snippet ", raw_reply)
        clean_txt = re.sub(r"[`*_#>]", "", clean_txt).strip()
        lang_code = "bd" if _has_bengali(clean_txt) else "en"
        cfg = TTS_LANGS[lang_code]
        audio_bytes, style_lbl = await synthesize_voice(clean_txt[:800], cfg["voices"][0], cfg["fallback"])
        if audio_bytes:
            await send_file_bytes(
                "sendVoice",
                "voice",
                chat_id,
                audio_bytes,
                "nexusmeta_ai_voice.mp3",
                "audio/mpeg",
                caption=f"<blockquote>🔊 <b>NexusMeta-AI Voice</b> • <code>{html.escape(style_lbl)}</code></blockquote>",
                reply_to_message_id=msg_id,
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
        return True

    if data == "ais_tr_cancel":
        tr_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Translator Closed", show_alert=False)
        await delete_message(chat_id, msg_id)
        return True

    if data == "ais_tr_home":
        tr_sessions[user_id] = {"target_lang": "", "pending_text": ""}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n<blockquote>Select target language below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tr_lang_markup("ais_tr_lang"),
        )
        return True

    if data.startswith("ais_tr_lang:"):
        lang_code = data.split(":", 1)[1]
        sess = tr_sessions.get(user_id) or {"target_lang": "", "pending_text": ""}
        pending = sess.get("pending_text") or ""
        if pending:
            tr_sessions.pop(user_id, None)
            await answer_callback_query(cq["id"], "🌐 Translating...", show_alert=False)
            await delete_message(chat_id, msg_id)
            await _send_translation_result(chat_id, msg_id, pending, lang_code, interactive=False)
            return True
        tr_sessions[user_id] = {"target_lang": lang_code, "pending_text": ""}
        await answer_callback_query(cq["id"], f"✅ Target: {lang_code}", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🌐 <b>Translator Active ({html.escape(lang_code.upper())})</b></blockquote>\n"
                f"<blockquote>Send any text now and I will translate it into <code>{html.escape(lang_code)}</code>!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [
                        {"text": "🔄 Switch Language", "callback_data": "ais_tr_home", "style": "primary"},
                        {"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"},
                    ]
                ]
            },
        )
        return True

    if data == "ais_gif_cancel":
        gif_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Cancelled", show_alert=False)
        await delete_message(chat_id, msg_id)
        return True

    if data.startswith("ais_gif_go:"):
        mode = data.split(":", 1)[1]
        sess = gif_sessions.pop(user_id, None)
        if not sess or not sess.get("file_id"):
            await answer_callback_query(cq["id"], "⚠️ Video expired. Send /gif again.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "🎞️ Converting to HD GIF...", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>⏳ <b>Converting video to High-HD GIF...</b></blockquote>",
            parse_mode="HTML",
        )
        await send_chat_action(chat_id, "upload_video")
        raw = await download_tg_file_bytes(sess["file_id"], max_bytes=20 * 1024 * 1024)
        if not raw:
            await edit_message_text(
                chat_id,
                msg_id,
                "<blockquote>❌ Video is too large (max 20MB) or failed to download.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
            return True
        out_bytes = await asyncio.to_thread(_convert_video_sync, raw, mode)
        if not out_bytes:
            await edit_message_text(
                chat_id,
                msg_id,
                "<blockquote>❌ Conversion failed or file exceeded upload limit.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
            return True
        ext = "gif" if mode == "gif" else "mp4"
        ctype = "image/gif" if mode == "gif" else "video/mp4"
        await send_file_bytes(
            "sendAnimation",
            "animation",
            chat_id,
            out_bytes,
            f"nexusmeta_hd.{ext}",
            ctype,
            caption=f"<blockquote>🎞️ <b>HD GIF Ready</b> • <i>{config.BOT_NAME}</i></blockquote>",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        return True

    return False


async def handle_message(chat_id: int, msg: dict, user_id: int, text: str) -> bool:
    msg_id = msg["message_id"]

    if user_id in gif_sessions and gif_sessions[user_id].get("awaiting_video"):
        v_obj = msg.get("video") or msg.get("animation")
        if v_obj and v_obj.get("file_id"):
            await start_gif_studio(chat_id, msg_id, user_id, msg)
            return True

    if user_id in tts_sessions and text:
        sess = tts_sessions[user_id]
        lang_code = sess["lang"]
        cfg = TTS_LANGS[lang_code]

        if not _validate_tts_language(lang_code, text):
            await send_message(
                chat_id,
                (
                    f"<blockquote>⚠️ <b>NexusMeta-AI Voice Studio</b></blockquote>\n"
                    f"<blockquote>Active language is <b>{cfg['label']}</b>.\n"
                    f"Please send <b>{cfg['name']}</b> text only, or switch language below!</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [
                            {"text": "🔄 Switch Language", "callback_data": "ais_tts_home", "style": "primary"},
                            {"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"},
                        ]
                    ]
                },
                reply_to_message_id=msg_id,
            )
            return True

        voice_cfg = next((v for v in cfg["voices"] if v["id"] == sess["voice_id"]), cfg["voices"][0])
        await send_chat_action(chat_id, "record_voice")
        audio_bytes, style_lbl = await synthesize_voice(text, voice_cfg, cfg["fallback"])
        if not audio_bytes:
            await send_message(
                chat_id,
                "<blockquote>❌ NexusMeta-AI could not generate voice for this text.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"}]]},
                reply_to_message_id=msg_id,
            )
            return True

        await send_chat_action(chat_id, "upload_voice")
        await send_file_bytes(
            "sendVoice",
            "voice",
            chat_id,
            audio_bytes,
            "nexusmeta_ai_voice.mp3",
            "audio/mpeg",
            caption=(
                f"<blockquote>🔊 <b>NexusMeta-AI Voice</b></blockquote>\n"
                f"<blockquote>🌐 <b>Lang:</b> <code>{cfg['name']}</code> • 🎭 <code>{html.escape(style_lbl)}</code></blockquote>"
            ),
            reply_to_message_id=msg_id,
            reply_markup={
                "inline_keyboard": [
                    [
                        {"text": "🔄 Switch Language", "callback_data": "ais_tts_home", "style": "primary"},
                        {"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"},
                    ]
                ]
            },
        )
        return True

    if user_id in tr_sessions and text:
        target_lang = tr_sessions[user_id].get("target_lang")
        if target_lang:
            await _send_translation_result(chat_id, msg_id, text, target_lang, interactive=True)
            return True

    if user_id in ai_sessions:
        sess = ai_sessions[user_id]
        image_bytes = None
        if msg.get("photo"):
            image_bytes = await download_tg_file_bytes(msg["photo"][-1]["file_id"], max_bytes=10 * 1024 * 1024)
        user_prompt = text.strip() or ("Analyze this image and explain in detail." if image_bytes else "")
        if not user_prompt:
            return False

        if sess.get("last_btn_msg_id"):
            await _hide_buttons(chat_id, sess["last_btn_msg_id"])
            sess["last_btn_msg_id"] = None

        await send_chat_action(chat_id, "typing")
        wait_res = await send_message(
            chat_id,
            "<code>⠋</code> <b>Thinking.</b>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        wait_id = wait_res["result"]["message_id"] if (wait_res and wait_res.get("ok")) else None

        stop_anim = asyncio.Event()

        async def _animate_thinking():
            frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
            dots = [".", "..", "..."]
            i = 0
            while not stop_anim.is_set() and wait_id:
                try:
                    await asyncio.wait_for(stop_anim.wait(), timeout=0.9)
                    break
                except asyncio.TimeoutError:
                    i += 1
                    f = frames[i % len(frames)]
                    d = dots[i % len(dots)]
                    try:
                        await edit_message_text(chat_id, wait_id, f"<code>{f}</code> <b>Thinking{d}</b>", parse_mode="HTML")
                        if i % 4 == 0:
                            await send_chat_action(chat_id, "typing")
                    except Exception:
                        pass

        anim_task = asyncio.create_task(_animate_thinking())
        history = list(sess["history"][-18:])
        history.append({"role": "user", "content": user_prompt})
        sys_prompt = AI_MODES[sess["mode"]]["prompt"]

        try:
            reply_text, _ = await ask_nexus_ai(history, sys_prompt, image_bytes=image_bytes)
        finally:
            stop_anim.set()
            await anim_task
        if not reply_text:
            err_msg = "<blockquote>⚠️ <b>NexusMeta AI is temporarily busy.</b> Please try again in a moment.</blockquote>"
            exit_kb = {"inline_keyboard": [[{"text": "❌ Exit AI Chat", "callback_data": "ais_ai_exit", "style": "danger"}]]}
            if wait_id:
                await edit_message_text(chat_id, wait_id, err_msg, parse_mode="HTML", reply_markup=exit_kb)
                sess["last_btn_msg_id"] = wait_id
            else:
                er = await send_message(chat_id, err_msg, parse_mode="HTML", reply_markup=exit_kb, reply_to_message_id=msg_id)
                if er and er.get("ok"):
                    sess["last_btn_msg_id"] = er["result"]["message_id"]
            return True

        sess["history"].append({"role": "user", "content": user_prompt})
        sess["history"].append({"role": "assistant", "content": reply_text})
        if len(sess["history"]) > 20:
            sess["history"] = sess["history"][-20:]
        last_ai_replies[user_id] = reply_text

        extracted_codes = _extract_code_blocks(reply_text)
        last_ai_codes[user_id] = extracted_codes
        reply_kb = _build_ai_reply_kb(user_id, extracted_codes)

        md_chunks = _split_markdown_chunks(reply_text, limit=3200)
        latest_btn_id = None
        for idx, chunk in enumerate(md_chunks):
            is_last = idx == len(md_chunks) - 1
            header = "<blockquote>🤖 <b>NexusMeta AI</b></blockquote>\n" if idx == 0 else ""
            formatted = header + md_to_tg_html(chunk)
            kb = reply_kb if is_last else None

            if idx == 0 and wait_id:
                res = await edit_message_text(chat_id, wait_id, formatted, parse_mode="HTML", reply_markup=kb)
                if not res or not res.get("ok"):
                    res = await edit_message_text(chat_id, wait_id, f"NexusMeta AI:\n\n{chunk[:3800]}", parse_mode="", reply_markup=kb)
                if is_last:
                    latest_btn_id = wait_id
            else:
                res = await send_message(chat_id, formatted, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id)
                if not res or not res.get("ok"):
                    res = await send_message(chat_id, chunk[:3800], parse_mode="", reply_markup=kb, reply_to_message_id=msg_id)
                if is_last and res and res.get("ok"):
                    latest_btn_id = res["result"]["message_id"]

        if latest_btn_id:
            sess["last_btn_msg_id"] = latest_btn_id

        if sess.get("voice"):
            clean_txt = re.sub(r"```[\s\S]*?```", " code snippet ", reply_text)
            clean_txt = re.sub(r"[`*_#>]", "", clean_txt).strip()
            if clean_txt:
                v_lang = "bd" if _has_bengali(clean_txt) else "en"
                v_cfg = TTS_LANGS[v_lang]
                audio_bytes, _ = await synthesize_voice(clean_txt[:800], v_cfg["voices"][0], v_cfg["fallback"])
                if audio_bytes:
                    await send_file_bytes(
                        "sendVoice",
                        "voice",
                        chat_id,
                        audio_bytes,
                        "nexusmeta_ai_voice.mp3",
                        "audio/mpeg",
                        caption="<blockquote>🔊 <b>NexusMeta-AI Voice</b></blockquote>",
                        reply_to_message_id=msg_id,
                    )
        return True

    return False
