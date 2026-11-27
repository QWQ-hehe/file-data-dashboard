@echo off
cd /d "%~dp0"

set "PY=D:\software\miniconda3\envs\exporter\python.exe"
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
