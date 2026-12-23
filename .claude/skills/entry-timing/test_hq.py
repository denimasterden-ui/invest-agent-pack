"""Тесты штаба (hq.py): python test_hq.py"""
import json
import shutil
import tempfile
import unittest
import unittest.mock
from datetime import date, datetime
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
            "AVGO": px(340), "MRVL": px(149), "SHOP": px(150), "CBRS": px(105), "NE": px(39.5),
            "^GSPC": px(7300), "^TNX": px(4.98), "DX-Y.NYB": px(106.4), "JPY=X": px(161.7), "BIZD": px(11.87)}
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

    def test_no_entry_when_live_price_fell_below_trigger(self):
        class Day(datetime):
            @classmethod
            def now(cls, tz=None):
                return NOW
        with unittest.mock.patch.object(hq, "datetime", Day):
            r = go(m=market(AVGO=px(340, 350.8)), closed=False)   # вчера 350.8 выше 346.1, сейчас 340
            old = go(m=market(AVGO=px(340, 350.8)), closed=False, state={"active": ["ВХОД|AVGO"]})
        self.assertFalse(any(c.startswith("ВХОД AVGO") for c in r["commands"]))
        self.assertTrue(any("AVGO" in p and "входа нет" in p for p in r["prelim"]))
        self.assertIn("ВХОД|AVGO", old["state"]["active"])       # вернётся — команда не повторится

    def test_intraday_is_only_preliminary(self):
        class Day(datetime):                                   # «сегодня» = 14.12, а не дата запуска тестов
            @classmethod
            def now(cls, tz=None):
                return NOW
        with unittest.mock.patch.object(hq, "datetime", Day):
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


ORCL_RPO = "Доход ИИ · ORCL · RPO вне OpenAI"
ORCL_CAPEX = "Ф2·гайд · ORCL"


def orcl_draft(**over):
    d = {"event": "orcl-fq2", "lamp": ORCL_RPO, "status": "wave",
         "facts": "RPO $700B (+5% к/к), прирост вне OpenAI $30B; OCI +130% (было +121%)",
         "verdict": "FQ2 FY27: RPO $700B, рост к/к вне OpenAI · след.: ~март FQ3",
         "news": {"date": "2026-12-14", "text": "FQ2: RPO $700B, OCI +130%", "tone": "+",
                  "source": "https://investor.oracle.com/x"}}
    d.update(over)
    return d


