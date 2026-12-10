# -*- coding: utf-8 -*-
"""
ربات پست خودکار کانال ناکاما ایران

پست‌های زمان‌بندی‌شده:
  - خبر روز وان‌پیس (RSS + Gemini، بدون Google Search Grounding)
  - وان‌پیس تایم
  - جهان انیمه
  - دنیای فیلم و سریال
  - چی ببینیم (فعلاً خالی)
  - کوییز
  - نظرسنجی
"""

import html
import json
import os
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests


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

# برای اجرای عادی حتماً False باشد.
TEST = False

# برای تست اولیه یک بار روی Render، پس از تست موفق خالی‌اش کنید.
# گزینه‌ها: "onepiece", "onepiece_news", "anime", "movies", "quiz", "poll" یا ""
TEST_ON_START = "onepiece_news"

# اخبار روز وان‌پیس
ONEPIECE_NEWS_ENABLED = True
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()
ONEPIECE_NEWS_TIME = "10:30"
NEWS_LOOKBACK_HOURS = 72
NEWS_MAX_SOURCES = 3

# RSSهای عمومی رسانه‌ها؛ هیچ Google Search Grounding استفاده نمی‌شود.
NEWS_FEEDS = [
    "https://www.animenewsnetwork.com/all/rss.xml",
    "https://comicbook.com/rss",
]

# جلوگیری از انتشار دوباره همان خبر در اجراهای بعدی
NEWS_HISTORY_FILE = "posted_news.json"
NEWS_HISTORY_LIMIT = 300

TIMES = {
    "onepiece_news": ONEPIECE_NEWS_TIME,
    "onepiece": "11:06",
    "anime": "12:00",
    "movies": "15:00",
    "watch": "18:00",
    "quiz": "20:00",
    "poll": "22:00",
}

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


def footer(tag):
    return (
        "\n\n➖➖➖➖➖➖\n"
        f'📢 Join us: <a href="{CHANNEL_LINK}">{e(CHANNEL_NAME)}</a>\n\n'
        f"{tag}"
    )


def read_text_file(name):
    try:
        with open(name, encoding="utf-8") as file:
            return file.read().replace("\r\n", "\n")
    except FileNotFoundError:
        raise Exception(f"فایل {name} پیدا نشد. آن را کنار channel_bot.py قرار بده.")


def pick_blocks(name, n):
    """
    فایل‌های فکت و SBS:
    هر فکت می‌تواند بین { و } باشد؛ در غیر این صورت با خط خالی جدا شود.
    """
    content = read_text_file(name)

    if "{" in content or "}" in content:
        if content.count("{") != content.count("}"):
            print(
                f"[هشدار] تعداد آکولادها در {name} برابر نیست.",
                flush=True,
            )
        blocks = [
            block.strip()
            for block in re.findall(r"\{(.*?)\}", content, flags=re.DOTALL)
        ]
        blocks = [block for block in blocks if block]
    else:
        blocks = [
            block.strip()
            for block in re.split(r"\n\s*\n", content)
            if block.strip()
        ]

    if not blocks:
        raise Exception(f"فایل {name} خالی است.")
    return random.sample(blocks, min(n, len(blocks)))


def pick_line(name):
    """برای فایل‌های کوییز و نظرسنجی، یک خط تصادفی انتخاب می‌کند."""
    lines = [
        line.strip()
        for line in read_text_file(name).split("\n")
        if line.strip()
    ]
    if not lines:
        raise Exception(f"فایل {name} خالی است.")
    return random.choice(lines)


# =====================================================================
# پست‌های ثابت قبلی
# =====================================================================

def post_onepiece():
    sbs = pick_blocks("onepiece_sbs.txt", 1)[0]
    facts = pick_blocks("onepiece_facts.txt", 2)

    text = "🔴 <b>وان پیس تایم</b> 🏴‍☠️\n\n"
    text += "📖 <b>SBS</b>\n🏴‍☠️ " + e(sbs) + "\n\n"
    text += "💡 <b>فکت‌ها</b>\n"
    text += "\n\n".join("🏴‍☠️ " + e(fact) for fact in facts)

    result = send_text(text + footer("#وان_پیس #انیمه #مانگا"))
    if not result or not result.get("ok"):
        raise Exception("ارسال پست وان‌پیس تایم ناموفق بود.")


