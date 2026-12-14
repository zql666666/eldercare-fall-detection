#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dwin_bridge.py — 迪文屏 <-> 社区服务器 双向桥接（PC 端，HDL662B 串口直连）

解决两件事：
  ① 把迪文屏变量空间里的数据读出来送到服务器
     每 --interval 秒发一条 0x83 读指令，一次读 0x1000~0x100A 共 11 个变量，
     组装成 /api/report 的 heartbeat；状态切到 2(报警) 时补发 fall 事件，
     读到 0x1102 呼叫键时发 call 事件。数值不变只发心跳，不制造重复事件。

  ② 把服务器收到的传感器数值写到迪文屏上显示
     拉 /api/state 里该房间最新的 temp / smoke，用 0x82 写回 0x100A / 0x1009。
     前提是 HMI 工程在这两个地址上放了「数据变量显示」控件。

三种工作模式（--mode）：
  serial  PC 独占 DGUS 串口（HDL662B 直连屏），MaixCAM 需断开
  server  PC 不碰串口：读 /api/state 拿数据，写屏指令 POST /api/hmi/write 排队，
          由 MaixCAM 后台拉取并独占 UART2 执行 0x82 -> 两边可同时在线
  auto    自动判断：检测到 MaixCAM 在线就用 server，否则用 serial（默认）

变量地址与 dwin_proto/dwin_serial.py、maixcam_deploy/dgus.py 完全一致。
只用标准库 + pyserial（串口），网络部分复用 device_client.py。

用法：
    # 无硬件自测（打印帧解析结果和将要上报的数据，不联网、不开串口）
    python dwin_bridge.py --selftest

    # PC 接 HDL662B，屏串口空闲时运行
    python dwin_bridge.py --port COM3 --server http://127.0.0.1:8800 \
                          --device-id dwin-101 --unit 101室

    # 只跑一轮，验证接线和读数
    python dwin_bridge.py --port COM3 --once

注意：屏的 DGUS 串口同一时刻只能接一个主机。若 MaixCAM 已经接着屏，
      不要同时把 HDL662B 插到同一个 UART 上，否则两边 0x82 写帧会互相打架。
      MaixCAM 在场时更推荐它直接 HTTP 上报（现有 logic.py 已实现），
      本脚本用于「PC 直连屏调试 / 无 MaixCAM 时屏做主设备 / 验证 HMI 工程」。
