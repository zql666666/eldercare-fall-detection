#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
detection_printer.py — 电脑端「端口实时打印」监听器
==================================================
配合 MaixCAM 端 logic.py 的 RAW_UDP_EN（默认开）使用：
  板端把每帧检测摘要以 UDP 推到本机指定端口, 此脚本监听并打印(带时间戳)。

用法:
    python detection_printer.py            # 默认监听 0.0.0.0:8900
    python detection_printer.py 8900       # 指定端口
    python detection_printer.py 8900 192.168.1.50   # 只收该来源 IP (过滤)

输出示例:
    [14:23:01] 101室 cam-101 | 状态=正常活动 人数=1 fall=None lying=None normal=0.83 coco_person=True
    [14:23:06] 101室 cam-101 | 状态=卧床休息中 人数=1 sleep=00:15 fall=None lying=0.91 normal=None
依赖: 仅标准库 (socket / json / time / sys)
"""
import json
import socket
import sys
import time

# Windows 控制台或重定向到日志文件时，stdout 默认用 GBK 编码，
# 而 GBK 不认识 emoji，会导致 print 直接抛 UnicodeEncodeError 让进程崩溃。
# 统一强制 UTF-8 输出，从根上消除该崩溃。
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8900
    only_src = sys.argv[2] if len(sys.argv) > 2 else None

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
    print("=" * 64)
    print("[LISTENER] 端口打印监听器已启动: udp://0.0.0.0:%d" % port)
    if only_src:
        print("   仅接收来源 IP: %s" % only_src)
    print("   等待 MaixCAM 推送检测数据... (Ctrl+C 退出)")
    print("=" * 64)

    try:
        while True:
            data, addr = sock.recvfrom(65535)
            if only_src and addr[0] != only_src:
                continue
            try:
                p = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                print("[%s] <%s> 原始: %r" % (time.strftime("%H:%M:%S"),
                                              addr[0], data[:200]))
                continue
            line = _fmt(p)
            print("[%s] %s" % (p.get("t", time.strftime("%H:%M:%S")), line))
    except KeyboardInterrupt:
        print("\n[EXIT] 已退出")
    finally:
        sock.close()


def _fmt(p):
    """把 payload 拼成一行易读文本"""
    unit = p.get("unit", "?")
    dev = p.get("device", "?")
    sn = p.get("state_name", p.get("state", "?"))
    alert = p.get("alert", 0)
    persons = p.get("persons", 0)
    sleep = p.get("sleep_hm", "00:00")
    fall = p.get("fall")
    lying = p.get("lying")
    normal = p.get("normal")
    coco = p.get("coco_person", False)
    parts = ["%s %s | 状态=%s 人数=%d" % (unit, dev, sn, persons)]
    if alert:
        parts.append("alert=%s" % alert)
    if sleep and sleep != "00:00":
        parts.append("sleep=%s" % sleep)
    parts.append("fall=%s lying=%s normal=%s" % (fall, lying, normal))
    parts.append("coco_person=%s" % coco)
    return " ".join(parts)


if __name__ == "__main__":
    main()
