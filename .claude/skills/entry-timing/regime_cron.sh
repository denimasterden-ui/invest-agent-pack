#!/bin/bash
# Серверный запуск (157.22.150.88, cron каждые 30 мин): сам отсекает время вне сессии США по ET —
# переход на летнее время не требует правки cron.
dow=$(TZ=America/New_York date +%u); hm=$(TZ=America/New_York date +%H%M)
(( dow > 5 || 10#$hm < 930 || 10#$hm > 1640 )) && exit 0
cd /opt/invest-regime || exit 1
close=$(venv/bin/python market_days.py)   # closed | 1300 | 1600 (праздники и короткие дни)
[ "$close" = closed ] && exit 0
(( 10#$hm > ${close:-1600} + 40 )) && exit 0
[ -f .env ] && set -a && . ./.env && set +a
# Отчёт слота и уровни — в ящик «Пульса» (Claude шлёт одним сообщением с новостями; не забрал за 20 мин —
# досылает news_queue.py flush из crontab). Аварийный алерт ниже — напрямую.
export TG_OUTBOX=/opt/invest-regime/outbox
export REGIME_CONFIRM=2   # гистерезис смен ламп (2 прогона подряд), с 16.12
echo "=== $(date -u '+%F %H:%M UTC')"
out=$(timeout 300 venv/bin/python market_regime.py --json /opt/invest-regime/regime.json 2>&1); rc=$?
echo "$out" | grep -v -i crumb
# Проверка не прошла (скрипт упал/завис) — отдельный пуш, иначе тишина неотличима от «без смен».
if (( rc != 0 )) && [ -n "$TG_BOT_TOKEN" ] && [ -n "$TG_CHAT_ID" ]; then
  err=$(echo "$out" | grep -v -i crumb | tail -n 3)
  curl -s -o /dev/null -w "TG-alert: HTTP %{http_code}\n" "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TG_CHAT_ID}" \
    --data-urlencode "text=⚠ Режим рынка $(TZ=America/New_York date +%H:%M) ET — проверка НЕ прошла (код ${rc})
${err}"
fi
# Сторож размеченных уровней: пересечение → пуш с планом по позиции (каждый уровень один раз).
echo "--- уровни"
LEVELS_FILE=/opt/invest-regime/levels.json timeout 120 venv/bin/python level_watch.py 2>&1 | grep -v -i crumb
