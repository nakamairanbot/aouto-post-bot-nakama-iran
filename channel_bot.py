# -*- coding: utf-8 -*-
"""ربات اخبار ناکاما ایران؛ دریافت خبر، ترجمه با Gemini یا SambaNova و بازبینی/انتشار."""

import html
import hashlib
import json
import os
import random
import re
import threading
import time
import tempfile
import xml.etree.ElementTree as ET
from urllib.parse import urlparse, parse_qs, unquote
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests

try:
    import psycopg
except ImportError:
    psycopg = None


# =====================================================================
# تنظیمات
# =====================================================================

# اطلاعات حساس فقط در Environment Variables هاست قرار بگیرند.
TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GEMINI_KEY = os.environ.get("GEMINI_KEY", "").strip()
GEMINI_KEY2 = os.environ.get("GEMINI_KEY2", "").strip()
GROQ_KEY = os.environ.get("GROQ_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b").strip()
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
SAMBANOVA_API_KEY = os.environ.get("SAMBANOVA_API_KEY", "").strip()
SAMBANOVA_MODEL = os.environ.get("SAMBANOVA_MODEL", "gemma-4-31B-it").strip()
SAMBANOVA_URL = "https://api.sambanova.ai/v1/chat/completions"
CLOUDFLARE_API_TOKEN = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
# دریافت خبر فقط از مسیرهای رایگان عمومی؛ هیچ API پولی فراخوانی نمی‌شود.
CLOUDFLARE_MODEL = os.environ.get("CLOUDFLARE_MODEL", "@cf/google/gemma-4-26b-a4b-it").strip()
CLOUDFLARE_FALLBACK_MODEL = "@cf/google/gemma-4-26b-a4b-it"
CLOUDFLARE_URL = (
    f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions"
    if CLOUDFLARE_ACCOUNT_ID else ""
)

CHANNEL = "@nakama_iran"
CHANNEL_NAME = "Nakama_Iran"
CHANNEL_LINK = "https://t.me/nakama_iran"
TIMEZONE = "Asia/Tehran"

# تنظیمات هوش مصنوعی و دریافت خبر
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()

# حساب X در هر بار اجرا از تنظیمات دسته خبری تعیین می‌شود.
# مقدار اولیه؛ هنگام پردازش هر دسته با حساب همان منبع جایگزین می‌شود.
X_ACCOUNT = "TheWillOfMarco"
# چند نمونه عمومی RSSHub؛ اگر یکی در دسترس نبود، بعدی امتحان می‌شود.
# این‌ها فقط آینه‌های یک منبع‌اند؛ تنها حساب خبری همان X_ACCOUNT است.
RSSHUB_INSTANCES = [
    "https://rsshub.rss.tips",
    "https://rsshub.app",
    "https://rsshub.rssforever.com",
    "https://hub.slarker.me",
]
X_FEED_PATH = f"/twitter/user/{X_ACCOUNT}/exclude_replies"

API = f"https://api.telegram.org/bot{TOKEN}"
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)


# =====================================================================
# ابزارهای عمومی
# =====================================================================

def e(text):
    """Escape متن برای ارسال امن در حالت HTML تلگرام."""
    return html.escape(str(text))


def rtl_safe_text(value):
    """بخش‌های لاتین و عددی را ایزوله می‌کند تا جهت متن فارسی در تلگرام به‌هم نریزد."""
    text = str(value or "")
    ltr_run = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z0-9][A-Za-z0-9._:/@+#%&!?()\[\]{}'’\-]*)(?:[ \t]+[A-Za-z0-9][A-Za-z0-9._:/@+#%&!?()\[\]{}'’\-]*)*")
    return ltr_run.sub(lambda match: "\u2066" + match.group(0) + "\u2069", text)


def tg(method, **payload):
    """ارسال درخواست به Telegram Bot API."""
    try:
        response = requests.post(
            f"{API}/{method}",
            json=payload,
            timeout=30,
        )
        try:
            data = response.json()
        except ValueError:
            print(
                f"[خطای تلگرام] پاسخ نامعتبر برای {method}: "
                f"HTTP {response.status_code}",
                flush=True,
            )
            return None

        if not data.get("ok"):
            print(
                f"[خطای تلگرام] {method}: "
                f"{data.get('description', 'خطای نامشخص')}",
                flush=True,
            )
        return data
    except Exception as ex:
        print(f"[خطای اینترنت تلگرام] {method}: {ex}", flush=True)
        return None


def format_news_caption(heading, title, body, hashtags=""):
    """قالب قدیمی ناکاماایران همراه لینک کانال و هشتگ‌های دسته‌بندی."""
    safe_heading = e(heading)
    safe_title = e(rtl_safe_text(title))
    tags = (hashtags or "#ناکاما_ایران #انیمه").strip()
    safe_tags = e(tags)
    channel_footer = (
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📢 <a href=\"{html.escape(CHANNEL_LINK, quote=True)}\">@{e(CHANNEL_NAME)}</a>\n"
        f"{safe_tags}"
    )
    raw_paragraphs = [part.strip() for part in re.split(r"\n\s*\n", (body or "").strip()) if part.strip()]

    def compose(paragraphs):
        body_text = "\n┄┄┄┄┄┄┄┄\n".join(e(rtl_safe_text(part)) for part in paragraphs)
        return (
            f"╭━━━━━━━━━━━━━━━━━━╮\n"
            f"   {safe_heading}\n"
            f"╰━━━━━━━━━━━━━━━━━━╯\n\n"
            f"✦ <b>{safe_title}</b>\n\n"
            f"{body_text}\n\n"
            f"{channel_footer}"
        )

    caption = compose(raw_paragraphs)
    # کپشن رسانه‌ای تلگرام حداکثر ۱۰۲۴ نویسه است؛ لینک و هشتگ‌ها حفظ می‌شوند.
    while len(caption) > 1000 and raw_paragraphs:
        last = raw_paragraphs[-1]
        excess = len(caption) - 1000 + 1
        keep = max(0, len(last) - excess)
        if keep > 0:
            shortened = last[:keep].rsplit(" ", 1)[0].rstrip()
            raw_paragraphs[-1] = (shortened or last[:keep].rstrip()) + "…"
        else:
            raw_paragraphs.pop()
        caption = compose(raw_paragraphs)
    return caption


def trim_telegram_text(value, limit):
    """متن را در سقف تلگرام نگه می‌دارد؛ بدون شکستن خروجی به پیام دوم."""
    value = (value or "").strip()
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    clipped = value[:limit - 1].rstrip()
    # تا حد امکان متن را در انتهای یک کلمه قطع کن.
    if " " in clipped and len(clipped) > limit * 0.75:
        clipped = clipped.rsplit(" ", 1)[0]
    return clipped.rstrip() + "…"


def send_text(text, parse_mode=None):
    # Telegram sendMessage: حداکثر 4096 نویسه پس از پردازش entityها.
    payload = {
        "chat_id": CHANNEL,
        "text": trim_telegram_text(text, 4096),
        "link_preview_options": {"is_disabled": True},
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    return tg("sendMessage", **payload)


def send_photo(url, caption="", parse_mode=None):
    """فرستادن عکس با کپشن حداکثر ۱۰۲۴ نویسه."""
    payload = {
        "chat_id": CHANNEL,
        "photo": url,
        "caption": trim_telegram_text(caption, 1024),
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    return tg("sendPhoto", **payload)


def send_video_by_upload(video_url, caption=""):
    """ویدیو را خود ربات دانلود و به‌صورت multipart برای تلگرام آپلود می‌کند.

    این روش وابستگی به دسترسی سرورهای تلگرام به CDN منبع را حذف می‌کند.
    سقف محافظه‌کارانه ۴۹ مگابایت برای محدودیت آپلود Bot API در نظر گرفته شده.
    """
    max_bytes = 49 * 1024 * 1024
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
        "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.8",
        "Referer": "https://x.com/",
    }
    try:
        with requests.get(video_url, headers=headers, stream=True, timeout=(20, 90), allow_redirects=True) as response:
            response.raise_for_status()
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type or "application/json" in content_type:
                raise ValueError(f"آدرس به‌جای فایل ویدیو، {content_type} برگرداند")
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > max_bytes:
                raise ValueError(f"حجم ویدیو بیشتر از سقف امن ۴۹ مگابایت است ({content_length} bytes)")

            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as video_file:
                downloaded = 0
                first_chunk = b""
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    if not first_chunk:
                        first_chunk = chunk[:32]
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise ValueError("حجم ویدیو از سقف امن ۴۹ مگابایت بیشتر شد")
                    video_file.write(chunk)

                # MP4 معمولاً با ftyp در ابتدای فایل شناخته می‌شود؛ بعضی CDNها چند بایت ابتدایی دارند.
                if downloaded < 1024 or (b"ftyp" not in first_chunk and "video" not in content_type and "octet-stream" not in content_type):
                    raise ValueError("پاسخ دریافتی فایل ویدیویی معتبر به نظر نمی‌رسد")

                video_file.seek(0)
                upload_response = requests.post(
                    f"{API}/sendVideo",
                    data={
                        "chat_id": CHANNEL,
                        "caption": trim_telegram_text(caption, 1024),
                        "parse_mode": "HTML",
                        "supports_streaming": "true",
                    },
                    files={"video": ("nakama_video.mp4", video_file, "video/mp4")},
                    timeout=(30, 180),
                )
                try:
                    result = upload_response.json()
                except ValueError:
                    print(f"[خطای تلگرام] پاسخ نامعتبر sendVideo upload: HTTP {upload_response.status_code}", flush=True)
                    return None
                if not result.get("ok"):
                    print(f"[خطای تلگرام] sendVideo upload: {result.get('description', 'خطای نامشخص')}", flush=True)
                    return result
                print(f"[VIDEO] ویدیو با موفقیت دانلود و آپلود شد ({downloaded / (1024 * 1024):.1f} MB).", flush=True)
                return result
    except Exception as ex:
        print(f"[خطای دریافت ویدیو] دانلود/آپلود ناموفق بود: {ex}", flush=True)
        return None


def send_news_with_images(caption, image_urls, fallback_text, followup_text="", video_url=""):
    """خبر را فقط در یک پیام تلگرامی منتشر می‌کند؛ کپشن رسانه حداکثر ۱۰۲۴ نویسه."""
    image_urls = list(dict.fromkeys(image_urls or []))[:10]
    if not video_url and not image_urls:
        return send_text(fallback_text, parse_mode="HTML")

    caption_to_send = trim_telegram_text(caption, 1024)
    if video_url:
        # ابتدا فایل را روی خود Render دریافت می‌کنیم و به‌صورت multipart می‌فرستیم؛
        # تلگرام دیگر مجبور نیست URL خارجی و گاهی موقت X را واکشی کند.
        result = send_video_by_upload(video_url, caption_to_send)
    elif len(image_urls) == 1:
        result = send_photo(image_urls[0], caption_to_send, parse_mode="HTML")
    else:
        media = []
        for index, image_url in enumerate(image_urls):
            item = {"type": "photo", "media": image_url}
            if index == 0:
                item["caption"] = caption_to_send
                item["parse_mode"] = "HTML"
            media.append(item)
        result = tg("sendMediaGroup", chat_id=CHANNEL, media=media)

    if result and result.get("ok"):
        return result

    # اگر ویدیو به هر دلیل قابل دریافت/آپلود نبود اما تصویر پست موجود بود،
    # تصویر اصلی را منتشر کن تا خروجی به پیام متنیِ بی‌تصویر تنزل پیدا نکند.
    if video_url and image_urls:
        print("[هشدار] ارسال ویدیو ناموفق بود؛ ارسال تصویر(های) همراه پست به‌عنوان جایگزین.", flush=True)
        if len(image_urls) == 1:
            image_result = send_photo(image_urls[0], caption_to_send, parse_mode="HTML")
        else:
            media = []
            for index, image_url in enumerate(image_urls):
                item = {"type": "photo", "media": image_url}
                if index == 0:
                    item["caption"] = caption_to_send
                    item["parse_mode"] = "HTML"
                media.append(item)
            image_result = tg("sendMediaGroup", chat_id=CHANNEL, media=media)
        if image_result and image_result.get("ok"):
            return image_result

    print("[هشدار] ارسال رسانه ناموفق بود؛ متن خبر در یک پیام متنی ارسال می‌شود.", flush=True)
    return send_text(fallback_text, parse_mode="HTML")


def send_forwarded_telegram_media(media_items, caption, fallback_text, followup_text=""):
    """انتشار رسانه فورواردشده با یک کپشن؛ بدون پیام پاورقی جداگانه."""
    media_items = media_items or []
    if not media_items:
        return send_text(fallback_text)

    caption_to_send = trim_telegram_text(caption, 1024)
    first_caption_used = False
    last_result = None
    groupable = [m for m in media_items if m.get("type") in ("photo", "video")]
    animations = [m for m in media_items if m.get("type") == "animation"]
    if len(groupable) + len(animations) != len(media_items):
        return send_text(fallback_text)

    for start in range(0, len(groupable), 10):
        batch = groupable[start:start + 10]
        if len(batch) == 1:
            item = batch[0]
            method = "sendPhoto" if item["type"] == "photo" else "sendVideo"
            payload = {"chat_id": CHANNEL,
                       "caption": caption_to_send if not first_caption_used else "",
                       "parse_mode": "HTML"}
            payload["photo" if item["type"] == "photo" else "video"] = item["file_id"]
            if item["type"] == "video":
                payload["supports_streaming"] = True
            last_result = tg(method, **payload)
        else:
            album = []
            for item in batch:
                entry = {"type": item["type"], "media": item["file_id"]}
                if not first_caption_used and not album:
                    entry["caption"] = caption_to_send
                    entry["parse_mode"] = "HTML"
                album.append(entry)
            last_result = tg("sendMediaGroup", chat_id=CHANNEL, media=album)
        if not last_result or not last_result.get("ok"):
            return last_result
        first_caption_used = True

    for item in animations:
        payload = {"chat_id": CHANNEL, "animation": item["file_id"],
                   "caption": caption_to_send if not first_caption_used else "",
                   "parse_mode": "HTML"}
        last_result = tg("sendAnimation", **payload)
        if not last_result or not last_result.get("ok"):
            return last_result
        first_caption_used = True

    return last_result or send_text(fallback_text)


def clean_html(value):
    """حذف تگ‌های HTML و تبدیل entityها به متن عادی."""
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def parse_feed_date(value):
    """تبدیل تاریخ RSS/Atom به datetime دارای timezone."""
    if not value:
        return None

    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except Exception:
        pass

    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except Exception:
        return None


def get_xml_text(element, names):
    """اولین تگ موجود از فهرست نام‌ها را برمی‌گرداند."""
    for name in names:
        found = element.find(name)
        if found is not None:
            if name.endswith("}encoded"):
                return "".join(found.itertext()).strip()
            return "".join(found.itertext()).strip()
    return ""


def extract_tweet_images(item, description):
    """آدرس عکس‌های خود پست را استخراج می‌کند؛ فایل عکس روی Render دانلود نمی‌شود."""
    candidates = []

    # تگ‌های استاندارد رسانه در RSS
    for element in item.iter():
        tag = element.tag.lower() if isinstance(element.tag, str) else ""
        if tag.endswith("}content") or tag.endswith("}enclosure") or tag.endswith("}thumbnail"):
            media_url = element.attrib.get("url") or element.attrib.get("href")
            if media_url:
                candidates.append(media_url)

    # RSSHub معمولاً عکس‌های توییت را داخل HTML توضیحات قرار می‌دهد.
    for match in re.findall(r'''<img\b[^>]*?src=["']([^"']+)["']''', description or "", flags=re.IGNORECASE):
        candidates.append(html.unescape(match))

    # رسانه‌های پست؛ آواتارها و آیکون‌های رایج حذف می‌شوند.
    result = []
    seen = set()
    for url in candidates:
        url = html.unescape(url).strip()
        if not url.startswith("https://"):
            continue
        low = url.lower()
        if any(token in low for token in ("profile", "avatar", "emoji", "favicon", "logo")):
            continue
        if not ("pbs.twimg.com/media/" in low or "instagram" in low or "cdninstagram" in low
                or re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?|$)", low)):
            continue
        # برای عکس‌های X نسخه بزرگ‌تر را درخواست می‌کنیم.
        url = re.sub(r"([?&])name=(?:small|medium|thumb)", r"\1name=large", url)
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result[:10]


def extract_tweet_video(item, description):
    """استخراج لینک مستقیم MP4 از RSS/Atom و HTML توییت‌های X."""
    raw = html.unescape(description or "").replace(r"\/", "/")
    candidates = []

    # لینک‌های ویدیو در RSSHub ممکن است داخل source، video، لینک HTML یا JSON جاسازی شده باشند.
    patterns = [
        r"https?://video\.twimg\.com/[^\s\"'<>\]]+",
        r"(?:src|href|content|url)=[\"']([^\"']+)[\"']",
        r"[\"'](?:video_url|videoUrl|playback_url|playbackUrl)[\"']\s*:\s*[\"']([^\"']+)[\"']",
    ]
    for pattern in patterns:
        candidates.extend(re.findall(pattern, raw, flags=re.IGNORECASE))

    # در Atom/RSS ممکن است لینک ویدیو در media:content یا enclosure باشد.
    for element in item.iter():
        if not isinstance(element.tag, str):
            continue
        tag = element.tag.lower()
        media_url = element.attrib.get("url") or element.attrib.get("href") or ""
        media_type = (element.attrib.get("type") or "").lower()
        medium = (element.attrib.get("medium") or "").lower()
        if media_url and (
            "video" in media_type or medium == "video"
            or "video.twimg.com/" in media_url.lower()
            or re.search(r"\.mp4(?:$|[?#])", media_url, re.IGNORECASE)
        ):
            candidates.append(media_url)
        if tag.endswith("}content") and element.text:
            candidates.append(element.text.strip())

    seen = set()
    for url in candidates:
        url = html.unescape(str(url)).replace(r"\/", "/").strip().strip("\"'()[]{}.,;")
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("https://"):
            continue
        low = url.lower()
        # Telegram sendVideo به فایل ویدیویی مستقیم نیاز دارد؛ playlistهای HLS را ارسال نمی‌کنیم.
        if ".m3u8" in low or "playlist" in low:
            continue
        is_mp4 = bool(re.search(r"\.mp4(?:$|[?#&])", low) or "format=mp4" in low)
        is_x_video = "video.twimg.com/" in low
        if (is_mp4 or is_x_video) and url not in seen:
            seen.add(url)
            return url
    return ""

def fetch_news_from_feed(feed_url, timeout=(8, 20)):
    """دریافت پست‌های حساب X از یک نمونه RSSHub؛ بدون دانلود فایل عکس روی Render."""
    try:
        response = requests.get(
            feed_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; NakamaIranNewsBot/1.0)",
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            },
            timeout=timeout,
            allow_redirects=True,
        )
        response.raise_for_status()

        # بعضی نمونه‌ها مسیر ناموجود را به صفحه 404 گوگل هدایت می‌کنند.
        if "google.com/404" in response.url or "google.com" in response.url:
            raise Exception(f"به صفحه خطای گوگل هدایت شد: {response.url}")

        body_start = response.text[:500].lower()
        if "<html" in body_start or "<!doctype html" in body_start:
            raise Exception("به‌جای RSS، صفحه HTML دریافت شد.")

        root = ET.fromstring(response.content)
        items = root.findall(".//item")
        atom = False
        if not items:
            items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            atom = True
        if not items:
            # RSS/Atom معتبر با صفر entry یعنی مسیر در دسترس است، اما فعلاً پستی ندارد.
            root_tag = root.tag.rsplit("}", 1)[-1].lower()
            if root_tag in ("rss", "feed", "rdf"):
                print(f"[X/RSS] {feed_url.split('/')[2]} -> فید معتبر اما خالی است.", flush=True)
                return []
            raise Exception("پاسخ دریافت شد اما هیچ آیتم RSS/Atom نداشت.")

        now = datetime.now(timezone.utc)
        results = []

        # فید معمولاً از جدیدترین به قدیمی‌ترین مرتب است؛ با این حال
        # پایین‌تر همه موارد تاریخ‌دار را مرتب می‌کنیم تا آخرین پست جا نماند.
        for item in items[:100]:
            if atom:
                title = get_xml_text(item, ["{http://www.w3.org/2005/Atom}title"])
                description = get_xml_text(item, [
                    "{http://www.w3.org/2005/Atom}content",
                    "{http://www.w3.org/2005/Atom}summary",
                ])
                date_text = get_xml_text(item, [
                    "{http://www.w3.org/2005/Atom}published",
                    "{http://www.w3.org/2005/Atom}updated",
                ])
                link = ""
                for link_element in item.findall("{http://www.w3.org/2005/Atom}link"):
                    if link_element.attrib.get("href"):
                        link = link_element.attrib["href"]
                        if link_element.attrib.get("rel", "alternate") == "alternate":
                            break
            else:
                title = get_xml_text(item, ["title"])
                description = get_xml_text(item, [
                    "description",
                    "{http://purl.org/rss/1.0/modules/content/}encoded",
                ])
                date_text = get_xml_text(item, ["pubDate", "{http://purl.org/dc/elements/1.1/}date"])
                link = get_xml_text(item, ["link"])

            published = parse_feed_date(date_text)
            if not title or not link or not published:
                continue
            # محدودیت ۷۲ ساعته حذف شده؛ آخرین پست حتی اگر قدیمی‌تر باشد قابل دریافت است.
            if published > now + timedelta(minutes=10):
                continue

            title_clean = clean_html(title)
            description_clean = clean_html(description)
            if len(description_clean) < len(title_clean):
                description_clean = title_clean
            if len(description_clean.strip()) < 25:
                continue

            results.append({
                "title": title_clean[:500],
                "description": description_clean[:3000],
                "link": link.strip(),
                # تاریخ خام RSS را نگه می‌داریم تا اختلاف timezone/فرمت قابل ردیابی باشد.
                "published_raw": date_text.strip() if date_text else "",
                "published": published.isoformat(),
                "source": ("وب‌سایت " + feed_url.split('/')[2]
                           if feed_url.split('/')[2] in {"discussingfilm.net", "animecorner.me"}
                           else "X @" + X_ACCOUNT),
                "image_urls": extract_tweet_images(item, description),
                "video_url": extract_tweet_video(item, description),
            })

        results.sort(key=lambda item: item["published"], reverse=True)
        print(
            f"[X/RSS] {feed_url.split('/')[2]} -> {len(results)} پست قابل‌استفاده؛ "
            f"{sum(len(x.get('image_urls', [])) for x in results)} تصویر و "
            f"{sum(bool(x.get('video_url')) for x in results)} ویدیو شناسایی شد.",
            flush=True,
        )
        return results

    except Exception as ex:
        print(f"[خطای RSS] {feed_url}: {ex}", flush=True)
        return None


