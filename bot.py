import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
from deep_translator import GoogleTranslator, MyMemoryTranslator
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "ТВОЙ_КЛЮЧ_GROQ")

# --- ИСТОЧНИКИ (Российские и Американские) ---
RSS_FEEDS = [
    # Российские
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "https://minfin.gov.ru/rss_news?mod=news&lim=50",
    "http://itar-tass.com/rss/v2.xml",
    
    # Американские (будут переведены)
    "http://feeds.reuters.com/reuters/businessNews",    # Reuters Бизнес
    "https://apnews.com/hub/business?output=rss",       # AP News Бизнес
    "https://www.whitehouse.gov/news/feed/"             # Белый дом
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
    clean_text = re.sub(r'\s+', ' ', text).strip()[:200]
    return hashlib.md5(clean_text.encode('utf-8')).hexdigest()

def is_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE text_hash = ?', (text_hash,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (text_hash) VALUES (?)', (text_hash,))
    conn.commit()

# --- ИИ АНАЛИЗ (Строгий шаблон) ---
def analyze_with_ai(text):
    if not text or len(text) < 50:
        return None

    if not GROQ_API_KEY or not GROQ_API_KEY.startswith("gsk_"):
        return "⚠️ Ошибка: Ключ API не настроен."

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {GROQ_API_KEY.strip()}", "Content-Type": "application/json"}
    
    # Строгий промпт с защитой от длинных списков цифр
    prompt = f"""Ты профессиональный трейдер и новостной аналитик. 
Проанализируй текст ниже и выдай ответ СТРОГО по следующему шаблону:

• [Факт 1 - самое важное]
• [Факт 2 - цифры или детали]

📊 Тональность: [выбери ровно одно: 📈 Позитив / 📉 Негатив / ➖ Нейтрально]
🐹 Хомяки: [одно короткое предложение, как отреагирует толпа]

ВАЖНО: Если текст представляет собой просто длинный список технических номеров, кодов или облигаций, НЕ ПЕРЕЧИСЛЯЙ их. Напиши кратко: "• Внесены технические изменения в реестр/список". 

Текст новости:
{text[:3000]}"""
    
    payload = {
        "model": "llama-3.3-70b-versatile", # Самая мощная модель
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 500
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        response.raise_for_status()
        result = response.json()
        ai_text = result['choices'][0]['message']['content'].strip()
        return ai_text if ai_text else None
    except Exception as e:
        print(f"Ошибка ИИ Groq: {e}")
        return None

def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text): return text
        try: return GoogleTranslator(source='auto', target='ru').translate(text)
        except: return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except: return text

def clean_raw_text(text):
    if not text: return ""
    text = re.sub(r'\|.*?\|', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)
    translated_text = translate_to_russian(cleaned_text)
    
    ai_analysis = analyze_with_ai(translated_text)
    
    # Защита от пустых сообщений
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        sentences = re.split(r'(?<=[.!?]) +', translated_text)
        fallback_text = " ".join(sentences[:2]) + "..." if sentences else "Подробности по ссылке."
        caption = f"<b>{translated_title}</b>\n\n{fallback_text}"

    if link: caption += f"\n\n<a href='{link}'>Источник</a>"

    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            return

    # --- ОТПРАВКА С КАРТИНКАМИ ---
    if media_urls:
        media_urls = media_urls[:3] 
        if len(media_urls) == 1:
            media_url = media_urls[0]
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"https://api.telegram.org/bot{TOKEN}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            try: requests.post(url, json=payload)
            except Exception as e: print(f"Ошибка медиа: {e}")
            return
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            try: 
                requests.post(url, json=payload)
                url_msg = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                payload_msg = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg)
            except Exception as e: print(f"Ошибка альбома: {e}")
            return

    # Если картинок нет, отправляем просто текст
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка текста: {e}")

# --- ПАРСИНГ RSS И ВЫТАСКИВАНИЕ КАРТИНОК ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]: # Берем по 2 свежие новости
                title = entry.title
                full_text = None
                media_urls = []
                
                # 1. Ищем медиа в самой RSS-ленте
                if 'media_content' in entry:
                    for m in entry.media_content:
                        if m.get('url'): media_urls.append(m['url'])
                if 'enclosures' in entry:
                    for e in entry.enclosures:
                        if e.get('href') and (e.get('type', '').startswith('image') or e.get('type', '').startswith('video')):
                            media_urls.append(e['href'])

                # 2. Скачиваем страницу, чтобы вытащить текст и превью (og:image)
                try:
                    downloaded = trafilatura.fetch_url(entry.link)
                    if downloaded:
                        full_text = trafilatura.extract(downloaded)
                        # Если картинок в RSS не было, ищем превью на сайте
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'): 
                                media_urls.append(og_img['content'])
                except: pass
                
                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(6) # Пауза для ИИ
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Работают международные источники и картинки...")
    while True:
        parse_rss(conn)
        time.sleep(120) # Проверка раз в 2 минуты

app = Flask(__name__)

