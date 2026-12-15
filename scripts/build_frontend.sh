#!/usr/bin/env bash
# 构建前端并输出到 frontend/dist，供后端单服务托管
set -euo pipefail

cd "$(dirname "$0")/.."

cd frontend

if command -v pnpm >/dev/null 2>&1; then
  pnpm install
  pnpm build
elif command -v corepack >/dev/null 2>&1; then
  # Node 自带 corepack 时无需全局安装 pnpm
  export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
  corepack pnpm install
  corepack pnpm build
elif command -v npm >/dev/null 2>&1; then
  npm install
  npm run build
else
  echo "[构建] 未找到 pnpm / corepack / npm，请先安装 Node.js ≥ 18 并启用 corepack。" >&2
  exit 1
fi

echo "[构建] 前端构建完成：frontend/dist"
