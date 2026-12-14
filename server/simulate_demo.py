#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模拟演示：向服务端注入 4 个房间的数据（心跳 + 一次跌倒 + 一次烟雾超标 + 一次高温）
用法：先启动服务端，再运行本脚本，然后浏览器打开 http://127.0.0.1:8800/
"""
import time
from device_client import DeviceClient

ROOMS = [
    ("cam-101", "101 陈爷爷家"),
    ("cam-102", "102 李奶奶家"),
    ("cam-103", "103 活动室"),
    ("cam-104", "104 王爷爷家"),
]

print("== 注入 4 个房间心跳 ==")
clients = []
for dev, unit in ROOMS:
    c = DeviceClient(dev, unit, "http://127.0.0.1:8800")
    clients.append(c)
    c.report_heartbeat(persons=2, temp=25.5, smoke=8)
    time.sleep(0.2)

print("== 101 房：模拟跌倒 ==")
clients[0].report_fall(confidence=92)
time.sleep(0.3)

print("== 103 活动室：模拟烟雾超标(火警) ==")
clients[2].report_sensor(smoke=85)
time.sleep(0.3)

print("== 104 房：模拟温度偏高(注意) ==")
clients[3].report_sensor(temp=48.0)
time.sleep(0.3)

print("完成。浏览器打开 http://127.0.0.1:8800/ 查看大屏效果。")
