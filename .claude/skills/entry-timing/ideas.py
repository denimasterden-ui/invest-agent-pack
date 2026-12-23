"""Бумаги для Пульса: у какой цена сегодня пересекла уровень или стоит рядом с ним (без LLM и сети).

  python ideas.py     # JSON, до 3 бумаг

Бумаги и уровни — корзины стратегий штаба (hq.json: trigger — вход, fail — слом), цены — quotes.json (TradingView).
Сначала пересёкшие уровень сегодня, потом те, что ближе NEAR % к нему; далёкие не показываем.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
NEAR, TOP, FRESH_MIN = 3.0, 3, 20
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
    return [x for _, x in sorted(out, key=lambda b: b[0])][:TOP]


if __name__ == "__main__":
    cfg = json.loads((HERE / "hq.json").read_text())
    q = json.loads((HERE / "quotes.json").read_text())["quotes"]
    print(json.dumps(pick({t: lv for s in cfg["strategies"] for t, lv in s["basket"].items()}, q,
                          datetime.now(timezone.utc).timestamp()), ensure_ascii=False, indent=1))
    sys.exit(0)
