"""Здоровье контура пульта (без LLM): всё ли отработало вовремя. Пропуск → прямой алерт в Telegram,
одна проверка — не чаще раза в день. Журнал проверок — для задачи «Ретро дня».

  python health.py check              # cron каждые 30 мин: проверить, записать в health.jsonl, алерт по новым провалам
  python health.py day [YYYY-MM-DD]   # JSON дня для «Ретро»: провалы, доставка Пульса (Claude/сервер), как ушла Сводка
  python health.py status             # сквозной статус цепочки: звено, слой, ok/warn/fail/idle, последний раз (MCP contour_status)

Время — по ET внутри скрипта: переход на летнее время правки cron не требует.
"""
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import last_session, at_close, is_open

ET = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
REGIME = Path.home() / ".cache" / "invest-regime"
NEWS = Path.home() / ".cache" / "invest-news"
HEALTH = REGIME / "health.jsonl"
STATE = REGIME / "health_state.json"
STATUS = REGIME / "status.json"
DELIVERIES = NEWS / "deliveries.jsonl"
LAYERS = Path.home() / ".cache" / "invest-regime" / "layers.json"
PATTERNS = Path.home() / ".cache" / "invest-regime" / "patterns_state.json"     # наблюдение за утренним списком
RUNS = Path(os.environ.get("RUNS_FILE", "/opt/invest-runs/runs.jsonl"))          # Claude-раннер: итог каждого запуска
POLL = Path(os.environ.get("FEEDBACK_FILE", NEWS / "feedback.jsonl")).with_suffix(".poll")   # пульс feedback.py poll
CARDS = Path(os.environ.get("MVP_CARDS", "/opt/regime-engine/state/cards.jsonl"))   # карточки движка режима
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


def rt_watched():
    try:
        w = json.loads((HERE / "rt_watch.json").read_text())
    except (OSError, ValueError):
        return False
    return bool(w.get("positions") or w.get("candidates"))


def service_active(name):
    """systemd-сервис запущен (tv-вебхук: алерты редкие, свежесть файла ничего не говорит)."""
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", name], timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def runs(day):
    """Запуски Claude-раннера за день ET."""
    if not RUNS.exists():
        return []
    rows = [json.loads(x) for x in RUNS.read_text().splitlines() if x.strip()]
    return [r for r in rows if datetime.fromisoformat(r["ts"]).astimezone(ET).date() == day]


