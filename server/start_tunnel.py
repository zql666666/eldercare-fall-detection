#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
start_tunnel.py —— 内网穿透全自动：起 ngrok 隧道 → 取公网地址 → 回写云端回调 → 常驻
-----------------------------------------------------------------------------
用法：
    # 0) 首次：配置 ngrok authtoken
    #    免费获取：https://dashboard.ngrok.com/get-started/your-authtoken
    ngrok config add-authtoken <你的AUTHTOKEN>

    # 1) 起隧道 + 自动改云端回调地址 + 自动加 IP 白名单
    python start_tunnel.py

    # 2) 只起隧道，不动云端配置
    python start_tunnel.py --no-cloud

    # 3) 指定要暴露的端口（默认 8901 = 迪文云回调接收服务）
    python start_tunnel.py --port 8901

原理：
    ngrok http 8901  ->  https://xxxx.ngrok.app
    读本地管理 API http://127.0.0.1:4040/api/tunnels 取公网 URL
    调 dwin_cdp_config.js（CDP 接管已登录的 Edge）把云端回调改成
        https://xxxx.ngrok.app/cloud/callback
    并把出口 IP 加进云端 IP 白名单
    结果写入 dwin_cloud_tunnel.json

注意：ngrok 免费版每次重启域名会变，重启后重跑本脚本即可自动更新云端配置。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_JSON = os.path.join(ROOT, "dwin_cloud_tunnel.json")
NGROK_API = "http://127.0.0.1:4040/api/tunnels"

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(url, timeout=6):
    with _opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def detect_public_ip():
    for u in ("https://ifconfig.me", "https://api.ipify.org", "https://ipinfo.io/ip"):
        try:
            ip = _opener.open(u, timeout=8).read().decode("utf-8").strip()
            if ip and ip.count(".") == 3:
                return ip
        except Exception:
            continue
    return None


def which_ngrok():
    p = shutil.which("ngrok")
    if p:
        return p
    for c in (r"C:\Program Files\ngrok\ngrok.exe",
              r"C:\Users\24979\AppData\Local\Microsoft\WindowsApps\ngrok.exe"):
        if os.path.exists(c):
            return c
    return None


def check_token(ngrok):
    """优先直接读 ngrok.yml 判断 authtoken 是否已配置（快、不联网）。
    `ngrok config check` 会联网验证，token 无效时还会挂住，不适合做前置检查。
    """
    cands = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cands.append(os.path.join(local, "ngrok", "ngrok.yml"))
    cands += [os.path.expanduser("~/.ngrok2/ngrok.yml"),
              os.path.normpath(os.path.join(os.path.dirname(ngrok), "..", "ngrok.yml"))]
    for p in cands:
        try:
            if not os.path.exists(p):
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read()
            m = re.search(r"authtoken:\s*(\S+)", txt)
            if not m:
                return "MISSING  %s 里没有 authtoken 字段" % p
            tok = m.group(1).strip().strip('"').strip("'")
            # 只报告"有没有"，有效性由 ngrok 自己启动时报 ERR_NGROK_105 判定
            return ("FOUND  %s 已有 authtoken（长度 %d）；有效性将在启动隧道时由 ngrok 校验"
                    % (p, len(tok)))
        except Exception:
            continue
    # 兜底用命令行检查（最多 10 秒）
    try:
        r = subprocess.run([ngrok, "config", "check"], capture_output=True,
                           text=True, timeout=10)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return "config check 失败: %s" % e


def start_tunnel(ngrok, port):
    cmd = [ngrok, "http", str(port), "--log=stdout", "--log-format=logfmt"]
    print("▶ 启动隧道: %s" % " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    for _ in range(40):
        time.sleep(0.5)
        if proc.poll() is not None:
            # ngrok 已退出（多半是 authtoken 无效），返回 None 让上层打印原因
            return proc, None
        try:
            data = get_json(NGROK_API, timeout=3)
            for t in data.get("tunnels", []):
                if t.get("public_url"):
                    return proc, t["public_url"]
        except Exception:
            continue
    return proc, None


def update_cloud(url, whitelist):
    script = os.path.join(ROOT, "dwin_cdp_config.js")
    if not os.path.exists(script):
        return "找不到 dwin_cdp_config.js"
    cmd = ["node", script, "--callback", url]
    if whitelist:
        cmd += ["--whitelist", whitelist]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=150, cwd=ROOT)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return "CDP 配置失败: %s" % e


def main():
    ap = argparse.ArgumentParser(description="ngrok 隧道 + 云端回调自动配置")
    ap.add_argument("--port", type=int, default=8901, help="要暴露的本机端口（默认 8901）")
    ap.add_argument("--no-cloud", action="store_true", help="只起隧道，不改云端配置")
    a = ap.parse_args()

    ngrok = which_ngrok()
    if not ngrok:
        print("❌ 未找到 ngrok。安装：winget install ngrok.ngrok  或  https://ngrok.com/download")
        return 1

    print("== ngrok 配置检查 ==")
    info = check_token(ngrok)
    print(info.strip())
    if "MISSING" in info or "INVALID" in info:
        print("\n❌ ngrok 尚未配置可用的 authtoken。请先执行：")
        print("     ngrok config add-authtoken <你的AUTHTOKEN>")
        print("   免费获取（不用绑卡）：https://dashboard.ngrok.com/get-started/your-authtoken")
        print("   拿到一串长字符串后整段粘贴进去，回车即可。")
        return 2
    if "ERR_NGROK_105" in info or "does not look like a proper" in info:
        print("\n❌ authtoken 无效。请重新执行：ngrok config add-authtoken <你的AUTHTOKEN>")
        return 2

    pub_ip = detect_public_ip()
    print("\n本机出口 IP : %s" % (pub_ip or "探测失败"))

    proc, public_url = start_tunnel(ngrok, a.port)
    if not public_url:
        buf = []
        try:
            for _ in range(40):
                line = proc.stdout.readline()
                if not line:
                    break
                buf.append(line.rstrip())
        except Exception:
            pass
        blob = "\n".join(buf)
        if "ERR_NGROK_105" in blob or "does not look like a proper ngrok authtoken" in blob:
            print("\n❌ ngrok authtoken 无效（ERR_NGROK_105）。请执行：")
            print("     ngrok config add-authtoken <你的AUTHTOKEN>")
            print("   免费获取（不用绑卡）：https://dashboard.ngrok.com/get-started/your-authtoken")
            return 2
        print("❌ 隧道未能在 20s 内就绪。ngrok 输出如下：")
        for l in buf[:25]:
            print("   " + l)
        return 3

    callback = public_url.rstrip("/") + "/cloud/callback"
    print("\n✅ 隧道已建立")
    print("   公网地址 : %s" % public_url)
    print("   云端回调 : %s" % callback)

    info_obj = {
        "publicUrl": public_url,
        "callback": callback,
        "localPort": a.port,
        "publicIp": pub_ip,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(info_obj, f, ensure_ascii=False, indent=2)
    print("   本地记录 : %s" % OUT_JSON)

    if not a.no_cloud:
        print("\n== 回写云端回调地址 + IP 白名单（CDP 接管已登录 Edge）==")
        print(update_cloud(callback, pub_ip).strip()[-1400:])

    print("\n" + "=" * 56)
    print("  隧道运行中，Ctrl+C 结束。")
    print("  结束或重启后，请重跑本脚本以更新云端回调地址。")
    print("=" * 56)
    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\n停止隧道…")
        try:
            proc.terminate()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
