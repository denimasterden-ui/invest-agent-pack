"""Тесты охраны в реальном времени — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_rt_watch.py -v"""
import json
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import rt_watch as rw  # noqa: E402
rw.JOURNAL = Path(tempfile.mkdtemp()) / "day_watch.jsonl"   # тесты не пишут в боевой журнал

NOW = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)      # 10:00 ET
rw.ts.FILE = rw.JOURNAL.with_name("ticker_state.json")     # состояние бумаг — тоже своё


def average(st, t, px, vol, now):
    """Средняя цена дня из прироста объёма → файл состояния, как его пишет patterns.py."""
    v = st.setdefault("test", {"pv": 0.0, "v": 0.0, "last": vol})
    v["pv"], v["v"], v["last"] = v["pv"] + px * (vol - v["last"]), v["v"] + vol - v["last"], vol
    rw.ts.FILE.write_text(json.dumps({"tickers": {t: {"at": now.isoformat(), "vwap": v["pv"] / v["v"]}} if v["v"] else {}}))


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
        self.assertTrue(self.h("взял ABC x10 @5 стоп 4")[0].startswith("✗ ABC: котировки TV ещё нет"))
        self.assertEqual(json.loads(self.w.read_text())["positions"], [])          # позиции нет, только подписка

    def test_see_close_drop_and_free_text(self):
        self.assertIn("👀 Присмотр XYZ: зона 95–98, слом 90", self.h("смотрю XYZ зона 95-98 слом 90")[0])
        self.assertEqual(self.h("снять XYZ")[0], "Присмотр XYZ снят")
        self.h("взял XYZ x10 @100 стоп 97")
        reply, ex = self.h("закрыл XYZ @102")
        self.assertEqual(reply, "✅ Снял с охраны XYZ · P/L +20$")
        self.assertEqual(ex["exit"]["price"], 102.0)
        self.assertIsNone(self.h("думаю закрыть xyz до отчёта"))
        self.assertIn("👀 Присмотр BTC-USD", self.h("смотрю btc-usd зона 40000-41000", Q(**{"BTC-USD": 42000.0}))[0])

    def pos(self):
        return json.loads(self.w.read_text())["positions"][0]

    def test_stop_moves_only_the_stop(self):
        self.h("взял XYZ 105C 16.01 x2 @3.20 стоп 97 тейк 104")
        was = self.pos()
        reply, trade = self.h("стоп XYZ 99.5")
        self.assertEqual((reply, trade), ("🛡 XYZ 105C 16.01 ×2: стоп 97 → 99.5 · бумага 100 · вход прежний @3.2", None))
        now = self.pos()
        self.assertTrue(now.pop("stop_set"))
        self.assertEqual(now, {**was, "stop": 99.5})
        self.assertIn("✗ XYZ 100: стоп должен быть ниже цены", self.h("стоп XYZ 101")[0])
        self.assertEqual(self.h("стоп ABC 5")[0], "✗ ABC: позиции на охране нет")
        self.assertEqual(self.pos()["stop"], 99.5)

    def test_put_stop_is_above_price(self):
        self.h("взял XYZ 95P 16.01 x1 @2 стоп 103")
        self.assertIn("✗", self.h("стоп XYZ 99")[0])
        self.assertIn("стоп 103 → 101", self.h("стоп XYZ 101")[0])

    def test_second_take_is_refused(self):
        self.h("взял XYZ x10 @100 стоп 97 тейк 104")
        was = self.w.read_text()
        reply, trade = self.h("взял XYZ x5 @101 стоп 98")
        self.assertIsNone(trade)
        self.assertTrue(reply.startswith("✗ XYZ уже на охране: акции ×10 @100, стоп 97"))
        self.assertIn("стоп XYZ ЦЕНА", reply)
        self.assertEqual(self.w.read_text(), was)

    def test_partial_close_then_rest(self):
        self.h("взял XYZ 105C 16.01 x5 @3 стоп 97 тейк 104")
        reply, trade = self.h("закрыл XYZ 3 @4.40")
        self.assertEqual(reply, "✅ XYZ: закрыл 3 из 5 @4.4 · P/L +420$ · на охране ×2, стоп 97")
        self.assertEqual([(x["qty"], x["price"]) for x in trade["exits"]], [(3, 4.4)])
        self.assertNotIn("exit", trade)
        self.assertEqual(self.pos()["qty"], 2)
        self.assertIn("нужна цена", self.h("закрыл XYZ 1")[0])
        reply, trade = self.h("закрыл XYZ @2.40")
        self.assertEqual(reply, "✅ Снял с охраны XYZ · P/L +300$ за всю позицию")          # 3×1.40 − 2×0.60
        self.assertEqual((trade["exit"]["price"], [x["qty"] for x in trade["exits"]]), (3.6, [3, 2]))
        self.assertEqual(json.loads(self.w.read_text())["positions"], [])

    def test_partial_not_less_than_rest_closes_all(self):
        self.h("взял XYZ x10 @100 стоп 97")
        reply, trade = self.h("закрыл XYZ 10 @102")
        self.assertEqual((reply, trade["exit"]["price"]), ("✅ Снял с охраны XYZ · P/L +20$", 102.0))
        self.h("взял XYZ x10 @100 стоп 97")
        self.assertIn("закрыл 4 из 10", self.h("закрыл XYZ x4 @102")[0])
        reply, trade = self.h("закрыл XYZ")                                    # без цены — как раньше: снята, цену допишем позже
        self.assertEqual((reply, trade["exit"]["price"], [x["price"] for x in trade["exits"]]), ("✅ Снял с охраны XYZ", None, [102.0, None]))


