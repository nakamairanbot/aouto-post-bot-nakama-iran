# -*- coding: utf-8 -*-
"""ربات اخبار ناکاما ایران؛ دریافت خبر، ترجمه با Gemini و بازبینی/انتشار."""

import html
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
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

CHANNEL = "@nakama_iran"
CHANNEL_NAME = "Nakama_Iran"
CHANNEL_LINK = "https://t.me/nakama_iran"
TIMEZONE = "Asia/Tehran"

# تنظیمات هوش مصنوعی و دریافت خبر
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()

# فعلاً فقط همین حساب X منبع خبر است.
# RSSHub پست‌های عمومی X را به RSS تبدیل می‌کند؛ سایت‌های خبری غیرفعال‌اند.
X_ACCOUNT = "pewpiece"  # منبع فعلی اخبار: @pewpiece
# چند نمونه عمومی RSSHub؛ اگر یکی در دسترس نبود، بعدی امتحان می‌شود.
# این‌ها فقط آینه‌های یک منبع‌اند؛ تنها حساب خبری همان X_ACCOUNT است.
RSSHUB_INSTANCES = [
    "https://rsshub.rss.tips",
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


def send_text(text):
    return tg(
        "sendMessage",
        chat_id=CHANNEL,
        text=text,
        parse_mode="HTML",
        link_preview_options={"is_disabled": True},
    )


def send_photo(url, caption=""):
    """فرستادن عکس؛ کپشن تلگرام حداکثر ۱۰۲۴ نویسه است."""
    return tg(
        "sendPhoto",
        chat_id=CHANNEL,
        photo=url,
        caption=caption[:1024],
        parse_mode="HTML",
    )


def send_news_with_images(caption, image_urls, fallback_text, followup_text, video_url=""):
    """ویدیو یا عکس را با URL مستقیم به تلگرام می‌فرستد؛ Render فایل رسانه را دانلود نمی‌کند."""
    image_urls = list(dict.fromkeys(image_urls or []))[:10]

    if not video_url and not image_urls:
        return send_text(fallback_text)

    full_caption = f"{caption}\n\n{followup_text}".strip()
    caption_to_send = full_caption if len(full_caption) <= 1024 else caption[:1024]
    send_followup = len(full_caption) > 1024

    if video_url:
        result = tg(
            "sendVideo",
            chat_id=CHANNEL,
            video=video_url,
            caption=caption_to_send,
            parse_mode="HTML",
            supports_streaming=True,
        )
    elif len(image_urls) == 1:
        result = send_photo(image_urls[0], caption_to_send)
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
        if send_followup:
            followup_result = send_text(followup_text)
            if not followup_result or not followup_result.get("ok"):
                print("[هشدار] رسانه ارسال شد اما پیام منبع/پاورقی ارسال نشد.", flush=True)
        return result

    print("[هشدار] ارسال رسانه ناموفق بود؛ متن کامل به‌صورت متنی ارسال می‌شود.", flush=True)
    return send_text(fallback_text)


def footer(tag):
    return (
        "\n\n➖➖➖➖➖➖\n"
        f'📢 Join us: <a href="{CHANNEL_LINK}">{e(CHANNEL_NAME)}</a>\n\n'
        f"{tag}"
    )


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

    # فقط عکس‌های رسانه‌ای X؛ آواتار و تصویرهای تزئینی حذف می‌شوند.
    result = []
    seen = set()
    for url in candidates:
        url = url.strip()
        if not url.startswith("https://"):
            continue
        if "pbs.twimg.com/media/" not in url:
            continue
        # برای عکس‌های X نسخه اصلی/بزرگ را درخواست می‌کنیم.
        url = re.sub(r"([?&])name=(?:small|medium|thumb)", r"\1name=large", url)
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result[:10]


def extract_tweet_video(item, description):
    """آدرس مستقیم MP4 توییت را استخراج می‌کند؛ فایل ویدیو روی Render دانلود نمی‌شود."""
    candidates = []
    decoded = html.unescape(description or "")

    # ویدیوهای توییتر معمولاً از دامنه video.twimg.com ارائه می‌شوند.
    candidates.extend(re.findall(
        r"https://video\.twimg\.com/[^\s\"'<>]+?\.mp4(?:\?[^\s\"'<>]*)?",
        decoded,
        flags=re.IGNORECASE,
    ))
    candidates.extend(re.findall(
        r"(?:src|href)=[\"']([^\"']*video\.twimg\.com/[^\"']+?\.mp4(?:\?[^\"']*)?)[\"']",
        decoded,
        flags=re.IGNORECASE,
    ))

    # بعضی فیدها URL ویدیو را در تگ‌های enclosure/content می‌گذارند.
    for element in item.iter():
        media_url = element.attrib.get("url") or element.attrib.get("href")
        media_type = element.attrib.get("type", "").lower()
        if media_url and ("video" in media_type or "video.twimg.com/" in media_url):
            candidates.append(media_url)

    for url in candidates:
        url = html.unescape(url).strip()
        if url.startswith("https://video.twimg.com/") and ".mp4" in url.lower():
            return url
    return ""


def fetch_news_from_feed(feed_url):
    """دریافت پست‌های حساب X از یک نمونه RSSHub؛ بدون دانلود فایل عکس روی Render."""
    try:
        response = requests.get(
            feed_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; NakamaIranNewsBot/1.0)",
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            },
            timeout=35,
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
                "published": published.isoformat(),
                "source": "X @" + X_ACCOUNT,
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
        print(f"[خطای X/RSSHub] {feed_url}: {ex}", flush=True)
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
    body = re.sub(r"\s+", " ", str(obj.get("summary", ""))).strip()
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
REVIEW_HOURS = 2
MAX_ITEMS_PER_SOURCE = 2
GEMINI_MAX_ATTEMPTS = 2
GEMINI_MIN_REQUEST_INTERVAL = 15  # سقف ۵ درخواست در دقیقه؛ حاشیه امن
GEMINI_429_COOLDOWN_SECONDS = 3600  # پس از 429، یک ساعت هیچ درخواست تازه‌ای نفرست
GEMINI_REQUEST_LOCK = threading.Lock()
GEMINI_LAST_REQUEST_AT = 0.0

