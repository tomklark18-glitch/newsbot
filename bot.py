import feedparser
import requests
import sqlite3
import time
import os
import threading
import re
import hashlib
import calendar
from flask import Flask
from bs4 import BeautifulSoup
import trafilatura

# --- НАСТРОЙКИ ---
TOKEN = os.environ.get("TOKEN", "ТВОЙ_ТОКЕН_СЮДА")
CHAT_ID = os.environ.get("CHAT_ID", "-1002451168148")
MESSAGE_THREAD_ID = int(os.environ.get("MESSAGE_THREAD_ID", 36))

# --- СБОР ВСЕХ КЛЮЧЕЙ (ПУЛ) ---
# Функция для сбора ключей: ищет основной и ключи с окончанием _2, _3 и т.д.
def get_keys(base_name):
    keys = []
    for suffix in ["", "_2", "_3", "_4"]:
        key = os.environ.get(f"{base_name}{suffix}", "")
        if key and len(key.strip()) > 5: # Проверка, что ключ не пустой
            keys.append(key.strip())
    return keys

GROQ_KEYS = get_keys("GROQ_API_KEY")
OPENROUTER_KEYS = get_keys("OPENROUTER_API_KEY")
GEMINI_KEYS = get_keys("GEMINI_API_KEY")
MISTRAL_KEYS = get_keys("MISTRAL_API_KEY")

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

# --- НАДЕЖНЫЙ ПЕРЕВОДЧИК ЗАГОЛОВКОВ ---
def translate_to_russian(text):
    if not text: return ""
    if any('\u0400' <= char <= '\u04FF' for char in text): return text
    
    try:
        url = "https://translate.googleapis.com/translate_a/single"
        params = {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t", "q": text}
        response = requests.get(url, params=params, timeout=5)
        if response.status_code == 200:
            result = response.json()
            return "".join([sentence[0] for sentence in result[0]]).strip()
    except Exception as e:
        print(f"⚠️ Ошибка перевода: {e}")
    return text

# --- СИСТЕМА ВОДОПАДА ИИ (МУЛЬТИ-КЛЮЧИ) ---
def analyze_with_ai(title, text):
    if not text or len(text) < 50:
        return None

    prompt = f"""Ты профессиональный трейдер и аналитик. Твоя задача — сделать краткую выжимку новости.
ОБЯЗАТЕЛЬНОЕ УСЛОВИЕ: Твой ответ должен быть ИСКЛЮЧИТЕЛЬНО НА РУССКОМ ЯЗЫКЕ. 
Если исходный текст на английском — ПРОЧИТАЙ, ПЕРЕВЕДИ про себя и напиши выжимку. НЕ пиши полный перевод текста.

ОБЯЗАТЕЛЬНО соблюдай этот формат, не пропускай ни одного пункта:
• <b>Главное:</b> [суть одним предложением]
• <i>Детали:</i> [цифры, факты, имена]

📊 Тональность: [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
🐹 Хомяки (Розница): [Конкретика! Что делают розничные инвесторы: покупают или продают? На что реагируют? Какой конкретно актив/сектор затрагивается?]

ПРАВИЛА:
1. Если это список имен или технических кодов — напиши "<i>Внесены технические изменения</i>" и НЕ перечисляй их.
2. Никаких приветствий, вводных слов. Только суть.
3. Заголовок новости: {title}
4. Текст новости: {text[:1500]}"""

    # 1. ПЕРЕБИРАЕМ ВСЕ КЛЮЧИ GROQ
    groq_models = ["openai/gpt-oss-120b", "llama3-70b-8192", "mixtral-8x7b-32768"]
    for key in GROQ_KEYS:
        for model in groq_models:
            try:
                url = "https://api.groq.com/openai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 800}
                response = requests.post(url, headers=headers, json=payload, timeout=15)
                if response.status_code == 200:
                    print("✅ Ответила Groq")
                    return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
            except: pass
            time.sleep(1)

    # 2. ПЕРЕБИРАЕМ ВСЕ КЛЮЧИ OPENROUTER
    or_models = ["meta-llama/llama-3.3-70b-instruct:free", "google/gemma-2-9b-it:free", "mistralai/mistral-7b-instruct:free"]
    for key in OPENROUTER_KEYS:
        for model in or_models:
            try:
                url = "https://openrouter.ai/api/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "HTTP-Referer": "https://t.me/", "X-Title": "News Bot"}
                payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 800}
                response = requests.post(url, headers=headers, json=payload, timeout=20)
                if response.status_code == 200:
                    print("✅ Ответил OpenRouter")
                    return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
            except: pass
            time.sleep(1)

    # 3. ПЕРЕБИРАЕМ ВСЕ КЛЮЧИ GEMINI
    gemini_models = ["gemini-2.0-flash", "gemini-1.5-flash"]
    for key in GEMINI_KEYS:
        for model in gemini_models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                headers = {"Content-Type": "application/json"}
                payload = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"maxOutputTokens": 1000}}
                response = requests.post(url, headers=headers, json=payload, timeout=20)
                if response.status_code == 200:
                    print("✅ Ответил Gemini")
                    return clean_ai_output(response.json()['candidates'][0]['content']['parts'][0]['text'].strip())
            except: pass
            time.sleep(1)

    # 4. ПЕРЕБИРАЕМ ВСЕ КЛЮЧИ MISTRAL
    mistral_models = ["open-mistral-7b", "open-mixtral-8x7b", "mistral-small-latest"]
    for key in MISTRAL_KEYS:
        for model in mistral_models:
            try:
                url = "https://api.mistral.ai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 800}
                response = requests.post(url, headers=headers, json=payload, timeout=20)
                if response.status_code == 200:
                    print("✅ Ответил Mistral")
                    return clean_ai_output(response.json()['choices'][0]['message']['content'].strip())
            except: pass
            time.sleep(1)

    print("❌ Все ключи всех нейросетей исчерпали лимиты.")
    return None

