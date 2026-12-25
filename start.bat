@echo off
chcp 65001 >nul
cd /d %~dp0
where python >nul 2>nul
if errorlevel 1 (
  echo 找不到 python，请先安装 Python 3.10+ 并加入 PATH
  pause
  exit /b 1
)
echo 启动 JM -> PDF 站: http://127.0.0.1:8765/
python app.py
pause