def post_anime():
    facts = pick_blocks("anime_facts.txt", 3)
    text = "🔴 <b>جهان انیمه</b> 🌍\n\n"
    text += "\n\n".join("🌸 " + e(fact) for fact in facts)

    result = send_text(text + footer("#جهان_انیمه #انیمه #فکت"))
    if not result or not result.get("ok"):
        raise Exception("ارسال پست جهان انیمه ناموفق بود.")


def post_movies():
    hollywood = pick_blocks("hollywood_facts.txt", 1)[0]
    kdrama = pick_blocks("kdrama_facts.txt", 1)[0]

    text = "🔴 <b>دنیای فیلم و سریال</b> 🎬\n\n"
    text += "🇺🇸 <b>هالیوود</b>\n🍿 " + e(hollywood) + "\n\n"
    text += "🇰🇷 <b>کی‌درامای</b>\n💖 " + e(kdrama)

    result = send_text(
        text + footer("#دنیای_فیلم_و_سریال #هالیوود #کیدراما")
    )
    if not result or not result.get("ok"):
        raise Exception("ارسال پست فیلم و سریال ناموفق بود.")


def post_watch():
    # فعلاً خالی است؛ بعداً با TMDB و AniList تکمیل می‌شود.
    pass


def post_quiz():
    # قالب: سؤال | گزینه ۱ | گزینه ۲ | ... | شماره پاسخ درست
    parts = [part.strip() for part in pick_line("quiz.txt").split("|")]
    if len(parts) < 4:
        raise Exception(
            "یک خط از quiz.txt ناقص است؛ سؤال، دو گزینه و شماره پاسخ لازم است."
        )

    question, options, correct = parts[0], parts[1:-1], int(parts[-1]) - 1
    if not 0 <= correct < len(options):
        raise Exception(f"شماره پاسخ درست این سؤال نامعتبر است: {question}")

    intro = send_text(
        "🔴 <b>کوییز امروز</b> 🧠"
        + footer("#کوییز #انیمه #فیلم_و_سریال")
    )
    if not intro or not intro.get("ok"):
        raise Exception("ارسال عنوان کوییز ناموفق بود.")

    result = tg(
        "sendPoll",
        chat_id=CHANNEL,
        question=question[:300],
        options=[option[:100] for option in options[:10]],
        type="quiz",
        correct_option_id=correct,
        is_anonymous=True,
    )
    if not result or not result.get("ok"):
        raise Exception("ارسال نظرسنجی کوییز ناموفق بود.")


def post_poll():
    # قالب: سؤال | گزینه ۱ | گزینه ۲ | ...
    parts = [part.strip() for part in pick_line("poll.txt").split("|")]
    if len(parts) < 3:
        raise Exception("خط نظرسنجی باید سؤال و دست‌کم دو گزینه داشته باشد.")

    intro = send_text(
        "🔴 <b>نظرسنجی امروز</b> 📊"
        + footer("#نظرسنجی #انیمه #فیلم_و_سریال")
    )
    if not intro or not intro.get("ok"):
        raise Exception("ارسال عنوان نظرسنجی ناموفق بود.")

    result = tg(
        "sendPoll",
        chat_id=CHANNEL,
        question=parts[0][:300],
        options=[option[:100] for option in parts[1:11]],
        is_anonymous=True,
    )
    if not result or not result.get("ok"):
        raise Exception("ارسال نظرسنجی ناموفق بود.")


# =====================================================================
# اخبار روز وان‌پیس: RSS -> Gemini -> Telegram
# بدون Google Search Grounding
# =====================================================================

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


