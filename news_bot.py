import os
import re
import html
import math
import difflib
import time
import requests
import trafilatura
from groq import Groq
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
from collections import Counter

# ── Модель Groq. При следующей замене менять только эту строку. ──
# Актуальные модели: https://console.groq.com/docs/models
GROQ_MODEL = "openai/gpt-oss-120b"

# Сколько запасных статей запрашивать сверх нужного количества:
# если анализ одной статьи не удался, берём следующую из запаса.
RESERVE = 3

# Сколько новостей в каждом блоке про искусственный интеллект
AI_COUNT = 4

GROQ_KEY   = os.environ["GROQ_API_KEY"]
TG_TOKEN   = os.environ["TELEGRAM_TOKEN"]
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
NEWS_KEY   = os.environ["NEWS_API_KEY"]
MY_CHAT_ID = os.environ.get("MY_CHAT_ID", "")

# ── Тестовый режим: выпуск уходит в личку, состояние не трогается ──
TEST_MODE = os.environ.get("TEST_MODE", "").strip().lower() in ("1", "true", "yes")

if TEST_MODE:
    if not MY_CHAT_ID:
        print("TEST_MODE включён, но MY_CHAT_ID не задан. Останавливаюсь.")
        exit(1)
    TARGET_CHAT_ID = MY_CHAT_ID
else:
    TARGET_CHAT_ID = TG_CHAT_ID

PAUSE_BETWEEN = 3 if TEST_MODE else 60

# ── Время: всегда киевское, летнее/зимнее учитывается автоматически ──
KYIV_TZ   = ZoneInfo("Europe/Kyiv")
now_utc   = datetime.now(timezone.utc)
now_kyiv  = now_utc.astimezone(KYIV_TZ)
kyiv_hour = now_kyiv.hour

if 5 <= kyiv_hour < 10:
    BLOCK = "morning"
elif 10 <= kyiv_hour < 12:
    BLOCK = "ai_morning"
elif 12 <= kyiv_hour < 16:
    BLOCK = "midday"
elif 16 <= kyiv_hour < 19:
    BLOCK = "evening"
elif 19 <= kyiv_hour < 23:
    BLOCK = "ai_evening"
else:
    BLOCK = "morning"

# In test mode a block can be forced, to check e.g. the AI block in the morning.
# Only in test mode: a production run always takes the block from the clock.
TEST_BLOCK = os.environ.get("TEST_BLOCK", "").strip()
if TEST_MODE and TEST_BLOCK in ("morning", "ai_morning", "midday", "evening", "ai_evening"):
    BLOCK = TEST_BLOCK

print(f"UTC: {now_utc.hour}, Киев: {kyiv_hour}, блок: {BLOCK}, тест: {TEST_MODE}")

LAST_RUN_FILE = "last_run.txt"
current_run_key = f"{now_kyiv.strftime('%Y-%m-%d')}-{BLOCK}"

if not TEST_MODE:
    if os.path.exists(LAST_RUN_FILE):
        with open(LAST_RUN_FILE, "r") as f:
            last_run = f.read().strip()
        if last_run == current_run_key:
            print(f"Блок {BLOCK} уже выполнялся сегодня, пропускаю.")
            exit(0)

    with open(LAST_RUN_FILE, "w") as f:
        f.write(current_run_key)

today_str = now_kyiv.strftime("%d.%m.%Y")
date_from = (now_utc - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")

client = Groq(api_key=GROQ_KEY)

# ── Источники: сравнение по домену из URL, а не по подстроке в названии ──
TRUSTED_DOMAINS = {
    "reuters.com", "bbc.com", "bbc.co.uk", "apnews.com", "bloomberg.com",
    "theguardian.com", "nytimes.com", "washingtonpost.com", "wsj.com",
    "ft.com", "aljazeera.com", "cnn.com", "nbcnews.com", "abcnews.go.com",
    "cbsnews.com", "npr.org", "economist.com", "time.com", "newsweek.com",
    "foreignpolicy.com", "politico.com", "politico.eu", "axios.com",
    "thehill.com", "theatlantic.com", "wired.com", "techcrunch.com",
    "theverge.com", "arstechnica.com", "technologyreview.com",
    "science.org", "nature.com", "newscientist.com",
    "kyivindependent.com", "ukrinform.net", "ukrinform.ua", "pravda.com.ua",
    "freep.com", "irishtimes.com", "globalsecurity.org",
    "lemonde.fr", "spiegel.de", "elpais.com",
    "dw.com", "france24.com", "euronews.com", "cnbc.com",
    "tomshardware.com", "fortune.com", "zdnet.com", "engadget.com",
    "venturebeat.com", "cnet.com", "businessinsider.com", "theconversation.com",
}

BLOCKED_DOMAINS = {
    "naturalnews.com", "breitbart.com", "infowars.com", "dailywire.com",
    "thegatewaypundit.com", "zerohedge.com",
    "rt.com", "sputnikglobe.com", "sputniknews.com", "tass.com", "tass.ru",
    "ria.ru", "pravda.ru", "lenta.ru", "gazeta.ru", "iz.ru", "kp.ru",
    "mk.ru", "vesti.ru", "smotrim.ru", "1tv.ru", "rbc.ru",
    # пресс-релизные и биржевые мельницы, таблоиды
    "prnewswire.com", "businesswire.com", "globenewswire.com",
    "marketbeat.com", "dailymail.co.uk", "dailymail.com",
    "nypost.com", "thesun.co.uk", "mirror.co.uk", "express.co.uk",
    "dailystar.co.uk", "metro.co.uk",
    # агрегаторы: перепечатывают чужое куском, полного текста у них нет
    "biztoc.com", "msn.com", "news.google.com", "yahoo.com", "flipboard.com",
    "newsbreak.com", "smartnews.com",
    # RT mirrors outside the .ru zone
    "rt-english.com", "swentr.site", "actualidad-rt.com", "rt.rs",
    # scientific papers and preprints: not news
    "journals.plos.org", "arxiv.org", "biorxiv.org", "medrxiv.org", "ssrn.com",
}

# Пресс-релизы, публикуемые на доверенных доменах, отсекаем по адресу страницы
PR_URL_PARTS = ["/press-release", "/pressrelease", "/earnings-call", "/press_release"]

# Ленты живых обновлений. На одной такой странице десятки не связанных между
# собой новостей, поэтому в текст попадают посторонние события, а заголовок и
# фото относятся только к верхнему обновлению.
LIVE_URL_PARTS = [
    "/liveblog/", "/newsblogs/", "/live-updates/", "/live-news/",
    "/live-blog/", "/liveupdates/", "/live/", "/livecoverage/",
]

LIVE_TITLE_PARTS = [
    "live updates", "live blog", "liveblog", "breaking news live",
    "live news", "as it happened", "latest updates", "live: ",
]

BLOCKED_NAME_PARTS = ["sputnik", "tass", "ria novosti", "russia today"]

# RT publishes through mirror domains (rt-english.com got into the channel
# on 27.10.2026), so whole Russian and Belarusian zones are blocked too
BLOCKED_TLDS = (".ru", ".su", ".by")
BLOCKED_EXACT_NAMES = {"rt", "rt.com", "rt english", "rt news"}

# Not news: job ads, event calendars, scientific papers, forum posts.
# Video pages give only a caption and player text: "включите JavaScript" from
# a BBC video page got into the channel in December 2026. Nature research
# papers have /articles/s4..., Nature news stories have /articles/d4...
LISTING_URL_PARTS = ["/vacancies/", "/vacancy/", "/careers/", "/calendar/",
                     "/video/", "/videos/", "/av/", "nature.com/articles/s"]
NON_NEWS_TITLE_PREFIXES = ("show hn", "ask hn", "tell hn")

# Украинские издания читаются напрямую через RSS. Через NewsAPI их не достать:
# параметр domains на нашем плане молча возвращает ноль статей по любому
# домену, а поиска по слову Ukraine в мировой прессе не хватает, украинский
# блок оставался полупустым.
UA_FEEDS = [
    ("https://www.ukrinform.net/rss/block-lastnews", "Ukrinform"),
    # Военная рубрика: именно в ней чаще всего попадаются харьковские сюжеты
    ("https://www.ukrinform.net/rss/rubric-ato", "Ukrinform"),
    ("https://euromaidanpress.com/feed/", "Euromaidan Press"),
]

# Quality AI and tech outlets, read directly. Through NewsAPI almost every AI
# story came from second-tier sites (pymnts, digitaljournal): the trusted
# outlets rarely show up in its search results for AI topics.
AI_FEEDS = [
    ("https://www.theguardian.com/technology/artificialintelligenceai/rss", "The Guardian"),
    ("https://www.wired.com/feed/tag/ai/latest/rss", "Wired"),
    ("https://techcrunch.com/category/artificial-intelligence/feed/", "TechCrunch"),
    ("https://arstechnica.com/ai/feed/", "Ars Technica"),
    ("https://www.technologyreview.com/topic/artificial-intelligence/feed", "MIT Technology Review"),
    ("https://feeds.bbci.co.uk/news/technology/rss.xml", "BBC News"),
    ("https://spectrum.ieee.org/feeds/topic/artificial-intelligence.rss", "IEEE Spectrum"),
]

# ── Спорт и развлечения отсекаем по словам, доменам и разделам сайтов ──
EXCLUDE_KEYWORDS = [
    "wwe", "nfl", "nba", "spoiler", "wrestling", "celebrity",
    "kardashian", "taylor swift", "oscar", "grammy", "box office",
    "recipe", "horoscope", "zodiac",
    "boxing", "fight night", "match report", "premier league",
    "champions league", "world cup qualifier", "playoff", "season finale",
    "grand slam", "ufc", "mlb", "nhl", "touchdown", "league cup",
    "serie a", "la liga", "bundesliga", "transfer window", "cricket",
    "rugby", "vs.",
]

SPORT_DOMAINS = {
    "espn.com", "sports.yahoo.com", "skysports.com", "bleacherreport.com",
    "cbssports.com", "goal.com", "marca.com", "si.com",
}

SPORT_URL_PARTS = ["/sport/", "/sports/"]

SENT_URLS_FILE = "sent_urls.txt"
SENT_URLS_KEEP = 300
LOG_FILE       = "log.txt"
LOG_KEEP       = 3000


def log(msg):
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def esc(text):
    """Экранирование для parse_mode=HTML"""
    return html.escape(str(text), quote=False)


def get_domain(url):
    try:
        netloc = urlparse(url).netloc.lower()
        return netloc[4:] if netloc.startswith("www.") else netloc
    except Exception:
        return ""


def domain_in(domain, domain_set):
    return any(domain == d or domain.endswith("." + d) for d in domain_set)


def load_sent_urls():
    if not os.path.exists(SENT_URLS_FILE):
        return set()
    with open(SENT_URLS_FILE, "r") as f:
        urls = [line.strip() for line in f if line.strip()]
    log(f"Загружено {len(urls)} уже отправленных новостей")
    return set(urls)


def save_sent_url(url, sent_urls):
    sent_urls.add(url)
    if TEST_MODE:
        return
    with open(SENT_URLS_FILE, "a") as f:
        f.write(url + "\n")


def trim_log():
    """Держим в логе последние LOG_KEEP строк: файл коммитится в репозиторий
    и без обрезки растёт без предела"""
    if TEST_MODE or not os.path.exists(LOG_FILE):
        return
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        if len(lines) > LOG_KEEP:
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(lines[-LOG_KEEP:])
            print(f"log.txt обрезан: {len(lines)} -> {LOG_KEEP}")
    except Exception as e:
        print(f"Не удалось обрезать log.txt: {e}")


def trim_sent_urls():
    """Держим в файле только последние SENT_URLS_KEEP строк, с сохранением порядка"""
    if TEST_MODE or not os.path.exists(SENT_URLS_FILE):
        return
    with open(SENT_URLS_FILE, "r") as f:
        lines = [line.strip() for line in f if line.strip()]
    if len(lines) > SENT_URLS_KEEP:
        with open(SENT_URLS_FILE, "w") as f:
            f.write("\n".join(lines[-SENT_URLS_KEEP:]) + "\n")
        log(f"sent_urls.txt обрезан: {len(lines)} -> {SENT_URLS_KEEP}")


sent_urls = load_sent_urls()


# ── Story memory: catches the same event published from another outlet ──
# URLs alone are not enough: the same event comes from NPR today and AP
# tomorrow, or as a follow-up article from the same outlet under a new URL.
SENT_STORIES_FILE  = "sent_stories.txt"
STORY_MEMORY_HOURS = 96
STORY_SIMILARITY   = 0.55   # shared part vs the shorter headline
STORY_SIMILARITY_LONG = 0.4 # shared part vs the longer headline

TITLE_STOPWORDS = set("""
the a an of to in on for and or with at by from as is are was were be been being
after over into its his her their our your new says said say will would could
should can may might has have had than this that these those about amid against
between during under up down out off why how what who when where which while not
no now more most first last also just still back report reports via inside
you here should shouldn don isn use using get
one two three four five six seven eight nine ten
""".split())

NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}

