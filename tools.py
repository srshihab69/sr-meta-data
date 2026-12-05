import asyncio
import io
import ipaddress
import socket
from urllib.parse import quote, urljoin, urlparse

import edge_tts
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont
import qrcode

import config
from telegram_api import get_session

SHORTENER_DOMAINS = (
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "cutt.ly",
    "is.gd",
    "rb.gy",
    "shorturl.at",
    "ow.ly",
    "rebrand.ly",
    "goo.gl",
)

UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER = "abcdefghijklmnopqrstuvwxyz"
DIGITS = "0123456789"

FONT_MAPS = {
    "Bold": (
        "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙",
        "𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳",
        "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗",
    ),
    "Italic": (
        "𝐴𝐵𝐶𝐷𝐸𝐹𝐺𝐻𝐼𝐽𝐾𝐿𝑀𝑁𝑂𝑃𝑄𝑅𝑆𝑇𝑈𝑉𝑊𝑋𝑌𝑍",
        "𝑎𝑏𝑐𝑑𝑒𝑓𝑔ℎ𝑖𝑗𝑘𝑙𝑚𝑛𝑜𝑝𝑞𝑟𝑠𝑡𝑢𝑣𝑤𝑥𝑦𝑧",
        DIGITS,
    ),
    "Bold Italic": (
        "𝑨𝑩𝑪𝑫𝑬𝑭𝑮𝑯𝑰𝑱𝑲𝑳𝑴𝑵𝑶𝑷𝑸𝑹𝑺𝑻𝑼𝑽𝑾𝑿𝒀𝒁",
        "𝒂𝒃𝒄𝒅𝒆𝒇𝒈𝒉𝒊𝒋𝒌𝒍𝒎𝒏𝒐𝒑𝒒𝒓𝒔𝒕𝒖𝒗𝒘𝒙𝒚𝒛",
        DIGITS,
    ),
    "Monospace": (
        "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉",
        "𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣",
        "𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿",
    ),
    "Double Struck": (
        "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ",
        "𝕒𝕓𝕔𝕕𝕖𝕗𝕘𝕙𝕚𝕛𝕜𝕝𝕞𝕟𝕠𝕡𝕢𝕣𝕤𝕥𝕦𝕧𝕨𝕩𝕪𝕫",
        "𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡",
    ),
    "Small Caps": (
        UPPER,
        "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
        DIGITS,
    ),
    "Circled": (
        "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏ",
        "ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ",
        "⓪①②③④⑤⑥⑦⑧⑨",
    ),
}

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def is_shortener_url(text: str) -> bool:
    low = text.lower()
    return any(f"://{d}/" in low or f".{d}/" in low for d in SHORTENER_DOMAINS)


def stylize_text(text: str) -> list:
    results = []
    for style_name, (u_map, l_map, d_map) in FONT_MAPS.items():
        table = str.maketrans(UPPER + LOWER + DIGITS, u_map + l_map + d_map)
        results.append((style_name, text.translate(table)))
    return results


