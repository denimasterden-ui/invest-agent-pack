"""Бумаги для Пульса (без LLM и сети): позиции, присмотр, затем не больше двух бумаг у уровня.

  python ideas.py     # JSON: positions, watch, near, group

positions и watch — общее состояние бумаги (ticker_state), те же числа, что в чате и в сообщениях охраны; new — что случилось
за последние полчаса. near — корзины стратегий штаба (hq.json: trigger — вход, fail — слом): цена сегодня пересекла уровень
или ближе NEAR % к нему, и с прошлого слота это изменилось; одно и то же второй раз не показываем.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import rt_watch as rw
import ticker_state as ts

HERE = Path(__file__).parent
SHOWN = ts.FILE.with_name("ideas_shown.json")      # что показано сегодня: до этого слота и вместе с ним
NEAR, TOP, FRESH_MIN = 3.0, 2, 20
WORDS = {("trigger", "вниз"): "сегодня ушла ниже уровня входа: пробой пока не удержался",
         ("trigger", "вверх"): "сегодня поднялась выше уровня входа: пробой подтвердит закрытие",
         ("fail", "вниз"): "сегодня ушла ниже слома: идею отменит закрытие ниже",
         ("fail", "вверх"): "сегодня вернулась выше слома"}


def pick(baskets, quotes, now):
    out = []
    for t, lv in baskets.items():
        q = quotes.get(t) or {}
        if not q.get("price") or q.get("chg_pct") is None or now - q.get("t", 0) > FRESH_MIN * 60:
            continue
        px, prev = float(q["price"]), float(q["price"]) / (1 + q["chg_pct"] / 100)
        best = None
        for name in ("trigger", "fail"):
            x = lv[name]
            gap = (px / x - 1) * 100
            way = "вниз" if prev > x >= px else "вверх" if prev <= x < px else None
            state = WORDS[name, way] if way else f"{'выше' if gap > 0 else 'ниже'} {'уровня входа' if name == 'trigger' else 'слома'} на {abs(gap):.1f}%"
            if (way or abs(gap) <= NEAR) and (best is None or (way is None, abs(gap)) < best[0]):
                best = ((way is None, abs(gap)), {"ticker": t, "price": round(px, 2), "chg_pct": round(q["chg_pct"], 2), "state": state,
                                                  "entry_level": lv["trigger"], "broken_below": lv["fail"], "crossed": bool(way)})
        if best:
            out.append(best)
    return [x for _, x in sorted(out, key=lambda b: b[0])]


def fresh(near, now):
    """Только то, чего сегодня в прошлых получасовых слотах ещё не показали: другая бумага, другой уровень или другая сторона."""
    et = now.astimezone(ts.ET)
    slot = f"{et:%Y-%m-%d %H}:{et.minute // 30 * 30:02d}"
    marks = {x["ticker"]: [x["crossed"], x["state"].rsplit(" на ", 1)[0]] for x in near}       # без расстояния: оно меняется всегда
    m = json.loads(SHOWN.read_text()) if SHOWN.exists() else {}
    if m.get("slot") != slot:
        m = {"slot": slot, "was": m.get("now", {}) if m.get("slot", "")[:10] == slot[:10] else {}}
    out = [x for x in near if m["was"].get(x["ticker"]) != marks[x["ticker"]]][:TOP]
    SHOWN.parent.mkdir(parents=True, exist_ok=True)
    SHOWN.write_text(json.dumps({**m, "now": {**m["was"], **{x["ticker"]: marks[x["ticker"]] for x in out}}}, ensure_ascii=False))
    return out


def report(baskets, watch, quotes, now):
    r = ts.read(watch, quotes, now)
    since = now - timedelta(minutes=35)            # слот раз в полчаса; свеча закрылась до него
    for x in r["tickers"]:
        x["new"] = [] if x["old"] else [f"{datetime.fromisoformat(e['at']):%H:%M} {ts.NAMES[e['kind']]} {e['level']:g}" for e in x.pop("events", [])
                                       if datetime.fromisoformat(e["at"]) > since]
    role = lambda name: [x for x in r["tickers"] if x["role"] == name]
    mine = {x["ticker"] for x in role("позиция") + role("присмотр")}
    old = all(x["old"] for x in r["tickers"])
    return {"positions": role("позиция"), "watch": role("присмотр"), "group": None if old or not r["group"] else {**r["group"], "text": ts.group_text(r["group"])},
            "near": fresh(pick({t: lv for t, lv in baskets.items() if t not in mine}, quotes, now.timestamp()), now)}


if __name__ == "__main__":
    cfg = json.loads((HERE / "hq.json").read_text())
    print(json.dumps(report({t: lv for s in cfg["strategies"] for t, lv in s["basket"].items()}, rw.load(rw.WATCH, {}),
                            rw.load(rw.QUOTES, {"quotes": {}})["quotes"], datetime.now(timezone.utc)), ensure_ascii=False, indent=1))
    sys.exit(0)