# Two headlines naming different Ukrainian cities describe different events,
# even when the wording is identical: "Russian strike on Kharkiv / on Kyiv".
UA_PLACES = {
    "kharkiv", "kharkov", "kyiv", "kiev", "odesa", "odessa", "dnipro", "lviv",
    "zaporizhzhia", "kherson", "sumy", "mykolaiv", "poltava", "chernihiv",
    "donetsk", "luhansk", "kramatorsk", "sloviansk", "pokrovsk", "kupiansk",
    "izium", "khmelnytskyi", "vinnytsia", "zhytomyr", "rivne", "lutsk",
    "ternopil", "uzhhorod", "chernivtsi", "kropyvnytskyi", "cherkasy",
    "kryvyi", "nikopol", "bucha", "irpin", "bakhmut", "avdiivka",
}

_title_df = Counter()
_title_seen = set()


def title_tokens(title):
    """Meaningful words of a headline, with plural endings folded"""
    t = (title or "").lower().replace("’", "'")
    t = re.sub(r"'s\b", "", t)
    words = set()
    for w in re.sub(r"[^a-z0-9\s]", " ", t).split():
        if w in TITLE_STOPWORDS or len(w) < 3:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.add(w)
    return words


def title_numbers(title):
    """Numbers in a headline, digits and words alike: "kills two" == "kills 2" """
    t = (title or "").lower()
    found = set(re.findall(r"\b\d+\b", t))
    for word, digit in NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", t):
            found.add(digit)
    return found


# War reports share one template ("Russian forces strike X in Kharkiv region,
# killing one"), so these words say nothing about which event it is. Without
# this, different strikes days apart were merged and the Kharkiv slot went
# empty on 31.10 and 01.11.2026.
GENERIC_STORY_WORDS = title_tokens("""
russian russia ukraine ukrainian forces force strike strikes attack attacks
drone drones missile missiles shelling killing kills killed injuring injures
injured wounded region regions oblast overnight launch launches hits hit
target targets civilian civilians damage damaged people person city
settlement war
""")

# Different countries in two headlines mean different events, like different
# cities: "EU and Canada reaffirm support" is not "Germany and Japan reaffirm
# support". Russia and Ukraine are left out: they are in most war headlines.
COUNTRY_WORDS = title_tokens("""
afghanistan albania algeria argentina armenia australia austria azerbaijan
bangladesh belarus belgium bolivia bosnia brazil britain bulgaria cambodia
canada chile china colombia congo croatia cuba cyprus czech denmark ecuador
egypt england estonia ethiopia finland france germany ghana greece hungary
iceland india indonesia iran iraq ireland israel italy japan jordan
kazakhstan kenya korea kosovo kuwait latvia lebanon libya lithuania malaysia
mali mexico moldova mongolia montenegro morocco myanmar nepal netherlands
nigeria norway pakistan palestine panama peru philippines poland portugal
qatar romania rwanda saudi scotland senegal serbia singapore slovakia
slovenia somalia spain sudan sweden switzerland syria taiwan thailand tunisia
turkey turkiye uganda uruguay uzbekistan venezuela vietnam wales yemen
zimbabwe
""")


def learn_titles(titles):
    """Feed headlines into word statistics: words seen in many headlines
    (russian, attack, says) weigh less than rare ones (shamonda, alberta)"""
    for t in titles:
        key = (t or "").strip().lower()
        if key and key not in _title_seen:
            _title_seen.add(key)
            _title_df.update(title_tokens(t))


def word_weight(word):
    return math.log((len(_title_seen) + 1) / (_title_df.get(word, 0) + 1)) + 1


def different_events(title_a, title_b):
    """Headline signs of two different events: different numbers ("kills two"
    and "three injured"), different Ukrainian cities, different countries"""
    ta, tb = title_tokens(title_a), title_tokens(title_b)
    na, nb = title_numbers(title_a), title_numbers(title_b)
    if na and nb and na != nb:
        return True
    pa, pb = ta & UA_PLACES, tb & UA_PLACES
    if pa and pb and pa.isdisjoint(pb):
        return True
    ca, cb = ta & COUNTRY_WORDS, tb & COUNTRY_WORDS
    return bool(ca and cb and ca.isdisjoint(cb))


def is_same_story(title_a, title_b):
    if different_events(title_a, title_b):
        return False
    ta, tb = title_tokens(title_a), title_tokens(title_b)
    # Compare only the words that tell events apart
    ka, kb = ta - GENERIC_STORY_WORDS, tb - GENERIC_STORY_WORDS
    if len(ka) < 2 or len(kb) < 2:
        return False
    shared = ka & kb
    if len(shared) < 2:
        return False
    weight_a = sum(word_weight(w) for w in ka)
    weight_b = sum(word_weight(w) for w in kb)
    weight_shared = sum(word_weight(w) for w in shared)
    # Both conditions: a short headline is easily covered by a long one about
    # something else, so the shared part must be a real share of both
    return (weight_shared / min(weight_a, weight_b) >= STORY_SIMILARITY
            and weight_shared / max(weight_a, weight_b) >= STORY_SIMILARITY_LONG)


# Short descriptions of published stories, by headline. A headline alone
# does not tell that "Joint mission reaches Mercury" (CBS, 12.12.2026) is the
# BepiColombo story published the day before from CNN; the description does.
story_details = {}


def one_line(text, limit):
    return " ".join((text or "").split())[:limit]


def load_story_memory():
    """Headlines published in the last STORY_MEMORY_HOURS, as (time, title).
    File lines: time, headline and (since 13.12.2026) description, tab-separated"""
    memory = []
    if not os.path.exists(SENT_STORIES_FILE):
        return memory
    cutoff = now_utc - timedelta(hours=STORY_MEMORY_HOURS)
    with open(SENT_STORIES_FILE, "r", encoding="utf-8") as f:
        for line in f:
            stamp, _, rest = line.rstrip("\r\n").partition("\t")
            title, _, details = rest.partition("\t")
            when = parse_published(stamp)
            if when and when >= cutoff and title:
                memory.append((when, title))
                if details:
                    story_details[title] = details
    learn_titles(t for _, t in memory)
    log(f"Story memory: {len(memory)} headlines from the last {STORY_MEMORY_HOURS} h")
    return memory


def remember_story(title, description=""):
    title = one_line(title, 300)
    story_memory.append((now_utc, title))
    story_details[title] = one_line(description, 200)
    learn_titles([title])
    if TEST_MODE:
        return
    # A failed write must not stop the run: the news is already published,
    # and the state commit after the run still has to save sent_urls.txt
    try:
        with open(SENT_STORIES_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}\t{title}"
                    f"\t{story_details[title]}\n")
    except Exception as e:
        log(f"Could not save story memory: {e}")


def trim_story_memory():
    """Rewrite the file keeping only entries inside the memory window"""
    if TEST_MODE:
        return
    cutoff = now_utc - timedelta(hours=STORY_MEMORY_HOURS)
    try:
        with open(SENT_STORIES_FILE, "w", encoding="utf-8") as f:
            for when, title in story_memory:
                if when >= cutoff:
                    f.write(f"{when.strftime('%Y-%m-%dT%H:%M:%SZ')}\t{title}"
                            f"\t{story_details.get(title, '')}\n")
    except Exception as e:
        log(f"Could not trim story memory: {e}")


def recent_story_titles(hours=48, limit=40):
    cutoff = now_utc - timedelta(hours=hours)
    return [t for when, t in story_memory if when >= cutoff][-limit:]


# ── Repeat check: the same event already published in a nearby block ──
# Comparing headline words misses the same story told in other words: in
# December 2026 the Saxony-Anhalt vote went out three times on 9.12, the
# BepiColombo separation twice (CNN, then CBS), the Fujian tunnel fire twice.
# The editorial selection had this as one of ten instructions and missed them,
# so a separate question goes to the model with headlines and descriptions.
REPEAT_CHECK_HOURS = 48
REPEAT_CHECK_LIMIT = 40
# Groq counts the requested answer limit into the per-minute token quota
# (8000 for gpt-oss-120b), so the list and the answer limit stay modest
REPEAT_ANSWER_TOKENS = 3500


def build_repeat_prompt(published, candidates):
    """published: [(when, title, description)],
    candidates: [(when, title, source, description)]; when is "dd.mm HH:MM" or "" """
    old = "\n".join(f"P{i}. [{w}] {t}" + (f". {d}" if d else "")
                    for i, (w, t, d) in enumerate(published, 1))
    new = "\n".join(f"N{i}. [{w}] {t} ({src})" + (f". {d}" if d else "")
                    for i, (w, t, src, d) in enumerate(candidates, 1))
    return f"""Ты выпускающий редактор новостного канала. В квадратных скобках время по UTC: когда новость вышла в канале (P) или в издании (N).

Канал уже опубликовал эти новости:

{old}

Кандидаты в следующий выпуск:

{new}

Найди кандидатов, которые повторяют уже опубликованное событие (P) или кандидата с меньшим номером (N).

Повтор: то же самое событие, даже если о нём пишет другое издание, другими словами, с другой стороны, с новыми подробностями, реакциями, мнениями или анализом.
Не повтор: другое событие того же типа (другие выборы, другое решение суда, другая авария). Удары и обстрелы: удар в другой день, по другому населённому пункту или с другим числом погибших и раненых это другое событие, даже если город тот же. Не повтор и решающий новый поворот уже опубликованной истории: итог голосования или выборов, приговор, отставка, гибель или освобождение людей, о которых уже писали, число жертв выросло в разы.

Ответ: по одной строке на каждый повтор, в виде «N3 = P12» или «N5 = N2». Если повторов нет, ответь словом «нет». Больше ничего не пиши."""


