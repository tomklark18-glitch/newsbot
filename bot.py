import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
import calendar
import datetime
import difflib
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# Временные окна (защита от дублей при перезапуске Render)
TG_MAX_AGE_MIN = 60      # берём только посты ТГ не старше 60 минут
RSS_MAX_AGE_H = 6        # RSS не старше 6 часов

def get_keys(base_name):
    keys = []
    for suffix in ["", "_2", "_3", "_4"]:
        key = os.environ.get(f"{base_name}{suffix}", "")
        if key and len(key.strip()) > 5:
            keys.append(key.strip())
    return keys

GROQ_KEYS = get_keys("GROQ_API_KEY")
OPENROUTER_KEYS = get_keys("OPENROUTER_API_KEY")
GEMINI_KEYS = get_keys("GEMINI_API_KEY")
MISTRAL_KEYS = get_keys("MISTRAL_API_KEY")

RSS_FEEDS = [
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "http://itar-tass.com/rss/v2.xml",
    "https://www.federalreserve.gov/feeds/press_all.xml",
    "https://home.treasury.gov/rss/press.xml",
    "https://www.bls.gov/feed/bls_latest.rss",
    "https://moxie.foxnews.com/google-publisher/politics.xml"
]

TG_CHANNELS = [
    "dimsmirnov175",
    "bankrollo",
    "PresidentDonaldTrumpRU",
    "biznes_financi_ekonomika",
    "markettwits"
]

IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# Память для дедупликации при перезапусках (Render стирает news.db)
RECENT_NORMS = []

