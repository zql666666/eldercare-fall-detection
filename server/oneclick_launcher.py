#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oneclick_launcher.py — 智慧养老监护 · 全套一键启动器

一次性拉起整套后端 + 内网穿透；Ctrl+C 一键全部停止；也可单独 --stop / --status。

启动的服务：
  1) community_server.py     社区服务端 / 大屏 (8800)
  2) screen_link.py          迪文屏联动服务 (8802, 自动读屏 / 跌倒写 type=1 / 时间下发)
  3) dwin_mqtt_bridge.js     迪文云 MQTT 桥接 (云 -> 电脑, 无需公网 IP)
  4) dwin_cloud_uplink.js    设备信息云端上行 (电脑 -> 云 MQTT)
  5) dwin_cloud_bridge.py    云端主动读 + 8901 回调
  6) detection_printer.py    UDP 实时打印 (8900)
  7) monitor_window.py       桌面置顶监控小窗 (需 tkinter -> D:\\python.exe)
  8) ngrok tcp 8800          内网穿透 (把本地 8800 暴露成公网 TCP, 供 MaixCAM 跨网段连)

ngrok 公网地址会写入 ngrok_url.txt，复制给板端：
  MaixCAM 上执行：echo <文件内容> > /root/eldercare_server_url.txt
即可，无需重新打包安装包。

设计要点（重要，踩过坑）：
  - 子进程用 CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP 创建：
    既能独立存活（不被父进程回收），又不会在控制台 Ctrl+C 时被误杀，
    由本启动器的 stop_all() 显式温柔终止。绝不用 DETACHED_PROCESS（会被整组回收）。
  - 全部清掉 HTTP_PROXY 等代理变量：代理会拦截本机回环请求，且 ngrok 把代理当付费特性报错。
  - 启动前按「命令行含脚本名」做自检：已运行则跳过，避免双击两次拉起多个实例抢端口。
