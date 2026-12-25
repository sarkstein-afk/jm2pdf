#!/usr/bin/env bash
# JM -> PDF 一键安装并启动（macOS / Linux 终端）
# 用法： bash install-mac-linux.sh
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/3] 检查 Python ..."
if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "没有找到 Python 3。请先安装："
  echo "  macOS:  brew install python@3.12    （或从 python.org 下载安装包）"
  echo "  Linux:  sudo apt install python3 python3-venv   /   sudo dnf install python3"
  exit 1
fi
$PY -c 'import sys; assert sys.version_info >= (3,10), f"需要 Python 3.10+，当前 {sys.version.split()[0]}"'

echo "[2/3] 创建虚拟环境并安装依赖（首次约 1~3 分钟）..."
if [ ! -x .venv/bin/python ]; then
  $PY -m venv .venv
fi
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt

echo "[3/3] 启动： http://127.0.0.1:8765/ （Ctrl+C 停止）"
if command -v open >/dev/null 2>&1; then
  ( sleep 1.5; open http://127.0.0.1:8765/ ) &
elif command -v xdg-open >/dev/null 2>&1; then
  ( sleep 1.5; xdg-open http://127.0.0.1:8765/ ) &
fi
exec .venv/bin/python app.py