NEWS_SOURCES = [
    {
        "key": "hollywood",
        "name": "فیلم و سریال",
        "account": "DiscussingFilm",
        "hashtags": "#اخبار_فیلم #اخبار_سریال #هالیوود",
        "heading": "🎬 اخبار فیلم و سریال",
    },
    {
        "key": "onepiece",
        "name": "وان‌پیس",
        "account": "pewpiece",
        "hashtags": "#اخبار_وان_پیس #وان_پیس #انیمه",
        "heading": "🏴‍☠️ اخبار روز وان‌پیس",
    },
    {
        "key": "anime",
        "name": "انیمه",
        "account": "Crunchyroll",
        "hashtags": "#اخبار_انیمه #انیمه",
        "heading": "🎌 اخبار انیمه",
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
                SELECT 1 FROM news_seen WHERE source_key=%s AND post_url=%s
                UNION ALL
                SELECT 1 FROM news_pending WHERE source_key=%s AND post_url=%s AND status IN ('pending','publishing','published')
                LIMIT 1
            """, (source_key, post_url, source_key, post_url))
            return cur.fetchone() is not None


def db_get_pending_by_id(row_id):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, source_key, post_url, title, body, image_urls, video_url, status
                FROM news_pending WHERE id=%s
            """, (row_id,))
            return cur.fetchone()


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


def db_add_seen(source_key, item):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO news_seen(source_key, post_url, published_at) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (source_key, item["link"], parse_feed_date(item.get("published"))),
            )
        conn.commit()


