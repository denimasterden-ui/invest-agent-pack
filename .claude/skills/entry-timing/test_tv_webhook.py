"""Тесты приёмника вебхуков TradingView и инструмента tv_alerts: python test_tv_webhook.py"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import regime_mcp
import tv_webhook as tw

class TestAccept(unittest.TestCase):
    def test_wrong_or_empty_secret_is_404(self):
        self.assertEqual(tw.accept("/nope", b"x", "s3cret")[0], 404)
        self.assertEqual(tw.accept("/", b"x", "")[0], 404)

    def test_body_limits(self):
        self.assertEqual(tw.accept("/s3cret", b"", "s3cret")[0], 400)
        self.assertEqual(tw.accept("/s3cret", b"x" * (tw.MAX_BODY + 1), "s3cret")[0], 400)

    def test_json_alert(self):
        code, rec = tw.accept("/s3cret", '{"t":"AVGO","p":318.5,"tf":"1D","m":"слом 318.8"}'.encode(), "s3cret")
        self.assertEqual(code, 200)
        self.assertEqual((rec["ticker"], rec["price"], rec["msg"]), ("AVGO", 318.5, "слом 318.8"))
        self.assertNotIn("s3cret", json.dumps(rec))
        self.assertIn("AVGO 318.5 · 1D", tw.text(rec))

    def test_plain_text_alert(self):
        code, rec = tw.accept("/s3cret/", "DXY пробил 105.3".encode(), "s3cret")
        self.assertEqual(code, 200)
        self.assertEqual(rec["msg"], "DXY пробил 105.3")
        self.assertIsNone(rec["ticker"])


class TestRecent(unittest.TestCase):
    def test_window_and_order(self):
        now = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jsonl"
            rows = [{"at": (now - timedelta(hours=h)).isoformat(), "msg": str(h)} for h in (30, 5, 1)]
            p.write_text("".join(json.dumps(r) + "\n" for r in rows))
            got = regime_mcp.tv_alerts(now, 24, p)
        self.assertEqual([r["msg"] for r in got], ["1", "5"])

    def test_no_file(self):
        self.assertEqual(regime_mcp.tv_alerts(datetime.now(timezone.utc), 24, Path("/nonexistent/x.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
