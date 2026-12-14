# 迪文云 → 电脑 显示：完整对接方案

> 2026-11-05 实测通过。核心结论：**不需要内网穿透**。

---

## 一、结论先说

把「迪文云上的数据」搬回电脑显示，原本设想靠「内网穿透 + 云端 HTTP 回调」。
实测发现迪文云自带 **MQTT broker**，电脑端可以**主动出站订阅**，
整条链路 **不需要公网 IP、不需要端口映射、不需要穿透工具、不需要云端白名单**。

两条路都保留：

| 方案 | 脚本 | 是否需要内网穿透 | 状态 |
|---|---|---|---|
| **A. MQTT 订阅（推荐）** | `dwin_mqtt_bridge.js` | ❌ 不需要 | ✅ 已跑通 |
| B. HTTP 回调（备用） | `dwin_cloud_bridge.py` + `start_tunnel.py` | ✅ 需要 | 软件就绪，缺 ngrok token |

---

## 二、方案 A：MQTT（推荐，无需穿透）

### 数据流

```
迪文屏(WIFI-10) ──MQTT──> 迪文云 broker ──MQTT──> 电脑端 dwin_mqtt_bridge.js
                    ws://47.99.38.207:31884/mqtt         │
                                                            ▼
                                              POST /api/report 到 community_server
                                                            │
                                                            ▼
                                            SQLite 落库 → dashboard.html 大屏实时显示
```

### 关键参数（全部实测抓取，非猜测）

| 项 | 值 | 来源 |
|---|---|---|
| broker | `ws://47.99.38.207:31884/mqtt` | 前端源码 `mqttws31.min.js` |
| 协议 | MQTT 3.1.1 over WebSocket，subprotocol=`mqtt` | CONNACK returnCode=0 实测 |
| 本产品命名空间 | `/dw/1/tx/3884/28/7078/#` | venderId/catid/productId |
| 设备上报 topic | `/dw/1/tx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/dgus`<br>`.../json` | 抓云端真实流量逆向 |
| 心跳 topic | `/dw/1/tx/system/alive` | 同上 |
| 云端 HTTP 调试命令 | `http://update.memservice.dwinhmi.com.cn/debugCommand` | 前端源码 |

> 为什么能做到：电脑是 MQTT **客户端**，主动向云发起出站 WebSocket 连接。
> 家庭宽带 / 校园网 / 运营商 CGNAT 都在 NAT 后面，但**出站连接总是通的**。
> 内网穿透解决的是"让外面能主动连进来"，而这里根本不需要别人连进来。

### 数据点映射（与云产品 7078 一致）

| 地址 | 标识符 | 含义 |
|---|---|---|
| `0x1009` (4105) | `smoke_alarm` | 烟雾报警 |
| `0x100A` (4106) | `temperature` | 环境温度 |
| `0x100B` (4107) | `illuminance` | 光照强度 |
| `0x100C` (4108) | `humidity` | 环境湿度 |
| `0x100D` (4109) | `human_detect` | 人体识别 |

### 跑起来

```bash
cd D:\Yolo\server

# 1) 本地服务端 + 大屏
python community_server.py 8800

# 2) MQTT 桥接（云 -> 电脑）
node dwin_mqtt_bridge.js --server http://127.0.0.1:8800 --unit "322室 zql"

# 然后浏览器打开 http://127.0.0.1:8800/ 看大屏
```

一键启动（自检 + 拉起）：双击 `start_all.bat`

### 调试工具

```bash
# 扫描云上所有设备 topic（摸清现场用）
node dwin_mqtt_scan.js --vender 3884 --duration 60 --save dwin_mqtt_scan.json

# 订阅任意 topic 听数据
node dwin_mqtt_client.js --subscribe '/dw/1/tx/3884/28/7078/#' --duration 60

# 模拟屏设备上报（屏还没配网时用来验证链路）
node dwin_mqtt_publish.js --count 3 --interval 3 \
  --json '{"temperature":27,"humidity":58,"illuminance":320,"human_detect":1,"smoke_alarm":0}'

# 用抓包文件离线重放解析逻辑（不联网）
node dwin_mqtt_bridge.js --replay dwin_mqtt_scan.json
```

---

## 三、方案 B：HTTP 回调 + 内网穿透（备用）

云端「第三方接口」已配好：

- 回调地址：`http://175.13.120.8:8901/cloud/callback`
- IP 白名单：`["175.13.120.8"]`

> ⚠️ 本机出口 IP 是**动态**的（实测在 `175.13.120.8` 与 `175.13.120.141` 之间变动过）。
> IP 变了以后必须重新更新云端配置，否则回调打不进来。

补齐公网可达：

```bash
# 1) 配 ngrok token（免费免绑卡）
ngrok config add-authtoken <你的token>
#    获取：https://dashboard.ngrok.com/get-started/your-authtoken

# 2) 起隧道 + 自动改云端回调 + 自动加白名单（一条命令搞定）
python start_tunnel.py

# 或走路由器：右键运行 enable_firewall_8901.bat（管理员）放行 8901，
#             路由器做 8901 -> 本机 的端口映射
```

当前 `ngrok.yml` 里的 authtoken **无效**（ngrok 报 `ERR_NGROK_105`），
`ngrok config check` 只验文件格式不验 token，会给出误导性的 "Valid"。

---

## 四、屏侧还需要做什么

无论走哪条路，**屏必须先配网上线**，云上才会出现设备、才会有数据。

1. DGUS 工程里把 `22.bin` 登记 `0x1009`~`0x100D`（起始 `0x1009`，长度 5，1 字/点）
2. 屏里写入产品序列号 **`3884_28_7078`**（云端 `getProductDoc` 实拉）
3. 配网 UI：
   - 一键配网：向 `0x498` 写 `0x5A00`
   - 手动：SSID → `0x4B0`，密码 → `0x4C0`（末尾 `0xFF` 结束）
   - 状态显示：`0x4A2` 联网图标、`0x482`~`0x484` MAC、`0x4A0` 版本号
4. 用迪文云 APP（`http://www.pgyer.com/dwin`）一键配网
5. 看 `0x4A0`：配网状态 `[D13:D12]`（03=成功）、网络状态 `[D11:D10]`（05=已连云）

设备上线后，`dwin_mqtt_bridge.js` 会**自动发现**它——无需改任何配置。

### 走 MQTT 时务必关掉回写

若启用方案 A，**不要**再让 MaixCAM 经服务端队列写同一批地址，
否则两条写屏通道互相覆盖，屏上数值会乱跳。

---

## 五、实测验收记录

```
✅ WS 已连接 (subprotocol=mqtt)，发送 MQTT CONNECT ...
✅ CONNACK 成功，订阅 /dw/1/tx/3884/28/7078/#
✅ SUBACK 成功，监听到设备数据

📨 /dw/1/tx/3884/28/7078/TESTSERIAL/1_1_TESTDEV/json
   JSON={"temperature":26,"humidity":58,"illuminance":320,"human_detect":1,"smoke_alarm":0}
   temperature(0x100A)=26  humidity(0x100C)=58  illuminance(0x100B)=320
   human_detect(0x100D)=1  smoke_alarm(0x1009)=0
  ↪ 已上报服务端: [HTTP 200/200/200]

大屏结果: 322室 zql | 温度 29.5 | 烟雾 0.0 | 人数 1 | 在线 True
```

「变化才上报」也生效：第二条只报了变化的 temperature，其余不重复刷。
