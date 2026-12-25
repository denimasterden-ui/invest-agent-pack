"""Паттерны внутри дня по утреннему списку: цена и объём из свечей TradingView, без LLM. Предупреждение «посмотри», не вход.

  python patterns.py tick [--shadow]    # cron, каждые 5 минут сессии: новые события → Telegram: одна бумага — один вход в день, бумаг ≤ MAX_ENTRY
  python patterns.py settle [день]      # после закрытия: исход сегодняшних паттернов по списку и по всему табло (контроль)
  python patterns.py today              # чем кончился утренний список — для Итога дня
  python patterns.py report [--send]    # накопленный счёт; по пятницам уходит в Telegram
  python patterns.py replay 2026-12-23 SPCX,NVDA    # что пришло бы в прошлый день

Один и тот же scan() работает вживую, на повторе и в журнале. События считаются по закрытым 5-минуткам обычной сессии.
Входы: flag — рост ≥ 0.4 дневного размаха за ≤ 30 минут, удержание 15–60 минут с отдачей не больше половины и объёмом ≤ 60%
от объёма роста, закрытие выше верха; orb — закрытие выше максимума первых 30 минут; gap — открылись ниже −1%, закрылись выше
вчерашнего закрытия; vwap — возврат выше VWAP после часа под ним (gap и vwap — только в журнал).
Конец паттерна — первое из: стоп, закрытие ниже уровня пробоя, ниже VWAP, всплеск объёма у хая, отдана половина размаха, 2 часа
без движения. Объём в свечах TV неполный: сравнивается с нормой той же бумаги в тот же час.
"""
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from focus import ETF, session
from market_days import at_close, is_open

ET = ZoneInfo("America/New_York")
HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "invest-regime"
WATCH, STATE, LOG, RESULT = (CACHE / f"patterns_{x}" for x in ("watch.json", "state.json", "log.jsonl", "result.json"))
NAMES = {"flag": "рост → удержание на падающем объёме", "orb": "пробой первых 30 минут", "gap": "закрыт гэп вниз",
         "vwap": "возврат выше VWAP"}
SILENT = {"vwap", "gap"}      # на истории худшие: −0.13% и −0.38% — копим счёт, не шлём
# Проверка на истории (reports/entry-patterns-2026-12-24, окт–дек 2026, 149 бумаг, после издержек): случаев, % в плюс, средняя %
PAST = {"flag": (478, 45, -0.03), "orb": (2786, 46, -0.09), "gap": (481, 43, -0.38), "vwap": (2601, 42, -0.13)}
MAX_ENTRY, MAX_WATCH, COST, ENOUGH = 4, 8, 0.1, 30
HOUR, HALF = 12, 6      # свечей в часе и в получасе


def norms(x, day):
    """(закрытие прошлой сессии, средний дневной размах, {время: средний объём свечи}) по прошлым дням."""
    days = [session(g, d) for d, g in x.groupby(x.index.date) if d < day and is_open(d)]
    days = [g for g in days if len(g) >= 20]
    prev = day - timedelta(days=1)
    while not is_open(prev):
        prev -= timedelta(days=1)
    if len(days) < 5 or days[-1].index[0].date() != prev:
        return None
    days = days[-14:]
    vol = {}
    for g in days[-10:]:
        for t, v in zip(g.index.time, g.Volume):
            vol.setdefault(t, []).append(v)
    return float(days[-1].Close.iloc[-1]), float(np.mean([g.High.max() / g.Low.min() - 1 for g in days])), {t: float(np.mean(v)) for t, v in vol.items()}


