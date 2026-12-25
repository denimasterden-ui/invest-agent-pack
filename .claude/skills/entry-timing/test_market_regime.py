"""Сценарные тесты светофора market_regime.py — без сети: yfinance подменён синтетическими рядами.

Запуск:  "$INVEST_PY" .claude/skills/entry-timing/test_market_regime.py -v
Каждый тест задаёт хвост рядов под сценарий гипотезы и проверяет цвета ламп и сводку трека.
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import market_regime as mr  # noqa: E402

N = 260
BASE = {"^GSPC": 6800, "^NDX": 24800, "^VIX": 30, "^VIX9D": 24.2, "^VIX3M": 20, "HYG": 76.4,
        "DX-Y.NYB": 104, "^TNX": 4.95, "^SOX": 8500, "SMH": 410, "SPY": 700, "NVDA": 135, "MU": 600,
        "DRAM": 34, "NBIS": 84, "CRWV": 40, "ANT": 87, "BIZD": 12, "GLD": 320, "RSP": 210, "IWD": 250,
        "IWF": 103, "KRE": 69, "ORCL": 190, "APLD": 25, "OWL": 15, "LQD": 108,
        "MRVL": 150, "COHR": 240, "VRT": 180, "DELL": 345, "AVGO": 330}


def series(base, tail=()):
    """Ровный ряд base, последние значения — tail."""
    return [base] * (N - len(tail)) + list(tail)


def ohlc(closes, volume=None, highs=None, opens=None, end=None):
    idx = (pd.date_range(end=end, periods=len(closes), freq="D") if end
           else pd.date_range("2025-11-01", periods=len(closes), freq="B"))
    return pd.DataFrame({"Open": opens or closes, "High": highs or closes, "Low": closes, "Close": closes,
                         "Volume": volume or [1e6] * len(closes)}, index=idx)


def curve_tail(values):
    """Хвост ^VIX9D при ^VIX3M = 20 → кривая VIX 9д/3м = values."""
    return [20 * v for v in values]


class Base(unittest.TestCase):
    def run_regime(self, overrides=None, state=None, capex=None, today=False, closed=False, revenue=None):
        """overrides: {тикер: DataFrame или список close}. Возвращает (статусы по имени, stdout, rows)."""
        end = pd.Timestamp(mr.datetime.now(mr.ET).date()) if today else None   # последний бар = сегодня
        frames = {t: ohlc(series(v), end=end) for t, v in BASE.items()}
        for t, v in (overrides or {}).items():
            frames[t] = v if isinstance(v, pd.DataFrame) else ohlc(v, end=end)

        class FakeTicker:
            def __init__(self, t):
                self.t = t

            def history(self, period=None, **_):
                return frames[self.t].copy()

        tmp = Path(self.tmp.name)
        if state is not None:
            (tmp / "state.json").write_text(json.dumps(state, ensure_ascii=False))
        out_json = tmp / "r.json"
        capex_file = tmp / "capex.json"   # по умолчанию файла нет — тесты не зависят от живого capex_signals.json
        if capex is not None:
            capex_file.write_text(json.dumps(capex, ensure_ascii=False))
        revenue_file = tmp / "revenue.json"   # по умолчанию файла нет
        if revenue is not None:
            revenue_file.write_text(json.dumps(revenue, ensure_ascii=False))
        buf = io.StringIO()
        with mock.patch.object(mr.yf, "Ticker", FakeTicker), mock.patch("tv_bars.load", lambda *a, **k: {}), \
                mock.patch.object(mr, "STATE", tmp / "state.json"), \
                mock.patch.object(mr, "JOURNAL", tmp / "journal.md"), \
                mock.patch.object(mr, "HISTORY", tmp / "history.jsonl"), \
                mock.patch.object(mr, "CAPEX_FILE", capex_file), \
                mock.patch.object(mr, "REVENUE_FILE", revenue_file), \
                mock.patch.object(mr, "session_closed", lambda: closed), \
                mock.patch.object(sys, "argv", ["market_regime.py", "--json", str(out_json)]), \
                mock.patch.dict("os.environ", {}, clear=False) as env, redirect_stdout(buf):
            env.pop("TG_BOT_TOKEN", None)
            mr.main()
        rows = json.loads(out_json.read_text())["rows"]
        return {r["name"]: r["status"] for r in rows}, buf.getvalue(), rows

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()


class TestPhase1(Base):
    def test_panic_now_all_red(self):
        """Сейчас (20.11): кривая 1.21 в первый раз, GLD обновляет минимумы, SPY/RSP падают → Ф1 0/3, пика нет."""
        st, out, _ = self.run_regime({
            "^VIX9D": series(24.2), "GLD": series(340, [335, 330, 325, 320]),
            "SPY": series(730, [720, 710, 700]), "RSP": series(215, [213, 211, 210])})
        self.assertEqual(st["Ф1 пик паники (ранний)"], "off")
        self.assertEqual(st["Ф1 конец · кривая VIX < 1.0"], "off")
        self.assertEqual(st["Ф1 конец · GLD перестал падать"], "off")
        self.assertEqual(st["Ф1 конец · RSP и SPY растут вместе (3 дн.)"], "off")
        self.assertIn("признаков конца 0/3, пик паники нет", out)

    def test_panic_peak_waiting_rollover(self):
        """Паника дошла до 1.40 и держится → 🟡 (пик ≥1.30, отката ≥0.15 ещё нет)."""
        st, _, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.2, 1.3, 1.4, 1.38]))})
        self.assertEqual(st["Ф1 пик паники (ранний)"], "wait")

    def test_panic_peak_rolled_over(self):
        """Пик 1.40 в волне, сейчас 1.22 (откат 0.18) → 🟢 ранний сигнал, сводка «пик паники ДА»."""
        st, out, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.3, 1.4, 1.3, 1.22]))})
        self.assertEqual(st["Ф1 пик паники (ранний)"], "on")
        self.assertIn("пик паники ДА", out)

    def test_intraday_rollover_is_only_provisional(self):
        """Сессия идёт: по закрытиям пик 1.40, вчера 1.38; внутри дня 1.20 → 🟡 + «предварительно 🟢» (мигание 23.11)."""
        tail = curve_tail([1.3, 1.4, 1.38, 1.2])
        st, _, rows = self.run_regime({"^VIX9D": series(24, tail)}, today=True, closed=False)
        self.assertEqual(st["Ф1 пик паники (ранний)"], "wait")
        shown = next(r for r in rows if r["name"] == "Ф1 пик паники (ранний)")["shown"]
        self.assertIn("по закрытию 1.38", shown)
        self.assertIn("предварительно 🟢", shown)

    def test_rollover_confirmed_after_close(self):
        """Тот же день после 16:30 ET — сегодняшний бар окончательный → 🟢."""
        tail = curve_tail([1.3, 1.4, 1.38, 1.2])
        st, _, rows = self.run_regime({"^VIX9D": series(24, tail)}, today=True, closed=True)
        self.assertEqual(st["Ф1 пик паники (ранний)"], "on")
        self.assertNotIn("внутри дня", next(r for r in rows if r["name"] == "Ф1 пик паники (ранний)")["shown"])

    def test_lower_peak_confirmed(self):
        """Волна 1.40 → откат 1.20 → повтор 1.25 (<1.30) → сейчас 1.12 (−0.13 от повтора) → 🟢 пик ниже прошлого."""
        st, _, rows = self.run_regime({"^VIX9D": series(24, curve_tail([1.3, 1.4, 1.2, 1.25, 1.12]))})
        self.assertEqual(st["Ф1 пик паники ниже прошлого"], "on")
        self.assertIn("повтор 1.25", next(r for r in rows if r["name"] == "Ф1 пик паники ниже прошлого")["shown"])

    def test_lower_peak_respike_as_strong(self):
        """Повторная волна снова дошла до 1.30+ → 🔴 паника не слабеет."""
        st, _, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.4, 1.2, 1.35, 1.3]))})
        self.assertEqual(st["Ф1 пик паники ниже прошлого"], "off")

    def test_lower_peak_respike_in_progress(self):
        """Повтор 1.25 ниже 1.30, но отката от него ещё нет → 🟡."""
        st, _, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.4, 1.2, 1.25]))})
        self.assertEqual(st["Ф1 пик паники ниже прошлого"], "wait")

    def test_lower_peak_needs_first_wave(self):
        """Кривая не доходила до 1.30 → 🟡, первой волны не было."""
        st, _, rows = self.run_regime()
        self.assertEqual(st["Ф1 пик паники ниже прошлого"], "wait")
        self.assertIn("первой волны ≥1.30 нет", next(r for r in rows if r["name"] == "Ф1 пик паники ниже прошлого")["shown"])

    def test_lower_peak_falling_is_not_respike(self):
        """Живой случай 20–24.11: 1.32 → 1.09 → 1.05 — просто снижение, повтора нет → 🟡."""
        st, _, rows = self.run_regime({"^VIX9D": series(24, curve_tail([1.32, 1.09, 1.05]))})
        self.assertEqual(st["Ф1 пик паники ниже прошлого"], "wait")
        self.assertIn("повтора нет", next(r for r in rows if r["name"] == "Ф1 пик паники ниже прошлого")["shown"])

    def test_intraday_flicker_back_keeps_confirmed_green(self):
        """Вчера по закрытию уже 🟢 (1.40 → 1.20); сегодня внутри дня 1.28 — цвет держится по закрытию."""
        tail = curve_tail([1.3, 1.4, 1.2, 1.28])
        st, _, _ = self.run_regime({"^VIX9D": series(24, tail)}, today=True, closed=False)
        self.assertEqual(st["Ф1 пик паники (ранний)"], "on")

    def test_weak_panic_does_not_signal(self):
        """Слабая волна (пик 1.25, откат к 1.05) — по бэктесту даёт слабый отскок → 🔴."""
        st, _, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.2, 1.25, 1.1, 1.05]))})
        self.assertEqual(st["Ф1 пик паники (ранний)"], "off")

    def test_old_wave_peak_outside_window(self):
        """Пик 1.40 был 10 сессий назад (прошлая волна) — не считается пиком текущей волны."""
        tail = curve_tail([1.4] + [1.2] * 9)
        st, _, _ = self.run_regime({"^VIX9D": series(24, tail)})
        self.assertNotEqual(st["Ф1 пик паники (ранний)"], "on")

    def test_phase1_end_confirmed(self):
        """Кривая 0.95, GLD 3 сессии без нового минимума, SPY и RSP в плюсе → 3/3, «Фаза 1 закончилась»."""
        gld = series(330, [310, 305, 300, 304, 306, 308])
        st, out, _ = self.run_regime({
            "^VIX9D": series(24, curve_tail([1.3, 1.1, 0.95])), "GLD": gld,
            "SPY": series(700, [690, 695, 700, 705]), "RSP": series(209, [207, 208, 209, 210])})
        for k in ("кривая VIX < 1.0", "GLD перестал падать", "RSP и SPY растут вместе (3 дн.)"):
            self.assertEqual(st[f"Ф1 конец · {k}"], "on", k)
        self.assertIn("Фаза 1 закончилась → ждём Ф2 3/3", out)

    def test_gld_shows_streak_and_last_low(self):
        """Случай 23.11: новый минимум 320.95 вчера, сегодня выше → 🔴, но подпись «1 из 3» и дата минимума, а не «обновил»."""
        st, _, rows = self.run_regime({"GLD": series(350, [341, 335, 320.95, 333])})
        self.assertEqual(st["Ф1 конец · GLD перестал падать"], "off")
        shown = next(r for r in rows if r["name"] == "Ф1 конец · GLD перестал падать")["shown"]
        self.assertIn("1 из 3 сессий без нового 10д-минимума", shown)
        self.assertIn("посл. новый минимум 320.95", shown)

    def test_phase1_lamps_show_dates(self):
        """Подписи несут даты баров: кривая, база 3-дневного счёта RSP/SPY, пик волны."""
        _, _, rows = self.run_regime({"^VIX9D": series(24, curve_tail([1.3, 1.4, 1.3, 1.22]))})
        by = {r["name"]: r["shown"] for r in rows}
        self.assertRegex(by["Ф1 конец · кривая VIX < 1.0"], r"\(бар \d\d\.\d\d\)")
        self.assertRegex(by["Ф1 конец · RSP и SPY растут вместе (3 дн.)"], r"^от закрытия \d\d\.\d\d: SPY")
        self.assertRegex(by["Ф1 пик паники (ранний)"], r"макс\. волны 1\.40 \(\d\d\.\d\d\)")

    def test_spy_up_alone_is_not_broad_rally(self):
        """SPY в плюсе, а RSP падает (отскок только мегакапов) → не 🟢, условие «вместе» не выполнено."""
        st, _, _ = self.run_regime({"SPY": series(700, [690, 695, 700, 705]),
                                    "RSP": series(212, [211, 210, 209, 208])})
        self.assertEqual(st["Ф1 конец · RSP и SPY растут вместе (3 дн.)"], "wait")

    def test_phase1_end_does_not_need_panic_peak(self):
        """Счётчик конца Ф1 не включает лампу «пик паники» (разные префиксы)."""
        st, out, _ = self.run_regime({"^VIX9D": series(19)})
        self.assertEqual(st["Ф1 конец · кривая VIX < 1.0"], "on")
        self.assertIn("признаков конца 1/3", out)


class TestStaleCurve(Base):
    def test_stale_vix9d_does_not_fake_panic_peak(self):
        """23.11: VIX9D отдан пятничным значением с сегодняшней датой, VIX3M и VIX свежие (−20%).
        Без защиты кривая 1.62 → ложный «пик волны». С защитой — кривая по прошлому дню и пометка ⏸."""
        _, out, rows = self.run_regime({
            "^VIX": series(30, [36, 28.8]), "^VIX9D": series(24, [40.7, 40.7]),
            "^VIX3M": series(20, [30.9, 25.1])})
        r = next(r for r in rows if r["name"] == "Кривая VIX 9д/3м")
        self.assertAlmostEqual(r["value"], 40.7 / 30.9, places=3)
        self.assertIn("⏸", r["shown"])
        self.assertIn("⏸", next(r for r in rows if r["name"] == "Ф1 пик паники (ранний)")["shown"])

    def test_fresh_curve_has_no_stale_mark(self):
        _, _, rows = self.run_regime({"^VIX": series(30, [36, 28.8]), "^VIX9D": series(24, [40.7, 30]),
                                      "^VIX3M": series(20, [30.9, 25.1])})
        r = next(r for r in rows if r["name"] == "Кривая VIX 9д/3м")
        self.assertNotIn("⏸", r["shown"])
        self.assertAlmostEqual(r["value"], 30 / 25.1, places=3)


class TestPhase2(Base):
    def test_path_2000(self):
        """Равные веса и стоимость обгоняют за 10 дней → путь 2000 2/2."""
        st, out, _ = self.run_regime({
            "SPY": series(760, [700] * 3), "RSP": series(212, [210] * 3),
            "IWF": series(115, [103] * 3), "IWD": series(252, [250] * 3)})
        self.assertEqual(st["Ф2·2000 · RSP сильнее SPY (10 дн.)"], "on")
        self.assertEqual(st["Ф2·2000 · стоимость IWD сильнее роста IWF (10 дн.)"], "on")
        self.assertIn("путь 2000 2/2", out)

    def test_leaders_lead_again(self):
        """Лидеры снова ведут (SPY и IWF обгоняют) → лампы пути 2000 красные."""
        st, out, _ = self.run_regime({
            "SPY": series(650, [700] * 3), "RSP": series(209, [210] * 3),
            "IWF": series(90, [103] * 3), "IWD": series(249, [250] * 3)})
        self.assertEqual(st["Ф2·2000 · RSP сильнее SPY (10 дн.)"], "off")
        self.assertEqual(st["Ф2·2000 · стоимость IWD сильнее роста IWF (10 дн.)"], "off")
        self.assertIn("путь 2000 0/2", out)

    def test_capex_holds(self):
        """SMH обгоняет SPY и ANT выше IPO $83 → «капекс держится 2/2»."""
        st, out, _ = self.run_regime({"SMH": series(380, [410] * 3), "ANT": series(90)})
        self.assertEqual(st["SMH сильнее SPY (10 дн.)"], "on")
        self.assertIn("капекс держится 2/2", out)

    def test_branch_2007_credit_tail(self):
        """HYG ниже годового минимума 75.5 и BIZD −12% → 2007 растяжек 3/4 (падение HYG зажигает и HYG/LQD)."""
        st, out, _ = self.run_regime({"HYG": series(77, [75.2]), "BIZD": series(12, [10.5])})
        self.assertEqual(st["Ф2·2007 · HYG над годовым минимумом"], "off")
        self.assertEqual(st["Ф2·2007 · BIZD/KRE просадка от 60д-макс."], "off")
        self.assertIn("2007 растяжек сработало 3/4", out)

    def test_branch_2007_yellow_is_not_fired(self):
        """Жёлтая лампа (BIZD −8%) не считается сработавшей растяжкой — регресс бага 20.11."""
        st, out, _ = self.run_regime({"BIZD": series(12, [11.04])})
        self.assertEqual(st["Ф2·2007 · BIZD/KRE просадка от 60д-макс."], "wait")
        self.assertIn("2007 растяжек сработало 0/4", out)


class TestBuildCredit(Base):
    def test_build_credit_basket_red(self):
        """ORCL и CRWV рушатся ниже 20д-минимума корзины → 🔴, растяжка 2007 считается."""
        st, out, rows = self.run_regime({"ORCL": series(190, [150]), "CRWV": series(40, [28])})
        self.assertEqual(st["Ф2·2007 · кредит стройки (ORCL/CRWV/APLD/OWL)"], "off")
        self.assertIn("2007 растяжек сработало 1/4", out)
        r = next(r for r in rows if r["name"].startswith("Ф2·2007 · кредит стройки"))
        self.assertIn("ORCL -21%", r["shown"])

    def test_build_credit_basket_green(self):
        st, _, _ = self.run_regime({"ORCL": series(190, [200] * 3)})
        self.assertEqual(st["Ф2·2007 · кредит стройки (ORCL/CRWV/APLD/OWL)"], "on")

    def test_hy_vs_ig_red(self):
        """HYG падает, LQD стоит → HYG/LQD ниже 20д-минимума → 🔴."""
        st, _, _ = self.run_regime({"HYG": series(76.4, [75.9])})
        self.assertEqual(st["Ф2·2007 · HY против IG (HYG/LQD)"], "off")

    def test_credit_events_from_file(self):
        capex = {"companies": [], "credit": [
            {"name": "ORCL в HY", "what": "агентство опускает ORCL ниже BBB-", "status": "watch",
             "news": [{"date": "2026-11-20", "text": "CDS 316 б.п.", "tone": "−"}]},
            {"name": "кредиты ЦОД ниже номинала", "what": "продажи ниже 90", "status": "hit", "verdict": "HSBC ~85"}]}
        st, out, rows = self.run_regime(capex=capex)
        self.assertEqual(st["Ф2·2007 · событие · ORCL в HY"], "wait")
        self.assertEqual(st["Ф2·2007 · событие · кредиты ЦОД ниже номинала"], "off")
        self.assertIn("2007 растяжек сработало 1/6", out)
        r = next(r for r in rows if r["name"] == "Ф2·2007 · событие · ORCL в HY")
        self.assertIn("20.11 (−) CDS 316", r["shown"])


class TestCapexGuides(Base):
    CAPEX = {"companies": [
        {"ticker": "ORCL", "what": "капекс FY27 $90–95B держат?", "status": "wait",
         "next_event": {"date": "2026-12-10", "approx": True, "label": "FQ2"},
         "news": [{"date": "2026-11-01", "text": "старое", "tone": "0"},
                  {"date": "2026-11-20", "text": "свежее", "tone": "+"}]},
        {"ticker": "META", "what": "капекс 2027", "status": "cut", "verdict": "режут: 2027 ниже 2026",
         "next_event": {"date": "2027-01-28", "label": "Q4"}},
        {"ticker": "MSFT", "what": "капекс 2027", "status": "hold", "verdict": "держат",
         "next_event": {"date": "2027-01-28", "label": "Q4"}}]}

    def test_guide_lamps_and_summary(self):
        st, out, rows = self.run_regime(capex=self.CAPEX)
        self.assertEqual(st["Ф2·гайд · ORCL"], "wait")
        self.assertEqual(st["Ф2·гайд · META"], "off")
        self.assertEqual(st["Ф2·гайд · MSFT"], "on")
        orcl = next(r for r in rows if r["name"] == "Ф2·гайд · ORCL")
        self.assertIn("ждём ~10.12 FQ2", orcl["shown"])
        self.assertIn("20.11 (+) свежее", orcl["shown"])   # последняя новость, а не первая
        self.assertIn("гайды: держат 1, режут 1, ждём 1", out)

    def test_guide_change_fires_changed(self):
        state = {"regimes": {}, "lights": {"Ф2·гайд · META": "wait"}, "warned": sorted(
            f"{d}|{k}" for d, _ in mr.EVENTS for k in ("5d", "day"))}
        _, out, _ = self.run_regime(capex=self.CAPEX, state=state)
        self.assertIn("CHANGED: Ф2·гайд · META 🟡 → 🔴", out)

    def test_no_file_no_guide_lamps(self):
        st, _, _ = self.run_regime()
        self.assertFalse(any(k.startswith("Ф2·гайд") for k in st))


class TestTracksAndChanges(Base):
    def test_financial_track_has_new_lamps(self):
        st, out, rows = self.run_regime()
        self.assertIn("BIZD · частный кредит", st)
        self.assertIn("GLD · делевередж", st)
        self.assertEqual(sum(r["track"] == mr.FIN for r in rows), 9)
        self.assertEqual(sum(r["track"] == mr.HYP for r in rows), 11)
        self.assertTrue(all(r["regime"] for r in rows))

    def test_gld_deleverage_red_below_20d_low(self):
        st, _, _ = self.run_regime({"GLD": series(330, [300])})
        self.assertEqual(st["GLD · делевередж"], "off")

    def test_risk_off_regime(self):
        """≥3 красных в треке → RISK-OFF."""
        _, out, _ = self.run_regime({"^GSPC": series(6800), "^VIX": series(35), "^VIX9D": series(24.2)})
        self.assertIn(f"{mr.FIN}: RISK-OFF", out)

    def test_changed_on_color_flip(self):
        """Прошлый прогон: пик паники 🔴 → сейчас 🟢 → строка CHANGED с этой лампой."""
        state = {"regimes": {}, "lights": {"Ф1 пик паники (ранний)": "off"}, "warned": []}
        _, out, _ = self.run_regime({"^VIX9D": series(24, curve_tail([1.3, 1.4, 1.3, 1.22]))}, state=state)
        self.assertIn("CHANGED: Ф1 пик паники (ранний) 🔴 → 🟢", out)

    def test_no_changed_for_new_lamp(self):
        """Лампы, которой не было в прошлом состоянии, не порождают CHANGED (первый прогон после деплоя)."""
        state = {"regimes": {}, "lights": {"VIX": "off"}, "warned": sorted(
            f"{d}|{k}" for d, _ in mr.EVENTS for k in ("5d", "day"))}
        _, out, _ = self.run_regime({"^VIX": series(35)}, state=state)
        self.assertNotIn("CHANGED", out)



class TestAiHeadline(Base):
    """24.12: 10:07 нейтральный → 10:37 рост на неподтверждённой NBIS. Вывод темы ИИ — только по подтверждённым лампам."""
    GREEN = {"SMH": series(410, [450]), "NVDA": series(135, [160]), "MU": series(680), "DRAM": series(34, [40]), "^SOX": series(8500, [9500])}

    def ai(self, nbis):
        """Прогон подряд с прошлым: (вывод, строки о теме ИИ)."""
        with mock.patch.object(mr, "CONFIRM", 2):
            _, out, rows = self.run_regime({**self.GREEN, "NBIS": series(84, [nbis])})
        journal = (Path(self.tmp.name) / "journal.md").read_text().split("- 20")[-1]
        return next(r["regime"] for r in rows if r["track"] == mr.AI), [x for x in journal.splitlines() if x.startswith(("  - ИИ-трек", "Предупреждение"))]

    def test_headline_waits_for_confirmation_and_says_why_once(self):
        up, down = 120, 60
        self.assertEqual(self.ai(down)[0], "НЕЙТРАЛЬ")
        self.assertEqual(self.ai(up), ("НЕЙТРАЛЬ", ["Предупреждение: ИИ-трек — NBIS 🟢, ещё не подтверждено, вывод прежний"]))
        self.assertEqual(self.ai(up), ("RISK-ON", ["  - ИИ-трек НЕЙТРАЛЬ → RISK-ON: NBIS 🔴 → 🟢"]))
        self.assertEqual(self.ai(up), ("RISK-ON", []))

    def test_flicker_never_reaches_headline(self):
        got = [self.ai(x)[0] for x in (60, 120, 60, 120, 60)]
        self.assertEqual(set(got), {"НЕЙТРАЛЬ"})


class TestEntryTrack(Base):
    """Трек «Вход: лопаты» (10.12.2026): макро-замок (финусловия 3/3 ИЛИ свежий гайд) + пробой бумаги."""
    EASY = {"DX-Y.NYB": series(104, [106] * 20 + [104]), "^TNX": series(4.8), "^VIX9D": series(19)}  # 3/3

    def lamp(self, rows, name):
        return next(r for r in rows if r["name"].startswith(name))

    def test_default_waits(self):
        """BASE: 10y 4.95 ≥ 4.90, кривая 1.21, пробоев нет → ЖДЁМ, финусловия ≤1/3 → 🔴."""
        st, out, rows = self.run_regime()
        self.assertEqual(self.lamp(rows, "Финусловия ослабли")["status"], "off")
        self.assertEqual(self.lamp(rows, "Гайд капекса подтвердил")["status"], "wait")
        self.assertEqual(self.lamp(rows, "Пробой бумаг")["regime"], "ЖДЁМ")
        self.assertIn("Вход: лопаты: ЖДЁМ — финусловия", out)

    def test_fin_eased_without_breakout(self):
        st, out, rows = self.run_regime(self.EASY)
        self.assertEqual(self.lamp(rows, "Финусловия ослабли")["status"], "on")
        self.assertIn("ЗАМОК ОТКРЫТ, ждём пробоя", out)

    def test_open_on_fin_and_breakout(self):
        st, out, rows = self.run_regime({**self.EASY, "MRVL": series(150, [170])})
        self.assertEqual(self.lamp(rows, "Пробой бумаг")["status"], "on")
        self.assertIn("выше триггера 1/5: MRVL", self.lamp(rows, "Пробой бумаг")["shown"])
        self.assertIn("Вход: лопаты: ОТКРЫТ", out)

    GUIDES = {"companies": [{"ticker": t, "what": "x", "status": "hold", "next_event": {"date": "2027-02-26", "label": "Q"}}
                            for t in ("DELL", "AVGO", "TSM")]}

    def test_guides_without_sector_reaction_wait(self):
        """10.12: DELL/AVGO/TSM «держат», но SMH ниже 20д — гайды рынок не развернули → 🟡, замок закрыт."""
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(440, [420])}, capex=self.GUIDES)
        g = self.lamp(rows, "Гайд капекса подтвердил")
        self.assertEqual(g["status"], "wait")
        self.assertIn("держат DELL, AVGO, TSM", g["shown"])
        self.assertIn("реакция SMH ✗", g["shown"])
        self.assertIn("Вход: лопаты: ЖДЁМ", out)

    def test_guides_with_sector_reaction_open(self):
        """SMH закрылся выше 20д после гайдов → 🟢, с пробоем MRVL — ОТКРЫТ."""
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(410, [450])}, capex=self.GUIDES)
        self.assertEqual(self.lamp(rows, "Гайд капекса подтвердил")["status"], "on")
        self.assertIn("Вход: лопаты: ОТКРЫТ — финусловия 0/3 · гайд +DELL,AVGO,TSM", out)

    def test_fresh_cut_blocks_guide(self):
        capex = {"companies": [
            {"ticker": "MU", "what": "x", "status": "hold", "next_event": {"date": "2027-03-20", "label": "FQ2"}},
            {"ticker": "ORCL", "what": "x", "status": "cut", "next_event": {"date": "2027-03-10", "label": "FQ3"}}]}
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(410, [450])}, capex=capex)
        self.assertEqual(self.lamp(rows, "Гайд капекса подтвердил")["status"], "off")
        self.assertIn("Вход: лопаты: ЖДЁМ", out)

    def test_state_change_fires_and_history_keeps_mvp_input(self):
        _, out, _ = self.run_regime({**self.EASY, "MRVL": series(150, [170])}, state={"entry": "ЖДЁМ"})
        self.assertIn("CHANGED: Вход: лопаты ЖДЁМ → ОТКРЫТ", out)
        h = json.loads((Path(self.tmp.name) / "history.jsonl").read_text().splitlines()[-1])
        self.assertNotIn("Вход: лопаты", h["regimes"])
        self.assertFalse(any(k.startswith("Финусловия ослабли") for k in h["lamps"]))
        self.assertEqual(h["entry"]["state"], "ОТКРЫТ")


class TestRevenueTrack(Base):
    """Трек «Доход ИИ» (10.12.2026): новая волна дохода у платящих — третий ключ замка «Вход: лопаты»."""
    def rev(self, **st):
        return {"items": [{"name": n, "what": "x", "status": v, "next_event": {"date": "2027-01-27", "approx": True, "label": "Q4"}}
                          for n, v in st.items()]}

    def lamp(self, rows, name):
        return next(r for r in rows if r["name"].startswith(name))

    def test_no_file_no_lamps(self):
        st, out, _ = self.run_regime()
        self.assertFalse(any(k.startswith("Доход ИИ · ") for k in st))
        self.assertIn("Доход ИИ: волна 0/0, разочарований 0", out)

    def test_wait_lamp_shows_next_event(self):
        _, _, rows = self.run_regime(revenue=self.rev(META="wait"))
        r = self.lamp(rows, "Доход ИИ · META")
        self.assertEqual(r["status"], "wait")
        self.assertIn("ждём ~27.01 Q4", r["shown"])

    def test_wave_with_sector_reaction_opens(self):
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(410, [450])},
                                       revenue=self.rev(META="wave", GOOGL="wait"))
        self.assertEqual(self.lamp(rows, "Доход ИИ подтвердил")["status"], "on")
        self.assertIn("Доход ИИ: волна 1/2: META, разочарований 0", out)
        self.assertIn("Вход: лопаты: ОТКРЫТ — финусловия 0/3 · гайд — · доход +META · пробоев 1/5", out)

    def test_wave_without_reaction_waits(self):
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(440, [420])}, revenue=self.rev(META="wave"))
        self.assertEqual(self.lamp(rows, "Доход ИИ подтвердил")["status"], "wait")
        self.assertIn("Вход: лопаты: ЖДЁМ", out)

    def test_miss_blocks_revenue_key(self):
        _, out, rows = self.run_regime({"MRVL": series(150, [170]), "SMH": series(410, [450])},
                                       revenue=self.rev(META="wave", OpenAI="miss"))
        self.assertEqual(self.lamp(rows, "Доход ИИ подтвердил")["status"], "off")
        self.assertIn("Вход: лопаты: ЖДЁМ", out)

    def test_change_fires_and_history_excludes_side_tracks(self):
        _, out, _ = self.run_regime(revenue=self.rev(META="wave"), state={"lights": {"Доход ИИ · META": "wait"}})
        self.assertIn("CHANGED: Доход ИИ · META 🟡 → 🟢", out)
        h = json.loads((Path(self.tmp.name) / "history.jsonl").read_text().splitlines()[-1])
        self.assertFalse(any(k.startswith("Доход ИИ") for k in h["lamps"]))
        self.assertIn("Доход ИИ · META", h["entry"]["lamps"])


class Hysteresis(unittest.TestCase):
    """Ретро 15.12: SOX 8 смен за день. Смена лампы — в «смены» только после N прогонов подряд."""
    def test_flip_flop_suppressed_and_steady_change_confirmed(self):
        cr = mr.confirm_lights
        seq = ["on", "wait", "on", "wait", "wait", "wait"]          # дребезг, потом устойчивый жёлтый
        prev, pend, flips = {}, {}, []
        for st in seq:
            prev, pend, f = cr(prev, pend, {"SOX": st}, 2)
            flips += f
        self.assertEqual(flips, [("SOX", "on", "wait")])          # одна смена вместо четырёх
        self.assertEqual(prev, {"SOX": "wait"})

    def test_n1_is_old_behaviour(self):
        prev, pend, flips = mr.confirm_lights({"SOX": "on"}, {}, {"SOX": "off", "NEW": "on"}, 1)
        self.assertEqual((prev, pend, flips), ({"SOX": "off", "NEW": "on"}, {}, [("SOX", "on", "off")]))

    def test_counters_follow_confirmed_lamps_not_raw(self):
        """Ретро 17.12: «признаков конца 2/3» в 10:07, строка смены RSP/SPY — только в 10:37. Счётчик ждёт подтверждения."""
        base = {"SMH сильнее SPY (10 дн.)": "on", "ANT против IPO": "off", "Ф1 пик паники (ранний)": "off",
                "Ф1 конец · кривая VIX < 1.0": "on", "Ф1 конец · GLD перестал падать": "on",
                "Ф1 конец · RSP и SPY растут вместе (3 дн.)": "off"}
        raw = dict(base, **{"Ф1 конец · RSP и SPY растут вместе (3 дн.)": "on"})
        prev, pend, flips = mr.confirm_lights(base, {}, raw, 2)      # 1-й прогон с новым цветом
        self.assertEqual(flips, [])
        self.assertIn("признаков конца 2/3", mr.hyp_line(prev))
        prev, pend, flips = mr.confirm_lights(prev, pend, raw, 2)    # 2-й — смена и счётчик вместе
        self.assertEqual(len(flips), 1)
        self.assertIn("Фаза 1 закончилась → ждём Ф2 3/3", mr.hyp_line(prev))
        self.assertIn("капекс держится 1/2", mr.hyp_line(prev))


class CountMoves(unittest.TestCase):
    """Ретро 21.12: ИИ-трек 8→9 в 16:37 без объяснения — счёт сдвинула SOX, смена ещё не подтверждена."""
    def rows(self, **st):
        return [{"track": mr.AI, "name": n, "status": s} for n, s in st.items()]

    def test_names_lamp_behind_count(self):
        self.assertEqual(mr.count_moves(self.rows(SOX="on", NVDA="on"), {"SOX": "wait", "NVDA": "on"}, {"SOX": ["on", 1]}, mr.AI),
                         "ИИ-трек 1→2: SOX 🟢 (ещё не подтверждена)")

    def test_same_count_or_first_run_silent(self):
        self.assertIsNone(mr.count_moves(self.rows(SOX="on"), {"SOX": "on"}, {}, mr.AI))
        self.assertIsNone(mr.count_moves(self.rows(SOX="on"), None, {}, mr.AI))


class HygDividend(Base):
    def test_year_low_shifts_by_dividend_after_set_date(self):
        name = "Ф2·2007 · HYG над годовым минимумом"
        plain = ohlc(series(75.3))
        paid = plain.copy()
        paid["Dividends"] = 0.0
        paid.iloc[-1, paid.columns.get_loc("Dividends")] = 0.421
        with mock.patch.object(mr, "HYG_LOW_SET", "2000-01-01"):
            self.assertEqual(self.run_regime({"HYG": plain})[0][name], "off")    # 75.3 < 75.5
            self.assertEqual(self.run_regime({"HYG": paid})[0][name], "wait")    # уровень стал 75.08


if __name__ == "__main__":
    unittest.main()
