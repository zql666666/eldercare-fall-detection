# -*- coding: utf-8 -*-
"""
fusion.py — 双模型融合决策（纯 Python，零硬件依赖）

被两处共用以避免逻辑漂移：
  - MaixCAM 上板程序  maixcam_deploy/main.py
  - PC 端端到端验证   dwin_proto/yolo_to_dwin_demo.py

融合规则（场景感知：用"家具"区分睡觉与跌倒）:
  · 直接判 fall                       -> 报警(2)
  · 横躺 且 压在床/椅/沙发框内         -> 卧床/睡眠中(1) 不报警, 计睡眠时长
  · 横躺 且 不在家具上(即地板)         -> 报警(2)  <-- 关键区分
  · 直立/活动                          -> 正常(0)
  · 两模型都无人                       -> 空房间(3)

四态状态码写入迪文屏 0x1000:
  0 = 正常活动  1 = 卧床/睡眠中  2 = 报警  3 = 空房间/无人
"""
import time

# ---- 四态 ----
STATUS_NORMAL = 0
STATUS_LYING  = 1
STATUS_ALARM  = 2
STATUS_EMPTY  = 3
# 语义别名：融合主循环里"跌倒"就是报警状态
STATUS_FALL = STATUS_ALARM

# ---- 报警类型（写 0x1001）----
ALERT_NONE  = 0
ALERT_FALL  = 1
ALERT_SMOKE = 2
ALERT_TEMP  = 3

# ---- COCO 类别号（Model 1 家具/人体）----
COCO_PERSON = 0
COCO_CHAIR  = 56
COCO_COUCH  = 57
COCO_BED    = 59
FURNITURE_IDS = (COCO_CHAIR, COCO_COUCH, COCO_BED)

# ---- 自训三分类类别号（Model 2 人态）----
FALL_CLASS   = 0
LYING_CLASS  = 1
NORMAL_CLASS = 2

# ---- 阈值 / 去抖帧数 ----
CONF_TH    = 0.50
FURN_CONF  = 0.40
IOU_TH     = 0.45
FALL_NEED  = 3      # 连续 N 帧跌倒 -> 报警
LYING_NEED = 4      # 连续 N 帧卧床(在家具上) -> 卧床, 开始睡眠计时
EMPTY_NEED = 8      # 连续 N 帧无人 -> 空房间

STATE_NAME = {
    STATUS_NORMAL: "正常活动",
    STATUS_LYING:  "卧床/睡眠中",
    STATUS_ALARM:  "报警",
    STATUS_EMPTY:  "空房间/无人",
}
ALERT_NAME = {
    ALERT_NONE:  "无",
    ALERT_FALL:  "跌倒",
    ALERT_SMOKE: "烟雾",
    ALERT_TEMP:  "高温",
}


