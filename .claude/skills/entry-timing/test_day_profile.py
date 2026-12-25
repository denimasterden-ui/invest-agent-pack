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



class LastClose(unittest.TestCase):
    def test_missing_or_empty_previous_session_comes_from_minutes(self):      # 23.12.2026: в дневках SMH не было 22.12
        import pandas as pd
        from datetime import date
        m5 = pd.DataFrame({"Close": [440.0, 443.85, 500.0]},
                          index=pd.to_datetime(["2026-12-22 15:50", "2026-12-22 15:55", "2026-12-23 09:35"]).tz_localize(dp.ET))
        for rows in ({"2026-12-18": 470.6, "2026-12-21": 465.93}, {"2026-12-21": 465.93, "2026-12-22": float("nan")}):
            d = pd.DataFrame({"Close": rows.values()}, index=pd.to_datetime(list(rows)).tz_localize(dp.ET))
            got = dp.fill_last_close(d, date(2026, 12, 23), lambda: m5)
            self.assertEqual((float(got.Close.iloc[-1]), str(got.index[-1].date())), (443.85, "2026-12-22"))
        with self.assertRaises(ValueError):
            dp.fill_last_close(d, date(2026, 12, 23), lambda: m5.iloc[2:])

    def test_holiday_is_not_previous_session(self):
        import pandas as pd
        from datetime import date
        d = pd.DataFrame({"Close": [450.0]}, index=pd.to_datetime(["2026-12-24"]).tz_localize(dp.ET))
        self.assertEqual(float(dp.fill_last_close(d, date(2026, 12, 28), None).Close.iloc[-1]), 450.0)



class DayMove(unittest.TestCase):
    """Ход дня — один на сессию. Рынок ждёт ±2 за полную сессию: стрэддл = 2 × √(сессий до экспирации), сегодня — остаток дня."""
    def setUp(self):
        import tempfile
        from unittest import mock
        for name, x in (("MOVES", Path(tempfile.mkdtemp()) / "moves.jsonl"), ("QUOTES", Path("/nonexistent"))):
            p = mock.patch.object(dp, name, x)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, day, hm, sessions, expiry, **legs):
        import pandas as pd
        from unittest import mock
        idx = pd.DatetimeIndex([x for x in pd.bdate_range(end=day, periods=30, tz=dp.ET)[:-1] if dp.is_open(x.date())])
        d1 = pd.DataFrame({"Close": [100 * (1.01 if i % 2 else 1) for i in range(len(idx))]}, index=idx)
        half = pd.DataFrame([{"strike": 101.0, "bid": sessions ** .5, "ask": sessions ** .5, "lastPrice": 1, "impliedVolatility": .3}])
        put = half.assign(**legs)
        t = mock.Mock(options=(expiry,), option_chain=lambda e: mock.Mock(calls=half, puts=put))
        m5 = pd.DataFrame({k: [101.0] for k in ("Open", "High", "Low", "Close", "Volume")}, index=[pd.Timestamp(f"{day} 09:30", tz=dp.ET)])
        now = datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=dp.ET)
        with mock.patch("yfinance.Ticker", lambda x: t), mock.patch.object(dp.tv_bars, "load", lambda ts, res, n: {ts[0]: d1 if res == "1D" else m5}):
            x = dp.inputs("XYZ", now)
        return round(x[1], 2), x[6]

    def test_same_move_whenever_first_asked(self):
        left = {"09:45": 375, "10:47": 313, "12:15": 225}
        for hm, m in left.items():                                       # каждый раз — первый запрос дня: остаток приводится к полной сессии
            dp.MOVES.unlink(missing_ok=True)
            self.assertEqual(self.ask("2026-12-23", hm, m / 390 + 1, "2026-12-24"), (2.0, "стрэддл"), hm)

    def test_first_record_of_the_day_wins(self):
        self.assertEqual(self.ask("2026-12-24", "09:45", 195 / 210, "2026-12-24")[0], 2.0)
        self.assertEqual(self.ask("2026-12-24", "10:47", .1, "2026-12-24")[0], 2.0)            # стрэддл сжался — границы прежние
        self.assertEqual(self.ask("2026-12-24", "12:15", .01, "2026-12-24")[0], 2.0)
        self.assertNotEqual(self.ask("2026-12-28", "09:45", 3, "2026-12-28")[0], 2.0)          # новая сессия — новая запись

    def test_weekend_and_holiday_are_not_sessions(self):
        self.assertEqual(self.ask("2026-12-24", "10:47", 133 / 210 + 1, "2026-12-28"), (2.0, "стрэддл"))     # 25–27.12 биржа закрыта

    def test_straddle_needs_live_quotes_on_both_legs(self):       # 24.12: старая последняя цена дала ход 19% на весь день
        usual = self.ask("2026-12-23", "15:10", 1, "2026-12-23")[0]
        for legs in ({"bid": 0.0, "lastPrice": 9.0}, {"ask": float("nan"), "lastPrice": 9.0}):
            dp.MOVES.unlink(missing_ok=True)
            move, src = self.ask("2026-12-23", "09:45", 1, "2026-12-23", **legs)
            self.assertEqual((move, "нет живых цен" in src), (usual, True), src)
            self.assertIn("HV20", dp.recorded("XYZ", datetime(2026, 12, 23).date())["src"])

    def test_unusual_straddle_gives_way_to_history(self):
        usual = self.ask("2026-12-23", "15:10", 1, "2026-12-23")[0]
        for k, ok in ((.2, False), (.3, True), (2.9, True), (3.2, False)):
            dp.MOVES.unlink(missing_ok=True)
            move, src = self.ask("2026-12-23", "09:30", (k * usual / 2) ** 2, "2026-12-23")
            self.assertEqual((move, src == "стрэддл"), (round(k * usual, 2) if ok else usual, ok), f"{k}: {src}")

    def test_history_is_in_straddle_units(self):                  # средний |ход| = 0.8σ, как у стрэддла
        self.assertAlmostEqual(self.ask("2026-12-23", "15:10", 1, "2026-12-23")[0], .8, delta=.02)

    def test_last_hour_and_before_open(self):
        move, src = self.ask("2026-12-23", "15:10", .01, "2026-12-23")
        self.assertIn("HV20", src)
        self.assertGreater(move, .5)
        dp.MOVES.unlink()
        self.ask("2026-12-23", "08:00", 1, "2026-12-23")
        self.assertFalse(dp.MOVES.exists())                              # до открытия — оценка, в запись дня не идёт


class CheckClose(unittest.TestCase):
    def test_wrong_previous_close_is_error_not_percent(self):       # 23.12: SMH сравнили с 465.93 вместо 443.85
        import json
        import tempfile
        from unittest import mock
        now = datetime(2026, 12, 23, 13, 12, tzinfo=dp.ET)
        q = {"SMH": {"price": 445.58, "chg_pct": 0.39, "t": now.timestamp() - 5}}
        with mock.patch.object(dp, "MISMATCH", Path(tempfile.mkdtemp()) / "m.jsonl"):
            dp.check_close("SMH", 443.85, now, q)
            self.assertFalse(dp.MISMATCH.exists())
            with self.assertRaises(ValueError):
                dp.check_close("SMH", 465.93, now, q)
            self.assertEqual(json.loads(dp.MISMATCH.read_text())["ticker"], "SMH")
            dp.check_close("SMH", 465.93, now, {"SMH": {**q["SMH"], "t": now.timestamp() - 86400}})    # вчерашний поток — не судья


if __name__ == "__main__":
    unittest.main()
