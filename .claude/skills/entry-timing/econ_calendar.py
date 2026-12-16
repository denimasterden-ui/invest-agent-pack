"""Календарь макро-данных США из фида Forex Factory (недельный JSON, без авторизации) — 16.12.2026.

Ручной календарь штаба (hq.json) ловит только то, что вписали руками: 15.12 пропущен PPI, 16.12 — flash PMI.
Раз в день: python econ_calendar.py → CALENDAR_FILE (по умолчанию ~/.cache/invest-regime/calendar.json).
Потребители подмешивают события через events(): ручное событие в то же время главнее.

Отбор: важность High/Medium + белый список (flash PMI в фиде помечен Low, а рынок его ждёт).
key = High или белый список — их же берёт MVP режима (сообщения «Реакция»/«Итог дня»).
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CAL = Path(os.environ.get("CALENDAR_FILE", Path.home() / ".cache/invest-regime/calendar.json"))
KEEP_DAYS = 30
WHITELIST = ("PMI", "ISM")


def pick(feed):
    """Сырые строки фида → события, сгруппированные по времени выхода (ET, без зоны, как в hq.json)."""
    groups = {}
    for r in feed:
        if r.get("country") != "USD":
            continue
        listed = any(w in r["title"] for w in WHITELIST)
        if r.get("impact") not in ("High", "Medium") and not listed:
            continue
        at = datetime.fromisoformat(r["date"]).strftime("%Y-%m-%dT%H:%M")   # фид уже в ET
        g = groups.setdefault(at, {"id": f"cal-{at}", "at": at, "titles": [], "key": False})
        if r["title"] not in g["titles"]:
            g["titles"].append(r["title"])
            g["key"] |= r["impact"] == "High" or listed
    return [{"id": g["id"], "at": g["at"], "label": " · ".join(g["titles"]), "expects": {}, "key": g["key"], "auto": True}
            for g in sorted(groups.values(), key=lambda g: g["at"])]


def merge(old, new, today):
    """Новые события поверх старых (по id), старше KEEP_DAYS — выкинуть."""
    lo = (today - timedelta(days=KEEP_DAYS)).isoformat()
    out = {e["id"]: e for e in old if e["at"] >= lo}
    out.update({e["id"]: e for e in new})
    return sorted(out.values(), key=lambda e: e["at"])


def events(manual, path=None, key_only=False):
    """Ручные события + календарь; авто-событие в ту же минуту, что ручное, отбрасывается."""
    path = Path(path or CAL)
    if not path.exists():
        return list(manual)
    taken = {e["at"] for e in manual}
    auto = [e for e in json.loads(path.read_text()) if e["at"] not in taken and (e["key"] or not key_only)]
    return sorted(list(manual) + auto, key=lambda e: e["at"])


def main():
    req = urllib.request.Request(FEED, headers={"User-Agent": "Mozilla/5.0"})
    new = pick(json.load(urllib.request.urlopen(req, timeout=30)))
    old = json.loads(CAL.read_text()) if CAL.exists() else []
    out = merge(old, new, datetime.now().date())
    CAL.parent.mkdir(parents=True, exist_ok=True)
    CAL.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(f"календарь: {len(new)} событий недели, всего {len(out)} → {CAL}")


if __name__ == "__main__":
    sys.exit(main())
