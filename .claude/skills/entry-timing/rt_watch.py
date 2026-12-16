"""Охрана в реальном времени (без LLM): присмотр за кандидатом и позиции — по котировкам TradingView, раз в 10 с.

Сервер: systemd `invest-rt-watch`. Цены — quotes.json (tv_quotes.py, секунды), уровни — rt_watch.json.
Уровни ставятся строгими командами боту в Telegram (их разбирает feedback.py poll, раз в минуту):

  смотрю XYZ зона 95-98 слом 90      присмотр: «👀 в зоне», «▶ сигнал входа» (отскок от лоя в зоне), «✗ ниже слома»
  взял XYZ 105C 16.01 x2 @3.20 стоп 97 тейк 104,108 перенос нет
  взял XYZ x100 @100.5 стоп 97 тейк 104  позиция: «⚠ у стопа», «🛑 стоп», «🎯 тейк N», «⏰ 15:30 перенос»
  закрыл XYZ @2.70                        снять позицию (цена выхода — в журнал сделок)
  снять XYZ                                 снять присмотр
  охрана                                    что сейчас на охране
  python rt_watch.py list                   то же из командной строки (Пульс через invest-ctl guard)

Стоп, тейки и зона — по цене бумаги. Путы — зеркально (стоп выше, тейк ниже). P/L опциона — оценка Black-Scholes
с IV из цены входа (≈). Решение о сделке за Денисом: сервис только сообщает.
"""
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ET = ZoneInfo("America/New_York")
QUOTES = HERE / "quotes.json"
WATCH = HERE / "rt_watch.json"          # что на охране (пишет feedback.py через handle)
STATE = HERE / "rt_state.json"          # что уже сработало сегодня + лои в зоне; mtime — пульс для health
REGIME = HERE / "regime.json"
NEAR = 0.003                            # «у стопа» — ближе 0.3%
BOUNCE = 0.005                          # сигнал входа — отскок от лоя в зоне на 0.5%
FRESH = 120                             # цена старше 2 мин — не судим
NUM = r"\d+(?:\.\d+)?"
TICK = r"[A-Z^][A-Z0-9.=-]{0,11}"   # по-yfinance: AVGO, BTC-USD, DX-Y.NYB, ^VIX

CMD_TAKE = re.compile(
    rf"^взял\s+(?P<t>{TICK})\s+(?:(?P<k>{NUM})(?P<cp>[CP])\s+(?P<exp>\d{{1,2}}\.\d{{1,2}})\s+)?"
    rf"[xх×](?P<q>\d+)\s+@(?P<px>{NUM})\s+стоп\s+(?P<stop>{NUM})"
    rf"(?:\s+тейк\s+(?P<tp>{NUM}(?:\s*[,/]\s*{NUM})*))?(?P<rest>.*)$", re.I)
CMD_SEE = re.compile(rf"^смотрю\s+(?P<t>{TICK})\s+зона\s+(?P<lo>{NUM})\s*[-–]\s*(?P<hi>{NUM})"
                     rf"(?:\s+слом\s+(?P<brk>{NUM}))?\s*$", re.I)
CMD_CLOSE = re.compile(rf"^закрыл\s+(?P<t>{TICK})(?:\s+@(?P<px>{NUM}))?\s*$", re.I)
CMD_DROP = re.compile(rf"^снять\s+(?P<t>{TICK})\s*$", re.I)


def load(path, empty):
    return json.loads(path.read_text()) if path.exists() else empty


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def expiry(dm, today):
    d, m = (int(x) for x in dm.split("."))
    e = date(today.year, m, d)
    return (e if e >= today else date(today.year + 1, m, d)).isoformat()


