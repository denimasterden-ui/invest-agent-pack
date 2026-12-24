"""Тесты календаря макро-данных: python test_econ_calendar.py"""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import econ_calendar as ec

FEED = [
    {"title": "Retail Sales m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High"},
    {"title": "Core Retail Sales m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High"},
    {"title": "Retail Sales m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High"},  # фид дублирует
    {"title": "Flash Manufacturing PMI", "country": "USD", "date": "2026-12-16T09:45:00-05:00", "impact": "Low"},
    {"title": "Flash Services PMI", "country": "USD", "date": "2026-12-16T09:45:00-05:00", "impact": "Low"},
    {"title": "NAHB Housing Market Index", "country": "USD", "date": "2026-12-16T10:00:00-05:00", "impact": "Low"},
    {"title": "Philly Fed Manufacturing Index", "country": "USD", "date": "2026-12-17T08:30:00-05:00", "impact": "Medium"},
    {"title": "CPI y/y", "country": "EUR", "date": "2026-12-17T05:00:00-05:00", "impact": "High"},
]


class Calendar(unittest.TestCase):
    def test_pick_groups_by_time_keeps_pmi_drops_low_and_foreign(self):
        ev = {e["at"]: e for e in ec.pick(FEED)}
        self.assertEqual(sorted(ev), ["2026-12-16T08:30", "2026-12-16T09:45", "2026-12-17T08:30"])
        self.assertEqual(ev["2026-12-16T08:30"]["label"], "Retail Sales m/m · Core Retail Sales m/m")
        self.assertTrue(ev["2026-12-16T09:45"]["key"])      # PMI — белый список
        self.assertFalse(ev["2026-12-17T08:30"]["key"])     # Medium — в штаб, не в MVP

    def test_events_manual_wins_same_minute_and_key_filter(self):
        manual = [{"id": "retail-nov", "at": "2026-12-16T08:30", "label": "Розница", "expects": {"A": "x"}}]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "calendar.json"
            self.assertEqual(ec.events(manual, p), manual)   # файла нет — только ручные
            p.write_text(json.dumps(ec.pick(FEED)))
            ids = [e["id"] for e in ec.events(manual, p)]
            self.assertEqual(ids, ["retail-nov", "cal-2026-12-16T09:45", "cal-2026-12-17T08:30"])
            self.assertEqual([e["id"] for e in ec.events(manual, p, key_only=True)], ["retail-nov", "cal-2026-12-16T09:45"])

    def test_low_with_forecast_is_minor_and_keeps_numbers(self):
        feed = [{"title": "Richmond Manufacturing Index", "country": "USD", "date": "2026-12-22T10:15:00-05:00", "impact": "Low", "forecast": "4", "previous": "3"},
                {"title": "API Weekly Statistical Bulletin", "country": "USD", "date": "2026-12-22T16:30:00-05:00", "impact": "Low", "forecast": "", "previous": ""},
                {"title": "Core PCE Price Index m/m", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "High", "forecast": "0.2%", "previous": "0.3%"},
                {"title": "Durable Goods Orders m/m", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "Low", "forecast": "-0.7%", "previous": "0.2%"}]
        manual = [{"id": "pce", "at": "2026-12-23T08:30", "label": "PCE", "expects": {}}]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "calendar.json"
            p.write_text(json.dumps(ec.pick(feed)))
            self.assertEqual([e["id"] for e in ec.events(manual, p)], ["pce"])      # второстепенное ПЕРЕСЧЁТ не запускает
            evs = ec.events(manual, p, minor=True)
            rows = ec.show(evs, datetime(2026, 12, 22, 10, 25, tzinfo=ec.ET))
        self.assertEqual([(r["label"], r["released_min"]) for r in rows], [("Richmond Manufacturing Index", 10), ("PCE", None)])
        due = lambda h, m: [r["label"] for r in ec.show(evs, datetime(2026, 12, 23, h, m, tzinfo=ec.ET)) if r["due"]]
        self.assertEqual([due(8, 0), due(9, 43), due(10, 12)], [[], ["PCE"], []])       # первый Пульс берёт всё с утра
        self.assertEqual(rows[0]["data"], [{"title": "Richmond Manufacturing Index", "forecast": "4", "previous": "3"}])
        self.assertEqual([x["title"] for x in rows[1]["data"]], ["Core PCE Price Index m/m", "Durable Goods Orders m/m"])

    def test_whitelist_makes_low_claims_key(self):
        # 23.12: заявки шли в фиде как Low — второстепенные, ПЕРЕСЧЁТ штаба не запускали; ВВП/PCE/CPI/NFP ключевые всегда
        feed = [{"title": "Unemployment Claims", "country": "USD", "date": "2026-12-24T08:30:00-05:00", "impact": "Low", "forecast": "190K", "previous": "181K"},
                {"title": "Final GDP q/q", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "Medium"},
                {"title": "New Home Sales", "country": "USD", "date": "2026-12-23T10:00:00-05:00", "impact": "Low", "forecast": "655K"}]
        ev = {e["label"]: e for e in ec.pick(feed)}
        self.assertTrue(ev["Unemployment Claims"]["key"])
        self.assertFalse(ev["Unemployment Claims"]["minor"])
        self.assertTrue(ev["Final GDP q/q"]["key"])
        self.assertTrue(ev["New Home Sales"]["minor"])

    def test_merge_keeps_past_drops_old(self):
        old = [{"id": "cal-2026-10-01T08:30", "at": "2026-10-01T08:30"}, {"id": "cal-2026-12-10T08:30", "at": "2026-12-10T08:30"}]
        out = ec.merge(old, ec.pick(FEED), date(2026, 12, 16))
        self.assertEqual(out[0]["id"], "cal-2026-12-10T08:30")
        self.assertEqual(len(out), 4)


if __name__ == "__main__":
    unittest.main()
