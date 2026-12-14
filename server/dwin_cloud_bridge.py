#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dwin_cloud_bridge.py — 迪文云 <-> 社区服务器 适配器（云数据灌入 community_server）

职责：
  ① 云 -> 本地（核心，默认开启）
     在本地起一个 HTTP 回调服务。把迪文云产品 7078 的「回调地址」配成
     http://<公网IP>:<listen-port>/cloud/callback 后，云上设备变量一变化，
     平台会把数据 POST 到这里。本脚本解析后：
       - temp / smoke  -> POST /api/report 写进社区服务端（大屏/事件流可见）
       - 5 个数据点    -> 可选 POST /api/hmi/write 回写迪文屏变量（--mirror-screen 开启）
     这样就实现了「云上数据灌入 community_server.py」。

  ② 本地 -> 云（可选，--uplink 开启，默认关）
     周期性拉 /api/state，把本地的 temp/smoke/人体 等按 DWIN 云指令格式
     （pushCommand + DGUS 0x82 帧）推到云，让云仪表盘也能反映本地状态。
     默认关闭：避免和屏自身上云重复，也避免无谓刷接口。

数据点映射（迪文云网页实际配置，真值源 dwin_cloud_live.json，地址不连续）：
     0x2000  temperature   环境温度  (整数 ℃)
     0x2100  humidity      环境湿度  (整数 %RH)
     0x2300  human_detect  人体识别  (0=无人 1=有人)
     0x2450  smoke_num     烟雾数值  (数值本身，非 0/1 报警位)
     0x2700  illuminance   光照强度  (整数 lux)

只用标准库 + 一个本地端口；不依赖 pyserial、不碰串口（和 MaixCAM / dwin_bridge 完全并发）。

用法：
    # 起回调服务（默认），云一推数据就灌进本地 8800
    python dwin_cloud_bridge.py --server http://127.0.0.1:8800 \
        --unit "322室 zql" --target-device-id cam-zql --listen-port 8901

    # 模拟一次迪文云回调，验证解析+转发链路（不联网、不依赖真实云）
    python dwin_cloud_bridge.py --test-callback

    # 不开服务器，只看能否解析某种云回调格式（可多次喂不同样例）
    python dwin_cloud_bridge.py --selftest

    # 本地 -> 云上行（需先在云产品下添加设备号 --device-no，并确认网络可达）
    python dwin_cloud_bridge.py --uplink --device-no ELDER-001

说明：
  - 公网回调：迪文云只能回调公网地址。本机调试请用 --test-callback 模拟；
    真正对接时把本机 8901 端口经路由器/内网穿透暴露，并在云产品「第三方接口」
    里填回调地址 http://<公网IP>:8901/cloud/callback，ipWhiteList 也加上本机出口IP。
  - productToken 读自同目录 dwin_cloud_result.json，切勿外泄。
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "dwin_cloud_result.json")
LIVE_CFG_PATH = os.path.join(ROOT, "dwin_cloud_live.json")


