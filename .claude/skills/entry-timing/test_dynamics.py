"""Тесты динамики режима — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_dynamics.py -v"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import dynamics as d  # noqa: E402

W = "Ф2·2000 · RSP сильнее SPY (10 дн.)"


def slot(ts, label="Growth Scare", spx=7000, vix=20, wide=0.0, rows=None, k=2, yes=("a", "b"), status=None, **kw):
    return {"ts": ts, "regimes": {"Финусловия": "НЕЙТРАЛЬ"}, "entry": "ЖДЁМ", "lamps": {"S&P 500": spx, "VIX": vix, W: wide},
            "oas_day": None, "hyps": {"P": {"k": k, "n": 4, "status": status or f"{k}/4", "yes": list(yes)}},
            "leaders": {"г": "P"}, "commands": [], "label": label,
            "rows": rows or {x: [1, 10, ["VIX"]] for x in d.ROWS}, **kw}


class Dynamics(unittest.TestCase):
    def test_label_changes_only_after_three_slots(self):
        seq = list("AAABABBBBA")
        self.assertEqual([x for _, x in d.confirmed(list(enumerate(seq)))], ["A", "B"])

    def test_noise_is_not_an_arrow_and_direction_knows_what_is_good(self):
        spx, vix = d.METRICS[0], d.METRICS[1]
        self.assertEqual(d.move(spx, 7000, 7010, False), ("=", 0))
        self.assertEqual(d.move(spx, 7000, 7140, False)[1], 1)
        self.assertEqual(d.move(vix, 20, 25, False)[1], -1)

    def test_back_takes_last_slot_of_nth_session_and_none_when_short(self):
        s = [slot("2026-12-17T09:37"), slot("2026-12-17T16:37"), slot("2026-12-18T09:37")]
        self.assertEqual((d.back(s, 1), d.back(s, 5)), (1, None))

    def test_scenario_shows_direction_and_which_condition_moved(self):
        s = [slot("2026-12-17T16:37"), slot("2026-12-18T09:37", k=3, yes=("a", "b", "c (с дивидендом 75.08)"))]
        txt = "\n".join(d.compare(s, [("день", 0), ("неделю", None)]))
        self.assertIn("P ← лидер ↑ 3/4 (75%) · было: день 2/4 · добавилось: c", txt)
        self.assertNotIn("дивидендом", txt)

    def test_breadth_answers_is_growth_widening(self):
        s = [slot("2026-12-14T16:37"), slot("2026-12-21T16:37", spx=7300, wide=-3.0)]
        self.assertIn("сужается", d.breadth(s, 0))
        s[-1]["lamps"][W] = 3.0
        self.assertIn("расширяется", d.breadth(s, 0))

    def test_engine_without_data_keeps_last_confirmed_regime(self):
        s = [slot(f"2026-12-18T1{i}:07") for i in range(3)] + [slot("2026-12-18T13:07", label=None)]
        self.assertIn("испуг за рост", d.regime_line(s))
        self.assertIn("без данных", d.regime_line(s))

    def test_cancelled_both_then_and_now_is_hidden(self):
        s = [slot("2026-12-17T16:37", status="отменена"), slot("2026-12-18T09:37", status="отменена")]
        self.assertNotIn("Сценарии штаба", "\n".join(d.compare(s, [("день", 0)])))

    def test_full_view_three_times_a_day_and_short_fits(self):
        self.assertEqual([d.full_slot(f"2026-12-22T{x}") for x in ("09:37", "10:07", "12:37", "13:07", "16:07", "16:37")],
                         [True, False, True, False, True, False])
        self.assertTrue(d.full_slot("2026-12-24T13:07"))          # короткий день
        s = [slot("2026-12-17T16:37"), slot("2026-12-18T10:07", k=3)]
        txt = d.block(s, {})
        self.assertIn("P 3/4 ↑ ← лидер", txt)
        self.assertLess(len(txt), 900)

    def test_card_has_horizon_missing_and_calm_scale(self):
        cfg = {"hypotheses": [{"id": "P", "name": "Пила", "until": "2027-01-09", "for": [{"label": x} for x in "abcd"]}]}
        s = [slot("2026-12-17T16:37", vix=26), slot("2026-12-18T16:37", vix=17, k=3, yes=("a", "b", "c (с дивидендом 75.08)"))]
        c = d.card(s, cfg)
        self.assertEqual((c["calm_scale"]["now"], c["calm_scale"]["день назад"]), (90, 41))
        self.assertEqual(c["metrics"][1]["за день"], "-9.0, лучше")
        x = c["scenarios"][0]
        self.assertEqual((x["met"], x["was"], x["missing"], x["until"]), ("3/4", {"день назад": "2/4"}, ["d"], "2027-01-09"))

    def test_ask_parses_only_own_command(self):
        with mock.patch.object(d, "load", return_value=[]), mock.patch.object(d, "since", side_effect=lambda s, n, c: n):
            self.assertEqual([d.ask(x) for x in ("что изменилось", "Что изменилось за 3 дня?", "что изменилось за неделю",
                                                 "что изменилось в AVGO", "охрана")], [2, 3, 5, None, None])


if __name__ == "__main__":
    unittest.main()
