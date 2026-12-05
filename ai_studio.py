import asyncio
import base64
import glob
import html
import importlib.util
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
import database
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


def _load_ai_limit():
    try:
        import ai_limit
        return ai_limit
    except ImportError:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai-limit.py")
        if os.path.exists(path):
            spec = importlib.util.spec_from_file_location("ai_limit", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        return None


ai_limit = _load_ai_limit()

logger = logging.getLogger("nexusmeta")

ai_sessions = {}
ai_threads_cache = {}
tts_sessions = {}
tr_sessions = {}
gif_sessions = {}
last_tr_texts = {}

MAX_SAVED_THREADS = 3

AI_SYSTEM_PROMPT = (
    "You are NexusMeta AI, an intelligent, friendly, and highly skilled assistant built into NexusMeta X. "
    "If anyone asks your name, who you are, or what AI this is, ALWAYS state clearly that your name is NexusMeta AI. "
    "Never mention Gemini, Google, Groq, OpenAI, or any third-party AI provider name. "
    "You are also a senior software engineer and coding expert. Write clean, bug-free, production-ready code. "
    "Reply in the same language the user uses (Bengali, Banglish, English, Hindi, Arabic, etc.). "
    "When the user asks about anything from their previous chats or prompts, search the SAVED PAST CHATS context provided below and answer accurately."
)

TTS_MAIN_KEYS = ("bd", "en", "hi", "ar")

TTS_LANGS = {
    "bd": {
        "label": "🇧🇩 Bangla",
        "name": "Bangla",
        "fallback": "bn",
        "voices": [
            {"id": "bd_1", "label": "👩 Bangla Girl", "voice": "bn-BD-NabanitaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "bd_2", "label": "👨 Bangla Boy", "voice": "bn-BD-PradeepNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "bd_3", "label": "🌸 Soft Girl", "voice": "bn-IN-TanishaaNeural", "rate": "+0%", "pitch": "+2Hz", "style": "success"},
            {"id": "bd_4", "label": "🎙️ Deep Heavy", "voice": "bn-BD-PradeepNeural", "rate": "-10%", "pitch": "-16Hz", "style": "primary"},
            {"id": "bd_5", "label": "🧸 Sweet Pitch", "voice": "bn-BD-NabanitaNeural", "rate": "+5%", "pitch": "+18Hz", "style": "success"},
            {"id": "bd_6", "label": "🌙 Calm Story", "voice": "bn-BD-PradeepNeural", "rate": "-18%", "pitch": "-6Hz", "style": "success"},
            {"id": "bd_7", "label": "⚡ Fast Energy", "voice": "bn-BD-NabanitaNeural", "rate": "+22%", "pitch": "+6Hz", "style": "primary"},
            {"id": "bd_8", "label": "📻 News Anchor", "voice": "bn-IN-BashkarNeural", "rate": "+4%", "pitch": "-4Hz", "style": "primary"},
            {"id": "bd_9", "label": "🎭 Dramatic", "voice": "bn-BD-PradeepNeural", "rate": "-6%", "pitch": "-10Hz", "style": "success"},
            {"id": "bd_10", "label": "✨ Studio Clear", "voice": "bn-BD-NabanitaNeural", "rate": "-4%", "pitch": "+3Hz", "style": "success"},
        ],
    },
    "en": {
        "label": "🇺🇸 English",
        "name": "English",
        "fallback": "en",
        "voices": [
            {"id": "en_1", "label": "👩 US Girl", "voice": "en-US-JennyNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "en_2", "label": "👨 US Boy", "voice": "en-US-AndrewMultilingualNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "en_3", "label": "🇬🇧 UK Girl", "voice": "en-GB-SoniaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
            {"id": "en_4", "label": "🇬🇧 UK Boy", "voice": "en-GB-RyanNeural", "rate": "+0%", "pitch": "-4Hz", "style": "primary"},
            {"id": "en_5", "label": "🎙️ Deep Heavy", "voice": "en-US-AndrewMultilingualNeural", "rate": "-10%", "pitch": "-16Hz", "style": "primary"},
            {"id": "en_6", "label": "🌙 Calm Story", "voice": "en-US-AriaNeural", "rate": "-14%", "pitch": "-4Hz", "style": "success"},
            {"id": "en_7", "label": "⚡ Fast Energy", "voice": "en-US-JennyNeural", "rate": "+24%", "pitch": "+6Hz", "style": "primary"},
            {"id": "en_8", "label": "🧸 Cheerful", "voice": "en-US-AnaNeural", "rate": "+4%", "pitch": "+12Hz", "style": "success"},
            {"id": "en_9", "label": "📻 Podcast Host", "voice": "en-US-GuyNeural", "rate": "+2%", "pitch": "-6Hz", "style": "primary"},
            {"id": "en_10", "label": "🇦🇺 Aussie", "voice": "en-AU-NatashaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
        ],
    },
    "hi": {
        "label": "🇮🇳 Hindi",
        "name": "Hindi",
        "fallback": "hi",
        "voices": [
            {"id": "hi_1", "label": "👩 Hindi Girl", "voice": "hi-IN-SwaraNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "hi_2", "label": "👨 Hindi Boy", "voice": "hi-IN-MadhurNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "hi_3", "label": "🎙️ Deep Heavy", "voice": "hi-IN-MadhurNeural", "rate": "-10%", "pitch": "-15Hz", "style": "primary"},
            {"id": "hi_4", "label": "🧸 Sweet Tone", "voice": "hi-IN-SwaraNeural", "rate": "+5%", "pitch": "+15Hz", "style": "success"},
            {"id": "hi_5", "label": "🌙 Calm Story", "voice": "hi-IN-MadhurNeural", "rate": "-16%", "pitch": "-6Hz", "style": "success"},
            {"id": "hi_6", "label": "⚡ Fast Energy", "voice": "hi-IN-SwaraNeural", "rate": "+22%", "pitch": "+5Hz", "style": "primary"},
            {"id": "hi_7", "label": "📻 News Clear", "voice": "hi-IN-MadhurNeural", "rate": "+4%", "pitch": "-2Hz", "style": "success"},
            {"id": "hi_8", "label": "🌸 Soft Tone", "voice": "hi-IN-SwaraNeural", "rate": "-5%", "pitch": "+4Hz", "style": "success"},
        ],
    },
    "ar": {
        "label": "🇸🇦 Arabic",
        "name": "Arabic",
        "fallback": "ar",
        "voices": [
            {"id": "ar_1", "label": "👩 Arabic Girl", "voice": "ar-SA-ZariyahNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ar_2", "label": "👨 Arabic Boy", "voice": "ar-SA-HamedNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ar_3", "label": "🇪🇬 Egypt Girl", "voice": "ar-EG-SalmaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
            {"id": "ar_4", "label": "🇪🇬 Egypt Boy", "voice": "ar-EG-ShakirNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ar_5", "label": "🎙️ Deep Heavy", "voice": "ar-SA-HamedNeural", "rate": "-10%", "pitch": "-14Hz", "style": "primary"},
            {"id": "ar_6", "label": "🌙 Calm Story", "voice": "ar-SA-ZariyahNeural", "rate": "-14%", "pitch": "-6Hz", "style": "success"},
            {"id": "ar_7", "label": "⚡ Fast Clear", "voice": "ar-SA-ZariyahNeural", "rate": "+20%", "pitch": "+4Hz", "style": "primary"},
            {"id": "ar_8", "label": "🇦🇪 Gulf Voice", "voice": "ar-AE-FatimaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
        ],
    },
    "ur": {
        "label": "🇵🇰 Urdu",
        "name": "Urdu",
        "fallback": "ur",
        "voices": [
            {"id": "ur_1", "label": "👩 Urdu Girl", "voice": "ur-PK-UzmaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ur_2", "label": "👨 Urdu Boy", "voice": "ur-PK-AsadNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ur_3", "label": "🎙️ Deep Story", "voice": "ur-PK-AsadNeural", "rate": "-10%", "pitch": "-12Hz", "style": "success"},
            {"id": "ur_4", "label": "🌙 Calm Soft", "voice": "ur-PK-UzmaNeural", "rate": "-12%", "pitch": "+2Hz", "style": "success"},
        ],
    },
    "es": {
        "label": "🇪🇸 Spanish",
        "name": "Spanish",
        "fallback": "es",
        "voices": [
            {"id": "es_1", "label": "👩 Spanish Girl", "voice": "es-ES-ElviraNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "es_2", "label": "👨 Spanish Boy", "voice": "es-ES-AlvaroNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "es_3", "label": "🇲🇽 Mexico Girl", "voice": "es-MX-DaliaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "success"},
            {"id": "es_4", "label": "🎙️ Deep Host", "voice": "es-ES-AlvaroNeural", "rate": "-8%", "pitch": "-12Hz", "style": "success"},
        ],
    },
    "fr": {
        "label": "🇫🇷 French",
        "name": "French",
        "fallback": "fr",
        "voices": [
            {"id": "fr_1", "label": "👩 French Girl", "voice": "fr-FR-DeniseNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "fr_2", "label": "👨 French Boy", "voice": "fr-FR-HenriNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "fr_3", "label": "🌙 Calm Soft", "voice": "fr-FR-DeniseNeural", "rate": "-12%", "pitch": "+0Hz", "style": "success"},
            {"id": "fr_4", "label": "🎙️ Deep Story", "voice": "fr-FR-HenriNeural", "rate": "-8%", "pitch": "-12Hz", "style": "success"},
        ],
    },
    "de": {
        "label": "🇩🇪 German",
        "name": "German",
        "fallback": "de",
        "voices": [
            {"id": "de_1", "label": "👩 German Girl", "voice": "de-DE-KatjaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "de_2", "label": "👨 German Boy", "voice": "de-DE-ConradNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "de_3", "label": "🌙 Calm Voice", "voice": "de-DE-KatjaNeural", "rate": "-12%", "pitch": "+0Hz", "style": "success"},
            {"id": "de_4", "label": "🎙️ Deep Voice", "voice": "de-DE-ConradNeural", "rate": "-8%", "pitch": "-12Hz", "style": "success"},
        ],
    },
    "ja": {
        "label": "🇯🇵 Japanese",
        "name": "Japanese",
        "fallback": "ja",
        "voices": [
            {"id": "ja_1", "label": "👩 Japan Girl", "voice": "ja-JP-NanamiNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ja_2", "label": "👨 Japan Boy", "voice": "ja-JP-KeitaNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ja_3", "label": "🧸 Sweet Anime", "voice": "ja-JP-NanamiNeural", "rate": "+6%", "pitch": "+14Hz", "style": "success"},
            {"id": "ja_4", "label": "🎙️ Deep Voice", "voice": "ja-JP-KeitaNeural", "rate": "-8%", "pitch": "-12Hz", "style": "success"},
        ],
    },
    "ko": {
        "label": "🇰🇷 Korean",
        "name": "Korean",
        "fallback": "ko",
        "voices": [
            {"id": "ko_1", "label": "👩 Korean Girl", "voice": "ko-KR-SunHiNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ko_2", "label": "👨 Korean Boy", "voice": "ko-KR-InJoonNeural", "rate": "+0%", "pitch": "+0Hz", "style": "primary"},
            {"id": "ko_3", "label": "🌙 Soft Tone", "voice": "ko-KR-SunHiNeural", "rate": "-10%", "pitch": "+2Hz", "style": "success"},
            {"id": "ko_4", "label": "🎙️ Deep Tone", "voice": "ko-KR-InJoonNeural", "rate": "-8%", "pitch": "-12Hz", "style": "success"},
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
    ("de", "🇩🇪 German"),
    ("ja", "🇯🇵 Japanese"),
    ("ko", "🇰🇷 Korean"),
    ("pt", "🇵🇹 Portuguese"),
    ("ru", "🇷🇺 Russian"),
    ("it", "🇮🇹 Italian"),
    ("tr", "🇹🇷 Turkish"),
    ("id", "🇮🇩 Indonesian"),
    ("th", "🇹🇭 Thai"),
    ("vi", "🇻🇳 Vietnamese"),
    ("zh-CN", "🇨🇳 Chinese"),
    ("fa", "🇮🇷 Persian"),
    ("ms", "🇲🇾 Malay"),
]

TR_NAME_MAP = {code: label for code, label in TR_LANGS}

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


def _has_japanese(text: str) -> bool:
    return any(("\u3040" <= ch <= "\u30FF") or ("\u4E00" <= ch <= "\u9FFF") for ch in text)


def _has_korean(text: str) -> bool:
    return any("\uAC00" <= ch <= "\uD7AF" for ch in text)


def _detect_text_lang(text: str, preferred_lang: str) -> str:
    if _has_bengali(text):
        return "bd"
    if _has_hindi(text):
        return "hi"
    if _has_arabic(text):
        return "ur" if preferred_lang == "ur" else "ar"
    if _has_korean(text):
        return "ko"
    if _has_japanese(text):
        return "ja"
    return "en"


def _make_bar(pct: int, width: int = 10) -> str:
    filled = min(width, max(0, round((pct / 100) * width)))
    return f"[{'▓' * filled}{'░' * (width - filled)}]"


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


async def _load_user_threads(user_id: int) -> list:
    if user_id in ai_threads_cache:
        return ai_threads_cache[user_id]
    threads = []
    if database.is_db_enabled():
        fetched = await database.fb_request("GET", f"ai_chats/{database.fb_key(user_id)}")
        if isinstance(fetched, dict) and isinstance(fetched.get("threads"), list):
            threads = fetched["threads"]
        elif isinstance(fetched, list):
            threads = [t for t in fetched if isinstance(t, dict)]
    cleaned = []
    for t in threads:
        if isinstance(t, dict) and t.get("id"):
            msgs = t.get("messages") if isinstance(t.get("messages"), list) else []
            cleaned.append(
                {
                    "id": str(t["id"]),
                    "title": str(t.get("title") or "Untitled Prompt")[:60],
                    "messages": msgs[-16:],
                    "updated_at": int(t.get("updated_at") or time.time()),
                }
            )
    cleaned = cleaned[:MAX_SAVED_THREADS]
    ai_threads_cache[user_id] = cleaned
    return cleaned


async def _save_user_threads(user_id: int, threads: list):
    trimmed = threads[:MAX_SAVED_THREADS]
    ai_threads_cache[user_id] = trimmed
    if database.is_db_enabled():
        await database.fb_request("PUT", f"ai_chats/{database.fb_key(user_id)}", {"threads": trimmed})


async def _clear_user_threads(user_id: int):
    ai_threads_cache[user_id] = []
    if database.is_db_enabled():
        await database.fb_request("DELETE", f"ai_chats/{database.fb_key(user_id)}")


def _build_cross_chat_context(threads: list, active_thread_id: str) -> str:
    other_threads = [t for t in threads if t.get("id") != active_thread_id and t.get("messages")]
    if not other_threads:
        return ""
    blocks = []
    for idx, t in enumerate(other_threads, 1):
        lines = []
        for m in t.get("messages", [])[-6:]:
            role = "User" if m.get("role") == "user" else "NexusMeta AI"
            snippet = str(m.get("content") or "")[:320].replace("\n", " ")
            lines.append(f"{role}: {snippet}")
        blocks.append(f"[Past Chat #{idx} - {t.get('title', 'Prompt')}]:\n" + "\n".join(lines))
    return "\n\nSAVED PAST CHATS FOR MEMORY SEARCH:\n" + "\n\n".join(blocks)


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


async def ask_nexus_ai(history: list, system_prompt: str, image_bytes: bytes = None) -> str:
    reply = await _call_gemini(history, system_prompt, image_bytes=image_bytes)
    if reply:
        return reply
    reply = await _call_groq(history, system_prompt)
    if reply:
        return reply
    return ""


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
    ai_tr = await ask_nexus_ai([{"role": "user", "content": text[:3000]}], ai_prompt)
    if ai_tr:
        return ai_tr, "AI"
    return None, None


async def synthesize_voice(text: str, preferred_lang: str, style_idx: int = 0) -> tuple:
    detected_lang = _detect_text_lang(text, preferred_lang)
    pref_cfg = TTS_LANGS.get(preferred_lang, TTS_LANGS["en"])
    voice_cfg = pref_cfg["voices"][style_idx % len(pref_cfg["voices"])]
    fallback_lang = pref_cfg["fallback"]
    spoken_text = text
    spoken_lang_name = pref_cfg["name"]

    if detected_lang != preferred_lang:
        translated, _ = await translate_text_pro(text[:1200], fallback_lang)
        if translated:
            spoken_text = translated
        else:
            det_cfg = TTS_LANGS.get(detected_lang, TTS_LANGS["en"])
            det_voices = det_cfg["voices"]
            chosen = det_voices[style_idx % len(det_voices)]
            voice_cfg = {
                "label": voice_cfg["label"],
                "voice": chosen["voice"],
                "rate": voice_cfg["rate"],
                "pitch": voice_cfg["pitch"],
            }
            fallback_lang = det_cfg["fallback"]
            spoken_lang_name = det_cfg["name"]

    try:
        comm = edge_tts.Communicate(
            spoken_text[:1200],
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
            return audio_bytes, voice_cfg["label"], spoken_lang_name
    except Exception:
        pass

    try:
        def _gtts():
            tts = gTTS(text=spoken_text[:800], lang=fallback_lang)
            buf = io.BytesIO()
            tts.write_to_fp(buf)
            return buf.getvalue()

        audio_bytes = await asyncio.to_thread(_gtts)
        return audio_bytes, voice_cfg["label"], spoken_lang_name
    except Exception:
        return None, voice_cfg["label"], spoken_lang_name


def _tts_main_lang_markup() -> dict:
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
                {"text": "🌐 See More", "callback_data": "ais_tts_all_langs", "style": "primary"},
            ],
            [
                {"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"},
            ],
        ]
    }


def _tts_all_langs_markup() -> dict:
    rows = []
    cur = []
    for k, cfg in TTS_LANGS.items():
        cur.append({"text": cfg["label"], "callback_data": f"ais_tts_lang:{k}", "style": "success" if k in TTS_MAIN_KEYS else "primary"})
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    rows.append([{"text": "🔙 Back", "callback_data": "ais_tts_home", "style": "primary"}])
    rows.append([{"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"}])
    return {"inline_keyboard": rows}


def _tts_styles_markup(lang_code: str, page: int = 0) -> dict:
    cfg = TTS_LANGS[lang_code]
    voices = cfg["voices"]
    per_page = 6
    start = page * per_page
    subset = voices[start : start + per_page]

    rows = []
    cur = []
    for v in subset:
        cur.append({"text": v["label"], "callback_data": f"ais_tts_pick:{lang_code}:{v['id']}", "style": v["style"]})
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)

    if len(voices) > per_page:
        if start + per_page < len(voices):
            rows.append([{"text": "✨ More Styles", "callback_data": f"ais_tts_vpage:{lang_code}:{page + 1}", "style": "primary"}])
        else:
            rows.append([{"text": "✨ Prev Styles", "callback_data": f"ais_tts_vpage:{lang_code}:0", "style": "primary"}])

    rows.append([{"text": "🔙 Back", "callback_data": "ais_tts_home", "style": "primary"}])
    rows.append([{"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"}])
    return {"inline_keyboard": rows}


def _tts_ready_markup(lang_code: str) -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔙 Back", "callback_data": f"ais_tts_styles:{lang_code}", "style": "primary"}],
            [{"text": "❌ Cancel", "callback_data": "ais_tts_cancel", "style": "danger"}],
        ]
    }


def _tts_audio_done_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔙 Back", "callback_data": "ais_tts_restart", "style": "primary"}],
            [{"text": "❌ Cancel", "callback_data": "ais_tts_voice_cancel", "style": "danger"}],
        ]
    }


def _ai_three_buttons() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🗂️ Saved Prompts", "callback_data": "ais_ai_prompts", "style": "primary"},
                {"text": "🧹 Clear Memory", "callback_data": "ais_ai_clear_ask", "style": "primary"},
            ],
            [
                {"text": "❌ Exit AI Chat", "callback_data": "ais_ai_exit", "style": "danger"},
            ],
        ]
    }


