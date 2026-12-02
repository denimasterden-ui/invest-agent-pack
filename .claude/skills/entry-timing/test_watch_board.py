"""Тесты табло пульта — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_watch_board.py -v"""
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import watch_board as wb  # noqa: E402

LEVELS = [
    {"id": "X-up", "ticker": "X", "kind": "trigger", "side": "above", "price": 110, "basis": "close", "vol": 1.0,
     "position": "секрет", "plan": "вход"},
    {"id": "X-fail", "ticker": "X", "kind": "invalidation", "side": "below", "price": 95, "basis": "close", "plan": "слом"},
    {"id": "X-time", "ticker": "X", "kind": "time", "side": "above", "price": 120, "basis": "close",
     "deadline": "2026-12-10", "plan": "дедлайн"},
]
TODAY = date(2026, 12, 2)


class Board(unittest.TestCase):
    def test_between_levels_shows_distances_and_no_position(self):
        rows = wb.level_rows(LEVELS, set(), {"X": 100.0}, TODAY)
        self.assertEqual([r["state"] for r in rows], ["wait", "wait", "wait"])
        self.assertEqual(rows[0]["dist_pct"], 10.0)
        self.assertNotIn("секрет", str(rows))
        st, label = wb.signal(rows)
        self.assertEqual(st, "wait")
        self.assertIn("+10.0%", label)
        self.assertIn("−5.0%", label)

    def test_break_beats_trigger_and_pushed_flags(self):
        rows = wb.level_rows(LEVELS, {"X-fail", "X-up@2026-12-01"}, {"X": 90.0}, TODAY)
        self.assertEqual(rows[1]["state_label"], "сломан")
        self.assertEqual(rows[1]["pushed"], "да")
        self.assertEqual(rows[0]["pushed"], "без объёма 01.12")
        self.assertEqual(wb.signal(rows)[0], "off")

    def test_trigger_taken_and_deadline(self):
        self.assertEqual(wb.signal(wb.level_rows(LEVELS, set(), {"X": 112.0}, TODAY))[0], "on")
        late = wb.level_rows(LEVELS, set(), {"X": 100.0}, date(2026, 12, 11))
        self.assertEqual(late[2]["state"], "off")
        self.assertIn("дедлайн", wb.signal(late)[1])

    def test_news_counts_breadth_urgent_and_top(self):
        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        s = lambda t, src, seen, **k: {"title": t, "sources": src, "keys": ["X"], "first_seen": seen, **k}
        stories = [s("big", ["a", "b", "c"], "2026-12-02T10:00+00:00", pushed="x"),
                   s("small", ["a"], "2026-12-02T10:00+00:00"),
                   s("old", ["a", "b", "c", "d"], "2026-11-30T10:00+00:00")]
        n = wb.news_by_ticker(stories, now)["X"]
        self.assertEqual((n["n"], n["urgent"], n["top"]), (1, 1, "big"))

    def test_ticker_rows_union_levels_first(self):
        lrows = wb.level_rows(LEVELS, set(), {"X": 100.0}, TODAY)
        rows = wb.ticker_rows({"tickers": {"A": [], "X": []}}, lrows, {}, {"X": 100.0}, {})
        self.assertEqual([r["ticker"] for r in rows], ["X", "A"])
        self.assertEqual(rows[1]["signal"], "none")

    def test_canon_merged_with_base_axis_and_stale_guard(self):
        canon = {"X": {"name": "X Corp", "corridor_low": 90, "corridor_high": 110, "iv15": 80},
                 "MU": {"name": "Micron", "corridor_low": 132, "corridor_high": 160},
                 "T": {"name": "Т-Технологии"}}
        rows = {r["ticker"]: r for r in wb.ticker_rows({"tickers": {"A": []}}, [], {},
                                                       {"X": 85.0, "MU": 721.0, "T": 278.0}, {}, canon)}
        self.assertEqual(list(rows), ["A", "MU", "T", "X"])
        self.assertEqual((rows["X"]["base_zone"], rows["X"]["p_iv15"], rows["X"]["lists"]), ("below", 1.06, "канон"))
        self.assertEqual(rows["MU"]["base_zone"], "stale")           # Base 5× ниже цены — не сигнал
        self.assertEqual(rows["T"]["base_label"], "нет Base")
        self.assertEqual(rows["A"]["lists"], "лента")
        self.assertTrue(wb.is_moex(canon["T"]) and not wb.is_moex(canon["MU"]))

    def test_watchlist_group_joins_board(self):
        rows = wb.ticker_rows({"tickers": {"A": []}}, [], {}, {}, {}, {"A": {}}, {"Value": ["A", "B"]})
        self.assertEqual([(r["ticker"], r["group"], r["lists"]) for r in rows],
                         [("A", "Value", "наблюдение · канон · лента"), ("B", "Value", "наблюдение")])


if __name__ == "__main__":
    unittest.main()