def _extract_gemini_text(response):
    """متن پاسخ Gemini را با کنترل خطا استخراج می‌کند."""
    try:
        data = response.json()
    except ValueError:
        raise Exception(f"پاسخ Gemini قابل‌خواندن نیست (HTTP {response.status_code}).")

    if not response.ok:
        message = data.get("error", {}).get("message", str(data))
        raise Exception(f"خطای Gemini (HTTP {response.status_code}): {message[:500]}")

    try:
        candidate = data["candidates"][0]

        print(
            f"[Gemini Finish Reason] {candidate.get('finishReason', 'UNKNOWN')}",
            flush=True,
        )

        parts = candidate.get("content", {}).get("parts", [])
        text_parts = [
            part["text"]
            for part in parts
            if isinstance(part, dict) and "text" in part
        ]

        return "".join(text_parts).strip()
    except (KeyError, IndexError, TypeError):
        raise Exception("Gemini متن قابل‌استفاده‌ای برنگرداند.")


def _parse_news_json(raw):
    """JSON خروجی مدل را استخراج و اعتبارسنجی اولیه می‌کند."""
    cleaned = raw.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    try:
        obj = json.loads(cleaned)
    except json.JSONDecodeError:
        return None

    if not isinstance(obj, dict):
        return None
    title = re.sub(r"\s+", " ", str(obj.get("title", ""))).strip()
    body_raw = str(obj.get("summary", "")).replace("\r\n", "\n").replace("\r", "\n")
    body = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in body_raw.splitlines()).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    if not title or not body:
        return None

    # متن توییت ممکن است کوتاه باشد؛ ترجمه را به‌خاطر کوتاهی رد نمی‌کنیم.
    if not title or len(title) > 160:
        return None
    if len(body) < 8 or len(body) > 1800:
        return None
    return {"title": title, "summary": body}




# =====================================================================
# سامانه خبر چندمنبعی + Gemini + بازبینی و انتشار
# =====================================================================

REVIEW_CHAT_ID = os.environ.get("REVIEW_CHAT_ID", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
# شناسه عددی ادمین‌های مجاز برای اجرای دستور در گفت‌وگوی خصوصی با ربات
ADMIN_USER_IDS = {x.strip() for x in os.environ.get("ADMIN_USER_IDS", "").split(",") if x.strip()}
TELEGRAM_POLL_SECONDS = 2
MAX_ITEMS_PER_SOURCE = 1
GEMINI_MAX_ATTEMPTS = 4  # تلاش اصلی + سه تلاش مجدد برای اختلال موقت سرویس
GEMINI_MIN_REQUEST_INTERVAL = 15  # سقف ۵ درخواست در دقیقه؛ حاشیه امن
GEMINI_RETRY_BASE_SECONDS = 15
GEMINI_RETRY_MAX_SECONDS = 120
GEMINI_429_COOLDOWN_SECONDS = 300  # فقط در خطای نامشخص؛ RPM/RPD جداگانه تشخیص داده می‌شوند
GROQ_MIN_REQUEST_INTERVAL = 3
GROQ_LAST_REQUEST_AT = 0.0
GROQ_REQUEST_LOCK = threading.Lock()
SAMBANOVA_MIN_REQUEST_INTERVAL = 3
SAMBANOVA_LAST_REQUEST_AT = 0.0
SAMBANOVA_REQUEST_LOCK = threading.Lock()
CLOUDFLARE_MIN_REQUEST_INTERVAL = 3
CLOUDFLARE_LAST_REQUEST_AT = 0.0
CLOUDFLARE_REQUEST_LOCK = threading.Lock()
GEMINI_REQUEST_LOCK = threading.Lock()
GEMINI_LAST_REQUEST_AT = 0.0

NEWS_SOURCES = [
    {
        "key": "hollywood",
        "name": "فیلم و سریال",
        "account": "DiscussingFilm",
        "accounts": ["DiscussingFilm", "movies_popcorn"],
        "heading": "🎬 اخبار فیلم و سریال",
        "hashtags": "#ناکاما_ایران #اخبار_فیلم_و_سریال #فیلم_و_سریال",
    },
    {
        "key": "onepiece",
        "name": "وان‌پیس",
        "account": "TheWillOfMarco",
        "accounts": ["TheWillOfMarco", "pewpiece", "sandman_AP", "onepiecepanel", "onepiecedaiIys"],
        "account_descriptions": {
            "TheWillOfMarco": "اخبار و اتفاقات روز وان‌پیس",
            "pewpiece": "خبرها، اطلاعات و حواشی دنیای وان‌پیس",
            "sandman_AP": "ترجمه صحبت‌ها و مصاحبه‌های اودا و اطلاعات پشت‌پرده",
            "onepiecepanel": "پنل‌های مانگا، تصاویر و لحظه‌های جذاب شخصیت‌ها",
            "onepiecedaiIys": "پست‌های روزانه، مناسبت‌ها، تصاویر و محتوای سرگرم‌کننده",
        },
        "heading": "🏴‍☠️ اخبار روز وان‌پیس",
        "hashtags": "#ناکاما_ایران #اخبار_وان_پیس #وان_پیس #OnePiece",
    },
    {
        "key": "anime",
        "name": "انیمه",
        "account": "animecorner_ac",
        "accounts": ["animecorner_ac", "AnimexTwts"],
        "heading": "🎌 اخبار انیمه",
        "hashtags": "#ناکاما_ایران #اخبار_انیمه #انیمه",
    },
]


def db_connect():
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL تنظیم نشده است. برای ماندگاری حافظه روی Render Free "
            "باید یک PostgreSQL رایگان (مثلاً Neon یا Supabase) بسازی و آدرس اتصال را در Render قرار بدهی."
        )
    if psycopg is None:
        raise RuntimeError("کتابخانه psycopg نصب نیست؛ psycopg[binary] را به requirements.txt اضافه کن.")
    return psycopg.connect(DATABASE_URL, connect_timeout=15)


def db_init():
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS news_seen (
                    source_key TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    published_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (source_key, post_url)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS news_pending (
                    id BIGSERIAL PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    image_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
                    video_url TEXT NOT NULL DEFAULT '',
                    review_chat_id TEXT NOT NULL,
                    review_message_id BIGINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    publish_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    UNIQUE(source_key, post_url)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
        conn.commit()
    print("[DB] جداول PostgreSQL آماده‌اند.", flush=True)


def db_is_seen(source_key, post_url):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM news_seen WHERE source_key=%s AND post_url=%s", (source_key, post_url))
            return cur.fetchone() is not None


def db_is_seen_or_pending(source_key, post_url):
    """خبر منتشرشده یا در انتظار تأیید را دوباره وارد صف نکن."""
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT 1 FROM news_seen WHERE post_url=%s
                UNION ALL
                SELECT 1 FROM news_pending WHERE post_url=%s AND status IN ('processing','pending','publishing','published','rejected','review_error')
                LIMIT 1
            """, (post_url, post_url))
            return cur.fetchone() is not None


def db_get_pending_by_id(row_id):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, source_key, post_url, title, body, image_urls, video_url, status
                FROM news_pending WHERE id=%s
            """, (row_id,))
            return cur.fetchone()


def db_get_pending_full(row_id):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, source_key, post_url, title, body, image_urls, video_url,
                       status, review_chat_id, review_message_id
                FROM news_pending WHERE id=%s
            """, (row_id,))
            return cur.fetchone()


def db_get_today_pending():
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, source_key, title, post_url, created_at
                FROM news_pending
                WHERE status='pending'
                  AND (created_at AT TIME ZONE 'Asia/Tehran')::date =
                      (NOW() AT TIME ZONE 'Asia/Tehran')::date
                ORDER BY created_at ASC, id ASC
            """)
            return cur.fetchall()


def db_update_pending_body(row_id, corrected_text):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE news_pending SET body=%s
                WHERE id=%s AND status='pending'
                RETURNING id
            """, (corrected_text.strip(), row_id))
            row = cur.fetchone()
        conn.commit()
    return bool(row)


def db_find_pending_by_review_message(chat_id, message_id):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id FROM news_pending
                WHERE review_chat_id=%s AND review_message_id=%s AND status='pending'
                ORDER BY id DESC LIMIT 1
            """, (str(chat_id), int(message_id)))
            row = cur.fetchone()
            return row[0] if row else None


def db_set_pending_status(row_id, status):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE news_pending SET status=%s WHERE id=%s", (status, row_id))
        conn.commit()


def db_reject_pending(row_id):
    """رد خبر را هم در صف و هم در آرشیو دائمی لینک‌های دیده‌شده ثبت می‌کند."""
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT source_key, post_url, status
                FROM news_pending WHERE id=%s FOR UPDATE
            """, (row_id,))
            row = cur.fetchone()
            if not row or row[2] != "pending":
                conn.rollback()
                return False
            source_key, post_url, _ = row
            cur.execute("UPDATE news_pending SET status='rejected' WHERE id=%s", (row_id,))
            cur.execute("""
                INSERT INTO news_seen(source_key, post_url, published_at)
                VALUES(%s, %s, NULL)
                ON CONFLICT(source_key, post_url) DO NOTHING
            """, (source_key, post_url))
        conn.commit()
    return True


def db_add_seen(source_key, item):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO news_seen(source_key, post_url, published_at) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (source_key, item["link"], parse_feed_date(item.get("published"))),
            )
        conn.commit()


def db_save_pending(source, item, title, body, review_chat_id, review_message_id):
    publish_at = datetime.now(timezone.utc)
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO news_pending
                (source_key, post_url, title, body, image_urls, video_url,
                 review_chat_id, review_message_id, publish_at)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s)
                ON CONFLICT(source_key, post_url) DO NOTHING
                RETURNING id
            """, (
                source["key"], item["link"], title, body,
                json.dumps(item.get("image_urls", [])), item.get("video_url", ""),
                str(review_chat_id), review_message_id, publish_at,
            ))
            row = cur.fetchone()
        conn.commit()
    return row[0] if row else None


def db_claim_news(source, item, review_chat_id, manual_rebuild=False):
    """رزرو اتمیک خبر؛ در حالت متن دستی اجازه بازسازی رکورد نیمه‌کاره/درانتظار همان ورودی را می‌دهد."""
    post_url = item["link"].strip()
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (post_url,))

            # اگر کاربر صریحاً «متن دستی» را انتخاب کرده، رکورد قبلیِ همین ورودی
            # که هنوز منتشر نشده قابل استفاده مجدد است؛ در غیر این صورت duplicate است.
            if manual_rebuild:
                cur.execute("""
                    SELECT id FROM news_pending
                    WHERE post_url=%s AND source_key=%s
                      AND status IN ('processing','pending','failed','review_error')
                    ORDER BY id DESC LIMIT 1 FOR UPDATE
                """, (post_url, source["key"]))
                existing = cur.fetchone()
                if existing:
                    cur.execute("""
                        UPDATE news_pending
                        SET title=%s, body=%s, image_urls=%s::jsonb, video_url=%s,
                            review_chat_id=%s, review_message_id=0,
                            publish_at=%s, status='processing'
                        WHERE id=%s
                        RETURNING id
                    """, ("در حال پردازش", "در حال آماده‌سازی متن دستی...",
                          json.dumps(item.get("image_urls", [])), item.get("video_url", ""),
                          str(review_chat_id), datetime.now(timezone.utc), existing[0]))
                    row = cur.fetchone()
                    conn.commit()
                    return row[0] if row else None

            cur.execute("""
                SELECT 1 FROM news_seen WHERE post_url=%s
                UNION ALL
                SELECT 1 FROM news_pending
                WHERE post_url=%s AND status IN ('processing','pending','publishing','published','rejected','review_error')
                LIMIT 1
            """, (post_url, post_url))
            if cur.fetchone():
                conn.commit()
                return None
            cur.execute("""
                INSERT INTO news_pending
                (source_key, post_url, title, body, image_urls, video_url,
                 review_chat_id, review_message_id, publish_at, status)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,0,%s,'processing')
                ON CONFLICT(source_key, post_url) DO UPDATE
                SET title=EXCLUDED.title, body=EXCLUDED.body,
                    image_urls=EXCLUDED.image_urls, video_url=EXCLUDED.video_url,
                    review_chat_id=EXCLUDED.review_chat_id, review_message_id=0,
                    publish_at=EXCLUDED.publish_at, status='processing'
                WHERE news_pending.status='failed'
                RETURNING id
            """, (source["key"], post_url, "در حال پردازش", "در حال تولید متن خبر...",
                  json.dumps(item.get("image_urls", [])), item.get("video_url", ""),
                  str(review_chat_id), datetime.now(timezone.utc)))
            row = cur.fetchone()
        conn.commit()
    return row[0] if row else None


def _news_similarity_words(text):
    """واژه‌های محتوایی فارسی/انگلیسی با حفظ ترتیب برای سنجش عبارت‌ها."""
    value = str(text or '').lower()
    value = value.replace('ي', 'ی').replace('ك', 'ک').replace('ۀ', 'ه').replace('ة', 'ه')
    value = re.sub(r'[\u064b-\u065f\u0670\u0640]', '', value)
    value = value.replace('‌', ' ').replace('ـ', ' ')
    tokens = re.findall(r'[a-z0-9\u0600-\u06ff]+', value)
    stop_words = {
        # فارسی: واژه‌های پرتکرار و کم‌ارزش برای تشخیص موضوع خبر
        'و', 'در', 'به', 'از', 'که', 'را', 'با', 'برای', 'این', 'آن', 'یک', 'تا',
        'اما', 'هم', 'نیز', 'شد', 'شود', 'شده', 'کرد', 'کرده', 'می', 'خواهد',
        'اعلام', 'اعلام کرد', 'گفت', 'گزارش', 'گزارشی', 'طبق', 'همچنین', 'درباره',
        'توسط', 'پس', 'پس از', 'روی', 'بر', 'عنوان', 'جدید', 'جدیدترین', 'خبر',
        # زمینه/نام یک اثر ممکن است در چند خبر مستقل تکرار شود؛ وزنش را کم می‌کنیم.
        'فصل', 'قسمت', 'سریال', 'انیمه', 'مانگا', 'فیلم', 'وان', 'پیس', 'one', 'piece',
        'لایو', 'اکشن', 'نتفلیکس',
        'اخبار', 'منتشر', 'منتشر شد', 'رسما', 'رسمی', 'اکنون', 'امروز', 'دیروز',
        # English
        'the', 'a', 'an', 'and', 'or', 'but', 'for', 'to', 'of', 'in', 'on', 'at',
        'by', 'with', 'from', 'as', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
        'has', 'have', 'had', 'will', 'would', 'can', 'could', 'it', 'its', 'this',
        'that', 'these', 'those', 'new', 'latest', 'official', 'announced', 'reveals',
        'revealed', 'report', 'reports', 'according', 'now', 'today', 'yesterday',
    }
    return [t for t in tokens if len(t) > 1 and t not in stop_words]


