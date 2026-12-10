import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
from deep_translator import GoogleTranslator, MyMemoryTranslator
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# RSS-ленты (оставляем официальные)
RSS_FEEDS = [
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "https://minfin.gov.ru/rss_news?mod=news&lim=50",
    "http://itar-tass.com/rss/v2.xml"
]

# Канал в ТГ, который парсим (Трамп на русском)
TG_CHANNEL_URL = "https://t.me/s/PresidentDonaldTrumpRU"

IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# --- БАЗА ДАННЫХ ---
def setup_db():
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS news (id TEXT PRIMARY KEY)''')
    conn.commit()
    return conn

def is_sent(conn, news_id):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE id = ?', (news_id,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, news_id):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (id) VALUES (?)', (news_id,))
    conn.commit()

# --- ПЕРЕВОД ---
def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text):
            return text
        try:
            return GoogleTranslator(source='auto', target='ru').translate(text)
        except:
            return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except:
        return text

# --- ОТПРАВКА В ТЕЛЕГРАМ (С ФОТО) ---
def send_to_telegram(title, text, link, image_url=None):
    translated_title = translate_to_russian(title)
    translated_text = translate_to_russian(text[:2000]) if text else ""
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in translated_text.lower():
            return

    # Формируем красивый текст
    caption = f"<b>{translated_title}</b>\n\n{translated_text}"
    if link:
        caption += f"\n\n<a href='{link}'>Источник</a>"

    # Если есть картинка, отправляем через sendPhoto, иначе через sendMessage
    if image_url and image_url.startswith('http'):
        url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
        payload = {
            "chat_id": CHAT_ID,
            "photo": image_url,
            "caption": caption[:1024], # Лимит подписи к фото
            "parse_mode": "HTML",
            "message_thread_id": MESSAGE_THREAD_ID
        }
    else:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = {
            "chat_id": CHAT_ID,
            "text": caption,
            "parse_mode": "HTML",
            "message_thread_id": MESSAGE_THREAD_ID,
            "disable_web_page_preview": False
        }

    try:
        requests.post(url, json=payload)
    except Exception as e:
        print(f"Ошибка отправки: {e}")

# --- ПАРСИНГ RSS ---
def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:3]: # Берем 3 свежие новости
                link = entry.link
                if not is_sent(conn, link):
                    title = entry.title
                    # Пытаемся найти картинку в новости
                    img = None
                    if 'media_content' in entry:
                        img = entry.media_content[0]['url']
                    elif 'links' in entry:
                        for l in entry.links:
                            if 'image' in l.get('type', ''):
                                img = l.href
                                break
                    
                    full_text = None
                    try:
                        downloaded = trafilatura.fetch_url(link)
                        if downloaded: full_text = trafilatura.extract(downloaded)
                    except: pass

                    send_to_telegram(title, full_text, link, img)
                    mark_as_sent(conn, link)
                    time.sleep(2)
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

# --- ПАРСИНГ ТЕЛЕГРАМ-КАНАЛА (ТРАМП) ---
def parse_telegram(conn):
    try:
        headers = {'User-Agent': 'Mozilla/5.0'}
        response = requests.get(TG_CHANNEL_URL, headers=headers, timeout=10)
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # Находим все посты на странице
        messages = soup.find_all('div', class_='tgme_widget_message_wrap')
        
        for msg in messages:
            # Уникальный ID поста (чтобы не дублировать)
            msg_id = msg.find('div', class_='tgme_widget_message')
            if not msg_id: continue
            data_post = msg_id.get('data-post') # например "PresidentDonaldTrumpRU/1234"
            if not data_post or is_sent(conn, data_post): continue

            # Текст
            text_div = msg.find('div', class_='tgme_widget_message_text')
            text = text_div.get_text(separator='\n', strip=True) if text_div else ""
            
            # Ссылка на пост
            link = f"https://t.me/{data_post}"
            
            # Картинка
            img = None
            photo_wrap = msg.find('a', class_='tgme_widget_message_photo_wrap')
            if photo_wrap:
                style = photo_wrap.get('style', '')
                match = re.search(r'url\((.*?)\)', style)
                if match: img = match.group(1).strip('\'"')

            # Заголовок (первые 50 символов текста)
            title = text[:50] + "..." if text else "Новость Трампа"

            send_to_telegram(title, text, link, img)
            mark_as_sent(conn, data_post)
            time.sleep(2)
            
    except Exception as e:
        print(f"Ошибка парсинга ТГ: {e}")

# --- ОСНОВНОЙ ЦИКЛ ---
def bot_loop():
    conn = setup_db()
    print("Бот запущен! Проверяю новости...")
    while True:
        parse_rss(conn)
        parse_telegram(conn)
        time.sleep(120) # Проверка раз в 2 минуты

# --- ВЕБ-СЕРВЕР ДЛЯ RENDER ---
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
