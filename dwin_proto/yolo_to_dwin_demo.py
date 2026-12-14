#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yolo_to_dwin_demo.py — 统一管理系统·PC 侧端到端验证（双模型 · 场景感知）

决策逻辑不在本文件重复实现，而是复用 maixcam_deploy/fusion.py
（与上板程序 main.py 共用同一份，避免两端逻辑漂移）。

  Model 1 (COCO yolo11n) : person(0)/chair(56)/couch(57)/bed(59) -> 家具 + 稳健人体
  Model 2 (自训3分类)     : fall(0)/lying(1)/normal(2)               -> 人态

融合规则:
  横躺 且 压在床/椅/沙发上 -> 卧床/睡眠中(1) 不报警, 自动计睡眠时长
  横躺 且 不在家具上(地板) -> 报警(2)
  直接判 fall              -> 报警(2)
  直立                     -> 正常(0)
  两模型都无人             -> 空房间(3)

用法:
  无硬件冒烟:  python yolo_to_dwin_demo.py --smoke
  接真屏(PC):  python yolo_to_dwin_demo.py --port COM3
"""
import sys, os, time, argparse
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)                          # dwin_serial.py
sys.path.insert(0, r"D:/Yolo/maixcam_deploy")     # fusion.py（共享决策逻辑）

from dwin_serial import (
    DwinScreen, make_write_frame,
    ADDR_SYS_STATUS, ADDR_ALERT_TYPE, ADDR_PERSON_COUNT,
    ADDR_EVENT_HOUR, ADDR_EVENT_MIN, ADDR_CONFIDENCE,
    ADDR_SLEEP_HOUR, ADDR_SLEEP_MIN, ADDR_SILENCED,
    REG_PAGE_SWITCH,
    ADDR_KEY_MUTE, ADDR_KEY_ACK, ADDR_KEY_CALL,
    PAGE_MAIN, PAGE_ALARM, PAGE_SLEEP,
)
import fusion
from fusion import (STATUS_NORMAL, STATUS_LYING, STATUS_ALARM, STATUS_EMPTY,
                    FALL_CLASS, LYING_CLASS, NORMAL_CLASS,
                    COCO_PERSON, FURNITURE_IDS,
                    CONF_TH, FURN_CONF, IOU_TH,
                    FusionGuard, on_furniture)

# ---------- 模型 ----------
COCO_MODEL  = r"D:/Yolo/yolo11/yolo11n.pt"
STATE_MODEL = r"D:/Yolo/yolo11/runs/elderly_fall_3class/weights/best.pt"

# ---------- 样例图目录（优先用 3 分类数据集）----------
VAL_DIRS = [
    r"D:/Yolo/datasets/elderly/fall_3class/images/val",
    r"D:/Yolo/datasets/elderly/fall_binary/images/val",
]


def _to_xyxy_center(xywh):
    """ultralytics xywh(中心,w,h) -> (x, y, w, h) 左上角"""
    cx, cy, bw, bh = xywh
    return (float(cx) - float(bw) / 2.0,
            float(cy) - float(bh) / 2.0,
            float(bw), float(bh))


def extract(m_coco, m_state, src, device="cpu"):
    """跑两个模型, 返回 (fall, lying, normal, lying_box, coco_person, n_objs)"""
    r_state = m_state.predict(source=src, conf=CONF_TH, iou=IOU_TH,
                              device=device, verbose=False)[0]
    r_coco  = m_coco.predict(source=src, conf=FURN_CONF, iou=IOU_TH,
                             device=device, verbose=False)[0]

    fall = lying = normal = None
    lying_box = None
    for b in r_state.boxes:
        cls = int(b.cls[0]); sc = float(b.conf[0])
        if cls == FALL_CLASS and (fall is None or sc > fall):
            fall = sc
        elif cls == LYING_CLASS and (lying is None or sc > lying):
            lying = sc
            lying_box = _to_xyxy_center(b.xywh[0])
        elif cls == NORMAL_CLASS and (normal is None or sc > normal):
            normal = sc

    fboxes = []
    coco_person = False
    for b in r_coco.boxes:
        cls = int(b.cls[0])
        if cls == COCO_PERSON:
            coco_person = True
        elif cls in FURNITURE_IDS:
            fboxes.append(_to_xyxy_center(b.xywh[0]))

    return fall, lying, normal, lying_box, fboxes, coco_person, len(r_state.boxes)


def push_state(screen, st, alert_type, conf, person, now):
    """把当前状态推送到迪文屏（统一地址）"""
    screen.write_var(ADDR_SYS_STATUS, st)
    screen.write_var(ADDR_ALERT_TYPE, alert_type)
    screen.write_var(ADDR_CONFIDENCE, int(conf))
    screen.write_var(ADDR_PERSON_COUNT, person)
    screen.write_var(ADDR_EVENT_HOUR, now.hour)
    screen.write_var(ADDR_EVENT_MIN, now.minute)


def _find_val_dir():
    import glob
    for d in VAL_DIRS:
        imgs = sorted(glob.glob(os.path.join(d, "*.jpg")))
        if imgs:
            return imgs
    return []


# =====================================================================
# 冒烟测试（无硬件）
# =====================================================================
def run_smoke(device="cpu"):
    from ultralytics import YOLO

    print("== 双模型融合 · 端到端冒烟（无硬件）==")
    # 先跑融合决策自检
    if not fusion.run_selftest():
        print("融合自检未通过，终止")
        return

    print()
    m_coco  = YOLO(COCO_MODEL)
    m_state = YOLO(STATE_MODEL)
    print("[模型] COCO = %s" % COCO_MODEL)
    print("[模型] 人态 = %s" % STATE_MODEL)

    imgs = _find_val_dir()
    if not imgs:
        print("[警告] 未找到样例图，仅完成决策自检")
        return
    imgs = imgs[:8]
    print("[样例] %d 张, 阈值=%.2f, 跌倒需%d帧/卧床需%d帧/空房需%d帧\n" %
          (len(imgs), CONF_TH, fusion.FALL_NEED, fusion.LYING_NEED, fusion.EMPTY_NEED))

    guard = FusionGuard()
    for p in imgs:
        fall, lying, normal, lying_box, fboxes, coco_person, n_objs = extract(
            m_coco, m_state, p, device=device)
        on_furn = (lying_box is not None) and on_furniture(lying_box, fboxes)

        st, conf, alert_type, changed = guard.update(
            fall, lying, normal, on_furn, coco_person)
        now = datetime.now()
        person = n_objs + (1 if coco_person and n_objs == 0 else 0)
        hh, mm = guard.sleep_hm()

        print("%-26s fall=%-6s lying=%-6s onFurn=%d -> %s%s" %
              (os.path.basename(p),
               ("%.2f" % fall) if fall is not None else "-",
               ("%.2f" % lying) if lying is not None else "-",
               int(on_furn), fusion.STATE_NAME[st],
               "   [状态变化]" if changed else ""))
        if changed:
            for f in build_state_frames(st, alert_type, conf, now.hour, now.minute, person):
                print("     帧>", f.hex(" "))
            if st == fusion.STATUS_ALARM:
                print("     页>", make_write_frame(REG_PAGE_SWITCH, [0x5A01, PAGE_ALARM]).hex(" "))
            else:
                print("     页>", make_write_frame(REG_PAGE_SWITCH, [0x5A01, PAGE_MAIN]).hex(" "))
        if st == fusion.STATUS_LYING:
            for f in build_sleep_frames(hh, mm):
                print("     睡眠>", f.hex(" "))

    print("\n[冒烟] 完成：融合状态机 / 睡眠计时 / DGUS 帧构造 均可用。")


def build_state_frames(state, alert_type, conf, hour, minute, person):
    return [
        make_write_frame(ADDR_SYS_STATUS, state),
        make_write_frame(ADDR_ALERT_TYPE, alert_type),
        make_write_frame(ADDR_CONFIDENCE, int(conf)),
        make_write_frame(ADDR_PERSON_COUNT, person),
        make_write_frame(ADDR_EVENT_HOUR, hour),
        make_write_frame(ADDR_EVENT_MIN, minute),
    ]


def build_sleep_frames(hours, minutes):
    return [
        make_write_frame(ADDR_SLEEP_HOUR, hours),
        make_write_frame(ADDR_SLEEP_MIN, minutes),
    ]


# =====================================================================
# 接真屏（PC 串口）
# =====================================================================
def run_device(port, device="cpu"):
    from ultralytics import YOLO

    m_coco  = YOLO(COCO_MODEL)
    m_state = YOLO(STATE_MODEL)

    screen = DwinScreen(port=port)
    try:
        backend = screen.connect()
        print(f"[设备] 串口后端={backend} ({port})")
    except Exception as e:
        print(f"[设备] 串口打开失败({e})，仅本地推理")
        screen = None
    if screen:
        screen.on_key = _on_key

    cam = None
    try:
        from maix import camera as _cam
        cam = _cam.Camera()
        print("[设备] 使用 MaixCAM 摄像头")
    except Exception:
        print("[设备] 未检测到 maix camera，退化为样例图轮询")

    guard = FusionGuard()
    prev = None
    while True:
        if cam:
            src = cam.read()
        else:
            pool = _find_val_dir()
            if not pool:
                time.sleep(1); continue
            src = pool[int(time.time()) % len(pool)]

        fall, lying, normal, lying_box, fboxes, coco_person, n_objs = extract(
            m_coco, m_state, src, device=device)
        on_furn = (lying_box is not None) and on_furniture(lying_box, fboxes)

        st, conf, alert_type, changed = guard.update(
            fall, lying, normal, on_furn, coco_person)
        now = datetime.now()
        person = n_objs + (1 if coco_person and n_objs == 0 else 0)

        if screen:
            # 进入/解除报警时自动翻页
            if st == STATUS_ALARM and prev != STATUS_ALARM:
                # 报警：写报警类型+置信度+时间，并自动切到报警页
                screen.alarm(alert_type, int(conf), now.hour, now.minute)
            elif st != STATUS_ALARM and prev == STATUS_ALARM:
                screen.back_to_main()   # 报警解除：状态置正常并回主状态页

            push_state(screen, st, alert_type, conf, person, now)
            if st == STATUS_LYING:
                hh, mm = guard.sleep_hm()
                screen.set_sleep(hh, mm)
            else:
                screen.set_sleep(0, 0)
            screen.poll()
        else:
            hh, mm = guard.sleep_hm()
            print(f"state={fusion.STATE_NAME[st]} person={person} sleep={hh}:{mm:02d}")

        prev = st
        time.sleep(0.2)


def _on_key(addr, value):
    name = {ADDR_KEY_MUTE: "消音", ADDR_KEY_ACK: "确认", ADDR_KEY_CALL: "呼叫"}.get(addr, "未知")
    print(f"[触摸按键] {name} (addr=0x{addr:04X}, val={value})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true", help="无硬件冒烟测试")
    ap.add_argument("--port", default="/dev/ttyS1", help="串口设备（PC 填 COM3）")
    ap.add_argument("--device", default="cpu",
                    help="推理设备: cpu / 0 / 0,1（默认 cpu，避免与后台训练抢显存）")
    args = ap.parse_args()
    if args.smoke:
        run_smoke(device=args.device)
    else:
        run_device(args.port, device=args.device)
