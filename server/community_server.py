#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
老年社区统一管理服务端（零依赖：仅 Python 标准库，无需 pip 安装任何包）

功能：
- 接收设备上报：MaixCAM 网关经 WiFi POST /api/report 上报 心跳/跌倒/烟雾/温度/人数
- 火灾判定：烟雾或温度超阈值 → 自动产生火警事件（级联到对应房间）
- 温馨管理大屏：浏览器打开 http://<本机IP>:8000/ 即可（含警示条/房间卡片/事件流水/一键处理）
- 数据落盘 SQLite（community.db），重启不丢

启动：  python community_server.py [端口，默认8000]
模拟演示：python simulate_demo.py
"""
import csv
import io
import json
import math
import os
import re
import sqlite3
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
from urllib.parse import urlparse, parse_qs, quote

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "community.db")
STATIC = os.path.join(ROOT, "static")

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8800

# ---------- 业务阈值（按实际传感器调整） ----------
# 2026-11-15 演示档：报警线压到室温 / 轻烟可及范围，现场可直接演示告警联动。
# 两级合并到同一触发线（warn == alarm）：level_of 用 >= 判定，踩线即 critical。
# 恢复两级梯度只需调高 *_ALARM（原值：温度 45/60 ℃、烟雾 400/800）。
SMOKE_WARN = 260.0     # 烟雾数值 0~4096
SMOKE_ALARM = 260.0    # >= 400 → 火警(critical)
TEMP_WARN = 20.0       # 摄氏度
TEMP_ALARM = 20.0      # >= 25 ℃ → 火警(critical)
OFFLINE_SEC = 60      # 心跳超过 60 秒 → 设备离线
ALARM_REPEAT_SEC = 30   # 同设备「同类」报警最小触发间隔：30 秒内重复上报只累计次数，不新增事件
                       # 覆盖全部告警类型（跌倒/呼叫/烟雾/高温）——演示档阈值踩线后传感器
                       # 每轮都会上报，不聚合就会每秒插一条事件把大屏刷爆。
                       # 与屏端联动的 30s 自动复位同时长，复位后正好可以再次触发。
LEVEL_RANK = {"info": 0, "warn": 1, "critical": 2}   # 级别升级判据

# ---------- 公网地址（ngrok 等内网穿透）自动落库 ----------
# 由 oneclick_launcher.py 在隧道建立后 POST 过来；大屏经 /api/server_url 读取并展示，
# 便于把地址一键下发到 MaixCAM（echo <url> > /root/eldercare_server_url.txt）。
SERVER_URL_STATE = {"url": "", "ts": 0, "source": ""}

# ---------- 设备数值字典（前端 /api/metrics 直接消费） ----------
# ⚠️ 地址与 identifier 以迪文云网页实际配置为准（见 dwin_cloud_live.json，
#    2026-11-05 16:44 截图核对）。5 个点地址不连续，不能按连续区间读取。
METRIC_DEFS = [
    {"key": "temp",         "label": "环境温度", "unit": "℃",   "icon": "🌡️", "cloud": "temperature",
     "addr": "0x2000", "kind": "number", "decimals": 1, "warn": TEMP_WARN,  "alarm": TEMP_ALARM},
    {"key": "smoke",        "label": "烟雾数值", "unit": "",    "icon": "💨", "cloud": "smoke_num",
     "addr": "0x2450", "kind": "number", "decimals": 0, "warn": SMOKE_WARN, "alarm": SMOKE_ALARM},
    {"key": "humidity",     "label": "环境湿度", "unit": "%RH", "icon": "💧", "cloud": "humidity",
     "addr": "0x2100", "kind": "number", "decimals": 0},
    {"key": "illuminance",  "label": "光照强度", "unit": "lux", "icon": "☀️", "cloud": "illuminance",
     "addr": "0x2700", "kind": "number", "decimals": 0},
    {"key": "human_detect", "label": "人体识别", "unit": "",    "icon": "🧍", "cloud": "human_detect",
     "addr": "0x2300", "kind": "bool",   "decimals": 0, "labels": {"0": "无人", "1": "有人"}},
    {"key": "persons",      "label": "画面人数", "unit": "人",  "icon": "👥", "cloud": None,
     "addr": "0x1002", "kind": "number", "decimals": 0},
    {"key": "state",        "label": "四态状态", "unit": "",    "icon": "🚶", "cloud": None,
     "addr": "0x1000", "kind": "enum", "decimals": 0,
     "labels": {"0": "正常活动", "1": "卧床休息", "2": "报警", "3": "房间无人"}},
    {"key": "alert_type",   "label": "报警类型", "unit": "",    "icon": "🔔", "cloud": None,
     "addr": "0x1001", "kind": "enum", "decimals": 0,
     "labels": {"0": "无", "1": "跌倒", "2": "烟雾", "3": "高温"}},
    {"key": "sleep_hm",     "label": "睡眠时长", "unit": "",    "icon": "😴", "cloud": None,
     "addr": "0x1007", "kind": "text",  "decimals": 0},
    {"key": "fall",         "label": "跌倒标志", "unit": "",    "icon": "🚨", "cloud": None,
     "addr": "-",      "kind": "bool",   "decimals": 0, "labels": {"0": "正常", "1": "检测到跌倒"}},
]

# 上报 extra 里允许落库的字段（其余字段忽略，防止脏数据撑爆 extra）
EXTRA_NUM_KEYS = ("persons", "temp", "smoke", "humidity", "illuminance",
                  "human_detect", "state", "alert_type", "fall")
EXTRA_TXT_KEYS = ("sleep_hm", "source", "user_name", "device_name", "note")
# 云端/第三方常用别名 ->  canonical key
EXTRA_ALIASES = {
    "temperature": "temp", "temp_c": "temp", "temperature_c": "temp", "t": "temp",
    # 云端现用标识符是 smoke_num（烟雾数值），旧名 smoke_alarm 仍兼容
    "smoke_num": "smoke", "smoke_alarm": "smoke", "smoke_value": "smoke",
    "smoke_concentration": "smoke",
    "light": "illuminance", "lux": "illuminance", "illumination": "illuminance",
    "hum": "humidity", "rh": "humidity",
    "human": "human_detect", "person": "human_detect", "pir": "human_detect",
    "people": "persons", "person_count": "persons",
}

# ---------- 云端真实数据点（唯一真值源 dwin_cloud_live.json） ----------
CLOUD_CFG_PATH = os.path.join(ROOT, "dwin_cloud_live.json")


def cloud_config():
    try:
        with open(CLOUD_CFG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"points": [], "product": {}}


def cloud_point_maps():
    """返回 (identifier -> key, addrDec -> key, points定义列表)。"""
    cfg = cloud_config()
    ident, addr = {}, {}
    pts = []
    for p in cfg.get("points", []):
        k = p.get("key")
        ident[str(p.get("identifier"))] = k
        try:
            a = int(p.get("addr"), 0) if isinstance(p.get("addr"), str) else int(p.get("addr"))
        except Exception:
            a = p.get("addrDec")
        if a is not None:
            addr[int(a)] = k
        pts.append({"ident": p.get("identifier"), "key": k, "addr": p.get("addr"),
                    "addrDec": a, "name": p.get("name"), "unit": p.get("unit", "")})
    # 兼容旧名，防止云端偶尔回传历史标识符
    ident.setdefault("smoke_alarm", "smoke")
    ident.setdefault("temperature_c", "temp")
    return ident, addr, pts


CLOUD_IDENT, CLOUD_ADDR, CLOUD_POINTS = cloud_point_maps()

_lock = threading.Lock()
# (device_id, kind) -> {"ts": 首次发生时间, "count": 累计次数, "last_id": 事件id}
_alarm_dedup = {}

# ---------- CAM 接入诊断（2026-11-11） ----------
# 大屏只显示「在线/离线」看不出原因：可能设备根本没连过来、连过来被防火墙拦、
# 或者板端还填着旧 IP。这里记录每条来自局域网(非回环)的上报，供 /api/cam/diag 查询。
_net_diag_lock = threading.Lock()
_net_diag = {
    "total": 0,
    "last_ip": None,
    "last_at": 0,
    "last_device": None,
    "recent": [],          # 最近 20 条 {"ip","at","device_id","kind"}
}

# ---------- 实时视频帧（CAM 经已通链路主动推到本机, 大屏用 MJPEG 拉取显示） ----------
# device_id -> {"jpeg": bytes, "ts": float}
FRAME_STORE = {}
# device_id -> float(最近一次收到帧的时间), 供前端判断推流是否活跃
FRAME_SEEN = {}
# device_id -> {"count": n, "t0": float} 用于估算实时帧率
FRAME_STAT = {}
# 最后一帧落盘目录：服务重启后仍能把"已传输的画面"先显示出来, 不必干等新帧。
FRAME_CACHE_DIR = os.path.join(ROOT, "frame_cache")
try:
    os.makedirs(FRAME_CACHE_DIR, exist_ok=True)
except Exception:
    pass


def _frame_cache_path(dev):
    """设备 id 做安全文件名(只允许 字母数字_-.), 防止路径穿越。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(dev))[:80] or "cam"
    return os.path.join(FRAME_CACHE_DIR, safe + ".jpg")


def _restore_frame_cache():
    """启动时把磁盘上每个设备最后一帧读回内存, 大屏一连上就有画面兜底。"""
    try:
        for fn in os.listdir(FRAME_CACHE_DIR):
            if not fn.endswith(".jpg"):
                continue
            dev = fn[:-4]
            with open(os.path.join(FRAME_CACHE_DIR, fn), "rb") as f:
                jpeg = f.read()
            if jpeg:
                FRAME_STORE[dev] = {"jpeg": jpeg, "ts": time.time(), "cached": True}
    except Exception:
        pass