class Signals(unittest.TestCase):
    def test_new_stop_warns_again(self):
        p = {"ticker": "XYZ", "kind": "stock", "qty": 10, "price": 100, "spot": 100, "stop": 97, "tps": [], "set": "2026-01-05T14:35+00:00"}
        w, st = {"positions": [p], "candidates": []}, {}
        keys = lambda px: [k for k, _ in rw.evaluate(w, Q(XYZ=px), st, NOW)]
        self.assertEqual((keys(97.1), keys(96.9), keys(96.8)), (["XYZ:near"], ["XYZ:stop"], []))
        p.update(stop=96, stop_set="2026-01-05T15:00:00+00:00")
        self.assertEqual((keys(96.1), keys(95.9), keys(95.8)), (["XYZ:near"], ["XYZ:stop"], []))

    def test_session_borders(self):
        """Вход — не позже 30 минут до закрытия, стоп и цель — до закрытия, потом тишина; короткий день — на 3 часа раньше."""
        pos = {"ticker": "ABC", "kind": "stock", "qty": 10, "price": 100, "spot": 100, "stop": 97, "tps": [104], "no_carry": True, "set": "2026-01-05T14:35+00:00"}
        w = {"positions": [pos], "candidates": [{"ticker": "XYZ", "lo": 95, "hi": 98, "break": 90}]}

        def day(d, hm, names=("XYZ", "ABC")):
            now = datetime.fromisoformat(f"{d}T{hm}").replace(tzinfo=rw.ET)
            keys, st = [], {}
            for x, a in ((96, 105), (96.6, 96), (89, 96)):
                keys += [k for k, _ in rw.evaluate(w, {"XYZ": {"price": x, "t": now.timestamp()}, "ABC": {"price": a, "t": now.timestamp()}}, st, now)]
            return keys
        for d, entry, late, closed in (("2027-01-05", "15:29", "15:30", "16:00"), ("2026-12-24", "12:29", "12:30", "13:00")):
            self.assertEqual(day(d, entry), ["XYZ:zone", "ABC:tp1", "XYZ:entry", "ABC:stop", "XYZ:break"], d)
            self.assertEqual(day(d, late), ["ABC:tp1", "ABC:carry", "ABC:stop", "XYZ:break"], d)
            self.assertEqual(day(d, closed), [], d)

    def test_round_the_clock_ticker_has_no_close(self):
        now = datetime(2026, 1, 5, 21, 0, tzinfo=rw.ET)
        w = {"positions": [], "candidates": [{"ticker": "BTC-USD", "lo": 95, "hi": 98, "break": 90}]}
        self.assertEqual([k for k, _ in rw.evaluate(w, {"BTC-USD": {"price": 97, "t": now.timestamp()}}, {}, now)], ["BTC-USD:zone"])

    def test_carry_time_in_reply_follows_the_close(self):
        now = datetime(2026, 12, 24, 10, 0, tzinfo=rw.ET)
        reply = rw.handle("взял XYZ x1 @100 стоп 97 перенос нет", now, Q(XYZ=100.0), Path(tempfile.mkdtemp()) / "w.json")[0]
        self.assertIn("12:30 напомню", reply)

    def test_tp1_hint_is_a_ready_command(self):
        p = {"ticker": "XYZ", "kind": "stock", "qty": 10, "price": 100, "spot": 100.5, "stop": 97, "tps": [104], "set": "2026-01-05T14:35+00:00"}
        self.assertIn("стоп XYZ 100.5", rw.evaluate({"positions": [p], "candidates": []}, Q(XYZ=104.2), {}, NOW)[0][1])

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


