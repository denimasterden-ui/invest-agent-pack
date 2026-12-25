"""Обратная связь из Telegram (без LLM): сообщения Дениса боту → журнал для Пульса и «Ретро дня».

  python feedback.py poll        # cron: забрать новые сообщения чата, записать в FEEDBACK_FILE, коротко подтвердить
  python feedback.py new         # JSON: ещё не разобранные (Пульс/Ретро разбирают и помечают)
  python feedback.py done --ids 12,13
  python feedback.py cmd         # одна команда на stdin → ответ: так её передаёт чат торговли

Telegram и чат проходят один разбор — execute. Команды охраны («смотрю…», «взял…», «стоп…», «закрыл…», «снять…», «охрана», «что по бумагам», «повторы вкл|выкл») —
rt_watch.handle,
«что изменилось [за N дней | за неделю]» — dynamics.ask,
«да <событие>» / «нет <событие>» по черновику вердикта — hq.answer:
ответ — в чат, сделка — в TRADES_FILE; в журнал обратной связи они идут уже разобранными.
Берутся только сообщения из TG_CHAT_ID (личный чат с ботом). Вебхук у бота не должен быть включён —
иначе getUpdates не работает. Разбор (сделка, оценка Пульса, идея) — суждение Claude, здесь только транспорт.
"""
import fcntl
import json
import os
import sys
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
FEEDBACK = Path(os.environ.get("FEEDBACK_FILE", Path.home() / ".cache/invest-news/feedback.jsonl"))
OFFSET = FEEDBACK.with_suffix(".offset")
DONE = FEEDBACK.with_suffix(".done")
POLL = FEEDBACK.with_suffix(".poll")   # отметка «поллер жив» для health.py
LOCK = FEEDBACK.with_suffix(".lock")   # охрану и журнал сделок одновременно правит кто-то один: Telegram или чат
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
    """Вход — новая строка; выход (без id: «exit» — полный, «exits» — части) — в последнюю открытую сделку по тикеру."""
    rows_ = [json.loads(x) for x in TRADES.read_text().splitlines() if x.strip()] if TRADES.exists() else []
    if "id" in t:
        rows_.append(t)
    else:
        for r in reversed(rows_):
            if r["ticker"] == t["ticker"] and not (r.get("exit") or {}).get("ts"):
                r.update({k: t[k] for k in ("exits", "exit") if k in t})
                break
        else:
            return
    TRADES.parent.mkdir(parents=True, exist_ok=True)
    TRADES.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_))


@contextmanager
def alone():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def execute(text):
    """Команда Дениса → ответ (сделка записана в журнал); не команда → None."""
    import dynamics
    import hq
    import rt_watch
    with alone():
        if ans := dynamics.ask(text) or hq.answer(text):
            return ans
        reply, trade = rt_watch.handle(text) or (None, None)
        if trade:
            journal_trade(trade)
        return reply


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
        import rt_watch
        free, cmds = [], []
        for g in got:
            reply = execute(g["text"])
            if reply is None:
                free.append(g)
                continue
            news_queue.send(reply)
            cmds.append(g["id"])
        if got:
            with FEEDBACK.open("a") as fh:
                for g in got:
                    fh.write(json.dumps({**g, **({"cmd": True} if g["id"] in cmds else {})}, ensure_ascii=False) + "\n")
        if cmds:
            done = set(json.loads(DONE.read_text())) if DONE.exists() else set()
            DONE.write_text(json.dumps(sorted(done | set(cmds))))
        with alone():
            cards = rt_watch.recompute_cards()        # карточки метода дня — пересчёт на открытии
        for text in cards:
            news_queue.send(text)
        if free:
            news_queue.send(f"📝 Принял {len(free)} — разберу в ближайшем Пульсе, итог дня — в Ретро.", silent=True)
        if ups:
            OFFSET.write_text(str(ups[-1]["update_id"] + 1))
        POLL.write_text(datetime.now(timezone.utc).isoformat(timespec="minutes"))
        print(f"новых сообщений {len(got)}")
        return 0
    if cmd == "cmd":
        text = sys.stdin.read().strip()
        reply = execute(text) if text and "\n" not in text else None
        print(reply or "✗ не команда. По одной строке: смотрю XYZ [зона 95-98 слом 90] · взял XYZ 105C 16.01 x2 @3.20 стоп 97 тейк 104 [перенос нет] · "
                       "стоп XYZ 98 · закрыл XYZ [N] @2.70 · снять XYZ · охрана · что по бумагам · что по XYZ · повторы вкл|выкл · да/нет <событие>")
        return 0 if reply else 2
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