def _news_similarity_tokens(text):
    return set(_news_similarity_words(text))


def _news_content_is_duplicate(title, body, old_title, old_body):
    """مقایسه خبرهای بازنویسی‌شده؛ آستانه‌ها عمداً محافظه‌کارانه‌اند."""
    new_tokens = _news_similarity_tokens(f'{title} {body}')
    old_tokens = _news_similarity_tokens(f'{old_title} {old_body}')
    if min(len(new_tokens), len(old_tokens)) < 8:
        return False
    common = new_tokens & old_tokens
    if len(common) < 5:
        return False
    union = new_tokens | old_tokens
    jaccard = len(common) / max(1, len(union))
    containment = len(common) / max(1, min(len(new_tokens), len(old_tokens)))

    def bigrams(tokens_text):
        words = _news_similarity_words(tokens_text)
        return set(zip(words, words[1:]))

    new_bigrams = bigrams(f'{title} {body}')
    old_bigrams = bigrams(f'{old_title} {old_body}')
    bigram_union = new_bigrams | old_bigrams
    bigram_similarity = len(new_bigrams & old_bigrams) / max(1, len(bigram_union))
    return (jaccard >= 0.27 and containment >= 0.50) or (containment >= 0.72 and bigram_similarity >= 0.18)


def db_complete_claim(row_id, title, body):
    """پیش از صف بازبینی، متن تولیدشده را با خبرهای قبلی همان دسته تطبیق می‌دهد.

    نتیجه: True=تکمیل شد، 'duplicate'=خبر تکراری بود، False=رزرو معتبر نبود.
    قفل advisory باعث می‌شود دو موتور هم‌زمان نتوانند یک اتفاق را وارد صف کنند.
    """
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT source_key FROM news_pending WHERE id=%s AND status='processing'", (row_id,))
            claim = cur.fetchone()
            if not claim:
                conn.rollback()
                return False
            source_key = claim[0]
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'news-content:{source_key}',))
            cur.execute("""
                SELECT id, title, body
                FROM news_pending
                WHERE source_key=%s AND id<>%s
                  AND status IN ('pending','publishing','published','rejected','review_error')
                  AND created_at >= NOW() - INTERVAL '30 days'
                ORDER BY created_at DESC
                LIMIT 250
            """, (source_key, row_id))
            previous = cur.fetchall()
            duplicate_id = next((
                old_id for old_id, old_title, old_body in previous
                if _news_content_is_duplicate(title, body, old_title, old_body)
            ), None)
            if duplicate_id is not None:
                cur.execute("UPDATE news_pending SET title=%s, body=%s, status='rejected' WHERE id=%s AND status='processing'",
                            (title, body, row_id))
                conn.commit()
                print(f"[NEWS DEDUP] خبر تکراری در دسته {source_key} شناسایی شد؛ ردیف قبلی=#{duplicate_id}، ردیف جدید=#{row_id}.", flush=True)
                return 'duplicate'
            cur.execute("""UPDATE news_pending SET title=%s, body=%s, status='pending'
                           WHERE id=%s AND status='processing' RETURNING id""", (title, body, row_id))
            row = cur.fetchone()
        conn.commit()
    return bool(row)


def db_get_state(key, default="0"):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM bot_state WHERE key=%s", (key,))
            row = cur.fetchone()
            return row[0] if row else default


def db_set_state(key, value):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO bot_state(key,value) VALUES(%s,%s)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value
            """, (key, str(value)))
        conn.commit()


def fetch_news_from_fxtwitter(account):
    """فیدهای RSS/Atom مستند FxEmbed؛ بدون API Key و بدون مسیرهای نامعتبر."""
    feed_urls = [
        f"https://fxtwitter.com/{account}/feed.xml",
        f"https://fixupx.com/{account}/feed.xml",
        f"https://fxtwitter.com/{account}/feed.atom.xml",
        f"https://fixupx.com/{account}/feed.atom.xml",
    ]
    reachable = False
    for feed_url in feed_urls:
        items = fetch_news_from_feed(feed_url, timeout=(8, 18))
        if items is not None:
            reachable = True
            if items:
                print(f"[FxTwitter RSS] @{account}: دریافت موفق از {feed_url.split('/')[2]}.", flush=True)
                return items
    return [] if reachable else None


# نمونه‌های Nitter/Teapaw که وضعیت عمومی آن‌ها در tracker بررسی می‌شود.
# مسیر RSS استاندارد این سرویس‌ها /{username}/rss است.
NITTER_INSTANCES = [
    "https://teapawt.org",
    "https://teapaw.org",
    "https://teapawt.net",
    "https://nitter.cf",
    "https://nitter.gq",
    "https://xitter.cf",
    "https://xitter.gq",
]


def fetch_news_from_nitter(account):
    """تلاش محدود و ترتیبی برای RSS نمونه‌های عمومی Nitter/Teapaw."""
    reachable = False
    for instance in NITTER_INSTANCES:
        feed_url = f"{instance.rstrip('/')}/{account}/rss"
        items = fetch_news_from_feed(feed_url, timeout=(6, 12))
        if items is not None:
            reachable = True
            if items:
                print(f"[Nitter RSS] @{account}: دریافت موفق از {instance}.", flush=True)
                return items
    return [] if reachable else None


# فیدهای وب‌سایت‌های رسمی همان ناشر؛ فقط جایگزین پشتیبان X هستند.
# برای حسابی که وب‌سایت خبری هم‌نام/رسمی ندارد، فید نامرتبط تعریف نمی‌کنیم.
OFFICIAL_NEWS_FEEDS = {
    "hollywood": ["https://discussingfilm.net/feed/"],
    "anime": ["https://animecorner.me/feed/"],
}


def fetch_news_from_official_site(source):
    """دریافت RSS وب‌سایت رسمی ناشر به‌عنوان آخرین پشتیبان رایگان."""
    reachable = False
    for feed_url in OFFICIAL_NEWS_FEEDS.get(source.get("key"), []):
        items = fetch_news_from_feed(feed_url, timeout=(8, 20))
        if items is not None:
            reachable = True
            if items:
                for item in items:
                    item["source"] = source.get("name", "وب‌سایت رسمی")
                print(f"[Official RSS] {source.get('key')}: دریافت موفق از {feed_url}.", flush=True)
                return items
    return [] if reachable else None


def fetch_source_news(source, route_params=None):
    global X_ACCOUNT, X_FEED_PATH
    X_ACCOUNT = source["account"]
    route = route_params or "exclude_replies"
    route_candidates = [route]
    if source.get("key") == "anime" and route_params is None:
        route_candidates.append("forceWebApi=1&includeReplies=0&includeRts=0")

    all_items = None
    source_reachable = False

    # لایه اول: آینه‌های RSSHub؛ پاسخ خالی نیز باعث بررسی آینه‌های بعدی می‌شود.
    for route_index, candidate_route in enumerate(route_candidates):
        X_FEED_PATH = f"/twitter/user/{X_ACCOUNT}/{candidate_route}"
        if route_index > 0:
            print(
                f"[X/RSSHub] مسیر معمولی برای @{X_ACCOUNT} در دسترس نبود؛ "
                "تلاش جایگزین با forceWebApi=1 شروع شد.", flush=True,
            )
        for instance in RSSHUB_INSTANCES:
            url = instance.rstrip("/") + X_FEED_PATH
            items = fetch_news_from_feed(url)
            if items is not None:
                source_reachable = True
                if items:
                    all_items = items
                    break
        if all_items:
            break

    # لایه دوم: نمونه‌های عمومی Nitter/Teapaw.
    if not all_items:
        print(f"[Nitter] بررسی نمونه‌های عمومی برای @{X_ACCOUNT}.", flush=True)
        fallback_items = fetch_news_from_nitter(X_ACCOUNT)
        if fallback_items is not None:
            source_reachable = True
            if fallback_items:
                all_items = fallback_items

    # لایه سوم: فیدهای FxTwitter.
    if not all_items:
        print(f"[FxTwitter RSS] بررسی فیدهای جایگزین برای @{X_ACCOUNT}.", flush=True)
        fallback_items = fetch_news_from_fxtwitter(X_ACCOUNT)
        if fallback_items is not None:
            source_reachable = True
            if fallback_items:
                all_items = fallback_items

    # لایه چهارم: وب‌سایت رسمی همان ناشر.
    if not all_items:
        print(f"[Official RSS] بررسی وب‌سایت رسمی برای دسته {source.get('key')}.", flush=True)
        fallback_items = fetch_news_from_official_site(source)
        if fallback_items is not None:
            source_reachable = True
            if fallback_items:
                all_items = fallback_items

    if not all_items:
        if source_reachable:
            print(
                f"[X/NEWS] حداقل یکی از مسیرهای دریافت برای @{X_ACCOUNT} سالم بود، "
                "اما هیچ پست قابل‌استفاده‌ای برنگرداند.", flush=True,
            )
            return []
        print(
            f"[X/NEWS] تمام مسیرهای رایگان برای @{X_ACCOUNT} ناموفق بودند؛ "
            "دریافت منبع خبری ممکن نشد.", flush=True,
        )
        return None

    all_items.sort(key=lambda x: x.get("published", ""))
    return all_items

class NoNewPostsError(RuntimeError):
    """منبع بررسی شده اما پست تازه و واجد شرایطی ندارد."""


class SourceUnavailableError(RuntimeError):
    """تمام مسیرهای دریافت منبع خبری ناموفق بوده‌اند."""


class AIProcessingError(RuntimeError):
    """هوش مصنوعی نتوانسته پست دریافت‌شده را پردازش کند."""


class UnverifiedNewsError(RuntimeError):
    """مدل محتوا را فاقد خبر قابل‌تأیید تشخیص داده است؛ خطای فنی نیست."""


class AIQuotaError(RuntimeError):
    """توقف کنترل‌شده برای محدودیت سهمیه/سرعت یک ارائه‌دهنده هوش مصنوعی."""


GeminiQuotaError = AIQuotaError


def _retry_after_seconds(response):
    value = response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    try:
        return max(1, int(float(value)))
    except (TypeError, ValueError):
        try:
            dt = parsedate_to_datetime(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(1, int((dt - datetime.now(timezone.utc)).total_seconds()))
        except Exception:
            return None


def _next_pacific_midnight_seconds():
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    tomorrow = (now + timedelta(days=1)).date()
    reset = datetime.combine(tomorrow, datetime.min.time(), tzinfo=ZoneInfo("America/Los_Angeles"))
    return max(60, int((reset - now).total_seconds()))


def _gemini_request_with_key(payload, api_key, key_label, max_attempts=None):
    """درخواست مقاوم‌تر با یک کلید مشخص Gemini؛ امکان محدودکردن retry برای پست دستی."""
    max_attempts = max(1, int(max_attempts or GEMINI_MAX_ATTEMPTS))
    global GEMINI_LAST_REQUEST_AT
    pause_state_key = f"gemini_pause_until_{key_label}"
    legacy_pause = db_get_state("gemini_pause_until", db_get_state("gemini_429_pause_until", "0")) if key_label == "key1" else "0"
    pause_until = float(db_get_state(pause_state_key, legacy_pause) or 0)
    if pause_until > time.time():
        remaining = int(pause_until - time.time())
        raise AIQuotaError(f"Gemini موقتاً متوقف است؛ حدود {remaining // 60 + 1} دقیقه دیگر.")

    response = None
    transient_statuses = {500, 502, 503, 504}
    with GEMINI_REQUEST_LOCK:
        for attempt in range(1, max_attempts + 1):
            wait_for = GEMINI_MIN_REQUEST_INTERVAL - (time.monotonic() - GEMINI_LAST_REQUEST_AT)
            if wait_for > 0:
                time.sleep(wait_for)
            GEMINI_LAST_REQUEST_AT = time.monotonic()

            try:
                response = requests.post(
                    GEMINI_URL,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=(15, 90),
                )
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as ex:
                if attempt >= max_attempts:
                    raise RuntimeError(
                        f"Gemini پس از {max_attempts} تلاش به‌دلیل اختلال شبکه/Timeout پاسخ نداد: {type(ex).__name__}"
                    ) from ex
                delay = min(GEMINI_RETRY_MAX_SECONDS, GEMINI_RETRY_BASE_SECONDS * (2 ** (attempt - 1)))
                delay += random.uniform(0, 5)
                print(
                    f"[Gemini] خطای موقت شبکه ({type(ex).__name__})؛ تلاش {attempt + 1}/{max_attempts} پس از {delay:.1f} ثانیه.",
                    flush=True,
                )
                time.sleep(delay)
                continue

            if response.status_code == 429:
                try:
                    detail = response.json().get("error", {}).get("message", "")
                except Exception:
                    detail = response.text[:500]
                retry_after = _retry_after_seconds(response)
                detail_lower = detail.lower()
                if "rpd" in detail_lower or "per day" in detail_lower or "requests_per_day" in detail_lower or "daily" in detail_lower:
                    cooldown = _next_pacific_midnight_seconds()
                    reason = "سهمیه روزانه تمام شده"
                elif "rpm" in detail_lower or "per minute" in detail_lower or "requests_per_minute" in detail_lower:
                    cooldown = retry_after or 60
                    reason = "محدودیت سرعت درخواست"
                else:
                    cooldown = retry_after or GEMINI_429_COOLDOWN_SECONDS
                    reason = "محدودیت 429 با علت نامشخص"
                if retry_after is not None:
                    cooldown = max(cooldown, retry_after)
                db_set_state(pause_state_key, str(time.time() + cooldown))
                raise AIQuotaError(f"Gemini ({key_label}): {reason}؛ توقف {cooldown // 60} دقیقه‌ای. {detail[:220]}")

            if response.status_code not in transient_statuses or attempt >= max_attempts:
                break

            retry_after = _retry_after_seconds(response)
            exponential_delay = min(
                GEMINI_RETRY_MAX_SECONDS,
                GEMINI_RETRY_BASE_SECONDS * (2 ** (attempt - 1)),
            )
            delay = max(exponential_delay, retry_after or 0) + random.uniform(0, 5)
            print(
                f"[Gemini] خطای موقت HTTP {response.status_code}؛ تلاش {attempt + 1}/{max_attempts} پس از {delay:.1f} ثانیه.",
                flush=True,
            )
            time.sleep(delay)

    return _extract_gemini_text(response)


def gemini_request(payload, max_attempts=None):
    """ابتدا کلید اصلی را امتحان می‌کند؛ در صورت اتمام سهمیه، به کلید دوم می‌رود."""
    keys = [("key1", GEMINI_KEY), ("key2", GEMINI_KEY2)]
    available = [(label, key) for label, key in keys if key]
    if not available:
        raise RuntimeError("هیچ‌کدام از GEMINI_KEY و GEMINI_KEY2 تنظیم نشده‌اند.")

    errors = []
    for index, (label, key) in enumerate(available):
        try:
            if index > 0:
                print(f"[Gemini] کلید قبلی ناموفق بود؛ استفاده از {label}.", flush=True)
            return _gemini_request_with_key(payload, key, label, max_attempts=max_attempts)
        except Exception as ex:
            errors.append(f"{label}: {type(ex).__name__}: {str(ex)[:220]}")
            if index < len(available) - 1:
                print(f"[Gemini] کلید {label} ناموفق بود؛ انتقال به کلید بعدی.", flush=True)
                continue
            message = "هیچ‌کدام از کلیدهای Gemini پاسخ ندادند. " + " | ".join(errors)
            if isinstance(ex, AIQuotaError):
                raise AIQuotaError(message) from ex
            raise RuntimeError(message) from ex

    raise RuntimeError("کلیدهای Gemini قابل استفاده نیستند. " + " | ".join(errors))


def groq_request(prompt):
    """ارسال درخواست متنی به Groq از طریق API سازگار با OpenAI."""
    global GROQ_LAST_REQUEST_AT
    if not GROQ_KEY:
        raise RuntimeError("GROQ_KEY در Environment Variables تنظیم نشده است.")

    pause_until = float(db_get_state("groq_pause_until", "0") or 0)
    if pause_until > time.time():
        remaining = int(pause_until - time.time())
        raise AIQuotaError(f"Groq موقتاً متوقف است؛ حدود {remaining // 60 + 1} دقیقه دیگر.")

    with GROQ_REQUEST_LOCK:
        wait_for = GROQ_MIN_REQUEST_INTERVAL - (time.monotonic() - GROQ_LAST_REQUEST_AT)
        if wait_for > 0:
            time.sleep(wait_for)
        GROQ_LAST_REQUEST_AT = time.monotonic()
        response = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"},
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {"role": "system", "content": "Follow the user's requested output format exactly. Return only the requested content; do not add markdown fences or unrelated fields."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
                "max_completion_tokens": 2048,
                "stream": False,
            },
            timeout=(15, 120),
        )

    if response.status_code == 429:
        retry_after = _retry_after_seconds(response) or 60
        db_set_state("groq_pause_until", str(time.time() + retry_after))
        raise AIQuotaError(f"Groq HTTP 429؛ تا {retry_after} ثانیه مکث. {response.text[:220]}")
    if response.status_code in (500, 502, 503, 504):
        raise RuntimeError(f"Groq موقتاً در دسترس نیست (HTTP {response.status_code}): {response.text[:300]}")
    if not response.ok:
        raise RuntimeError(f"Groq HTTP {response.status_code}: {response.text[:500]}")

    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"Groq پاسخ متنی قابل‌استفاده‌ای برنگرداند: {json.dumps(data, ensure_ascii=False)[:500]}")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Groq پاسخ خالی برگرداند.")
    return content.strip()


def sambanova_request(prompt):
    """درخواست مستقل SambaNova از طریق API سازگار با OpenAI."""
    global SAMBANOVA_LAST_REQUEST_AT
    pause_until = float(db_get_state("sambanova_pause_until", "0") or 0)
    if pause_until > time.time():
        remaining = int(pause_until - time.time())
        raise AIQuotaError(f"SambaNova موقتاً متوقف است؛ حدود {remaining // 60 + 1} دقیقه دیگر.")
    if not SAMBANOVA_API_KEY:
        raise RuntimeError("SAMBANOVA_API_KEY در Environment Variables تنظیم نشده است.")
    with SAMBANOVA_REQUEST_LOCK:
        wait_for = SAMBANOVA_MIN_REQUEST_INTERVAL - (time.monotonic() - SAMBANOVA_LAST_REQUEST_AT)
        if wait_for > 0:
            time.sleep(wait_for)
        SAMBANOVA_LAST_REQUEST_AT = time.monotonic()
        response = requests.post(
            SAMBANOVA_URL,
            headers={"Authorization": f"Bearer {SAMBANOVA_API_KEY}", "Content-Type": "application/json"},
            json={
                "model": SAMBANOVA_MODEL,
                "messages": [
                    {"role": "system", "content": "Follow the user's requested output format exactly. Return only the requested content; do not add markdown fences or unrelated fields."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 2048,
            },
            timeout=120,
        )
    # مدل‌های قدیمی Cloudflare ممکن است با HTTP 410 از رده خارج شده باشند.
    # در این حالت بدون نیاز به تغییر Environment Variables یک بار با Gemma 4 امتحان می‌کنیم.
    if response.status_code == 410 and "deprecated" in response.text.lower() and CLOUDFLARE_MODEL != CLOUDFLARE_FALLBACK_MODEL:
        print(f"[Cloudflare] مدل {CLOUDFLARE_MODEL} منسوخ شده؛ تلاش مجدد با {CLOUDFLARE_FALLBACK_MODEL}.", flush=True)
        retry_payload = response.request.body
        try:
            import json as _json
            retry_payload = _json.loads(retry_payload)
            retry_payload["model"] = CLOUDFLARE_FALLBACK_MODEL
        except Exception:
            retry_payload = {"model": CLOUDFLARE_FALLBACK_MODEL, "messages": [
                {"role": "system", "content": "Follow the user requested output format exactly. Return only the requested content; do not add markdown fences or unrelated fields."},
                {"role": "user", "content": prompt}], "temperature": 0.2, "max_tokens": 2048, "stream": False}
        response = requests.post(
            CLOUDFLARE_URL,
            headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}", "Content-Type": "application/json"},
            json=retry_payload,
            timeout=120,
        )

    if response.status_code == 429:
        retry_after = _retry_after_seconds(response) or 60
        db_set_state("sambanova_pause_until", str(time.time() + retry_after))
        raise AIQuotaError(f"SambaNova HTTP 429؛ تا {retry_after} ثانیه مکث. {response.text[:220]}")
    if not response.ok:
        raise RuntimeError(f"SambaNova HTTP {response.status_code}: {response.text[:500]}")
    data = response.json()
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError("SambaNova پاسخ متنی قابل‌استفاده‌ای برنگرداند.")


def cloudflare_request(prompt):
    """درخواست Cloudflare Workers AI از endpoint سازگار با OpenAI."""
    global CLOUDFLARE_LAST_REQUEST_AT
    if not CLOUDFLARE_API_TOKEN:
        raise RuntimeError("CLOUDFLARE_API_TOKEN در Environment Variables تنظیم نشده است.")
    if not CLOUDFLARE_ACCOUNT_ID:
        raise RuntimeError("CLOUDFLARE_ACCOUNT_ID در Environment Variables تنظیم نشده است.")

    pause_until = float(db_get_state("cloudflare_pause_until", "0") or 0)
    if pause_until > time.time():
        remaining = int(pause_until - time.time())
        raise AIQuotaError(f"Cloudflare موقتاً متوقف است؛ حدود {remaining // 60 + 1} دقیقه دیگر.")

    with CLOUDFLARE_REQUEST_LOCK:
        wait_for = CLOUDFLARE_MIN_REQUEST_INTERVAL - (time.monotonic() - CLOUDFLARE_LAST_REQUEST_AT)
        if wait_for > 0:
            time.sleep(wait_for)
        CLOUDFLARE_LAST_REQUEST_AT = time.monotonic()
        response = requests.post(
            CLOUDFLARE_URL,
            headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}", "Content-Type": "application/json"},
            json={
                "model": CLOUDFLARE_MODEL,
                "messages": [
                    {"role": "system", "content": "Follow the user requested output format exactly. Return only the requested content; do not add markdown fences or unrelated fields."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 2048,
                # Gemma 4 may put all generated text in reasoning_content
                # and leave message.content empty when thinking is enabled.
                # Disable thinking so the bot receives usable final content.
                "chat_template_kwargs": {"enable_thinking": False, "clear_thinking": True},
                "stream": False,
            },
            timeout=120,
        )

    # مدل‌های قدیمی Cloudflare ممکن است با HTTP 410 از رده خارج شده باشند.
    # در این حالت بدون نیاز به تغییر Environment Variables یک بار با Gemma 4 امتحان می‌کنیم.
    if response.status_code == 410 and "deprecated" in response.text.lower() and CLOUDFLARE_MODEL != CLOUDFLARE_FALLBACK_MODEL:
        print(f"[Cloudflare] مدل {CLOUDFLARE_MODEL} منسوخ شده؛ تلاش مجدد با {CLOUDFLARE_FALLBACK_MODEL}.", flush=True)
        retry_payload = response.request.body
        try:
            import json as _json
            retry_payload = _json.loads(retry_payload)
            retry_payload["model"] = CLOUDFLARE_FALLBACK_MODEL
        except Exception:
            retry_payload = {"model": CLOUDFLARE_FALLBACK_MODEL, "messages": [
                {"role": "system", "content": "Follow the user requested output format exactly. Return only the requested content; do not add markdown fences or unrelated fields."},
                {"role": "user", "content": prompt}], "temperature": 0.2, "max_tokens": 2048,
                "chat_template_kwargs": {"enable_thinking": False, "clear_thinking": True}, "stream": False}
        response = requests.post(
            CLOUDFLARE_URL,
            headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}", "Content-Type": "application/json"},
            json=retry_payload,
            timeout=120,
        )

    if response.status_code == 429:
        retry_after = _retry_after_seconds(response) or 60
        db_set_state("cloudflare_pause_until", str(time.time() + retry_after))
        raise AIQuotaError(f"Cloudflare Workers AI HTTP 429؛ تا {retry_after} ثانیه مکث. {response.text[:220]}")
    if response.status_code in (500, 502, 503, 504):
        raise RuntimeError(f"Cloudflare Workers AI موقتاً در دسترس نیست (HTTP {response.status_code}): {response.text[:300]}")
    if not response.ok:
        body_preview = (response.text or "<بدون بدنه>")[:500]
        raise RuntimeError(
            f"Cloudflare Workers AI HTTP {response.status_code}; "
            f"Content-Type={response.headers.get('Content-Type', 'نامشخص')}; "
            f"پاسخ: {body_preview}"
        )

    # بعضی پاسخ‌های Workers AI ممکن است با HTTP موفق اما بدنه خالی،
    # HTML یا JSON با ساختار متفاوت برگردند. خطای خام JSON را به‌جای
    # پیام مبهم 'Expecting value' به خطای قابل‌تشخیص تبدیل می‌کنیم.
    body = response.text or ""
    if not body.strip():
        raise RuntimeError(
            f"Cloudflare پاسخ خالی برگرداند (HTTP {response.status_code}, "
            f"Content-Type={response.headers.get('Content-Type', 'نامشخص')})."
        )
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(
            f"پاسخ Cloudflare JSON معتبر نبود (HTTP {response.status_code}, "
            f"Content-Type={response.headers.get('Content-Type', 'نامشخص')}): "
            f"{body[:350]!r}"
        )

    # ساختار استاندارد OpenAI-compatible و ساختار قدیمی Workers AI را پوشش بده.
    content = None
    try:
        content = data.get("choices", [])[0].get("message", {}).get("content")
    except (AttributeError, IndexError, TypeError):
        content = None
    if not content and isinstance(data.get("result"), dict):
        result = data["result"]
        try:
            content = result.get("choices", [])[0].get("message", {}).get("content")
        except (AttributeError, IndexError, TypeError):
            content = None
        if not content:
            content = result.get("response")
    if isinstance(content, list):
        content = "\n".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(
            "Cloudflare پاسخ JSON داد اما متن مدل خالی بود یا ساختار ناشناخته داشت: "
            f"{json.dumps(data, ensure_ascii=False)[:500]}"
        )
    return content.strip()


def translate_source_item(source, item, provider="gemini", gemini_max_attempts=None):
    published = parse_feed_date(item.get("published"))
    published_local = published.astimezone(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %H:%M") if published else "نامشخص"
    evidence_limit = (
        "\n\nمحدودیت مهم منبع: فقط عنوان و نام کانال ویدئو در دسترس است و توضیحات/متن ویدئو دریافت نشده. "
        "اگر خود عنوان یک خبر یا واقعیت روشن و قابل‌فهم را بیان نمی‌کند، دقیقاً NO_VERIFIED_NEWS بده. "
        "به هیچ وجه محتوای ویدئو، اتفاقات، علت‌ها یا جزئیات آن را از روی عنوان حدس نزن. "
        "اگر عنوان به‌تنهایی خبر روشنی دارد، فقط همان را در یک متن بسیار کوتاه بازنویسی کن."
        if item.get("metadata_only") else ""
    )
    prompt = f"""