def db_save_pending(source, item, title, body, review_message_id):
    publish_at = datetime.now(timezone.utc) + timedelta(hours=REVIEW_HOURS)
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
                str(REVIEW_CHAT_ID), review_message_id, publish_at,
            ))
            row = cur.fetchone()
        conn.commit()
    return row[0] if row else None


def db_update_pending_text(review_message_id, corrected_text):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE news_pending SET body=%s
                WHERE review_chat_id=%s AND review_message_id=%s AND status='pending'
                RETURNING id
            """, (corrected_text.strip(), str(REVIEW_CHAT_ID), review_message_id))
            row = cur.fetchone()
        conn.commit()
    return bool(row)


def db_get_due_pending():
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, source_key, post_url, title, body, image_urls, video_url
                FROM news_pending
                WHERE status='pending' AND publish_at <= NOW()
                ORDER BY publish_at ASC, id ASC
                LIMIT 30
            """)
            return cur.fetchall()


def db_mark_pending_done(row_id, status="published"):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE news_pending SET status=%s WHERE id=%s AND status='pending'", (status, row_id))
        conn.commit()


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


def fetch_source_news(source):
    global X_ACCOUNT, X_FEED_PATH
    X_ACCOUNT = source["account"]
    X_FEED_PATH = f"/twitter/user/{X_ACCOUNT}/exclude_replies"
    all_items = []
    for instance in RSSHUB_INSTANCES:
        url = instance.rstrip("/") + X_FEED_PATH
        items = fetch_news_from_feed(url)
        if items is not None:
            all_items = items
            break
    all_items.sort(key=lambda x: x.get("published", ""))
    return all_items


class GeminiQuotaError(RuntimeError):
    """خطای 429؛ کل صف این اجرا باید متوقف شود تا سهمیه بیشتر مصرف نشود."""


def gemini_request(payload):
    """درخواست کنترل‌شده به Gemini؛ 429 را در PostgreSQL به‌صورت سراسری cooldown می‌کند."""
    global GEMINI_LAST_REQUEST_AT
    try:
        pause_until = float(db_get_state("gemini_429_pause_until", "0"))
    except Exception:
        pause_until = 0
    now_epoch = time.time()
    if pause_until > now_epoch:
        remaining = int(pause_until - now_epoch)
        raise GeminiQuotaError(
            f"Gemini به‌دلیل خطای 429 در حالت توقف ایمن است؛ حدود {remaining // 60 + 1} دقیقه دیگر تلاش نکن."
        )
    response = None
    with GEMINI_REQUEST_LOCK:
        for attempt in range(1, GEMINI_MAX_ATTEMPTS + 1):
            wait_for = GEMINI_MIN_REQUEST_INTERVAL - (time.monotonic() - GEMINI_LAST_REQUEST_AT)
            if wait_for > 0:
                print(f"[Gemini] رعایت فاصله درخواست؛ {wait_for:.1f} ثانیه مکث.", flush=True)
                time.sleep(wait_for)
            GEMINI_LAST_REQUEST_AT = time.monotonic()
            response = requests.post(
                GEMINI_URL,
                headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                json=payload,
                timeout=120,
            )
            if response.status_code == 429:
                # تکرار فوری 429 فقط سهمیه را بدتر می‌کند؛ درخواست بعدی باید پس از reset انجام شود.
                retry_after = response.headers.get("Retry-After")
                detail = ""
                try:
                    detail = response.json().get("error", {}).get("message", "")
                except Exception:
                    pass
                cooldown = GEMINI_429_COOLDOWN_SECONDS
                if retry_after:
                    try:
                        cooldown = max(cooldown, int(retry_after))
                    except (TypeError, ValueError):
                        pass
                try:
                    db_set_state("gemini_429_pause_until", str(time.time() + cooldown))
                except Exception as state_error:
                    print(f"[Gemini] ذخیره cooldown ناموفق بود: {state_error}", flush=True)
                raise GeminiQuotaError(
                    f"Gemini HTTP 429؛ صف متوقف شد و تا {cooldown // 60} دقیقه درخواست جدید ارسال نمی‌شود. "
                    + (f"Retry-After={retry_after}. " if retry_after else "") + detail[:250]
                )
            if response.status_code != 503 or attempt == GEMINI_MAX_ATTEMPTS:
                break
            delay = 20 * attempt
            print(f"[Gemini] خطای 503؛ تلاش نهایی پس از {delay} ثانیه.", flush=True)
            time.sleep(delay)
    return _extract_gemini_text(response)


