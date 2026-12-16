"""Внутридневной поток: что с чем двигается сейчас — рынок, ширина, макро, фокус-бумаги, ротация, уровни.

  "$INVEST_PY" intraday_flow.py AVGO --peers MRVL,ANET,SMH   # фокус + соседи
  "$INVEST_PY" intraday_flow.py                              # только рынок и ротация

Все проценты считает скрипт; анализ «почему» — по методу в SKILL.md.
"""
import json, os, sys, warnings
from datetime import time
import pandas as pd, yfinance as yf

warnings.filterwarnings("ignore")
ET = "America/New_York"
BOARD = ["SPY", "QQQ", "IWM", "RSP", "QQQE", "SMH", "XLK", "XLF", "XLE", "XLV"]
MACRO = ["DX-Y.NYB", "^TNX", "^VIX", "HYG"]   # DXY и 10y торгуются почти круглосуточно
WATCHLIST = os.environ.get("WATCHLIST_FILE", os.path.expanduser("~/.cache/invest-regime/watchlist.json"))
LEVELS = os.environ.get("LEVELS_FILE", os.path.expanduser("~/.cache/invest-regime/levels.json"))
HQ = os.path.join(os.path.dirname(__file__), "..", "entry-timing", "hq.json")


def pct(a, b):
    return (a / b - 1) * 100 if b else float("nan")


def vwap(p, v):
    return (p * v).sum() / v.sum() if v.sum() else float("nan")


def updown(p, v):
    """Объём на растущих минутах / на падающих. >1 — покупатель ведёт."""
    d = p.diff()
    dn = v[d < 0].sum()
    return v[d > 0].sum() / dn if dn else float("nan")


def load(tickers, days="5d"):
    d = yf.download(tickers, period=days, interval="1m", progress=False, auto_adjust=False)
    d.index = d.index.tz_convert(ET)
    return d["Close"], d["Volume"], d["Open"]


def split(close, vol, t):
    """Сегодня (сессия) и закрытие прошлого дня. Последний бар с нулевым объёмом выбрасывается."""
    c, v = close[t].dropna(), vol[t].reindex(close[t].dropna().index).fillna(0)
    if not len(c):   # yfinance не отдал тикер
        return c, v, float("nan")
    if len(v) and len(v) and v.iloc[-1] == 0 and t not in MACRO and not t.startswith("^"):
        c, v = c.iloc[:-1], v.iloc[:-1]
    day = c.index[-1].date()
    prev = c[c.index.date < day]
    if t not in MACRO:
        prev = prev[(prev.index.time >= time(9, 30)) & (prev.index.time < time(16, 0))]
    today = c.index.date == day
    return c[today], v[today], (prev.iloc[-1] if len(prev) else float("nan"))


def row(close, vol, t, opn=None):
    c, v, pc = split(close, vol, t)
    if not len(c):
        return None
    n = c.iloc[-1]
    back = lambda m: pct(n, c[c.index <= c.index[-1] - pd.Timedelta(minutes=m)].iloc[-1]) if (c.index <= c.index[-1] - pd.Timedelta(minutes=m)).any() else float("nan")
    return dict(t=t, px=n, prev=pct(n, pc), open=pct(n, opn[t].get(c.index[0], c.iloc[0]) if opn is not None else c.iloc[0]), m15=back(15), m30=back(30),
                lo=c.min(), hi=c.max(), at=c.index[-1].strftime("%H:%M"), c=c, v=v)


def same_window_volume(t, now):
    """Объём с 09:30 до now: сегодня / среднее 10 прошлых дней за то же окно."""
    d = yf.download(t, period="1mo", interval="5m", progress=False)
    if d.empty:   # yfinance иногда не отдаёт — не валим весь снимок
        return float("nan")
    d.index = d.index.tz_convert(ET)
    v = d["Volume"].iloc[:, 0] if isinstance(d["Volume"], pd.DataFrame) else d["Volume"]
    w = v[(v.index.time >= time(9, 30)) & (v.index.time <= now)]
    by = w.groupby(w.index.date).sum()
    return by.iloc[-1] / by.iloc[-11:-1].mean() if len(by) > 2 else float("nan")


