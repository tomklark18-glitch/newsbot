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

# Ключи ИИ
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_API_KEY_2 = os.environ.get("GROQ_API_KEY_2", "")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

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

# --- ФУНКЦИЯ ОЧИСТКИ HTML (на случай, если ИИ выдаст маркдаун) ---
def format_ai_response(text):
    if not text: return ""
    # Заменяем маркдаун на HTML теги Telegram
    text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text) # **жирный** -> <b>жирный</b>
    text = re.sub(r'\*(.*?)\*', r'<i>\1</i>', text)     # *курсив* -> <i>курсив</i>
    # Убираем лишние пробелы в начале и в конце
    return text.strip()

# --- СИСТЕМА ВОДОПАДА ИИ (Fallback) ---
def analyze_with_ai(text):
    if not text: 
        return None

    # НОВЫЙ ПРОМПТ С ЖЕСТКОЙ HTML-СТРУКТУРОЙ
    prompt = f"""Ты профессиональный трейдер и аналитик.
Проанализируй текст ниже. Если текст на английском языке, ПЕРЕВЕДИ его и сделай выжимку.
Пиши итоговый ответ СТРОГО НА РУССКОМ ЯЗЫКЕ, используя только HTML-теги для Telegram.

Строго придерживайся этой структуры (без лишних приветствий):
<b>📌 Главное:</b>
<blockquote>{text[:300]}</blockquote>

<b>🔍 Детали и цифры:</b>
• [Суть 1]
• [Суть 2]

<b>📊 Тональность:</b> [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
<b>🐹 Хомяки:</b> <i>[1 предложение, как отреагирует толпа]</i>

ПРАВИЛА:
1. Если текст обрезан, используй то, что есть. 
2. Если это просто список имен или кодов – напиши "Внесены технические изменения".
3. Не используй Markdown (звездочки), только HTML теги <b>, <i>, <blockquote>.
4. Оригинальный текст: {text[:1500]}"""

    # 1. Пробуем все доступные ключи GROQ по очереди
    groq_keys = [k for k in [GROQ_API_KEY, GROQ_API_KEY_2] if k]
    for i, key in enumerate(groq_keys):
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": f"Bearer {key.strip()}", "Content-Type": "application/json"}
            payload = {
                "model": "llama-3.3-70b-versatile",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 350
            }
            response = requests.post(url, headers=headers, json=payload, timeout=15)
            if response.status_code == 200:
                return format_ai_response(response.json()['choices'][0]['message']['content'])
            else:
                print(f"⚠️ Groq ключ #{i+1} недоступен (Статус: {response.status_code}). Пробую следующий...", flush=True)
        except Exception as e:
            print(f"⚠️ Ошибка Groq ключ #{i+1}: {e}. Пробую следующий...", flush=True)

    # 2. Пробуем OPENROUTER
    if OPENROUTER_API_KEY:
        try:
            url = "https://openrouter.ai/api/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY.strip()}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://t.me/", 
                "X-Title": "News Bot"
            }
            payload = {
                "model": "meta-llama/llama-3.1-8b-instruct:free",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 350
            }
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                return format_ai_response(response.json()['choices'][0]['message']['content'])
            else:
                print(f"⚠️ OpenRouter недоступен (Статус: {response.status_code}). Переключаюсь на Gemini...", flush=True)
        except Exception as e:
            print(f"⚠️ Ошибка OpenRouter: {e}. Переключаюсь на Gemini...", flush=True)

    # 3. Пробуем GEMINI
    if GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_API_KEY}"
            headers = {"Content-Type": "application/json"}
            payload = {"contents": [{"parts": [{"text": prompt}]}]}
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                result = response.json()
                return format_ai_response(result['candidates'][0]['content']['parts'][0]['text'])
            else:
                print(f"⚠️ Gemini недоступен (Статус: {response.status_code})", flush=True)
        except Exception as e:
            print(f"⚠️ Ошибка Gemini: {e}", flush=True)

    print("❌ Все нейросети исчерпали лимиты или вернули ошибку.", flush=True)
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
    text = re.sub(r'\[\.*\?\]', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    
    # ЕСЛИ ТЕКСТА НЕТ - БЕРЕМ ЗАГОЛОВОК (чтобы ИИ точно ответил)
    text_for_ai = text if text and len(text) > 50 else title
    cleaned_text = clean_raw_text(text_for_ai)
    
    ai_analysis = analyze_with_ai(cleaned_text)
    
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        caption = f"<b>{translated_title}</b>\n\n<i>Не удалось сгенерировать выжимку. Нажмите на источник для прочтения.</i>"
        
    if link: caption += f"\n\n<a href='{link}'>Источник</a>"
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            return
            
    # ОТПРАВКА МЕДИА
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
            except Exception as e: print(f"Ошибка медиа: {e}", flush=True)
            return
        else:
            url = f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup"
            media = [{"type": "video" if m.endswith('.mp4') else "photo", "media": m} for m in media_urls]
            payload = {"chat_id": CHAT_ID, "media": media, "message_thread_id": MESSAGE_THREAD_ID}
            try:
                requests.post(url, json=payload)
                url_msg = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
                # Ограничиваем текст для альбома (макс 1024 символа)
                payload_msg = {"chat_id": CHAT_ID, "text": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
                requests.post(url_msg, json=payload_msg)
            except Exception as e: print(f"Ошибка альбома: {e}", flush=True)
            return
            
    # ОТПРАВКА ТЕКСТА (если нет картинок)
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка текста: {e}", flush=True)

def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
                full_text = None
                media_urls = []

                # Сначала берем описание из RSS на случай, если парсер не справится
                if 'summary' in entry:
                    full_text = entry.summary
                elif 'description' in entry:
                    full_text = entry.description

                if 'media_content' in entry:
                    for m in entry.media_content:
                        if m.get('url'): media_urls.append(m['url'])
                if 'enclosures' in entry:
                    for e in entry.enclosures:
                        if e.get('href') and (e.get('type', '').startswith('image') or e.get('type', '').startswith('video')):
                            media_urls.append(e['href'])

                # Пытаемся спарсить полный текст (перезапишет summary, если получится)
                try:
                    downloaded = trafilatura.fetch_url(entry.link)
                    if downloaded:
                        extracted_text = trafilatura.extract(downloaded)
                        if extracted_text and len(extracted_text) > 100:
                            full_text = extracted_text
                            
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'):
                                media_urls.append(og_img['content'])
                except: 
                    pass

                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    print(f"📰 Найдена новость: {title[:40]}... Отправляю в ИИ.", flush=True)
                    send_to_telegram(title, full_text, entry.link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(10) # Пауза, чтобы не забанили в ТГ
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}", flush=True)

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Переводим и анализируем...", flush=True)
    while True:
        parse_rss(conn)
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
