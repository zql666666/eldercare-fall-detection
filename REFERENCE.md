# 养老跌倒检测系统 — 工作空间总览与任务规划

> 最后更新：2026-10-18

---

## 一、项目简介

双模型场景感知跌倒检测系统，面向养老院/独居老人场景：

- **Model 1**（COCO yolo11n）：检测家具 + 人体，回答"环境里有什么"
- **Model 2**（自训 3 分类 yolo11n）：检测人态 fall/lying/normal，回答"人在干嘛"
- **融合决策**：用"人是否压在家具上"区分睡觉与跌倒，输出四态（正常/卧床/报警/空房）

端到端链路：**MaixCAM 摄像头 → 双模型推理 → 融合决策 → 迪文屏展示 + 服务端大屏**

---

## 二、工作空间结构

```
D:/Yolo/
├── maixcam_deploy/          ← MaixCAM 上板程序（最终部署到板子）
│   ├── main.py              ★ 主循环：双模型推理 + 融合决策 + 串口写屏 + 按键回调
│   ├── fusion.py            ★ 融合决策模块（PC端/上板端共用，消除逻辑漂移）
│   ├── dgus.py              ★ 迪文屏帧构造（MicroPython版，MaixPy 4.x 用）
│   ├── coco_furniture.onnx  (11MB) COCO 家具模型 ONNX（需转 .cvimodel）
│   ├── elderly_fall_3class.onnx (10MB) 自训3分类模型 ONNX（训练中途导出，待重导）
│   ├── coco_furniture.mud   MaixHub 模型描述文件（COCO家具）
│   ├── elderly_fall.mud     MaixHub 模型描述文件（旧二分类，待更新）
│   ├── export_onnx.py       ONNX 导出脚本
│   ├── export_coco.py       COCO 家具模型 ONNX 导出
│   ├── classes.txt           类别标签
│   └── MAIXCAM_DEPLOY.md    上板部署操作指南
│
├── dwin_proto/              ← PC 端迪文屏通信 + DGUS 工程配置
│   ├── dwin_serial.py       ★ PC 端迪文屏帧库（pyserial/原生串口双后端）
│   ├── yolo_to_dwin_demo.py ★ PC 端端到端验证（双模型推理→融合→写屏，复用fusion.py）
│   ├── DGUS_PROJECT_TEMPLATE.txt  DGUS Tool 界面搭建配置模板（3页+变量地址+控件坐标）
│   ├── HMI_BUILD_GUIDE.md   HMI 界面构建指南
│   ├── UNIFIED_SYSTEM_PLAN.md 统一管理系统规划
│   ├── make_hmi_assets.py   素材生成脚本（科技风）
│   ├── make_hmi_assets_warm.py 素材生成脚本（温馨风）
│   ├── hmi_assets/          素材图片目录（科技风）
│   └── hmi_assets_warm/     素材图片目录（温馨风）
│
├── server/                  ← 社区管理服务端 + 大屏
│   ├── community_server.py  ★ HTTP 服务端（零依赖，端口8800，SQLite）
│   ├── device_client.py     ★ MaixCAM 端上报客户端（零依赖，urllib）
│   ├── simulate_demo.py     模拟数据灌入演示脚本
│   ├── COMMUNITY_PLAN.md    服务端规划文档
│   ├── community.db         SQLite 数据库（运行时生成）
│   └── static/
│       ├── dashboard.html   ★ 温馨大屏（四态图标+睡眠时长+告警条+事件流水）
│       └── img/             大屏素材图片
│
├── yolo11/                  ← 模型训练 + 评估
│   ├── yolo11n.pt           COCO 预训练基座（官方）
│   ├── train_elderly_3class.py  ★ 3分类训练脚本（freeze=10, epochs=50, lr=0.0005）
│   ├── train_elderly.py     旧二分类训练脚本（fall/normal）
│   ├── test_elderly.py      验证评估脚本（mAP + 各类召回）
│   ├── export_for_maixcam.py MaixCAM 导出脚本
│   ├── predict_demo.py      推理演示脚本
│   ├── train_custom.py      通用自定义训练脚本
│   ├── test_custom.py       通用自定义评估脚本
│   └── runs/
│       └── elderly_fall_3class/  3分类训练产出目录
│           ├── weights/best.pt   当前最优权重（训练中持续更新）
│           ├── weights/last.pt   最后一轮权重
│           ├── results.csv       训练指标日志
│           ├── args.yaml         训练超参记录
│           └── *.jpg             训练样本可视化
│
├── datasets/elderly/        ← 数据集
│   ├── fall_3class/         ★ 3分类数据集（fall/lying/normal）
│   │   ├── data.yaml        数据集配置（nc=3）
│   │   ├── images/train/    训练集（4878 张）
│   │   ├── images/val/      验证集（1529 张）
│   │   ├── labels/train/    训练标签
│   │   └── labels/val/      验证标签
│   ├── fall_binary/         旧二分类数据集（fall/normal，6194+1529）
│   ├── build_3class.py      ★ 3分类数据集构建脚本（从多源聚合）
│   ├── build_fall_binary.py 二分类数据集构建脚本
│   ├── MANUAL_DOWNLOAD.md   手动下载数据集指南
│   ├── simuletic/           Simuletic 跌倒数据集（原始）
│   ├── uttej_fall/          Uttej 跌倒数据集（原始）
│   ├── widerface/           WiderFace 人脸数据集（辅助）
│   └── zenodo_insecure/     Zenodo 跌倒数据集（原始）
│
└── Picture/                 ← 打印素材（与核心项目无关）
    ├── A4打印页.html
    └── make_print_sheets.py
```

