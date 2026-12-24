"""«Куда смотреть»: акции США, которые до открытия движутся сильнее своей нормы, и заголовки ночи о них (без LLM).

Кандидаты — твой список плюс весь рынок США (сканер TradingView: капитализация от $1 млрд). Проходят только те, кто сдвинулся
заметно: ≥ MIN_Z дневных сигм и ≥ MIN_CHG %. Таких нет — список пуст, до пяти не добираем (24.12.2026: SPCX и NVDA попали в блок,
стоя на месте, по вчерашней новости, а редкие земли −5…−9% и крипта-акции +3…4% — нет).
Порог — по 3175 утрам бумаг списка (июнь–декабрь 2026, больше всего — последний месяц): все — размах дня 1.01 к обычному, от 0.4 сигмы —
1.08, от 0.6 — 1.17, от 1 — 1.40. Куда пойдёт цена, отбор не говорит; новости — причина, а не фильтр.
linked — бумаги списка из тех же заголовков (23.12: NVDA стояла на месте, а новость SPCX была и про неё).
yesterday — причина из прошлой Сводки, если бумага уже была в блоке.
"""
import json
import re
import urllib.request
from datetime import time, timedelta

import numpy as np

from market_days import at_close, is_open

TOP, MIN_Z, MIN_CHG, MIN_USD, TV_SHARE = 12, 0.6, 1.5, 1e6, 0.1      # минимум оборота премаркета, $; доля полного объёма в свечах TV
MIN_CAP = 1e9
SCAN = "https://scanner.tradingview.com/america/scan"
COLS = ["name", "description", "premarket_close", "premarket_change", "premarket_volume", "market_cap_basic", "industry", "exchange", "typespecs"]
SUFFIX = re.compile(r"[,.]?\s+(Inc|Corp|Corporation|Company|Co|Ltd|Limited|plc|PBC|N\.?V|S\.?A|LP|Holdings?|Group|Class [A-C]|Sponsored.*|ADR.*)\b\.?.*$", re.I)
ETF = set("SPY QQQ IWM RSP QQQE SMH SOXX XLK XLF XLE XLV HYG LQD KRE BIZD GLD TLT IWD IWF SARK DRAM IEF OWL".split())


def market(listed):
    """Кто на рынке США движется до открытия: {тикер: {name, industry, cap_bln}}."""
    q = {"filter": [{"left": "premarket_volume", "operation": "greater", "right": 10000}, {"left": "market_cap_basic", "operation": "greater", "right": 1e8},
                    {"left": "type", "operation": "in_range", "right": ["stock", "dr"]}],
         "columns": COLS, "sort": {"sortBy": "premarket_volume", "sortOrder": "desc"}, "range": [0, 1000]}
    r = urllib.request.Request(SCAN, json.dumps(q).encode(), {"Content-Type": "application/json"})
    return parse(json.load(urllib.request.urlopen(r, timeout=30)), listed)


def parse(raw, listed):
    out = {}
    for t, name, last, chg, vol, cap, industry, exchange, spec in (r["d"] for r in raw["data"]):
        if (abs(chg or 0) >= MIN_CHG and (last or 0) * (vol or 0) >= MIN_USD / 2 and (cap >= MIN_CAP or t in listed)      # /2: сдвиг и оборот точнее проверит move()
                and exchange != "OTC" and "preferred" not in spec and re.fullmatch(r"[A-Z]{1,5}", t)):
            out[t] = {"name": SUFFIX.sub("", name), "industry": industry, "cap_bln": round(cap / 1e9, 1)}
    return out


def session(g, day):
    """Свечи обычной сессии дня (в короткий день — до 13:00)."""
    end = time.fromisoformat(at_close("16:00", day))
    return g[(g.index.time >= time(9, 30)) & (g.index.time < end)]


