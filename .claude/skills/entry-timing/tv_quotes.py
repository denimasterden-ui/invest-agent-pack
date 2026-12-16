"""Котировки TradingView в реальном времени (без LLM, без авторизации): websocket TV → quotes.json + минутки за день.

Сервер: systemd `invest-tv-quotes`, работает постоянно. Неофициальный протокол TradingView — при его смене сборщик
перестанет получать данные, health это поймает (звено «Котировки TV»), потребители откатятся на yfinance.
Без входа в аккаунт: DXY, US10Y, VIX (TVC:), акции и ETF США — streaming; CBOE:*, индексы бирж — с задержкой 15 мин
(поле mode = delayed_streaming_900).

  python tv_quotes.py            # сборщик (systemd)
  python tv_quotes.py show [T..] # последние цены и их возраст

Тикеры — по-yfinance (как во всём паке): табло и макро intraday-flow, список наблюдения, бумаги сторожа.
Файлы: quotes.json — последняя цена по тикеру; quotes/YYYY-MM-DD.jsonl — снимок всех цен раз в минуту (10 дней):
q — цена, m — [макс, мин] за минуту по тикам, hl — [хай, лой] дня от TV. Бумаги на охране (rt_watch.json)
подписываются сразу после команды боту.
"""
import asyncio
import json
import os
import random
import re
import string
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUOTES = HERE / "quotes.json"
MINUTES = HERE / "quotes"
WATCHLIST = HERE / "watchlist.json"
BOARD_JSON = HERE / "board.json"
RT = HERE / "rt_watch.json"             # присмотр и позиции охраны
LEVELS = HERE / "levels.json"           # сторож уровней и позиции (премаркет)
HQ = HERE / "hq.json"                   # корзины штаба
URL = "wss://data.tradingview.com/socket.io/websocket"
BOARD = ["SPY", "QQQ", "IWM", "RSP", "QQQE", "SMH", "XLK", "XLF", "XLE", "XLV"]
MACRO = ["DX-Y.NYB", "^TNX", "^VIX", "HYG", "^GSPC", "^NDX", "BIZD", "GLD"]   # лампы Финусловий (живой режим)
PULT = ["^VIX9D", "^VIX3M", "^SOX", "LQD", "IWD", "IWF", "OWL", "KRE", "SPY", "RSP"]   # остальное светофора (дневки → TV)
TV = {"DX-Y.NYB": "TVC:DXY", "^TNX": "TVC:US10Y", "^VIX": "TVC:VIX", "^GSPC": "TVC:SPX", "^NDX": "TVC:NDX",
      "^VIX9D": "CBOE:VIX9D", "^VIX3M": "CBOE:VIX3M", "^SOX": "NASDAQ:SOX", "BTC-USD": "BITSTAMP:BTCUSD",
      "ETH-USD": "BITSTAMP:ETHUSD"}
FIELDS = ["lp", "lp_time", "update_mode", "chp", "volume", "high_price", "low_price"]
KEEP_DAYS = 10


def tv_symbol(t):
    """yfinance-тикер → символ TV; None — нет соответствия (HK/UK и прочие с суффиксом)."""
    if t in TV:
        return TV[t]
    return None if re.search(r"[.^=]", t) or "-USD" in t else t


def overlay(d, quotes=None, now=None):
    """Последняя цена из TradingView поверх дневок yfinance: день котировки TV новее последней свечи — дописываем
    свечу, тот же день — обновляем закрытие (хай/лой — от TV). Лечит пустую дневную свечу Yahoo (15.12: S&P «6,985»
    от 14.12 вместо 6,893) и лаг в сессии. d — {тикер yfinance: дневки}, меняется на месте. Котировки с задержкой
    (VIX9D/VIX3M/SOX без входа) годятся: время цены у TV своё. Не старше 4 дней. → список обновлённых тикеров."""
    import pandas as pd
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
    if quotes is None:
        try:
            quotes = json.loads(QUOTES.read_text()).get("quotes", {}) if QUOTES.exists() else {}
        except ValueError:
            return []
    now = now or datetime.now(ET)
    done = []
    for t, df in d.items():
        q = quotes.get(t) or {}
        if not q.get("price") or not q.get("t") or "streaming" not in str(q.get("mode")) or df is None or df.empty:
            continue
        ts = datetime.fromtimestamp(q["t"], ET)
        if (now - ts).days > 4:
            continue
        day = pd.Timestamp(ts.date(), tz=df.index.tz)           # yf.download — без пояса, history — с поясом
        px, hi, lo, vol = float(q["price"]), q.get("high"), q.get("low"), q.get("volume")
        df = df.copy()
        if "Volume" in df.columns:
            df["Volume"] = df["Volume"].astype(float)
        same = df.index.normalize() == day
        if same.any():                                           # строка дня есть (в т.ч. пустая) — обновить
            k = df.index[same][-1]
            df.loc[k, "Close"] = px
            if hi and lo and "High" in df.columns and "Low" in df.columns:
                df.loc[k, ["High", "Low"]] = [max(hi, px), min(lo, px)]
            if vol and "Volume" in df.columns:
                df.loc[k, "Volume"] = float(vol)
        else:                                                    # строки дня нет — дописать (по порядку дат)
            last_ok = df["Close"].dropna().index
            if len(last_ok) and day <= last_ok[-1].normalize():
                continue
            row = {c: float("nan") for c in df.columns}
            for c, v in (("Open", px), ("High", hi or px), ("Low", lo or px), ("Close", px), ("Volume", vol)):
                if c in df.columns and v is not None:
                    row[c] = float(v)
            df = pd.concat([df, pd.DataFrame([row], index=[day])]).sort_index()
        d[t] = df
        done.append(t)
    return done