> 标 ★ 的文件是核心代码，日常开发重点修改对象。

---

## 三、核心模块说明

### 3.1 fusion.py — 融合决策（两端共用）

| 内容 | 说明 |
|------|------|
| 四态常量 | `STATUS_NORMAL=0` / `STATUS_LYING=1` / `STATUS_ALARM=2` / `STATUS_EMPTY=3` |
| 报警类型 | `ALERT_NONE=0` / `ALERT_FALL=1` / `ALERT_SMOKE=2` / `ALERT_TEMP=3` |
| COCO 类别 | `COCO_PERSON=0` / `FURNITURE_IDS=(56,57,59)` chair/couch/bed |
| 自训类别 | `FALL_CLASS=0` / `LYING_CLASS=1` / `NORMAL_CLASS=2` |
| 阈值 | `CONF_TH=0.50` / `FURN_CONF=0.40` / `IOU_TH=0.45` |
| 去抖帧数 | `FALL_NEED=3` / `LYING_NEED=4` / `EMPTY_NEED=8` |
| `FusionGuard` 类 | 去抖 + 状态保持 + 睡眠计时，`update()` 每帧调用 |
| `on_furniture()` | 判断人框是否压在家具上（中心点落入 或 IoU≥0.10） |
| `run_selftest()` | 5 条融合规则自检（PC 上可直接跑） |

**融合规则**：
- fall → 报警(2)
- lying + 在家具上 → 卧床(1)
- lying + 不在家具上 → 报警(2) ← **关键区分**
- normal → 正常(0)
- 无人 → 空房间(3)

### 3.2 dgus.py / dwin_serial.py — 迪文屏帧库（地址表一致）

| 变量地址 | 用途 | 两端一致性 |
|----------|------|-----------|
| `0x1000` | 四态状态 | ✅ |
| `0x1001` | 报警类型 | ✅ |
| `0x1002` | 人数 | ✅ |
| `0x1003/04` | 事件时分 | ✅ |
| `0x1005` | 置信度 0~100 | ✅ |
| `0x1006` | 静音标志 | ✅ |
| `0x1007/08` | 睡眠时长 时/分 | ✅ |
| `0x1009/0A` | 烟雾/温度 | ✅ |
| `0x0084` | 翻页寄存器 | ✅ |
| `0x1100/01/02` | 触摸键 消音/确认/呼叫 | ✅ |