def entries(o, h, l, c, v, vw, pc, adr, i, seen):
    """Паттерны, сработавшие на закрытии свечи i: {имя: (уровень, стоп, подробность)}."""
    out = {}
    if "flag" not in seen and i >= HALF + 2:
        for w in range(3, HOUR + 1):
            a = i - w
            q = max(0, a - HALF)
            if a - q < 2:
                break
            top, base = h[q:a].max(), l[q:a].min()
            hold_hi, hold_lo = h[a:i].max(), l[a:i].min()
            lvl = max(hold_hi, top)
            if (top / base - 1 >= .4 * adr and h[q:a].argmax() >= l[q:a].argmin() and hold_hi <= top * 1.001
                    and top - hold_lo <= .5 * (top - base) and c[i] > lvl >= c[i - 1]
                    and (dry := v[a:i].mean() / max(v[q:a].mean(), 1)) <= .6):
                out["flag"] = (lvl, hold_lo, f"в удержании объём был {dry:.0%} от объёма роста")
                break
    if "orb" not in seen and HALF <= i < HALF + 3 * HOUR and c[i] > (top := h[:HALF].max()) and (c[HALF:i] <= top).all():
        out["orb"] = (top, l[:HALF].min(), "")
    if "gap" not in seen and i >= 1 and o[0] < pc * .99 and c[i] > pc and (c[:i] <= pc).all():
        out["gap"] = (pc, vw[i], f"открылась на {(o[0] / pc - 1) * 100:+.1f}%")
    if "vwap" not in seen and i >= HOUR and (c[i - HOUR:i] < vw[i - HOUR:i]).all() and c[i] > vw[i]:
        out["vwap"] = (vw[i], l[max(0, i - HALF):i + 1].min(), "")
    return {k: x for k, x in out.items() if x[1] < c[i]}


def ended(e, o, h, l, c, v, vw, adr, i):
    """Чем кончился паттерн e на свече i: (причина, цена) или None."""
    k, hi = e["i"], h[e["i"] + 1:i + 1].max()
    if l[i] <= e["stop"]:
        return "ушла ниже уровня слома", min(e["stop"], o[i])
    if c[i] < e["level"] * .999:
        return "вернулась под уровень пробоя", c[i]
    if c[i] < vw[i]:
        return "закрылась ниже средней цены дня (VWAP)", c[i]
    if i > k + 2 and v[i] >= 3 * v[max(0, i - HOUR):i].mean() and h[i] >= hi and c[i] < (h[i] + l[i]) / 2:
        return "всплеск объёма у максимума, цену не удержали", c[i]
    if c[i] <= hi - .5 * adr * e["price"]:
        return "отдала от максимума половину обычного дневного хода", c[i]
    if i - k >= 2 * HOUR and hi < e["price"] * (1 + .2 * adr):
        return "2 часа без движения вверх", c[i]
    return None


def scan(day_bars, pc, adr, vol):
    """Все события дня по порядку: {"kind": "вход"|"конец", "pattern", "i", "at", "price", …}."""
    o, h, l, c, v = (day_bars[k].values.astype(float) for k in ("Open", "High", "Low", "Close", "Volume"))
    vw = np.cumsum((h + l + c) / 3 * v) / np.maximum(np.cumsum(v), 1)
    ev, live = [], {}
    for i, t in enumerate(day_bars.index):
        for p, e in list(live.items()):
            if end := ended(e, o, h, l, c, v, vw, adr, i):
                ev.append({"kind": "конец", "pattern": p, "i": i, "at": t, "price": float(end[1]), "why": end[0],
                           "from_entry_pct": round((end[1] / e["price"] - 1) * 100, 2)})
                del live[p]
        for p, (lvl, stop, note) in entries(o, h, l, c, v, vw, pc, adr, i, {x["pattern"] for x in ev}).items():
            e = {"kind": "вход", "pattern": p, "i": i, "at": t, "price": float(c[i]), "level": float(lvl), "stop": float(stop), "note": note,
                 "rvol": round(float(v[i]) / max(vol.get(t.time(), 0), 1), 1), "chg_pct": round((c[i] / pc - 1) * 100, 2)}
            ev.append(e)
            live[p] = e
    return ev


def done_bars(x, day, now=None):
    """Закрытые свечи обычной сессии дня."""
    g = session(x[x.index.date == day], day)
    return g if now is None else g[g.index <= now - timedelta(minutes=5)]


def hhmm(t):
    return f"{t + timedelta(minutes=5):%H:%M} ET"      # время закрытия свечи