_restore_frame_cache()


def note_external_report(ip, device_id, kind):
    """记录来自局域网设备的上报；127.0.0.1 / ::1 是本机自己的请求，不计入。"""
    if ip in ("127.0.0.1", "::1", "localhost"):
        return
    with _net_diag_lock:
        _net_diag["total"] += 1
        _net_diag["last_ip"] = ip
        _net_diag["last_at"] = time.time()
        _net_diag["last_device"] = device_id
        _net_diag["recent"].append(
            {"ip": ip, "at": time.time(), "device_id": device_id, "kind": kind})
        _net_diag["recent"] = _net_diag["recent"][-20:]


def cam_diag(cam_id="cam-zql"):
    """把「CAM 到底连没连上」拆成几项可验证的事实，供大屏与排障使用。"""
    now = time.time()
    last_seen = 0
    try:
        c = db()
        row = c.execute("SELECT last_seen FROM devices WHERE device_id=?",
                        (cam_id,)).fetchone()
        c.close()
        if row:
            last_seen = row[0] or 0
    except Exception:
        pass
    online = bool(last_seen) and (now - last_seen) < OFFLINE_SEC
    with _net_diag_lock:
        total = _net_diag["total"]
        last_ip = _net_diag["last_ip"]
        last_at = _net_diag["last_at"]
        last_device = _net_diag["last_device"]
        recent = list(_net_diag["recent"])

    # 本机所有 IPv4：多网卡时板子可能填错网段
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    lan = lan_ip()
    if lan not in ips:
        ips.insert(0, lan)

    if online:
        verdict = "CAM 已接入并持续心跳"
    elif total == 0:
        verdict = "CAM 从未连到服务端：本机没有收到任何来自局域网的 /api/report 请求"
    else:
        verdict = "CAM 曾经连上过，但心跳已中断超过 %d 秒" % OFFLINE_SEC

    hints = []
    if total == 0:
        hints.append("确认板端 SERVER_IP = 电脑当前局域网 IP（%s），且装的是 v1.0.5 及以后安装包" % lan)
        hints.append("校园网/公共 WiFi 常有 AP 隔离，设备之间无法互访：改用电脑移动热点或同一个普通路由器")
        hints.append("Windows 防火墙需放行 TCP %d 入站（本机网络配置文件当前多为 Public）" % PORT)
        hints.append("板端若模型加载失败会在联网前退出：看串口是否打印「后台上报线程已启动」")
    else:
        hints.append("最近来源 IP %s，设备号 %s" % (last_ip, last_device))
        hints.append("确认板端程序持续运行，心跳间隔应小于 %d 秒" % OFFLINE_SEC)

    return {
        "now": now, "port": PORT, "lan_ip": lan, "all_ips": ips,
        "listen": "0.0.0.0", "offline_sec": OFFLINE_SEC,
        "cam": {"device_id": cam_id, "online": online, "last_seen": last_seen,
                "seconds_ago": round(now - last_seen, 1) if last_seen else None},
        "network": {"external_total": total, "last_ip": last_ip,
                    "last_at": last_at, "last_device": last_device,
                    "recent": recent},
        "frame": _frame_brief(cam_id),
        "verdict": verdict, "hints": hints,
    }


def _frame_brief(cam_id="cam-zql"):
    """cam_diag 里附带的极简帧状态（有帧/无帧、多久没更新）。"""
    last = FRAME_SEEN.get(cam_id, 0)
    st = FRAME_STAT.get(cam_id, {})
    now = time.time()
    return {
        "received": bool(last),
        "age": round(now - last, 1) if last else None,
        "count": st.get("count", 0),
        "bytes": st.get("last_bytes", 0),
        "last_error": st.get("last_error", ""),
    }

def frame_diag(cam_id="cam-zql"):
    """实时画面链路诊断：服务端到底收到没收到 CAM 推来的帧。

    典型故障「心跳在线但大屏一直等待画面」= 板端心跳通了、但帧没推过来。
    这里把「心跳状态」与「帧状态」并排给出，一眼就能区分是
    ①板端没跑推流线程 ②推流线程卡死 ③网络传帧不通 ④帧到了但浏览器没渲染。
    """
    now = time.time()
    devs = {}
    for dev in set(list(FRAME_SEEN.keys()) + list(FRAME_STAT.keys())):
        st = FRAME_STAT.get(dev, {})
        last = FRAME_SEEN.get(dev, 0)
        cnt = st.get("count", 0)
        t0 = st.get("t0", 0)
        jpeg = FRAME_STORE.get(dev, {}).get("jpeg", b"")
        devs[dev] = {
            "age": round(now - last, 2) if last else None,
            "count": cnt,
            "fps": round(cnt / (now - t0), 2) if t0 and now > t0 else 0.0,
            "bytes": len(jpeg),
            "cached": bool(jpeg),
            "last_at": last,
            "last_bytes": st.get("last_bytes", 0),
            "last_error": st.get("last_error", ""),
            "last_error_at": st.get("last_error_at", 0),
            "alive": bool(last) and (now - last) <= 15,
        }

    # 心跳状态（对比用）
    hb_online, hb_ago = False, None
    try:
        c = db()
        row = c.execute("SELECT last_seen FROM devices WHERE device_id=?",
                        (cam_id,)).fetchone()
        c.close()
        if row and row[0]:
            hb_ago = round(now - row[0], 1)
            hb_online = hb_ago < OFFLINE_SEC
    except Exception:
        pass

    alive = [d for d, v in devs.items() if v["alive"]]
    if alive:
        verdict = "板端推流正常：%s 正在送帧" % ", ".join(alive)
        hints = ["大屏若仍黑屏，检查浏览器 /api/video_feed 是否被代理或缓存拦截"]
    elif devs:
        newest = max((v["last_at"] for v in devs.values()), default=0)
        verdict = ("板端心跳在线但画面帧已停 %.0f 秒（收到过 %d 帧，最后一次错误：%s）"
                   % (now - newest if newest else -1,
                      sum(v["count"] for v in devs.values()),
                      next((v["last_error"] for v in devs.values()
                            if v["last_error"]), "无")))
        hints = [
            "板端推流线程可能被上一次 POST 卡死 → 安装最新包(v1.1.5+)重启板端程序",
            "板端串口应每 5 秒打印一行「📷 推流: 入队=… 发送成功=…」，据此定位是编码失败还是网络失败",
            "跨网走 ngrok 传视频帧很慢 → 让板端与电脑同网段，服务端 /api/server/info 会给出可用局域网 IP",
        ]
    else:
        verdict = "服务端从未收到任何帧：板端根本没有发出 /api/frame 请求"
        hints = [
            "板端程序未运行推流分支（安装包过旧或推流线程未启动）→ 安装 v1.1.5+ 安装包并重启",
            "板端串口查看是否打印「🧵 实时画面推流线程已启动」",
            "若板端报了编码错误(enc_err)，换用 to_bytes/compress 任一可用路径即可",
        ]

    return {
        "now": now,
        "cam_id": cam_id,
        "heartbeat": {"online": hb_online, "seconds_ago": hb_ago},
        "frames": devs,
        "verdict": verdict,
        "hints": hints,
        "server": server_info(),
    }


# ---------- 写屏命令队列（让 PC 与 MaixCAM 同时工作，不抢同一个串口） ----------
# PC/云平台把「要写到迪文屏变量空间的指令」POST 到这里排队，MaixCAM 定时来取，
# 由 MaixCAM 独占 UART2 执行 0x82 写帧。屏的串口永远只有一个主机。
_hmi_lock = threading.Lock()
_hmi_q = {}          # device_id -> [{"addr":0x100A,"value":26}, ...]
_HMI_MAX = 64        # 每设备最多积压 64 条，防止板子离线时无限增长


def push_hmi_cmd(device_id, addr, value):
    addr = int(addr) & 0xFFFF
    value = int(value) & 0xFFFF
    with _hmi_lock:
        q = _hmi_q.setdefault(device_id, [])
        if len(q) >= _HMI_MAX:
            q.pop(0)
        q.append({"addr": addr, "value": value, "ts": time.time()})
        return len(q)


def pop_hmi_cmds(device_id):
    with _hmi_lock:
        return _hmi_q.pop(device_id, [])


def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _db_healthy():
    """探测当前 DB 是否可写（用于启动自检与写失败后的自愈判断）。"""
    try:
        c = sqlite3.connect(DB_PATH, timeout=2)
        c.execute("CREATE TABLE IF NOT EXISTS _rw_probe(x)")
        c.execute("INSERT INTO _rw_probe VALUES(1)")
        c.commit()
        c.execute("DROP TABLE _rw_probe")
        c.commit()
        c.close()
        return True
    except Exception:
        try:
            c.close()
        except Exception:
            pass
        return False


