"""Check the proofreading pass (proofread_news) on texts with known mistakes.

Set A: channel posts of 01-13.12.2026 (written by gpt-oss) with the most case,
preposition and agreement mistakes found by proofreading. Set B: the regen
texts of the current pipeline with their blind proofreading. Set C: test
texts of 13.12.2026 with "в свой курорт" and "о применении противника".
For every known mistake the lab tells whether its fragment is gone from the
corrected text. Nothing is published: the result goes only to the Actions log.
"""
import ast
import os
import re
import json
import time
import math
import html
import difflib
from datetime import datetime, timedelta, timezone
from groq import Groq

GRAMMAR = {"падежи и предлоги", "род и согласование"}
CALQUE = "дословный перевод, кальки"

src = open("news_bot.py", encoding="utf-8").read()
ns = {"os": os, "re": re, "time": time, "math": math, "html": html, "difflib": difflib,
      "datetime": datetime, "timedelta": timedelta, "timezone": timezone, "Groq": Groq}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef):
        exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
    elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        try:
            exec(compile(ast.Module([node], []), "news_bot", "exec"), ns)
        except Exception:
            pass
ns["TEST_MODE"] = True
LOG = []
ns["log"] = lambda msg: (LOG.append(msg), print(msg, flush=True))

cases = json.load(open("lab_proof_cases.json", encoding="utf-8"))
stats = {"texts": 0, "edited": 0, "applied": 0, "rejected": 0,
         "grammar": 0, "grammar_gone": 0, "calque": 0, "calque_gone": 0}
started = time.time()
for case in cases:
    title = ns["polish_russian"](case["title"]).rstrip(". ")
    body = ns["polish_russian"](case["body"])
    before = f"{title}\n\n{body}"
    LOG.clear()
    new_title, new_body = ns["proofread_news"](title, body, "")
    after = f"{new_title}\n\n{new_body}"
    applied = [m for m in LOG if m.startswith("Proofreading: ")]
    stats["texts"] += 1
    stats["edited"] += after != before
    stats["applied"] += sum(m.count(" => ") for m in applied)
    stats["rejected"] += sum(m.startswith("Proofreading fix rejected") for m in LOG)
    gone = []
    for e in case["errors"]:
        if e["was"] not in before:
            continue  # already fixed by polishing or quoted loosely
        key = "grammar" if e["kind"] in GRAMMAR else "calque" if e["kind"] == CALQUE else None
        if not key:
            continue
        stats[key] += 1
        if e["was"] not in after:
            stats[key + "_gone"] += 1
            gone.append(f"{e['kind']}: {e['was']}")
    print(f"\n=== CASE {case['id']} | edits: {len(applied) and applied[0].count(' => ')} | known mistakes gone: {len(gone)} ===")
    for g in gone:
        print("  GONE", g)
    if after != before:
        print("=== BEFORE ===\n" + before + "\n=== AFTER ===\n" + after + "\n=== END ===", flush=True)

print(f"\nSUMMARY {json.dumps(stats, ensure_ascii=False)} | minutes: {(time.time() - started) / 60:.1f}")
