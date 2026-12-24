"""Снимок премаркета для «Сводки» (08.12.2026): сервер собирает данные сам, Claude только оформляет.

  python premarket.py collect [--force]               # крон 07:45 ET пн–пт: всё для сводки → premarket/YYYY-MM-DD.json
  python premarket.py show [YYYY-MM-DD]               # JSON снимка (по умолчанию — сегодня по ET, иначе последний)
  python premarket.py publish --ids a,b --mark c,d < text.txt   # отправить сводку, пометить ленту, отметить «отправлено»
  python premarket.py fallback --after 08:45          # крон: Claude не отправил к сроку — короткая версия «без Claude»

Снимки копятся по дням (premarket/), отметка отправки — premarket/YYYY-MM-DD.sent.
Логика сбора — та же, что была в промпте «Сводки» (news_queue digest/pending, board, level_watch --dry,
позиции к уровням, лампы пульта, календарь EVENTS из market_regime.py — файлы пульта только читаются).
"""
import ast
import json
import os
import re
import subprocess
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import focus
from market_days import at_close, is_open

HERE = Path(__file__).parent
DIR = HERE / "premarket"
PY = str(HERE / "venv" / "bin" / "python")
ET = ZoneInfo("America/New_York")
DISCLAIMER = "Решение за тобой, я не советник."


def run(args, env=None):
    r = subprocess.run(args, cwd=HERE, capture_output=True, text=True, timeout=300,
                       env={**os.environ, **(env or {})})
    out = "\n".join(l for l in r.stdout.splitlines() if "crumb" not in l.lower())
    return out if r.returncode == 0 else f"ОШИБКА (код {r.returncode}): {(r.stderr or out)[-400:]}"


def as_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return {"error": text}


def positions():
    import yfinance as yf
    L = [l for l in json.loads((HERE / "levels.json").read_text())["levels"] if l.get("position")]
    T = sorted({l["ticker"] for l in L})
    if not T:
        return []
    raw = yf.download(T, period="5d", progress=False, auto_adjust=False, group_by="ticker")
    multi = hasattr(raw.columns, "levels") and raw.columns.nlevels > 1
    daily = {t: (raw[t] if multi else raw) for t in T}
    from tv_quotes import overlay
    overlay(daily)   # пустая дневная свеча Yahoo: раньше ffill молча подставлял позавчерашнее закрытие
    out = []
    for t in T:
        p = float(daily[t]["Close"].dropna().iloc[-1])
        lv = [{"id": l["id"], "side": l["side"], "price": l["price"], "basis": l.get("basis", ""),
               "deadline": l.get("deadline"), "dist_pct": round(100 * (l["price"] / p - 1), 1)}
              for l in sorted((l for l in L if l["ticker"] == t), key=lambda l: -l["price"])]
        out.append({"ticker": t, "close": round(p, 2), "position": next(l["position"] for l in L if l["ticker"] == t),
                    "levels": lv})
    return out


def calendar(today, days=2):
    src = (HERE / "market_regime.py").read_text()
    node = next(n for n in ast.parse(src).body
                if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "EVENTS" for t in n.targets))
    ev = ast.literal_eval(node.value)
    lo, hi = today.isoformat(), (today + timedelta(days=days)).isoformat()
    out = [{"date": d, "what": w} for d, w in ev if lo <= d <= hi]
    from econ_calendar import events   # + макро-данные из фида — 16.12.2026
    hq = HERE / "hq.json"   # события-пересчёты штаба (отчёты, данные) — 14.12.2026
    if hq.exists():
        out += [{"date": e["at"][:10], "what": f"{e['label']} · {e['at'][11:16]} ET", "minor": e.get("minor", False), "data": e.get("data") or []}
                for e in events(json.loads(hq.read_text()).get("events", []), minor=True) if lo <= e["at"][:10] <= hi]
    return sorted(out, key=lambda e: e["date"])


# Премаркет (14.12.2026): индексы и сдвиги бумаг табло против закрытия основной сессии прошлого дня.
# ETF, а не фьючерсы ES=F/RTY=F: непрерывный фьючерс Yahoo переходит на следующий контракт и даёт ложный
# скачок (14.12: ES=F +1.1% при ESZ26 и ESH27 по +0.19%).
FUT = {"SPY": "S&P 500 (SPY)", "QQQ": "Nasdaq 100 (QQQ)", "IWM": "Russell 2000 (IWM)",
       "^VIX": "VIX", "IEF": "UST 7–10 лет (IEF, цена)"}
MOVER_PCT = 2.0


def download(tickers):
    """Свечи 5 минут с премаркетом: (закрытия таблицей, {тикер: свечи TV}, [тикеры из резерва Yahoo])."""
    import pandas as pd
    import tv_bars
    bars = tv_bars.load(tickers, "5", 3200, True)      # ~16 сессий с премаркетом: норма объёма и сигма для focus.py
    miss = [t for t in tickers if t not in bars]
    close = pd.DataFrame({t: x.Close for t, x in bars.items()})
    if miss:
        import yfinance as yf
        d = yf.download(miss, period="5d", interval="5m", prepost=True, progress=False, auto_adjust=False)["Close"]
        d.index = d.index.tz_convert(ET)
        close = d if close.empty else close.join(d, how="outer")
    return close, bars, miss


