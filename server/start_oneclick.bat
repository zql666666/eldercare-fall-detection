@echo off
REM ============================================================
REM  One-click launcher for the whole Elder-Care backend stack.
REM  Starts: 8800 dashboard / 8802 link / dwin-cloud bridges /
REM           UDP printer(8900) / monitor window / ngrok tunnel / AI voice(8803).
REM  Press Ctrl+C in this window to stop everything.
REM  If you close this window (X), services keep running in background;
REM  stop them later with:  D:\python.exe oneclick_launcher.py --stop
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0"

set PY=D:\python.exe
if not exist "%PY%" (
  echo [ERR] %PY% not found. Fix the path or use system python.
  pause
  exit /b 1
)

echo Starting all services, please wait...
"%PY%" "%~dp0oneclick_launcher.py" %*
if errorlevel 1 pause
