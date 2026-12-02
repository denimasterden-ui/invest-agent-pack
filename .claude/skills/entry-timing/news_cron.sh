#!/bin/bash
# Серверный запуск детектора новостей (cron 3,33 * * * *): треть запросов Google за 2 часа,
# трети чередуются — каждая бумага опрашивается раз в 1.5 часа. Срочное (всплеск охвата над фоном бумаги) → Telegram.
cd /opt/invest-regime || exit 1
[ -f .env ] && set -a && . ./.env && set +a
part=$(( ( $(date -u +%-H) * 2 + $(date -u +%-M) / 30 ) % 3 ))
echo "=== $(date -u '+%F %H:%M UTC') part $part/3"
timeout 240 venv/bin/python news_watch.py --when 2h --part "$part/3" --queue 2>&1 | grep -v -i crumb
# Табло пульта: метки + наблюдаемые бумаги + лента за сутки → board.json (MCP watch_tickers/watch_levels).
LEVELS_FILE=/opt/invest-regime/levels.json BOARD_FILE=/opt/invest-regime/board.json \
  WATCHLIST_FILE=/opt/invest-regime/watchlist.json \
  timeout 120 venv/bin/python watch_board.py 2>&1 | grep -v -i crumb
