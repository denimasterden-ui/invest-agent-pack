"""Тесты состояния бумаги — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_ticker_state.py -v"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import day_profile as dp  # noqa: E402
import ticker_state as ts  # noqa: E402

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=ts.ET)
at = lambda i: T0 + (i + 1) * ts.STEP                        # закрытие свечи i
OPEN = T0 - timedelta(hours=1)


def day(closes, vols=None):
    """Свечи без теней: хай и лой — открытие и закрытие."""
    o = [closes[0], *closes[:-1]]
    return [(T0 + i * ts.STEP, a, max(a, c), min(a, c), c, v) for i, (a, c, v) in enumerate(zip(o, closes, vols or [100] * len(closes)))]


NORM = {b[0].time(): 100 for b in day([1] * 78)}
kinds = lambda evs: [(e["kind"], e["i"]) for e in evs]
UP = [100.0] * 8


class Walk(unittest.TestCase):
    def test_breakout_needs_volume_and_break_comes_after(self):
        closes = UP + [101, 101.2, 99.8]
        self.assertEqual(kinds(ts.walk(day(closes, [100] * 8 + [120, 100, 100]), NORM)), [("breakout", 8), ("broken", 10)])
        self.assertEqual(ts.walk(day(closes, [100] * 8 + [119, 100, 100]), NORM), [])
        self.assertEqual(ts.walk(day(closes, [500] * 11), {}), [])                          # нормы нет — о пробое не судим
        self.assertEqual(kinds(ts.walk(day(closes, [100] * 11), NORM, 0)), [("breakout", 8), ("broken", 10)])      # для карточки: любой объём

    def test_average_needs_three_closes(self):
        two = UP + [101, 101, 101, 99, 99, 101, 101, 101]
        self.assertEqual([k for k, _ in kinds(ts.walk(day(two), {})) if k in ("loss", "reclaim")], [])
        three = UP + [101, 101, 101, 99, 99, 99, 99, 102, 102, 102]
        self.assertEqual(kinds(ts.walk(day(three), {})), [("loss", 13), ("reclaim", 17)])

    def test_does_not_see_future(self):
        x = day(UP + [101, 101, 101, 99, 99, 99, 99, 102, 102, 102, 103, 99], [100] * 18 + [300, 100])
        full = ts.walk(x, NORM)
        for k in range(6, len(x)):
            self.assertEqual(ts.walk(x[:k], NORM), [e for e in full if e["i"] < k])


class Told(unittest.TestCase):
    E = staticmethod(lambda kind, i: {"i": i, "at": at(i), "kind": kind, "level": 1})
    said = staticmethod(lambda raw, **kw: [(e["kind"], e["i"], e["said"]) for e in ts.told(raw, 40, kw.pop("since", OPEN), **kw)])

    def test_pause_delays_and_break_of_told_breakout_does_not_wait(self):
        E = self.E
        self.assertEqual(self.said([E("reclaim", 8), E("breakout", 9), E("broken", 13)]), [("reclaim", 8, 8), ("breakout", 9, 11), ("broken", 13, 13)])
        self.assertEqual(self.said([E("breakout", 9), E("broken", 10), E("loss", 11)]), [("breakout", 9, 9), ("broken", 10, 10), ("loss", 11, 13)])

    def test_nothing_about_what_ended_while_silent(self):
        E = self.E
        self.assertEqual(self.said([E("reclaim", 8), E("breakout", 9), E("broken", 10)]), [("reclaim", 8, 8)])      # о пробое не говорили — и о сломе нечего
        self.assertEqual(self.said([E("breakout", 8), E("loss", 9), E("reclaim", 10)]), [("breakout", 8, 8)])

    def test_only_since_watched_and_not_said_by_group(self):
        E = self.E
        self.assertEqual(self.said([E("breakout", 8), E("broken", 12), E("loss", 14)], since=at(9)), [("loss", 14, 14)])
        self.assertEqual(self.said([E("loss", 14), E("reclaim", 18)], skip={("loss", at(14))}), [("reclaim", 18, 18)])


class Group(unittest.TestCase):
    FALL, HOLD = UP + [101] * 4 + [99] * 14, UP + [101] * 18

    def go(self, fall, hold):
        return ts.group({**{f"F{i}": day(self.FALL) for i in range(fall)}, **{f"H{i}": day(self.HOLD) for i in range(hold)}})

    def test_two_thirds_of_at_least_four(self):
        g = self.go(4, 2)
        self.assertEqual([(x["at"], x["names"], x["of"]) for x in g], [(at(12), ["F0", "F1", "F2", "F3"], 6)])
        self.assertEqual(self.go(3, 2), [])                 # 3 из 5
        self.assertEqual(self.go(3, 0), [])                 # бумаг меньше четырёх

    def test_mood(self):
        m = ts.mood({**{f"F{i}": day(UP + [100, 99.9, 99.6]) for i in range(4)}, "H": day(UP + [100, 100, 100.1])}, day(UP + [100] * 3))
        self.assertEqual((m["fell_15m"], m["of"], m["median_15m_pct"], m["weak"], len(m["below_average"])), (4, 5, -.4, True, 4))
        self.assertIsNone(ts.mood({"A": day(UP)}))


class State(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(ts, "FILE", Path(tempfile.mkdtemp()) / "s.json")
        p.start()
        self.addCleanup(p.stop)
        self.bars = day(UP + [101, 101.2, 101.4], [100] * 8 + [180, 100, 100])
        self.s = ts.state(self.bars, NORM, 98.0, day([500.0] * 10 + [505.0]), 4.0)

    def test_record_and_same_average_everywhere(self):
        s = self.s
        self.assertEqual((s["price"], s["high"], s["low"], s["side"], s["closes"], s["vs_spy"]), (101.4, 101.4, 100.0, "выше", 3, .4))
        self.assertEqual(s["breakout"], {"level": 100.0, "at": "10:15", "rvol": 1.8, "alive": True, "broken_at": None})
        now = at(len(self.bars) - 1)
        rec = self.bars + [(now, 101.4, 150, 101.4, 150, 9999)]              # незакрытая свеча среднюю не двигает
        self.assertEqual(dp.profile(rec, 98.0, 4.0, now=now + timedelta(minutes=2))["vwap"], s["vwap"])

    def test_weak_volume_breakout_is_shown_with_its_volume(self):
        s = ts.state(day(UP + [101, 101.2, 99.8], [100] * 8 + [40, 100, 100]), NORM, 98.0)
        self.assertEqual(s["breakout"], {"level": 100.0, "at": "10:15", "rvol": .4, "alive": False, "broken_at": "10:25"})

    def view(self, now, price=None, watch=None):
        ts.FILE.write_text(json.dumps({"day": "2026-12-23", "group": None, "tickers": {"XYZ": self.s, "LST": self.s}}))
        q = {"XYZ": {"price": price, "t": now.timestamp()}} if price else {}
        return ts.read(watch or {"candidates": [{"ticker": "XYZ", "lo": 95, "hi": 98, "break": 90}, {"ticker": "NEW", "lo": 1, "hi": 2, "break": None}],
                                 "positions": [{"ticker": "POS", "kind": "stock", "stop": 9, "tps": []}]}, q, now)["tickers"]

    def test_order_live_price_and_age(self):
        now = datetime.fromisoformat(self.s["at"])
        r = self.view(now + timedelta(minutes=10), 102.9)
        self.assertEqual([(x["ticker"], x["role"]) for x in r], [("POS", "позиция"), ("XYZ", "присмотр"), ("NEW", "присмотр"), ("LST", "список")])
        self.assertEqual((r[1]["price"], r[1]["high"], r[1]["used"], r[1]["old"]), (102.9, 102.9, .7, False))
        self.assertIn("данных пока нет", ts.card(r[0]))
        self.assertTrue(self.view(now + timedelta(minutes=11), 102.9)[1]["old"])
        self.assertIn("⚠ данные старые: 23.12 10:25 ET", ts.card(self.view(now + timedelta(days=1))[1]))

    def test_texts_say_event_level_and_what_cancels(self):
        plan = {"role": "позиция", "kind": "call", "stop": 97.0, "targets": [104.0]}
        for kind in ts.NAMES:
            e = {"kind": kind, "at": at(8), "level": 100.0, "rvol": 1.8}
            for told_at in (at(8), at(11)):
                t = ts.event_text("XYZ", e, told_at, 101.0, plan)
                for want in ("XYZ 101", ts.NAMES[kind], "100", "Отменит:", "стоп 97 (-4.0%)", "не дало"):
                    self.assertIn(want, t)
                self.assertNotRegex(t.lower(), r"вход|покупай|▶")
                self.assertEqual("с 10:15" in t, told_at != at(8))


if __name__ == "__main__":
    unittest.main()
