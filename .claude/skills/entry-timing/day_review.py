"""Разбор сделки за день (без LLM): факт против «а если бы» по 5-минуткам и сменам режима пульта.

  python day_review.py --trades trades.jsonl [--day YYYY-MM-DD] [--history history.jsonl]

trades.jsonl — по сделке на строку (журнал вне пака):
  {"id": "...", "ticker": "XYZ", "kind": "call|put|stock", "strike": 100, "expiry": "2026-01-21", "qty": 1,
   "entry": {"ts": "2026-01-05T09:31-05:00", "price": 3.45, "spot": 98.19}, "exit": {"ts": "...", "price": 2.79},
   "signal": "почему вошли", "regime_at_entry": "RISK-OFF"}
Цена опциона в «а если бы» — Black-Scholes с IV, выведенной из цены входа и постоянной весь день: оценка, не котировка.
"""
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
RATE = 0.04
RANK = {"RISK-OFF": 0, "НЕЙТРАЛЬ": 1, "RISK-ON": 2}   # вход — только смена в сторону риска и внутри сессии


def bs(kind, s, k, t, sig, r=RATE):
    if kind == "stock":
        return s
    n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    d1 = (math.log(s / k) + (r + sig * sig / 2) * t) / (sig * math.sqrt(t))
    d2 = d1 - sig * math.sqrt(t)
    call = s * n(d1) - k * math.exp(-r * t) * n(d2)
    return call if kind == "call" else call - s + k * math.exp(-r * t)


def implied_vol(kind, price, s, k, t):
    lo, hi = 0.01, 5.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if bs(kind, s, k, t, mid) < price else (lo, mid)
    return (lo + hi) / 2


def years(at, expiry):
    end = datetime.combine(date.fromisoformat(expiry), datetime.min.time(), ET).replace(hour=16)
    return max((end - at).total_seconds() / (365 * 86400), 1 / 365)


def switches(history, day):
    """Смены режима «Финусловия» за день: [(время ET, было, стало)]."""
    out, prev = [], None
    for h in history:
        at = datetime.fromisoformat(h["ts"]).astimezone(ET)
        cur = h.get("regimes", {}).get("Финусловия")
        if at.date() == day and prev and cur != prev:
            out.append((at, prev, cur))
        prev = cur
    return out


def review(trade, bars, history, sent=()):
    """bars — [(время ET, high, low, close)] 5-минуток дня сделки; sent — ушедшие сообщения дня (day_check.sent)."""
    import day_check
    kind, k, qty = trade["kind"], trade.get("strike", 0), trade.get("qty", 1)
    mult = 1 if kind == "stock" else 100
    e_at = datetime.fromisoformat(trade["entry"]["ts"]).astimezone(ET)
    e_spot, e_px = trade["entry"]["spot"], trade["entry"]["price"]
    sig = None if kind == "stock" else implied_vol(kind, e_px, e_spot, k, years(e_at, trade["expiry"]))
    price = lambda s, at: round(bs(kind, s, k, years(at, trade.get("expiry", "2100-01-01")), sig or 0.3), 2)
    pnl = lambda buy, sell: round((sell - buy) * qty * mult)
    after = [b for b in bars if b[0] >= e_at] or bars
    hi = max(after, key=lambda b: b[1])
    lo_day = min(bars, key=lambda b: b[2])
    out = {"id": trade.get("id"), "ticker": trade["ticker"], "iv": round(sig, 3) if sig else None,
           "day_high": [bars and max(bars, key=lambda b: b[1])[0].strftime("%H:%M"), max(b[1] for b in bars)],
           "day_low": [lo_day[0].strftime("%H:%M"), lo_day[2]],
           "entry": {"at": e_at.strftime("%H:%M"), "spot": e_spot, "price": e_px}, "signals": day_check.signals(trade, sent), "whatif": []}
    if trade.get("exit"):
        x = trade["exit"]
        out["actual_pnl"] = pnl(e_px, x["price"]) if x["price"] is not None else None
        out["exit"] = {"at": datetime.fromisoformat(x["ts"]).astimezone(ET).strftime("%H:%M") if x.get("ts") else None,
                       "price": x["price"]}
    best_exit = price(hi[1], hi[0])
    out["whatif"].append({"name": "выход на хае дня после входа", "at": hi[0].strftime("%H:%M"), "spot": hi[1],
                          "price": best_exit, "pnl": pnl(e_px, best_exit)})
    sw = switches(history, e_at.date())
    for at, was, now in sw:
        if RANK.get(now, -1) <= RANK.get(was, -1) or at.strftime("%H:%M") >= "16:00":
            continue
        bar = min(bars, key=lambda b: abs((b[0] - at).total_seconds()))
        buy = price(bar[3], bar[0])
        later = [b for b in bars if b[0] >= bar[0]]
        top = max(later, key=lambda b: b[1])
        sell = price(top[1], top[0])
        out["whatif"].append({"name": f"вход на смене Финусловия {was} → {now}", "at": at.strftime("%H:%M"),
                              "spot": bar[3], "price": buy, "then_high": [top[0].strftime("%H:%M"), top[1], sell],
                              "pnl_to_high": pnl(buy, sell)})
    out["switches"] = [f"{a:%H:%M} {w} → {n}" for a, w, n in sw]
    return out


def bars_5m(ticker, day):
    import tv_bars
    x = tv_bars.load([ticker], "5", 6000).get(ticker)
    if x is not None and len(x := x[x.index.date == day]):
        return [(i.to_pydatetime(), round(float(r.High), 2), round(float(r.Low), 2), round(float(r.Close), 2)) for i, r in x.iterrows()]
    import yfinance as yf                       # резерв
    d = yf.Ticker(ticker).history(start=str(day), end=str(date.fromordinal(day.toordinal() + 1)), interval="5m")
    d.index = d.index.tz_convert(ET)
    return [(i.to_pydatetime(), round(float(r.High), 2), round(float(r.Low), 2), round(float(r.Close), 2))
            for i, r in d.iterrows()]


def main(argv):
    arg = lambda k, dflt=None: argv[argv.index(k) + 1] if k in argv else dflt
    trades = [json.loads(x) for x in Path(arg("--trades")).read_text().splitlines() if x.strip()]
    hist_path = Path(arg("--history", Path.home() / ".cache/invest-regime/history.jsonl"))
    history = [json.loads(x) for x in hist_path.read_text().splitlines() if x.strip()] if hist_path.exists() else []
    day = date.fromisoformat(arg("--day")) if arg("--day") else None
    import day_check
    out = []
    for t in trades:
        d = datetime.fromisoformat(t["entry"]["ts"]).astimezone(ET).date()
        if day and d != day:
            continue
        out.append(review(t, bars_5m(t["ticker"], d), history, day_check.sent(d)))
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
