#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher.py — 老年社区监护系统 · 一键启动器

自检每个服务的进程是否已运行：已启动 -> 跳过；未启动 -> 拉起。
判定以「进程命令行含脚本名」为准（UDP 服务也可正确识别），端口探测只作健康提示。

双击 start_all.bat 打开图形按钮；命令行用法：
    python launcher.py --status     只看状态，不动任何进程
    python launcher.py --start      自检并启动（已运行跳过）
    python launcher.py --stop       全部停止
    python launcher.py              图形界面（默认）

服务清单见 SERVICES。想让桥接器改成 PC 直连屏，把 bridge 的 args 改成
["--mode", "serial", "--port", "COM3"] 即可。

【云->电脑 的两条路】
  1) mqtt  (推荐)：dwin_mqtt_bridge.js 出站连迪文云 MQTT broker
     ws://47.99.38.207:31884/mqtt，订阅 /dw/1/tx/{vender}/{cat}/{product}/#
     —— 不需要公网 IP、不需要内网穿透、不需要云端回调白名单。
  2) cloud (备用)：dwin_cloud_bridge.py 监听 8901 等云平台 HTTP 回调。
     这条路要求本机有公网可达地址（路由器端口映射 + 防火墙放行 + 云端
     ipWhiteList），一般配合 ngrok 使用，需要有效 authtoken。
     隧道脚本 start_tunnel.py 已从默认清单移除，需要时手动运行：
         ngrok config add-authtoken <你的token>
         python start_tunnel.py

【电脑 -> 云 上行】
  uplink: dwin_cloud_uplink.js 周期拉 /api/users，把每个用户名下所有设备、
  所有数值发布到迪文云 MQTT。下行桥接器会自动忽略这类回环报文。
  页面 dashboard.html 的用户列表 / 设备数值详情 / 云端链路状态都依赖它。
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
SERVER = "http://127.0.0.1:8800"

SERVICES = [
    dict(key="server", name="社区服务端 / 大屏 (HTTP 8800)",
         script="community_server.py", args=[], port=8800, kind="tcp"),
    dict(key="printer", name="UDP 实时打印 (8900)",
         script="detection_printer.py", args=[], port=8900, kind="udp"),
    # 注意：dwin_bridge.py（本地 HDL662B 串口直连屏）已停用。
    # 当前部署走「迪文云 MQTT 下行」拿真实传感器数据，串口桥接接不到硬件、
    # 只会灌假设备(dwin-101)污染大屏，故不再默认拉起。
    # 若日后要 PC 直连屏调试，手动：python dwin_bridge.py --port COM3 --once
    dict(key="mqtt", name="迪文云 MQTT 桥接 (云->电脑, 无需内网穿透)",
         script="dwin_mqtt_bridge.js",
         args=["--server", "http://127.0.0.1:8800", "--unit", "322室 zql"],
         runtime="node", kind="proc"),
    dict(key="uplink", name="设备信息上行云端 (电脑->云 MQTT)",
         script="dwin_cloud_uplink.js",
         args=["--server", "http://127.0.0.1:8800", "--interval", "10",
               "--publish-interval", "30"],
         runtime="node", kind="proc"),
    dict(key="cloud", name="迪文云 HTTP 回调桥接 + 主动读 (8901)",
         script="dwin_cloud_bridge.py",
         args=["--server", "http://127.0.0.1:8800", "--unit", "322室 zql",
               "--target-device-id", "cam-zql", "--listen-port", "8901",
               "--auto-read", "--auto-read-interval", "15"],
         kind="proc"),
]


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
          "\"Name='python.exe' OR Name='pythonw.exe' OR Name='node.exe'\" | "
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


def tcp_alive(port, timeout=0.35):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout):
            return True
    except Exception:
        return False


def _build_cmd(s):
    """按脚本类型组装启动命令。.js 用 Node 跑，其余用当前 Python 解释器。"""
    script = s["script"]
    full = os.path.join(ROOT, script)
    if s.get("runtime") == "node" or script.lower().endswith(".js"):
        node = shutil.which("node") or "node"
        return [node, full] + list(s.get("args", []))
    return [sys.executable, full] + list(s.get("args", []))


