import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import pandas as pd

import premarket as pm


class Calendar(unittest.TestCase):
    def test_hq_events_join_calendar(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "market_regime.py").write_text('EVENTS = [("2026-12-17", "отчёт MU")]\n')
            (d / "hq.json").write_text(json.dumps({"events": [
                {"id": "orcl-fq2", "at": "2026-12-14T16:05", "label": "ORCL FQ2"},
                {"id": "pce", "at": "2026-12-23T08:30", "label": "PCE"}]}))
            with mock.patch.object(pm, "HERE", d):
                cal = pm.calendar(date(2026, 12, 14))
        self.assertEqual(cal, [{"date": "2026-12-14", "what": "ORCL FQ2 · 16:05 ET", "minor": False, "data": []}])

    def test_no_hq_file(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "market_regime.py").write_text('EVENTS = [("2026-12-15", "розница")]\n')
            with mock.patch.object(pm, "HERE", d):
                self.assertEqual(pm.calendar(date(2026, 12, 14)), [{"date": "2026-12-15", "what": "розница"}])


class Moves(unittest.TestCase):
    def frame(self):
        idx = pd.DatetimeIndex(["2026-12-11 15:55", "2026-12-11 16:00", "2026-12-11 19:55",
                                "2026-12-14 08:30"]).tz_localize(pm.ET)
        return pd.DataFrame({"QQQ": [100.0, 101.0, 102.0, 103.0],
                             "ANT": [120.0, 121.0, 119.0, 116.0],
                             "DEAD": [None, None, None, None]}, index=idx)

    def test_change_vs_last_regular_close(self):
        m = pm.moves(self.frame(), date(2026, 12, 14))
        self.assertEqual(m["QQQ"], {"last": 103.0, "prev_close": 100.0, "chg_pct": 3.0, "at": "08:30"})
        self.assertEqual(m["ANT"]["chg_pct"], -3.33)
        self.assertNotIn("DEAD", m)

    def test_premarket_block(self):
        board = ["ANT", "QQQ"]
        with mock.patch.object(pm, "download", return_value=(self.frame(), {}, ["ANT"])), mock.patch.object(pm.focus, "market", return_value={}):
            b = pm.premarket(board, datetime(2026, 12, 14, 7, 45, tzinfo=pm.ET))
        self.assertEqual([f["ticker"] for f in b["indices"]], ["QQQ"])
        self.assertEqual(b["indices"][0]["name"], pm.FUT["QQQ"])
        self.assertEqual([m["ticker"] for m in b["movers"]], ["ANT"])   # |chg| ≥ 2%
        self.assertEqual((b["focus"], b["source"]), ([], "TradingView; резерв Yahoo: 1 бумаг"))

    def test_market_scan_failure_keeps_the_list_and_says_so(self):
        with mock.patch.object(pm, "download", return_value=(self.frame(), {}, [])), mock.patch.object(pm.focus, "market", side_effect=OSError("503")):
            b = pm.premarket(["ANT"], datetime(2026, 12, 14, 7, 45, tzinfo=pm.ET))
        self.assertEqual([m["ticker"] for m in b["movers"]], ["ANT"])
        self.assertIn("только твой список", b["source"])


class Publish(unittest.TestCase):
    def test_second_publish_same_day_refused(self):
        import io
        import sys
        d = Path(tempfile.mkdtemp())
        now = datetime(2026, 12, 16, 7, 55, tzinfo=pm.ET)
        (d / "2026-12-16.sent").write_text("fallback\n…")
        with mock.patch.object(pm, "DIR", d), mock.patch.object(pm, "datetime", mock.Mock(now=lambda tz=None: now)), \
                mock.patch.object(pm.subprocess, "run") as run:
            sys.stdin = io.StringIO("🌅 Сводка")
            self.assertEqual(pm.publish([]), 4)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