تو دبیر خلاق، دقیق و خوش‌سلیقه کانال تلگرامی «ناکاما ایران» هستی؛ رسانه‌ای درباره انیمه، فیلم و سریال.

دسته خبر: {source['name']}
حساب/بستر منبع: {source['account']}
عنوان اصلی پست: {item['title']}
متن اصلی پست: {item['description']}
زمان انتشار: {published_local}{evidence_limit}

مأموریت: از اطلاعات واقعی منبع، یک پست فارسی جذاب و آماده انتشار بساز؛ نه ترجمه ماشینی و نه گزارش اداری.

اصول نگارش:
1) اصل خبر را بفهم و مهم‌ترین اتفاق را در تیتر کوتاه، روشن و کنجکاوی‌برانگیز بیان کن. از تیترهای کلیشه‌ای مثل «خبر جدیدی منتشر شد» دوری کن.
2) شروع متن را متنوع و طبیعی بنویس. در صورت تناسب، با خود اتفاق، یک نکته مهم یا جزئیات جالب شروع کن. از عبارت‌های تکراری مثل «طرفداران بالاخره...» در همه خبرها استفاده نکن.
3) لحن اصلی متن باید خودمونی، گرم و طبیعی باشد؛ انگار یک ادمینِ آشنا به دنیای انیمه، فیلم و سریال دارد خبر را برای رفقایش تعریف می‌کند، نه اینکه یک خبرگزاری رسمی گزارش بنویسد. فارسی محاوره‌ایِ تمیز و روان به کار ببر؛ مثلاً در جای مناسب «قراره»، «می‌تونه»، «به‌نظر می‌رسه»، «رسیده»، «رو» و «براش» طبیعی‌تر از شکل‌های بیش‌ازحد رسمی هستند. البته متن باید مرتب و قابل‌اعتماد بماند و به لودگی یا شکسته‌نویسی افراطی نرسد.
4) هرجا خودت داری اتفاق را توضیح می‌دهی، مستقیم و راحت حرف بزن؛ جمله‌های اداری مثل «این موضوع حاکی از آن است»، «قابل ذکر است»، «در همین راستا»، «به نقل از» و «مورد توجه قرار گرفته است» را تا جای ممکن با بیان ساده و محاوره‌ای جایگزین کن. به‌جای توضیح‌های کتابی، اصل ماجرا را طوری بگو که مخاطب با یک بار خواندن بگیرد.
5) با مخاطب مثل یک دوست هم‌علاقه صحبت کن، اما مدام از خطاب‌هایی مثل «رفقا»، «بچه‌ها»، «طرفدارای عزیز» یا «همراهان گرامی» استفاده نکن؛ فقط اگر واقعاً به شروع متن می‌آید، گاهی از آن‌ها استفاده کن. لحن خودمونی باید در انتخاب جمله‌ها حس شود، نه با چپاندن اصطلاحات عامیانه.
6) نقل‌قول مستقیم، اسم رسمی آثار و افراد، عنوان‌ها و متن‌هایی را که از منبع نقل شده‌اند تحریف نکن؛ خودمونی‌سازی فقط برای توضیح و روایت خودت است.
7) اطلاعات را با ریتم خوب بچین: اصل اتفاق، جزئیات مهم، سپس زمینه یا اهمیت آن فقط اگر منبع پشتیبانی می‌کند. خبر کوتاه را بی‌دلیل کش نده.
8) اگر منبع چند نکته مستقل دارد، از ۲ تا ۴ بخش کوتاه با زیرعنوان‌های متناسب و متنوع استفاده کن. اگر خبر ساده است، یک یا دو پاراگراف کافی است. زیرعنوان‌ها را برای هر خبر متناسب بساز.
9) جزئیات جذاب خود منبع را حفظ کن: نام اثر، سازنده، استودیو، تاریخ، پلتفرم، آمار، رتبه و نقل‌قول. نام رسمی آثار و اشخاص را با املای اصلی نگه دار.
10) هیچ اسم، تاریخ، دلیل، واکنش، نقل‌قول، آمار، رتبه یا جزئیاتی را جعل نکن. تحلیل و حدس را به‌عنوان واقعیت ننویس.
11) متن را خوش‌خوان و قابل اسکن بنویس. از پاراگراف‌های کوتاه، فاصله مناسب و در صورت نیاز جداکننده «┄┄┄┄┄┄┄┄» استفاده کن. ۱ تا ۴ ایموجی مرتبط کافی است؛ ایموجی تزئینی نچین.
12) ساختار و شروع همه پست‌ها نباید یکسان باشد. تنوع طبیعی ایجاد کن، نه تنوع تصنعی.
13) از مقدمه بی‌فایده، نتیجه‌گیری کلیشه‌ای، نظر شخصی، منبع‌نویسی و عبارت «طبق گزارش‌ها» خودداری کن.
14) summary را حدود ۱۰۰۰ نویسه یا کمتر نگه دار و مهم‌ترین اطلاعات را حفظ کن. هشتگ، لینک و امضای کانال اضافه نکن؛ قالب انتشار در مرحله بعد اضافه می‌شود.
15) تبلیغ صرف، لینک بی‌توضیح، متن نامفهوم یا محتوای فاقد خبر قابل‌تأیید را دقیقاً با NO_VERIFIED_NEWS پاسخ بده. کوتاه بودن متن به‌تنهایی دلیل رد خبر نیست؛ اگر یک واقعیت روشن دارد، همان را دقیق و جذاب بنویس.

