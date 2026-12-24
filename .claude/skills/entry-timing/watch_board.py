"""Табло наблюдаемых бумаг для пульта: сигнал по меткам (levels.json) + лента детектора за сутки.

Пишет {tickers, levels, as_of} в BOARD_FILE; MCP пульта отдаёт это как watch_tickers / watch_levels.
Сигнал считается по последней цене — это зона, а не срабатывание: срабатывание (по закрытию,
с объёмом, один раз) решает level_watch.py, здесь колонка «пуш» показывает, было ли оно.
Позиции из levels.json сюда не попадают: пульт открыт по ссылке.

  python watch_board.py            # BOARD_FILE (по умолчанию ~/.cache/invest-regime/board.json)
"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
CACHE = Path.home() / ".cache" / "invest-regime"
LEVELS = Path(os.environ.get("LEVELS_FILE", CACHE / "levels.json"))
FIRED = CACHE / "levels_state.json"
STORIES = Path.home() / ".cache" / "invest-news" / "stories.json"
WATCH = HERE / "news_watch.json"
BOARD = Path(os.environ.get("BOARD_FILE", CACHE / "board.json"))
WATCHLIST = Path(os.environ.get("WATCHLIST_FILE", CACHE / "watchlist.json"))  # мастер-список наблюдения
ET = ZoneInfo("America/New_York")
KIND = {"trigger": "вход", "invalidation": "слом", "time": "дедлайн"}


def rule(lv):
    side = ">" if lv["side"] == "above" else "<"
    how = "по закрытию" if lv.get("basis") == "close" else "касание"
    vol = f", объём ≥{lv['vol']}×" if lv.get("vol") else ""
    if lv["kind"] == "time":
        return f"к {lv['deadline'][8:10]}.{lv['deadline'][5:7]} закрытие {side}{lv['price']}"
    return f"{side}{lv['price']} {how}{vol}"


def level_rows(levels, fired, price, today):
    rows = []
    for lv in levels:
        if lv["kind"] == "clock":  # напоминание по времени, не уровень цены (level_watch)
            continue
        p = price.get(lv["ticker"])
        above = lv["side"] == "above"
        crossed = p is not None and ((p > lv["price"]) if above else (p < lv["price"]))
        if lv["kind"] == "time":
            due = today >= date.fromisoformat(lv["deadline"])
            state = "off" if due and not crossed else "on" if crossed else "wait"
            label = {"off": "дедлайн прошёл, не выполнено", "on": "условие выполнено", "wait": "ждёт дедлайна"}[state]
        elif crossed:
            state, label = ("on", "взят") if lv["kind"] == "trigger" else ("off", "сломан")
        else:
            state, label = "wait", "ждёт"
        weak = sorted(k.split("@")[1] for k in fired if k.startswith(lv["id"] + "@"))
        pushed = "да" if lv["id"] in fired else f"без объёма {weak[-1][8:10]}.{weak[-1][5:7]}" if weak else "нет"
        rows.append({"ticker": lv["ticker"], "id": lv["id"], "kind": KIND[lv["kind"]], "rule": rule(lv),
                     "level": lv["price"], "price": p,
                     "dist_pct": round((lv["price"] / p - 1) * 100, 1) if p else None,
                     "state": state, "state_label": label, "pushed": pushed, "plan": lv.get("plan", ""),
                     "set": lv.get("set", "")})
    return rows


def news_by_ticker(stories, now, hours=24):
    cutoff = now - timedelta(hours=hours)
    out = {}
    for s in stories:
        if datetime.fromisoformat(s["first_seen"]) < cutoff:
            continue
        n = len([x for x in s["sources"] if x != "первоисточник"])
        for key in s["keys"]:
            d = out.setdefault(key, {"n": 0, "urgent": 0, "top": None, "top_n": 0})
            if n >= 2:
                d["n"] += 1
            if s.get("pushed"):
                d["urgent"] += 1
            if n > d["top_n"]:
                d["top"], d["top_n"] = s["title"], n
    return out


def signal(rs):
    """Сигнал бумаги по её меткам: слом > взят вход > дедлайн > между уровнями."""
    if not rs:
        return "none", "без меток — только лента"
    broken = [r for r in rs if r["kind"] == "слом" and r["state"] == "off"]
    if broken:
        return "off", "слом: " + max(broken, key=lambda r: r["level"])["rule"]
    taken = [r for r in rs if r["kind"] == "вход" and r["state"] == "on"]
    if taken:
        return "on", "вход взят: " + max(taken, key=lambda r: r["level"])["rule"]
    late = [r for r in rs if r["kind"] == "дедлайн" and r["state"] == "off"]
    if late:
        return "off", "дедлайн: " + late[0]["rule"] + " — не выполнено"
    up = [r for r in rs if r["kind"] == "вход" and r["dist_pct"] is not None]
    down = [r for r in rs if r["kind"] == "слом" and r["dist_pct"] is not None]
    near = lambda xs: min(xs, key=lambda r: abs(r["dist_pct"]))
    parts = [f"{name} {r['rule']} ({r['dist_pct']:+.1f}%)".replace("-", "−")
             for name, xs in (("вход", up), ("слом", down)) if xs for r in [near(xs)]]
    return "wait", "между: " + " · ".join(parts) if parts else "ждёт"


STALE = 1.5   # цена и середина Base разошлись сильнее — Base протухла/брак (правило entry-timing)


def base_view(prof, p):
    """Ось «цена vs Base»: зона цены относительно последнего коридора канона."""
    lo, hi = prof.get("corridor_low"), prof.get("corridor_high")
    if lo is None or hi is None:
        return "none", None, "нет Base"
    if not p:
        return "none", None, f"Base {lo:g}–{hi:g}, цены нет"
    mid = (lo + hi) / 2
    vs = round((p / mid - 1) * 100, 1)
    if not 1 / STALE <= p / mid <= STALE:
        return "stale", vs, f"Base протухла: {lo:g}–{hi:g} при цене {p:g}"
    zone = ("below", "ниже Base") if p < lo else ("above", "выше Base") if p > hi else ("in", "в коридоре Base")
    return zone[0], vs, f"{zone[1]} {lo:g}–{hi:g}"


def ticker_rows(watch, lrows, news, price, chg, canon=None, groups=None):
    canon = canon or {}
    group_of = {t: g for g, ts in (groups or {}).items() for t in ts}
    lv_t, news_t = [r["ticker"] for r in lrows], list(watch.get("tickers", {}))
    order = list(dict.fromkeys(lv_t + news_t + list(group_of) + sorted(canon)))
    rows = []
    for t in order:
        rs = [r for r in lrows if r["ticker"] == t]
        st, label = signal(rs)
        nw = news.get(t, {})
        prof = canon.get(t, {})
        bz, vs, blabel = base_view(prof, price.get(t))
        iv15 = prof.get("iv15")
        rows.append({"ticker": t, "name": prof.get("name") or "", "price": price.get(t), "chg_pct": chg.get(t),
                     "signal": st, "signal_label": label, "levels": len(rs), "group": group_of.get(t, ""),
                     "lists": " · ".join(n for n, on in (("наблюдение", t in group_of), ("канон", t in canon),
                                                         ("лента", t in news_t), ("метки", bool(rs))) if on),
                     "base_zone": bz, "vs_base_pct": vs, "base_label": blabel,
                     "base_date": prof.get("base_date") or "", "measure": prof.get("measure") or "",
                     "iv15": iv15, "p_iv15": round(price[t] / iv15, 2) if iv15 and price.get(t) else None,
                     "news24": nw.get("n", 0), "urgent24": nw.get("urgent", 0),
                     "top_title": nw.get("top") or "", "top_sources": nw.get("top_n", 0)})
    return rows


CANON_SQL = """SELECT json_agg(t) FROM (
  SELECT p.ticker, p.name, p.measure, p.iv15, p.aict_tier, b.corridor_low, b.corridor_high, b.run_at::date AS base_date
  FROM profiles p LEFT JOIN LATERAL (SELECT corridor_low, corridor_high, run_at FROM baselines
    WHERE ticker = p.ticker
      -- эвалы 07–14.09 писали фикстуры (shares=10, fcf_base=100) в боевой канон по DELL/MU — не Base
      AND COALESCE(assumptions_json->>'shares', '') NOT IN ('10', '10.0')
    ORDER BY run_at DESC LIMIT 1) b ON true) t"""


def canon_profiles():
    """Реестр канона + последний коридор Base. Канон — Postgres в контейнере на этом же сервере."""
    import subprocess
    try:
        out = subprocess.run(["docker", "exec", "litellm-postgres", "psql", "-U", "invest", "-d", "invest", "-At",
                              "-c", CANON_SQL], capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError) as e:
        print(f"канон недоступен: {type(e).__name__}")
        return {}
    return {r["ticker"]: r for r in json.loads(out or "null") or []}


def is_moex(prof):
    """Бумаги МосБиржи в каноне — с кириллическим именем (T там = Т-Технологии, не AT&T)."""
    return any("а" <= ch.lower() <= "я" for ch in prof.get("name") or "")


def moex_prices(secids):
    if not secids:
        return {}, {}
    # ISS по https отдаёт сертификат российского УЦ — публичные котировки берём по http.
    url = ("http://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities.json?iss.only=marketdata"
           "&marketdata.columns=SECID,LAST,LASTTOPREVPRICE&securities=" + ",".join(secids))
    import urllib.request
    try:
        data = json.loads(urllib.request.urlopen(url, timeout=15).read())["marketdata"]["data"]
    except Exception as e:  # noqa: BLE001 — нет МосБиржи → нет цен, табло всё равно пишется
        print(f"MOEX: {type(e).__name__}")
        return {}, {}
    return ({s: p for s, p, _ in data if p}, {s: round(c, 1) for s, p, c in data if c is not None})


def main():
    import yfinance as yf
    watch = json.loads(WATCH.read_text())
    levels = json.loads(LEVELS.read_text())["levels"] if LEVELS.exists() else []
    fired = set(json.loads(FIRED.read_text())) if FIRED.exists() else set()
    stories = json.loads(STORIES.read_text()) if STORIES.exists() else []
    canon = canon_profiles()
    groups = json.loads(WATCHLIST.read_text())["groups"] if WATCHLIST.exists() else {}
    moex = sorted(t for t, p in canon.items() if is_moex(p))
    tickers = sorted(({lv["ticker"] for lv in levels} | set(watch.get("tickers", {})) | set(canon)
                      | {t for ts in groups.values() for t in ts}) - set(moex))
    raw = yf.download(tickers, period="5d", interval="1d", progress=False, auto_adjust=False, group_by="ticker")
    price, chg = moex_prices(moex)
    import tv_bars
    from tv_quotes import overlay
    daily = {t: raw[t] for t in tickers if t in raw.columns.get_level_values(0)}
    tv_bars.swap(daily, 8, adj="splits")   # 23.12: Yahoo не отдал 22.12 — MU показала −3.7% вместо −0.4%
    overlay(daily)   # последняя цена из TradingView: пустая дневная свеча Yahoo (15.12: 69 бумаг на закрытии 14.12)
    for t in tickers:
        c = daily[t]["Close"].dropna() if t in daily else []
        if len(c):
            price[t] = round(float(c.iloc[-1]), 2)
        if len(c) > 1:
            chg[t] = round((float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100, 1)
    now = datetime.now(timezone.utc)
    lrows = level_rows(levels, fired, price, now.astimezone(ET).date())
    board = {"as_of": now.astimezone(ET).strftime("%Y-%m-%d %H:%M ET"),
             "tickers": ticker_rows(watch, lrows, news_by_ticker(stories, now), price, chg, canon, groups),
             "levels": lrows}
    BOARD.write_text(json.dumps(board, ensure_ascii=False, default=str))
    print(f"табло: бумаг {len(board['tickers'])} (канон {len(canon)}), меток {len(lrows)}, "
          f"цен {len(price)}/{len(tickers) + len(moex)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