def _tr_main_markup() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🇧🇩 Bangla", "callback_data": "ais_tr_lang:bn", "style": "success"},
                {"text": "🇺🇸 English", "callback_data": "ais_tr_lang:en", "style": "primary"},
            ],
            [
                {"text": "🇮🇳 Hindi", "callback_data": "ais_tr_lang:hi", "style": "primary"},
                {"text": "🇸🇦 Arabic", "callback_data": "ais_tr_lang:ar", "style": "primary"},
            ],
            [
                {"text": "🌐 More Languages", "callback_data": "ais_tr_more:0", "style": "primary"},
            ],
            [
                {"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"},
            ],
        ]
    }


def _tr_more_markup(page: int = 0) -> dict:
    per_page = 10
    start = page * per_page
    subset = TR_LANGS[start : start + per_page]
    rows = []
    cur = []
    for code, label in subset:
        cur.append({"text": label, "callback_data": f"ais_tr_lang:{code}", "style": "success" if code in ("bn", "en") else "primary"})
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)

    if page == 0:
        rows.append(
            [
                {"text": "🔙 Back", "callback_data": "ais_tr_home", "style": "primary"},
                {"text": "➡️ Next", "callback_data": "ais_tr_more:1", "style": "primary"},
            ]
        )
    else:
        rows.append(
            [
                {"text": "⬅️ Prev", "callback_data": "ais_tr_more:0", "style": "primary"},
                {"text": "🔙 Back", "callback_data": "ais_tr_home", "style": "primary"},
            ]
        )
    rows.append([{"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"}])
    return {"inline_keyboard": rows}