def drop_repeats(articles):
    """Articles without the ones that repeat a published story or an earlier
    candidate. On any error the list is returned as it is."""
    if not articles:
        return articles
    cutoff = now_utc - timedelta(hours=REPEAT_CHECK_HOURS)
    def stamp(moment):
        return moment.strftime("%d.%m %H:%M") if moment else ""
    published = [(stamp(when), t, story_details.get(t, "")[:150]) for when, t in story_memory
                 if when >= cutoff][-REPEAT_CHECK_LIMIT:]
    candidates = [(stamp(parse_published(a.get("publishedAt"))),
                   one_line(a.get("title", ""), 200),
                   a.get("source", {}).get("name", ""),
                   one_line(a.get("description", ""), 150)) for a in articles]
    if not published and len(candidates) < 2:
        return articles
    prompt = build_repeat_prompt(published, candidates)
    raw = ""
    # The model reasons before answering and the reasoning shares the token
    # limit: in the test block of 13.12.2026 the Ukrainian list left an empty
    # answer at 2500 tokens. A second try reasons briefly.
    for attempt, effort in ((1, "medium"), (2, "low")):
        try:
            response = client.chat.completions.create(
                model=GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_completion_tokens=REPEAT_ANSWER_TOKENS,
                reasoning_effort=effort,
                temperature=0.1,
            )
            raw = (response.choices[0].message.content or "").strip()
            if raw:
                break
            log(f"Repeat check gave an empty answer (try {attempt}, "
                f"finish: {response.choices[0].finish_reason})")
        except Exception as e:
            log(f"Repeat check failed (try {attempt}): {str(e)[:200]}")
            if attempt == 1:
                time.sleep(60 if "429" in str(e) or "rate" in str(e).lower() else 10)
    if not raw:
        return articles

    repeats = {}
    pairs = re.findall(r"N\s*(\d+)\s*[=:\-]+\s*([PN])\s*(\d+)", raw)
    for n, kind, m in pairs:
        n, m = int(n), int(m)
        if not 1 <= n <= len(candidates):
            continue
        if kind == "P" and 1 <= m <= len(published):
            original = published[m - 1][1]
        elif kind == "N" and 1 <= m < n:
            original = candidates[m - 1][1]
        else:
            continue
        title = candidates[n - 1][1]
        # The model merged different strikes on one town days apart (Merefa,
        # 5 and 6.12.2026); different numbers or places in the headlines win
        if different_events(title, original):
            log(f"Repeat check overruled, different events: {title[:60]} ~ {original[:60]}")
            continue
        repeats[n] = original
    for n, original in sorted(repeats.items()):
        log(f"Repeat dropped: {candidates[n - 1][1][:70]} ~ {original[:70]}")
    if not pairs and not re.match(r"(?i)\s*нет", raw):
        log(f"Repeat check answer not understood: {' '.join(raw.split())[:150]}")
    return [a for i, a in enumerate(articles, 1) if i not in repeats]


def tg_send(chat_id, text):
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text[:4096],
                "parse_mode": "HTML"
            },
            timeout=15
        )
        if resp.status_code == 200:
            return True
        log(f"Текст не отправился: {resp.status_code} {resp.text[:200]}")
        return False
    except Exception as e:
        log(f"Ошибка отправки текста: {e}")
        return False


def tg_text(text):
    return tg_send(TARGET_CHAT_ID, text)


def tg_notify_me(text):
    if MY_CHAT_ID:
        tg_send(MY_CHAT_ID, text)


def tg_message_with_preview(text, image_url):
    """Основной формат: текст до 4096 символов, фото крупным превью над текстом"""
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={
                "chat_id": TARGET_CHAT_ID,
                "text": text[:4096],
                "parse_mode": "HTML",
                "link_preview_options": {
                    "url": image_url,
                    "prefer_large_media": True,
                    "show_above_text": True
                }
            },
            timeout=15
        )
        if resp.status_code == 200:
            return True
        log(f"Сообщение с превью не отправилось: {resp.status_code} {resp.text[:200]}")
        return False
    except Exception as e:
        log(f"Ошибка отправки сообщения с превью: {e}")
        return False


def tg_photo_with_caption(image_url, caption):
    """Запасной формат: фото с подписью, лимит 1024 символа"""
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
            json={
                "chat_id": TARGET_CHAT_ID,
                "photo": image_url,
                "caption": caption[:1024],
                "parse_mode": "HTML"
            },
            timeout=15
        )
        if resp.status_code == 200:
            return True
        log(f"Фото не отправилось: {resp.status_code} {resp.text[:200]}")
        return False
    except Exception as e:
        log(f"Ошибка отправки фото: {e}")
        return False


def parse_published(published):
    try:
        return datetime.fromisoformat(published.replace("Z", "+00:00"))
    except Exception:
        return None


def is_fresh(article):
    published = article.get("publishedAt", "")
    if not published:
        return False
    pub_date = parse_published(published)
    if pub_date is None:
        return True
    age = now_utc - pub_date
    if age.total_seconds() > 48 * 3600:
        log(f"Старая новость ({published}): {article.get('title', '')[:40]}")
        return False
    return True


def is_blocked_source(article):
    source_name = (article.get("source", {}).get("name") or "").lower()
    domain = get_domain(article.get("url") or "")
    if domain_in(domain, BLOCKED_DOMAINS):
        log(f"Заблокированный источник ({domain}): {article.get('title', '')[:40]}")
        return True
    for part in BLOCKED_NAME_PARTS:
        if part in source_name:
            log(f"Заблокированный источник ({source_name}): {article.get('title', '')[:40]}")
            return True
    if domain.endswith(BLOCKED_TLDS) or source_name.strip() in BLOCKED_EXACT_NAMES:
        log(f"Blocked source ({domain or source_name}): {article.get('title', '')[:40]}")
        return True
    return False


def is_mostly_latin(text):
    """NewsAPI's language=en filter leaks other scripts: a Japanese page got
    into the Ukrainian block on 26.10.2026"""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    return sum(1 for c in letters if c.isascii()) / len(letters) >= 0.8


def is_not_news(article):
    url = (article.get("url") or "").lower()
    title = (article.get("title") or "").lower().strip()
    if any(part in url for part in LISTING_URL_PARTS):
        return True
    return title.startswith(NON_NEWS_TITLE_PREFIXES)


def is_trusted_source(article):
    if is_blocked_source(article):
        return False
    domain = get_domain(article.get("url") or "")
    if domain_in(domain, TRUSTED_DOMAINS):
        return True
    log(f"Неизвестный источник ({domain}): {article.get('title', '')[:40]}")
    return False


AI_TERMS = [
    "artificial intelligence", "machine learning", "neural network",
    "deep learning", "generative ai", "large language model",
    "chatgpt", "openai", "anthropic", "deepmind", "midjourney", "copilot",
    "chatbot", "robotics", "humanoid robot", "ai model", "ai agent",
    "ai chip", "ai startup", "ai tool",
]


def ai_mentions(text):
    """Считаем признаки новости про искусственный интеллект. Отдельное слово
    ai ищем строго по границам: иначе оно находится внутри said, again,
    maintain и даже Ukraine."""
    count = sum(text.count(term) for term in AI_TERMS)
    count += len(re.findall(r"\bai\b", text))
    return count


def ukraine_mentions(text):
    """Считаем признаки украинской новости. Одного слова Ukraine мало:
    статьи про Киев и Зеленского тоже про Украину."""
    return (text.count("ukraine") + text.count("ukrainian")
            + text.count("kyiv") + text.count("zelensky"))


def is_liveblog(article):
    url = (article.get("url") or "").lower()
    title = (article.get("title") or "").lower()
    for part in LIVE_URL_PARTS:
        if part in url:
            return True
    for part in LIVE_TITLE_PARTS:
        if part in title:
            return True
    return False


def is_sport(article):
    url = (article.get("url") or "").lower()
    domain = get_domain(url)
    if domain_in(domain, SPORT_DOMAINS):
        return True
    for part in SPORT_URL_PARTS:
        if part in url:
            return True
    return False


def is_duplicate_by_title(title):
    """Same event already published within the memory window"""
    for _, old_title in story_memory:
        if is_same_story(title, old_title):
            log(f"Same story already published: {title[:50]} ~ {old_title[:50]}")
            return True
    return False


def deduplicate_articles(articles):
    """Keep one article per event inside a single candidate list"""
    learn_titles(a.get("title", "") for a in articles)
    unique = []
    for article in articles:
        title = article.get("title", "")
        if any(is_same_story(title, u.get("title", "")) for u in unique):
            log(f"Same story twice in candidates: {title[:50]}")
            continue
        unique.append(article)
    return unique


def is_relevant(article, require_ukraine=False, require_kharkiv=False,
                require_ai=False, skip_source_check=False):
    title = (article.get("title") or "").lower()
    description = (article.get("description") or "").lower()
    text = title + " " + description

    if article.get("title") == "[Removed]":
        return False
    if article.get("description") == "[Removed]":
        return False
    if not article.get("description"):
        return False

    if not is_mostly_latin(article.get("title") or ""):
        log(f"Not an English headline, skipping: {article.get('title', '')[:40]}")
        return False

    if is_not_news(article):
        log(f"Not a news item (listing, forum post), skipping: {article.get('title', '')[:40]}")
        return False

    if not article.get("urlToImage"):
        log(f"Нет фото: {article.get('title', '')[:40]}")
        return False

    if not is_fresh(article):
        return False

    if skip_source_check:
        if is_blocked_source(article):
            return False
    else:
        if not is_trusted_source(article):
            return False

    if is_liveblog(article):
        log(f"Лента обновлений, пропускаю: {article.get('title', '')[:40]}")
        return False

    if is_sport(article):
        log(f"Спорт, пропускаю: {article.get('title', '')[:40]}")
        return False

    url_lower = (article.get("url") or "").lower()
    for part in PR_URL_PARTS:
        if part in url_lower:
            log(f"Пресс-релиз, пропускаю: {article.get('title', '')[:40]}")
            return False

    for word in EXCLUDE_KEYWORDS:
        if word in text:
            return False

    if require_ukraine and ukraine_mentions(text) < 2:
        return False

    if require_ai and ai_mentions(text) < 2:
        log(f"Не про ИИ, пропускаю: {article.get('title', '')[:50]}")
        return False

    if require_kharkiv and "kharkiv" not in text and "kharkov" not in text:
        return False

    url = article.get("url", "")
    if url in sent_urls:
        log(f"Пропускаю уже отправленную: {article.get('title', '')[:50]}")
        return False

    if is_duplicate_by_title(article.get("title", "")):
        return False

    return True


def looks_like_feed(text):
    """Лента обновлений выдаёт себя частыми метками времени между записями"""
    stamps = re.findall(r"\b\d{1,2}:\d{2}\s*(?:AM|PM|am|pm)?\b", text)
    return len(stamps) >= 6


