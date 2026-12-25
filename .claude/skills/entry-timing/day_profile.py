"""Профиль дня (day-mode, без LLM): где мы внутри дня и чем этот день разумно «забирать».

  python day_profile.py AVGO [MU ...]          # JSON по бумагам на сейчас

По бумаге:
  implied_move — опорный ход дня: один на сессию, для охраны, карточки, профиля и Пульса (inputs);
  zones        — вчерашнее закрытие ± implied_move: где рынок «ждёт» хай и лой дня;
  or30         — диапазон первых 30 минут; vwap; type — тип дня по OR30 и VWAP:
                 тренд вверх / тренд вниз (вышли из OR30 и держимся по ту же сторону VWAP), разворот (вышли и вернулись
                 за VWAP), боковик (внутри OR30);
  used         — размах дня (хай−лой) в ходах; ход — в одну сторону, поэтому 1–2 обычны, ≥2 — размах дня больше обычного;
  iv_vs_hv     — ATM IV к 20-дневной исторической волатильности: >1.3 — опционы дорогие (спреды/продажа),
                 <0.9 — дешёвые (покупка допустима). Это класс инструмента, не совет.
IV вне торговых часов США неточен (котировки опционов стоят) — поле stale_iv.
"""
import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import ticker_state as ts
import tv_bars
from market_days import at_close, is_open
from tv_quotes import QUOTES

ET = ZoneInfo("America/New_York")
MISMATCH = Path.home() / ".cache" / "invest-regime" / "price_mismatch.jsonl"
SANE = (0.25, 3)      # стрэддл вне этих долей обычного хода — плохая котировка
MOVES = Path.home() / ".cache" / "invest-regime" / "day_moves.jsonl"      # опорный ход: первая запись дня по бумаге — для всех


def profile(bars, prev_close, implied_move, iv=None, hv20=None, now=None):
    """bars — [(время ET, open, high, low, close, volume)] 5-минуток сегодняшней сессии."""
    if not bars:
        return {"error": "нет баров сегодняшней сессии"}
    first = [b for b in bars if b[0].strftime("%H:%M") < "10:00"]
    or_hi, or_lo = max(b[2] for b in first), min(b[3] for b in first)
    vwap = ts.averages([b for b in bars if not now or b[0] + ts.STEP <= now] or bars)[-1]      # по закрытым свечам, как у всех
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
    prev_close, move, iv, hv20, bars, src, move_src = inputs(ticker, now)
    check_close(ticker, prev_close, now)
    out = {"source": src, **profile(bars, prev_close, move, iv, hv20, now)}
    out["move_source"] = move_src
    out["stale_iv"] = not (is_open(now.date()) and "09:30" <= now.strftime("%H:%M") < at_close("16:00", now.date()))
    return out


def recorded(ticker, day):
    """Опорный ход дня, записанный первым запросом сессии: {day, ticker, pc, move, src, at} или None."""
    rows = map(json.loads, MOVES.read_text().splitlines()) if MOVES.exists() else ()
    return next((r for r in rows if r["ticker"] == ticker and r["day"] == day.isoformat()), None)


def full_day(straddle, expiry, now):
    """Стрэддл → ход полной сессии: делим на √(остаток сегодняшней сессии + торговые дни до экспирации)."""
    day, mins = now.date(), lambda hm: int(hm[:2]) * 60 + int(hm[3:])
    end = mins(at_close("16:00", day))
    left = min((end - mins(now.strftime("%H:%M"))) / (end - mins("09:30")), 1)
    after = sum(is_open(day + timedelta(days=i)) for i in range(1, (expiry - day).days + 1))
    return straddle / math.sqrt(left + after)


def check_close(ticker, prev_close, now, quotes=None):
    """Закрытие прошлой сессии против потока TV: расходится больше 0.3% — ошибка вместо неверного процента, запись для health."""
    if quotes is None:
        quotes = json.loads(QUOTES.read_text())["quotes"] if QUOTES.exists() else {}
    q = quotes.get(ticker) or {}
    if not q.get("price") or q.get("chg_pct") is None or datetime.fromtimestamp(q.get("t", 0), ET).date() != now.date():
        return
    stream = q["price"] / (1 + q["chg_pct"] / 100)
    if abs(prev_close / stream - 1) > 0.003:
        MISMATCH.parent.mkdir(parents=True, exist_ok=True)
        with MISMATCH.open("a") as f:
            f.write(json.dumps({"ts": now.isoformat(timespec="minutes"), "ticker": ticker, "used": prev_close, "stream": round(stream, 2)}) + "\n")
        raise ValueError(f"закрытие прошлой сессии не сходится: {prev_close:g} против {stream:.2f} в потоке TV")


