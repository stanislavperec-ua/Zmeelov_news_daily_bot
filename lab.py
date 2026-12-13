"""Service lab: experiments that never publish to the channel.
Results go only to the Actions log.

Tasks (env LAB_TASK):
  info     - channel title and public username, Groq models available now
  compare  - translate sample articles with several prompt/model variants
  compare2 - prompt v3, Qwen vs gpt-oss
  regen    - rewrite published articles with the bot's current pipeline
  dedup    - the repeat filter on real December blocks
  proof    - the proofreading pass on texts with known mistakes
"""
import os
import sys
import json
import requests

TASK = os.environ.get("LAB_TASK", "info")


def channel_info():
    token = os.environ["TELEGRAM_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    r = requests.get(f"https://api.telegram.org/bot{token}/getChat",
                     params={"chat_id": chat}, timeout=15).json()
    res = r.get("result", {})
    print("CHANNEL title:", res.get("title"))
    print("CHANNEL username:", res.get("username"))


def groq_models():
    key = os.environ["GROQ_API_KEY"]
    r = requests.get("https://api.groq.com/openai/v1/models",
                     headers={"Authorization": f"Bearer {key}"}, timeout=15).json()
    for m in sorted(r.get("data", []), key=lambda m: m.get("id", "")):
        print("MODEL", m.get("id"), "| ctx", m.get("context_window"), "| owner", m.get("owned_by"))


if __name__ == "__main__":
    if TASK == "info":
        channel_info()
        groq_models()
    elif TASK == "compare":
        import lab_compare  # noqa: F401  (runs the comparison on import)
    elif TASK == "compare2":
        import lab_compare2  # noqa: F401
    elif TASK == "regen":
        import lab_regen  # noqa: F401
    elif TASK == "dedup":
        import lab_dedup  # noqa: F401
    elif TASK == "proof":
        import lab_proof  # noqa: F401
    else:
        print("unknown task", TASK)
        sys.exit(1)