def text_matches_title(text, title):
    """Проверяем, что скачанный текст действительно про эту новость.
    Если совпадений мало, страница отдала не то, что обещал заголовок."""
    words = set(re.findall(r"[a-zA-Z]{5,}", title.lower()))
    if len(words) < 3:
        return True
    head = text[:2000].lower()
    hits = sum(1 for w in words if w in head)
    return hits / len(words) >= 0.4


# Page lines that are not part of the story: photo credits, "read also" links,
# subscription prompts. "Фотографии можно приобрести у Ukrinform" and
# "Иллюстрацию предоставила ГСЧС" got into published texts from such lines.
SOURCE_CREDIT = re.compile(
    r"\b(photo|photos|image|illustration|video)\b.{0,40}\b(by|credit|courtesy|getty|"
    r"reuters|ap|afp|epa|shutterstock|ukrinform|purchased?)\b|getty images|ap photo|"
    r"reuters/|afp via|can be purchased|available for purchase|all rights reserved|"
    r"©|^(photo|video|image)\s*:",
    re.IGNORECASE)
SOURCE_SERVICE = re.compile(
    r"^(read (more|also)|also read|related|see also)\b|subscribe|sign up|newsletter|"
    r"advertisement|to play this video|javascript|click here|follow us|share this|"
    r"copy link",
    re.IGNORECASE)


def clean_source_text(text):
    """Drop service lines of the page and keep the story itself"""
    kept = []
    for para in text.split("\n"):
        p = para.strip()
        if not p:
            continue
        if len(p) < 300 and SOURCE_CREDIT.search(p):
            continue
        if len(p) < 120 and SOURCE_SERVICE.search(p):
            continue
        if re.match(r"(?i)(read (more|also)|also read)\b", p):
            continue
        kept.append(p)
    return "\n".join(kept)


def fetch_article_text(url, title=""):
    """Скачиваем полный текст статьи. Если не получилось или текст не про эту
    новость, вернём None и анализ пойдёт по краткому описанию из NewsAPI."""
    try:
        resp = requests.get(
            url,
            timeout=12,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/126.0 Safari/537.36"
            }
        )
        if resp.status_code != 200:
            return None
        text = trafilatura.extract(resp.text, include_comments=False, include_tables=False)
        if text:
            text = clean_source_text(text)
        if not text or len(text) <= 300:
            return None
        text = text[:3000]

        if looks_like_feed(text):
            log(f"Текст похож на ленту обновлений, беру описание: {url[:60]}")
            return None

        if title and not text_matches_title(text, title):
            log(f"Текст не совпадает с заголовком, беру описание: {url[:60]}")
            return None

        return text
    except Exception as e:
        log(f"Полный текст не скачался ({e.__class__.__name__}): {url[:60]}")
        return None


def clean_model_output(text):
    """Убираем markdown-разметку, которую модель может добавить вопреки промпту"""
    text = text.replace("**", "").replace("###", "").replace("##", "")
    return text.strip()


def select_top_articles(articles, count, theme):
    """Просим модель выбрать самые значимые новости из кандидатов.
    Возвращаем переупорядоченный список: выбранные первыми, остальные запасом.
    При любой ошибке возвращаем исходный порядок.

    Важно: count это сколько новостей реально пойдёт в выпуск, без запаса.
    Раньше сюда передавали количество с запасом, и модель получала
    бессмысленную задачу вида "выбери 7 лучших из 9", после чего отвечала
    невнятно, номера не разбирались, и отбор молча не работал."""
    count = max(1, count)
    if len(articles) <= count:
        return articles

    listing = []
    for i, a in enumerate(articles[:20]):
        title = a.get("title", "")
        source = a.get("source", {}).get("name", "")
        desc = (a.get("description") or "")[:120]
        listing.append(f"{i + 1}. {title} ({source}). {desc}")

    # Semantic repeat guard: the model sees what was already published and
    # catches the same event told in different words by another outlet
    recent = recent_story_titles()
    recent_part = ""
    if recent:
        recent_part = (
            "\nЭти события уже опубликованы в канале за последние двое суток:\n"
            + "\n".join(f"- {t}" for t in recent)
            + "\n\nНе выбирай кандидатов об этих же событиях, даже если заголовок "
            "сформулирован иначе или это другое издание. Исключение: существенно "
            "новый поворот (новые жертвы, решение суда, отставка, итог голосования).\n"
        )

    prompt = f"""Ты выпускающий редактор новостного канала. Тема выпуска: {theme}.
Вот список свежих новостей-кандидатов:

{chr(10).join(listing)}
{recent_part}
Сначала отбрось всё, что не относится к теме выпуска, даже если новость важная
сама по себе. Из оставшихся выбери {count} самых важных и общественно значимых.
Критерии: масштаб события, влияние на людей и страны, новизна. Отсеивай
кликбейт, мелкие происшествия, пресс-релизы компаний, биржевые отчёты,
крипто-прогнозы, рекламные и проходные материалы. Отдельно отсеивай светскую
хронику и курьёзы: истории про домашних животных, личную жизнь, наряды,
милые случаи с политиками. Это новостной канал, а не развлекательный.
Не выбирай несколько новостей об одном и том же событии: одно событие, одна
новость, даже если издания рассказывают о нём с разных сторон. Отдавай
предпочтение новостям, а не колонкам мнений, рецензиям и обзорам.

Ответь ТОЛЬКО номерами выбранных новостей через запятую, по убыванию важности.
Например: 3, 1, 7, 5"""

    try:
        response = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            # The model reasons before answering and the reasoning shares this
            # limit: at 1000 tokens a long candidate list left an empty answer
            max_completion_tokens=3000,
            temperature=0.2
        )
        raw = (response.choices[0].message.content or "").strip()
        numbers = [int(n) for n in re.findall(r"\d+", raw)]
        chosen_idx = [n - 1 for n in numbers if 1 <= n <= len(articles)]
        # убираем повторы, сохраняя порядок
        seen = set()
        chosen_idx = [i for i in chosen_idx if not (i in seen or seen.add(i))]
        if not chosen_idx:
            preview = " ".join(raw.split())[:200]
            log(f"Отбор не дал номеров, беру по порядку. Ответ модели: {preview}")
            return articles
        chosen = [articles[i] for i in chosen_idx]
        rest = [a for i, a in enumerate(articles) if i not in set(chosen_idx)]
        log(f"Редакторский отбор: выбраны позиции {[i + 1 for i in chosen_idx[:count]]}")
        return chosen + rest
    except Exception as e:
        log(f"Отбор по важности не удался, беру по порядку: {str(e)[:100]}")
        return articles


# Georgia the US state and Georgia the country are one English word, and the
# model translated "Georgia elects the nation's first Black female governor"
# (NPR, 05.11.2026) as the country. Context words decide which one it is.
US_GEORGIA_MARKERS = [
    "governor", "gov.", "atlanta", "savannah", "augusta", "u.s.", "united states",
    "state of georgia", "statewide", "trump", "senate", "legislature",
    "republican", "democrat", "gop", "county", "midterm", "the nation's first",
    "peach state", "kemp", "warnock", "ossoff", "fulton",
]
COUNTRY_GEORGIA_MARKERS = [
    "tbilisi", "caucasus", "georgian dream", "abkhazia", "ossetia", "batumi",
    "kobakhidze", "kavelashvili", "zourabichvili", "saakashvili", "kutaisi",
    "black sea", "kremlin", "eu candidate",
]

PLACE_RULE = (
    "Названия мест переводи по смыслу новости, а не по словарю. В новостях "
    "о США Georgia это штат Джорджия, а не страна Грузия; Washington бывает "
    "штатом Вашингтон; Moscow (Айдахо), Odessa (Техас), Paris (Техас) это "
    "города в США, не путай их с одноимёнными городами Европы. Слова "
    "\"the nation's first\" в американской новости означают впервые в "
    "истории США или штата."
)


def georgia_context(text):
    """'state', 'country' or '' when the text does not mention Georgia
    or does not say clearly which one"""
    t = text.lower()
    if not re.search(r"\bgeorgia\b", t):
        return ""
    us = sum(t.count(m) for m in US_GEORGIA_MARKERS)
    country = sum(t.count(m) for m in COUNTRY_GEORGIA_MARKERS)
    if us > country:
        return "state"
    if country > us:
        return "country"
    return ""


# Lab comparison on 13.12.2026: gpt-oss wrote "лишила теплом" even when the
# prompt named that exact mistake, lost the required labels, left English
# words in the text and invented facts to fill the sentence count. Qwen wrote
# natural Russian and kept to the facts. gpt-oss stays the fallback writer.
WRITER_MODEL = "qwen/qwen3.8-27b"

# Groq lets Qwen produce at most 1000 output tokens per minute, and a block
# prepares all its texts back to back, so writer calls are paced
WRITER_TOKENS_PER_MIN = 950
WRITER_TOKENS_PER_CALL = 450
_writer_usage = []


def pace_writer():
    while True:
        cutoff = time.time() - 60
        _writer_usage[:] = [(t, n) for t, n in _writer_usage if t > cutoff]
        if sum(n for _, n in _writer_usage) + WRITER_TOKENS_PER_CALL <= WRITER_TOKENS_PER_MIN:
            return
        time.sleep(5)


