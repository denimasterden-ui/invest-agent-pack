"""Приёмник webhook-алертов TradingView: алерт Дениса → журнал + Telegram сразу (реальное время).

Сервер: systemd `invest-tv-webhook` слушает 127.0.0.1:8852, nginx `location ^~ /tvhook/` → сюда.
Адрес для поля Webhook URL в TradingView: https://<домен сервера>/tvhook/<TV_WEBHOOK_SECRET из .env>.
TradingView заголовков не ставит, поэтому защита — длинный случайный секрет в пути (HTTPS) и лимит тела.
Белого списка IP нет: перед nginx стоит прокси, nginx видит 127.0.0.1, а не адрес TradingView.
Сообщение алерта — текст или JSON, рекомендуемый шаблон:
  {"t": "{{ticker}}", "p": {{close}}, "tf": "{{interval}}", "m": "AVGO слом 318.8 по закрытию"}
Ответ — сразу (TradingView ждёт ≤3 с), пуш уходит из фонового потока. Журнал читает MCP `tv_alerts_recent`.
"""
import hmac
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
JOURNAL = HERE / "tv_alerts.jsonl"
ET = ZoneInfo("America/New_York")
MAX_BODY = 8192


def parse(body):
    """Текст или JSON алерта → запись журнала (без секрета)."""
    raw = body.decode("utf-8", "replace").strip()
    try:
        d = json.loads(raw)
    except ValueError:
        d = None
    if isinstance(d, dict):
        return {"ticker": d.get("t") or d.get("ticker"), "price": d.get("p") or d.get("price"),
                "tf": d.get("tf"), "msg": d.get("m") or d.get("msg") or raw}
    return {"ticker": None, "price": None, "tf": None, "msg": raw}


def text(rec):
    at = datetime.fromisoformat(rec["at"]).astimezone(ET)
    head = " ".join(str(x) for x in (rec["ticker"], rec["price"]) if x not in (None, ""))
    return f"📡 TradingView {at:%H:%M} ET{' · ' + head if head else ''}{' · ' + rec['tf'] if rec['tf'] else ''}\n{rec['msg']}"


def accept(path, body, secret):
    """Проверка запроса: (код ответа, запись или None)."""
    if not secret or not hmac.compare_digest(path.strip("/"), secret):
        return 404, None
    if not body or len(body) > MAX_BODY:
        return 400, None
    return 200, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **parse(body)}


def push(rec):
    try:
        import news_queue
        news_queue.send(text(rec))
        print(f"TG: {rec['ticker']} {rec['price']}", flush=True)
    except Exception as e:   # пуш не должен ронять приёмник; запись уже в журнале
        print(f"TG: ошибка {type(e).__name__}", flush=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(n, MAX_BODY + 1))
        code, rec = accept(self.path, body, os.environ.get("TV_WEBHOOK_SECRET", ""))
        self.send_response(code)
        self.end_headers()
        if rec is None:
            print(f"отказ {code}", flush=True)
            return
        with JOURNAL.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        threading.Thread(target=push, args=(rec,), daemon=True).start()

    def log_message(self, *a):   # без путей в логе: в пути секрет
        pass


if __name__ == "__main__":
    import news_queue
    news_queue.load_env()
    ThreadingHTTPServer(("127.0.0.1", 8852), Handler).serve_forever()
