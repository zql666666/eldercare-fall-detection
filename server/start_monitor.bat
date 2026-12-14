@echo off
REM ============================================================
REM  Start screen-link service (8802) + desktop monitor window
REM  Usage: double-click this file, or run from cmd.
REM  Prerequisite: main server on 8800 must already be running.
REM ============================================================
setlocal
set PY=D:\python.exe
set DIR=%~dp0

echo [1/2] Starting screen_link.py on port 8802 ...
start "screen_link 8802" /D "%DIR%" "%PY%" "%DIR%screen_link.py"

REM give the HTTP service time to bind before the GUI starts polling
timeout /t 2 /nobreak >nul

echo [2/2] Starting desktop monitor window ...
start "monitor window" /D "%DIR%" "%PY%" "%DIR%monitor_window.py"

echo.
echo Done. Web version: http://127.0.0.1:8802/
echo Snapshot API     : http://127.0.0.1:8802/api/monitor/snapshot
echo.
echo Close the two new windows to stop the service.
endlocal
