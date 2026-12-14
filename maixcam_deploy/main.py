# -*- coding: utf-8 -*-
"""
养老跌倒检测 - MaixCAM 端主程序 (双模型 · 场景感知 · 语音播报)
============================================================
Model 1 (coco_furniture.mud): COCO 预训练 yolo11n, 负责检测
    person(0) / chair(56) / couch(57) / bed(59)   -> 家具 + 稳健人体
Model 2 (elderly_fall_3class.mud): 自训三分类, 负责判定人态
    fall(0) / lying(1) / normal(2)

融合逻辑统一在 fusion.py（与 PC 端 yolo_to_dwin_demo.py 共用，避免两份代码漂移）:
  · 模型直接判 fall                  -> 报警(2)
  · 横躺 且 压在床/椅/沙发框内        -> 卧床/睡眠中(1)，不报警，自动计睡眠时长
  · 横躺 且 不在家具上(即地板)        -> 报警(2)   <-- 区分"睡觉 vs 跌倒"的关键
  · 直立/活动                        -> 正常(0)
  · 两模型都无人                     -> 空房间(3)

统一地址（与迪文屏 HMI / dwin_serial.py 一致）:
  0x1000 四态状态  0x1001 报警类型(0无/1跌倒/2烟雾/3高温)  0x1002 人数
  0x1003/04 事件时分  0x1005 置信度  0x1006 静音  0x1007/08 睡眠时长时分
  0x0084 翻页   0x1100/01/02/03 触摸键(消音/确认/呼叫=聊天开关/语音求助)
页面: PAGE_MAIN=0 主状态页 / PAGE_ALARM=1 报警页 / PAGE_SLEEP=2 睡眠监控页

语音播报（B 方案，见 voice.py）:
  · MaixCAM-Pro 板载 PA + 1W 喇叭，/root/voice/*.wav 为 48kHz/mono/S16_LE 预置提示音
  · 报警 / 恢复 / 确认 / 呼叫触发离线播报；0x1100 消音键同步静音，同类 30 秒冷却
  · AI 话术由 PC 端 8803 (server/voice_ai_bridge.py, gemma-4) 生成并下发 WAV
    8803 不在线时自动静默降级，离线播报照常工作（断网也能演示）
  · 播报全在后台线程，绝不阻塞这里的双 YOLO 主循环

语音问答（C 方案，见 ear.py）:
  · 板载硅麦录 5 秒 16000Hz WAV → POST PC:8803/api/voice/ask
  · 8803 用 SenseVoice 识别中文 → 规则层判意图 → gemma-4 生成应答 → TTS 合成
  · 应答走同一个 pending 队列，由 voice.py 已有的 AI 轮询线程取回播出，下行零改动
  · 录音/上传全在后台线程；录音期间自动静音喇叭，避免自己播的声音被自己录回去
  · CAM 触摸屏右下角「AI CHAT」按钮点按切换开关（主入口，无需迪文屏）
  · 触发键 0x1103「语音求助」（聊天开关开启后有效）；0x1102「呼叫」键也可切换同一开关

部署见同目录 MAIXCAM_DEPLOY.md。
文件结构 (烧录到 MaixCAM):
  /root/models/coco_furniture.mud + .cvimodel
  /root/models/elderly_fall_3class.mud + .cvimodel
  /root/app/main.py  dgus.py  fusion.py  voice.py  ear.py
  /root/voice/*.wav  (10 条：7 条报警提示 + 3 条问答提示)
"""
import time
from maix import nn, camera, display, image, app, uart
try:
    from maix import touchscreen
    _HAS_TOUCH = True
except Exception:
    touchscreen = None
    _HAS_TOUCH = False

import dgus
from dgus import (PAGE_MAIN, PAGE_ALARM, PAGE_SLEEP,
                  ADDR_KEY_MUTE, ADDR_KEY_ACK, ADDR_KEY_CALL, ADDR_KEY_VOICE)
import fusion
from fusion import (STATUS_NORMAL, STATUS_LYING, STATUS_ALARM, STATUS_EMPTY,
                    STATUS_FALL, ALERT_NONE, ALERT_FALL, ALERT_SMOKE, ALERT_TEMP,
                    FALL_CLASS, LYING_CLASS, NORMAL_CLASS,
                    COCO_PERSON, FURNITURE_IDS,
                    CONF_TH, FURN_CONF, IOU_TH,
                    FusionGuard, on_furniture)
