"""Тесты сборщика котировок TV — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_tv_quotes.py -v"""
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import tv_quotes as tq  # noqa: E402


class Quotes(unittest.TestCase):
    def test_symbols_map_macro_and_skip_foreign(self):
        self.assertEqual([tq.tv_symbol(t) for t in ("DX-Y.NYB", "^TNX", "AVGO", "0700.HK", "BTC-USD", "SOL-USD")],
                         ["TVC:DXY", "TVC:US10Y", "AVGO", None, "BITSTAMP:BTCUSD", None])

    def test_parse_packet_with_heartbeat_and_quote(self):
        q = json.dumps({"m": "qsd", "p": ["qs_x", {"n": "TVC:DXY", "s": "ok", "v": {"lp": 106.0, "lp_time": 1, "update_mode": "streaming"}}]})
        raw = f"~m~{len(q)}~m~{q}~m~4~m~~h~7"
        msgs = tq.parse(raw)
        self.assertEqual(msgs[0]["m"], "qsd")
        self.assertEqual(msgs[1], {"hb": "~h~7"})

    def test_apply_keeps_last_price_by_yfinance_ticker_and_partial_updates(self):
        st, back = {}, {"TVC:DXY": "DX-Y.NYB"}
        tq.apply(st, {"p": ["qs", {"n": "TVC:DXY", "s": "ok", "v": {"lp": 106.0, "lp_time": 100, "update_mode": "streaming", "chp": 0.1}}]}, back, 101)
        tq.apply(st, {"p": ["qs", {"n": "TVC:DXY", "s": "ok", "v": {"lp": 106.1, "lp_time": 105}}]}, back, 106)
        self.assertEqual(st["DX-Y.NYB"], {"tv": "TVC:DXY", "price": 106.1, "t": 105, "mode": "streaming", "chg_pct": 0.1, "recv": 106,
                                          "mh": 106.1, "ml": 106.0})
        tq.apply(st, {"p": ["qs", {"n": "BAD", "s": "error", "v": {}}]}, {"BAD": "BAD"}, 107)
        self.assertEqual(st["BAD"]["error"], "error")

    def test_tickers_from_watchlist_and_board(self):
        d = Path(tempfile.mkdtemp())
        (d / "watchlist.json").write_text(json.dumps({"groups": {"a": ["AVGO", "0700.HK"]}}))
        (d / "board.json").write_text(json.dumps({"levels": [{"ticker": "MU"}, {"ticker": "AVGO"}]}))
        (d / "rt.json").write_text(json.dumps({"candidates": [{"ticker": "XYZ"}], "positions": [{"ticker": "QQQ"}], "pending": ["ABC"]}))
        with unittest.mock.patch.multiple(tq, WATCHLIST=d / "watchlist.json", BOARD_JSON=d / "board.json", RT=d / "rt.json"):
            t = tq.tickers()
        self.assertEqual(t["ABC"], "ABC")
        self.assertEqual((t["DX-Y.NYB"], t["AVGO"], t["MU"], "0700.HK" in t, t["XYZ"], t["QQQ"]),
                         ("TVC:DXY", "AVGO", "MU", False, "XYZ", "QQQ"))

    def test_minute_snapshot_writes_minute_range_and_day_hl_then_resets(self):
        d = Path(tempfile.mkdtemp())
        st, back = {}, {"XYZ": "XYZ"}
        for lp, t in ((100.0, 1), (101.5, 2), (99.5, 3)):
            tq.apply(st, {"p": ["qs", {"n": "XYZ", "s": "ok", "v": {"lp": lp, "high_price": 102.0, "low_price": 98.0}}]}, back, t)
        with unittest.mock.patch.object(tq, "MINUTES", d):
            tq.minute_snapshot(st, 1767625200)
        row = json.loads(next(d.glob("*.jsonl")).read_text())
        self.assertEqual((row["q"]["XYZ"], row["m"]["XYZ"], row["hl"]["XYZ"], "mh" in st["XYZ"]), (99.5, [101.5, 99.5], [102.0, 98.0], False))


