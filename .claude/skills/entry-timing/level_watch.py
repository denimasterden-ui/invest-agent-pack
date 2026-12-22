"""Сторож размеченных уровней (~/.cache/invest-regime/levels.json): пересёк — пуш с планом по позиции.

Уровни ставятся в чате при разборе entry-timing и записываются в levels.json.
Каждый срабатывает один раз (состояние — ~/.cache/invest-regime/levels_state.json).
  basis=close  — только по закрытию дня (внутри сессии смотрит вчерашний бар);
  basis=touch  — по максимуму/минимуму текущего дня;
  kind=time    — к дедлайну условие не выполнено.
  kind=clock   — напоминание в день deadline после времени at (ET), с текущей ценой: «15:30 — решение по переносу».
Позиция (поле position) со стопом basis=close: если внутри дня цена уже за уровнем — предупреждение раз в день
(решится на закрытии). Сигналы по позиции и clock идут в Telegram сразу, остальные — в ящик «Пульса».
Решение по сигналу — за человеком; сторож только напоминает план.

  python level_watch.py            # проверка + пуш в Telegram, если заданы TG_BOT_TOKEN/TG_CHAT_ID
  python level_watch.py --dry      # проверка без записи состояния и пуша
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import at_close

HERE = Path(__file__).parent
# Уровни с позициями — личные данные, вне репо пака. На сервере — путь через LEVELS_FILE.
LEVELS = Path(os.environ.get("LEVELS_FILE", Path.home() / ".cache" / "invest-regime" / "levels.json"))
STATE = Path.home() / ".cache" / "invest-regime" / "levels_state.json"
ET = ZoneInfo("America/New_York")
ICON = {"trigger": "🟢", "invalidation": "🔴", "time": "⏳", "clock": "⏰"}


def direct(lv):
    """Сигнал не ждёт слота «Пульса»: по позиции или напоминание по времени."""
    return bool(lv.get("position")) or lv.get("kind") == "clock"


def evaluate(levels, bars, now_et, fired):
    """bars: {ticker: DataFrame[High, Low, Close, Volume] по дням}. Возвращает [(уровень, факт, ключ)].
    Ключ = id (уровень сожжён) или id@дата (пробой без объёма: молчит до следующего бара)."""
    hits = []
    session_over = now_et.strftime("%H:%M") >= at_close("16:00", now_et.date())
    for lv in levels:
        if lv["id"] in fired or lv["ticker"] not in bars:
            continue
        df = bars[lv["ticker"]].dropna()
        today_bar = df.index[-1].date() == now_et.date()
        closed = df if (session_over or not today_bar) else df.iloc[:-1]
        # Бары до разметки уровня не считаются: уровень ставят по уже известной истории. Живые проверки (clock,
        # касание, позиция внутри дня) смотрят сегодняшний бар, проверки по закрытию — закрытые (15.12: clock 15:30
        # по уровню, поставленному днём, молчал до 16:07).
        set_day = date.fromisoformat(lv["set"]) if "set" in lv else None
        if set_day and df.index[-1].date() < set_day:
            continue
        closed_ok = not closed.empty and not (set_day and closed.index[-1].date() < set_day)
        if lv["kind"] == "clock":
            if now_et.date() == date.fromisoformat(lv["deadline"]) and now_et.strftime("%H:%M") >= lv["at"]:
                hits.append((lv, f"{lv['at']} ET — цена {df['Close'].iloc[-1]:.2f}", lv["id"]))
            continue
        above = lv["side"] == "above"
        if lv["kind"] == "time":
            if now_et.date() < date.fromisoformat(lv["deadline"]) or not closed_ok:
                continue
            c = closed["Close"].iloc[-1]
            if (c < lv["price"]) if above else (c > lv["price"]):
                hits.append((lv, f"к {lv['deadline']} закрытие {c:.2f} — условие {lv['price']} не выполнено", lv["id"]))
            continue
        if lv["basis"] == "touch":
            if not today_bar:
                continue
            x = df["High"].iloc[-1] if above else df["Low"].iloc[-1]
            if (x >= lv["price"]) if above else (x <= lv["price"]):
                hits.append((lv, f"касание {x:.2f} внутри дня", lv["id"]))
            continue
        if lv.get("position") and today_bar and not session_over and f"{lv['id']}~{now_et:%Y-%m-%d}" not in fired:
            x = df["Close"].iloc[-1]
            if (x > lv["price"]) if above else (x < lv["price"]):
                hits.append((lv, f"⚠ внутри дня {x:.2f} — уже за уровнем по закрытию; решится в 16:00 ET",
                             f"{lv['id']}~{now_et:%Y-%m-%d}"))
        if not closed_ok:
            continue
        c = closed["Close"].iloc[-1]
        weak_key = f"{lv['id']}@{closed.index[-1]:%Y-%m-%d}"
        if weak_key in fired or not ((c > lv["price"]) if above else (c < lv["price"])):
            continue
        prev = closed["Volume"].iloc[-21:-1]
        ratio = closed["Volume"].iloc[-1] / prev.mean() if len(prev) else None
        if lv.get("vol") and ratio is not None and ratio < lv["vol"]:
            hits.append((lv, f"закрытие {c:.2f} {closed.index[-1]:%d.%m}, но объём {ratio:.2f}× < {lv['vol']}× — "
                             f"пробой без объёма, не засчитан", weak_key))
            continue
        vol = f", объём {ratio:.2f}×" if ratio is not None else ""
        hits.append((lv, f"закрытие {c:.2f} {closed.index[-1]:%d.%m}{vol}", lv["id"]))
    return hits


def message(lv, fact):
    pos = f" · позиция {lv['position']}" if lv.get("position") else ""
    if lv["kind"] == "clock":
        return f"{ICON['clock']} {lv['ticker']}{pos}\n{fact}\nПлан: {lv['plan']}"
    side = ">" if lv["side"] == "above" else "<"
    return f"{ICON[lv['kind']]} {lv['ticker']} {side}{lv['price']} ({lv['kind']}){pos}\n{fact}\nПлан: {lv['plan']}"


def main(argv):
    import yfinance as yf
    levels = json.loads(LEVELS.read_text())["levels"]
    fired = set(json.loads(STATE.read_text())) if STATE.exists() else set()
    tickers = sorted({lv["ticker"] for lv in levels})
    raw = yf.download(tickers, period="2mo", interval="1d", progress=False, auto_adjust=False, group_by="ticker")
    bars = {t: raw[t][["High", "Low", "Close", "Volume"]] for t in tickers}
    from tv_quotes import overlay
    overlay(bars)   # последняя цена из TradingView: пустая дневная свеча Yahoo (15.12) и лаг
    now_et = datetime.now(ET)
    hits = evaluate(levels, bars, now_et, fired)
    texts = [message(lv, fact) for lv, fact, _ in hits]
    print(f"уровней {len(levels)}, сработало {len(hits)} ({now_et:%d.%m %H:%M} ET)")
    print("\n\n".join(texts))
    if "--dry" in argv or not hits:
        return 0
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(sorted(fired | {key for _, _, key in hits})))
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    outbox = os.environ.get("TG_OUTBOX")  # сервер: в ящик «Пульса» (см. market_regime.py)
    urgent = [message(lv, fact) for lv, fact, _ in hits if direct(lv)]
    rest = [message(lv, fact) for lv, fact, _ in hits if not direct(lv)]
    if outbox and rest:
        Path(outbox).mkdir(parents=True, exist_ok=True)
        (Path(outbox) / f"{now_et:%Y%m%dT%H%M}-2-levels.txt").write_text("🎯 Уровни\n\n" + "\n\n".join(rest))
        print("ящик: уровни")
    send = urgent + ([] if outbox else rest)
    if send and token and chat:
        text = "🎯 Позиция и уровни\n\n" + "\n\n".join(send) + "\n\nРешение за тобой, я не советник."
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                               urllib.parse.urlencode({"chat_id": chat, "text": text}).encode(), timeout=15)
        print(f"TG: отправлено сразу {len(send)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