def board_drift():
    """Бумаги табло, чья цена расходится с TV >2%: Yahoo отдал пустую/старую дневную свечу (15.12 — 69 бумаг)."""
    try:
        rows = json.loads((HERE / "board.json").read_text())["tickers"]
        q = json.loads((HERE / "quotes.json").read_text())["quotes"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [r["ticker"] for r in rows if r.get("price") and (q.get(r["ticker"]) or {}).get("price")
            and abs(r["price"] / q[r["ticker"]]["price"] - 1) > 0.02]


def blind_engine(day):
    """Движок отвечает, но данных нет: Confidence < 70 в двух последних слотах дня подряд (21.12 — FRED 403, 12 слотов по 0)."""
    if not CARDS.exists():
        return None
    with CARDS.open("rb") as fh:
        fh.seek(max(0, CARDS.stat().st_size - 200000))
        lines = fh.read().decode(errors="ignore").splitlines()
    conf = {}
    for x in lines:
        try:
            r = json.loads(x)
        except ValueError:          # первая строка хвоста обрезана
            continue
        if r.get("kind") == "card" and r.get("key", "").startswith(f"slot:{day:%Y%m%d}"):
            conf[r["key"]] = (r.get("mvp") or {}).get("confidence")
    last = list(conf.values())[-2:]
    if len(last) == 2 and all(c is None or c < 70 for c in last):
        return ("движок MVP", f"считает без данных: Confidence {last[-1]} два слота подряд (норма ≥70) — FRED/Yahoo не отдают ряды?")
    return None


def tail_count(log, word, size=60000):
    """Сколько строк с word в хвосте лога (ошибки лент новостей не алерт, а предупреждение в статусе)."""
    if not log.exists():
        return 0
    with log.open("rb") as fh:
        fh.seek(max(0, log.stat().st_size - size))
        return sum(word in x for x in fh.read().decode(errors="ignore").splitlines())


def checks(now, offsets):
    """Список (проверка, что не так) на момент now. offsets — позиции логов с прошлой проверки (меняется на месте)."""
    et = now.astimezone(ET)
    hm, day = et.strftime("%H:%M"), et.date()
    if not is_open(day):
        return []
    till = lambda x: at_close(x, day)          # короткий день: окна закрытия на 3 часа раньше
    out = [stale("новости", NEWS / "stories.json", now, 70), stale("табло", HERE / "board.json", now, 70)]
    drift = [] if "09:30" <= hm < "10:00" else board_drift()   # открытие: табло на 6 мин старше TV, бумаги уходят на 2% (21.12)
    if len(drift) >= 5:
        out.append(("цены табло", f"{len(drift)} бумаг расходятся с TV >2% ({', '.join(drift[:4])}…) — протухшее закрытие Yahoo?"))
    if "09:45" <= hm <= till("16:50"):
        a = last_regime(now)
        out.append(("светофор", "нет history.jsonl" if a is None else f"последний прогон {a:.0f} мин назад (норма ≤40)")
                   if a is None or a > 40 else None)
    if "09:45" <= hm <= till("16:50"):   # движок пишет в лог карточку слота раз в 30 мин; вне сессии молчит (Ретро 17.12)
        out.append(stale("движок MVP", LOGS[3], now, 40) or blind_engine(day))
    if "10:00" <= hm <= till("16:20"):   # Пульс: слот каждые 30 мин до закрытия, досылка через 20 — тишина >40 мин значит, не ушло ничего
        deliv = [json.loads(x) for x in DELIVERIES.read_text().splitlines() if x.strip()] if DELIVERIES.exists() else []
        last = max((datetime.fromisoformat(r["ts"]) for r in deliv if r["how"] == "server" or r.get("outbox")), default=None)
        gap = (now - last).total_seconds() / 60 if last else None
        if gap is None or gap > 40:
            out.append(("Пульс", "ни одной доставки слота за сегодня" if gap is None or last.astimezone(ET).date() != day
                        else f"последняя доставка слота {gap:.0f} мин назад (норма ≤40)"))
    if hm >= "08:00" and not (HERE / "premarket" / f"{day}.json").exists():
        out.append(("снимок премаркета", f"нет premarket/{day}.json"))
    if hm >= "09:15" and not (HERE / "premarket" / f"{day}.sent").exists():
        out.append(("Сводка", "не ушла ни от Claude, ни запасной версией"))
    # Качество Пульса: Claude отработал (rc=0), но в часы рынка решил «вне сессии» — слот потерян молча
    idle = [r for r in runs(day) if r["task"] == "pulse" and "вне сессии" in (r.get("result") or "")
            and "09:45" <= f"{datetime.fromisoformat(r['ts']).astimezone(ET):%H:%M}" < till("16:00")]
    if idle:
        out.append(("качество Пульса", "Claude ответил «вне сессии» в часы рынка: "
                    + ", ".join(f"{datetime.fromisoformat(r['ts']).astimezone(ET):%H:%M}" for r in idle[-3:])))
    q = HERE / "quotes.json"
    if "09:32" <= hm <= till("15:58"):   # котировки TV: в сессию DXY и SPY должны обновляться
        dx = json.loads(q.read_text())["quotes"] if q.exists() else {}
        old = [t for t in ("DX-Y.NYB", "SPY") if now.timestamp() - (dx.get(t, {}).get("t") or 0) > 180]
        if old:
            out.append(("котировки TV", f"нет свежей цены {', '.join(old)} >3 мин — сборщик invest-tv-quotes стоит?"))
    rt = age_min(HERE / "rt_state.json", now)
    if not service_active("invest-rt-watch") or rt is None or rt > 2:
        out.append(("охрана позиций", "сервис invest-rt-watch не крутится — стопы и тейки в реальном времени не охраняются"))
    pt = age_min(PATTERNS, now)
    if "09:50" <= hm <= till("15:58") and (pt is None or pt > 15) and (HERE / "premarket" / f"{now.astimezone(ET).date()}.sent").exists():
        out.append(("паттерны", "patterns.py tick не отрабатывал больше 15 мин — бумаги утреннего списка без наблюдения"))
    if not service_active("invest-tv-webhook"):
        out.append(("TV-вебхук", "сервис invest-tv-webhook не запущен — алерты TradingView не доходят"))
    bad = [r for r in runs(day) if r.get("rc") != 0]
    if bad:
        out.append(("Claude-раннер", ", ".join(f"{r['task']} {datetime.fromisoformat(r['ts']).astimezone(ET):%H:%M} rc={r.get('rc')}" for r in bad[-3:])))
    out.append(stale("обратная связь", POLL, now, 15))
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


def layers_late(now):
    """Предупреждение: слои не посчитаны за последнюю завершённую сессию (cron layers.py save)."""
    d = json.loads(LAYERS.read_text()).get("asof") if LAYERS.exists() else None
    want = last_session(now.astimezone(ET) - timedelta(minutes=20)).isoformat()
    return None if d and d >= want else f"слои посчитаны за {d}, нужна сессия {want}"


def price_mismatch(day):
    """Предупреждение: сегодня закрытие прошлой сессии из свечей не сошлось с потоком TV (day_profile.check_close)."""
    f = Path.home() / ".cache" / "invest-regime" / "price_mismatch.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []
    bad = sorted({r["ticker"] for r in rows if r["ts"][:10] == day.isoformat()})
    return f"закрытие прошлой сессии не сошлось с TradingView: {', '.join(bad)} — в Пульс не попало" if bad else None


def status(now=None):
    """Сквозной статус цепочки: данные → сторожа → Claude-задачи → доставка → Ретро. fail — то же, что даёт алерт."""
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    day = et.date()
    fails = dict(checks(now, {}))            # {} — логи не перечитываем: ошибки берём из журнала проверок
    rep = day_report(day)
    deliv = [json.loads(x) for x in DELIVERIES.read_text().splitlines() if x.strip()] if DELIVERIES.exists() else []
    last = lambda rows: rows[-1]["ts"] if rows else None
    pulse = [r for r in deliv if r["how"] == "server" or r.get("outbox")]
    retro = [r for r in deliv if r.get("tag") == "retro"]
    itog = [r for r in deliv if r.get("tag") == "itog"]
    mtime = lambda f: datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="minutes") if f.exists() else None
    a = last_regime(now)
    sent = HERE / "premarket" / f"{day}.sent"
    rows = [
        ("Новости · детектор", 1, "новости", mtime(NEWS / "stories.json"),
         f"ошибки лент HTTPError ×{n} в хвосте лога" if (n := tail_count(LOGS[1], "HTTPError")) else None),
        ("Табло", 1, ("табло", "цены табло"), mtime(HERE / "board.json"), None),
        ("Светофор · уровни · штаб", 1, "светофор",
         (now - timedelta(minutes=a)).isoformat(timespec="minutes") if a is not None else None, None),
        ("Движок MVP", 1, "движок MVP", mtime(LOGS[3]), None),
        ("Снимок премаркета", 0, "снимок премаркета", mtime(HERE / "premarket" / f"{day}.json"), None),
        ("Сводка", 2, "Сводка", mtime(sent), "ушла запасной без Claude" if rep["svodka"] == "запасная без Claude" else None),
        ("Пульс", 2, ("Пульс", "качество Пульса"), last(pulse),
         f"сегодня без Claude {rep['pulse']['server']} из {rep['pulse']['server'] + rep['pulse']['claude']}"
         if rep["pulse"]["server"] else None),
        ("Цены дня", 2, None, None, price_mismatch(day)),
        ("Слои рынка", 3, None, mtime(LAYERS), layers_late(now)),
        ("Итог дня", 8, None, last(itog),                      # первый запуск 23.12: пока записей нет — молчим
         "не было больше 30 ч" if itog and is_open(day - timedelta(days=1)) and
                                    (now - datetime.fromisoformat(itog[-1]["ts"])).total_seconds() > 30 * 3600 else None),
        ("Ретро дня", 8, None, last(retro),
         "не было больше 30 ч" if is_open(day - timedelta(days=1)) and (not retro or
                                    (now - datetime.fromisoformat(retro[-1]["ts"])).total_seconds() > 30 * 3600) else None),
        ("Claude-раннер", 4, "Claude-раннер", last(runs(day)), None),
        ("Обратная связь (TG)", 8, "обратная связь", mtime(POLL), None),
        ("TV-вебхук", 2, "TV-вебхук", mtime(HERE / "tv_alerts.jsonl"), None),
        ("Котировки TV", 1, "котировки TV", mtime(HERE / "quotes.json"), None),
        ("Охрана позиций (RT)", 4, "охрана позиций", mtime(HERE / "rt_state.json"),
         None if rt_watched() else "на охране пусто — ни смотрю, ни позиций"),
        ("Ошибки в логах", 5, None, None,
         ", ".join(f"{k} ×{v['times']}" for k, v in rep["fails"].items() if k.startswith("ошибки")) or None),
    ]
    out = []
    for stage, layer, key, seen, warn in rows:
        keys = key if isinstance(key, tuple) else (key,)
        hit = "; ".join(fails[k] for k in keys if k in fails)
        state = "fail" if hit else "warn" if warn else "idle" if not is_open(day) else "ok"
        out.append({"stage": stage, "layer": layer, "state": state, "last": seen, "detail": hit or warn or ""})
    today = runs(day)
    rep["runner"] = {t: {"ok": sum(r["task"] == t and r.get("rc") == 0 for r in today),
                         "runs": sum(r["task"] == t for r in today),
                         "out_tokens": sum(r.get("out_tokens") or 0 for r in today if r["task"] == t)}
                     for t in dict.fromkeys(r["task"] for r in today)}
    return {"as_of": now.isoformat(timespec="minutes"), "stages": out, "today": rep}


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
    STATUS.write_text(json.dumps(status(now), ensure_ascii=False, indent=1))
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
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
        return 0
    if cmd == "day":
        d = date.fromisoformat(argv[1]) if len(argv) > 1 else datetime.now(ET).date()
        print(json.dumps(day_report(d), ensure_ascii=False, indent=1))
        return 0
    raise SystemExit(f"неизвестная команда {cmd}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
