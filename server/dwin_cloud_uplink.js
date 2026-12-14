#!/usr/bin/env node
/*
 * dwin_cloud_uplink.js —— 本地用户/设备信息 → 迪文云  上行服务
 * ============================================================================
 *
 * 【它解决什么】
 *   dwin_mqtt_bridge.js 负责「屏 → 云 → 电脑」（下行）。
 *   本脚本补上反方向：「电脑 → 云」，把 community_server 里每个用户名下的
 *   全部设备、全部数值周期性发布到迪文云 MQTT broker，让云侧也能看到
 *   MaixCAM / YOLO / 传感器在电脑端汇总出来的实时状态。
 *
 * 【数据流】
 *   GET http://127.0.0.1:8800/api/users
 *      -> 每个用户一条 MQTT PUBLISH
 *      -> ws://47.99.38.207:31884/mqtt
 *      -> topic /dw/1/tx/{vender}/{catid}/{product}/PCUPLINK/{PC设备号}/json
 *      -> 迪文云产品 7078 命名空间
 *
 *   桥接器 dwin_mqtt_bridge.js 会识别 serial=PCUPLINK / __source=pc_uplink
 *   并主动忽略，避免「电脑 → 云 → 电脑」自循环刷出假设备。
 *
 * 【为什么用 MQTT 而不是 pushCommand】
 *   MQTT 出站连接已实测可用，不需公网 IP / 回调白名单 / productToken；
 *   pushCommand 那条路（dwin_cloud_bridge.py --uplink）作为备用保留。
 *
 * 【payload 里的两套数值】
 *   顶层 5 个 identifier 直接对应云端真实数据点（temperature / humidity /
 *   human_detect / smoke_num / illuminance，地址见 dwin_cloud_live.json）；
 *   smoke_num 是「烟雾数值」，发浓度原值，不再压成 0/1。
 *   metrics 保留本地原始精确值，devices 列出每台设备的 id / 类型 / 在线 / 数值。
 *
 * 用法：
 *   node dwin_cloud_uplink.js                           # 常驻，10s 轮询 / 30s 强制心跳
 *   node dwin_cloud_uplink.js --interval 5 --publish-interval 15
 *   node dwin_cloud_uplink.js --once                    # 只推一轮后退出（联调用）
 *   node dwin_cloud_uplink.js --dry                    # 不连 broker，只打印将发送的报文
 */
'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const has = (n) => process.argv.includes('--' + n);

const SERVER = arg('server', 'http://127.0.0.1:8800').replace(/\/$/, '');
let HOST = arg('host', '47.99.38.207');
let PORT = arg('port', '31884');
let BPATH = arg('path', '/mqtt');
const POLL_SEC = Math.max(2, parseInt(arg('interval', '10'), 10) || 10);
const PUSH_SEC = Math.max(POLL_SEC, parseInt(arg('publish-interval', '30'), 10) || 30);
const ONCE = has('once');
const DRY = has('dry');
const VERBOSE = has('verbose');
const LIVE_CFG_FILE = path.join(__dirname, 'dwin_cloud_live.json');
const OUT_JSON = arg('out', path.join(__dirname, 'dwin_uplink_state.json'));

// 真值源 = 迪文云网页实际配置（2026-11-05 截图核对）
let LIVE = {};
try { LIVE = JSON.parse(fs.readFileSync(LIVE_CFG_FILE, 'utf8')); } catch (e) { /* 用内置默认值 */ }
let PRODUCT = { productId: 7078, venderId: 3884, catid: 28 };
const lp = LIVE.product || {};
if (lp.productId) PRODUCT.productId = lp.productId;
if (lp.venderId) PRODUCT.venderId = lp.venderId;
if (lp.catid) PRODUCT.catid = lp.catid;
const lb = LIVE.broker || {};
if (lb.host && !process.argv.includes('--host')) HOST = lb.host;
if (lb.port && !process.argv.includes('--port')) PORT = String(lb.port);
if (lb.path && !process.argv.includes('--path')) BPATH = lb.path;

// key(本地标准字段) -> 云端数据点定义
const POINT_BY_KEY = {};
for (const p of (LIVE.points || [
  { key: 'temp', identifier: 'temperature', addr: '0x2000' },
  { key: 'humidity', identifier: 'humidity', addr: '0x2100' },
  { key: 'human_detect', identifier: 'human_detect', addr: '0x2300' },
  { key: 'smoke', identifier: 'smoke_num', addr: '0x2450' },
  { key: 'illuminance', identifier: 'illuminance', addr: '0x2700' },
])) POINT_BY_KEY[p.key] = p;

