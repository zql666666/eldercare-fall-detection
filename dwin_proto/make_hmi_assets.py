#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_hmi_assets.py — 生成迪文屏 EKT043-EDU (800x480) HMI 工程素材
输出：
  hmi_assets/page0_main.jpg   主状态页背景
  hmi_assets/page1_alarm.jpg  报警页背景
  hmi_assets/page2_setting.jpg 设置页背景
  hmi_assets/status_0.jpg~3.jpg  状态变量图标(正常/预警/报警/离线) — 绑定 0x1000
所有动态文字/数字由 DGUS 控件叠加（见 HMI_BUILD_GUIDE.md），背景只放静态chrome。
"""
import os, sys
from PIL import Image, ImageDraw, ImageFont

OUT = r"D:/Yolo/dwin_proto/hmi_assets"
W, H = 800, 480
os.makedirs(OUT, exist_ok=True)

# ---------- 字体 ----------
def find_font():
    cands = [
        r"C:/Windows/Fonts/msyh.ttc",
        r"C:/Windows/Fonts/msyhbd.ttc",
        r"C:/Windows/Fonts/simhei.ttf",
        r"C:/Windows/Fonts/simsun.ttc",
        r"C:/Windows/Fonts/Deng.ttf",
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return None

_FONT = find_font()
def font(px, bold=False):
    if _FONT and _FONT.endswith(".ttc"):
        return ImageFont.truetype(_FONT, px, index=1 if bold else 0)
    if _FONT:
        return ImageFont.truetype(_FONT, px)
    return ImageFont.load_default()

# ---------- 绘制工具 ----------
def bg_gradient(w, h, top, bottom):
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        r = int(top[0] + (bottom[0]-top[0])*t)
        g = int(top[1] + (bottom[1]-top[1])*t)
        b = int(top[2] + (bottom[2]-top[2])*t)
        d.line([(0,y),(w,y)], fill=(r,g,b))
    return img, d

def rrect(d, box, radius, fill=None, outline=None, width=3):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)

def center(d, xy, text, fnt, fill):
    l, t = d.textbbox((0,0), text, font=fnt)[2:]
    x = xy[0]-l/2; y = xy[1]-t/2
    d.text((x,y), text, font=fnt, fill=fill)

def text(d, xy, s, font=None, fill=None, anchor=None):
    if anchor:
        d.text(xy, s, font=font, fill=fill, anchor=anchor)
    else:
        d.text(xy, s, font=font, fill=fill)

# 主题色
NAVY=(13,32,41); NAVY2=(20,52,64); TEAL=(38,198,180); TEAL_D=(19,140,126)
RED=(229,57,53); AMBER=(255,179,0); GREEN=(67,198,153); GREY=(150,170,178)
WHITE=(240,250,252)

# ---------- P0 主状态页 ----------
def make_main():
    img, d = bg_gradient(W,H, NAVY, NAVY2)
    # 顶部品牌条
    rrect(d,(20,18,780,86),18, fill=(16,40,48), outline=TEAL, width=2)
    d.ellipse([36,26,94,84], fill=TEAL_D)
    d.text((65,55), "养", font=font(38,True), fill=WHITE, anchor="mm")
    text(d,(108,28), "智慧养老 · 跌倒监测终端", font=font(34,True), fill=WHITE)
    text(d,(110,62), "AI 视觉守护 · 实时本地推理", font=font(18), fill=TEAL)
    text(d,(700,52), "● 在线", font=font(22,True), fill=GREEN, anchor="mm")

    # 左：状态徽标占位（动态：变量图标 0x1000 叠加于此区域中央）
    rrect(d,(50,120,350,430),26, fill=(10,26,32), outline=TEAL, width=3)
    text(d,(200,152), "系统状态", font=font(26,True), fill=GREY, anchor="mm")
    # 变量图标 status_*.jpg (300x150) 放置中心约 (200,290)

    # 右：信息卡（不与左侧重叠）
    cards=[("监测人数","数据变量 0x1002",(390,120,780,215)),
           ("最近事件","数据变量 0x1003 / 0x1004",(390,230,780,325)),
           ("通信状态","串口 115200 / 8N1",(390,340,780,430))]
    for t,sub,box in cards:
        rrect(d,box,16, fill=(18,44,52), outline=(40,70,80), width=2)
        text(d,(box[0]+22,box[1]+20), t, font=font(26,True), fill=WHITE)
        text(d,(box[0]+22,box[1]+64), sub, font=font(18), fill=TEAL)

    text(d,(400,458), "检测到跌倒将自动跳转报警页", font=font(18), fill=GREY, anchor="mm")
    img.save(os.path.join(OUT,"page0_main.jpg"), quality=92)
    print("page0_main.jpg 完成")

# ---------- P1 报警页 ----------
def make_alarm():
    img, d = bg_gradient(W,H,(60,12,12),(30,8,8))
    rrect(d,(20,18,780,86),18, fill=(90,20,20), outline=RED, width=2)
    # 警告三角（手绘，避免字体缺 ⚠ 字形）
    d.polygon([(38,68),(58,30),(78,68)], outline=RED, width=4)
    d.text((58,54), "!", font=font(22,True), fill=RED, anchor="mm")
    text(d,(92,28), "安全警报", font=font(36,True), fill=WHITE)
    text(d,(94,66), "FALL DETECTED", font=font(20), fill=(255,180,180))
    text(d,(690,52), "● 报警", font=font(22,True), fill=RED, anchor="mm")

    # 大警示语
    text(d,(400,170), "检测到摔倒！", font=font(60,True), fill=WHITE, anchor="mm")
    rrect(d,(120,210,680,300),20, fill=(40,10,10), outline=RED, width=3)
    text(d,(160,232), "置信度", font=font(24,True), fill=(255,180,180))
    text(d,(620,232), "数据变量 0x1005", font=font(18), fill=(200,120,120), anchor="mm")
    text(d,(160,262), "发生时间", font=font(24,True), fill=(255,180,180))
    text(d,(620,262), "变量 0x1003:0x1004", font=font(18), fill=(200,120,120), anchor="mm")

    # 三个触摸按钮（透明触摸区叠加在底部，标签已画好）
    btns=[("消音",(80,330,290,420),AMBER),
          ("确认",(305,330,495,420),TEAL),
          ("呼叫家属",(510,330,720,420),RED)]
    for lab,box,col in btns:
        rrect(d,box,18, fill=(30,30,30), outline=col, width=3)
        center(d,((box[0]+box[2])//2,(box[1]+box[3])//2), lab, font(28,True), col)
    text(d,(400,448), "请尽快确认老人状态", font=font(18), fill=(255,180,180), anchor="mm")
    img.save(os.path.join(OUT,"page1_alarm.jpg"), quality=92)
    print("page1_alarm.jpg 完成")

# ---------- P2 设置页 ----------
def make_setting():
    img, d = bg_gradient(W,H, NAVY, NAVY2)
    rrect(d,(20,18,780,86),18, fill=(16,40,48), outline=TEAL, width=2)
    text(d,(40,30), "系统设置", font=font(36,True), fill=WHITE)
    text(d,(40,66), "SETTINGS", font=font(20), fill=TEAL)

    rows=[("灵敏度","低 / 中 / 高 (本地可调)",(120,140,400,210)),
          ("报警音量","0 - 100",(120,230,400,300)),
          ("系统时间","自动 / 手动",(120,320,400,390))]
    for t,sub,box in rows:
        rrect(d,box,16, fill=(18,44,52), outline=(40,70,80), width=2)
        text(d,(box[0]+18,box[1]+18), t, font=font(26,True), fill=WHITE)
        text(d,(box[0]+18,box[1]+58), sub, font=font(18), fill=TEAL)
        # +/- 触摸区（透明）在右侧，留出边距不贴边
        rrect(d,(box[2]-100,box[1]+18,box[2]-24,box[3]-18),12, outline=TEAL, width=2)
        center(d,((box[2]-100+box[2]-24)//2,(box[1]+box[3])//2), "调节", font(22,True), TEAL)

    text(d,(400,440), "设置项保存在本机，无需联网", font=font(18), fill=GREY, anchor="mm")
    img.save(os.path.join(OUT,"page2_setting.jpg"), quality=92)
    print("page2_setting.jpg 完成")

# ---------- 状态变量图标 (变量图标 0x1000) ----------
STATUS=[("status_0",GREEN,"正常"),("status_1",AMBER,"预警"),
        ("status_2",RED,"报警"),("status_3",GREY,"离线")]
def make_status_icons():
    sw,sh=300,150
    for fn,col,lab in STATUS:
        im=Image.new("RGB",(sw,sh),(10,26,32))
        dd=ImageDraw.Draw(im)
        rrect(dd,(6,6,sw-6,sh-6),22, fill=(14,34,40), outline=col, width=4)
        dd.ellipse([30,45,90,105], fill=col)
        text(dd,(60,75), "!", font=font(40,True), fill=(10,26,32), anchor="mm")
        text(dd,(180,75), lab, font=font(56,True), fill=col, anchor="mm")
        im.save(os.path.join(OUT,fn+".jpg"), quality=92)
        print(fn+".jpg 完成")

if __name__=="__main__":
    make_main(); make_alarm(); make_setting(); make_status_icons()
    print("全部 HMI 素材已生成 ->", OUT)
