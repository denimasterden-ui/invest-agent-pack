"""Очередь срочного и публикация в Telegram через Claude (без LLM на сервере).

Детектор (news_watch.py --queue) помечает срочные сюжеты; здесь они отдаются вместе с признаками
бумаги из табло (метки, Base, P/IV15, группа). Claude, когда Денис онлайн, переводит и разбирает,
затем публикует готовый русский текст этим же скриптом — токен бота остаётся на сервере.

  python news_queue.py pending [--hours 24]          # JSON: неопубликованное срочное + признаки
  python news_queue.py digest 18                     # JSON: сюжеты за N ч (≥2 ист.) + признаки — для сводки
  python news_queue.py publish --ids a,b [--outbox f1,f2] [--silent] [--tag retro] [--dry] < text.txt  # отправить и пометить
  python news_queue.py mark --ids c,d                # шум: убрать из очереди без отправки
  python news_queue.py flush --older 15              # досылка: ящик, не забранный «Пульсом» за N мин

Ящик (OUTBOX): светофор и сторож уровней кладут сюда отчёт слота сессии (TG_OUTBOX). «Пульс» Claude
забирает его вместе с новостями одним сообщением (publish --outbox …); не забрал — досылает flush.
Слоты после закрытия не досылаются: их читает Итог дня, через 2 часа flush их убирает.
"""
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import at_close, clock, wrong_dates

HERE = Path(__file__).parent
STORIES = Path.home() / ".cache" / "invest-news" / "stories.json"
ITOG_MAX = 3900
PUBLISHED = Path.home() / ".cache" / "invest-news" / "published.json"
DELIVERIES = Path.home() / ".cache" / "invest-news" / "deliveries.jsonl"   # кто отправил слот — для health.py / «Ретро»
SENT = HERE / "sent.jsonl"      # каждое ушедшее сообщение — для сверки дня, чата и «Ретро»; рядом со скриптом: сервису охраны ~/.cache закрыт на запись
BOARD = Path(os.environ.get("BOARD_FILE", HERE / "board.json"))
OUTBOX = Path(os.environ.get("TG_OUTBOX", HERE / "outbox"))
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


def outbox_items():
    return [{"file": f.name, "text": f.read_text()} for f in sorted(OUTBOX.glob("*.txt"))] if OUTBOX.exists() else []


def stale_outbox(now, minutes):
    """Файлы ящика старше N минут — «Пульс» их не забрал (мак выключен/Claude не запущен)."""
    if not OUTBOX.exists():
        return []
    cutoff = now.timestamp() - minutes * 60
    return [f for f in sorted(OUTBOX.glob("*.txt")) if f.stat().st_mtime < cutoff]


def after_close(name):
    """Слот из имени файла (YYYYMMDDTHHMM, время ET) — не раньше закрытия: Пульса уже нет, файл читает Итог дня."""
    m = re.match(r"(\d{8})T(\d\d)(\d\d)-", name)
    return bool(m) and f"{m[2]}:{m[3]}" >= at_close("16:00", datetime.strptime(m[1], "%Y%m%d").date())


def parts(text, limit=4000):
    """Длинный текст → части не длиннее limit, по границам блоков: Telegram режет хвост молча (24.12 — Итог дня на 4800 знаков)."""
    out = [""]
    for block in text.split("\n\n"):
        for piece in [block[i:i + limit] for i in range(0, len(block), limit)] or [""]:
            if out[-1] and len(out[-1]) + 2 + len(piece) > limit:
                out.append(piece)
            else:
                out[-1] = f"{out[-1]}\n\n{piece}" if out[-1] else piece
    return out


def send(text, silent=False, **meta):
    """Отправить и записать в журнал: время, источник (meta source, иначе имя скрипта), бумага и вид, если известны, текст."""
    for i, p in enumerate(parts(text)):
        post(p, silent or i > 0)              # продолжение — без второго звука
    try:
        SENT.parent.mkdir(parents=True, exist_ok=True)
        with SENT.open("a") as fh:
            fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "source": Path(sys.argv[0]).stem, **meta, "text": text}, ensure_ascii=False) + "\n")
    except OSError as e:                      # журнал не важнее сообщения
        print(f"журнал отправленного: {e}", file=sys.stderr)


def sent_rows():
    return [json.loads(x) for x in SENT.read_text().splitlines() if x.strip()] if SENT.exists() else []


def post(text, silent):
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    if not (token and chat):
        raise SystemExit("нет TG_BOT_TOKEN/TG_CHAT_ID")
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                           urllib.parse.urlencode({"chat_id": chat, "text": text,
                                                   "disable_web_page_preview": "true",
                                                   "disable_notification": "true" if silent else "false"}).encode(),
                           timeout=15)


def log_delivery(now, how, outbox, tag=None):
    DELIVERIES.parent.mkdir(parents=True, exist_ok=True)
    with DELIVERIES.open("a") as fh:
        fh.write(json.dumps({"ts": now.isoformat(timespec="minutes"), "how": how, "outbox": outbox,
                             **({"tag": tag} if tag else {})}) + "\n")


def stale_minutes(text, now):
    """На сколько минут время в шапке «📊 Пульс HH:MM ET» расходится с now; не Пульс — 0 (22.12 дважды ушёл старый файл)."""
    m = re.match(r"📊 Пульс (\d{1,2}):(\d{2}) ET", text)
    if not m:
        return 0
    et = now.astimezone(ZoneInfo("America/New_York"))
    return abs(et.hour * 60 + et.minute - int(m[1]) * 60 - int(m[2]))


