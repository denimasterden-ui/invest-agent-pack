"""Сверка дня (без LLM): что ушло в Telegram против факта. Ретро выводит расхождения первыми.

  python day_check.py [YYYY-MM-DD]     # JSON: mismatches, trades — сигналы между входом и выходом, not_covered

Берёт журнал отправленного (news_queue.SENT), сделки (TRADES_FILE) и минутные котировки. Ищет:
  extremum — «ожидаемый хай/лой» уже пройден к моменту отправки;
  pnl      — P/L в сообщении не сходится с P/L от настоящей цены входа;
  window   — сигнал входа позже 30 минут до закрытия, любой сигнал или Пульс после закрытия;
  date     — день недели не совпадает с датой.
"""
import json
import re
import sys
from datetime import date, datetime

import news_queue
import rt_watch as rw
from market_days import at_close, wrong_dates

ENTRY = {"zone", "entry", "bottom", "almost", "window"}
NOT_COVERED = ["движок режима: шлёт сам, мимо общей отправки", "аварийные строки cron, когда скрипт упал целиком"]
at = lambda x: datetime.fromisoformat(x["ts"]).astimezone(rw.ET)
first = lambda x: x["text"].strip().split("\n")[0]


def sent(day):
    rows = map(json.loads, news_queue.SENT.read_text().splitlines()) if news_queue.SENT.exists() else ()
    return [x for x in rows if at(x).date() == day]


def signals(trade, messages):
    """Сигналы по бумаге сделки от входа до выхода (выхода нет — до конца дня входа)."""
    start = at(trade["entry"])
    out = trade.get("exit") or {}
    end = at(out) if out.get("ts") else start.replace(hour=23, minute=59)
    return [{"at": f"{at(m):%H:%M}", "kind": m["kind"], "text": first(m)} for m in messages
            if m.get("kind") and m.get("ticker") == trade["ticker"] and start <= at(m).replace(second=0, microsecond=0) <= end]


def held(trades, m):
    """Сделка, о которой сообщение: последняя открытая на тот момент → с оставшимся количеством."""
    now = at(m).replace(second=0, microsecond=0)
    for t in reversed(trades):
        out = (t.get("exit") or {}).get("ts")
        if t["ticker"] == m.get("ticker") and t["entry"].get("price") and t["entry"].get("spot") and at(t["entry"]) <= now and not (out and datetime.fromisoformat(out) < now):
            gone = sum(x["qty"] for x in t.get("exits", []) if datetime.fromisoformat(x["ts"]) < now)
            return {**t, **t["entry"], "set": t["entry"]["ts"], "qty": t["qty"] - gone}


def mismatches(messages, trades, minutes):
    """minutes — минутные снимки tv_quotes.py: {ts, hl: {тикер: [хай, лой]}}."""
    out = []
    for m in messages:
        now, line, kind = at(m), first(m), m.get("kind")
        add = lambda what, fact: out.append({"at": f"{now:%H:%M}", "what": what, "text": line, "fact": fact})
        t = m.get("ticker") or (re.search(r"[A-Z^][A-Z0-9.=-]*(?=:| )", line) or [None])[0]
        if x := re.search(r"ожидаем\w+ (ха|ло)\w* дня ≈?(\d+(?:\.\d+)?)", line):
            hl = next((r["hl"][t] for r in reversed(minutes) if datetime.fromisoformat(r["ts"]) <= now and t in r.get("hl", {})), None)
            level, high = float(x[2]), x[1] == "ха"
            if hl and (hl[0] > level if high else hl[1] < level):
                add("extremum", f"{'хай' if high else 'лой'} дня к этому времени уже {hl[0] if high else hl[1]:g}")
        if (x := re.search(r"· (\d+(?:\.\d+)?)\b.*P/L ≈?([+-][\d,]+)\$", line)) and kind and (p := held(trades, m)):
            real, said = rw.option_pnl(p, float(x[1]), now), int(x[2].replace(",", ""))
            if abs(real - said) > max(30, 0.02 * p["price"] * p["qty"] * (1 if p["kind"] == "stock" else 100)):
                add("pnl", f"от входа @{p['price']:g} при бумаге {p['spot']:g} — {real:+,.0f}$")
        hm, over = f"{now:%H:%M}", at_close("16:00", now.date())
        if not (t or "").endswith("-USD"):
            if hm >= over and (kind or line.startswith("📊 Пульс")):
                add("window", f"закрытие было в {over} ET")
            elif hm >= at_close("15:30", now.date()) and (kind in ENTRY or kind == "pattern" or line.startswith("👁")):
                add("window", "вход позже 30 минут до закрытия")
        for w in wrong_dates(m["text"], now):
            out.append({"at": hm, "what": "date", "text": w, "fact": line})
    return out


def main(argv):
    from feedback import TRADES
    day = date.fromisoformat(argv[0]) if argv else datetime.now(rw.ET).date()
    read = lambda f: [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []
    messages, trades = sent(day), read(TRADES)
    today = [t for t in trades if at(t["entry"]).date() == day]
    print(json.dumps({"day": day.isoformat(), "sent": len(messages),
                      "mismatches": mismatches(messages, trades, read(rw.MINUTES / f"{day}.jsonl")),
                      "trades": [{"id": t["id"], "signals": signals(t, messages)} for t in today],
                      "not_covered": NOT_COVERED}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
