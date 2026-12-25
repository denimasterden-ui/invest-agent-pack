"""Тесты отбора бумаг для Пульса.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_ideas.py -v"""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import ideas  # noqa: E402

B = {"AVGO": {"trigger": 346.1, "fail": 318.8}, "MRVL": {"trigger": 165.8, "fail": 138.9}, "SHOP": {"trigger": 171.0, "fail": 150.0}}


class Ideas(unittest.TestCase):
    def test_crossed_first_far_hidden(self):      # 22.12 10:10: MRVL пробила уровень вниз, AVGO далеко
        q = {"AVGO": {"price": 379.06, "chg_pct": -5.21, "t": 100}, "MRVL": {"price": 159.34, "chg_pct": -8.99, "t": 100},
             "SHOP": {"price": 174.62, "chg_pct": .6, "t": 100}}
        got = ideas.pick(B, q, 100)
        self.assertEqual([(x["ticker"], x["crossed"]) for x in got], [("MRVL", True), ("SHOP", False)])
        self.assertIn("не удержался", got[0]["state"])

    def test_stale_quote_skipped(self):
        self.assertEqual(ideas.pick(B, {"MRVL": {"price": 159, "chg_pct": -9, "t": 0}}, 10_000), [])


class Slots(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(ideas, "SHOWN", d / "shown.json"), mock.patch.object(ideas.ts, "FILE", d / "state.json")):
            p.start()
            self.addCleanup(p.stop)

    def near(self, hm, mrvl=164.0, watch=None, day=24):
        now = datetime(2026, 12, day, *map(int, hm.split(":")), tzinfo=ideas.ts.ET)
        q = lambda p, c: {"price": p, "chg_pct": c, "t": now.timestamp()}
        r = ideas.report(B, watch or {}, {"MRVL": q(mrvl, 1.0), "AVGO": q(347.0, .1), "SHOP": q(172.0, .1)}, now)
        return [x["ticker"] for x in r["near"]]

    def test_unchanged_is_not_repeated(self):                            # 24.12: MRVL во всех шести Пульсах
        self.assertEqual(self.near("9:43"), ["AVGO", "SHOP"])             # не больше двух, ближние первыми
        self.assertEqual(self.near("9:50"), ["AVGO", "SHOP"])             # второй запрос того же слота — тот же ответ
        self.assertEqual(self.near("10:13"), ["MRVL"])                    # третья не поместилась — теперь её очередь
        self.assertEqual(self.near("10:43", 163.9), [])
        self.assertEqual(self.near("11:13", 166.5), ["MRVL"])            # перешла уровень
        self.assertEqual(self.near("11:43", 166.9), [])
        self.assertEqual(self.near("9:43", 163.9, day=28), ["AVGO", "SHOP"])       # новый день — с начала

    def test_watched_ticker_is_not_shown_twice(self):
        w = {"candidates": [{"ticker": "AVGO", "lo": 1, "hi": 2, "break": None}]}
        self.assertEqual(self.near("9:43", watch=w), ["SHOP", "MRVL"])


if __name__ == "__main__":
    unittest.main()
