"""Тесты «Куда смотреть» и свечей TV — без сети.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_focus.py -v"""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import focus  # noqa: E402
import premarket as pm  # noqa: E402
import tv_bars  # noqa: E402

NOW = datetime(2026, 12, 23, 7, 45, tzinfo=pm.ET)
DAYS = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]


def bars(last, vol, usual=1000.0):
    """7 сессий около 100 (±1%) и премаркет 23.12: последняя цена last, объём свечи vol против обычного usual."""
    out = []
    for k, d in enumerate([*DAYS, "2026-12-23"]):
        for t in pd.date_range(f"{d} 07:00", f"{d} 15:55", freq="5min", tz="America/New_York"):
            today = d == "2026-12-23"
            c = last if today else 100 + k % 2
            out.append((t, c, vol if today else usual))
    i, c, v = zip(*out)
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": v}, index=pd.DatetimeIndex(i))


class Focus(unittest.TestCase):
    def test_moving_on_volume_first_and_linked_from_headlines(self):
        B = {"SPCX": bars(104.0, 3e4), "NVDA": bars(100.2, 9e3, 9e3), "KO": bars(100.0, 9e3, 9e3), "SPY": bars(110.0, 9e4)}
        items = [{"id": "a", "title": "SpaceX to buy Nvidia chips", "keys": ["NVDA"], "n": 27}, {"id": "b", "title": "SpaceX deal", "keys": ["NVDA"], "n": 3}]
        got = focus.pick(B, items, NOW, {"SPCX": ["SpaceX"]}, {"SPCX", "NVDA", "KO"})
        self.assertEqual(got[0]["ticker"], "SPCX")
        self.assertEqual([h["n"] for h in got[0]["headlines"]], [27, 3])
        self.assertEqual([x["ticker"] for x in got[0]["linked"]], ["NVDA"])
        self.assertNotIn("SPY", [x["ticker"] for x in got])            # индексы — не идеи

    def test_quiet_morning_gives_nothing(self):                         # 24.12: никто не двигался, а блок набрал пятёрку
        items = [{"id": "a", "title": "SpaceX to buy Nvidia chips", "keys": ["SPCX", "NVDA"], "n": 27}]
        self.assertEqual(focus.pick({"SPCX": bars(100.3, 3e4), "BTC-USD": bars(104.0, 3e4)}, items, NOW), [])

    def test_market_scan_keeps_big_or_listed_common_stocks(self):
        row = lambda t, chg, vol, cap, ex="NYSE", spec=("common",): {"d": [t, f"{t} Materials Corp Class A", 10.0, chg, vol, cap, "Metals", ex, list(spec)]}
        raw = {"data": [row("MP", -5.2, 5e5, 7e9), row("CRML", -7.0, 3e5, 7e8), row("TINY", 26, 5e6, 3e8), row("FLAT", .4, 5e6, 7e9), row("THIN", 9, 1e3, 7e9),
                        row("IMBBY", 6, 5e5, 3e10, "OTC"), row("FHN/PH", -2, 5e5, 9e9), row("PREF", -2, 5e5, 9e9, spec=("preferred",)), row("ADR", 3, 5e5, 9e9, spec=("",))]}
        got = focus.parse(raw, {"CRML"})
        self.assertEqual(list(got), ["MP", "CRML", "ADR"])
        self.assertEqual(got["MP"], {"name": "MP Materials", "industry": "Metals", "cap_bln": 7.0})

    def test_off_list_name_and_yesterday_are_marked(self):
        items = [{"id": "a", "title": "MP Materials falls on truce", "keys": ["Пошлины"], "n": 3}, {"id": "b", "title": "Tariffs", "keys": ["Пошлины"], "n": 9}]
        x, = focus.pick({"MP": bars(96.0, 3e4)}, items, NOW, {}, {"KO"}, {"MP": {"name": "MP Materials", "industry": "Metals", "cap_bln": 7.0}}, {"MP": "сделка"})
        self.assertEqual((x["listed"], x["industry"], x["yesterday"], [h["id"] for h in x["headlines"]]), (False, "Metals", "сделка", ["a"]))
        self.assertAlmostEqual(x["prev_pct"], -.99, delta=.01)

    def test_future_bars_and_thin_volume_ignored(self):
        self.assertAlmostEqual(focus.move(bars(104.0, 3e4), NOW)["rvol"], 30, delta=.1)
        self.assertEqual(focus.pick({"X": bars(104.0, 10.0)}, [], NOW), [])

    def test_short_day_close_is_previous_close(self):                   # 24.12 закрытие в 13:00, дальше — постмаркет
        i = pd.DatetimeIndex(["2026-12-24 12:55", "2026-12-24 15:00", "2026-12-28 07:45"], tz="America/New_York")
        m = pm.moves(pd.DataFrame({"A": [100.0, 120.0, 101.0]}, index=i), date(2026, 12, 28))
        self.assertEqual((m["A"]["prev_close"], m["A"]["chg_pct"]), (100.0, 1.0))

    def test_evening_open_daily_bar_belongs_to_next_session(self):      # US10Y: свеча «16.12 19:00» — это 17.12
        t = lambda s: pd.Timestamp(s, tz="America/New_York").timestamp()
        d = tv_bars.to_frame([[t("2026-12-16 19:00"), 5, 5, 5, 4.99], [t("2026-12-18 09:30"), 5, 5, 5, 4.98]], "1D")
        self.assertEqual([str(x.date()) for x in d.index], ["2026-12-17", "2026-12-18"])

    def test_swap_fills_lost_session_keeps_dividends_and_short_history(self):     # 23.12: в Yahoo не было 22.12
        from unittest import mock
        ix = lambda *d: pd.DatetimeIndex([f"2026-12-{x}" for x in d]).tz_localize("America/New_York")
        yh = pd.DataFrame({"Close": [1.0, 3.0], "Dividends": [.4, 0.0]}, index=ix(21, 23))
        tv = pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=ix(21, 22, 23))
        d = {"HYG": yh, "ANT": pd.concat([yh] * 5), "0001.HK": yh}
        with mock.patch.object(tv_bars, "load", lambda ts, *a, **k: {"HYG": tv, "ANT": tv}):
            self.assertEqual(tv_bars.swap(d, 252), ["HYG"])
        self.assertEqual((list(d["HYG"].Close), list(d["HYG"].Dividends)), ([1, 2, 3], [.4, 0, 0]))
        self.assertIs(d["0001.HK"], yh)

    def test_tv_rows_to_frame(self):
        t = pd.Timestamp("2026-12-23 09:30", tz="America/New_York").timestamp()
        d = tv_bars.to_frame([[t, 1, 2, .5, 1.5, 10], [t, 1, 2, .5, 1.6, 12], [t + 300, 1, 1, 1, 1]], "5")
        self.assertEqual((len(d), d.Close.iloc[0], d.Volume.iloc[1], f"{d.index[0]:%H:%M}"), (2, 1.6, 0, "09:30"))


if __name__ == "__main__":
    unittest.main()
