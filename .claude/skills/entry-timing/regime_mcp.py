"""Read-only MCP for the «Пульт разворота» panel: last regime run + session schedule.

Runs on the canon server (venv /opt/invest-server, mcp 2.x), no auth by design:
exposes only lamp colors/prices already sent to Telegram.
"""
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from market_days import at_close, is_open, next_open

ET, MSK, LOCAL = ZoneInfo("America/New_York"), ZoneInfo("Europe/Moscow"), timezone(timedelta(hours=7))
CRON_MINUTES, CRON_HOURS_UTC = (7, 37), range(13, 22)   # crontab: 7,37 13-21 * * 1-5 (UTC)
OPEN, CUTOFF = time(9, 30), time(16, 40)                  # regime_cron.sh пропускает всё вне этого окна
REGIME_JSON = Path("/opt/invest-regime/regime.json")
HISTORY = Path("/root/.cache/invest-regime/history.jsonl")
BOARD_JSON = Path("/opt/invest-regime/board.json")         # watch_board.py из news_cron.sh
WATCHLIST_JSON = Path("/opt/invest-regime/watchlist.json")  # мастер-список наблюдения (правка — scp из чата)
TV_ALERTS = Path("/opt/invest-regime/tv_alerts.jsonl")
TV_QUOTES = Path("/opt/invest-regime/quotes.json")       # tv_quotes.py: последние цены TradingView (websocket)      # tv_webhook.py: алерты TradingView в реальном времени
GRACE = timedelta(minutes=10)                             # прогон идёт до ~5 мин; позже — считаем, что не прошёл


def cutoff(d):
    return time.fromisoformat(at_close(f"{CUTOFF:%H:%M}", d))


def session_day(now_et):
    """Сегодняшняя сессия, пока не прошёл последний прогон; иначе следующий торговый день."""
    d = now_et.date()
    return d if is_open(d) and now_et.time() <= (datetime.combine(d, cutoff(d)) + GRACE).time() else next_open(d)


def slots(day):
    """Моменты прогонов сессии в ET — из cron (UTC), с отсечкой regime_cron.sh."""
    out = []
    for h in CRON_HOURS_UTC:
        for m in CRON_MINUTES:
            t = datetime.combine(day, time(h, m), tzinfo=timezone.utc).astimezone(ET)
            if OPEN <= t.time() <= cutoff(day):
                out.append(t)
    return out


def kind(t, first, last):
    if t == first:
        return "первый после открытия"
    if t == last:
        return "фиксация дня: пик паники по закрытию"
    if f"{t:%H:%M}" >= at_close("16:00", t.date()):
        return "после закрытия (VIX-кривая ещё не финальная)"
    return "регулярный"


def schedule(now, history):
    """Строки расписания текущей сессии; history — записи history.jsonl ({ts, changed})."""
    now_et = now.astimezone(ET)
    ts = slots(session_day(now_et))
    runs = {}
    for h in history:
        t = datetime.fromisoformat(h["ts"]).astimezone(ET)
        runs[(t.date(), t.hour, t.minute)] = h
    rows, next_marked = [], False
    for t in ts:
        h = runs.get((t.date(), t.hour, t.minute))
        if h:
            status, result = "готово", "; ".join(h.get("changed") or []) or "без смен"
        elif now_et > t + GRACE:
            status, result = "нет записи", "прогон не записан — см. Telegram/лог"
        elif not next_marked:
            status, result, next_marked = "следующий", "", True
        else:
            status, result = "ждёт", ""
        rows.append({
            "session": t.date().isoformat(),
            "et": t.strftime("%H:%M"),
            "msk": t.astimezone(MSK).strftime("%H:%M"),
            "local": t.astimezone(LOCAL).strftime("%d.%m %H:%M"),
            "kind": kind(t, ts[0], ts[-1]),
            "status": status,
            "result": result,
        })
    return rows


def tv_alerts(now, hours=24, path=TV_ALERTS):
    """Алерты TradingView за последние hours часов, свежие сверху."""
    if not path.exists():
        return []
    cut = now - timedelta(hours=hours)
    rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    return [r for r in reversed(rows) if datetime.fromisoformat(r["at"]) >= cut]