"""

import os
import sys
import time
import json
import signal
import socket
import subprocess
import threading

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"

# 解释器 / 工具
PY = r"D:\python.exe"
# 语音桥接需 sherpa-onnx / edge-tts / imageio-ffmpeg，这些装在 Miniconda 环境
PY_VOICE = r"D:\Miniconda\python.exe"
if not os.path.isfile(PY_VOICE):
    PY_VOICE = PY          # 回退：若 Miniconda 不在，尝试默认解释器
NODE = r"D:\Nodejs\node.exe"
NGROK = (r"C:\Users\24979\Desktop\ngrok-v3-stable-windows-amd64"
         r"\ngrok-v3-stable-windows-amd64\ngrok.exe")
# 用 http --scheme=http 8800 而非 tcp 8800：
#   - 免费账户 TCP 端点强制绑卡(ERR_NGROK_8013)；HTTP 隧道无需绑卡。
#   - --scheme=http 只开明文 80 端口、不做 http->https 重定向，
#     MaixCAM 的 urllib 不支持 TLS，只能走明文，正好匹配。
NGROK_ARGS = ["http", "--scheme=http", "8800"]
NGROK_TARGET = "8800"

LOGS = os.path.join(ROOT, "logs")
os.makedirs(LOGS, exist_ok=True)
PID_FILE = os.path.join(ROOT, "oneclick.pids")
NGROK_URL_FILE = os.path.join(ROOT, "ngrok_url.txt")

# 各服务：(key, 展示名, 运行时[py|node|ngrok], 脚本/可执行, [参数], 端口(可无), 类型[tcp|udp|proc])
SERVICES = [
    ("server",      "社区服务端 / 大屏 (8800)",  "py", "community_server.py", [], 8800, "tcp"),
    ("screen_link", "联动服务 (8802)",          "py", "screen_link.py",      [], 8802, "tcp"),
    ("mqtt",        "迪文云 MQTT 桥接",          "node", "dwin_mqtt_bridge.js",
     ["--server", "http://127.0.0.1:8800", "--unit", "322室 zql"], None, "proc"),
    ("uplink",      "设备信息上行云端",          "node", "dwin_cloud_uplink.js",
     ["--server", "http://127.0.0.1:8800", "--interval", "10", "--publish-interval", "30"], None, "proc"),
    ("cloud",       "迪文云回调桥接 (8901)",     "py", "dwin_cloud_bridge.py",
     ["--server", "http://127.0.0.1:8800", "--unit", "322室 zql",
      "--target-device-id", "cam-zql", "--listen-port", "8901",
      "--auto-read", "--auto-read-interval", "15"], 8901, "tcp"),
    ("printer",     "UDP 实时打印 (8900)",       "py", "detection_printer.py", [], 8900, "udp"),
    ("monitor",     "桌面监控小窗",              "py", "monitor_window.py",   [], None, "proc"),
    # AI 语音桥接 (8803)：ASR + gemma 应答 + TTS + 对话记录；用带 AI 依赖的解释器
    ("voice",       "AI 语音桥接 (8803)",        "py", "voice_ai_bridge.py",
     ["--port", "8803"], 8803, "tcp", PY_VOICE),
]


# 不带代理的环境 (ngrok / 本地回环都怕 HTTP_PROXY)
def clean_env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
              "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["PYTHONUNBUFFERED"] = "1"
    return env


ENV = clean_env()

procs = []          # [(name, Popen)]  仅记录本次启动的
lock = threading.Lock()


# ---------------- 进程自检 ----------------
def _ps_cmdlines():
    """返回 [(pid, cmdline)]。Windows 用 PowerShell，其它平台读 /proc。"""
    out = []
    if not IS_WIN:
        try:
            for p in os.listdir("/proc"):
                if not p.isdigit():
                    continue
                try:
                    cmd = open("/proc/%s/cmdline" % p, "rb").read().replace(b"\0", b" ")
                    out.append((int(p), cmd.decode("utf-8", "replace")))
                except Exception:
                    pass
        except Exception:
            pass
        return out

    ps = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
          "Get-CimInstance Win32_Process -Filter "
          "\"Name='python.exe' OR Name='pythonw.exe' OR Name='node.exe' "
          "OR Name='ngrok.exe'\" | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=12)
    except Exception:
        return out
    for line in (r.stdout or "").splitlines():
        if "|" not in line:
            continue
        pid, cmd = line.split("|", 1)
        try:
            out.append((int(pid.strip()), cmd.strip()))
        except ValueError:
            pass
    return out


def _is_running(script_key):
    """按命令行是否含脚本名判断该服务是否已运行。"""
    key = script_key.lower()
    return any(key in cmd.lower() for _, cmd in _ps_cmdlines())


def tcp_alive(port, timeout=0.4):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout):
            return True
    except Exception:
        return False


# ---------------- 启动 ----------------
def _spawn(exe, args, log_name):
    log_path = os.path.join(LOGS, "oneclick_%s.log" % log_name)
    kw = {}
    if IS_WIN:
        # CREATE_NO_WINDOW: 不弹黑框；CREATE_NEW_PROCESS_GROUP: 独立进程组，
        # 不被控制台 Ctrl+C 误杀，由本启动器显式终止。
        kw["creationflags"] = (subprocess.CREATE_NO_WINDOW
                               | subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        f = open(log_path, "ab", buffering=0)
        f.write(("==== %s 启动 ====\n" % time.strftime("%Y-%m-%d %H:%M:%S")).encode("utf-8"))
        p = subprocess.Popen(
            [exe] + args, cwd=ROOT, env=ENV,
            stdout=f, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, **kw)
        with lock:
            procs.append((log_name, p))
        print("  ✅ %-22s PID=%-6d -> %s" % (log_name, p.pid, log_path))
        return True
    except Exception as e:
        print("  ❌ %-22s 启动失败: %s" % (log_name, e))
        return False


def launch():
    for svc in SERVICES:
        # 元组兼容 7 项(旧) / 8 项(末位为指定解释器)
        key, name, runtime, script, args, port, kind = svc[:7]
        exe = svc[7] if len(svc) > 7 else None
        if _is_running(script):
            print("  ⏭  %-22s 已在运行，跳过" % name)
            continue
        if kind == "tcp" and tcp_alive(port):
            print("  ⚠  %-22s 端口 %d 已被占用(非本启动器进程)，跳过" % (name, port))
            continue
        if runtime == "py":
            ok = _spawn(exe or PY, [script] + list(args), script)
        elif runtime == "node":
            ok = _spawn(NODE, [script] + list(args), script)
        else:
            ok = False
        if not ok:
            continue
        # 给一点时间确认没秒退
        time.sleep(0.6)
        with lock:
            p = next((pp for nn, pp in procs if nn == script), None)
        if p is not None and p.poll() is not None:
            print("  ❌ %-22s 进程秒退 (exit=%s)，详见日志" % (name, p.returncode))
    # ngrok
    launch_ngrok()


def ngrok_authtoken_present():
    """ngrok 的 TCP 隧道前置条件：是否已配置 authtoken。"""
    cands = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "ngrok", "ngrok.yml"),
        os.path.join(os.environ.get("USERPROFILE", ""), ".config", "ngrok", "ngrok.yml"),
        os.path.join(os.path.dirname(NGROK), "ngrok.yml"),
    ]
    for p in cands:
        try:
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                if "authtoken" in txt and "xxxxxxxx" not in txt:
                    return True
        except Exception:
            pass
    return False


def launch_ngrok():
    if not os.path.exists(NGROK):
        print("  ⚠  ngrok 未找到: %s" % NGROK)
        return
    if any("ngrok.exe" in cmd.lower() and "--scheme=http" in cmd and NGROK_TARGET in cmd
           for _, cmd in _ps_cmdlines()):
        print("  ⏭  ngrok 已在运行，跳过")
        return
    if not ngrok_authtoken_present():
        print("  ⚠  ngrok 未配置 authtoken，跳过启动。")
        print("     只需执行一次： ngrok config add-authtoken <你的token>")
        print("     token 见 https://dashboard.ngrok.com/get-started/your-authtoken")
        return
    _spawn(NGROK, NGROK_ARGS, "ngrok")


def save_pids():
    try:
        with open(PID_FILE, "w") as fh:
            with lock:
                for name, p in procs:
                    fh.write("%d %s\n" % (p.pid, name))
    except Exception:
        pass


def _post_server_url(url):
    """把 ngrok 公网地址 POST 给本地 8800 服务端，供大屏读取展示。
    强制不走代理，避免本机回环请求被 HTTP_PROXY 拦截。"""
    import urllib.request
    body = json.dumps({"url": url, "source": "oneclick"}).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:8800/api/server_url",
        data=body, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.open(req, timeout=3).read()


def ngrok_poll():
    """轮询 ngrok 本地 API，拿到公网地址就写文件并提示。"""
    written = False
    waited = 0
    while True:
        time.sleep(3)
        waited += 3
        try:
            with socket.create_connection(("127.0.0.1", 4040), 1.0) as s:
                s.settimeout(2)
                s.sendall(b"GET /api/tunnels HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                raw = b""
                while True:
                    try:
                        chunk = s.recv(4096)
                    except Exception:
                        break
                    if not chunk:
                        break
                    raw += chunk
            body = raw.split(b"\r\n\r\n", 1)[-1]
            data = json.loads(body.decode("utf-8", "replace"))
            for t in data.get("tunnels", []):
                url = t.get("public_url", "")
                if url and NGROK_TARGET in str(t.get("config", {}).get("addr", "")):
                    with open(NGROK_URL_FILE, "w") as fh:
                        fh.write(url + "\n")
                    # 顺手生成「一键下发到板端」命令文件
                    try:
                        with open(os.path.join(ROOT, "ngrok_device_cmd.txt"), "w") as fh:
                            fh.write("# 在 MaixCAM 终端执行下面这行，重启板端程序即可走公网:\n")
                            fh.write("echo %s > /root/eldercare_server_url.txt\n" % url)
                    except Exception:
                        pass
                    # 自动下发到本地 8800 服务端（大屏可读取展示 /api/server_url）
                    try:
                        _post_server_url(url)
                    except Exception:
                        pass
                    if not written:
                        written = True
                        print("\n" + "=" * 64)
                        print("🌐 ngrok 公网地址已就绪:")
                        print("   %s" % url)
                        print("   已自动写入 8800 的 /api/server_url，大屏可显示。")
                        print("   板端下发命令见 ngrok_device_cmd.txt:")
                        print("     echo %s > /root/eldercare_server_url.txt" % url)
                        print("   然后重启板端程序，大屏 CAM 即会显示在线。")
                        print("=" * 64 + "\n")
                    return
        except Exception:
            pass
        # ngrok 起来了但没隧道 → 看日志(可能为 ERR_NGROK_8013 绑卡 / 代理残留)
        # ngrok 进程直接退出   → 多半是 authtoken 缺失或代理拦截
        with lock:
            ngrok_alive = any("ngrok" == n and p.poll() is None for n, p in procs)
        if not written and waited >= 9:
            if ngrok_alive:
                with open(NGROK_URL_FILE, "w") as fh:
                    fh.write("# ngrok 已运行但未建立 HTTP 隧道：查看 logs/oneclick_ngrok.log 末尾的错误码。\n")
                    fh.write("# 若提示 ERR_NGROK_8013：去 https://dashboard.ngrok.com/settings#id-verification 绑一张卡(仅验证不扣费)。\n")
                    fh.write("# 若提示 ERR_NGROK_9009(代理)：本启动器已自动清空 HTTP_PROXY/https_proxy，重开应可。\n")
                print("\n⚠️  ngrok 已启动，但 HTTP 隧道未建立。请查看 logs/oneclick_ngrok.log 末尾的错误码：")
                print("   - ERR_NGROK_8013：免费账户仍可能要绑卡(仅验证不扣费)，去")
                print("     https://dashboard.ngrok.com/settings#id-verification 绑定后重开。")
                print("   - ERR_NGROK_9009：代理被当成付费特性；本启动器已清空代理变量，重开即可。\n")
            else:
                with open(NGROK_URL_FILE, "w") as fh:
                    fh.write("# ngrok 进程已退出：请确认已执行 ngrok config add-authtoken <token>，且网络未被代理拦截。\n")
                    fh.write("# token: https://dashboard.ngrok.com/get-started/your-authtoken\n")
                print("\n⚠️  ngrok 进程已退出：请确认已配置 authtoken（ngrok config add-authtoken <token>），")
                print("   且本机没有 HTTP_PROXY/https_proxy 拦截（本启动器已自动清空，重开即可）。\n")
            print("   备选(更简单、不依赖 ngrok)：电脑开「移动热点」→ MaixCAM 连该热点，")
            print("   地址 192.168.137.1，设备端 v1.0.6 开机自动连。详见 DEPLOY.md。\n")
            return


# ---------------- 停止（按脚本名兜底，可跨启动清场） ----------------
def stop_all():
    print("\n正在停止全部服务…")
    # 1) 终止本次启动跟踪的进程
    with lock:
        items = list(procs)
    for name, p in items:
        _kill(p)

    # 2) 兜底：命令行里还残留的服务 / ngrok 全部干掉（防双击两次或 X 关闭遗留）
    targets = [s[3].lower() for s in SERVICES] + ["ngrok"]
    killed = set()
    for pid, cmd in _ps_cmdlines():
        cl = cmd.lower()
        if "oneclick_launcher" in cl:      # 别自杀
            continue
        if any(t in cl for t in targets) and ("ngrok" in cl or "tcp" in cl or
                                              any(t in cl for t in [s[3].lower() for s in SERVICES])):
            _kill_pid(pid)
            killed.add(pid)

    # ngrok 单独按特征清（http --scheme=http 8800）
    for pid, cmd in _ps_cmdlines():
        if "ngrok.exe" in cmd.lower() and "--scheme=http" in cmd and NGROK_TARGET in cmd:
            _kill_pid(pid)
            killed.add(pid)

    try:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
    except Exception:
        pass
    print("已全部停止。")


def _kill(p):
    try:
        if p.poll() is None:
            p.terminate()
    except Exception:
        pass


def _kill_pid(pid):
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=6)
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def print_status():
    procs_now = _ps_cmdlines()
    print("--- 服务状态 ---")
    for svc in SERVICES:
        key, name, runtime, script, args, port, kind = svc[:7]
        running = any(script.lower() in cmd.lower() for _, cmd in procs_now)
        if running:
            extra = ""
            if kind == "tcp":
                extra = " (端口可达)" if tcp_alive(port) else " (进程在,端口未就绪)"
            print("  ✅ %-22s 运行中%s" % (name, extra))
        elif kind == "tcp" and tcp_alive(port):
            print("  ⚠  %-22s 端口 %d 被其它程序占用" % (name, port))
        else:
            print("  ❌ %-22s 未启动" % name)
    ngrok_run = any("ngrok.exe" in c.lower() and "--scheme=http" in c and NGROK_TARGET in c
                    for _, c in procs_now)
    print("  %s ngrok 内网穿透 (HTTP 明文隧道)" % ("✅" if ngrok_run else "❌"))


# ---------------- 主流程 ----------------
def main():
    ap = __import__("argparse").ArgumentParser(description="智慧养老监护 全套一键启动器")
    ap.add_argument("--start", action="store_true", help="拉起全套并驻留(默认)")
    ap.add_argument("--stop", action="store_true", help="停止全部服务")
    ap.add_argument("--status", action="store_true", help="查看运行状态")
    a = ap.parse_args()

    if a.status:
        print_status()
        return 0
    if a.stop:
        stop_all()
        return 0

    print("=" * 64)
    print("  智慧养老监护 · 一键启动 (全套后端 + 内网穿透)")
    print("  Ctrl+C 停止全部；或另开窗口运行: python oneclick_launcher.py --stop")
    print("=" * 64)
    launch()
    save_pids()
    t = threading.Thread(target=ngrok_poll, daemon=True)
    t.start()
    # 健康检查
    time.sleep(4)
    print("\n--- 健康检查 ---")
    for port, label, logf in ((8800, "社区服务端 8800", "community_server.py"),
                              (8802, "联动服务 8802", "screen_link.py"),
                              (8803, "AI 语音桥接 8803", "voice_ai_bridge.py")):
        if tcp_alive(port):
            print("  ✅ %s 可达" % label)
        else:
            print("  ❌ %s 未响应(看 logs/oneclick_%s.log)" % (label, logf))
    print("\n大屏:            http://127.0.0.1:8800/")
    print("监控小窗(网页):  http://127.0.0.1:8802/")
    print("CAM 诊断:        http://127.0.0.1:8800/api/cam/diag")
    print("ngrok 公网地址:  %s (未就绪时见上方提示)\n" % NGROK_URL_FILE)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        stop_all()


if __name__ == "__main__":
    main()
