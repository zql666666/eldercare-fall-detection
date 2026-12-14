# 部署与排错 · 跌倒检测（MaixCAM ↔ 电脑服务端）

## 0. 连接方向（先搞清谁连谁，别配反）
- **MaixCAM 是客户端**，主动 `HTTP POST` 到电脑服务端 `http://<电脑IP>:8800/api/report`。
- 电脑服务端**被动监听** `0.0.0.0:8800`，CAM 一连上来就自动记录其来源 IP（见 `/api/cam/diag` 的 `last_ip`）。
- **因此服务端不需要、也不能配置 CAM 的 IP。** CAM 连不上，只能是因为「CAM 到电脑的网络通路」不通。

## 1. CAM 端日志在哪看
程序所有日志都是 `print()` 打到 **stdout**，**不写文件**。三种看法：
1. **USB 串口（最稳，推荐）**：USB-C 连电脑，串口工具（MobaXterm / PuTTY / IDE 串口监视器）开 **115200**。即便 App 自启也能看到。
2. **MaixPy IDE 终端**：用 IDE 运行/调试程序时，输出在 IDE 的终端面板。
3. **SSH**：`ssh root@<CAM的IP>`（密码通常 `root`），进 `/root` 手动 `python logic.py` 看实时日志。

⚠️ 程序起来后每 5 秒打一行 `📡 心跳 | state=...`（**成功失败都打**）；上报失败是**静默**的（后台线程只更新状态灯，不打错）。所以"看到心跳、但大屏仍离线"＝网络不通但程序活着——这正是你之前"在跑但无日志"的真相：你看着屏，但没开串口窗口。

**关键日志行（排错用）：**
- `📶 开机联网自检（自动找服务端）…` → `→ 试 http://...` → `✅ 找到服务端 …` 或 `❌ 所有候选地址都不通`
- `✅ 状态模型已加载 | … | 上报->http://<地址>:8800` ← 确认 CAM 实际在打哪个地址
- `🧵 后台上报线程已启动`
- `❌ 所有候选地址都不通：检查网络 / 防火墙 8800 / 服务端是否启动` ← 不同网络 / AP 隔离的铁证

> 开机自检只在**启动时**跑一次。想看到它，请**重启 CAM 同时开着串口**，或 SSH 里手动 `python logic.py`。

## 2. CAM 端"打哪个地址"怎么定（优先级从高到低）
1. `/root/eldercare_server_url.txt` —— 整条 URL（内网穿透/公网用，如 `http://xxxx.ngrok-free.dev`）。**注意必须是 `http://` 明文**，MaixCAM 的 urllib 不支持 TLS，不能用 `https://`。
2. `/root/eldercare_server_ip.txt` —— 仅写 IP（同网段/热点用，如 `192.168.137.1`）
3. 默认 `10.68.96.110` + 候选列表（开机逐个试并记住能通的）

> 想切回"同 WiFi 直连"，先 `rm /root/eldercare_server_url.txt`，否则它会覆盖 IP 文件。

## 3. 三条通路（按现场条件选）
### A. 电脑移动热点（免费、最快，推荐先做）
- 电脑开「移动热点」→ MaixCAM 连该热点（拿到 `192.168.137.x`）。
- v1.0.6 开机自动探测网关 `192.168.137.1:8800` 并记住。连上即通。
- 前提：CAM 能物理靠近电脑并切 WiFi；电脑用另一网卡联网后共享热点。

### B. ngrok 公网隧道（跨网 / 异地可用，免绑卡）
- 前置（已满足）：ngrok authtoken 已配好（`%LOCALAPPDATA%\ngrok\ngrok.yml`）。
- **用 `http --scheme=http 8800` 而非 `tcp 8800`**：免费账户 TCP 端点强制绑卡(ERR_NGROK_8013)，而 HTTP 隧道**无需绑卡**；`--scheme=http` 只开明文 80 端口、不做 http→https 重定向，正好匹配 MaixCAM（urllib 不支持 TLS）。
- 双击 `start_oneclick.bat`：自动拉起 `ngrok http --scheme=http 8800` → 拿到 `http://xxxx.ngrok-free.dev` → 写 `ngrok_url.txt` + `ngrok_device_cmd.txt` + POST 到 8800 的 `/api/server_url`。
- 板端执行 `ngrok_device_cmd.txt` 里那行 `echo http://xxxx.ngrok-free.dev > /root/eldercare_server_url.txt`，重启板端即可。
- ⚠️ 偶发仍需绑卡：若日志出现 `ERR_NGROK_8013`，才去 https://dashboard.ngrok.com/settings#id-verification 绑一张卡（仅验证、不扣费）。
- ⚠️ 若日志出现 `ERR_NGROK_9009`（代理）：本启动器已自动清空 HTTP_PROXY/https_proxy，重开即可；不要在 ngrok.yml 里写 proxy_url。

### C. 同 WiFi 直连（最简单，但要求 CAM 与电脑在同一 WiFi 且无 AP 隔离）
- CAM 与电脑连同一个路由器 WiFi（家庭路由通常 OK；校园/公司 WiFi 常有 AP 隔离会失败）。
- 板端：`echo 10.68.96.110 > /root/eldercare_server_ip.txt`（或直接用默认）。
- 电脑：右键 `fix_cam_firewall.bat` → **以管理员运行**，放行 TCP 8800 入站。
- 验证：电脑 `curl http://127.0.0.1:8800/api/cam/diag` → `external_total` 从 0 变 >0 即通。

## 4. 快速自检
- 在 CAM 上（SSH）：`ping 10.68.96.110` —— 不同网络 / AP 隔离会 100% 丢包。
- 在 CAM 上（SSH）：`cat /root/eldercare_server_url.txt; cat /root/eldercare_server_ip.txt` —— 看当前目标地址。
- 在电脑上：`curl http://127.0.0.1:8800/api/cam/diag` —— 看 `external_total / last_ip / verdict`。
