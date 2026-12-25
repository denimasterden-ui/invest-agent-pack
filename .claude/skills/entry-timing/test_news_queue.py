"""Тесты очереди срочного — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_news_queue.py -v"""
import sys
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import news_queue as nq  # noqa: E402

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


def story(title, sources, seen="2026-12-02T10:00+00:00", **kw):
    return {"title": title, "keys": ["NVDA"], "sources": sources, "primary": False, "links": ["https://x"],
            "published": seen, "first_seen": seen, **kw}


BOARD = {"tickers": [{"ticker": "NVDA", "price": 156.8, "chg_pct": 2.8, "signal_label": "между", "base_label": "нет Base",
                      "p_iv15": None, "group": "ИИ", "news24": 9}]}


class Queue(unittest.TestCase):
    def test_pending_only_queued_fresh_unpublished_with_signs(self):
        hot = story("Huang grilled", ["a", "b", "c"], pushed="2026-12-02T10:30+00:00")
        old = story("Old", ["a", "b"], pushed="2026-11-30T10:00+00:00")
        quiet = story("Quiet", ["a", "b"])
        done = story("Done", ["a", "b"], pushed="2026-12-02T11:00+00:00")
        rows = nq.pending([hot, old, quiet, done], {nq.sid(done)}, BOARD, NOW)
        self.assertEqual([r["title"] for r in rows], ["Huang grilled"])
        self.assertEqual(rows[0]["signs"]["NVDA"]["signal_label"], "между")
        self.assertEqual(rows[0]["n"], 3)

    def test_digest_breadth_and_window(self):
        rows = nq.digest([story("Wide", ["a", "b", "c"]), story("Single", ["a"]),
                          story("Stale", ["a", "b"], seen="2026-11-30T10:00+00:00")], BOARD, NOW, 18)
        self.assertEqual([r["title"] for r in rows], ["Wide"])

    def test_released_data_must_be_in_pulse(self):
        import io
        now = datetime(2026, 12, 23, 14, 43, tzinfo=timezone.utc)
        text = "📊 Пульс 09:43 ET · 22:43 UTC+8\nБез изменений"
        clock = unittest.mock.Mock(wraps=datetime, now=lambda tz=None: now)
        with unittest.mock.patch.object(nq, "due_events", lambda n: ["PCE"]), unittest.mock.patch.object(nq, "datetime", clock):
            with unittest.mock.patch.object(sys, "stdin", io.StringIO(text)):
                self.assertEqual(nq.main(["publish", "--dry"]), 7)
            with unittest.mock.patch.object(sys, "stdin", io.StringIO(text + "\nДАННЫЕ\nPCE: 0.2%")):
                self.assertEqual(nq.main(["publish", "--dry"]), 0)

    def test_long_text_is_split_by_blocks_and_nothing_is_lost(self):
        text = "\n\n".join(f"БЛОК {k}\n" + "x" * 900 for k in range(6))
        got = nq.parts(text)
        self.assertEqual(len(got), 2)
        self.assertTrue(all(len(p) <= 4000 and p.startswith("БЛОК") for p in got))
        self.assertEqual("\n\n".join(got), text)
        self.assertEqual("".join(nq.parts("y" * 9000)), "y" * 9000)
        self.assertEqual(nq.parts("коротко"), ["коротко"])

    def publish(self, text, *args):
        import io
        sys.stdin = io.StringIO(text)
        return nq.main(["publish", "--dry", *args])

    def test_pending_gives_the_clock_for_the_header(self):
        import contextlib
        import io
        import json
        out, tmp = io.StringIO(), Path("/nonexistent")
        with unittest.mock.patch.multiple(nq, STORIES=tmp, PUBLISHED=tmp, BOARD=tmp, OUTBOX=tmp), contextlib.redirect_stdout(out):
            nq.main(["pending"])
        self.assertRegex(json.loads(out.getvalue())["now"], r"^\d\d:\d\d ET · \d\d:\d\d UTC\+8$")

    def test_wrong_weekday_is_refused(self):
        self.assertEqual(self.publish("🌙 Итог\nПятница 26.12.2026: событий нет"), 8)
        self.assertEqual(self.publish("🌙 Итог\nПонедельник 28.12.2026: событий нет"), 0)

    def test_retro_cannot_deny_a_signal_that_was_sent(self):
        got = [{"id": "a", "ticker": "XYZ", "signals": [{"at": "10:07", "kind": "tp1", "text": "🎯"}]}, {"id": "b", "ticker": "ABC", "signals": []}]
        with unittest.mock.patch.object(nq, "trade_signals", lambda now: got):
            self.assertEqual(self.publish("🔁 Ретро\n• XYZ: факт +10$ · сигнала на выход не было", "--tag", "retro"), 9)
            self.assertEqual(self.publish("🔁 Ретро\n• XYZ: вышел сам, сигналов не было", "--tag", "retro"), 9)
            self.assertEqual(self.publish("🔁 Ретро\n• XYZ: сигнал был в 10:07\n• ABC: сигнала не было", "--tag", "retro"), 0)

    def test_old_pulse_text_is_refused(self):
        now = datetime(2026, 12, 22, 21, 13, tzinfo=timezone.utc)      # 16:13 ET
        self.assertEqual(nq.stale_minutes("📊 Пульс 11:12 ET · 00:12 UTC+8\n…", now), 301)
        self.assertLessEqual(nq.stale_minutes("📊 Пульс 16:07 ET · 05:07 UTC+8", now), 20)
        self.assertEqual(nq.stale_minutes("🔁 Ретро дня 22.12", now), 0)

    def test_long_itog_is_refused(self):
        self.assertEqual(self.publish("🌙 Итог\n" + "а" * 3893, "--tag", "itog"), 0)
        self.assertEqual(self.publish("🌙 Итог\n" + "а" * 3894, "--tag", "itog"), 10)
        self.assertEqual(self.publish("🔁 Ретро\n" + "а" * 3893, "--tag", "retro"), 0)

    def test_publish_dry_needs_text(self):
        import io
        sys.stdin = io.StringIO("")
        with self.assertRaises(SystemExit):
            nq.main(["publish", "--ids", "x", "--dry"])
        sys.stdin = io.StringIO("Текст")
        self.assertEqual(nq.main(["publish", "--ids", "x", "--dry"]), 0)


    def test_outbox_listed_and_only_stale_flushed(self):
        import os
        import tempfile
        box = Path(tempfile.mkdtemp())
        old, fresh = box / "20261202T0937-1-regime.txt", box / "20261202T1007-1-regime.txt"
        old.write_text("✓ Режим рынка 09:37 ET — без смен")
        fresh.write_text("🔔 Режим рынка 10:07 ET — смены")
        os.utime(old, (0, NOW.timestamp() - 20 * 60))
        os.utime(fresh, (0, NOW.timestamp() - 5 * 60))
        with unittest.mock.patch.object(nq, "OUTBOX", box):
            self.assertEqual([x["file"] for x in nq.outbox_items()], [old.name, fresh.name])
            self.assertEqual(nq.stale_outbox(NOW, 15), [old])


    def test_slots_after_close_are_not_sent(self):
        """Слот 13:07 короткого дня читает Итог; запасным путём он не уходит, через 2 часа убирается."""
        import os
        import tempfile
        tmp, sent = Path(tempfile.mkdtemp()), []
        for name, age in (("20261224T1237-1-regime.txt", 90), ("20261224T1307-1-regime.txt", 60), ("20261223T1607-1-regime.txt", 125)):
            (tmp / name).write_text(name)
            os.utime(tmp / name, (0, datetime.now(timezone.utc).timestamp() - age * 60))
        with unittest.mock.patch.multiple(nq, OUTBOX=tmp, DELIVERIES=tmp / "d.jsonl", send=lambda t, *a, **k: sent.append(t), load_env=lambda: None):
            nq.main(["flush", "--older", "20"])
            nq.main(["flush", "--older", "20"])
        self.assertEqual((len(sent), "T1237" in sent[0], "T1307" in sent[0], "T1607" in sent[0]), (1, True, False, False))
        self.assertEqual([f.name for f in tmp.glob("*.txt")], ["20261224T1307-1-regime.txt"])

    def test_delivery_logged_claude_and_server(self):
        import io
        import os
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        box = tmp / "box"
        box.mkdir()
        (box / "a-1-regime.txt").write_text("x")
        (box / "b-1-regime.txt").write_text("y")
        os.utime(box / "b-1-regime.txt", (0, 0))
        with unittest.mock.patch.multiple(nq, OUTBOX=box, DELIVERIES=tmp / "d.jsonl", PUBLISHED=tmp / "p.json",
                                          STORIES=tmp / "s.json", BOARD=tmp / "b.json", send=lambda *a, **k: None,
                                          load_env=lambda: None):
            sys.stdin = io.StringIO("Пульс")
            nq.main(["publish", "--ids", "n1", "--outbox", "a-1-regime.txt"])
            nq.main(["flush", "--older", "15"])
            rows = [__import__("json").loads(r) for r in (tmp / "d.jsonl").read_text().splitlines()]
        self.assertEqual([(r["how"], r["outbox"]) for r in rows],
                         [("claude", ["a-1-regime.txt"]), ("server", ["b-1-regime.txt"])])


    def test_publish_refused_when_slot_already_taken(self):
        import io
        import tempfile
        box = Path(tempfile.mkdtemp())
        sent = []
        with unittest.mock.patch.multiple(nq, OUTBOX=box, send=lambda *a, **k: sent.append(a), load_env=lambda: None):
            sys.stdin = io.StringIO("Пульс")
            self.assertEqual(nq.main(["publish", "--ids", "", "--outbox", "x-1-regime.txt"]), 5)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