RULES = {"S&P 500": ("🟢 выше 7,516 (макс. 16.11) · 🔴 ниже 7,286 (мин. 18.11)", 7515.6, 7014),
         "NDX": ("🟢 выше 200д · 🔴 ниже 26,581 (мин. 17.11)", 28206.6, 26144),
         "VIX": ("🟢 ниже 20 · 🔴 выше 28", 20, 23.4),
         "Кривая VIX 9д/3м": ("🟢 ниже 0.95 (норма) · 🔴 выше 1.10 (паника)", 0.95, 1.008),
         "HYG · кредит": ("🟢 выше 50д · 🔴 ниже 20д-минимума 75.75", 76.38, 76.1),
         "Доллар DXY": ("🟢 ниже 50д · 🔴 выше 20д-максимума 105.96", 103.13, 105.987),
         "10-летние UST": ("🟢 ниже 4.90% · 🔴 выше 5.15%", 4.9, 4.869),
         "BIZD · частный кредит": ("🟢 выше 50д · 🔴 ниже 20д-минимума 11.70", 12.19, 11.92),
         "GLD · делевередж": ("🟢 выше 20д · 🔴 ниже 20д-минимума 313.96", 337.85, 337.7)}
STATUS = {"S&P 500": "off", "NDX": "off", "VIX": "wait", "Кривая VIX 9д/3м": "wait", "HYG · кредит": "wait",
          "Доллар DXY": "off", "10-летние UST": "on", "BIZD · частный кредит": "wait", "GLD · делевередж": "wait"}
ROWS = [{"track": "Финусловия", "name": n, "rule": r, "green_at": g, "value": v, "status": STATUS[n], "regime": "RISK-OFF"}
        for n, (r, g, v) in RULES.items()]


class LiveRegime(unittest.TestCase):
    def test_lamp_rules_parse_red_thresholds(self):
        got = {r["name"]: rw.lamp_rule(r)[3] for r in ROWS}
        self.assertEqual((got["S&P 500"], got["NDX"], got["VIX"], got["HYG · кредит"], got["Доллар DXY"], got["10-летние UST"]),
                         (7286.0, 26581.0, 28.0, 75.75, 105.96, 5.15))
        self.assertEqual(rw.classify(105.987, rw.lamp_rule(ROWS[5])), "off")

    def test_dxy_flip_needs_band_and_hold_then_regime_message(self):
        """15.12: DXY 105.99 → 105.88 при пороге 105.96 — в полосе дребезга, режим не меняется."""
        st, t0 = {}, NOW.timestamp()
        q = lambda dxy, t: {"DX-Y.NYB": {"price": dxy, "t": t}}
        at = lambda sec: datetime.fromtimestamp(t0 + sec, timezone.utc)
        self.assertIsNone(rw.live_regime(ROWS, q(105.99, t0), st, at(0)))
        self.assertEqual(st["live"]["regime"], "RISK-OFF")
        self.assertIsNone(rw.live_regime(ROWS, q(105.877, t0 + 10), st, at(10)))      # у порога — не решаем
        self.assertIsNone(rw.live_regime(ROWS, q(105.80, t0 + 20), st, at(20)))       # кандидат, ждём 3 мин
        self.assertIsNone(rw.live_regime(ROWS, q(105.79, t0 + 120), st, at(120)))
        msg = rw.live_regime(ROWS, q(105.78, t0 + 210), st, at(210))
        self.assertIn("Финусловия live: RISK-OFF → НЕЙТРАЛЬ", msg)
        self.assertIn("Доллар DXY 105.78 off→wait", msg)
        self.assertIn("светофор: RISK-OFF", msg)
        self.assertEqual(rw.regime_line(st), "Финусловия live НЕЙТРАЛЬ")

    def test_back_inside_band_cancels_candidate(self):
        st, t0 = {}, NOW.timestamp()
        at = lambda sec: datetime.fromtimestamp(t0 + sec, timezone.utc)
        rw.live_regime(ROWS, {"DX-Y.NYB": {"price": 105.99, "t": t0}}, st, at(0))
        rw.live_regime(ROWS, {"DX-Y.NYB": {"price": 105.80, "t": t0 + 10}}, st, at(10))
        rw.live_regime(ROWS, {"DX-Y.NYB": {"price": 106.10, "t": t0 + 100}}, st, at(100))   # вернулся в красное
        self.assertIsNone(rw.live_regime(ROWS, {"DX-Y.NYB": {"price": 105.80, "t": t0 + 200}}, st, at(200)))