def translate_source_item(source, item):
    if not GEMINI_KEY:
        raise RuntimeError("GEMINI_KEY تنظیم نشده است.")
    published = parse_feed_date(item.get("published"))
    published_local = published.astimezone(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %H:%M") if published else "نامشخص"
    prompt = f"""
تو مترجم خبری فارسی برای کانال تلگرام ناکاما ایران هستی.
دسته خبر: {source['name']}
حساب منبع: @{source['account']}
عنوان اصلی: {item['title']}
متن اصلی پست: {item['description']}
زمان انتشار: {published_local}

متن را دقیق و روان به فارسی ترجمه کن. چیزی اضافه یا حدس نزن. نام افراد، آثار، اعداد و جزئیات را حفظ کن.
اگر متن فقط تبلیغ، لینک بدون توضیح یا محتوای غیرقابل‌فهم است، NO_VERIFIED_NEWS برگردان.
خروجی فقط JSON معتبر باشد:
{{"title":"عنوان فارسی دقیق","summary":"ترجمه فارسی کامل و وفادار متن پست"}}
""".strip()
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048, "responseMimeType": "application/json"},
    }
    raw = gemini_request(payload)
    parsed = _parse_news_json(raw)
    if "NO_VERIFIED_NEWS" in raw or parsed is None:
        return None
    return parsed


def review_message_text(source, item, title, body):
    link = html.escape(item["link"], quote=True)
    source_title = e(item.get("title", "پست منبع")[:160])
    published = parse_feed_date(item.get("published"))
    date_text = published.astimezone(ZoneInfo(TIMEZONE)).strftime("%Y/%m/%d %H:%M") if published else "نامشخص"
    return (
        f"📝 <b>بازبینی خبر | {e(source['name'])}</b>\n\n"
        f"<b>{e(title)}</b>\n\n{e(body)}\n\n"
        f"🕒 زمان پست اصلی: {e(date_text)}\n"
        f"🔗 <a href=\"{link}\">مشاهده پست اصلی (@{e(source['account'])})</a>\n\n"
        "✏️ برای اصلاح، روی همین پیام Reply بزنید و متن کامل اصلاح‌شده را ارسال کنید.\n"
        "✅ برای انتشار فوری، دکمه «تأیید و انتشار فوری» را بزنید؛ بدون تأیید شما منتشر نمی‌شود."
    )