def entry_text(t, e, why, past):
    n, win, avg = past
    return "\n".join([f"👁 {t} · {NAMES[e['pattern']]} · {hhmm(e['at'])}", "",
                      f"Цена {e['price']:.2f} ({e['chg_pct']:+.1f}% за день), уровень {e['level']:.2f} пройден",
                      f"Объём свечи ×{e['rvol']:.1f} к норме этого часа" + (f"; {e['note']}" if e["note"] else ""),
                      f"Сломано ниже {e['stop']:.2f} ({(e['stop'] / e['price'] - 1) * 100:+.1f}%)",
                      *([f"Почему в списке: {why}"] if why else []), "",
                      f"Таких было {n}: в плюс {win}%, в среднем {avg:+.2f}% до закрытия. Преимущество не доказано — это «посмотри», а не вход.",
                      "", "Решение за тобой, я не советник."])


def end_text(t, e):
    return (f"⚑ {t} · {NAMES[e['pattern']]} — закончился · {hhmm(e['at'])}\n{e['why'][0].upper()}{e['why'][1:]}. "
            f"Цена {e['price']:.2f}, от сигнала {e['from_entry_pct']:+.1f}%.\n\nРешение за тобой, я не советник.")


def from_text(text):
    """Бумаги блока «КУДА СМОТРЕТЬ» Сводки: {тикер: причина}. Строка «TICKER цена (…) — причина» или тема: «• причина» и под ней
    бумаги через « · » без своей причины."""
    m = re.search(r"КУДА СМОТРЕТЬ\s*\n(.*?)(?:\n\s*\n|\Z)", text, re.S)
    out, theme = {}, ""
    for line in (m[1].splitlines() if m else []):
        if line.lstrip().startswith("•"):
            theme = line.lstrip(" •").strip()
        for x in re.finditer(r"(?:^|·)\s*([A-Z]{1,5})\s+\$?\d[\d.,]*\s*\([^)]*\)(?:\s*[—–-]\s*([^·]+))?", line):
            out[x[1]] = (x[2] or theme).strip()[:160]
    return out


def set_watch(names, day):
    WATCH.parent.mkdir(parents=True, exist_ok=True)
    WATCH.write_text(json.dumps({"day": day, "names": names}, ensure_ascii=False, indent=1))


def watched(day):
    """Утренний список + «смотрю X» и позиции охраны."""
    w = json.loads(WATCH.read_text()) if WATCH.exists() else {}
    names = dict(w["names"]) if w.get("day") == day.isoformat() else {}
    snap = HERE / "premarket" / f"{day}.json"
    if not names and snap.exists():              # Сводка ушла без Claude — берём отбор скрипта
        names = {x["ticker"]: "до открытия двигалась сильнее своей нормы" for x in (json.loads(snap.read_text()).get("premarket") or {}).get("focus", [])}
    rt = HERE / "rt_watch.json"
    if rt.exists():
        r = json.loads(rt.read_text())
        mine = {x["ticker"]: "твоё «смотрю»" for x in r.get("candidates", [])} | {x["ticker"]: "твоя позиция" for x in r.get("positions", [])}
        names = {**mine, **{t: w for t, w in names.items() if t not in mine}}
    return dict(list(names.items())[:MAX_WATCH])


def rows():
    return [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()] if LOG.exists() else []


def score(rs):
    """Счёт паттерна: случаев, % в плюс, средняя, к SPY и t по дням."""
    if not rs:
        return None
    r, a, by = np.array([x["close_pct"] - COST for x in rs]), np.array([x["vs_spy"] - COST for x in rs]), {}
    for x, y in zip(rs, a):
        by.setdefault(x["day"], []).append(y)
    d = np.array([np.mean(v) for v in by.values()])
    return {"n": len(rs), "days": len(d), "win": round(100 * float((r > 0).mean())), "avg": round(float(r.mean()), 2),
            "vs_spy": round(float(a.mean()), 2), "t": round(float(d.mean() / d.std(ddof=1) * len(d) ** .5), 1) if len(d) > 2 and d.std() else None}


