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
        return None # Если текста нет, ИИ не вызываем

    if not GROQ_API_KEY or not GROQ_API_KEY.startswith("gsk_"):
        return "⚠️ Ошибка: Ключ API не настроен."

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {GROQ_API_KEY.strip()}", "Content-Type": "application/json"}
    
    # Строгий промпт, чтобы ИИ не писал отсебятину
    prompt = f"""Ты профессиональный трейдер и новостной аналитик. 
Проанализируй текст ниже и выдай ответ СТРОГО по следующему шаблону (без своих вводных слов):

• [Факт 1 - самое важное]
• [Факт 2 - цифры или детали]

📊 Тональность: [выбери ровно одно: 📈 Позитив / 📉 Негатив / ➖ Нейтрально]
🐹 Реакция хомяков: [одно короткое предложение, как отреагирует толпа]

Текст новости:
{text[:3000]}"""
    
    payload = {
        "model": "openai/gpt-oss-120b",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 500 # Увеличили лимит, чтобы не обрывалось
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        response.raise_for_status()
        result = response.json()
        ai_text = result['choices'][0]['message']['content'].strip()
        
        # Если ИИ вернул пустоту
        if not ai_text:
            return None
        return ai_text
        
    except Exception as e:
        print(f"Ошибка ИИ Groq: {e}")
        return None # В случае ошибки возвращаем None, чтобы сработал запасной вариант

def translate_to_russian(text):
    if not text: return ""
    try:
        if any('\u0400' <= char <= '\u04FF' for char in text): return text
        try: return GoogleTranslator(source='auto', target='ru').translate(text)
        except: return MyMemoryTranslator(source='en-US', target='ru-RU').translate(text)
    except: return text

def clean_raw_text(text):
    if not text: return ""
    text = re.sub(r'Quote post from.*?\n', '', text, flags=re.DOTALL)
    text = re.sub(r'\|.*?\|', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)
    translated_text = translate_to_russian(cleaned_text)
    
    # Запускаем ИИ
    ai_analysis = analyze_with_ai(translated_text)
    
    # Защита от пустых сообщений
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        # Если ИИ не смог, отправляем хотя бы первые 2 предложения оригинала
        sentences = re.split(r'(?<=[.!?]) +', translated_text)
        fallback_text = " ".join(sentences[:2]) + "..." if sentences else "Подробности по ссылке."
        caption = f"<b>{translated_title}</b>\n\n{fallback_text}"

    if link: caption += f"\n\n<a href='{link}'>Источник</a>"

    # Фильтр стоп-слов
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            return

    # Отправка медиа или текста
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

def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
                full_text = None
                try:
                    downloaded = trafilatura.fetch_url(entry.link)
                    if downloaded: full_text = trafilatura.extract(downloaded)
                except: pass
                
                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    media_urls = []
                    if 'media_content' in entry:
                        for m in entry.media_content:
                            if m.get('url'): media_urls.append(m['url'])
                    
                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(6)
        except Exception as e:
            print(f"Ошибка RSS: {e}")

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
            
            t_hash = get_hash(text)
            if is_sent(conn, t_hash): continue

            title = text[:60].replace('\n', ' ') + "..."
            media_urls = []
            for photo in msg.find_all('a', class_='tgme_widget_message_photo_wrap'):
                match = re.search(r'url\((.*?)\)', photo.get('style', ''))
                if match: media_urls.append(match.group(1).strip('\'"'))

            send_to_telegram(title, text, f"https://t.me/{data_post}", media_urls)
            mark_as_sent(conn, t_hash)
            time.sleep(6)
    except Exception as e:
        print(f"Ошибка ТГ: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Анализируем новости по строгому шаблону...")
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