def process_direct_x_link(post_url):
    """یک پست مشخص X را از روی لینک می‌خواند؛ هیچ تایم‌لاین/کانالی بررسی نمی‌شود."""
    global X_ACCOUNT, X_FEED_PATH
    match = re.search(
        r"(?:https?://)?(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/status/(\d+)",
        post_url.strip(), re.IGNORECASE,
    )
    if not match:
        raise ValueError("لینک معتبر X نیست. لینک باید شبیه https://x.com/username/status/123 باشد.")

    account, status_id = match.group(1), match.group(2)
    source = {
        "key": f"direct_{account.lower()}",
        "name": f"پست مستقیم از @{account}",
        "account": account,
        "hashtags": "#اخبار #انیمه #فیلم_و_سریال",
        "heading": "📰 خبر از لینک ارسالی",
    }
    X_ACCOUNT = account
    X_FEED_PATH = f"/twitter/tweet/{account}/status/{status_id}"
    items = None
    last_error = None
    for instance in RSSHUB_INSTANCES:
        try:
            items = fetch_news_from_feed(instance.rstrip("/") + X_FEED_PATH)
            if items:
                break
        except Exception as ex:
            last_error = ex
    if not items:
        raise RuntimeError(f"دریافت پست از روی لینک ناموفق بود. {last_error or ''}")

    # فقط همان پست با شناسه لینک پذیرفته می‌شود؛ هیچ حسابی اسکن نمی‌شود.
    item = next((x for x in items if status_id in x.get("link", "")), items[0])
    item["link"] = f"https://x.com/{account}/status/{status_id}"
    if db_is_seen(source["key"], item["link"]):
        return 0

    translated = translate_source_item(source, item)
    if translated is None:
        db_add_seen(source["key"], item)
        return 0
    caption = f"{source['heading']}\n\n<b>{e(translated['title'])}</b>\n\n{e(translated['summary'])}"
    followup = footer(source["hashtags"])
    full_text = caption + "\n\n" + followup
    sent = send_news_with_images(
        caption, item.get("image_urls", []), full_text, followup,
        video_url=item.get("video_url", ""),
    )
    if not sent or not sent.get("ok"):
        raise RuntimeError("ارسال خبر مستقیم به کانال ناموفق بود؛ خبر در فهرست تکراری‌ها ثبت نشد.")
    db_add_seen(source["key"], item)
    print(f"[NEWS] پست @{account} مستقیماً در کانال منتشر شد.", flush=True)
    return 1


def get_today_unseen_items(source):
    items = fetch_source_news(source) or []
    today_tehran = datetime.now(ZoneInfo(TIMEZONE)).date()
    eligible = []
    for item in items:
        published = parse_feed_date(item.get("published"))
        if published and published.astimezone(ZoneInfo(TIMEZONE)).date() == today_tehran:
            if not db_is_seen_or_pending(source["key"], item["link"]):
                eligible.append(item)
    return eligible, len(items), today_tehran


def channels_status_text():
    lines = ["📊 وضعیت خبرهای ارسال‌نشده (پست‌های امروز):"]
    for source in NEWS_SOURCES:
        eligible, total, today = get_today_unseen_items(source)
        lines.append(f"• {source['name']}: {len(eligible)} پست")
    return "\n".join(lines)