def build_news_prompt(title, description, full_text, source_name, date_str, place_hint):
    if full_text:
        material = (
            f"Текст статьи (может быть обрезан):\n{full_text}\n\n"
            "Пиши строго про то событие, которое названо в заголовке статьи. "
            "Посторонние события из текста не упоминай."
        )
        n = len(full_text)
        size = ("от 3 до 4 предложений" if n < 1200 else
                "от 4 до 6 предложений" if n < 2200 else
                "от 6 до 8 предложений")
    else:
        material = f"Описание статьи: {description}"
        size = "2 или 3 предложения"

    # Prompt v4 (13.12.2026): the glossary, editorial rules and mistakes below
    # come from proofreading all 329 posts of 01-13.12.2026 (1968 mistakes)
    return f"""Ты опытный редактор русскоязычного новостного издания для украинской аудитории. По материалам англоязычной статьи напиши новость на русском языке так, как её с самого начала написал бы носитель языка: естественный порядок слов, живые русские обороты, никаких калек с английского.

Заголовок статьи: {title}
{material}
Источник: {source_name}
Сегодня {today_str}.

Главное правило: только факты из статьи. Ничего не добавляй от себя: ни мер помощи, ни сроков, ни последствий, ни оценок, ни цифр, которых в статье нет. Если фактов мало, пиши коротко. Должности, партии и звания людей бери только из статьи и по памяти их не дописывай (Дональд Трамп сейчас действующий президент США). Подписи к фото, ссылки «читайте также» и служебные строки сайта в текст не переноси. О самой статье не пиши («в статье не указано», «источник не уточняет»): чего нет, того просто не упоминай.

Редакционные правила:
- война России против Украины называется войной, а не «конфликтом»; оккупированные территории Украины не называй российскими;
- заявления Минобороны РФ и других российских властей подавай только как заявления российской стороны;
- слово «отечественный» не используй, называй страну.

Названия и термины (так правильно): АНБ, ФБР, ЦРУ; Корпус стражей исламской революции (КСИР); Ормузский пролив; Министерство торговли США; госсекретарь США; Офис президента Украины; «Альтернатива для Германии» (АдГ); Главное управление разведки Минобороны Украины (ГУР); ГСЧС; Верховная Рада; преступления против человечности; показания (testimony); засекреченные и несекретные материалы (classified, unclassified); временный закон о финансировании (stopgap bill); шатдаун (government shutdown); ИИ, а не AI; афтершоки; магнитуда без слова «балл». Иностранные имена пиши в принятой русской передаче, украинские имена и города в русской форме: Александр, Сергей, Андрей, Кирилл; Волчанск, Купянск, Оскол, Алёшки, Орехов. Названия агентств склоняй: «по данным Укринформа».

Числа: «26 тысяч» и «2 млн», а не «26 000»; «1500» без пробела; «700 млн долларов», а не «$700 млн»; десятичная запятая (0,86); диапазоны словами («от 4,5 до 5%»); мили, футы и фунты переводи в километры, метры и килограммы.

Типичные ошибки, которых не должно быть (слева неправильно, справа правильно):
- «лишил теплом» → «оставил без тепла»; «лишили электроэнергией» → «оставили без света»
- «экстренная кесарева сечение» → «экстренное кесарево сечение»
- «погибли среди девяти погибших» → «оказались среди девяти погибших»
- «палатный вариант законопроекта» → «вариант Палаты представителей»; «штатные власти» → «власти штатов»
- «дрон сбил человека», «удары убили 14 человек» → «в результате удара дрона погиб человек», «жертвами ударов стали 14 человек»
- «атака попала в здание», «по объекту попал дрон» → «беспилотник попал в здание»
- «вспыхнул пожар, унеся жизни» → «при пожаре погибли»: деепричастие только к тому же подлежащему
- «был атакован», «является», «осуществляет» → простые активные глаголы
- «тётя погибшей» о погибшем мужчине → «тётя погибшего»: род согласуй с полом человека; одну организацию во всём тексте называй в одном роде
- «шесть получили ранения» → «шестеро получили ранения»
- «в одном голосе от смены власти», «дружелюбный к рынку», «назвал результат миссией выполненной», «запустили протоколы инспекции» → «не хватает одного голоса», «удобный для рынков», «заявил: "Миссия выполнена"», «начали проверку зданий»
- английские слова в тексте («congressional races», «sanity checks») → только русские слова, кроме названий компаний и продуктов
Перед ответом перечитай каждое предложение и проверь падежи, род, согласование и управление глаголов.

{place_hint}

Ответ строго в таком виде: три абзаца через пустую строку, метки «Суть:» и «Прогноз:» обязательны, слово «Заголовок» не пиши.

<заголовок>

Суть: {date_str}. <текст>

Прогноз: <текст>

Заголовок одной строкой не длиннее 100 символов, без вводного абзаца перед «Сутью»: короткий и точный, с главным фактом (и цифрой, если она есть), как в качественном русскоязычном издании, без кавычек.
В «Сути» после даты {size} по фактам статьи: кто, что, где, когда, цифры. Первое предложение не повторяет заголовок слово в слово. Каждое предложение не длиннее 30 слов. Слова «сегодня», «вчера» и дни недели не используй.
В «Прогнозе» 1 или 2 предложения о том, что вероятно произойдёт дальше, в будущем времени: последствия самого события, которые прямо следуют из статьи. Не пересказывай «Суть» и не описывай то, что происходит сейчас («спасатели продолжают работу» это не прогноз). Рынки, акции, инвесторов, курсы валют, цены на нефть и энергоносители и санкции упоминай, только если новость сама о них. Без фантазий.

Весь ответ не длиннее 2000 символов. Никаких звёздочек и разметки. Тире не используй: вместо него запятая или двоеточие."""


def write_news(prompt, model):
    if model == WRITER_MODEL:
        pace_writer()
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_completion_tokens=1000,
            temperature=0.3,
            extra_body={"reasoning_effort": "none"},
        )
        used = getattr(response.usage, "completion_tokens", None) or WRITER_TOKENS_PER_CALL
        _writer_usage.append((time.time(), used))
    else:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_completion_tokens=2500,
            temperature=0.4,
        )
    text = response.choices[0].message.content or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


# ── Russian text polishing: mechanical fixes that need no model ──
# Proofreading of all 329 posts of 01-13.12.2026 found 1968 mistakes, many of
# them mechanical and repeated; those are fixed here in code.

# Latin letters that look like Cyrillic ones inside Russian words
# ("Конгресcионного" with a Latin c) and the other way round
_LAT_TO_CYR = str.maketrans("aceopxyABCEHKMOPTX", "асеорхуАВСЕНКМОРТХ")
_CYR_TO_LAT = str.maketrans("асеорхуАВСЕНКМОРТХ", "aceopxyABCEHKMOPTX")
_LAT_HOMOGLYPHS = set("aceopxyABCEHKMOPTX")
_CYR_HOMOGLYPHS = set("асеорхуАВСЕНКМОРТХ")

# Agencies that have a settled Russian name
AGENCY_NAMES = {
    "NSA": "АНБ", "FBI": "ФБР", "CIA": "ЦРУ", "NATO": "НАТО", "NASA": "НАСА",
    "IAEA": "МАГАТЭ", "IMF": "МВФ", "WHO": "ВОЗ", "EU": "ЕС",
}

# Ukrainian spellings that end up in Russian text, with their Russian forms.
# A pattern covers the stem, so the case ending after it stays as it was.
UKRAINIAN_FORMS = [
    (r"\bОлександр", "Александр"), (r"\bОлексій", "Алексей"), (r"\bОлексія", "Алексея"),
    (r"\bАндрій\b", "Андрей"), (r"\bАндрія\b", "Андрея"), (r"\bАндрію\b", "Андрею"),
    (r"\bАндрий\b", "Андрей"), (r"\bАндрия\b", "Андрея"),
    (r"\bСергій\b", "Сергей"), (r"\bСергія\b", "Сергея"), (r"\bСергію\b", "Сергею"),
    (r"\bКирило\b", "Кирилл"), (r"\bКырило\b", "Кирилл"), (r"\bКирила\b", "Кирилла"),
    (r"\bКорецьк", "Корецк"), (r"\bКоретск", "Корецк"), (r"\bСибіг", "Сибиг"),
    (r"\bСинєгубов", "Синегубов"),
    (r"\bУкрінформ", "Укринформ"), (r"\bUkrinform\b", "Укринформ"), (r"\bУкрИнформ", "Укринформ"),
    (r"\bУкренерго", "Укрэнерго"),
    (r"\bВовчанськ", "Волчанск"), (r"\bВовчанск", "Волчанск"),
    (r"\bОск[іи]ль?(?=[ауеом]?\b)", "Оскол"),
    (r"\bКостянтин[іо]вк", "Константиновк"), (r"\bПокровськ", "Покровск"),
    (r"\bКупянськ", "Купянск"), (r"\bСловянськ", "Славянск"), (r"\bКраматорськ", "Краматорск"),
    (r"\bОлешк", "Алёшк"), (r"\bОрихов", "Орехов"), (r"\bСелидове\b", "Селидово"),
    (r"\bПидвисоке\b", "Подвысокое"), (r"\bПидвисокого\b", "Подвысокого"),
    (r"\bПидвисокому\b", "Подвысоком"), (r"\bЛозова\b", "Лозовая"),
    (r"\bИзыум", "Изюм"), (r"\bОлекс?андри[еї]вк", "Александровк"),
]

_HORMUZ = {"": "Ормузский пролив", "а": "Ормузского пролива", "е": "Ормузском проливе",
           "ом": "Ормузским проливом", "у": "Ормузскому проливу"}
_AGENCY_CASE = {"ое": "Агентство", "ого": "Агентства", "ому": "Агентству", "ым": "Агентством"}

_NUM_SEP = "[   ]"
_CONS = "бвгджзклмнпрстфхцчшщ"


def _fix_mixed_word(match):
    word = match.group(0)
    cyr = sum(1 for c in word if "Ѐ" <= c <= "ӿ")
    lat = sum(1 for c in word if c.isascii() and c.isalpha())
    if cyr >= lat and all(c in _LAT_HOMOGLYPHS for c in word if c.isascii() and c.isalpha()):
        return word.translate(_LAT_TO_CYR)
    if lat > cyr and all(c in _CYR_HOMOGLYPHS for c in word if "Ѐ" <= c <= "ӿ"):
        return word.translate(_CYR_TO_LAT)
    return word


def mixed_script_words(text):
    """Words that still mix Latin and Cyrillic letters after polishing"""
    return [w for w in re.findall(r"[A-Za-zА-Яа-яЁё]+", text)
            if re.search(r"[A-Za-z]", w) and re.search(r"[А-Яа-яЁё]", w)]


def _ai_to_russian(text):
    """AI becomes ИИ in Russian context; brand names like "Moonshot AI" stay"""
    def repl(m):
        before = text[max(0, m.start() - 20):m.start()]
        after = text[m.end():m.end() + 3]
        brand = re.search(r"[A-Za-z][A-Za-z0-9]*\s$", before)
        if brand and not re.match(r"-[А-Яа-яЁё]", after):
            return m.group(0)
        # Latin compounds such as AI-RAN are terms and stay as they are
        if re.match(r"-[A-Za-z]", after):
            return m.group(0)
        return "ИИ"
    return re.sub(r"(?<![A-Za-z0-9])AI(?![A-Za-z0-9])", repl, text)


def polish_russian(text):
    text = text.replace("‑", "-")
    text = re.sub(r"[A-Za-zА-Яа-яЁё]+", _fix_mixed_word, text)
    text = _ai_to_russian(text)
    for eng, rus in AGENCY_NAMES.items():
        text = re.sub(rf"(?<![A-Za-z]){eng}(?![A-Za-z])", rus, text)
    for pattern, russian in UKRAINIAN_FORMS:
        text = re.sub(pattern, russian, text)
    text = re.sub(r"\b(данным|сообщению|сообщениям|сведениям|информации) Укринформ\b(?!а)",
                  r"\1 Укринформа", text)
    text = re.sub(r"\bпролив(а|е|ом|у)? Хормуз\b", lambda m: _HORMUZ[m.group(1) or ""], text)
    text = re.sub(r"\b(?:АФД|AfD)\b", "АдГ", text)
    text = re.sub(r"\bзаливе Хормуз\b", "Ормузском проливе", text)
    text = re.sub(r"\bзалив Хормуз\b", "Ормузский пролив", text)
    text = re.sub(r"\bНациональн(ое|ого|ому|ым) агентств[оау]м? безопасности",
                  lambda m: f"{_AGENCY_CASE[m.group(1)]} национальной безопасности", text)
    # Round numbers the way Russian news writes them
    text = re.sub(rf"(?<![\d,.])(\d{{1,3}}){_NUM_SEP}000{_NUM_SEP}000(?![\d]|{_NUM_SEP}\d)", r"\1 млн", text)
    text = re.sub(rf"(?<![\d,.])(\d{{1,3}}){_NUM_SEP}000(?![\d]|{_NUM_SEP}\d)", r"\1 тыс.", text)
    # Four-digit numbers are written without a space: 1738, not 1 738
    text = re.sub(rf"(?<![\d,.])(?<!\d[   ])(\d){_NUM_SEP}(\d{{3}})(?![\d]|{_NUM_SEP}\d)",
                  r"\1\2", text)
    # "$700 млн" -> "700 млн долларов"
    text = re.sub(r"\$\s?(\d[\d.,]*)\s?(тыс\.|млн|млрд|трлн)(?![-А-Яа-я])", r"\1 \2 долларов", text)
    # "26 000." at the end of a sentence became "26 тыс.." above
    text = text.replace("тыс..", "тыс.")
    # Prepositions: "о ужесточении" -> "об ужесточении",
    # "в внешней" -> "во внешней", "с Швецией" -> "со Швецией"
    text = re.sub(r"(?<![А-Яа-яЁё])([оО]) (?=[аиоуэыАИОУЭЫ])", r"\1б ", text)
    text = re.sub(rf"(?<![А-Яа-яЁё])([вВ]) (?=[вфВФ][{_CONS}])", r"\1о ", text)
    text = re.sub(rf"(?<![А-Яа-яЁё])([сС]) (?=[сзшжСЗШЖ][{_CONS}])", r"\1о ", text)
    return text