def repair_db():
    """修复 'attempt to write a readonly database'。

    现象（2026-11-05 多次复发）：某些进程（Defender 实时扫描 / 同步客户端 /
    残留句柄）以 deny-write 共享模式短暂持有 community.db，SQLite 打开时静默
    降级为只读，导致所有写操作（上报、事件、虚拟用户心跳）全部失败。

    修复办法：把当前库复制到一个全新文件名（复制出来的新文件不带任何外部
    句柄），再原子替换回原路径。若原文件被占用导致替换失败，则退到一个
    可写的备用路径 community.db.new，并把 DB_PATH 指过去。

    返回 (是否成功, 说明)
    """
    global DB_PATH
    try:
        c = sqlite3.connect(DB_PATH, timeout=2)
        c.close()
    except Exception:
        pass

    tmp_new = DB_PATH + ".rebuild"
    try:
        import shutil
        if os.path.exists(DB_PATH):
            shutil.copyfile(DB_PATH, tmp_new)
        else:
            open(tmp_new, "wb").close()
        # 校验副本可写
        c = sqlite3.connect(tmp_new, timeout=3)
        c.execute("CREATE TABLE IF NOT EXISTS _rw_probe(x)")
        c.execute("INSERT INTO _rw_probe VALUES(1)")
        c.commit()
        c.execute("DROP TABLE _rw_probe")
        c.commit()
        c.close()
    except Exception as e:
        try:
            os.remove(tmp_new)
        except Exception:
            pass
        return False, "复制副本失败: %s" % e

    # 原子替换
    try:
        os.replace(tmp_new, DB_PATH)
    except Exception as e:
        # 原文件被占用无法替换 -> 退到备用路径
        alt = DB_PATH + ".live"
        try:
            os.replace(tmp_new, alt)
            DB_PATH = alt
            return True, "原库被占用，已切换到 %s" % os.path.basename(alt)
        except Exception as e2:
            try:
                os.remove(tmp_new)
            except Exception:
                pass
            return False, "替换失败: %s / 备用路径也失败: %s" % (e, e2)

    if _db_healthy():
        return True, "已重建 community.db（只读锁已解除）"
    return False, "重建后仍不可写"


