#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
monitor_window.py —— 桌面实时监控小窗口（Tkinter，零第三方依赖）
==============================================================================

每 1 秒拉取 http://127.0.0.1:8802/api/monitor/snapshot，实时显示：
  · 主服务端 / 迪文云 MQTT 链路状态（含「是否有真实设备数据」的诚实判定）
  · 6 个实时数据点：温度 / 湿度 / 烟雾 / 人体 / 光照 / 人数
  · 跌倒联动：type=1 是否击发、只写一次的状态、最近下发的帧；复位时 type=0 的回写帧
  · 时间持续下发：次数、成功/失败、最近一次时间值
  · 事件日志尾部

按钮：模拟跌倒（验证只写一次） / 复位（type 写回 0） / 立即下发时间
窗口默认置顶、半紧凑尺寸，可取消置顶。

启动： D:/python.exe monitor_window.py
依赖： 需先启动 screen_link.py（8802）
"""
import json
import time
import threading
import urllib.request
import tkinter as tk
from tkinter import font as tkfont
from datetime import datetime

URL = "http://127.0.0.1:8802"
REFRESH_MS = 1000

BG = "#F4F8F3"
CARD = "#FFFFFF"
PRIMARY = "#1F7A5C"
SECOND = "#57A884"
LIGHT = "#E3F0E8"
ACCENT = "#E2A23B"
DARK = "#23332C"
MUT = "#5E6F66"
RED = "#C0392B"
FAMILY = "Microsoft YaHei UI"


def get(path, timeout=2):
    with urllib.request.urlopen(URL + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def post(path, obj=None):
    body = json.dumps(obj or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(URL + path, data=body,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("智慧养老 · 实时数据监控")
        self.root.geometry("570x910")
        self.root.minsize(520, 780)
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        self.topmost = True

        try:
            default = tkfont.nametofont("TkDefaultFont")
            default.configure(family=FAMILY, size=10)
            tkfont.nametofont("TkFixedFont").configure(family="Consolas", size=10)
        except Exception:
            pass

        self.bold = (FAMILY, 11, "bold")
        self.title_font = (FAMILY, 15, "bold")
        self.mono = ("Consolas", 9)

        self._build_header()
        self._build_body()
        self._build_footer()

        self.stop = threading.Event()
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self._tick()

    # ------------------------------------------------------------------ UI
    def _card(self, parent, title, color=PRIMARY):
        f = tk.LabelFrame(parent, text=" " + title + " ", bg=CARD, fg=color,
                          font=self.bold, padx=10, pady=7, bd=1,
                          relief="solid", labelanchor="nw")
        f.pack(fill="x", padx=12, pady=(9, 0))
        return f

    def _build_header(self):
        h = tk.Frame(self.root, bg=PRIMARY, height=62)
        h.pack(fill="x")
        h.pack_propagate(False)
        tk.Label(h, text="🌿 智慧养老监护 · 实时数据", bg=PRIMARY, fg="#FFFFFF",
                 font=self.title_font, anchor="w").pack(side="left", padx=16, pady=(10, 0))
        self.clock = tk.Label(h, text="--:--:--", bg=PRIMARY, fg="#DFF3E8",
                              font=(FAMILY, 10), anchor="e")
        self.clock.pack(side="right", padx=16, pady=(12, 0))
        self.status_line = tk.Label(h, text="正在连接联动服务…", bg=PRIMARY,
                                    fg="#DFF3E8", font=(FAMILY, 9), anchor="w")
        self.status_line.place(x=16, y=38)

    def _build_body(self):
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        # ---- 链路状态
        c = self._card(body, "链路状态")
        self.link_rows = {}
        for key, label in (("main", "主服务端 8800"),
                           ("broker", "迪文云 Broker"),
                           ("sub", "桥接订阅 / 消息"),
                           ("device", "云真实设备")):
            r = tk.Frame(c, bg=CARD)
            r.pack(fill="x", pady=2)
            tk.Label(r, text=label, bg=CARD, fg=MUT, font=(FAMILY, 9),
                     width=16, anchor="w").pack(side="left")
            v = tk.Label(r, text="—", bg=CARD, fg=DARK, font=self.bold, anchor="w")
            v.pack(side="left", fill="x", expand=True)
            self.link_rows[key] = v
        self.verdict = tk.Label(c, text="—", bg=LIGHT, fg=PRIMARY,
                                font=(FAMILY, 9, "bold"), anchor="w",
                                padx=8, pady=5, wraplength=490, justify="left")
        self.verdict.pack(fill="x", pady=(6, 0))

        # ---- 实时数据
        c = self._card(body, "实时获取的数据", color=SECOND)
        grid = tk.Frame(c, bg=CARD)
        grid.pack(fill="x")
        self.metrics = {}
        items = [("temp", "🌡 温度", "℃"), ("humidity", "💧 湿度", "%RH"),
                 ("smoke", "💨 烟雾", ""), ("human_detect", "🧍 人体", ""),
                 ("illuminance", "☀ 光照", "lux"), ("persons", "👥 人数", "人")]
        for i, (key, label, unit) in enumerate(items):
            cell = tk.Frame(grid, bg=LIGHT, padx=6, pady=5)
            cell.grid(row=i // 3, column=i % 3, padx=4, pady=4, sticky="nsew")
            grid.grid_columnconfigure(i % 3, weight=1)
            tk.Label(cell, text=label, bg=LIGHT, fg=MUT,
                     font=(FAMILY, 9), anchor="w").pack(fill="x")
            v = tk.Label(cell, text="—", bg=LIGHT, fg=PRIMARY,
                         font=("Consolas", 15, "bold"), anchor="w")
            v.pack(fill="x")
            self.metrics[key] = (v, unit)
        self.unit_line = tk.Label(c, text="房间：—", bg=CARD, fg=MUT,
                                  font=(FAMILY, 9), anchor="w")
        self.unit_line.pack(fill="x", pady=(6, 0))

        # ---- 自动读取（与写入对称，每几秒一次）
        c = self._card(body, "自动读取 · 服务端每几秒主动 READ 一次", color=ACCENT)
        self.read_info = tk.Label(c, text="—", bg=CARD, fg=DARK,
                                  font=(FAMILY, 9), anchor="w", justify="left",
                                  wraplength=500)
        self.read_info.pack(fill="x")
        rgrid = tk.Frame(c, bg=CARD)
        rgrid.pack(fill="x", pady=(5, 0))
        self.read_metrics = {}
        for i in range(6):
            cell = tk.Frame(rgrid, bg="#FCF3C4", padx=6, pady=4)
            cell.grid(row=i // 3, column=i % 3, padx=4, pady=4, sticky="nsew")
            rgrid.grid_columnconfigure(i % 3, weight=1)
            lab = tk.Label(cell, text="—", bg="#FCF3C4", fg="#8A6412",
                           font=(FAMILY, 8), anchor="w")
            lab.pack(fill="x")
            val = tk.Label(cell, text="—", bg="#FCF3C4", fg="#6B5611",
                           font=("Consolas", 13, "bold"), anchor="w")
            val.pack(fill="x")
            self.read_metrics[i] = (lab, val)
        self.read_frame = tk.Label(c, text="READ 报文：—", bg="#FCF3C4", fg="#6B5611",
                                   font=self.mono, anchor="w", padx=6, pady=4,
                                   wraplength=500, justify="left")
        self.read_frame.pack(fill="x", pady=(5, 0))

        # ---- 跌倒联动
        c = self._card(body, "跌倒警报联动 · type = 1（一次事件只写一次）", color=ACCENT)
        self.fall_state = tk.Label(c, text="● 待命", bg=CARD, fg=PRIMARY,
                                   font=self.bold, anchor="w")
        self.fall_state.pack(fill="x")
        self.fall_info = tk.Label(c, text="—", bg=CARD, fg=DARK,
                                  font=(FAMILY, 9), anchor="w", justify="left",
                                  wraplength=500)
        self.fall_info.pack(fill="x", pady=(3, 0))
        self.fall_frame = tk.Label(c, text="帧：—", bg="#FCF3C4", fg="#6B5611",
                                   font=self.mono, anchor="w", padx=6, pady=4)
        self.fall_frame.pack(fill="x", pady=(5, 0))

        # ---- 时间下发
        c = self._card(body, "时间数据 · 服务端持续下发", color=SECOND)
        self.rtc_info = tk.Label(c, text="—", bg=CARD, fg=DARK,
                                 font=(FAMILY, 9), anchor="w", justify="left",
                                 wraplength=500)
        self.rtc_info.pack(fill="x")
        self.rtc_frame = tk.Label(c, text="帧：—", bg=LIGHT, fg=DARK,
                                  font=self.mono, anchor="w", padx=6, pady=4,
                                  wraplength=500, justify="left")
        self.rtc_frame.pack(fill="x", pady=(5, 0))

        # ---- 日志
        c = self._card(body, "事件日志", color=MUT)
        self.logbox = tk.Text(c, height=7, bg="#FBFCFB", fg=DARK,
                              font=self.mono, bd=0, wrap="word",
                              highlightthickness=0)
        self.logbox.pack(fill="both", expand=True)
        self.logbox.configure(state="disabled")

    def _build_footer(self):
        f = tk.Frame(self.root, bg=BG, pady=9)
        f.pack(fill="x", side="bottom")
        self._btn(f, "🚨 模拟跌倒", self.on_fall, ACCENT)
        self._btn(f, "↺ 复位 · type=0", self.on_rearm, SECOND)
        self._btn(f, "🕒 立即下发时间", self.on_rtc, PRIMARY)
        self._btn(f, "↻ 立即读取", self.on_read, SECOND)
        self._btn(f, "🔍 链路自检", self.on_probe, ACCENT)
        self._btn(f, "📌 置顶", self.on_top, MUT)

    def _btn(self, parent, text, cmd, color):
        b = tk.Button(parent, text=text, command=cmd, bg=color, fg="#FFFFFF",
                      font=(FAMILY, 9, "bold"), bd=0, padx=10, pady=6,
                      activebackground=color, cursor="hand2")
        b.pack(side="left", padx=5)
        return b

    # ------------------------------------------------------------------ 轮询
    def _poll_loop(self):
        while not self.stop.is_set():
            try:
                self.snap = get("/api/monitor/snapshot")
                self.snap_err = None
            except Exception as e:
                self.snap = None
                self.snap_err = str(e)
            time.sleep(REFRESH_MS / 1000.0)

    def _tick(self):
        try:
            self._render()
        except Exception as e:
            self.status_line.configure(text="渲染异常: %s" % e)
        self.root.after(REFRESH_MS, self._tick)

    # ------------------------------------------------------------------ 渲染
    def _set(self, label, text, color=DARK):
        label.configure(text=text, fg=color)

    def _render(self):
        self.clock.configure(text=datetime.now().strftime("%H:%M:%S"))
        s = getattr(self, "snap", None)
        if s is None:
            err = getattr(self, "snap_err", "连接中")
            self.status_line.configure(text="联动服务不可用：%s" % str(err)[:60])
            self._set(self.link_rows["main"], "✗ 未连接", RED)
            for k in ("broker", "sub", "device"):
                self._set(self.link_rows[k], "—", MUT)
            self.verdict.configure(text="请先运行  D:/python.exe screen_link.py",
                                   bg="#FDECEA", fg=RED)
            return

        sv, cl = s["service"], s["cloud"]
        self.status_line.configure(
            text="联动服务 %s:%d  ·  运行 %ss  ·  下发模式 %s"
                 % ("127.0.0.1", sv["port"], sv["uptime_sec"], sv["mode"]))
        self._set(self.link_rows["main"],
                  "✓ 已连接" if sv["main_ok"] else "✗ %s" % (sv["main_error"] or "断开"),
                  PRIMARY if sv["main_ok"] else RED)
        self._set(self.link_rows["broker"],
                  ("✓ 可达（最近下行 %s）  ·  %s" %
                   ("成功" if cl.get("broker_reachable_now") else "未验证", cl["broker"]))
                  if cl["connected"] else "✗ 未连接",
                  PRIMARY if cl["connected"] else RED)
        self._set(self.link_rows["sub"],
                  "订阅 %s | 云上行消息 %d 条 | 状态文件 %ss 前刷新" %
                  ("✓" if cl["subscribed"] else "✗", cl["msgs"], cl.get("age_sec")),
                  PRIMARY if cl["subscribed"] else MUT)
        real = cl["real_data"]
        self._set(self.link_rows["device"],
                  "云设备 %d 台 / 本地在线房间 %d 个 / 入库点 %d" %
                  (cl["device_count"], cl.get("local_online", 0), cl["saved_points"]),
                  PRIMARY if real else ACCENT)
        pr = s.get("probe") or {}
        prefix = "⏳ 自检进行中（暂停下发，约 16 秒）  ·  " if pr.get("running") else ""
        self.verdict.configure(text=prefix + "结论：" + cl["verdict"],
                               bg=LIGHT if real else "#FFF6E2",
                               fg=PRIMARY if real else "#8A6412")

        u = (s["units"] or [{}])[0]
        on = u.get("online", False)
        self.unit_line.configure(
            text="房间：%s  ·  设备 %s  ·  %s" %
            (u.get("unit", "—"), "在线" if on else "离线",
             "" if on else "（下方数值为服务端库中最后一次留存值，非实时）"),
            fg=MUT if on else ACCENT)
        for key, (lbl, unit) in self.metrics.items():
            v = u.get(key)
            txt = "—" if v is None else str(v) + ((" " + unit) if unit else "")
            lbl.configure(text=txt, fg=PRIMARY if v is not None else MUT)

        # ---- 自动读取结果
        rd = s.get("read") or {}
        cfg = s.get("config") or {}
        pts = cfg.get("read_points") or []
        rv = rd.get("values") or {}
        interval = cfg.get("read_interval_sec", 5)
        last = datetime.fromtimestamp(rd["last_ts"]).strftime("%H:%M:%S") if rd.get("last_ts") else "—"
        http = rd.get("http") or {}
        self._set(self.read_info,
                  "周期 %ss  ·  累计 %d 轮（成功 %d / 失败 %d）·  最近 %s\n本轮读到 %d/%d 点  ·  %s\n官方 jsonCommand 补发 %d 次（限频 120s，最近 code=%s）"
                  % (interval, rd.get("count", 0), rd.get("ok_count", 0),
                     rd.get("fail_count", 0), last, rd.get("replies", 0), len(pts),
                     rd.get("verdict", "—"), http.get("count", 0),
                     http.get("last_code", "—")))
        for i, (lab, val) in self.read_metrics.items():
            if i < len(pts):
                p = pts[i]
                v = rv.get(p["identifier"])
                lab.configure(text="%s · %s" % (p.get("label", p["identifier"]), p.get("addr", "")))
                if v:
                    at = str(v.get("at", ""))[11:19]
                    val.configure(text="%s%s" % (v.get("value"), p.get("unit", "")),
                                  fg=PRIMARY)
                    lab.configure(text="%s · %s | %s %s" % (
                        p.get("label", p["identifier"]), p.get("addr", ""), at,
                        v.get("source", "")))
                else:
                    val.configure(text="—", fg=MUT)
            else:
                lab.configure(text="官方 READ 补发")
                val.configure(text="code %s" % http.get("last_code", "—"),
                              fg=PRIMARY if str(http.get("last_code")) == "0" else MUT)
        reqs = rd.get("last_requests") or []
        self.read_frame.configure(text="READ 报文：" +
                                  ("  |  ".join(str(x.get("payload", ""))[:46] for x in reqs[:5]) or "—"))

        f = s["fall"]
        armed = f["armed"]
        ar = s.get("auto_rearm") or {}
        ar_sec = ar.get("sec", 0)
        ar_left = ar.get("remaining", 0)
        auto_line = (" · 自动复位未启用" if not ar.get("enabled")
                     else (" · 已启用 %ds 自动复位" % ar_sec if armed
                           else " · 约 %d 秒后自动复位" % ar_left))
        self._set(self.fall_state,
                  ("● 待命：未收到跌倒警报" if armed else "🔴 已击发：type=1 已写入（本次不再重复）")
                  + auto_line,
                  PRIMARY if armed else RED)
        last = (datetime.fromtimestamp(f["last_fire_ts"]).strftime("%H:%M:%S")
                if f["last_fire_ts"] else "—")
        rr = f.get("last_rearm_result") or {}
        if rr.get("written"):
            rtime = (datetime.fromtimestamp(f["last_rearm_ts"]).strftime("%H:%M:%S")
                     if f.get("last_rearm_ts") else "—")
            rearm_line = ("复位写屏 type=%s · %d 点 · %s · %s"
                          % (rr.get("value", 0), rr.get("points", 0),
                             "成功" if rr.get("ok") else "失败", rtime))
        else:
            rearm_line = ("复位写屏：尚未复位（击发满 %ds 自动复位，或点按钮立即写回 0）"
                          % (ar_sec or 30))
        self._set(self.fall_info,
                  "触发次数 %d  ·  最近 %s  ·  %s\n地址 %s (%s)  ·  下发结果 %s\n%s"
                  % (f["fire_count"], last, f["last_detail"],
                     s["config"]["type_addr"], s["config"]["type_identifier"],
                     "成功" if (f["last_result"] or {}).get("ok") else
                     ("—" if not f["last_result"] else "失败"), rearm_line))
        self.fall_frame.configure(
            text="触发帧：" + (" ".join((f.get("last_frames") or [])[:3]) or "—")
                 + "   |   复位帧："
                 + (" ".join((f.get("last_rearm_frames") or [])[:4]) or "—"))

        r = s["rtc"]
        vals = r["last_values"] or {}
        if vals:
            # 小时/分钟已拆为十位/个位两个变量；年传完整 4 位（2026-11-14 起不再取两位）
            hh = vals.get("hour1", 0) * 10 + vals.get("hour2", 0)
            mm = vals.get("minute1", 0) * 10 + vals.get("minute2", 0)
            vtext = ("%04d-%02d-%02d %02d:%02d" %
                     (vals.get("year", 0), vals.get("month", 0),
                      vals.get("day", 0), hh, mm))
        else:
            vtext = "—"
        rt = datetime.fromtimestamp(r["last_ts"]).strftime("%H:%M:%S") if r["last_ts"] else "—"
        self._set(self.rtc_info,
                  "周期 %ss  ·  累计 %d 次（成功 %d / 失败 %d）·  最近 %s\n当前下发值 %s  ·  地址 %s"
                  % (s["config"]["rtc_interval_sec"], r["count"],
                     r.get("ok_count", 0), r.get("fail_count", 0), rt, vtext,
                     " ".join(s["config"]["rtc_addrs"])))
        self.rtc_frame.configure(text="帧：" + (" ".join(r["last_frames"][:5]) or "—"))

        lines = []
        for e in (s["logs"] or [])[-8:]:
            tag = "!" if e["level"] in ("ERR", "ALERT") else " "
            lines.append("%s %s [%s] %s" % (tag, e["time"], e["level"], e["msg"][:78]))
        self.logbox.configure(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.insert("1.0", "\n".join(lines) or "暂无日志")
        self.logbox.configure(state="disabled")

    # ------------------------------------------------------------------ 按钮
    def _async_post(self, path, obj, label):
        def run():
            try:
                post(path, obj)
                self.status_line.configure(text="%s 已发送" % label)
            except Exception as e:
                self.status_line.configure(text="%s 失败: %s" % (label, e))
        threading.Thread(target=run, daemon=True).start()

    def on_fall(self):
        self._async_post("/api/link/fall", {"detail": "桌面监控窗口模拟跌倒"}, "模拟跌倒")

    def on_rearm(self):
        self._async_post("/api/link/rearm", {"reason": "桌面窗口复位"}, "复位（type=0）")

    def on_rtc(self):
        self._async_post("/api/link/rtc/once", {}, "时间下发")

    def on_read(self):
        self._async_post("/api/link/read/once", {}, "主动读取")

    def on_probe(self):
        self._async_post("/api/link/probe", {}, "链路自检")

    def on_top(self):
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)
        for w in self.root.winfo_children():
            for b in getattr(w, "winfo_children", lambda: [])():
                if isinstance(b, tk.Button) and b.cget("text").startswith("📌"):
                    b.configure(text="📌 置顶:" + ("开" if self.topmost else "关"))


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