خروجی فقط یک JSON معتبر و بدون Markdown باشد:
{{"title":"تیتر فارسی دقیق و جذاب","summary":"متن خبری با پاراگراف‌بندی و خط جدید در صورت نیاز"}}
""".strip()
    if provider == "groq":
        raw = groq_request(prompt)
    elif provider == "sambanova":
        raw = sambanova_request(prompt)
    elif provider == "cloudflare":
        raw = cloudflare_request(prompt)
    elif provider == "gemini":
        if not (GEMINI_KEY or GEMINI_KEY2):
            raise RuntimeError("GEMINI_KEY یا GEMINI_KEY2 تنظیم نشده است.")
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048, "responseMimeType": "application/json"},
        }
        raw = gemini_request(payload, max_attempts=gemini_max_attempts)
    else:
        raise ValueError("ارائه‌دهنده هوش مصنوعی ناشناخته است.")
    # رد صریح مدل با خطای قالب JSON یکی نیست؛ این دو را جدا ثبت می‌کنیم.
    if "NO_VERIFIED_NEWS" in raw.upper():
        print(
            f"[AI NEWS FILTER] موتور={provider} | منبع=@{source.get('account', 'unknown')} | "
            f"مدل خبر را فاقد اطلاعات قابل‌تأیید تشخیص داد | "
            f"عنوان={clean_html(item.get('title', ''))[:180]} | "
            f"طول متن منبع={len(item.get('description', '') or '')} | "
            f"نمونه متن={clean_html(item.get('description', ''))[:350]}",
            flush=True,
        )
        return None

    parsed = _parse_news_json(raw)
    if parsed is None:
        # خروجی نامعتبر مدل نباید به‌عنوان خبر بی‌ارزش رد و برای همیشه آرشیو شود.
        # خطا به process_source می‌رسد تا وضعیت failed ثبت شود و امکان تلاش مجدد بماند.
        raise RuntimeError(
            f"{provider} خروجی JSON معتبرِ خبر نداد؛ خبر رد دائمی نشد. "
            f"عنوان منبع={clean_html(item.get('title', ''))[:160]} | "
            f"طول متن منبع={len(item.get('description', '') or '')} | "
            f"نمونه پاسخ مدل={str(raw)[:500]}"
        )
    return parsed


def translate_user_submitted_item(source, item):
    """ترتیب سریع پردازش پست‌های دستی: Groq، سپس Cloudflare و در آخر Gemini."""
    errors = []
    for provider in ("groq", "cloudflare", "gemini"):
        try:
            print(f"[MANUAL POST AI] شروع پردازش با {provider}", flush=True)
            result = translate_source_item(
                source, item, provider=provider,
                gemini_max_attempts=2 if provider == "gemini" else None,
            )
            # رد محتوایی مدل یعنی منبع خبر قابل‌تأیید نیست؛ به مدل بعدی پاس نمی‌دهیم.
            if result is None:
                print(f"[MANUAL POST AI] {provider} محتوا را فاقد خبر قابل‌تأیید تشخیص داد.", flush=True)
                return None
            print(f"[MANUAL POST AI] پردازش موفق با {provider}", flush=True)
            return result
        except Exception as ex:
            errors.append(f"{provider}: {type(ex).__name__}: {str(ex)[:220]}")
            print(f"[MANUAL POST AI] شکست {provider}: {ex}", flush=True)
    raise AIProcessingError("هر سه موتور هوش مصنوعی ناموفق بودند. " + " | ".join(errors))


def review_message_text(source, item, title, body):
    link = html.escape(item["link"], quote=True)
    source_title = e(item.get("title", "پست منبع")[:160])
    published = parse_feed_date(item.get("published"))
    date_text = published.astimezone(ZoneInfo(TIMEZONE)).strftime("%Y/%m/%d %H:%M") if published else "نامشخص"
    source_link_line = ("🔗 لینک عمومی پیام در دسترس نیست؛ رسانه از پیام فورواردشده دریافت شده است"
                        if item["link"].startswith("forwarded://")
                        else f"🔗 <a href=\"{link}\">مشاهده پست اصلی</a>")
    return (
        f"📝 <b>بازبینی خبر | {e(source['name'])}</b>\n━━━━━━━━━━━━━━\n\n"
        f"✨ <b>{e(rtl_safe_text(title))}</b>\n\n{e(rtl_safe_text(body))}\n\n━━━━━━━━━━━━━━\n"
        f"🕒 زمان پست اصلی: {e(date_text)}\n"
        f"{source_link_line}\n\n"
        "✏️ برای اصلاح، دکمه «اصلاح متن» را بزنید و متن کامل جایگزین را ارسال کنید.\n"
        "✅ با تأیید، خبر فوراً منتشر می‌شود؛ بدون تأیید شما منتشر نخواهد شد."
    )


def _extract_page_metadata(page_html):
    """استخراج متادیتای Open Graph، Twitter Card و JSON-LD از HTML."""
    metadata = {}
    for tag in re.findall(r"<meta\b[^>]*>", page_html or "", flags=re.I):
        attrs = {
            key.lower(): html.unescape(value)
            for key, value in re.findall(r"([\w:-]+)=[\"\'](.*?)[\"\']", tag, flags=re.I)
        }
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key and attrs.get("content"):
            metadata[key] = attrs["content"]

    # بعضی صفحات اطلاعات را فقط در JSON-LD قرار می‌دهند.
    if not metadata.get("og:description") and not metadata.get("description"):
        for raw_json in re.findall(
            r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            page_html or "", flags=re.I | re.S,
        ):
            try:
                payload = json.loads(html.unescape(raw_json.strip()))
            except Exception:
                continue
            candidates = payload if isinstance(payload, list) else [payload]
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                metadata.setdefault("og:title", candidate.get("headline") or candidate.get("name") or "")
                metadata.setdefault("og:description", candidate.get("description") or "")
                image = candidate.get("thumbnailUrl") or candidate.get("image")
                if isinstance(image, list):
                    image = image[0] if image else ""
                if isinstance(image, dict):
                    image = image.get("url", "")
                metadata.setdefault("og:image", image or "")
                metadata.setdefault("article:published_time", candidate.get("datePublished") or "")
    return metadata


def fetch_instagram_post_metadata(post_url):
    """دریافت متادیتای پست عمومی اینستاگرام با چند مسیر؛ بدون فرض خصوصی‌بودن لینک."""
    clean_url = post_url.split("?")[0].rstrip("/") + "/"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://www.instagram.com/",
    }
    # صفحه اصلی و صفحه embed گاهی خروجی‌های متفاوتی می‌دهند.
    urls_to_try = [clean_url, clean_url + "embed/captioned/"]
    last_error = None
    merged = {}
    for candidate_url in urls_to_try:
        try:
            response = requests.get(candidate_url, headers=headers, timeout=(12, 25), allow_redirects=True)
            if response.status_code in (401, 403, 404, 429):
                last_error = f"HTTP {response.status_code} از Instagram"
                continue
            response.raise_for_status()
            page_meta = _extract_page_metadata(response.text)
            for key, value in page_meta.items():
                if value and not merged.get(key):
                    merged[key] = value
            # اگر کپشن یا تصویر به دست آمد، درخواست اضافه لازم نیست.
            if (merged.get("og:description") or merged.get("description")) and merged.get("og:image"):
                break
        except Exception as ex:
            last_error = str(ex)
            print(f"[INSTAGRAM FETCH] {candidate_url}: {ex}", flush=True)

    title = clean_html(merged.get("og:title") or merged.get("twitter:title") or "")
    description = clean_html(
        merged.get("og:description") or merged.get("description") or
        merged.get("twitter:description") or ""
    )
    image_url = merged.get("og:image") or merged.get("twitter:image") or ""
    video_url = (merged.get("og:video:secure_url") or merged.get("og:video") or
                 merged.get("twitter:player:stream") or "")
    if not description and not image_url and not video_url:
        raise RuntimeError(
            "اینستاگرام به درخواست ربات اطلاعات پست را برنگرداند. "
            "این خطا عمومی یا خصوصی بودن لینک را مشخص نمی‌کند؛ ممکن است محدودیت موقت، "
            f"محدودیت دسترسی هاست یا تغییر ساختار صفحه باشد. جزئیات: {last_error or 'متادیتا پیدا نشد'}"
        )
    # وجود صرف تصویر برای نوشتن خبر کافی نیست؛ از مدل نمی‌خواهیم محتوای تصویر را حدس بزند.
    if len(description) < 20:
        raise RuntimeError(
            "صفحه اینستاگرام دریافت شد، اما کپشن/متن قابل‌استناد کافی در دسترس نبود. "
            "لینک لزوماً خصوصی نیست؛ برای جلوگیری از ساخت خبر حدسی، پردازش متوقف شد."
        )
    return {
        "title": title[:500] or "Instagram post",
        "description": description[:5000],
        "link": clean_url,
        "published": merged.get("article:published_time") or datetime.now(timezone.utc).isoformat(),
        "source": "Instagram",
        "image_urls": [image_url] if image_url.startswith("https://") else [],
        "video_url": video_url if video_url.startswith("https://") else "",
    }


def fetch_youtube_video_metadata(video_id):
    """دریافت اطلاعات عمومی یوتیوب؛ عنوان معتبر به‌تنهایی باعث خطای لینک خصوصی نمی‌شود."""
    canonical = f"https://www.youtube.com/watch?v={video_id}"
    title, channel, description = "", "YouTube", ""
    thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    published = ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    # مسیر اول: oEmbed رسمی یوتیوب (عنوان، کانال و تصویر بندانگشتی).
    try:
        response = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": canonical, "format": "json"},
            headers=headers, timeout=(10, 20),
        )
        response.raise_for_status()
        data = response.json()
        title = clean_html(data.get("title", ""))
        channel = clean_html(data.get("author_name", "YouTube")) or "YouTube"
        thumbnail = data.get("thumbnail_url") or thumbnail
    except Exception as ex:
        print(f"[YOUTUBE OEMBED] {video_id}: {ex}", flush=True)

    # مسیر دوم: متادیتای صفحه watch؛ در صورت شکست، زبان صفحه را هم تغییر می‌دهیم.
    for page_url in (canonical, canonical + "&hl=en"):
        try:
            response = requests.get(page_url, headers=headers, timeout=(12, 25))
            response.raise_for_status()
            meta = _extract_page_metadata(response.text)
            title = title or clean_html(meta.get("og:title") or meta.get("twitter:title") or "")
            description = description or clean_html(
                meta.get("og:description") or meta.get("description") or
                meta.get("twitter:description") or ""
            )
            thumbnail = meta.get("og:image") or meta.get("twitter:image") or thumbnail
            channel = clean_html(meta.get("author") or channel) or "YouTube"
            published = meta.get("datePublished") or meta.get("uploadDate") or published
            if title and len(description) >= 30:
                break
        except Exception as ex:
            print(f"[YOUTUBE PAGE] {page_url}: {ex}", flush=True)

    if not title:
        raise RuntimeError(
            "اطلاعات ویدئوی YouTube از مسیرهای عمومی دریافت نشد. "
            "این موضوع به‌تنهایی به معنی خصوصی یا حذف‌شدن ویدئو نیست؛ ممکن است یوتیوب "
            "درخواست‌های سرور ربات را محدود کرده باشد."
        )

    metadata_only = len(description.strip()) < 30
    if metadata_only:
        # عنوان و کانال را نگه می‌داریم، اما به مدل صریحاً می‌گوییم جزئیات نسازد.
        description = (
            "توضیحات ویدئو از صفحه عمومی قابل دریافت نبود. "
            "تنها داده‌های قابل اتکا همین عنوان و نام کانال هستند؛ "
            "هیچ جزئیات دیگری درباره محتوای ویدئو در دسترس نیست."
        )

    return {
        "title": title[:500], "description": description[:5000],
        "link": canonical,
        "published": published or datetime.now(timezone.utc).isoformat(),
        "source": f"YouTube / {channel}",
        "image_urls": [thumbnail] if thumbnail.startswith("https://") else [],
        "video_url": "", "metadata_only": metadata_only,
    }

def unwrap_telegram_share_url(post_url):
    """لینک واسط Share تلگرام را به URL اصلی داخل پارامتر url تبدیل می‌کند."""
    value = str(post_url or "").strip().strip("<>\"'")
    try:
        parsed = urlparse(value)
        host = (parsed.netloc or "").lower().removeprefix("www.")
        if host in ("t.me", "telegram.me") and parsed.path.rstrip("/").lower() in ("/share/url", "/share"):
            params = parse_qs(parsed.query)
            candidates = params.get("url", [])
            if candidates:
                target = unquote(candidates[0]).strip()
                if target.startswith(("https://", "http://")):
                    return target
            # برخی کلاینت‌ها لینک را داخل پارامتر text قرار می‌دهند.
            for text_value in params.get("text", []):
                match = re.search(r"https?://[^\s<>]+", unquote(text_value), re.I)
                if match:
                    return match.group(0).rstrip(".,!?؛،)]}>")
    except Exception:
        pass
    return value


def fetch_telegram_post_metadata(post_url, info):
    """متن و پیش‌نمایش یک پیام عمومی تلگرام را از صفحه وب آن می‌خواند."""
    username = info.get("account", "")
    message_id = info.get("post_id", "")
    if not username or not message_id:
        raise RuntimeError("لینک پیام تلگرام معتبر نیست.")
    page_url = f"https://t.me/s/{username}/{message_id}"
    response = requests.get(page_url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }, timeout=(8, 20), allow_redirects=True)
    response.raise_for_status()
    metadata = _extract_page_metadata(response.text)
    title = html.unescape(metadata.get("og:title") or metadata.get("twitter:title") or f"پیام تلگرام از @{username}")
    description = html.unescape(metadata.get("og:description") or metadata.get("twitter:description") or metadata.get("description") or "").strip()
    image = metadata.get("og:image") or metadata.get("twitter:image") or ""
    if not description and not image:
        raise RuntimeError("متن پیام از لینک تلگرام قابل دریافت نبود. اگر کانال خصوصی است یا پیام محدودیت نمایش دارد، خود پیام را فوروارد کن.")
    return {
        "title": title[:500], "description": description[:5000], "link": info["canonical"],
        "published": datetime.now(timezone.utc).isoformat(), "source": f"Telegram / @{username}",
        "image_urls": [image] if image.startswith("https://") else [], "video_url": "",
    }


def parse_supported_post_url(post_url):
    """تشخیص لینک عمومی پست از X، Instagram، Telegram یا YouTube؛ شامل لینک Share تلگرام."""
    value = unwrap_telegram_share_url(post_url).strip().rstrip("/ ")
    m = re.search(r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/status/(\d+)", value, re.I)
    if m:
        account, post_id = m.group(1), m.group(2)
        return {"platform": "x", "account": account, "post_id": post_id,
                "canonical": f"https://x.com/{account}/status/{post_id}",
                "feed_path": f"/twitter/tweet/{account}/status/{post_id}",
                "name": f"پست X از @{account}"}
    # لینک عمومی پیام تلگرام: t.me/channel/123 یا telegram.me/channel/123
    m = re.search(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,})/(\d+)(?:[/?#]|$)", value, re.I)
    if m and m.group(1).lower() not in ("share", "s", "c", "addstickers", "joinchat"):
        account, post_id = m.group(1), m.group(2)
        return {"platform": "telegram", "account": account, "post_id": post_id,
                "canonical": f"https://t.me/{account}/{post_id}", "feed_path": "",
                "name": f"پیام تلگرام از @{account}"}
    # لینک‌های خصوصی t.me/c/... قابل دریافت عمومی از صفحه وب نیستند.
    m = re.search(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/c/(\d+)/(\d+)", value, re.I)
    if m:
        raise ValueError("این لینک مربوط به پیام کانال خصوصی تلگرام است؛ برای ساخت پست، خود پیام را فوروارد کن.")

    m = re.search(r"https?://(?:www\.)?instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)", value, re.I)
    if m:
        shortcode = m.group(1)
        post_kind = re.search(r"instagram\.com/(p|reel|tv)/", value, re.I).group(1).lower()
        return {"platform": "instagram", "account": "Instagram", "post_id": shortcode,
                "canonical": f"https://www.instagram.com/{post_kind}/{shortcode}/",
                "feed_path": "",
                "name": "پست منتخب اینستاگرام"}
    # YouTube watch, youtu.be, Shorts, Live and Embed URLs.
    youtube_patterns = [
        r"https?://(?:www\.|m\.)?youtube\.com/watch\?(?:[^#\s]*&)?v=([A-Za-z0-9_-]{11})",
        r"https?://youtu\.be/([A-Za-z0-9_-]{11})",
        r"https?://(?:www\.|m\.)?youtube\.com/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})",
    ]
    for pattern in youtube_patterns:
        match = re.search(pattern, value, re.I)
        if match:
            video_id = match.group(1)
            return {"platform": "youtube", "account": "YouTube", "post_id": video_id,
                    "canonical": f"https://www.youtube.com/watch?v={video_id}",
                    "feed_path": "", "name": "ویدئوی منتخب YouTube"}
    raise ValueError("لینک پشتیبانی نمی‌شود. لینک عمومی X، Instagram، YouTube یا پیام عمومی تلگرام را بفرست؛ لینک Share تلگرام هم پذیرفته می‌شود.")


def process_direct_post(post_url, provider="auto", review_chat_id=None, manual_summary=None):
    """یک پست مشخص از لینک ارسالی را دریافت و برای بازبینی آماده می‌کند."""
    info = parse_supported_post_url(post_url)
    source = {
        "key": f"direct_{info['platform']}_{info['account'].lower()}",
        "name": info["name"], "account": info["account"],
        "heading": "✨ پیشنهادی ناکاماایران",
    }
    if info["platform"] == "instagram":
        item = fetch_instagram_post_metadata(info["canonical"])
    elif info["platform"] == "telegram":
        item = fetch_telegram_post_metadata(info["canonical"], info)
    elif info["platform"] == "youtube":
        item = fetch_youtube_video_metadata(info["post_id"])
    else:
        items = None
        last_error = None
        for instance in RSSHUB_INSTANCES:
            # هر آینه را حداکثر دو بار امتحان کن؛ یک timeout موقت نباید کل لینک را خراب کند.
            for attempt in range(2):
                try:
                    items = fetch_news_from_feed(instance.rstrip("/") + info["feed_path"])
                    if items:
                        break
                    last_error = f"{instance}: فید خالی یا غیرقابل‌خواندن بود"
                except Exception as ex:
                    last_error = ex
                if attempt == 0:
                    time.sleep(2)
            if items:
                break
        if not items:
            raise RuntimeError(f"دریافت پست از لینک ناموفق بود؛ ممکن است پست خصوصی/حذف‌شده باشد یا RSSHub آن را پشتیبانی نکند. {last_error or ''}")
        item = next((x for x in items if info["post_id"] in x.get("link", "")), None)
        if item is None:
            raise RuntimeError("پست موردنظر در خروجی منبع پیدا نشد؛ لینک یا دسترسی عمومی آن را بررسی کن.")
    item["link"] = info["canonical"]
    item["title"] = item.get("title") or info["name"]
    review_chat = str(review_chat_id or REVIEW_CHAT_ID or next(iter(ADMIN_USER_IDS), ""))
    if not review_chat:
        raise RuntimeError("برای بازبینی خبر مستقیم، REVIEW_CHAT_ID یا ADMIN_USER_IDS تنظیم نشده است.")
    row_id = db_claim_news(source, item, review_chat, manual_rebuild=(manual_summary is not None))
    if row_id is None:
        print(f"[NEWS] لینک مستقیم قبلاً پردازش شده است: {item['link']}", flush=True)
        return 0
    try:
        if manual_summary is not None:
            translated = {"title": clean_html(item.get("title") or info["name"])[:300],
                          "summary": manual_summary.strip()[:3500]}
        else:
            translated = translate_user_submitted_item(source, item)
            if translated is None:
                db_set_pending_status(row_id, "rejected")
                db_add_seen(source["key"], item)
                return 0
        completion = db_complete_claim(row_id, translated["title"], translated["summary"])
        if completion == "duplicate":
            return 0
        if completion is not True:
            raise RuntimeError("رزرو خبر مستقیم پیش از تکمیل از دست رفت.")
    except Exception:
        db_set_pending_status(row_id, "failed")
        raise
    review_text = review_message_text(source, item, translated["title"], translated["summary"])
    keyboard = {"inline_keyboard": [
        [{"text": "✅ تأیید و انتشار", "callback_data": f"approve_news:{row_id}"},
         {"text": "❌ رد خبر", "callback_data": f"reject_news:{row_id}"}],
        [{"text": "✏️ اصلاح متن", "callback_data": f"edit_news:{row_id}"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}
    review_result = tg("sendMessage", chat_id=review_chat, text=review_text,
                       parse_mode="HTML", reply_markup=keyboard,
                       link_preview_options={"is_disabled": True})
    if not review_result or not review_result.get("ok"):
        db_set_pending_status(row_id, "review_error")
        raise RuntimeError("ارسال لینک برای بازبینی به گفت‌وگوی خصوصی ناموفق بود.")
    review_message_id = review_result["result"]["message_id"]
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE news_pending SET review_chat_id=%s, review_message_id=%s WHERE id=%s",
                        (review_chat, review_message_id, row_id))
        conn.commit()
    print(f"[NEWS] پست منتخب {info['platform']} با {provider} برای بازبینی ارسال شد.", flush=True)
    return 1


def get_today_unseen_items(source):
    items = fetch_source_news(source)
    if items is None:
        raise SourceUnavailableError(
            f"هیچ‌یک از مسیرهای دریافت برای @{source['account']} پاسخ معتبر ندادند؛ "
            "مشکل از RSS یا دسترسی به منبع خبری است."
        )
    today_tehran = datetime.now(ZoneInfo(TIMEZONE)).date()
    eligible = []
    stats = {"today": 0, "already_recorded": 0, "missing_date": 0, "other_date": 0}
    for item in items:
        published = parse_feed_date(item.get("published"))
        if not published:
            stats["missing_date"] += 1
            if source.get("account") == "TheWillOfMarco":
                print(
                    "[NEWS DATE DEBUG] "
                    f"عنوان={clean_html(item.get('title', ''))[:100]} | "
                    f"خام RSS={item.get('published_raw') or 'ناموجود'} | "
                    "UTC=ناموجود | تهران=ناموجود",
                    flush=True,
                )
            continue
        published_utc = published.astimezone(timezone.utc)
        published_local = published.astimezone(ZoneInfo(TIMEZONE))
        if source.get("account") == "TheWillOfMarco":
            print(
                "[NEWS DATE DEBUG] "
                f"عنوان={clean_html(item.get('title', ''))[:100]} | "
                f"خام RSS={item.get('published_raw') or 'ناموجود'} | "
                f"UTC={published_utc.isoformat()} | "
                f"تهران={published_local.isoformat()}",
                flush=True,
            )
        if published_local.date() != today_tehran:
            stats["other_date"] += 1
            continue
        stats["today"] += 1
        if db_is_seen_or_pending(source["key"], item["link"]):
            stats["already_recorded"] += 1
        else:
            eligible.append(item)
    return eligible, len(items), today_tehran, stats


def channels_status_text():
    rows = db_get_today_pending()
    if not rows:
        return "📭 امروز پست تأییدنشده‌ای در صف نداریم."
    lines = [f"📋 پست‌های منتشرنشده امروز: {len(rows)} مورد", ""]
    for row_id, source_key, title, post_url, created_at in rows:
        source = next((x for x in NEWS_SOURCES if x["key"] == source_key), None)
        name = source["name"] if source else source_key
        local_time = created_at.astimezone(ZoneInfo(TIMEZONE)).strftime("%H:%M") if created_at else "--:--"
        lines.append(f"• #{row_id} | {name} | {local_time} | {title[:100]}\n{post_url}")
    return "\n\n".join(lines)


def process_source(source, provider="gemini", review_chat_id=None):
    """یک خبر را رزرو می‌کند، با موتور انتخابی آماده بازبینی می‌سازد و از پردازش موازی تکراری جلوگیری می‌کند."""
    print(f"[NEWS] بررسی دستی @{source['account']} با {provider}", flush=True)
    candidates, total, today_tehran, filter_stats = get_today_unseen_items(source)
    print(
        f"[NEWS] تاریخ مبنا: {today_tehran.isoformat()} ({TIMEZONE})؛ "
        f"{len(candidates)} پست جدیدِ بدون سابقه (از {total} پست فید). سقف این اجرا: 1.",
        flush=True,
    )
    print(
        "[NEWS FILTER] "
        f"امروز={filter_stats['today']} | قبلاً ثبت‌شده/ردشده/درانتظار={filter_stats['already_recorded']} | "
        f"بدون تاریخ={filter_stats['missing_date']} | تاریخ دیگر={filter_stats['other_date']}",
        flush=True,
    )
    # بازبینی را به همان ادمینی بفرست که عملیات را آغاز کرده است؛ در غیر این صورت ادمین دوم دکمه‌ها را نمی‌بیند.
    review_chat = str(review_chat_id or REVIEW_CHAT_ID or next(iter(ADMIN_USER_IDS), ""))
    if not review_chat:
        raise RuntimeError("برای دریافت پست‌های بازبینی، REVIEW_CHAT_ID یا ADMIN_USER_IDS باید تنظیم باشد.")
    if not candidates:
        raise NoNewPostsError(
            f"منبع @{source['account']} بررسی شد، اما پست تازه و واجد شرایطی برای امروز پیدا نشد."
        )

    item = candidates[0]
    row_id = db_claim_news(source, item, review_chat)
    if row_id is None:
        print(f"[NEWS] این لینک قبلاً توسط یک موتور دیگر رزرو/پردازش شده است: {item['link']}", flush=True)
        return 0
    try:
        try:
            translated = translate_source_item(source, item, provider=provider)
        except Exception as ex:
            raise AIProcessingError(
                f"پست دریافت شد، اما موتور {provider} در پردازش آن خطا داد: {ex}"
            ) from ex

        if translated is None:
            print(f"[NEWS] محتوای قابل‌تأیید نبود؛ رد شد: {item['link']}", flush=True)
            db_set_pending_status(row_id, "rejected")
            db_add_seen(source["key"], item)
            raise UnverifiedNewsError(
                f"موتور {provider} این پست را خبر قابل‌تأیید تشخیص نداد؛ پست به‌عنوان خبر منتشر نمی‌شود."
            )

        completion = db_complete_claim(row_id, translated['title'], translated['summary'])
        if completion == "duplicate":
            print(f"[NEWS DEDUP] خبر {item['link']} به دلیل تکراری بودن در همین دسته وارد بازبینی نشد.", flush=True)
            return 0
        if completion is not True:
            raise RuntimeError("رزرو خبر پیش از تکمیل از دست رفت؛ برای جلوگیری از انتشار تکراری متوقف شد.")
        review_text = review_message_text(source, item, translated['title'], translated['summary'])
        keyboard = {"inline_keyboard": [
            [
                {"text": "✅ تأیید و انتشار", "callback_data": f"approve_news:{row_id}"},
                {"text": "❌ رد خبر", "callback_data": f"reject_news:{row_id}"},
            ],
            [{"text": "✏️ اصلاح متن", "callback_data": f"edit_news:{row_id}"}],
            [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
        ]}
        review_result = tg(
            "sendMessage", chat_id=review_chat, text=review_text,
            parse_mode="HTML", reply_markup=keyboard,
            link_preview_options={"is_disabled": True},
        )
        if not review_result or not review_result.get("ok"):
            db_set_pending_status(row_id, "review_error")
            raise RuntimeError("ارسال پیام بازبینی ناموفق بود؛ شناسه چت و شروع گفت‌وگو با ربات را بررسی کن.")
        review_message_id = review_result["result"]["message_id"]
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE news_pending SET review_chat_id=%s, review_message_id=%s WHERE id=%s",
                    (str(review_chat), review_message_id, row_id),
                )
            conn.commit()
        print(f"[NEWS] خبر {row_id} برای بازبینی ارسال شد؛ موتورهای دیگر این لینک را دوباره پردازش نمی‌کنند.", flush=True)
        return 1
    except UnverifiedNewsError:
        # این ردِ محتوایی است، نه خطای فنی؛ وضعیت rejected و سابقه خبر حفظ می‌شود.
        raise
    except Exception as ex:
        # خطای فنی اجازه می‌دهد بعداً همان خبر دوباره تلاش شود؛ تا آن زمان خبر به موتور دیگری واگذار نمی‌شود.
        try:
            db_set_pending_status(row_id, "failed")
        except Exception:
            pass
        print(f"[NEWS ITEM ERROR] @{source['account']} {item.get('link')}: {ex}", flush=True)
        raise





def build_forwarded_telegram_item(message, sender_id):
    """Extract caption and every supported Telegram photo/video/GIF media item."""
    text = (message.get("caption") or message.get("text") or "").strip()
    if not text:
        raise ValueError("پیام فورواردشده متن یا کپشن ندارد؛ لطفاً پیام دارای کپشن یا متن را فوروارد کن.")

    media_items = list(message.get("_album_media_items") or [])
    if not media_items:
        if message.get("photo"):
            media_items.append({"type": "photo", "sizes": message["photo"]})
        elif message.get("video"):
            media_items.append({"type": "video", "file": message["video"]})
        elif message.get("animation"):
            media_items.append({"type": "animation", "file": message["animation"]})
        elif message.get("document") and str(message["document"].get("mime_type", "")).startswith("video/"):
            media_items.append({"type": "animation", "file": message["document"]})

    normalized_media = []
    unique_media_ids = []
    for media in media_items:
        media_type = media.get("type")
        if media_type == "photo":
            sizes = media.get("sizes") or []
            if not sizes:
                continue
            best = max(sizes, key=lambda x: int(x.get("file_size", 0)))
        else:
            best = media.get("file") or {}
        file_id = best.get("file_id")
        if not file_id or file_id in unique_media_ids:
            continue
        unique_media_ids.append(file_id)
        normalized_media.append({"type": media_type, "file_id": file_id})
    # متن فورواردشده به‌تنهایی هم ورودی معتبر است؛ اگر رسانه‌ای باشد همان رسانه حفظ می‌شود.

    origin = message.get("forward_origin") or {}
    origin_chat = {}
    origin_message_id = None
    if origin.get("type") == "channel":
        origin_chat = origin.get("chat") or {}
        origin_message_id = origin.get("message_id")
    elif origin.get("type") == "chat":
        origin_chat = origin.get("sender_chat") or {}
        origin_message_id = origin.get("message_id")
    else:
        # سازگاری با فیلدهای قدیمی Bot API
        origin_chat = message.get("forward_from_chat") or {}
        origin_message_id = message.get("forward_from_message_id")

    username = (origin_chat.get("username") or "").strip()
    chat_id = str(origin_chat.get("id", ""))
    if username and origin_message_id:
        permalink = f"https://t.me/{username}/{origin_message_id}"
    elif chat_id.startswith("-100") and origin_message_id:
        permalink = f"https://t.me/c/{chat_id[4:]}/{origin_message_id}"
    else:
        # لینک داخلی یکتا برای جلوگیری از پردازش دوباره پیام‌های بدون permalink عمومی
        fingerprint = hashlib.sha256((text + "|" + "|".join(unique_media_ids) + "|" + str(origin_chat.get("title", ""))).encode("utf-8")).hexdigest()[:32]
        permalink = f"forwarded://{fingerprint}"

    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "پیام منتخب تلگرام")
    return {
        "title": first_line[:300],
        "description": text[:5000],
        "link": permalink,
        "published": datetime.now(timezone.utc).isoformat(),
        "source": "Telegram Forward",
        # Keep typed Telegram file_ids in the existing JSONB media column.
        "image_urls": normalized_media,
        "video_url": "",
    }


def process_forwarded_telegram(item, provider="auto", review_chat_id=None, manual_summary=None):
    source = _source_for_key("direct_telegram_forward")
    review_chat = str(review_chat_id or REVIEW_CHAT_ID or next(iter(ADMIN_USER_IDS), ""))
    if not review_chat:
        raise RuntimeError("برای دریافت پست بازبینی، REVIEW_CHAT_ID یا ADMIN_USER_IDS تنظیم نشده است.")
    row_id = db_claim_news(source, item, review_chat, manual_rebuild=(manual_summary is not None))
    if row_id is None:
        return 0
    try:
        if manual_summary is not None:
            translated = {"title": clean_html(item.get("title") or "پیشنهاد ناکاماایران")[:300],
                          "summary": manual_summary.strip()[:3500]}
        else:
            translated = translate_user_submitted_item(source, item)
            if translated is None:
                db_set_pending_status(row_id, "rejected")
                db_add_seen(source["key"], item)
                return 0
        completion = db_complete_claim(row_id, translated["title"], translated["summary"])
        if completion == "duplicate":
            print(f"[NEWS DEDUP] پیام فورواردشده #{row_id} تکراری بود و وارد بازبینی نشد.", flush=True)
            return 0
        if completion is not True:
            raise RuntimeError("رزرو پیام فورواردشده پیش از تکمیل از دست رفت.")
        review_text = review_message_text(source, item, translated["title"], translated["summary"])
        keyboard = {"inline_keyboard": [
            [{"text": "✅ تأیید و انتشار", "callback_data": f"approve_news:{row_id}"},
             {"text": "❌ رد خبر", "callback_data": f"reject_news:{row_id}"}],
            [{"text": "✏️ اصلاح متن", "callback_data": f"edit_news:{row_id}"}],
            [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
        ]}
        sent = tg("sendMessage", chat_id=review_chat, text=review_text,
                  parse_mode="HTML", reply_markup=keyboard,
                  link_preview_options={"is_disabled": True})
        if not sent or not sent.get("ok"):
            db_set_pending_status(row_id, "review_error")
            raise RuntimeError("ارسال پیام بازبینی ناموفق بود.")
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE news_pending SET review_chat_id=%s, review_message_id=%s WHERE id=%s",
                            (str(review_chat), sent["result"]["message_id"], row_id))
            conn.commit()
        return 1
    except Exception:
        try:
            db_set_pending_status(row_id, "failed")
        except Exception:
            pass
        raise

def _source_for_key(source_key):
    source = next((x for x in NEWS_SOURCES if x["key"] == source_key), None)
    if source_key == "direct_telegram_forward":
        return {"key": source_key, "name": "پیام فورواردشده تلگرام", "account": "Telegram",
                "heading": "✨ پیشنهادی ناکاماایران", "hashtags": "#ناکاما_ایران #انیمه #وان_پیس"}
    if source is None and source_key.startswith("direct_"):
        account = source_key[len("direct_"):]
        source = {"key": source_key, "name": f"پست مستقیم از @{account}", "account": account,
                  "heading": "✨ پیشنهادی ناکاماایران", "hashtags": "#ناکاما_ایران #اخبار #انیمه #فیلم_و_سریال"}
    return source


def publish_pending_news(row_id, callback_query=None, corrected_body=None):
    sender_id = str((callback_query or {}).get("from", {}).get("id", ""))
    callback_id = (callback_query or {}).get("id")
    if sender_id not in ADMIN_USER_IDS:
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="⛔ اجازه انتشار نداری.", show_alert=True)
        return False
    row = db_get_pending_full(row_id)
    if not row:
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="این خبر پیدا نشد.", show_alert=True)
        return False
    _, source_key, post_url, title, body, image_urls, video_url, status, review_chat, review_message = row
    if status != "pending":
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="این خبر قبلاً بررسی شده است.", show_alert=True)
        return False
    if corrected_body is not None:
        body = corrected_body.strip()
        if not body or not db_update_pending_body(row_id, body):
            if callback_id:
                tg("answerCallbackQuery", callback_query_id=callback_id, text="متن اصلاح‌شده خالی یا نامعتبر است.", show_alert=True)
            return False

    source = _source_for_key(source_key)
    if source is None:
        db_set_pending_status(row_id, "error")
        return False
    db_set_pending_status(row_id, "publishing")
    # قالب قدیمی به‌همراه لینک کانال و هشتگ‌های مرتبط با دسته.
    # سقف پیام متنی ۴۰۹۶ و سقف کپشن رسانه ۱۰۲۴ نویسه است.
    caption = format_news_caption(source["heading"], title, body, source.get("hashtags", ""))
    if source_key == "direct_telegram_forward" and image_urls and isinstance(image_urls[0], dict):
        result = send_forwarded_telegram_media(image_urls, caption, caption)
    else:
        result = send_news_with_images(
            caption, image_urls or [], caption,
            video_url=video_url or "",
        )
    if result and result.get("ok"):
        db_set_pending_status(row_id, "published")
        db_add_seen(source_key, {"link": post_url, "published": None})
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="✅ منتشر شد.")
        if review_chat and review_message:
            tg("editMessageReplyMarkup", chat_id=review_chat, message_id=review_message, reply_markup={"inline_keyboard": []})
            tg("sendMessage", chat_id=review_chat, text=f"✅ خبر شماره {row_id} با موفقیت در کانال منتشر شد.")
        print(f"[PUBLISH] خبر {row_id} منتشر شد.", flush=True)
        return True
    db_set_pending_status(row_id, "pending")
    if callback_id:
        tg("answerCallbackQuery", callback_query_id=callback_id, text="❌ انتشار ناموفق بود؛ دوباره تلاش کن.", show_alert=True)
    return False


def reject_pending_news(row_id, callback_query):
    sender_id = str(callback_query.get("from", {}).get("id", ""))
    if sender_id not in ADMIN_USER_IDS:
        tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="⛔ اجازه رد خبر نداری.", show_alert=True)
        return
    row = db_get_pending_full(row_id)
    if not row or row[7] != "pending":
        tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="این خبر دیگر در انتظار بررسی نیست.", show_alert=True)
        return
    if not db_reject_pending(row_id):
        tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="این خبر دیگر در انتظار بررسی نیست.", show_alert=True)
        return
    tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="خبر رد شد و به آرشیو ردشده‌ها اضافه شد.")
    msg = callback_query.get("message", {})
    tg("editMessageReplyMarkup", chat_id=msg.get("chat", {}).get("id"), message_id=msg.get("message_id"), reply_markup={"inline_keyboard": []})
    tg("sendMessage", chat_id=msg.get("chat", {}).get("id"), text=f"❌ خبر شماره {row_id} رد شد.", reply_markup=home_keyboard())


def source_account_keyboard(source):
    accounts = source.get("accounts") or [source["account"]]
    descriptions = source.get("account_descriptions", {})
    rows = [[{"text": f"@{account} — {descriptions.get(account, 'منبع خبری')}",
              "callback_data": f"account:{source['key']}:{account}"}]
            for account in accounts]
    rows.append([{"text": "🏠 صفحه اصلی", "callback_data": "home"}])
    return {"inline_keyboard": rows}


def show_source_account_choice(chat_id, source, message=None):
    text_value = (
        f"📡 <b>انتخاب منبع {e(source['name'])}</b>\n\n"
        "خبرها از کدام اکانت X دریافت شوند؟"
    )
    if message:
        tg("editMessageText", chat_id=chat_id, message_id=message.get("message_id"),
           text=text_value, parse_mode="HTML", reply_markup=source_account_keyboard(source))
    else:
        tg("sendMessage", chat_id=chat_id, text=text_value, parse_mode="HTML",
           reply_markup=source_account_keyboard(source))


def ai_choice_keyboard(source):
    source_key = source["key"]
    account = source["account"]
    suffix = f"{source_key}:{account}"
    return {"inline_keyboard": [
        [{"text": "✨ Gemini", "callback_data": f"ai:gemini:{suffix}"}],
        [{"text": "🧠 Groq", "callback_data": f"ai:groq:{suffix}"}],
        [{"text": "⚡ SambaNova", "callback_data": f"ai:sambanova:{suffix}"}],
        [{"text": "☁️ Cloudflare AI", "callback_data": f"ai:cloudflare:{suffix}"}],
        [{"text": "🔙 انتخاب منبع دیگر", "callback_data": f"source:{source_key}"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def direct_ai_choice_keyboard():
    return {"inline_keyboard": [
        [{"text": "✨ Gemini (اصلی)", "callback_data": "direct_ai:gemini"}],
        [{"text": "🧠 Groq", "callback_data": "direct_ai:groq"}],
        [{"text": "⚡ SambaNova", "callback_data": "direct_ai:sambanova"}],
        [{"text": "☁️ Cloudflare AI", "callback_data": "direct_ai:cloudflare"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def show_ai_choice(chat_id, source, message=None):
    text_value = (f"🤖 <b>انتخاب هوش مصنوعی</b>\n\n"
                  f"منبع انتخاب‌شده: @{e(source['account'])}\n"
                  f"برای ساخت خبر {e(source['name'])} کدام مدل را استفاده کنیم؟")
    if message:
        tg("editMessageText", chat_id=chat_id, message_id=message.get("message_id"),
           text=text_value, parse_mode="HTML", reply_markup=ai_choice_keyboard(source))
    else:
        tg("sendMessage", chat_id=chat_id, text=text_value, parse_mode="HTML",
           reply_markup=ai_choice_keyboard(source))


POLL_FEEDS = {
    "crunchyroll": {"name": "Crunchyroll News", "url": "https://cr-news-api-service.prd.crunchyrollsvc.com/v1/en-US/rss"},
    "ann": {"name": "Anime News Network", "url": "https://www.animenewsnetwork.com/news/rss.xml?ann-edition=w"},
}


def fetch_poll_article(source_key):
    """آخرین مقاله مناسب را از RSS رسمی/منتشرشده منبع دریافت می‌کند."""
    source = POLL_FEEDS[source_key]
    response = requests.get(source["url"], headers={"User-Agent": "Mozilla/5.0 NakamaIranBot/1.0"}, timeout=(15, 35))
    response.raise_for_status()
    root = ET.fromstring(response.content)
    items = root.findall(".//item")
    if not items:
        items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    for item in items[:8]:
        title = get_xml_text(item, ["title", "{http://www.w3.org/2005/Atom}title"])
        link = get_xml_text(item, ["link"])
        if not link:
            link_el = item.find("{http://www.w3.org/2005/Atom}link")
            link = link_el.attrib.get("href", "") if link_el is not None else ""
        desc = get_xml_text(item, ["description", "{http://purl.org/rss/1.0/modules/content/}encoded", "{http://www.w3.org/2005/Atom}summary", "{http://www.w3.org/2005/Atom}content"])
        desc = clean_html(desc)
        if not title or not link:
            continue
        article_text = desc
        # تلاش برای دریافت متن کامل مقاله؛ در صورت محدودیت، از خلاصه RSS استفاده می‌شود.
        try:
            page = requests.get(link, headers={"User-Agent": "Mozilla/5.0 (compatible; NakamaIranBot/1.0)"}, timeout=(12, 25))
            if page.ok:
                raw = page.text
                raw = re.sub(r"(?is)<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", " ", raw)
                blocks = re.findall(r"(?is)<(?:article|main)[^>]*>(.*?)</(?:article|main)>", raw)
                if blocks:
                    candidate = clean_html(" ".join(blocks))
                    if len(candidate) > len(article_text):
                        article_text = candidate
        except Exception as ex:
            print(f"[POLL ARTICLE FETCH] {link}: {ex}", flush=True)
        if len(article_text) >= 80:
            return {"title": clean_html(title)[:400], "text": article_text[:10000], "url": link, "source": source["name"]}
    raise RuntimeError(f"{source['name']} فید معتبری دارد اما مقاله قابل‌استفاده‌ای پیدا نشد.")


def generate_poll_question(article, provider="gemini"):
    prompt = f"""از مقاله زیر یک سؤال چهارگزینه‌ای دقیق و جذاب برای مخاطبان فارسی‌زبان انیمه بساز.