def generate_qr_bytes(content: str) -> bytes:
    qr = qrcode.QRCode(border=2, box_size=10)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def photo_to_sticker_bytes(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    img.thumbnail((512, 512), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=92)
    return buf.getvalue()


def sticker_to_png_bytes(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _get_footer_font(size: int):
    for font_name in (
        "DejaVuSans.ttf",
        "arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ):
        try:
            return ImageFont.truetype(font_name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def images_to_pdf_bytes(images_bytes: list, footer_text: str = "Powered by NexusMeta X") -> bytes:
    pil_images = []
    for raw in images_bytes:
        try:
            img = Image.open(io.BytesIO(raw))
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb_img = bg
            else:
                rgb_img = img.convert("RGB")

            if footer_text:
                w, h = rgb_img.size
                footer_h = max(36, int(w * 0.055))
                canvas = Image.new("RGB", (w, h + footer_h), (248, 250, 252))
                canvas.paste(rgb_img, (0, 0))

                draw = ImageDraw.Draw(canvas)
                draw.line([(0, h), (w, h)], fill=(220, 225, 230), width=max(1, footer_h // 25))

                font_size = max(12, int(footer_h * 0.42))
                font = _get_footer_font(font_size)
                bbox = draw.textbbox((0, 0), footer_text, font=font)
                text_w = bbox[2] - bbox[0]
                text_h = bbox[3] - bbox[1]
                text_x = (w - text_w) // 2
                text_y = h + (footer_h - text_h) // 2 - bbox[1]
                draw.text((text_x, text_y), footer_text, fill=(100, 116, 139), font=font)

                rgb_img = canvas

            pil_images.append(rgb_img)
        except Exception:
            continue
    if not pil_images:
        return b""
    buf = io.BytesIO()
    first = pil_images[0]
    rest = pil_images[1:]
    first.save(buf, format="PDF", save_all=True, append_images=rest)
    return buf.getvalue()


def tts_to_mp3_bytes(text: str, lang: str = "en") -> bytes:
    tts = gTTS(text=text, lang=lang)
    buf = io.BytesIO()
    tts.write_to_fp(buf)
    return buf.getvalue()


def _has_bengali(text: str) -> bool:
    return any("\u0980" <= ch <= "\u09FF" for ch in text)


async def generate_styled_tts(text: str, style_id: str) -> tuple:
    style_cfg = next((s for s in config.TTS_STYLES if s["id"] == style_id), config.TTS_STYLES[0])
    is_bn = _has_bengali(text)
    voice = style_cfg["voice"]
    if voice == "auto_male":
        voice = "bn-BD-PradeepNeural" if is_bn else "en-US-AndrewMultilingualNeural"
    elif voice == "auto_female":
        voice = "bn-BD-NabanitaNeural" if is_bn else "en-US-JennyNeural"

    try:
        comm = edge_tts.Communicate(
            text,
            voice,
            rate=style_cfg["rate"],
            pitch=style_cfg["pitch"],
        )
        chunks = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        audio_bytes = b"".join(chunks)
        if audio_bytes:
            return audio_bytes, style_cfg["label"]
    except Exception:
        pass

    fallback_lang = style_cfg["fallback_lang"]
    if fallback_lang == "auto":
        fallback_lang = "bn" if is_bn else "en"
    try:
        audio_bytes = await asyncio.to_thread(tts_to_mp3_bytes, text, fallback_lang)
        return audio_bytes, f"{style_cfg['label']} (Fallback)"
    except Exception:
        return None, style_cfg["label"]


async def translate_text(text: str, target_lang: str = "bn"):
    session = get_session()
    if session is None:
        return None, None
    hdrs = {"User-Agent": BROWSER_UA, "Accept": "application/json"}

    try:
        url1 = (
            f"https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=auto&tl={quote(target_lang)}&dt=t&q={quote(text)}"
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
            f"?client=dict-chrome-ex&sl=auto&tl={quote(target_lang)}&q={quote(text)}"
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
        src_guess = "bn" if _has_bengali(text) else "en"
        if src_guess == target_lang:
            src_guess = "en" if target_lang != "en" else "bn"
        url3 = (
            f"https://api.mymemory.translated.net/get"
            f"?q={quote(text[:500])}&langpair={quote(src_guess)}|{quote(target_lang)}"
        )
        async with session.get(url3, headers=hdrs) as resp:
            if resp.status == 200:
                data = await resp.json(content_type=None)
                translated = (data or {}).get("responseData", {}).get("translatedText")
                if translated:
                    return translated, src_guess
    except Exception:
        pass

    return None, None


def _is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return False
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


async def unshorten_url(start_url: str, max_hops: int = 10) -> dict:
    session = get_session()
    current = start_url
    hops = 0
    status_code = 0
    if session is None or not _is_safe_public_url(current):
        return {"final_url": current, "hops": 0, "status": 0}

    try:
        for _ in range(max_hops):
            async with session.get(
                current,
                allow_redirects=False,
                headers={"User-Agent": BROWSER_UA},
            ) as resp:
                status_code = resp.status
                loc = resp.headers.get("Location")
                if status_code in (301, 302, 303, 307, 308) and loc:
                    next_url = urljoin(current, loc)
                    if not _is_safe_public_url(next_url):
                        break
                    current = next_url
                    hops += 1
                else:
                    break
    except Exception:
        pass
    return {"final_url": current, "hops": hops, "status": status_code}