class DayCard(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.lv = d / "levels.json"
        self.p = unittest.mock.patch.object(rw, "LEVELS", self.lv)
        self.p.start()
        self.addCleanup(self.p.stop)

    def levels(self, *lv):
        self.lv.write_text(json.dumps({"levels": [dict(ticker="XYZ", **x) for x in lv]}))

    def test_card_from_day_method(self):
        self.levels()
        c, msg = rw.day_card("XYZ", NOW, 101.0, (100.0, 4.0, 0.5, 0.6, [], "TV", "стрэддл"))
        self.assertEqual((c["lo"], c["hi"], c["tps"], c["break"], c["open_card"]), (96.0, 98.0, [101.0, 104.0], 95.0, False))
        self.assertIn("лой дня ≈96.00, хай ≈104.00", msg)
        self.assertIn("(метод дня)", msg)
        self.assertIn("пересчитаю в 09:35", msg)

    def test_card_uses_guard_zone_and_cancel(self):
        """Уровни сторожа: ретест (trigger ниже), отмена ложного пробоя, продолжение, дальний слом."""
        self.levels({"id": "retest", "kind": "trigger", "side": "below", "price": 100.0},
                    {"id": "failbo", "kind": "invalidation", "side": "below", "price": 98.9},
                    {"id": "fail2", "kind": "invalidation", "side": "below", "price": 91.0},
                    {"id": "break", "kind": "trigger", "side": "above", "price": 105.7})
        c, msg = rw.day_card("XYZ", NOW, 100.3, (100.0, 3.2, None, 0.7, [], "TV", "стрэддл"))
        self.assertEqual((c["lo"], c["hi"], c["break"], c["cancel"], c["cont"]), (98.9, 100.0, 98.1, 98.9, 105.7))
        self.assertIn("сторож retest", msg)
        self.assertIn("отмена 98.9 (failbo), продолжение 105.7 (break)", msg)

    def test_buy_level_below_expected_low_goes_down_from_it(self):
        """Живой случай 24.12: вход 350 при лое дня ≈395.5 давал зону 395.5–350 и слом 394.5."""
        buy = {"id": "retest", "kind": "trigger", "side": "below", "price": 90.0}
        for cancel, lo in ((None, 88.0), (87.0, 87.0), (70.0, 88.0)):       # отмена дальше хода — не низ зоны
            self.levels(buy, *([{"id": "x", "kind": "invalidation", "side": "below", "price": cancel}] if cancel else []))
            c, msg = rw.day_card("XYZ", NOW, 101.0, (100.0, 4.0, None, 0.6, [], "TV", "стрэддл"))
            self.assertEqual((c["lo"], c["hi"], c["break"]), (lo, 90.0, lo - 1))
            self.assertIn("маловероятно", msg)

    def test_cancel_above_zone_refuses(self):
        self.levels({"id": "fb", "kind": "invalidation", "side": "below", "price": 98.5})
        c, msg = rw.day_card("XYZ", NOW, 101.0, (100.0, 4.0, None, 0.6, [], "TV", "стрэддл"))
        self.assertIsNone(c)
        self.assertIn("уровень отмены fb 98.5", msg)

    def test_after_close_card_targets_next_session(self):
        fri_eve = datetime(2026, 1, 9, 22, 0, tzinfo=timezone.utc)            # пятница 17:00 ET
        self.assertEqual(str(rw.session_day(fri_eve.astimezone(rw.ET))), "2026-01-12")
        self.assertEqual(str(rw.session_day(NOW.astimezone(rw.ET))), "2026-01-05")

    def test_command_and_cap(self):
        w = Path(tempfile.mkdtemp()) / "w.json"
        card = lambda t, now, spot: ({"ticker": t, "lo": 1, "hi": 2, "method": "day"}, f"👀 Присмотр {t}")
        with unittest.mock.patch.object(rw, "day_card", card):
            for i in range(10):
                self.assertEqual(rw.handle(f"смотрю T{i}", NOW, {}, w)[0], f"👀 Присмотр T{i}")
            self.assertTrue(rw.handle("смотрю ZZZ", NOW, {}, w)[0].startswith("✗ присмотр ограничен 10"))
            self.assertEqual(rw.handle("смотрю T3", NOW, {}, w)[0], "👀 Присмотр T3")          # обновить свою — можно

    def test_recompute_on_open_once(self):
        w = Path(tempfile.mkdtemp()) / "w.json"
        w.write_text(json.dumps({"positions": [], "candidates": [{"ticker": "XYZ", "method": "day", "card_day": "2026-01-05",
                                                                   "open_card": False}]}))
        card = lambda t, now, spot: ({"ticker": t, "method": "day", "card_day": "2026-01-05", "open_card": True}, "👀 карта")
        open_ = datetime(2026, 1, 5, 14, 36, tzinfo=timezone.utc)                     # 09:36 ET
        with unittest.mock.patch.object(rw, "day_card", card):
            self.assertEqual(rw.recompute_cards(datetime(2026, 1, 5, 14, 20, tzinfo=timezone.utc), w), [])
            self.assertEqual(rw.recompute_cards(open_, w), ["🔁 👀 карта"])
            self.assertEqual(rw.recompute_cards(open_, w), [])


class Bottom(unittest.TestCase):
    """Карточка XYZ: зона 96–98, тейк 101/104, стоп 95, отмена 95.5. Время — ET 2026-01-05."""
    C = {"ticker": "XYZ", "lo": 96.0, "hi": 98.0, "break": 95.0, "tps": [101.0, 104.0], "cancel": 95.5, "method": "day"}

    def tick(self, st, hhmm, px, vol, regime=None):
        h, m = map(int, hhmm.split(":"))
        now = datetime(2026, 1, 5, h + 5, m, tzinfo=timezone.utc)
        if regime:
            st.setdefault("live", {})["regime"] = regime
        average(st, "XYZ", px, vol, now)
        return [k for k, _ in rw.evaluate({"candidates": [self.C]}, {"XYZ": {"price": px, "t": now.timestamp(), "volume": vol}},
                                          st, now)]

    def run_day(self, regime):
        st, got = {}, []
        for hhmm, px, vol in [("09:31", 99.0, 1000), ("09:40", 97.5, 3000), ("09:50", 96.5, 6000),
                              ("09:58", 97.0, 7000), ("10:05", 99.2, 9000), ("10:20", 99.6, 9500)]:
            got += self.tick(st, hhmm, px, vol, regime)
        return st, got

    def test_bottom_after_zone_below_vwap_reclaim_after_10(self):
        st, got = self.run_day("НЕЙТРАЛЬ")
        self.assertEqual(got, ["XYZ:zone", "XYZ:bottom"])         # 09:58 — под VWAP; 10:05 — над VWAP ≈97.4

    def test_without_fresh_state_no_average_but_stop_and_target_work(self):
        """Свечи не пришли, файла нет или он битый: средней цены нет, стоп и цель приходят."""
        p = {"ticker": "XYZ", "kind": "stock", "qty": 10, "price": 100, "spot": 100, "stop": 97, "tps": [104], "set": "2026-01-05T14:35+00:00"}
        old = json.dumps({"tickers": {"XYZ": {"at": "2026-01-05T09:49-05:00", "vwap": 101.0}}})
        for body in (None, "{", "[]", "null", '{"tickers": {"XYZ": {}}}', '{"tickers": {"XYZ": {"at": "x", "vwap": null}}}', old):
            rw.ts.FILE.unlink(missing_ok=True) if body is None else rw.ts.FILE.write_text(body)
            st, got = {"live": {"regime": "RISK-OFF"}}, []
            for px in (104.5, 100.5, 96.9):
                got += [k for k, _ in rw.evaluate({"positions": [p]}, Q(XYZ=px), st, NOW)]
            self.assertEqual(got, ["XYZ:tp1", "XYZ:stop"], body)

    def test_risk_off_gives_almost_then_bottom_on_flip(self):
        st, got = self.run_day("RISK-OFF")
        self.assertEqual(got, ["XYZ:zone", "XYZ:almost"])
        self.assertEqual(self.tick(st, "10:30", 99.5, 9800, "НЕЙТРАЛЬ"), ["XYZ:bottom"])

    def test_window_after_live_flip_when_above_vwap_not_at_bottom(self):
        st = {}
        self.assertEqual(self.tick(st, "09:31", 99.5, 1000, "RISK-OFF"), [])
        self.assertEqual(self.tick(st, "09:50", 99.8, 3000), [])
        st["window"] = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc).timestamp()     # live вышел из RISK-OFF в 10:00
        st["live"]["regime"] = "НЕЙТРАЛЬ"
        self.assertEqual(self.tick(st, "10:05", 100.2, 5000), ["XYZ:window"])
        st2 = {"window": st["window"]}
        self.tick(st2, "09:31", 99.5, 1000, "НЕЙТРАЛЬ")
        self.assertEqual(self.tick(st2, "10:30", 100.2, 5000), [])                       # окно 15 мин прошло

    def test_no_bottom_before_10_or_above_tp1_or_without_zone(self):
        st = {}
        for hhmm, px, vol in [("09:31", 97.0, 1000), ("09:40", 96.5, 3000), ("09:50", 99.0, 6000)]:
            self.assertNotIn("XYZ:bottom", self.tick(st, hhmm, px, vol, "НЕЙТРАЛЬ"))    # до 10:00
        self.assertEqual(self.tick(st, "10:10", 101.5, 7000), [])                          # выше тейка 1
        st = {}
        for hhmm, px, vol in [("09:31", 99.0, 1000), ("09:50", 98.5, 3000), ("10:10", 99.5, 6000)]:
            self.assertEqual(self.tick(st, hhmm, px, vol, "НЕЙТРАЛЬ"), [])                 # зону не прошла


