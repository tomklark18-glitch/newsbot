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
from urllib.parse import urljoin

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# Ключи ИИ (принудительно убираем пробелы и кавычки по краям)
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip().strip('"').strip("'")
GROQ_API_KEY_2 = os.environ.get("GROQ_API_KEY_2", "").strip().strip('"').strip("'")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip().strip('"').strip("'")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")

# --- ИСТОЧНИКИ ---
RSS_FEEDS = [
    "http://kremlin.ru/events/all/feed",
    "http://government.ru/all/rss/",
    "http://www.cbr.ru/rss/RssPress",
    "http://itar-tass.com/rss/v2.xml",
    "https://www.federalreserve.gov/feeds/press_all.xml",
    "https://home.treasury.gov/rss/press.xml",
    "https://www.bls.gov/feed/bls_latest.rss",
    "https://moxie.foxnews.com/google-publisher/politics.xml"
]

IGNORE_KEYWORDS = ["фигурное", "монет", "коньках", "спорт"]

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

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

# --- ФОРМАТИРОВАНИЕ ТЕКСТА ---
def format_ai_response(text):
    if not text: return ""
    text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text) 
    text = re.sub(r'\*(.*?)\*', r'<i>\1</i>', text)     
    return text.strip()

# --- СИСТЕМА ВОДОПАДА ИИ ---
def analyze_with_ai(text):
    if not text: return None

    prompt = f"""Ты профессиональный трейдер и аналитик.
Проанализируй текст ниже. Если текст на английском языке, ПЕРЕВЕДИ его и сделай выжимку.
Пиши итоговый ответ СТРОГО НА РУССКОМ ЯЗЫКЕ, используя только HTML-теги.

Строго придерживайся этой структуры:
<b>📌 Главное:</b>
<blockquote>{text[:250]}...</blockquote>

<b>🔍 Детали:</b>
• [Пункт 1]
• [Пункт 2]

<b>📊 Тональность:</b> [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
<b>🐹 Хомяки:</b> <i>[1 предложение, как отреагирует толпа]</i>

ПРАВИЛА:
1. Никаких приветствий.
2. Не используй звездочки (Markdown), только теги <b>, <i>, <blockquote>.
3. Оригинальный текст: {text[:1500]}"""

    # 1. Пробуем GROQ (Модель Llama-3-8b - самая стабильная)
    groq_keys = [k for k in [GROQ_API_KEY, GROQ_API_KEY_2] if k]
    for i, key in enumerate(groq_keys):
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            payload = {
                "model": "llama3-8b-8192", 
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": 400
            }
            response = requests.post(url, headers=headers, json=payload, timeout=15)
            if response.status_code == 200:
                print("✅ Успешный ответ от Groq!", flush=True)
                return format_ai_response(response.json()['choices'][0]['message']['content'])
            else:
                print(f"⚠️ Ошибка Groq #{i+1}: {response.status_code}. Ответ сервера: {response.text}", flush=True)
        except Exception as e:
            print(f"⚠️ Исключение Groq #{i+1}: {e}", flush=True)

    # 2. Пробуем OPENROUTER (Модель Llama-3 8B)
    if OPENROUTER_API_KEY:
        try:
            url = "https://openrouter.ai/api/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://t.me/", 
                "X-Title": "News Bot"
            }
            payload = {
                "model": "meta-llama/llama-3-8b-instruct:free",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": 400
            }
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                print("✅ Успешный ответ от OpenRouter!", flush=True)
                return format_ai_response(response.json()['choices'][0]['message']['content'])
            else:
                print(f"⚠️ Ошибка OpenRouter: {response.status_code}. Ответ сервера: {response.text}", flush=True)
        except Exception as e:
            print(f"⚠️ Исключение OpenRouter: {e}", flush=True)

    # 3. Пробуем GEMINI (Модель 1.5 Flash)
    if GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_API_KEY}"
            headers = {"Content-Type": "application/json"}
            payload = {"contents": [{"parts": [{"text": prompt}]}]}
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                print("✅ Успешный ответ от Gemini!", flush=True)
                result = response.json()
                return format_ai_response(result['candidates'][0]['content']['parts'][0]['text'])
            else:
                print(f"⚠️ Ошибка Gemini: {response.status_code}. Ответ сервера: {response.text}", flush=True)
        except Exception as e:
            print(f"⚠️ Исключение Gemini: {e}", flush=True)

    print("❌ Все нейросети вернули ошибку.", flush=True)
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

