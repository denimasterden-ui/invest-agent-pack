"""Биржевые дни NYSE: праздники и короткие дни — один список на весь контур (nyse.com/markets/hours-calendars).

  python market_days.py     # для shell: closed | 1300 | 1600 — закрытие сегодня по ET

На 2028 год список дополнить: test_market_days.py упадёт, когда до конца списка останется меньше 60 дней.
"""
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24")}
SHORT = {date.fromisoformat(d) for d in ("2026-12-24", "2027-11-26")}      # закрытие в 13:00 ET
LAST = date(2027, 12, 31)
ET = ZoneInfo("America/New_York")
LOCAL = timezone(timedelta(hours=8), "UTC+8")      # время Дениса — одна настройка на весь контур
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")
W = r"(понедельник\w*|вторник\w*|сред[аыуе]|четверг\w*|пятниц\w+|суббот\w+|воскресень\w|пн|вт|ср|чт|пт|сб|вс)\b"
D = rf"(\d\d\.\d\d(?:\.\d{{4}})?(?![\d%])|\d{{1,2}} (?:{'|'.join(MONTHS)}))"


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


def session_day(et):
    """Сессия, которая идёт или будет следующей: после закрытия и в выходные — ближайший торговый день."""
    d = et.date()
    return d if is_open(d) and et.strftime("%H:%M") < at_close("16:00", d) else next_open(d)


def clock(t):
    """«13:00 ET · 02:00 UTC+8» — время печатают команды, Claude его не считает."""
    return f"{t.astimezone(ET):%H:%M} ET · {t.astimezone(LOCAL):%H:%M %Z}"


def session(d):
    """Торговый день словами: дата, день недели, часы ET и местные."""
    close = at_close("16:00", d)
    a, b = (datetime.combine(d, datetime.strptime(x, "%H:%M").time(), ET) for x in ("09:30", close))
    return {"date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()], "open": clock(a), "close": clock(b),
            "text": f"{WEEKDAYS[d.weekday()]} {d:%d.%m}, 09:30–{close} ET ({a.astimezone(LOCAL):%H:%M}–{b.astimezone(LOCAL):%H:%M %Z})"
                    + (", короткий день" if d in SHORT else "")}


def wrong_dates(text, now):
    """Дни недели, не совпавшие с датой рядом: «Пятница 26.12» → ["«Пятница 26.12»: 26.12 — суббота"]. Год — ближайший к now."""
    out, found = [], [(m[0], m[1], m[2]) for m in re.finditer(rf"\b{W}\.?,? {D}", text, re.I)]
    found += [(m[0], m[2], m[1]) for m in re.finditer(rf"\b{D}(?:,? |,? \(){W}\)?(?!\.?,? \d)", text, re.I)]
    for whole, word, day in found:
        d, m = (day[:2], day[3:5]) if "." in day else (day.split()[0], MONTHS.index(day.split()[1].lower()) + 1)
        try:
            years = [int(day[6:])] if len(day) == 10 and "." in day else [now.year - 1, now.year, now.year + 1]
            got = min((date(y, int(m), int(d)) for y in years), key=lambda x: abs((x - now.date()).days))
        except ValueError:                               # «31.02», «45.30» — не дата
            continue
        n = ("пн", "вт", "ср", "чт", "пт", "сб", "вс").index(word.lower()) if len(word) == 2 else \
            next(i for i, x in enumerate(WEEKDAYS) if x[:4] == word.lower()[:4])
        if got.weekday() != n:
            out.append(f"«{whole}»: {got:%d.%m} — {WEEKDAYS[got.weekday()]}")
    return out


def last_session(now):
    """Последняя завершённая сессия (через 10 минут после закрытия)."""
    d = now.date()
    if not (is_open(d) and f"{now:%H:%M}" >= at_close("16:10", d)):
        d -= timedelta(days=1)
        while not is_open(d):
            d -= timedelta(days=1)
    return d


if __name__ == "__main__":
    today = datetime.now(ET).date()
    print(at_close("16:00", today).replace(":", "") if is_open(today) else "closed")