def init_db():
    with _lock:
        c = db()
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices(
                device_id TEXT PRIMARY KEY,
                unit      TEXT,
                kind      TEXT,          -- cam / sensor
                last_seen REAL,
                extra     TEXT
            );
            CREATE TABLE IF NOT EXISTS events(
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                ts        REAL,
                device_id TEXT,
                unit      TEXT,
                kind      TEXT,          -- fall / smoke / temp / call / person
                level     TEXT,          -- info / warn / critical
                value     REAL,
                detail    TEXT,
                acked     INTEGER DEFAULT 0
            );
            -- 用户（房间）档案。设备一上报就自动建档，也可经 /api/user/meta 改名/备注
            CREATE TABLE IF NOT EXISTS users(
                user_id    TEXT PRIMARY KEY,   -- 与 devices.unit 一致
                name       TEXT,               -- 用户姓名（如 zql）
                room       TEXT,               -- 房间号（如 322室）
                note       TEXT,
                updated_at REAL
            );
            -- 设备数值时序（用户详情页的迷你趋势图）；只保留最近 6 小时
            CREATE TABLE IF NOT EXISTS metric_samples(
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                ts         REAL,
                user_id    TEXT,
                device_id  TEXT,
                payload    TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_samples_user_ts
                ON metric_samples(user_id, ts);
            CREATE INDEX IF NOT EXISTS idx_events_unit
                ON events(unit, id);
            -- 云端原始报文解析后的逐点留存（长期可查、可导出 CSV）
            CREATE TABLE IF NOT EXISTS cloud_points(
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                ts         REAL,
                source     TEXT,          -- callback / mqtt / uplink / manual
                topic      TEXT,
                device_id  TEXT,
                user_id    TEXT,
                ident      TEXT,          -- 云端 identifier
                addr       TEXT,          -- 屏变量地址，如 0x2000
                key        TEXT,          -- 本地标准字段名，如 temp
                value      REAL,
                name       TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_points_ts ON cloud_points(ts);
            CREATE INDEX IF NOT EXISTS idx_cloud_points_user ON cloud_points(user_id, ts);
            """
        )
        c.commit()
        c.close()


def _write_tx(fn):
    """执行一次写事务；若因只读锁失败，则自动修复 DB 后重试一次。

    只读锁是间歇性的（Defender 扫描 / 同步客户端短暂持有），所以"修复+重试"
    比"直接放弃"可靠得多。
    """
    for attempt in (0, 1):
        try:
            c = db()
            try:
                fn(c)
                c.commit()
            finally:
                c.close()
            return True
        except sqlite3.OperationalError as e:
            msg = str(e)
            if "readonly" in msg.lower() or "locked" in msg.lower():
                if attempt == 0:
                    ok, why = repair_db()
                    sys.stderr.write("[db] 写失败(%s) -> 自动修复: %s\n" % (msg, why))
                    if ok:
                        continue
                raise
            raise


def add_event(device_id, unit, kind, level, value=None, detail=""):
    with _lock:
        _write_tx(lambda c: c.execute(
            "INSERT INTO events(ts,device_id,unit,kind,level,value,detail) VALUES(?,?,?,?,?,?,?)",
            (time.time(), device_id, unit, kind, level, value, detail),
        ))


def room_of(unit):
    """'322室 zql' -> '322室'；没有房号时原样返回。"""
    import re
    m = re.match(r"\s*([0-9A-Za-z\-]+室|[0-9A-Za-z\-]+房|[0-9]+)", str(unit or ""))
    return m.group(1) if m else str(unit or "").strip()


def name_of(unit):
    """从 '322室 zql' 里猜出姓名 zql，作为用户档案的默认值。"""
    room = room_of(unit)
    rest = str(unit or "").replace(room, "", 1).strip(" ·-")
    return rest or room or "未命名用户"


def upsert_user(user_id, name=None, note=None):
    """用户档案自动建档；name/note 为 None 时不覆盖已有值。"""
    with _lock:
        _write_tx(lambda c: c.execute(
            "INSERT INTO users(user_id,name,room,note,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "name=COALESCE(excluded.name, users.name), "
            "note=COALESCE(excluded.note, users.note), "
            "room=excluded.room, updated_at=excluded.updated_at",
            (user_id, name, room_of(user_id), note, time.time()),
        ))


def upsert_device(device_id, unit, kind, extra="", user_name=None):
    """写设备心跳，并顺带保证该房间对应的用户档案存在（一次事务完成）。"""
    uid = unit or "未分配"
    with _lock:
        def tx(c):
            c.execute(
                "INSERT INTO devices(device_id,unit,kind,last_seen,extra) VALUES(?,?,?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET unit=excluded.unit, kind=excluded.kind, "
                "last_seen=excluded.last_seen, extra=excluded.extra",
                (device_id, uid, kind, time.time(), extra),
            )
            c.execute(
                "INSERT INTO users(user_id,name,room,note,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET updated_at=excluded.updated_at",
                (uid, user_name or name_of(uid), room_of(uid), None, time.time()),
            )
        _write_tx(tx)


# ---------- 数值时序（详情页趋势图） ----------
_last_sample = {}          # device_id -> 上次采样时间（内存节流，避免高频上报打爆 DB）
_sample_count = [0]


def record_sample(user_id, device_id, metrics):
    """把一次上报的数值快照写入时序表，同一设备 3 秒内只记一次。"""
    now = time.time()
    if now - _last_sample.get(device_id, 0) < 3.0:
        return
    _last_sample[device_id] = now
    nums = {k: v for k, v in metrics.items() if k in EXTRA_NUM_KEYS and v is not None}
    if not nums:
        return
    payload = json.dumps(nums, ensure_ascii=False)
    with _lock:
        def tx(c):
            c.execute("INSERT INTO metric_samples(ts,user_id,device_id,payload) VALUES(?,?,?,?)",
                      (now, user_id, device_id, payload))
            _sample_count[0] += 1
            if _sample_count[0] % 50 == 0:      # 每 50 条清理一次 6 小时前的数据
                c.execute("DELETE FROM metric_samples WHERE ts < ?", (now - 21600,))
        _write_tx(tx)


def get_device_extra(device_id):
    with _lock:
        c = db()
        row = c.execute("SELECT extra FROM devices WHERE device_id=?", (device_id,)).fetchone()
        c.close()
    try:
        return json.loads(row["extra"]) if row and row["extra"] else {}
    except Exception:
        return {}


def _sensor_device_for_unit(unit):
    """找某个房间的传感器设备 id（云平台温湿度传感器），用于演示注入上报。

    找不到就退回该房间任意一个设备 id；再找不到就返回一个合成 id（不影响告警判定）。
    """
    uid = str(unit or "未分配")
    try:
        c = db()
        row = c.execute(
            "SELECT device_id FROM devices WHERE unit=? AND kind='sensor' "
            "ORDER BY last_seen DESC LIMIT 1", (uid,)).fetchone()
        if not row:
            row = c.execute(
                "SELECT device_id FROM devices WHERE unit=? "
                "ORDER BY last_seen DESC LIMIT 1", (uid,)).fetchone()
        c.close()
        if row and row[0]:
            return row[0]
    except Exception:
        pass
    return "demo-%s" % re.sub(r"\s+", "-", uid)


def _device_kind(device_id, report_kind, norm):
    """判定设备是「板端CAM」还是「云端传感器」。

    ★ 判错的后果: 语音播报要按房间找到 CAM 语音终端，若把传感器当成 CAM，
      播报任务就进了传感器的队列，板端永远取不到 → 大屏有告警但屋里没声音。
      以前靠「上报 type 是不是 heartbeat」判断，而云平台传感器也用 heartbeat 上报，
      必然判错。现在按更可靠的特征判定：
        1) device_id 形如 cam-xxx      → 板端约定
        2) extra 里有摄像头特征字段    → persons/state/alert_type/sleep_hm
        3) 上报 type 是 fall/person    → 跌倒是板端独有
        4) 其余                          → 传感器
    """
    dev = str(device_id or "").lower()
    if dev.startswith("cam"):
        return "cam"
    if any(k in norm for k in ("persons", "state", "alert_type", "sleep_hm")):
        return "cam"
    if report_kind in ("fall", "person"):
        return "cam"
    return "sensor"


def level_of(kind, value):
    """根据上报值定级"""
    if kind == "fall":
        return "critical"
    if kind == "smoke":
        if value is None:
            return "info"
        if value >= SMOKE_ALARM:
            return "critical"
        if value >= SMOKE_WARN:
            return "warn"
        return "info"
    if kind == "temp":
        if value is None:
            return "info"
        if value >= TEMP_ALARM:
            return "critical"
        if value >= TEMP_WARN:
            return "warn"
        return "info"
    return "info"


def get_state():
    now = time.time()
    with _lock:
        c = db()
        devices = [dict(r) for r in c.execute("SELECT * FROM devices")]
        events = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT 200"
            )
        ]
        c.close()

    # 每个房间聚合：以 unit 为 key
    units = {}
    for d in devices:
        u = d["unit"] or "未分配"
        rec = units.setdefault(
            u,
            {
                "unit": u,
                "status": "normal",
                "persons": 0,
                "temp": None,
                "smoke": None,
                "state": 0,
                "alert_type": 0,
                "sleep_hm": "00:00",
                "fall_flag": 0,
                "online": False,
                "last_seen": 0,
                "devices": [],
            },
        )
        online = (now - (d["last_seen"] or 0)) < OFFLINE_SEC
        rec["online"] = rec["online"] or online
        rec["last_seen"] = max(rec["last_seen"], d["last_seen"] or 0)
        rec["devices"].append(
            {"device_id": d["device_id"], "kind": d["kind"], "online": online}
        )
        try:
            extra = json.loads(d["extra"] or "{}")
        except Exception:
            extra = {}
        if "persons" in extra:
            rec["persons"] = extra["persons"]
        if "temp" in extra:
            rec["temp"] = extra["temp"]
        if "smoke" in extra:
            rec["smoke"] = extra["smoke"]
        # 云端 5 数据点里的另外 3 个，也带进 /api/state（老客户端兼容）
        for k in ("humidity", "illuminance", "human_detect"):
            if extra.get(k) is not None:
                rec[k] = extra[k]
        if "state" in extra:
            rec["state"] = extra["state"]          # 四态（0/1/2/3）
        if "alert_type" in extra:
            rec["alert_type"] = extra["alert_type"]
        if "sleep_hm" in extra:
            rec["sleep_hm"] = extra["sleep_hm"]    # "HH:MM"
        if extra.get("fall"):
            rec["fall_flag"] = 1

    # 未处理事件决定房间状态
    unacked = [e for e in events if not e["acked"]]
    for e in unacked:
        u = units.setdefault(
            e["unit"] or "未分配",
            {
                "unit": e["unit"] or "未分配",
                "status": "normal",
                "persons": 0,
                "temp": None,
                "smoke": None,
                "state": 0,
                "alert_type": 0,
                "sleep_hm": "00:00",
                "fall_flag": 0,
                "online": False,
                "last_seen": 0,
                "devices": [],
            },
        )
        if e["level"] == "critical":
            u["status"] = "critical"
        elif e["level"] == "warn" and u["status"] != "critical":
            u["status"] = "warn"

    for u in units.values():
        for k in ("humidity", "illuminance", "human_detect"):
            u.setdefault(k, None)
        u.setdefault("user_id", u["unit"])

    alerts = [e for e in unacked if e["level"] in ("warn", "critical")]
    return {
        "now": now,
        "units": sorted(units.values(), key=lambda x: x["unit"]),
        "events": events[:80],
        "alerts": alerts,
        "thresholds": _thresholds(),
        "metrics": METRIC_DEFS,
        "cloud": get_cloud_status(),
    }


def get_events(limit=1000):
    """事件流水全量（最近 limit 条，DESC），供前端报表分页/搜索/排序使用。"""
    with _lock:
        c = db()
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        )]
        c.close()
    return rows


def _thresholds():
    return {
        "smoke_warn": SMOKE_WARN, "smoke_alarm": SMOKE_ALARM,
        "temp_warn": TEMP_WARN, "temp_alarm": TEMP_ALARM,
        "offline_sec": OFFLINE_SEC,
    }


def _metrics_of(extra):
    """从 devices.extra 抽出标准数值字典（缺失项填 None，前端不用判空分支）。"""
    out = {}
    for m in METRIC_DEFS:
        out[m["key"]] = extra.get(m["key"])
    return out


def _read_state_file(name):
    try:
        p = os.path.join(ROOT, name)
        with open(p, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj, time.time() - os.path.getmtime(p)
    except Exception:
        return {}, None


def get_cloud_status():
    """聚合 MQTT 下行桥接 / 上行服务的状态文件，供大屏显示「云端链路」。"""
    down, down_age = _read_state_file("dwin_mqtt_state.json")
    up, up_age = _read_state_file("dwin_uplink_state.json")
    down_devs = down.get("devices") or {}
    # 本地留存统计（只读，不加锁，避免与写事务互相等待）
    try:
        c = db()
        saved = c.execute("SELECT COUNT(*) AS n FROM cloud_points").fetchone()["n"]
        last_ts = c.execute("SELECT MAX(ts) AS t FROM cloud_points").fetchone()["t"]
        c.close()
    except Exception:
        saved, last_ts = 0, None
    cfg = cloud_config()
    return {
        "broker": "ws://%s:%s%s" % (
            cfg.get("broker", {}).get("host", "47.99.38.207"),
            cfg.get("broker", {}).get("port", 31884),
            cfg.get("broker", {}).get("path", "/mqtt")),
        "product": (up.get("product") or down.get("product")
                    or cfg.get("product") or {}),
        "storage": {"saved_points": saved, "last_ts": last_ts,
                    "points": cfg.get("points", []),
                    "callback": cfg.get("api", {}).get("callback", "")},
        "downlink": {
            "connected": bool(down.get("connected")),
            "subscribed": bool(down.get("subscribed")),
            "topic": down.get("topic", ""),
            "msgs": down.get("msgs", 0),
            "devices": list(down_devs.keys()),
            "age_sec": round(down_age) if down_age is not None else None,
        },
        "uplink": {
            "connected": bool(up.get("connected")),
            "published": up.get("published", 0),
            "last_push": up.get("lastPush") or up.get("last_push"),
            "users": up.get("users", []),
            "topic_prefix": up.get("topicPrefix") or up.get("topic_prefix", ""),
            "age_sec": round(up_age) if up_age is not None else None,
        },
    }


def get_users():
    """用户列表：每个用户（房间）聚合名下所有设备的完整数值，供监控大屏点击查看详情。"""
    now = time.time()
    with _lock:
        c = db()
        urows = [dict(r) for r in c.execute("SELECT * FROM users")]
        drows = [dict(r) for r in c.execute("SELECT * FROM devices ORDER BY last_seen DESC")]
        unacked = [dict(r) for r in c.execute(
            "SELECT unit, level FROM events WHERE acked=0")]
        c.close()

    by_uid = {}
    for u in urows:
        by_uid[u["user_id"]] = {
            "user_id": u["user_id"],
            "name": u["name"] or name_of(u["user_id"]),
            "room": u["room"] or room_of(u["user_id"]),
            "note": u["note"] or "",
            "updated_at": u["updated_at"],
            "status": "normal",
            "online": False,
            "last_seen": 0,
            "device_count": 0,
            "devices": [],
            "metrics": {m["key"]: None for m in METRIC_DEFS},
        }

    def ensure(uid):
        return by_uid.setdefault(uid, {
            "user_id": uid, "name": name_of(uid), "room": room_of(uid), "note": "",
            "updated_at": None, "status": "normal", "online": False,
            "last_seen": 0, "device_count": 0, "devices": [],
            "metrics": {m["key"]: None for m in METRIC_DEFS},
        })

    for d in drows:
        uid = d["unit"] or "未分配"
        rec = ensure(uid)
        online = (now - (d["last_seen"] or 0)) < OFFLINE_SEC
        try:
            extra = json.loads(d["extra"] or "{}")
        except Exception:
            extra = {}
        metrics = _metrics_of(extra)
        rec["device_count"] += 1
        rec["devices"].append({
            "device_id": d["device_id"], "kind": d["kind"],
            "online": online, "last_seen": d["last_seen"],
            "source": extra.get("source", "local"), "metrics": metrics,
        })
        rec["online"] = rec["online"] or online
        rec["last_seen"] = max(rec["last_seen"], d["last_seen"] or 0)
        # 最近一次心跳的设备优先：第一个（drows 已按 last_seen DESC）
        for k, v in metrics.items():
            if rec["metrics"].get(k) is None and v is not None:
                rec["metrics"][k] = v

    for e in unacked:
        rec = ensure(e["unit"] or "未分配")
        if e["level"] == "critical":
            rec["status"] = "critical"
        elif e["level"] == "warn" and rec["status"] != "critical":
            rec["status"] = "warn"

    users = sorted(by_uid.values(), key=lambda x: (
        {"critical": 0, "warn": 1, "normal": 2}.get(x["status"], 3), x["user_id"]))
    return {
        "now": now, "users": users,
        "thresholds": _thresholds(), "metrics": METRIC_DEFS,
        "cloud": get_cloud_status(),
    }


def get_user_detail(user_id):
    """单个用户的设备明细 + 数值时序 + 事件，供详情页。"""
    now = time.time()
    uid = str(user_id or "").strip()
    with _lock:
        c = db()
        urow = c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        drows = [dict(r) for r in c.execute(
            "SELECT * FROM devices WHERE unit=? ORDER BY last_seen DESC", (uid,))]
        evrows = [dict(r) for r in c.execute(
            "SELECT * FROM events WHERE unit=? ORDER BY id DESC LIMIT 50", (uid,))]
        srows = [dict(r) for r in c.execute(
            "SELECT ts,device_id,payload FROM metric_samples WHERE user_id=? "
            "ORDER BY ts DESC LIMIT 120", (uid,))]
        c.close()

    devices = []
    merged = {m["key"]: None for m in METRIC_DEFS}
    for d in drows:
        try:
            extra = json.loads(d["extra"] or "{}")
        except Exception:
            extra = {}
        metrics = _metrics_of(extra)
        devices.append({
            "device_id": d["device_id"], "kind": d["kind"],
            "online": (now - (d["last_seen"] or 0)) < OFFLINE_SEC,
            "last_seen": d["last_seen"],
            "source": extra.get("source", "local"),
            "device_name": extra.get("device_name", ""),
            "metrics": metrics,
        })
        for k, v in metrics.items():
            if merged.get(k) is None and v is not None:
                merged[k] = v

    samples = []
    for s in reversed(srows):
        try:
            samples.append({"ts": s["ts"], "device_id": s["device_id"],
                            **json.loads(s["payload"] or "{}")})
        except Exception:
            pass

    status = "normal"
    for e in evrows:
        if e["acked"]:
            continue
        if e["level"] == "critical":
            status = "critical"
        elif e["level"] == "warn" and status != "critical":
            status = "warn"

    u = dict(urow) if urow else {"user_id": uid, "name": name_of(uid),
                                 "room": room_of(uid), "note": "", "updated_at": None}
    u["name"] = u.get("name") or name_of(uid)
    u["room"] = u.get("room") or room_of(uid)
    u.update({
        "status": status,
        "online": any(d["online"] for d in devices),
        "last_seen": max([d["last_seen"] or 0 for d in devices] + [0]),
        "device_count": len(devices),
        "metrics": merged,
    })
    return {
        "now": now, "user": u, "devices": devices,
        "events": evrows, "samples": samples,
        "metrics": METRIC_DEFS, "thresholds": _thresholds(),
        "cloud": get_cloud_status(),
    }


# ================= 云端数据留存（原始报文 + 逐点历史） =================
CLOUD_RAW_LOG = os.path.join(ROOT, "logs", "cloud_raw.jsonl")


def _to_float(v):
    try:
        if isinstance(v, bool):
            return float(int(v))
        return float(v)
    except (TypeError, ValueError):
        return None


def _dgus_hex_points(text, add):
    """从 5A A5 05 82 <addr> <value> 帧串里抽点（帧可拼接、可带空格）。"""
    if not isinstance(text, str):
        return
    h = re.sub(r"[^0-9a-fA-F]", "", text).lower()
    for m in re.finditer(r"5aa50582([0-9a-f]{4})([0-9a-f]{4})", h):
        add(addr=int(m.group(1), 16), value=int(m.group(2), 16))


def extract_points(payload):
    """把迪文云回调 / MQTT 报文解析成标准数据点列表。

    兼容形态：
      A) 扁平：{"temperature":26,"smoke_num":8,...}
      B) 嵌套：{"data":{...}} / {"params":{...}} / {"metrics":{...}}
      C) 数组：{"data":[{"addr":"0x2000","value":26},
                        {"identifier":"humidity","value":58}]}
      D) DGUS 0x82 帧：{"command":"5AA505822000001A..."} 或纯 hex 字符串
    """
    out, seen = [], set()

    def add(ident=None, addr=None, value=None):
        key = None
        if ident is not None:
            key = CLOUD_IDENT.get(str(ident))
        if key is None and addr is not None:
            try:
                a = int(addr, 0) if isinstance(addr, str) else int(addr)
            except (TypeError, ValueError):
                a = None
            if a is not None:
                key = CLOUD_ADDR.get(a)
        if not key or key in seen:
            return
        v = _to_float(value)
        if v is None:
            return
        meta = next((p for p in CLOUD_POINTS if p["key"] == key), {})
        seen.add(key)
        out.append({
            "key": key, "ident": meta.get("ident") or str(ident or ""),
            "addr": meta.get("addr") or ("0x%04X" % addr if isinstance(addr, int) else str(addr or "")),
            "name": meta.get("name") or key, "value": v,
        })

    if isinstance(payload, str):
        _dgus_hex_points(payload, add)
        return out

    if not isinstance(payload, dict):
        return out

    for wrap in (payload, payload.get("data"), payload.get("params"),
                 payload.get("metrics"), payload.get("points"), payload.get("point")):
        if isinstance(wrap, dict):
            for k, v in wrap.items():
                if str(k).startswith("__"):
                    continue
                add(ident=k, value=v)
        elif isinstance(wrap, list):
            for e in wrap:
                if not isinstance(e, dict):
                    continue
                add(ident=e.get("identifier") or e.get("ident") or e.get("name")
                    or e.get("key"),
                    addr=e.get("addr") or e.get("address") or e.get("CM_offset"),
                    value=e.get("value", e.get("val")))

    for k in ("command", "frame", "dgus", "hex", "raw", "payload"):
        _dgus_hex_points(payload.get(k), add)
    return out


def save_cloud_data(payload, source="callback", topic="", device_id="", unit=""):
    """把一帧云端报文长期留存：逐点入库 + 原始报文写 JSONL + 更新用户设备实时值。"""
    pts = extract_points(payload)
    ts = time.time()
    uid = unit or "未分配"
    dev = device_id or ("cloud-%s" % (cloud_config().get("product", {}).get("productId") or "unknown"))

    # 1) 原始报文（无论能否解析都留档，方便日后适配新格式）
    try:
        os.makedirs(os.path.dirname(CLOUD_RAW_LOG), exist_ok=True)
        with open(CLOUD_RAW_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": ts, "source": source, "topic": topic,
                                "device_id": dev, "unit": uid, "payload": payload},
                               ensure_ascii=False) + "\n")
    except Exception as e:
        sys.stderr.write("[cloud] 原始报文留档失败: %s\n" % e)

    # 2) 逐点入库
    if pts:
        with _lock:
            def tx(c):
                for p in pts:
                    c.execute(
                        "INSERT INTO cloud_points(ts,source,topic,device_id,user_id,"
                        "ident,addr,key,value,name) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (ts, source, topic, dev, uid, p["ident"], p["addr"],
                         p["key"], p["value"], p["name"]),
                    )
            _write_tx(tx)

        # 3) 同步刷新该设备的实时数值（大屏 / 用户详情立刻可见）
        if unit:
            try:
                old = get_device_extra(dev)
                merged = {**old, **{p["key"]: p["value"] for p in pts}}
                merged["source"] = source
                upsert_device(dev, uid, "sensor", json.dumps(merged, ensure_ascii=False))
                record_sample(uid, dev, merged)
            except Exception as e:
                sys.stderr.write("[cloud] 刷新设备数值失败: %s\n" % e)

    return {"ok": True, "saved": len(pts), "points": pts, "ts": ts,
            "device_id": dev, "unit": uid}


def get_cloud_points(limit=200, user_id="", key="", source=""):
    sql = "SELECT * FROM cloud_points WHERE 1=1"
    args = []
    if user_id:
        sql += " AND user_id=?"; args.append(user_id)
    if key:
        sql += " AND key=?"; args.append(key)
    if source:
        sql += " AND source=?"; args.append(source)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(min(max(int(limit), 1), 5000))
    with _lock:
        c = db()
        rows = [dict(r) for r in c.execute(sql, args)]
        total = c.execute("SELECT COUNT(*) AS n FROM cloud_points").fetchone()["n"]
        last = c.execute("SELECT MAX(ts) AS t FROM cloud_points").fetchone()["t"]
        bykey = {r["key"]: r["n"] for r in c.execute(
            "SELECT key, COUNT(*) AS n FROM cloud_points GROUP BY key")}
        c.close()
    return {"rows": rows, "total": total, "last_ts": last, "by_key": bykey,
            "defs": CLOUD_POINTS}


def cloud_points_csv(user_id="", key="", source="", limit=50000):
    data = get_cloud_points(limit=limit, user_id=user_id, key=key, source=source)
    buff = io.StringIO()
    w = csv.writer(buff)
    w.writerow(["时间", "来源", "用户", "设备", "数据点", "云端标识符",
                "变量地址", "数值", "名称", "Topic"])
    for r in data["rows"]:
        w.writerow([
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])),
            r["source"], r["user_id"], r["device_id"], r["key"], r["ident"],
            r["addr"], r["value"], r["name"], r["topic"] or "",
        ])
    return "\ufeff" + buff.getvalue()   # BOM：Excel 直接打开不乱码


MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


def apply_report(data, src_ip="127.0.0.1"):
    """处理一次设备上报：落库 + 阈值判定 + 产生告警事件。

    ★ 真实上报(/api/report)与演示注入(/api/demo/alert)共用这一条路径，
      所以演示触发的告警会走完全相同的链路：事件落库 → 大屏告警 →
      语音桥接轮询 → CAM 播报。
    """
    now = time.time()
    device_id = str(data.get("device_id", "")).strip()
    if not device_id:
        return {"ok": False, "error": "device_id required"}
    unit = str(data.get("unit", "未分配"))
    kind = str(data.get("type", "heartbeat"))
    # 联动模块的「模拟跌倒」只用于点亮大屏告警，不代表真实设备心跳。
    # 跳过设备 last_seen/时序写入，避免把 cam-zql 伪造成在线。
    simulated = bool(data.get("simulated"))
    note_external_report(src_ip, device_id, kind)
    value = data.get("value")
    try:
        value = float(value) if value is not None else None
    except Exception:
        value = None
    extra = data.get("extra") or {}
    if not isinstance(extra, dict):
        extra = {}
    # 兼容云 JSON 直接转发：{"data":{...}} / {"metrics":{...}} / {"params":{...}}
    for wrap in ("data", "metrics", "params"):
        if isinstance(data.get(wrap), dict):
            extra = {**data[wrap], **extra}
    # 顶层同名数值字段也接受（如 {"temp":26,"humidity":55}）
    for k in EXTRA_NUM_KEYS + EXTRA_TXT_KEYS:
        if k in data and k not in extra:
            # 同样进行类型归一化，防止直接赋值导致出现浮点数
            val = data[k]
            if k in EXTRA_NUM_KEYS and val is not None:
                try:
                    if k in ("temp", "humidity", "illuminance"):
                        extra[k] = round(float(val), 2)
                    else:
                        extra[k] = int(float(val))
                except (TypeError, ValueError):
                    extra[k] = val
            else:
                extra[k] = val

    # 别名归一化 + 类型转换。浮点量保留一位小数，其余按整数
    norm = {}
    for k, v in extra.items():
        key = EXTRA_ALIASES.get(str(k).lower(), str(k))
        if key in EXTRA_NUM_KEYS and v is not None:
            try:
                if key in ("temp", "humidity", "illuminance"):
                    norm[key] = round(float(v), 2)
                else:
                    # 包含 smoke, persons, state, alert_type 等，全部强制转为纯整数
                    norm[key] = int(float(v))
            except (TypeError, ValueError):
                pass
        elif key in EXTRA_TXT_KEYS and v is not None:
            norm[key] = str(v)
    # value 字段兜底：type 本身就是某个数值点名时，直接把 value 当作该点的值
    direct = {"temp": "temp", "smoke": "smoke", "temperature": "temp",
              "smoke_alarm": "smoke", "humidity": "humidity",
              "illuminance": "illuminance", "human_detect": "human_detect"}
    if kind in direct and direct[kind] not in norm and value is not None:
        # 与 extra 归一化保持一致的强制整数/小数规则，避免 value 浮点污染
        if direct[kind] in ("temp", "humidity", "illuminance"):
            norm[direct[kind]] = round(float(value), 2)
        else:
            norm[direct[kind]] = int(float(value))

    ftemp = norm.get("temp")
    fsmoke = norm.get("smoke")

    # 与该设备上一次的 extra 合并（None 的字段保留旧值，避免覆盖丢数据）
    old = get_device_extra(device_id)
    # state: 0正常 / 1卧床(睡眠中) / 2报警 / 3空房（与迪文屏 0x1000 一致）
    # alert_type: 0无 / 1跌倒 / 2烟雾 / 3高温（与 0x1001 一致）
    # sleep_hm: "HH:MM" 本次睡眠时长
    patch = dict(norm)
    # fall 是瞬态标志：跌倒置 1，其它心跳复位 0（设备显式给值时以设备为准）
    if "fall" not in patch:
        patch["fall"] = 1 if kind == "fall" else 0
    merged = {**old, **{k: v for k, v in patch.items() if v is not None}}

    dev_extra = json.dumps(merged, ensure_ascii=False)
    if not simulated:
        # 设备类型判定：★ 云平台传感器(MQTT/云回调)也用 type=heartbeat 上报，
        #   以前一律按 heartbeat 标成 "cam"，导致该房间出现多个 cam 设备，
        #   语音播报的房间→CAM 映射就会挑中传感器，板端永远取不到队列。
        #   现在按设备特征判定(见 _device_kind)。
        dev_kind = _device_kind(device_id, kind, norm)
        upsert_device(device_id, unit, dev_kind,
                      dev_extra, user_name=norm.get("user_name"))
        # 数值快照 -> 时序表（详情页趋势图）
        record_sample(unit, device_id, merged)

    # ---- 告警判定：一次上报可能同时命中多类（跌倒/呼叫/烟雾/高温）----
    # ★ 关键修复(2026-11-18)：以前只有「上报 type 本身就是 temp/smoke」才做阈值判定，
    #   而 CAM 心跳 type=heartbeat、云平台传感器 type=heartbeat，温烟雾值只躺在 extra 里，
    #   于是大屏能显示 25℃ 却永远不产生 temp 事件 → 语音桥接收不到事件 → CAM 不播报。
    #   改为：只要 extra 里有 temp/smoke 数值就参与判定（有值才判，没值不判）。
    alarm_specs = []          # (kind, value, level, force)
    if kind in ("fall", "call"):
        alarm_specs.append((kind, value, level_of(kind, value), True))
    if kind == "temp":
        alarm_specs.append(("temp", ftemp, level_of("temp", ftemp), False))
    elif kind == "smoke":
        alarm_specs.append(("smoke", fsmoke, level_of("smoke", fsmoke), False))
    else:
        if ftemp is not None:
            alarm_specs.append(("temp", ftemp, level_of("temp", ftemp), False))
        if fsmoke is not None:
            alarm_specs.append(("smoke", fsmoke, level_of("smoke", fsmoke), False))

    base_details = {
        "fall": "检测到跌倒，请立即查看",
        "smoke": "烟雾浓度 %.0f（阈值 %0.f 报警）" % (fsmoke or 0, SMOKE_ALARM),
        "temp": "温度 %.1f ℃（阈值 %.0f 报警）" % (ftemp or 0, TEMP_ALARM),
        "call": "老人按下呼叫按钮",
    }
    best_lv = "info"
    fired = []
    for a_kind, a_val, a_lv, force in alarm_specs:
        if a_lv in ("warn", "critical"):
            if LEVEL_RANK.get(a_lv, 0) > LEVEL_RANK.get(best_lv, 0):
                best_lv = a_lv
        if a_lv not in ("warn", "critical") and not force:
            continue
        base_detail = base_details.get(a_kind, data.get("detail", ""))
        # 联动模块的模拟事件用自带文案，明确标注「模拟」，不冒充真实 CAM 上报
        if simulated and data.get("detail"):
            base_detail = str(data["detail"])[:120]

        # ---- 同设备「同类」报警去重聚合：统一 30 秒最小触发间隔 ----
        # 原先只有 fall / call 去重，温度、烟雾踩线后每轮上报都会新建事件；
        # 现在所有告警类型共用一条规则。冷却期内不插入新事件，只把次数
        # 累计到最近那条事件，既保留"反复发生"的语义，又不刷屏。
        # 例外：级别升级（warn -> critical）视为新事件立即放行，避免漏报。
        dedup_key = (device_id, a_kind)
        st = _alarm_dedup.get(dedup_key)
        cooling = bool(st) and (now - st["ts"]) < ALARM_REPEAT_SEC
        escalated = (bool(st) and
                     LEVEL_RANK.get(a_lv, 0) >
                     LEVEL_RANK.get(st.get("level", "info"), 0))
        if cooling and not escalated:
            st["count"] += 1
            if st["last_id"] is not None:
                with _lock:
                    c = db()
                    c.execute(
                        "UPDATE events SET detail=? WHERE id=?",
                        ("%s（已累计 %d 次）" % (base_detail, st["count"]),
                         st["last_id"]),
                    )
                    c.commit()
                    c.close()
            fired.append({"kind": a_kind, "level": a_lv, "deduped": True,
                          "count": st["count"]})
            continue
        # 首次 / 冷却已过 / 级别升级 -> 新建事件并重置计数
        _alarm_dedup[dedup_key] = {"ts": now, "count": 1,
                                   "last_id": None, "level": a_lv}

        add_event(device_id, unit, a_kind, a_lv, a_val, base_detail)
        with _lock:
            c = db()
            row = c.execute(
                "SELECT id FROM events WHERE device_id=? AND kind=? "
                "ORDER BY id DESC LIMIT 1",
                (device_id, a_kind),
            ).fetchone()
            c.close()
        if row:
            _alarm_dedup[dedup_key]["last_id"] = row["id"]
        fired.append({"kind": a_kind, "level": a_lv, "event_id": row["id"] if row else None})

    return {"ok": True, "level": best_lv, "alarms": fired}



class Handler(BaseHTTPRequestHandler):
    server_version = "ElderCommunityServer/1.0"

    def log_message(self, fmt, *args):
        # 带上真实来源 IP：CAM 有没有连过来，看日志第一眼就能分清
        sys.stderr.write("[%s] [%s] %s\n" % (
            time.strftime("%H:%M:%S"), self.client_address[0], fmt % args))

    # ---------- 工具 ----------
    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _static(self, rel):
        # 防目录穿越
        rel = rel.lstrip("/").replace("..", "")
        path = os.path.join(STATIC, rel)
        if not os.path.isfile(path):
            self._json({"error": "not found", "path": rel}, 404)
            return
        ext = os.path.splitext(path)[1].lower()
        with open(path, "rb") as f:
            self._send(200, f.read(), MIME.get(ext, "application/octet-stream"))

    # ---------- 路由 ----------
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._static("dashboard.html")
        elif self.path.startswith("/static/"):
            self._static(self.path[len("/static/"):])
        elif self.path == "/api/state":
            self._json(get_state())
        elif self.path.startswith("/api/events"):
            q = parse_qs(urlparse(self.path).query)
            try:
                lim = int(q.get("limit", ["1000"])[0])
            except Exception:
                lim = 1000
            self._json({"events": get_events(limit=min(max(lim, 1), 5000))})
        elif self.path.startswith("/api/users"):
            self._json(get_users())
        elif self.path.startswith("/api/user"):
            q = parse_qs(urlparse(self.path).query)
            uid = (q.get("unit") or q.get("id") or q.get("user_id") or [""])[0].strip()
            if not uid:
                self._json({"error": "unit required (例: /api/user?unit=322室%20zql)"}, 400)
                return
            self._json(get_user_detail(uid))
        elif self.path.startswith("/api/metrics"):
            self._json({"metrics": METRIC_DEFS, "thresholds": _thresholds()})
        elif self.path.startswith("/api/cloud/points"):
            q = parse_qs(urlparse(self.path).query)
            g = lambda k: (q.get(k) or [""])[0]
            self._json(get_cloud_points(limit=g("limit") or 200,
                                        user_id=g("user_id"), key=g("key"),
                                        source=g("source")))
        elif self.path.startswith("/api/cloud/export.csv"):
            q = parse_qs(urlparse(self.path).query)
            g = lambda k: (q.get(k) or [""])[0]
            body = cloud_points_csv(user_id=g("user_id"), key=g("key"),
                                    source=g("source")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="cloud_points.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/api/cloud/status"):
            self._json(get_cloud_status())
        elif self.path == "/api/ip":
            self._json({"ip": lan_ip(), "port": PORT})
        elif self.path == "/api/server_url":
            self._json(SERVER_URL_STATE)
        elif self.path.startswith("/voice/"):
            # AI 应答 WAV 代理：8803 未穿透公网时，板端经 8800(已穿透) 下载
            name = os.path.basename(urlparse(self.path).path)
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:8803/voice/" + quote(name), timeout=8) as r:
                    body = r.read()
                self._send(200, body, "audio/wav")
            except Exception as ex:
                self._json({"error": "voice bridge offline: %s" % str(ex)[:80]}, 502)
        elif self.path.startswith("/api/voice/chat/status"):
            # 对话进度查询代理：板端轮询拿"AI思考中/最终答案"
            q = parse_qs(urlparse(self.path).query)
            dev = (q.get("device_id", [""])[0] or "").strip()
            tid = (q.get("task_id", ["0"])[0] or "0")
            upstream = ("http://127.0.0.1:8803/api/voice/chat/status?task_id="
                        + quote(str(tid)))
            if dev:
                upstream += "&device_id=" + quote(dev)
            try:
                with urllib.request.urlopen(upstream, timeout=8) as r:
                    data = json.loads(r.read().decode("utf-8"))
                self._json(data)
            except Exception as ex:
                self._json({"ok": False, "task": None,
                            "error": "voice bridge offline: %s" % str(ex)[:80]})

        elif self.path.startswith("/api/voice/pending"):
            # 待播报队列代理：voice.py 轮询用。板端走 8800(已穿透) 而非直连 8803
            q = parse_qs(urlparse(self.path).query)
            dev = (q.get("device_id", ["room1"])[0] or "room1")
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:8803/api/voice/pending?device_id=" + quote(dev),
                        timeout=8) as r:
                    data = json.loads(r.read().decode("utf-8"))
                self._json(data)
            except Exception as ex:
                # 离线时返回空队列，避免板端轮询报错刷屏
                self._json({"items": [], "ts": time.time(), "device_id": dev,
                            "offline": str(ex)[:80]})
        elif self.path.startswith("/api/voice/dialogs"):
            # 代理到 8803 语音桥接的对话记录；8803 不在线时返回空列表而非报错
            q = parse_qs(urlparse(self.path).query)
            lim = (q.get("limit", ["100"])[0] or "100")
            dev = (q.get("device_id", [""])[0] or "")
            upstream = ("http://127.0.0.1:8803/api/voice/dialogs?limit=%s" % lim)
            if dev:
                upstream += "&device_id=" + quote(dev)
            try:
                with urllib.request.urlopen(upstream, timeout=5) as r:
                    data = json.loads(r.read().decode("utf-8"))
                self._json(data)
            except Exception as ex:
                self._json({"ok": False, "count": 0, "dialogs": [],
                            "error": "voice bridge offline: %s" % str(ex)[:80]})
        elif self.path == "/api/cam/diag":
            self._json(cam_diag())
        elif self.path == "/api/server/info":
            # 板端据此动态获取电脑当前可连地址（同网段走局域网直连，跨网回落 ngrok）
            self._json(server_info())
        elif self.path.startswith("/api/frame/diag"):
            self._json(frame_diag())
        elif self.path.startswith("/api/video_feed"):
            self._serve_mjpeg()
        elif self.path.startswith("/api/frame/status"):
            self._handle_frame_status()
        elif self.path.startswith("/api/hmi/pending"):
            q = parse_qs(urlparse(self.path).query)
            dev = (q.get("device_id", [""])[0] or "").strip()
            if not dev:
                self._json({"error": "device_id required"}, 400)
                return
            self._json({"commands": pop_hmi_cmds(dev)})
        else:
            self._json({"error": "unknown path"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self):
        # 实时帧: 纯 JPEG 二进制(非 JSON), 单独处理避免被 JSON 解析拦截
        if self.path.startswith("/api/frame"):
            self._handle_frame()
            return
        # 语音提问: ear.py 上传原始 WAV 二进制, 代理到 8803(未穿透公网时经 8800 中转)
        if self.path.startswith("/api/voice/ask"):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            ctype = self.headers.get("Content-Type", "audio/wav")
            q = parse_qs(urlparse(self.path).query)
            dev = (q.get("device_id", ["room1"])[0] or "room1")
            upstream = ("http://127.0.0.1:8803/api/voice/ask?device_id=" + quote(dev))
            try:
                req = urllib.request.Request(upstream, data=raw, method="POST",
                                             headers={"Content-Type": ctype})
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read()
                self._send(200, body, "application/json")
            except Exception as ex:
                self._json({"ok": False, "error": "voice bridge offline: %s" % str(ex)[:100]},
                           502)
            return
        # 异步语音对话: ASR 秒回 + 服务端串行队列(板端可显示"AI思考中")
        if self.path.startswith("/api/voice/chat"):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            ctype = self.headers.get("Content-Type", "audio/wav")
            q = parse_qs(urlparse(self.path).query)
            dev = (q.get("device_id", ["room1"])[0] or "room1")
            upstream = ("http://127.0.0.1:8803/api/voice/chat?device_id=" + quote(dev))
            try:
                req = urllib.request.Request(upstream, data=raw, method="POST",
                                             headers={"Content-Type": ctype})
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read()
                self._send(200, body, "application/json")
            except Exception as ex:
                self._json({"ok": False, "error": "voice bridge offline: %s" % str(ex)[:100]},
                           502)
            return
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            self._json({"error": "bad json"}, 400)
            return

        if self.path == "/api/report":
            self._handle_report(data)
        elif self.path == "/api/demo/alert":
            self._handle_demo_alert(data)
        elif self.path == "/api/ack":
            self._handle_ack(data)
        elif self.path == "/api/hmi/write":
            self._handle_hmi_write(data)
        elif self.path == "/api/user/meta":
            self._handle_user_meta(data)
        elif self.path == "/api/cloud/ingest":
            payload = data.get("payload", data)
            self._json(save_cloud_data(
                payload,
                source=str(data.get("source") or "manual"),
                topic=str(data.get("topic") or ""),
                device_id=str(data.get("device_id") or ""),
                unit=str(data.get("unit") or ""),
            ))
        elif self.path == "/api/cloud/status":
            # 上行/下行服务可主动刷新状态（可选），这里保留为幂等 ping
            self._json({"ok": True, "cloud": get_cloud_status()})
        elif self.path == "/api/server_url":
            url = str(data.get("url") or "").strip()
            if url:
                SERVER_URL_STATE["url"] = url
                SERVER_URL_STATE["ts"] = int(time.time())
                SERVER_URL_STATE["source"] = str(data.get("source") or "oneclick")
                try:
                    with open(os.path.join(ROOT, "ngrok_url.txt"), "w") as fh:
                        fh.write(url + "\n")
                except Exception:
                    pass
            self._json({"ok": True, "server_url": SERVER_URL_STATE})
        else:
            self._json({"error": "unknown path"}, 404)

    # ---------- 实时视频帧：接收 / 推流 ----------
    def _handle_frame(self):
        """接收 CAM 主动推来的最新 JPEG 帧（raw binary, ?device=...）。

        ★ 空帧 / 非 JPEG 一律回 400 并记录原因：以前一律回 200，
          板端 POST 失败(空 body)时服务端毫无痕迹，排查只能靠猜。
        """
        dev = (parse_qs(urlparse(self.path).query).get("device", ["cam-zql"])[0]
               or "cam-zql").strip()
        n = int(self.headers.get("Content-Length") or 0)
        jpeg = self.rfile.read(n) if n else b""
        st = FRAME_STAT.setdefault(dev, {"count": 0, "t0": time.time()})
        if not jpeg:
            st["last_error"] = "空帧(Content-Length=%d)" % n
            st["last_error_at"] = time.time()
            self._json({"ok": False, "error": st["last_error"]}, 400)
            return
        if jpeg[:2] != b"\xff\xd8":
            st["last_error"] = "非 JPEG 数据(头=%r, 共%d字节)" % (jpeg[:4], len(jpeg))
            st["last_error_at"] = time.time()
            self._json({"ok": False, "error": st["last_error"]}, 400)
            return
        if jpeg[-2:] != b"\xff\xd9":
            # 缺 EOI 标记: 浏览器可能不渲染, 自动补齐比直接拒绝友好
            jpeg = jpeg + b"\xff\xd9"
        FRAME_STORE[dev] = {"jpeg": jpeg, "ts": time.time()}
        FRAME_SEEN[dev] = time.time()
        st["count"] += 1
        st["last_at"] = time.time()
        st["last_bytes"] = len(jpeg)
        st["last_error"] = ""
        # 落盘最后一帧(原子替换): 服务重启后仍有画面兜底
        try:
            fp = _frame_cache_path(dev)
            tmp = fp + ".tmp"
            with open(tmp, "wb") as f:
                f.write(jpeg)
            os.replace(tmp, fp)
        except Exception:
            pass
        self._json({"ok": True, "bytes": len(jpeg), "count": st["count"]})

    def _serve_mjpeg(self):
        """MJPEG 实时流：浏览器 <img src='/api/video_feed?device=cam-zql'> 持续拉取。"""
        dev = (parse_qs(urlparse(self.path).query).get("device", ["cam-zql"])[0]
               or "cam-zql").strip()
        self.send_response(200)
        self.send_header("Content-Type",
                         "multipart/x-mixed-replace; boundary=FRAME")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        try:
            last_ts = 0
            # 心跳空帧：即便没有新帧, 每隔约1s重发一次缓存帧, 让浏览器 <img> 始终有画面,
            # 避免"长时间无新帧 -> 图片组件停渲染 / 显示空白"。带宽代价极小(仅重发同一张)。
            KEEPALIVE_SEC = 1.0
            last_sent = 0.0
            while True:
                store = FRAME_STORE.get(dev)
                now = time.time()
                has_new = store and store.get("jpeg") and store.get("ts") != last_ts
                keepalive = (store and store.get("jpeg") and
                             (now - last_sent) >= KEEPALIVE_SEC)
                if has_new or keepalive:
                    if has_new:
                        last_ts = store["ts"]
                    jpeg = store["jpeg"]
                    try:
                        self.wfile.write(b"--FRAME\r\n")
                        self.wfile.write(b"Content-Type: image/jpeg\r\n")
                        self.wfile.write(("Content-Length: %d\r\n\r\n" % len(jpeg)).encode("utf-8"))
                        self.wfile.write(jpeg)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                        last_sent = now
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        break
                else:
                    # 完全无帧(连缓存都没有): 保持连接等待浏览器侧首帧
                    time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _handle_frame_status(self):
        """各设备的实时帧状态: 最后帧距今秒数 / 估算帧率 / 帧大小。"""
        now = time.time()
        out = {}
        for dev, last in list(FRAME_SEEN.items()):
            st = FRAME_STAT.get(dev, {})
            cnt = st.get("count", 0)
            t0 = st.get("t0", 0)
            fps = round(cnt / (now - t0), 1) if t0 and now > t0 else 0.0
            jpeg = FRAME_STORE.get(dev, {}).get("jpeg", b"")
            out[dev] = {
                "age": round(now - last, 2),
                "fps": fps,
                "bytes": len(jpeg),
                "count": cnt,
                "ts": last,
            }
        self._json({"now": now, "frames": out})

    def _handle_user_meta(self, data):
        """改用户显示名 / 备注： {"unit":"322室 zql","name":"张奶奶","note":"3楼东侧"}"""
        uid = str(data.get("unit") or data.get("user_id") or "").strip()
        if not uid:
            self._json({"error": "unit required"}, 400)
            return
        upsert_user(uid, name=data.get("name"), note=data.get("note"))
        self._json({"ok": True, "user": get_user_detail(uid)["user"]})

    def _handle_hmi_write(self, data):
        """PC / 云平台下发写屏指令，排队等 MaixCAM 来取。

        支持三种写法：
          {"device_id":"cam-zql","addr":"0x100A","value":26}
          {"device_id":"cam-zql","values":[[4170,26],[4169,8]]}
          {"device_id":"cam-zql","temp":26.6,"smoke":8}   # 便捷：自动映射到 0x100A/0x1009
        """
        device_id = str(data.get("device_id", "")).strip()
        if not device_id:
            self._json({"error": "device_id required"}, 400)
            return
        cmds = []
        if "values" in data:
            try:
                cmds = [(int(a), int(v)) for a, v in data["values"]]
            except Exception:
                self._json({"error": "bad values"}, 400)
                return
        else:
            if "addr" in data and "value" in data:
                try:
                    a = data["addr"]
                    cmds = [(int(a, 0) if isinstance(a, str) else int(a),
                             int(data["value"]))]
                except Exception:
                    self._json({"error": "bad addr/value"}, 400)
                    return
            # 便捷字段：温度 -> 0x100A，烟雾 -> 0x1009（与 dgus.py 地址表一致）
            for key, addr in (("temp", 0x100A), ("smoke", 0x1009)):
                if data.get(key) is not None:
                    try:
                        cmds.append((addr, max(0, min(100, int(round(float(data[key])))))))
                    except (TypeError, ValueError):
                        pass
        if not cmds:
            self._json({"error": "no command"}, 400)
            return
        for a, v in cmds:
            push_hmi_cmd(device_id, a, v)
        self._json({"ok": True, "queued": len(cmds), "device_id": device_id})

    def _handle_report(self, data):
        try:
            data = json.loads(data.decode("utf-8")) if isinstance(data, (bytes, bytearray)) else data
        except Exception:
            self._json({"error": "bad json"}, 400)
            return
        result = apply_report(data, src_ip=self.client_address[0])
        if not result.get("ok"):
            self._json(result, 400)
            return
        self._json(result)

    def _handle_demo_alert(self, data):
        """演示触发器：模拟一次温/烟传感器告警。

        ★ 走的是与真实上报**完全相同**的判定路径(apply_report)，所以
          事件落库 → 大屏告警 → 语音桥接 → CAM 播报 全链路都会被真实触发，
          不是"假演"，而是把 MQTT 那条链路用本机注入的方式跑一遍。
        用法: POST /api/demo/alert {"kind":"smoke","value":520}
              POST /api/demo/alert {"kind":"temp","value":27.5}
        """
        kind = str(data.get("kind") or "temp").strip().lower()
        if kind not in ("temp", "smoke"):
            self._json({"error": "kind 仅支持 temp / smoke", "ok": False}, 400)
            return
        try:
            value = float(data.get("value"))
        except Exception:
            value = 27.5 if kind == "temp" else 520.0
        dev = str(data.get("device_id") or "").strip() or _sensor_device_for_unit(
            str(data.get("unit") or "322室 zql"))
        unit = str(data.get("unit") or "322室 zql")
        # ★ 只让被点的那类踩线，另一类给正常值，避免"点烟雾却同时报温度"
        #   正常值取 18℃ / 100，均低于 warn 阈值（temp 22℃ / smoke 260），不会踩线
        extra = {"temp": 18.0, "smoke": 100, "source": "demo"}
        if kind == "temp":
            extra["temp"] = round(value, 1)
        else:
            extra["smoke"] = int(value)
        payload = {"device_id": dev, "unit": unit, "type": "heartbeat", "extra": extra}
        result = apply_report(payload)
        result["demo"] = {"kind": kind, "value": value, "device_id": dev}
        self._json(result)

    def _handle_ack(self, data):
        eid = data.get("event_id")
        with _lock:
            c = db()
            if eid == "all":
                c.execute("UPDATE events SET acked=1 WHERE acked=0")
            else:
                c.execute("UPDATE events SET acked=1 WHERE id=?", (eid,))
            c.commit()
            c.close()
        self._json({"ok": True})


def lan_ip():
    """探测本机局域网 IP，方便贴在浏览器里"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def all_local_ips():
    """本机全部 IPv4（多网卡/虚拟网卡都算上），板端据此挑可达地址。"""
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    lan = lan_ip()
    if lan and lan not in ips:
        ips.insert(0, lan)
    return ips