def quotes(now, names=None, path=TV_QUOTES):
    """Последние цены TV по тикерам (по-yfinance), с возрастом цены в секундах."""
    if not path.exists():
        return []
    rows = []
    for t, q in json.loads(path.read_text())["quotes"].items():
        if names and t not in names:
            continue
        rows.append({"ticker": t, "price": q.get("price"), "chg_pct": q.get("chg_pct"), "mode": q.get("mode"),
                     "age_s": round(now.timestamp() - q["t"]) if q.get("t") else None})
    return rows


def read_history():
    if not HISTORY.exists():
        return []
    return [json.loads(line) for line in HISTORY.read_text().splitlines() if line.strip()]


def build_server():
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    srv = MCPServer("invest-regime", instructions="Read-only: светофор режима рынка и расписание прогонов.")
    ro = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @srv.tool(description="Последний прогон светофора: {rows, meta} — лампы всех треков.", annotations=ro)
    def regime_latest() -> dict:
        return json.loads(REGIME_JSON.read_text())

    @srv.tool(description="Расписание прогонов текущей сессии США: время ET/МСК/+07, тип, статус, смены.",
              annotations=ro)
    def regime_schedule() -> dict:
        return {"rows": schedule(datetime.now(timezone.utc), read_history())}

    @srv.tool(description="Наблюдаемые бумаги: цена, сигнал по меткам (вход/слом/между), лента детектора за 24 ч.",
              annotations=ro)
    def watch_tickers() -> dict:
        b = json.loads(BOARD_JSON.read_text())
        return {"rows": [dict(r, as_of=b["as_of"]) for r in b["tickers"]]}

    @srv.tool(description="Очередь срочного детектора (ещё не опубликовано) с признаками бумаг: метки, Base, P/IV15. "
                          "Заголовки на английском — перевод и разбор делает Claude.", annotations=ro)
    def news_queue() -> dict:
        import news_queue as nq
        board = json.loads(BOARD_JSON.read_text())
        stories = json.loads(nq.STORIES.read_text()) if nq.STORIES.exists() else []
        done = set(json.loads(nq.PUBLISHED.read_text())) if nq.PUBLISHED.exists() else set()
        return {"rows": nq.pending(stories, done, board, datetime.now(timezone.utc))}

    @srv.tool(description="Мастер-список наблюдения: {groups: {группа: [тикеры]}} — общий для пульта, call-screen и задач.",
              annotations=ro)
    def watchlist() -> dict:
        return json.loads(WATCHLIST_JSON.read_text())

    @srv.tool(description="Метки уровней: правило, цена, расстояние, зона (взят/сломан/ждёт), был ли пуш, план.",
              annotations=ro)
    def watch_levels() -> dict:
        return {"rows": json.loads(BOARD_JSON.read_text())["levels"]}

    @srv.tool(description="Алерты TradingView (webhook, реальное время) за последние hours часов: время UTC, тикер, "
                          "цена, таймфрейм, текст алерта Дениса. Свежие сверху.", annotations=ro)
    def tv_alerts_recent(hours: float = 24) -> dict:
        return {"rows": tv_alerts(datetime.now(timezone.utc), hours)}

    @srv.tool(description="Котировки TradingView в реальном времени (без задержки yfinance): последняя цена, изменение "
                          "за день %, mode (streaming — реальное время, delayed_streaming_900 — задержка 15 мин), "
                          "age_s — сколько секунд назад была сделка. tickers — через запятую по-yfinance "
                          "(DX-Y.NYB, ^TNX, ^VIX, AVGO…), пусто — все.", annotations=ro)
    def quotes_latest(tickers: str = "") -> dict:
        names = {t.strip().upper() for t in tickers.split(",") if t.strip()} or None
        return {"rows": quotes(datetime.now(timezone.utc), names)}

    @srv.tool(description="Здоровье всего контура: звенья цепочки (данные → сторожа → Claude-задачи → доставка в TG → "
                          "Ретро) — состояние ok/warn/fail/idle, когда отработало последний раз, что не так; "
                          "today — доставка Пульса (Claude/без Claude), как ушла Сводка, провалы дня.", annotations=ro)
    def contour_status() -> dict:
        import health
        return health.status()

    return srv


if __name__ == "__main__":
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    app = build_server().streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["ai.sinizzais.ru", "127.0.0.1:8851"]),
    )
    uvicorn.run(app, host="127.0.0.1", port=8851, log_level="warning")
