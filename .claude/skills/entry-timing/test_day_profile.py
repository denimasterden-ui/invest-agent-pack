"""Тесты профиля дня — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_day_profile.py -v"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import day_profile as dp  # noqa: E402

D = lambda hm: datetime(2026, 12, 15, int(hm[:2]), int(hm[3:]), tzinfo=dp.ET)
OR = [(D("09:30"), 352.0, 359.2, 351.9, 356.9, 900), (D("09:45"), 356.7, 356.8, 352.2, 352.6, 500)]


class Profile(unittest.TestCase):
    def test_early_is_or30(self):
        self.assertTrue(dp.profile(OR, 350.0, 8.0)["type"].startswith("рано"))

    def test_reversal_after_break_down_and_back_over_vwap(self):
        bars = OR + [(D("10:15"), 352, 352.2, 350.0, 351.2, 400), (D("15:05"), 357, 358.1, 357.0, 357.6, 300)]
        r = dp.profile(bars, 349.0, 8.0, iv=0.50, hv20=0.33)
        self.assertEqual(r["type"], "разворот")
        self.assertEqual(r["zones"], {"high": 357.0, "low": 341.0})
        self.assertEqual(r["used"], round((359.2 - 350.0) / 8.0, 2))
        self.assertTrue(r["options"].startswith("дорогие"))

    def test_trend_down(self):
        bars = OR + [(D("11:00"), 351, 351.0, 345.0, 345.5, 2000)]
        self.assertEqual(dp.profile(bars, 352.0, 6.0, iv=0.3, hv20=0.4)["type"], "тренд вниз")


class HV(unittest.TestCase):
    def test_earnings_gap_dropped_from_hv(self):
        import math
        c = [100.0]
        for i in range(20):
            c.append(c[-1] * (1.01 if i % 2 else 0.99))
        flat = dp.hv_ex_gap(c)
        c[10:] = [x * 1.12 for x in c[10:]]                     # гэп +12% в середине окна
        self.assertAlmostEqual(dp.hv_ex_gap(c), flat, delta=0.02)
        raw = (sum(math.log(a / b) ** 2 for a, b in zip(c[1:], c[:-1])) / 20) ** 0.5 * math.sqrt(252)
        self.assertGreater(raw, 2 * flat)


if __name__ == "__main__":
    unittest.main()
