#!/bin/bash
# «Сводка» премаркета (08.12.2026): collect — снимок к 07:45 ET; fallback — Claude не отправил к 08:45 ET → короткая версия.
# Время сверяется по ET внутри скрипта/здесь — переход на летнее время правки cron не требует.
cd /opt/invest-regime || exit 1
[ -f .env ] && set -a && . ./.env && set +a
dow=$(TZ=America/New_York date +%u); hm=$(TZ=America/New_York date +%H%M)
(( dow > 5 )) && exit 0
[ "$(venv/bin/python market_days.py)" = closed ] && exit 0
case "$1" in
  collect) (( 10#$hm < 745 || 10#$hm > 1000 )) && exit 0 ;;
  fallback) ;;
  *) echo "run: premarket_cron.sh collect|fallback"; exit 2 ;;
esac
out=$(timeout 300 venv/bin/python premarket.py "$1" --after 08:45 2>&1); rc=$?
[ -n "$out" ] && { echo "=== $(date -u '+%F %H:%M UTC') premarket $1"; echo "$out" | grep -v -i crumb; }
if (( rc != 0 )) && [ -n "$TG_BOT_TOKEN" ] && [ -n "$TG_CHAT_ID" ]; then
  curl -s -o /dev/null "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage" --data-urlencode "chat_id=${TG_CHAT_ID}" \
    --data-urlencode "text=⚠ Снимок премаркета ($1) не собрался, код ${rc}
$(echo "$out" | tail -n 3)"
fi
exit $rc
