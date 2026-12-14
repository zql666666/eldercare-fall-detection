@echo off
chcp 65001 >nul
title Yolo CAM - allow TCP 8800 inbound
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo.
  echo  [!] Please RIGHT CLICK this file and choose "Run as administrator".
  echo.
  pause
  exit /b 1
)

echo.
echo  Adding Windows Firewall inbound rule: TCP 8800 (all profiles)
netsh advfirewall firewall delete rule name="Yolo CAM 8800" >nul 2>&1
netsh advfirewall firewall add rule name="Yolo CAM 8800" dir=in action=allow protocol=TCP localport=8800 profile=any
echo.
echo  --- This PC IPv4 addresses (MaixCAM must reach one of these) ---
powershell -NoProfile -Command "Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | Select-Object InterfaceAlias,IPAddress | Format-Table -AutoSize"
echo  --- Server check ---
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8800/api/cam/diag' -TimeoutSec 3).Content | ConvertFrom-Json | Select-Object verdict,lan_ip,port | Format-List } catch { Write-Output 'server 8800 not running' }"
echo.
echo  On MaixCAM, set the server IP once (no repack needed):
echo      echo 10.68.96.110 ^> /root/eldercare_server_ip.txt
echo  ...or let v1.0.5 auto-probe common IPs on boot.
echo.
echo  NOTE: campus / public WiFi often enables AP isolation (devices cannot
echo  reach each other). In that case use a Windows Mobile Hotspot or a
echo  normal router, then re-check /api/cam/diag -> external_total.
echo.
pause
