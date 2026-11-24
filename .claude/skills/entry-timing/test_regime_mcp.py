import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import regime_mcp as r  # noqa: E402


def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


class TestSchedule(unittest.TestCase):
    def test_winter_session_has_15_runs_0937_to_1637(self):
        rows = r.schedule(utc("2026-11-23T14:00"), [])
        self.assertEqual(len(rows), 15)
        self.assertEqual((rows[0]["et"], rows[-1]["et"]), ("09:37", "16:37"))
        self.assertEqual(rows[0]["msk"], "17:37")
        self.assertEqual(rows[-1]["local"], "24.11 04:37")
        self.assertIn("фиксация", rows[-1]["kind"])

    def test_summer_time_keeps_same_et_window(self):
        rows = r.schedule(utc("2027-06-14T12:00"), [])
        self.assertEqual((rows[0]["et"], rows[-1]["et"], len(rows)), ("09:37", "16:37", 15))

    def test_statuses_from_history(self):
        hist = [{"ts": "2026-11-23T09:37-05:00", "changed": []},
                {"ts": "2026-11-23T10:07-05:00", "changed": ["VIX 🔴 → 🟡"]}]
        rows = r.schedule(utc("2026-11-23T15:50"), hist)   # 10:50 ET
        self.assertEqual([x["status"] for x in rows[:5]],
                         ["готово", "готово", "нет записи", "следующий", "ждёт"])
        self.assertEqual(rows[0]["result"], "без смен")
        self.assertEqual(rows[1]["result"], "VIX 🔴 → 🟡")

    def test_after_close_and_weekend_roll_to_next_weekday(self):
        self.assertEqual(r.schedule(utc("2026-11-27T22:30"), [])[0]["session"], "2026-11-30")  # пт 17:30 ET
        self.assertEqual(r.schedule(utc("2026-11-28T15:00"), [])[0]["session"], "2026-11-30")  # сб


if __name__ == "__main__":
    unittest.main()
