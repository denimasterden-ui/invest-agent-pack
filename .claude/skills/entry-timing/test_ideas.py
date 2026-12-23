"""Тесты отбора бумаг для Пульса.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_ideas.py -v"""
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
