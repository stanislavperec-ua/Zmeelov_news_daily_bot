"""Round 2: native-Russian prompt v3, Qwen vs gpt-oss, plus a Qwen editor pass."""
import os
import re
import time
import html
import requests
import trafilatura

KEY = os.environ["GROQ_API_KEY"]
QWEN = "qwen/qwen3.8-27b"
GPT = "openai/gpt-oss-120b"
DATE = "13.12.2026"

SAMPLES = [
    ("https://www.ukrinform.net/rubric-ato/4194832-russian-strike-on-kherson-chp-plant-leaves-around-26000-residents-without-heating.html", "Ukrinform"),
    ("https://www.bbc.com/news/articles/cwj0538ngd21o", "BBC News"),
    ("https://www.aljazeera.com/news/2026/12/12/pregnant-woman-and-husband-among-five-killed-in-israeli-attacks-on-gaza", "Al Jazeera"),
    ("https://www.ukrinform.net/rubric-ato/4194758-zelensky-says-russia-fired-over-80-missiles-1700-drones-and-nearly-1500-aerial-bombs-at-ukraine-in-one-week.html", "Ukrinform"),
    ("https://www.cnbc.com/2026/12/12/data-breaches-hit-european-budget-airlines-including-ryanair-wizz-air.html", "CNBC"),
]

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def fetch(url):
    r = requests.get(url, timeout=15, headers={"User-Agent": UA})
    m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']*)', r.text)
    d = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']*)', r.text)
    text = trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
    return html.unescape(m.group(1)) if m else "", html.unescape(d.group(1)) if d else "", text[:3000]


def prompt_v3(title, desc, full, source):
    material = f"Текст статьи:\n{full}" if full else f"Описание статьи: {desc}"
    n = len(full or desc)
    if n < 1200:
        size = "от 3 до 4 предложений"
    elif n < 2200:
        size = "от 4 до 6 предложений"
    else:
        size = "от 6 до 8 предложений"
    return f"""Ты опытный редактор русскоязычного новостного издания. По материалам англоязычной статьи напиши новость на русском языке так, как её с самого начала написал бы носитель языка: естественный порядок слов, живые русские обороты, никаких калек с английского.

Заголовок статьи: {title}
{material}
Источник: {source}

Главное правило: только факты из статьи. Ничего не добавляй от себя: ни мер помощи, ни сроков, ни последствий, ни оценок, которых в статье нет. Если фактов мало, пиши коротко.

Типичные ошибки, которых не должно быть (слева неправильно, справа правильно):
- «лишил теплом» → «оставил без тепла» или «лишил тепла»
- «экстренная кесарева сечение» → «экстренное кесарево сечение»
- «в зоне техногенного ЧС» → «техногенная ЧС» (ЧС женского рода)
- «искусственная чрезвычайная ситуация» (man-made emergency) → «чрезвычайная ситуация техногенного характера»
- «погибли среди девяти погибших» → «оказались среди девяти погибших»
- «палатный вариант законопроекта» → «вариант Палаты представителей»
- «дрон сбил человека» → «удар дрона убил человека»
- «26 000 жителей», «двадцати шести тысяч» → «около 26 тысяч жителей»
- «был атакован», «является», «осуществляет» → простые активные глаголы
Перед ответом перечитай каждое предложение и проверь падежи, род и управление глаголов.

Ответ строго из трёх частей через пустую строку, без слова «Заголовок»:

Короткий точный заголовок, как в качественном русскоязычном издании, без кавычек

Суть: {DATE}. Затем {size} по фактам статьи: кто, что, где, когда, цифры.

Прогноз: 1-2 предложения о реалистичных последствиях, прямо вытекающих из фактов. Без фантазий.

Никаких звёздочек и разметки. Тире не используй: вместо него запятая или двоеточие."""


def editor(text):
    return f"""Ты корректор русскоязычного новостного издания. Исправь в тексте ниже грамматические ошибки (падежи, род, согласование, управление глаголов), кальки с английского и неестественные обороты. Не меняй факты, цифры, имена и структуру: первая строка заголовок, затем «Суть:», затем «Прогноз:». Тире не используй. Верни только исправленный текст.

{text}"""


def chat(model, prompt, temperature):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature, "max_completion_tokens": 1000 if model == QWEN else 3000}
    if model == QWEN:
        body["reasoning_effort"] = "none"
    r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                      headers={"Authorization": f"Bearer {KEY}"}, json=body, timeout=120)
    data = r.json()
    if "choices" not in data:
        return f"(error: {str(data)[:300]})"
    c = data["choices"][0]
    text = re.sub(r"<think>.*?</think>", "", c["message"].get("content") or "", flags=re.S).strip()
    u = data.get("usage", {})
    return f"{text}\n   [{model}: finish={c.get('finish_reason')}, out_tokens={u.get('completion_tokens')}, chars={len(text)}]"


for url, source in SAMPLES:
    title, desc, full = fetch(url)
    print("\n" + "=" * 100)
    print(f"СТАТЬЯ: {title}\n   (текст источника: {len(full)} знаков)")
    p = prompt_v3(title, desc, full, source)
    print("\n--- F. QWEN, ПРОМПТ v3 ---")
    f_text = chat(QWEN, p, 0.3)
    print(f_text)
    print("\n--- H. GPT-OSS, ПРОМПТ v3 ---")
    print(chat(GPT, p, 0.3))
    time.sleep(62)
    print("\n--- G. F + ВЫЧИТКА QWEN ---")
    print(chat(QWEN, editor(f_text.split("\n   [")[0]), 0.1))
    time.sleep(62)
