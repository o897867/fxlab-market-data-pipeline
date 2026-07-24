#!/bin/bash
# 一次性:把每日归因日报装进 crontab。幂等——重复运行不会重复添加。
#   运行:bash back-end/setup_brief_cron.sh
#
# 时点 01:00 UTC(Tue–Sat):覆盖前一美股交易日(Mon–Fri)含盘后(盘后 20:00 ET
#   = 00:00 UTC 夏 / 01:00 UTC 冬)。到达约北京时间 09:00–10:00 早上。
# 前置:.env 里配好 TELEGRAM_BOT_TOKEN 与 TELEGRAM_CHAT_ID(没配则 dry-run,不真发)。

DIR="/root/shopback/ShopBack_PP/back-end"
PY="$DIR/venv/bin/python"
LOG="$DIR/logs/daily_brief.log"
JOB="0 1 * * 2-6 cd $DIR && $PY daily_brief.py >> $LOG 2>&1"

mkdir -p "$DIR/logs"
current="$(crontab -l 2>/dev/null || true)"
if echo "$current" | grep -qF "daily_brief.py"; then
  echo "已存在 daily_brief.py 的 cron,跳过。当前:"
  echo "$current" | grep "daily_brief.py"
  exit 0
fi
printf '%s\n%s\n' "$current" "$JOB" | crontab -
echo "已安装:"
crontab -l | grep "daily_brief.py"