def clean_ai_output(text):
    if not text: return text
    en_chars = len(re.findall(r'[a-zA-Z]', text))
    ru_chars = len(re.findall(r'[а-яА-Я]', text))
    if en_chars > ru_chars and en_chars > 50:
        return translate_to_russian(text)
    return text

def clean_raw_text(text):
    if not text: return ""
    text = re.sub(r'\[\.*\?\]', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def send_to_telegram(title, text, link, media_urls=None):
    translated_title = translate_to_russian(title)
    cleaned_text = clean_raw_text(text)
    
    ai_analysis = analyze_with_ai(title, cleaned_text)
    
    if ai_analysis:
        caption = f"<b>{translated_title}</b>\n\n{ai_analysis}"
    else:
        caption = f"<b>{translated_title}</b>\n\n<i>Не удалось сгенерировать выжимку (все ИИ на лимитах). Нажмите на источник для прочтения.</i>"
        
    if link: caption += f"\n\n<a href='{link}'>Источник</a>"
    
    for word in IGNORE_KEYWORDS:
        if word in translated_title.lower() or word in caption.lower():
            return
            
    # ОТПРАВКА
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
    payload = {"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "message_thread_id": MESSAGE_THREAD_ID, "disable_web_page_preview": True}
    try: requests.post(url, json=payload)
    except Exception as e: print(f"Ошибка текста: {e}")

def parse_rss(conn):
    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:5]:
                
                title = entry.title
                clean_link = entry.link.split('?')[0]

                if hasattr(entry, 'published_parsed') and entry.published_parsed:
                    news_time = calendar.timegm(entry.published_parsed)
                    if time.time() - news_time > 43200: # 12 часов
                        continue 

                full_text = None
                media_urls = []

                if 'media_content' in entry:
                    for m in entry.media_content:
                        if m.get('url'): media_urls.append(m['url'])
                if 'enclosures' in entry:
                    for e in entry.enclosures:
                        if e.get('href') and (e.get('type', '').startswith('image') or e.get('type', '').startswith('video')):
                            media_urls.append(e['href'])

                try:
                    downloaded = trafilatura.fetch_url(clean_link)
                    if downloaded:
                        full_text = trafilatura.extract(downloaded)
                        if not media_urls:
                            soup = BeautifulSoup(downloaded, 'html.parser')
                            og_img = soup.find('meta', property='og:image')
                            if og_img and og_img.get('content'):
                                media_urls.append(og_img['content'])
                except: pass

                if not full_text:
                    if hasattr(entry, 'summary'):
                        full_text = BeautifulSoup(entry.summary, 'html.parser').get_text()
                    elif hasattr(entry, 'description'):
                        full_text = BeautifulSoup(entry.description, 'html.parser').get_text()

                t_hash = get_hash(title)

                if not is_sent(conn, t_hash):
                    send_to_telegram(title, full_text, clean_link, media_urls)
                    mark_as_sent(conn, t_hash)
                    time.sleep(15) 
        except Exception as e:
            print(f"Ошибка RSS {feed_url}: {e}")

def bot_loop():
    conn = setup_db()
    print("Бот запущен! Работаем на полную мощность...")
    while True:
        parse_rss(conn)
        time.sleep(600)

app = Flask(__name__)

@app.route('/')
def home(): return "Bot is alive!"

if __name__ == "__main__":
    t = threading.Thread(target=bot_loop)
    t.daemon = True
    t.start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