def server_info():
    """本服务端自述信息：板端用它动态获取「电脑当前可连的地址」。

    背景：电脑 IP 会随 WiFi/热点变化，板端里硬编码的候选 IP 全部过期时，
    断线自愈就找不到可切回的地址。板端启动自检 / 推流失败重试时拉这个接口，
    拿到电脑此刻的所有 IPv4 逐个探测，就能自动切到真正能通的那条链路
    （同网段走局域网直连，跨网再回落 ngrok 公网地址）。
    """
    return {
        "port": PORT,
        "lan_ip": lan_ip(),
        "all_ips": all_local_ips(),
        "listen": "0.0.0.0",
        "ngrok": SERVER_URL_STATE.get("url", ""),
        "ts": time.time(),
    }


# ---------- 虚拟用户（常驻在线的演示房间，不依赖真实硬件） ----------
# 需要关闭演示: 把列表清空即可。真实 CAM 上报不受影响。
# 2026-11-05: 真实硬件已上线，关闭虚拟用户避免假数据覆盖真实传感器值。
VIRTUAL_USERS = []


def virtual_user_loop():
    """虚拟用户心跳线程：每 5 秒自报一次，让 322室 zql 在大屏上永远在线。"""
    t0 = time.time()
    while True:
        try:
            for v in VIRTUAL_USERS:
                # 演示档：固定 25.0℃ / 400，正好踩在当前报警线上，
                # 启用虚拟用户即可稳定演示告警联动（VIRTUAL_USERS 默认为空）。
                temp = 25.0
                extra = json.dumps({
                    "persons": v["persons"],
                    "temp": round(temp, 1),
                    "smoke": 400,
                    "state": v["state"],
                    "alert_type": v["alert_type"],
                    "sleep_hm": "00:00",
                    "fall": 0,
                }, ensure_ascii=False)
                upsert_device(v["device_id"], v["unit"], v["kind"], extra)
        except Exception as e:
            sys.stderr.write("[virtual-user] %s\n" % e)
        time.sleep(5)