def fill_last_close(daily, day, fetch_m5):
    """Дневки до day с закрытием именно прошлой сессии. Yahoo отдаёт её пустой или не отдаёт вовсе (23.12: не было строки
    22.12, SMH показал −4.4% вместо +0.4%) — тогда берём закрытие из 5-минуток; нет и там — ошибка, а не старая цена."""
    prev = day - timedelta(days=1)
    while not is_open(prev):
        prev -= timedelta(days=1)
    daily = daily[daily.index.date < day].dropna(subset=["Close"]).copy()
    if daily.index[-1].date() == prev:
        return daily
    m5 = fetch_m5()
    m5.index = m5.index.tz_convert(ET)
    s = m5[(m5.index.date == prev) & (m5.index.strftime("%H:%M") < at_close("16:00", prev))].Close.dropna()
    if not len(s):
        raise ValueError(f"нет закрытия прошлой сессии {prev}")
    daily.loc[daily.index[-1] + (prev - daily.index[-1].date()), "Close"] = float(s.iloc[-1])
    return daily


def inputs(ticker, now):
    """Сырьё профиля: (вчерашнее закрытие, опорный ход дня, ATM IV, HV20, 5-минутки сегодня, источник цен, источник хода).
    До открытия bars = []. Ход считается один раз: первый запрос сессии его записывает, остальные берут запись."""
    import yfinance as yf
    t = yf.Ticker(ticker)           # опционы — только здесь; цены — TradingView, Yahoo — резерв
    day = now.date()
    m5, d1 = (tv_bars.load([ticker], res, n).get(ticker) for res, n in (("5", 400), ("1D", 60)))
    src = "TV" if m5 is not None and d1 is not None else "резерв: Yahoo"
    d = d1 if src == "TV" else t.history(period="2mo", interval="1d")
    daily = fill_last_close(d, day, lambda: m5 if src == "TV" else t.history(period="5d", interval="5m"))
    prev_close = float(daily.Close.iloc[-1])
    hv20 = hv_ex_gap([float(x) for x in daily.Close.iloc[-21:]])
    m = m5 if src == "TV" else t.history(period="1d", interval="5m")
    m.index = m.index.tz_convert(ET)
    m = m[(m.index.date == day) & (m.index.strftime("%H:%M") >= "09:30") & (m.index.strftime("%H:%M") < at_close("16:00", day))]
    bars = [(i.to_pydatetime(), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume))
            for i, r in m.iterrows()]
    iv, hm = None, now.strftime("%H:%M")
    move, move_src = .8 * prev_close * hv20 / math.sqrt(252), "HV20 — опционов нет"      # .8σ — средний |ход|, как у стрэддла
    exps = [e for e in t.options if date.fromisoformat(e) >= day]
    if exps:
        ch = t.option_chain(exps[0])
        spot = bars[-1][4] if bars else prev_close
        c = ch.calls.iloc[(ch.calls.strike - spot).abs().argsort()[:1]]
        p = ch.puts.iloc[(ch.puts.strike - spot).abs().argsort()[:1]]
        q = [float(x) for leg in (c, p) for x in (leg.bid.iloc[0], leg.ask.iloc[0])]
        if hm >= at_close("15:00", day):
            move_src = "HV20 — до закрытия меньше часа"
        elif not all(x > 0 for x in q):
            move_src = "HV20 — у опционов нет живых цен"
        elif SANE[0] <= (x := full_day(sum(q) / 2, date.fromisoformat(exps[0]), now)) / move <= SANE[1]:
            move, move_src = x, "стрэддл"
        else:
            move_src = f"HV20 — стрэддл ±{x:.2f} не похож на обычный ход"
        iv = float((c.impliedVolatility.iloc[0] + p.impliedVolatility.iloc[0]) / 2) or None
    if is_open(day) and "09:30" <= hm < at_close("16:00", day):
        if not recorded(ticker, day):
            check_close(ticker, prev_close, now)
            MOVES.parent.mkdir(parents=True, exist_ok=True)
            with MOVES.open("a") as f:
                f.write(json.dumps({"day": day.isoformat(), "ticker": ticker, "pc": prev_close, "move": move, "src": move_src,
                                    "at": now.isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
        rec = recorded(ticker, day)
        prev_close, move, move_src = rec["pc"], rec["move"], rec["src"]
    return prev_close, move, iv, hv20, bars, src, move_src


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
