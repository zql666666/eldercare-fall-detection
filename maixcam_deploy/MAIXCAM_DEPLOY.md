# MaixCAM 部署指南：养老跌倒检测（双模型 · 场景感知）

> 开机播报 + AI 聊天开关（2026-11-18）：开机自动播「系统已启动，开始监护」；
> **CAM 自带触摸屏右下角有一个「AI CHAT: OFF/ON」按钮**，点一下翻转开关（无需迪文屏），开/关各有语音反馈；
> 开关开启后按 `0x1103` 语音求助键（或屏上录音键）录音对话；关闭时录音键不响应。
> 迪文屏 `0x1102` 呼叫键也可切换同一开关（接了屏才有效）。

> 配套文件（均在 `D:\Yolo\maixcam_deploy\`）：
> - `elderly_fall_3class.onnx` — 自训「人态」模型（fall/lying/normal），**训练中（冻结骨干版）**，训完由 `export_onnx.py` 导出
> - `coco_furniture.onnx` — COCO 预训练「家具+人体」模型（person/bed/chair/couch），**已导出**
> - `export_onnx.py` / `export_coco.py` — 两个模型的重新导出脚本
> - `classes.txt` / `elderly_fall.mud` / `coco_furniture.mud` — 类别与模型描述模板
> - `dgus.py` — 迪文屏 DGUS 变量帧（MaixPy 版，统一地址：4 态 + 报警类型 + 睡眠时长）
> - `main.py` — MaixCAM 端双模型主程序（融合 + UART 推屏 + 睡眠计时 + 可选 WiFi 上报）

> **HMI 三页结构**（与 `D:\Yolo\dwin_proto\HMI_BUILD_GUIDE.md` 对应）：
> 画面 0 主状态页 / 画面 1 报警页（跌倒·烟雾·高温自动切入）/ 画面 2 睡眠监控页（睡眠时长）。

---

## 0. 设计思路：为什么用双模型 + 场景感知
纯靠**人体姿态**区分"睡觉 vs 跌倒"很不可靠（都是横躺）。本方案加了一层**场景理解**：
- **Model 1（COCO）**：检测 `床 / 椅 / 沙发`（及稳健人体），提供"地面 vs 家具"的上下文
- **Model 2（自训）**：判定人体状态 `fall / lying / normal`
- **融合规则**（核心）：
  - 人横躺(lying) **压在床/椅/沙发框内** → 卧床/休息（不报警）
  - 人横躺 **不在任何家具上（即在地板）** → 跌倒报警 ← 关键区分
  - 模型直接判 fall → 跌倒报警
  - 人直立 → 正常；两模型都无人 → 空房间

> 选双模型而非单模型融合，是因为 COCO 基座已天然认得 bed/chair/couch，无需新标注数据，最快落地。

---

## 1. MaixHub 网页转换（两个模型都要转，免 Docker）

对每个 onnx 各转换一次：
1. 打开 https://maixhub.com/model/converter （登录 Sipeed 账号）
2. **模型 A（人态）**：上传 `elderly_fall_3class.onnx` → 类型 YOLO11 Detect，输入 224×320，类别 `fall,lying,normal`，INT8 → 得 `elderly_fall_3class.cvimodel` + `.mud`
3. **模型 B（家具/人体）**：上传 `coco_furniture.onnx` → 类型 YOLO11 Detect，输入 224×320，INT8（完整 80 类）→ 得 `coco_furniture.cvimodel` + `.mud`
4. 下载两个压缩包

> 导出参数固定：`opset=17, dynamic=False, simplify=True`（已默认）。输入顺序高,宽 = `imgsz=224,320`。

---

## 2. 文件上板

```
/root/models/elderly_fall_3class.mud + .cvimodel   # Model 2 人态
/root/models/coco_furniture.mud + .cvimodel        # Model 1 家具/人体
/root/app/main.py  dgus.py  fusion.py
/root/app/voice.py  ear.py                         # B/C 方案：嗓子 + 耳朵（见第 8 节）
/root/voice/*.wav                                  # 13 条 48kHz/mono/S16_LE 中文提示音（含开机/聊天开关反馈）
```

---

## 3. 硬件连线（MaixCAM ↔ 迪文 EKT043-EDU）
| MaixCAM | 迪文屏 | 说明 |
|---|---|---|
| UART_TX | UART_RX | 交叉 |
| UART_RX | UART_TX | 交叉 |
| GND | GND | 共地（必须） |

- 迪文屏默认 UART0，115200/8N1
- MaixCAM 物理串口通常 `/dev/ttyS1`（见 `main.py` 的 `UART_DEV`）

---

## 4. 运行与预期
```bash
cd /root/app && python main.py
```
- 屏上实时画框：家具=蓝框；人态 fall=红 / lying=橙 / normal=绿
- **连续 3 帧**判定跌倒（含"横躺且不在家具上"）→ 迪文屏切**报警页**、报警类型=跌倒
- **连续 4 帧**卧床（在家具上）→ 状态=卧床/睡眠中，**自动开始睡眠计时**（写 0x1007 时 / 0x1008 分），不报警；可手动在屏上点「睡眠监控」看时长
- **连续 8 帧**无人 → "空房间"
- 离床/报警 → 睡眠计时清零
- 烟雾/高温由外部传感器经 `report_env_alert()` 接入，触发同样切报警页、报警类型=烟雾/高温
- （可选）`UPLOAD_EN=True` 时经 WiFi POST 到 PC 服务端 `community_server.py`

> PC 服务端已就绪：`D:\Yolo\server\community_server.py`，运行后访问 `http://<电脑IP>:8800/` 看养老社区大屏；把 `main.py` 里 `SERVER_URL` 改成该 IP 即可。

---

## 5. 与迪文 HMI 的统一地址对齐
`main.py` / `dgus.py` 状态编码写入 `0x1000`：
| 值 | 状态 | 报警 | 屏上页面 |
|---|---|---|---|
| 0 | 正常活动 | 否 | 主状态页(P0) |
| 1 | 卧床/睡眠中 | 否（睡眠计时） | 主状态页(P0) / 睡眠监控页(P2) |
| 2 | 报警 | **是** | 报警页(P1) 自动切入 |
| 3 | 空房间/无人 | 否 | 主状态页(P0) |

**报警类型**写入 `0x1001`：`0` 无 / `1` 跌倒 / `2` 烟雾 / `3` 高温

**完整变量地址表（PC `dwin_serial.py` 与 MaixCAM `dgus.py` 完全一致）**：
| 地址 | 含义 | 方向 |
|---|---|---|
| `0x1000` | 四态状态 | CAM→屏 |
| `0x1001` | 报警类型（图标变量 0/1/2/3） | CAM→屏 |
| `0x1002` | 画面人数 | CAM→屏 |
| `0x1003` / `0x1004` | 事件 时 / 分 | CAM→屏 |
| `0x1005` | 告警置信度 0-100 | CAM→屏 |
| `0x1006` | 静音 0/1 | CAM→屏 |
| `0x1007` / `0x1008` | **睡眠时长 时 / 分** | CAM→屏 |
| `0x1009` / `0x100A` | 烟雾值 / 温度值 | CAM→屏 |
| `0x0084` | 页面切换寄存器 | CAM→屏 |
| `0x1100` / `0x1101` | 触摸键 消音/确认 | 屏→CAM |
| `0x1102` | 触摸键 **呼叫** → 复用为 **AI 聊天开关**（开/关翻转 + 语音反馈） | 屏→CAM |
| `0x1103` | 触摸键 **语音求助**（C 方案新增，聊天开启时录音） | 屏→CAM |

HMI 工程按 `D:\Yolo\dwin_proto\HMI_BUILD_GUIDE.md` 绑定上述地址；三页（主状态/报警/睡眠）的背景图与状态/报警图标在 `D:\Yolo\dwin_proto\hmi_assets_warm\`。

---

## 6. 性能
- YOLO11n @ 224×320 在 MaixCAM(CV181x) INT8：单模型约 15~30 FPS；双模型顺序跑约减半（仍 ≥10 FPS），对跌倒监测足够。

## 7. 常见问题
- **卧室没识别成床**：调 `FURN_CONF`（默认 0.40）或确认床在训练/场景里可见；也可在 `on_furniture` 里放宽 IoU 阈值。
- **误把躺椅当跌倒**：确认躺椅被 `couch` 检出；若躺椅未识别，把 `coco_furniture` 的 `couch` 置信度阈值调低。
- **UART 打不开**：设备名改 `uart.UART.UART1` 或查 `ls /dev/ttyS*`。
- **WiFi 上报失败**：确认同局域网、防火墙放行 8800、`SERVER_URL` 正确。

---

## 8. 语音能力：B 方案（会播报）+ C 方案（能对话）

> 硬件前提：**MaixCAM-Pro**（板载硅麦 + PA + 1W 喇叭）。普通 MaixCAM 需自行焊接喇叭。
> PC 侧服务是独立的 **8803**，不修改、不重启 8800 的实机链路。

### 8.1 链路

```
B 报警播报：8800 /api/events ──只读轮询──> gemma-4 话术 ─> SAPI WAV ─> pending 队列
C 语音问答：屏 0x1103 → ear.py 录 5s/16kHz WAV → POST 8803/api/voice/ask
                          → sherpa-onnx SenseVoice 识别中文
                          → 规则层判意图(紧急/呼叫/闲聊) → gemma-4 应答
                          → SAPI WAV ─┐
                                      ├─> 同一个 pending 队列 → voice.py 轮询 → 板载喇叭
B ───────────────────────────────────┘
```

**C 方案完全复用 B 方案的下行通道**：应答 WAV 进的是同一个 `/api/voice/pending`，由 `voice.py` 已有的 AI 轮询线程取回播放，板端不需要新增播放逻辑。

### 8.2 PC 端准备（已装好）

| 项 | 位置 / 命令 |
|---|---|
| 识别引擎 | `pip install sherpa-onnx`（已装 2.0.1） |
| ASR 模型 | `D:\Yolo\server\asr_model\` → `model.int8.onnx`(228MB) + `tokens.txt` + `zh.wav` |
| 问答服务 | `D:\Yolo\server\voice_ai_bridge.py`（v2.0）+ `asr_engine.py` |
| 大模型 | `gemma-4`，密钥从 `~/.workbuddy/models.json` 现读，不写死 |
| 降级链 | gemma-4 → 本地 `qwen3:14b`(Ollama) → 固定模板；ASR 不可用仍能走文字问答 |

启动（**重启电脑后需手动拉起**）：
```bash
"D:/Miniconda/python.exe" D:/Yolo/server/voice_ai_bridge.py --port 8803
```
服务启动会后台预热 ASR 模型（约几秒），`GET /api/voice/status` 的 `asr.available=true` 即就绪。

### 8.3 板端烧录

```
/root/app/  : main.py  dgus.py  fusion.py  voice.py  ear.py
/root/voice/: 10 条 *.wav（make_voice_assets.py 生成，48kHz/mono/S16_LE）
```
`main.py` 里 `SERVER_URL` 换成电脑实际 IP，`AI_VOICE_PORT=8803` 会自动跟着推导，**换网络只改一处**。

HMI 触摸键（均用屏幕现成按键，**无需改 DGUS 工程**）：
- `0x1102` 呼叫键 → AI 聊天开关（按一下开、再按一下关，各有语音反馈）；
- `0x1103` 语音求助键 → 录音对话（聊天开启后按它说 5 秒）。
如屏上还没有 `0x1103` 这个键，才需要在 DGUS 工程补一个（`dgus.parse_touch` 已支持该地址）。

录音期间 `ear.py` 会自动把 `voice` 静音、录完恢复原状态，避免喇叭播报被麦克风录回去产生回声。

### 8.3.1 开机播报 + AI 聊天开关（2026-11-17 新增）

**开机播报**：`main.py` 里 `ANNOUNCE_BOOT = True` 时，程序初始化完成、喇叭线程起来后立刻播
「系统已启动，开始监护」（`boot.wav`）。设 `False` 可关闭。

**AI 聊天开关**：默认 `CHAT_DEFAULT_ON = False`（开机只报平安，不主动进聊天态）。两种入口切同一个开关：
- **主入口 · CAM 触摸屏按钮**（`TOUCH_UI_EN=True`）：屏幕右下角实时画一个矩形按钮，
  关时红底 `AI CHAT: OFF (tap)`、开时绿底 `AI CHAT: ON (tap)`。点一下翻转。
  用官方 `touchscreen.TouchScreen()` + `ts.read()→(x,y,pressed)`，按下记状态、抬起才算点击（防误触）；
  按钮按相对坐标 `CHAT_BTN_REL` 定位，经 `image.resize_map_pos` 映射回图像坐标系，横竖屏都能用。
- 备用入口 · 迪文屏 `0x1102` 呼叫键（接了屏才有效，无屏环境用不上）。

翻转效果：开 → 播「智能聊天已开启，请说出您的需求」（`chat_on.wav`），此后 `0x1103` 语音求助键才录音对话；
关 → 播「智能聊天已关闭」（`chat_off.wav`），`0x1103` 不再响应，误按会提示「请先开启智能聊天功能」。
开关反馈走 `voice.py` 的即时通道 `_say_now()`，**绕过 30 秒冷却**（反馈必须立刻响），但仍尊重静音状态。

**排查：没看到按钮 / 开机没播报**（2026-11-18 实测记录）：
1. 确认跑的是 `main.py` 而不是系统设置应用——MaixVision 里点运行/或设开机自启该项；
   日志应出现 `dual-model loaded`、`[touch] CAM touchscreen ready`、`[voice] boot announce queued`。
2. 看不到按钮 → 看日志有没有 `[touch] ...` 行。若报 `init failed`，是触摸节点问题（`last_run.log` 曾见 `/dev/input/event1`）；
   若 `TOUCH_UI_EN=False` 设为 True。
3. 开机没声音 → 看日志 `[voice] voice dir = ... boot.wav exists = ?`。`False` 说明 13 条 wav 没烧到 `/root/voice/`，
   重跑 `python make_voice_assets.py --engine sapi` 并把 `voice_assets/*` 全部拷到板端 `/root/voice/`。
   `True` 但仍没声 → 查音量设置、PA/喇叭接线；wav 缺失现在会明确抛错并计入 `errors`，不再是"统计显示已播但无声"。
换音频只需改 `make_voice_assets.py` 的 `CLIPS` 里 `boot/chat_on/chat_off` 三条文案后重生成 wav。

### 8.4 不接板也能演示（答辩用）

```bash
# 1) 文字提问，免麦克风，走完整 ASR 之外的全链路
curl "http://127.0.0.1:8803/api/voice/ask_text?text=我摔倒了，起不来"

# 2) 模拟板端上传一段 16kHz WAV，走含 ASR 的全链路
curl -X POST --data-binary @ask.wav http://127.0.0.1:8803/api/voice/ask

# 3) 查看状态 / 取走待播报队列
curl http://127.0.0.1:8803/api/voice/status
curl "http://127.0.0.1:8803/api/voice/pending?device_id=room1"
```

其他接口：`GET /api/voice/asr`（识别引擎状态）、`POST /api/voice/say`（手动播一句，不走 LLM）、
`POST /api/voice/test`（模拟报警话术）、`GET /voice/<file>.wav`（下载 WAV）。

### 8.5 已知边界

- **8800 不在线时**，B 方案的自动报警话术流会断（`events_ok=false`），但 C 方案问答与手动接口不受影响。
- SenseVoice 对**合成语音**识别会有错字（实测「我摔倒了起不来」→「火烧倒了喜不来」），真人说话明显更准。因此意图判定做了碎片投票容错，并把规则层意图注入 LLM prompt，避免错字把「跌倒」带成「火灾撤离」这类错误处置建议。
- 紧急/呼叫意图目前只记录日志，**未自动 POST 到 8800**（保持 8800 只读）；需要联动可在 `handle_question()` 里接 `/api/report`。
- ASR 模型 228MB 在 PC 内存，板端 256MB DDR3 跑不动 —— 这是识别放 PC 的根本原因。