"""
import argparse
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from device_client import DeviceClient  # noqa: E402

HEADER = b"\x5A\xA5"
VAR_START = 0x1000
VAR_COUNT = 11
ADDR_KEY_MUTE = 0x1100
ADDR_KEY_ACK = 0x1101
ADDR_KEY_CALL = 0x1102
ADDR_TEMP = 0x100A
ADDR_SMOKE = 0x1009
FIELDS = ("state", "alert_type", "persons", "ev_h", "ev_m", "conf",
          "silenced", "sleep_h", "sleep_m", "smoke", "temp")

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------- DGUS 帧 ----------------
def make_read_frame(addr, num):
    """5A A5 LEN 83 ADDR_H ADDR_L NUM"""
    body = b"\x83" + addr.to_bytes(2, "big") + bytes([num & 0xFF])
    return HEADER + bytes([len(body)]) + body


def make_write_frame(addr, value):
    """5A A5 LEN 82 ADDR_H ADDR_L DATA_H DATA_L"""
    body = b"\x82" + addr.to_bytes(2, "big") + (int(value) & 0xFFFF).to_bytes(2, "big")
    return HEADER + bytes([len(body)]) + body


def parse_returns(buf, expect_num=None):
    """从串口缓冲切出完整帧，返回 ([(addr, values)], 剩余缓冲)。

    兼容两种 0x83 读应答：
      带 NUM 字节：83 ADDR NUM DATA...   （T5L DGUS II 常见）
      不带 NUM  ：83 ADDR DATA...       （部分固件）
    也兼容触摸键回传 0x82：82 ADDR DATA（MaixPy 版 parse_touch 用的格式）。
    """
    out = []
    while True:
        i = buf.find(HEADER)
        if i < 0:
            return out, b""
        if i:
            buf = buf[i:]
        if len(buf) < 3:
            return out, buf
        ln = buf[2]
        if ln < 4 or ln > 250:
            buf = buf[2:]
            continue
        if len(buf) < 3 + ln:
            return out, buf
        f, buf = buf[:3 + ln], buf[3 + ln:]
        cmd = f[3]
        addr = (f[4] << 8) | f[5]
        if cmd == 0x83 and len(f) >= 8:
            payload = f[6:]
            if expect_num and payload and payload[0] == expect_num:
                payload = payload[1:]          # 跳过 NUM 字节
            if expect_num:
                payload = payload[:expect_num * 2]
            vals = [(payload[k] << 8) | payload[k + 1]
                    for k in range(0, len(payload) - 1, 2)]
            out.append((addr, vals))
        elif cmd == 0x82 and len(f) >= 8:
            out.append((addr, [(f[6] << 8) | f[7]]))
    return out, buf


def http_get_json(url, timeout=3):
    with _opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def http_post_json(url, payload, timeout=3):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with _opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def is_cam_online(state, unit):
    """服务端是否已有该房间的 MaixCAM 心跳（决定 auto 模式选哪条通道）。"""
    for u in state.get("units", []):
        if u.get("unit") != unit:
            continue
        for d in u.get("devices", []):
            if d.get("kind") == "cam" and d.get("online"):
                return True
    return False


# ---------------- 桥接主体 ----------------
class Bridge:
    def __init__(self, ser, client, unit, uplink_env=False, downlink=True,
                 mode="serial", target_device_id="cam-zql"):
        self.ser = ser
        self.client = client
        self.unit = unit
        self.uplink_env = uplink_env
        self.downlink = downlink
        self.mode = mode
        self.target_device_id = target_device_id
        self.buf = b""
        self.last = None            # 上一次读到的 11 个变量
        self.last_state = 0
        self.last_call = 0
        self.last_down = {}         # 避免重复写屏

    def _report(self, v):
        d = dict(zip(FIELDS, v))
        extra = {
            "persons": d["persons"],
            "state": d["state"],
            "alert_type": d["alert_type"],
            "sleep_hm": "%02d:%02d" % (d["sleep_h"], d["sleep_m"]),
            "conf": d["conf"],
            "source": "dwin_bridge",
        }
        # 默认不回传 0x1009/0x100A：下行刚写进去的值会被读回来再上报，形成回环。
        # 只有当屏端确实自带传感器（T5L 二次开发读到值）时才用 --uplink-env 打开。
        if self.uplink_env:
            extra["temp"] = d["temp"]
            extra["smoke"] = d["smoke"]
        self.client.report_heartbeat(
            persons=d["persons"], state=d["state"],
            alert_type=d["alert_type"], sleep_hm=extra["sleep_hm"],
            temp=extra.get("temp"), smoke=extra.get("smoke"))
        if d["state"] == 2 and self.last_state != 2:
            self.client.report_fall(confidence=d["conf"],
                                    alert_type=d["alert_type"] or 1)
        self.last_state = d["state"]
        return extra

    def _on_frame(self, addr, vals):
        if addr == VAR_START and len(vals) >= VAR_COUNT:
            v = vals[:VAR_COUNT]
            if v != self.last:
                extra = self._report(v)
                print("[UP] %s" % json.dumps(extra, ensure_ascii=False))
                self.last = v
            else:
                # 数值没变也发心跳，维持服务端 60s 在线判定
                self.client.report_heartbeat(persons=v[2], state=v[0],
                                             alert_type=v[1])
            return
        if addr == ADDR_KEY_CALL:
            val = vals[0] if vals else 0
            if val and not self.last_call:
                self.client.report_call()
                print("[UP] 屏上按下呼叫键 -> call 事件")
            self.last_call = val
        elif addr in (ADDR_KEY_MUTE, ADDR_KEY_ACK):
            print("[KEY] 0x%04X = %s" % (addr, vals[0] if vals else 0))

    def poll_uplink(self):
        self.ser.write(make_read_frame(VAR_START, VAR_COUNT))
        time.sleep(0.08)
        chunk = self.ser.read(1024)
        if chunk:
            self.buf += chunk
        frames, self.buf = parse_returns(self.buf, expect_num=VAR_COUNT)
        for addr, vals in frames:
            self._on_frame(addr, vals)
        return len(frames)

    def poll_downlink(self):
        try:
            st = http_get_json(self.client.server + "/api/state")
        except Exception as e:
            print("[DOWN] 拉取 /api/state 失败:", e)
            return
        units = st.get("units", [])
        u = next((x for x in units if x.get("unit") == self.unit), None)
        if u is None and len(units) == 1:
            # 房间名与板端 UNIT 不一致时自动对齐，避免取不到数据
            u = units[0]
            self.unit = u.get("unit") or self.unit
            self.client.unit = self.unit
        if not u:
            return
        for key, addr in (("temp", ADDR_TEMP), ("smoke", ADDR_SMOKE)):
            raw = u.get(key)
            if raw is None:
                continue
            try:
                iv = max(0, min(100, int(round(float(raw)))))
            except (TypeError, ValueError):
                continue
            if iv == self.last_down.get(key):
                continue
            self.ser.write(make_write_frame(addr, iv))
            self.last_down[key] = iv
            print("[DOWN] %s=%s -> 写屏 0x%04X" % (key, iv, addr))

    def poll_via_server(self):
        """不碰串口的通道：一次 /api/state 同时完成「读状态」和「下发写屏」。

        上行：从服务端读该房间状态（这些值本来就是 MaixCAM 写进屏的 0x1000 等变量），
              上报一条带 source=dwin_bridge 的心跳，保持本进程在线；不重复制造 fall 事件。
        下行：温度/烟雾变化时 POST /api/hmi/write 入队，由 MaixCAM 取走并写 UART2。
        """
        st = http_get_json(self.client.server + "/api/state")
        units = st.get("units", [])
        u = next((x for x in units if x.get("unit") == self.unit), None)
        if u is None and len(units) == 1:
            # 房间名与板端 UNIT 不一致时自动对齐，避免取不到数据
            u = units[0]
            self.unit = u.get("unit") or self.unit
            self.client.unit = self.unit
        if not u:
            return
        state = int(u.get("state") or 0)
        extra = {
            "persons": u.get("persons"), "state": state,
            "alert_type": u.get("alert_type"), "sleep_hm": u.get("sleep_hm"),
            "source": "dwin_bridge_via_server",
        }
        self.client.report_heartbeat(
            persons=u.get("persons") or 0, state=state,
            alert_type=u.get("alert_type") or 0,
            sleep_hm=u.get("sleep_hm"))
        if state != self.last_state:
            print("[STATE] %s -> %s" % (self.last_state, state))
            self.last_state = state

        if not self.downlink:
            return
        for key in ("temp", "smoke"):
            raw = u.get(key)
            if raw is None:
                continue
            try:
                iv = max(0, min(100, int(round(float(raw)))))
            except (TypeError, ValueError):
                continue
            if iv == self.last_down.get(key):
                continue
            try:
                http_post_json(self.client.server + "/api/hmi/write", {
                    "device_id": self.target_device_id, key: iv,
                })
                self.last_down[key] = iv
                print("[DOWN] %s=%s -> 命令队列(由 MaixCAM 写屏)" % (key, iv))
            except Exception as e:
                print("[DOWN] 入队失败:", e)
        return extra

    def run(self, interval, once=False):
        print("[BRIDGE] 模式=%s 房间=%s 串口=%s 服务端=%s 周期=%ss" %
              (self.mode, self.unit,
               getattr(self.ser, "port", "未占用"), self.client.server, interval))
        while True:
            try:
                if self.mode == "server":
                    self.poll_via_server()
                else:
                    self.poll_uplink()
                    if self.downlink:
                        self.poll_downlink()
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print("[ERR]", e)
            if once:
                return
            time.sleep(interval)


# ---------------- 自测 ----------------
def selftest():
    print("== DGUS 帧自测 ==")
    rd = make_read_frame(VAR_START, VAR_COUNT)
    print("读 11 个变量 :", rd.hex(" "))
    assert rd == b"\x5A\xA5\x04\x83\x10\x00\x0B"
    wr = make_write_frame(ADDR_TEMP, 26)
    print("写温度 26    :", wr.hex(" "))
    assert wr == b"\x5A\xA5\x05\x82\x10\x0A\x00\x1A"

    vals = [0, 0, 1, 13, 45, 0, 0, 0, 0, 8, 26]
    data = b"".join(v.to_bytes(2, "big") for v in vals)
    body = b"\x83\x10\x00" + bytes([VAR_COUNT]) + data
    reply = HEADER + bytes([len(body)]) + body
    touch = b"\x5A\xA5\x05\x82\x11\x02\x00\x01"
    frames, rest = parse_returns(b"\x00\xFF" + reply + touch, expect_num=VAR_COUNT)
    assert len(frames) == 2 and rest == b"", frames
    assert frames[0][0] == VAR_START and frames[0][1] == vals, frames[0]
    assert frames[1][0] == ADDR_KEY_CALL and frames[1][1] == [1], frames[1]
    print("带 NUM 应答解析:", dict(zip(FIELDS, frames[0][1])))
    print("呼叫键解析    :", frames[1])

    body2 = b"\x83\x10\x00" + data
    reply2 = HEADER + bytes([len(body2)]) + body2
    f2, _ = parse_returns(reply2, expect_num=VAR_COUNT)
    assert f2[0][1] == vals, f2
    print("不带 NUM 应答解析: OK（自动兼容）")

    print("将上报的心跳 extra:", json.dumps({
        "persons": 1, "state": 0, "alert_type": 0,
        "sleep_hm": "00:00", "conf": 0, "source": "dwin_bridge",
    }, ensure_ascii=False))
    print("OK — 无硬件自测通过")


def main():
    ap = argparse.ArgumentParser(description="迪文屏 <-> 社区服务器 双向桥接")
    ap.add_argument("--port", default="COM3", help="HDL662B 的串口号，如 COM3 / /dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--server", default="http://127.0.0.1:8800")
    ap.add_argument("--device-id", default="dwin-101")
    ap.add_argument("--unit", default="322室 zql",
                    help="房间名，需与板端 logic.py 的 UNIT 一致（不一致时会自动匹配唯一房间）")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--uplink-env", action="store_true",
                    help="把屏上 0x1009/0x100A 也上报（仅当屏端自带传感器时开）")
    ap.add_argument("--no-downlink", action="store_true", help="关闭 服务器->屏 写回")
    ap.add_argument("--once", action="store_true", help="只跑一轮")
    ap.add_argument("--selftest", action="store_true", help="无硬件自测")
    ap.add_argument("--mode", choices=("auto", "serial", "server"), default="auto",
                    help="auto=检测到 MaixCAM 在线就走中转通道(默认)")
    ap.add_argument("--target-device-id", default="cam-zql",
                    help="写屏命令要发给哪台 MaixCAM（板端 DEVICE_ID）")
    a = ap.parse_args()

    if a.selftest:
        selftest()
        return

    client = DeviceClient(a.device_id, a.unit, a.server)
    mode = a.mode
    if mode == "auto":
        try:
            st = http_get_json(a.server + "/api/state")
            # 服务端可达就走中转通道：PC 完全不碰 DGUS 串口，MaixCAM 可同时在线。
            # 只有服务端没起来、又确实想用 PC 直连屏时才回落 serial。
            online = is_cam_online(st, a.unit)
            mode = "server"
            print("[AUTO] 服务端在线 -> server 模式（MaixCAM %s，两边同时工作）" %
                  ("在线" if online else "暂未在线"))
        except Exception as e:
            mode = "serial"
            print("[AUTO] 服务端不可达(%s)，回落 serial 模式" % e)

    ser = None
    if mode == "serial":
        try:
            import serial
        except ImportError:
            raise SystemExit("缺少 pyserial，请先运行: pip install pyserial")
        try:
            ser = serial.Serial(a.port, a.baud, timeout=0.05)
        except Exception as e:
            raise SystemExit("打开串口 %s 失败: %s" % (a.port, e))
    else:
        print("[MODE] server 中转通道：不占用 DGUS 串口，MaixCAM 可同时在线")

    Bridge(ser, client, a.unit, uplink_env=a.uplink_env,
           downlink=not a.no_downlink, mode=mode,
           target_device_id=a.target_device_id).run(a.interval, once=a.once)


if __name__ == "__main__":
    main()
