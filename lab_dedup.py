"""Check the repeat filter (drop_repeats) on real December 2026 blocks.

For each block the candidates are the posts that really went out in it, and
the memory is what the channel published in the 48 hours before. Known
repeats: the Fujian tunnel fire (6.12 evening), the Saxony-Anhalt vote before
it took place (9.12 midday) and the BepiColombo separation (12.12 evening).
The 9.12 evening post is the vote result, a new turn, so it must stay; the
Merefa strikes of 5 and 6.12 are different events and must stay too.
Headlines that pages did not give are replaced with the channel's Russian ones.
The other blocks show whether the filter drops different events by mistake.
Nothing is published: the result goes only to the Actions log.
"""
import ast
import os
import re
import json
import time
from datetime import datetime, timedelta, timezone
from groq import Groq

KNOWN = {
    "2026-12-06T18": "tunnel fire (AP in the morning, DW in the evening)",
    "2026-12-09T13": "Saxony-Anhalt vote (Al Jazeera in the morning)",
    "2026-12-09T18": "none: the Saxony-Anhalt result is a new turn",
    "2026-12-12T18": "BepiColombo (CNN the day before, CBS now)",
}

src = open("news_bot.py", encoding="utf-8").read()
ns = {"os": os, "re": re, "time": time, "datetime": datetime,
      "timedelta": timedelta, "timezone": timezone, "Groq": Groq}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef):
        exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
    elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        try:
            exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
        except Exception:
            pass
ns["TEST_MODE"] = True
ns["log"] = lambda msg: print(msg, flush=True)


def when(stamp):
    return datetime.fromisoformat(stamp[:16]).replace(tzinfo=timezone.utc)


cases = json.load(open("lab_dedup_cases.json", encoding="utf-8"))
for case in cases:
    run = case["run"]
    ns["now_utc"] = when(run + ":00")
    ns["story_memory"] = [(when(p["time"]), p["title"]) for p in case["published"]]
    ns["story_details"] = {p["title"]: p["desc"] for p in case["published"]}
    articles = [{"title": p["title"], "description": p["desc"], "source": {"name": p["source"]},
                 "publishedAt": p["time"][:19] + "Z"} for p in case["candidates"]]
    print(f"\n=== BLOCK {run} | known repeat: {KNOWN.get(run, 'none')} ===", flush=True)
    for i, a in enumerate(articles, 1):
        print(f"  N{i}. {a['title'][:100]}")
    kept = ns["drop_repeats"](articles)
    dropped = [a["title"] for a in articles if a not in kept]
    print(f"RESULT {run}: dropped {len(dropped)} of {len(articles)}")
    time.sleep(30)  # stay inside the per-minute token limit
