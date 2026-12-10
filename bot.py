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

# --- УМНАЯ ОЧИСТКА И СЖАТИЕ ---
def clean_and_shorten(text):
    if not text: return ""
    
    # Если в тексте есть таблица (много палок), оставляем её как есть, но оборачиваем в тег <pre>
    if text.count('|') > 4:
        # Убираем мусор, но сохраняем форматирование таблицы
        return f"<pre>{text[:1000]}</pre>"
    
    # Иначе убираем лишние переносы и оставляем 3 предложения
    text = re.sub(r'\n+', ' ', text).strip()
    sentences = re.split(r'(?<=[.!?]) +', text)
    short_text = " ".join(sentences[:3])
    
    if len(short_text) > 500:
        short_text = short_text[:497] + "..."
    return short_text

def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text): return text
        try: return GoogleTranslator(source='auto', target='ru').translate(text)
        except: return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except: return text

# --- ОТПРАВКА МЕДИА В ТЕЛЕГРАМ ---
def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    clean_text = clean_and_shorten(text)
    translated_text = translate_to_russian(clean_text)
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in translated_text.lower():
            return

    caption = f"<b>{translated_title}</b>\n\n{translated_text}"
    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    # Если есть медиа (фото или видео)
    if media_urls:
        # Ограничиваем до 3 штук, чтобы не превысить лимиты
        media_urls = media_urls[:3] 
        
        if len(media_urls) == 1:
            media_url = media_urls[0]
            # Проверяем, это видео или фото (по расширению)
            if media_url.endswith('.mp4') or 'video' in media_url:
                url = f"https://api.telegram.org/bot{TOKEN}/sendVideo"
                payload = {"chat_id": CHAT_ID, "video": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            else:
                url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
                payload = {"chat_id": CHAT_ID, "photo": media_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
            
            try: requests.post(url, json=payload)
            except Exception as e: print(f"Ошибка отправки медиа: {e}")
            return

        else:
            # Если медиа несколько, отправляем альбомом (sendMediaGroup)
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = []
            for i, m_url in enumerate(media_urls):
                if m_url.endswith('.mp4'):
                    media.append({"type": "video", "media": m_url})
                else:
                    media.append({"type": "photo", "media": m_url})
            
            payload = {
                "chat_id": CHAT_ID,
                "media": media,
                "message_thread_id": MESSAGE_THREAD_ID
            }
            try: 
                # Отправляем альбом
                r = requests.post(url, json=payload)
                # Отдельно отправляем текст (так как альбомы не поддерживают HTML-подписи)
                url_msg = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                payload_msg = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg)
            except Exception as e: print(f"Ошибка отправки альбома: {e}")
            return

    # Если медиа нет, отправляем просто текст
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка отправки текста: {e}")

# --- ПАРСИНГ RSS ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:3]:
                title = entry.title
                t_hash = get_hash(title)
                if not is_sent(conn, t_hash):
                    media_urls = []
                    
                    # Ищем картинки/видео в RSS
                    if 'media_content' in entry:
                        for m in entry.media_content:
                            if m.get('url'): media_urls.append(m['url'])
                    if 'enclosures' in entry:
                        for e in entry.enclosures:
                            if e.get('href'): media_urls.append(e['href'])
                    
                    # Ищем картинку внутри статьи
                    full_text = None
                    try:
                        downloaded = trafilatura.fetch_url(entry.link)
                        if downloaded:
                            full_text = trafilatura.extract(downloaded, include_images=True)
                            # Если картинок нет, пробуем вытащить og:image
                            if not media_urls:
                                soup = BeautifulSoup(downloaded, 'html.parser')
                                og_img = soup.find('meta', property='og:image')
                                if og_img and og_img.get('content'): media_urls.append(og_img['content'])
                    except: pass

                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(2)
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
            if not text: continue

            title = text[:40] + "..."
            t_hash = get_hash(title)
            if is_sent(conn, t_hash): continue

            media_urls = []
            
            # Ищем фото
            for photo in msg.find_all('a', class_='tgme_widget_message_photo_wrap'):
                match = re.search(r'url\((.*?)\)', photo.get('style', ''))
                if match: media_urls.append(match.group(1).strip('\'"'))
            
            # Ищем видео (пытаемся достать ссылку из тега video, хотя там часто blob)
            for video in msg.find_all('video'):
                if video.get('src') and video.get('src').startswith('http'):
                    media_urls.append(video['src'])

            send_to_telegram(title, text, f"https://t.me/{data_post}", media_urls)
            mark_as_sent(conn, t_hash)
            time.sleep(2)
    except Exception as e:
        print(f"Ошибка ТГ: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Собираю краткие новости с медиа...")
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
