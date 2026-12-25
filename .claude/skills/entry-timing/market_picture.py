"""Картина рынка для Сводки: где мы в диапазоне, чего ждать и как часто похожее шло вверх и вниз (без LLM).

  python market_picture.py                      # JSON на сейчас
  python market_picture.py --asof 2026-12-22    # как было бы после закрытия этого дня

Диапазон — закрытия S&P 500 за 25 сессий до последней: сама она границу не двигает, иначе новый верх всегда «+0%» (24.12).
record — максимум закрытия за всю историю. «пила» — цена в нём минимум дважды была и у низа, и у верха (крайние 20%,
между касаниями — другой край). Частоты — та же ширина и та же треть диапазона в истории с 1990 года: где цена
оказалась через 20 сессий, рядом та же доля для любого дня — без неё частота ничего не значит.
Обычный ход — 68% случаев при близком VIX. Частоты — не вероятности: случаи пересекаются по смыслу, а не по датам.
"""
import json
import sys
from datetime import date, datetime

import numpy as np
import pandas as pd

from market_days import ET, next_open, session, session_day

WIN, AHEAD, EDGE, GAP = 25, 20, .20, 15
SECTORS = {"XLK": "технологии", "XLF": "финансы", "XLE": "энергетика", "XLV": "здравоохранение", "XLI": "промышленность",
           "XLY": "потребление", "XLP": "товары первой необходимости", "XLU": "коммунальные", "XLC": "связь", "XLB": "сырьё", "XLRE": "недвижимость"}
