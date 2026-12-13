"""Тесты штаба (hq.py): python test_hq.py"""
import json
import unittest
from datetime import datetime
from pathlib import Path

import pandas as pd

import hq
from market_regime import ET

CFG = json.loads(hq.CONFIG.read_text())
NOW = datetime(2026, 12, 14, 16, 40, tzinfo=ET)   # после закрытия понедельника
EASY = "Финусловия ослабли (DXY · 10y · кривая VIX)"


def px(last, prev=None, n=60):
    """Серия закрытий: n−1 дней на prev, последний (14.12) — last."""
    prev = last if prev is None else prev
    idx = pd.date_range(end="2026-12-14", periods=n, freq="B", tz=ET)
    return pd.DataFrame({"Close": [prev] * (n - 1) + [last]}, index=idx)


def market(**over):
    base = {"HYG": px(76.1), "LQD": px(103.8), "SMH": px(427), "^NDX": px(26300), "^DJI": px(49000),
            "AVGO": px(340), "MRVL": px(149), "SHOP": px(150), "CBRS": px(105), "NE": px(39.5)}
    base.update(over)
    return base


def rows(fin="НЕЙТРАЛЬ", lock="ЗАМОК ОТКРЫТ, ждём пробоя", **lamps):
    rs = [{"track": "Финусловия", "name": "HYG · кредит", "status": "wait", "regime": fin},
          {"track": "Вход: лопаты", "name": EASY, "status": lamps.pop("easy", "on"), "regime": lock}]
    return rs + [{"track": "Гипотеза", "name": k.replace("_", " "), "status": v, "regime": ""} for k, v in lamps.items()]


def go(r=None, m=None, pos=(), state=None, now=NOW, closed=True):
    return hq.run(CFG, r or rows(), m or market(), list(pos), state or {}, now, closed)


class TestHQ(unittest.TestCase):
    def test_entry_on_close_above_trigger(self):
        r = go(m=market(AVGO=px(350.8)))
        self.assertEqual(r["budget"], "половина")
        self.assertTrue(any(c.startswith("ВХОД AVGO") and "акции или спред" in c for c in r["commands"]))

    def test_intraday_is_only_preliminary(self):
        r = go(m=market(AVGO=px(350.8, 340)), closed=False)   # вчера 340, сейчас 350.8 внутри дня
        self.assertFalse(any(c.startswith("ВХОД") for c in r["commands"]))
        self.assertTrue(any("AVGO" in p for p in r["prelim"]))

    def test_no_entry_when_lock_closed(self):
        r = go(r=rows(lock="ЖДЁМ"), m=market(AVGO=px(350.8)))
        self.assertFalse(any(c.startswith("ВХОД") for c in r["commands"]))

    def test_command_fires_once_per_episode(self):
        r1 = go(m=market(AVGO=px(350.8)))
        r2 = go(m=market(AVGO=px(351)), state=r1["state"])
        self.assertFalse(any(c.startswith("ВХОД AVGO") for c in r2["commands"]))

    def test_exit_on_fail_close(self):
        r = go(m=market(AVGO=px(315)), pos=[{"ticker": "AVGO", "strategy": "strong"}])
        self.assertTrue(any(c.startswith("ВЫХОД AVGO") and "слом" in c for c in r["commands"]))

    def test_exit_on_lock_closed_two_runs(self):
        p = [{"ticker": "AVGO", "strategy": "strong"}]
        r1 = go(r=rows(lock="ЖДЁМ"), m=market(AVGO=px(340)), pos=p)
        self.assertFalse(any(c.startswith("ВЫХОД") for c in r1["commands"]))
        r2 = go(r=rows(lock="ЖДЁМ"), m=market(AVGO=px(340)), pos=p, state=r1["state"])
        self.assertTrue(any("замок закрыт 2 прогона" in c for c in r2["commands"]))

    def test_exit_on_hypothesis_cancelled_and_zero_budget(self):
        r = go(m=market(HYG=px(75.2), AVGO=px(340)), pos=[{"ticker": "AVGO", "strategy": "strong"}])
        self.assertEqual(r["budget"], "ноль")
        c = next(c for c in r["commands"] if c.startswith("ВЫХОД AVGO"))
        self.assertIn("«Аналог 2018» отменена", c)
        self.assertIn("бюджет риска ноль", c)

    def test_time_stop(self):
        r = go(m=market(AVGO=px(340)), pos=[{"ticker": "AVGO", "strategy": "strong", "expiry": "2026-12-24"}])
        self.assertTrue(any("срок" in c for c in r["commands"]))

    def test_recalc_after_event_once(self):
        r1 = go(now=datetime(2026, 12, 14, 16, 40, tzinfo=ET))
        self.assertTrue(any(c.startswith("ПЕРЕСЧЁТ · ORCL") for c in r1["commands"]))
        r2 = go(state=r1["state"], now=datetime(2026, 12, 15, 9, 40, tzinfo=ET))
        self.assertFalse(any("ORCL" in c for c in r2["commands"]))

    def test_route_leader_and_change(self):
        r1 = go()   # финусловия on, SMH ниже 20д → A 1/5; B: NDX 26300 не < 26000, финусловия on → 1/3
        self.assertIn(r1["leaders"]["Маршрут 14–18.12"], ("A", "B"))
        weak = market(**{"^NDX": px(25900, 26300), "SMH": px(410, 427)})
        r2 = go(r=rows(easy="wait"), m=weak, state=r1["state"])
        self.assertEqual(r2["leaders"]["Маршрут 14–18.12"], "B")
        self.assertEqual(r2["hyps"]["B"]["status"], "подтверждена")

    def test_route_c_on_credit_break(self):
        m = market(HYG=px(75.2), LQD=px(103.8), **{"^DJI": px(47900), "^NDX": px(25500)})
        r = go(r=rows(easy="off"), m=m)
        self.assertEqual(r["hyps"]["C"]["status"], "подтверждена")
        self.assertEqual(r["leaders"]["Маршрут 14–18.12"], "C")

    def test_board_text(self):
        r = go(m=market(AVGO=px(350.8)))
        t = hq.board(r, NOW)
        self.assertIn("бюджет: половина", t)
        self.assertIn("▶ ВХОД AVGO", t)
        self.assertIn("Аналог 2018 · 55%", t)


if __name__ == "__main__":
    unittest.main()
