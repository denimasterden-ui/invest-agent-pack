"""Сигнал страха перед закрытием: одно сообщение в Telegram, когда выполнена ступень лестницы входа.

  python fear_signal.py            # cron: 15:30–15:45 ET (в короткий день 12:30–12:45), раз в день
  python fear_signal.py --dry      # посчитать сейчас, ничего не слать и не записывать

Шкала = 100 − 5.44·(VIX − 15.1), 0–100, чем ниже — тем страшнее. Части: ниже 45 / 35 / 25 / 25, каждая следующая — при S&P
минимум на 7% ниже предыдущей. Шкала выше 70 — страх кончился, лестница начинается заново. Правило проверено на S&P 500
на ценах закрытия: ступень 1 без преимущества (тихое сообщение), 2–4 — с преимуществом (громкое). Лестница считает сигналы, а не сделки: куплено ли на самом деле, скрипт не знает.
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import at_close, is_open

ET = ZoneInfo("America/New_York")
CACHE = Path.home() / ".cache" / "invest-regime"
STATE, JOURNAL = CACHE / "fear_state.json", CACHE / "fear_journal.jsonl"
QUOTES = Path(__file__).with_name("quotes.json")
LIMITS, STEP, CALM = (45, 35, 25, 25), 0.07, 70
FRESH_MIN = 20       # котировка старше — не считаем


def scale(vix):
    return max(0.0, min(100.0, 100 - 5.44 * (vix - 15.1)))


def step(parts, day, vix, spx):
    """(лестница после дня, номер сработавшей части или None). Не больше одной части в день."""
    s = scale(vix)
    if s > CALM:
        return [], None
    n = len(parts)
    if n < len(LIMITS) and s < LIMITS[n] and (not parts or spx <= parts[-1]["spx"] * (1 - STEP)):
        return parts + [{"day": day, "spx": round(spx, 2), "scale": round(s)}], n + 1
    return parts, None


def message(parts, n, vix, spx, now):
    s = scale(vix)
    head = "😟 Страх начался — ступень 1 из 4" if n == 1 else f"😨 Сигнал входа на страхе — ступень {n} из 4"
    out = [f"{head} · {now:%H:%M} ET", "",
           f"Шкала страха {s:.0f} (порог {LIMITS[n - 1]}), VIX {vix:.2f}", f"S&P 500 {spx:,.0f}"]
    if n > 1:
        p = parts[-2]
        out.append(f"Прошлая ступень: {p['day'][8:]}.{p['day'][5:7]} при {p['spx']:,.0f}, сейчас {(spx / p['spx'] - 1) * 100:+.1f}%")
    out.append(f"Следующая ступень: шкала ниже {LIMITS[n]} и S&P не выше {spx * (1 - STEP):,.0f}" if n < 4 else "Это последняя ступень.")
    note = ("Ждём ступень 2. На истории первая ступень не лучше обычного дня: S&P через 20 дней −0.6% против +0.6%." if n == 1 else
            "На истории ступени 2–4 давали S&P +5.1% за 20 дней против +0.6% обычно: 22 случая с 2000 года, худший −23%. "
            "Разворота не ждём: ожидание не помогало. Проверено на S&P 500, не на отдельных бумагах и не на опционах.")
    return "\n".join(out + ["", note, "До закрытия цена и шкала ещё могут измениться.", "", "Решение за тобой, я не советник."])


def quote(quotes, t, now):
    q = quotes.get(t) or {}
    if q.get("price") and q.get("t") and 0 <= now.timestamp() - q["t"] + 60 <= (FRESH_MIN + 1) * 60:
        return float(q["price"])


def main(argv):
    now, dry = datetime.now(ET), "--dry" in argv
    day, hm = now.date().isoformat(), f"{now:%H:%M}"
    start, end = (at_close(x, now.date()) for x in ("15:30", "15:50"))
    if not dry and not (is_open(now.date()) and start <= hm < end):
        return 0
    st = json.loads(STATE.read_text()) if STATE.exists() else {"parts": [], "done": None}
    if st["done"] == day and not dry:
        return 0
    quotes = json.loads(QUOTES.read_text())["quotes"] if QUOTES.exists() else {}
    vix, spx = quote(quotes, "^VIX", now), quote(quotes, "^GSPC", now)
    import news_queue
    news_queue.load_env()
    if vix is None or spx is None:
        print(f"{hm} нет свежей котировки: VIX {vix}, S&P {spx}")
        if not dry and hm >= at_close("15:45", now.date()):       # последняя попытка — молчать нельзя
            news_queue.send("⚠ Сигнал страха сегодня не посчитан: нет свежих цен VIX или S&P 500.")
            STATE.write_text(json.dumps({**st, "done": day}, ensure_ascii=False))
        return 0
    parts, n = step(st["parts"], day, vix, spx)
    text = message(parts, n, vix, spx, now) if n else None
    print(f"{hm} шкала {scale(vix):.0f} · VIX {vix:.2f} · S&P {spx:.0f} · частей {len(parts)} · {'СИГНАЛ ' + str(n) if n else 'молчим'}")
    if dry:
        print(text or "")
        return 0
    if text:
        news_queue.send(text, silent=n == 1)      # ступень 1 — к сведению, 2–4 — громко
    CACHE.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"parts": parts, "done": day}, ensure_ascii=False))
    with JOURNAL.open("a") as f:
        f.write(json.dumps({"day": day, "hm": hm, "scale": round(scale(vix), 1), "vix": vix, "spx": spx, "parts": len(parts), "signal": n}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