def process_source(source):
    """خبرها را می‌سازد و برای تأیید به گفت‌وگوی خصوصی ادمین می‌فرستد؛ انتشار فقط با دکمه است."""
    print(f"[NEWS] بررسی دستی @{source['account']}", flush=True)
    candidates, total, today_tehran = get_today_unseen_items(source)
    print(
        f"[NEWS] تاریخ مبنا: {today_tehran.isoformat()} ({TIMEZONE})؛ "
        f"{len(candidates)} پست جدیدِ بدون سابقه (از {total} پست فید). سقف این اجرا: {MAX_ITEMS_PER_SOURCE}.",
        flush=True,
    )
    review_chat = REVIEW_CHAT_ID or (next(iter(ADMIN_USER_IDS), ""))
    if not review_chat:
        raise RuntimeError("برای دریافت پست‌های بازبینی، REVIEW_CHAT_ID یا ADMIN_USER_IDS باید تنظیم باشد.")

    queued_count = 0
    for item in candidates[:MAX_ITEMS_PER_SOURCE]:
        try:
            translated = translate_source_item(source, item)
            if translated is None:
                print(f"[NEWS] محتوای قابل ترجمه نبود؛ رد شد: {item['link']}", flush=True)
                db_add_seen(source["key"], item)
                continue

            caption = f"{source['heading']}\n\n<b>{e(translated['title'])}</b>\n\n{e(translated['summary'])}"
            review_text = review_message_text(source, item, translated['title'], translated['summary'])
            # ابتدا رکورد pending را ثبت می‌کنیم تا اجرای مجدد، همان خبر را دوباره نسازد.
            row_id = db_save_pending(source, item, translated['title'], translated['summary'], 0)
            if row_id is None:
                print(f"[NEWS] خبر از قبل در صف تأیید است: {item['link']}", flush=True)
                continue
            keyboard = {"inline_keyboard": [[{"text": "✅ تأیید و انتشار فوری", "callback_data": f"approve_news:{row_id}"}]]}
            review_result = tg(
                "sendMessage", chat_id=review_chat, text=review_text,
                parse_mode="HTML", reply_markup=keyboard,
                link_preview_options={"is_disabled": True},
            )
            if not review_result or not review_result.get("ok"):
                db_set_pending_status(row_id, "review_error")
                raise RuntimeError("ارسال پیام بازبینی به گفت‌وگوی خصوصی ناموفق بود؛ شناسه چت و شروع گفت‌وگو با ربات را بررسی کن.")
            review_message_id = review_result["result"]["message_id"]
            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE news_pending SET review_chat_id=%s, review_message_id=%s WHERE id=%s", (str(review_chat), review_message_id, row_id))
                conn.commit()
            queued_count += 1
            print(f"[NEWS] خبر {row_id} برای تأیید ارسال شد؛ هنوز در کانال منتشر نشده است.", flush=True)
        except GeminiQuotaError as ex:
            print(f"[NEWS BATCH STOP] @{source['account']} {item.get('link')}: {ex}", flush=True)
            break  # روی 429 سراغ خبر بعدی نرو؛ از مصرف بیشتر سهمیه جلوگیری کن
        except Exception as ex:
            print(f"[NEWS ITEM ERROR] @{source['account']} {item.get('link')}: {ex}", flush=True)
            continue
    return queued_count


def approve_pending_news(row_id, callback_query):
    """با کلیک دکمه یا Reply با متن «تأیید»، خبر فوراً منتشر شود."""
    callback_id = callback_query.get("id")
    sender_id = str(callback_query.get("from", {}).get("id", ""))
    if sender_id not in ADMIN_USER_IDS:
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="⛔ اجازه انتشار نداری.", show_alert=True)
        return

    row = db_get_pending_by_id(row_id)
    if not row:
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="این خبر پیدا نشد یا حذف شده است.", show_alert=True)
        return
    _, source_key, post_url, title, body, image_urls, video_url, status = row
    if status != "pending":
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="این خبر قبلاً بررسی شده است.", show_alert=True)
        return

    db_set_pending_status(row_id, "publishing")
    source = next((x for x in NEWS_SOURCES if x["key"] == source_key), None)
    if source is None and source_key.startswith("direct_"):
        account = source_key[len("direct_"):]
        source = {"key": source_key, "name": f"پست مستقیم از @{account}", "account": account,
                  "hashtags": "#اخبار #انیمه #فیلم_و_سریال", "heading": "📰 خبر از لینک ارسالی"}
    if source is None:
        db_set_pending_status(row_id, "error")
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="منبع خبر شناسایی نشد.", show_alert=True)
        return

    caption = f"{source['heading']}\n\n<b>{e(title)}</b>\n\n{e(body)}"
    followup = footer(source["hashtags"])
    result = send_news_with_images(caption, image_urls or [], caption + "\n\n" + followup, followup, video_url=video_url or "")
    if result and result.get("ok"):
        db_mark_pending_done(row_id, "published")
        db_add_seen(source_key, {"link": post_url, "published": None})
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="✅ منتشر شد.")
        message = callback_query.get("message", {})
        tg("editMessageReplyMarkup", chat_id=message.get("chat", {}).get("id"), message_id=message.get("message_id"), reply_markup={"inline_keyboard": []})
        tg("sendMessage", chat_id=message.get("chat", {}).get("id"), text=f"✅ خبر شماره {row_id} با موفقیت در کانال منتشر شد.")
        print(f"[APPROVE] خبر {row_id} منتشر شد.", flush=True)
    else:
        db_set_pending_status(row_id, "pending")
        if callback_id:
            tg("answerCallbackQuery", callback_query_id=callback_id, text="❌ انتشار ناموفق بود؛ دوباره تلاش کن.", show_alert=True)