const TOPIC_PREFIX = `/dw/1/tx/${PRODUCT.venderId}/${PRODUCT.catid}/${PRODUCT.productId}/PCUPLINK/`;
const BROKER_URL = `ws://${HOST}:${PORT}${BPATH}`;

// ---------------------------------------------------------------- MQTT 编解码
function encLen(len) {
  const b = [];
  do { let d = len % 128; len = Math.floor(len / 128); if (len > 0) d |= 0x80; b.push(d); } while (len > 0);
  return Buffer.from(b);
}
function utf8(s) { const b = Buffer.from(s, 'utf8'); return Buffer.concat([Buffer.from([b.length >> 8, b.length & 0xff]), b]); }
function buildConnect(cid, ka) {
  const v = Buffer.concat([utf8('MQTT'), Buffer.from([4, 0x02, ka >> 8, ka & 0xff]), utf8(cid)]);
  return Buffer.concat([Buffer.from([0x10]), encLen(v.length), v]);
}
function buildPublish(topic, str) {
  const tb = Buffer.from(topic, 'utf8'), pb = Buffer.from(str, 'utf8');
  const v = Buffer.concat([Buffer.from([tb.length >> 8, tb.length & 0xff]), tb, pb]);
  return Buffer.concat([Buffer.from([0x30]), encLen(v.length), v]);   // QoS 0
}
function parsePackets(buf) {
  const packets = []; let off = 0;
  while (off < buf.length) {
    if (buf.length - off < 2) break;
    const type = buf[off] & 0xf0;
    let mult = 1, len = 0, i = off + 1, bytes = 0, digit;
    do {
      if (i >= buf.length) return { packets, rest: buf.slice(off) };
      digit = buf[i++]; len += (digit & 127) * mult; mult *= 128; bytes++; if (bytes > 4) break;
    } while ((digit & 128) !== 0);
    const total = (i - off) + len;
    if (buf.length - off < total) return { packets, rest: buf.slice(off) };
    packets.push({ type, payload: buf.slice(i, i + len) });
    off += total;
  }
  return { packets, rest: buf.slice(off) };
}

// ---------------------------------------------------------------- HTTP 拉数据
function httpGetJson(url) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const req = http.request({
      hostname: u.hostname, port: u.port || 80, path: u.pathname + u.search,
      method: 'GET', timeout: 8000,
    }, (res) => {
      let s = '';
      res.on('data', c => s += c);
      res.on('end', () => {
        try { resolve(JSON.parse(s)); } catch (e) { reject(new Error('响应不是 JSON: ' + s.slice(0, 120))); }
      });
    });
    req.on('timeout', () => req.destroy(new Error('拉取 /api/users 超时')));
    req.on('error', reject);
    req.end();
  });
}

