#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MaixCAM 端上报客户端（零依赖，urllib 标准库，MaixCAM 自带 Python 可直接跑）

用法：
    在 MaixCAM 上把 SERVER 改成电脑的局域网 IP（服务端启动时会打印"局域网访问"地址），
    然后在你的检测主循环里调用 client.report_*() 即可。

集成示例（与 yolo_to_dwin_demo.py / main.py 的主循环合并）：
    from device_client import DeviceClient
    client = DeviceClient(device_id="cam-101", unit="101室", server="http://192.168.1.50:8800")
    while True:
        ...  # YOLO 推理 + 融合
        client.report_heartbeat(persons=2, state=STATUS_LYING, sleep_hm="01:23")
        if state == STATUS_ALARM:
            client.report_fall(confidence=90, alert_type=ALERT_FALL)
        ...  # 传感器读数
        client.report_sensor(temp=26.5, smoke=12)

状态编码（与迪文屏 / dwin_serial.py 一致）：
    0 正常活动 / 1 卧床(睡眠中) / 2 报警 / 3 空房间
报警类型：0 无 / 1 跌倒 / 2 烟雾 / 3 高温
"""
import json
import time
import urllib.request

# 绕过系统代理（本机/局域网直连，防止代理软件劫持导致上报失败）
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class DeviceClient:
    # 默认端口 8800（本机 8000 被 Windows 保留段占用，会报 WinError 10013）
    def __init__(self, device_id, unit, server="http://127.0.0.1:8800"):
        self.device_id = device_id
        self.unit = unit
        self.server = server.rstrip("/")

    def _post(self, path, payload, timeout=4):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.server + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with _opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            # 网络抖动不阻塞检测主循环，打印即可
            print("[device_client] 上报失败:", e)
            return None

    # ---- 心跳：每 10~30 秒一次，带房间实时状态 ----
    # state:      0正常 / 1卧床(睡眠中) / 2报警 / 3空房
    # alert_type: 0无 / 1跌倒 / 2烟雾 / 3高温
    # sleep_hm:   "HH:MM" 睡眠时长字符串
    def report_heartbeat(self, persons=0, state=None, alert_type=None,
                         sleep_hm=None, temp=None, smoke=None, fall=False):
        extra = {"persons": persons, "state": state,
                 "alert_type": alert_type, "sleep_hm": sleep_hm,
                 "fall": fall}
        # 只带实际有值的字段：None 会把服务端已有的传感器读数覆盖成空
        if temp is not None:
            extra["temp"] = temp
        if smoke is not None:
            extra["smoke"] = smoke
        return self._post("/api/report", {
            "device_id": self.device_id, "unit": self.unit,
            "type": "heartbeat",
            "extra": extra,
        })

    # ---- 跌倒：检测确认后立即上报（服务端会弹紧急警示） ----
    def report_fall(self, confidence=90, alert_type=1):
        return self._post("/api/report", {
            "device_id": self.device_id, "unit": self.unit,
            "type": "fall", "value": confidence,
            "extra": {"alert_type": alert_type},
        })

    # ---- 睡眠时长：老人卧床时上报本次睡眠时长 "HH:MM" ----
    def report_sleep(self, hours=0, minutes=0):
        return self._post("/api/report", {
            "device_id": self.device_id, "unit": self.unit,
            "type": "sleep", "value": hours * 60 + minutes,
            "extra": {"sleep_hm": "%02d:%02d" % (hours, minutes)},
        })

    # ---- 传感器：温度 / 烟雾（烟雾 0~100 等级） ----
    def report_sensor(self, temp=None, smoke=None):
        out = None
        if temp is not None:
            out = self._post("/api/report", {
                "device_id": self.device_id, "unit": self.unit,
                "type": "temp", "value": temp,
            })
        if smoke is not None:
            out = self._post("/api/report", {
                "device_id": self.device_id, "unit": self.unit,
                "type": "smoke", "value": smoke,
            })
        return out

    # ---- 老人按呼叫按钮（迪文屏 0x1102 按键由 MaixCAM 串口读到后转发） ----
    def report_call(self):
        return self._post("/api/report", {
            "device_id": self.device_id, "unit": self.unit, "type": "call",
        })


if __name__ == "__main__":
    # 本机自测（服务端需先启动在 8800）
    c = DeviceClient("cam-test", "测试房", "http://127.0.0.1:8800")
    print(c.report_heartbeat(persons=2, state=1, sleep_hm="01:23", temp=26.5, smoke=10))
    print(c.report_fall(confidence=92))
    print(c.report_sensor(temp=26.8, smoke=15))
    print(c.report_sleep(hours=1, minutes=23))
