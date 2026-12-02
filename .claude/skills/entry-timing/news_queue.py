"""Очередь срочного и публикация в Telegram через Claude (без LLM на сервере).

Детектор (news_watch.py --queue) помечает срочные сюжеты; здесь они отдаются вместе с признаками
бумаги из табло (метки, Base, P/IV15, группа). Claude, когда Денис онлайн, переводит и разбирает,
затем публикует готовый русский текст этим же скриптом — токен бота остаётся на сервере.

  python news_queue.py pending [--hours 24]          # JSON: неопубликованное срочное + признаки
  python news_queue.py digest 18                     # JSON: сюжеты за N ч (≥2 ист.) + признаки — для сводки
  python news_queue.py publish --ids a,b [--dry] < text.txt   # отправить текст и пометить сюжеты
  python news_queue.py mark --ids c,d                # шум: убрать из очереди без отправки
"""
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
STORIES = Path.home() / ".cache" / "invest-news" / "stories.json"
PUBLISHED = Path.home() / ".cache" / "invest-news" / "published.json"
BOARD = Path(os.environ.get("BOARD_FILE", HERE / "board.json"))
SIGN_KEYS = ("price", "chg_pct", "signal_label", "base_label", "p_iv15", "group")


def sid(s):
    return hashlib.sha1((s["title"] + s["first_seen"]).encode()).hexdigest()[:10]


def signs(board, keys):
    by = {r["ticker"]: r for r in board.get("tickers", [])}
    return {k: {f: by[k].get(f) for f in SIGN_KEYS} for k in keys if k in by}


def row(s, board):
    return {"id": sid(s), "keys": s["keys"], "title": s["title"], "sources": s["sources"],
            "n": len([x for x in s["sources"] if x != "первоисточник"]), "primary": s["primary"],
            "link": s["links"][0] if s.get("links") else "", "published": s["published"],
            "first_seen": s["first_seen"], "loud": s.get("loud", False), "signs": signs(board, s["keys"])}


def pending(stories, published, board, now, hours=24):
    cutoff = now - timedelta(hours=hours)
    return [row(s, board) for s in stories
            if s.get("pushed") and sid(s) not in published and datetime.fromisoformat(s["pushed"]) >= cutoff]


def digest(stories, board, now, hours, min_n=2):
    cutoff = now - timedelta(hours=hours)
    rs = [row(s, board) for s in stories if datetime.fromisoformat(s["first_seen"]) >= cutoff]
    return sorted([r for r in rs if r["n"] >= min_n or r["primary"]], key=lambda r: -r["n"])


def send(text):
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    if not (token and chat):
        raise SystemExit("нет TG_BOT_TOKEN/TG_CHAT_ID")
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                           urllib.parse.urlencode({"chat_id": chat, "text": text[:4000],
                                                   "disable_web_page_preview": "true"}).encode(), timeout=15)


def load_env():
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def main(argv):
    now = datetime.now(timezone.utc)
    stories = json.loads(STORIES.read_text()) if STORIES.exists() else []
    published = set(json.loads(PUBLISHED.read_text())) if PUBLISHED.exists() else set()
    board = json.loads(BOARD.read_text()) if BOARD.exists() else {}
    cmd = argv[0] if argv else "pending"
    if cmd == "pending":
        hours = float(argv[argv.index("--hours") + 1]) if "--hours" in argv else 24
        out = {"as_of": board.get("as_of"), "items": pending(stories, published, board, now, hours)}
    elif cmd == "digest":
        out = {"as_of": board.get("as_of"), "items": digest(stories, board, now, float(argv[1]))}
    elif cmd == "mark":  # отброшено как шум — убрать из очереди без отправки
        ids = argv[argv.index("--ids") + 1].split(",")
        PUBLISHED.parent.mkdir(parents=True, exist_ok=True)
        PUBLISHED.write_text(json.dumps(sorted(published | {i for i in ids if i})))
        print(f"помечено без отправки {len([i for i in ids if i])}")
        return 0
    elif cmd == "publish":
        ids = [i for i in argv[argv.index("--ids") + 1].split(",") if i] if "--ids" in argv else []
        text = sys.stdin.read().strip()
        if not text:
            raise SystemExit("пустой текст — нечего публиковать")
        if "--dry" not in argv:
            load_env()
            send(text)
            PUBLISHED.parent.mkdir(parents=True, exist_ok=True)
            PUBLISHED.write_text(json.dumps(sorted(published | set(ids))))
        print(f"{'dry: ' if '--dry' in argv else ''}отправлено, помечено {len(ids)}")
        return 0
    else:
        raise SystemExit(f"неизвестная команда {cmd}")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