def publish_due_news():
    for row in db_get_due_pending():
        row_id, source_key, post_url, title, body, image_urls, video_url = row
        source = next((x for x in NEWS_SOURCES if x["key"] == source_key), None)
        if source is None and source_key.startswith("direct_"):
            account = source_key[len("direct_"):]
            source = {
                "key": source_key, "name": f"پست مستقیم از @{account}",
                "account": account, "hashtags": "#اخبار #انیمه #فیلم_و_سریال",
                "heading": "📰 خبر از لینک ارسالی",
            }
        if source is None:
            db_mark_pending_done(row_id, "error")
            continue
        link = html.escape(post_url, quote=True)
        caption = f"{source['heading']}\n\n<b>{e(title)}</b>\n\n{e(body)}"
        followup = footer(source["hashtags"])
        full_text = caption + "\n\n" + followup
        result = send_news_with_images(
            caption, image_urls or [], full_text, followup, video_url=video_url or ""
        )
        if result and result.get("ok"):
            db_mark_pending_done(row_id, "published")
            print(f"[AUTO-PUBLISH] خبر {row_id} منتشر شد.", flush=True)
        else:
            print(f"[AUTO-PUBLISH] انتشار خبر {row_id} ناموفق بود؛ در صف باقی می‌ماند.", flush=True)


