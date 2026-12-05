from collections import OrderedDict
import hashlib
import html
import os
import platform
import time

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
APP_URL = os.environ.get("APP_URL", "").strip()
PORT = int(os.environ.get("PORT", 3000))
USE_POLLING = os.environ.get("USE_POLLING", "false").lower() == "true"
VERIFY_CHANNEL = os.environ.get("VERIFY_CHANNEL", "@SRmodxPremium")
FIREBASE_DB_URL = os.environ.get("FIREBASE_DB_URL", "").strip().rstrip("/")
FIREBASE_DB_SECRET = os.environ.get("FIREBASE_DB_SECRET", "").strip()
FIREBASE_SERVICE_ACCOUNT_JSON = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
YT_API_KEY = os.environ.get("YT_API_KEY", "").strip()
YT_COOKIES = os.environ.get("YT_COOKIES", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
LOG_GROUP_ID = os.environ.get("LOG_GROUP_ID", "").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_ID", "").split(",")
    if x.strip().lstrip("-").isdigit()
}

BOT_NAME = "NexusMeta X"
MAX_MEDIA_ITEMS = int(os.environ.get("MAX_MEDIA_ITEMS", 2000))
MAX_UPLOAD_MB = 45
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip() or (
    hashlib.sha256(f"nexusmeta:{BOT_TOKEN}".encode("utf-8")).hexdigest()[:48]
    if BOT_TOKEN
    else ""
)

bot_state = {
    "username": os.environ.get("BOT_USERNAME", "").strip(),
}


class LRUMediaStore(OrderedDict):
    def __init__(self, maxsize: int = MAX_MEDIA_ITEMS):
        super().__init__()
        self.maxsize = maxsize

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
            return super().get(key)
        return default

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxsize:
            self.popitem(last=False)


media_store = LRUMediaStore(MAX_MEDIA_ITEMS)
yt_search_cache = LRUMediaStore(300)
tts_cache = LRUMediaStore(300)
active_users = set()
username_cache = {}
user_id_cache = {}
pdf_sessions = {}

bot_stats = {
    "start_time": time.time(),
    "requests": 0,
    "tiktok_downloads": 0,
    "media_generated": 0,
    "yt_searches": 0,
}