def finish_paragraphs(body):
    """Each section ends with a full stop; the long dash goes away"""
    body = body.replace(" \u2014 ", ", ").replace("\u2014", ", ")
    out = []
    for para in body.split("\n\n"):
        para = para.rstrip()
        if para and para[-1] not in ".!?…»\")":
            para += "."
        out.append(para)
    return "\n\n".join(out)


# ── Checks of the finished text ──
# Hard problems: the text must not be published as it is.
# Soft problems: the text is rewritten, and if the problem stays, the best
# version is published (the mechanical fixes above have been applied anyway).

META_TALK = re.compile(
    r"\b(стать[яеи]|материал\w*|источник\w*) не (указ|уточн|сообщ|привод|содерж|раскрыв|называ|говор)|"
    r"\bв (статье|материале|источнике) не (указ|уточн|сообщ|привод|содерж|раскрыв|называ|говор)|"
    r"возможно,? более корректно|цитатн\w+ фрагмент",
    re.IGNORECASE)
PAGE_JUNK = re.compile(
    r"можно (приобрести|купить)|javascript|иллюстраци\w* предостав|фото\w*\s*:|getty|"
    r"подписывайтесь|читайте также",
    re.IGNORECASE)
UKRAINIAN_LETTERS = re.compile(r"[іїєґІЇЄҐ]")
# Template tails of the forecast: markets, investors, currencies, oil prices
MARKET_WORDS = re.compile(
    r"\bрын(ок|ка|ке|ки|ков|кам|ках|ком)\b|инвестор|котировк|волатильн|облигаци|"
    r"\bакци(й|и|ям|ях) (компаний|производителей|технологических|оборонных|энергетических)|"
    r"\bкурс\w* (евро|доллара|гривны|валют|шекеля|рубля)|"
    r"\bцен\w* на (нефть|газ|энергоносители|топливо)",
    re.IGNORECASE)
LONG_SENTENCE_WORDS = 45


def split_news(raw):
    """(headline, body) from the model answer, or None when the structure is broken.
    The labels "Суть:" and "Прогноз:" are sometimes left out of a correct text
    (5 of 11 texts in the lab run of 13.12.2026): the date right after the
    headline starts the "Суть", the last paragraph is then the forecast."""
    lines = [l.strip() for l in raw.split("\n") if l.strip()]
    if len(raw) < 150 or not lines:
        return None
    # Headline and the date of the "Суть" on one line
    m = re.match(r"(.{10,200}?)\s+(?:Суть:\s*)?(\d{2}\.\d{2}\.\d{4}\..*)$", lines[0])
    if m and not lines[0].startswith("Суть"):
        lines[0:1] = [m.group(1), m.group(2)]
    if len(lines) < 3:
        return None
    title_ru = re.sub(r"^(Заголовок|Первая строка)\s*:\s*", "", lines[0]).strip()
    # A lead paragraph instead of a headline (lab run of 13.12.2026):
    # its first sentence becomes the headline
    if len(title_ru) > 160:
        title_ru = re.split(r"(?<=[.!?])\s+", title_ru)[0].rstrip(".")
    if len(title_ru) < 10 or len(title_ru) > 160:
        return None
    body_lines = lines[1:]
    if not any(l.startswith("Прогноз") for l in body_lines):
        if "Прогноз" in raw:
            return None  # the label is somewhere inside a paragraph
        body_lines[-1] = f"Прогноз: {body_lines[-1]}"
    if not body_lines[0].lower().startswith("суть"):
        body_lines[0] = f"Суть: {body_lines[0]}"
    return title_ru, "\n\n".join(body_lines)


def text_problems(title_ru, body, georgia=""):
    """Two lists of instructions for the rewrite: hard and soft problems"""
    text = f"{title_ru}\n{body}"
    hard, soft = [], []

    if META_TALK.search(text):
        hard.append("Убери рассуждения о статье и источнике («в статье не указано» и подобные): "
                    "пиши только факты, а чего нет, того не упоминай.")
    if PAGE_JUNK.search(text):
        hard.append("Убери служебные строки сайта: подписи к фото, предложения купить фото, "
                    "«читайте также».")
    if UKRAINIAN_LETTERS.search(text):
        hard.append("В тексте есть украинские буквы (і, ї, є, ґ): пиши имена и названия по-русски.")
    mixed = mixed_script_words(text)
    if mixed:
        hard.append(f"В словах {', '.join(mixed[:5])} смешаны латинские и русские буквы: "
                    "напиши их целиком по-русски или целиком латиницей.")
    if body.count("Прогноз") > 1:
        hard.append("Раздел «Прогноз:» должен быть один.")
    if georgia == "state" and re.search(r"\b(грузи[яиюей]|грузин)", text, re.IGNORECASE):
        hard.append("В этой новости Georgia это американский штат Джорджия, а не страна Грузия.")

    leftovers = sorted(set(re.findall(r"\b[a-z]{3,}\b", text)))
    if leftovers:
        soft.append(f"В тексте остались английские слова: {', '.join(leftovers[:8])}. "
                    "Замени их русскими.")
    if "\u2014" in text:
        soft.append("Тире не используй: перестрой фразу, поставь запятую или двоеточие.")
    if re.search(r"\bотечественн", text, re.IGNORECASE):
        soft.append("Слово «отечественный» не используй: назови страну.")

    sut, _, forecast = body.partition("Прогноз")
    if MARKET_WORDS.search(forecast) and not MARKET_WORDS.search(f"{title_ru} {sut}"):
        soft.append("В прогнозе появились рынки, инвесторы, курсы или цены, о которых в новости "
                    "ничего нет. Напиши прогноз о последствиях самого события.")

    sentences = re.split(r"(?<=[.!?…])\s+", re.sub(r"^Суть:\s*\d{2}\.\d{2}\.\d{4}\.\s*", "", body))
    if any(len(s.split()) > LONG_SENTENCE_WORDS for s in sentences):
        soft.append("Есть слишком длинное предложение, склеенное запятыми: "
                    "разбей его на несколько коротких.")
    return hard, soft


# ── Proofreading pass: the writer model checks its own finished text ──
# Mistakes of government and agreement ("пригласил в свой курорт",
# "о применении противника различных видов вооружения", 13.12.2026) are each
# unique, so no rule list or code replacement covers them. A second request
# asks the writer model to return the text with only language mistakes fixed.
# Code compares the two texts word by word and applies each change only when
# it keeps its numbers, Latin words and names and stays small, so facts cannot
# be rewritten. (Asking for a list of mistakes instead caught one in five in
# the lab of 13.12.2026 and echoed the prompt's own examples.)
PROOF_MAX_TOKENS = 1000


def build_proof_prompt(text):
    return f"""Ты корректор русскоязычного новостного издания. Исправь в новости ниже только языковые ошибки:
- неверный предлог или падеж после слова: «прибыл в вокзал» вместо «прибыл на вокзал», «согласно приказа» вместо «согласно приказу», «сообщил о захвате противника села» вместо «сообщил о захвате противником села»;
- несогласованные род, число или падеж: «новая закон», «правительство заявили»;
- неверно построенные причастные и деепричастные обороты;
- дословный перевод с английского, если его можно исправить заменой нескольких слов: «атака попала в здание» вместо «удар пришёлся по зданию».

Не исправляй факты, имена, названия, числа и даты. Не меняй стиль и порядок слов там, где ошибки нет. Ничего не добавляй и не убирай.
Верни всю новость целиком, с теми же строками и абзацами, без пояснений и пометок. Если ошибок нет, верни текст без изменений.

Новость:
{text}"""


def _capital_stems(fragment):
    return sorted(w[:4].lower() for w in re.findall(r"(?<![.!?]\s)(?<!^)\b[А-ЯЁA-Z][а-яёa-z]+", fragment))


def proof_fix_problem(text, old, new):
    """Why a change must not be applied, or "" when it may"""
    if not old or not new or old == new:
        return "empty or unchanged"
    if "\n" in old or "\n" in new or "\u2014" in new:
        return "line break or dash"
    if len(old) > 150 or len(old.split()) > 12:
        return "fragment too long"
    if text.count(old) != 1:
        return "not found once in the text"
    if re.findall(r"\d+", old) != re.findall(r"\d+", new):
        return "numbers changed"
    if re.findall(r"[A-Za-z]+", old) != re.findall(r"[A-Za-z]+", new):
        return "Latin words changed"
    if _capital_stems(old) != _capital_stems(new):
        return "names changed"
    if difflib.SequenceMatcher(None, old.lower(), new.lower()).ratio() < 0.5:
        return "rewritten, not corrected"
    if abs(len(new) - len(old)) > max(15, len(old) // 2):
        return "length changed too much"
    return ""


_TOKEN = re.compile(r"\w+(?:[-\u2011]\w+)*|\s+|[^\w\s]")


def rewrite_pairs(text, corrected):
    """The changes between a text and its corrected copy as (old, new) pairs.
    Each pair carries a word of context on both sides so it is found once;
    changes one word apart are joined into one pair."""
    a, b = _TOKEN.findall(text), _TOKEN.findall(corrected)
    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
           if op[0] != "equal"]
    groups = []
    for op in ops:
        if groups:
            prev = groups[-1]
            gap = a[prev[2]:op[1]]
            if sum(1 for t in gap if not t.isspace()) <= 1:
                groups[-1] = (prev[0], prev[1], op[2], prev[3], op[4])
                continue
        groups.append(op)
    pairs = []
    for _, i1, i2, j1, j2 in groups:
        left = i1
        steps = 0
        while left > 0 and steps < 2:
            left -= 1
            steps += not a[left].isspace()
        right = i2
        steps = 0
        while right < len(a) and steps < 2:
            steps += not a[right].isspace()
            right += 1
        old = "".join(a[left:right]).strip()
        new = ("".join(a[left:i1]) + "".join(b[j1:j2]) + "".join(a[i2:right])).strip()
        pairs.append((old, new))
    return pairs


