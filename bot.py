import feedparser
import requests
import sqlite3
import time
from deep_translator import GoogleTranslator
import trafilatura
import threading
import os
from flask import Flask

# --- НАСТРОЙКИ ---
# Теперь токен и ID берутся из настроек Render (Environment Variables)
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# --- ОФИЦИАЛЬНЫЕ RSS-ЛЕНТЫ ---
RSS_FEEDS = [
    "https://www.whitehouse.gov/news/feed/",
    "https://trumpstruth.org/feed",
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "https://minfin.gov.ru/rss_news?mod=news&lim=50",
    "https://www.interfax.ru/rss.asp",
    "http://itar-tass.com/rss/v2.xml"
]

# Стоп-слова (чтобы не присылать новости про монеты и спорт)
IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

# --- БАЗА ДАННЫХ ---
def setup_db():
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS news (link TEXT PRIMARY KEY)''')
    conn.commit()
    return conn

def is_sent(conn, link):
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM news WHERE link = ?', (link,))
    return cursor.fetchone() is not None

def mark_as_sent(conn, link):
    cursor = conn.cursor()
    cursor.execute('INSERT INTO news (link) VALUES (?)', (link,))
    conn.commit()

# --- ПЕРЕВОД И ТЕКСТ ---
def translate_to_russian(text):
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text):
            return text
        return GoogleTranslator(source='auto', target='ru').translate(text)
    except Exception:
        return text

def extract_full_text(url):
    try:
        downloaded = trafilatura.fetch_url(url)
        return trafilatura.extract(downloaded) if downloaded else None
    except Exception as e:
        print(f"Ошибка текста: {e}")
        return None

# --- ОТПРАВКА В ТЕЛЕГРАМ ---
def send_to_telegram(title, link):
    translated_title = translate_to_russian(title)
    
    # Проверка на стоп-слова
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower():
            return

    full_text = extract_full_text(link)
    if full_text:
        translated_text = translate_to_russian(full_text[:3000]) 
        message = f"<b>{translated_title}</b>\n\n{translated_text}\n\n<a href='{link}'>Источник</a>"
    else:
        message = f"<b>{translated_title}</b>\n\n<a href='{link}'>Читать далее...</a>"

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "message_thread_id": MESSAGE_THREAD_ID,
        "disable_web_page_preview": True
    }
    try:
        requests.post(url, json=payload).raise_for_status()
    except Exception as e:
        print(f"Ошибка отправки: {e}")

# --- ЛОГИКА БОТА ---
def bot_loop():
    conn = setup_db()
    print("Бот запущен! Проверяю новости...")
    while True:
        for feed_url in RSS_FEEDS:
            try:
                feed = feedparser.parse(feed_url)
                for entry in feed.entries[:5]:
                    link = entry.link
                    title = entry.title
                    if not is_sent(conn, link):
                        send_to_telegram(title, link)
                        mark_as_sent(conn, link)
                        print(f"Отправлено: {title}")
                        time.sleep(5)
            except Exception as e:
                print(f"Ошибка парсинга: {e}")
        time.sleep(60)

# --- ВЕБ-СЕРВЕР (Чтобы Render дал бесплатный тариф) ---
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is alive!"

if __name__ == "__main__":
    # Запускаем бота в фоновом потоке
    bot_thread = threading.Thread(target=bot_loop)
    bot_thread.daemon = True
    bot_thread.start()

    # Запускаем веб-сервер
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
