#!/bin/zsh
# Обёртка для задачи market-regime-30m: одна команда = одно allow-правило, без запросов разрешения.
# Вне основной сессии США печатает «рынок закрыт» и выходит.
dow=$(TZ=America/New_York date +%u); hm=$(TZ=America/New_York date +%H%M)
if (( dow > 5 || 10#$hm < 930 || 10#$hm > 1640 )); then
  echo "рынок закрыт ($(TZ=America/New_York date '+%a %H:%M ET'))"; exit 0
fi
cd /Users/denis/Documents/Claude/invest-agent || exit 1
"${INVEST_PY:-$HOME/.venvs/invest312/bin/python}" .claude/skills/entry-timing/market_regime.py --json /tmp/invest-regime.json 2>&1 | grep -v -i crumb
echo "--- уровни ---"
"${INVEST_PY:-$HOME/.venvs/invest312/bin/python}" .claude/skills/entry-timing/level_watch.py 2>&1 | grep -v -i crumb
echo "--- журнал ---"
tail -n 12 ~/.cache/invest-regime/journal.md