if __name__ == "__main__":
    init_db()
    # 启动自检：DB 若处于"只读锁"状态（Defender/同步客户端间歇性持有），
    # 当场修复，避免后面所有上报/事件静默失败。
    if not _db_healthy():
        ok, why = repair_db()
        print("  数据库自检: %s" % why)
        if not ok:
            print("  ⚠️ 数据库仍不可写，请关闭占用程序后重启本服务")
    else:
        print("  数据库自检: 可写 OK")
    if VIRTUAL_USERS:
        threading.Thread(target=virtual_user_loop, daemon=True).start()
        print("  虚拟用户:   %s (常驻在线演示, 关闭请清空 VIRTUAL_USERS)" %
              ", ".join(v["unit"] for v in VIRTUAL_USERS))
    addr = ("0.0.0.0", PORT)
    httpd = ThreadingHTTPServer(addr, Handler)
    print("=" * 56)
    print("  老年社区统一管理服务端 已启动")
    print("  本机访问:   http://127.0.0.1:%d/" % PORT)
    print("  局域网访问: http://%s:%d/   （MaixCAM 填这个地址上报）" % (lan_ip(), PORT))
    print("  模拟演示:   另开终端运行  python simulate_demo.py")
    print("=" * 56)
    httpd.serve_forever()
