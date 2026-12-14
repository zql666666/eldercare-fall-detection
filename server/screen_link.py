#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
screen_link.py —— 服务端联动模块（独立端口，默认 8802）
==============================================================================

职责（对应需求）：
  1) CAM 上报跌倒警报到主服务端时 -> 把迪文屏的 type 变量写为 1，
     **一次报警事件只写一次**（装填/击发模型 + 事件 ID 去重 + 冷却期）。
  2) 服务端**持续**把当前时间下发到屏的 RTC 变量区（默认 5 秒一次）。
  2.5) 服务端**每 5 秒主动读取一次**迪文云全部 5 个数据点（与写操作对称）：
      MQTT /rx/.../json 发 READ 命令 + DGUS 0x83 读帧，同时订阅 /tx 收应答；
      另外每 >=120 秒补一次官方 pushCommand jsonCommand READ（云端限频 120s/台）。
  3) 提供 /api/monitor/snapshot 聚合接口 + 一个网页版监控小窗口、
     桌面置顶小窗口，并在 8800 管理大屏上显示自动读取值与跌倒告警。

为什么不改 8800 的 community_server.py：
  主服务正在跑演示，直接改它要重启、有风险。本模块只读它的 /api/events、
  /api/state、/api/cloud/status，写屏走独立的 MQTT 下行通道，完全解耦。

下发通道（screen_link_config.json -> transport.mode）：
  mqtt_rx       : 经迪文云下行 topic /dw/1/rx/.../dgus 与 /json 发到屏（默认）
  push_command  : 调用迪文云 pushCommand 命令接口下发 0x82 帧
  dry           : 只记录不发送（离线验证逻辑用，不产生任何网络写）
  另外 alsoLocalQueue=true 时，把同一批指令压进主服务端 /api/hmi/write
  队列供 MaixCAM 串口写屏（与云下行二选一，避免双写同一地址）。

数据真实性说明：
  本模块如实区分「链路连通」与「有真实设备数据」。快照里的 online /
  msgs / device_count 直接来自主服务端，绝不伪造。屏没上线时，写屏指令
  仍会发出（云会接受但无设备接收），监控窗口会明确显示「设备离线」。