def fetch_news_from_feed(feed_url):
    """دریافت و فیلتر خبرهای جدید از یک RSS/Atom feed."""
    try:
        response = requests.get(
            feed_url,
            headers={"User-Agent": "NakamaIranNewsBot/1.0"},
            timeout=25,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)

        # RSS
        items = root.findall(".//item")
        atom = False

        # Atom
        if not items:
            items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            atom = True

        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=NEWS_LOOKBACK_HOURS)
        results = []

        for item in items:
            if atom:
                title = get_xml_text(
                    item, ["{http://www.w3.org/2005/Atom}title"]
                )
                description = get_xml_text(
                    item,
                    [
                        "{http://www.w3.org/2005/Atom}summary",
                        "{http://www.w3.org/2005/Atom}content",
                    ],
                )
                date_text = get_xml_text(
                    item,
                    [
                        "{http://www.w3.org/2005/Atom}published",
                        "{http://www.w3.org/2005/Atom}updated",
                    ],
                )
                link = ""
                for link_element in item.findall(
                    "{http://www.w3.org/2005/Atom}link"
                ):
                    rel = link_element.attrib.get("rel", "alternate")
                    href = link_element.attrib.get("href", "")
                    if rel == "alternate" and href:
                        link = href
                        break
                if not link:
                    for link_element in item.findall(
                        "{http://www.w3.org/2005/Atom}link"
                    ):
                        if link_element.attrib.get("href"):
                            link = link_element.attrib["href"]
                            break
            else:
                title = get_xml_text(item, ["title"])
                description = get_xml_text(
                    item,
                    [
                        "description",
                        "{http://purl.org/rss/1.0/modules/content/}encoded",
                    ],
                )
                date_text = get_xml_text(item, ["pubDate"])
                link = get_xml_text(item, ["link"])

            published = parse_feed_date(date_text)
            if not title or not link or not published:
                continue
            if not cutoff <= published <= now:
                continue

            title_clean = clean_html(title)
            description_clean = clean_html(description)
            combined = (title_clean + " " + description_clean).lower()

            # فیلتر اولیه موضوع؛ Gemini هم دوباره ارتباط و اعتبار را ارزیابی می‌کند.
            keywords = (
                "one piece",
                "one-piece",
                "onepiece",
                "eiichiro oda",
                "monkey d. luffy",
                "roronoa zoro",
                "straw hat",
            )
            if not any(keyword in combined for keyword in keywords):
                continue

            results.append({
                "title": title_clean[:300],
                "description": description_clean[:1500],
                "link": link.strip(),
                "published": published.isoformat(),
                "source": feed_url,
            })

        print(
            f"[RSS] {feed_url} -> {len(results)} خبر مرتبط در بازه زمانی",
            flush=True,
        )
        return results

    except Exception as ex:
        print(f"[خطای RSS] {feed_url}: {ex}", flush=True)
        return []


def collect_onepiece_news():
    """خبرها را از همه منابع می‌گیرد، تکراری‌ها را حذف و مرتب می‌کند."""
    all_news = []
    seen = set()

    for feed_url in NEWS_FEEDS:
        for item in fetch_news_from_feed(feed_url):
            link = item["link"]
            if link not in seen:
                seen.add(link)
                all_news.append(item)

    all_news.sort(key=lambda item: item["published"], reverse=True)
    print(f"[RSS] مجموع خبرهای مرتبط: {len(all_news)}", flush=True)
    return all_news[:15]


def load_news_history():
    try:
        with open(NEWS_HISTORY_FILE, encoding="utf-8") as file:
            data = json.load(file)
        if isinstance(data, list):
            return set(str(item) for item in data)
    except FileNotFoundError:
        return set()
    except Exception as ex:
        print(f"[هشدار] خواندن سابقه خبرها ناموفق بود: {ex}", flush=True)
    return set()


def save_news_history(history):
    try:
        values = list(history)[-NEWS_HISTORY_LIMIT:]
        with open(NEWS_HISTORY_FILE, "w", encoding="utf-8") as file:
            json.dump(values, file, ensure_ascii=False, indent=2)
    except Exception as ex:
        print(f"[هشدار] ذخیره سابقه خبرها ناموفق بود: {ex}", flush=True)


