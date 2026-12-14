@echo off
chcp 65001 >nul
setlocal

rem ============================================================
rem  Open a "remote-controllable" Edge window for the assistant.
rem  Copies only a few profile basics (~1 MB), not the whole 1.4 GB User Data.
rem  NOTE: DWIN keeps its token in sessionStorage, which does NOT survive a new
rem        browser session -> a fresh sign-in in this window is usually needed.
rem  Profile copy lives in %TEMP%, so the project folder stays clean.
rem ============================================================

set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=C:\Program Files\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" (
  echo [ERROR] msedge.exe not found. Edit the EDGE variable in this file.
  pause
  exit /b 1
)

set "SRC=%LOCALAPPDATA%\Microsoft\Edge\User Data"
set "DST=%TEMP%\edge_dwin_debug"
if not exist "%DST%\Default\Network" mkdir "%DST%\Default\Network"

echo [1/2] Copying profile basics (a fresh sign-in is usually needed) ...
copy /Y "%SRC%\Local State"                    "%DST%\Local State"                    >nul 2>&1
copy /Y "%SRC%\Default\Network\Cookies"       "%DST%\Default\Network\Cookies"       >nul 2>&1
copy /Y "%SRC%\Default\Login Data"            "%DST%\Default\Login Data"            >nul 2>&1
copy /Y "%SRC%\Default\Preferences"           "%DST%\Default\Preferences"           >nul 2>&1
copy /Y "%SRC%\Default\Secure Preferences"    "%DST%\Default\Secure Preferences"    >nul 2>&1
copy /Y "%SRC%\Default\Web Data"              "%DST%\Default\Web Data"              >nul 2>&1

echo [2/2] Launching Edge with CDP on port 9222 ...
start "" "%EDGE%" --remote-debugging-port=9222 --remote-allow-origins=* --user-data-dir="%DST%" --no-first-run --no-default-browser-check "http://merchant.dwinhmi.com.cn/"

echo.
echo ------------------------------------------------------------
echo  Edge is opening. Keep this window's Edge tab on the DWIN site.
echo  If it asks you to sign in, sign in ONCE, then tell the assistant "go".
echo  Verify: http://127.0.0.1:9222/json/version
echo  Profile: %DST%
echo ------------------------------------------------------------
timeout /t 6 >nul
