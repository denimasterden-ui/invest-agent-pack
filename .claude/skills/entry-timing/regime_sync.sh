#!/bin/bash
# Синк панели «Пульт разворота» с сервера: сам ничего не считает, забирает готовый прогон
# (regime.json) и расписание сессии (MCP regime_schedule) → /tmp/invest-regime.json, /tmp/invest-schedule.json.
# Вне сессии США (9:30–18:00 ET, пн–пт) печатает «рынок закрыт».
set -euo pipefail
NOW=$(TZ=America/New_York date +%u%H%M)
DOW=${NOW:0:1}; HM=$((10#${NOW:1}))
if [ "$DOW" -gt 5 ] || [ "$HM" -lt 930 ] || [ "$HM" -gt 1800 ]; then echo "рынок закрыт"; exit 0; fi

SERVER=${INVEST_SERVER:-$(cat ~/.config/invest-agent/server)}   # user@host пульта — вне репо
scp -q -i ~/.ssh/id_ed25519_backup "$SERVER":/opt/invest-regime/regime.json /tmp/invest-regime.json
curl -sf -m 30 https://ai.sinizzais.ru/regime/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -H "MCP-Protocol-Version: 2025-06-18" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"regime_schedule","arguments":{}}}' \
  | python3 -c 'import sys,json; r=json.load(sys.stdin)["result"]; json.dump(r.get("structuredContent") or json.loads(r["content"][0]["text"]), open("/tmp/invest-schedule.json","w"), ensure_ascii=False)'

python3 - <<'PY'
import json
rows = json.load(open("/tmp/invest-regime.json"))["rows"]
sched = json.load(open("/tmp/invest-schedule.json"))["rows"]
regs = {r["track"]: r["regime"] for r in rows if r["track"] != "Гипотеза"}
print("AS_OF:", rows[0]["as_of"])
print("REGIMES:", " | ".join(f"{t} {g}" for t, g in regs.items()))
done = [s for s in sched if s["status"] == "готово"]
print("LAST_RUN:", f'{done[-1]["et"]} ET — {done[-1]["result"]}' if done else "нет")
nxt = next((s for s in sched if s["status"] == "следующий"), None)
print("NEXT:", f'{nxt["et"]} ET / {nxt["local"][-5:]} у тебя' if nxt else "сессия завершена")
PY
