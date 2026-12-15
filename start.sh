#!/usr/bin/env bash
# 一键启动：面向城市治理的多源政务数据智能归档与复核优化平台
# 用法：bash start.sh [端口]，默认 8000
set -euo pipefail

cd "$(dirname "$0")"

PORT="${1:-8000}"
PYTHON=".venv/bin/python"

# 寻找满足 Python >= 3.10 的解释器
pick_python() {
  local cand
  for cand in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$cand" >/dev/null 2>&1 && \
       "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

check_version() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

if [ ! -x "$PYTHON" ]; then
  echo "[启动] 未找到 .venv，正在创建虚拟环境..."
  if ! BASE_PY="$(pick_python)"; then
    echo "[启动] 错误：未找到 Python 3.10+，请先安装后再运行本脚本。" >&2
    exit 1
  fi
  "$BASE_PY" -m venv .venv
elif ! check_version "$PYTHON"; then
  echo "[启动] 错误：当前 .venv 的 Python 版本低于 3.10，请删除 .venv 后重新运行本脚本。" >&2
  exit 1
fi

if ! "$PYTHON" -c "import fastapi, uvicorn, jieba, sklearn" >/dev/null 2>&1; then
  echo "[启动] 正在安装 Python 依赖..."
  "$PYTHON" -m pip install -r requirements.txt
fi

if [ ! -f "frontend/dist/index.html" ]; then
  echo "[启动] 未检测到前端构建产物，尝试构建..."
  bash scripts/build_frontend.sh || echo "[启动] 前端构建失败，可稍后手动运行 scripts/build_frontend.sh"
fi

echo "[启动] 服务地址：http://127.0.0.1:${PORT}"
echo "[启动] API 文档：http://127.0.0.1:${PORT}/docs"
echo "[启动] 按 Ctrl+C 停止服务"

# macOS 下延迟 1.5 秒自动打开浏览器
if [[ "$(uname)" == "Darwin" ]]; then
  ( sleep 1.5 && open "http://127.0.0.1:${PORT}" ) &
fi

exec "$PYTHON" -m uvicorn server.app:app --host 127.0.0.1 --port "$PORT"
