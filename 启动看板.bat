@echo off
cd /d "%~dp0"

rem Python 解释器：优先项目内 .venv，其次本机 Conda 环境，最后 PATH 中的 python
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=D:\software\miniconda3\envs\exporter\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -V >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Create .venv or install Python 3.9+ and add it to PATH.
  pause
  exit /b 1
)
set "PORT=8788"
set "URL=http://127.0.0.1:%PORT%/"

if not exist "%PY%" (
  echo [ERROR] Python not found: %PY%
  pause
  exit /b 1
)

netstat -ano | findstr ":%PORT%" | findstr "LISTENING" >nul
if not errorlevel 1 (
  echo Dashboard is already running. Opening browser...
  start "" "%URL%"
  exit /b 0
)

echo Starting dashboard server (minimized window; close it to stop)...
start "dashboard %PORT%" /min "%PY%" -m services.web.app

set /a n=0
:wait
ping -n 2 127.0.0.1 >nul
set /a n+=1
netstat -ano | findstr ":%PORT%" | findstr "LISTENING" >nul
if not errorlevel 1 goto ready
if %n% lss 20 goto wait

echo [WARN] Server start timeout. Check the minimized window "dashboard %PORT%" for errors.
pause
exit /b 1

:ready
echo Ready. Opening browser...
start "" "%URL%"
exit /b 0