def muted(log):
    """Паттерны, выключенные счётом: ≥ ENOUGH случаев по списку и в среднем не лучше SPY."""
    s = {p: score([x for x in log if x["group"] == "список" and x["pattern"] == p]) for p in NAMES}
    return SILENT | {p for p, x in s.items() if x and x["n"] >= ENOUGH and x["vs_spy"] <= 0}


def tick(now=None, load=None, send=None):
    now = now or datetime.now(ET)
    day, hm = now.date(), f"{now:%H:%M}"
    if not is_open(day) or not "09:35" <= hm <= at_close("16:01", day):
        return 0
    names = watched(day)
    if not names:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.touch()                    # для health: сторож жив
        print(f"{hm} список пуст")
        return 0
    if load is None:
        import tv_bars
        load = lambda ts: tv_bars.load(ts, "5", 1250)      # 14 прошлых сессий целиком + сегодня
    if send is None:
        import news_queue
        news_queue.load_env()
        send = news_queue.send
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    if st.get("day") != day.isoformat():
        st = {"day": day.isoformat(), "seen": [], "sent": []}
    bars, off, out = load(list(names)), muted(rows()), []
    for t, why in names.items():
        if t not in bars or not (nm := norms(bars[t], day)):
            continue
        for e in scan(done_bars(bars[t], day, now), *nm):
            key = f"{t}|{e['pattern']}|{e['kind']}"
            if key in st["seen"]:
                continue
            st["seen"].append(key)
            fresh = now - e["at"] <= timedelta(minutes=16)       # после простоя старое не шлём
            if e["kind"] == "вход" and fresh and hm < at_close("15:30", day) and e["pattern"] not in off and len(st["sent"]) < MAX_ENTRY \
                    and not any(k.startswith(f"{t}|") for k in st["sent"]):
                st["sent"].append(f"{t}|{e['pattern']}")
                out.append((entry_text(t, e, why, PAST[e["pattern"]]), False, t, "pattern"))
            elif e["kind"] == "конец" and f"{t}|{e['pattern']}" in st["sent"] and hhmm(e["at"])[:5] < at_close("15:55", day):
                out.append((end_text(t, e), True, t, "pattern_end"))
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False))
    for text, silent, t, kind in out:
        send(text, silent=silent, ticker=t, kind=kind)
    print(f"{hm} бумаг {len(names)}, свечи есть у {len(bars)}, сообщений {len(out)}")
    return 0


def outcomes(x, spy, day, group):
    """Исход каждого входа дня: через час, через 2 часа, на закрытии, по правилу конца и против SPY."""
    if not (nm := norms(x, day)):
        return []
    g, ev = done_bars(x, day), None
    if len(g) < 20:
        return []
    ev, c, s = scan(g, *nm), g.Close.values, spy.Close.reindex(g.index).ffill().values
    out = []
    for e in (e for e in ev if e["kind"] == "вход" and e["i"] < len(g) - 2):
        end = next((y for y in ev if y["kind"] == "конец" and y["pattern"] == e["pattern"]), None)
        pct = lambda k: round((c[min(e["i"] + k, len(c) - 1)] / e["price"] - 1) * 100, 2)
        close = pct(len(c))
        out.append({"day": day.isoformat(), "group": group, "pattern": e["pattern"], "at": hhmm(e["at"]), "price": round(e["price"], 2),
                    "rvol": e["rvol"], "h1_pct": pct(HOUR), "h2_pct": pct(2 * HOUR), "close_pct": close,
                    "vs_spy": round(close - (s[-1] / s[e["i"]] - 1) * 100, 2),
                    "rule_pct": end["from_entry_pct"] if end else close, "end": end["why"] if end else "закрытие"})
    return out


