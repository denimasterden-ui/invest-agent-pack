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
        self.assertEqual(st["DX-Y.NYB"], {"tv": "TVC:DXY", "price": 106.1, "t": 105, "mode": "streaming", "chg_pct": 0.1, "recv": 106})
        tq.apply(st, {"p": ["qs", {"n": "BAD", "s": "error", "v": {}}]}, {"BAD": "BAD"}, 107)
        self.assertEqual(st["BAD"]["error"], "error")

    def test_tickers_from_watchlist_and_board(self):
        d = Path(tempfile.mkdtemp())
        (d / "watchlist.json").write_text(json.dumps({"groups": {"a": ["AVGO", "0700.HK"]}}))
        (d / "board.json").write_text(json.dumps({"levels": [{"ticker": "MU"}, {"ticker": "AVGO"}]}))
        with unittest.mock.patch.multiple(tq, WATCHLIST=d / "watchlist.json", BOARD_JSON=d / "board.json"):
            t = tq.tickers()
        self.assertEqual((t["DX-Y.NYB"], t["AVGO"], t["MU"], "0700.HK" in t), ("TVC:DXY", "AVGO", "MU", False))


if __name__ == "__main__":
    unittest.main()
