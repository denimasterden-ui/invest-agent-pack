"""Тесты сторожа уровней — без сети. Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_level_watch.py -v"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import level_watch as lw  # noqa: E402

ET = lw.ET


def bars(closes, highs=None, vols=None, end="2026-11-30"):
    idx = pd.bdate_range(end=end, periods=len(closes))
    return pd.DataFrame({"High": highs or [c + 0.5 for c in closes], "Low": [c - 0.5 for c in closes],
                         "Close": closes, "Volume": vols or [100] * len(closes)}, index=idx)


LV = lambda **kw: {"id": "X", "ticker": "DRAM", "kind": "trigger", "side": "above", "price": 41.6,  # noqa: E731
                   "basis": "close", "plan": "p", **kw}


class LevelWatch(unittest.TestCase):
    def test_close_level_ignores_live_bar_during_session(self):
        b = {"DRAM": bars([38] * 24 + [40, 42.5])}  # 42.5 — сегодняшний незакрытый бар
        self.assertEqual(lw.evaluate([LV()], b, datetime(2026, 11, 30, 12, 0, tzinfo=ET), set()), [])
        hits = lw.evaluate([LV()], b, datetime(2026, 11, 30, 16, 10, tzinfo=ET), set())
        self.assertEqual(hits[0][2], "X")

    def test_touch_fires_intraday(self):
        b = {"DRAM": bars([38] * 25 + [41], highs=[38.5] * 25 + [42.1])}
        hits = lw.evaluate([LV(basis="touch", price=42.0)], b, datetime(2026, 11, 30, 11, 0, tzinfo=ET), set())
        self.assertIn("касание 42.10", hits[0][1])

    def test_low_volume_break_not_counted_and_silent_same_day(self):
        b = {"DRAM": bars([38] * 25 + [42], vols=[100] * 25 + [50])}
        now = datetime(2026, 11, 30, 16, 30, tzinfo=ET)
        (lv, fact, key), = lw.evaluate([LV(vol=1.0)], b, now, set())
        self.assertIn("не засчитан", fact)
        self.assertEqual(key, "X@2026-11-30")
        self.assertEqual(lw.evaluate([LV(vol=1.0)], b, now, {key}), [])

    def test_fired_level_stays_silent(self):
        b = {"DRAM": bars([38] * 25 + [42])}
        self.assertEqual(lw.evaluate([LV()], b, datetime(2026, 11, 30, 17, 0, tzinfo=ET), {"X"}), [])

    def test_invalidation_below(self):
        b = {"DRAM": bars([41] * 25 + [39.8])}
        hits = lw.evaluate([LV(kind="invalidation", side="below", price=40.0)], b,
                           datetime(2026, 11, 30, 16, 5, tzinfo=ET), set())
        self.assertEqual(len(hits), 1)

    def test_bars_before_level_set_ignored(self):
        b = {"DRAM": bars([41] * 25 + [39.8], end="2026-11-27")}
        lv = LV(kind="invalidation", side="below", price=40.0, set="2026-11-30")
        self.assertEqual(lw.evaluate([lv], b, datetime(2026, 11, 30, 12, 0, tzinfo=ET), set()), [])

    def test_time_level_fires_only_after_deadline(self):
        b = {"DRAM": bars([41] * 26, end="2026-12-10")}
        lv = LV(kind="time", price=43.0, deadline="2026-12-10")
        self.assertEqual(lw.evaluate([lv], b, datetime(2026, 12, 9, 17, 0, tzinfo=ET), set()), [])
        self.assertEqual(len(lw.evaluate([lv], b, datetime(2026, 12, 10, 17, 0, tzinfo=ET), set())), 1)

    def test_clock_fires_on_day_after_time_with_live_price(self):
        b = {"DRAM": bars([41] * 25 + [42.3], end="2026-12-15")}
        lv = LV(kind="clock", deadline="2026-12-15", at="15:30", price=0)
        self.assertEqual(lw.evaluate([lv], b, datetime(2026, 12, 15, 15, 20, tzinfo=ET), set()), [])
        (_, fact, key), = lw.evaluate([lv], b, datetime(2026, 12, 15, 15, 37, tzinfo=ET), set())
        self.assertIn("15:30 ET", fact)
        self.assertIn("42.30", fact)
        self.assertEqual(key, "X")
        self.assertEqual(lw.evaluate([lv], b, datetime(2026, 12, 16, 15, 37, tzinfo=ET), set()), [])  # день прошёл

    def test_position_close_stop_warns_intraday_once_a_day(self):
        b = {"DRAM": bars([41] * 25 + [39.5], end="2026-12-15")}  # сегодня внутри дня ниже стопа по закрытию
        lv = LV(kind="invalidation", side="below", price=40.0, position="10× 45C")
        now = datetime(2026, 12, 15, 11, 7, tzinfo=ET)
        (_, fact, key), = lw.evaluate([lv], b, now, set())
        self.assertIn("внутри дня 39.50", fact)
        self.assertEqual(key, "X~2026-12-15")
        self.assertEqual(lw.evaluate([lv], b, now, {key}), [])
        self.assertEqual(lw.evaluate([LV(kind="invalidation", side="below", price=40.0)], b, now, set()), [])

    def test_position_hits_go_direct(self):
        self.assertTrue(lw.direct({"position": "1× 350C"}))
        self.assertFalse(lw.direct({"position": None}))
        self.assertTrue(lw.direct({"kind": "clock"}))


    def test_levels_set_today_still_fire_live_checks(self):
        """15.12: позиция и clock поставлены днём — напоминание 15:30 пришло в 16:07, после закрытия."""
        b = {"DRAM": bars([41] * 25 + [39.5], end="2026-12-15")}
        clock = LV(id="C", kind="clock", deadline="2026-12-15", at="15:30", price=0, set="2026-12-15")
        stop = LV(id="S", kind="invalidation", side="below", price=40.0, position="10× 45C", set="2026-12-15")
        touch = LV(id="T", kind="trigger", side="below", price=39.6, basis="touch", set="2026-12-15")
        hits = lw.evaluate([clock, stop, touch], b, datetime(2026, 12, 15, 15, 37, tzinfo=ET), set())
        self.assertEqual(sorted(k for _, _, k in hits), ["C", "S~2026-12-15", "T"])
        close_lv = LV(kind="invalidation", side="below", price=40.0, set="2026-12-15")   # по закрытию — ждёт 16:00
        self.assertEqual(lw.evaluate([close_lv], b, datetime(2026, 12, 15, 15, 37, tzinfo=ET), set()), [])
        self.assertEqual(len(lw.evaluate([close_lv], b, datetime(2026, 12, 15, 16, 7, tzinfo=ET), set())), 1)


if __name__ == "__main__":
    unittest.main()
