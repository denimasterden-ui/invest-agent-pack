"""Тесты охраны в реальном времени — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_rt_watch.py -v"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import rt_watch as rw  # noqa: E402

NOW = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)      # 10:00 ET
Q = lambda **px: {t: {"price": p, "t": NOW.timestamp() - 5} for t, p in px.items()}


class Commands(unittest.TestCase):
    def setUp(self):
        self.w = Path(tempfile.mkdtemp()) / "rt_watch.json"
        self.h = lambda text, q=None: rw.handle(text, NOW, q if q is not None else Q(XYZ=100.0), self.w)

    def test_take_option_sets_position_and_trade(self):
        reply, trade = self.h("взял XYZ 105C 16.01 x2 @3.20 стоп 97 тейк 104,108 перенос нет")
        self.assertIn("🛡 На охране XYZ 105C 16.01 ×2 @3.2 · бумага 100", reply)
        p = json.loads(self.w.read_text())["positions"][0]
        self.assertEqual((p["kind"], p["strike"], p["expiry"], p["tps"], p["no_carry"], p["spot"]),
                         ("call", 105.0, "2026-01-16", [104.0, 108.0], True, 100.0))
        self.assertEqual((trade["ticker"], trade["entry"]["price"], trade["expiry"]), ("XYZ", 3.2, "2026-01-16"))

    def test_take_rejects_stop_on_wrong_side_and_unknown_ticker(self):
        self.assertTrue(self.h("взял XYZ x10 @100 стоп 101")[0].startswith("✗"))
        self.assertTrue(self.h("взял XYZ 95P 16.01 x1 @2 стоп 98")[0].startswith("✗"))     # пут: стоп выше цены
        self.assertTrue(self.h("взял ABC x10 @5 стоп 4")[0].startswith("✗ ABC: нет котировки"))
        self.assertFalse(self.w.exists())

    def test_see_close_drop_and_free_text(self):
        self.assertIn("👀 Присмотр XYZ: зона 95–98, слом 90", self.h("смотрю XYZ зона 95-98 слом 90")[0])
        self.assertEqual(self.h("снять XYZ")[0], "Присмотр XYZ снят")
        self.h("взял XYZ x10 @100 стоп 97")
        reply, ex = self.h("закрыл XYZ @102")
        self.assertEqual(reply, "✅ Снял с охраны XYZ · P/L +20$")
        self.assertEqual(ex["exit"]["price"], 102.0)
        self.assertIsNone(self.h("думаю закрыть xyz до отчёта"))
        self.assertIn("👀 Присмотр BTC-USD", self.h("смотрю btc-usd зона 40000-41000", Q(**{"BTC-USD": 42000.0}))[0])


class Signals(unittest.TestCase):
    def test_candidate_zone_then_bounce_entry_once(self):
        w = {"positions": [], "candidates": [{"ticker": "XYZ", "lo": 95, "hi": 98, "break": 90}]}
        st = {}
        self.assertEqual(rw.evaluate(w, Q(XYZ=99.0), st, NOW), [])
        self.assertEqual([k for k, _ in rw.evaluate(w, Q(XYZ=97.0), st, NOW)], ["XYZ:zone"])
        self.assertEqual(rw.evaluate(w, Q(XYZ=96.0), st, NOW), [])                      # новый лой, без повтора
        sig = rw.evaluate(w, Q(XYZ=96.6), st, NOW)
        self.assertEqual(sig[0][0], "XYZ:entry")
        self.assertIn("отскок от лоя 96", sig[0][1])
        self.assertEqual(rw.evaluate(w, Q(XYZ=96.7), st, NOW), [])
        self.assertEqual([k for k, _ in rw.evaluate(w, Q(XYZ=89.0), st, NOW)], ["XYZ:break"])

    def test_position_near_stop_tp_carry_and_stale_quote(self):
        p = {"ticker": "XYZ", "kind": "stock", "qty": 10, "price": 100, "spot": 100, "stop": 97, "tps": [104],
             "no_carry": True, "set": "2026-01-05T14:35+00:00"}
        w, st = {"positions": [p], "candidates": []}, {}
        self.assertEqual(rw.evaluate(w, Q(XYZ=97.2), st, NOW)[0][0], "XYZ:near")
        stop = rw.evaluate(w, Q(XYZ=96.9), st, NOW)
        self.assertEqual((stop[0][0], "P/L -31$" in stop[0][1]), ("XYZ:stop", True))
        self.assertEqual(rw.evaluate(w, Q(XYZ=104.5), st, NOW)[0][0], "XYZ:tp1")
        late = datetime(2026, 1, 5, 20, 31, tzinfo=timezone.utc)                    # 15:31 ET
        self.assertEqual([k for k, _ in rw.evaluate(w, {"XYZ": {"price": 103, "t": late.timestamp()}}, st, late)], ["XYZ:carry"])
        old = {"XYZ": {"price": 90, "t": NOW.timestamp() - 600}}
        self.assertEqual(rw.evaluate({"positions": [dict(p, ticker="XYZ")], "candidates": []}, old, {}, NOW), [])

    def test_option_pnl_estimate_sign(self):
        p = {"ticker": "XYZ", "kind": "call", "qty": 1, "price": 3.2, "spot": 100, "strike": 105, "expiry": "2026-01-16",
             "stop": 97, "tps": [104], "set": "2026-01-05T14:35+00:00"}
        self.assertGreater(rw.option_pnl(p, 104, NOW), 0)
        self.assertLess(rw.option_pnl(p, 97, NOW), 0)


if __name__ == "__main__":
    unittest.main()