def main(argv):
    focus = [a.upper() for a in argv if not a.startswith("--") and (argv.index(a) == 0 or argv[argv.index(a) - 1] != "--peers")]
    peers = argv[argv.index("--peers") + 1].upper().split(",") if "--peers" in argv else []
    wl = sorted({t for g in json.load(open(WATCHLIST))["groups"].values() for t in g}) if os.path.exists(WATCHLIST) else []
    names = list(dict.fromkeys(BOARD + MACRO + focus + peers + wl))
    close, vol, opn = load(names)
    R = {t: r for t in names if t in close and (r := row(close, vol, t, opn))}

    first = R.get("SPY")
    print(f"Снимок {first['at'] if first else '?'} ET · данные yfinance 1m"
          + (" · ⚠️ первые 30 мин сессии — минутки нестабильны" if first and first["c"].index[-1].time() < time(10, 0) else ""))
    print(f"\n{'':9}{'к закр':>8}{'от откр':>8}{'15 мин':>8}{'30 мин':>8}")
    for t in BOARD + MACRO:
        if t in R:
            r = R[t]
            print(f"{t:9}{r['prev']:8.2f}{r['open']:8.2f}{r['m15']:8.2f}{r['m30']:8.2f}   {r['px']:.3f}")

    g = lambda a, b, k="prev": R[a][k] - R[b][k] if a in R and b in R else float("nan")
    print("\nШирина (п.п., к закр / от откр):")
    for a, b, what in [("QQQ", "SPY", "Nasdaq против S&P"), ("QQQE", "QQQ", "NDX равный вес против взвеш. (<0 — узкое лидерство)"),
                       ("RSP", "SPY", "S&P равный вес против взвеш."), ("IWM", "SPY", "малые против больших"), ("SMH", "QQQ", "чипы против NDX")]:
        print(f"  {a}−{b}: {g(a, b):6.2f} / {g(a, b, 'open'):6.2f}  {what}")

    bench = R.get(peers[-1]) if peers and peers[-1] in R else R.get("SMH")
    for t in focus + peers:
        if t not in R:
            print(f"\n{t}: нет данных"); continue
        r = R[t]; c, v = r["c"], r["v"]
        lo_at = c.idxmin(); after = c.index > lo_at
        print(f"\n{t} {r['px']:.2f} @{r['at']} · к закр {r['prev']:.2f}% · от откр {r['open']:.2f}% · диапазон {r['lo']:.2f}–{r['hi']:.2f} (мин в {lo_at.strftime('%H:%M')})")
        vw = vwap(c, v)
        print(f"  VWAP {vw:.2f} ({'выше' if r['px'] > vw else 'ниже'}, {pct(r['px'], vw):.2f}%) · up/down день {updown(c, v):.2f} · с минимума {updown(c[after], v[after]):.2f}"
              f" · объём к норме окна {same_window_volume(t, c.index[-1].time()):.2f}×")
        if bench and bench["t"] != t:
            bc = bench["c"]
            print(f"  против {bench['t']}: от откр {r['open'] - bench['open']:+.2f} п.п. · с минимума {t} {pct(r['px'], c[lo_at]) - pct(bc.iloc[-1], bc.asof(lo_at)):+.2f} п.п. · 30 мин {r['m30'] - bench['m30']:+.2f} п.п.")

    rot = [R[t] for t in wl if t in R and R[t]["m30"] == R[t]["m30"]]
    if rot:
        rot.sort(key=lambda r: r["m30"])
        f = lambda rs: " · ".join(f"{r['t']} {r['m30']:+.2f}" for rs_ in [rs] for r in rs_)
        print(f"\nРотация за 30 мин (список наблюдения, {len(rot)} бумаг):\n  ↑ {f(rot[::-1][:6])}\n  ↓ {f(rot[:6])}")

    if os.path.exists(LEVELS):
        near = []
        for l in json.load(open(LEVELS))["levels"]:
            if l["ticker"] in R and "price" in l:   # clock-напоминания без цены
                d = pct(R[l["ticker"]]["px"], l["price"])
                if abs(d) <= 3:
                    near.append(f"  {l['id']:16} {l['price']:>9} ({'закр.' if l.get('basis') == 'close' else 'касание'}) · цена {R[l['ticker']]['px']:.2f} · {d:+.2f}%")
        if near:
            print("\nУровни сторожа в пределах 3%:\n" + "\n".join(near))

    if os.path.exists(HQ) and first:
        day = str(first["c"].index[-1].date())
        sys.path.insert(0, os.path.dirname(HQ))
        from econ_calendar import events   # + макро-данные из фида (16.12.2026)
        ev = [e for e in events(json.load(open(HQ)).get("events", [])) if e["at"][:10] == day]
        print("\nСобытия дня (штаб + календарь): " + ("; ".join(f"{e['at'][11:16]} {e['label']}" for e in ev) if ev else "нет — сверить календарь ФРС/данных поиском"))


if __name__ == "__main__":
    main(sys.argv[1:])
