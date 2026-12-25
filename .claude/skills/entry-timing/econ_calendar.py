"""Календарь макро-данных США из фида Forex Factory (недельный JSON, без авторизации) — 16.12.2026.

Ручной календарь штаба (hq.json) ловит только то, что вписали руками: 15.12 пропущен PPI, 16.12 — flash PMI.
Раз в день: python econ_calendar.py → CALENDAR_FILE (по умолчанию ~/.cache/invest-regime/calendar.json).
Потребители подмешивают события через events(): ручное событие в то же время главнее.

Берём все события США, у которых есть прогноз, плюс High/Medium и белый список. key = High или белый список — их берёт
MVP режима. minor = только Low: в календарь и сверку «факт против прогноза» идут, ПЕРЕСЧЁТ штаба не запускают
(22–23.12 так терялись Richmond Fed, Durable Goods, New Home Sales, заявки на пособия).
data — прогноз и прошлое значение по каждому показателю. Факта в фиде нет: его ищет Claude после выхода.

  python econ_calendar.py          # обновить из фида
  python econ_calendar.py show     # JSON: now, next_session, known_until — до какого дня календарь известен, events — от сегодня
                                   # до следующей сессии + 7 дней: время ET и местное, «вышло N мин назад» / «ждём»
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import LOCAL, clock, session, session_day

ET = ZoneInfo("America/New_York")
FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CAL = Path(os.environ.get("CALENDAR_FILE", Path.home() / ".cache/invest-regime/calendar.json"))
KEEP_DAYS = 30
WHITELIST = ("PMI", "ISM", "GDP", "PCE", "CPI", "PPI", "Unemployment Claims", "Non-Farm", "Retail Sales")


def pick(feed):
    """Сырые строки фида → события, сгруппированные по времени выхода (ET, без зоны, как в hq.json)."""
    groups = {}
    for r in feed:
        if r.get("country") != "USD":
            continue
        listed = any(w in r["title"] for w in WHITELIST)
        big = r.get("impact") in ("High", "Medium") or listed
        if not big and not (r.get("impact") == "Low" and r.get("forecast")):
            continue
        at = datetime.fromisoformat(r["date"]).strftime("%Y-%m-%dT%H:%M")   # фид уже в ET
        g = groups.setdefault(at, {"id": f"cal-{at}", "at": at, "titles": [], "small": [], "data": [], "key": False})
        if r["title"] not in g["titles"] + g["small"]:
            g["titles" if big else "small"].append(r["title"])
            g["data"].append({"title": r["title"], "forecast": r.get("forecast") or None, "previous": r.get("previous") or None})
            g["key"] |= r["impact"] == "High" or listed
    return [{"id": g["id"], "at": g["at"], "label": " · ".join(g["titles"] or g["small"]), "expects": {}, "key": g["key"],
             "minor": not g["titles"], "data": g["data"], "auto": True}
            for g in sorted(groups.values(), key=lambda g: g["at"])]


def merge(old, new, today):
    """Новая загрузка заменяет свою неделю целиком: релиз могли перенести. Старше KEEP_DAYS — выкинуть."""
    lo = (today - timedelta(days=KEEP_DAYS)).isoformat()
    end = known_until(new)
    start = end and end - timedelta(days=6)
    return sorted([e for e in old if e["at"] >= lo and not (end and start.isoformat() <= e["at"][:10] <= end.isoformat())] + new, key=lambda e: e["at"])


def known_until(auto):
    """Суббота последней загруженной недели: фид отдаёт только текущую, с воскресенья по субботу."""
    if not auto:
        return None
    d = datetime.fromisoformat(max(e["at"] for e in auto)).date()
    return d + timedelta(days=(5 - d.weekday()) % 7)


def events(manual, path=None, key_only=False, minor=False):
    """Ручные события + календарь; авто-событие в ту же минуту, что ручное, отдаёт ему прогнозы и отбрасывается.
    minor=True — вместе с второстепенными (для показа, не для ПЕРЕСЧЁТА)."""
    path = Path(path or CAL)
    if not path.exists():
        return list(manual)
    cal = json.loads(path.read_text())
    data = {e["at"]: e.get("data") for e in cal if e.get("data")}
    taken = {e["at"] for e in manual}
    auto = [e for e in cal if e["at"] not in taken and (e["key"] or not key_only) and (minor or not e.get("minor"))]
    return sorted([{**e, "data": data[e["at"]]} if e["at"] in data else e for e in manual] + auto, key=lambda e: e["at"])


def show(evs, now, days=2):
    """События от сегодня на days дней вперёд: время, показатели с прогнозом, вышло или ждём."""
    out = []
    for e in evs:
        at = datetime.fromisoformat(e["at"]).replace(tzinfo=now.tzinfo)
        if not 0 <= (at.date() - now.date()).days <= days:
            continue
        ago = int((now - at).total_seconds() // 60)
        out.append({"id": e["id"], "at": e["at"], "local": f"{at.astimezone(LOCAL):%d.%m %H:%M %Z}", "label": e["label"], "minor": e.get("minor", False),
                    "due": 0 <= ago <= 60 or (ago >= 0 and at.date() == now.date() and now.strftime("%H:%M") < "10:00"),
                    "status": f"вышло {ago} мин назад" if ago >= 0 else "ждём", "released_min": ago if ago >= 0 else None,
                    "data": e.get("data") or [], "expects": e.get("expects") or {}})
    return out


def report(manual, now, path=None):
    """Для Сводки, Пульса и Итога: следующая сессия, до какого дня календарь известен, события до неё + 7 дней."""
    path, nxt = Path(path or CAL), session_day(now)
    until = known_until(json.loads(path.read_text())) if path.exists() else None
    return {"now": clock(now), "next_session": session(nxt), "known_until": until and until.isoformat(),
            "events": show(events(manual, path, minor=True), now, (nxt - now.date()).days + 7)}


def main():
    if sys.argv[1:2] == ["show"]:
        hq = json.loads(Path(__file__).with_name("hq.json").read_text())
        print(json.dumps(report(hq["events"], datetime.now(ET)), ensure_ascii=False, indent=1))
        return
    req = urllib.request.Request(FEED, headers={"User-Agent": "Mozilla/5.0"})
    new = pick(json.load(urllib.request.urlopen(req, timeout=30)))
    old = json.loads(CAL.read_text()) if CAL.exists() else []
    out = merge(old, new, datetime.now().date())
    CAL.parent.mkdir(parents=True, exist_ok=True)
    CAL.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(f"календарь: {len(new)} событий недели, всего {len(out)} → {CAL}")


if __name__ == "__main__":
    sys.exit(main())