def tickers():
    names = BOARD + MACRO + PULT
    if WATCHLIST.exists():
        names += [t for g in json.loads(WATCHLIST.read_text())["groups"].values() for t in g]
    if BOARD_JSON.exists():
        names += [l["ticker"] for l in json.loads(BOARD_JSON.read_text()).get("levels", [])]
    if LEVELS.exists():
        names += [l["ticker"] for l in json.loads(LEVELS.read_text()).get("levels", [])]
    if HQ.exists():
        names += [t for s in json.loads(HQ.read_text()).get("strategies", []) for t in s.get("basket", {})]
    if RT.exists():
        w = json.loads(RT.read_text())
        names += [x["ticker"] for x in w.get("candidates", []) + w.get("positions", [])] + w.get("pending", [])
    return {t: s for t in dict.fromkeys(names) if (s := tv_symbol(t))}


def frame(m, p):
    s = json.dumps({"m": m, "p": p}, separators=(",", ":"))
    return f"~m~{len(s)}~m~{s}"


def parse(raw):
    """Пакет websocket TV → сообщения: dict из JSON или {"hb": ...} для heartbeat."""
    out = []
    for part in re.split(r"~m~\d+~m~", raw):
        if part.startswith("{"):
            out.append(json.loads(part))
        elif part.startswith("~h~"):
            out.append({"hb": part})
    return out


def apply(state, msg, back, now):
    """qsd-сообщение → state[тикер] (последняя цена). back — символ TV → тикер."""
    d = msg["p"][1]
    t = back.get(d.get("n"))
    if not t:
        return
    q = state.setdefault(t, {"tv": d["n"]})
    if d.get("s") != "ok":
        q["error"] = d.get("s")
        return
    v = d.get("v", {})
    for k, f in (("lp", "price"), ("lp_time", "t"), ("update_mode", "mode"), ("chp", "chg_pct"), ("volume", "volume"),
                 ("high_price", "high"), ("low_price", "low")):
        if k in v:
            q[f] = v[k]
    if "lp" in v:
        q["mh"], q["ml"] = max(q.get("mh", v["lp"]), v["lp"]), min(q.get("ml", v["lp"]), v["lp"])
    q["recv"] = now


def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    os.replace(tmp, path)


def minute_snapshot(state, now):
    MINUTES.mkdir(exist_ok=True)
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    with (MINUTES / f"{day}.jsonl").open("a") as f:
        f.write(json.dumps({"ts": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                            "q": {t: q["price"] for t, q in state.items() if "price" in q},
                            "m": {t: [q.pop("mh"), q.pop("ml")] for t, q in state.items() if "mh" in q},
                            "hl": {t: [q["high"], q["low"]] for t, q in state.items() if "high" in q and "low" in q}}) + "\n")
    for old in sorted(MINUTES.glob("*.jsonl"))[:-KEEP_DAYS]:
        old.unlink()


async def session(state):
    import websockets
    qs = "qs_" + "".join(random.choices(string.ascii_lowercase, k=12))
    async with websockets.connect(URL, additional_headers={"Origin": "https://www.tradingview.com"},
                                  max_size=2 ** 22, ping_interval=None) as ws:
        await ws.send(frame("set_auth_token", ["unauthorized_user_token"]))
        await ws.send(frame("quote_create_session", [qs]))
        await ws.send(frame("quote_set_fields", [qs, *FIELDS]))
        subs, refreshed, written, minute, rt_seen = {}, 0, 0, None, None
        while True:
            now = time.time()
            rt = RT.stat().st_mtime if RT.exists() else None
            if now - refreshed > 600 or rt != rt_seen:    # список наблюдения мог измениться; охрана — сразу
                rt_seen = rt
                want = tickers()
                new = [s for t, s in want.items() if t not in subs]
                if new:
                    await ws.send(frame("quote_add_symbols", [qs, *new]))
                subs, refreshed = want, now
            try:
                raw = await asyncio.wait_for(ws.recv(), 5)
            except asyncio.TimeoutError:
                raw = ""
            back = {s: t for t, s in subs.items()}
            for msg in parse(raw):
                if "hb" in msg:
                    await ws.send(f"~m~{len(msg['hb'])}~m~{msg['hb']}")
                elif msg.get("m") == "qsd":
                    apply(state, msg, back, now)
                elif msg.get("m") in ("critical_error", "protocol_error"):
                    raise RuntimeError(msg)
            if now - written >= 5:
                write_json(QUOTES, {"as_of": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                                    "quotes": state})
                written = now
            m = int(now // 60)
            if m != minute:
                if minute is not None:
                    minute_snapshot(state, now)
                minute = m


def run():
    state = json.loads(QUOTES.read_text())["quotes"] if QUOTES.exists() else {}
    pause = 5
    while True:
        started = time.time()
        try:
            asyncio.run(session(state))
        except Exception as e:  # обрыв, смена протокола — переподключаемся, лог видит health
            print(f"{datetime.now(timezone.utc):%F %T} обрыв: {type(e).__name__}: {str(e)[:200]}", flush=True)
        pause = 5 if time.time() - started > 300 else min(pause * 2, 300)
        time.sleep(pause)


def show(names):
    d = json.loads(QUOTES.read_text())
    now = time.time()
    for t, q in d["quotes"].items():
        if names and t not in names:
            continue
        age = f"{now - q['t']:.0f}с" if q.get("t") else "?"
        print(f"{t:10} {q.get('price')!s:>10}  {q.get('chg_pct', '')!s:>6}%  цена {age} назад  {q.get('mode', q.get('error', ''))}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["show"]:
        show(sys.argv[2:])
    else:
        run()
