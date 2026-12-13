"""Compare translation variants on real published articles. Prints only."""
import ast
import os
import re
import time
import html
import math
import requests
import trafilatura
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from groq import Groq

KEY = os.environ["GROQ_API_KEY"]
QWEN = "qwen/qwen3.8-27b"
GPT = "openai/gpt-oss-120b"

SAMPLES = [
    "https://www.ukrinform.net/rubric-ato/4194832-russian-strike-on-kherson-chp-plant-leaves-around-26000-residents-without-heating.html",
    "https://www.bbc.com/news/articles/cwj0538ngd21o",
    "https://www.aljazeera.com/news/2026/12/12/pregnant-woman-and-husband-among-five-killed-in-israeli-attacks-on-gaza",
]

# Baseline: the bot's own analyze(), taken from news_bot.py as it is now
src = open("news_bot.py", encoding="utf-8").read()
ns = {"re": re, "time": time, "html": html, "math": math, "requests": requests,
      "trafilatura": trafilatura, "Counter": Counter, "datetime": datetime,
      "timedelta": timedelta, "timezone": timezone, "ZoneInfo": ZoneInfo}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef):
        exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
    elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        name = node.targets[0].id
        if name.isupper() and name not in {"GROQ_KEY", "TG_TOKEN", "TG_CHAT_ID", "NEWS_KEY", "MY_CHAT_ID",
                                           "TEST_MODE", "TARGET_CHAT_ID", "TEST_BLOCK", "BLOCK"}:
            try:
                exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
            except Exception:
                pass
now = datetime.now(timezone.utc)
ns.update(now_utc=now, today_str=now.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y"),
          client=Groq(api_key=KEY), log=lambda m: print("   [bot]", m))


def page_meta(url):
    r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0"})
    def meta(prop):
        m = (re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)', r.text)
             or re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']', r.text))
        return html.unescape(m.group(1)) if m else ""
    return meta("og:title"), meta("og:description")


def chat(model, prompt, temperature, extra=None):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature, "max_completion_tokens": 3000}
    body.update(extra or {})
    r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                      headers={"Authorization": f"Bearer {KEY}"}, json=body, timeout=120)
    h = r.headers
    print(f"   [limits {model}] req left/day {h.get('x-ratelimit-remaining-requests')}/{h.get('x-ratelimit-limit-requests')}"
          f", tokens left/min {h.get('x-ratelimit-remaining-tokens')}/{h.get('x-ratelimit-limit-tokens')}")
    data = r.json()
    if "choices" not in data:
        return f"(error: {str(data)[:300]})"
    text = data["choices"][0]["message"].get("content") or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def prompt_v2(title, material, source, date_str, place_hint, long_text):
    size = ("7-9 содержательных предложений" if long_text else "5-6 содержательных предложений")
    limit = "2200" if long_text else "1200"
    return f"""Ты опытный выпускающий редактор русскоязычного новостного издания. По материалам англоязычной статьи напиши новость на русском языке. Это не перевод, а новость, которую с самого начала писал носитель русского языка: естественный порядок слов, живые русские обороты, никаких калек с английского.

Заголовок статьи: {title}
{material}
Источник: {source}
Дата публикации: {date_str}

Правила русского языка, за которыми особенно следи:
- Управление и падежи. Лишить ЧЕГО (лишил тепла, а не «лишил теплом»), оставить БЕЗ ЧЕГО (оставил без света), обвинить В ЧЁМ, благодаря и согласно ЧЕМУ, по окончании и по прибытии ЧЕГО. Каждое словосочетание проверь отдельно.
- Числа пиши по-русски: «около 26 тысяч жителей», «более 1,5 млрд долларов», а не «26 000 жителей» и не «$1.5 billion».
- Не калькируй английский: вместо «был атакован» пиши «атаковали», вместо «является» и «осуществляет» простые глаголы, без цепочек родительных падежей.
- Общепринятые русские названия и сокращения: ТЭЦ, ГЭС, ООН, НАТО, Сенат США, Минобороны.
- {place_hint}

Формат ответа строго такой, три блока через пустую строку:

Заголовок: короткий и точный, как в качественном русскоязычном издании, без кавычек

Суть: {date_str}. Затем {size} по фактам из материала: кто, что, где, когда, цифры, последствия. Не домысливай.

Прогноз: 2-3 конкретных предложения о последствиях, логически связанных с фактами.

Весь ответ не длиннее {limit} символов. Никаких звёздочек и разметки. Тире не использовать: вместо него запятая или двоеточие. Перед ответом перечитай текст и исправь каждую грамматическую ошибку."""


def editor_prompt(text):
    return f"""Ты корректор и литературный редактор русскоязычного новостного издания. Ниже текст новости, написанный по-русски по материалам английской статьи. Исправь в нём все ошибки: падежи и управление (например, «лишил теплом» нужно исправить на «оставил без тепла» или «лишил тепла»), согласование, кальки с английского, неестественный порядок слов, канцелярит, пунктуацию. Числа оформляй по-русски («26 тысяч»).

Не меняй факты, цифры, имена, даты и смысл. Сохрани структуру: первая строка заголовок, затем абзац «Суть:», затем абзац «Прогноз:». Тире не используй. Верни только исправленный текст без пояснений.

Текст:
{text}"""


for url in SAMPLES:
    title, desc = page_meta(url)
    print("\n" + "=" * 100)
    print("СТАТЬЯ:", title)
    print("URL:", url)
    full = ns["fetch_article_text"](url, title)
    date_str = ns["today_str"]
    georgia = ns["georgia_context"](f"{title} {desc} {full or ''}")
    place_hint = ns["PLACE_RULE"]

    print("\n--- A. КАК СЕЙЧАС (gpt-oss-120b, код бота) ---")
    res = ns["analyze"](title, desc, "source", None, url)
    a_text = f"{res[0]}\n\n{res[1]}" if res else "(не удалось)"
    print(a_text)

    material = f"Полный текст статьи:\n{full}" if full else f"Описание: {desc}"
    p2 = prompt_v2(title, material, "source", date_str, place_hint, bool(full))
    print("\n--- B. НОВЫЙ ПРОМПТ (gpt-oss-120b) ---")
    print(chat(GPT, p2, 0.4))
    print("\n--- C. НОВЫЙ ПРОМПТ (qwen3.8-27b) ---")
    print(chat(QWEN, p2, 0.4, {"reasoning_format": "hidden"}))
    print("\n--- D. ТЕКСТ A + РЕДАКТОР (gpt-oss-120b) ---")
    print(chat(GPT, editor_prompt(a_text), 0.2))
    print("\n--- E. ТЕКСТ A + РЕДАКТОР (qwen3.8-27b) ---")
    print(chat(QWEN, editor_prompt(a_text), 0.2, {"reasoning_format": "hidden"}))
    time.sleep(20)
