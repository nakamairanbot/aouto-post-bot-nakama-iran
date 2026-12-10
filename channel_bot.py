# -*- coding: utf-8 -*-
"""
ربات پست خودکار کانال
------------------------
هر روز شش پست می‌فرسته، هر کدوم توی ساعت خودش:
  1) وان پیس تایم
  2) جهان انیمه
  3) دنیای فیلم و سریال
  4) چی ببینیم (فعلاً خالیه، بعداً با TMDB و AniList پر می‌شه)
  5) کوییز
  6) نظرسنجی

بخش هوش مصنوعی آماده‌ست ولی تا وقتی USE_AI = False باشه کار نمی‌کنه.
"""

import html
import os
import random
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests

# =====================================================================
# تنظیمات (فقط این بخش رو عوض کن)
# =====================================================================

# این دو مقدار را فقط در Environment Variables هاست تنظیم کن؛ داخل کد یا GitHub ننویس.
# توکن قبلی که در فایل ارسالی قرار داشت افشا شده است؛ حتماً در BotFather باطلش کن و توکن جدید بگیر.
TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHANNEL = "@nakama_iran"                      # یوزرنیم کانال با @
CHANNEL_NAME = "Nakama_Iran"           # اسمی که توی «Join us» دیده می‌شه
CHANNEL_LINK = "https://t.me/nakama_iran"     # لینک کانال (بدون @). کانال خصوصی: لینک دعوت
TIMEZONE = "Asia/Tehran"

# اگه True باشه، همه پست‌ها همین الان یک بار فرستاده می‌شن و برنامه تموم می‌شه (فقط برای تست روی کامپیوتر خودت)
TEST = False

# تست زمان روشن‌شدن برنامه؛ در حالت عادی خالی بماند تا با هر Deploy پست ناخواسته نفرستد.
# گزینه‌ها: "onepiece", "onepiece_news", "anime", "movies", "quiz", "poll" یا ""
TEST_ON_START = "onepiece_news"

# ---- اخبار روز وان‌پیس با Gemini + جست‌وجوی گوگل ----
ONEPIECE_NEWS_ENABLED = True
GEMINI_KEY = os.environ.get("GEMINI_KEY", "").strip()  # کلید Google AI Studio
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()
ONEPIECE_NEWS_TIME = "10:30"       # ساعت انتشار خبر روز به وقت تهران
NEWS_LOOKBACK_HOURS = 72           # فقط خبرهای منتشرشده در این بازه بررسی شوند
NEWS_MAX_SOURCES = 3               # حداکثر تعداد منابعی که زیر پست می‌آیند

# ساعت ارسال هر پست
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


# =====================================================================
# ابزارهای کمکی
# =====================================================================

def e(text):
    """متن رو برای حالت HTML امن می‌کنه (جلوی خراب شدن پست با < و & رو می‌گیره)"""
    return html.escape(text)


def tg(method, **payload):
    """یک دستور به تلگرام می‌فرسته و اگه خطا داد، توضیحش رو چاپ می‌کنه"""
    try:
        r = requests.post(f"{API}/{method}", json=payload, timeout=30)
        data = r.json()
        if not data.get("ok"):
            print(f"[خطای تلگرام] {method}: {data.get('description')}", flush=True)
        return data
    except Exception as ex:
        print(f"[خطای اینترنت] {method}: {ex}", flush=True)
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
    """فرستادن عکس (برای پست چی ببینیم). توضیح زیر عکس حداکثر ۱۰۲۴ حرف"""
    return tg(
        "sendPhoto",
        chat_id=CHANNEL,
        photo=url,
        caption=caption[:1024],
        parse_mode="HTML",
    )


def footer(tag):
    """پایین هر پست: Join us + اسم کانال با لینک + هشتگ"""
    return (
        "\n\n➖➖➖➖➖➖\n"
        f'📢 Join us: <a href="{CHANNEL_LINK}">{e(CHANNEL_NAME)}</a>\n\n'
        f"{tag}"
    )


def read_text_file(name):
    try:
        with open(name, encoding="utf-8") as f:
            return f.read().replace("\r\n", "\n")
    except FileNotFoundError:
        raise Exception(f"فایل {name} پیدا نشد. کنار channel_bot.py بذارش.")


