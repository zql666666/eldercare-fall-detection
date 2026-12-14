# 迪文云产品 7078 · 实际配置（已核对，勿再用旧推断）

> 核对时间：2026-11-05 16:44，依据迪文云网页「编辑产品信息 / 自定义参数 / 第三方接口」三张截图。
> **本文取代此前所有关于 0x1009~0x100D 或迁移到 0x1010~0x1014 的推断。**
> 机器可读的唯一真值源：`dwin_cloud_live.json`（所有脚本都从这里读）。

---

## 一、产品与 22 文件

| 项 | 值 |
|---|---|
| 产品名称 | 智慧养老多参数监护终端 |
| 产品编号 / serial | `3884_28_7078` |
| 产品ID / 厂商ID / 分类 | 7078 / 3884 / 28（医疗行业） |
| 工作模式 | 独立设备 / WIFI 透传 |

**22 文件必须改成下面三个值，否则设备无法上网**（产品编号是「该系列产品」的地址，不是单个产品地址）：

| 地址 | 值 | 含义 |
|---|---|---|
| `0x0411` | `0x00000f2c` | 设备生产商（3884） |
| `0x0413` | `0x001c` | 设备分类（28） |
| `0x0414` | `0x00001ba6` | 产品编号（7078） |

---

## 二、5 个数据点（云端真实配置）

| 参数名称 | JSON 键值 | 变量地址 | 长度 | 类型 | 读写 | 备注 |
|---|---|---|---|---|---|---|
| 环境温度 | `temperature` | `0x2000` | 1 WORD | 无符号整数 | 读写 | 整数摄氏度；需一位小数请 ×10 上报 |
| 环境湿度 | `humidity` | `0x2100` | 1 WORD | 无符号整数 | 读写 | 整数 %RH，0~100 |
| 人体识别 | `human_detect` | `0x2300` | 1 WORD | 无符号整数 | 读写 | 0=无人，1=检测到人体 |
| **烟雾数值** | **`smoke_num`** | `0x2450` | 1 WORD | 无符号整数 | 读写 | **数值本身，不是 0/1 报警位** |
| 光照强度 | `illuminance` | `0x2700` | 1 WORD | 无符号整数 | 读写 | 整数 lux，0~65535 |

### ⚠️ 三个必须记住的差异

1. **标识符是 `smoke_num`，不是 `smoke_alarm`**，而且语义是「烟雾数值」，直接发浓度原值。
   旧代码里把它压成 0/1 是错的，已全部改正。
2. **地址不连续**（0x2000 / 0x2100 / 0x2300 / 0x2450 / 0x2700），不能按「起始地址 + 长度 5」一次读，
   必须逐点读、逐点解析。
3. **与屏上 YOLO 变量区不冲突**：MaixCAM 仍写 `0x1000~0x100A`（四态/人数/温度/烟雾浓度），
   云端这 5 个点在 `0x2000` 以上的独立区域。所以**不再需要任何迁移**，此前建议的 0x1010 方案作废。

### 屏端要做的事

WIFI-10 是按上面 5 个变量地址去读屏的。MaixCAM 除了写屏上显示用的 `0x1009/0x100A`，
还要把这 5 个值写进云端地址，云端才有真实数据：

```python
dev.write(dgus._write_frame(0x2000, [int(temp)]))          # temperature
dev.write(dgus._write_frame(0x2100, [int(humidity)]))      # humidity
dev.write(dgus._write_frame(0x2300, [1 if persons > 0 else 0]))  # human_detect
dev.write(dgus._write_frame(0x2450, [int(smoke)]))         # smoke_num 浓度原值
dev.write(dgus._write_frame(0x2700, [int(illuminance)]))   # illuminance
```

---

## 三、第三方接口 / 回调（云端已配好）

| 项 | 值 |
|---|---|
| 命令发送接口 | `http://bridge.service.dwinhmi.com.cn/pushCommand` |
| Token | 见 `dwin_cloud_live.json` 的 `api.commandToken`（**敏感，勿外发**） |
| 回调方式 | http 回调 |
| 回调地址 | `http://175.13.120.8:8901/cloud/callback` |
| IP 白名单 | `175.13.120.8` |
| 本机监听 | `dwin_cloud_bridge.py` 的 `0.0.0.0:8901` |

> 出口 IP 是动态的可能变；变了要同时改云端「回调地址 / IP白名单」和 `dwin_cloud_live.json`。
> MQTT 出站订阅那条路（推荐主路）不受 IP 变化影响。

---

## 四、代码里哪些地方读这份配置

| 文件 | 用途 |
|---|---|
| `dwin_cloud_live.json` | **唯一真值源**，改配置只改这里 |
| `community_server.py` | `METRIC_DEFS` / `CLOUD_IDENT` / `CLOUD_ADDR`，解析并留存云端数据 |
| `dwin_mqtt_bridge.js` | 云→电脑：按真实地址逐点解析，旧地址仅作兼容 |
| `dwin_cloud_uplink.js` | 电脑→云：按真实 identifier 组报文 |
| `dwin_cloud_bridge.py` | HTTP 回调接收 + pushCommand 备用上行 |
| `dwin_mqtt_publish.js` | 模拟设备发布（topic 与 payload 已用真实配置） |

旧地址 `0x1009~0x100D` / `0x1010~0x1014` 只在兼容表里保留，用于解析历史报文，不再作为主配置。
