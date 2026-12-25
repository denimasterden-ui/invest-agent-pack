"""Тесты очереди проблем — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_problems.py -v"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import problems as pr  # noqa: E402

NEW = {"id": "a", "cause": "причина", "pain": "что болит", "owner": "сессия Invest", "due": "2027-01-15", "check": "чем проверить", "seen": ["2027-01-04"]}
NOW = datetime(2027, 1, 8, 18, 0, tzinfo=pr.ET)                 # пятница после закрытия


class Queue(unittest.TestCase):
    def go(self, *updates, start=(), now=NOW):
        return pr.update(list(start), list(updates), now)

    def test_new_needs_every_field(self):
        self.assertEqual(self.go(NEW)[0]["status"], "в очереди")
        for k in ("cause", "pain", "owner", "due", "check"):
            with self.assertRaisesRegex(ValueError, k):
                self.go({**NEW, k: ""})

    def test_not_more_than_three_in_work(self):
        q = self.go(*[{**NEW, "id": x} for x in "abcd"], *[{"id": x, "status": "в работе"} for x in "abc"])
        with self.assertRaisesRegex(ValueError, "3"):
            self.go({"id": "d", "status": "в работе"}, start=q)

    def test_closed_only_after_three_quiet_sessions(self):
        q = self.go(NEW, {"id": "a", "status": "выкачено, наблюдаем", "day": "2027-01-05"})
        close = {"id": "a", "status": "закрыто"}
        with self.assertRaisesRegex(ValueError, "2 из 3"):
            self.go(close, start=q, now=datetime(2027, 1, 7, 18, 0, tzinfo=pr.ET))
        self.assertEqual(self.go(close, start=q)[0]["status"], "закрыто")          # 6, 7 и 8 января
        with self.assertRaisesRegex(ValueError, "выкачено"):
            self.go(NEW, close)

    def test_weekend_and_holiday_are_not_sessions(self):
        q = self.go({**NEW, "seen": ["2026-12-24"]}, {"id": "a", "status": "выкачено, наблюдаем", "day": "2026-12-24"})
        self.assertEqual(pr.quiet(q[0], datetime(2026, 12, 29, 18, 0, tzinfo=pr.ET)), 2)

    def test_repeat_is_counted_once_a_day_and_reopens(self):
        q = self.go(NEW, {"id": "a", "status": "выкачено, наблюдаем", "day": "2027-01-04"}, {"id": "a", "seen": ["2027-01-06"]}, {"id": "a", "seen": ["2027-01-06"]})
        self.assertEqual((q[0]["seen"], q[0]["status"]), (["2027-01-04", "2027-01-06"], "в очереди"))

    def test_case_before_the_fix_does_not_reopen(self):
        q = self.go(NEW, {"id": "a", "status": "выкачено, наблюдаем", "day": "2027-01-06"}, {"id": "a", "seen": ["2027-01-05"]})
        self.assertEqual((len(q[0]["seen"]), q[0]["status"]), (2, "выкачено, наблюдаем"))

    def test_third_repeat_goes_above_new_features(self):
        q = self.go({**NEW, "id": "feature", "kind": "новое", "due": "2027-01-05", "seen": []}, {**NEW, "id": "once", "due": "2027-01-05"},
                    {**NEW, "id": "often", "due": "2027-02-01", "seen": ["2027-01-04", "2027-01-05", "2027-01-06"]})
        self.assertEqual([x["id"] for x in pr.show(q, NOW)["queue"]], ["often", "once", "feature"])

    def test_unknown_id_and_status(self):
        with self.assertRaises(ValueError):
            self.go({"id": "zzz", "seen": ["2027-01-06"]})
        with self.assertRaisesRegex(ValueError, "статус"):
            self.go(NEW, {"id": "a", "status": "сделано"})


if __name__ == "__main__":
    unittest.main()
