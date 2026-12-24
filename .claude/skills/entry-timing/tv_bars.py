"""Свечи TradingView с объёмом (без авторизации, без LLM) — основной источник цен внутри дня; Yahoo — резерв.

  python tv_bars.py NVDA SPCX            # последние 5-минутки, с премаркетом
Из кода: load(["NVDA"], "5", 400, ext=True) → {тикер: DataFrame Open/High/Low/Close/Volume, время ET}.

res: "1", "5", "15", "1D". Глубина 5 минут — около 66 сессий. Объём в свечах — примерно десятая часть полного (видны не все
биржи): сравнивать только с нормой той же бумаги. Полный объём дня — в потоке tv_quotes.py. Протокол тот же, неофициальный:
бумаги нет в ответе → потребитель берёт Yahoo и помечает это (24.12: до этого профиль дня целиком жил на Yahoo).
"""
import asyncio
import json
import random
import re
import string
import sys
import time

import pandas as pd

from tv_quotes import URL, frame, tv_symbol

WORKERS, WAIT = 4, 12
COLS = ["Open", "High", "Low", "Close", "Volume"]


def to_frame(rows, res):
    """[[t, o, h, l, c, v], …] → DataFrame; дневки — дата без времени (в поясе ET), минутки — время начала свечи."""
    d = pd.DataFrame([[*r, 0][:6] for r in rows], columns=["t", *COLS]).drop_duplicates("t", keep="last").sort_values("t")
    idx = pd.to_datetime(d.pop("t"), unit="s", utc=True).dt.tz_convert("America/New_York")
    if res == "1D":      # доллар и ставки: дневная свеча открывается вечером накануне — это уже следующая сессия
        idx = (idx + pd.to_timedelta((idx.dt.hour >= 17).astype(int), unit="D")).dt.normalize()
    d.index = pd.DatetimeIndex(idx, name=None)
    return d.astype(float)


async def _worker(queue, out, res, n, ext):
    """Одно соединение: бумаги по очереди, у каждой своя chart-сессия."""
    import websockets
    async with websockets.connect(URL, additional_headers={"Origin": "https://www.tradingview.com"},
                                  max_size=2 ** 25, ping_interval=None) as ws:
        await ws.send(frame("set_auth_token", ["unauthorized_user_token"]))
        while not queue.empty():
            t, sym = queue.get_nowait()
            cs = "cs_" + "".join(random.choices(string.ascii_lowercase, k=12))
            spec = {"symbol": sym, "adjustment": "splits", **({"session": "extended"} if ext else {})}
            for m, p in (("chart_create_session", [cs, ""]), ("resolve_symbol", [cs, "s1", "=" + json.dumps(spec)]),
                         ("create_series", [cs, "b1", "b1", "s1", res, n, ""])):
                await ws.send(frame(m, p))
            rows, end, home, t0 = [], False, True, time.time()
            while not end and time.time() - t0 < WAIT:
                for part in re.split(r"~m~\d+~m~", await asyncio.wait_for(ws.recv(), WAIT)):
                    if part.startswith("~h~"):
                        await ws.send(f"~m~{len(part)}~m~{part}")
                    elif part.startswith("{"):
                        d = json.loads(part)
                        if not (d.get("p") and d["p"][0] == cs):
                            continue
                        if d["m"] == "symbol_resolved":      # голый тикер может попасть на чужую биржу (SBER — в рублях)
                            home = d["p"][2].get("currency_code") in (None, "", "USD")
                        if d["m"] == "timescale_update":
                            rows += [b["v"] for b in d["p"][1].get("b1", {}).get("s", [])]
                        end = end or d["m"] in ("series_completed", "symbol_error", "series_error", "critical_error")
            await ws.send(frame("chart_delete_session", [cs]))
            if rows and home:
                out[t] = to_frame(rows, res)


async def _load(tickers, res, n, ext):
    queue, out = asyncio.Queue(), {}
    for t in dict.fromkeys(tickers):
        if s := tv_symbol(t):
            queue.put_nowait((t, s.replace("-", ".")))
    await asyncio.gather(*(_worker(queue, out, res, n, ext) for _ in range(min(WORKERS, queue.qsize()))), return_exceptions=True)
    return out


def load(tickers, res="5", n=400, ext=False):
    """Бумаги, по которым TV ответил; остальных в словаре нет — это не ошибка, а повод взять резерв."""
    return asyncio.run(_load(tickers, res, n, ext))


if __name__ == "__main__":
    t0 = time.time()
    for tk, d in load(sys.argv[1:], "5", 400, True).items():
        print(tk, len(d), f"{d.index[-1]:%d.%m %H:%M}", *d.iloc[-1].round(2))
    print(f"{time.time() - t0:.1f} с")