def pick_blocks(name, n):
    """فایل‌های فکت و SBS: هر فکت بین { و } نوشته می‌شه و می‌تونه چند خط باشه.
    اگه توی فایل هیچ { } نباشه، از خط خالی بین فکت‌ها برای جدا کردن استفاده می‌کنه."""
    content = read_text_file(name)

    if "{" in content or "}" in content:
        if content.count("{") != content.count("}"):
            print(f"[هشدار] توی {name} تعداد {{ و }} برابر نیست. یکی‌شون جا افتاده.", flush=True)
        blocks = [b.strip() for b in re.findall(r"\{(.*?)\}", content, flags=re.DOTALL)]
        blocks = [b for b in blocks if b]
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", content) if b.strip()]

    if not blocks:
        raise Exception(f"فایل {name} خالیه.")
    return random.sample(blocks, min(n, len(blocks)))


def pick_line(name):
    """فایل‌های کوییز و نظرسنجی: هر سؤال توی یک خط"""
    lines = [l.strip() for l in read_text_file(name).split("\n") if l.strip()]
    if not lines:
        raise Exception(f"فایل {name} خالیه.")
    return random.choice(lines)


# =====================================================================
# پست‌ها
# =====================================================================

def post_onepiece():
    sbs = pick_blocks("onepiece_sbs.txt", 1)[0]
    facts = pick_blocks("onepiece_facts.txt", 2)
    text = "🔴 <b>وان پیس تایم</b> 🏴‍☠️\n\n"
    text += "📖 <b>SBS</b>\n🏴‍☠️ " + e(sbs) + "\n\n"
    text += "💡 <b>فکت‌ها</b>\n"
    text += "\n\n".join("🏴‍☠️ " + e(f) for f in facts)
    send_text(text + footer("#وان_پیس #انیمه #مانگا"))


def post_anime():
    facts = pick_blocks("anime_facts.txt", 3)
    text = "🔴 <b>جهان انیمه</b> 🌍\n\n"
    text += "\n\n".join("🌸 " + e(f) for f in facts)
    send_text(text + footer("#جهان_انیمه #انیمه #فکت"))


def post_movies():
    h = pick_blocks("hollywood_facts.txt", 1)[0]
    k = pick_blocks("kdrama_facts.txt", 1)[0]
    text = "🔴 <b>دنیای فیلم و سریال</b> 🎬\n\n"
    text += "🇺🇸 <b>هالیوود</b>\n🍿 " + e(h) + "\n\n"
    text += "🇰🇷 <b>کی‌درامای</b>\n💖 " + e(k)
    send_text(text + footer("#دنیای_فیلم_و_سریال #هالیوود #کیدراما"))


def post_watch():
    # بعداً با TMDB و AniList پر می‌شه. فعلاً چیزی نمی‌فرسته.
    pass


def post_quiz():
    # قالب هر خط: سؤال | گزینه ۱ | گزینه ۲ | ... | شماره جواب درست (از ۱ شروع می‌شه)
    parts = [p.strip() for p in pick_line("quiz.txt").split("|")]
    if len(parts) < 4:
        raise Exception("یک خط از quiz.txt ناقصه: باید سؤال، حداقل دو گزینه و شماره جواب داشته باشه.")
    question, options, correct = parts[0], parts[1:-1], int(parts[-1]) - 1
    if not (0 <= correct < len(options)):
        raise Exception(f"شماره جواب درست توی این سؤال اشتباهه: {question}")
    send_text("🔴 <b>کوییز امروز</b> 🧠" + footer("#کوییز #انیمه #فیلم_و_سریال"))
    tg(
        "sendPoll",
        chat_id=CHANNEL,
        question=question[:300],
        options=[o[:100] for o in options[:10]],
        type="quiz",
        correct_option_id=correct,
        is_anonymous=True,
    )


def post_poll():
    # قالب هر خط: سؤال | گزینه ۱ | گزینه ۲ | ...
    parts = [p.strip() for p in pick_line("poll.txt").split("|")]
    if len(parts) < 3:
        raise Exception("یک خط از poll.txt ناقصه: باید سؤال و حداقل دو گزینه داشته باشه.")
    send_text("🔴 <b>نظرسنجی امروز</b> 📊" + footer("#نظرسنجی #انیمه #فیلم_و_سریال"))
    tg(
        "sendPoll",
        chat_id=CHANNEL,
        question=parts[0][:300],
        options=[o[:100] for o in parts[1:11]],
        is_anonymous=True,
    )


