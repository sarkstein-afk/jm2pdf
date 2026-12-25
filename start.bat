@echo off
chcp 65001 >nul
cd /d %~dp0
set PY=C:\Users\sasa\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe
if not exist "%PY%" (
  echo 找不到内嵌 Python: %PY%
  pause
  exit /b 1
)
echo 启动 JM -> PDF 站: http://127.0.0.1:8765/
"%PY%" app.py
pause
