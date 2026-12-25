"""Тесты сверки дня и журнала отправленного — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_day_check.py -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import day_check as dc  # noqa: E402
import news_queue as nq  # noqa: E402

M = lambda hm, text, **kw: {"ts": f"2026-01-05T{hm}:10-05:00", "source": "rt_watch", "text": text, **kw}
TRADE = {"id": "a", "ticker": "XYZ", "kind": "stock", "qty": 10, "entry": {"ts": "2026-01-05T10:00-05:00", "price": 100, "spot": 100}}
MIN = [{"ts": "2026-01-05T10:30:00-05:00", "hl": {"XYZ": [105, 99]}}]


class Check(unittest.TestCase):
    def what(self, *ms, trades=(TRADE,)):
        return [x["what"] for x in dc.mismatches(ms, list(trades), MIN)]

    def test_extremum(self):
        self.assertEqual(self.what(M("10:31", "🎯 XYZ акции ×10: у ожидаемого хая дня 104.00 · 103.9 · P/L +39$", ticker="XYZ", kind="dayhigh")), ["extremum"])
        self.assertEqual(self.what(M("10:31", "🛡 XYZ: ожидаемый лой дня ≈99.50 (закрытие …)")), ["extremum"])
        self.assertEqual(self.what(M("10:31", "🛡 XYZ: ожидаемый хай дня ≈106.00 (закрытие …)")), [])

    def test_pnl_from_the_real_entry(self):
        text = "🛑 XYZ акции ×10: стоп 102 пройден · 102 · P/L {}$"
        self.assertEqual(self.what(M("11:00", text.format("-40"), ticker="XYZ", kind="stop")), ["pnl"])
        self.assertEqual(self.what(M("11:00", text.format("+20"), ticker="XYZ", kind="stop")), [])

    def test_window(self):
        self.assertEqual(self.what(M("15:30", "▶ XYZ: сигнал входа · 100", ticker="XYZ", kind="entry"), M("15:40", "⏰ XYZ", ticker="XYZ", kind="carry"),
                                   M("16:07", "📊 Пульс 16:07 ET"), M("16:55", "🌙 Итог 05.01")), ["window", "window"])

    def test_date(self):
        self.assertEqual(self.what(M("16:55", "🌙 Итог 05.01\nЗавтра, среда 06.01")), ["date"])

    def test_signals_between_entry_and_exit(self):
        ms = [M("09:59", "👀", ticker="XYZ", kind="zone"), M("10:00", "🎯 тейк", ticker="XYZ", kind="tp1"), M("10:05", "ответ", ticker="XYZ"),
              M("10:30", "🛑 стоп", ticker="XYZ", kind="stop"), M("10:31", "🛑", ticker="ABC", kind="stop")]
        self.assertEqual([x["at"] for x in dc.signals(TRADE, ms)], ["10:00", "10:30"])
        self.assertEqual([x["at"] for x in dc.signals({**TRADE, "exit": {"ts": "2026-01-05T10:20-05:00", "price": 1}}, ms)], ["10:00"])


class Sent(unittest.TestCase):
    def setUp(self):
        self.f = Path(tempfile.mkdtemp()) / "sent.jsonl"
        self.post = mock.Mock()
        for p in (mock.patch.object(nq, "SENT", self.f), mock.patch.object(nq.urllib.request, "urlopen", self.post),
                  mock.patch.dict("os.environ", {"TG_BOT_TOKEN": "t", "TG_CHAT_ID": "1"})):
            p.start()
            self.addCleanup(p.stop)

    def test_every_message_is_recorded_once(self):
        nq.send("🛑 стоп", source="rt_watch", ticker="XYZ", kind="stop")
        nq.send("\n\n".join(["x" * 3000] * 2), silent=True)
        rows = [json.loads(x) for x in self.f.read_text().splitlines()]
        self.assertEqual((self.post.call_count, len(rows), len(rows[1]["text"])), (3, 2, 6002))
        self.assertEqual((rows[0]["source"], rows[0]["ticker"], rows[0]["kind"], rows[0]["text"]), ("rt_watch", "XYZ", "stop", "🛑 стоп"))
        self.assertTrue(rows[1]["source"] and rows[0]["ts"])

    def test_journal_failure_does_not_stop_sending(self):
        with mock.patch.object(nq, "SENT", Path("/dev/null/x")):
            nq.send("текст")
        self.assertEqual(self.post.call_count, 1)

    def test_failed_message_is_not_recorded(self):
        self.post.side_effect = OSError
        with self.assertRaises(OSError):
            nq.send("текст")
        self.assertFalse(self.f.exists())


if __name__ == "__main__":
    unittest.main()
