import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
import calendar
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# --- СБОР ВСЕХ КЛЮЧЕЙ (ПУЛ) ---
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

# --- ИСТОЧНИКИ RSS ---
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

# --- ИСТОЧНИКИ TELEGRAM (ники каналов без @) ---
TG_CHANNELS = [
    "dimsmirnov175",
    "bankrollo",
    "PresidentDonaldTrumpRU",
    "biznes_financi_ekonomika",
    "markettwits"
]

IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# --- БАЗА ДАННЫХ ---
def setup_db():
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS news (text_hash TEXT PRIMARY KEY)''')
    conn.commit()
    return conn

def get_hash(text):
    clean_text = re.sub(r'\s+', ' ', text).strip()[:300]
    return hashlib.md5(clean_text.encode('utf-8')).hexdigest()

def is_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE text_hash = ?', (text_hash,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (text_hash) VALUES (?)', (text_hash,))
    conn.commit()

# --- ОЧИСТКА ЗАГОЛОВКА ---
def clean_title(title):
    if not title:
        return ""
    t = str(title)
    # убираем хештеги
    t = re.sub(r'#\w+', ' ', t)
    # убираем типичные служебные маркеры и звёздочки
    t = re.sub(r'[\*•·|—–]', ' ', t)
    # убираем обрыв многоточия
    t = re.sub(r'\.{2,}|…', ' ', t)
    # убираем лишние пробелы
    t = re.sub(r'\s+', ' ', t).strip()
    # ограничиваем длину аккуратно по границе слова
    if len(t) > 140:
        t = t[:140].rsplit(' ', 1)[0].rstrip(',;:-') + '…'
    return t

# --- НАДЕЖНЫЙ ПЕРЕВОДЧИК ---
def translate_to_russian(text):
    if not text:
        return ""
    if any('\u0400' <= char <= '\u04FF' for char in text):
        return text
    for _ in range(2):
        try:
            url = "https://translate.googleapis.com/translate_a/single"
            params = {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t", "q": text}
            response = requests.get(url, params=params, timeout=6)
            if response.status_code == 200:
                result = response.json()
                return "".join([sentence[0] for sentence in result[0]]).strip()
        except Exception:
            time.sleep(2)
    return text

# --- СИСТЕМА ВОДОПАДА ИИ ---
def analyze_with_ai(title, text):
    if not text or len(text) < 50:
        return None

    prompt = f"""Ты профессиональный трейдер и аналитик. Твоя задача — сделать краткую выжимку новости.
ОБЯЗАТЕЛЬНОЕ УСЛОВИЕ: Твой ответ должен быть ИСКЛЮЧИТЕЛЬНО НА РУССКОМ ЯЗЫКЕ.
Если исходный текст на английском — ПРОЧИТАЙ, ПЕРЕВЕДИ про себя и напиши выжимку. НЕ пиши полный перевод текста.

ВНИМАНИЕ! ФИЛЬТР МУСОРА:
Если текст является рекламой, мемом, не содержит новостной/финансовой ценности, или является просто набором ссылок без контекста — напиши РОВНО ОДНО СЛОВО: SKIP. Ничего больше не пиши.

ОБЯЗАТЕЛЬНО соблюдай этот формат (если это НЕ мусор):
• <b>Главное:</b> [суть одним предложением]
• <i>Детали:</i> [цифры, факты, имена]

📊 Тональность: [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
🐹 Хомяки (Розница): [Конкретика! Что делают розничные инвесторы: покупают или продают? На что реагируют? Какой конкретно актив/сектор затрагивается?]

ПРАВИЛА:
1. Если это список имен или технических кодов — напиши "<i>Внесены технические изменения</i>" и НЕ перечисляй их.
2. Никаких приветствий. Только суть.
3. Заголовок новости: {title}
4. Текст новости: {text[:1500]}"""

    # 1. GROQ (актуальные модели + ретраи на 429)
    groq_models = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
    for key in GROQ_KEYS:
        for model in groq_models:
            for attempt in range(2):
                try:
                    url = "https://api.groq.com/openai/v1/chat/completions"
                    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                    payload = {
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 600
                    }
                    response = requests.post(url, headers=headers, json=payload, timeout=20)
                    if response.status_code == 200:
                        return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
                    elif response.status_code == 429:
                        print(f"⚠️ Groq 429 ({model}), пауза...")
                        time.sleep(10 * (attempt + 1))
                    else:
                        print(f"⚠️ Groq {model} код {response.status_code}")
                        break
                except Exception as e:
                    print(f"⚠️ Groq ошибка: {e}")
                    time.sleep(3)

    # 2. OPENROUTER
    or_models = [
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-2-9b-it:free",
        "mistralai/mistral-7b-instruct:free"
    ]
    for key in OPENROUTER_KEYS:
        for model in or_models:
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
                    "max_tokens": 600
                }
                response = requests.post(url, headers=headers, json=payload, timeout=25)
                if response.status_code == 200:
                    return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
            except Exception:
                pass
            time.sleep(1)

    # 3. GEMINI
    gemini_models = ["gemini-2.0-flash", "gemini-2.5-flash"]
    for key in GEMINI_KEYS:
        for model in gemini_models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                headers = {"Content-Type": "application/json"}
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": 700}
                }
                response = requests.post(url, headers=headers, json=payload, timeout=25)
                if response.status_code == 200:
                    return clean_ai_output(response.json()['candidates'][0]['content']['parts'][0]['text'].strip())
            except Exception:
                pass
            time.sleep(1)

    # 4. MISTRAL
    mistral_models = ["mistral-small-latest", "open-mistral-nemo"]
    for key in MISTRAL_KEYS:
        for model in mistral_models:
            try:
                url = "https://api.mistral.ai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                    "max_tokens": 600
                }
                response = requests.post(url, headers=headers, json=payload, timeout=25)
                if response.status_code == 200:
                    return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
            except Exception:
                pass
            time.sleep(1)

    return None

def clean_ai_output(text):
    if not text:
        return text
    if "SKIP" in text.upper() and len(text) < 15:
        return "SKIP"
    en_chars = len(re.findall(r'[a-zA-Z]', text))
    ru_chars = len(re.findall(r'[а-яА-Я]', text))
    if en_chars > ru_chars and en_chars > 50:
        return translate_to_russian(text)
    return text

def clean_raw_text(text):
    if not text:
        return ""
    text = re.sub(r'\[\.*\?\]', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

# --- ОТПРАВКА В TELEGRAM С РЕТРАЯМИ ---
def tg_post(url, payload):
    for i in range(3):
        try:
            r = requests.post(url, json=payload, timeout=15)
            if r.status_code == 200:
                return True
            print(f"⚠️ TG код {r.status_code}: {r.text[:120]}")
        except Exception as e:
            print(f"⚠️ TG ошибка {i+1}: {e}")
        time.sleep(3)
    return False

def send_to_telegram(title, text, link, media_urls=None, conn=None, t_hash=None):
    title_clean = clean_title(title)
    translated_title = translate_to_russian(title_clean)
    cleaned_text = clean_raw_text(text)

    ai_analysis = analyze_with_ai(translated_title, cleaned_text)

    if ai_analysis == "SKIP":
        print(f"🗑️ ИИ отфильтровал мусор: {translated_title[:50]}...")
        if conn and t_hash:
            mark_as_sent(conn, t_hash)
        return

    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        # Без позорной надписи: просто заголовок и ссылка
        caption = f"<b>{translated_title}</b>"

    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            if conn and t_hash:
                mark_as_sent(conn, t_hash)
            return

    # ОТПРАВКА
    if media_urls:
        media_urls = media_urls[:3]
        if len(media_urls) == 1:
            media_url = media_urls[0]
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"https://api.telegram.org/bot{TOKEN}/sendVideo"
                payload = {
                    "chat_id": CHAT_ID,
                    "video": media_url,
                    "caption": caption[:1024],
                    "parse_mode": "HTML",
                    "message_thread_id": MESSAGE_THREAD_ID
                }
            else:
                url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
                payload = {
                    "chat_id": CHAT_ID,
                    "photo": media_url,
                    "caption": caption[:1024],
                    "parse_mode": "HTML",
                    "message_thread_id": MESSAGE_THREAD_ID
                }
            tg_post(url, payload)
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            if tg_post(url, payload):
                url_msg = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                payload_msg = {
                    "chat_id": CHAT_ID,
                    "text": caption,
                    "parse_mode": "HTML",
                    "message_thread_id": MESSAGE_THREAD_ID,
                    "disable_web_page_preview": True
                }
                tg_post(url_msg, payload_msg)
    else:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = {
            "chat_id": CHAT_ID,
            "text": caption,
            "parse_mode": "HTML",
            "message_thread_id": MESSAGE_THREAD_ID,
            "disable_web_page_preview": True
        }
        tg_post(url, payload)

    if conn and t_hash:
        mark_as_sent(conn, t_hash)

# --- ПАРСИНГ TELEGRAM ---
def parse_telegram_channels(conn):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
    }
    for channel in TG_CHANNELS:
        print(f"📡 Проверяем TG-канал: {channel}...")
        url = f"https://t.me/s/{channel}"
        try:
            response = requests.get(url, headers=headers, timeout=15)
            if response.status_code != 200:
                continue

            soup = BeautifulSoup(response.text, 'html.parser')
            messages = soup.find_all('div', class_='tgme_widget_message_wrap')

            # Берем последние 3 поста
            for msg in messages[-3:]:
                text_elem = msg.find('div', class_='tgme_widget_message_text')
                if not text_elem:
                    continue
                text = text_elem.get_text(separator='\n', strip=True)
                if len(text) < 50:
                    continue

                media_urls = []
                photo_elem = msg.find('a', class_='tgme_widget_message_photo_wrap')
                if photo_elem and 'style' in photo_elem.attrs:
                    match = re.search(r"url\('(.*?)'\)", photo_elem['style'])
                    if match:
                        media_urls.append(match.group(1))

                post_id = msg.get('data-post', '')
                link = f"https://t.me/{post_id}" if post_id else url
                t_hash = get_hash(link + text[:200])

                if not is_sent(conn, t_hash):
                    title = text[:90].replace('\n', ' ')
                    send_to_telegram(title, text, link, media_urls, conn, t_hash)
                    time.sleep(30)
        except Exception as e:
            print(f"Ошибка парсинга TG {channel}: {e}")

# --- ПАРСИНГ RSS ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:3]:
                title = entry.title
                clean_link = entry.link.split('?')[0]

                if hasattr(entry, 'published_parsed') and entry.published_parsed:
                    news_time = calendar.timegm(entry.published_parsed)
                    if time.time() - news_time > 43200:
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
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'):
                                media_urls.append(og_img['content'])
                except Exception:
                    pass

                if not full_text:
                    if hasattr(entry, 'summary'):
                        full_text = BeautifulSoup(entry.summary, 'html.parser').get_text()
                    elif hasattr(entry, 'description'):
                        full_text = BeautifulSoup(entry.description, 'html.parser').get_text()

                t_hash = get_hash(clean_link + title)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, clean_link, media_urls, conn, t_hash)
                    time.sleep(30)
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Работаем на полную мощность...")
    while True:
        parse_rss(conn)
        parse_telegram_channels(conn)
        time.sleep(300)  # проверка раз в 5 минут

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