# --- ПАРСИНГ СТРАНИЦЫ (Текст + Картинки) ---
def get_article_data(url):
    full_text = None
    image_url = None
    
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.encoding = response.apparent_encoding
        
        full_text = trafilatura.extract(response.text)
        
        soup = BeautifulSoup(response.text, 'html.parser')
        
        og_img = soup.find('meta', property='og:image') or soup.find('meta', attrs={'name': 'og:image'})
        if og_img and og_img.get('content'):
            image_url = og_img['content']
        else:
            img_tag = soup.find('img')
            if img_tag and img_tag.get('src'):
                image_url = img_tag['src']
                if image_url.startswith('/'):
                    image_url = urljoin(url, image_url)
                    
        if not full_text:
            paragraphs = soup.find_all('p')
            text_blocks = [p.get_text().strip() for p in paragraphs if len(p.get_text().strip()) > 30]
            if text_blocks:
                full_text = "\n".join(text_blocks)
                
    except Exception as e:
        print(f"Ошибка парсинга сайта {url}: {e}", flush=True)
        
    return full_text, image_url

def send_to_telegram(title, text, link, image_url=None):
    translated_title = translate_to_russian(title)
    
    # ЕСЛИ ТЕКСТА НЕТ, БЕРЕМ ЗАГОЛОВОК (чтобы ИИ не выдавал ошибку)
    text_for_ai = text if text and len(text) > 50 else title
    cleaned_text = clean_raw_text(text_for_ai)
    
    print(f"🤖 Отправляю в ИИ: {translated_title[:30]}...", flush=True)
    ai_analysis = analyze_with_ai(cleaned_text)
    
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        caption = f"<b>{translated_title}</b>\n\n<i>Не удалось сгенерировать выжимку (ИИ вернул ошибку).</i>"
        
    if link: caption += f"\n\n<a href='{link}'>Источник</a>"
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower():
            return
            
    # --- ОТПРАВКА ---
    if image_url:
        payload = {"chat_id": CHAT_ID, "photo": image_url, "caption": caption[:1024], "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID}
        url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
        try: 
            requests.post(url, json=payload, timeout=10)
            print(f"✅ Отправлено с картинкой.", flush=True)
        except Exception as e: 
            print(f"Ошибка фото: {e}", flush=True)
    else:
        payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": False}
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        try: 
            requests.post(url, json=payload, timeout=10)
            print(f"✅ Отправлено текстом.", flush=True)
        except Exception as e: 
            print(f"Ошибка текста: {e}", flush=True)

def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:2]:
                title = entry.title
                link = entry.link
                
                full_text, image_url = get_article_data(link)
                
                if not full_text:
                    if 'summary' in entry: full_text = entry.summary
                    elif 'description' in entry: full_text = entry.description
                
                if not image_url:
                    if 'media_content' in entry and len(entry.media_content) > 0:
                        image_url = entry.media_content[0].get('url')
                    elif 'enclosures' in entry and len(entry.enclosures) > 0:
                        image_url = entry.enclosures[0].get('href')

                text_to_hash = full_text if full_text else title
                t_hash = get_hash(text_to_hash)

                if not is_sent(conn, t_hash):
                    print(f"📰 Найдена новость: {title[:40]}...", flush=True)
                    send_to_telegram(title, full_text, link, image_url)
                    mark_as_sent(conn, t_hash)
                    time.sleep(5)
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