def names():
    """Имена компаний из запросов ленты: {"NVDA": ["Nvidia"], …}."""
    w = json.loads((HERE / "news_watch.json").read_text())["tickers"]
    return {t: re.findall(r'"([^"]+)"', " ".join(q)) for t, q in w.items()}


def moves(df, day):
    """{ticker: last, prev_close (последний бар основной сессии до day), chg_pct, at}; нет данных — пропуск."""
    out = {}
    last_day = day - timedelta(days=1)
    while not is_open(last_day):
        last_day -= timedelta(days=1)
    prev = df[(df.index.date == last_day) & (df.index.time < time.fromisoformat(at_close("16:00", last_day)))]
    for t in df.columns:
        s, p = df[t].dropna(), prev[t].dropna()
        if s.empty or p.empty:
            continue
        last, pc = float(s.iloc[-1]), float(p.iloc[-1])
        out[t] = {"last": round(last, 2), "prev_close": round(pc, 2),
                  "chg_pct": round(100 * (last / pc - 1), 2), "at": f"{s.index[-1]:%H:%M}"}
    return out


def last_focus(day):
    """{тикер: причина} из «Куда смотреть» прошлой Сводки."""
    import patterns
    old = sorted(p for p in DIR.glob("*.sent") if p.stem < day.isoformat())
    return patterns.from_text(old[-1].read_text()) if old else {}


def premarket(board_tickers, now, digest=()):
    listed, note = set(board_tickers), ""
    try:
        info = focus.market(listed)
    except Exception as e:  # сканер неофициальный: без него — прежний отбор по списку, и это видно в source
        info, note = {}, f"; весь рынок недоступен ({type(e).__name__}) — только твой список"
    close, bars, miss = download(list(dict.fromkeys([*FUT, *board_tickers])))
    if more := [t for t in info if t not in bars]:
        import tv_bars
        bars = {**bars, **tv_bars.load(more, "5", 3200, True)}
    m = moves(close, now.date())
    movers = sorted(({"ticker": t, **v} for t, v in m.items() if t not in FUT and abs(v["chg_pct"]) >= MOVER_PCT),
                    key=lambda v: -abs(v["chg_pct"]))
    return {"as_of": now.strftime("%Y-%m-%d %H:%M ET"),
            "indices": [{"ticker": t, "name": n, **m[t]} for t, n in FUT.items() if t in m],
            "source": "TradingView" + (f"; резерв Yahoo: {len(miss)} бумаг" if miss else "") + note,
            "focus": focus.pick(bars, digest, now, names(), listed, info, last_focus(now.date())),
            "movers": movers, "movers_rule": f"|изменение| ≥ {MOVER_PCT}% к закрытию основной сессии"}


def collect(force=False):
    now = datetime.now(ET)
    day = now.date()
    path = DIR / f"{day}.json"
    if path.exists() and not force:
        print(f"уже есть {path.name}")
        return 0
    board = json.loads((HERE / "board.json").read_text())
    regime = json.loads((HERE / "regime.json").read_text())
    try:
        pos = positions()
    except Exception as e:  # позиции — не повод остаться без снимка
        pos = {"error": f"{type(e).__name__}: {e}"}
    digest = as_json(run([PY, "news_queue.py", "digest", "66" if now.weekday() == 0 else "18"]))
    try:
        pre = premarket([r["ticker"] for r in board.get("tickers", [])], now, digest.get("items", []))
    except Exception as e:  # премаркет — тоже не повод остаться без снимка
        pre = {"error": f"{type(e).__name__}: {e}"}
    snap = {
        "collected_at": now.isoformat(timespec="minutes"),
        "digest_hours": 66 if now.weekday() == 0 else 18,
        "digest": digest,
        "pending": as_json(run([PY, "news_queue.py", "pending"])),
        "board": {"as_of": board.get("as_of"),
                  "tickers": [{k: r.get(k) for k in ("ticker", "group", "signal_label", "base_label")}
                              for r in board.get("tickers", []) if r.get("levels") or r.get("group")]},
        "levels_dry": run([PY, "level_watch.py", "--dry"], {"LEVELS_FILE": str(HERE / "levels.json")}),
        "positions": pos,
        "pult": {"as_of": next((m["value"] for m in regime.get("meta", []) if m.get("label") == "Данные"), None),
                 "rows": [{k: r.get(k) for k in ("track", "name", "status", "shown", "rule")}
                          for r in regime.get("rows", [])]},
        "calendar": calendar(day),
        "premarket": pre,
    }
    DIR.mkdir(exist_ok=True)
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1))
    print(f"снимок {path.name}: новостей {len(snap['digest'].get('items', []))}, "
          f"срочных {len(snap['pending'].get('items', []))}, позиций {len(pos) if isinstance(pos, list) else 'ошибка'}")
    return 0