def _tr_ready_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔙 Back", "callback_data": "ais_tr_home_new", "style": "primary"}],
            [{"text": "❌ Cancel", "callback_data": "ais_tr_cancel", "style": "danger"}],
        ]
    }


def _tr_result_markup(translated: str) -> dict:
    if len(translated) <= 256:
        copy_btn = {"text": "Copy", "copy_text": {"text": translated}, "style": "success"}
    else:
        copy_btn = {"text": "Copy", "callback_data": "ais_tr_copy", "style": "success"}
    return {
        "inline_keyboard": [
            [copy_btn],
            [{"text": "🔄 Change Language", "callback_data": "ais_tr_change", "style": "primary"}],
            [{"text": "❌ Cancel", "callback_data": "ais_tr_res_cancel", "style": "danger"}],
        ]
    }


async def start_tts_studio(chat_id: int, msg_id: int, user_id: int):
    ai_sessions.pop(user_id, None)
    tr_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)
    tts_sessions.pop(user_id, None)

    limit_line = ""
    if ai_limit:
        u = await ai_limit.get_usage(user_id)
        if not u["is_admin"]:
            limit_line = f"\n📊 Daily Audio Quota: <code>{u['tts_used']}/{u['tts_limit']}</code>"

    res = await send_message(
        chat_id,
        (
            f"<blockquote>🎙️ <b>NexusMeta-AI Voice Studio</b></blockquote>\n"
            f"<blockquote>Supports 10+ languages &amp; auto-translates text cleanly.{limit_line}\n\n"
            f"👇 Select your output voice language below:</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=_tts_main_lang_markup(),
        reply_to_message_id=msg_id,
    )
    if res and res.get("ok"):
        tts_sessions[user_id] = {"lang": "", "style_idx": 0, "prompt_msg_id": res["result"]["message_id"]}


async def start_ai_chat(chat_id: int, msg_id: int, user_id: int):
    tts_sessions.pop(user_id, None)
    tr_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)

    threads = await _load_user_threads(user_id)
    sess = ai_sessions.get(user_id)
    if sess and sess.get("last_btn_msg_id"):
        await _hide_buttons(chat_id, sess["last_btn_msg_id"])

    active_thread_id = uuid.uuid4().hex[:8]
    sess = {
        "thread_id": active_thread_id,
        "history": [],
        "last_btn_msg_id": None,
    }
    ai_sessions[user_id] = sess

    quota_line = ""
    if ai_limit:
        u = await ai_limit.get_usage(user_id)
        if not u["is_admin"]:
            quota_line = f"\n├─ 📊 Daily Limit: <code>{u['ai_used']}/{u['ai_limit']}</code>"

    res = await send_message(
        chat_id,
        (
            f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
            f"<blockquote>┌─ ⚡ Status: <code>Ready &amp; Listening</code>\n"
            f"├─ 🗂️ Saved Prompts: <code>{len(threads)}/{MAX_SAVED_THREADS}</code>{quota_line}\n"
            f"└─ 💡 Send any question, code, or photo right here!</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup=_ai_three_buttons(),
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
        await _send_translation_result(chat_id, msg_id, user_id, source_text, target_lang, interactive=False)
        return

    inline_text = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
    pending_text = inline_text or r_text

    tts_sessions.pop(user_id, None)
    ai_sessions.pop(user_id, None)
    gif_sessions.pop(user_id, None)

    if pending_text:
        prompt = (
            f"<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n"
            f"<blockquote>📝 <i>{html.escape(pending_text[:120])}</i>\n\n"
            f"Select target language to translate now:</blockquote>"
        )
    else:
        prompt = (
            f"<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n"
            f"<blockquote>Select target language from below (20+ supported):</blockquote>"
        )

    res = await send_message(
        chat_id,
        prompt,
        parse_mode="HTML",
        reply_markup=_tr_main_markup(),
        reply_to_message_id=msg_id,
    )
    tr_sessions[user_id] = {
        "target_lang": "",
        "pending_text": pending_text[:3000],
        "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
        "last_btn_msg_id": None,
    }


async def _send_translation_result(chat_id: int, msg_id: int, user_id: int, source_text: str, target_lang: str, interactive: bool = False):
    await send_chat_action(chat_id, "typing")
    translated, src_lang = await translate_text_pro(source_text[:3000], target_lang)
    if translated:
        last_tr_texts[user_id] = translated
        if interactive:
            kb = _tr_result_markup(translated)
        else:
            if len(translated) <= 256:
                kb = {"inline_keyboard": [[{"text": "Copy", "copy_text": {"text": translated}, "style": "success"}], [config.CLOSE_BUTTON]]}
            else:
                kb = {"inline_keyboard": [[{"text": "Copy", "callback_data": "ais_tr_copy", "style": "success"}], [config.CLOSE_BUTTON]]}

        res = await send_message(
            chat_id,
            (
                f"<blockquote>🌐 <b>Translation ({html.escape(str(src_lang))} → {html.escape(target_lang)})</b></blockquote>\n"
                f"<blockquote>{html.escape(translated)}</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=kb,
            reply_to_message_id=msg_id,
        )
        if interactive and user_id in tr_sessions and res and res.get("ok"):
            tr_sessions[user_id]["last_btn_msg_id"] = res["result"]["message_id"]
    else:
        await send_message(
            chat_id,
            "<blockquote>❌ Translation failed right now. Please try again.</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            reply_to_message_id=msg_id,
        )


async def start_gif_studio(chat_id: int, msg_id: int, user_id: int, msg: dict):
    old_sess = gif_sessions.get(user_id)
    if old_sess and old_sess.get("prompt_msg_id"):
        try:
            await delete_message(chat_id, old_sess["prompt_msg_id"])
        except Exception:
            pass

    target_m = msg if (msg.get("video") or msg.get("animation")) else (msg.get("reply_to_message") or {})
    v_obj = target_m.get("video") or target_m.get("animation")
    if v_obj and v_obj.get("file_id"):
        fsize = v_obj.get("file_size") or 0
        if fsize > 20 * 1024 * 1024:
            gif_sessions.pop(user_id, None)
            await send_message(
                chat_id,
                "<blockquote>⚠️ <b>Video Too Large!</b></blockquote>\n<blockquote>Telegram allows bots to process videos up to <b>20 MB</b>. Please send a smaller clip.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return
        res = await send_message(
            chat_id,
            (
                f"<blockquote>🎞️ <b>HD Video to GIF Studio</b></blockquote>\n"
                f"<blockquote>Select your preferred GIF output format below:</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "🎬 HD Animation", "callback_data": "ais_gif_go:mp4", "style": "success"}],
                    [{"text": "🖼️ Classic GIF", "callback_data": "ais_gif_go:gif", "style": "primary"}],
                    [{"text": "❌ Cancel", "callback_data": "ais_gif_cancel", "style": "danger"}],
                ]
            },
            reply_to_message_id=msg_id,
        )
        gif_sessions[user_id] = {
            "file_id": v_obj["file_id"],
            "duration": v_obj.get("duration") or 0,
            "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
        }
        return

    res = await send_message(
        chat_id,
        (
            f"<blockquote>🎞️ <b>HD Video to GIF Mode</b></blockquote>\n"
            f"<blockquote>Send any video (under 20MB) now to convert it into an HD GIF!</blockquote>"
        ),
        parse_mode="HTML",
        reply_markup={"inline_keyboard": [[{"text": "❌ Cancel", "callback_data": "ais_gif_cancel", "style": "danger"}]]},
        reply_to_message_id=msg_id,
    )
    gif_sessions[user_id] = {
        "awaiting_video": True,
        "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
    }


def _convert_video_sync(video_bytes: bytes, mode: str) -> tuple:
    try:
        import subprocess
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return b"", "Video engine (imageio-ffmpeg) is not installed on server."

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
                "-threads",
                "2",
                "-t",
                "10",
                "-i",
                in_path,
                "-vf",
                "fps=12,scale='min(540,iw)':-1:flags=lanczos,split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3",
                "-loop",
                "0",
                out_path,
            ]
        else:
            cmd = [
                ffmpeg_exe,
                "-y",
                "-threads",
                "2",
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
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=75)
        if proc.returncode != 0 or not os.path.exists(out_path):
            return b"", "Video format unsupported or conversion failed."
        out_size = os.path.getsize(out_path)
        if out_size <= 0:
            return b"", "Generated GIF file was empty."
        if out_size > config.MAX_UPLOAD_BYTES:
            return b"", f"Output size ({out_size // (1024 * 1024)}MB) exceeds {config.MAX_UPLOAD_MB}MB limit. Choose HD Animation or a shorter clip."
        with open(out_path, "rb") as f:
            return f.read(), ""
    except subprocess.TimeoutExpired:
        return b"", "Conversion took too long. Try HD Animation or send a shorter clip (under 10s)."
    except Exception:
        return b"", "Unexpected error during video conversion."
    finally:
        for p in glob.glob(f"/tmp/gif_*_{uid}.*"):
            try:
                os.remove(p)
            except Exception:
                pass


async def handle_callback(cq: dict, chat_id: int, msg_id: int, user_id: int, data: str) -> bool:
    if not data.startswith("ais_"):
        return False

    if data == "ais_tts_cancel":
        tts_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Voice Studio Closed", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        await send_message(
            chat_id,
            "<blockquote>👋 <b>Exited NexusMeta-AI Voice Studio.</b>\nSend <code>/tts</code> anytime to start again!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_tts_voice_cancel":
        tts_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Voice Studio Closed", show_alert=False)
        await _hide_buttons(chat_id, msg_id)
        await send_message(
            chat_id,
            "<blockquote>👋 <b>Exited NexusMeta-AI Voice Studio.</b>\nSend <code>/tts</code> anytime to start again!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_tts_home":
        tts_sessions[user_id] = {"lang": "", "style_idx": 0, "prompt_msg_id": msg_id}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🎙️ <b>NexusMeta-AI Voice Studio</b></blockquote>\n<blockquote>Select your output voice language below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_main_lang_markup(),
        )
        return True

    if data == "ais_tts_restart":
        tts_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "", show_alert=False)
        await _hide_buttons(chat_id, msg_id)
        await start_tts_studio(chat_id, msg_id, user_id)
        return True

    if data == "ais_tts_all_langs":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🌐 <b>All Voice Languages (10)</b></blockquote>\n<blockquote>Choose any language below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_all_langs_markup(),
        )
        return True

    if data.startswith("ais_tts_lang:"):
        lang_code = data.split(":", 1)[1]
        if lang_code not in TTS_LANGS:
            return True
        cfg = TTS_LANGS[lang_code]
        await answer_callback_query(cq["id"], f"✅ {cfg['name']}", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        res = await send_message(
            chat_id,
            f"<blockquote>🎙️ <b>{cfg['label']} • Choose Voice Style</b></blockquote>\n<blockquote>Select your favorite AI voice style below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_styles_markup(lang_code, page=0),
        )
        tts_sessions[user_id] = {"lang": "", "style_idx": 0, "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None}
        return True

    if data.startswith("ais_tts_styles:"):
        lang_code = data.split(":", 1)[1]
        if lang_code not in TTS_LANGS:
            return True
        cfg = TTS_LANGS[lang_code]
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>🎙️ <b>{cfg['label']} • Choose Voice Style</b></blockquote>\n<blockquote>Select your favorite AI voice style below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_styles_markup(lang_code, page=0),
        )
        tts_sessions[user_id] = {"lang": "", "style_idx": 0, "prompt_msg_id": msg_id}
        return True

    if data.startswith("ais_tts_vpage:"):
        _, lang_code, p_str = data.split(":", 2)
        if lang_code not in TTS_LANGS:
            return True
        page = int(p_str) if p_str.isdigit() else 0
        cfg = TTS_LANGS[lang_code]
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>🎙️ <b>{cfg['label']} • Voice Styles</b></blockquote>\n<blockquote>Select your favorite AI voice style below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tts_styles_markup(lang_code, page=page),
        )
        return True

    if data.startswith("ais_tts_pick:"):
        _, lang_code, voice_id = data.split(":", 2)
        if lang_code not in TTS_LANGS:
            return True
        cfg = TTS_LANGS[lang_code]
        v_idx = 0
        v_obj = cfg["voices"][0]
        for idx, v in enumerate(cfg["voices"]):
            if v["id"] == voice_id:
                v_idx = idx
                v_obj = v
                break
        await answer_callback_query(cq["id"], f"🎭 {v_obj['label']}", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        res = await send_message(
            chat_id,
            (
                f"<blockquote>🎙️ <b>NexusMeta-AI Voice Ready</b></blockquote>\n"
                f"<blockquote>┌─ 🌐 Language: <code>{cfg['name']}</code>\n"
                f"├─ 🎭 Style: <code>{html.escape(v_obj['label'])}</code>\n"
                f"└─ ✍️ Send any text now to generate audio!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tts_ready_markup(lang_code),
        )
        tts_sessions[user_id] = {
            "lang": lang_code,
            "style_idx": v_idx,
            "voice_label": v_obj["label"],
            "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
        }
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

    if data == "ais_ai_prompts":
        threads = await _load_user_threads(user_id)
        await answer_callback_query(cq["id"], "", show_alert=False)
        rows = []
        for idx, t in enumerate(threads):
            rows.append([{"text": f"💬 {idx + 1}. {t['title'][:28]}", "callback_data": f"ais_ai_open:{idx}", "style": "primary"}])
        rows.append([{"text": "➕ Start New Prompt", "callback_data": "ais_ai_new", "style": "success"}])
        rows.append([{"text": "🔙 Back", "callback_data": "ais_ai_back_panel", "style": "danger"}])

        if threads:
            lines = [f"<b>{i + 1}.</b> <code>{html.escape(t['title'][:45])}</code> ({len(t.get('messages', [])) // 2} turns)" for i, t in enumerate(threads)]
            body = "\n".join(lines)
        else:
            body = "<i>No saved prompts in database yet. Start chatting to save up to 3 prompts!</i>"

        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>🗂️ <b>Saved Prompts (Last {MAX_SAVED_THREADS})</b></blockquote>\n<blockquote>{body}</blockquote>\n<blockquote>👇 Tap any prompt to continue talking in that chat:</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": rows},
        )
        return True

    if data == "ais_ai_new":
        sess = ai_sessions.setdefault(user_id, {"thread_id": "", "history": [], "last_btn_msg_id": msg_id})
        sess["thread_id"] = uuid.uuid4().hex[:8]
        sess["history"] = []
        sess["last_btn_msg_id"] = msg_id
        await answer_callback_query(cq["id"], "✨ New prompt started", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🤖 <b>NexusMeta AI • New Chat Ready</b></blockquote>\n<blockquote>Send your question, code, or photo right here!</blockquote>",
            parse_mode="HTML",
            reply_markup=_ai_three_buttons(),
        )
        return True

    if data.startswith("ais_ai_open:"):
        idx_str = data.split(":", 1)[1]
        threads = await _load_user_threads(user_id)
        idx = int(idx_str) if idx_str.isdigit() else -1
        if idx < 0 or idx >= len(threads):
            await answer_callback_query(cq["id"], "⚠️ Prompt not found.", show_alert=True)
            return True
        picked = threads[idx]
        sess = ai_sessions.setdefault(user_id, {"thread_id": "", "history": [], "last_btn_msg_id": msg_id})
        sess["thread_id"] = picked["id"]
        sess["history"] = list(picked.get("messages", []))
        sess["last_btn_msg_id"] = msg_id

        preview_lines = []
        for m in picked.get("messages", [])[-4:]:
            who = "👤 You" if m.get("role") == "user" else "🤖 AI"
            snippet = html.escape(str(m.get("content") or "")[:120]).replace("\n", " ")
            preview_lines.append(f"<b>{who}:</b> {snippet}")
        preview_txt = "\n".join(preview_lines) or "<i>Empty thread</i>"

        await answer_callback_query(cq["id"], "✅ Prompt loaded!", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>💬 <b>Resumed: {html.escape(picked['title'][:40])}</b></blockquote>\n"
                f"<blockquote>{preview_txt}</blockquote>\n"
                f"<blockquote>✍️ Continue chatting below—memory for this prompt is active!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_ai_three_buttons(),
        )
        return True

    if data == "ais_ai_back_panel":
        threads = await _load_user_threads(user_id)
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            (
                f"<blockquote>🤖 <b>NexusMeta AI • ChatBox Active</b></blockquote>\n"
                f"<blockquote>┌─ 🗂️ Saved Prompts: <code>{len(threads)}/{MAX_SAVED_THREADS}</code>\n"
                f"└─ 💡 Send your next message below!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_ai_three_buttons(),
        )
        return True

    if data == "ais_ai_clear_ask":
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>⚠️ <b>Clear All Saved Memory?</b></blockquote>\n<blockquote>This will permanently delete all saved prompts &amp; chat history from the database!</blockquote>",
            parse_mode="HTML",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "✅ Confirm Clear", "callback_data": "ais_ai_clear_ok", "style": "danger"}],
                    [{"text": "🔙 Cancel", "callback_data": "ais_ai_back_panel", "style": "primary"}],
                ]
            },
        )
        return True

    if data == "ais_ai_clear_ok":
        await _clear_user_threads(user_id)
        sess = ai_sessions.setdefault(user_id, {"thread_id": uuid.uuid4().hex[:8], "history": [], "last_btn_msg_id": msg_id})
        sess["thread_id"] = uuid.uuid4().hex[:8]
        sess["history"] = []
        sess["last_btn_msg_id"] = msg_id
        await answer_callback_query(cq["id"], "🧹 All memory cleared from database!", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🧹 <b>Memory Cleared!</b></blockquote>\n<blockquote>All saved prompts and database history have been removed.\nSend a new message to start fresh!</blockquote>",
            parse_mode="HTML",
            reply_markup=_ai_three_buttons(),
        )
        return True

    if data == "ais_tr_cancel":
        tr_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Translator Closed", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        await send_message(
            chat_id,
            "<blockquote>👋 <b>Exited NexusMeta AI Translator.</b>\nSend <code>/tr</code> anytime to start again!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_tr_res_cancel":
        sess = tr_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Translator Closed", show_alert=False)
        await _hide_buttons(chat_id, msg_id)
        if sess and sess.get("last_btn_msg_id") and sess["last_btn_msg_id"] != msg_id:
            await _hide_buttons(chat_id, sess["last_btn_msg_id"])
        await send_message(
            chat_id,
            "<blockquote>👋 <b>Exited NexusMeta AI Translator.</b>\nSend <code>/tr</code> anytime to start again!</blockquote>",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_tr_copy":
        txt = last_tr_texts.get(user_id) or ""
        if not txt:
            await answer_callback_query(cq["id"], "⚠️ Translation expired.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "", show_alert=False)
        await send_message(
            chat_id,
            f"<code>{html.escape(txt[:3900])}</code>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        return True

    if data == "ais_tr_home":
        sess = tr_sessions.setdefault(user_id, {"target_lang": "", "pending_text": "", "prompt_msg_id": msg_id, "last_btn_msg_id": None})
        sess["target_lang"] = ""
        sess["prompt_msg_id"] = msg_id
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            "<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n<blockquote>Select target language from below (20+ supported):</blockquote>",
            parse_mode="HTML",
            reply_markup=_tr_main_markup(),
        )
        return True

    if data == "ais_tr_home_new":
        await answer_callback_query(cq["id"], "", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        res = await send_message(
            chat_id,
            "<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n<blockquote>Select target language from below (20+ supported):</blockquote>",
            parse_mode="HTML",
            reply_markup=_tr_main_markup(),
        )
        tr_sessions[user_id] = {
            "target_lang": "",
            "pending_text": "",
            "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
            "last_btn_msg_id": None,
        }
        return True

    if data == "ais_tr_change":
        sess = tr_sessions.get(user_id) or {}
        await answer_callback_query(cq["id"], "", show_alert=False)
        await _hide_buttons(chat_id, msg_id)
        if sess.get("last_btn_msg_id") and sess["last_btn_msg_id"] != msg_id:
            await _hide_buttons(chat_id, sess["last_btn_msg_id"])
        res = await send_message(
            chat_id,
            "<blockquote>🌐 <b>NexusMeta AI Translator</b></blockquote>\n<blockquote>Select new target language below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tr_main_markup(),
        )
        tr_sessions[user_id] = {
            "target_lang": "",
            "pending_text": "",
            "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
            "last_btn_msg_id": None,
        }
        return True

    if data.startswith("ais_tr_more:"):
        p_str = data.split(":", 1)[1]
        page = 1 if p_str == "1" else 0
        await answer_callback_query(cq["id"], "", show_alert=False)
        await edit_message_text(
            chat_id,
            msg_id,
            f"<blockquote>🌐 <b>All Supported Languages ({page + 1}/2)</b></blockquote>\n<blockquote>Choose any of the 20 languages below:</blockquote>",
            parse_mode="HTML",
            reply_markup=_tr_more_markup(page=page),
        )
        return True

    if data.startswith("ais_tr_lang:"):
        lang_code = data.split(":", 1)[1]
        sess = tr_sessions.get(user_id) or {"target_lang": "", "pending_text": "", "prompt_msg_id": None, "last_btn_msg_id": None}
        pending = sess.get("pending_text") or ""
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        if pending:
            tr_sessions.pop(user_id, None)
            await answer_callback_query(cq["id"], "🌐 Translating...", show_alert=False)
            await _send_translation_result(chat_id, msg_id, user_id, pending, lang_code, interactive=False)
            return True

        lang_label = TR_NAME_MAP.get(lang_code, lang_code.upper())
        await answer_callback_query(cq["id"], f"✅ {lang_label}", show_alert=False)
        res = await send_message(
            chat_id,
            (
                f"<blockquote>🌐 <b>Translator Ready • {html.escape(lang_label)}</b></blockquote>\n"
                f"<blockquote>✍️ Send any text now and I will translate it into <b>{html.escape(lang_label)}</b>!</blockquote>"
            ),
            parse_mode="HTML",
            reply_markup=_tr_ready_markup(),
        )
        tr_sessions[user_id] = {
            "target_lang": lang_code,
            "pending_text": "",
            "prompt_msg_id": res["result"]["message_id"] if (res and res.get("ok")) else None,
            "last_btn_msg_id": sess.get("last_btn_msg_id"),
        }
        return True

    if data == "ais_gif_cancel":
        gif_sessions.pop(user_id, None)
        await answer_callback_query(cq["id"], "❌ Cancelled", show_alert=False)
        try:
            await delete_message(chat_id, msg_id)
        except Exception:
            pass
        return True

    if data.startswith("ais_gif_go:"):
        mode = data.split(":", 1)[1]
        sess = gif_sessions.pop(user_id, None)
        if not sess or not sess.get("file_id"):
            await answer_callback_query(cq["id"], "⚠️ Video expired. Send /gif again.", show_alert=True)
            return True
        await answer_callback_query(cq["id"], "🎞️ Starting conversion...", show_alert=False)

        stop_anim = asyncio.Event()
        stage = {"pct": 15, "label": "Downloading video..."}

        async def _animate_gif():
            frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
            i = 0
            while not stop_anim.is_set():
                try:
                    await asyncio.wait_for(stop_anim.wait(), timeout=1.1)
                    break
                except asyncio.TimeoutError:
                    i += 1
                    if stage["pct"] < 85 and stage["label"].startswith("Converting"):
                        stage["pct"] = min(85, stage["pct"] + 8)
                    f = frames[i % len(frames)]
                    try:
                        await edit_message_text(
                            chat_id,
                            msg_id,
                            (
                                f"<blockquote>🎞️ <b>HD GIF Progress</b></blockquote>\n"
                                f"<blockquote><code>{f}</code> {html.escape(stage['label'])}\n"
                                f"<code>{_make_bar(stage['pct'])}</code> <b>{stage['pct']}%</b></blockquote>"
                            ),
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass

        try:
            await edit_message_text(
                chat_id,
                msg_id,
                (
                    f"<blockquote>🎞️ <b>HD GIF Progress</b></blockquote>\n"
                    f"<blockquote><code>⠋</code> Downloading video...\n"
                    f"<code>{_make_bar(15)}</code> <b>15%</b></blockquote>"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

        anim_task = asyncio.create_task(_animate_gif())
        err_reason = ""
        out_bytes = b""
        try:
            await send_chat_action(chat_id, "upload_video")
            raw = await download_tg_file_bytes(sess["file_id"], max_bytes=20 * 1024 * 1024)
            if not raw:
                err_reason = "Video is larger than 20MB or failed to download from Telegram."
            else:
                stage["pct"] = 40
                stage["label"] = "Converting to HD GIF..."
                out_bytes, err_reason = await asyncio.to_thread(_convert_video_sync, raw, mode)
        finally:
            stop_anim.set()
            await anim_task

        if not out_bytes:
            await edit_message_text(
                chat_id,
                msg_id,
                f"<blockquote>❌ <b>Conversion Failed</b></blockquote>\n<blockquote>{html.escape(err_reason or 'Could not convert this video.')}</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
            return True

        try:
            await edit_message_text(
                chat_id,
                msg_id,
                (
                    f"<blockquote>🎞️ <b>HD GIF Ready</b></blockquote>\n"
                    f"<blockquote><code>✓</code> Uploading to Telegram...\n"
                    f"<code>{_make_bar(100)}</code> <b>100%</b></blockquote>"
                ),
                parse_mode="HTML",
            )
            await asyncio.sleep(0.25)
        except Exception:
            pass

        ext = "gif" if mode == "gif" else "mp4"
        ctype = "image/gif" if mode == "gif" else "video/mp4"
        send_res = await send_file_bytes(
            "sendAnimation",
            "animation",
            chat_id,
            out_bytes,
            f"nexusmeta_hd.{ext}",
            ctype,
            caption=f"<blockquote>🎞️ <b>HD GIF Ready</b> • <i>{config.BOT_NAME}</i></blockquote>",
            reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
        )
        if not send_res or not send_res.get("ok"):
            await edit_message_text(
                chat_id,
                msg_id,
                "<blockquote>❌ <b>Upload Failed</b></blockquote>\n<blockquote>Telegram rejected the file. Try HD Animation (MP4) or a shorter clip.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
            )
            return True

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

    if user_id in tts_sessions and tts_sessions[user_id].get("lang") and text:
        sess = tts_sessions[user_id]
        if ai_limit:
            allowed, used, lim = await ai_limit.check_and_consume(user_id, "tts")
            if not allowed:
                await send_message(
                    chat_id,
                    f"<blockquote>⚠️ <b>Daily Audio Limit Reached ({used}/{lim})</b></blockquote>\n<blockquote>Please try again tomorrow!</blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [_tts_audio_done_markup()["inline_keyboard"][1]]},
                    reply_to_message_id=msg_id,
                )
                return True

        if sess.get("prompt_msg_id"):
            try:
                await delete_message(chat_id, sess["prompt_msg_id"])
            except Exception:
                pass
            sess["prompt_msg_id"] = None

        stop_anim = asyncio.Event()
        prog_res = await send_message(
            chat_id,
            f"<blockquote>🎙️ <b>Generating Audio...</b></blockquote>\n<blockquote><code>⠋</code> <code>{_make_bar(20)}</code> <b>20%</b></blockquote>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        prog_id = prog_res["result"]["message_id"] if (prog_res and prog_res.get("ok")) else None

        async def _animate_tts():
            frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
            pcts = [35, 55, 75, 90]
            i = 0
            while not stop_anim.is_set() and prog_id:
                try:
                    await asyncio.wait_for(stop_anim.wait(), timeout=0.9)
                    break
                except asyncio.TimeoutError:
                    p = pcts[min(i, len(pcts) - 1)]
                    f = frames[i % len(frames)]
                    i += 1
                    try:
                        await edit_message_text(
                            chat_id,
                            prog_id,
                            f"<blockquote>🎙️ <b>Generating Audio...</b></blockquote>\n<blockquote><code>{f}</code> <code>{_make_bar(p)}</code> <b>{p}%</b></blockquote>",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass

        anim_task = asyncio.create_task(_animate_tts())
        try:
            await send_chat_action(chat_id, "record_voice")
            audio_bytes, style_lbl, spoken_lang = await synthesize_voice(text, sess["lang"], sess["style_idx"])
        finally:
            stop_anim.set()
            await anim_task

        if not audio_bytes:
            err_t = "<blockquote>❌ Could not generate audio for this text. Please try again.</blockquote>"
            if prog_id:
                await edit_message_text(chat_id, prog_id, err_t, parse_mode="HTML", reply_markup=_tts_audio_done_markup())
            else:
                await send_message(chat_id, err_t, parse_mode="HTML", reply_markup=_tts_audio_done_markup(), reply_to_message_id=msg_id)
            return True

        if prog_id:
            try:
                await edit_message_text(
                    chat_id,
                    prog_id,
                    f"<blockquote>🎙️ <b>Audio Ready</b></blockquote>\n<blockquote><code>✓</code> <code>{_make_bar(100)}</code> <b>100%</b></blockquote>",
                    parse_mode="HTML",
                )
                await asyncio.sleep(0.25)
                await delete_message(chat_id, prog_id)
            except Exception:
                pass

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
                f"<blockquote>🌐 <b>Lang:</b> <code>{html.escape(spoken_lang)}</code> • 🎭 <code>{html.escape(style_lbl)}</code></blockquote>"
            ),
            reply_to_message_id=msg_id,
            reply_markup=_tts_audio_done_markup(),
        )
        return True

    if user_id in tr_sessions and tr_sessions[user_id].get("target_lang") and text:
        sess = tr_sessions[user_id]
        if sess.get("prompt_msg_id"):
            try:
                await delete_message(chat_id, sess["prompt_msg_id"])
            except Exception:
                pass
            sess["prompt_msg_id"] = None
        if sess.get("last_btn_msg_id"):
            await _hide_buttons(chat_id, sess["last_btn_msg_id"])
            sess["last_btn_msg_id"] = None
        await _send_translation_result(chat_id, msg_id, user_id, text, sess["target_lang"], interactive=True)
        return True

    if user_id in ai_sessions:
        sess = ai_sessions[user_id]
        image_bytes = None
        if msg.get("photo"):
            image_bytes = await download_tg_file_bytes(msg["photo"][-1]["file_id"], max_bytes=10 * 1024 * 1024)
        user_prompt = text.strip() or ("Analyze this image and explain in detail." if image_bytes else "")
        if not user_prompt:
            return False

        if ai_limit:
            allowed, used, lim = await ai_limit.check_and_consume(user_id, "ai")
            if not allowed:
                await send_message(
                    chat_id,
                    f"<blockquote>⚠️ <b>Daily AI Chat Limit Reached ({used}/{lim})</b></blockquote>\n<blockquote>Please come back tomorrow!</blockquote>",
                    parse_mode="HTML",
                    reply_markup=_ai_three_buttons(),
                    reply_to_message_id=msg_id,
                )
                return True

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
        threads = await _load_user_threads(user_id)
        cross_ctx = _build_cross_chat_context(threads, sess["thread_id"])
        full_system = AI_SYSTEM_PROMPT + cross_ctx

        history = list(sess["history"][-14:])
        history.append({"role": "user", "content": user_prompt})

        try:
            reply_text = await ask_nexus_ai(history, full_system, image_bytes=image_bytes)
        finally:
            stop_anim.set()
            await anim_task

        if not reply_text:
            err_msg = "<blockquote>⚠️ <b>NexusMeta AI is temporarily busy.</b> Please try again in a moment.</blockquote>"
            if wait_id:
                await edit_message_text(chat_id, wait_id, err_msg, parse_mode="HTML", reply_markup=_ai_three_buttons())
                sess["last_btn_msg_id"] = wait_id
            else:
                er = await send_message(chat_id, err_msg, parse_mode="HTML", reply_markup=_ai_three_buttons(), reply_to_message_id=msg_id)
                if er and er.get("ok"):
                    sess["last_btn_msg_id"] = er["result"]["message_id"]
            return True

        sess["history"].append({"role": "user", "content": user_prompt})
        sess["history"].append({"role": "assistant", "content": reply_text})
        if len(sess["history"]) > 16:
            sess["history"] = sess["history"][-16:]

        existing_idx = next((i for i, t in enumerate(threads) if t["id"] == sess["thread_id"]), -1)
        if existing_idx >= 0:
            thread_obj = threads.pop(existing_idx)
            thread_obj["messages"] = list(sess["history"])
            thread_obj["updated_at"] = int(time.time())
        else:
            title_clean = re.sub(r"\s+", " ", user_prompt).strip()[:45]
            thread_obj = {
                "id": sess["thread_id"],
                "title": title_clean or "New Chat",
                "messages": list(sess["history"]),
                "updated_at": int(time.time()),
            }
        threads.insert(0, thread_obj)
        await _save_user_threads(user_id, threads)

        reply_kb = _ai_three_buttons()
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

        return True

    return False