def handle(text, now=None, quotes=None, watch_path=None):
    """Строгая команда боту → (ответ, запись в журнал сделок или None). Не команда → None."""
    now = now or datetime.now(timezone.utc)
    watch_path = watch_path or WATCH
    text = " ".join(text.split())
    quotes = quotes if quotes is not None else load(QUOTES, {"quotes": {}})["quotes"]
    w = load(watch_path, {"positions": [], "candidates": []})
    spot = lambda t: (quotes.get(t) or {}).get("price")
    if text.lower() == "охрана":
        return summary(w, quotes), None
    if m := CMD_SEE.match(text):
        t, lo, hi = m["t"].upper(), float(m["lo"]), float(m["hi"])
        if lo >= hi:
            return "✗ зона: сначала нижняя граница, потом верхняя (340-346)", None
        brk = float(m["brk"]) if m["brk"] else None
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t] + [
            {"ticker": t, "lo": lo, "hi": hi, "break": brk, "set": now.isoformat(timespec="minutes")}]
        save(watch_path, w)
        px = spot(t)
        return (f"👀 Присмотр {t}: зона {lo:g}–{hi:g}" + (f", слом {brk:g}" if brk else "")
                + (f" · сейчас {px:g}" if px else " · котировки по тикеру нет — проверь тикер")), None
    if m := CMD_TAKE.match(text):
        t = m["t"].upper()
        kind = {"C": "call", "P": "put"}.get((m["cp"] or "").upper(), "stock")
        px, stop = float(m["px"]), float(m["stop"])
        tps = [float(x) for x in re.split(r"\s*[,/]\s*", m["tp"])] if m["tp"] else []
        s = spot(t)
        if s is None:
            return f"✗ {t}: нет котировки — не ставлю на охрану (тикер?)", None
        sign = -1 if kind == "put" else 1
        if sign * (s - stop) <= 0 or any(sign * (x - s) <= 0 for x in tps):
            side = "ниже цены, тейки выше" if sign > 0 else "выше цены, тейки ниже"
            return f"✗ {t} {s:g}: стоп должен быть {side} (для {'пута' if kind == 'put' else 'лонга'})", None
        pos = {"ticker": t, "kind": kind, "qty": int(m["q"]), "price": px, "spot": s, "stop": stop, "tps": tps,
               "no_carry": "перенос нет" in (m["rest"] or "").lower(), "set": now.isoformat(timespec="minutes")}
        if kind != "stock":
            pos.update(strike=float(m["k"]), expiry=expiry(m["exp"], now.astimezone(ET).date()))
        w["positions"] = [p for p in w["positions"] if p["ticker"] != t] + [pos]
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t]
        save(watch_path, w)
        trade = {"id": f"{now.astimezone(ET):%Y-%m-%d}-{t}-{label(pos).replace(' ', '')}", "ticker": t, "kind": kind,
                 "qty": pos["qty"], "entry": {"ts": now.astimezone(ET).isoformat(timespec="minutes"), "price": px, "spot": s},
                 **({"strike": pos["strike"], "expiry": pos["expiry"]} if kind != "stock" else {})}
        return (f"🛡 На охране {t} {label(pos)} ×{pos['qty']} @{px:g} · бумага {s:g} · стоп {stop:g}"
                + (f" · тейк {', '.join(f'{x:g}' for x in tps)}" if tps else "")
                + (" · 15:30 напомню о переносе" if pos["no_carry"] else "")), trade
    if m := CMD_CLOSE.match(text):
        t = m["t"].upper()
        pos = next((p for p in w["positions"] if p["ticker"] == t), None)
        if not pos:
            return f"✗ {t}: позиции на охране нет", None
        w["positions"] = [p for p in w["positions"] if p["ticker"] != t]
        save(watch_path, w)
        out = float(m["px"]) if m["px"] else None
        pnl = f" · P/L {round((out - pos['price']) * pos['qty'] * (1 if pos['kind'] == 'stock' else 100)):+,}$" if out else ""
        exit_ = {"ticker": t, "exit": {"ts": now.astimezone(ET).isoformat(timespec="minutes"), "price": out, "spot": spot(t)}}
        return f"✅ Снял с охраны {t}{pnl}", exit_
    if m := CMD_DROP.match(text):
        t = m["t"].upper()
        n = len(w["candidates"])
        w["candidates"] = [c for c in w["candidates"] if c["ticker"] != t]
        save(watch_path, w)
        return (f"Присмотр {t} снят" if len(w["candidates"]) < n else f"✗ {t}: присмотра нет"), None
    return None


def label(p):
    return "акции" if p["kind"] == "stock" else f"{p['strike']:g}{'C' if p['kind'] == 'call' else 'P'} {p['expiry'][8:10]}.{p['expiry'][5:7]}"


def summary(w, quotes):
    px = lambda t: (quotes.get(t) or {}).get("price")
    lines = [f"🛡 {p['ticker']} {label(p)} ×{p['qty']} · сейчас {px(p['ticker'])} · стоп {p['stop']:g}"
             + (f" · тейк {', '.join(f'{x:g}' for x in p['tps'])}" if p["tps"] else "") for p in w["positions"]]
    lines += [f"👀 {c['ticker']} зона {c['lo']:g}–{c['hi']:g} · сейчас {px(c['ticker'])}" for c in w["candidates"]]
    return "\n".join(lines) or "На охране ничего"


def option_pnl(p, s, now):
    """P/L позиции при цене бумаги s: акции — точно, опцион — BS с IV из цены входа (≈)."""
    if p["kind"] == "stock":
        return (s - p["price"]) * p["qty"]
    import day_review as dr
    t0 = datetime.fromisoformat(p["set"])
    sig = dr.implied_vol(p["kind"], p["price"], p["spot"], p["strike"], dr.years(t0, p["expiry"]))
    return (dr.bs(p["kind"], s, p["strike"], dr.years(now, p["expiry"]), sig) - p["price"]) * p["qty"] * 100


