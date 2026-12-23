"""Обратная связь из Telegram (без LLM): сообщения Дениса боту → журнал для Пульса и «Ретро дня».

  python feedback.py poll        # cron: забрать новые сообщения чата, записать в FEEDBACK_FILE, коротко подтвердить
  python feedback.py new         # JSON: ещё не разобранные (Пульс/Ретро разбирают и помечают)
  python feedback.py done --ids 12,13

Строгие команды охраны («смотрю…», «взял…», «закрыл…», «снять…», «охрана») разбирает rt_watch.handle сразу,
«что изменилось [за N дней | за неделю]» — dynamics.ask,
«да <событие>» / «нет <событие>» по черновику вердикта — hq.answer:
ответ — в чат, сделка — в TRADES_FILE; в журнал обратной связи они идут уже разобранными.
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
TRADES = Path(os.environ.get("TRADES_FILE", FEEDBACK.parent / "trades.jsonl"))   # журнал сделок (вне пака)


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


def journal_trade(t):
    """Вход — новая строка; выход («exit» без id) — в последнюю открытую сделку по тикеру."""
    rows_ = [json.loads(x) for x in TRADES.read_text().splitlines() if x.strip()] if TRADES.exists() else []
    if "id" in t:
        rows_.append(t)
    else:
        for r in reversed(rows_):
            if r["ticker"] == t["ticker"] and not (r.get("exit") or {}).get("ts"):
                r["exit"] = t["exit"]
                break
        else:
            return
    TRADES.parent.mkdir(parents=True, exist_ok=True)
    TRADES.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_))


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
        import dynamics
        import hq
        import rt_watch
        free, cmds = [], []
        for g in got:
            ans = dynamics.ask(g["text"]) or hq.answer(g["text"])
            res = (ans, None) if ans else rt_watch.handle(g["text"])
            if res is None:
                free.append(g)
                continue
            reply, trade = res
            news_queue.send(reply)
            if trade:
                journal_trade(trade)
            cmds.append(g["id"])
        if got:
            with FEEDBACK.open("a") as fh:
                for g in got:
                    fh.write(json.dumps({**g, **({"cmd": True} if g["id"] in cmds else {})}, ensure_ascii=False) + "\n")
        if cmds:
            done = set(json.loads(DONE.read_text())) if DONE.exists() else set()
            DONE.write_text(json.dumps(sorted(done | set(cmds))))
        for text in rt_watch.recompute_cards():       # карточки метода дня — пересчёт на открытии
            news_queue.send(text)
        if free:
            news_queue.send(f"📝 Принял {len(free)} — разберу в ближайшем Пульсе, итог дня — в Ретро.", silent=True)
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
