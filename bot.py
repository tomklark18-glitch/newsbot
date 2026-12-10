import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
import html
from deep_translator import GoogleTranslator, MyMemoryTranslator
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "ТВОЙ_КЛЮЧ_GEMINI")

# --- ИСТОЧНИКИ ---
RSS_FEEDS = [
    # Россия
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "http://itar-tass.com/rss/v2.xml",
    
    # США (Макроэкономика)
    "https://www.federalreserve.gov/feeds/press_all.xml", # ФРС
    "https://home.treasury.gov/rss/press.xml",            # Минфин США
    "https://www.bls.gov/feed/bls_latest.rss",            # BLS (инфляция, занятость)
    "https://moxie.foxnews.com/google-publisher/politics.xml" # Fox News
]

IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# --- БАЗА ДАННЫХ ---
def setup_db():
    conn = sqlite3.connect('news.db', check_same_thread=False)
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
    cursor.execute('INSERT OR IGNORE INTO news (text_hash) VALUES (?)', (text_hash,))
    conn.commit()

# --- ИИ АНАЛИЗ (Google Gemini 2.5 Flash) ---
def analyze_with_ai(text):
    if not text or len(text) < 40:
        return None

    if not GEMINI_API_KEY or not GEMINI_API_KEY.startswith("AIza"):
        return "⚠️ Ошибка: Ключ Gemini API не настроен."

    url = f"https://googleapis.com{GEMINI_API_KEY.strip()}"
    headers = {"Content-Type": "application/json"}
    
    prompt = f"""Ты профессиональный трейдер. Проанализируй текст ниже.
Если текст на английском языке, ПЕРЕВЕДИ его и сделай выжимку.
Пиши итоговый ответ СТРОГО НА РУССКОМ ЯЗЫКЕ.

Строго придерживайся формата:
• [Суть 1 - самое важное]
• [Суть 2 - цифры/детали]

📊 Тональность: [📈 Позитив / 📉 Негатив / ➖ Нейтрально]
🐹 Хомяки: [1 предложение, как отреагирует толпа]

ПРАВИЛА:
1. Если это список имен, облигаций или технических кодов — напиши "• Внесены технические изменения / Опубликован документ" и НЕ перечисляй их.
2. Никаких приветствий, вводных слов и длинных цитат. Только суть.
3. Не используй звездочки (**) и HTML-теги в ответе.
4. Текст новости: {text[:15000]}"""

    payload = {
        "contents": [
            {
                "parts": [{"text": prompt}]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 400
        }
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=25)
        if response.status_code == 429:
            print("Сработал лимит запросов Gemini (429). Пауза 10 сек...")
            time.sleep(10)
            return None
        response.raise_for_status()
        result = response.json()
        
        candidates = result.get('candidates', [])
        if candidates and 'content' in candidates[0]:
            parts = candidates[0]['content'].get('parts', [])
            if parts:
                ai_text = parts[0].get('text', '').strip()
                return ai_text if ai_text else None
        return None
    except Exception as e:
        print(f"Ошибка ИИ Gemini: {e}")
        return None

def translate_to_russian(text):
    if not text:
        return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text):
            return text
        try:
            return GoogleTranslator(source='auto', target='ru').translate(text)
        except:
            return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except:
        return text

def clean_raw_text(text):
    if not text:
        return ""
    text = re.sub(r'\|.*?\|', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)

    # Проверяем стоп-слова ДО вызова ИИ, чтобы не тратить запросы впустую
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in cleaned_text[:500].lower():
            return

    ai_analysis = analyze_with_ai(cleaned_text)
    safe_title = html.escape(translated_title)
    
    if ai_analysis:
        safe_analysis = html.escape(ai_analysis)
        caption = f"<b>{safe_title}</b>\n\n{safe_analysis}"
    else:
        caption = f"<b>{safe_title}</b>\n\n<i>Не удалось сгенерировать выжимку. Нажмите на источник для прочтения.</i>"

    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    # ОТПРАВКА
    if media_urls:
        media_urls = media_urls[:3]
        if len(media_urls) == 1:
            media_url = media_urls[0]
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"https://telegram.org{TOKEN}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"https://telegram.org{TOKEN}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            try:
                requests.post(url, json=payload, timeout=15)
            except Exception as e:
                print(f"Ошибка медиа: {e}")
            return
        else:
            url = f"https://telegram.org{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            try:
                requests.post(url, json=payload, timeout=15)
                url_msg = f"https://telegram.org{TOKEN}/sendMessage"
                payload_msg = {"chat_id": CHAT_ID, "text": caption[:4096], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg, timeout=15)
            except Exception as e:
                print(f"Ошибка альбома: {e}")
            return

    url = f"https://telegram.org{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption[:4096], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try:
        requests.post(url, json=payload, timeout=15)
    except Exception as e:
        print(f"Ошибка текста: {e}")

def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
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

                # 1. Скачиваем полную статью по ссылке
                try:
                    downloaded = trafilatura.fetch_url(entry.link)
                    if downloaded:
                        full_text = trafilatura.extract(downloaded)
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'):
                                media_urls.append(og_img['content'])
                except:
                    pass

                # 2. Если сайт заблокировал парсер, берем текст из самого RSS
                if not full_text:
                    raw_rss = ""
                    if 'content' in entry and entry.content:
                        raw_rss = entry.content[0].get('value', '')
                    if not raw_rss:
                        raw_rss = entry.get('summary', '') or entry.get('description', '')
                    if raw_rss:
                        soup = BeautifulSoup(raw_rss, 'html.parser')
                        full_text = soup.get_text(separator=' ', strip=True)
                
                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(5)
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Переводим и анализируем через Gemini...")
    while True:
        parse_rss(conn)
        time.sleep(120)

app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