def generate_onepiece_news():
    """خبرهای RSS را به Gemini می‌دهد تا یک پست فارسی بسازد."""
    if not GEMINI_KEY:
        raise Exception("متغیر GEMINI_KEY در Environment Variables تنظیم نشده است.")

    all_news = collect_onepiece_news()
    if not all_news:
        print("[اخبار وان‌پیس] خبر جدیدی از RSS پیدا نشد؛ پستی ارسال نمی‌شود.", flush=True)
        return None

    history = load_news_history()
    fresh_news = [item for item in all_news if item["link"] not in history]

    if not fresh_news:
        print(
            "[اخبار وان‌پیس] خبرهای RSS قبلاً منتشر شده‌اند؛ پست تکراری ارسال نمی‌شود.",
            flush=True,
        )
        return None

    selected_candidates = fresh_news[:10]
    now_local = datetime.now(ZoneInfo(TIMEZONE))
    current_date = now_local.strftime("%Y-%m-%d %H:%M")

    news_context = []
    for index, item in enumerate(selected_candidates, start=1):
        news_context.append(
            f"خبر {index}\n"
            f"عنوان: {item['title']}\n"
            f"توضیحات RSS: {item['description']}\n"
            f"زمان انتشار: {item['published']}\n"
            f"لینک منبع: {item['link']}\n"
        )

    prompt = f"""
امروز {current_date} به وقت تهران است.
تو ویراستار بخش اخبار وان‌پیس یک رسانه فارسی‌زبان هستی.

خبرهای زیر از RSS رسانه‌های خبری دریافت شده‌اند و همگی در بازه
{NEWS_LOOKBACK_HOURS} ساعت اخیر منتشر شده‌اند:

{chr(10).join(news_context)}

وظیفه:
- فقط یک خبر مهم و واقعاً مرتبط با مجموعه One Piece انتخاب کن.
- از اطلاعات موجود در عنوان و توضیحات منبع فراتر نرو؛ چیزی اختراع نکن.
- اگر توضیحات برای نوشتن یک خبر قابل اتکا کافی نیست، خبر دیگری انتخاب کن.
- شایعه و گمانه‌زنی را خبر قطعی معرفی نکن.
- خبرهای تکراری درباره یک موضوع را جداگانه حساب نکن.
- هیچ اسپویل داستانی از مانگای منتشرنشده در انیمه ارائه نکن.
- اگر هیچ مورد قابل اتکایی نیست، دقیقاً فقط بنویس: NO_VERIFIED_NEWS
- در غیر این صورت، یک پست فارسی حدود ۴ تا ۷ جمله و ۵۰۰ تا ۸۰۰ نویسه بنویس.
- تیتر جذاب اما غیراغراق‌آمیز باشد؛ لحن حرفه‌ای و صمیمی داشته باشد.
- اهمیت خبر را فقط در حدی توضیح بده که از اطلاعات منبع پشتیبانی شود.
- لینک منبع را در متن پست ننویس.
- خروجی فقط متن نهایی پست باشد.
""".strip()

    response = requests.post(
        GEMINI_URL,
        headers={
            "x-goog-api-key": GEMINI_KEY,
            "Content-Type": "application/json",
        },
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.35,
                "maxOutputTokens": 1200,
            },
        },
        timeout=120,
    )

    try:
        data = response.json()
    except ValueError:
        raise Exception(
            f"پاسخ Gemini قابل‌خواندن نیست (HTTP {response.status_code})."
        )

    if not response.ok:
        message = data.get("error", {}).get("message", str(data))
        raise Exception(
            f"خطای Gemini (HTTP {response.status_code}): {message[:500]}"
        )

    try:
        news_text = (
            data["candidates"][0]["content"]["parts"][0]["text"]
        ).strip()
    except (KeyError, IndexError, TypeError):
        raise Exception("Gemini متن قابل‌استفاده‌ای برنگرداند.")

    if not news_text:
        raise Exception("Gemini متن خبری خالی برگرداند.")

    if "NO_VERIFIED_NEWS" in news_text:
        print(
            "[اخبار وان‌پیس] خبر قابل‌اتکایی برای انتشار انتخاب نشد.",
            flush=True,
        )
        return None

    # لینک‌ها فقط از RSS گرفته می‌شوند، نه از خروجی مدل.
    sources = selected_candidates[:NEWS_MAX_SOURCES]
    return news_text, sources


