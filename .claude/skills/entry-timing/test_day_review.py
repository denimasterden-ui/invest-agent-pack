"""Тесты разбора сделки — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_day_review.py -v"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import day_review as dr  # noqa: E402

ET = dr.ET
D = lambda hm: datetime(2026, 1, 5, int(hm[:2]), int(hm[3:]), tzinfo=ET)
# Условный день XYZ (5m, ET): хай на открытии, смена режима в 10:07, второй пик 15:05, слив к закрытию
BARS = [(D("09:30"), 98.42, 96.43, 97.77),
        (D("10:05"), 97.0, 96.6, 96.64),
        (D("10:15"), 96.49, 95.9, 96.21),
        (D("15:05"), 98.11, 97.81, 97.98),
        (D("15:55"), 97.4, 95.81, 95.86)]
HIST = [{"ts": "2026-01-05T09:37-05:00", "regimes": {"Финусловия": "RISK-OFF"}},
        {"ts": "2026-01-05T10:07-05:00", "regimes": {"Финусловия": "НЕЙТРАЛЬ"}},
        {"ts": "2026-01-05T16:07-05:00", "regimes": {"Финусловия": "RISK-OFF"}}]
TRADE = {"id": "t1", "ticker": "XYZ", "kind": "call", "strike": 100, "expiry": "2026-01-21", "qty": 1,
         "entry": {"ts": "2026-01-05T09:31-05:00", "price": 3.45, "spot": 98.19}, "exit": {"ts": None, "price": 2.79}}


class Review(unittest.TestCase):
    def test_bs_roundtrip_iv(self):
        t = dr.years(D("09:31"), "2026-01-21")
        sig = dr.implied_vol("call", 3.45, 98.19, 100, t)
        self.assertAlmostEqual(dr.bs("call", 98.19, 100, t, sig), 3.45, places=3)

    def test_actual_and_regime_switch_whatif(self):
        r = dr.review(TRADE, BARS, HIST)
        self.assertEqual(r["actual_pnl"], -66)
        self.assertEqual(r["switches"], ["10:07 RISK-OFF → НЕЙТРАЛЬ", "16:07 НЕЙТРАЛЬ → RISK-OFF"])
        names = [w["name"] for w in r["whatif"]]
        self.assertEqual(names, ["выход на хае дня после входа", "вход на смене Финусловия RISK-OFF → НЕЙТРАЛЬ"])
        sw = r["whatif"][1]
        self.assertEqual((sw["at"], sw["spot"]), ("10:07", 96.64))
        self.assertAlmostEqual(sw["price"], 2.78, delta=0.02)
        self.assertEqual(sw["then_high"][:2], ["15:05", 98.11])
        self.assertGreater(sw["pnl_to_high"], 0)            # вход на смене режима — в плюс, факт — в минус

    def test_average_exit_gives_the_sum_of_parts(self):
        t = {**TRADE, "qty": 5, "entry": {**TRADE["entry"], "price": 3.0}, "exit": {"ts": "2026-01-05T15:00-05:00", "price": 3.6}}
        self.assertEqual(dr.review(t, BARS, HIST)["actual_pnl"], 300)               # 3 @4.40 и 2 @2.40

    def test_signals_of_the_trade_are_shown(self):
        ms = [{"ts": "2026-01-05T10:07:09-05:00", "ticker": "XYZ", "kind": "tp1", "text": "🎯 XYZ: тейк 1\nещё"}]
        self.assertEqual(dr.review(TRADE, BARS, HIST, ms)["signals"], [{"at": "10:07", "kind": "tp1", "text": "🎯 XYZ: тейк 1"}])
        self.assertEqual(dr.review(TRADE, BARS, HIST)["signals"], [])

    def test_exit_without_price_is_not_a_crash(self):
        r = dr.review({**TRADE, "exit": {"ts": "2026-01-05T15:00-05:00", "price": None}}, BARS, HIST)
        self.assertEqual((r["actual_pnl"], r["exit"]["price"]), (None, None))


if __name__ == "__main__":
    unittest.main()