class TestDrafts(unittest.TestCase):
    """Черновики вердиктов по лампам после событий штаба."""
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for f in ("ai_revenue.json", "capex_signals.json"):
            shutil.copy(hq.HERE / f, self.dir / f)
        # карточки ORCL — в состоянии «до события» (живые файлы уже несут вердикт FQ2)
        for f, key, field, name in (("ai_revenue.json", "items", "name", "ORCL · RPO вне OpenAI"),
                                    ("capex_signals.json", "companies", "ticker", "ORCL")):
            d = json.loads((self.dir / f).read_text())
            next(c for c in d[key] if c[field] == name)["status"] = "wait"
            (self.dir / f).write_text(json.dumps(d, ensure_ascii=False))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_every_event_card_resolves(self):
        cards = [c for e in CFG["events"] for c in e.get("cards", [])]
        self.assertIn(ORCL_RPO, cards)
        for c in cards:
            hq.find_card(c, hq.HERE)   # не нашлась — KeyError

    def test_due_after_event_until_drafted(self):
        self.assertEqual(hq.due(CFG, {}, datetime(2026, 12, 14, 16, 20, tzinfo=ET), self.dir), [])
        due = hq.due(CFG, {}, NOW, self.dir)
        self.assertEqual([e["event"] for e in due], ["orcl-fq2"])
        rpo = next(c for c in due[0]["cards"] if c["lamp"] == ORCL_RPO)
        self.assertIn("RPO растёт к/к", rpo["what"])
        self.assertEqual(rpo["status"], "wait")
        drafts = {}
        hq.add_drafts(drafts, [orcl_draft()], NOW, self.dir)
        left = hq.due(CFG, drafts, NOW, self.dir)
        self.assertEqual([c["lamp"] for e in left for c in e["cards"]], [ORCL_CAPEX])

    def test_draft_rejects_foreign_status_unknown_card_and_no_source(self):
        for bad in (orcl_draft(status="hold"), orcl_draft(lamp="Доход ИИ · нет такой"),
                    orcl_draft(news={"date": "2026-12-14", "text": "x", "tone": "+", "source": ""})):
            with self.assertRaises((ValueError, KeyError)):
                hq.add_drafts({}, [bad], NOW, self.dir)

    def test_answer_from_telegram_applies_or_rejects(self):
        p = self.dir / "drafts.json"
        drafts = {}
        hq.add_drafts(drafts, [orcl_draft(), orcl_draft(lamp=ORCL_CAPEX, status="hold", verdict="капекс держат")], NOW, self.dir)
        p.write_text(json.dumps(drafts))
        go = lambda t: hq.answer(t, NOW, self.dir, p)
        self.assertEqual([go(x) for x in ("да, посмотри AVGO", "да", "нет xyz-1", "охрана")], [None] * 4)
        self.assertTrue(go("нет orcl-fq2 гайд").startswith("✗"))
        self.assertTrue(go("Да orcl-fq2").startswith("✓ " + ORCL_RPO))
        self.assertIn("нечего решать", go("да orcl-fq2"))
        saved = json.loads(p.read_text())
        self.assertIsNone(saved["orcl-fq2|" + ORCL_CAPEX]["applied"])       # отклонённый не применился вместе с остальными

    def test_waiting_only_older_than_day(self):
        drafts = {}
        hq.add_drafts(drafts, [orcl_draft()], NOW, self.dir)
        self.assertEqual(hq.waiting(drafts, NOW.replace(hour=20)), [])
        self.assertEqual(hq.waiting(drafts, NOW.replace(day=16))[0]["hours"], 48)

    def test_apply_moves_draft_into_card(self):
        drafts = {}
        hq.add_drafts(drafts, [orcl_draft(), orcl_draft(lamp=ORCL_CAPEX, status="hold", verdict="капекс держат")],
                      NOW, self.dir)
        before = json.loads((self.dir / "ai_revenue.json").read_text())
        done = hq.apply(drafts, "orcl-fq2", ORCL_RPO, date(2026, 12, 15), self.dir)
        self.assertEqual(done, [f"orcl-fq2|{ORCL_RPO}"])
        after = json.loads((self.dir / "ai_revenue.json").read_text())
        card = next(i for i in after["items"] if i["name"] == "ORCL · RPO вне OpenAI")
        self.assertEqual(card["status"], "wave")
        self.assertTrue(card["verdict"].startswith("FQ2 FY27"))
        self.assertEqual(card["news"][-1]["source"], "https://investor.oracle.com/x")
        self.assertEqual(after["updated"], "2026-12-15")
        self.assertEqual([i for i in after["items"] if i is not card and i["name"] != card["name"]],
                         [i for i in before["items"] if i["name"] != card["name"]])
        capex = json.loads((self.dir / "capex_signals.json").read_text())
        self.assertEqual(next(c for c in capex["companies"] if c["ticker"] == "ORCL")["status"], "wait")
        self.assertEqual(hq.apply(drafts, "orcl-fq2", ORCL_RPO, date(2026, 12, 15), self.dir), [])   # уже применён
        hq.apply(drafts, "orcl-fq2", None, date(2026, 12, 15), self.dir)
        capex = json.loads((self.dir / "capex_signals.json").read_text())
        self.assertEqual(next(c for c in capex["companies"] if c["ticker"] == "ORCL")["status"], "hold")

    def test_message(self):
        drafts = {}
        hq.add_drafts(drafts, [orcl_draft()], NOW, self.dir)
        t = hq.draft_text(drafts, "orcl-fq2", self.dir)
        for part in ("ORCL FQ2", ORCL_RPO, "🟡 → 🟢", "RPO $700B", "https://investor.oracle.com/x",
                     "да orcl-fq2", "Решение за тобой, я не советник."):
            self.assertIn(part, t)

    def test_recalc_names_cards(self):
        r = go()
        c = next(c for c in r["commands"] if c.startswith("ПЕРЕСЧЁТ · ORCL"))
        self.assertIn(f"черновик: {ORCL_RPO}", c)


