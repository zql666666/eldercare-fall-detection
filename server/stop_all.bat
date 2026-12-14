@echo off
REM ============================================================
REM  One-click STOP for the whole Elder-Care backend stack.
REM  Double-click to stop everything the launcher started:
REM  8800 dashboard / 8802 link / dwin-cloud bridges /
REM  UDP printer(8900) / monitor window / ngrok tunnel / AI voice(8803).
REM  Also cleans up ngrok and any leftover service processes.
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0"

set PY=D:\python.exe
if not exist "%PY%" (
  set PY=python
)

echo Stopping all services...
"%PY%" "%~dp0oneclick_launcher.py" --stop
echo.
echo Done. All services have been stopped.
timeout /t 3 >nul