def redact_secret(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    if BOT_TOKEN:
        out = out.replace(BOT_TOKEN, "[REDACTED]")
    if WEBHOOK_SECRET:
        out = out.replace(WEBHOOK_SECRET, "[REDACTED]")
    if FIREBASE_DB_SECRET:
        out = out.replace(FIREBASE_DB_SECRET, "[REDACTED]")
    if YT_API_KEY:
        out = out.replace(YT_API_KEY, "[REDACTED]")
    if GEMINI_API_KEY:
        out = out.replace(GEMINI_API_KEY, "[REDACTED]")
    if GROQ_API_KEY:
        out = out.replace(GROQ_API_KEY, "[REDACTED]")
    return out


TTS_STYLES = [
    {"id": "bn_f", "label": "🇧🇩 Bangla Girl", "voice": "bn-BD-NabanitaNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "bn_m", "label": "🇧🇩 Bangla Boy", "voice": "bn-BD-PradeepNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "bn_in", "label": "🇮🇳 Bengali Soft", "voice": "bn-IN-TanishaaNeural", "rate": "+0%", "pitch": "+2Hz", "fallback_lang": "bn", "style": "primary"},
    {"id": "en_f", "label": "🇺🇸 English Girl", "voice": "en-US-JennyNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "en_m", "label": "🇺🇸 English Boy", "voice": "en-US-AndrewMultilingualNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "uk_f", "label": "🇬🇧 British Girl", "voice": "en-GB-SoniaNeural", "rate": "+0%", "pitch": "+0Hz", "fallback_lang": "en", "style": "success"},
    {"id": "deep", "label": "🎙️ Deep Heavy", "voice": "auto_male", "rate": "-8%", "pitch": "-18Hz", "fallback_lang": "auto", "style": "primary"},
    {"id": "fast", "label": "⚡ Fast Energy", "voice": "auto_female", "rate": "+28%", "pitch": "+6Hz", "fallback_lang": "auto", "style": "primary"},
    {"id": "cute", "label": "🧸 Sweet Pitch", "voice": "auto_female", "rate": "+5%", "pitch": "+20Hz", "fallback_lang": "auto", "style": "success"},
    {"id": "calm", "label": "🌙 Calm Story", "voice": "auto_male", "rate": "-18%", "pitch": "-6Hz", "fallback_lang": "auto", "style": "success"},
]


BOT_COMMANDS = [
    {"command": "start", "description": "🚀 Start the bot"},
    {"command": "ai", "description": "🤖 Chat with NexusMeta AI"},
    {"command": "tts", "description": "🎙️ NexusMeta-AI Voice Studio"},
    {"command": "tr", "description": "🌐 Smart AI Translator"},
    {"command": "gif", "description": "🎞️ Convert video to HD GIF"},
    {"command": "pdf", "description": "📄 Merge up to 100 photos to PDF"},
    {"command": "user", "description": "👤 Get user info"},
    {"command": "chat", "description": "💬 Get group or channel info"},
    {"command": "my", "description": "👤 View your own info"},
    {"command": "info", "description": "🔎 Inspect replied message"},
    {"command": "yt", "description": "🎬 Search YouTube videos"},
    {"command": "dl", "description": "📥 Download social video"},
    {"command": "tiktok", "description": "🎵 Download TikTok video"},
    {"command": "qr", "description": "📱 Generate QR code"},
    {"command": "sticker", "description": "🎭 Convert photo to sticker"},
    {"command": "font", "description": "✨ Generate stylish fonts"},
    {"command": "id", "description": "🪪 Get ID - by username"},
    {"command": "json", "description": "🧩 Inspect raw message JSON"},
    {"command": "srmeta", "description": "▶️ Trigger media lookup"},
    {"command": "stat", "description": "📊 Check latency & status"},
    {"command": "ping", "description": "⚡ Check live API ping"},
    {"command": "help", "description": "💡 Show this help menu"},
    {"command": "sup", "description": "🛠️ Contact support & developer"},
]


STRINGS = {
    "welcome": lambda name: (
        f"<blockquote>👋 <b>Hello, {html.escape(name or 'User')}!</b></blockquote>\n"
        f"<blockquote>Welcome to <b>{BOT_NAME}!</b> Your all-in-one NexusMeta AI ChatBox, Secure Media Vault, YouTube Search &amp; Downloader, NexusMeta-AI Voice Studio, HD GIF, PDF &amp; Translator Suite. 🚀</blockquote>"
    ),
    "help": (
        f"<blockquote>👑 <b>{BOT_NAME} - Command &amp; Feature Hub</b></blockquote>\n"
        f"<blockquote expandable>🤖 <b>NexusMeta AI &amp; Voice Studio:</b>\n"
        f" · /ai - Open NexusMeta AI ChatBox (Memory + Coding + Vision)\n"
        f" · /tts - NexusMeta-AI Voice Studio (4 Languages + Styles)\n"
        f" · /tr - Interactive AI Translator (Select language buttons)\n"
        f" · /gif - Convert video into High-HD GIF / Animation</blockquote>\n"
        f"<blockquote expandable>📋 <b>Info &amp; Lookup Commands:</b>\n"
        f" · /start - Start the bot\n"
        f" · /user - Select any user or bot\n"
        f" · /chat - Select any group or channel\n"
        f" · /my - View your own profile card\n"
        f" · /info - Inspect replied message &amp; sender\n"
        f" · /id @username - Lookup profile by username\n"
        f" · /json - Inspect raw Telegram JSON\n"
        f" · /srmeta - Trigger media lookup via link</blockquote>\n"
        f"<blockquote expandable>🎬 <b>YouTube &amp; Media Tools:</b>\n"
        f" · /yt &lt;query&gt; - Search YouTube &amp; download\n"
        f" · /dl &lt;url&gt; - Download TikTok, IG, FB, X, YT\n"
        f" · /tiktok - Download TikTok video or slideshow\n"
        f" · /sticker - Convert photo to sticker\n"
        f" · /pdf - Merge up to 100 photos into a PDF\n"
        f" · /qr &lt;text&gt; - Generate a QR code image\n"
        f" · /font &lt;text&gt; - Generate stylish bio fonts</blockquote>\n"
        f"<blockquote expandable>✨ <b>Auto-Detect &amp; Vault Security:</b>\n"
        f" · Send any media for Direct &amp; Share Links + Vault Controls\n"
        f" · Set Password, Expiry, 1-Time / N-User Views &amp; Access Lock\n"
        f" · Paste your own link in chat anytime to manage or remove it\n"
        f" · Send TikTok / IG / FB / X / YT or short links directly\n"
        f" · Send Sticker to convert it into PNG with one tap\n"
        f" · Type @username or t.me/link for auto-lookup</blockquote>\n"
        f"<blockquote>📞 Support: @SRModxPremium\n"
        f"🛠️ Powered by Python 3 • @sr_premiumApp</blockquote>"
    ),
    "stat": lambda media_count, lat, uptime_str, reqs, tt_count, users_count: (
        f"<blockquote>📊 <b>{BOT_NAME} - Live Telemetry</b></blockquote>\n"
        f"<blockquote>┌─ ⚡ API Latency: <code>{lat} ms</code>\n"
        f"├─ 🤖 Status: <b>Online &amp; Active</b>\n"
        f"├─ 🕒 Uptime: <code>{uptime_str}</code>\n"
        f"├─ 👥 Active Users: <code>{users_count}</code>\n"
        f"├─ 📨 Total Requests: <code>{reqs}</code>\n"
        f"├─ 🎬 Downloads: <code>{tt_count}</code>\n"
        f"├─ 📂 Stored Media: <code>{media_count} items</code>\n"
        f"└─ 🐍 Engine: <code>Python {platform.python_version()}</code></blockquote>"
    ),
    "id_err": (
        f"<blockquote>ℹ️ <b>Use This Command</b></blockquote>\n"
        f"<blockquote>┌─ /id @username\n"
        f"└─ Or reply to any message with /id</blockquote>"
    ),
    "guide": (
        f"<blockquote>ℹ️ <b>How to use {BOT_NAME}:</b></blockquote>\n"
        f"<blockquote>┌─ 🤖 Use /ai to chat with NexusMeta AI\n"
        f"├─ 📎 Send any file to get protected Direct &amp; Share Links\n"
        f"├─ 🎬 Use /yt or send TikTok/IG/FB/X/YT links\n"
        f"├─ 🔗 Send short links (bit.ly/tinyurl) to reveal URL\n"
        f"└─ 🔍 Type @username or t.me link for lookup</blockquote>"
    ),
}

USER_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👤 Select User",
                "style": "primary",
                "request_users": {
                    "request_id": 101,
                    "user_is_bot": False,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🤖 Select Bot",
                "style": "success",
                "request_users": {
                    "request_id": 102,
                    "user_is_bot": True,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

CHAT_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👥 Select Group",
                "style": "primary",
                "request_chat": {
                    "request_id": 201,
                    "chat_is_channel": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "📢 Select Channel",
                "style": "success",
                "request_chat": {
                    "request_id": 202,
                    "chat_is_channel": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

HIDE_KEYBOARD = {"remove_keyboard": True}

CLOSE_BUTTON = {"text": "🗑️ Close", "callback_data": "close_msg", "style": "danger"}