def apply_proof_pairs(text, pairs):
    """Apply the acceptable pairs. Returns the text, applied and rejected pairs."""
    applied, rejected = [], []
    for old, new in pairs:
        problem = proof_fix_problem(text, old, new)
        if problem:
            rejected.append((old, new, problem))
            continue
        text = text.replace(old, new, 1)
        applied.append((old, new))
    return text, applied, rejected


def proofread_news(title_ru, body, georgia=""):
    """Grammar fixes for a finished text. Any failure keeps the text as it is."""
    text = f"{title_ru}\n\n{body}"
    try:
        pace_writer()
        response = client.chat.completions.create(
            model=WRITER_MODEL,
            messages=[{"role": "user", "content": build_proof_prompt(text)}],
            max_completion_tokens=PROOF_MAX_TOKENS,
            temperature=0.1,
            extra_body={"reasoning_effort": "none"},
        )
        used = getattr(response.usage, "completion_tokens", None) or WRITER_TOKENS_PER_CALL
        _writer_usage.append((time.time(), used))
        corrected = re.sub(r"<think>.*?</think>", "", response.choices[0].message.content or "", flags=re.S).strip()
    except Exception as e:
        log(f"Proofreading skipped: {str(e)[:200]}")
        return title_ru, body
    if not corrected or corrected == text:
        return title_ru, body

    fixed, applied, rejected = apply_proof_pairs(text, rewrite_pairs(text, corrected))
    for old, new, problem in rejected:
        log(f"Proofreading fix rejected ({problem}): {old[:60]} => {new[:60]}")
    if not applied:
        return title_ru, body
    new_title, _, new_body = fixed.partition("\n\n")
    new_title, new_body = polish_russian(new_title).rstrip(". "), polish_russian(new_body)
    hard_before, _ = text_problems(title_ru, body, georgia)
    hard, _ = text_problems(new_title, new_body, georgia)
    new_hard = [h for h in hard if h not in hard_before]
    if new_hard or len(new_title) < 10 or not new_body.startswith("Суть:"):
        log(f"Proofreading undone, the result broke the text: {new_hard}")
        return title_ru, body
    log("Proofreading: " + "; ".join(f"{o} => {n}" for o, n in applied))
    return new_title, new_body


def analyze(title, description, source_name, published_at=None, article_url=None):
    """Returns (Russian headline, text) or None when writing failed.
    On None the article is skipped and not marked as used."""
    date_str = today_str
    if published_at:
        pub_date = parse_published(published_at)
        if pub_date:
            date_str = pub_date.astimezone(KYIV_TZ).strftime("%d.%m.%Y")

    full_text = fetch_article_text(article_url, title) if article_url else None
    if full_text:
        log(f"Полный текст получен ({len(full_text)} символов)")

    georgia = georgia_context(f"{title} {description} {full_text or ''}")
    place_hint = PLACE_RULE
    if georgia == "state":
        place_hint += (" В ЭТОЙ новости Georgia это американский штат: пиши "
                       "«Джорджия» или «штат Джорджия», слово «Грузия» не используй.")
        log("Georgia here is the US state, the hint goes into the prompt")
    elif georgia == "country":
        place_hint += " В ЭТОЙ новости Georgia это страна на Кавказе, по-русски «Грузия»."

    prompt = build_news_prompt(title, description, full_text, source_name, date_str, place_hint)

    # Three tries with the writer model, the fourth with the fallback one.
    # A text with soft problems is rewritten with the list of problems; from
    # the third try on, the best version so far is taken.
    models = [WRITER_MODEL, WRITER_MODEL, WRITER_MODEL, GROQ_MODEL]
    feedback = ""
    candidates = []  # (number of soft problems, headline, body)
    for attempt, model in enumerate(models, 1):
        try:
            log(f"Попытка {attempt} ({model}) для: {title[:40]}")
            raw = clean_model_output(write_news(prompt + feedback, model))
            parsed = split_news(raw)
            if not parsed:
                preview = " ".join(raw.split())[:200]
                log(f"Ответ модели без нужной структуры ({len(raw)} символов): {preview}")
                if TEST_MODE:
                    print(f"=== RAW ===\n{raw}\n=== END RAW ===")
                feedback = ("\n\nВ прошлой версии был нарушен формат. Первая строка: заголовок "
                            "до 100 символов. Затем пустая строка и абзац «Суть: ...». Затем "
                            "пустая строка и абзац «Прогноз: ...».")
                time.sleep(5)
                continue

            title_ru, body = parsed
            title_ru = polish_russian(title_ru).rstrip(". ")
            body = polish_russian(body)
            hard, soft = text_problems(title_ru, body, georgia)
            if hard:
                log(f"Text rejected: {' | '.join(p[:60] for p in hard)}")
                feedback = "\n\nВ прошлой версии были ошибки. Исправь:\n- " + "\n- ".join(hard + soft)
                time.sleep(5)
                continue

            candidates.append((len(soft), title_ru, body))
            if soft and attempt < 3:
                log(f"Text to rewrite: {' | '.join(p[:60] for p in soft)}")
                feedback = "\n\nВ прошлой версии были ошибки. Исправь:\n- " + "\n- ".join(soft)
                time.sleep(5)
                continue
            break

        except Exception as e:
            error = str(e)
            # The whole error is logged: it names the exhausted limit
            log(f"Ошибка (попытка {attempt}): {error[:400]}")
            if "rate" in error.lower() or "429" in error:
                log("Лимит запросов, ждём 60 секунд...")
                time.sleep(60)
            else:
                time.sleep(10)

    if not candidates:
        log(f"Анализ не удался, статья пропущена: {title[:60]}")
        return None

    problems, title_ru, body = min(candidates, key=lambda c: c[0])
    if problems:
        log(f"Best version taken, soft problems left: {problems}")
    title_ru, body = proofread_news(title_ru, body, georgia)
    body = finish_paragraphs(body)
    log(f"Успешно, получено {len(body)} символов. Заголовок: {title_ru}")
    if TEST_MODE:
        # Full text only in the run output, for proofreading tests
        print(f"=== TEXT ===\n{title_ru}\n\n{body}\n=== END ===")
    return title_ru, body


def smart_truncate(text, max_len):
    """Обрезаем по границе предложения, а не посреди фразы"""
    if len(text) <= max_len:
        return text
    cut = text[:max_len]
    best = -1
    for sep in [". ", "! ", "? ", ".\n", "!\n", "?\n"]:
        pos = cut.rfind(sep)
        if pos > best:
            best = pos
    if best > 200:
        return cut[:best + 1].rstrip()
    return cut.rsplit(" ", 1)[0] + "…"


def build_message(title_ru, body, source_name, article_url, goodbye, limit):
    """Собираем сообщение под лимит: если не влезает, тело режется по предложению"""
    head = f"🔴 <b>{esc(title_ru)}</b>\n\n"
    tail = f"\n\n🔗 {esc(source_name)}: {esc(article_url)}{goodbye}"
    room = limit - len(head) - len(tail)
    body_esc = esc(smart_truncate(body, max(room, 200)))
    body_esc = body_esc.replace("Суть:", "<b>Суть:</b>", 1).replace("Прогноз:", "<b>Прогноз:</b>", 1)
    return head + body_esc + tail


def get_world_news(count):
    try:
        resp = requests.get(
            "https://newsapi.org/v2/top-headlines",
            params={
                "apiKey": NEWS_KEY,
                "language": "en",
                "pageSize": 40,
                "category": "general"
            },
            timeout=15
        )
        articles = resp.json().get("articles", [])
        learn_titles(a.get("title", "") for a in articles)
        articles = [a for a in articles if is_relevant(a)]
        articles = deduplicate_articles(articles)
        log(f"Мировые новости: найдено {len(articles)} после фильтрации")
        articles = select_top_articles(articles, count - RESERVE, "главные мировые события")
        return articles[:count]
    except Exception as e:
        log(f"Ошибка получения мировых новостей: {e}")
        return []


def strip_tags(text):
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_rss(xml, source_name):
    """Разбираем RSS в тот же формат, в котором статьи приходят от NewsAPI,
    чтобы дальше работали те же фильтры."""
    articles = []
    for raw in re.findall(r"<item[^>]*>(.*?)</item>", xml, re.S):
        def tag(name):
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", raw, re.S)
            if not m:
                return ""
            value = m.group(1).strip()
            cdata = re.match(r"<!\[CDATA\[(.*?)\]\]>", value, re.S)
            return (cdata.group(1) if cdata else value).strip()

        link = tag("link")
        title = strip_tags(tag("title"))
        if not link or not title:
            continue

        image = ""
        enclosure = re.search(r"<enclosure[^>]*url=[\"']([^\"']+)[\"'][^>]*>", raw)
        if enclosure:
            image = enclosure.group(1)
        if not image:
            media = re.search(r"<media:(?:content|thumbnail)[^>]*url=[\"']([^\"']+)[\"']", raw)
            if media:
                image = media.group(1)
        if not image:
            inline = re.search(r"<img[^>]*src=[\"']([^\"']+)[\"']", raw)
            if inline:
                image = inline.group(1)

        published = ""
        pub_raw = tag("pubDate")
        if pub_raw:
            try:
                published = parsedate_to_datetime(pub_raw).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                published = ""

        articles.append({
            "title": title,
            "description": strip_tags(tag("description"))[:600],
            "url": link,
            "urlToImage": image,
            "publishedAt": published,
            "source": {"name": source_name},
        })
    return articles


def fetch_feed(url, source_name):
    """Читаем RSS украинского издания. Пустой список при любой ошибке."""
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            log(f"RSS {source_name}: код {resp.status_code}")
            return []
        articles = parse_rss(resp.text, source_name)
        learn_titles(a.get("title", "") for a in articles)
        log(f"RSS {source_name}: {len(articles)} записей")
        return articles
    except Exception as e:
        log(f"RSS {source_name} не прочитался: {e.__class__.__name__}")
        return []


def newsapi_everything(params, label):
    """Запрос к NewsAPI с общими параметрами. Пустой список при любой ошибке,
    чтобы сбой одного запроса не ронял весь блок."""
    try:
        resp = requests.get(
            "https://newsapi.org/v2/everything",
            params={
                "apiKey": NEWS_KEY,
                "language": "en",
                "sortBy": "publishedAt",
                "from": date_from,
                **params
            },
            timeout=15
        )
        data = resp.json()
        if data.get("status") != "ok":
            log(f"NewsAPI ({label}) отказал: {data.get('code')} {str(data.get('message'))[:120]}")
            return []
        articles = data.get("articles", [])
        learn_titles(a.get("title", "") for a in articles)
        log(f"NewsAPI ({label}): пришло {len(articles)} статей")
        return articles
    except Exception as e:
        log(f"Ошибка запроса NewsAPI ({label}): {e}")
        return []


