"""Тесты сигнала страха — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_fear_signal.py -v"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import fear_signal as f  # noqa: E402
import news_queue  # noqa: E402

VIX = lambda s: 15.1 + (100 - s) / 5.44      # noqa: E731  VIX для заданной шкалы


def run(days):
    parts, out = [], []
    for i, (s, px) in enumerate(days):
        parts, n = f.step(parts, f"2026-01-{i + 1:02d}", VIX(s), px)
        out.append(n)
    return out


class Ladder(unittest.TestCase):
    def test_next_part_needs_both_scale_and_seven_percent(self):
        self.assertEqual(run([(50, 100), (44, 100), (30, 95), (36, 92), (34, 93), (20, 87), (20, 86.4)]),
                         [None, 1, None, None, 2, None, 3])

    def test_no_more_than_four_parts(self):
        self.assertEqual(run([(10, 100), (10, 90), (10, 80), (10, 70), (10, 60)]), [1, 2, 3, 4, None])

    def test_calm_above_70_restarts_ladder(self):
        self.assertEqual(run([(40, 100), (60, 105), (40, 104), (71, 110), (44, 109)]), [1, None, None, None, 1])


class Run(unittest.TestCase):
    def go(self, at, age=0, vix=30.0, runs=1):
        d = Path(tempfile.mkdtemp())
        now = datetime.fromisoformat(at).replace(tzinfo=f.ET)
        (d / "q.json").write_text(json.dumps({"quotes": {t: {"price": p, "t": now.timestamp() - age}
                                                         for t, p in (("^VIX", vix), ("^GSPC", 6900))}}))
        sent = []
        with mock.patch.multiple(f, QUOTES=d / "q.json", STATE=d / "s.json", JOURNAL=d / "j.jsonl", CACHE=d), \
                mock.patch.object(f, "datetime", mock.Mock(now=lambda tz: now)), \
                mock.patch.object(news_queue, "send", lambda t, silent=False: sent.append(t)), mock.patch.object(news_queue, "load_env"):
            for _ in range(runs):
                f.main([])
        return sent

    def test_one_message_a_day_in_window(self):
        got = self.go("2026-12-22T15:30", runs=3)
        self.assertEqual(len(got), 1)
        self.assertIn("ступень 1 из 4", got[0])

    def test_only_deeper_steps_say_entry(self):
        parts = [{"day": "2026-12-10", "spx": 7000, "scale": 40}, {"day": "2026-12-20", "spx": 6500, "scale": 30}]
        now = datetime.fromisoformat("2026-12-22T15:30")
        self.assertNotIn("вход", f.message(parts[:1], 1, 28.0, 7000, now).lower())
        self.assertIn("Сигнал входа", f.message(parts, 2, 28.0, 6500, now))

    def test_silent_when_calm_or_outside_window_or_holiday(self):
        self.assertEqual([self.go("2026-12-22T15:30", vix=17.0), self.go("2026-12-22T15:20"), self.go("2026-12-25T15:30"),
                          self.go("2026-12-24T15:30")], [[], [], [], []])

    def test_short_day_moves_to_1230(self):
        self.assertEqual(len(self.go("2026-12-24T12:30")), 1)

    def test_stale_quotes_warn_only_on_last_try(self):
        self.assertEqual(self.go("2026-12-22T15:30", age=3600), [])
        self.assertIn("не посчитан", self.go("2026-12-22T15:45", age=3600)[0])


if __name__ == "__main__":
    unittest.main()
