#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
温馨版迪文屏 HMI 素材生成（800×480，适配 EKT043-EDU / DW-TPC043）
三页结构: 主状态页(P0) / 报警页(P1) / 睡眠监控页(P2)
变量地址与 dwin_serial.py / maixcam_deploy/dgus.py 完全一致:
  0x1000 状态(0正常/1卧床/2报警/3空房)  0x1001 报警类型(0无/1跌倒/2烟雾/3高温)
  0x1002 人数  0x1003/04 事件时分  0x1005 置信度
  0x1007/08 睡眠时长时分  0x1009 烟雾  0x100A 温度
  0x1100/01/02 触摸键(消音/确认/呼叫)  0x0084 页面切换
用 D:/Yolo/Picture 里的暖色插画。输出: D:/Yolo/dwin_proto/hmi_assets_warm/
"""
import os
from PIL import Image, ImageDraw, ImageFont, ImageOps

SRC = r"D:/Yolo/Picture"
OUT = r"D:/Yolo/dwin_proto/hmi_assets_warm"
W, H = 800, 480
os.makedirs(OUT, exist_ok=True)

# ---------- 暖色主题 ----------
CREAM   = (255, 247, 235)
CREAM_D = (250, 235, 214)
ORANGE  = (242, 166, 90)
ORANGE_D= (226, 138, 66)
TEAL    = (111, 184, 168)
TEAL_D  = (62, 142, 126)
INK     = (90, 70, 54)
INK2    = (138, 116, 102)
RED_S   = (214, 90, 78)
WHITE   = (255, 255, 255)

F_REG = r"C:/Windows/Fonts/msyh.ttc"
F_BOLD = r"C:/Windows/Fonts/msyhbd.ttc"
if not os.path.exists(F_BOLD):
    F_BOLD = F_REG

def font(px, bold=False):
    return ImageFont.truetype(F_BOLD if bold else F_REG, px)

def rr(d, box, r, **kw):
    d.rounded_rectangle(box, radius=r, **kw)

def crop_fill(img, w, h):
    return ImageOps.fit(img, (w, h), Image.LANCZOS)

IMG_COUPLE = Image.open(os.path.join(SRC, "BHJCCJDJGAAJH-62sBAhKucV.png")).convert("RGB")
_img_cat = Image.open(os.path.join(SRC, "BHJCCJDJGJJJG-LNxtmQy4lF.png")).convert("RGB")
_w, _h = _img_cat.size
IMG_CAT = _img_cat.crop((0, 0, _w, int(_h * 0.46)))
IMG_PARK = Image.open(os.path.join(SRC, "BHJCCJDJIEBCJ-NeWQ0lYj7B.png")).convert("RGB")


def draw_heart(d, cx, cy, s, fill):
    r = s // 2
    d.ellipse([cx - s, cy - r - s // 4, cx, cy - s // 4], fill=fill)
    d.ellipse([cx, cy - r - s // 4, cx + s, cy - s // 4], fill=fill)
    d.polygon([(cx - s, cy - s // 3), (cx + s, cy - s // 3), (cx, cy + r)], fill=fill)


def warm_bg():
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        c = tuple(int(CREAM[i] + (CREAM_D[i] - CREAM[i]) * t) for i in range(3))
        d.line([(0, y), (W, y)], fill=c)
    return img, d


def rounded_mask_img(img, radius):
    m = Image.new("L", img.size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, img.size[0]-1, img.size[1]-1], radius, fill=255)
    out = img.convert("RGBA")
    out.putalpha(m)
    return out


# ================= P0 主状态页 =================
img, d = warm_bg()

# 顶部品牌条
rr(d, (24, 20, 776, 92), 20, fill=WHITE, outline=ORANGE, width=2)
d.ellipse([40, 32, 88, 80], fill=(255, 233, 213), outline=ORANGE, width=2)
draw_heart(d, 64, 56, 13, ORANGE_D)
d.text((104, 34), "颐养社区 · 守护家中", font=font(30, True), fill=INK)
d.text((106, 68), "跌倒监测 · 温度 · 烟雾", font=font(17), fill=INK2)

# 左侧：当前状态大卡 + 变量图标位(0x1000)
rr(d, (24, 116, 372, 306), 24, fill=WHITE, outline=(240, 224, 205), width=2)
d.text((198, 142), "当前状态", font=font(20), fill=INK2, anchor="mm")
d.rounded_rectangle((98, 162, 298, 288), 18, outline=(245, 232, 216), width=2)
d.text((198, 225), "图标变量 0x1000", font=font(15), fill=(210, 195, 180), anchor="mm")

# 右侧 2x2 检测状态卡
def mini_card(box, title, addr, val="--"):
    rr(d, box, 18, fill=WHITE, outline=(240, 224, 205), width=2)
    d.text(((box[0]+box[2])//2, box[1]+28), title, font=font(18), fill=INK2, anchor="mm")
    d.text(((box[0]+box[2])//2, box[1]+66), val, font=font(36, True), fill=TEAL_D, anchor="mm")
    d.text((box[2]-14, box[3]-20), addr, font=font(13), fill=(200, 185, 170), anchor="rm")

mini_card((392, 116, 584, 210), "烟雾",   "0x1009", "--")
mini_card((596, 116, 776, 210), "温度",   "0x100A", "--")
mini_card((392, 220, 584, 306), "家中人数", "0x1002", "0")
mini_card((596, 220, 776, 306), "事件时间", "0x1003/04", "--:--")

# 底部：睡眠监控按钮 + 提示
rr(d, (24, 324, 300, 440), 22, fill=ORANGE)
d.text((162, 382), "睡眠监控 ›", font=font(30, True), fill=WHITE, anchor="mm")  # DGUS 翻页键 -> P2
rr(d, (316, 324, 776, 440), 18, fill=WHITE, outline=(240, 224, 205), width=2)
d.text((350, 360), "提示", font=font(18, True), fill=ORANGE_D)
d.text((350, 392), "检测到跌倒 / 烟雾 / 高温时", font=font(16), fill=INK2)
d.text((350, 416), "将自动弹出报警页，请及时处理", font=font(16), fill=INK2)

img.save(os.path.join(OUT, "page0_main.jpg"), quality=92)
print("page0_main.jpg 完成")

# ================= P1 报警页 =================
img = Image.new("RGB", (W, H))
d = ImageDraw.Draw(img)
for y in range(H):
    t = y / H
    c = tuple(int((255, 236, 228)[i] + ((250, 214, 200)[i] - (255, 236, 228)[i]) * t) for i in range(3))
    d.line([(0, y), (W, y)], fill=c)

rr(d, (24, 20, 776, 104), 20, fill=(255, 255, 255), outline=RED_S, width=3)
d.text((64, 34), "检测到危险！", font=font(38, True), fill=RED_S)
d.text((66, 78), "请立即上前查看并确认", font=font(17), fill=INK2)
d.ellipse([700, 34, 752, 86], fill=RED_S)
d.text((726, 60), "!", font=font(34, True), fill=WHITE, anchor="mm")

# 危险类型：图标变量(0x1001) 占 (60,140)-(300,300)，下方提示切 3 态
rr(d, (24, 126, 360, 312), 22, fill=WHITE, outline=(240, 214, 205), width=2)
d.text((192, 152), "危险类型", font=font(18), fill=INK2, anchor="mm")
d.rounded_rectangle((92, 178, 292, 298), 18, outline=(245, 214, 205), width=2)
d.text((192, 238), "图标变量 0x1001", font=font(15), fill=(210, 195, 180), anchor="mm")

# 右侧信息卡
rr(d, (384, 126, 776, 312), 22, fill=WHITE, outline=(240, 214, 205), width=2)
d.text((410, 154), "事件置信度", font=font(18), fill=INK2)
d.text((410, 222), "0%", font=font(52, True), fill=RED_S)                     # 0x1005
d.text((600, 154), "发生时间", font=font(18), fill=INK2)
d.text((600, 222), "--:--", font=font(48, True), fill=INK)                    # 0x1003/04

# 底部三按钮（触摸热区 0x1100/0x1101/0x1102）
btns = [("消音", (384, 332, 520, 438), ORANGE),
        ("确 认", (536, 332, 672, 438), TEAL),
        ("呼叫", (688, 332, 776, 438), RED_S)]
for txt, box, col in btns:
    rr(d, box, 24, fill=col)
    d.text(((box[0]+box[2])//2, (box[1]+box[3])//2), txt,
           font=font(30, True), fill=WHITE, anchor="mm")

img.save(os.path.join(OUT, "page1_alarm.jpg"), quality=92)
print("page1_alarm.jpg 完成")

# ================= P2 睡眠监控页 =================
img, d = warm_bg()

# 左侧温馨插画（奶奶猫，居家陪伴感）
art = crop_fill(IMG_CAT, 300, H)
m = Image.new("L", art.size, 0)
ImageDraw.Draw(m).rounded_rectangle([-40, 0, art.size[0]-1, art.size[1]-1], 36, fill=255)
art.putalpha(m)
img.paste(art, (0, 0), art)

# 顶部标题
rr(d, (324, 20, 776, 88), 20, fill=WHITE, outline=TEAL, width=2)
d.text((352, 38), "睡眠监控", font=font(30, True), fill=TEAL_D)
d.text((352, 56), "安心休息，时长自动记录", font=font(16), fill=INK2)

# 大号睡眠时长 HH:MM（0x1007 时 / 0x1008 分）
d.text((550, 150), "本次睡眠时长", font=font(20), fill=INK2, anchor="mm")
d.text((520, 250), "00", font=font(110, True), fill=TEAL_D, anchor="mm")    # 0x1007 时
d.text((550, 262), "时", font=font(26), fill=INK2, anchor="mm")
d.text((660, 240), ":", font=font(80, True), fill=INK2, anchor="mm")
d.text((720, 250), "00", font=font(110, True), fill=TEAL_D, anchor="mm")    # 0x1008 分
d.text((750, 262), "分", font=font(26), fill=INK2, anchor="mm")
d.text((550, 340), "（数据变量 0x1007 / 0x1008）", font=font(15), fill=(200, 185, 170), anchor="mm")

# 底部返回主页按钮（DGUS 翻页键 -> P0）
rr(d, (324, 372, 776, 448), 22, fill=ORANGE)
d.text((550, 410), "‹ 返回主页", font=font(30, True), fill=WHITE, anchor="mm")

img.save(os.path.join(OUT, "page2_sleep.jpg"), quality=92)
print("page2_sleep.jpg 完成")

# ================= 四态状态图标 status_0~3（0x1000 用） =================
# 尺寸 200×126，暖色圆角卡，DGUS 图标变量按 0x1000 的值 0/1/2/3 切换
states = [
    ("正常",    (91, 174, 111), "●"),
    ("卧床",    (217, 131, 36), "▮"),
    ("报警",    (214, 69, 69),  "■"),
    ("空房",    (168, 152, 138), "○"),
]
for i, (txt, col, mark) in enumerate(states):
    ic = Image.new("RGB", (200, 126), WHITE)
    dc = ImageDraw.Draw(ic)
    dc.rounded_rectangle([0, 0, 199, 125], 20, fill=col)
    dc.ellipse([22, 40, 62, 80], fill=WHITE)
    dc.text((42, 60), mark, font=font(24, True), fill=col, anchor="mm")
    dc.text((78, 63), txt, font=font(40, True), fill=WHITE, anchor="lm")
    ic.save(os.path.join(OUT, f"status_{i}.jpg"), quality=95)
    print(f"status_{i}.jpg 完成")

# ================= 报警类型图标 alert_1~3（0x1001 用） =================
alerts = [
    ("跌倒", (214, 69, 69)),
    ("烟雾", (120, 120, 130)),
    ("高温", (226, 138, 66)),
]
for i, (txt, col) in enumerate(alerts, start=1):
    ic = Image.new("RGB", (200, 120), WHITE)
    dc = ImageDraw.Draw(ic)
    dc.rounded_rectangle([0, 0, 199, 119], 20, fill=col)
    dc.text((100, 60), txt, font=font(44, True), fill=WHITE, anchor="mm")
    ic.save(os.path.join(OUT, f"alert_{i}.jpg"), quality=95)
    print(f"alert_{i}.jpg 完成")

print("\n全部素材输出到:", OUT)