class TestStages(unittest.TestCase):
    """Стадии сценариев маршрута 18.12–09.01: где внутри сценария мы сейчас."""
    LAMPS = {"Кривая VIX 9д/3м": "on", "Ф2·2000 · RSP сильнее SPY (10 дн.)": "off",
             "Ф1 пик паники ниже прошлого": "wait", "Ф1 конец · GLD перестал падать": "off"}

    def rs(self, easy="wait", **over):
        lamps = {**self.LAMPS, **{k.replace("_", " "): v for k, v in over.items()}}
        return rows(easy=easy) + [{"track": "Гипотеза", "name": k, "status": v, "regime": ""} for k, v in lamps.items()]

    def test_saw_goes_then_retest_then_bottom(self):
        m = market(**{"^TNX": px(5.02), "^GSPC": px(7340), "SMH": px(463, 470), "HYG": px(76.0), "LQD": px(103.0)})
        r1 = go(r=self.rs(), m=m)
        self.assertEqual(r1["hyps"]["P"]["stage"], "идёт")
        # дно не засчитывается без ретеста: условия «дна» сейчас и так почти выполнены
        retest = market(**{"^TNX": px(5.05), "^GSPC": px(7150, 7340), "SMH": px(440, 463),
                           "HYG": px(75.9), "LQD": px(103.0)})
        r2 = go(r=self.rs(), m=retest, state=r1["state"])
        self.assertEqual(r2["hyps"]["P"]["stage"], "ретест начался")
        self.assertIn("Пила с ретестом (база): стадия идёт → ретест начался", r2["changes"])
        bottom = market(**{"^TNX": px(4.95), "^GSPC": px(7000, 6960), "SMH": px(440, 445),
                           "HYG": px(75.9), "LQD": px(103.0)})
        r3 = go(r=self.rs(), m=bottom, state=r2["state"])
        self.assertEqual(r3["hyps"]["P"]["stage"], "дно поймано")
        self.assertIn("стадия: дно поймано", hq.board(r3, NOW))

    def test_bottom_needs_retest_first(self):
        m = market(**{"^TNX": px(4.95), "^GSPC": px(7340), "HYG": px(76.0), "LQD": px(103.0)})
        self.assertNotEqual(go(r=self.rs(), m=m)["hyps"]["P"]["stage"], "дно поймано")

    def test_break_early_signs(self):
        m = market(**{"^TNX": px(5.08), "DX-Y.NYB": px(106.9)})
        self.assertEqual(go(r=self.rs(), m=m)["hyps"]["K"]["stage"], "ранние признаки")


class TestDividendAndExpiry(unittest.TestCase):
    """Ретро 21.12: HYG −$0.421 дивиденда 18.12 — уровень, вписанный раньше, сдвигается; истёкший маршрут уходит."""
    def ctx(self, last, div_day="2026-12-11"):
        d = px(last)
        d["Dividends"] = 0.0
        d.loc[d.index.strftime("%Y-%m-%d") == div_day, "Dividends"] = 0.421
        return hq.Ctx([], {"HYG": d}, True, {})

    def test_level_set_before_exdiv_shifts(self):
        c = {"ticker": "HYG", "op": "<", "value": 75.75, "set": "2026-12-10", "label": "HYG < 75.75"}
        self.assertEqual(self.ctx(75.5).ok(c), (False, "HYG < 75.75 (с дивидендом 75.33)"))
        self.assertTrue(self.ctx(75.3).ok(c)[0])

    def test_level_set_on_or_after_exdiv_stays(self):
        c = {"ticker": "HYG", "op": "<", "value": 75.75, "set": "2026-12-11", "label": "HYG < 75.75"}
        self.assertEqual(self.ctx(75.5).ok(c), (True, "HYG < 75.75"))

    def test_expired_hypotheses_leave_board(self):
        on_last_day = go(now=datetime(2026, 12, 18, 16, 40, tzinfo=ET))
        self.assertIn("A", on_last_day["hyps"])
        after = go(now=datetime(2026, 12, 21, 16, 40, tzinfo=ET))
        self.assertEqual(set(after["hyps"]), {"2018", "R", "P", "K"})
        self.assertEqual(list(after["leaders"]), ["Маршрут 18.12–09.01"])


class TestGuardPositions(unittest.TestCase):
    def test_guard_positions_mapped_to_basket_strategy(self):
        d = Path(tempfile.mkdtemp())
        (d / "rt.json").write_text(json.dumps({"positions": [
            {"ticker": "XYZ", "kind": "call", "strike": 105.0, "qty": 2, "expiry": "2026-01-16"},
            {"ticker": "QQQ", "kind": "stock", "qty": 10}, {"ticker": "OLD", "kind": "stock", "qty": 1}]}))
        cfg = {"strategies": [{"id": "strong", "basket": {"XYZ": {}}}]}
        got = hq.guard_positions(d / "rt.json", cfg, {"OLD"})
        self.assertEqual([(p["ticker"], p["strategy"], p["instrument"], p["expiry"]) for p in got],
                         [("XYZ", "strong", "105C ×2", "2026-01-16"), ("QQQ", None, "акции ×10", None)])


if __name__ == "__main__":
    unittest.main()
