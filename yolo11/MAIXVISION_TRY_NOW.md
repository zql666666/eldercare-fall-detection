# 立刻试：用现成 yolo11n.onnx 移植到 MaixVision

## 关键发现（已用 onnx 库验证）
`D:/Yolo/YOLO学习+部署ALL-IN-ONE/.../ultralytics-main-v26/yolo11n.onnx` 实际结构：
- ✅ **YOLO11 Detect** 模型（COCO 80 类）
- ✅ 输入尺寸 **224×320（高×宽）** —— 正好是 MaixCAM 原生尺寸，**无需重新导出**
- ✅ 单输出 `output0` 形状 `[1, 84, 1470]`（84 = 4 框 + 80 类），标准 YOLO11 检测头
- 已复制到 `D:/Yolo/yolo11/yolo11n.onnx`

## 你只需做 3 步（全在网页/IDE 里点，不用写训练代码）

### 第 1 步：MaixHub 网页转换（生成板子模型包 .mud + .cvimodel）
1. 打开 https://maixhub.com → 模型转换 / 模型部署
2. 上传 `D:/Yolo/yolo11/yolo11n.onnx`
3. 上传校准图：用我准备好的 `D:/Yolo/maixcam_calib/`（20 张真实交通场景图，已够用）
4. 参数填：
   - 设备：**MaixCAM Pro**
   - 模型类型：**YOLO11**
   - 任务：**检测 Detect**
   - 输入尺寸：**320 × 224**
5. 点转换 → 下载得到模型包（含 `xxx.mud` + `xxx.cvimodel`）

> ⚠️ 这一步需要你自己的 MaixHub 账号（免费注册）。我无法代点，因为要登录你的账号。

### 第 2 步：装 MaixVision + 连板
1. 下载安装 MaixVision IDE（wiki.sipeed.com/maixvision）
2. 板子 USB-TypeC 连电脑，左下角"查找设备"连上
3. 板子：设置 → WiFi 连同一局域网；设置 → 安装运行库 → 更新

### 第 3 步：传模型包 + 跑（在 MaixVision 里）
1. 右侧"设备文件管理器" → 进 `/root/models`（板子上的目录，不是电脑）
2. 把下载的 `.mud` 和 `.cvimodel` **一起上传**（别改名/删文件）
3. 新建 `main.py`，粘贴下面代码，把 MODEL 改成你的 `.mud` 路径：
```python
from maix import app, camera, display, image, nn
MODEL = "/root/models/yolo11n.mud"   # ← 改成你上传的 .mud 文件名
detector = nn.YOLO11(model=MODEL)
cam = camera.Camera(detector.input_width(), detector.input_height(), detector.input_format())
disp = display.Display()
while not app.need_exit():
    img = cam.read()
    objs = detector.detect(img, conf_th=0.5, iou_th=0.45)
    for obj in objs:
        img.draw_rect(obj.x, obj.y, obj.w, obj.h, color=image.COLOR_RED)
        img.draw_string(obj.x, obj.y, f"{detector.labels[obj.class_id]}: {obj.score:.2f}", color=image.COLOR_RED)
    disp.show(img)
```
4. 点左下角"运行" → 摄像头实时框出人/车/交通标志等 80 类物体

## 我已经帮你准备好的东西
- `D:/Yolo/yolo11/yolo11n.onnx` —— 验证过、尺寸正确的 ONNX
- `D:/Yolo/maixcam_calib/` —— 20 张校准图，直接上传用
- `D:/Yolo/yolo11/MAIXVISION_DEPLOY.md` —— 完整部署文档（Pose/OBB/自启等进阶）

## 注意事项
- 这个 `yolo11n.onnx` 是 **COCO 80 类通用检测**，不是你 datasets 的 9 类。要识别那 9 类（bus/traffic light/traffic sign/person/...），得先在你数据上训练再导出（yolo11 环境装好后会帮你做）。
- 转换必须走 **MaixHub 网页（你账号）** 或 **Docker（你机器没装 Docker）**，我无法代点。
- 永远别往板子 `/boot` 目录传任何东西（会搞坏系统）。
- OBB / Pose 需要板子 MaixPy ≥ 4.9.3。
