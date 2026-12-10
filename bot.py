# --- СИСТЕМА ВОДОПАДА ИИ (Fallback) ---
def analyze_with_ai(text):
    if not text or len(text) < 50:
        return None

    prompt = f"""Ты профессиональный трейдер. Проанализируй текст ниже. 
Если текст на английском языке, ПЕРЕВЕДИ его и сделай выжимку. 
Пиши итоговый ответ СТРОГО НА РУССКОМ ЯЗЫКЕ.

Строго придерживайся формата:
• [Суть 1 - самое важное]
• [Суть 2 - цифры/детали]

📊 Тональность: [🚀 Позитив / 📉 Негатив / ⚖️ Нейтрально]
🐹 Хомяки: [1 предложение, как отреагирует толпа]

ПРАВИЛА:
1. Если это список имен, облигаций или технических кодов – напиши "• Внесены технические изменения / Опубликован документ" и НЕ перечисляй их.
2. Никаких приветствий, вводных слов и длинных цитат. Только суть.
3. Текст новости (обрезан до 1500 символов): {text[:1500]}"""

    # Собираем все доступные ключи Groq в список
    groq_keys = []
    if os.environ.get("GROQ_API_KEY"):
        groq_keys.append(os.environ.get("GROQ_API_KEY"))
    if os.environ.get("GROQ_API_KEY_2"):
        groq_keys.append(os.environ.get("GROQ_API_KEY_2"))

    # 1. Пробуем все доступные ключи GROQ по очереди
    for i, key in enumerate(groq_keys):
        if key and key.startswith("gsk_"):
            try:
                url = "https://api.groq.com/openai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {key.strip()}", "Content-Type": "application/json"}
                payload = {
                    "model": "llama-3.3-70b-versatile",
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                    "max_tokens": 300
                }
                response = requests.post(url, headers=headers, json=payload, timeout=15)
                if response.status_code == 200:
                    return response.json()['choices'][0]['message']['content'].strip()
                else:
                    print(f"⚠️ Groq ключ #{i+1} недоступен (Статус: {response.status_code}). Пробую следующий...")
            except Exception as e:
                print(f"⚠️ Ошибка Groq ключ #{i+1}: {e}. Пробую следующий...")

    # 2. Пробуем OPENROUTER (если все ключи Groq исчерпаны)
    if OPENROUTER_API_KEY and OPENROUTER_API_KEY.startswith("sk-or-v1-"):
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
                "max_tokens": 300
            }
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                return response.json()['choices'][0]['message']['content'].strip()
            else:
                print(f"⚠️ OpenRouter недоступен (Статус: {response.status_code}). Переключаюсь на Gemini...")
        except Exception as e:
            print(f"⚠️ Ошибка OpenRouter: {e}. Переключаюсь на Gemini...")

    # 3. Пробуем GEMINI
    if GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_API_KEY}"
            headers = {"Content-Type": "application/json"}
            payload = {"contents": [{"parts": [{"text": prompt}]}]}
            response = requests.post(url, headers=headers, json=payload, timeout=20)
            if response.status_code == 200:
                result = response.json()
                return result['candidates'][0]['content']['parts'][0]['text'].strip()
            else:
                print(f"⚠️ Gemini недоступен (Статус: {response.status_code})")
        except Exception as e:
            print(f"⚠️ Ошибка Gemini: {e}")

    # Если все ИИ упали
    print("❌ Все нейросети и ключи исчерпали лимиты или вернули ошибку.")
    return None
