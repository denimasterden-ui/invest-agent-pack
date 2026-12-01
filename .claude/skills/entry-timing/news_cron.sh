#!/bin/bash
# Серверный запуск детектора новостей (cron 3,33 * * * *): треть запросов Google за 2 часа,
# трети чередуются — каждая бумага опрашивается раз в 1.5 часа. Срочное (всплеск охвата над фоном бумаги) → Telegram.
cd /opt/invest-regime || exit 1
[ -f .env ] && set -a && . ./.env && set +a
part=$(( ( $(date -u +%-H) * 2 + $(date -u +%-M) / 30 ) % 3 ))
echo "=== $(date -u '+%F %H:%M UTC') part $part/3"
timeout 240 venv/bin/python news_watch.py --when 2h --part "$part/3" --push 2>&1 | grep -v -i crumb
