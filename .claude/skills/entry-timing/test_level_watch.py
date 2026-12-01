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


if __name__ == "__main__":
    unittest.main()