class Top(unittest.TestCase):
    """Позиция XYZ лонг от 100, ожидаемый ход дня 100 ± 4 (хай ≈104). Время — ET 2026-01-05."""
    def pos(self, **kw):
        return {"ticker": "XYZ", "kind": "stock", "qty": 100, "price": 100.0, "spot": 100.0, "stop": 96.0, "tps": [],
                "ref": {"pc": 100.0, "move": 4.0, "day": "2026-01-05"},
                "set": "2026-01-05T14:35+00:00", **kw}

    def tick(self, st, p, hhmm, px, vol, regime=None):
        h, m = map(int, hhmm.split(":"))
        now = datetime(2026, 1, 5, h + 5, m, tzinfo=timezone.utc)
        st.setdefault("live", {})["regime"] = regime
        average(st, "XYZ", px, vol, now)
        return [k for k, _ in rw.evaluate({"positions": [p]}, {"XYZ": {"price": px, "t": now.timestamp(), "volume": vol}},
                                          st, now)]

    def test_near_expected_high_then_top_on_vwap_loss_with_used_move(self):
        st, p, got = {}, self.pos(stop=90.0), []
        for hhmm, px, vol in [("09:31", 95.5, 1000), ("09:45", 101.0, 3000), ("10:30", 103.7, 6000), ("11:30", 101.0, 9000)]:
            got += self.tick(st, p, hhmm, px, vol, "НЕЙТРАЛЬ")
        self.assertEqual(got, ["XYZ:dayhigh", "XYZ:top"])          # размах (103.7−95.5)/4 = 2.05×; VWAP ≈101.7

    def at_level(self, p, px, high, low):
        """Цена у ожидаемого экстремума; хай и лой дня — из потока, охрана видит бумагу впервые."""
        now = datetime(2026, 1, 5, 16, 0, tzinfo=timezone.utc)
        return rw.evaluate({"positions": [p]}, {"XYZ": {"price": px, "t": now.timestamp(), "high": high, "low": low}}, {}, now)

    def test_passed_extreme_is_not_expected(self):
        self.assertEqual(self.at_level(self.pos(), 104.2, 105.0, 100.5), [])                # хай 105 был до постановки
        put = self.pos(kind="put", strike=100.0, expiry="2026-01-16", price=2.0, stop=104.5)
        self.assertEqual(self.at_level(put, 95.9, 100.0, 95.0), [])
        self.assertEqual([k for k, _ in self.at_level(put, 96.1, 100.0, 96.05)], ["XYZ:dayhigh"])

    def test_range_is_unusual_from_two_moves(self):
        text = self.at_level(self.pos(), 103.9, 103.9, 101.9)[0][1]
        self.assertIn("ожидаемого хая дня 104.00", text)
        self.assertIn("Размах дня 0.5×", text)
        for low, unusual in ((99.5, False), (95.8, True)):                 # 1.1× — так к полудню в 65% дней, 2× — в 11%
            text = self.at_level(self.pos(), 103.9, 103.9, low)[0][1]
            self.assertEqual("больше обычного" in text, unusual, text)
            self.assertNotIn("выбран", text)

    def test_position_reference_message_skips_passed_high(self):
        w, q = Path(tempfile.mkdtemp()) / "w.json", Path(tempfile.mkdtemp()) / "q.json"
        for high, n in ((105.0, 0), (103.0, 1)):
            w.write_text(json.dumps({"candidates": [], "positions": [{**self.pos(), "ref": None}]}))
            q.write_text(json.dumps({"quotes": {"XYZ": {"price": 102.0, "high": high, "low": 100.0}}}))
            with unittest.mock.patch.object(rw, "QUOTES", q), \
                    unittest.mock.patch.object(rw, "day_ref", lambda t, et: {"pc": 100.0, "move": 4.0, "day": "2026-01-05"}):
                self.assertEqual(len(rw.recompute_cards(NOW, w)), n)
            self.assertEqual(json.loads(w.read_text())["positions"][0]["ref"]["move"], 4.0)

    def test_no_top_without_reason_or_in_loss(self):
        st, p, got = {}, self.pos(), []
        for hhmm, px, vol in [("09:31", 100.5, 1000), ("09:45", 101.0, 3000), ("10:00", 102.0, 4000), ("10:30", 100.8, 6000)]:
            got += self.tick(st, p, hhmm, px, vol, "НЕЙТРАЛЬ")
        self.assertEqual(got, [])                                    # под VWAP, но размах обычный и режим не против
        self.assertEqual(self.tick(st, p, "10:40", 100.7, 6500, "RISK-OFF"), ["XYZ:top"])
        st, got = {}, []
        for hhmm, px, vol in [("09:31", 98.5, 1000), ("09:45", 101.0, 3000), ("10:30", 103.7, 6000), ("11:30", 101.4, 9000)]:
            got += self.tick(st, p, hhmm, px, vol, "НЕЙТРАЛЬ")
        self.assertEqual(got, ["XYZ:dayhigh"])                       # размах 1.3× хода — обычный день, не признак хая
        st, got = {}, []
        for hhmm, px, vol in [("09:31", 99.0, 1000), ("09:45", 99.8, 3000), ("10:30", 99.2, 6000)]:
            got += self.tick(st, p, hhmm, px, vol, "RISK-OFF")
        self.assertEqual(got, [])                                    # в минусе — это работа стопа

    def test_put_mirrors_to_low(self):
        st, got = {}, []
        p = self.pos(kind="put", strike=100.0, expiry="2026-01-16", price=2.0, stop=110.0)
        for hhmm, px, vol in [("09:31", 104.3, 1000), ("09:45", 99.0, 3000), ("10:30", 96.2, 6000), ("11:30", 99.0, 9000)]:
            got += self.tick(st, p, hhmm, px, vol, "НЕЙТРАЛЬ")
        self.assertEqual(got, ["XYZ:dayhigh", "XYZ:top"])

    def test_take_copies_todays_card_ref(self):
        w = Path(tempfile.mkdtemp()) / "w.json"
        w.write_text(json.dumps({"positions": [], "candidates": [{"ticker": "XYZ", "method": "day", "pc": 100.0, "move": 4.0,
                                                                   "card_day": "2026-01-05", "open_card": True, "lo": 96, "hi": 98}]}))
        rw.handle("взял XYZ x100 @97.5 стоп 95", NOW, {"XYZ": {"price": 97.5}}, w)
        self.assertEqual(json.loads(w.read_text())["positions"][0]["ref"], {"pc": 100.0, "move": 4.0, "day": "2026-01-05"})


