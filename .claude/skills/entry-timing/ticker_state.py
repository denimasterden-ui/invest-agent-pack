"""Состояние бумаги внутри дня — один расчёт для охраны, паттернов, Пульса и чата торговли (без LLM и сети).

Считает patterns.py tick раз в 5 минут из закрытых 5-минутных свечей и кладёт в FILE; остальные только читают (read, card).
Свечи отстали больше OLD минут — бумага помечена «данные старые», событий по ней нет, стоп и цель охраны от этого не зависят.

События (walk): пробой хая дня — закрытие выше него при объёме ≥ RVOL нормы этого часа; слом — закрытие обратно под уровень;
потеря и возврат средней цены дня — KEEP закрытий подряд по другую сторону. Первые полчаса не считаются.
Сообщения (told): одно на бумагу за PAUSE свечей; отложенное уходит, если ещё в силе; слом сказанного пробоя — сразу.
Группа (group): ≥ SHARE бумаг, не меньше MIN_GROUP, ушли под среднюю за 15 минут. На истории эти события преимущества не дали.
В карточке бумаги пробой показан и без объёма (объём рядом), сообщение — только с объёмом.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from market_days import ET

FILE = Path.home() / ".cache" / "invest-regime" / "ticker_state.json"
RVOL, KEEP, WARM, BACK = 1.2, 3, 6, .999
PAUSE, OLD = 3, 10                  # свечей; минут
SHARE, MIN_GROUP, GROUP_PAUSE = 2 / 3, 4, 12
WEAK = -.3                          # %, медиана группы за 15 минут: так слабо бывает в каждом пятом получасе
WIDE = 2                            # размах дня в ходах, с которого он больше обычного: к полудню 1× бывает в 65% дней, 2× — в 11%
STEP = timedelta(minutes=5)
NAMES = {"breakout": "пробой хая дня", "broken": "пробой сломан", "loss": "потеряла среднюю цену дня", "reclaim": "вернула среднюю цену дня"}


def averages(bars):
    """Средняя цена дня (VWAP) на закрытии каждой свечи; bars — [(начало, open, high, low, close, volume)]."""
    out, pv, vol = [], 0.0, 0.0
    for _, _, h, l, c, v in bars:
        pv, vol = pv + (h + l + c) / 3 * v, vol + v
        out.append(pv / vol if vol else c)
    return out


def walk(bars, norm, need=RVOL):
    """Все смены дня по порядку: [{i, at — закрытие свечи, kind, level, price, rvol}]. norm — {время: обычный объём свечи}."""
    vw, out, br, side, said, run = averages(bars), [], None, None, None, 0
    top = max((b[2] for b in bars[:WARM]), default=0)
    for i, (t, _, h, _, c, v) in enumerate(bars[WARM:], WARM):
        usual = norm.get(t.time())
        rvol = round(v / usual, 1) if usual else None
        add = lambda kind, level: out.append({"i": i, "at": t + STEP, "kind": kind, "level": round(level, 2), "price": round(c, 2), "rvol": rvol})
        if br and c < br * BACK:
            add("broken", br)
            br = None
        elif not br and c > top and (not need or usual and v >= need * usual):
            add("breakout", top)
            br = top
        run, side = (run + 1 if (c > vw[i]) == side else 1), c > vw[i]
        if run == KEEP:
            if said not in (None, side):
                add("reclaim" if side else "loss", vw[i])
            said = side
        top = max(top, h)
    return out


def told(raw, n, since, pause=PAUSE, skip=()):
    """Что из смен сказать: {…, said — номер свечи}. since — с какого времени бумага под присмотром; skip — (вид, время), о чём
    уже сказано сообщением о группе."""
    out, wait, last, open_ = [], {}, None, False
    for i in range(WARM, n):
        for e in (e for e in raw if e["i"] == i and e["at"] > since):
            if e["kind"] == "broken":
                wait.pop("hi", None)
                if open_:
                    out.append({**e, "said": i})
                    last, open_ = i, False
            elif e["kind"] == "breakout":
                wait["hi"] = e
            elif not wait.pop("avg", None) and (e["kind"], e["at"]) not in skip:      # ушла и вернулась, пока молчали, — говорить нечего
                wait["avg"] = e
        if wait and (last is None or i - last >= pause):
            k = next(iter(wait))
            out.append({**wait.pop(k), "said": i})
            last, open_ = i, open_ or k == "hi"
    return out


def group(days):
    """Группа слабеет: [{at, names — кто ушёл под среднюю за 15 минут, of}]. days — {бумага: свечи дня}."""
    out, pos = [], {t: {b[0]: (i, b[4] > a) for i, (b, a) in enumerate(zip(bars, averages(bars)))} for t, bars in days.items()}
    for t0 in sorted({b[0] for bars in days.values() for b in bars[WARM:]}):
        now = {t: (p[t0][1], p[t0 - KEEP * STEP][1]) for t, p in pos.items() if t0 in p and t0 - KEEP * STEP in p}
        gone = [t for t, (up, was) in now.items() if was and not up]
        if len(now) >= MIN_GROUP and len(gone) >= SHARE * len(now) and (not out or t0 + STEP - out[-1]["at"] >= GROUP_PAUSE * STEP):
            out.append({"at": t0 + STEP, "names": gone, "of": len(now)})
    return out


def state(bars, norm, pc, spy=(), move=None):
    """Запись о бумаге на закрытие последней свечи. pc — вчерашнее закрытие, spy — свечи S&P, move — опорный ход дня."""
    vw, last, first = averages(bars), bars[-1], bars[0]
    above = [b[4] > a for b, a in zip(bars, vw)]
    same = next((k for k, x in enumerate(reversed(above)) if x != above[-1]), len(above))
    strong, any_ = walk(bars, norm), walk(bars, norm, 0)
    br = max((e for e in strong + any_ if e["kind"] == "breakout"), key=lambda e: e["at"], default=None)
    end = br and next((e for e in (strong if br in strong else any_) if e["kind"] == "broken" and e["i"] > br["i"]), None)
    events = [e for e in strong if e["kind"] in ("loss", "reclaim")] + [e for e in (br, end) if e]
    rise = lambda x: (x[-1][4] / x[0][1] - 1) * 100
    return {"at": (last[0] + STEP).isoformat(), "price": round(last[4], 2), "pc": pc, "high": round(max(b[2] for b in bars), 2), "low": round(min(b[3] for b in bars), 2),
            "vwap": round(vw[-1], 2), "side": "выше" if above[-1] else "ниже", "closes": same, "move": move and round(move, 2),
            "breakout": br and {"level": br["level"], "at": f"{br['at']:%H:%M}", "rvol": br["rvol"], "alive": not end, "broken_at": end and f"{end['at']:%H:%M}"},
            "vs_spy": round(rise(bars) - rise(spy), 1) if spy else None,
            "events": [{"at": e["at"].isoformat(), "kind": e["kind"], "level": e["level"]} for e in sorted(events, key=lambda e: e["at"])]}


def mood(days, spy=()):
    """Группа на последней свече: сколько ниже средней, сколько снизилось за 15 минут; weak — слабеет вместе."""
    days = {t: b for t, b in days.items() if len(b) > KEEP}
    if len(days) < MIN_GROUP:
        return None
    chg = lambda b: (b[-1][4] / b[-1 - KEEP][4] - 1) * 100
    moves = sorted(chg(b) for b in days.values())
    mid = (moves[(len(moves) - 1) // 2] + moves[len(moves) // 2]) / 2
    fell = sum(x < 0 for x in moves)
    return {"of": len(days), "below_average": [t for t, b in days.items() if b[-1][4] <= averages(b)[-1]], "fell_15m": fell, "median_15m_pct": round(mid, 2),
            "spy_15m_pct": round(chg(spy), 2) if len(spy) > KEEP else None, "weak": fell >= SHARE * len(days) and round(mid, 1) <= WEAK}


def load():
    """Последний расчёт; файла нет или он битый — пусто: охрана работает и без состояния."""
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}


def old(rec, now):
    return not rec or now - datetime.fromisoformat(rec["at"]) > timedelta(minutes=OLD)


def plans(watch):
    """{бумага: {role, …}}: позиции, затем присмотр — из списка охраны."""
    out = {p["ticker"]: {"role": "позиция", "kind": p["kind"], "stop": p["stop"], "targets": p["tps"]} for p in watch.get("positions", [])}
    for c in watch.get("candidates", []):
        out.setdefault(c["ticker"], {"role": "присмотр", "zone": [c["lo"], c["hi"]], "broken_below": c.get("break")})
    return out


def read(watch, quotes, now):
    """Состояние для Пульса и чата: {day, group, tickers: [позиции, присмотр, утренний список]}; цена — последняя котировка."""
    saved, mine, out = load(), plans(watch), []
    recs = saved.get("tickers", {})
    for t in dict.fromkeys([*mine, *recs]):
        s, q = recs.get(t), quotes.get(t) or {}
        r = {"ticker": t, **mine.get(t, {"role": "список"}), "old": old(s, now)}
        if s:
            live = q.get("price") if now.timestamp() - (q.get("t") or 0) <= OLD * 60 else None
            px = live or s["price"]
            hi, lo = max(s["high"], px), min(s["low"], px)
            r |= {**s, "price": px, "high": hi, "low": lo, "chg_pct": round((px / s["pc"] - 1) * 100, 2) if s["pc"] else None,
                  "used": round((hi - lo) / s["move"], 1) if s["move"] else None}
        out.append(r)
    return {"day": saved.get("day"), "group": saved.get("group"), "tickers": out}


stamp = lambda iso: f"{datetime.fromisoformat(iso).astimezone(ET):%d.%m %H:%M} ET"


def plan_text(p, px=None):
    """«позиция: стоп 97 (−1.2%), цели 104» или «присмотр: зона 95–98, слом 90»."""
    far = lambda x: f" ({(x / px - 1) * 100:+.1f}%)" if px else ""
    if p["role"] == "позиция":
        return f"позиция: стоп {p['stop']:g}{far(p['stop'])}" + (f", цели {', '.join(f'{x:g}{far(x)}' for x in p['targets'])}" if p["targets"] else "")
    if p["role"] == "присмотр":
        return f"присмотр: зона {p['zone'][0]:g}–{p['zone'][1]:g}" + (f", слом {p['broken_below']:g}" if p["broken_below"] else "")
    return "утренний список"


def group_text(g):
    return (f"Группа за 15 минут: снизились {g['fell_15m']} из {g['of']}, в среднем {g['median_15m_pct']:+.1f}%"
            + (f" (S&P {g['spy_15m_pct']:+.1f}%)" if g["spy_15m_pct"] is not None else "") + f"; ниже средней цены дня {len(g['below_average'])} из {g['of']}")


def card(r):
    """Бумага словами для чата."""
    if "price" not in r:
        return f"{r['ticker']} · {plan_text(r)}\n  данных пока нет: расчёт раз в 5 минут в часы сессии"
    b, out = r["breakout"], [f"{r['side']} средней цены дня {r['vwap']:g} (закрытий подряд: {r['closes']})"]
    if b:
        out.append(f"пробой хая {b['level']:g} в {b['at']}" + (f", объём ×{b['rvol']:g}" if b["rvol"] else "") + (", держится" if b["alive"] else f", сломан в {b['broken_at']}"))
    if r["vs_spy"] is not None:
        out.append(f"к S&P с открытия {r['vs_spy']:+.1f} п.")
    if r["used"]:
        out.append(f"размах дня {r['used']:g}× ожидаемого хода" + (", больше обычного" if r["used"] >= WIDE else ""))
    return (f"{r['ticker']} {r['price']:g}" + (f" ({r['chg_pct']:+.1f}%)" if r["chg_pct"] is not None else "") + f" · {plan_text(r, r['price'])}\n  {' · '.join(out)}\n  "
            + (f"⚠ данные старые: {stamp(r['at'])}" if r["old"] else f"данные на {stamp(r['at'])}"))


END = "Это событие, а не совет: на истории преимущества оно не дало. Решение за тобой."


def event_text(t, e, at, price, plan):
    """Сообщение о событии: что случилось, уровень, что отменит. at — закрытие свечи, на которой говорим, price — её цена."""
    x, held = f"{e['level']:g}", "" if e["at"] == at else f" — с {e['at']:%H:%M}, держится"
    what, why, undo = {
        "breakout": ("📈", f"Закрылась выше прежнего хая дня {x}, объём ×{e['rvol']} к обычному для этого часа.", f"закрытие 5 минут ниже {x}"),
        "broken": ("📉", f"Закрылась обратно ниже {x} — уровня, который пробила раньше.", "новое закрытие выше хая дня"),
        "loss": ("🔻", f"{KEEP} закрытия по 5 минут подряд ниже средней {x}.", f"{KEEP} закрытия подряд выше средней"),
        "reclaim": ("🔺", f"{KEEP} закрытия по 5 минут подряд выше средней {x}.", f"{KEEP} закрытия подряд ниже средней")}[e["kind"]]
    return f"{what} {t} {round(price, 2):g}: {NAMES[e['kind']]}{held} · {at:%H:%M} ET\n{why}\nОтменит: {undo}.\nТвой план — {plan_text(plan, price)}.\n\n{END}"


def group_event_text(g, mine, prices):
    held = [f"{t}: {plan_text(mine[t], prices.get(t))}" for t in g["names"] if mine.get(t, {}).get("role") == "позиция"]
    return "\n".join([f"🔻 Слабеет вся группа: {len(g['names'])} из {g['of']} · {g['at']:%H:%M} ET", f"За 15 минут ушли ниже средней цены дня: {', '.join(g['names'])}.",
                      "Отменит: большинство снова закроется выше своей средней.", *held, "", END])
