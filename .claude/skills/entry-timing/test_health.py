"""Тесты здоровья контура — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_health.py -v"""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import health  # noqa: E402

SESSION = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)   # 12:00 ET, вторник


class Health(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for d in ("regime", "news", "here", "here/premarket", "log"):
            (self.tmp / d).mkdir()
        self.p = unittest.mock.patch.multiple(
            health, REGIME=self.tmp / "regime", NEWS=self.tmp / "news", HERE=self.tmp / "here",
            HEALTH=self.tmp / "regime/health.jsonl", PATTERNS=self.tmp / "regime/patterns_state.json", STATE=self.tmp / "regime/health_state.json",
            DELIVERIES=self.tmp / "news/deliveries.jsonl", STATUS=self.tmp / "regime/status.json",
            RUNS=self.tmp / "regime/runs.jsonl", POLL=self.tmp / "news/feedback.poll", LOGS=[self.tmp / "log" / n for n in ("a", "b", "c", "engine")],
            service_active=lambda name: True)
        self.p.start()
        self.addCleanup(self.p.stop)

    def touch(self, rel, text="x", at=SESSION):
        f = self.tmp / rel
        f.write_text(text)
        os.utime(f, (at.timestamp(), at.timestamp()))
        return f

    def healthy(self):
        self.touch("news/stories.json"), self.touch("here/board.json"), self.touch("log/engine"), self.touch("news/feedback.poll")
        self.touch("here/premarket/2026-12-15.json"), self.touch("here/premarket/2026-12-15.sent")
        self.touch("regime/history.jsonl", json.dumps({"ts": "2026-12-15T11:37-05:00"}) + "\n")
        health.DELIVERIES.write_text(json.dumps({"ts": "2026-12-15T16:43+00:00", "how": "claude", "outbox": ["s-1-regime.txt"]}) + "\n")
        t = SESSION.timestamp() - 20
        self.touch("here/rt_state.json", "{}"), self.touch("regime/patterns_state.json", "{}")
        self.touch("here/quotes.json", json.dumps({"quotes": {"DX-Y.NYB": {"t": t}, "SPY": {"t": t}}}))

    def test_patterns_silence_fails(self):
        self.healthy()
        self.touch("regime/patterns_state.json", "{}", at=SESSION - timedelta(minutes=20))
        self.assertEqual([c[0] for c in health.checks(SESSION, {})], ["паттерны"])

    def test_all_fresh_no_fails(self):
        self.healthy()
        self.assertEqual(health.checks(SESSION, {}), [])

    def test_engine_without_data_two_slots(self):
        """21.12: FRED 403 — движок отвечал с Confidence 0, health показывал ok."""
        self.healthy()
        card = lambda hm, c: json.dumps({"kind": "card", "key": f"slot:20261215T{hm}", "mvp": {"confidence": c}}) + "\n"
        cards = self.tmp / "regime/cards.jsonl"
        with unittest.mock.patch.object(health, "CARDS", cards):
            cards.write_text(card("1107", 100) + card("1137", 0))
            self.assertEqual(health.checks(SESSION, {}), [])                       # один слот — ещё не алерт
            cards.write_text(card("1107", 0) + card("1137", 0))
            self.assertIn("Confidence 0", dict(health.checks(SESSION, {}))["движок MVP"])

    def test_stale_regime_missing_svodka_and_traceback(self):
        self.healthy()
        self.touch("regime/history.jsonl", json.dumps({"ts": "2026-12-15T10:37-05:00"}) + "\n")
        (self.tmp / "here/premarket/2026-12-15.sent").unlink()
        log = self.touch("log/a", "ok\n")
        offsets = {}
        health.checks(SESSION, offsets)                        # первая проверка запоминает конец лога
        log.write_text("ok\nTraceback (most recent call last)\n")
        names = [n for n, _ in health.checks(SESSION, offsets)]
        self.assertEqual(names, ["светофор", "Сводка", "ошибки a"])

    def test_mvp_log_silent_outside_session_is_ok_stale_in_session_fails(self):
        # Ретро 17.12: движок пишет в лог только карточку слота (раз в 30 мин, в сессию) — утром и после закрытия молчит
        self.healthy()
        self.touch("log/engine", at=SESSION - timedelta(hours=15))
        morning = datetime(2026, 12, 15, 12, 9, tzinfo=timezone.utc)    # 07:09 ET
        self.assertNotIn("движок MVP", [n for n, _ in health.checks(morning, {})])
        self.touch("log/engine", at=SESSION - timedelta(minutes=35))    # слот пропущен один раз — ещё норма
        self.assertNotIn("движок MVP", [n for n, _ in health.checks(SESSION, {})])
        self.touch("log/engine", at=SESSION - timedelta(minutes=45))
        self.assertIn("движок MVP", [n for n, _ in health.checks(SESSION, {})])

    def test_weekend_silent(self):
        self.assertEqual(health.checks(datetime(2026, 12, 19, 17, tzinfo=timezone.utc), {}), [])

    def test_alert_once_a_day_per_check(self):
        sent = []
        nq = unittest.mock.MagicMock(send=sent.append)
        with unittest.mock.patch.dict(sys.modules, {"news_queue": nq}):
            health.check(SESSION)
            health.check(SESSION)
        self.assertEqual(len(sent), 1)
        self.assertIn("Сводка", sent[0])
        self.assertEqual(len(health.HEALTH.read_text().splitlines()), 2)

    def test_day_report_counts_pulse_and_svodka(self):
        self.touch("here/premarket/2026-12-15.sent", "fallback\n🌅 Сводка")
        rows = [{"ts": "2026-12-15T15:12+00:00", "how": "claude", "outbox": ["x-1-regime.txt"]},
                {"ts": "2026-12-15T15:58+00:00", "how": "server", "outbox": ["y-1-regime.txt"]},
                {"ts": "2026-12-15T23:00+00:00", "how": "claude", "outbox": []},
                {"ts": "2026-12-14T15:12+00:00", "how": "server", "outbox": ["z"]}]
        health.DELIVERIES.write_text("\n".join(json.dumps(r) for r in rows))
        r = health.day_report(datetime(2026, 12, 15).date())
        self.assertEqual(r["pulse"], {"claude": 1, "server": 1, "news_only": 1})
        self.assertEqual(r["svodka"], "запасная без Claude")


    def test_status_chain_marks_fail_warn_and_retro(self):
        self.healthy()
        self.touch("here/premarket/2026-12-15.sent", "fallback\n🌅 Сводка")
        (self.tmp / "log/engine").unlink()                      # движок молчит → fail
        rows = [{"ts": "2026-12-15T15:12+00:00", "how": "claude", "outbox": ["x-1-regime.txt"]},
                {"ts": "2026-12-15T16:43+00:00", "how": "server", "outbox": ["y-1-regime.txt"]},
                {"ts": "2026-12-15T10:10+00:00", "how": "claude", "outbox": [], "tag": "retro"}]
        health.DELIVERIES.write_text("\n".join(json.dumps(r) for r in rows))
        st = {r["stage"]: r for r in health.status(SESSION)["stages"]}
        self.assertEqual(st["Движок MVP"]["state"], "fail")
        self.assertEqual(st["Сводка"]["state"], "warn")
        self.assertEqual(st["Пульс"]["detail"], "сегодня без Claude 1 из 2")
        self.assertEqual(st["Пульс"]["last"], "2026-12-15T16:43+00:00")
        self.assertEqual(st["Ретро дня"]["state"], "ok")
        self.assertEqual(st["Новости · детектор"]["state"], "ok")


    def test_runner_failure_alerts_and_counts(self):
        self.healthy()
        runs = [{"ts": "2026-12-15T14:43+00:00", "task": "pulse", "rc": 0, "out_tokens": 900},
                {"ts": "2026-12-15T15:13+00:00", "task": "pulse", "rc": 1, "out_tokens": 0}]
        health.RUNS.write_text("\n".join(json.dumps(r) for r in runs))
        self.assertEqual(health.checks(SESSION, {}), [("Claude-раннер", "pulse 10:13 rc=1")])
        st = health.status(SESSION)
        self.assertEqual({r["stage"]: r["state"] for r in st["stages"]}["Claude-раннер"], "fail")
        self.assertEqual(st["today"]["runner"], {"pulse": {"ok": 1, "runs": 2, "out_tokens": 900}})


    def test_pulse_silence_over_40_min_fails(self):
        self.healthy()
        health.DELIVERIES.write_text(json.dumps({"ts": "2026-12-15T16:13+00:00", "how": "server", "outbox": ["s"]}) + "\n")
        self.assertEqual(health.checks(SESSION, {}), [("Пульс", "последняя доставка слота 47 мин назад (норма ≤40)")])
        health.DELIVERIES.write_text(json.dumps({"ts": "2026-12-15T16:13+00:00", "how": "claude", "outbox": [], "tag": "retro"}) + "\n")
        self.assertEqual(health.checks(SESSION, {})[0][1], "ни одной доставки слота за сегодня")
        st = {r["stage"]: r["state"] for r in health.status(SESSION)["stages"]}
        self.assertEqual(st["Пульс"], "fail")


    def test_no_pulse_is_expected_after_the_close(self):
        self.healthy()
        for day, last, ok in (("2026-12-15", "15:45", "16:39"), ("2026-12-24", "12:45", "13:39")):
            health.DELIVERIES.write_text(json.dumps({"ts": f"{day}T{last}-05:00", "how": "claude", "outbox": ["s"]}) + "\n")
            now = datetime.fromisoformat(f"{day}T{ok}-05:00").astimezone(timezone.utc)
            self.assertNotIn("Пульс", dict(health.checks(now, {})), day)
        lost = datetime(2026, 12, 15, 16, 9, tzinfo=health.ET).astimezone(timezone.utc)
        health.DELIVERIES.write_text(json.dumps({"ts": "2026-12-15T15:15-05:00", "how": "claude", "outbox": ["s"]}) + "\n")
        self.assertIn("Пульс", dict(health.checks(lost, {})))                    # последний слот сессии потерян — сбой

    def test_pulse_out_of_session_in_market_hours_is_quality_fail(self):
        self.healthy()
        health.RUNS.write_text(json.dumps({"ts": "2026-12-15T15:43+00:00", "task": "pulse", "rc": 0, "result": "вне сессии"}) + "\n"
                               + json.dumps({"ts": "2026-12-15T03:05+00:00", "task": "pulse", "rc": 0, "result": "вне сессии"}) + "\n")
        self.assertEqual(health.checks(SESSION, {}), [("качество Пульса", "Claude ответил «вне сессии» в часы рынка: 10:43")])
        st = {r["stage"]: r for r in health.status(SESSION)["stages"]}
        self.assertEqual((st["Пульс"]["state"], st["Пульс"]["detail"]), ("fail", "Claude ответил «вне сессии» в часы рынка: 10:43"))

    def test_tv_webhook_down_fails(self):
        self.healthy()
        with unittest.mock.patch.object(health, "service_active", return_value=False):
            self.assertIn("TV-вебхук", [n for n, _ in health.checks(SESSION, {})])


    def test_tv_quotes_stale_in_session_fails(self):
        self.healthy()
        self.touch("here/quotes.json", json.dumps({"quotes": {"DX-Y.NYB": {"t": SESSION.timestamp() - 600}, "SPY": {"t": SESSION.timestamp()}}}))
        self.assertEqual(health.checks(SESSION, {}), [("котировки TV", "нет свежей цены DX-Y.NYB >3 мин — сборщик invest-tv-quotes стоит?")])


    def test_rt_watch_stale_fails(self):
        self.healthy()
        self.touch("here/rt_state.json", "{}", at=SESSION - timedelta(minutes=5))
        self.assertEqual(health.checks(SESSION, {})[0][0], "охрана позиций")


    def test_board_drift_from_tv_fails_and_status_warns(self):
        self.healthy()
        t = SESSION.timestamp() - 20
        q = {"DX-Y.NYB": {"t": t}, "SPY": {"t": t}}
        q.update({f"T{i}": {"price": 100.0, "t": t} for i in range(6)})
        self.touch("here/quotes.json", json.dumps({"quotes": q}))
        self.touch("here/board.json", json.dumps({"tickers": [{"ticker": f"T{i}", "price": 90.0} for i in range(6)]}))
        (self.tmp / "log/b").write_text("ok\nHTTPError 503 feed AMZN\n")
        self.assertEqual(health.checks(SESSION, {"b": 10**6})[0][0], "цены табло")
        opening = datetime(2026, 12, 15, 14, 39, tzinfo=timezone.utc)   # 09:39 ET: на открытии не сверяем (Ретро 21.12)
        self.assertNotIn("цены табло", [n for n, _ in health.checks(opening, {})])
        st = {r["stage"]: r for r in health.status(SESSION)["stages"]}
        self.assertEqual(st["Табло"]["state"], "fail")
        self.assertEqual((st["Новости · детектор"]["state"], st["Охрана позиций (RT)"]["state"]), ("warn", "warn"))
        self.touch("here/rt_watch.json", json.dumps({"positions": [{"ticker": "XYZ"}]}))
        self.assertEqual({r["stage"]: r for r in health.status(SESSION)["stages"]}["Охрана позиций (RT)"]["state"], "ok")


if __name__ == "__main__":
    unittest.main()
