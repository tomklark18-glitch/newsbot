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
    "https://www.federalreserve.gov/feeds/press_all.xml",
    "https://home.treasury.gov/rss/press.xml",
    "https://www.bls.gov/feed/bls_latest.rss",
    "https://moxie.foxnews.com/google-publisher/politics.xml"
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
def analyze_with_ai(title, text):
    content_to_analyze = text if (text and len(text.strip()) > 15) else title
    if not content_to_analyze:
        return None, "Пустой текст новости"

    api_key = GEMINI_API_KEY.strip()
    if not api_key or not api_key.startswith("AIza"):
        return None, "Не указан ключ GEMINI_API_KEY в настройках Render"

    url = (
        "https://googleapis.com"
        "gemini-2.5-flash:generateContent?key=" + api_key
    )
    headers = {"Content-Type": "application/json"}
    
    prompt = f"""Ты профессиональный трейдер. Проанализируй новость ниже.
Если текст на английском языке, ПЕРЕВЕДИ его и сделай выжимку.
Пиши итоговый ответ СТРОГО НА РУССКОМ ЯЗЫКЕ.

Строго придерживайся формата:
• [Суть 1 - самое важное]
• [Суть 2 - цифры/детали или вывод]

📊 Тональность: [📈 Позитив / 📉 Негатив / ➖ Нейтрально]
🐹 Хомяки: [1 предложение, как отреагирует толпа]

ПРАВИЛА:
1. Если это список имен, облигаций или технических кодов — напиши "• Внесены технические изменения / Опубликован документ" и НЕ перечисляй их.
2. Если есть только короткий заголовок без подробностей — сделай краткий трейдерский вывод по заголовку.
3. Никаких приветствий и вводных слов. Не используй звездочки (**) и HTML-теги.

Заголовок: {title}
Текст: {content_to_analyze[:15000]}"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 400
        }
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=25)
        if response.status_code == 429:
            time.sleep(10)
            return None, "Превышена частота запросов (429)"
        if response.status_code != 200:
            err_msg = response.text[:120]
            print(f"Ошибка Gemini {response.status_code}: {err_msg}")
            return None, f"Ошибка API ({response.status_code})"
            
        result = response.json()
        candidates = result.get('candidates', [])
        if candidates and 'content' in candidates[0]:
            parts = candidates[0]['content'].get('parts', [])
            if parts:
                ai_text = parts[0].get('text', '').strip()
                if ai_text:
                    return ai_text, None
        return None, "Пустой ответ от модели"
    except Exception as e:
        print(f"Ошибка соединения с Gemini: {e}")
        return None, "Сбой соединения с API"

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

    # Проверяем стоп-слова ДО запроса к ИИ
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in cleaned_text[:500].lower():
            return

    ai_analysis, error_reason = analyze_with_ai(title, cleaned_text)
    safe_title = html.escape(translated_title)
    
    if ai_analysis:
        safe_analysis = html.escape(ai_analysis)
        caption = f"<b>{safe_title}</b>\n\n{safe_analysis}"
    else:
        caption = f"<b>{safe_title}</b>\n\n<i>Не удалось сгенерировать выжимку ({html.escape(str(error_reason))}). Нажмите на источник для прочтения.</i>"

    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    tg_base = f"https://telegram.org{TOKEN.strip()}"

    if media_urls:
        media_urls = media_urls[:3]
        if len(media_urls) == 1:
            media_url = media_urls[0]
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"{tg_base}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"{tg_base}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            try:
                requests.post(url, json=payload, timeout=15)
            except Exception as e:
                print(f"Ошибка медиа: {e}")
            return
        else:
            url = f"{tg_base}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            try:
                requests.post(url, json=payload, timeout=15)
                url_msg = f"{tg_base}/sendMessage"
                payload_msg = {"chat_id": CHAT_ID, "text": caption[:4096], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg, timeout=15)
            except Exception as e:
                print(f"Ошибка альбома: {e}")
            return

    url = f"{tg_base}/sendMessage"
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
                title = entry.get('title', 'Без заголовка')
                link = entry.get('link', '')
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
                if link:
                    try:
                        downloaded = trafilatura.fetch_url(link)
                        if downloaded:
                            full_text = trafilatura.extract(downloaded)
                            if not media_urls:
                                soup = BeautifulSoup(downloaded, 'html.parser')
                                og_img = soup.find('meta', property='og:image')
                                if og_img and og_img.get('content'):
                                    media_urls.append(og_img['content'])
                    except:
                        pass

                # 2. Если сайт не пустил парсер, берём описание из самого RSS
                if not full_text:
                    raw_rss = ""
                    if 'content' in entry and entry.content:
                        raw_rss = entry.content[0].get('value', '')
                    if not raw_rss:
                        raw_rss = entry.get('summary', '') or entry.get('description', '')
                    if raw_rss:
                        soup = BeautifulSoup(raw_rss, 'html.parser')
                        full_text = soup.get_text(separator=' ', strip=True)
                
                text_to_hash = f"{title}_{full_text[:100]}" if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, link, media_urls)
                    mark_as_sent(conn, t_hash)
