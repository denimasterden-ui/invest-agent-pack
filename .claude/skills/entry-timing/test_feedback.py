"""Тесты обратной связи из Telegram — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_feedback.py -v"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import feedback as fb  # noqa: E402

UPS = [{"update_id": 1, "message": {"message_id": 10, "date": 1765811460, "chat": {"id": 42}, "text": "взял AVGO 365C 31.12 ×10 по 12.60"}},
       {"update_id": 2, "message": {"message_id": 11, "date": 1765811520, "chat": {"id": 99}, "text": "чужой чат"}},
       {"update_id": 3, "message": {"message_id": 12, "date": 1765811580, "chat": {"id": 42}, "text": "пульс опоздал",
                                    "reply_to_message": {"text": "📊 Пульс 10:12 ET · 22:12 +07 …"}}},
       {"update_id": 4, "message": {"message_id": 13, "date": 1765811600, "chat": {"id": 42}, "sticker": {}}}]


class Feedback(unittest.TestCase):
    def test_keep_only_own_chat_text_with_reply_context(self):
        got = fb.keep(UPS, "42")
        self.assertEqual([g["id"] for g in got], [10, 12])
        self.assertEqual(got[1]["reply_to"], "📊 Пульс 10:12 ET · 22:12 +07 …")
        self.assertNotIn("reply_to", got[0])


class Trades(unittest.TestCase):
    def test_entry_then_exit_closes_last_open_trade(self):
        import tempfile
        from unittest import mock
        f = Path(tempfile.mkdtemp()) / "trades.jsonl"
        with mock.patch.object(fb, "TRADES", f):
            fb.journal_trade({"id": "a", "ticker": "XYZ", "entry": {"price": 1}})
            fb.journal_trade({"ticker": "XYZ", "exit": {"ts": "t", "price": 2}})
            fb.journal_trade({"ticker": "ABC", "exit": {"ts": "t", "price": 2}})     # нет открытой — пропуск
        rows = [json.loads(x) for x in f.read_text().splitlines()]
        self.assertEqual((len(rows), rows[0]["exit"]["price"]), (1, 2))

    def test_parts_then_full_exit(self):
        import tempfile
        from unittest import mock
        f = Path(tempfile.mkdtemp()) / "trades.jsonl"
        part = [{"ts": "t1", "qty": 3, "price": 4.4}]
        with mock.patch.object(fb, "TRADES", f):
            fb.journal_trade({"id": "a", "ticker": "XYZ", "qty": 5, "entry": {"price": 3}})
            fb.journal_trade({"ticker": "XYZ", "exits": part})
            row = json.loads(f.read_text())
            self.assertEqual((row["exits"], row["qty"], "exit" in row), (part, 5, False))
            fb.journal_trade({"ticker": "XYZ", "exits": part + [{"ts": "t2", "qty": 2, "price": 2.4}], "exit": {"ts": "t2", "price": 3.6}})
        row = json.loads(f.read_text())
        self.assertEqual((row["exit"]["price"], len(row["exits"])), (3.6, 2))


class OneDoor(unittest.TestCase):
    """Телеграм и чат торговли: один разбор, одинаковый ответ и журнал."""
    def setUp(self):
        import tempfile
        from unittest import mock
        import hq
        import rt_watch as rw
        self.tmp = Path(tempfile.mkdtemp())
        q = self.tmp / "quotes.json"
        q.write_text(json.dumps({"quotes": {"XYZ": {"price": 100.0}}}))
        for m, kw in ((fb, {"TRADES": self.tmp / "trades.jsonl", "FEEDBACK": self.tmp / "f.jsonl", "OFFSET": self.tmp / "f.offset", "DONE": self.tmp / "f.done",
                            "POLL": self.tmp / "f.poll", "LOCK": self.tmp / "f.lock"}),
                      (rw, {"WATCH": self.tmp / "w.json", "QUOTES": q, "JOURNAL": self.tmp / "j.jsonl", "STATE": self.tmp / "s.json"}),
                      (hq, {"answer": lambda text: "✓ принято" if text == "да mu-fq1" else None})):
            p = mock.patch.multiple(m, **kw)
            p.start()
            self.addCleanup(p.stop)

    def cmd(self, text):
        import contextlib
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(text)), contextlib.redirect_stdout(out):
            code = fb.main(["cmd"])
        return code, out.getvalue().strip()

    def telegram(self, text):
        from unittest import mock
        import news_queue
        sent, ups = [], [{"update_id": 1, "message": {"message_id": 1, "date": 1, "chat": {"id": 42}, "text": text}}]
        with mock.patch.object(fb, "api", lambda *a, **k: ups), mock.patch.dict("os.environ", {"TG_CHAT_ID": "42"}), \
                mock.patch.object(news_queue, "send", lambda t, **k: sent.append(t)), mock.patch.object(news_queue, "load_env"):
            fb.main(["poll"])
        return sent

    def test_same_reply_and_journal_both_ways(self):
        strip = lambda: [{k: v for k, v in json.loads(x).items() if k not in ("entry", "exit")} for x in fb.TRADES.read_text().splitlines()]
        day = ["взял XYZ x10 @100 стоп 97 тейк 104", "стоп XYZ 98", "закрыл XYZ 4 @102", "закрыл XYZ @103", "смотрю XYZ зона 95-98 слом 90",
               "охрана", "снять XYZ", "да mu-fq1"]
        chat = [self.cmd(x)[1] for x in day]
        first = strip()
        fb.TRADES.unlink()
        self.assertEqual([self.telegram(x)[0] for x in day], chat)
        self.assertEqual([[(e["qty"], e["price"]) for e in t["exits"]] for t in strip()], [[(4, 102.0), (6, 103.0)]])
        self.assertEqual(len(first), len(strip()))
        self.assertTrue(all(x[0] in "🛡✅👀П✓" for x in chat), chat)

    def test_state_question_is_same_both_ways_and_changes_nothing(self):
        import rt_watch as rw
        self.cmd("взял XYZ x10 @100 стоп 97 тейк 104")
        before = (rw.WATCH.read_bytes(), fb.TRADES.read_bytes())
        for q in ("что по бумагам", "что по XYZ"):
            code, out = self.cmd(q)
            self.assertEqual(code, 0)
            self.assertIn("XYZ", out)
            self.assertEqual(self.telegram(q)[0], out)
        self.assertEqual((rw.WATCH.read_bytes(), fb.TRADES.read_bytes()), before)

    def test_not_a_command_or_two_lines(self):
        code, out = self.cmd("думаю взять xyz")
        self.assertEqual((code, "смотрю XYZ" in out, "стоп XYZ" in out), (2, True, True))
        self.assertEqual(self.cmd("снять XYZ\nснять ABC")[0], 2)
        self.assertEqual(self.cmd("")[0], 2)

    def test_special_characters_stay_text(self):
        for x in ("снять XYZ; touch pwned", "снять $(touch pwned)", "снять `id`", "взял XYZ' \"x\" | cat", "снять XYZ && id"):
            self.assertEqual(self.cmd(x)[0], 2, x)
        self.assertFalse(fb.TRADES.exists())


if __name__ == "__main__":
    unittest.main()