// 用户 id -> 稳定的 ASCII MQTT 设备号（FNV-1a 哈希，中文房间名也能用）
function pcDeviceId(userId) {
  let h = 0x811c9dc5;
  for (const ch of String(userId)) {
    h ^= ch.codePointAt(0);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return 'PC_' + h.toString(16).padStart(8, '0');
}

function num(v) {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  return isFinite(n) ? Math.round(n * 100) / 100 : null;
}

/** 一个用户 -> 一条上行报文 */
function buildPayload(user, unitState) {
  const m = user.metrics || {};
  const us = unitState || {};
  // 跌倒告警 / 屏四态：优先取 /api/state 的房间级字段，其次取用户 metrics。
  // 云端产品目前未登记这些标识符，它们只会出现在云端原始报文里；
  // 若要在迪文云「数据/告警」列表显示，需在控制台新增同名数据点。
  const nz = (v) => (num(v) === null ? 0 : num(v));
  const alarm = {
    fall: nz(us.fall_flag !== undefined ? us.fall_flag : m.fall),
    alert_type: nz(us.alert_type !== undefined ? us.alert_type : m.alert_type),
    state: nz(us.state !== undefined ? us.state : m.state),
  };
  // 按云端真实数据点逐个填：identifier 与变量地址都来自 dwin_cloud_live.json
  // 注意 smoke_num 是「烟雾数值」，直接发浓度原值，不要再压成 0/1 报警位。
  const cloud = {};
  for (const [key, p] of Object.entries(POINT_BY_KEY)) {
    let v = num(m[key]);
    if (v === null && key === 'human_detect') v = ((num(m.persons) || 0) > 0 ? 1 : 0);
    // 云端温度点定义为整数摄氏度（需要一位小数请 ×10 上报）
    if (key === 'temp' && v !== null) v = Math.round(v);
    cloud[p.identifier] = v;
  }
  const payload = {
    __source: 'pc_uplink',
    __time: Math.floor(Date.now() / 1000),
    __unit: user.user_id,
    __name: user.name || '',
    __room: user.room || '',
    __online: user.online ? 1 : 0,
    __status: user.status || 'normal',
    __device_count: user.device_count || 0,
    __product: PRODUCT.productId,
    __points: POINT_BY_KEY,          // 附上地址表，便于云端/订阅方对照
    __fall: alarm.fall,              // 跌倒标志 0/1
    __alert_type: alarm.alert_type,  // 屏报警类型 0无 1跌倒 2烟雾 3高温
    __state: alarm.state,            // 屏四态 0正常 1卧床 2报警 3空房
    alarm: alarm,                    // 聚合对象，便于云端原始报文检索
    ...cloud,
    metrics: m,                      // 本地原始精确值（含一位小数、浓度等）
    devices: (user.devices || []).map(d => ({
      device_id: d.device_id, kind: d.kind, online: !!d.online,
      source: d.source, last_seen: d.last_seen, metrics: d.metrics || {},
    })),
  };
  for (const k of Object.keys(payload)) if (payload[k] === null) delete payload[k];
  return payload;
}

// ---------------------------------------------------------------- 状态
const state = {
  startedAt: new Date().toISOString(),
  product: PRODUCT,
  broker: BROKER_URL,
  topicPrefix: TOPIC_PREFIX,
  server: SERVER,
  pollSec: POLL_SEC,
  pushSec: PUSH_SEC,
  connected: false,
  published: 0,
  lastPush: null,
  users: [],
  lastError: null,
};
function saveState() {
  try { fs.writeFileSync(OUT_JSON, JSON.stringify(state, null, 2), 'utf8'); } catch (e) { }
}

const lastSent = new Map();   // userId -> {sig, at}

async function pushOnce() {
  let data;
  let stateData = null;
  try {
    data = await httpGetJson(SERVER + '/api/users');
    // 房间级 fall_flag / alert_type / state 只在 /api/state 里，单独取一次
    try { stateData = await httpGetJson(SERVER + '/api/state'); } catch (e2) { /* 可选 */ }
  } catch (e) {
    state.lastError = '拉取用户数据失败: ' + e.message;
    console.log('  ✖ ' + state.lastError);
    saveState();
    return false;
  }
  const users = data.users || [];
  const now = Date.now();
  const pushed = [];

  const stateUnits = (stateData && stateData.units) || [];
  for (const u of users) {
    const unitState = stateUnits.find(x => x.unit === u.user_id) || null;
    const payload = buildPayload(u, unitState);
    const devId = pcDeviceId(u.user_id);
    const topic = TOPIC_PREFIX + devId + '/json';
    // 告警字段变化也要立刻推，不等 30s 心跳
    const sigObj = JSON.stringify({ p: payload.metrics, d: payload.devices,
                                    s: u.status, a: payload.alarm });
    const sig = sigObj;
    const prev = lastSent.get(u.user_id);
    const needHeartbeat = !prev || (now - prev.at) >= PUSH_SEC * 1000;
    if (prev && prev.sig === sig && !needHeartbeat) continue;   // 数值没变且心跳未到点

    const text = JSON.stringify(payload);
    if (DRY) {
      state.published++;
      console.log('  [DRY] ' + topic + '\n        ' + (VERBOSE ? text : text.slice(0, 400)));
    } else {
      if (!state.connected || !ws || ws.readyState !== 1) {
        state.lastError = 'MQTT 未连接，稍后重试';
        break;
      }
      ws.send(buildPublish(topic, text));
      state.published++;
    }
    lastSent.set(u.user_id, { sig, at: now });
    pushed.push({
      user_id: u.user_id, name: u.name, device_id: devId, topic,
      online: !!u.online, device_count: u.device_count || 0,
      points: Object.keys(payload.metrics || {}).filter(k => payload.metrics[k] !== null).length,
      at: new Date().toISOString(),
    });
    if (VERBOSE || DRY) console.log('  ↗ ' + u.user_id + ' -> ' + topic
      + '  (' + (u.device_count || 0) + ' 台设备)');
  }

  if (pushed.length) {
    state.lastPush = new Date().toISOString();
    state.users = pushed;
    state.lastError = null;
    console.log('  ↗ 已上行 ' + pushed.length + ' 个用户 / 累计 ' + state.published + ' 条');
  }
  saveState();
  return true;
}

// ---------------------------------------------------------------- 连接
console.log('╔═══════════════════════════════════════════════╗');
console.log('║   本地设备信息 → 迪文云  上行服务                ║');
console.log('╚═══════════════════════════════════════════════╝');
console.log('本地服务: ' + SERVER + '/api/users');
console.log('broker  : ' + BROKER_URL);
console.log('topic   : ' + TOPIC_PREFIX + 'PC_xxxxxxxx/json');
console.log('策略    : 每 ' + POLL_SEC + 's 检查一次；数值变化立即推，最长 ' + PUSH_SEC + 's 心跳推一次');
if (DRY) console.log('模式    : DRY（不连 broker，只打印报文）');
if (ONCE) console.log('模式    : ONCE（推一轮后退出）');
console.log('');

if (DRY) {
  pushOnce().then(() => process.exit(0));
} else {
  var ws = null;                      // var 提升，供 pushOnce 访问
  var buf = Buffer.alloc(0);
  var pingTimer = null, pollTimer = null, onceDone = false;
  const cid = 'yolouplink_' + Date.now() + '_' + Math.floor(Math.random() * 10000);

  function connect() {
    try {
      ws = new WebSocket(BROKER_URL, ['mqtt']);
      ws.binaryType = 'arraybuffer';
    } catch (e) {
      console.error('❌ WebSocket 创建失败: ' + e.message);
      setTimeout(connect, 5000);
      return;
    }
    ws.addEventListener('open', () => {
      console.log('✅ WS 已连接，发送 CONNECT …');
      ws.send(buildConnect(cid, 60));
    });
    ws.addEventListener('message', (ev) => {
      let data;
      if (ev.data instanceof ArrayBuffer) data = Buffer.from(ev.data);
      else if (ArrayBuffer.isView(ev.data)) data = Buffer.from(ev.data.buffer, ev.data.byteOffset, ev.data.byteLength);
      else if (ev.data && typeof ev.data.arrayBuffer === 'function') {
        ev.data.arrayBuffer().then(ab => handle(Buffer.from(ab))); return;
      } else data = Buffer.from(String(ev.data), 'binary');
      handle(data);
    });
    ws.addEventListener('error', (e) => console.error('❌ WS 错误: ' + (e.message || e.type || e)));
    ws.addEventListener('close', (e) => {
      state.connected = false; saveState();
      console.log('🔌 连接关闭 code=' + e.code + '，5 秒后重连…');
      clearInterval(pingTimer);
      if (!ONCE || !onceDone) setTimeout(connect, 5000);
    });
  }

  function handle(data) {
    buf = Buffer.concat([buf, data]);
    const { packets, rest } = parsePackets(buf);
    buf = rest;
    for (const p of packets) {
      if (p.type === 0x20) {
        const rc = p.payload[1];
        if (rc === 0) {
          state.connected = true; state.lastError = null; saveState();
          console.log('✅ CONNACK 成功，开始上行');
          clearInterval(pingTimer);
          pingTimer = setInterval(() => { try { ws.send(Buffer.from([0xc0, 0x00])); } catch (e) { } }, 30000);
          // 连上立刻推一轮；之后按 interval 周期检查
          pushOnce().then(() => { if (ONCE) { onceDone = true; setTimeout(() => process.exit(0), 600); } });
          if (!ONCE && !pollTimer) pollTimer = setInterval(pushOnce, POLL_SEC * 1000);
        } else {
          state.lastError = 'CONNACK rc=' + rc; saveState();
          console.log('❌ ' + state.lastError);
        }
      }
      // PINGRESP 0xD0 与其它报文忽略
    }
  }

  process.on('SIGINT', () => { try { ws.close(); } catch (e) { } process.exit(0); });
  process.on('SIGTERM', () => { try { ws.close(); } catch (e) { } process.exit(0); });
  connect();
}
