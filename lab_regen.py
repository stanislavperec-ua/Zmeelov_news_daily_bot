"""Rewrite already published articles with the bot's current pipeline.

The bot's own functions are taken from news_bot.py as it is now, so the lab
checks exactly what the channel would get. Nothing is published: the texts
go only to the Actions log, between === TEXT === and === END ===.
The sample: twelve posts of 01-13.12.2026 with the most proofreading errors.
"""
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
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from groq import Groq

SAMPLES = [
    (73, "Ukrinform", "https://www.ukrinform.net/rubric-economy/4191289-russian-strikes-leave-consumers-without-power-in-six-regions-ukrenergo.html"),
    (209, "Al Jazeera English", "https://www.aljazeera.com/news/2026/12/8/german-parties-back-unified-candidate-in-state-vote-to-block-far-right-afd"),
    (29, "BBC News", "https://www.bbc.com/news/articles/cmly52nyq0ldo"),
    (232, "Insurance Journal", "https://www.insurancejournal.com/news/west/2026/12/08/894776.htm"),
    (248, "CNBC", "https://www.cnbc.com/2026/12/09/israel-eisenkot-government-policy.html"),
    (2, "Associated Press", "https://apnews.com/article/alaska-earthquake-tsunami-warning-5c3753712fb3ece2d82b831677d5feb3"),
    (17, "CNN", "https://www.cnn.com/2026/11/30/americas/mexico-earthquake-chiapas-intl"),
    (55, "NBC News", "https://www.nbcnews.com/health/health-news/wisconsin-congenital-measles-baby-death-pregnant-mother-rcna612255"),
    (85, "ABC News", "https://abcnews.com/US/wireStory/russian-attacks-kyiv-kharkiv-killed-14-people-wednesday-138603061"),
    (7, "Ukrinform", "https://www.ukrinform.net/rubric-ato/4190213-russian-drone-strikes-ninestorey-apartment-building-in-kharkivs-saltivskyi-district.html"),
    (47, "Ukrinform", "https://www.ukrinform.net/rubric-society/4190916-prokudin-15000-people-in-kherson-regions-red-zone-face-conditions-similar-to-oleshky.html"),
    (320, "CNBC", "https://www.cnbc.com/2026/12/12/david-lisnard-cannes-mayor-france-election-le-pen.html"),
]

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

src = open("news_bot.py", encoding="utf-8").read()
ns = {"os": os, "re": re, "time": time, "html": html, "math": math, "requests": requests,
      "trafilatura": trafilatura, "Counter": Counter, "datetime": datetime,
      "timedelta": timedelta, "timezone": timezone, "ZoneInfo": ZoneInfo, "Groq": Groq,
      "parsedate_to_datetime": parsedate_to_datetime, "urlparse": urlparse}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef):
        exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
    elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        try:
            exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
        except Exception:
            pass  # names that depend on the run itself (block, last run key)
ns["TEST_MODE"] = True
ns["log"] = lambda msg: print(msg, flush=True)


def meta(page, prop):
    m = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)', page)
    return html.unescape(m.group(1)) if m else ""


for number, source, url in SAMPLES:
    print(f"\n##### POST {number} | {source} | {url}", flush=True)
    try:
        page = requests.get(url, timeout=15, headers={"User-Agent": UA}).text
    except Exception as e:
        print(f"page not loaded: {e}")
        continue
    title = meta(page, "og:title")
    description = meta(page, "og:description")
    published = meta(page, "article:published_time") or None
    print(f"EN title: {title}")
    if not title:
        continue
    ns["analyze"](title, description, source, published, url)