class Journal(unittest.TestCase):
    def test_report_card_signals_and_live_lead(self):
        j = Path(tempfile.mkdtemp()) / "j.jsonl"
        at = lambda hh, mm: datetime(2026, 1, 5, hh + 5, mm, tzinfo=timezone.utc)
        card = {"ticker": "XYZ", "lo": 96.0, "hi": 98.0, "break": 95.0, "tps": [101.0, 104.0], "pc": 100.0, "move": 4.0,
                "card_day": "2026-01-05"}
        rw.jlog({"type": "card", **card}, at(9, 0), j)
        rw.jlog({"type": "signal", "ticker": "XYZ", "kind": "bottom", "price": 99.0, "side": 1, "live": "НЕЙТРАЛЬ"}, at(10, 5), j)
        rw.jlog({"type": "signal", "ticker": "XYZ", "kind": "top", "price": 102.0, "side": 1, "position": True}, at(12, 0), j)
        rw.jlog({"type": "live", "regime": "НЕЙТРАЛЬ"}, at(10, 0), j)
        rw.jlog({"type": "official", "regime": "НЕЙТРАЛЬ", "was": "RISK-OFF"}, at(10, 30), j)
        bars = [(at(9, 30), 100.5, 97.0, 97.5), (at(10, 5), 99.5, 98.8, 99.0), (at(12, 0), 103.0, 101.5, 102.0),
                (at(15, 55), 101.0, 100.0, 100.0)]
        txt = rw.report(7, at(16, 30), j, lambda t, d: {"bars": bars, "hi": 103.0, "lo": 97.0, "src": "TV"})
        self.assertIn("Карточек 1: день уложился в ожидаемый ход 1/1 · лой дошёл до зоны 1/1 · ниже стопа 0/1", txt)
        self.assertIn("XYZ bottom 99 → +1.0% · +4.0% · -0.2%", txt)            # к закрытию 100, хай после 103
        self.assertIn("XYZ top 102 → +2.0%", txt)                              # после «хай вероятен» упала до 100
        self.assertIn("live → НЕЙТРАЛЬ · светофор через 30 мин", txt)
        self.assertIn("Данные: TV", txt)

    def test_tv_minutes_preferred(self):
        d = Path(tempfile.mkdtemp())
        rows = [{"ts": f"2026-01-05T{14 + (30 + i) // 60:02d}:{(30 + i) % 60:02d}:00+00:00", "q": {"XYZ": 100 + i / 1000},
                 "m": {"XYZ": [100.5 + i / 1000, 99.5]}, "hl": {"XYZ": [101.0, 99.0]}} for i in range(1, 391)]
        (d / "2026-01-05.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
        with unittest.mock.patch.object(rw, "MINUTES", d):
            b = rw.fetch_bars("XYZ", "2026-01-05")
        self.assertEqual((b["src"], b["hi"], b["lo"], len(b["bars"])), ("TV", 101.0, 99.0, 390))

    def test_signal_logged_from_run_hook(self):
        j = Path(tempfile.mkdtemp()) / "j.jsonl"
        with unittest.mock.patch.object(rw, "JOURNAL", j):
            rw.log_signal("XYZ:top", "⚠ XYZ: хай вероятен\nещё", {"positions": [{"ticker": "XYZ", "kind": "put"}]},
                          {"XYZ": {"price": 50.0}}, {"live": {"regime": "RISK-ON"}}, NOW)
        e = json.loads(j.read_text())
        self.assertEqual((e["kind"], e["price"], e["side"], e["live"], e["text"]), ("top", 50.0, -1, "RISK-ON", "⚠ XYZ: хай вероятен"))


class Pending(unittest.TestCase):
    def test_take_without_quote_subscribes_then_works(self):
        w = Path(tempfile.mkdtemp()) / "w.json"
        r, trade = rw.handle("взял ABC x10 @50 стоп 48", NOW, {}, w)
        self.assertIn("подписал сборщик", r)
        self.assertIsNone(trade)
        self.assertEqual(json.loads(w.read_text())["pending"], ["ABC"])
        r, trade = rw.handle("взял ABC x10 @50 стоп 48", NOW, {"ABC": {"price": 50.2}}, w)
        self.assertTrue(r.startswith("🛡 На охране ABC"))
        self.assertEqual(json.loads(w.read_text())["pending"], [])


class MVP(unittest.TestCase):
    def card(self, path, label, score, at="2026-01-05T09:37:00-05:00"):
        with open(path, "a") as f:
            f.write(json.dumps({"kind": "card", "mvp": {"at": at, "label": label, "score": score, "axes": "импульс X · стресс 45",
                                                        "waiting": ["стресс ≥ 60"], "modules": {"credit": 50.1}}}) + "\n")
            f.write(json.dumps({"kind": "sent", "to": "tg"}) + "\n")

    def test_change_message_with_why_and_regime_line(self):
        p = Path(tempfile.mkdtemp()) / "cards.jsonl"
        st = {}
        self.card(p, "Рост/рефляция", 47)
        self.assertIsNone(rw.mvp_change(st, NOW, p))                       # первая метка — без сообщения
        self.card(p, "Growth Scare", 41, "2026-01-05T09:58:00-05:00")
        msg = rw.mvp_change(st, NOW, p)
        self.assertIn("Режим MVP: Рост/рефляция → Growth Scare · Score 47 → 41", msg)
        self.assertIn("Почему: импульс X · стресс 45", msg)
        self.assertIn("ждём: стресс ≥ 60", msg)
        st["live"] = {"regime": "НЕЙТРАЛЬ"}
        self.assertEqual(rw.regime_line(st), "Финусловия live НЕЙТРАЛЬ · MVP Growth Scare 41")

    def test_stale_card_ignored(self):
        p = Path(tempfile.mkdtemp()) / "cards.jsonl"
        self.card(p, "Growth Scare", 41, "2026-01-05T06:00:00-05:00")       # 4 ч назад
        self.assertIsNone(rw.mvp_now(NOW, p))


if __name__ == "__main__":
    unittest.main()
