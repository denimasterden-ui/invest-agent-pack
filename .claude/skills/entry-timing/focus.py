"""«Куда смотреть»: бумаги, которые до открытия движутся сильнее своей нормы, и заголовки ночи о них (без LLM).

Отбор — среднее двух рангов: |изменение к закрытию| в дневных сигмах и объём премаркета к норме за 5 дней. На 16 утрах декабря
2026 такие бумаги ходили за день сильнее остальных (размах 1.70 против 1.22 сигмы, 14 дней из 16); число новостей само по себе этого не
давало, поэтому новости — причина, а не фильтр. Куда пойдёт цена, отбор не говорит.
linked — бумаги списка из тех же заголовков (23.12: NVDA стояла на месте, а новость SPCX была и про неё).
"""
import re
from datetime import time, timedelta

import numpy as np

from market_days import at_close, is_open

TOP, MIN_USD, TV_SHARE = 5, 5e6, 0.1      # минимум оборота премаркета; доля полного объёма в свечах TV
ETF = set("SPY QQQ IWM RSP QQQE SMH SOXX XLK XLF XLE XLV HYG LQD KRE BIZD GLD TLT IWD IWF SARK DRAM IEF OWL".split())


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
    return {"last": round(last, 2), "chg_pct": round(chg * 100, 2), "z": round(abs(chg) / sigma, 2) if sigma else 0.0,
            "rvol": round(float(pm.Volume.sum()) / max(np.mean(vol), 1), 2), "usd": float(pm.Volume.sum()) * last / TV_SHARE}


def headlines(t, items, names):
    """Сюжеты ночи о бумаге: по ключу ленты или по имени компании в заголовке, самые широкие — первыми."""
    pat = re.compile("|".join(re.escape(n) for n in names), re.I) if names else None
    own = [s for s in items if t in s["keys"] or (pat and pat.search(s["title"]))]
    return sorted(own, key=lambda s: -s.get("n", len(s.get("sources", []))))


def pick(bars, items, now, names=None, listed=None):
    """bars — {тикер: свечи 5 минут с премаркетом}; items — digest ленты; names — {тикер: [имена]}; listed — тикеры списка."""
    names = names or {}
    m = {t: v for t, x in bars.items() if t not in ETF and (v := move(x, now)) and v["usd"] >= MIN_USD}
    if not m:
        return []
    rank = lambda k: {t: i / max(len(m) - 1, 1) for i, t in enumerate(sorted(m, key=lambda t: m[t][k]))}
    rz, rv = rank("z"), rank("rvol")
    out = []
    for t in sorted(m, key=lambda t: -(rz[t] + rv[t]))[:TOP]:
        hs = headlines(t, items, names.get(t))
        keys = [k for s in hs for k in s["keys"] if k != t and k in (listed or m) and k not in ETF]
        linked = sorted({k for k in keys if keys.count(k) >= 2}, key=lambda k: -keys.count(k))[:3]
        out.append({"ticker": t, **{k: v for k, v in m[t].items() if k != "usd"}, "usd_mln": round(m[t]["usd"] / 1e6, 1),
                    "headlines": [{"id": s.get("id"), "title": s["title"], "n": s.get("n"), "keys": s["keys"]} for s in hs[:12]],
                    "linked": [{"ticker": k, **({x: m[k][x] for x in ("last", "chg_pct", "rvol")} if k in m else {})} for k in linked]})
    return out
