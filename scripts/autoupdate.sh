#!/bin/bash
# macOS / Linux 用: 5分おきに GitHub の更新を確認して、あればボードを更新・再起動する定期実行を登録する(cron)
#   登録: ./scripts/autoupdate.sh        解除: ./scripts/autoupdate.sh --remove
#   手動で今すぐ: .venv/bin/python3 scripts/auto_update.py      ログ: logs/auto_update.log
cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"
TAG="# xboard-autoupdate"
CUR="$(crontab -l 2>/dev/null | grep -v "$TAG")"
if [ "$1" = "--remove" ]; then
  printf '%s\n' "$CUR" | crontab - && echo "解除しました"; exit 0
fi
[ -x "$ROOT/.venv/bin/python3" ] || { echo "先に ./scripts/setup.sh を実行してください"; exit 1; }
printf '%s\n%s\n' "$CUR" "*/5 * * * * cd \"$ROOT\" && \"$ROOT/.venv/bin/python3\" scripts/auto_update.py >/dev/null 2>&1 $TAG" | crontab -
echo "登録しました。5分おきに更新を確認します(ログ: logs/auto_update.log)"
