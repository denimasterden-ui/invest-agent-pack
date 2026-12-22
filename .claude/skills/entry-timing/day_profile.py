"""Профиль дня (day-mode, без LLM): где мы внутри дня и чем этот день разумно «забирать».

  python day_profile.py AVGO [MU ...]          # JSON по бумагам на сейчас

По бумаге:
  implied_move — ожидаемый ход дня по ATM-стрэддлу ближней экспирации, приведённый к одному дню (≈ стрэддл/√дней);
  zones        — вчерашнее закрытие ± implied_move: где рынок «ждёт» хай и лой дня;
  or30         — диапазон первых 30 минут; vwap; type — тип дня по OR30 и VWAP:
                 тренд вверх / тренд вниз (вышли из OR30 и держимся по ту же сторону VWAP), разворот (вышли и вернулись
                 за VWAP), боковик (внутри OR30);
  used         — какую долю implied_move день уже прошёл (хай−лой / ход): ≥1 — запас дня выбран;
  iv_vs_hv     — ATM IV к 20-дневной исторической волатильности: >1.3 — опционы дорогие (спреды/продажа),
                 <0.9 — дешёвые (покупка допустима). Это класс инструмента, не совет.
IV вне торговых часов США неточен (котировки опционов стоят) — поле stale_iv.
"""
import json
import math
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from market_days import at_close, is_open

ET = ZoneInfo("America/New_York")


def profile(bars, prev_close, implied_move, iv=None, hv20=None, now=None):
    """bars — [(время ET, open, high, low, close, volume)] 5-минуток сегодняшней сессии."""
    if not bars:
        return {"error": "нет баров сегодняшней сессии"}
    first = [b for b in bars if b[0].strftime("%H:%M") < "10:00"]
    or_hi, or_lo = max(b[2] for b in first), min(b[3] for b in first)
    vol = sum(b[5] for b in bars) or 1
    vwap = sum((b[2] + b[3] + b[4]) / 3 * b[5] for b in bars) / vol
    last, hi, lo = bars[-1][4], max(b[2] for b in bars), min(b[3] for b in bars)
    broke_up, broke_dn = hi > or_hi, lo < or_lo
    if len(first) == len(bars):
        kind = "рано: идёт диапазон первых 30 минут"
    elif broke_up and last > or_hi and last > vwap:
        kind = "тренд вверх"
    elif broke_dn and last < or_lo and last < vwap:
        kind = "тренд вниз"
    elif (broke_up and last < vwap) or (broke_dn and last > vwap):
        kind = "разворот"
    else:
        kind = "боковик"
    out = {"last": round(last, 2), "prev_close": round(prev_close, 2), "chg_pct": round((last / prev_close - 1) * 100, 2),
           "high": [max(bars, key=lambda b: b[2])[0].strftime("%H:%M"), round(hi, 2)],
           "low": [min(bars, key=lambda b: b[3])[0].strftime("%H:%M"), round(lo, 2)],
           "or30": [round(or_lo, 2), round(or_hi, 2)], "vwap": round(vwap, 2),
           "vs_vwap_pct": round((last / vwap - 1) * 100, 2), "type": kind}
    if implied_move:
        out["implied_move"] = round(implied_move, 2)
        out["implied_move_pct"] = round(implied_move / prev_close * 100, 2)
        out["zones"] = {"high": round(prev_close + implied_move, 2), "low": round(prev_close - implied_move, 2)}
        out["used"] = round((hi - lo) / implied_move, 2)
    if iv and hv20:
        r = iv / hv20
        out["iv_vs_hv"] = round(r, 2)
        out["options"] = ("дорогие: спреды / продажа пут-спреда, не голый колл" if r > 1.3 else
                          "дешёвые: покупка опционов допустима" if r < 0.9 else "средние: debit-спред")
    return out


def hv_ex_gap(closes):
    """HV20 без одного отчётного гэпа: самый большой |ход| выкидывается, если он > 3× медианы. Иначе после отчёта HV
    раздут на месяц, и опционы ложно выглядят «дешёвыми» (15.12: IV/HV < 0.9 при реально средних ценах)."""
    rets = [math.log(a / b) for a, b in zip(closes[1:], closes[:-1])]
    big = max(rets, key=abs)
    if abs(big) > 3 * sorted(abs(r) for r in rets)[len(rets) // 2]:
        rets.remove(big)
    return (sum(r * r for r in rets) / len(rets)) ** 0.5 * math.sqrt(252)


def fetch(ticker, now):
    prev_close, move, iv, hv20, bars = inputs(ticker, now)
    out = profile(bars, prev_close, move, iv, hv20, now)
    out["stale_iv"] = not (is_open(now.date()) and "09:30" <= now.strftime("%H:%M") < at_close("16:00", now.date()))
    return out


def inputs(ticker, now):
    """Сырьё профиля: (вчерашнее закрытие, ожидаемый ход дня, ATM IV, HV20, 5-минутки сегодня). До открытия bars = []."""
    import yfinance as yf
    t = yf.Ticker(ticker)
    d = t.history(period="2mo", interval="1d")
    day = now.date()
    daily = d[d.index.date < day].copy()
    if math.isnan(daily.Close.iloc[-1]):      # yfinance иногда отдаёт свежую дневную свечу пустой — берём 5-минутки
        m5 = t.history(period="5d", interval="5m")
        m5.index = m5.index.tz_convert(ET)
        last = daily.index[-1].date()
        s = m5[(m5.index.date == last) & (m5.index.strftime("%H:%M") < "16:00")].Close.dropna()
        daily.loc[daily.index[-1], "Close"] = float(s.iloc[-1]) if len(s) else float("nan")
    daily = daily.dropna(subset=["Close"])
    if daily.index[-1].date() != d[d.index.date < day].index[-1].date():
        raise ValueError("нет закрытия прошлой сессии")
    prev_close = float(daily.Close.iloc[-1])
    hv20 = hv_ex_gap([float(x) for x in daily.Close.iloc[-21:]])
    m = t.history(period="1d", interval="5m")
    m.index = m.index.tz_convert(ET)
    m = m[(m.index.date == day) & (m.index.strftime("%H:%M") >= "09:30") & (m.index.strftime("%H:%M") < "16:00")]
    bars = [(i.to_pydatetime(), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume))
            for i, r in m.iterrows()]
    move = iv = None
    exps = [e for e in t.options if date.fromisoformat(e) >= day]
    if exps:
        ch = t.option_chain(exps[0])
        spot = bars[-1][4] if bars else prev_close
        mid = lambda df: float(((df.bid + df.ask) / 2).where((df.bid > 0) & (df.ask > 0), df.lastPrice).iloc[0])
        c = ch.calls.iloc[(ch.calls.strike - spot).abs().argsort()[:1]]
        p = ch.puts.iloc[(ch.puts.strike - spot).abs().argsort()[:1]]
        days = max((date.fromisoformat(exps[0]) - day).days, 0) + 1
        move = (mid(c) + mid(p)) / math.sqrt(days)
        iv = float((c.impliedVolatility.iloc[0] + p.impliedVolatility.iloc[0]) / 2) or None
    return prev_close, move, iv, hv20, bars


def main(argv):
    now = datetime.now(ET)
    res = {}
    for tk in argv:
        try:
            res[tk] = fetch(tk, now)
        except Exception as e:  # одна бумага не роняет остальные
            res[tk] = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps({"as_of": now.isoformat(timespec="minutes"), "tickers": res}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