def iou(a, b):
    """a,b 为 (x, y, w, h)，返回 IoU"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix, iy = max(ax, bx), max(ay, by)
    ix2, iy2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0, ix2 - ix), max(0, iy2 - iy)
    inter = iw * ih
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union


def on_furniture(pbox, fboxes):
    """人框是否压在家具(床/椅/沙发)上：中心点落入 或 IoU >= 0.10"""
    if not fboxes:
        return False
    px, py, pw, ph = pbox
    cx, cy = px + pw / 2.0, py + ph / 2.0
    for f in fboxes:
        fx, fy, fw, fh = f
        if fx <= cx <= fx + fw and fy <= cy <= fy + fh:
            return True
        if iou(pbox, f) >= 0.10:
            return True
    return False


def sleep_hm(seconds):
    """睡眠秒数 -> (时, 分)"""
    seconds = max(0, int(seconds))
    return seconds // 3600, (seconds % 3600) // 60


class FusionGuard:
    """去抖 + 状态保持 + 睡眠计时（上板与 PC 共用）"""

    def __init__(self):
        self.fall_cnt = 0
        self.lying_cnt = 0
        self.empty_cnt = 0
        self.state = STATUS_NORMAL
        self.sleep_start = None

    def update(self, fall_score, lying_score, normal_score,
               lying_on_furniture, coco_person, now=None):
        """传入各分支最高置信度（无人则为 None）。
        返回 (state, conf, alert_type, changed)"""
        now = now if now is not None else time.time()

        # ---- 本帧事件：场景感知融合 ----
        if fall_score is not None:
            event = STATUS_ALARM                       # 模型直接判跌倒
        elif lying_score is not None:
            # 横躺：压在家具上=卧床休息；不在家具上(地板)=跌倒
            event = STATUS_LYING if lying_on_furniture else STATUS_ALARM
        elif normal_score is not None:
            event = STATUS_NORMAL
        elif coco_person:
            event = STATUS_NORMAL                      # COCO 看到人但人态未分类, 保守当正常
        else:
            event = STATUS_EMPTY

        # ---- 去抖 ----
        if event == STATUS_ALARM:
            self.fall_cnt += 1
            self.lying_cnt = 0
            self.empty_cnt = 0
        elif event == STATUS_LYING:
            self.lying_cnt += 1
            self.fall_cnt = 0
            self.empty_cnt = 0
        elif event == STATUS_EMPTY:
            self.empty_cnt += 1
            self.fall_cnt = 0
            self.lying_cnt = 0
        else:
            self.fall_cnt = 0
            self.lying_cnt = 0
            self.empty_cnt = 0

        if self.fall_cnt >= FALL_NEED:
            new_state = STATUS_ALARM
        elif self.lying_cnt >= LYING_NEED:
            new_state = STATUS_LYING
        elif self.empty_cnt >= EMPTY_NEED:
            new_state = STATUS_EMPTY
        else:
            new_state = STATUS_NORMAL

        changed = (new_state != self.state)

        # ---- 睡眠计时 ----
        if new_state == STATUS_LYING and self.sleep_start is None:
            self.sleep_start = now                     # 进入卧床 -> 开始计时
        elif new_state != STATUS_LYING and self.sleep_start is not None:
            self.sleep_start = None                    # 离床/报警 -> 清零

        # ---- 置信度 / 报警类型 ----
        conf = 0.0
        alert_type = ALERT_NONE
        if new_state == STATUS_ALARM:
            if fall_score is not None:
                conf = fall_score * 100.0
            elif lying_score is not None:
                conf = lying_score * 100.0
            alert_type = ALERT_FALL
        elif new_state == STATUS_LYING:
            conf = (lying_score or 0.0) * 100.0

        self.state = new_state
        return new_state, conf, alert_type, changed

    def sleep_hm(self, now=None):
        """当前睡眠时长 (时, 分)；未在睡眠中返回 (0, 0)"""
        if self.sleep_start is None:
            return 0, 0
        return sleep_hm((now or time.time()) - self.sleep_start)

    def force_normal(self):
        """强制复位为"正常"（屏上按"确认"键后调用），清空去抖与睡眠计时"""
        self.fall_cnt = 0
        self.lying_cnt = 0
        self.empty_cnt = 0
        self.state = STATUS_NORMAL
        self.sleep_start = None
        return self.state


# ======================= 自检（PC 上可直接跑） =======================
def run_selftest():
    print("== fusion 融合决策自检 ==")
    g = FusionGuard()
    ok = True

    def step(label, fall, lying, normal, on_furn, person, want):
        nonlocal ok
        st, conf, alt, changed = g.update(fall, lying, normal, on_furn, person)
        for _ in range(9):          # 连打若干帧让去抖稳定
            st, conf, alt, changed = g.update(fall, lying, normal, on_furn, person)
        good = (st == want)
        ok = ok and good
        print("  %-34s -> %-12s 期望%-12s [%s]" %
              (label, STATE_NAME[st], STATE_NAME[want], "OK" if good else "FAIL"))

    step("直立活动",           None, None, 0.80, False, True,  STATUS_NORMAL)
    step("横躺且在床(家具)上", None, 0.80, None, True,  True,   STATUS_LYING)
    step("横躺但在地板(非家具)", None, 0.80, None, False, True, STATUS_ALARM)
    step("模型直接判跌倒",     0.85, None, None, False, True,   STATUS_ALARM)
    step("无人",              None, None, None, False, False,  STATUS_EMPTY)
    print("  去抖: 跌倒需%d帧 / 卧床需%d帧 / 空房需%d帧" % (FALL_NEED, LYING_NEED, EMPTY_NEED))
    print("== %s ==" % ("全部通过" if ok else "存在失败"))
    return ok


if __name__ == "__main__":
    run_selftest()