import voice
import ear

# ---------- 配置 ----------
MODEL_FURN   = "/root/models/coco_furniture.mud"
MODEL_STATE  = "/root/models/elderly_fall_3class.mud"

UART_DEV     = "/dev/ttyS1"
BAUDRATE     = 115200

UPLOAD_EN    = False       # 可选 WiFi 上报 PC 服务端
SERVER_URL   = "http://10.68.96.110:8800/api/report"  # 2026-11-11 对齐电脑 WLAN IPv4；换网络需改
ROOM_ID      = "room1"

# ---- 语音播报（B 方案）----
VOICE_EN      = True       # 离线预置语音：MaixCAM-Pro 板载 1W 喇叭
AI_VOICE_EN   = True       # AI 即兴话术：轮询 PC:8803，服务不在线时静默降级
AI_VOICE_PORT = 8803
VOICE_DIR     = "/root/voice"

# ---- 语音问答（C 方案 · 耳朵）----
EAR_EN       = True        # 板载硅麦 + 8803 语音问答总开关
EAR_SEC      = 5           # 每次录音时长（秒，最长 15）
CHAT_DEFAULT_ON = False    # AI 聊天开关开机默认值：False=开机只报平安，需点按钮开聊天
ANNOUNCE_BOOT   = True     # 开机播报「系统已启动，开始监护」

# ---- CAM 本地触摸屏 UI 按钮（无需迪文屏，直接点屏幕）----
TOUCH_UI_EN   = True       # 在 CAM 屏幕上画「AI 聊天」开关按钮
CHAT_BTN_REL  = (0.50, 0.86, 0.46, 0.11)   # 按钮相对坐标 (x%,y%,w%,h%)，右下角
CHAT_BTN_PAD  = 6          # 按钮内文字左边距（像素）
# ---------------------------------------------------------------------------

dev_ref = None
voice_ref = None
ear_ref = None
ts_ref = None
chat_on = CHAT_DEFAULT_ON  # AI 聊天开关当前状态（CAM 屏幕按钮 / 0x1102 呼叫键均可切换）
_chat_btn_pressed = False  # 触摸防误触：按下记状态，抬起才算点击


def _ai_base():
    """从 SERVER_URL 推导 8803 地址，换网络时只改 SERVER_URL 一处。"""
    try:
        host = SERVER_URL.split("//", 1)[1].split("/", 1)[0].split(":")[0]
        return "http://%s:%d" % (host, AI_VOICE_PORT)
    except Exception:
        return ""


def _box(o):
    return (o.x, o.y, o.w, o.h)


def upload_event(kind, score):
    """上报到 PC 社区服务端（可选）。失败不阻塞检测主循环。"""
    if not UPLOAD_EN:
        return
    try:
        import urequests as requests
        import ujson as json
    except Exception:
        try:
            import requests, json
        except Exception:
            return
    try:
        payload = {
            "device": ROOM_ID,
            "type": kind,              # fall / lying / empty / normal / smoke / temp / call
            "value": round(float(score) * 100, 1),
            "extra": {"model": "dual-yolo11n", "source": "maixcam"},
        }
        requests.post(SERVER_URL, json=payload, timeout=3)
    except Exception as e:
        print("[upload] fail:", e)


def report_env_alert(dev, alert_type, value, now=None):
    """烟雾 / 高温告警的统一入口（由外部传感器调用）。
    alert_type: ALERT_SMOKE(2) 或 ALERT_TEMP(3)。触发后切到报警页并播报。"""
    t = now or time.localtime()
    dgus.send_state(dev, STATUS_ALARM, alert_type=alert_type, conf=value)
    dgus.set_alert_meta(dev, alert_type, int(value), t[3], t[4])
    dgus.goto_alarm_page(dev)
    upload_event("smoke" if alert_type == ALERT_SMOKE else "temp", value / 100.0)
    if voice_ref:
        voice_ref.on_state(STATUS_ALARM, alert_type, value)


def _chat_btn_rect(w, h):
    """把相对坐标换算成给定坐标系下的按钮矩形 (x, y, w, h)。
    传显示宽高得到显示坐标；传图像宽高得到图像坐标。"""
    rx, ry, rw, rh = CHAT_BTN_REL
    return (int(w * rx), int(h * ry), int(w * rw), int(h * rh))


