"""Read-only MCP for the «Пульт разворота» panel: last regime run + session schedule.

Runs on the canon server (venv /opt/invest-server, mcp 2.x), no auth by design:
exposes only lamp colors/prices already sent to Telegram.
"""
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET, MSK, LOCAL = ZoneInfo("America/New_York"), ZoneInfo("Europe/Moscow"), timezone(timedelta(hours=7))
CRON_MINUTES, CRON_HOURS_UTC = (7, 37), range(13, 22)   # crontab: 7,37 13-21 * * 1-5 (UTC)
OPEN, CUTOFF = time(9, 30), time(16, 40)                  # regime_cron.sh пропускает всё вне этого окна
REGIME_JSON = Path("/opt/invest-regime/regime.json")
HISTORY = Path("/root/.cache/invest-regime/history.jsonl")
GRACE = timedelta(minutes=10)                             # прогон идёт до ~5 мин; позже — считаем, что не прошёл


def session_day(now_et):
    """Сегодняшняя сессия, пока не прошёл последний прогон; иначе следующий будний день."""
    d = now_et.date()
    if d.weekday() < 5 and now_et.time() <= (datetime.combine(d, CUTOFF) + GRACE).time():
        return d
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def slots(day):
    """Моменты прогонов сессии в ET — из cron (UTC), с отсечкой regime_cron.sh."""
    out = []
    for h in CRON_HOURS_UTC:
        for m in CRON_MINUTES:
            t = datetime.combine(day, time(h, m), tzinfo=timezone.utc).astimezone(ET)
            if OPEN <= t.time() <= CUTOFF:
                out.append(t)
    return out


def kind(t, first, last):
    if t == first:
        return "первый после открытия"
    if t == last:
        return "фиксация дня: пик паники по закрытию"
    if t.time() >= time(16, 0):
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

    return srv


if __name__ == "__main__":
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    app = build_server().streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["ai.sinizzais.ru", "127.0.0.1:8851"]),
    )
    uvicorn.run(app, host="127.0.0.1", port=8851, log_level="warning")
