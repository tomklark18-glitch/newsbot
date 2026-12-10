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
import google.generativeai as genai

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "ТВОЙ_КЛЮЧ_СЮДА")

# Настраиваем Gemini
if GEMINI_API_KEY != "ТВОЙ_КЛЮЧ_СЮДА":
    genai.configure(api_key=GEMINI_API_KEY)

RSS_FEEDS = [
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "https://minfin.gov.ru/rss_news?mod=news&lim=50",
    "http://itar-tass.com/rss/v2.xml"
]

TG_CHANNEL_URL = "https://t.me/s/PresidentDonaldTrumpRU"
IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# --- БАЗА ДАННЫХ ---
def setup_db():
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS news (title_hash TEXT PRIMARY KEY)''')
    conn.commit()
    return conn

def get_hash(title):
    return hashlib.md5(title.encode('utf-8')).hexdigest()

def is_sent(conn, title_hash):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE title_hash = ?', (title_hash,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, title_hash):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (title_hash) VALUES (?)', (title_hash,))
    conn.commit()

# --- ИИ GEMINI ДЛЯ ВЫЖИМКИ ---
def summarize_with_ai(text):
    if not text or len(text) < 150:
        return text 

    try:
        model = genai.GenerativeModel('gemini-1.5-flash')
        prompt = f"""Ты профессиональный финансовый и новостной редактор. 
Сделай краткую выжимку из этого текста на русском языке. 
Выдели только самые важные факты (что произошло, кто участвовал, какие цифры).
Убери весь мусор, технические данные (URL, ID), приветствия и болтовню.
Оформи ответ в виде 2-4 пунктов с эмодзи. Будь максимально кратким.
Текст: {text[:3000]}"""
        
        response = model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        print(f"Ошибка ИИ: {e}")
        # Если ИИ упал, возвращаем просто первые 3 предложения
        sentences = re.split(r'(?<=[.!?]) +', text)
        return " ".join(sentences[:3]) + "..."

def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text): return text
        try: return GoogleTranslator(source='auto', target='ru').translate(text)
        except: return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except: return text

# --- ОЧИСТКА ТЕКСТА ОТ МУСОРА ---
def clean_raw_text(text):
    if not text: return ""
    text = re.sub(r'Quote post from.*?\n', '', text, flags=re.DOTALL)
    text = re.sub(r'\|.*?\|', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

# --- ОТПРАВКА В ТЕЛЕГРАМ ---
def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)
    translated_text = translate_to_russian(cleaned_text)
    
    # Отдаем текст нейросети
    ai_summary = summarize_with_ai(translated_text)
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in ai_summary.lower():
            return

    caption = f"<b>{translated_title}</b>\n\n{ai_summary}"
    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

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

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка текста: {e}")

# --- ПАРСИНГ RSS ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
                t_hash = get_hash(title)
                if not is_sent(conn, t_hash):
                    media_urls = []
                    if 'media_content' in entry:
                        for m in entry.media_content:
                            if m.get('url'): media_urls.append(m['url'])
                    if 'enclosures' in entry:
                        for e in entry.enclosures:
                            if e.get('href'): media_urls.append(e['href'])
                    
                    full_text = None
                    try:
                        downloaded = trafilatura.fetch_url(entry.link)
                        if downloaded:
                            full_text = trafilatura.extract(downloaded)
                            if not media_urls:
                                soup = BeautifulSoup(downloaded, 'html.parser')
                                og_img = soup.find('meta', property='og:image')
                                if og_img and og_img.get('content'): media_urls.append(og_img['content'])
                    except: pass

                    if full_text:
                        send_to_telegram(title, full_text, entry.link, media_urls)
                        mark_as_sent(conn, t_hash)
                        time.sleep(4) # Пауза, чтобы Gemini обработал
        except Exception as e:
            print(f"Ошибка RSS: {e}")

# --- ПАРСИНГ ТЕЛЕГРАМ ---
def parse_telegram(conn):
    try:
        response = requests.get(TG_CHANNEL_URL, headers={'User-Agent': 'Mozilla/5.0'}, timeout=10)
        soup = BeautifulSoup(response.text, 'html.parser')
        messages = soup.find_all('div', class_='tgme_widget_message_wrap')
        
        for msg in messages:
            msg_id = msg.find('div', class_='tgme_widget_message')
            if not msg_id: continue
            data_post = msg_id.get('data-post')
            if not data_post: continue

            text_div = msg.find('div', class_='tgme_widget_message_text')
            text = text_div.get_text(separator='\n', strip=True) if text_div else ""
            
            if not text or "Quote post" in text or len(text) < 20: continue

            title = text[:60].replace('\n', ' ') + "..."
            t_hash = get_hash(title)
            if is_sent(conn, t_hash): continue

            media_urls = []
            for photo in msg.find_all('a', class_='tgme_widget_message_photo_wrap'):
                match = re.search(r'url\((.*?)\)', photo.get('style', ''))
                if match: media_urls.append(match.group(1).strip('\'"'))

            send_to_telegram(title, text, f"https://t.me/{data_post}", media_urls)
            mark_as_sent(conn, t_hash)
            time.sleep(4)
    except Exception as e:
        print(f"Ошибка ТГ: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Gemini на связи, делаю выжимки...")
    while True:
        parse_rss(conn)
        parse_telegram(conn)
        time.sleep(120)

app = Flask(__name__)

@app.route('/')
def home(): return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