فقط از اطلاعاتی استفاده کن که صریحاً در مقاله آمده؛ اگر مقاله برای سؤال قابل‌اتکا کافی نیست، NO_VALID_QUESTION برگردان.
سؤال باید مستقل و قابل‌فهم باشد. چهار گزینه کوتاه و متمایز باشند و فقط یک پاسخ درست داشته باشند.
پاسخ درست را با correct_option به‌صورت عدد صفر تا سه مشخص کن. explanation یک توضیح کوتاه درباره دلیل پاسخ درست باشد.
عنوان مقاله: {article['title']}
متن مقاله: {article['text']}
خروجی فقط JSON معتبر:
{{"question":"...؟","options":["...","...","...","..."],"correct_option":0,"explanation":"..."}}"""
    if provider == "gemini":
        if not (GEMINI_KEY or GEMINI_KEY2):
            raise RuntimeError("GEMINI_KEY یا GEMINI_KEY2 تنظیم نشده است.")
        raw = gemini_request({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024, "responseMimeType": "application/json"}})
    elif provider == "groq":
        raw = groq_request(prompt)
    elif provider == "sambanova":
        raw = sambanova_request(prompt)
    elif provider == "cloudflare":
        raw = cloudflare_request(prompt)
    else:
        raise ValueError("موتور هوش مصنوعی نامعتبر است.")
    if "NO_VALID_QUESTION" in raw:
        raise RuntimeError("مقاله انتخاب‌شده اطلاعات کافی برای ساخت سؤال دقیق نداشت.")
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    data = json.loads(cleaned)
    question = str(data.get("question", "")).strip()
    options = data.get("options")
    correct = data.get("correct_option")
    if not question or not isinstance(options, list) or len(options) != 4 or not all(isinstance(x, str) and x.strip() for x in options) or correct not in range(4):
        raise RuntimeError("ساختار سؤال تولیدشده معتبر نبود؛ دوباره امتحان کن.")
    return {"question": question[:300], "options": [x.strip()[:100] for x in options], "correct_option": correct, "explanation": str(data.get("explanation", ""))[:200], "article": article}


def poll_source_keyboard():
    return {"inline_keyboard": [
        [{"text": "📰 Crunchyroll News", "callback_data": "pollsource:crunchyroll"}],
        [{"text": "📰 Anime News Network", "callback_data": "pollsource:ann"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def poll_ai_keyboard(source_key):
    return {"inline_keyboard": [
        [{"text": "✨ Gemini (اصلی)", "callback_data": f"pollai:gemini:{source_key}"}],
        [{"text": "🧠 Groq", "callback_data": f"pollai:groq:{source_key}"}],
        [{"text": "⚡ SambaNova", "callback_data": f"pollai:sambanova:{source_key}"}],
        [{"text": "☁️ Cloudflare AI", "callback_data": f"pollai:cloudflare:{source_key}"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def build_poll_preview(poll):
    labels = ["A", "B", "C", "D"]
    lines = ["📊 <b>پیش‌نمایش نظرسنجی ناکاما ایران</b>", "━━━━━━━━━━━━━━", "", f"❓ <b>{e(poll['question'])}</b>", ""]
    lines += [f"{labels[i]}) {e(option)}" for i, option in enumerate(poll["options"])]
    lines += ["", f"✅ پاسخ صحیح: گزینه {labels[poll['correct_option']]}"]
    if poll.get("explanation"):
        lines += [f"💡 توضیح: {e(poll['explanation'])}"]
    lines += ["", f"📚 منبع: {e(poll['article']['source'])}", f"🔗 {e(poll['article']['url'])}", "", "با تأیید تو به‌صورت Quiz Poll در کانال منتشر می‌شود."]
    return "\n".join(lines)


def publish_quiz_poll(poll):
    result = tg("sendPoll", chat_id=CHANNEL, question=poll["question"], options=poll["options"], type="quiz", correct_option_id=poll["correct_option"], explanation=poll.get("explanation", "")[:200], is_anonymous=True)
    return bool(result and result.get("ok"))


def forwarded_ai_choice_keyboard():
    return {"inline_keyboard": [
        [{"text": "✨ Gemini (اصلی)", "callback_data": "forward_ai:gemini"}],
        [{"text": "🧠 Groq", "callback_data": "forward_ai:groq"}],
        [{"text": "⚡ SambaNova", "callback_data": "forward_ai:sambanova"}],
        [{"text": "☁️ Cloudflare AI", "callback_data": "forward_ai:cloudflare"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def submitted_post_mode_keyboard(kind):
    return {"inline_keyboard": [
        [{"text": "🤖 ساخت پست با هوش مصنوعی", "callback_data": f"{kind}_mode:ai"}],
        [{"text": "✍️ ساخت متن دستی", "callback_data": f"{kind}_mode:manual"}],
        [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
    ]}


def home_keyboard():
    return {"inline_keyboard": [
        [{"text": "🏴‍☠️ اخبار وان‌پیس", "callback_data": "source:onepiece"}],
        [{"text": "🎌 اخبار انیمه", "callback_data": "source:anime"}],
        [{"text": "🎬 اخبار هالیوود", "callback_data": "source:hollywood"}],
        [{"text": "🔗 پست با لینک منتخب", "callback_data": "direct_link"}],
        [{"text": "📨 فوروارد پیام تلگرام", "callback_data": "forward_telegram"}],
        [{"text": "📊 ساخت نظرسنجی انیمه", "callback_data": "make_poll"}],
        [{"text": "📋 پست‌های منتشرنشده امروز", "callback_data": "today_pending"}],
    ]}


def show_home(chat_id, message=None):
    text_value = "🏴‍☠️ <b>پنل مدیریت ناکاما ایران</b>\n\nیکی از بخش‌های زیر را انتخاب کن:"
    if message:
        tg("editMessageText", chat_id=chat_id, message_id=message.get("message_id"),
           text=text_value, parse_mode="HTML", reply_markup=home_keyboard())
    else:
        tg("sendMessage", chat_id=chat_id, text=text_value, parse_mode="HTML", reply_markup=home_keyboard())


def show_today_pending(chat_id):
    tg("sendMessage", chat_id=chat_id, text=channels_status_text(), reply_markup={
        "inline_keyboard": [[{"text": "🏠 صفحه اصلی", "callback_data": "home"}]]
    }, disable_web_page_preview=True)


def handle_telegram_updates():
    """پنل شیشه‌ای، دریافت فرمان‌ها و مدیریت خبرهای در انتظار."""
    offset = int(db_get_state("telegram_update_offset", "0"))
    command_sources = {f"/{x['key']}": x for x in NEWS_SOURCES}
    while True:
        try:
            response = requests.get(
                f"{API}/getUpdates",
                params={"offset": offset, "timeout": 20, "allowed_updates": json.dumps(["message", "callback_query"])},
                timeout=30,
            )
            data = response.json()
            if not data.get("ok"):
                time.sleep(5)
                continue
            # Merge Telegram photo/video albums into one synthetic message.
            raw_updates = data.get("result", [])
            album_groups = {}
            for candidate in raw_updates:
                candidate_message = candidate.get("message") or {}
                group_id = candidate_message.get("media_group_id")
                if group_id and (candidate_message.get("photo") or candidate_message.get("video")):
                    group_key = (str(candidate_message.get("chat", {}).get("id", "")),
                                 str(candidate_message.get("from", {}).get("id", "")), str(group_id))
                    album_groups.setdefault(group_key, []).append(candidate)
            consumed_album_updates = set()
            normalized_updates = []
            for candidate in raw_updates:
                candidate_message = candidate.get("message") or {}
                group_id = candidate_message.get("media_group_id")
                if not group_id or not (candidate_message.get("photo") or candidate_message.get("video")):
                    normalized_updates.append(candidate)
                    continue
                group_key = (str(candidate_message.get("chat", {}).get("id", "")),
                             str(candidate_message.get("from", {}).get("id", "")), str(group_id))
                if group_key in consumed_album_updates:
                    continue
                consumed_album_updates.add(group_key)
                album_updates = album_groups.get(group_key, [candidate])
                merged = dict(candidate_message)
                album_media = []
                for album_update in album_updates:
                    album_message = album_update.get("message", {})
                    if album_message.get("photo"):
                        album_media.append({"type": "photo", "sizes": album_message["photo"]})
                    elif album_message.get("video"):
                        album_media.append({"type": "video", "file": album_message["video"]})
                    if not (merged.get("caption") or merged.get("text")):
                        album_caption = album_message.get("caption") or album_message.get("text")
                        if album_caption:
                            merged["caption"] = album_caption
                merged["_album_media_items"] = album_media
                combined_update = dict(candidate)
                combined_update["message"] = merged
                normalized_updates.append(combined_update)

            for update in normalized_updates:
                offset = update["update_id"] + 1
                db_set_state("telegram_update_offset", offset)
                callback_query = update.get("callback_query")
                if callback_query:
                    data_value = callback_query.get("data", "")
                    sender_id = str(callback_query.get("from", {}).get("id", ""))
                    msg = callback_query.get("message", {})
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    if sender_id not in ADMIN_USER_IDS:
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="⛔ دسترسی غیرمجاز.", show_alert=True)
                        continue
                    if data_value == "home":
                        db_set_state(f"edit_pending_{sender_id}", "")
                        db_set_state(f"direct_link_wait_{sender_id}", "")
                        db_set_state(f"direct_link_value_{sender_id}", "")
                        db_set_state(f"forward_telegram_wait_{sender_id}", "")
                        db_set_state(f"forward_telegram_payload_{sender_id}", "")
                        db_set_state(f"direct_manual_wait_{sender_id}", "")
                        db_set_state(f"forward_manual_wait_{sender_id}", "")
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        show_home(chat_id, msg)
                    elif data_value == "make_poll":
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        tg("sendMessage", chat_id=chat_id, text="📚 منبع مقاله برای ساخت سؤال را انتخاب کن:", reply_markup=poll_source_keyboard())
                    elif data_value.startswith("pollsource:"):
                        source_key = data_value.split(":", 1)[1]
                        if source_key not in POLL_FEEDS:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="منبع نامعتبر است.", show_alert=True)
                        else:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                            tg("sendMessage", chat_id=chat_id, text=f"🤖 مقاله از {POLL_FEEDS[source_key]['name']} دریافت می‌شود. هوش مصنوعی را انتخاب کن:", reply_markup=poll_ai_keyboard(source_key))
                    elif data_value.startswith("pollai:"):
                        parts = data_value.split(":", 2)
                        if len(parts) != 3 or parts[1] not in ("gemini", "groq", "sambanova", "cloudflare") or parts[2] not in POLL_FEEDS:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="انتخاب نامعتبر است.", show_alert=True)
                        else:
                            provider, source_key = parts[1], parts[2]
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="در حال ساخت سؤال...")
                            try:
                                article = fetch_poll_article(source_key)
                                poll = generate_poll_question(article, provider)
                                db_set_state(f"pending_poll_{sender_id}", json.dumps(poll, ensure_ascii=False))
                                keyboard = {"inline_keyboard": [
                                    [{"text": "✅ تأیید و انتشار نظرسنجی", "callback_data": "pollapprove"}],
                                    [{"text": "❌ رد سؤال", "callback_data": "pollreject"}],
                                    [{"text": "🏠 صفحه اصلی", "callback_data": "home"}],
                                ]}
                                tg("sendMessage", chat_id=chat_id, text=build_poll_preview(poll), parse_mode="HTML", reply_markup=keyboard, disable_web_page_preview=True)
                            except Exception as ex:
                                print(f"[POLL GENERATION ERROR] {source_key}/{provider}: {ex}", flush=True)
                                tg("sendMessage", chat_id=chat_id, text=f"❌ ساخت نظرسنجی ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    elif data_value in ("pollapprove", "pollreject"):
                        raw_poll = db_get_state(f"pending_poll_{sender_id}", "")
                        if not raw_poll:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="نظرسنجی در انتظار بررسی پیدا نشد.", show_alert=True)
                        elif data_value == "pollreject":
                            db_set_state(f"pending_poll_{sender_id}", "")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="سؤال رد شد.")
                            tg("editMessageReplyMarkup", chat_id=chat_id, message_id=msg.get("message_id"), reply_markup={"inline_keyboard": []})
                        else:
                            try:
                                poll = json.loads(raw_poll)
                                if publish_quiz_poll(poll):
                                    db_set_state(f"pending_poll_{sender_id}", "")
                                    tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="✅ نظرسنجی منتشر شد.")
                                    tg("editMessageReplyMarkup", chat_id=chat_id, message_id=msg.get("message_id"), reply_markup={"inline_keyboard": []})
                                    tg("sendMessage", chat_id=chat_id, text="✅ نظرسنجی در کانال منتشر شد.", reply_markup=home_keyboard())
                                else:
                                    tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="انتشار ناموفق بود؛ دوباره تلاش کن.", show_alert=True)
                            except Exception as ex:
                                tg("answerCallbackQuery", callback_query_id=callback_query["id"], text=f"خطا: {str(ex)[:150]}", show_alert=True)
                    elif data_value == "today_pending":
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        show_today_pending(chat_id)
                    elif data_value == "forward_telegram":
                        db_set_state(f"forward_telegram_wait_{sender_id}", "1")
                        db_set_state(f"forward_telegram_payload_{sender_id}", "")
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        tg("sendMessage", chat_id=chat_id,
                           text="📨 پیام تلگرام را با گزینه Forward برای ربات بفرست. بعد از دریافت، روش ساخت پست را انتخاب می‌کنی.",
                           reply_markup={"inline_keyboard": [[{"text": "🏠 صفحه اصلی", "callback_data": "home"}]]})
                    elif data_value.startswith("forward_mode:"):
                        mode = data_value.split(":", 1)[1]
                        raw_item = db_get_state(f"forward_telegram_payload_{sender_id}", "")
                        if not raw_item or mode not in ("ai", "manual"):
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="پیام فورواردشده پیدا نشد؛ دوباره ارسالش کن.", show_alert=True)
                        elif mode == "manual":
                            db_set_state(f"forward_manual_wait_{sender_id}", "1")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                            tg("sendMessage", chat_id=chat_id, text="✍️ توضیح یا متن دلخواهت را برای این پست در یک پیام بفرست. همین متن به‌عنوان توضیحات پست استفاده می‌شود.")
                        else:
                            db_set_state(f"forward_telegram_payload_{sender_id}", "")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="در حال ساخت پست با هوش مصنوعی...")
                            try:
                                count = process_forwarded_telegram(json.loads(raw_item), provider="auto", review_chat_id=chat_id)
                                tg("sendMessage", chat_id=chat_id, text="📝 پست برای بازبینی آماده شد." if count else "ℹ️ این پیام قبلاً پردازش شده یا اطلاعات کافی نداشت.", reply_markup=home_keyboard())
                            except Exception as ex:
                                print(f"[FORWARDED TELEGRAM AUTO AI ERROR] {ex}", flush=True)
                                tg("sendMessage", chat_id=chat_id, text=f"❌ ساخت پست ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    elif data_value.startswith("forward_ai:"):
                        provider = data_value.split(":", 1)[1]
                        raw_item = db_get_state(f"forward_telegram_payload_{sender_id}", "")
                        if provider not in ("gemini", "groq", "sambanova", "cloudflare") or not raw_item:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="پیام فورواردشده پیدا نشد؛ دوباره از پنل شروع کن.", show_alert=True)
                        else:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text=f"در حال پردازش با {provider}...")
                            db_set_state(f"forward_telegram_payload_{sender_id}", "")
                            try:
                                count = process_forwarded_telegram(json.loads(raw_item), provider=provider, review_chat_id=chat_id)
                                tg("sendMessage", chat_id=chat_id,
                                   text="📝 پست همراه عکس برای بازبینی آماده شد." if count else "ℹ️ این پیام قبلاً پردازش شده یا متن قابل‌استفاده‌ای نداشت.",
                                   reply_markup=home_keyboard())
                            except Exception as ex:
                                print(f"[FORWARDED TELEGRAM ERROR] {provider}: {ex}", flush=True)
                                tg("sendMessage", chat_id=chat_id, text=f"❌ پردازش پیام ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    elif data_value == "direct_link":
                        db_set_state(f"direct_link_wait_{sender_id}", "1")
                        db_set_state(f"direct_link_value_{sender_id}", "")
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        tg("sendMessage", chat_id=chat_id,
                           text="🔗 لینک پست عمومی از X، Instagram یا YouTube را بفرست. بعد از دریافت، روش ساخت را انتخاب می‌کنی.",
                           reply_markup={"inline_keyboard": [[{"text": "🏠 صفحه اصلی", "callback_data": "home"}]]})
                    elif data_value.startswith("direct_mode:"):
                        mode = data_value.split(":", 1)[1]
                        saved_link = db_get_state(f"direct_link_value_{sender_id}", "")
                        if not saved_link or mode not in ("ai", "manual"):
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="لینک ذخیره‌شده پیدا نشد؛ دوباره ارسالش کن.", show_alert=True)
                        elif mode == "manual":
                            db_set_state(f"direct_manual_wait_{sender_id}", "1")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                            tg("sendMessage", chat_id=chat_id, text="✍️ توضیح یا متن دلخواهت را برای این پست در یک پیام بفرست. همین متن به‌عنوان توضیحات پست استفاده می‌شود.")
                        else:
                            db_set_state(f"direct_link_value_{sender_id}", "")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="در حال ساخت پست با هوش مصنوعی...")
                            try:
                                count = process_direct_post(saved_link, provider="auto", review_chat_id=chat_id)
                                tg("sendMessage", chat_id=chat_id, text="📝 پست برای بازبینی آماده شد." if count else "ℹ️ این لینک قبلاً پردازش شده یا اطلاعات کافی نداشت.", reply_markup=home_keyboard())
                            except Exception as ex:
                                print(f"[DIRECT LINK AUTO AI ERROR] {ex}", flush=True)
                                tg("sendMessage", chat_id=chat_id, text=f"❌ ساخت پست ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    elif data_value.startswith("direct_ai:"):
                        provider = data_value.split(":", 1)[1]
                        if provider not in ("gemini", "groq", "sambanova", "cloudflare"):
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="موتور نامعتبر است.", show_alert=True)
                        else:
                            saved_link = db_get_state(f"direct_link_value_{sender_id}", "")
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text=f"در حال پردازش با {provider}...")
                            if not saved_link:
                                tg("sendMessage", chat_id=chat_id, text="لینک ذخیره‌شده پیدا نشد؛ دوباره از صفحه اصلی شروع کن.", reply_markup=home_keyboard())
                            else:
                                db_set_state(f"direct_link_value_{sender_id}", "")
                                try:
                                    count = process_direct_post(saved_link, provider=provider, review_chat_id=chat_id)
                                    result_text = "📝 پست برای بازبینی آماده شد." if count else "ℹ️ این لینک قبلاً پردازش شده یا خبر قابل‌تأییدی نداشت."
                                    tg("sendMessage", chat_id=chat_id, text=result_text, reply_markup=home_keyboard())
                                except Exception as ex:
                                    print(f"[DIRECT LINK ERROR] {ex}", flush=True)
                                    tg("sendMessage", chat_id=chat_id, text=f"❌ پردازش لینک ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    elif data_value.startswith("source:"):
                        key = data_value.split(":", 1)[1]
                        source = next((x for x in NEWS_SOURCES if x["key"] == key), None)
                        tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                        if source:
                            show_source_account_choice(chat_id, source, msg)
                    elif data_value.startswith("account:"):
                        parts = data_value.split(":", 2)
                        source = next((x for x in NEWS_SOURCES if x["key"] == parts[1]), None) if len(parts) == 3 else None
                        account = parts[2] if len(parts) == 3 else ""
                        if source and account in (source.get("accounts") or [source["account"]]):
                            selected_source = dict(source)
                            selected_source["account"] = account
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"])
                            show_ai_choice(chat_id, selected_source, msg)
                        else:
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="منبع انتخاب‌شده معتبر نیست.", show_alert=True)
                    elif data_value.startswith("ai:"):
                        parts = data_value.split(":", 3)
                        if len(parts) == 4 and parts[1] in ("gemini", "groq", "sambanova", "cloudflare"):
                            provider, key, account = parts[1], parts[2], parts[3]
                            base_source = next((x for x in NEWS_SOURCES if x["key"] == key), None)
                            source = dict(base_source) if base_source else None
                            if source and account in (source.get("accounts") or [source["account"]]):
                                source["account"] = account
                            else:
                                source = None
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text=f"در حال اجرا با {provider}...")
                            if source:
                                tg("sendMessage", chat_id=chat_id, text=f"🔎 بررسی {source['name']} با {provider} شروع شد...", reply_markup={"inline_keyboard": [[{"text": "🏠 صفحه اصلی", "callback_data": "home"}]]})
                                try:
                                    count = process_source(source, provider=provider, review_chat_id=chat_id)
                                    result_text = "📝 یک پست برای بازبینی آماده شد." if count else "ℹ️ این پست قبلاً رزرو یا پردازش شده است."
                                    tg("sendMessage", chat_id=chat_id, text=result_text, reply_markup=home_keyboard())
                                except NoNewPostsError as ex:
                                    tg("sendMessage", chat_id=chat_id, text=f"📭 {ex}", reply_markup=home_keyboard())
                                except SourceUnavailableError as ex:
                                    tg("sendMessage", chat_id=chat_id, text=f"⚠️ مشکل از دریافت منبع خبری است، نه هوش مصنوعی.\n{str(ex)[:250]}", reply_markup=home_keyboard())
                                except AIProcessingError as ex:
                                    print(f"[AI PROCESSING ERROR] {key}/{provider}: {ex}", flush=True)
                                    tg("sendMessage", chat_id=chat_id, text=f"🤖 هوش مصنوعی در پردازش این پست با مشکل مواجه شد.\nموتور: {provider}\n{str(ex)[:250]}", reply_markup=home_keyboard())
                                except UnverifiedNewsError as ex:
                                    tg("sendMessage", chat_id=chat_id, text=f"🔎 {ex}", reply_markup=home_keyboard())
                                except Exception as ex:
                                    print(f"[SOURCE ERROR] {key}/{provider}: {ex}", flush=True)
                                    tg("sendMessage", chat_id=chat_id, text=f"⚠️ خطای فنی هنگام اجرای خبر: {str(ex)[:250]}", reply_markup=home_keyboard())
                    else:
                        match = re.fullmatch(r"(approve_news|reject_news|edit_news):(\d+)", data_value)
                        if match:
                            action, row_text = match.groups()
                            row_id = int(row_text)
                            if action == "approve_news":
                                publish_pending_news(row_id, callback_query)
                            elif action == "reject_news":
                                reject_pending_news(row_id, callback_query)
                            else:
                                row = db_get_pending_full(row_id)
                                if row and row[7] == "pending":
                                    db_set_state(f"edit_pending_{sender_id}", str(row_id))
                                    tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="متن جدید را ارسال کن.")
                                    tg("sendMessage", chat_id=chat_id,
                                       text=f"✏️ متن کامل جایگزین خبر #{row_id} را در یک پیام بفرست. پس از دریافت، همان لحظه با رسانه اصلی منتشر می‌شود.",
                                       reply_markup={"inline_keyboard": [[{"text": "🏠 صفحه اصلی", "callback_data": "home"}]]})
                                else:
                                    tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="این خبر دیگر در انتظار بررسی نیست.", show_alert=True)
                    continue

                message = update.get("message")
                if not message:
                    continue
                chat = message.get("chat", {})
                chat_id = str(chat.get("id", ""))
                sender_id = str(message.get("from", {}).get("id", ""))
                text_value = (message.get("text") or "").strip()
                if chat.get("type") != "private" or sender_id not in ADMIN_USER_IDS:
                    continue

                if text_value.startswith("/start"):
                    db_set_state(f"direct_link_wait_{sender_id}", "")
                    db_set_state(f"direct_link_value_{sender_id}", "")
                    db_set_state(f"forward_telegram_wait_{sender_id}", "")
                    db_set_state(f"forward_telegram_payload_{sender_id}", "")
                    db_set_state(f"direct_manual_wait_{sender_id}", "")
                    db_set_state(f"forward_manual_wait_{sender_id}", "")
                    show_home(chat_id)
                    continue

                # متن دستیِ انتخاب‌شده فقط در مسیر دکمه‌ای مصرف می‌شود؛ مسیر خودکار مستقل می‌ماند.
                direct_manual_wait = db_get_state(f"direct_manual_wait_{sender_id}", "")
                forward_manual_wait = db_get_state(f"forward_manual_wait_{sender_id}", "")
                if (direct_manual_wait or forward_manual_wait) and text_value and not text_value.startswith("/"):
                    if len(text_value) < 2:
                        tg("sendMessage", chat_id=chat_id, text="متن خیلی کوتاهه؛ توضیحات کامل‌تری بفرست.")
                        continue
                    if direct_manual_wait:
                        saved_link = db_get_state(f"direct_link_value_{sender_id}", "")
                        db_set_state(f"direct_manual_wait_{sender_id}", "")
                        db_set_state(f"direct_link_value_{sender_id}", "")
                        try:
                            count = process_direct_post(saved_link, provider="manual", review_chat_id=chat_id, manual_summary=text_value)
                            tg("sendMessage", chat_id=chat_id, text="📝 پست با متن دستی برای بازبینی آماده شد." if count else "ℹ️ این لینک قبلاً پردازش شده است.", reply_markup=home_keyboard())
                        except Exception as ex:
                            print(f"[DIRECT LINK MANUAL ERROR] {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text=f"❌ ساخت پست با متن دستی ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    else:
                        raw_item = db_get_state(f"forward_telegram_payload_{sender_id}", "")
                        db_set_state(f"forward_manual_wait_{sender_id}", "")
                        db_set_state(f"forward_telegram_payload_{sender_id}", "")
                        try:
                            count = process_forwarded_telegram(json.loads(raw_item), provider="manual", review_chat_id=chat_id, manual_summary=text_value)
                            tg("sendMessage", chat_id=chat_id, text="📝 پست فورواردی با متن دستی برای بازبینی آماده شد." if count else "ℹ️ این پیام قبلاً پردازش شده است.", reply_markup=home_keyboard())
                        except Exception as ex:
                            print(f"[FORWARDED TELEGRAM MANUAL ERROR] {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text=f"❌ ساخت پست با متن دستی ناموفق بود: {str(ex)[:250]}", reply_markup=home_keyboard())
                    continue

                # در حالت انتخاب‌شده از پنل، ابتدا ورودی را ذخیره و روش ساخت را بپرس.
                forward_wait = db_get_state(f"forward_telegram_wait_{sender_id}", "")
                direct_wait = db_get_state(f"direct_link_wait_{sender_id}", "")
                forward_origin = message.get("forward_origin") or {}
                is_forwarded = bool(forward_origin or message.get("forward_date") or message.get("forward_from") or message.get("forward_from_chat") or message.get("forward_sender_name"))
                if forward_wait and is_forwarded:
                    try:
                        item_for_choice = build_forwarded_telegram_item(message, sender_id)
                        db_set_state(f"forward_telegram_payload_{sender_id}", json.dumps(item_for_choice, ensure_ascii=False))
                        db_set_state(f"forward_telegram_wait_{sender_id}", "")
                        tg("sendMessage", chat_id=chat_id, text="پیام دریافت شد. چطور می‌خوای پستش کنیم؟", reply_markup=submitted_post_mode_keyboard("forward"))
                    except Exception as ex:
                        tg("sendMessage", chat_id=chat_id, text=f"❌ دریافت پیام ناموفق بود: {str(ex)[:200]}", reply_markup=home_keyboard())
                    continue
                # دکمه «فوروارد پیام تلگرام» لینک Share تلگرام یا permalink را هم می‌پذیرد.
                # برای این ورودی‌ها از همان دو حالت هوش مصنوعی/متن دستیِ لینک منتخب استفاده می‌کنیم.
                if forward_wait and text_value:
                    shared_url_match = re.search(r"https?://[^\s<>]+", text_value, re.I)
                    shared_url = shared_url_match.group(0).rstrip(".,!?؛،)]}>") if shared_url_match else ""
                    if shared_url:
                        try:
                            parse_supported_post_url(shared_url)
                            db_set_state(f"direct_link_value_{sender_id}", shared_url)
                            db_set_state(f"direct_link_wait_{sender_id}", "")
                            db_set_state(f"forward_telegram_wait_{sender_id}", "")
                            tg("sendMessage", chat_id=chat_id, text="🔗 لینک تلگرام دریافت شد. چطور می‌خوای پستش کنیم؟", reply_markup=submitted_post_mode_keyboard("direct"))
                        except Exception:
                            tg("sendMessage", chat_id=chat_id, text="این لینک پشتیبانی نمی‌شه؛ لینک Share تلگرام یا لینک مستقیم یک پیام عمومی تلگرام رو بفرست.")
                        continue
                if direct_wait and text_value:
                    url_match_for_choice = re.search(r"https?://[^\s<>]+", text_value, re.I)
                    submitted_for_choice = url_match_for_choice.group(0).rstrip(".,!?؛،)]}>") if url_match_for_choice else ""
                    try:
                        parse_supported_post_url(submitted_for_choice)
                        db_set_state(f"direct_link_value_{sender_id}", submitted_for_choice)
                        db_set_state(f"direct_link_wait_{sender_id}", "")
                        tg("sendMessage", chat_id=chat_id, text="لینک دریافت شد. چطور می‌خوای پستش کنیم؟", reply_markup=submitted_post_mode_keyboard("direct"))
                    except Exception:
                        tg("sendMessage", chat_id=chat_id, text="این لینک پشتیبانی نمی‌شه؛ لینک عمومی X، Instagram، YouTube یا پیام عمومی تلگرام رو بفرست. لینک Share تلگرام هم قبوله.")
                    continue

                # هر پیام فورواردشده خارج از حالت دکمه‌ای، مثل قبل خودکار پردازش می‌شود.
                is_forwarded = bool(
                    forward_origin or message.get("forward_date") or
                    message.get("forward_from") or message.get("forward_from_chat") or
                    message.get("forward_sender_name")
                )
                if is_forwarded:
                    status_message = tg("sendMessage", chat_id=chat_id,
                                        text="📨 پیام فورواردشده دریافت شد؛ دارم متن پست رو آماده می‌کنم...")
                    try:
                        forwarded_item = build_forwarded_telegram_item(message, sender_id)
                        count = process_forwarded_telegram(forwarded_item, provider="auto", review_chat_id=chat_id)
                        result_text = "📝 پست پیشنهادی ناکاماایران برای بازبینی آماده شد." if count else "ℹ️ این پیام قبلاً پردازش شده یا اطلاعات کافی برای ساخت پست نداشت."
                        tg("sendMessage", chat_id=chat_id, text=result_text, reply_markup=home_keyboard())
                    except Exception as ex:
                        print(f"[AUTO FORWARDED TELEGRAM ERROR] {ex}", flush=True)
                        tg("sendMessage", chat_id=chat_id,
                           text=f"❌ ساخت پست از پیام فورواردشده ناموفق بود: {str(ex)[:250]}",
                           reply_markup=home_keyboard())
                    continue

                # هر لینک پشتیبانی‌شده‌ای که مستقیم ارسال شود، بدون منو و انتخاب موتور پردازش می‌شود.
                url_match = re.search(r"https?://[^\s<>]+", text_value, re.I)
                if url_match:
                    submitted_url = url_match.group(0).rstrip(".,!?؛،)]}>")
                    try:
                        parse_supported_post_url(submitted_url)
                    except ValueError:
                        # لینک‌های نامرتبط با این قابلیت را بی‌سروصدا نادیده می‌گیریم.
                        pass
                    else:
                        tg("sendMessage", chat_id=chat_id,
                           text="🔗 لینک دریافت شد؛ دارم پست پیشنهادی رو می‌سازم. اول Groq، بعد Cloudflare و در آخر Gemini.")
                        try:
                            count = process_direct_post(submitted_url, provider="auto", review_chat_id=chat_id)
                            result_text = "📝 پست پیشنهادی ناکاماایران برای بازبینی آماده شد." if count else "ℹ️ این لینک قبلاً پردازش شده یا اطلاعات کافی برای ساخت پست نداشت."
                            tg("sendMessage", chat_id=chat_id, text=result_text, reply_markup=home_keyboard())
                        except Exception as ex:
                            print(f"[AUTO DIRECT LINK ERROR] {submitted_url}: {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id,
                               text=f"❌ ساخت پست از لینک ناموفق بود: {str(ex)[:250]}",
                               reply_markup=home_keyboard())
                        continue

                # اگر ادمین وارد حالت اصلاح شده باشد، متن جدید فوراً منتشر می‌شود.
                edit_row = db_get_state(f"edit_pending_{sender_id}", "")
                if edit_row and text_value and not text_value.startswith("/"):
                    db_set_state(f"edit_pending_{sender_id}", "")
                    try:
                        if publish_pending_news(int(edit_row), {"from": message.get("from", {})}, corrected_body=text_value):
                            tg("sendMessage", chat_id=chat_id, text="✅ متن اصلاح‌شده با رسانه اصلی در کانال منتشر شد.", reply_markup=home_keyboard())
                        else:
                            tg("sendMessage", chat_id=chat_id, text="❌ اصلاح یا انتشار انجام نشد؛ ممکن است خبر قبلاً بررسی شده باشد.", reply_markup=home_keyboard())
                    except Exception as ex:
                        print(f"[EDIT/PUBLISH ERROR] {ex}", flush=True)
                        tg("sendMessage", chat_id=chat_id, text="❌ هنگام اصلاح/انتشار خطایی رخ داد.", reply_markup=home_keyboard())
                    continue

                if text_value.startswith("/"):
                    command = text_value.split()[0].split("@")[0].lower()
                    if command in command_sources:
                        source = command_sources[command]
                        tg("sendMessage", chat_id=chat_id, text=f"🔎 بررسی {source['name']} شروع شد...")
                        try:
                            count = process_source(source, review_chat_id=chat_id)
                            result_text = "📝 پست برای بازبینی آماده شد." if count else "ℹ️ این پست قبلاً رزرو یا پردازش شده است."
                            tg("sendMessage", chat_id=chat_id, text=result_text, reply_markup=home_keyboard())
                        except NoNewPostsError as ex:
                            tg("sendMessage", chat_id=chat_id, text=f"📭 {ex}", reply_markup=home_keyboard())
                        except SourceUnavailableError as ex:
                            tg("sendMessage", chat_id=chat_id, text=f"⚠️ مشکل از دریافت منبع خبری است، نه هوش مصنوعی.\n{str(ex)[:250]}", reply_markup=home_keyboard())
                        except AIProcessingError as ex:
                            print(f"[AI PROCESSING ERROR] {command}: {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text=f"🤖 هوش مصنوعی در پردازش پست با مشکل مواجه شد.\n{str(ex)[:250]}", reply_markup=home_keyboard())
                        except UnverifiedNewsError as ex:
                            tg("sendMessage", chat_id=chat_id, text=f"🔎 {ex}", reply_markup=home_keyboard())
                        except Exception as ex:
                            print(f"[COMMAND ERROR] {command}: {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text=f"⚠️ خطای فنی هنگام بررسی منبع: {str(ex)[:200]}", reply_markup=home_keyboard())
                        continue

            time.sleep(1)
        except Exception as ex:
            print(f"[UPDATE POLL] {ex}", flush=True)
            time.sleep(5)



class PingHandler(BaseHTTPRequestHandler):
    def _ok(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def do_GET(self):
        self._ok()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self._ok()

    def log_message(self, *args):
        pass


def start_web_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"سرور کوچک روی پورت {port} روشن شد.", flush=True)




def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN در Environment Variables تنظیم نشده است.")
    if not any([GEMINI_KEY, GEMINI_KEY2, GROQ_KEY, SAMBANOVA_API_KEY, (CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID)]):
        raise RuntimeError("حداقل یک ارائه‌دهنده هوش مصنوعی باید تنظیم شود: Gemini، Groq، SambaNova یا هر دو متغیر Cloudflare.")

    db_init()
    start_web_server()
    print("ربات خبری ناکاما ایران روشن شد؛ فقط قابلیت‌های خبری و هوش مصنوعی فعال‌اند.", flush=True)
    print("پنل مدیریت با انتخاب Gemini/Groq/SambaNova/Cloudflare Workers AI؛ فقط یک خبرِ امروز در هر درخواست و انتشار با تأیید ادمین.", flush=True)

    threading.Thread(target=handle_telegram_updates, daemon=True).start()

    while True:
        # هیچ انتشار خودکاری وجود ندارد؛ انتشار فقط با تأیید یا اصلاح ادمین انجام می‌شود.
        time.sleep(60)


if __name__ == "__main__":
    main()