def handle_telegram_updates():
    """دریافت فرمان‌های دستی ادمین برای انتشار مستقیم خبر در کانال."""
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
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                db_set_state("telegram_update_offset", offset)
                callback_query = update.get("callback_query")
                if callback_query:
                    callback_data = callback_query.get("data", "")
                    match = re.fullmatch(r"approve_news:(\d+)", callback_data)
                    if match:
                        try:
                            approve_pending_news(int(match.group(1)), callback_query)
                        except Exception as ex:
                            print(f"[APPROVE ERROR] {ex}", flush=True)
                            tg("answerCallbackQuery", callback_query_id=callback_query["id"], text="❌ خطا هنگام انتشار؛ لاگ Render را بررسی کن.", show_alert=True)
                    continue

                message = update.get("message")
                if not message:
                    continue

                chat = message.get("chat", {})
                chat_id = str(chat.get("id", ""))
                sender_id = str(message.get("from", {}).get("id", ""))
                text_value = (message.get("text") or "").strip()
                reply = message.get("reply_to_message")

                # تأیید با Reply و نوشتن «تأیید» یا «تایید» نیز پشتیبانی می‌شود.
                if reply and text_value.replace("ي", "ی").replace("ك", "ک").strip() in {"تایید", "تأیید"}:
                    is_authorized_private = chat.get("type") == "private" and sender_id in ADMIN_USER_IDS
                    if is_authorized_private:
                        pending_id = db_find_pending_by_review_message(chat_id, reply.get("message_id"))
                        if pending_id:
                            approve_pending_news(pending_id, {"id": None, "from": message.get("from", {}), "message": reply})
                            continue

                # فرمان‌ها فقط در گفت‌وگوی خصوصی ادمین‌های مجاز یا چت بازبینی قدیمی پذیرفته می‌شوند.
                if text_value.startswith("/"):
                    command = text_value.split()[0].split("@")[0].lower()
                    is_review_group = chat_id == str(REVIEW_CHAT_ID)
                    is_authorized_private = chat.get("type") == "private" and sender_id in ADMIN_USER_IDS
                    if command == "/chanells-status":
                        if not (is_review_group or is_authorized_private):
                            tg("sendMessage", chat_id=chat_id, text="⛔ اجازه اجرای این دستور را نداری.")
                            continue
                        try:
                            tg("sendMessage", chat_id=chat_id, text=channels_status_text())
                        except Exception as ex:
                            print(f"[STATUS ERROR] {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text="❌ دریافت وضعیت کانال‌ها ناموفق بود؛ لاگ Render را بررسی کن.")
                        continue

                    if command in command_sources:
                        if not (is_review_group or is_authorized_private):
                            tg("sendMessage", chat_id=chat_id, text="⛔ اجازه اجرای این دستور را نداری.")
                            continue
                        source = command_sources[command]
                        tg("sendMessage", chat_id=chat_id, text=f"🔎 بررسی {source['name']} از @{source['account']} شروع شد...")
                        try:
                            count = process_source(source)
                            if count:
                                result_text = f"📝 بررسی تمام شد؛ {count} خبر برای تأیید به گفت‌وگوی خصوصی ارسال شد. با دکمه زیر هر خبر را فوراً منتشر کن."
                            else:
                                result_text = "ℹ️ بررسی تمام شد؛ خبر جدیدی برای بازبینی پیدا نشد."
                            tg("sendMessage", chat_id=chat_id, text=result_text)
                        except Exception as ex:
                            print(f"[COMMAND ERROR] {command}: {ex}", flush=True)
                            tg("sendMessage", chat_id=chat_id, text="❌ هنگام بررسی منبع خطایی رخ داد. لاگ Render را بررسی کن.")
                        continue

                # لینک مستقیم X در گفت‌وگوی خصوصی ادمین یا گروه بازبینی:
                # فقط همان پست بررسی و مستقیماً در کانال منتشر می‌شود.
                direct_link = re.search(
                    r"https?://(?:www\.)?(?:x\.com|twitter\.com)/[A-Za-z0-9_]+/status/\d+",
                    text_value,
                    re.IGNORECASE,
                )
                if direct_link:
                    is_review_group = chat_id == str(REVIEW_CHAT_ID)
                    is_authorized_private = chat.get("type") == "private" and sender_id in ADMIN_USER_IDS
                    if not (is_review_group or is_authorized_private):
                        tg("sendMessage", chat_id=chat_id, text="⛔ فقط ادمین مجاز می‌تواند لینک خبر ارسال کند.")
                        continue
                    tg("sendMessage", chat_id=chat_id, text="🔎 لینک دریافت شد؛ فقط همان پست را بررسی می‌کنم...")
                    try:
                        count = process_direct_x_link(direct_link.group(0))
                        result_text = (
                            "✅ پست مستقیماً در کانال منتشر شد."
                            if count else "ℹ️ پست جدیدی برای صف بازبینی ثبت نشد؛ ممکن است قبلاً بررسی شده یا محتوای قابل ترجمه نداشته باشد."
                        )
                        tg("sendMessage", chat_id=chat_id, text=result_text)
                    except Exception as ex:
                        print(f"[DIRECT LINK ERROR] {ex}", flush=True)
                        tg("sendMessage", chat_id=chat_id, text="❌ بررسی لینک ناموفق بود. لینک X را بررسی کن و لاگ Render را ببین.")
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
    if not GEMINI_KEY:
        raise RuntimeError("GEMINI_KEY در Environment Variables تنظیم نشده است.")

    db_init()
    start_web_server()
    print("ربات خبری ناکاما ایران روشن شد؛ فقط قابلیت‌های خبری و هوش مصنوعی فعال‌اند.", flush=True)
    print("بررسی خبرها فقط با فرمان‌های /anime، /hollywood و /onepiece انجام می‌شود.", flush=True)

    threading.Thread(target=handle_telegram_updates, daemon=True).start()

    while True:
        try:
            # فقط خبرهای مبتنی بر Gemini؛ هیچ پست تصادفی یا ثابت زمان‌بندی نمی‌شود.
            publish_due_news()
        except Exception as ex:
            print(f"[MAIN LOOP] {ex}", flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