def settle(day, names, board, load):
    """Дописать исходы дня: «список» и «контроль» (остальное табло). Повторный запуск день не дублирует."""
    log = rows()
    if any(x["day"] == day.isoformat() for x in log):
        print(f"{day}: уже подведён")
        return 0
    bars = load(["SPY", *dict.fromkeys([*names, *(t for t in board if t not in ETF)])])
    if "SPY" not in bars:
        raise SystemExit("нет свечей SPY — исход не посчитать")
    new = [{"ticker": t, **r} for t, x in bars.items() if t != "SPY" for r in outcomes(x, bars["SPY"], day, "список" if t in names else "контроль")]
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in new)
    res = []
    for t, why in names.items():
        if t in bars and (nm := norms(bars[t], day)) and len(g := done_bars(bars[t], day)):
            o, c = float(g.Open.iloc[0]), float(g.Close.iloc[-1])
            res.append({"ticker": t, "why": why, "day_pct": round((c / nm[0] - 1) * 100, 1), "open_close_pct": round((c / o - 1) * 100, 1),
                        "max_from_open_pct": round((float(g.High.max()) / o - 1) * 100, 1),
                        "patterns": [{k: r[k] for k in ("pattern", "at", "price", "close_pct", "rule_pct", "end")} | {"pattern": NAMES[r["pattern"]]}
                                     for r in new if r["ticker"] == t]})
    RESULT.write_text(json.dumps({"day": day.isoformat(), "names": res}, ensure_ascii=False, indent=1))
    print(f"{day}: паттернов по списку {sum(r['group'] == 'список' for r in new)}, контроль {sum(r['group'] == 'контроль' for r in new)}")
    return 0


def report(log):
    days = sorted({x["day"] for x in log})
    if not days:
        return "📒 Счёт паттернов: записей пока нет."
    out = [f"📒 Счёт паттернов · {days[0][8:]}.{days[0][5:7]}–{days[-1][8:]}.{days[-1][5:7]}, дней {len(days)}",
           "До закрытия, после издержек 0.1%. Список — «Куда смотреть», контроль — остальные бумаги табло.", ""]
    off = muted(log)
    for p, name in NAMES.items():
        a, b = (score([x for x in log if x["group"] == g and x["pattern"] == p]) for g in ("список", "контроль"))
        line = lambda s: f"{s['n']} шт, в плюс {s['win']}%, {s['avg']:+.2f}%, к S&P {s['vs_spy']:+.2f}%" if s else "нет"
        if not a or a["n"] < ENOUGH:
            verdict = f"рано судить: нужно {ENOUGH}, есть {a['n'] if a else 0}"
        elif p in off:
            verdict = "не лучше S&P — сообщения выключены"
        elif a["avg"] > 0 and (a["t"] or 0) > 2:
            verdict = f"работает (t {a['t']}) — можно назвать сигналом, решаешь ты"
        else:
            verdict = f"не доказано (t {a['t']})"
        out += [f"{name}{' (только журнал)' if p in SILENT else ''}", f"  список: {line(a)}", f"  контроль: {line(b)}", f"  → {verdict}"]
    return "\n".join([*out, "", "Решение за тобой, я не советник."])


def main(argv):
    cmd = argv[0] if argv else "tick"
    if cmd == "tick":
        return tick(send=(lambda s, silent=False: print("ТЕНЬ:", s.replace("\n", " | "))) if "--shadow" in argv else None)
    import tv_bars
    load = lambda ts: tv_bars.load(ts, "5", 3000)
    if cmd == "today":
        print(RESULT.read_text() if RESULT.exists() else "{}")
        return 0
    if cmd == "settle":
        day = date.fromisoformat(argv[1]) if len(argv) > 1 else datetime.now(ET).date()
        if not is_open(day) or (day == datetime.now(ET).date() and f"{datetime.now(ET):%H:%M}" < at_close("16:10", day)):
            return 0
        return settle(day, watched(day), [r["ticker"] for r in json.loads((HERE / "board.json").read_text())["tickers"]], load)
    if cmd == "report":
        text = report(rows())
        print(text)
        if "--send" in argv and rows():
            import news_queue
            news_queue.load_env()
            news_queue.send(text, silent=True)
        return 0
    if cmd == "replay":
        day = date.fromisoformat(argv[1])
        for t, x in load(argv[2].split(",")).items():
            for e in scan(done_bars(x, day), *norms(x, day)):
                print((entry_text(t, e, None, PAST.get(e["pattern"], (0, 0, 0))) if e["kind"] == "вход" else end_text(t, e)) + "\n" + "—" * 20)
        return 0
    raise SystemExit(f"неизвестная команда {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
