"""Тесты картины рынка — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_market_picture.py -v"""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import market_picture as mp  # noqa: E402

# Закрытия S&P 16.11–22.12.2026: два дна (6,910 и 6,893) и верх между ними
SAW = [7417, 7341, 7324, 7176, 6910, 7237, 7201, 7183, 7297, 7345, 7404, 7401, 7406, 7297, 7223, 7257, 7258, 7047, 7066, 6985, 6893, 6974,
       7197, 7301, 7349, 7318]


def ser(v, end="2026-12-22"):
    return pd.Series([float(x) for x in v], index=pd.bdate_range(end=end, periods=len(v)))


class Picture(unittest.TestCase):
    def test_december_2026_is_saw_at_top(self):
        w = ser(SAW[-mp.WIN:])
        self.assertEqual((mp.kind(w), mp.third(mp.spot(w)[2])), ("пила", "у верха"))
        self.assertEqual(mp.kind(ser([7521, 7619, 7592, 7562] + SAW[:21])), "тренд вниз")    # 15.12: верх был только раз

    def test_trend(self):
        self.assertEqual(mp.kind(ser(np.linspace(100, 110, 25))), "тренд вверх")
        self.assertEqual(mp.kind(ser(np.linspace(110, 100, 25))), "тренд вниз")

    def test_history_compares_with_any_day(self):
        rng = np.random.default_rng(1)
        c = ser(100 * np.cumprod(1 + rng.normal(0, .01, 4000)))
        h = mp.history(c, .07, "у верха")
        self.assertGreater(h["cases"], 20)
        self.assertEqual(h["above_top_pct"] + h["inside_pct"] + h["below_bottom_pct"] in (99, 100, 101), True)
        self.assertLess(abs(h["rose_pct"] - h["rose_any_day_pct"]), 20)      # случайное блуждание: преимущества нет

    def test_range_excludes_last_session_and_record_is_separate(self):
        px = pd.DataFrame({"^GSPC": ser([7000] * 40 + [7819] + SAW + [7378, 7431], "2026-12-24")}).reindex(columns=["^GSPC", *mp.MOVES, *mp.SECTORS][1:])
        px["^VIX"] = 17.0
        d = mp.picture(px, "2026-12-24")
        self.assertEqual((d["top"]["level"], d["bottom"]["level"], d["place"]), (7406, 6893, "выше диапазона"))
        self.assertGreater(d["position_pct"], 100)
        self.assertEqual((d["record"]["level"], d["record"]["from_record_pct"]), (7819, -5.0))
        d = mp.picture(px, "2026-12-22")                                  # внутри диапазона
        self.assertEqual((d["top"]["level"], d["place"]), (7417, "у верха"))

    def test_missing_day_is_error(self):
        px = pd.DataFrame({"^GSPC": ser(SAW, "2026-12-21"), "^VIX": 17.0})
        with self.assertRaises(SystemExit):
            mp.picture(px, "2026-12-22")


if __name__ == "__main__":
    unittest.main()