def get_ukraine_news(count):
    """Два источника: напрямую украинские издания и широкий поиск по мировым.
    Одного запроса по слову Ukraine не хватает, блок оставался полупустым."""
    EXCLUDE_RUSSIA_FOCUS = [
        "russia", "kremlin", "putin", "russian army", "russian forces",
        "moscow", "russian troops", "russian military"
    ]

    filtered = []

    # Украинские издания пишут про Украину по определению, поэтому проверку
    # на количество упоминаний страны к ним не применяем
    for feed_url, feed_name in UA_FEEDS:
        for a in fetch_feed(feed_url, feed_name):
            if is_relevant(a, skip_source_check=True):
                filtered.append(a)

    # Мировые издания: тут проверка на упоминания и на российский фокус нужна
    for a in newsapi_everything(
        {"q": "Ukraine OR Ukrainian OR Kyiv OR Zelensky", "pageSize": 50},
        "мировые про Украину"
    ):
        if not is_relevant(a, require_ukraine=True, skip_source_check=True):
            continue
        title = (a.get("title") or "").lower()
        description = (a.get("description") or "").lower()
        text = title + " " + description
        russia_count = sum(1 for w in EXCLUDE_RUSSIA_FOCUS if w in text)
        if russia_count >= 2 and ukraine_mentions(text) < 2:
            log(f"Пропускаю российский фокус: {a.get('title', '')[:50]}")
            continue
        filtered.append(a)

    filtered = deduplicate_articles(filtered)
    log(f"Украинские новости: найдено {len(filtered)} после фильтрации")
    filtered = select_top_articles(filtered, count - RESERVE, "жизнь Украины: политика, экономика, города, люди")
    return filtered[:count]


def get_kharkiv_news():
    """Ищем и по всем изданиям, и отдельно по украинским: харьковские сюжеты
    мировая пресса берёт редко, а местные издания пишут о них постоянно."""
    candidates = newsapi_everything(
        {"q": "Kharkiv OR Kharkov", "pageSize": 40}, "Харьков, все издания"
    )
    for feed_url, feed_name in UA_FEEDS:
        candidates += fetch_feed(feed_url, feed_name)

    articles = [a for a in candidates if is_relevant(a, require_kharkiv=True, skip_source_check=True)]
    articles = deduplicate_articles(articles)
    # A story about Kharkiv first; a war digest that names Kharkiv only in
    # its description took the slot on 05.11.2026
    articles.sort(key=lambda a: not re.search(r"kharki?v|kharkov", (a.get("title") or "").lower()))
    if articles:
        log(f"Харьков: найдена новость: {articles[0].get('title', '')[:50]}")
        return articles[0]
    log("Харьков: новостей не найдено")
    return None


def fetch_og_image(url):
    """Preview picture from the article page, for feeds without images
    (TechCrunch publishes none in its feed)"""
    try:
        resp = requests.get(
            url,
            timeout=10,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/126.0 Safari/537.36"
            }
        )
        if resp.status_code != 200:
            return ""
        head = resp.text[:300000]
        m = (re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', head)
             or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', head))
        return html.unescape(m.group(1)) if m else ""
    except Exception:
        return ""


def get_ai_feed_articles():
    """Fresh AI stories from the quality feeds, pictures filled in"""
    cutoff = now_utc - timedelta(hours=48)
    picked = []
    for feed_url, feed_name in AI_FEEDS:
        for a in fetch_feed(feed_url, feed_name):
            when = parse_published(a.get("publishedAt") or "")
            text = (a["title"] + " " + a["description"]).lower()
            # Cheap checks first: pages are fetched only for real candidates
            if a["url"] in sent_urls or not when or when < cutoff or ai_mentions(text) < 2:
                continue
            if not a["urlToImage"]:
                a["urlToImage"] = fetch_og_image(a["url"])
            picked.append(a)
    return picked


def interleave_by_source(articles):
    """Round-robin by outlet: the editor sees only the first 20 candidates,
    and without mixing one outlet that came first would take them all"""
    queues = {}
    for a in articles:
        queues.setdefault(get_domain(a.get("url", "")), []).append(a)
    mixed = []
    while any(queues.values()):
        for queue in queues.values():
            if queue:
                mixed.append(queue.pop(0))
    return mixed


def get_ai_news(count):
    """Quality AI outlets first, NewsAPI adds to them, and second-tier sites
    are used only when both together are not enough"""
    try:
        from_feeds = [a for a in get_ai_feed_articles()
                      if is_relevant(a, require_ai=True, skip_source_check=True)]
        log(f"AI feeds: {len(from_feeds)} candidates from quality outlets")

        articles = newsapi_everything(
            {"q": "artificial intelligence OR AI OR robotics OR machine learning OR ChatGPT "
                  "OR OpenAI OR Anthropic OR Gemini OR neural network",
             "pageSize": 60},
            "AI"
        )
        trusted = [a for a in articles if is_relevant(a, require_ai=True)]
        candidates = deduplicate_articles(from_feeds + trusted)
        log(f"AI news: {len(candidates)} candidates from quality and trusted outlets")

        if len(candidates) < count + 2:
            log("Not enough quality AI candidates, adding second-tier outlets")
            known = {a.get("url") for a in candidates}
            extra = [a for a in articles
                     if a.get("url") not in known
                     and is_relevant(a, require_ai=True, skip_source_check=True)]
            candidates = deduplicate_articles(candidates + extra)

        candidates = interleave_by_source(candidates)
        log(f"AI news: {len(candidates)} candidates after filtering")
        candidates = select_top_articles(
            candidates, count - RESERVE,
            "искусственный интеллект: модели, компании, исследования, влияние ИИ на общество"
        )
        return candidates[:count]
    except Exception as e:
        log(f"Ошибка получения AI новостей: {e}")
        return []


def build_ukraine_block(count):
    """Возвращает (кандидаты, сколько публиковать).
    Харьковская новость ставится третьей, чтобы попасть в выпуск обязательно,
    запасные украинские статьи идут после неё."""
    ukraine = get_ukraine_news(count + RESERVE)
    kharkiv = get_kharkiv_news()

    if kharkiv:
        # The Kharkiv story is mandatory, so on overlap drop the general
        # Ukrainian article, not the Kharkiv one
        kharkiv_title = kharkiv.get("title", "")
        ukraine = [
            a for a in ukraine
            if a.get("url") != kharkiv.get("url")
            and not is_same_story(kharkiv_title, a.get("title", ""))
        ]
        candidates = ukraine[:count] + [kharkiv] + ukraine[count:]
        return candidates, count + 1

    return ukraine, count


def send_news_block(articles, needed, header=None, add_goodbye=False, block_name=""):
    """Сначала готовим тексты всех новостей, и только потом публикуем.
    Так заголовок блока не уходит в канал, если новостей в итоге нет."""
    if not articles:
        msg = f"⚠️ Блок <b>{esc(block_name)}</b> ({today_str}): новостей не найдено!"
        log(msg)
        tg_notify_me(msg)
        return

    # The same event already published in a nearby block goes out of the list
    articles = drop_repeats(articles)

    # ── Этап подготовки: анализируем, неудачные пропускаем ──
    posts = []
    for article in articles:
        if len(posts) >= needed:
            break
        title        = article.get("title", "").split(" - ")[0].strip()
        description  = article.get("description", "")
        source_name  = article.get("source", {}).get("name", "Unknown")
        published_at = article.get("publishedAt")
        article_url  = article.get("url", "")

        log(f"Обрабатываю: {title[:60]} | {article_url[:70]}")
        result = analyze(title, description, source_name, published_at, article_url)
        if result is None:
            continue
        posts.append((article, result))

    if not posts:
        msg = f"⚠️ Блок <b>{esc(block_name)}</b> ({today_str}): ни одна новость не обработалась, проверь Groq!"
        log(msg)
        tg_notify_me(msg)
        return

    # ── Этап публикации ──
    if header:
        tg_text(header)
        time.sleep(2)

    for i, (article, (title_ru, body)) in enumerate(posts):
        title       = article.get("title", "").split(" - ")[0].strip()
        image_url   = article.get("urlToImage")
        source_name = article.get("source", {}).get("name", "Unknown")
        article_url = article.get("url", "")

        is_last = (i == len(posts) - 1)
        goodbye = "\n\n✅ Это все новости на сегодня. Хорошего вечера! 🙂" if (add_goodbye and is_last) else ""

        sent = False
        if image_url:
            # Основной формат: фото крупным превью над развёрнутым текстом
            message = build_message(title_ru, body, source_name, article_url, goodbye, 4096)
            sent = tg_message_with_preview(message, image_url)
            if not sent:
                # Запасной формат: классическое фото с подписью
                caption = build_message(title_ru, body, source_name, article_url, goodbye, 1024)
                sent = tg_photo_with_caption(image_url, caption)
        if not sent:
            message = build_message(title_ru, body, source_name, article_url, goodbye, 4096)
            sent = tg_text(message)

        if sent:
            save_sent_url(article_url, sent_urls)
            remember_story(title, article.get("description", ""))
        else:
            log(f"Новость не отправилась ни одним способом: {title[:60]}")

        if not is_last:
            log(f"Пауза {PAUSE_BETWEEN} секунд...")
            time.sleep(PAUSE_BETWEEN)


log(f"=== Запуск блока: {BLOCK} (тест: {TEST_MODE}) ===")
story_memory = load_story_memory()

# ── УТРЕННИЙ БЛОК 08:00 ──
if BLOCK == "morning":
    world = get_world_news(4 + RESERVE)
    ukraine_candidates, ukraine_needed = build_ukraine_block(2)

    send_news_block(world, 4, header=f"🌍 <b>УТРЕННИЙ ОБЗОР НОВОСТЕЙ</b>\n{today_str}", block_name="Утренний мир")
    if ukraine_candidates:
        send_news_block(ukraine_candidates, ukraine_needed, header="🇺🇦 <b>НОВОСТИ УКРАИНЫ</b>", block_name="Утренняя Украина")

# ── AI БЛОК 10:00 ──
elif BLOCK == "ai_morning":
    ai_news = get_ai_news(AI_COUNT + RESERVE)
    send_news_block(ai_news, AI_COUNT, header=f"🤖 <b>AI NEWS</b>\n{today_str}", block_name="AI утро")

# ── ДНЕВНОЙ БЛОК 13:00 ──
elif BLOCK == "midday":
    world = get_world_news(4 + RESERVE)
    send_news_block(world, 4, header=f"🌍 <b>ДНЕВНОЙ ОБЗОР НОВОСТЕЙ</b>\n{today_str}", block_name="Дневной мир")

# ── ВЕЧЕРНИЙ БЛОК 18:00 ──
elif BLOCK == "evening":
    world = get_world_news(4 + RESERVE)
    ukraine_candidates, ukraine_needed = build_ukraine_block(2)

    send_news_block(world, 4, header=f"🌍 <b>ВЕЧЕРНИЙ ОБЗОР НОВОСТЕЙ</b>\n{today_str}", block_name="Вечерний мир")
    if ukraine_candidates:
        send_news_block(ukraine_candidates, ukraine_needed, header="🇺🇦 <b>НОВОСТИ УКРАИНЫ</b>", block_name="Вечерняя Украина")

# ── AI БЛОК 20:00 ──
elif BLOCK == "ai_evening":
    ai_news = get_ai_news(AI_COUNT + RESERVE)
    send_news_block(ai_news, AI_COUNT, header=f"🤖 <b>AI NEWS</b>\n{today_str}", add_goodbye=True, block_name="AI вечер")

trim_sent_urls()
trim_story_memory()
log(f"=== Блок {BLOCK} завершён ===")
trim_log()
