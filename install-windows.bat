@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 一键安装并启动 JM -> PDF（Windows）
rem 1) 有 Python 就直接用；2) 没 Python 自动下载官方 Python 并安装；
rem 3) 后台按需装依赖（venv）；4) 启动并打开浏览器。

where py >nul 2>nul
if %errorlevel%==0 (
  set "PY=py -3"
) else (
  where python >nul 2>nul
  if %errorlevel%==0 (
    set "PY=python"
  ) else (
    echo [1/4] 没找到 Python，自动下载安装官方 Python 3.12 ...
    set "PYINST=%~dp0python-installer.exe"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe' -OutFile '%PYINST%' -UseBasicParsing; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
    if not exist "%PYINST%" (
      echo 下载 Python 失败，请手动安装 https://www.python.org/downloads/ 后重试。
      pause
      exit /b 1
    )
    echo 正在安装 Python（会弹 UAC，请点“是”）...
    "%PYINST%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1
    set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%PATH%"
    set "PY=python"
  )
)

if not exist ".venv\Scripts\python.exe" (
  echo [2/4] 创建虚拟环境 ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo 创建虚拟环境失败。请确认已安装 Python 3.10+。
    pause
    exit /b 1
  )
)

echo [3/4] 安装依赖（首次需要 1~3 分钟）...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo 安装依赖失败，请检查网络后重试。
  pause
  exit /b 1
)

echo [4/4] 启动服务 ...
start "" http://127.0.0.1:8765/
".venv\Scripts\python.exe" app.py
pause