def post_onepiece_news():
    """تولید و انتشار خبر روز وان‌پیس همراه لینک منابع RSS."""
    result = generate_onepiece_news()
    if result is None:
        return

    news_text, sources = result

    message = "📰 <b>اخبار روز وان‌پیس</b> 🏴‍☠️\n\n"
    message += e(news_text)
    message += "\n\n<b>منابع خبری:</b>\n"

    for index, item in enumerate(sources, start=1):
        safe_url = html.escape(item["link"], quote=True)
        safe_title = e(item["title"][:100])
        message += f'{index}. <a href="{safe_url}">{safe_title}</a>\n'

    message += footer("#اخبار_وان_پیس #وان_پیس #انیمه")

    result = send_text(message)
    if not result or not result.get("ok"):
        raise Exception("ارسال پست اخبار وان‌پیس به تلگرام موفق نبود.")

    # بعد از ارسال موفق، لینک‌های استفاده‌شده در تاریخچه ذخیره می‌شوند.
    history = load_news_history()
    history.update(item["link"] for item in sources)
    save_news_history(history)

    print("[اخبار وان‌پیس] پست خبری با موفقیت ارسال شد.", flush=True)


# =====================================================================
# زمان‌بندی
# =====================================================================

def build_schedule():
    schedule = {
        TIMES["onepiece"]: post_onepiece,
        TIMES["anime"]: post_anime,
        TIMES["movies"]: post_movies,
        TIMES["watch"]: post_watch,
        TIMES["quiz"]: post_quiz,
        TIMES["poll"]: post_poll,
    }

    if ONEPIECE_NEWS_ENABLED:
        schedule[TIMES["onepiece_news"]] = post_onepiece_news

    return schedule


# =====================================================================
# سرور کوچک برای Render Web Service
# =====================================================================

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


# =====================================================================
# اجرای اصلی
# =====================================================================

def main():
    if not TOKEN:
        raise RuntimeError(
            "متغیر BOT_TOKEN تنظیم نشده است. آن را در Environment Variables قرار بده."
        )

    schedule = build_schedule()

    if TEST:
        for func in schedule.values():
            try:
                func()
            except Exception as ex:
                print(f"[خطا] {func.__name__}: {ex}", flush=True)
        print("تست تمام شد.", flush=True)
        return

    start_web_server()
    print("ربات روشن شد.", flush=True)

    if TEST_ON_START:
        funcs = {
            "onepiece": post_onepiece,
            "onepiece_news": post_onepiece_news,
            "anime": post_anime,
            "movies": post_movies,
            "quiz": post_quiz,
            "poll": post_poll,
        }

        if TEST_ON_START in funcs:
            print(
                f"تست: فرستادن پست {TEST_ON_START} ...",
                flush=True,
            )
            try:
                funcs[TEST_ON_START]()
                print("تست انجام شد.", flush=True)
            except Exception as ex:
                print(f"[خطا] تست: {ex}", flush=True)
        else:
            print(
                f"[خطا] مقدار TEST_ON_START نامعتبر است: {TEST_ON_START}",
                flush=True,
            )

    done = set()

    while True:
        now = datetime.now(ZoneInfo(TIMEZONE))
        today = now.strftime("%Y-%m-%d")
        current_time = now.strftime("%H:%M")

        # فقط اجرای‌های مربوط به امروز نگه داشته شوند.
        done = {item for item in done if item[0] == today}

        if current_time in schedule and (today, current_time) not in done:
            done.add((today, current_time))
            try:
                schedule[current_time]()
            except Exception as ex:
                print(
                    f"[خطا] {schedule[current_time].__name__}: {ex}",
                    flush=True,
                )

        time.sleep(20)


if __name__ == "__main__":
    main()
