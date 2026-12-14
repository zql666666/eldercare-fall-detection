#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dwin_serial.py — MaixCAM(运行YOLO) → 迪文屏(EKT043-EDU / T5L DGUS II) 串口通信库

功能：
  1. 构造 DGUS 变量帧（写 0x82 / 读 0x83），把 YOLO 检测结果推给迪文屏
  2. 解析迪文屏触摸回传帧（0x83），接收“消音/确认/呼叫”等按键
  3. 兼容 pyserial（优先）与 Linux 原生串口（MaixCAM 兜底，无需安装库）

DGUS 串口默认参数：115200 / 8 / N / 1（UART0）
帧格式（DGUS 2.0）：
  写变量  5A A5 [LEN] 82 [ADDR_H] [ADDR_L] [DATA...]      LEN = 后面字节数(含82)
  读变量  5A A5 [LEN] 83 [ADDR_H] [ADDR_L] [NUM]
  屏回传  5A A5 [LEN] 83 [ADDR_H] [ADDR_L] [DATA...]      (触摸按键触发)
"""
import os
import sys
import time
import struct

DGUS_BAUDRATE = 115200
DGUS_HEADER   = b"\x5A\xA5"

# ---- 统一管理系统 变量地址规划（迪文屏端 DGUS 变量空间，每变量 2 字节）----
# 主机(MaixCAM) → 屏：写这些地址
ADDR_SYS_STATUS   = 0x1000   # 四态 0正常 1卧床(睡眠中) 2报警 3空房
ADDR_ALERT_TYPE   = 0x1001   # 报警类型 0无 1跌倒 2烟雾 3高温
ADDR_PERSON_COUNT = 0x1002   # 画面内人数
ADDR_EVENT_HOUR   = 0x1003   # 最近事件-时
ADDR_EVENT_MIN    = 0x1004   # 最近事件-分
ADDR_CONFIDENCE   = 0x1005   # 告警置信度 0-100
ADDR_SILENCED     = 0x1006   # 0未静音 1已静音(主机收到按键后置1)
ADDR_SLEEP_HOUR   = 0x1007   # 睡眠时长-时 (0~99)
ADDR_SLEEP_MIN    = 0x1008   # 睡眠时长-分 (0~59)
ADDR_SMOKE        = 0x1009   # 烟雾值 0-100 (主页展示)
ADDR_TEMP         = 0x100A   # 温度值 0-100℃ (主页展示)

# 屏(触摸) → 主机：按键回传地址（在 HMI 工程里把按键绑定到这些变量地址）
ADDR_KEY_MUTE = 0x1100       # 消音
ADDR_KEY_ACK  = 0x1101       # 确认/已知晓
ADDR_KEY_CALL = 0x1102       # 一键呼叫家属

# DGUS II 系统寄存器
REG_PAGE_SWITCH = 0x0084     # 画面切换寄存器（数据需 5A 01 00 [page]）

# HMI 页面编号（与 DGUS 工程画面顺序对应）
PAGE_MAIN   = 0              # 主状态页（展示各种检测状态）
PAGE_ALARM  = 1              # 报警页（跌倒/烟雾/高温 自动切入）
PAGE_SLEEP  = 2              # 睡眠监控页（睡眠时长）

# 状态枚举
STATUS_NORMAL  = 0
STATUS_LYING   = 1
STATUS_ALARM   = 2
STATUS_EMPTY   = 3
# 兼容别名：融合逻辑里"跌倒报警"的语义名，与 STATUS_ALARM 同值(2)
STATUS_FALL    = STATUS_ALARM

# 报警类型
ALERT_NONE  = 0
ALERT_FALL  = 1
ALERT_SMOKE = 2
ALERT_TEMP  = 3


# ======================= 帧构造（纯函数，无依赖） =======================
def make_write_frame(addr: int, values) -> bytes:
    """写变量帧。values 可以是 单个int(0-65535) 或 int列表(每个占2字节)。"""
    if isinstance(values, int):
        values = [values]
    data = b"".join(struct.pack(">H", v & 0xFFFF) for v in values)
    body = b"\x82" + struct.pack(">H", addr) + data
    return DGUS_HEADER + bytes([len(body)]) + body


def make_read_frame(addr: int, num: int = 1) -> bytes:
    """读变量帧。"""
    body = b"\x83" + struct.pack(">H", addr) + bytes([num & 0xFF])
    return DGUS_HEADER + bytes([len(body)]) + body


def parse_frame(buf: bytes):
    """解析一帧（写/读/回传通用）。返回 dict 或 None。"""
    if len(buf) < 4 or buf[0:2] != DGUS_HEADER:
        return None
    length = buf[2]
    if len(buf) < 3 + length:
        return None
    cmd = buf[3]
    payload = buf[4:4 + length - 1]   # 去掉 cmd 后的长度
    if cmd == 0x83:  # 读回 / 触摸回传：ADDR(2) + DATA
        addr = struct.unpack(">H", payload[0:2])[0]
        data = payload[2:]
        return {"cmd": "read_return", "addr": addr,
                "values": [struct.unpack(">H", data[i:i+2])[0]
                           for i in range(0, len(data) - 1, 2)]}
    if cmd == 0x82:
        addr = struct.unpack(">H", payload[0:2])[0]
        data = payload[2:]
        return {"cmd": "write_ack", "addr": addr,
                "values": [struct.unpack(">H", data[i:i+2])[0]
                           for i in range(0, len(data) - 1, 2)]}
    return {"cmd": hex(cmd), "raw": payload}


# ======================= 传输层（pyserial 优先，Linux 原生兜底） =======================
class _RawSerial:
    """Linux 原生串口（MaixCAM 无 pyserial 时可用），仅依赖 termios/os。"""
    def __init__(self, port, baudrate):
        import termios
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.tty = termios.tcgetattr(self.fd)
        self.cfg = termios.tcgetattr(self.fd)
        self.cfg[termios.IFLAG] &= ~(termios.PARMRK | termios.ISTRIP |
                                     termios.INLCR | termios.IGNCR |
                                     termios.ICRNL | termios.IXON)
        self.cfg[termios.OFLAG] &= ~termios.OPOST
        self.cfg[termios.CFLAG] &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        self.cfg[termios.CFLAG] |= termios.CS8 | termios.CREAD | termios.CLOCAL
        self.cfg[termios.LFLAG] &= ~(termios.ECHO | termios.ECHONL |
                                     termios.ICANON | termios.ISIG | termios.ECHOE)
        sp = {50: termios.B50, 75: termios.B75, 110: termios.B110,
              134: termios.B134, 150: termios.B150, 200: termios.B200,
              300: termios.B300, 600: termios.B600, 1200: termios.B1200,
              1800: termios.B1800, 2400: termios.B2400, 4800: termios.B4800,
              9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
              57600: termios.B57600, 115200: termios.B115200}.get(baudrate, termios.B115200)
        self.cfg[termios.ISPEED] = sp
        self.cfg[termios.OSPEED] = sp
        termios.tcsetattr(self.fd, termios.TCSANOW, self.cfg)

    def write(self, data: bytes):
        return os.write(self.fd, data)

    def read(self, n):
        try:
            return os.read(self.fd, n)
        except (BlockingIOError, OSError):
            return b""

    def close(self):
        try:
            os.close(self.fd)
        except Exception:
            pass


def _open_transport(port, baudrate):
    try:
        import serial
        s = serial.Serial(port, baudrate, timeout=0.05)
        s.reset_input_buffer()
        return s, "pyserial"
    except Exception:
        return _RawSerial(port, baudrate), "raw_linux"


# ======================= 高层封装 =======================
class DwinScreen:
    """统一管理系统 · 主机侧（MaixCAM）对迪文屏的接口。"""
    def __init__(self, port="/dev/ttyS1", baudrate=DGUS_BAUDRATE, backend=None):
        self.port = port
        self.baudrate = baudrate
        self._ser = None
        self._backend = backend
        self._buf = b""
        self.last_key = None          # 最近一次触摸按键地址
        self.on_key = None            # 回调(addr, value)

    def connect(self):
        self._ser, self._backend = _open_transport(self.port, self.baudrate)
        return self._backend

    def close(self):
        if self._ser:
            self._ser.close()
            self._ser = None

    # ---- 底层发送 ----
    def _send(self, frame: bytes):
        if self._ser:
            self._ser.write(frame)
        return frame

    def write_var(self, addr, values):
        return self._send(make_write_frame(addr, values))

    def read_var(self, addr, num=1):
        return self._send(make_read_frame(addr, num))

    # ---- 语义接口（YOLO 检测结果 → 屏）----
    def set_status(self, status: int):
        """0正常 1卧床(睡眠中) 2报警 3空房"""
        return self.write_var(ADDR_SYS_STATUS, status & 0xFF)

    def set_alert(self, alert_type: int, confidence: int, hour: int, minute: int):
        self.write_var(ADDR_ALERT_TYPE, alert_type & 0xFF)
        self.write_var(ADDR_CONFIDENCE, max(0, min(100, confidence)))
        self.write_var(ADDR_EVENT_HOUR, hour & 0xFF)
        return self.write_var(ADDR_EVENT_MIN, minute & 0xFF)

    def set_person_count(self, n: int):
        return self.write_var(ADDR_PERSON_COUNT, n & 0xFFFF)

    def set_sleep(self, hours: int, minutes: int):
        """写入睡眠时长 (时/分). 离床时传 (0,0) 清零."""
        self.write_var(ADDR_SLEEP_HOUR, max(0, min(99, hours)))
        return self.write_var(ADDR_SLEEP_MIN, max(0, min(59, minutes)))

    def send_env(self, smoke: int = 0, temp: int = 0):
        """主页展示: 烟雾值 / 温度值."""
        self.write_var(ADDR_SMOKE, max(0, min(100, smoke)))
        return self.write_var(ADDR_TEMP, max(0, min(100, temp)))

    def set_silenced(self, silenced: bool):
        return self.write_var(ADDR_SILENCED, 1 if silenced else 0)

    def goto_page(self, page: int):
        """切换画面（DGUS II 0x0084 寄存器，数据需 5A 01 前缀）"""
        return self.write_var(REG_PAGE_SWITCH, [0x5A01, page & 0xFF])

    def alarm(self, alert_type: int, confidence: int, hour: int, minute: int):
        """触发报警（跌倒/烟雾/高温通用）：切报警页 + 写状态/类型/置信度/时间"""
        self.goto_page(PAGE_ALARM)
        self.set_status(STATUS_ALARM)
        return self.set_alert(alert_type, confidence, hour, minute)

    def alarm_fall(self, confidence: int, hour: int, minute: int):
        """一键触发跌倒报警（alert_type=1）"""
        return self.alarm(ALERT_FALL, confidence, hour, minute)

    def goto_sleep_page(self):
        return self.goto_page(PAGE_SLEEP)

    def back_to_main(self):
        """恢复正常：回主状态页 + 状态=正常 + 报警类型清零"""
        self.goto_page(PAGE_MAIN)
        self.set_status(STATUS_NORMAL)
        return self.write_var(ADDR_ALERT_TYPE, ALERT_NONE)

    # ---- 接收触摸回传 ----
    def poll(self):
        """从串口缓冲解析一帧；若是触摸回传则触发 on_key 回调。返回解析结果或 None。"""
        if not self._ser:
            return None
        chunk = self._ser.read(64)
        if chunk:
            self._buf += chunk
        # 尝试从缓冲中切出完整帧
        while len(self._buf) >= 3:
            if self._buf[0:2] != DGUS_HEADER:
                self._buf = self._buf[1:]
                continue
            length = self._buf[2]
            if len(self._buf) < 3 + length:
                break
            frame = self._buf[:3 + length]
            self._buf = self._buf[3 + length:]
            res = parse_frame(frame)
            if res and res.get("cmd") == "read_return":
                # 触摸按键回传：addr 在 0x1100 段
                if ADDR_KEY_MUTE <= res["addr"] <= ADDR_KEY_CALL:
                    self.last_key = res["addr"]
                    if self.on_key:
                        self.on_key(res["addr"], res["values"][0] if res["values"] else 1)
            return res
        return None


# ======================= 自测 / 演示（无需硬件） =======================
def _selftest():
    print("== DGUS 帧构造自测 ==")
    f = make_write_frame(ADDR_SYS_STATUS, STATUS_ALARM)
    print("写状态=报警 :", f.hex(" "))
    assert f == b"\x5A\xA5\x05\x82\x10\x00\x00\x02", f.hex(" ")
    f = make_write_frame(ADDR_PERSON_COUNT, [3, 14, 30])  # 写3个连续变量
    print("写[3,14,30]:", f.hex(" "))
    f = make_read_frame(ADDR_KEY_MUTE)
    print("读按键     :", f.hex(" "))
    # 模拟屏回传：按下“消音”键（LEN=0x05: 83 + 1100 + 0001）
    touch = b"\x5A\xA5\x05\x83\x11\x00\x00\x01"
    print("屏回传解析 :", parse_frame(touch))
    print("OK — CAM→屏 帧格式正确，可直接用于 MaixCAM。")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        _selftest()
    else:
        _selftest()
