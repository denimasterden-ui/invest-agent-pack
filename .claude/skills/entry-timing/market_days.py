"""Биржевые дни NYSE: праздники и короткие дни — один список на весь контур (nyse.com/markets/hours-calendars).

  python market_days.py     # для shell: closed | 1300 | 1600 — закрытие сегодня по ET

На 2028 год список дополнить: test_market_days.py упадёт, когда до конца списка останется меньше 60 дней.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24")}
SHORT = {date.fromisoformat(d) for d in ("2026-12-24", "2027-11-26")}      # закрытие в 13:00 ET
LAST = date(2027, 12, 31)


def is_open(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def at_close(hm, d):
    """Время, привязанное к закрытию (16:00, 15:30, 16:50…): в короткий день на 3 часа раньше."""
    return f"{int(hm[:2]) - 3:02d}{hm[2:]}" if d in SHORT else hm


def next_open(d):
    """Ближайший торговый день после d."""
    d += timedelta(days=1)
    while not is_open(d):
        d += timedelta(days=1)
    return d


def last_session(now):
    """Последняя завершённая сессия (через 10 минут после закрытия)."""
    d = now.date()
    if not (is_open(d) and f"{now:%H:%M}" >= at_close("16:10", d)):
        d -= timedelta(days=1)
        while not is_open(d):
            d -= timedelta(days=1)
    return d


if __name__ == "__main__":
    today = datetime.now(ZoneInfo("America/New_York")).date()
    print(at_close("16:00", today).replace(":", "") if is_open(today) else "closed")