def _load_live():
    try:
        with open(LIVE_CFG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


LIVE = _load_live()

# 数据点：以迪文云网页实际配置为准（地址不连续）
#   addr(int) -> (identifier, 中文名)      identifier -> (addr, 中文名, 本地字段名)
ADDR_MAP, IDENT_MAP = {}, {}
_FALLBACK_POINTS = [
    {"identifier": "temperature", "addr": "0x2000", "name": "环境温度", "key": "temp"},
    {"identifier": "humidity", "addr": "0x2100", "name": "环境湿度", "key": "humidity"},
    {"identifier": "human_detect", "addr": "0x2300", "name": "人体识别", "key": "human_detect"},
    {"identifier": "smoke_num", "addr": "0x2450", "name": "烟雾数值", "key": "smoke"},
    {"identifier": "illuminance", "addr": "0x2700", "name": "光照强度", "key": "illuminance"},
]
for p in (LIVE.get("points") or _FALLBACK_POINTS):
    try:
        a = int(p["addr"], 0) if isinstance(p["addr"], str) else int(p["addr"])
    except Exception:
        a = int(p.get("addrDec") or 0)
    ADDR_MAP[a] = (p["identifier"], p.get("name", p["identifier"]))
    IDENT_MAP[p["identifier"]] = (a, p.get("name", p["identifier"]), p.get("key", p["identifier"]))
# 旧名 / 旧地址兼容（历史报文）
_LEGACY = {
    4105: ("smoke_num", "烟雾数值", "smoke"),
    4106: ("temperature", "环境温度", "temp"),
    4107: ("illuminance", "光照强度", "illuminance"),
    4108: ("humidity", "环境湿度", "humidity"),
    4109: ("human_detect", "人体识别", "human_detect"),
}
for a, (ident, name, key) in _LEGACY.items():
    ADDR_MAP.setdefault(a, (ident, name))
    IDENT_MAP.setdefault(ident, (a, name, key))
_smoke_addr = next((a for a, (i, _n) in ADDR_MAP.items() if i == "smoke_num"), 0x2450)
IDENT_MAP.setdefault("smoke_alarm", (_smoke_addr, "烟雾数值", "smoke"))

# 上行(pushCommand)写屏地址规划：live = 云端真实地址（默认）
UPLINK_PLANS = {
    "live": {ident: addr for addr, (ident, _n) in ADDR_MAP.items() if addr >= 0x2000},
    "old": {"smoke_num": 0x1009, "temperature": 0x100A, "illuminance": 0x100B,
            "humidity": 0x100C, "human_detect": 0x100D},
    "new": {"temperature": 0x1010, "smoke_num": 0x1011, "illuminance": 0x1012,
            "humidity": 0x1013, "human_detect": 0x1014},
}

# 默认配置（被 dwin_cloud_live.json / dwin_cloud_result.json 覆盖）
CFG = {
    "productId": 7078,
    "productToken": "",
    "commandApi": "http://bridge.service.dwinhmi.com.cn/pushCommand",
    "deviceNo": "ELDER-001",
}

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def load_config():
    api = (LIVE.get("api") or {})
    prod = (LIVE.get("product") or {})
    if prod.get("productId"):
        CFG["productId"] = prod["productId"]
    if prod.get("deviceSerial"):
        CFG["deviceNo"] = prod["deviceSerial"]  # 真实设备序列号（pushCommand 需要），替代产品级 serial
    if api.get("commandToken"):
        CFG["productToken"] = api["commandToken"]
    if api.get("commandApi"):
        CFG["commandApi"] = api["commandApi"]
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        info = d.get("apiInfo", {})
        CFG.setdefault("productToken", "")
        if not CFG["productToken"] and info.get("productToken"):
            CFG["productToken"] = info["productToken"]
        if not api.get("commandApi") and info.get("commandApi"):
            CFG["commandApi"] = info["commandApi"]
        if not prod.get("productId") and d.get("productId"):
            CFG["productId"] = d["productId"]
    except Exception as e:
        print("[CFG] 未读到 dwin_cloud_result.json (%s)，仅用 live 配置" % e)
    print("[CFG] 产品 %s / serial %s / 命令接口 %s（配置源 dwin_cloud_live.json）"
          % (CFG["productId"], CFG["deviceNo"], CFG["commandApi"]))


# ---------------- 网络工具 ----------------
def http_post_json(url, payload, timeout=5):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with _opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def http_get_json(url, timeout=5):
    with _opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------------- 云回调数据解析 ----------------
def parse_cloud_payload(payload):
    """把迪文云回调 body 解析成 [(point_key, addr, value), ...]。

    迪文云回调格式官方未公开，这里兼容几种常见形态：
      A) {"data":[{"addr":4105,"value":0}, ...]}
      B) {"params":{ "smoke_alarm":0, "temperature":26, ... }}
      C) 顶层直接是标识符: {"smoke_alarm":0,"temperature":26}
    解析不到时返回空列表，并打印原始 body 便于适配。
    """
    items = []
    if not isinstance(payload, dict):
        return items

    raw = payload.get("data")
    if isinstance(raw, list):
        for e in raw:
            if not isinstance(e, dict):
                continue
            addr = e.get("addr", e.get("address", e.get("CM_offset")))
            ident = e.get("identifier") or e.get("name")
            val = e.get("value", e.get("val"))
            if val is None:
                continue
            if addr is not None:
                try:
                    a = int(addr, 0) if isinstance(addr, str) else int(addr)
                except (TypeError, ValueError):
                    a = None
                if a in ADDR_MAP:
                    items.append((ADDR_MAP[a][0], a, _to_int(val)))
                    continue
            canon = ident if ident in IDENT_MAP else {
                "smoke_alarm": "smoke_num", "smoke_value": "smoke_num",
            }.get(ident)
            if canon in IDENT_MAP:
                a = IDENT_MAP[canon][0]
                items.append((canon, a, _to_int(val)))
        if items:
            return items

    # 形态 B / C：按标识符从字典里取
    src = payload.get("params")
    if not isinstance(src, dict):
        src = payload
    for ident in IDENT_MAP:
        if ident in src:
            try:
                items.append((ident, IDENT_MAP[ident][0], _to_int(src[ident])))
            except (TypeError, ValueError):
                pass
    return items


def _to_int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return 0


# ---------------- 桥接主体 ----------------
class CloudBridge:
    def __init__(self, server, unit, target_device_id, mirror_screen=False,
                 uplink=False, uplink_interval=10.0, device_no=None,
                 addr_plan="live"):
        self.server = server.rstrip("/")
        self.unit = unit
        self.target_device_id = target_device_id
        self.mirror_screen = mirror_screen
        self.uplink = uplink
        self.uplink_interval = uplink_interval
        self.device_no = device_no or CFG.get("deviceNo") or "ELDER-001"
        self.addr_plan = UPLINK_PLANS.get(addr_plan, UPLINK_PLANS["live"])
        self._last_uplink = 0

    # ---- 云 -> 本地 ----
    def on_cloud_payload(self, payload):
        # ① 原始报文长期留存（逐点入库 + JSONL 留档），即使解析失败也留档
        dev_id = str(payload.get("deviceNo") or ("cloud-%s" % CFG["productId"]))
        try:
            r = http_post_json(self.server + "/api/cloud/ingest", {
                "source": "callback", "device_id": dev_id, "unit": self.unit,
                "payload": payload,
            })
            print("[SAVE] 云端报文已留存 %s 个数据点" % r.get("saved", 0))
        except Exception as e:
            print("[SAVE] 留存失败: %s" % e)

        items = parse_cloud_payload(payload)
        if not items:
            print("[CLOUD] 收到回调但未解析到已知数据点，原始: %s"
                  % json.dumps(payload, ensure_ascii=False)[:300])
            return 0

        metrics = {}
        for key, addr, val in items:
            name = ADDR_MAP[addr][1]
            print("[CLOUD] %s(0x%04X)=%s" % (name, addr, val))
            meta = IDENT_MAP.get(key)
            metrics[meta[2] if meta else key] = val
            self._forward(key, addr, val)
        # ② 一次性把 5 个点刷进设备实时状态（用户详情页逐项显示）
        self._report_all(metrics, dev_id)
        return len(items)

    def _forward(self, key, addr, val):
        # 可选：把 5 个量回写迪文屏变量空间（让屏和云一致）
        if self.mirror_screen:
            try:
                http_post_json(self.server + "/api/hmi/write", {
                    "device_id": self.target_device_id,
                    "addr": addr, "value": max(0, min(65535, val)),
                })
                print("[MIRROR] 写屏 0x%04X=%s" % (addr, val))
            except Exception as e:
                print("[MIRROR] 写屏失败: %s" % e)

    def _report_all(self, metrics, dev_id):
        try:
            http_post_json(self.server + "/api/report", {
                "device_id": dev_id, "unit": self.unit, "type": "heartbeat",
                "extra": {**metrics, "source": "dwin_cloud"},
            })
            print("[REPORT] 5 点心跳 -> /api/report : %s" % metrics)
        except Exception as e:
            print("[REPORT] 心跳上报失败: %s" % e)
        # 温度 / 烟雾按阈值触发事件（复用服务端 level_of 判定）
        for kind, key in (("temp", "temp"), ("smoke", "smoke")):
            if metrics.get(key) is not None:
                self._report(kind, metrics[key], dev_id)

    def _report(self, kind, val, dev_id=None):
        try:
            http_post_json(self.server + "/api/report", {
                "device_id": dev_id or ("cloud-%s" % CFG.get("productId")),
                "unit": self.unit,
                "type": kind,
                "value": val,
                "extra": {"source": "dwin_cloud"},
            })
            print("[REPORT] %s=%s -> /api/report" % (kind, val))
        except Exception as e:
            print("[REPORT] 上报失败: %s" % e)

    # ---- 云端 -> 屏（主动读，解决云上数据陈旧）----
    def request_read(self, ident):
        """主动向迪文云下发 READ 指令，令云端去屏端读取最新变量值。

        迪文云主动读格式（与用户提供的样例一致）：
            {"humidity": "", "__command_type": "READ"}
        通过 pushCommand 接口的 command 字段下发给云端，云端再透传给屏，
        屏应答后云上变量立即刷新，MQTT 下行即可拿到真实最新值。

        注意：该接口要求 token 具备「命令下发」权限。若云端返回
        code 10001『您没有权限访问』，说明当前 productToken 仅用于接收，
        需在迪文云控制台「产品管理→第三方接口→命令发送」处另行获取命令 token，
        并填入 dwin_cloud_live.json 的 api.commandToken（与 productToken 可能不同）。
        """
        if not CFG.get("productToken"):
            print("[READ] 缺少 productToken，跳过（检查 dwin_cloud_result.json）")
            return
        body = {
            "token": CFG["productToken"],
            "deviceNo": self.device_no,
            "productId": CFG["productId"],
            "type": 1,
            "command": json.dumps({ident: "", "__command_type": "READ"},
                                  ensure_ascii=False),
        }
        try:
            resp = http_post_json(CFG["commandApi"], body)
            print("[READ] 读取 %s -> %s : %s"
                  % (ident, CFG["commandApi"], resp))
        except Exception as e:
            print("[READ] 读取 %s 失败: %s" % (ident, e))

    def run_read_loop(self, interval=15.0):
        idents = ["temperature", "humidity", "human_detect",
                  "smoke_num", "illuminance"]
        while True:
            for ident in idents:
                try:
                    self.request_read(ident)
                except Exception as e:
                    print("[READ] %s: %s" % (ident, e))
                time.sleep(0.5)
            time.sleep(interval)

    # ---- 本地 -> 云（可选上行）----
    def uplink_once(self):
        if not CFG.get("productToken"):
            print("[UPLINK] 缺少 productToken，跳过（检查 dwin_cloud_result.json）")
            return
        try:
            st = http_get_json(self.server + "/api/state")
        except Exception as e:
            print("[UPLINK] 拉 /api/state 失败: %s" % e)
            return
        units = st.get("units", [])
        u = next((x for x in units if x.get("unit") == self.unit), None)
        if u is None and len(units) == 1:
            u = units[0]
            self.unit = u.get("unit") or self.unit
        if not u:
            return
        # 本地 5 个数值全都推：服务端 /api/state 现在会带 humidity/illuminance/
        # human_detect（来自迪文云 MQTT 下行或 MaixCAM 上报），不再只推 3 个点。
        data = []
        # 用真实 identifier（smoke_num 是数值，不是 0/1 报警位）
        src = {
            "temperature": u.get("temp"),
            "smoke_num": u.get("smoke"),
            "illuminance": u.get("illuminance"),
            "humidity": u.get("humidity"),
            "human_detect": u.get("human_detect"),
        }
        if src["human_detect"] is None:
            src["human_detect"] = 1 if (u.get("persons") or 0) > 0 else 0
        for ident, addr in self.addr_plan.items():
            val = src.get(ident)
            if val is None:
                continue
            data.append((ident, addr, _to_int(val)))
        if not data:
            return
        # 组装 DGUS 0x82 写帧（每变量一帧），作为 pushCommand 的 command 字段
        frames = []
        for _k, addr, val in data:
            val = max(0, min(65535, val))
            frames.append("5AA5 05 82 %04X %04X" % (addr, val))
        command = "".join(f.replace(" ", "") for f in frames)
        # 云端 pushCommand 接口（2026-11-05 实测）：
        #   · 鉴权字段名是 token（不是 productToken），type 必须落在合法枚举内（0 会报
        #     "type must be in the defined set of values"）。
        #   · 当前屏尚未配网、云上无在线设备，服务端仍回 code 10002「认证信息错误」，
        #     需等设备真实上线后用真实 deviceNo 复验。
        body = {
            "token": CFG["productToken"],
            "deviceNo": self.device_no,
            "command": command,
            "type": 1,
        }
        try:
            resp = http_post_json(CFG["commandApi"], body)
            print("[UPLINK] 推送 %d 个点 -> %s : %s"
                  % (len(data), CFG["commandApi"], resp))
        except Exception as e:
            print("[UPLINK] 推送失败: %s (body=%s)" % (e, json.dumps(body, ensure_ascii=False)[:200]))

    def run_uplink_loop(self):
        while True:
            try:
                self.uplink_once()
            except Exception as e:
                print("[UPLINK] %s" % e)
            time.sleep(self.uplink_interval)


# ---------------- 回调 HTTP 服务 ----------------
class CallbackHandler(BaseHTTPRequestHandler):
    bridge = None  # 类属性，由主线程注入

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # 健康检查
        self._send(200, {"ok": True, "service": "dwin_cloud_bridge",
                         "productId": CFG.get("productId")})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            self._send(400, {"error": "bad json"})
            return
        if self.path.startswith("/cloud/callback") and CallbackHandler.bridge:
            cnt = CallbackHandler.bridge.on_cloud_payload(payload)
            self._send(200, {"ok": True, "accepted": cnt})
        else:
            self._send(404, {"error": "unknown path"})

    def log_message(self, fmt, *args):
        sys.stderr.write("[HTTP] %s\n" % (fmt % args))


# ---------------- 自测 / 模拟 ----------------
def selftest():
    print("== 云回调解析自测（真实地址）==")
    print("数据点表:", {("0x%04X" % a): v[0] for a, v in ADDR_MAP.items()})
    sample_a = {"data": [
        {"addr": "0x2000", "value": 26},
        {"addr": "0x2450", "value": 8},
        {"addr": "0x2300", "value": 1},
    ]}
    got = parse_cloud_payload(sample_a)
    assert {g[0] for g in got} == {"temperature", "smoke_num", "human_detect"}, got
    print("形态A(按真实addr):", got)

    sample_b = {"params": {"temperature": 24, "smoke_num": 0,
                           "illuminance": 300, "humidity": 55, "human_detect": 0}}
    got = parse_cloud_payload(sample_b)
    assert len(got) == 5, got
    print("形态B(按identifier):", got)

    # 上行帧构造校验：温度 26 -> 0x2000
    fr = "5AA5 05 82 %04X %04X" % (0x2000, 26)
    assert fr.replace(" ", "") == "5AA505822000001A", fr
    print("上行 0x82 帧(temp 26 -> 0x2000):", fr)
    print("OK — 自测通过")


def test_callback(bridge):
    print("== 模拟迪文云回调（不联网，会真实写入服务端）==")
    fake = {
        "deviceNo": bridge.device_no,
        "productId": CFG.get("productId"),
        "data": [
            {"addr": "0x2000", "value": 27},
            {"addr": "0x2100", "value": 58},
            {"addr": "0x2300", "value": 1},
            {"addr": "0x2450", "value": 0},
            {"addr": "0x2700", "value": 320},
        ],
    }
    print("模拟 body:", json.dumps(fake, ensure_ascii=False))
    n = bridge.on_cloud_payload(fake)
    print("已解析并转发 %d 个点（目标服务端 %s）" % (n, bridge.server))


def main():
    ap = argparse.ArgumentParser(description="迪文云 <-> 社区服务器 适配器")
    ap.add_argument("--server", default="http://127.0.0.1:8800",
                    help="community_server 地址")
    ap.add_argument("--unit", default="322室 zql",
                    help="房间名，需与板端/服务端一致")
    ap.add_argument("--target-device-id", default="cam-zql",
                    help="写屏命令发给哪台 MaixCAM")
    ap.add_argument("--listen-port", type=int, default=8901,
                    help="云回调接收服务端口（默认 8901）")
    ap.add_argument("--mirror-screen", action="store_true",
                    help="把云数据同时回写迪文屏变量（默认只灌进服务端）")
    ap.add_argument("--uplink", action="store_true",
                    help="开启 本地->云 上行（默认关闭）")
    ap.add_argument("--uplink-interval", type=float, default=10.0)
    ap.add_argument("--auto-read", action="store_true",
                    help="开启主动向迪文云下发 READ 指令（默认开启，解决云上数据陈旧）")
    ap.add_argument("--auto-read-interval", type=float, default=15.0,
                    help="主动读周期（秒），默认 15s")
    ap.add_argument("--no-auto-read", dest="auto_read", action="store_false",
                    help="关闭主动读（仅用云被动推送）")
    ap.set_defaults(auto_read=True)
    ap.add_argument("--device-no", default=None,
                    help="上行用的云设备号（需在云产品下先添加该设备）")
    ap.add_argument("--addr-plan", choices=("live", "old", "new"), default="live",
                    help="上行写屏地址规划：live=云端真实地址(默认)，old/new 为历史兼容")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--test-callback", action="store_true")
    ap.add_argument("--test-read-once", action="store_true",
                    help="单次主动读全部变量并退出（在白名单IP机器上验证命令token/IP白名单）")
    a = ap.parse_args()

    load_config()

    if a.selftest:
        selftest()
        return
    if a.test_callback:
        bridge = CloudBridge(a.server, a.unit, a.target_device_id,
                             mirror_screen=a.mirror_screen)
        test_callback(bridge)
        return

    if a.test_read_once:
        bridge = CloudBridge(a.server, a.unit, a.target_device_id,
                             device_no=a.device_no)
        print("== 单次主动读（验证命令token / IP白名单）==")
        print("调用方需为公网IP 175.13.120.8（命令发送接口白名单），否则返回 10001")
        for ident in ["temperature", "humidity", "human_detect",
                      "smoke_num", "illuminance"]:
            bridge.request_read(ident)
        print("== 完成。若某条返回 code:0 / 10003(设备离线) 等而非 10001，说明命令通道已通 ==")
        return

    bridge = CloudBridge(a.server, a.unit, a.target_device_id,
                         mirror_screen=a.mirror_screen, uplink=a.uplink,
                         uplink_interval=a.uplink_interval, device_no=a.device_no,
                         addr_plan=a.addr_plan)

    if a.uplink:
        threading.Thread(target=bridge.run_uplink_loop, daemon=True).start()
        print("[UPLINK] 本地->云 上行已开启（每 %.0fs，设备号 %s）"
              % (a.uplink_interval, bridge.device_no))

    if a.auto_read:
        threading.Thread(target=bridge.run_read_loop,
                         args=(a.auto_read_interval,), daemon=True).start()
        print("[AUTO-READ] 主动向迪文云下发 READ 指令（每 %.0fs）"
              % a.auto_read_interval)

    CallbackHandler.bridge = bridge
    srv = ThreadingHTTPServer(("0.0.0.0", a.listen_port), CallbackHandler)
    print("=" * 56)
    print("  迪文云桥接器 已启动")
    print("  回调接收:  http://0.0.0.0:%d/cloud/callback" % a.listen_port)
    print("  灌入目标:  %s  (房间=%s)" % (bridge.server, bridge.unit))
    print("  产品ID:    %s" % CFG.get("productId"))
    print("  云端回调地址: %s" % ((LIVE.get("api") or {}).get("callback") or
                                  "http://<公网IP>:%d/cloud/callback" % a.listen_port))
    print("  本地模拟:  python dwin_cloud_bridge.py --test-callback" % ())
    print("=" * 56)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[EXIT] 桥接器停止")


if __name__ == "__main__":
    main()
