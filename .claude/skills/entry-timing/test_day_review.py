"""Тесты разбора сделки — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_day_review.py -v"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import day_review as dr  # noqa: E402

ET = dr.ET
D = lambda hm: datetime(2026, 12, 15, int(hm[:2]), int(hm[3:]), tzinfo=ET)
# 15.12 AVGO (5m, ET): хай на открытии, смена режима в 10:07, второй пик 15:05, слив к закрытию
BARS = [(D("09:30"), 359.22, 351.97, 356.86), (D("10:05"), 354.05, 352.60, 352.72), (D("10:15"), 352.18, 350.05, 351.18),
        (D("15:05"), 358.11, 357.0, 357.61), (D("15:55"), 355.5, 349.71, 349.88)]
HIST = [{"ts": "2026-12-15T09:37-05:00", "regimes": {"Финусловия": "RISK-OFF"}},
        {"ts": "2026-12-15T10:07-05:00", "regimes": {"Финусловия": "НЕЙТРАЛЬ"}},
        {"ts": "2026-12-15T16:07-05:00", "regimes": {"Финусловия": "RISK-OFF"}}]
TRADE = {"id": "t1", "ticker": "AVGO", "kind": "call", "strike": 365, "expiry": "2026-12-31", "qty": 10,
         "entry": {"ts": "2026-12-15T09:31-05:00", "price": 12.60, "spot": 358.4}, "exit": {"ts": None, "price": 10.20}}


class Review(unittest.TestCase):
    def test_bs_roundtrip_iv(self):
        t = dr.years(D("09:31"), "2026-12-31")
        sig = dr.implied_vol("call", 12.60, 358.4, 365, t)
        self.assertAlmostEqual(dr.bs("call", 358.4, 365, t, sig), 12.60, places=3)

    def test_avgo_1512_actual_and_regime_switch_whatif(self):
        r = dr.review(TRADE, BARS, HIST)
        self.assertEqual(r["actual_pnl"], -2400)
        self.assertEqual(r["switches"], ["10:07 RISK-OFF → НЕЙТРАЛЬ", "16:07 НЕЙТРАЛЬ → RISK-OFF"])
        names = [w["name"] for w in r["whatif"]]
        self.assertEqual(names, ["выход на хае дня после входа", "вход на смене Финусловия RISK-OFF → НЕЙТРАЛЬ"])
        sw = r["whatif"][1]
        self.assertEqual((sw["at"], sw["spot"]), ("10:07", 352.72))
        self.assertAlmostEqual(sw["price"], 10.14, delta=0.05)          # ручной разбор 16.12: ≈10.15
        self.assertEqual(sw["then_high"][:2], ["15:05", 358.11])
        self.assertGreater(sw["pnl_to_high"], 2000)


if __name__ == "__main__":
    unittest.main()
