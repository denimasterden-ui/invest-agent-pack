"""Здоровье контура пульта (без LLM): всё ли отработало вовремя. Пропуск → прямой алерт в Telegram,
одна проверка — не чаще раза в день. Журнал проверок — для задачи «Ретро дня».

  python health.py check              # cron каждые 30 мин: проверить, записать в health.jsonl, алерт по новым провалам
  python health.py day [YYYY-MM-DD]   # JSON дня для «Ретро»: провалы, доставка Пульса (Claude/сервер), как ушла Сводка

Время — по ET внутри скрипта: переход на летнее время правки cron не требует.
"""
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
REGIME = Path.home() / ".cache" / "invest-regime"
NEWS = Path.home() / ".cache" / "invest-news"
HEALTH = REGIME / "health.jsonl"
STATE = REGIME / "health_state.json"
DELIVERIES = NEWS / "deliveries.jsonl"
LOGS = [Path("/var/log") / n for n in ("invest-regime.log", "invest-news.log", "invest-premarket.log", "regime-engine.log")]


def age_min(path, now):
    return (now.timestamp() - path.stat().st_mtime) / 60 if path.exists() else None


def stale(name, path, now, limit):
    a = age_min(path, now)
    if a is None:
        return (name, f"нет {path.name}")
    return (name, f"{path.name} не обновлялся {a:.0f} мин (норма ≤{limit})") if a > limit else None


def last_regime(now):
    """Возраст последнего прогона светофора по history.jsonl, мин."""
    f = REGIME / "history.jsonl"
    if not f.exists():
        return None
    with f.open("rb") as fh:
        fh.seek(max(0, f.stat().st_size - 20000))
        last = fh.read().decode(errors="ignore").strip().splitlines()[-1]
    return (now - datetime.fromisoformat(json.loads(last)["ts"])).total_seconds() / 60


def checks(now, offsets):
    """Список (проверка, что не так) на момент now. offsets — позиции логов с прошлой проверки (меняется на месте)."""
    et = now.astimezone(ET)
    if et.weekday() > 4:
        return []
    hm, day = et.strftime("%H:%M"), et.date()
    out = [stale("новости", NEWS / "stories.json", now, 70), stale("табло", HERE / "board.json", now, 70)]
    if "09:45" <= hm <= "16:50":
        a = last_regime(now)
        out.append(("светофор", "нет history.jsonl" if a is None else f"последний прогон {a:.0f} мин назад (норма ≤40)")
                   if a is None or a > 40 else None)
    if "07:05" <= hm <= "17:55":
        out.append(stale("движок MVP", LOGS[3], now, 10))
    if hm >= "08:00" and not (HERE / "premarket" / f"{day}.json").exists():
        out.append(("снимок премаркета", f"нет premarket/{day}.json"))
    if hm >= "09:15" and not (HERE / "premarket" / f"{day}.sent").exists():
        out.append(("Сводка", "не ушла ни от Claude, ни запасной версией"))
    for log in LOGS:
        if not log.exists():
            continue
        size, pos = log.stat().st_size, offsets.get(log.name, log.stat().st_size)
        with log.open("rb") as fh:
            fh.seek(pos if pos <= size else 0)
            n = fh.read().decode(errors="ignore").count("Traceback")
        offsets[log.name] = size
        if n:
            out.append((f"ошибки {log.name}", f"Traceback ×{n} с прошлой проверки"))
    return [c for c in out if c]


def check(now=None):
    now = now or datetime.now(timezone.utc)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    offsets = state.setdefault("offsets", {})
    fails = checks(now, offsets)
    day = str(now.astimezone(ET).date())
    alerted = state.setdefault("alerted", {}).setdefault(day, [])
    state["alerted"] = {day: alerted}
    new = [(n, d) for n, d in fails if n not in alerted]
    HEALTH.parent.mkdir(parents=True, exist_ok=True)
    with HEALTH.open("a") as fh:
        fh.write(json.dumps({"ts": now.isoformat(timespec="minutes"), "fails": [{"check": n, "detail": d} for n, d in fails]},
                            ensure_ascii=False) + "\n")
    if new:
        import news_queue
        news_queue.load_env()
        news_queue.send(f"🩺 Контур {now.astimezone(ET):%H:%M} ET — не отработало:\n"
                        + "\n".join(f"• {n}: {d}" for n, d in new)
                        + "\n\nПовтор по этой проверке — завтра. Подробности — в «Ретро дня».")
        alerted += [n for n, _ in new]
    STATE.write_text(json.dumps(state, ensure_ascii=False))
    print(f"проверок с провалом {len(fails)}, новых алертов {len(new)}")
    return 0


def day_report(day):
    def rows(path):
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []

    on_day = lambda r: datetime.fromisoformat(r["ts"]).astimezone(ET).date() == day
    fails = {}
    for r in filter(on_day, rows(HEALTH)):
        for f in r["fails"]:
            fails.setdefault(f["check"], {"times": 0, "detail": f["detail"]})["times"] += 1
    deliv = [r for r in rows(DELIVERIES) if on_day(r)]
    sent = HERE / "premarket" / f"{day}.sent"
    svodka = ("нет" if not sent.exists() else "запасная без Claude" if sent.read_text().startswith("fallback")
              else "Claude")
    return {"day": str(day), "fails": fails,
            "pulse": {"claude": sum(r["how"] == "claude" and bool(r["outbox"]) for r in deliv),
                      "server": sum(r["how"] == "server" for r in deliv),
                      "news_only": sum(r["how"] == "claude" and not r["outbox"] for r in deliv)},
            "svodka": svodka}


def main(argv):
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        return check()
    if cmd == "day":
        d = date.fromisoformat(argv[1]) if len(argv) > 1 else datetime.now(ET).date()
        print(json.dumps(day_report(d), ensure_ascii=False, indent=1))
        return 0
    raise SystemExit(f"неизвестная команда {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
