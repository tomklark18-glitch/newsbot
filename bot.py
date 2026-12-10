import feedparser
import requests
import sqlite3
import time
from deep_translator import GoogleTranslator
import trafilatura

# --- НАСТРОЙКИ ---
# ВСТАВЬ СЮДА СВОЙ НОВЫЙ ТОКЕН (от BotFather)
TOKEN = "9047834006:AAHpI3e9j0MuNC4Xd_5Jf82kQgTjIzn_QiI"

# ID твоей группы и темы "Новости"
CHAT_ID = "-1002451168148"
MESSAGE_THREAD_ID = 36

# --- ОФИЦИАЛЬНЫЕ RSS-ЛЕНТЫ (ТОЛЬКО ТРЕЙДИНГ И ЭКОНОМИКА) ---
RSS_FEEDS = [
    "https://www.whitehouse.gov/news/feed/",          # Белый дом
    "https://trumpstruth.org/feed",                   # Трамп
    "http://kremlin.ru/events/all/feed",              # Кремль
    "http://government.ru/all/rss/",                  # Правительство РФ
    "http://www.cbr.ru/rss/RssPress",                 # Банк России
    "https://minfin.gov.ru/rss_news?mod=news&lim=50", # Минфин РФ
    "https://www.interfax.ru/rss.asp",                # Интерфакс
    "http://itar-tass.com/rss/v2.xml"                 # ТАСС
]

# Стоп-слова (чтобы не присылать новости про монеты и спорт)
IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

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

def translate_to_russian(text):
    try:
        # Если текст уже на русском, не переводим
        if any('\u0400' <= char <= '\u04FF' for char in text):
            return text
        translated = GoogleTranslator(source='auto', target='ru').translate(text)
        return translated
    except Exception:
        return text

def extract_full_text(url):
    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return None
        text = trafilatura.extract(downloaded)
        return text
    except Exception as e:
        print(f"Ошибка извлечения текста: {e}")
        return None

def send_to_telegram(title, link):
    translated_title = translate_to_russian(title)
    
    # Проверяем на стоп-слова (фигурное катание и т.д.)
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower():
            print(f"Пропущено (стоп-слово): {translated_title}")
            return

    full_text = extract_full_text(link)
    
    if full_text:
        # Обрезаем текст, чтобы не превысить лимиты Telegram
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
        "disable_web_page_preview": True # Отключаем превью ссылок
    }
    try:
        response = requests.post(url, json=payload)
        response.raise_for_status()
    except Exception as e:
        print(f"Ошибка отправки в ТГ: {e}")

def main():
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
                print(f"Ошибка парсинга {feed_url}: {e}")
        time.sleep(60)

if __name__ == "__main__":
    main()
