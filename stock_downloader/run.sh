#!/usr/bin/env bash
# 一键：建虚拟环境 -> 装依赖 -> 执行下载脚本（透传所有参数）
#   ./run.sh --list-only --end 2025-09-30
#   ./run.sh -f universe.csv --start 2018-01-01 --end 2025-09-30
#   ./run.sh sh --limit 5 --start 2020-01-01 --end 2025-09-30   # 只下上证
set -e
cd "$(dirname "$0")"

SCRIPT=download.py
if [ "${1:-}" = "sh" ]; then
  shift
  SCRIPT=download_sh.py
fi

if [ ! -d .venv ]; then
  echo "== 创建虚拟环境 =="
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
. .venv/bin/activate

python -m pip install -q --upgrade pip >/dev/null 2>&1 || true
python -m pip install -q -r requirements.txt

exec python "$SCRIPT" "$@"