def _map_rect_to_image(img, disp, rect):
    """把显示坐标下的按钮矩形映射到图像坐标系（disp.show 会缩放画面）。"""
    try:
        x, y, w, h = rect
        return image.resize_map_pos(disp.width(), disp.height(),
                                    img.width(), img.height(),
                                    image.Fit.FIT_CONTAIN, x, y, w, h)
    except Exception:
        return rect


def _draw_chat_button(img, disp):
    """在画面上画 AI 聊天开关按钮：关=红底「点我开聊天」，开=绿底「聊天中·点我关」。"""
    if not TOUCH_UI_EN:
        return None
    rect_disp = _chat_btn_rect(disp.width(), disp.height())
    bx, by, bw, bh = _map_rect_to_image(img, disp, rect_disp)
    # 按钮颜色：关=暗红，开=绿色；边框白色
    bg = image.Color.from_rgb(150, 40, 40) if not chat_on else image.Color.from_rgb(30, 140, 75)
    img.draw_rect(bx, by, bw, bh, bg, -1)
    img.draw_rect(bx, by, bw, bh, image.COLOR_WHITE, 2)
    label = "AI CHAT: OFF (tap)" if not chat_on else "AI CHAT: ON  (tap)"
    img.draw_string(bx + CHAT_BTN_PAD, by + bh // 3, label,
                    image.COLOR_WHITE, 1.2)
    return rect_disp


def _handle_touch_ui(x, y, pressed, disp):
    """处理 CAM 屏幕触摸。照官方示例：按下落在按钮内记状态，抬起仍在按钮内才算一次点击。
    返回 True 表示本帧发生了一次有效点击（调用方负责翻转开关）。"""
    global _chat_btn_pressed
    if ts_ref is None or not TOUCH_UI_EN:
        return False
    bx, by, bw, bh = _chat_btn_rect(disp.width(), disp.height())
    in_btn = (x is not None and
              bx <= x <= bx + bw and by <= y <= by + bh)
    if pressed:
        _chat_btn_pressed = in_btn
        return False
    # 抬起：只有之前在按钮内按下、且抬起时仍在按钮内，才算一次点击
    if _chat_btn_pressed and in_btn:
        _chat_btn_pressed = False
        return True
    _chat_btn_pressed = False
    return False


def set_chat(enabled, announce=True):
    """AI 聊天开关：翻转耳朵状态 + 语音播报反馈。
    复用屏幕上现成的 0x1102 呼叫键，不改 HMI 工程、不加新按键。
    开启后才能用 0x1103 语音求助键录音对话；关闭时语音键不再响应。"""
    global chat_on
    chat_on = bool(enabled)
    if ear_ref:
        ear_ref.set_enabled(chat_on)
    if chat_on:
        upload_event("call", 1.0)   # 复用呼叫键：开聊时仍上报一次呼叫事件，功能不丢
    if announce and voice_ref:
        voice_ref.on_chat_switch(chat_on)
    print("[CHAT] AI 聊天 ->", "开启(可录音对话)" if chat_on else "关闭")
    return chat_on


def _on_key(addr, value):
    """迪文屏触摸按键回调（消音 / 确认 / 呼叫=聊天开关 / 语音求助，同步语音状态）"""
    if addr == ADDR_KEY_MUTE:
        dgus.set_silenced(dev_ref, True)
        if voice_ref:
            voice_ref.set_muted(True)
        print("[HMI] 消音（语音同步静音）")
    elif addr == ADDR_KEY_ACK:
        dgus.back_to_main(dev_ref)
        dgus.set_silenced(dev_ref, False)
        if voice_ref:
            voice_ref.on_ack()          # 解除静音 + 播「已确认，报警解除」
        print("[HMI] 确认 -> 清除报警回主页")
        return "ack"
    elif addr == ADDR_KEY_CALL:
        # 复用 0x1102 呼叫键做 AI 聊天开关（只改 CAM，屏端工程零改动）
        set_chat(not chat_on, announce=True)
    elif addr == ADDR_KEY_VOICE:
        if not chat_on:
            # 聊天未开启：告知用户先开开关，避免按键"哑火"
            if voice_ref:
                voice_ref._say_now("not_understood",
                                   text="请先开启智能聊天功能")
            print("[HMI] 语音求助 -> 聊天未开启，忽略")
        elif ear_ref:
            ear_ref.listen()            # 录 5 秒 → 8803 → 应答由 voice 轮询播出
            print("[HMI] 语音求助 -> 开始录音")
    return None