def status_of(s, procs):
    """(state, message, pids)，state: ok / warn / off"""
    key = s["script"].lower()
    pids = [pid for pid, cmd in procs if key in cmd.lower()]
    pid_txt = ",".join(str(p) for p in pids)
    if pids:
        if s.get("kind") == "tcp" and not tcp_alive(s["port"]):
            return ("warn", "进程在但端口未就绪 PID " + pid_txt, pids)
        return ("ok", "运行中 PID " + pid_txt, pids)
    if s.get("kind") == "tcp" and tcp_alive(s["port"]):
        return ("warn", "端口被其它程序占用", [])
    return ("off", "未启动", [])


# ---------------- 启动 / 停止 ----------------
def start_all(log=print):
    log("=== 自检开始：已运行跳过 / 未运行拉起 ===")
    procs = _ps_cmdlines()
    all_ok = True
    for s in SERVICES:
        st, msg, pids = status_of(s, procs)
        # 只要进程在就跳过（哪怕端口尚未就绪），绝不重复拉起第二个实例
        if pids:
            log("[SKIP] %-36s %s" % (s["name"], msg))
            continue
        if st == "warn":
            log("[WARN] %-36s %s" % (s["name"], msg))

        cmd = _build_cmd(s)
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        # Node 脚本要用 Node 跑；同时清掉代理环境变量，避免本机回环请求被代理拦截
        if s.get("runtime") == "node":
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                env.pop(k, None)
        kw = {}
        logfile = None
        if IS_WIN:
            # CREATE_NO_WINDOW：不弹黑框，但进程是独立进程，能在 launcher 退出后继续存活。
            # （CREATE_NEW_CONSOLE 在自动化/无桌面会话里会秒退；
            #   DETACHED_PROCESS 会随父进程一起被回收。）
            kw["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
        # 所有服务日志按各自脚本名落盘（Node 服务无窗口，日志尤其重要）
        log_path = os.path.join(ROOT, "logs", os.path.splitext(s["script"])[0] + ".log")
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            logfile = open(log_path, "a", encoding="utf-8", errors="replace")
            logfile.write("\n==== %s 启动 %s ====\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), s["script"]))
            logfile.flush()
        except Exception:
            logfile = None
        if logfile is not None:
            kw["stdout"] = logfile
            kw["stderr"] = subprocess.STDOUT
            kw["stdin"] = subprocess.DEVNULL
        try:
            p = subprocess.Popen(cmd, cwd=ROOT, env=env, **kw)
            log("[START] %-36s PID %d" % (s["name"], p.pid))
        except Exception as e:
            log("[FAIL] %s 启动失败: %s" % (s["name"], e))
            all_ok = False
            continue

        deadline = time.time() + 12
        ok = False
        exited = False
        while time.time() < deadline:
            time.sleep(0.8)
            if p.poll() is not None:
                log("[FAIL] 进程秒退 (exit=%s)，请看弹出的日志窗口" % p.returncode)
                all_ok = False
                exited = True
                break
            st2, msg2, _ = status_of(s, _ps_cmdlines())
            if st2 == "ok":
                log("[OK]   %s" % msg2)
                ok = True
                break
        if not ok and not exited:
            log("[WARN] %s 未在 12 秒内确认，请检查日志窗口" % s["name"])
            all_ok = False
        procs = _ps_cmdlines()
    log("=== 完成 ===")
    return all_ok


def stop_all(log=print):
    procs = _ps_cmdlines()
    log("=== 停止所有服务 ===")
    for s in SERVICES:
        _st, _msg, pids = status_of(s, procs)
        if not pids:
            log("[SKIP] 未运行: %s" % s["name"])
            continue
        for pid in pids:
            try:
                if IS_WIN:
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                   capture_output=True, timeout=6)
                else:
                    os.kill(pid, 15)
                log("[STOP] %s PID %d" % (s["name"], pid))
            except Exception as e:
                log("[FAIL] 停止 PID %d: %s" % (pid, e))


def print_status(log=print):
    procs = _ps_cmdlines()
    icon = {"ok": "[OK]", "warn": "[!!]", "off": "[--]"}
    for s in SERVICES:
        st, msg, _ = status_of(s, procs)
        log("%s %-36s %s" % (icon[st], s["name"], msg))


# ---------------- 图形按钮 ----------------
def run_gui():
    try:
        import tkinter as tk
        from tkinter import scrolledtext
    except ImportError:
        print("tkinter 不可用，请改用: python launcher.py --start / --status / --stop")
        return 1

    root = tk.Tk()
    root.title("老年社区监护系统 · 一键启动")
    root.geometry("760x500")
    root.minsize(680, 440)

    FONT = ("Microsoft YaHei", 10)
    TITLE = ("Microsoft YaHei", 15)
    COLOR = {"ok": "#1D9E75", "warn": "#BA7517", "off": "#9A9A9A"}

    tk.Label(root, text="老年社区监护系统", font=TITLE).pack(pady=(14, 2))
    tk.Label(root, text="自检进程：已启动的自动跳过，未启动的才拉起",
             font=FONT, fg="#666666").pack(pady=(0, 10))

    btn_start = tk.Button(root, text="▶  一键启动", font=("Microsoft YaHei", 13),
                          height=2, bg="#2D7FF9", fg="white",
                          activebackground="#1C63CC", relief="flat", cursor="hand2")
    btn_start.pack(fill="x", padx=24, pady=(0, 12))

    frame = tk.LabelFrame(root, text="服务状态", font=FONT, padx=10, pady=8)
    frame.pack(fill="x", padx=24)
    dots, labels = [], []
    for s in SERVICES:
        row = tk.Frame(frame)
        row.pack(fill="x", pady=3)
        c = tk.Canvas(row, width=14, height=14, highlightthickness=0)
        c.pack(side="left", padx=(2, 8))
        dot = c.create_oval(2, 2, 12, 12, fill=COLOR["off"], outline="")
        tk.Label(row, text=s["name"], font=FONT, width=40, anchor="w").pack(side="left")
        lb = tk.Label(row, text="检测中…", font=FONT, fg="#666666", anchor="w")
        lb.pack(side="left", fill="x", expand=True)
        dots.append((c, dot))
        labels.append(lb)

    bar = tk.Frame(root)
    bar.pack(fill="x", padx=24, pady=10)
    tk.Button(bar, text="刷新状态", font=FONT, width=12, command=lambda: refresh()).pack(side="left")
    tk.Button(bar, text="全部停止", font=FONT, width=12, command=lambda: on_stop()).pack(side="left", padx=8)
    tk.Button(bar, text="打开大屏", font=FONT, width=12,
              command=lambda: webbrowser.open(SERVER + "/")).pack(side="left")

    txt = scrolledtext.ScrolledText(root, font=("Consolas", 9), height=11,
                                    bg="#FAFAFA", relief="solid", borderwidth=1)
    txt.pack(fill="both", expand=True, padx=24, pady=(0, 14))

    def log(msg):
        def _append():
            txt.insert(tk.END, msg + "\n")
            txt.see(tk.END)
        try:
            root.after(0, _append)
        except Exception:
            print(msg)

    def paint(procs):
        for i, s in enumerate(SERVICES):
            st, msg, _ = status_of(s, procs)
            c, dot = dots[i]
            c.itemconfig(dot, fill=COLOR[st])
            labels[i].config(text=msg, fg=COLOR[st] if st != "off" else "#888888")

    def refresh():
        def work():
            procs = _ps_cmdlines()
            try:
                root.after(0, lambda p=procs: paint(p))
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def on_start():
        btn_start.config(state=tk.DISABLED, text="正在自检并启动…")

        def work():
            log("=== 用户点击一键启动 ===")
            try:
                start_all(log=log)
            except Exception as e:
                log("[ERR] %s" % e)
            try:
                root.after(0, lambda: btn_start.config(state=tk.NORMAL, text="▶  一键启动"))
                root.after(0, refresh)
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def on_stop():
        def work():
            stop_all(log=log)
            try:
                root.after(0, refresh)
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    btn_start.config(command=on_start)
    log("就绪。点「一键启动」开始自检；每 3 秒自动刷新状态。")
    refresh()

    def tick():
        refresh()
        root.after(3000, tick)
    root.after(3000, tick)
    root.mainloop()
    return 0


def main():
    ap = argparse.ArgumentParser(description="老年社区监护系统一键启动器")
    ap.add_argument("--status", action="store_true", help="只看状态")
    ap.add_argument("--start", action="store_true", help="自检并启动")
    ap.add_argument("--stop", action="store_true", help="全部停止")
    a = ap.parse_args()
    if a.status:
        print_status()
        return 0
    if a.start:
        return 0 if start_all() else 1
    if a.stop:
        stop_all()
        return 0
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