@app.route('/')
def home(): return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
from deep_translator import GoogleTranslator, MyMemoryTranslator
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "ТВОЙ_КЛЮЧ_GROQ")

# --- ИСТОЧНИКИ (Российские и Американские) ---
RSS_FEEDS = [
    # Российские
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "https://minfin.gov.ru/rss_news?mod=news&lim=50",
    "http://itar-tass.com/rss/v2.xml",
    
    # Американские (будут переведены)
    "http://feeds.reuters.com/reuters/businessNews",    # Reuters Бизнес
    "https://apnews.com/hub/business?output=rss",       # AP News Бизнес
    "https://www.whitehouse.gov/news/feed/"             # Белый дом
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
    clean_text = re.sub(r'\s+', ' ', text).strip()[:200]
    return hashlib.md5(clean_text.encode('utf-8')).hexdigest()

def is_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE text_hash = ?', (text_hash,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, text_hash):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (text_hash) VALUES (?)', (text_hash,))
    conn.commit()

# --- ИИ АНАЛИЗ (Строгий шаблон) ---
def analyze_with_ai(text):
    if not text or len(text) < 50:
        return None

    if not GROQ_API_KEY or not GROQ_API_KEY.startswith("gsk_"):
        return "⚠️ Ошибка: Ключ API не настроен."

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {GROQ_API_KEY.strip()}", "Content-Type": "application/json"}
    
    # Строгий промпт с защитой от длинных списков цифр
    prompt = f"""Ты профессиональный трейдер и новостной аналитик. 
Проанализируй текст ниже и выдай ответ СТРОГО по следующему шаблону:

• [Факт 1 - самое важное]
• [Факт 2 - цифры или детали]

📊 Тональность: [выбери ровно одно: 📈 Позитив / 📉 Негатив / ➖ Нейтрально]
🐹 Хомяки: [одно короткое предложение, как отреагирует толпа]

ВАЖНО: Если текст представляет собой просто длинный список технических номеров, кодов или облигаций, НЕ ПЕРЕЧИСЛЯЙ их. Напиши кратко: "• Внесены технические изменения в реестр/список". 

Текст новости:
{text[:3000]}"""
    
    payload = {
        "model": "llama-3.3-70b-versatile", # Самая мощная модель
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 500
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        response.raise_for_status()
        result = response.json()
        ai_text = result['choices'][0]['message']['content'].strip()
        return ai_text if ai_text else None
    except Exception as e:
        print(f"Ошибка ИИ Groq: {e}")
        return None

def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text): return text
        try: return GoogleTranslator(source='auto', target='ru').translate(text)
        except: return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except: return text

def clean_raw_text(text):
    if not text: return ""
    text = re.sub(r'\|.*?\|', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)
    translated_text = translate_to_russian(cleaned_text)
    
    ai_analysis = analyze_with_ai(translated_text)
    
    # Защита от пустых сообщений
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        sentences = re.split(r'(?<=[.!?]) +', translated_text)
        fallback_text = " ".join(sentences[:2]) + "..." if sentences else "Подробности по ссылке."
        caption = f"<b>{translated_title}</b>\n\n{fallback_text}"

    if link: caption += f"\n\n<a href='{link}'>Источник</a>"

    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            return

    # --- ОТПРАВКА С КАРТИНКАМИ ---
    if media_urls:
        media_urls = media_urls[:3] 
        if len(media_urls) == 1:
            media_url = media_urls[0]
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"https://api.telegram.org/bot{TOKEN}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            try: requests.post(url, json=payload)
            except Exception as e: print(f"Ошибка медиа: {e}")
            return
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            try: 
                requests.post(url, json=payload)
                url_msg = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                payload_msg = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg)
            except Exception as e: print(f"Ошибка альбома: {e}")
            return

    # Если картинок нет, отправляем просто текст
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка текста: {e}")

# --- ПАРСИНГ RSS И ВЫТАСКИВАНИЕ КАРТИНОК ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]: # Берем по 2 свежие новости
                title = entry.title
                full_text = None
                media_urls = []
                
                # 1. Ищем медиа в самой RSS-ленте
                if 'media_content' in entry:
                    for m in entry.media_content:
                        if m.get('url'): media_urls.append(m['url'])
                if 'enclosures' in entry:
                    for e in entry.enclosures:
                        if e.get('href') and (e.get('type', '').startswith('image') or e.get('type', '').startswith('video')):
                            media_urls.append(e['href'])

                # 2. Скачиваем страницу, чтобы вытащить текст и превью (og:image)
                try:
                    downloaded = trafilatura.fetch_url(entry.link)
                    if downloaded:
                        full_text = trafilatura.extract(downloaded)
                        # Если картинок в RSS не было, ищем превью на сайте
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'): 
                                media_urls.append(og_img['content'])
                except: pass
                
                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(6) # Пауза для ИИ
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Работают международные источники и картинки...")
    while True:
        parse_rss(conn)
        time.sleep(120) # Проверка раз в 2 минуты

app = Flask(__name__)

@app.route('/')
def home(): return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