def trade_signals(now):
    """Сделки сегодняшнего дня и сигналы, ушедшие между входом и выходом."""
    import day_check as dc
    from feedback import TRADES
    day = now.astimezone(dc.rw.ET).date()
    trades = [json.loads(x) for x in TRADES.read_text().splitlines() if x.strip()] if TRADES.exists() else []
    return [{"id": t["id"], "ticker": t["ticker"], "signals": dc.signals(t, dc.sent(day))} for t in trades if dc.at(t["entry"]).date() == day]


def denied(text, trades):
    """Строки «сигнала не было» о сделке, по которой сигналы ушли."""
    no = re.compile(r"сигнал\w*[^.;]{0,40}не (?:был|приш|ушл|ушё)|не (?:был|приш)\w*[^.;]{0,20}сигнал|без сигнал", re.I)
    return [(line.strip(), t["signals"]) for line in text.split("\n") for t in trades
            if t["signals"] and re.search(rf"\b{re.escape(t['ticker'])}\b", line) and no.search(line)]


def due_events(now):
    """Данные США, о которых Пульс обязан сказать сейчас (23.12 факт PCE в первый Пульс не попал)."""
    import econ_calendar as ec
    try:
        evs = ec.events(json.loads((HERE / "hq.json").read_text())["events"], minor=True)
        return [e["label"] for e in ec.show(evs, now.astimezone(ec.ET), 0) if e["due"] and e["data"]]
    except (OSError, ValueError, KeyError):
        return []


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
        out = {"now": clock(now), "as_of": board.get("as_of"), "outbox": outbox_items(),
               "items": pending(stories, published, board, now, hours)}
    elif cmd == "digest":
        out = {"as_of": board.get("as_of"), "items": digest(stories, board, now, float(argv[1]))}
    elif cmd == "mark":  # отброшено как шум — убрать из очереди без отправки
        ids = argv[argv.index("--ids") + 1].split(",")
        PUBLISHED.parent.mkdir(parents=True, exist_ok=True)
        PUBLISHED.write_text(json.dumps(sorted(published | {i for i in ids if i})))
        print(f"помечено без отправки {len([i for i in ids if i])}")
        return 0
    elif cmd == "flush":
        minutes = float(argv[argv.index("--older") + 1]) if "--older" in argv else 15
        for f in stale_outbox(now, 120):
            if after_close(f.name):
                f.unlink()
        files = [f for f in stale_outbox(now, minutes) if not after_close(f.name)]
        if not files:
            print("ящик пуст")
            return 0
        load_env()
        send("⚙️ без Claude — автоотправка сервера\n\n" + "\n\n".join(f.read_text() for f in files)
             + "\n\nРешение за тобой, я не советник.")
        for f in files:
            f.unlink()
        log_delivery(now, "server", [f.name for f in files])
        print(f"досылка: {len(files)} из ящика")
        return 0
    elif cmd == "publish":
        ids = [i for i in argv[argv.index("--ids") + 1].split(",") if i] if "--ids" in argv else []
        text = sys.stdin.read().strip()
        if not text:
            raise SystemExit("пустой текст — нечего публиковать")
        if (off := stale_minutes(text, now)) > 20:
            print(f"НЕ ОТПРАВЛЕНО: время в шапке расходится с текущим на {off} мин — это старый файл. Запиши новый текст и повтори")
            return 6
        if text.startswith("📊 Пульс") and "ДАННЫЕ" not in text and (due := due_events(now)):
            print(f"НЕ ОТПРАВЛЕНО: вышли данные ({'; '.join(due)}), а блока ДАННЫЕ нет. Найди факт (или напиши «факт пока не найден») и повтори")
            return 7
        if bad := wrong_dates(text, now):
            print(f"НЕ ОТПРАВЛЕНО: день недели не совпадает с датой — {'; '.join(bad)}. Возьми дату из команды, исправь и повтори")
            return 8
        tag = argv[argv.index("--tag") + 1] if "--tag" in argv else None
        if tag == "retro" and (bad := denied(text, trade_signals(now))):
            print("НЕ ОТПРАВЛЕНО: сигналы были — " + "; ".join(f"{x} → {', '.join(s['at'] + ' ' + s['kind'] for s in y)}" for x, y in bad))
            return 9
        if tag == "itog" and len(text) > ITOG_MAX:
            print(f"НЕ ОТПРАВЛЕНО: {len(text)} знаков, а можно {ITOG_MAX} — иначе сообщение разобьётся на два. Сократи и повтори")
            return 10
        names = [n for n in (argv[argv.index("--outbox") + 1].split(",") if "--outbox" in argv else []) if n]
        if names and not any((OUTBOX / Path(n).name).exists() for n in names):   # мак и сервер: публикует первый
            print("слот уже опубликован (файлов ящика нет) — второй раз не отправляю")
            return 5
        if "--dry" not in argv:
            load_env()
            send(text, silent="--silent" in argv, source=tag or ("pulse" if text.startswith("📊 Пульс") else "claude"))
            PUBLISHED.parent.mkdir(parents=True, exist_ok=True)
            PUBLISHED.write_text(json.dumps(sorted(published | set(ids))))
            for name in (argv[argv.index("--outbox") + 1].split(",") if "--outbox" in argv else []):
                if name and (OUTBOX / Path(name).name).exists():
                    (OUTBOX / Path(name).name).unlink()
            log_delivery(now, "claude", [n for n in (argv[argv.index("--outbox") + 1].split(",") if "--outbox" in argv else []) if n],
                         tag)
        print(f"{'dry: ' if '--dry' in argv else ''}отправлено, помечено {len(ids)}")
        return 0
    else:
        raise SystemExit(f"неизвестная команда {cmd}")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