def main():
    global dev_ref, voice_ref, ear_ref

    det_furn  = nn.YOLO11(model=MODEL_FURN)
    det_state = nn.YOLO11(model=MODEL_STATE)
    cam = camera.Camera(det_state.input_width(), det_state.input_height(),
                        det_state.input_format())
    disp = display.Display()
    dev = uart.UART(device=UART_DEV, baudrate=BAUDRATE)
    dev_ref = dev
    print("dual-model loaded; UART ->", UART_DEV, BAUDRATE)

    # ---- CAM 本地触摸屏（按钮点按切换 AI 聊天，无需迪文屏）----
    global ts_ref
    if TOUCH_UI_EN and _HAS_TOUCH:
        try:
            ts_ref = touchscreen.TouchScreen()
            print("[touch] CAM touchscreen ready, button UI enabled")
        except Exception as e:
            ts_ref = None
            print("[touch] init failed, button UI disabled:", e)
    else:
        print("[touch] touchscreen unavailable (_HAS_TOUCH=%s)" % _HAS_TOUCH)

    # ---- 语音播报器（后台线程，失败不影响检测）----
    if VOICE_EN:
        try:
            voice_ref = voice.VoiceAnnouncer(
                voice_dir=VOICE_DIR,
                ai_base=(_ai_base() if AI_VOICE_EN else ""),
                device_id=ROOM_ID,
                enabled=True,
                ai_enabled=AI_VOICE_EN,
                volume=80,
                repeat_sec=30,
            )
            voice_ref.start()
            print("[voice] AI bridge ->", _ai_base() or "(disabled)")
            print("[voice] voice dir =", VOICE_DIR,
                  "| boot.wav exists =", __import__("os").path.exists(VOICE_DIR + "/boot.wav"))
            if ANNOUNCE_BOOT:
                queued = voice_ref.on_boot()   # 开机播报：系统已启动，开始监护
                print("[voice] boot announce queued =", queued,
                      "(若听不到声音，检查 /root/voice/ 是否有 13 条 wav、音量/喇叭)")
        except Exception as e:
            voice_ref = None
            print("[voice] init failed, run without voice:", e)

    # ---- 语音提问器（后台线程，失败不影响检测）----
    if EAR_EN:
        try:
            ear_ref = ear.VoiceEar(
                ai_base=(_ai_base() if AI_VOICE_EN else ""),
                device_id=ROOM_ID,
                voice_ref=voice_ref,      # 录音时自动静音，防回声
                enabled=chat_on,          # 初始跟随 AI 聊天开关默认值
                seconds=EAR_SEC,
            )
            ear_ref.start()
            print("[ear] ASR bridge ->", _ai_base() or "(disabled)",
                  "| chat =", "on" if chat_on else "off")
        except Exception as e:
            ear_ref = None
            print("[ear] init failed, run without mic:", e)

    guard = FusionGuard()          # 去抖 + 状态保持 + 睡眠计时（见 fusion.py）
    state = guard.state
    last_t = time.time()

    print("start dual-model loop ... (Ctrl+C / app.exit to stop)")
    while not app.need_exit():
        img = cam.read()

        # ---- Model 1: 家具 + 人体 ----
        furn = det_furn.detect(img, conf_th=FURN_CONF, iou_th=IOU_TH)
        fobjs  = [o for o in furn if o.class_id in FURNITURE_IDS]
        fboxes = [_box(o) for o in fobjs]
        coco_person = any(o.class_id == COCO_PERSON for o in furn)
        for f in fobjs:
            img.draw_rect(f.x, f.y, f.w, f.h, image.Color.from_rgb(80, 120, 255))
            img.draw_string(f.x, f.y, det_furn.labels[f.class_id],
                            image.Color.from_rgb(80, 120, 255))

        # ---- Model 2: 人态 ----
        state_objs = det_state.detect(img, conf_th=CONF_TH, iou_th=IOU_TH)
        best_fall = best_lying = best_normal = None
        for o in state_objs:
            col = {FALL_CLASS: image.Color.from_rgb(255, 0, 0),
                   LYING_CLASS: image.Color.from_rgb(255, 165, 0),
                   NORMAL_CLASS: image.Color.from_rgb(0, 200, 0)}.get(
                       o.class_id, image.Color.from_rgb(0, 200, 0))
            img.draw_rect(o.x, o.y, o.w, o.h, col)
            img.draw_string(o.x, o.y,
                            det_state.labels[o.class_id] + " " + str(round(o.score, 2)),
                            col)
            if o.class_id == FALL_CLASS and (best_fall is None or o.score > best_fall.score):
                best_fall = o
            elif o.class_id == LYING_CLASS and (best_lying is None or o.score > best_lying.score):
                best_lying = o
            elif o.class_id == NORMAL_CLASS and (best_normal is None or o.score > best_normal.score):
                best_normal = o

        # ---- 场景感知融合（决策逻辑统一在 fusion.py）----
        lying_on_furn = (best_lying is not None) and on_furniture(_box(best_lying), fboxes)
        person = len(state_objs) + (1 if coco_person and not state_objs else 0)

        st, conf, alert_type, changed = guard.update(
            best_fall.score if best_fall else None,
            best_lying.score if best_lying else None,
            best_normal.score if best_normal else None,
            lying_on_furn, coco_person)

        # ---- 状态切换：上报变量 + 自动翻页 + 语音播报 ----
        if changed:
            now = time.localtime()
            dgus.send_state(dev, st, alert_type=alert_type, conf=conf,
                            person_count=person)
            dgus.set_alert_meta(dev, alert_type, int(conf), now[3], now[4])
            if voice_ref:
                voice_ref.on_state(st, alert_type, conf)

            if st == STATUS_ALARM:
                dgus.goto_alarm_page(dev)
                kind = ("fall" if alert_type == ALERT_FALL else
                        "smoke" if alert_type == ALERT_SMOKE else "temp")
                upload_event(kind, conf / 100.0)
                print("[ALARM] %s alert=%s conf=%.2f -> 切报警页" %
                      (fusion.STATE_NAME[st], fusion.ALERT_NAME[alert_type], conf / 100.0))
            else:
                if state == STATUS_ALARM:
                    dgus.goto_main_page(dev)    # 报警解除 -> 回主状态页
                upload_event({STATUS_LYING: "lying", STATUS_EMPTY: "empty",
                              STATUS_NORMAL: "normal"}.get(st, "normal"),
                             conf / 100.0)
                print("[INFO] state ->", fusion.STATE_NAME[st])
            state = st

        # ---- 睡眠时长：卧床期间持续刷新(时/分)，离床清零 ----
        if st == STATUS_LYING:
            hh, mm = guard.sleep_hm()
            dgus.send_sleep(dev, hh, mm)
        else:
            dgus.send_sleep(dev, 0, 0)

        # ---- 解析迪文屏触摸按键(消音/确认/呼叫) ----
        try:
            buf = dev.read(64)
            if buf:
                hit = dgus.parse_touch(bytes(buf))
                if hit:
                    addr, val = hit
                    if val != 0:
                        if _on_key(addr, val) == "ack":
                            guard.force_normal()
                            state = guard.state
        except Exception:
            pass

        # ---- CAM 本地触摸屏：读触摸点，点按钮切换 AI 聊天 ----
        if ts_ref is not None:
            try:
                tx, ty, tpressed = ts_ref.read()
                if _handle_touch_ui(tx, ty, tpressed, disp):
                    set_chat(not chat_on, announce=True)
                    print("[touch] AI chat button ->", "ON" if chat_on else "OFF")
            except Exception as e:
                print("[touch] read fail:", e)

        # 把开关按钮画在画面上（最后画，盖在检测框之上）
        _draw_chat_button(img, disp)

        disp.show(img)
        if time.time() - last_t > 5:
            last_t = time.time()
            hh, mm = guard.sleep_hm()
            dgus.send_rtc_time(dev)   # 持续把设备本地时间写入屏(0x2850~0x3050)，供自动上传上云
            print("running, state=%s furn=%d objs=%d sleep=%d:%02d voice=%s" %
                  (fusion.STATE_NAME[state], len(fboxes), len(state_objs), hh, mm,
                   voice_ref.status() if voice_ref else "off"))

    if voice_ref:
        voice_ref.stop()


if __name__ == "__main__":
    main()