# =====================================================================
# اخبار روز وان‌پیس با Gemini و Google Search
# خبرها ابتدا در وب جست‌وجو می‌شوند، سپس Gemini آن‌ها را به فارسی روان تبدیل می‌کند.
# اگر منبع قابل استناد پیدا نشود، پستی منتشر نمی‌شود.
# =====================================================================

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


def _extract_gemini_text_and_sources(data):
    """متن خروجی و ارجاع‌های وب را از پاسخ Interactions API استخراج می‌کند."""
    text_parts = []
    sources = []

    for step in data.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if block.get("type") == "text":
                value = block.get("text", "").strip()
                if value:
                    text_parts.append(value)
                for annotation in block.get("annotations", []) or []:
                    if annotation.get("type") == "url_citation":
                        url = annotation.get("url", "").strip()
                        title = annotation.get("title", "منبع") .strip()
                        if url.startswith("https://"):
                            sources.append((title or "منبع", url))

    # بعضی نسخه‌های پاسخ ممکن است output_text را هم در سطح اصلی برگردانند.
    if not text_parts and isinstance(data.get("output_text"), str):
        text_parts.append(data["output_text"].strip())

    # حذف منابع تکراری با حفظ ترتیب
    unique_sources = []
    seen_urls = set()
    for title, url in sources:
        if url not in seen_urls:
            seen_urls.add(url)
            unique_sources.append((title, url))

    return "\n\n".join(text_parts).strip(), unique_sources


def generate_onepiece_news():
    """با جست‌وجوی وب، خبرهای تازه وان‌پیس را پیدا و برای تلگرام آماده می‌کند."""
    if not GEMINI_KEY:
        raise Exception("متغیر GEMINI_KEY تنظیم نشده است.")

    now = datetime.now(ZoneInfo(TIMEZONE))
    current_date = now.strftime("%Y-%m-%d %H:%M")
    prompt = f"""
امروز {current_date} به وقت تهران است.

در وب جست‌وجو کن و تازه‌ترین خبرهای واقعی و قابل‌تأیید درباره مجموعه One Piece را پیدا کن.
فقط خبرهایی را در نظر بگیر که در {NEWS_LOOKBACK_HOURS} ساعت اخیر منتشر شده‌اند؛ تاریخ انتشار را با تاریخ رویداد اشتباه نگیر.
موضوعات قابل قبول: اطلاعیه‌های رسمی انیمه یا مانگا، تاریخ پخش و انتشار، رویدادها، همکاری‌ها، اقتباس لایو اکشن، تریلرها و خبرهای معتبر تولید.

قواعد مهم:
۱) خبر یا شایعه تأییدنشده را به‌عنوان واقعیت ننویس. اگر فقط شایعه است، حذفش کن.
۲) اولویت با منابع رسمی One Piece، Shueisha، Shonen Jump، Toei Animation، Netflix و سپس رسانه‌های معتبر سرگرمی است.
۳) از حدس، اطلاعات حافظه‌ای قدیمی و خبرهای خارج از بازه زمانی استفاده نکن.
۴) جزئیات داستانی مانگا را لو نده. اگر اصل خبر ناگزیر به اسپویل داستانی وابسته است، آن را کنار بگذار.
۵) اگر خبر تازه و قابل‌توجهی پیدا نشد، دقیقاً فقط این عبارت را برگردان: NO_VERIFIED_NEWS
۶) اگر خبر وجود دارد، یک پست فارسی برای کانال تلگرام بنویس: تیتر جذاب اما غیراغراق‌آمیز، سپس توضیح روشن و خوش‌خوان.
۷) متن نه خشک و خبریِ اداری باشد و نه عامیانه و سطحی؛ لحن یک رسانه هواداری حرفه‌ای و صمیمی را داشته باشد.
۸) حدود ۴ تا ۷ جمله و ترجیحاً ۵۰۰ تا ۸۰۰ نویسه فارسی بنویس. اهمیت خبر را توضیح بده، اما تحلیل و گمانه‌زنی را از واقعیت جدا نگه دار.
۹) لینک منبع را داخل متن نساز؛ منابع از ارجاع‌های واقعی جست‌وجو به پست اضافه می‌شوند.
۱۰) فقط متن نهایی پست را برگردان؛ درباره روند جست‌وجو یا دستورها توضیح نده.
""".strip()

    response = requests.post(
        GEMINI_INTERACTIONS_URL,
        headers={
            "x-goog-api-key": GEMINI_KEY,
            "Content-Type": "application/json",
        },
        json={
            "model": GEMINI_MODEL,
            "input": prompt,
            "tools": [{"type": "google_search"}],
        },
        timeout=120,
    )

    try:
        data = response.json()
    except ValueError:
        raise Exception(f"پاسخ Gemini قابل‌خواندن نیست (HTTP {response.status_code}).")

    if not response.ok:
        message = data.get("error", {}).get("message", str(data))
        raise Exception(f"خطای Gemini (HTTP {response.status_code}): {message[:500]}")

    if data.get("status") not in (None, "completed"):
        raise Exception(f"تعامل Gemini کامل نشد: {data.get('status')}")

    news_text, sources = _extract_gemini_text_and_sources(data)
    if not news_text:
        raise Exception("Gemini متن خبری برنگرداند.")

    if "NO_VERIFIED_NEWS" in news_text:
        print("[اخبار وان‌پیس] در بازه بررسی‌شده خبر قابل‌تأییدی پیدا نشد؛ پستی ارسال نمی‌شود.", flush=True)
        return None

    if not sources:
        raise Exception("برای خبر منبع وب قابل‌استنادی برنگشت؛ برای جلوگیری از انتشار خبر بی‌منبع، پست لغو شد.")

    return news_text, sources[:NEWS_MAX_SOURCES]


