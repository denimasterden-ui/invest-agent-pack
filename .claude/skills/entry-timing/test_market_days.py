"""Биржевые дни: праздники, короткий день, запас списка.  Запуск: "$INVEST_PY" .claude/skills/entry-timing/test_market_days.py -v"""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import health  # noqa: E402
import market_days as md  # noqa: E402
import market_regime  # noqa: E402
import regime_mcp  # noqa: E402
import rt_watch  # noqa: E402

XMAS_EVE, XMAS, NY = date(2026, 12, 24), date(2026, 12, 25), date(2027, 1, 1)


def et(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=md.ZoneInfo("America/New_York"))


class MarketDays(unittest.TestCase):
    def test_calendar(self):
        self.assertTrue(md.is_open(XMAS_EVE))
        self.assertFalse(md.is_open(XMAS) or md.is_open(NY) or md.is_open(date(2026, 12, 26)))
        self.assertEqual(md.next_open(XMAS_EVE), date(2026, 12, 28))
        self.assertEqual((md.at_close("16:00", XMAS_EVE), md.at_close("16:00", date(2026, 12, 23))), ("13:00", "16:00"))

    def test_next_session_and_local_time(self):
        s = md.session(md.session_day(et(XMAS_EVE, 13, 55)))
        self.assertEqual((s["date"], s["weekday"], s["text"]), ("2026-12-28", "понедельник", "понедельник 28.12, 09:30–16:00 ET (22:30–05:00 UTC+8)"))
        self.assertEqual(md.session(XMAS_EVE)["text"], "четверг 24.12, 09:30–13:00 ET (22:30–02:00 UTC+8), короткий день")
        self.assertEqual(md.session_day(et(XMAS_EVE, 8)), XMAS_EVE)
        self.assertEqual(md.clock(et(XMAS_EVE, 13)), "13:00 ET · 02:00 UTC+8")

    def test_weekday_must_match_the_date(self):
        now = et(XMAS_EVE, 13, 55)
        bad = lambda text: md.wrong_dates(text, now)
        self.assertEqual(bad("25.12 биржа закрыта. Пятница 26.12: обычный ход 7388–7478."), ["«Пятница 26.12»: 26.12 — суббота"])
        self.assertEqual(bad("понедельник, 28.12 · 28.12 (пн) · в четверг 24 декабря · до пятницы 01.01 · 30.12, среда"), [])
        self.assertEqual(bad("28.12 (вторник)"), ["«28.12 (вторник)»: 28.12 — понедельник"])
        self.assertEqual(bad("в среду 31 декабря"), ["«среду 31 декабря»: 31.12 — четверг"])
        self.assertEqual(bad("24.12, пятница 25.12"), [])                      # день недели относится к дате после него
        self.assertEqual(bad("в пятницу 10.05% и 5.03, среда без даты, четверг 7431.12"), [])

    def test_list_not_running_out(self):
        self.assertGreater(md.LAST - date.today(), timedelta(days=60), "дополни HOLIDAYS и SHORT на следующий год")

    def test_health_silent_on_holiday(self):
        for d in (XMAS, NY):
            self.assertEqual(health.checks(et(d, 12).astimezone(timezone.utc), {}), [])

    def test_bar_is_final_after_short_close(self):
        for d, h, m, want in ((XMAS_EVE, 13, 0, False), (XMAS_EVE, 13, 30, True), (XMAS, 11, 0, True),
                              (date(2026, 12, 23), 13, 30, False), (date(2026, 12, 23), 16, 30, True)):
            with patch.object(market_regime, "datetime") as dt:
                dt.now.return_value = et(d, h, m)
                self.assertEqual(market_regime.session_closed(), want, (d, h, m))

    def test_next_session_and_slots(self):
        self.assertEqual(rt_watch.session_day(et(XMAS_EVE, 12)), XMAS_EVE)
        self.assertEqual(rt_watch.session_day(et(XMAS_EVE, 13)), date(2026, 12, 28))
        self.assertEqual(regime_mcp.session_day(et(XMAS_EVE, 14)), date(2026, 12, 28))
        self.assertEqual(f"{regime_mcp.slots(XMAS_EVE)[-1]:%H:%M}", "13:37")
        self.assertEqual(f"{regime_mcp.slots(date(2026, 12, 23))[-1]:%H:%M}", "16:37")


if __name__ == "__main__":
    unittest.main()
