"""Тесты слоёв рынка — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_layers.py -v"""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import layers as L  # noqa: E402

N = 300
IX = pd.bdate_range(end="2026-12-23", periods=N)
THEME = ["NVDA", "AVGO", "AMD", "MU"]


def noise(seed, scale=.01):
    return np.random.default_rng(seed).normal(0, scale, N)


def bars(**last):
    """300 сессий шума вокруг постоянной цены; last — {тикер: список последних закрытий}."""
    base = {"^GSPC": 7000, "SPY": 700, "SMH": 440, "HYG": 76, "IEI": 114, "^VIX": 18, "^TNX": 5, "DX-Y.NYB": 106,
            **{t: 100 for t in L.BROAD[:40]}, **{t: 100 for t in THEME}}
    c = pd.DataFrame({t: p * (1 + noise(i)) for i, (t, p) in enumerate(base.items())}, IX)
    for t, v in last.items():
        c.loc[IX[-len(v):], t] = v
    return {"Close": c, "Open": c, "High": c * 1.002, "Low": c * .998, "Volume": pd.DataFrame(1000.0, IX, c.columns)}


class Layers(unittest.TestCase):
    def test_money_needs_three_of_four(self):
        two = bars(HYG=[76] * 5 + [80], **{"^VIX": [18] * 5 + [13], "^TNX": [5.0] * 6, "DX-Y.NYB": [106.0] * 6, "IEI": [114.0] * 6})
        self.assertEqual(L.money(two["Close"])[0].iloc[-1], "нейтрально")
        two["Close"].loc[IX[-1], "^TNX"] = 4.5
        self.assertEqual(L.money(two["Close"])[0].iloc[-1], "добавляют")

    def test_index_place_and_behaviour(self):
        s = lambda v: L.index(bars(**{"^GSPC": v})["Close"]).iloc[-1]
        flat = [7000 + 10 * (k % 2) for k in range(24)]
        self.assertEqual(s(flat + [7200]).state, "вышел вверх")
        self.assertEqual(s(flat + [6800]).state, "вышел вниз")
        self.assertEqual(s([6900, 7400] + [7380, 7390] * 11 + [7395]).state, "держит")

    def test_accumulation_ignores_market_wide_volume_drop(self):
        rng = np.random.default_rng(3)
        fall = list(np.linspace(100, 80, 20)) + [80 + x for x in rng.normal(0, .05, 5)]
        b = bars(AAPL=fall)
        b["Low"].loc[IX[-5:], "AAPL"] = 79.9
        b["Low"].loc[IX[-20:-5], "AAPL"] = 79.0
        st = lambda: L.stocks(*(b[k] for k in ("Open", "High", "Low", "Close", "Volume")), L.BROAD)[0]["AAPL"].iloc[-1]
        b["Volume"].iloc[-5:] = 500.0                       # праздники: объём упал у всех
        self.assertEqual(st(), "держит после падения, объём обычный")
        b["Volume"].loc[IX[-5:], "AAPL"] = 200.0            # упал только у неё
        self.assertEqual(st(), "накопление?")

    def test_bad_report_flag_needs_miss_and_drop_and_expires(self):
        b = bars(AAPL=[100.0] * 5 + [88.0] * 5)["Close"]
        day = IX[-5].date()
        go = lambda s, d=IX[-1]: L.bad_reports(b, {"AAPL": [(day, s)]}, d)
        self.assertIn("хуже ожиданий на 7%, упала на 12%", go(-7.0)["AAPL"])
        self.assertEqual(go(5.0), {})                                       # отчёт хороший
        self.assertEqual(L.bad_reports(b, {"MSFT": [(day, -7.0)]}, IX[-1]), {})   # падения не было
        self.assertEqual(L.bad_reports(b, {"AAPL": [(IX[-5].date(), -7.0)]}, IX[-1], keep=3), {})

    def test_card_explains_each_layer_and_every_reading_has_history(self):
        b, nm = bars(), {"theme": THEME, "watch": ["AAPL", "NVDA"]}
        d = L.card(b, nm)
        self.assertEqual([x["layer"] for x in d["layers"]], ["Деньги", "Тема ИИ", "Индекс"])
        for x in d["layers"]:
            self.assertTrue(x["why"] and x["changes"] and x["means"])
        self.assertNotIn("nan", L.text(d))
        c, top = b["Close"]["^GSPC"], d["layers"][2]
        self.assertTrue(top["why"][0].endswith(f"диапазона {L.f(c.iloc[-26:-1].min())}–{L.f(c.iloc[-26:-1].max())}"), top["why"])
        chips = d["layers"][1]
        self.assertEqual(list(chips["terms"]), ["день", "неделя", "10 дней"])
        self.assertIn("за неделю чипы", chips["week"])
        for m in ("добавляют", "нейтрально", "забирают"):
            for t in ("идут", "стоят", "уходят"):
                for i in ("вышел вверх", "вышел вниз", "отбит от верха", "отскочил от низа", "держит", "в движении", "поднялся к верху", "упал к низу"):
                    for p in (.1, .5, .9):
                        self.assertIn(L.reading(m, t, i, p), L.PAST)

    def test_save_once_per_session_and_only_after_close(self):
        import tempfile
        from datetime import datetime
        from unittest import mock
        at = lambda d, h, m: datetime(2026, 12, d, h, m)
        self.assertEqual([str(L.last_session(at(*x))) for x in ((23, 16, 5), (23, 16, 10), (24, 13, 15), (28, 9, 0))],
                         ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-24"])       # 24.12 до 13:00, 25.12 закрыто
        d, calls = Path(tempfile.mkdtemp()), []
        calc = lambda day: calls.append(day) or {"asof": day, "reading": "x", "layers": [], "stocks": {}}
        with mock.patch.multiple(L, CACHE=d, SAVED=d / "s", LOG=d / "l"):
            L.save(at(23, 16, 30), calc), L.save(at(23, 17, 30), calc)
            self.assertEqual((calls, len(L.LOG.read_text().splitlines())), (["2026-12-23"], 1))
            with self.assertRaises(SystemExit):                                # свечей новой сессии ещё нет — старое не подменяем
                L.save(at(24, 13, 30), lambda day: {"asof": "2026-12-23"})

    def liq(self, last=(6749.7, 924.4, 9.9)):
        """Три года недель без изменений и числа 18.11 и 16.12.2026, $ млрд."""
        ix = pd.date_range(end="2026-12-16", periods=160, freq="W-WED")
        d = pd.DataFrame({"assets": 6741.5 + noise(1, 8)[:160], "tga": 892.3 + noise(2, 60)[:160], "rrp": .3}, ix)
        d.iloc[-5], d.iloc[-1] = (6741.5, 892.3, .3), last
        return d

    def test_liquidity_line_explains_and_does_not_vote(self):
        t = L.liquidity_line(self.liq(), pd.Timestamp("2026-12-23"))
        self.assertIn("за 4 недели −33 млрд — почти без изменений", t["text"])
        self.assertIn("активы ФРС +8, счёт Минфина −32, обратное РЕПО −10", t["text"])
        self.assertIn("на 16.12", t["text"])
        self.assertIn("упала", L.liquidity_line(self.liq((6500.0, 924.4, 9.9)), pd.Timestamp("2026-12-23"))["text"])
        b, nm = bars(), {"theme": THEME, "watch": ["AAPL"]}
        a, c = L.card(b, nm), L.card(b, nm, liq=self.liq((3000.0, 924.4, 9.9)))
        self.assertEqual([x["state"] for x in a["layers"]], [x["state"] for x in c["layers"]])
        self.assertEqual(a["reading"], c["reading"])
        self.assertIn("Ликвидность ФРС", L.text(c))
        self.assertNotIn("Ликвидность ФРС", L.text(a))            # FRED не ответил — строки просто нет

    def test_liquidity_known_only_after_thursday_release(self):
        d = self.liq()
        self.assertIn("на 09.12", L.liquidity_line(d, pd.Timestamp("2026-12-17"))["text"])      # данные среды выйдут вечером четверга
        self.assertIn("на 16.12", L.liquidity_line(d, pd.Timestamp("2026-12-18"))["text"])
        self.assertIsNone(L.liquidity_line(d, pd.Timestamp("2027-01-20")))                       # старше трёх недель — не показываем

    def test_asof_does_not_see_future(self):
        b, nm = bars(), {"theme": THEME, "watch": ["AAPL"]}
        cut = str(IX[-6].date())
        past = {k: x.iloc[:-5] for k, x in b.items()}
        self.assertEqual(L.card(b, nm, cut), L.card(past, nm))


if __name__ == "__main__":
    unittest.main()
