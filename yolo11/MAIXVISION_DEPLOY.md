# 把 YOLO 部署到 MaixCAM（用 MaixVision IDE）

## 先理清四个名字（最容易混）
- **MaixCAM / MaixCAM Pro**：板子（硬件，带 NPU 算力）。你手上的是 **Pro**。
- **MaixVision**：你**电脑上装的开发 IDE 软件**（烧录/连板/传文件/跑代码）。你问的"移植到 MaixVision"指的就是它。
- **MaixPy**：板子里面的运行环境（runtime），代码实际跑在它上面。
- **MaixHub**：网页端，模型库 + 在线训练 + **在线模型转换**（最省事的一键转换）。

> 所谓"把 YOLO 移植到 MaixVision"，准确说法是：**在电脑上把 YOLO 训练/导出/转换成板子能跑的模型包，然后用 MaixVision IDE 把模型包传到板子、写几行 MaixPy 代码跑起来。** 模型文件上的是板子，MaixVision 只是操作台。

---

## 一、你（在电脑上）需要准备的东西 —— 清单

| # | 准备项 | 状态/做法 | 说明 |
|---|--------|-----------|------|
| 1 | 训练好的 `.pt` 权重 | 我们 `yolo11` 环境正在做 | 交通 9 类 / 人物姿态 都行 |
| 2 | 导出 ONNX | `export_for_maixcam.py` | `imgsz` 是**高,宽**、`opset=17`、`simplify=True`、`dynamic=False` |
| 3 | 转换 ONNX → `.cvimodel` + `.mud`（模型包） | **见下方"转换路线"** | 这是关键一步 |
| 4 | 安装 **MaixVision IDE**（电脑端） | 下载安装 | wiki.sipeed.com/maixvision |
| 5 | 板子固件 / MaixPy runtime 就绪 | 板子设置里更新 | 建议 MaixPy ≥ 4.9.3（OBB/Pose 需要） |
| 6 | MaixVision 里传模型包 + 跑代码 | 见下方"MaixVision 侧操作" | 几行 MaixPy 代码 |

---

## 二、转换路线（第 3 步，决定你走哪条）

板子的 NPU 只认 `.cvimodel` 这个量化格式，普通 `.onnx` 直接扔上去跑不了。转换二选一：

### 路线 A：MaixHub 网页转换（推荐，零安装）
- 打开 https://maixhub.com → 模型转换
- 上传你的 `best.onnx` + **20~100 张同场景校准图**（随机抽训练图即可）
- 参数：设备 = **MaixCAM Pro** / 模型类型 = **YOLO11** / 任务 = **检测(Detect)** / 输入尺寸 = **320×224**
- 一键等待 → 下载得到一个**模型包**（含 `.mud` + `.cvimodel`）
- ✅ 适合：**检测类（Detect）** —— 你的交通 9 类走这条最顺
- ❌ **不支持** 姿态(Pose)/分割(Seg)/OBB

### 路线 B：Docker 手动转换（Pose/Seg 必走）
- 拉镜像 `sophgo/tpuc_dev:latest`
- 挂载模型目录，把 ONNX 先转 MLIR → 校验校准 → 量化 INT8 → 出 `.cvimodel`
- YOLO11 需裁剪 `/model.23/dfl/conv/Conv_output_0` 等节点（具体见 `MAIXCAM_DEPLOY.md`）
- ✅ 适合：**姿态 coco8-pose**、分割、OBB，以及网页不支持的定制结构

---

## 三、MaixVision 侧操作（第 4~6 步）

### A. 装 MaixVision + 连板
- 下载安装 MaixVision IDE（wiki.sipeed.com/maixvision）
- USB-TypeC 连电脑，左下角"查找设备"连上板子
- 板子：设置 → WiFi 连同一局域网；设置 → 安装运行库 → 更新（确保 MaixPy ≥ 4.9.3）

### B. 传模型包（关键）
- 右侧"**设备文件管理器**" → 进 `/root/models`（这是**板子上**的目录，不是电脑）
- 把**同一个模型包里的 `.mud` 和 `.cvimodel` 一起上传**（不要改名、不要删文件）
- 记住 `.mud` 的路径，例如 `/root/models/apple.mud`
- ⚠️ 永远**不要**往板子 `/boot` 目录传任何东西（会搞坏系统）

### C. 写 / 跑代码
- 模型包若自带 `main.py` 优先运行，把里面的模型路径改成你的 `.mud`
- 否则贴官方 YOLO11 实时检测示例：

```python
from maix import app, camera, display, image, nn

MODEL = "/root/models/apple.mud"          # ← 改成你上传的 .mud 路径
detector = nn.YOLO11(model=MODEL)
cam = camera.Camera(detector.input_width(), detector.input_height(), detector.input_format())
disp = display.Display()

while not app.need_exit():
    img = cam.read()
    objects = detector.detect(img, conf_th=0.5, iou_th=0.45)
    for obj in objects:
        img.draw_rect(obj.x, obj.y, obj.w, obj.h, color=image.COLOR_RED)
        name = detector.labels[obj.class_id]
        img.draw_string(obj.x, obj.y, f"{name}: {obj.score:.2f}", color=image.COLOR_RED)
    disp.show(img)
```

- 非 YOLO11 只改一行：`nn.YOLO26(...)` / `nn.YOLOv8(...)` / `nn.YOLOv5(...)`
- 点 MaixVision 左下角"运行"按钮即可看到摄像头实时检测

### D.（可选）开机自启
- 左侧"打包"成 app → 安装；在 `/maixapp/auto_start.txt` 写入 app 名即可断电自启

---

## 四、和你现在进度的对接

| 你想上板的东西 | 训练 | 导出 | 转换路线 | MaixVision 跑 |
|----------------|------|------|----------|---------------|
| 交通 9 类（Detect） | `train_custom.py` | `export_for_maixcam.py` | **A 网页转换** | ✅ 最顺 |
| 人物姿态 coco8-pose（Pose） | `pose_scripts/train_pose.py` | 同上(改 pose 模型) | **B Docker 手转** | ✅ 网页不支持 Pose |
| 想先试水 | —— | 直接用教程现成 `yolo11n.onnx` | **A 网页转换** | ✅ 最快验证 |

---

## 五、避坑清单
- `.mud` 里的 `labels` 顺序必须和训练 `data.yaml` 的 `names` **完全一致**，否则框出来的名字会乱
- 输入尺寸 `320×224` 是 **高,宽** 顺序，导出和转换两边必须一致
- 校准图要**贴近真实场景**（光照/背景/距离），否则量化后精度掉得多
- OBB / Pose 需要板子 MaixPy ≥ 4.9.3，老版本会报 `get_obb_points` 不存在
- 传模型时 `.mud` 和 `.cvimodel` 必须**同包一起传**，缺一个都加载不了
