"""Тесты паттернов внутри дня — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_patterns.py -v"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import patterns as p  # noqa: E402

DAY = date(2026, 12, 23)
PRIOR = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]


def frame(day, closes, vols=None, step=.05):
    i = pd.date_range(f"{day} 09:30", periods=len(closes), freq="5min", tz="America/New_York")
    o = [closes[0], *closes[:-1]]
    return pd.DataFrame({"Open": o, "High": [max(a, b) + step for a, b in zip(o, closes)], "Low": [min(a, b) - step for a, b in zip(o, closes)],
                         "Close": closes, "Volume": vols or [1000] * len(closes)}, index=i)


def prior(sw=2.0):
    """Семь дней по 78 свечей с размахом около sw% и закрытием 100."""
    return pd.concat([frame(d, [100 + sw * (k % 26) / 25 for k in range(77)] + [100]) for d in PRIOR])


# 0–5 на месте, 6–9 рост на 2%, 10–14 удержание, 15 — выход вверх, дальше держится
UP = [100.0] * 6 + [100.5, 101.0, 101.5, 102.0] + [101.8, 101.7, 101.8, 101.7, 101.8] + [102.4] + [102.5] * 60
DRY = [1000] * 6 + [3000] * 4 + [900] * 5 + [2500] + [1000] * 60
LOUD = [1000] * 6 + [3000] * 4 + [2900] * 5 + [2500] + [1000] * 60


def events(closes, vols, kind="вход"):
    x = pd.concat([prior(), frame(DAY, closes, vols)])
    return [e for e in p.scan(p.done_bars(x, DAY), *p.norms(x, DAY)) if e["kind"] == kind]


class Scan(unittest.TestCase):
    def test_flag_needs_drying_volume(self):
        got = {e["pattern"]: e for e in events(UP, DRY)}
        self.assertEqual((got["flag"]["i"], p.hhmm(got["flag"]["at"])), (15, "10:50 ET"))
        self.assertLess(got["flag"]["stop"], 101.7)
        self.assertNotIn("flag", [e["pattern"] for e in events(UP, LOUD)])

    def test_breakout_back_under_level_ends_once(self):
        fail = UP[:16] + [101.9] + [101.9] * 40
        ends = [e for e in events(fail, DRY[:16] + [1000] * 41, "конец") if e["pattern"] == "flag"]
        self.assertEqual([(e["i"], e["why"]) for e in ends], [(16, "вернулась под уровень пробоя")])
        self.assertLess(ends[0]["from_entry_pct"], 0)

    def test_scan_does_not_see_future(self):          # события до свечи k не меняются от того, что было после
        x = pd.concat([prior(), frame(DAY, UP, DRY)])
        g, nm = p.done_bars(x, DAY), p.norms(x, DAY)
        full = p.scan(g, *nm)
        for k in (10, 16, 30, 60):
            self.assertEqual(p.scan(g.iloc[:k], *nm), [e for e in full if e["i"] < k])


class Live(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.d, files = d, {k: d / k for k in ("WATCH", "STATE", "LOG", "RESULT")}
        mock.patch.multiple(p, HERE=d, **files).start()
        mock.patch.object(p.ts, "FILE", d / "ticker_state.json").start()
        self.addCleanup(mock.patch.stopall)

    def test_watch_from_svodka_text(self):
        t = ("ГЛАВНОЕ\nтихо\n\nКУДА СМОТРЕТЬ\nSPCX 152.8 (+1.64% до открытия, объём ×0.9 к норме) — SpaceX купит чипов Nvidia\n"
             "  уровней нет\nNVDA 135.59 (+0.49% до открытия, объём ×0.42 к норме) — та же сделка\n\nМОЯ СТРАТЕГИЯ\nMETA 700 (+1%) — нет")
        self.assertEqual(p.from_text(t), {"SPCX": "SpaceX купит чипов Nvidia", "NVDA": "та же сделка"})

    def test_names_from_themes(self):                               # 24.12: одна причина на несколько бумаг
        t = ("КУДА СМОТРЕТЬ\n• Редкие земли падают: перемирие США и Китая (Reuters)\n  MP 37.93 (−5.3%, объём ×1.4) · USAR 5.28 (−9.1%, объём ×0.7, не в списке)\n"
             "XIFR 10.71 (+94.7%, объём ×98) — покупка компании (Reuters)\n\nМОЯ СТРАТЕГИЯ\nMETA 700 (+1%) — нет")
        why = "Редкие земли падают: перемирие США и Китая (Reuters)"
        self.assertEqual(p.from_text(t), {"MP": why, "USAR": why, "XIFR": "покупка компании (Reuters)"})
        self.assertEqual(p.from_text("КУДА СМОТРЕТЬ\nСильных движений до открытия нет.\n\nМОЯ"), {})

    def test_one_message_per_ticker_no_repeats_and_nothing_stale(self):
        x, sent = pd.concat([prior(), frame(DAY, UP, DRY)]), []
        p.set_watch({"AAA": "сделка"}, DAY.isoformat())
        at = lambda h, m: datetime(2026, 12, 23, h, m, tzinfo=p.ET)
        go = lambda t: p.tick(t, lambda ts: {"AAA": x}, lambda s, silent=False, **k: sent.append((s, silent)))
        for m in (50, 55):
            go(at(10, m))
        self.assertEqual(len(sent), 1)                            # orb и flag на одной бумаге — одно сообщение
        self.assertIn("Почему в списке: сделка", sent[0][0])
        self.assertIn("не вход", sent[0][0])
        p.STATE.unlink()
        sent.clear()
        go(at(13, 0))                                             # сервис лежал — о старом входе не пишем
        self.assertEqual(sent, [])

    def test_no_entry_in_the_last_half_hour(self):
        import unittest.mock
        x, sent = pd.concat([prior(), frame(DAY, UP, DRY)]), []
        p.set_watch({"AAA": "сделка"}, DAY.isoformat())
        with unittest.mock.patch.object(p, "at_close", lambda hm, d: {"15:30": "10:50"}.get(hm, hm)):
            p.tick(datetime(2026, 12, 23, 10, 50, tzinfo=p.ET), lambda ts: {"AAA": x}, lambda s, silent=False, **k: sent.append(s))
        self.assertEqual(sent, [])

    def guard(self, **kw):
        """Повторы: XYZ под присмотром или в позиции; пробой в 10:15, слом в 10:25, под средней с 10:35. → [(вид, текст)]"""
        closes = [100.0] * 3 + [100.1] * 5 + [101.0, 101.2, 99.7, 99.6, 99.5] + [99.4] * 63
        self.x = pd.concat([prior(), frame(DAY, closes, [1000] * 8 + [2000] + [1000] * 67)])
        (self.d / "rt_watch.json").write_text(json.dumps(kw))
        sent = []

        def go(h, m):
            sent.clear()
            with mock.patch.object(p.day_profile, "inputs", side_effect=ValueError), mock.patch.object(p.day_profile, "MOVES", self.d / "moves"), \
                    mock.patch.object(p.ts, "FILE", self.d / "ticker_state.json"), mock.patch.object(p.news_queue, "SENT", self.d / "sent.jsonl"):
                p.tick(datetime(2026, 12, 23, h, m, 8, tzinfo=p.ET), lambda ts: {t: self.x for t in ts}, lambda s, silent=False, **k: sent.append((k.get("ticker"), k["kind"])))
            return list(sent)
        return go

    SEE = {"ticker": "XYZ", "lo": 90, "hi": 91, "break": 85, "set": "2026-12-22T20:00+00:00"}
    HOLD = {"ticker": "XYZ", "kind": "call", "stop": 90, "tps": [], "set": "2026-12-23T15:20+00:00"}

    def test_repeats_once_with_pause_and_survive_restart(self):
        go = self.guard(candidates=[self.SEE])
        self.assertEqual([go(10, m) for m in (10, 15, 20, 25, 30, 35, 40, 45)], [[], [("XYZ", "breakout")], [], [("XYZ", "broken")], [], [], [("XYZ", "loss")], []])
        st = json.loads(p.STATE.read_text())
        p.STATE.write_text(json.dumps({**st, "seen": []}))                # перезапуск без памяти о сказанном: пауза и возраст держат
        self.assertEqual((go(10, 45), go(11, 30)), ([], []))

    def test_list_only_ticker_keeps_the_old_rule(self):
        go = self.guard()
        p.set_watch({"XYZ": "сделка"}, DAY.isoformat())
        self.assertEqual([k for m in range(10, 50, 5) for _, k in go(10, m)], ["pattern", "pattern_end"])

    def test_switch_off_returns_old_rule(self):
        go = self.guard(candidates=[self.SEE], repeats=False)
        self.assertEqual([k for m in range(10, 50, 5) for _, k in go(10, m)], ["pattern", "pattern_end"])

    def test_old_candles_give_no_events(self):
        go = self.guard(candidates=[self.SEE])
        self.x = self.x[self.x.index < pd.Timestamp("2026-12-23 10:15", tz="America/New_York")]
        self.assertEqual(go(10, 26), [])                                  # последняя свеча закрылась в 10:15

    def test_last_half_hour_only_against_open_position(self):
        border = {"15:30": "10:20", "16:00": "10:40"}
        with mock.patch.object(p, "at_close", lambda hm, d: border.get(hm, hm)):
            go = self.guard(candidates=[self.SEE])
            self.assertEqual([k for m in (15, 25, 35) for _, k in go(10, m)], ["breakout"])
            p.STATE.unlink()
            go = self.guard(positions=[{**self.HOLD, "set": "2026-12-23T14:35+00:00"}])
            self.assertEqual([k for m in (15, 25, 35, 40, 45) for _, k in go(10, m)], ["breakout", "broken"])       # после закрытия тишина

    def test_guard_already_said_it(self):
        go = self.guard(positions=[self.HOLD])
        (self.d / "sent.jsonl").write_text(json.dumps({"ts": "2026-12-23T10:33:00-05:00", "ticker": "XYZ", "kind": "top", "text": "хай вероятен"}) + "\n")
        self.assertEqual([k for m in (30, 35, 40, 45) for _, k in go(10, m)], [])

    def test_group_replaces_single_losses(self):
        go = self.guard(candidates=[{**self.SEE, "ticker": t} for t in "ABCD"])
        got = [x for m in range(10, 50, 5) for x in go(10, m)]
        self.assertEqual([x for x in got if x[1] in ("group", "loss")], [(None, "group")])
        self.assertEqual(len([x for x in got if x[1] == "broken"]), 4)

    def test_settle_groups_and_is_idempotent(self):
        x, spy = pd.concat([prior(), frame(DAY, UP, DRY)]), pd.concat([prior(), frame(DAY, [500.0] * 76)])
        load = lambda ts: {"SPY": spy, "AAA": x, "BBB": x}
        p.settle(DAY, {"AAA": "сделка"}, ["AAA", "BBB", "SMH"], load)
        n = len(p.rows())
        p.settle(DAY, {"AAA": "сделка"}, ["AAA", "BBB"], load)
        self.assertEqual(len(p.rows()), n)
        self.assertEqual({(r["ticker"], r["group"]) for r in p.rows()}, {("AAA", "список"), ("BBB", "контроль")})
        r = next(r for r in p.rows() if r["pattern"] == "flag" and r["ticker"] == "AAA")
        self.assertAlmostEqual(r["close_pct"], (102.5 / 102.4 - 1) * 100, places=2)
        self.assertEqual(json.loads(p.RESULT.read_text())["names"][0]["day_pct"], 2.5)

    def test_report_mutes_losers_and_names_winners(self):
        row = lambda k, v, pat: {"day": f"2027-01-{k % 20 + 1:02d}", "group": "список", "pattern": pat, "close_pct": v + k % 3 * .1, "vs_spy": v + k % 3 * .1}
        log = [row(k, -.5, "orb") for k in range(30)] + [row(k, .8, "flag") for k in range(30)] + [row(1, 1, "gap")]
        self.assertIn("orb", p.muted(log))
        self.assertNotIn("flag", p.muted(log))
        t = p.report(log)
        self.assertIn("сообщения выключены", t)
        self.assertIn("работает", t)
        self.assertIn("рано судить: нужно 30, есть 1", t)


if __name__ == "__main__":
    unittest.main()