MOVES = {"^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "RSP": "средняя бумага S&P (RSP)", "IWM": "малые компании (IWM)", "SMH": "чипы (SMH)"}


def spot(w):
    """(верх, низ, место 0–1) последней цены в окне закрытий."""
    hi, lo = float(w.max()), float(w.min())
    return hi, lo, (float(w.iloc[-1]) - lo) / (hi - lo)


def touches(w):
    """Чередование касаний краёв окна: ['низ', 'верх', 'низ', …]."""
    hi, lo, _ = spot(w)
    out = []
    for x in (w - lo) / (hi - lo):
        side = "низ" if x <= EDGE else "верх" if x >= 1 - EDGE else None
        if side and (not out or out[-1] != side):
            out.append(side)
    return out


def kind(w):
    """Пила / тренд вверх / тренд вниз / переход — по касаниям краёв."""
    t = touches(w)
    if t.count("низ") >= 2 and t.count("верх") >= 2:
        return "пила"
    return {"верх": "тренд вверх", "низ": "тренд вниз"}[t[-1]] if len(t) == 2 and spot(w)[2] * (t[-1] == "верх") + (1 - spot(w)[2]) * (t[-1] == "низ") > .8 else "переход"


def third(pos):
    return "у верха" if pos >= 2 / 3 else "у низа" if pos <= 1 / 3 else "в середине"


def history(c, width, place):
    """Где цена была через AHEAD сессий после похожего дня: выше верха / внутри / ниже низа, доля роста — и та же доля для
    всех дней. «Что коснётся первым» не считаем: у верха до него ближе, и ответ «вверх» получается сам собой."""
    v, last, res = c.values, -99, []
    for i in range(WIN - 1, len(v) - AHEAD):
        w = v[i - WIN + 1:i + 1]
        hi, lo = w.max(), w.min()
        if i - last < GAP or not .7 * width <= hi / lo - 1 <= 1.4 * width or third((v[i] - lo) / (hi - lo)) != place:
            continue
        last, e = i, v[i + AHEAD]
        res.append(("выше" if e > hi else "ниже" if e < lo else "внутри", e / v[i] - 1))
    base = v[AHEAD:] / v[:-AHEAD] - 1
    if not res:
        return {"cases": 0}
    n, r = [x[0] for x in res], np.array([x[1] for x in res]) * 100
    share = lambda k: round(100 * n.count(k) / len(n))
    return {"cases": len(res), "above_top_pct": share("выше"), "inside_pct": share("внутри"), "below_bottom_pct": share("ниже"),
            "rose_pct": round(100 * float((r > 0).mean())), "rose_any_day_pct": round(100 * float((base > 0).mean())),
            "bad_case_pct": round(float(np.quantile(r, .1)), 1)}


def usual(c, vix, k):
    """Границы обычного хода (68%) за k сессий при VIX в пределах ±2.5 от текущего."""
    r = (c.shift(-k) / c - 1)[(vix - vix.iloc[-1]).abs() <= 2.5].dropna()
    return [round(float(c.iloc[-1] * (1 + q))) for q in r.quantile([.16, .84])]


def picture(px, asof=None):
    """px — таблица закрытий (тикеры в столбцах)."""
    if asof:
        px = px[px.index <= pd.Timestamp(asof)]
    c = px["^GSPC"].dropna()
    if asof and str(c.index[-1].date()) != asof:
        raise SystemExit(f"нет закрытия S&P за {asof} (последнее — {c.index[-1].date()})")
    vix, w = px["^VIX"].reindex(c.index).ffill(), c.iloc[-WIN:]
    hi, lo, pos = spot(w)
    width = hi / lo - 1
    chg = {t: round((float(s.iloc[-1]) / float(s.iloc[-2]) - 1) * 100, 2) for t in [*MOVES, *SECTORS]
           if len(s := px[t].dropna()) > 1 and s.index[-1] == c.index[-1]}      # нет свежей свечи — не показываем вчерашнее
    sect = sorted(((v, SECTORS[t]) for t, v in chg.items() if t in SECTORS))
    same = sum(v * chg["^GSPC"] > 0 for v, _ in sect)
    past = c.iloc[-WIN - 1:-1]
    hi, lo, now = float(past.max()), float(past.min()), float(c.iloc[-1])
    ref = lambda x: {"level": round(x), "date": past.index[int(np.argmin((past - x).abs().values))].strftime("%d.%m"),
                     "dist_pct": round((x / now - 1) * 100, 1)}
    nxt = next_open(date.fromisoformat(asof)) if asof else session_day(datetime.now(ET))
    return {"asof": str(c.index[-1].date()), "next_session": session(nxt), "spx": round(now, 2), "kind": kind(w),
            "place": "выше диапазона" if now > hi else "ниже диапазона" if now < lo else third((now - lo) / (hi - lo)),
            "position_pct": round((now - lo) / (hi - lo) * 100), "top": ref(hi), "bottom": ref(lo),
            "record": {"level": round(float(c.max())), "date": c.idxmax().strftime("%d.%m.%Y"), "from_record_pct": round((now / float(c.max()) - 1) * 100, 1)}, "vix": round(float(vix.iloc[-1]), 1),
            "usual_day": usual(c, vix, 1), "usual_week": usual(c, vix, 5),
            "history_20d": history(c, width, third(pos)),
            "last_session": {"moves_pct": {MOVES[t]: chg.get(t) for t in MOVES}, "worst": sect[:3], "best": sect[:-4:-1],
                             "sectors_same_side": f"{same} из {len(sect)}" if len(sect) >= 8 else None}}


def load():
    import yfinance as yf
    ts = ["^GSPC", "^VIX", *[t for t in MOVES if t != "^GSPC"], *SECTORS]
    long = yf.download(["^GSPC", "^VIX"], start="1990-01-01", progress=False, auto_adjust=False)["Close"]
    short = {t: yf.Ticker(t).history(period="2mo", auto_adjust=False) for t in ts}
    from tv_quotes import overlay
    overlay(short)            # пустая последняя свеча Yahoo → цена TradingView
    cols = {}
    for t, d in short.items():
        s = d.Close.dropna()
        s.index = pd.to_datetime(s.index.date)
        cols[t] = s
    px = pd.DataFrame(cols)
    return px.combine_first(long).sort_index()


if __name__ == "__main__":
    asof = sys.argv[sys.argv.index("--asof") + 1] if "--asof" in sys.argv else None
    if asof:
        date.fromisoformat(asof)
    print(json.dumps(picture(load(), asof), ensure_ascii=False, indent=1))
