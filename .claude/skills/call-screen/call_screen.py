"""Скрин списка наблюдения: какие бумаги по объёму и структуре годятся под колл.

Балл 0–5 (по +1): up/down-объём ≥1, OBV↑, капит-день за 10 дн., цена выше 20д, минимумы растут.
Ликвидность опционов: OI коллов ближайшей экспирации ≥15.01 не меньше 20k и спред ATM ≤3%.

  "$INVEST_PY" call_screen.py              # весь список из WATCHLIST_FILE
  "$INVEST_PY" call_screen.py AVGO META    # только эти тикеры
"""
import json, os, sys, warnings
import numpy as np, pandas as pd, yfinance as yf

warnings.filterwarnings("ignore")
WATCHLIST = os.environ.get("WATCHLIST_FILE", os.path.expanduser("~/.cache/invest-regime/watchlist.json"))
MIN_EXPIRY = "2027-01-15"


def metrics(d):
    """d — дневные бары [High, Low, Close, Volume]; последний бар считается неполным и в объём не идёт."""
    d = d.dropna()
    if len(d) < 60:
        return None
    c, v = d.Close, d.Volume
    r = c.pct_change()
    w = slice(-16, -1)
    up, dn = v.iloc[w][r.iloc[w] > 0].sum(), v.iloc[w][r.iloc[w] < 0].sum()
    obv = (np.sign(r) * v).fillna(0).cumsum()
    cap = any(v.iloc[i] / v.iloc[i - 20:i].mean() >= 2 and r.iloc[i] <= -0.03
              for i in range(len(v) - 11, len(v) - 1))
    lows = d.Low.iloc[-11:-1]
    return dict(px=c.iloc[-1], vs20=(c.iloc[-1] / c.tail(20).mean() - 1) * 100,
                vs50=(c.iloc[-1] / c.tail(50).mean() - 1) * 100,
                ud=up / dn if dn else 9.9, obv=bool(obv.iloc[-2] > obv.iloc[-22]), cap=bool(cap),
                hl=bool(lows.iloc[-3:].min() > lows.iloc[:5].min()),
                v5=v.iloc[-6:-1].mean() / v.iloc[-21:-1].mean(),
                hv=r.tail(20).std() * np.sqrt(252) * 100)


def score(m):
    # int() обязателен: сумма numpy-bool даёт логическое ИЛИ, а не счёт
    return sum(int(bool(x)) for x in (m["ud"] >= 1, m["obv"], m["cap"], m["vs20"] > 0, m["hl"]))


def options(tk, px):
    try:
        t = yf.Ticker(tk)
        exp = [e for e in t.options if e >= MIN_EXPIRY]
        if not exp:
            return {}
        ch = t.option_chain(exp[0]).calls
        k = ch.iloc[(ch.strike - px).abs().argsort()[:1]].iloc[0]
        mid = (k.bid + k.ask) / 2
        out = dict(iv=k.impliedVolatility * 100, oi=int(ch.openInterest.fillna(0).sum()),
                   spr=(k.ask - k.bid) / mid * 100 if mid > 0 else None)
        try:
            e = t.calendar.get("Earnings Date")
            out["earn"] = str(e[0]) if e else ""
        except Exception:
            out["earn"] = ""
        return out
    except Exception:
        return {}


def load_groups():
    """Мастер-список — на сервере пульта (MCP watchlist, адрес в REGIME_MCP_URL); локальный файл — кэш."""
    url = os.environ.get("REGIME_MCP_URL")
    if url:
        import urllib.request
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "watchlist", "arguments": {}}}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18",
                                                 "Accept": "application/json, text/event-stream"})
        try:
            r = json.load(urllib.request.urlopen(req, timeout=20))["result"]
            wl = r.get("structuredContent") or json.loads(r["content"][0]["text"])
            os.makedirs(os.path.dirname(WATCHLIST), exist_ok=True)
            json.dump(wl, open(WATCHLIST, "w"), ensure_ascii=False, indent=1)
            return wl["groups"]
        except Exception as e:  # сервер недоступен — работаем по последней копии
            print(f"мастер-список недоступен ({type(e).__name__}), беру локальную копию {WATCHLIST}", file=sys.stderr)
    return json.load(open(WATCHLIST))["groups"]


def main(argv):
    if argv:
        pairs = [("", t.upper()) for t in argv]
    else:
        groups = load_groups()
        pairs = [(g, t) for g, ts in groups.items() for t in ts]
    raw = yf.download([t for _, t in pairs], period="6mo", group_by="ticker", progress=False, auto_adjust=True)
    rows = []
    for g, t in pairs:
        try:
            m = metrics(raw[t] if len(pairs) > 1 else raw)
        except Exception:
            m = None
        if not m:
            rows.append(dict(group=g, t=t, score=-1, note="нет данных"))
            continue
        o = options(t, m["px"])
        liquid = o.get("oi", 0) >= 20000 and (o.get("spr") or 99) <= 3
        rows.append(dict(group=g, t=t, score=score(m), px=round(m["px"], 2), vs20=round(m["vs20"], 1),
                         vs50=round(m["vs50"], 1), ud=round(m["ud"], 2), obv="↑" if m["obv"] else "↓",
                         cap="✓" if m["cap"] else "", hl="✓" if m["hl"] else "", v5=round(m["v5"], 2),
                         iv=round(o["iv"]) if "iv" in o else None,
                         ivhv=round(o["iv"] / m["hv"], 2) if "iv" in o else None,
                         oi=o.get("oi"), spr=round(o["spr"], 1) if o.get("spr") is not None else None,
                         liq="✓" if liquid else ("нет опц." if not o else "✗"), earn=o.get("earn", "")))
    df = pd.DataFrame(rows).sort_values(["score", "ud"], ascending=False)
    pd.set_option("display.width", 250)
    print(df.fillna("").to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1:])