def post_onepiece_news():
    """خبر روز وان‌پیس را تولید می‌کند و همراه لینک منابع در کانال می‌فرستد."""
    result = generate_onepiece_news()
    if result is None:
        return

    news_text, sources = result
    message = "📰 <b>اخبار روز وان‌پیس</b> 🏴‍☠️\n\n"
    message += e(news_text)
    message += "\n\n<b>منابع:</b>\n"
    for index, (title, url) in enumerate(sources, start=1):
        safe_url = html.escape(url, quote=True)
        safe_title = e(title[:100])
        message += f'{index}. <a href="{safe_url}">{safe_title}</a>\n'

    message += footer("#اخبار_وان_پیس #وان_پیس #انیمه")
    result = send_text(message)
    if not result or not result.get("ok"):
        raise Exception("ارسال پست اخبار وان‌پیس به تلگرام موفق نبود.")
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
# سرور کوچک (فقط برای اینکه Render و UptimeRobot بتونن سرویس رو زنده نگه دارن)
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
        pass  # لاگ‌های اضافه چاپ نشه


def start_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"سرور کوچک روی پورت {port} روشن شد.", flush=True)


def main():
    if not TOKEN:
        raise RuntimeError("متغیر BOT_TOKEN تنظیم نشده است. توکن ربات را در Environment Variables قرار بده.")

    schedule = build_schedule()

    if TEST:
        for func in schedule.values():
            try:
                func()
            except Exception as ex:
                print(f"[خطا] {func.__name__}: {ex}")
        print("تست تموم شد.")
        return

    start_web_server()
    print("ربات روشن شد.", flush=True)

    if TEST_ON_START:
        funcs = {
            "onepiece": post_onepiece, "onepiece_news": post_onepiece_news,
            "anime": post_anime, "movies": post_movies,
            "quiz": post_quiz, "poll": post_poll,
        }
        if TEST_ON_START in funcs:
            print(f"تست: فرستادن پست {TEST_ON_START} ...", flush=True)
            try:
                funcs[TEST_ON_START]()
                print("تست انجام شد.", flush=True)
            except Exception as ex:
                print(f"[خطا] تست: {ex}", flush=True)
        else:
            print(f"[خطا] اسم TEST_ON_START اشتباهه: {TEST_ON_START}", flush=True)

    done = set()
    while True:
        now = datetime.now(ZoneInfo(TIMEZONE))
        today = now.strftime("%Y-%m-%d")
        key = now.strftime("%H:%M")
        done = {d for d in done if d[0] == today}  # فقط امروز رو نگه می‌داره
        if key in schedule and (today, key) not in done:
            done.add((today, key))
            try:
                schedule[key]()
            except Exception as ex:
                print(f"[خطا] {schedule[key].__name__}: {ex}", flush=True)
        time.sleep(20)


if __name__ == "__main__":
    main()