### 3.3 community_server.py — 服务端

- 零依赖（纯 Python 标准库 HTTPServer + SQLite）
- 端口 8800（避开 Windows 保留段 8000）
- 接收 MaixCAM 上报 → 合并 extra 字段 → 落盘 → 自动判定告警级别
- `/api/state` 返回所有房间聚合状态（含四态 + 睡眠时长）

### 3.4 dashboard.html — 温馨大屏

- 米色调养老院风格
- 房间卡片显示：四态图标+文字、睡眠时长、人数、温度、烟雾
- 告警条：跌倒/烟雾/高温弹红条，支持一键处理
- 事件流水：最近 80 条

---

## 四、当前训练状态

| 项目 | 状态 |
|------|------|
| 模型 | yolo11n 微调 3 分类（freeze=10 冻结骨干） |
| 数据 | 训练 4878 张 / 验证 1529 张 |
| Epoch | 进行中（后台任务 CSNMdE） |
| Epoch 1 指标 | mAP50=0.737, mAP50-95=0.418 |
| 预计完成 | ~40 分钟后 |

---

## 五、任务规划

### 阶段 A：自动完成（我执行）

| # | 任务 | 依赖 | 状态 |
|---|------|------|------|
| A1 | 等待 3 分类训练完成 | 无 | 🔄 进行中 |
| A2 | 用最终 best.pt 重导 ONNX（替换中途导出版本） | A1 | ⏳ |
| A3 | 跑 test_elderly.py 出最终 mAP + 各类召回 | A1 | ⏳ |
| A4 | 更新 COMMUNITY_PLAN.md 记录最终指标 | A3 | ⏳ |

### 阶段 B：你手动操作

| # | 任务 | 依赖 | 说明 |
|---|------|------|------|
| B1 | DGUS Tool 搭建 3 页界面 | 无 | 按 `DGUS_PROJECT_TEMPLATE.txt` 操作：主页/报警/睡眠 |
| B2 | 编译 DGUS 工程 → 烧录 SD 卡 | B1 | DGUS Tool → Generate → 拷贝到 SD |
| B3 | MaixHub 上传两个 ONNX → 下载 .cvimodel | A2 | coco_furniture + elderly_fall_3class |
| B4 | 烧录 MaixCAM：main.py + fusion.py + dgus.py + 模型 | B3 | 拷贝到 /root/app/ 和 /root/models/ |
| B5 | 串口联调：MaixCAM ↔ 迪文屏 | B2+B4 | 验证四态切换、睡眠计时、按键回传 |
| B6 | 服务端联调：MaixCAM → PC 服务端上报 | B5 | WiFi 心跳 + 跌倒事件 + 睡眠时长 |

### 阶段 C：可选优化

| # | 任务 | 说明 |
|---|------|------|
| C1 | 增加训练数据 | 当前 4878 张，更多数据可提升 mAP |
| C2 | 调参（lr/epochs/augment） | 根据最终指标决定是否需要重新训练 |
| C3 | 烟雾/温度传感器硬件接入 | 目前只有摄像头，需接 MQ-2/DS18B20 |
| C4 | 大屏增加历史趋势图 | 睡眠时长折线、报警频次统计 |
| C5 | 多房间扩展 | 当前 5 房间演示，可扩到整栋楼 |

---

## 六、建议操作顺序

```
现在 ─→ B1 搭 DGUS 界面（唯一不能自动化的步骤，最优先）
     │
     ├─→ (同时) 等 A1 训练完成 → A2 导 ONNX → A3 评估
     │
     └─→ B3 上传 MaixHub 转 cvimodel
         └→ B4 烧录 MaixCAM
            └→ B5 串口联调
               └→ B6 服务端联调
```

**当前最优先**：你先搭 DGUS 界面（B1），其他我都准备好了。
