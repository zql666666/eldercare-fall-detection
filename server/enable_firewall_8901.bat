@echo off
REM ===========================================================================
REM  放行 8901 入站端口（迪文云回调接收服务）
REM  用法：右键本文件 -> "以管理员身份运行"
REM  作用：让路由器转发过来的公网请求能进入本机 8901
REM ===========================================================================
chcp 65001 >nul
echo.
echo  正在放行 TCP 8901 入站端口（迪文云回调接收）...
echo.

netsh advfirewall firewall delete rule name="DWIN Cloud Bridge 8901" >nul 2>&1
netsh advfirewall firewall add rule name="DWIN Cloud Bridge 8901" dir=in action=allow protocol=TCP localport=8901 profile=any

if errorlevel 1 (
    echo.
    echo  [失败] 未能添加规则。请确认是"以管理员身份运行"。
    pause
    exit /b 1
)

echo.
echo  [成功] 已放行 8901 入站端口。
echo.
echo  接下来请在路由器上做端口映射（端口转发）：
echo     外部端口 8901  ->  内部 IP [本机局域网IP]  内部端口 8901
echo     协议 TCP
echo.
echo  本机局域网 IP 查询命令：ipconfig
echo.
echo  然后验证外网可达性：
echo     用手机流量访问 http://[你的公网IP]:8901/
echo     返回 {"ok": true, ...} 即表示云平台可以回调到你的电脑。
echo.
pause
