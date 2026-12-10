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