def latest(day=None):
    if day:
        return DIR / f"{day}.json"
    today = DIR / f"{datetime.now(ET).date()}.json"
    return today if today.exists() else max(DIR.glob("*.json"), default=None)


def show(day=None):
    p = latest(day)
    if not p or not p.exists():
        raise SystemExit("снимка нет — сначала collect")
    print(p.read_text())
    return 0


def publish(argv):
    text = sys.stdin.read().strip()
    if not text:
        raise SystemExit("пустой текст — нечего публиковать")
    if datetime.now(ET).strftime("%H:%M") >= "09:30":
        print("сессия США уже открыта (≥ 09:30 ET) — сводка устарела, не отправляю")
        return 3
    if (DIR / f"{datetime.now(ET).date()}.sent").exists():
        print("сводка за сегодня уже ушла (Claude или запасная) — второй раз не отправляю")
        return 4
    ids = argv[argv.index("--ids") + 1] if "--ids" in argv else ""
    mark = argv[argv.index("--mark") + 1] if "--mark" in argv else ""
    r = subprocess.run([PY, "news_queue.py", "publish", "--ids", ids], cwd=HERE, input=text, text=True,
                       capture_output=True, timeout=60)
    print(r.stdout.strip() or r.stderr.strip())
    if r.returncode != 0:
        return r.returncode
    if mark:
        print(run([PY, "news_queue.py", "mark", "--ids", mark]))
    DIR.mkdir(exist_ok=True)
    (DIR / f"{datetime.now(ET).date()}.sent").write_text(text)
    import patterns                      # бумаги «Куда смотреть» — под наблюдение на день
    names = patterns.from_text(text)
    if names:
        patterns.set_watch(names, datetime.now(ET).date().isoformat())
    print(f"под наблюдением: {', '.join(names) or 'отбор скрипта'}")
    return 0


def short(snap):
    lines = [f"🌅 Сводка {datetime.fromisoformat(snap['collected_at']):%d.%m} — без Claude "
             f"(снимок {snap['collected_at'][11:16]} ET)", "", "Пульт"]
    icon = {"on": "🟢", "off": "🔴", "wait": "🟡"}
    for track in dict.fromkeys(r["track"] for r in snap["pult"]["rows"]):
        rows = [r for r in snap["pult"]["rows"] if r["track"] == track and r["status"] in ("on", "off")]
        if rows:
            lines.append(f"{track}: " + " · ".join(f"{r['name']} {icon[r['status']]}" for r in rows[:8]))
    pre = snap.get("premarket") or {}
    if pre.get("indices"):
        lines += ["", f"Премаркет {pre['as_of'][11:]}: " + " · ".join(
            f"{f['name'].split(' (')[0]} {f['chg_pct']:+.1f}%" for f in pre["indices"])]
    if snap["calendar"]:
        lines += ["", "Сегодня и ближайшие дни"] + [f"• {e['date'][8:]}.{e['date'][5:7]} {e['what']}"
                                                    for e in snap["calendar"]]
    if isinstance(snap["positions"], list) and snap["positions"]:
        lines += ["", "Позиции"]
        for p in snap["positions"]:
            near = min((l for l in p["levels"] if l["price"] >= 1), key=lambda l: abs(l["dist_pct"]), default=None)
            lines.append(f"{p['ticker']} {p['close']} · {p['position']}"
                         + (f" · ближ. уровень {near['price']} ({near['dist_pct']:+.1f}%)" if near else ""))
    items = snap["digest"].get("items", [])[:5]
    if items:
        lines += ["", "Лента (англ., ≥2 ист., без разбора)"] + \
                 [f"• {'/'.join(i['keys'][:2])}: {i['title']} ({len(i['sources'])} ист.)" for i in items]
    return "\n".join(lines + ["", DISCLAIMER])


def fallback(argv):
    after = argv[argv.index("--after") + 1] if "--after" in argv else "08:45"
    now = datetime.now(ET)
    day = now.date()
    if not is_open(day) or now.strftime("%H:%M") < after or (DIR / f"{day}.sent").exists():
        return 0
    p = DIR / f"{day}.json"
    if not p.exists():
        return 0
    text = short(json.loads(p.read_text()))
    sys.path.insert(0, str(HERE))
    import news_queue
    news_queue.load_env()
    news_queue.send(text)
    (DIR / f"{day}.sent").write_text("fallback\n" + text)
    print(f"сводка без Claude отправлена ({len(text)} зн.)")
    return 0


def main(argv):
    cmd = argv[0] if argv else "show"
    if cmd == "collect":
        return collect("--force" in argv)
    if cmd == "show":
        return show(argv[1] if len(argv) > 1 else None)
    if cmd == "publish":
        return publish(argv)
    if cmd == "fallback":
        return fallback(argv)
    raise SystemExit(f"неизвестная команда {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