# --- БАЗА ---
def setup_db():
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS news (text_hash TEXT PRIMARY KEY)''')
    conn.commit()
    return conn

def normalize_text(text):
    if not text:
        return ""
    t = text.lower()
    t = re.sub(r'https?://\S+', ' ', t)
    t = re.sub(r'#\w+', ' ', t)
    t = re.sub(r'[^a-zа-яё0-9\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t

def get_hash(norm_text):
    return hashlib.md5(norm_text[:300].encode('utf-8')).hexdigest()

def is_sent(conn, norm_text):
    global RECENT_NORMS
    if not norm_text:
        return False
    h = get_hash(norm_text)
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE text_hash = ?', (h,))
    if cursor.fetchone() is not None:
        return True
    # Нечёткая проверка на дубли (одна новость из разных источников)
    for old in RECENT_NORMS[-150:]:
        if difflib.SequenceMatcher(None, norm_text[:250], old[:250]).ratio() > 0.72:
            return True
    return False

def mark_as_sent(conn, norm_text):
    global RECENT_NORMS
    h = get_hash(norm_text)
    cursor = conn.cursor()
    cursor.execute('INSERT OR IGNORE INTO news (text_hash) VALUES (?)', (h,))
    conn.commit()
    RECENT_NORMS.append(norm_text[:300])
    if len(RECENT_NORMS) > 500:
        RECENT_NORMS = RECENT_NORMS[-300:]

# --- ЗАГОЛОВОК ---
def clean_title(title):
    if not title:
        return ""
    t = str(title)
    t = re.sub(r'#\w+', ' ', t)
    t = re.sub(r'[\*_~`•·|—–]', ' ', t)
    # убираем ведущие эмодзи/флаги/знак =
    t = re.sub(r'^[\U0001F300-\U0001FAFF\u2600-\u27BF\s|=⬇⬆➡⬅]+', '', t)
    t = re.sub(r'\.{2,}|…', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip(" -–—:;,.=")
    if len(t) > 120:
        t = t[:120].rsplit(' ', 1)[0].rstrip(',;:-') + '…'
    return t

def first_sentence_title(text):
    clean = re.sub(r'\s+', ' ', text).strip()
    parts = re.split(r'(?<=[.!?])\s+', clean)
    title = parts[0] if parts else clean
    return clean_title(title[:120])

# --- ПЕРЕВОДЧИК ---
def translate_to_russian(text):
    if not text:
        return ""
    if any('\u0400' <= char <= '\u04FF' for char in text):
        return text
    for _ in range(2):
        try:
            url = "https://translate.googleapis.com/translate_a/single"
            params = {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t", "q": text}
            r = requests.get(url, params=params, timeout=6)
            if r.status_code == 200:
                res = r.json()
                return "".join([s[0] for s in res[0]]).strip()
        except Exception:
            time.sleep(2)
    return text

def clean_ai_output(text):
    if not text:
        return None
    text = text.strip()
    if text.upper().startswith("SKIP") and len(text) < 15:
        return "SKIP"
    # Markdown -> HTML
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text, flags=re.S)
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<i>\1</i>', text, flags=re.S)
    text = re.sub(r'`(.+?)`', r'<code>\1</code>', text, flags=re.S)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    en = len(re.findall(r'[a-zA-Z]', text))
    ru = len(re.findall(r'[а-яА-Я]', text))
    if en > ru and en > 40:
        text = translate_to_russian(text)
    return text

# --- ИИ ---
def build_prompt(title, text):
    return f"""Ты профессиональный финансовый аналитик. Сделай очень краткую выжимку новости на русском языке.
Если текст на английском — переведи смысл и напиши выжимку по-русски.

Если это реклама, мем или мусор без финансовой/новостной ценности — напиши ровно: SKIP

Формат строго (используй HTML-теги):
• <b>Главное:</b> [1 предложение]
• <i>Детали:</i> [1–2 предложения с цифрами/именами]

📊 Тональность: [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
🐹 Хомяки: [1 короткое предложение — что делают розничные инвесторы/толпа]

Правила:
1. Пиши только суть, без приветствий и вводных фраз.
2. Весь ответ максимум 500–600 символов, чтобы не обрезался.
3. Заголовок: {title}
4. Текст: {text[:1400]}"""

def call_gemini(prompt):
    models = ["gemini-2.0-flash", "gemini-2.5-flash"]
    for key in GEMINI_KEYS:
        for model in models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": 1000, "temperature": 0.1}
                }
                r = requests.post(url, json=payload, timeout=25)
                if r.status_code == 200:
                    txt = r.json()['candidates'][0]['content']['parts'][0]['text']
                    return clean_ai_output(txt)
            except Exception as e:
                print(f"Gemini err {model}: {e}")
            time.sleep(1)
    return None

def call_groq(prompt):
    models = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
    for key in GROQ_KEYS:
        for model in models:
            for attempt in range(2):
                try:
                    url = "https://api.groq.com/openai/v1/chat/completions"
                    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                    payload = {
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 1500,
                        "reasoning_effort": "low"
                    }
                    r = requests.post(url, headers=headers, json=payload, timeout=20)
                    if r.status_code == 400:
                        # если reasoning_effort не поддержан — пробуем без него
                        payload.pop("reasoning_effort", None)
                        r = requests.post(url, headers=headers, json=payload, timeout=20)
                    if r.status_code == 200:
                        data = r.json()
                        choice = data['choices'][0]
                        if choice.get('finish_reason') == 'length':
                            print("⚠️ Groq обрезал ответ по длине, пропускаем")
                            continue
                        return clean_ai_output(choice['message']['content'])
                    elif r.status_code == 429:
                        print(f"⚠️ Groq 429 ({model}), ждём...")
                        time.sleep(8 * (attempt + 1))
                    else:
                        print(f"⚠️ Groq {model} код {r.status_code}")
                        break
                except Exception as e:
                    print(f"⚠️ Groq err: {e}")
                    time.sleep(2)
    return None

def call_openrouter(prompt):
    models = [
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-2-9b-it:free",
        "mistralai/mistral-7b-instruct:free"
    ]
    for key in OPENROUTER_KEYS:
        for model in models:
            try:
                url = "https://openrouter.ai/api/v1/chat/completions"
                headers = {
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://t.me/",
                    "X-Title": "News Bot"
                }
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                    "max_tokens": 1000
                }
                r = requests.post(url, headers=headers, json=payload, timeout=25)
                if r.status_code == 200:
                    return clean_ai_output(r.json()['choices'][0]['message']['content'])
            except Exception as e:
                print(f"OpenRouter err {model}: {e}")
            time.sleep(1)
    return None

def call_mistral(prompt):
    models = ["mistral-small-latest", "open-mistral-nemo"]
    for key in MISTRAL_KEYS:
        for model in models:
            try:
                url = "https://api.mistral.ai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                    "max_tokens": 1000
                }
                r = requests.post(url, headers=headers, json=payload, timeout=25)
                if r.status_code == 200:
                    return clean_ai_output(r.json()['choices'][0]['message']['content'])
            except Exception as e:
                print(f"Mistral err {model}: {e}")
            time.sleep(1)
    return None

def analyze_with_ai(title, text):
    if not text or len(text) < 50:
        return None
    prompt = build_prompt(title, text)
    # Сначала Gemini (стабильный лимит, не режет ответ)
    res = call_gemini(prompt)
    if res:
        return res
    res = call_groq(prompt)
    if res:
        return res
    res = call_openrouter(prompt)
    if res:
        return res
    res = call_mistral(prompt)
    if res:
        return res
    return None

# --- ОТПРАВКА ---
def tg_post(url, payload):
    for i in range(3):
        try:
            r = requests.post(url, json=payload, timeout=15)
            if r.status_code == 200:
                return True
            print(f"⚠️ TG код {r.status_code}: {r.text[:100]}")
        except Exception as e:
            print(f"⚠️ TG err {i+1}: {e}")
        time.sleep(3)
    return False

def trim_for_caption(text, limit=1024):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    pos = max(cut.rfind('\n'), cut.rfind('. '), cut.rfind(' '))
    if pos > limit * 0.5:
        cut = cut[:pos]
    return cut.rstrip() + '…'

def send_to_telegram(title, text, link, media_urls=None, conn=None, norm_text=None):
    title_clean = clean_title(title)
    if not title_clean and text:
        title_clean = first_sentence_title(text)
    translated_title = translate_to_russian(title_clean)
    cleaned_text = re.sub(r'\n+', '\n', (text or '')).strip()

    ai_analysis = analyze_with_ai(translated_title, cleaned_text)

    if ai_analysis == "SKIP":
        print(f"🗑️ SKIP: {translated_title[:50]}")
        if conn and norm_text:
            mark_as_sent(conn, norm_text)
        return

    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        caption = f"<b>{translated_title}</b>"

    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    low = (translated_title + " " + caption).lower()
    for w in IGNORE_KEYWORDS:
        if w in low:
            if conn and norm_text:
                mark_as_sent(conn, norm_text)
            return

    if media_urls:
        media_urls = media_urls[:3]
        cap = trim_for_caption(caption, 1024)
        if len(media_urls) == 1:
            m = media_urls[0]
            if m.endswith('.mp4') or 'video' in m:
                url = f"https://api.telegram.org/bot{TOKEN}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": m, "caption": cap, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": m, "caption": cap, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            tg_post(url, payload)
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if x.endswith('.mp4') else "photo", "media": x} for x in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            tg_post(url, payload)
            # отдельным сообщением полный текст, если не влез
            if len(caption) > 1024:
                tg_post(
                    f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    {"chat_id": CHAT_ID, "text": caption[:4000], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                )
    else:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = {
            "chat_id": CHAT_ID,
            "text": caption[:4000],
            "parse_mode": "HTML",
            "message_thread_id": MESSAGE_THREAD_ID,
            "disable_web_page_preview": True
        }
        tg_post(url, payload)

    if conn and norm_text:
        mark_as_sent(conn, norm_text)

# --- TELEGRAM КАНАЛЫ ---
def parse_telegram_channels(conn):
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for channel in TG_CHANNELS:
        url = f"https://t.me/s/{channel}"
        try:
            r = requests.get(url, headers=headers, timeout=15)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, 'html.parser')
            messages = soup.find_all('div', class_='tgme_widget_message_wrap')[-4:]
            for msg in messages:
                # фильтр по времени поста
                time_tag = msg.find('time')
                if time_tag and time_tag.get('datetime'):
                    try:
                        post_dt = datetime.datetime.fromisoformat(time_tag['datetime'].replace('Z', '+00:00'))
                        age_min = (now_utc - post_dt).total_seconds() / 60
                        if age_min > TG_MAX_AGE_MIN:
                            continue
                    except Exception:
                        pass

                text_elem = msg.find('div', class_='tgme_widget_message_text')
                if not text_elem:
                    continue
                text = text_elem.get_text(separator='\n', strip=True)
                if len(text) < 50:
                    continue

                media_urls = []
                photo_elem = msg.find('a', class_='tgme_widget_message_photo_wrap')
                if photo_elem and 'style' in photo_elem.attrs:
                    m = re.search(r"url\('(.*?)'\)", photo_elem['style'])
                    if m:
                        media_urls.append(m.group(1))

                post_id = msg.get('data-post', '')
                link = f"https://t.me/{post_id}" if post_id else url
                norm = normalize_text(text)

                if not is_sent(conn, norm):
                    title = first_sentence_title(text)
                    send_to_telegram(title, text, link, media_urls, conn, norm)
                    time.sleep(20)
        except Exception as e:
            print(f"Ошибка TG {channel}: {e}")

# --- RSS ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
                clean_link = entry.link.split('?')[0]

                if hasattr(entry, 'published_parsed') and entry.published_parsed:
                    news_time = calendar.timegm(entry.published_parsed)
                    if time.time() - news_time > RSS_MAX_AGE_H * 3600:
                        continue

                full_text = None
                media_urls = []
                if 'media_content' in entry:
                    for m in entry.media_content:
                        if m.get('url'):
                            media_urls.append(m['url'])
                if 'enclosures' in entry:
                    for e in entry.enclosures:
                        if e.get('href') and (e.get('type', '').startswith('image') or e.get('type', '').startswith('video')):
                            media_urls.append(e['href'])

                try:
                    downloaded = trafilatura.fetch_url(clean_link)
                    if downloaded:
                        full_text = trafilatura.extract(downloaded)
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og = soup.find('meta', property='og:image')
                            if og and og.get('content'):
                                media_urls.append(og['content'])
                except Exception:
                    pass

                if not full_text:
                    if hasattr(entry, 'summary'):
                        full_text = BeautifulSoup(entry.summary, 'html.parser').get_text()
                    elif hasattr(entry, 'description'):
                        full_text = BeautifulSoup(entry.description, 'html.parser').get_text()

                norm = normalize_text((title or '') + ' ' + (full_text or '')[:200])

                if not is_sent(conn, norm):
                    send_to_telegram(title, full_text, clean_link, media_urls, conn, norm)
                    time.sleep(20)
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Новостной бот запущен (исправленная версия)...")
    while True:
        parse_rss(conn)
        parse_telegram_channels(conn)
        time.sleep(180)

app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
