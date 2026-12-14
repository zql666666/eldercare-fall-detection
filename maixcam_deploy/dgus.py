# -*- coding: utf-8 -*-
"""
DGUS 变量帧构造 (MaixPy / MicroPython 版)
与 PC 端 D:/Yolo/dwin_proto/dwin_serial.py 协议完全一致.
帧格式: 5A A5 [LEN] 82 [ADDR_H][ADDR_L] [DATA_H][DATA_L]

============================ 统一地址 / 状态表 ============================
页面 (写 0x0084 切换寄存器):
  PAGE_MAIN=0   主状态页 (展示各种检测状态)
  PAGE_ALARM=1  报警页   (跌倒/烟雾/高温 自动切入)
  PAGE_SLEEP=2  睡眠监控页 (显示睡眠时长)

四态状态码 (写 0x1000 status):
  0 = 正常活动  1 = 卧床/睡眠中(不报警, 睡眠计时)  2 = 报警  3 = 空房间/无人

报警类型 (写 0x1001 alert_type):
  0 = 无  1 = 跌倒  2 = 烟雾  3 = 高温

其它变量:
  0x1002 person_cnt 当前画面人数
  0x1003 event_hour 最近事件-时
  0x1004 event_min  最近事件-分
  0x1005 confidence 告警置信度 0~100
  0x1006 silenced   0未静音 1已静音
  0x1007 sleep_hour 睡眠时长-时 (0~99)
  0x1008 sleep_min  睡眠时长-分 (0~59)
  0x1009 smoke      烟雾值 0~100 (主页展示)
  0x100A temp       温度值 0~100℃ (主页展示)

触摸键 (屏 -> CAM, 回传帧地址):
  0x1100 消音 / 0x1101 确认 / 0x1102 呼叫(复用为 AI 聊天开关) / 0x1103 语音求助
=========================================================================
"""

# ---- 页面 ----
PAGE_MAIN  = 0
PAGE_ALARM = 1
PAGE_SLEEP = 2

# ---- 四态状态 ----
STATUS_NORMAL = 0
STATUS_LYING  = 1
STATUS_ALARM  = 2
STATUS_EMPTY  = 3

# 兼容别名：融合逻辑里"跌倒报警"的语义名，与 STATUS_ALARM 同值(2)
STATUS_FALL = STATUS_ALARM

# ---- 报警类型 ----
ALERT_NONE  = 0
ALERT_FALL  = 1
ALERT_SMOKE = 2
ALERT_TEMP  = 3

# ---- 变量地址 ----
ADDR_STATUS     = 0x1000
ADDR_ALERT_TYPE = 0x1001
ADDR_PERSON     = 0x1002
ADDR_EV_H       = 0x1003
ADDR_EV_M       = 0x1004
ADDR_CONF       = 0x1005
ADDR_SILENCED   = 0x1006
ADDR_SLEEP_H    = 0x1007
ADDR_SLEEP_M    = 0x1008
ADDR_SMOKE      = 0x1009
ADDR_TEMP       = 0x100A
ADDR_KEY_MUTE   = 0x1100
ADDR_KEY_ACK    = 0x1101
ADDR_KEY_CALL   = 0x1102
ADDR_KEY_VOICE  = 0x1103     # C 方案：语音求助（新增触摸键，不改其它地址）
# AI 聊天开关复用 0x1102 呼叫键（见 main.py），屏端无需新增任何按键
REG_PAGE_SWITCH = 0x0084

# ---- RTC 实时时钟（对齐迪文云变量列表 2026-11-14 版，用于"把时间一直传过去"）----
import time
# 小时 / 分钟均拆为"十位 / 个位"两个变量分别下发；
# 年传完整 4 位（如 2026）；月地址 2026-11-14 由 0x2980 改为 0x3010。
ADDR_HOUR1  = 0x2850   # 小时十位  hour1
ADDR_HOUR2  = 0x2975   # 小时个位  hour2
ADDR_MIN1   = 0x2900   # 分钟十位  minute1
ADDR_MIN2   = 0x2925   # 分钟个位  minute2
ADDR_YEAR   = 0x2950   # 年       year（完整 4 位，如 2026）
ADDR_MONTH  = 0x3010   # 月       month（2026-11-14 地址由 0x2980 改为 0x3010）
ADDR_DAY    = 0x3050   # 日       day


