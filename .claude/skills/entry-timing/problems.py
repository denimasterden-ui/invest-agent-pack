"""Очередь проблем контура (без LLM): причина, исполнитель, срок, проверка — вместо списка жалоб.

  python problems.py [show]        # JSON: queue — по порядку, ready — можно закрыть, closed — сколько закрыто
  python problems.py update        # JSON-список на stdin: новая запись, повтор {id, seen: [день]} или {id, status[, day]}

Правила: в работе не больше 3; «закрыто» — только из «выкачено, наблюдаем» после 3 сессий без повтора; повтор возвращает
запись в очередь; с третьего повтора она выше новых функций. Файл — PROBLEMS_FILE, вне пака.
"""
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import is_open, last_session

ET = ZoneInfo("America/New_York")
FILE = Path(os.environ.get("PROBLEMS_FILE", Path.home() / ".cache/invest-regime/problems.json"))
WAIT, WORK, LIVE, CLOSED = STATUSES = ("в очереди", "в работе", "выкачено, наблюдаем", "закрыто")
NEED = ("cause", "pain", "owner", "due", "check")
MAX_WORK, QUIET = 3, 3


def quiet(p, now):
    """Завершённых сессий без повтора — после выкатки и последнего случая."""
    d, end = date.fromisoformat(max([p.get("deployed") or "", *p["seen"]])), last_session(now)
    return sum(is_open(d + timedelta(days=i)) for i in range(1, (end - d).days + 1))


def update(queue, changes, now):
    """Применить изменения по порядку; любая ошибка — ValueError, очередь не меняется."""
    q = {p["id"]: dict(p) for p in queue}
    for c in changes:
        i = c["id"]
        if i not in q:
            if miss := [k for k in NEED if not c.get(k)]:
                raise ValueError(f"{i}: такой записи нет, а для новой не хватает {', '.join(miss)}")
            q[i] = {"status": WAIT, **c, "seen": sorted(set(c.get("seen", [])))}
            continue
        p = q[i]
        if fresh := set(c.get("seen", [])) - set(p["seen"]):
            p["seen"] = sorted({*p["seen"], *fresh})
            if p["status"] in (LIVE, CLOSED) and max(fresh) > p.get("deployed", ""):
                p["status"] = WAIT
        s = c.get("status")
        if s and s not in STATUSES:
            raise ValueError(f"{i}: статус «{s}» — бывает {', '.join(STATUSES)}")
        if s == CLOSED and p["status"] != CLOSED and (p["status"] != LIVE or (n := quiet(p, now)) < QUIET):
            raise ValueError(f"{i}: закрыть можно только «{LIVE}»" + (f", прошло сессий без повтора {n} из {QUIET}" if p["status"] == LIVE else ""))
        if s == LIVE:
            p["deployed"] = c.get("day") or now.date().isoformat()
        p.update({k: c[k] for k in (*NEED, "status", "note") if c.get(k)})
    if (n := sum(p["status"] == WORK for p in q.values())) > MAX_WORK:
        raise ValueError(f"в работе {n}, можно не больше {MAX_WORK}")
    return list(q.values())


def show(queue, now):
    """Порядок: с третьего повтора — выше всего, затем проблемы, затем новое; внутри — по сроку."""
    live = [{**p, "repeats": len(p["seen"]), **({"quiet_sessions": quiet(p, now)} if p["status"] == LIVE else {})} for p in queue if p["status"] != CLOSED]
    live.sort(key=lambda p: (p["repeats"] < 3, p.get("kind") == "новое", p["due"]))
    return {"in_work": sum(p["status"] == WORK for p in live), "ready": [p["id"] for p in live if p.get("quiet_sessions", 0) >= QUIET],
            "closed": len(queue) - len(live), "queue": live}


def main(argv):
    now, queue = datetime.now(ET), json.loads(FILE.read_text()) if FILE.exists() else []
    if argv[:1] == ["update"]:
        try:
            queue = update(queue, json.loads(sys.stdin.read()), now)
        except (ValueError, KeyError, TypeError) as e:
            print(f"НЕ ЗАПИСАНО: {e}")
            return 2
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(queue, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp, FILE)
        print(f"записано, в очереди {len(queue)}")
        return 0
    print(json.dumps(show(queue, now), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