def move(x, now):
    """Премаркет бумаги против её нормы: {last, chg_pct, z, rvol, usd} или None, если данных мало."""
    day = now.date()
    by = {d: g for d, g in x[x.index <= now].groupby(x[x.index <= now].index.date)}
    past = [d for d in sorted(by) if d < day and is_open(d) and len(session(by[d], d)) >= 20]
    prev = day - timedelta(days=1)
    while not is_open(prev):
        prev -= timedelta(days=1)
    if day not in by or len(past) < 5 or past[-1] != prev:
        return None
    close = [float(session(by[d], d).Close.iloc[-1]) for d in past[-15:]]
    pm = by[day][by[day].index.time < time(9, 30)]
    if pm.empty:
        return None
    vol = [float(by[d][by[d].index.time <= pm.index[-1].time()].Volume.sum()) for d in past[-5:]]
    last, sigma = float(pm.Close.iloc[-1]), float(np.std(np.diff(np.log(close))))
    chg = last / close[-1] - 1
    return {"last": round(last, 2), "prev_pct": round((close[-1] / close[-2] - 1) * 100, 2), "chg_pct": round(chg * 100, 2), "z": round(abs(chg) / sigma, 2) if sigma else 0.0,
            "rvol": round(float(pm.Volume.sum()) / max(np.mean(vol), 1), 2), "usd": float(pm.Volume.sum()) * last / TV_SHARE}


def headlines(t, items, names):
    """Сюжеты ночи о бумаге: по ключу ленты, имени компании или тикеру в заголовке, самые широкие — первыми."""
    pat = [f"(?i:{re.escape(n)})" for n in names or []] + ([rf"\b{t}\b"] if len(t) > 2 else [])
    own = [s for s in items if t in s["keys"] or (pat and re.search("|".join(pat), s["title"]))]
    return sorted(own, key=lambda s: -s.get("n", len(s.get("sources", []))))


def pick(bars, items, now, names=None, listed=None, info=None, yesterday=None):
    """bars — {тикер: свечи 5 минут с премаркетом}; items — digest ленты; names — {тикер: [имена]}; listed — тикеры списка;
    info — ответ market(); yesterday — {тикер: причина} из прошлой Сводки."""
    names, info, yesterday = names or {}, info or {}, yesterday or {}
    listed = set(bars) - set(info) if listed is None else listed
    every = {t: v for t, x in bars.items() if t not in ETF and "-USD" not in t and (v := move(x, now))}
    m = {t: v for t, v in every.items() if v["usd"] >= MIN_USD and v["z"] >= MIN_Z and abs(v["chg_pct"]) >= MIN_CHG}
    rank = lambda k: {t: i / max(len(m) - 1, 1) for i, t in enumerate(sorted(m, key=lambda t: m[t][k]))}
    rz, rv = rank("z"), rank("rvol")
    out = []
    for t in sorted(m, key=lambda t: -(rz[t] + rv[t]))[:TOP]:
        i = info.get(t, {})
        own = names.get(t) or ([i["name"]] if " " in i.get("name", "") else [])      # «Strategy» ловило бы чужие заголовки
        hs = headlines(t, items, own)
        keys = [k for s in hs for k in s["keys"] if k != t and k in listed and k not in ETF]
        linked = sorted({k for k in keys if keys.count(k) >= 2}, key=lambda k: -keys.count(k))[:3]
        out.append({"ticker": t, "name": i.get("name"), "industry": i.get("industry"), "listed": t in listed, "yesterday": yesterday.get(t),
                    **{k: v for k, v in m[t].items() if k != "usd"}, "usd_mln": round(m[t]["usd"] / 1e6, 1),
                    "headlines": [{"id": s.get("id"), "title": s["title"], "n": s.get("n"), "keys": s["keys"]} for s in hs[:12]],
                    "linked": [{"ticker": k, "yesterday": yesterday.get(k), **({x: every[k][x] for x in ("last", "chg_pct", "rvol")} if k in every else {})}
                               for k in linked]})
    return out