def regime_line():
    try:
        rows = load(REGIME, {"rows": []})["rows"]
        r = next(x["regime"] for x in rows if x.get("track") == "Финусловия")
        return f"Финусловия {r}" + (" — сигнал против режима" if r == "RISK-OFF" else "")
    except (StopIteration, KeyError, ValueError):
        return "режим пульта неизвестен"


def evaluate(w, quotes, st, now):
    """Сигналы на сейчас: [(ключ, текст)]. st — {day, fired, low} — меняется на месте."""
    et = now.astimezone(ET)
    day = et.date().isoformat()
    if st.get("day") != day:
        st.update(day=day, fired=[], low={})
    out = []

    def fire(key, text):
        if key not in st["fired"]:
            st["fired"].append(key)
            out.append((key, text))

    def price(t):
        q = quotes.get(t) or {}
        return q.get("price") if q.get("t") and now.timestamp() - q["t"] <= FRESH else None

    for c in w.get("candidates", []):
        t, s = c["ticker"], price(c["ticker"])
        if s is None:
            continue
        if c.get("break") and s < c["break"]:
            fire(f"{t}:break", f"✗ {t} {s:g} ниже слома {c['break']:g} — тезис под вопросом, вход по плану отменяется?")
            continue
        if s <= c["hi"]:
            st["low"][t] = min(st["low"].get(t, s), s)
            fire(f"{t}:zone", f"👀 {t} {s:g} в зоне входа {c['lo']:g}–{c['hi']:g} · {regime_line()}\nЖду отскока от лоя "
                              f"(+{BOUNCE:.1%}) — тогда сигнал.")
        lo = st["low"].get(t)
        if lo and s >= lo * (1 + BOUNCE) and s <= c["hi"] * (1 + 2 * BOUNCE):
            fire(f"{t}:entry", f"▶ {t}: сигнал входа · {s:g}, отскок от лоя {lo:g} (+{s / lo - 1:.1%}) в зоне "
                               f"{c['lo']:g}–{c['hi']:g} · {regime_line()}"
                               + (f" · слом {c['break']:g}" if c.get("break") else "") + "\nРешение за тобой.")
    for p in w.get("positions", []):
        t, s = p["ticker"], price(p["ticker"])
        if s is None:
            continue
        sign = -1 if p["kind"] == "put" else 1
        pl = lambda: f" · P/L {'≈' if p['kind'] != 'stock' else ''}{option_pnl(p, s, now):+,.0f}$"
        head = f"{t} {label(p)} ×{p['qty']}"
        if sign * (s - p["stop"]) <= 0:
            fire(f"{t}:stop", f"🛑 {head}: стоп {p['stop']:g} пройден · {s:g}{pl()}")
        elif sign * (s - p["stop"]) / s <= NEAR:
            fire(f"{t}:near", f"⚠ {head}: у стопа {p['stop']:g} · {s:g} (до стопа {abs(s / p['stop'] - 1):.2%}){pl()}")
        for i, tp in enumerate(p["tps"], 1):
            if sign * (s - tp) >= 0:
                fire(f"{t}:tp{i}", f"🎯 {head}: тейк {i} {tp:g} · {s:g}{pl()}"
                                   + (f"\nСтоп в безубыток ({p['spot']:g})? Это решение — командой взял с новым стопом." if i == 1 else ""))
        if p.get("no_carry") and et.strftime("%H:%M") >= "15:30" and et.strftime("%H:%M") < "16:00":
            fire(f"{t}:carry", f"⏰ {head}: 15:30 — решение по переносу (ты не переносишь) · {s:g}{pl()}")
    return out


def run():
    sys.path.insert(0, str(HERE))
    import news_queue
    news_queue.load_env()
    st = load(STATE, {})
    while True:
        now = datetime.now(timezone.utc)
        try:
            w = load(WATCH, {"positions": [], "candidates": []})
            quotes = load(QUOTES, {"quotes": {}})["quotes"]
            for key, text in evaluate(w, quotes, st, now):
                try:
                    news_queue.send(text)
                except Exception:
                    st["fired"].remove(key)          # не ушло — повторим на следующем круге
                    raise
                print(f"{now:%F %T} {key}", flush=True)
        except Exception as e:  # битый файл, сеть — следующий круг; health видит пульс
            print(f"{now:%F %T} ошибка: {type(e).__name__}: {str(e)[:200]}", flush=True)
        save(STATE, st)
        time.sleep(10)


if __name__ == "__main__":
    if sys.argv[1:2] == ["list"]:     # что на охране — для Пульса (invest-ctl guard)
        print(summary(load(WATCH, {"positions": [], "candidates": []}), load(QUOTES, {"quotes": {}})["quotes"]))
    else:
        run()