class Overlay(unittest.TestCase):
    def test_empty_yahoo_candle_filled_same_day_updated_delayed_ok_stale_skipped(self):
        import pandas as pd
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        idx = pd.date_range(end="2026-12-14", periods=3, freq="B", tz=et)
        d = {"^GSPC": pd.DataFrame({"Open": [1.0] * 3, "High": [1.0] * 3, "Low": [1.0] * 3, "Close": [7000.0, 6990.0, 6984.6]}, index=idx),
             "HYG": pd.DataFrame({"High": [77.0] * 3, "Low": [76.0] * 3, "Close": [76.5] * 3, "Volume": [1.0] * 3}, index=idx),
             "^VIX9D": pd.DataFrame({"Close": [20.0] * 3}, index=idx),
             "OLD": pd.DataFrame({"Close": [5.0] * 3}, index=idx)}
        t15 = dt(2026, 12, 15, 16, 0, tzinfo=et).timestamp()
        t14 = dt(2026, 12, 14, 15, 59, tzinfo=et).timestamp()
        q = {"^GSPC": {"price": 6893.46, "t": t15, "mode": "streaming", "high": 7025.1, "low": 6893.3},
             "HYG": {"price": 76.2, "t": t14, "mode": "streaming", "high": 76.9, "low": 76.1, "volume": 9.0},
             "^VIX9D": {"price": 25.0, "t": t15, "mode": "delayed_streaming_900"},
             "OLD": {"price": 6.0, "t": t15 - 10 * 86400, "mode": "streaming"}}
        done = tq.overlay(d, q, dt(2026, 12, 16, 2, 0, tzinfo=et))
        self.assertEqual(sorted(done), ["HYG", "^GSPC", "^VIX9D"])
        self.assertEqual((str(d["^GSPC"].index[-1].date()), d["^GSPC"].Close.iloc[-1], len(d["^GSPC"])), ("2026-12-15", 6893.46, 4))
        self.assertEqual((d["HYG"].Close.iloc[-1], d["HYG"].Low.iloc[-1], d["HYG"].Volume.iloc[-1], len(d["HYG"])), (76.2, 76.1, 9.0, 3))
        self.assertEqual((d["^VIX9D"].Close.iloc[-1], list(d["^VIX9D"].columns)), (25.0, ["Close"]))
        self.assertEqual(len(d["OLD"]), 3)

    def test_trailing_empty_today_row_and_int_volume(self):
        import pandas as pd
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        idx = pd.DatetimeIndex(["2026-12-12", "2026-12-15", "2026-12-16"])       # 15.12 пустая, 16.12 — пустая «сегодня»
        d = {"ORCL": pd.DataFrame({"High": [99.0, 110.0, float("nan")], "Low": [97.0, 99.0, float("nan")],
                                    "Close": [98.6, float("nan"), float("nan")], "Volume": [1, 2, 0]}, index=idx)}
        t15 = dt(2026, 12, 15, 16, 0, tzinfo=et).timestamp()
        tq.overlay(d, {"ORCL": {"price": 108.32, "t": t15, "mode": "streaming", "volume": 5.5}}, dt(2026, 12, 16, 2, 0, tzinfo=et))
        c = d["ORCL"].Close.dropna()
        self.assertEqual((str(c.index[-1].date()), c.iloc[-1], d["ORCL"].Volume.iloc[1]), ("2026-12-15", 108.32, 5.5))

    def test_naive_index_from_yf_download(self):
        import pandas as pd
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        idx = pd.date_range(end="2026-12-14", periods=2, freq="B")             # без пояса, как yf.download
        d = {"NVDA": pd.DataFrame({"High": [1.0, 1.0], "Low": [1.0, 1.0], "Close": [120.0, 123.62]}, index=idx)}
        t15 = dt(2026, 12, 15, 16, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
        tq.overlay(d, {"NVDA": {"price": 119.22, "t": t15, "mode": "streaming"}}, dt(2026, 12, 16, 2, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertEqual((str(d["NVDA"].index[-1].date()), d["NVDA"].Close.iloc[-1], d["NVDA"].index.tz), ("2026-12-15", 119.22, None))


if __name__ == "__main__":
    unittest.main()
