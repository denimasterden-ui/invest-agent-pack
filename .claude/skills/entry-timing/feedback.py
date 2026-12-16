"""Обратная связь из Telegram (без LLM): сообщения Дениса боту → журнал для Пульса и «Ретро дня».

  python feedback.py poll        # cron: забрать новые сообщения чата, записать в FEEDBACK_FILE, коротко подтвердить
  python feedback.py new         # JSON: ещё не разобранные (Пульс/Ретро разбирают и помечают)
  python feedback.py done --ids 12,13

Берутся только сообщения из TG_CHAT_ID (личный чат с ботом). Вебхук у бота не должен быть включён —
иначе getUpdates не работает. Разбор (сделка, оценка Пульса, идея) — суждение Claude, здесь только транспорт.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
FEEDBACK = Path(os.environ.get("FEEDBACK_FILE", Path.home() / ".cache/invest-news/feedback.jsonl"))
OFFSET = FEEDBACK.with_suffix(".offset")
DONE = FEEDBACK.with_suffix(".done")
POLL = FEEDBACK.with_suffix(".poll")   # отметка «поллер жив» для health.py


def api(method, **params):
    token = os.environ["TG_BOT_TOKEN"]
    req = urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}",
                                 urllib.parse.urlencode(params).encode(), timeout=30)
    return json.loads(req.read())["result"]


def keep(updates, chat):
    """Сообщения нужного чата: {id, ts, text, reply_to} — ответ на сообщение бота (Пульс/Сводку) сохраняет его начало."""
    out = []
    for u in updates:
        m = u.get("message") or u.get("edited_message")
        if not m or str(m["chat"]["id"]) != str(chat) or not m.get("text"):
            continue
        r = m.get("reply_to_message") or {}
        out.append({"id": m["message_id"], "ts": datetime.fromtimestamp(m["date"], timezone.utc).isoformat(timespec="minutes"),
                    "text": m["text"], **({"reply_to": (r.get("text") or "")[:120]} if r else {})})
    return out


def rows():
    return [json.loads(x) for x in FEEDBACK.read_text().splitlines() if x.strip()] if FEEDBACK.exists() else []


def main(argv):
    cmd = argv[0] if argv else "new"
    if cmd == "poll":
        sys.path.insert(0, str(HERE))
        import news_queue
        news_queue.load_env()
        off = int(OFFSET.read_text()) if OFFSET.exists() else 0
        ups = api("getUpdates", offset=off, timeout=0)
        got = keep(ups, os.environ["TG_CHAT_ID"])
        FEEDBACK.parent.mkdir(parents=True, exist_ok=True)
        if got:
            with FEEDBACK.open("a") as fh:
                for g in got:
                    fh.write(json.dumps(g, ensure_ascii=False) + "\n")
            news_queue.send(f"📝 Принял {len(got)} — разберу в ближайшем Пульсе, итог дня — в Ретро.", silent=True)
        if ups:
            OFFSET.write_text(str(ups[-1]["update_id"] + 1))
        POLL.write_text(datetime.now(timezone.utc).isoformat(timespec="minutes"))
        print(f"новых сообщений {len(got)}")
        return 0
    done = set(json.loads(DONE.read_text())) if DONE.exists() else set()
    if cmd == "new":
        print(json.dumps([r for r in rows() if r["id"] not in done], ensure_ascii=False, indent=1))
        return 0
    if cmd == "done":
        ids = {int(i) for i in argv[argv.index("--ids") + 1].split(",") if i}
        DONE.write_text(json.dumps(sorted(done | ids)))
        print(f"разобрано {len(ids)}")
        return 0
    raise SystemExit(f"неизвестная команда {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