启动：  D:/python.exe screen_link.py
接口：  http://127.0.0.1:8802/api/monitor/snapshot
"""
import os
import sys
import json
import time
import threading
import subprocess
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "screen_link_config.json")
PUBLISH_JS = os.path.join(ROOT, "screen_publish.js")
READ_JS = os.path.join(ROOT, "screen_read.js")
LOG_PATH = os.path.join(ROOT, "screen_link.log")
STATE_PATH = os.path.join(ROOT, "screen_link_state.json")


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def http_get(url, timeout=3):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def http_post(url, obj, timeout=4):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw[:400]}


def ts_str(ts=None):
    return datetime.fromtimestamp(ts if ts else time.time()).strftime("%H:%M:%S")


# --------------------------------------------------------------------------- 全局状态
LOCK = threading.RLock()
LOGS = []                      # 环形事件日志，最多 80 条
MAX_LOGS = 80
PAUSE = threading.Event()      # 链路自检期间暂停本模块下发
PROBE = {"running": False, "result": None, "started_ts": 0, "done_ts": 0}

S = {
    "started_at": time.time(),
    "main_ok": False,
    "main_last_poll": 0,
    "main_error": "",
    "cloud": {},
    "units": [],
    "recent_events": [],
    "metrics_def": [],
    "fall": {
        "armed": True,
        "fire_count": 0,
        "last_fire_ts": 0,
        "last_event_id": 0,
        "last_result": None,
        "last_frames": [],
        "last_detail": "等待跌倒警报",
        "last_big_screen_report": None,
        "last_rearm_ts": 0,
        "last_rearm_detail": "",
        "last_rearm_result": None,
        "last_rearm_frames": [],
    },
    "rtc": {
        "count": 0,
        "ok_count": 0,
        "fail_count": 0,
        "last_ts": 0,
        "last_values": {},
        "last_result": None,
        "last_frames": [],
    },
    "read": {
        "count": 0,
        "ok_count": 0,
        "fail_count": 0,
        "last_ts": 0,
        "last_duration_ms": 0,
        "last_result": None,
        "last_requests": [],
        "replies": 0,
        "last_values": {},      # 本轮 READ 应答解析出的点
        "values": {},           # 各点最近一次读到的值（跨轮保留）
        "last_value_ts": 0,
        "verdict": "尚未执行自动读取",
        "http": {
            "count": 0, "ok_count": 0, "last_ts": 0,
            "last_result": None, "last_code": None,
        },
    },
    "publish": {"total": 0, "ok": 0, "fail": 0},
    "initialised": False,
}


def log(level, msg):
    line = {"ts": time.time(), "time": ts_str(), "level": level, "msg": str(msg)}
    with LOCK:
        LOGS.append(line)
        if len(LOGS) > MAX_LOGS:
            del LOGS[:len(LOGS) - MAX_LOGS]
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s [%s] %s\n" % (line["time"], level, msg))
    except Exception:
        pass
    print("%s [%s] %s" % (line["time"], level, msg), flush=True)


# --------------------------------------------------------------------------- DGUS 组帧
def dgus_frame(addr, value):
    """DGUS 0x82 写变量帧：5A A5 05 82 + 2B 地址 + 2B 数据（十六进制字符串）。"""
    a = int(addr, 0) if isinstance(addr, str) else int(addr)
    v = max(0, min(65535, int(value)))
    return "5AA50582%04X%04X" % (a, v)


def rx_base(cfg):
    d = cfg["device"]
    return "/dw/1/rx/%s/%s/%s/%s/%s" % (
        d["venderId"], d["catid"], d["productId"], d["serial"], d["deviceId"])


def build_messages(points, cfg, note=""):
    """points: [{identifier, addr, value}] -> MQTT 下行报文列表。"""
    t = cfg["transport"]
    base = rx_base(cfg)
    frames = [(p.get("identifier", ""), dgus_frame(p["addr"], p["value"]))
              for p in points]
    cmd = "".join(f for _i, f in frames)

    msgs = []
    if t.get("sendDgusTopic", True):
        # /dgus 通道：整串 0x82 帧（ASCII 十六进制），一次可写多地址
        msgs.append({"topic": base + "/dgus", "payload": cmd})
    if t.get("sendJsonTopic", True):
        # /json 通道：按数据点标识符写，云端按产品定义映射到变量地址。
        # skipJson 的点（屏本地显示寄存器如 0x1000/0x1001/0x0084）只走 /dgus 帧，
        # 避免出现云端未登记的 identifier 导致整条 json 命令被拒。
        json_points = [p for p in points if not p.get("skipJson")]
        obj = {p["identifier"]: int(p["value"]) for p in json_points}
        obj["__command_type"] = "WRITE"
        obj["__time"] = int(time.time())
        msgs.append({"topic": base + "/json",
                     "payload": json.dumps(obj, ensure_ascii=False, separators=(",", ":"))})
    return msgs, cmd, frames


def publish_messages(msgs, cfg):
    """调用 Node MQTT 发射器；返回 {ok, ...}。dry 模式不联网。"""
    mode = cfg["transport"]["mode"]
    if mode == "dry":
        return {"ok": True, "sent": 0, "dry": True, "note": "dry 模式：未实际发送"}
    if mode == "push_command":
        return publish_push_command(msgs, cfg)
    try:
        p = subprocess.run(
            ["node", PUBLISH_JS, "--messages", json.dumps(msgs, ensure_ascii=False),
             "--timeout", str(cfg["transport"].get("timeoutSec", 8))],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=cfg["transport"].get("timeoutSec", 8) + 6, cwd=ROOT)
        out = [l for l in (p.stdout or "").splitlines() if l.strip()]
        if out:
            return json.loads(out[-1])
        return {"ok": False, "error": "无输出: " + (p.stderr or "")[:200]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "MQTT 发射器超时"}
    except Exception as e:
        return {"ok": False, "error": "发射器异常: %s" % e}


def publish_push_command(msgs, cfg):
    """备用通道：迪文云 pushCommand 命令接口（0x82 帧放 command 字段）。"""
    try:
        live = json.load(open(os.path.join(ROOT, "dwin_cloud_live.json"), encoding="utf-8"))
        api = live["api"]
        cmd = msgs[0]["payload"] if msgs else ""
        body = {
            "token": api["commandToken"],
            "deviceNo": live["product"]["deviceSerial"],
            "command": cmd,
            "type": 1,
        }
        r = http_post(api["commandApi"], body, timeout=cfg["transport"].get("timeoutSec", 8))
        ok = str(r.get("code", "")) in ("0", "200", "10000", "")
        return {"ok": ok, "sent": 1 if ok else 0, "resp": str(r)[:300]}
    except Exception as e:
        return {"ok": False, "error": "pushCommand 失败: %s" % e}


def local_queue(points, cfg):
    """可选：把指令压进 8800 的 /api/hmi/write 队列，供 MaixCAM 串口写屏。"""
    try:
        values = [[int(p["addr"], 0) if isinstance(p["addr"], str) else int(p["addr"]),
                   int(p["value"])] for p in points]
        return http_post(cfg["mainServer"] + "/api/hmi/write",
                         {"device_id": cfg["transport"].get("camDeviceId", "cam-zql"),
                          "values": values})
    except Exception as e:
        return {"ok": False, "error": str(e)}


def dispatch(points, cfg, tag):
    """统一下发入口：构建报文 -> 发送 -> 记账。返回 (result, frames_hex, cmd)。"""
    msgs, cmd, frames = build_messages(points, cfg)
    res = publish_messages(msgs, cfg)
    with LOCK:
        S["publish"]["total"] += 1
        S["publish"]["ok" if res.get("ok") else "fail"] += 1
    if cfg["transport"].get("alsoLocalQueue"):
        q = local_queue(points, cfg)
        res["localQueue"] = q
    log("OK" if res.get("ok") else "ERR",
        "%s 下发 %d 点 | 帧 %s | %s" % (tag, len(points), cmd[:80],
                                     json.dumps(res, ensure_ascii=False)[:220]))
    return res, [f for _i, f in frames], cmd


# --------------------------------------------------------------------------- 跌倒联动
def trigger_fall(source="events", event_id=0, detail=""):
    """一次报警只写一次 type=1。返回 (fired, reason)。"""
    cfg = load_config()
    tcfg = cfg["type"]
    now = time.time()
    with LOCK:
        f = S["fall"]
        if not f["armed"]:
            return False, "已击发过（一次性保护），等待复位"
        if tcfg.get("minIntervalSec", 0) and f["last_fire_ts"] and \
                now - f["last_fire_ts"] < tcfg["minIntervalSec"]:
            return False, "冷却期内，忽略"
        # 先落锁再联网，保证并发上报也只写一次
        f["armed"] = False
        f["fire_count"] += 1
        f["last_fire_ts"] = now
        f["last_event_id"] = event_id or f["last_event_id"]
        f["last_detail"] = detail or "CAM 跌倒警报"

    points = [{"identifier": tcfg["identifier"], "addr": tcfg["addr"],
               "value": tcfg["valueOnFall"]}]
    for extra in tcfg.get("alsoWrite", []):
        points.append({"identifier": extra["identifier"], "addr": extra["addr"],
                       "value": extra["value"],
                       "skipJson": extra.get("skipJson", False)})
    res, frames, _cmd = dispatch(points, cfg, "跌倒联动 type=1")
    with LOCK:
        S["fall"]["last_result"] = res
        S["fall"]["last_frames"] = frames
    # 手动/模拟触发时，补一条 fall 事件给 8800，让管理大屏的警示条/事件报表
    # 立刻出现紧急告警。真实 CAM 跌倒在 8800 已有事件，这里不重复发。
    if not event_id:
        rep = notify_main_fall(cfg, detail or "模拟跌倒上报")
        with LOCK:
            S["fall"]["last_big_screen_report"] = rep
    log("ALERT", "跌倒警报触发 -> 屏 type 写 1（本次事件唯一一次）| 来源=%s 事件ID=%s | 大屏告警已同步"
        % (source, event_id or "手动"))
    return True, "已下发"


def write_type(value, source="大屏调试按钮", detail=""):
    """调试用：直接把迪文屏 type 写成指定值（2=烟雾警报 / 3=温度警报）。

    与跌倒联动的区别：这里不碰 fall 的装填位/事件ID去重逻辑，纯粹是"手动写一次屏"，
    便于现场演示烟雾/高温报警的迪文屏显示。写入内容：
      · type 0x2800 = value
      · alert_type 0x1001 = value（屏报警页类型：2=烟雾 / 3=高温）
      · status 0x1000 = 2（报警态）
      · page 0x0084 = 1（切到报警页）
    复位仍走现有 rearm()，会把上述地址全部归零。
    返回 (ok, info)。
    """
    if value not in (2, 3):
        return False, "type 仅支持 2(烟雾)/3(温度)，收到 %r" % value
    cfg = load_config()
    tcfg = cfg["type"]
    # 基础点：type 寄存器
    points = [{"identifier": "type", "addr": tcfg["addr"], "value": value}]
    # 报警页联动点：alert_type 跟随 value，其余(状态/页面)沿用跌倒配置里的地址
    for extra in tcfg.get("alsoWrite", []):
        ident = extra["identifier"]
        val = value if ident == "alert_type" else extra["value"]
        points.append({"identifier": ident, "addr": extra["addr"],
                       "value": val, "skipJson": extra.get("skipJson", False)})
    label = "烟雾" if value == 2 else "温度"
    try:
        res, frames, _cmd = dispatch(points, cfg, "调试写 type=%d(%s警报)" % (value, label))
    except Exception as e:
        log("ERR", "调试写 type=%d 失败: %s" % (value, e))
        return False, "下发异常: %s" % str(e)[:180]
    log("ALERT", "调试按钮 -> 屏 type 写 %d（%s警报）| 来源=%s | %s"
        % (value, label, source, detail or ""))
    return True, {"ok": bool(res.get("ok")), "type": value, "label": label,
                  "points": len(points), "result": res, "frames": frames}


def notify_main_fall(cfg, detail=""):
    """向 8800 /api/report 补一条 fall 事件（仅手动/模拟触发时调用）。"""
    fe = cfg.get("fallEventToMain", {})
    if not fe.get("enabled", True):
        return {"ok": False, "skipped": True, "note": "配置未启用大屏事件同步"}
    try:
        return http_post(cfg["mainServer"] + "/api/report", {
            "device_id": fe.get("deviceId", "screen-link-sim"),
            "unit": fe.get("unit", "322室 zql"),
            "type": "fall",
            "value": 1,
            # 关键：标记模拟，主服务端会跳过设备心跳，避免把 cam-zql
            # 伪造成「在线」从而误导 CAM 连接状态的判断。
            "simulated": True,
            "detail": detail or "联调模拟跌倒（非 CAM 真实上报）",
            "extra": {"source": "screen_link_fall", "fall": 1,
                      "state": 2, "alert_type": 1},
        })
    except Exception as e:
        return {"ok": False, "error": str(e)[:180]}


def rearm(reason="手动复位"):
    """复位装填位，并同步把屏上 type 写回 0（连同报警页/状态归零）。

    大屏/小窗点「复位联动」、主服务端 /api/ack 确认报警、自动复位都走这里，
    保证屏不会一直停在报警页：type=0 / alert_type=0 / status=0 / page=0。
    返回 dict，含本次写屏的结果与帧，便于小窗和大屏展示。
    """
    cfg = load_config()
    tcfg = cfg["type"]
    val = tcfg.get("valueOnRearm", 0)
    screen = {"written": False, "value": val}
    if tcfg.get("writeOnRearm", True):
        points = [{"identifier": tcfg["identifier"], "addr": tcfg["addr"],
                   "value": val}]
        for extra in tcfg.get("alsoWriteOnRearm", []):
            points.append({"identifier": extra["identifier"], "addr": extra["addr"],
                           "value": extra["value"],
                           "skipJson": extra.get("skipJson", False)})
        try:
            res, frames, _cmd = dispatch(points, cfg, "复位联动 type=%s" % val)
            screen = {"written": True, "value": val, "points": len(points),
                      "ok": bool(res.get("ok")), "result": res, "frames": frames}
        except Exception as e:
            screen = {"written": True, "value": val, "points": len(points),
                      "ok": False, "error": str(e)[:180], "frames": []}
            log("ERR", "复位联动写屏失败：%s" % e)
    with LOCK:
        S["fall"]["armed"] = True
        S["fall"]["last_rearm_ts"] = time.time()
        S["fall"]["last_rearm_detail"] = reason
        S["fall"]["last_rearm_result"] = screen
        S["fall"]["last_rearm_frames"] = screen.get("frames", [])
    log("INFO", "跌倒联动已复位（%s）| 屏 type 写 %s | %s | 可再次触发"
        % (reason, val,
           ("已下发 %d 点" % screen.get("points", 0)) if screen.get("written")
           else "未写屏"))
    return {"ok": True, "armed": True, "value": val, "screen": screen}


def maybe_auto_rearm(cfg):
    """击发满 autoRearmSec 秒后自动复位（等价于自动点一次「复位联动」）。

    配置热加载：改 screen_link_config.json 的 type.autoRearmSec 即可，无需重启。
    由 event_poll_loop 的 finally 每轮调用，因此主服务端 /api/events 异常时
    也能按时复位，不会把迪文屏永久留在报警页。设 0 表示关闭自动复位。
    """
    sec = cfg["type"].get("autoRearmSec", 0)
    if not sec:
        return
    with LOCK:
        f = S["fall"]
        if f["armed"] or not f["last_fire_ts"]:
            return
        fire_ts = f["last_fire_ts"]      # 锁内取快照，避免与 trigger_fall 竞态
    if time.time() - fire_ts >= sec:
        rearm("自动复位 %ds" % sec)


def event_poll_loop():
    """轮询主服务端事件流，识别新的跌倒事件。"""
    cfg = load_config()
    url = cfg["mainServer"] + "/api/events?limit=50"
    while True:
        try:
            cfg = load_config()
            data = http_get(cfg["mainServer"] + "/api/events?limit=50", timeout=3)
            evs = data.get("events") or []
            with LOCK:
                S["main_ok"] = True
                S["main_error"] = ""
                S["main_last_poll"] = time.time()
                S["recent_events"] = evs[:12]
                # 启动基线：不把历史警报当成新事件
                if not S["initialised"]:
                    S["fall"]["last_event_id"] = max(
                        [int(e.get("id", 0)) for e in evs] or [0])
                    S["initialised"] = True
                    log("INFO", "事件流已接入，基线事件 ID=%d（历史事件不触发）"
                        % S["fall"]["last_event_id"])
                last_id = S["fall"]["last_event_id"]

            new_falls = [e for e in evs
                         if str(e.get("kind")) == "fall" and int(e.get("id", 0)) > last_id]
            for e in sorted(new_falls, key=lambda x: int(x.get("id", 0))):
                trigger_fall(source="8800 /api/events", event_id=int(e.get("id", 0)),
                             detail=e.get("detail") or "检测到跌倒")

            # 复位策略 1：报警被确认（acked=1）后立刻装填
            if cfg["type"].get("rearmOnAck", True):
                with LOCK:
                    armed = S["fall"]["armed"]
                    fire_ts = S["fall"]["last_fire_ts"]
                if not armed:
                    acked = [e for e in evs if str(e.get("kind")) == "fall"
                             and int(e.get("acked", 0)) == 1
                             and float(e.get("ts", 0)) > fire_ts + 1]
                    if acked:
                        rearm("主服务端报警已确认")

            max_id = max([int(e.get("id", 0)) for e in evs] or [last_id])
            with LOCK:
                if max_id > S["fall"]["last_event_id"]:
                    S["fall"]["last_event_id"] = max_id
        except Exception as e:
            with LOCK:
                S["main_ok"] = False
                S["main_error"] = str(e)[:180]
        finally:
            # 复位策略 2：击发满 30 秒自动复位。放在 finally 是为了不依赖
            # /api/events 是否可用——主服务端异常时也必须把屏按时归零。
            try:
                maybe_auto_rearm(cfg)
            except Exception as e:
                log("ERR", "自动复位检查异常：%s" % e)
        time.sleep(cfg["poll"].get("eventsSec", 1))


# --------------------------------------------------------------------------- 时间下发
def rtc_points(cfg):
    now = datetime.now()
    # 小时/分钟拆为"十位/个位"两个变量；年传完整 4 位（如 2026，2026-11-14 起不再 %100）。
    vals = {
        "hour1": now.hour // 10,
        "hour2": now.hour % 10,
        "minute1": now.minute // 10,
        "minute2": now.minute % 10,
        "year": now.year,          # 完整 4 位
        "month": now.month,
        "day": now.day,
    }
    out = []
    for p in cfg["rtc"]["points"]:
        v = vals.get(p["identifier"])
        if v is None:
            continue
        out.append({"identifier": p["identifier"], "addr": p["addr"], "value": v})
    return out, vals


def send_rtc_once(tag="时间同步"):
    cfg = load_config()
    points, vals = rtc_points(cfg)
    res, frames, _cmd = dispatch(points, cfg, tag)
    with LOCK:
        r = S["rtc"]
        r["count"] += 1
        if res.get("ok"):
            r["ok_count"] = r.get("ok_count", 0) + 1
        else:
            r["fail_count"] = r.get("fail_count", 0) + 1
        r["last_ts"] = time.time()
        r["last_values"] = vals
        r["last_result"] = res
        r["last_frames"] = frames
    return res


def rtc_loop():
    while True:
        cfg = load_config()
        interval = max(1, int(cfg["rtc"].get("intervalSec", 5)))
        # 自检的静默窗口内暂停下发，其余时间持续下发（含启动即刻一次）
        if not PAUSE.is_set():
            try:
                send_rtc_once()
            except Exception as e:
                log("ERR", "时间下发异常: %s" % e)
        time.sleep(interval)


# --------------------------------------------------------------------------- 自动读取（与写入对称）
def read_points(cfg):
    return cfg.get("read", {}).get("points") or []


def parse_iso(s):
    """把 MQTT 桥接状态里的 ISO 时间串转成 epoch（Z 结尾按 UTC）。"""
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def bridge_values(cfg, since_ts=0):
    """合并 MQTT 桥接器已识别的 /tx 数据点（地址必须落在读取清单内）。"""
    try:
        with open(os.path.join(ROOT, "dwin_mqtt_state.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    addr_map = {}
    ident_set = set()
    for p in read_points(cfg):
        a = int(p["addr"], 0) if isinstance(p["addr"], str) else int(p["addr"])
        addr_map[a] = p["identifier"]
        ident_set.add(p["identifier"])
    out = {}
    for e in d.get("lastPayloads") or []:
        ts = parse_iso(e.get("at"))
        if ts is None or ts < since_ts:
            continue
        for it in e.get("items") or []:
            try:
                a = int(it.get("addr", 0))
                v = float(it.get("value"))
            except (TypeError, ValueError):
                continue
            ident = addr_map.get(a) or (it.get("ident") if it.get("ident") in ident_set else None)
            if not ident:
                continue
            prev = out.get(ident)
            if not prev or ts >= prev["_ts"]:
                out[ident] = {"value": v, "addr": a, "at": e.get("at"),
                              "topic": e.get("topic"), "source": "mqtt-bridge", "_ts": ts}
    for v in out.values():
        v.pop("_ts", None)
    return out


def read_http_once(cfg):
    """官方 pushCommand(type=jsonCommand) 主动读；云端限频 120 秒/台设备，故按间隔补发。
    请求体严格按官方文档：
      {"token":..., "timestamp":..., "type":"jsonCommand",
       "topic":"/dw/1/tx/{v}/{c}/{p}/{serial}/{deviceId}/cli",
       "command":{"__command_type":"READ","temperature":"", ...}}
    """
    rc = cfg.get("read", {})
    if not rc.get("httpJsonCommand"):
        return None
    with LOCK:
        h = S["read"]["http"]
        last = h["last_ts"]
    if time.time() - last < max(120, int(rc.get("httpIntervalSec", 130))):
        return None
    try:
        with open(os.path.join(ROOT, "dwin_cloud_live.json"), "r", encoding="utf-8") as f:
            api = json.load(f)["api"]
        d = cfg["device"]
        topic = "/dw/1/tx/%s/%s/%s/%s/%s/cli" % (
            d["venderId"], d["catid"], d["productId"], d["serial"], d["deviceId"])
        cmd = {"__command_type": "READ"}
        for p in read_points(cfg):
            cmd[p["identifier"]] = ""
        body = {"token": api["commandToken"], "timestamp": int(time.time()),
                "type": "jsonCommand", "topic": topic, "command": cmd}
        resp = http_post(api["commandApi"], body,
                         timeout=int(rc.get("httpTimeoutSec", 8)))
    except Exception as e:
        resp = {"code": -1, "message": str(e)[:180]}
    with LOCK:
        h = S["read"]["http"]
        h["count"] += 1
        h["last_ts"] = time.time()
        h["last_code"] = resp.get("code")
        h["last_result"] = str(resp)[:300]
        if str(resp.get("code")) == "0":
            h["ok_count"] += 1
    log("OK" if str(resp.get("code")) == "0" else "WARN",
        "官方 jsonCommand READ 补发 -> code=%s %s" %
        (resp.get("code"), str(resp.get("message") or "")[:80]))
    return resp


def read_once(tag="定时读取"):
    """执行一轮主动读取：MQTT READ + 0x83 读帧 -> 收 /tx 应答 -> 合并桥接数据。"""
    cfg = load_config()
    rc = cfg.get("read", {})
    if not rc.get("enabled", True):
        return {"ok": False, "skipped": True, "error": "自动读取已停用"}
    points = read_points(cfg)
    t0 = time.time()
    vals = {}
    res = {"ok": False, "error": "未执行"}
    if rc.get("mqttRx", True):
        payload = [{"identifier": p["identifier"], "addr": p["addr"]} for p in points]
        args = ["node", READ_JS,
                "--points", json.dumps(payload, ensure_ascii=False),
                "--wait", str(rc.get("waitSec", 2.5)),
                "--timeout", str(rc.get("timeoutSec", 10))]
        if rc.get("combined", True):
            # 一条 READ 报文带全部标识符，避免每轮 5 条 READ 把云端打限频
            args.append("--combined")
        if not rc.get("sendDgusRead", True):
            args.append("--no-dgus")
        try:
            p = subprocess.run(args, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=int(rc.get("timeoutSec", 10)) + 6, cwd=ROOT)
            lines = [l for l in (p.stdout or "").splitlines() if l.strip().startswith("{")]
            if lines:
                res = json.loads(lines[-1])
            else:
                res = {"ok": False, "error": "读屏探针无输出: " + (p.stderr or "")[:160]}
        except Exception as e:
            res = {"ok": False, "error": "读屏探针异常: %s" % e}
        vals.update(res.get("values") or {})
    if rc.get("alsoReadBridge", True):
        since = t0 - max(10.0, float(rc.get("intervalSec", 5)) * 2)
        for k, v in bridge_values(cfg, since).items():
            vals.setdefault(k, v)
    read_http_once(cfg)
    with LOCK:
        r = S["read"]
        r["count"] += 1
        if res.get("ok"):
            r["ok_count"] += 1
        else:
            r["fail_count"] += 1
        r["last_ts"] = time.time()
        r["last_duration_ms"] = int((time.time() - t0) * 1000)
        r["last_result"] = {k: res.get(k) for k in
                            ("ok", "sent", "received", "waitedMs", "error",
                             "note", "replyPoints", "subscribe")}
        r["last_requests"] = (res.get("requests") or [])[:8]
        r["last_values"] = vals
        r["replies"] = len(vals)
        if vals:
            r["values"].update(vals)
            r["last_value_ts"] = time.time()
            r["verdict"] = "本轮读到 %d/%d 点（云端 /tx 应答，%s）" % (
                len(vals), len(points), ts_str())
        else:
            r["verdict"] = ("已按 %ss 周期下发 READ（%d 条报文），本轮 0 点应答："
                            "屏未上线或云端无缓存，不伪造数值" %
                            (rc.get("intervalSec", 5), res.get("sent") or 0))
    log("READ", "%s | 下发 %s 条 | /tx 应答 %s 条 | 读到 %d/%d 点 | %dms | %s"
        % (tag, res.get("sent"), res.get("received"), len(vals), len(points),
           S["read"]["last_duration_ms"], S["read"]["verdict"]))
    return res


def read_loop():
    """每 intervalSec 秒主动读一次（自检静默窗口内暂停，避免污染停发判定）。"""
    while True:
        cfg = load_config()
        rc = cfg.get("read", {})
        interval = max(2, int(rc.get("intervalSec", 5)))
        t0 = time.time()
        if rc.get("enabled", True) and not PAUSE.is_set():
            try:
                read_once()
            except Exception as e:
                log("ERR", "自动读取异常: %s" % e)
        time.sleep(max(0.5, interval - (time.time() - t0)))


# --------------------------------------------------------------------------- 停发自检
def bridge_last_ts():
    """读取 MQTT 桥接状态文件里最近一条「已识别数据点」的时间戳（epoch）。"""
    try:
        with open(os.path.join(ROOT, "dwin_mqtt_state.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
        at = (d.get("lastPayloads") or [{}])[0].get("at")
        if not at:
            return None
        return datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def run_probe():
    """暂停本模块下发，观察云端是否仍有独立上报。

    迪文云会把 /rx 写操作回显到 /tx，导致 msgs/devices 看起来像「有真实设备」。
    只有在完全停发的静默窗口内仍出现新报文，才能证明存在独立数据源。
    """
    with LOCK:
        if PROBE["running"]:
            return False
        PROBE["running"] = True
        PROBE["result"] = None
        PROBE["started_ts"] = time.time()
    log("INFO", "链路自检开始：暂停本模块下发，等待云端回显排空…")
    PAUSE.set()
    result = {"confirmed": False, "verdict": "自检中断"}
    try:
        time.sleep(6)                       # 排在途回显
        before = bridge_last_ts()
        time.sleep(10)                      # 10 秒静默窗口
        after = bridge_last_ts()
        confirmed = after is not None and (before is None or after > before + 0.5)
        result = {
            "confirmed": confirmed,
            "quiet_sec": 10,
            "before": before,
            "after": after,
            "verdict": (
                "静默窗口内仍收到云端独立上报 → 存在真实设备数据源（屏在线）"
                if confirmed else
                "静默窗口内 0 条上报 → 平时看到的 tx 报文均为本模块下行写操作的云端回显，屏未上线"),
        }
        log("OK" if confirmed else "WARN", "链路自检完成：" + result["verdict"])
    except Exception as e:
        result = {"confirmed": False, "verdict": "自检异常: %s" % e}
        log("ERR", "链路自检异常: %s" % e)
    finally:
        PAUSE.clear()
        with LOCK:
            PROBE["running"] = False
            PROBE["result"] = result
            PROBE["done_ts"] = time.time()
    return True


# --------------------------------------------------------------------------- 快照轮询
def snapshot_poll_loop():
    while True:
        cfg = load_config()
        try:
            st = http_get(cfg["mainServer"] + "/api/state", timeout=3)
            with LOCK:
                S["units"] = st.get("units") or []
                S["metrics_def"] = st.get("metrics") or []
        except Exception:
            pass
        try:
            cl = http_get(cfg["mainServer"] + "/api/cloud/status", timeout=3)
            with LOCK:
                S["cloud"] = cl
        except Exception:
            pass
        time.sleep(cfg["poll"].get("snapshotSec", 1))


def build_snapshot():
    cfg = load_config()
    auto_rearm_sec = cfg["type"].get("autoRearmSec", 0)
    with LOCK:
        cloud = dict(S["cloud"])
        units = list(S["units"])
        dl = (cloud.get("downlink") or {})
        up = (cloud.get("uplink") or {})
        # ---- 真实设备判定（重要，别被假象骗了）----
        # 实测发现：迪文云会把本模块发到 /rx 的写操作「回显」到 /tx，
        # 于是 dwin_mqtt_state.json 的 msgs/devices 会凭空涨到几百条，
        # 看起来像有真实屏设备，其实全是自己的写帧。A/B 验证：
        #   开启下发 12s -> 66 条 tx 报文；停发 16s -> 0 条。
        # 因此 msgs / devices / 8800 的 unit.online 都不能作为屏在线证据，
        # 唯一可信判据是「停发自检」静默窗口内是否仍有独立上报。
        device_count = len(dl.get("devices") or [])
        msgs = int(dl.get("msgs") or 0)
        last_saved = (cloud.get("storage") or {}).get("last_ts")
        local_online = sum(1 for u in units if u.get("online"))
        last_pub_ok = bool((S["rtc"]["last_result"] or {}).get("ok"))
        probe = dict(PROBE)
        probe["result"] = dict(probe["result"]) if probe["result"] else None
        probe_fresh = bool(probe["result"]) and (time.time() - probe["done_ts"] < 600)
        real_data = bool(probe_fresh and probe["result"].get("confirmed"))
        snap = {
            "now": time.time(),
            "time": ts_str(),
            "service": {
                "name": "screen_link",
                "port": cfg["listenPort"],
                "uptime_sec": round(time.time() - S["started_at"]),
                "main_server": cfg["mainServer"],
                "main_ok": S["main_ok"],
                "main_error": S["main_error"],
                "main_last_poll": S["main_last_poll"],
                "mode": cfg["transport"]["mode"],
            },
            "cloud": {
                "broker": cloud.get("broker", ""),
                "connected": bool(dl.get("connected")),
                "subscribed": bool(dl.get("subscribed")),
                "topic": dl.get("topic", ""),
                "msgs": int(dl.get("msgs") or 0),
                "devices": dl.get("devices") or [],
                "device_count": device_count,
                "uplink_connected": bool(up.get("connected")),
                "uplink_published": int(up.get("published") or 0),
                "saved_points": (cloud.get("storage") or {}).get("saved_points", 0),
                "saved_last_ts": last_saved,
                "age_sec": dl.get("age_sec"),
                "local_online": local_online,
                "broker_reachable_now": last_pub_ok,
                "real_data": real_data,
                "verdict": (
                    (probe["result"]["verdict"] + "（自检 %s）" % ts_str(probe["done_ts"]))
                    if probe_fresh else
                    "Broker 可达、桥接已订阅；但 tx 报文包含本模块下行写操作的云端回显，"
                    "msgs/devices 不能作为屏在线证据。点『链路自检』停发 10 秒可给出确定结论。"),
            },
            "probe": {
                "running": probe["running"],
                "result": probe["result"],
                "fresh": probe_fresh,
                "done_ts": probe["done_ts"],
            },
            "cam": {
                "online": any(bool(d.get("online")) for u in units
                              for d in (u.get("devices") or [])
                              if d.get("kind") == "cam"),
                "devices": [d for u in units for d in (u.get("devices") or [])
                            if d.get("kind") == "cam"],
            },
            "units": [{
                "unit": u.get("unit"),
                "online": bool(u.get("online")),
                "last_seen": u.get("last_seen"),
                "temp": u.get("temp"), "humidity": u.get("humidity"),
                "smoke": u.get("smoke"), "illuminance": u.get("illuminance"),
                "human_detect": u.get("human_detect"),
                "persons": u.get("persons"), "state": u.get("state"),
                "alert_type": u.get("alert_type"), "fall_flag": u.get("fall_flag"),
            } for u in units],
            "metrics_def": list(S["metrics_def"]),
            "fall": dict(S["fall"]),
            "auto_rearm": {
                "enabled": auto_rearm_sec > 0,
                "sec": auto_rearm_sec,
                # 服务端算好剩余秒数，前端直接显示，不受客户端时钟偏差影响
                "remaining": (
                    max(0, int(auto_rearm_sec
                               - (time.time() - S["fall"]["last_fire_ts"]) + 0.999))
                    if (auto_rearm_sec and not S["fall"]["armed"]
                        and S["fall"]["last_fire_ts"]) else 0),
            },
            "rtc": dict(S["rtc"]),
            "read": dict(S["read"]),
            "publish": dict(S["publish"]),
            "recent_events": list(S["recent_events"]),
            "logs": list(LOGS[-14:]),
            "config": {
                "type_addr": cfg["type"]["addr"],
                "type_identifier": cfg["type"]["identifier"],
                "auto_rearm_sec": auto_rearm_sec,
                "rtc_interval_sec": cfg["rtc"]["intervalSec"],
                "rtc_addrs": [p["addr"] for p in cfg["rtc"]["points"]],
                "rx_base": rx_base(cfg),
                "read_enabled": cfg.get("read", {}).get("enabled", True),
                "read_interval_sec": cfg.get("read", {}).get("intervalSec", 5),
                "read_http_interval_sec": cfg.get("read", {}).get("httpIntervalSec", 130),
                "read_points": read_points(cfg),
            },
        }
    return snap


def save_state_periodically():
    while True:
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(build_snapshot(), f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        time.sleep(5)


# --------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj, ctype="application/json; charset=utf-8"):
        body = (obj if isinstance(obj, bytes)
                else json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 8800 管理大屏需要跨域读取 8802 的快照/触发接口
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_OPTIONS(self):
        # 跨域预检（8800 大屏 POST 到 8802 时浏览器先发 OPTIONS）
        self._send(204, b"")

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html", "/monitor"):
            try:
                with open(os.path.join(ROOT, "monitor.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception:
                self._send(404, {"error": "monitor.html 不存在"})
        elif p == "/api/monitor/snapshot":
            self._send(200, build_snapshot())
        elif p == "/health":
            self._send(200, {"ok": True, "ts": time.time()})
        elif p == "/api/link/config":
            cfg = load_config()
            self._send(200, cfg)
        else:
            self._send(404, {"error": "unknown path"})

    def do_POST(self):
        p = urlparse(self.path).path
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            data = {}
        if p == "/api/link/fall":
            fired, why = trigger_fall(source="手动/模拟接口",
                                      detail=data.get("detail") or "模拟跌倒上报")
            self._send(200, {"ok": True, "fired": fired, "reason": why,
                             "fall": build_snapshot()["fall"]})
        elif p == "/api/link/type":
            # 调试按钮：写屏 type=2(烟雾)/3(温度)。接受 type 或 value 字段。
            raw = data.get("type", data.get("value", 0))
            try:
                tv = int(raw)
            except Exception:
                tv = 0
            ok, info = write_type(tv, source="大屏调试按钮",
                                  detail=data.get("detail") or "")
            self._send(200, {"ok": ok, "info": info,
                             "fall": build_snapshot()["fall"]})
        elif p == "/api/link/rearm":
            res = rearm(data.get("reason") or "接口复位")
            self._send(200, dict(res, fall=build_snapshot()["fall"]))
        elif p == "/api/link/rtc/once":
            self._send(200, {"ok": True, "result": send_rtc_once("手动下发时间")})
        elif p == "/api/link/read/once":
            self._send(200, {"ok": True, "result": read_once("手动读取"),
                             "read": build_snapshot()["read"]})
        elif p == "/api/link/probe":
            with LOCK:
                busy = PROBE["running"]
            if busy:
                self._send(200, {"ok": True, "started": False,
                                 "note": "自检已在进行中，约 16 秒后出结果"})
            else:
                threading.Thread(target=run_probe, name="link-probe", daemon=True).start()
                self._send(200, {"ok": True, "started": True,
                                 "note": "已暂停本模块下发，静默观测 10 秒，约 16 秒后出结果"})
        else:
            self._send(404, {"error": "unknown path"})


def main():
    cfg = load_config()
    port = int(cfg["listenPort"])
    log("INFO", "=" * 62)
    log("INFO", "服务端联动模块启动 | 端口 %d | 主服务 %s | 下发模式 %s"
        % (port, cfg["mainServer"], cfg["transport"]["mode"]))
    log("INFO", "跌倒 type=%s @ %s（一次事件只写一次） | 时间下发每 %ss | 主动读取每 %ss"
        % (cfg["type"]["valueOnFall"], cfg["type"]["addr"],
           cfg["rtc"]["intervalSec"], cfg.get("read", {}).get("intervalSec", 5)))
    for name, fn in (("event-poll", event_poll_loop),
                     ("snapshot-poll", snapshot_poll_loop),
                     ("rtc-push", rtc_loop),
                     ("auto-read", read_loop),
                     ("state-saver", save_state_periodically)):
        threading.Thread(target=fn, name=name, daemon=True).start()
    try:
        # 绑定 0.0.0.0：管理大屏可能通过局域网 IP（如 http://10.68.96.110:8800/）
        # 打开，此时页面要跨域访问同机的 8802 联动服务，只监听回环会连不上。
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    except OSError as e:
        log("INFO", "端口 %d 已被占用（联动服务已在运行），本实例退出：%s" % (port, e))
        return
    log("INFO", "监控接口就绪: http://127.0.0.1:%d/api/monitor/snapshot" % port)
    log("INFO", "网页小窗口:   http://127.0.0.1:%d/" % port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("INFO", "已停止")


if __name__ == "__main__":
    main()