def _write_frame(addr, value):
    """构造一条写变量帧 (value 限 0~65535)."""
    return bytes([
        0x5A, 0xA5, 0x05, 0x82,
        (addr >> 8) & 0xFF, addr & 0xFF,
        (value >> 8) & 0xFF, value & 0xFF,
    ])


def send_state(dev, state, alert_type=ALERT_NONE, conf=0, person_count=0):
    """上报当前四态之一, 并附带报警类型/置信度/人数."""
    dev.write(_write_frame(ADDR_STATUS, state))
    dev.write(_write_frame(ADDR_ALERT_TYPE, alert_type))
    dev.write(_write_frame(ADDR_CONF, max(0, min(100, int(conf)))))
    dev.write(_write_frame(ADDR_PERSON, max(0, min(255, int(person_count)))))


def send_sleep(dev, hours, minutes):
    """写入睡眠时长 (时/分). 离床时传 (0,0) 清零."""
    dev.write(_write_frame(ADDR_SLEEP_H, max(0, min(99, int(hours)))))
    dev.write(_write_frame(ADDR_SLEEP_M, max(0, min(59, int(minutes)))))


def send_env(dev, smoke=0, temp=0):
    """主页展示: 烟雾值 / 温度值."""
    dev.write(_write_frame(ADDR_SMOKE, max(0, min(100, int(smoke)))))
    dev.write(_write_frame(ADDR_TEMP, max(0, min(100, int(temp)))))


def set_alert_meta(dev, alert_type, conf, hour, minute):
    """报警页元数据: 类型 + 置信度 + 事件时间."""
    dev.write(_write_frame(ADDR_ALERT_TYPE, alert_type))
    dev.write(_write_frame(ADDR_CONF, max(0, min(100, int(conf)))))
    dev.write(_write_frame(ADDR_EV_H, hour & 0xFF))
    dev.write(_write_frame(ADDR_EV_M, minute & 0xFF))


def set_silenced(dev, silenced):
    dev.write(_write_frame(ADDR_SILENCED, 1 if silenced else 0))


def goto_page(dev, page):
    dev.write(_write_frame(REG_PAGE_SWITCH, page))


def goto_main_page(dev):
    goto_page(dev, PAGE_MAIN)


def goto_alarm_page(dev):
    goto_page(dev, PAGE_ALARM)


def goto_sleep_page(dev):
    goto_page(dev, PAGE_SLEEP)


def send_rtc_time(dev, t=None):
    """持续把当前 RTC 时间写入屏的时钟变量（对齐迪文云变量列表 2026-11-14 版）。

    小时/分钟各拆为"十位/个位"两个变量分别下发；年传完整 4 位（如 2026）；
    月地址 0x3010，日地址 0x3050。配合迪文屏工程里开启这几个地址的
    "自动上传/周期上报"，即可让迪文云与网页监控持续收到设备本地时间。
    """
    t = t or time.localtime()
    hour, minute = t[3], t[4]
    dev.write(_write_frame(ADDR_HOUR1, (hour // 10) & 0x0F))
    dev.write(_write_frame(ADDR_HOUR2, (hour % 10) & 0x0F))
    dev.write(_write_frame(ADDR_MIN1,  (minute // 10) & 0x0F))
    dev.write(_write_frame(ADDR_MIN2,  (minute % 10) & 0x0F))
    dev.write(_write_frame(ADDR_YEAR,  t[0] & 0xFFFF))   # 完整 4 位年份
    dev.write(_write_frame(ADDR_MONTH, t[1] & 0xFF))
    dev.write(_write_frame(ADDR_DAY,   t[2] & 0xFF))


def parse_touch(data):
    """解析迪文屏触摸回传帧, 返回 (addr,val) 或 None.
    迪文触摸按键(配置为"松开发送")会上报: 5A A5 05 82 [ADDR_H][ADDR_L] [VH][VL].
    """
    i = 0
    data = bytes(data)
    while i + 8 <= len(data):
        if data[i] == 0x5A and data[i + 1] == 0xA5 and data[i + 3] == 0x82:
            addr = (data[i + 4] << 8) | data[i + 5]
            val = (data[i + 6] << 8) | data[i + 7]
            if 0x1100 <= addr <= 0x1103:
                return addr, val
            i += 8
        else:
            i += 1
    return None
