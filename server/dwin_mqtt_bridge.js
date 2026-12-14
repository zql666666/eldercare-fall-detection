#!/usr/bin/env node
/*
 * dwin_mqtt_bridge.js —— 迪文云 MQTT -> 本地社区服务器  服务模块
 * ============================================================================
 *
 * 【为什么不用内网穿透】
 *   迪文云 MQTT broker:  ws://47.99.38.207:31884/mqtt
 *   电脑端主动「出站」连 broker 并订阅，属于标准的客户端模式：
 *   - 不需要公网 IP、不需要端口映射、不需要云平台回调白名单
 *   - 运营商 CGNAT / 校园网 / 家庭路由防火墙 全都不影响
 *   - 内网穿透(HTTP 回调)那条路作为【备用】仍然保留在 dwin_cloud_bridge.py
 *
 * 【数据流】
 *   迪文屏(WIFI-10) --MQTT--> 迪文云 broker --MQTT--> 本服务
 *        --> 解析 JSON / DGUS 帧 --> POST http://127.0.0.1:8800/api/report
 *        --> community_server 落库 --> 大屏 dashboard.html 实时显示
 *
 * 【Topic 结构】（2026-11-05 抓云端真实流量逆向确认）
 *   /dw/1/tx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/dgus   设备上报(DGUS二进制帧)
 *   /dw/1/tx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/json   设备上报(JSON)
 *   /dw/1/tx/system/alive                                            心跳
 *   本产品(3884/28/7078)可整体订阅： /dw/1/tx/3884/28/7078/#
 *
 * 【数据点映射】（迪文云网页实际配置，见 dwin_cloud_live.json）
 *   0x2000 temperature   环境温度
 *   0x2100 humidity      环境湿度
 *   0x2300 human_detect  人体识别
 *   0x2450 smoke_num     烟雾数值
 *   0x2700 illuminance   光照强度
 *   地址不连续，必须逐点解析；旧地址 0x1009~0x100D 仅作历史兼容。
 *
 * 用法：
 *   node dwin_mqtt_bridge.js                        # 默认订阅本产品命名空间
 *   node dwin_mqtt_bridge.js --subscribe '#'         # 订阅全部（调试用，会很吵）
 *   node dwin_mqtt_bridge.js --server http://127.0.0.1:8800 --unit "322室 zql"
 *   node dwin_mqtt_bridge.js --dry                   # 只打印解析结果，不上报
 */
'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

// ---------------------------------------------------------------- 参数
function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const has = (n) => process.argv.includes('--' + n);

const CFG_FILE = path.join(__dirname, 'dwin_cloud_result.json');
const LIVE_CFG_FILE = path.join(__dirname, 'dwin_cloud_live.json');
let BROKER_HOST = arg('host', '47.99.38.207');
let BROKER_PORT = arg('port', '31884');
let BROKER_PATH = arg('path', '/mqtt');
const SUBSCRIBE = arg('subscribe', '');           // 空 = 用产品命名空间自动推导
const SERVER = arg('server', 'http://127.0.0.1:8800');
const UNIT = arg('unit', '322室 zql');
const DRY = has('dry');
const VERBOSE = has('verbose');
const REPLAY = arg('replay', '');                  // 读一个抓包文件重放解析
const OUT_JSON = arg('out', path.join(__dirname, 'dwin_mqtt_state.json'));

// 云产品信息（productId / venderId / catid 决定订阅命名空间）
// 真值源 = dwin_cloud_live.json（迪文云网页截图核对），dwin_cloud_result.json 仅兜底
let PRODUCT = { productId: 7078, venderId: 3884, catid: 28 };
let LIVE = {};
try {
  LIVE = JSON.parse(fs.readFileSync(LIVE_CFG_FILE, 'utf8'));
  const p = LIVE.product || {};
  if (p.productId) PRODUCT.productId = p.productId;
  if (p.venderId) PRODUCT.venderId = p.venderId;
  if (p.catid) PRODUCT.catid = p.catid;
  const b = LIVE.broker || {};
  // 命令行参数优先于配置文件
  if (b.host && !process.argv.includes('--host')) BROKER_HOST = b.host;
  if (b.port && !process.argv.includes('--port')) BROKER_PORT = String(b.port);
  if (b.path && !process.argv.includes('--path')) BROKER_PATH = b.path;
} catch (e) { /* 用默认值 */ }
try {
  const r = JSON.parse(fs.readFileSync(CFG_FILE, 'utf8'));
  if (!LIVE.product) {
    if (r.productId) PRODUCT.productId = r.productId;
    if (r.venderId) PRODUCT.venderId = r.venderId;
    if (r.category && r.category.catid) PRODUCT.catid = r.category.catid;
  }
} catch (e) { /* 用默认值 */ }

const NS = `/dw/1/tx/${PRODUCT.venderId}/${PRODUCT.catid}/${PRODUCT.productId}/#`;
const TOPIC = SUBSCRIBE || NS;

// 数据点：以迪文云网页实际配置为准（dwin_cloud_live.json）
//   temperature 0x2000 / humidity 0x2100 / human_detect 0x2300
//   smoke_num   0x2450 / illuminance 0x2700      ← 地址不连续，不能按区间读
const ADDR_MAP = {};        // canonical identifier -> 真实地址(十进制)
const EXTRA_KEY = {};       // canonical identifier -> /api/report 的 extra 字段名
const ADDR_TO_IDENT = {};   // 地址 -> canonical identifier
for (const p of ((LIVE.points) || [
  { identifier: 'temperature', addrDec: 0x2000, key: 'temp' },
  { identifier: 'humidity', addrDec: 0x2100, key: 'humidity' },
  { identifier: 'human_detect', addrDec: 0x2300, key: 'human_detect' },
  { identifier: 'smoke_num', addrDec: 0x2450, key: 'smoke' },
  { identifier: 'illuminance', addrDec: 0x2700, key: 'illuminance' },
])) {
  const a = Number(p.addrDec ?? (typeof p.addr === 'string' ? parseInt(p.addr, 16) : p.addr));
  if (!isFinite(a)) continue;
  ADDR_MAP[p.identifier] = a;
  EXTRA_KEY[p.identifier] = p.key || p.identifier;
  ADDR_TO_IDENT[a] = p.identifier;
}
// 历史地址兼容（旧配置 0x1009~0x100D / 曾建议的 0x1010~0x1014）
const LEGACY_ADDR = {
  4105: 'smoke_num', 4106: 'temperature', 4107: 'illuminance',
  4108: 'humidity', 4109: 'human_detect',
  0x1010: 'temperature', 0x1011: 'smoke_num', 0x1012: 'illuminance',
  0x1013: 'humidity', 0x1014: 'human_detect',
};
for (const [a, id] of Object.entries(LEGACY_ADDR)) ADDR_TO_IDENT[Number(a)] = id;

const IDENT_ALIASES = {
  smoke: 'smoke_num', smoke_num: 'smoke_num', smoke_alarm: 'smoke_num',
  smoke_value: 'smoke_num', smoke_concentration: 'smoke_num',
  temperature: 'temperature', temp: 'temperature', temperature_c: 'temperature',
  illuminance: 'illuminance', light: 'illuminance', lux: 'illuminance',
  humidity: 'humidity', hum: 'humidity', rh: 'humidity',
  human_detect: 'human_detect', human: 'human_detect', person: 'human_detect',
  persons: 'human_detect', pir: 'human_detect',
};

// ---------------------------------------------------------------- MQTT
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
function buildSubscribe(pid, topic, qos) {
  const v = Buffer.concat([Buffer.from([pid >> 8, pid & 0xff]), utf8(topic), Buffer.from([qos])]);
  return Buffer.concat([Buffer.from([0x82]), encLen(v.length), v]);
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
    packets.push({ type, flags: buf[off] & 0x0f, payload: buf.slice(i, i + len) });
    off += total;
  }
  return { packets, rest: buf.slice(off) };
}

// ---------------------------------------------------------------- 解析
/** 从 JSON payload 中提取数据点。兼容两种形态：
 *  A) {"temperature":26,"humidity":55,"__time":123}   —— 扁平键值
 *  B) {"data":{"temperature":26}}  / {"params":{...}}
 */
function parseJsonPayload(obj) {
  const out = [];
  const pick = (src) => {
    if (!src || typeof src !== 'object') return;
    for (const [k, v] of Object.entries(src)) {
      if (k.startsWith('__')) continue;
      const ident = IDENT_ALIASES[String(k).toLowerCase()];
      if (!ident) continue;
      const num = toNum(v);
      if (num === null) continue;
      out.push({ ident, addr: ADDR_MAP[ident], value: num });
    }
  };
  pick(obj);
  if (!out.length && obj && typeof obj === 'object') {
    pick(obj.data); pick(obj.params); pick(obj.point); pick(obj.value);
    if (obj.data && Array.isArray(obj.data)) {
      for (const e of obj.data) {
        if (!e || typeof e !== 'object') continue;
        const ident = IDENT_ALIASES[String(e.identifier || e.name || '').toLowerCase()];
        if (!ident) continue;
        const num = toNum(e.value);
        if (num !== null) out.push({ ident, addr: ADDR_MAP[ident], value: num });
      }
    }
  }
  return out;
}

function toNum(v) {
  if (typeof v === 'number' && isFinite(v)) return Math.round(v * 100) / 100;
  if (typeof v === 'boolean') return v ? 1 : 0;
  if (typeof v === 'string') {
    const n = parseFloat(v);
    if (isFinite(n)) return Math.round(n * 100) / 100;
  }
  return null;
}

/** 解析 DGUS 二进制帧。DGUS 写变量帧格式： 5A A5 05 82 <addrH addrL> <valH valL> <checksum>
 *  云上 /dgus 主题上报的是设备变量区的原始内容；这里按 2 字节/变量(addr=0x1000+2*i) 解。
 *  若无法确定起始地址，则退化为「按 identifier 关键字」匹配 JSON 分支。
 */
function parseDgusPayload(buf) {
  // 情形1：文本型（payload 其实是十六进制字符串）
  const text = buf.toString('utf8');
  if (/^[0-9a-fA-F\s]+$/.test(text.slice(0, 64)) && text.trim().length >= 8) {
    const hex = text.replace(/\s+/g, '');
    try { return { kind: 'hex', items: parseDgusHex(hex) }; } catch (e) { /* fallthrough */ }
  }
  // 情形2：二进制。找 5A A5 帧头
  for (let i = 0; i < Math.min(buf.length - 6, 64); i++) {
    if (buf[i] === 0x5a && buf[i + 1] === 0xa5) {
      return { kind: 'binary', items: parseDgusBinary(buf, i) };
    }
  }
  return { kind: 'raw', items: [] };
}

/** 十六进制串 -> 数据点。逐帧按 0x82 写帧的地址匹配（支持不连续的真实地址） */
function parseDgusHex(hex) {
  const items = [];
  const buf = Buffer.from(hex, 'hex');
  // 逐字节扫帧头：真实数据点地址不连续，可能有多帧拼接（注意 <= 边界，别漏最后一帧）
  for (let i = 0; i <= Math.max(0, buf.length - 8); i++) {
    if (buf[i] === 0x5a && buf[i + 1] === 0xa5 && buf[i + 3] === 0x82) {
      const addr = buf.readUInt16BE(i + 4);
      const val = buf.readUInt16BE(i + 6);
      const ident = identByAddr(addr);
      if (ident) items.push({ ident, addr, value: val });
    }
  }
  return items;
}
function parseDgusBinary(buf, off) {
  const items = [];
  // 逐字节扫 5A A5 帧头，兼容多帧拼接 / 帧内无校验位 / 地址不连续
  for (let i = off; i + 8 <= buf.length; i++) {
    if (buf[i] !== 0x5a || buf[i + 1] !== 0xa5 || buf[i + 3] !== 0x82) continue;
    const addr = buf.readUInt16BE(i + 4);
    const val = buf.readUInt16BE(i + 6);
    const ident = identByAddr(addr);
    if (ident) items.push({ ident, addr, value: val });
  }
  return items;
}
function identByAddr(addr) {
  return ADDR_TO_IDENT[addr] || null;
}

// ---------------------------------------------------------------- 上报
function httpPostJson(url, payload) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const data = Buffer.from(JSON.stringify(payload), 'utf8');
    const req = http.request({
      hostname: u.hostname, port: u.port || 80, path: u.pathname + u.search,
      method: 'POST', headers: { 'Content-Type': 'application/json', 'Content-Length': data.length },
      timeout: 8000,
    }, (res) => {
      let s = '';
      res.on('data', c => s += c);
      res.on('end', () => resolve({ code: res.statusCode, body: s }));
    });
    req.on('timeout', () => req.destroy(new Error('超时')));
    req.on('error', reject);
    req.write(data); req.end();
  });
}

const state = {
  startedAt: new Date().toISOString(),
  product: PRODUCT,
  topic: TOPIC,
  connected: false, subscribed: false,
  msgs: 0, points: 0, reported: 0,
  devices: {},          // deviceId -> {topic, lastSeen, points}
  lastPayloads: [],
};
const seenAddr = new Map();  // addr -> 上次上报的值（变化才上报）

async function report(items, deviceId, topic) {
  const changed = [];
  for (const it of items) {
    const key = deviceId + ':' + it.addr;
    const prev = seenAddr.get(key);
    if (prev !== undefined && prev === it.value) continue;   // 值没变不刷屏
    seenAddr.set(key, it.value);
    changed.push(it);
  }
  if (!changed.length) return;

  const extra = { source: 'dwin_cloud_mqtt' };
  // 5 个数据点全部写进 extra，服务端 /api/users、/api/user 才能逐项显示
  for (const it of changed) {
    const k = EXTRA_KEY[it.ident];
    if (k) extra[k] = it.value;
  }
  if (extra.human_detect !== undefined) extra.persons = extra.human_detect;

  const devId = deviceId || ('cloud-' + PRODUCT.productId);
  const body = {
    device_id: devId,
    unit: UNIT,
    type: 'heartbeat',
    value: changed.length,
    extra,
  };
  // 云端原始报文逐点长期留存（cloud_points 表 + logs/cloud_raw.jsonl）
  const ingestPayload = {};
  for (const it of changed) ingestPayload[it.ident] = it.value;
  const posts = [
    httpPostJson(SERVER + '/api/report', body),
    httpPostJson(SERVER + '/api/cloud/ingest', {
      source: 'mqtt', topic: topic || '', device_id: devId, unit: UNIT,
      payload: ingestPayload,
    }),
  ];
  // 温度/烟雾单独再报一次，好让服务端触发阈值告警
  for (const it of changed) {
    if (it.ident === 'temperature') posts.push(httpPostJson(SERVER + '/api/report', {
      device_id: devId, unit: UNIT,
      type: 'temp', value: it.value, extra: { source: 'dwin_cloud_mqtt' },
    }));
    if (it.ident === 'smoke_num') posts.push(httpPostJson(SERVER + '/api/report', {
      device_id: devId, unit: UNIT,
      type: 'smoke', value: it.value, extra: { source: 'dwin_cloud_mqtt' },
    }));
  }
  try {
    const rs = await Promise.all(posts);
    state.reported += changed.length;
    console.log('  ↪ 已上报服务端: ' + changed.map(c => `${c.ident}(0x${c.addr.toString(16).toUpperCase()})=${c.value}`).join(', ')
      + '  [HTTP ' + rs.map(r => r.code).join('/') + ']');
  } catch (e) {
    console.log('  ✖ 上报失败: ' + e.message);
  }
}

function deviceIdFromTopic(topic) {
  // /dw/1/tx/{v}/{c}/{p}/{serial}/{deviceId}/{kind}
  const m = topic.match(/^\/dw\/1\/tx\/([^/]+)\/([^/]+)\/([^/]+)\/([^/]+)\/([^/]+)\/([^/]+)$/);
  if (m) return { deviceId: m[5], serial: m[4], venderId: m[1], catid: m[2], productId: m[3], kind: m[6] };
  return { deviceId: 'unknown', kind: topic.split('/').pop() };
}

// ---------------------------------------------------------------- 主流程
console.log('╔═══════════════════════════════════════════════╗');
console.log('║   迪文云 MQTT → 本地服务器  服务模块            ║');
console.log('╚═══════════════════════════════════════════════╝');
console.log('broker  : ws://' + BROKER_HOST + ':' + BROKER_PORT + BROKER_PATH);
console.log('产品    : vender=' + PRODUCT.venderId + ' catid=' + PRODUCT.catid + ' productId=' + PRODUCT.productId);
console.log('订阅    : ' + TOPIC);
console.log('服务端  : ' + SERVER + '   房间=' + UNIT);
if (DRY) console.log('模式    : DRY（只解析，不上报）');
console.log('');

// ---- 重放模式：解析本地抓包文件 ----
if (REPLAY) {
  const raw = JSON.parse(fs.readFileSync(REPLAY, 'utf8'));
  const list = raw.topics || [];
  let n = 0;
  for (const t of list) {
    const meta = deviceIdFromTopic(t.topic);
    let items = [];
    if (meta.kind === 'json') {
      try { items = parseJsonPayload(JSON.parse(t.last)); } catch (e) { items = []; }
    } else if (meta.kind === 'dgus') {
      items = parseDgusPayload(Buffer.from(t.last, 'binary')).items;
    }
    if (items.length) {
      n += items.length;
      console.log('[' + meta.kind + '] ' + t.topic.split('/').slice(1, 4).join('/')
        + ' -> ' + items.map(i => i.ident + '=' + i.value).join(', '));
    }
  }
  console.log('\n共解析出 ' + n + ' 个数据点（来自 ' + list.length + ' 个 topic）');
  process.exit(0);
}

const cid = 'yolobridge_' + Date.now() + '_' + Math.floor(Math.random() * 10000);
const url = 'ws://' + BROKER_HOST + ':' + BROKER_PORT + BROKER_PATH;
let ws, buf = Buffer.alloc(0);
let pingTimer = null, retry = 0;

function connect() {
  try {
    ws = new WebSocket(url, ['mqtt']);
    ws.binaryType = 'arraybuffer';
  } catch (e) { console.error('❌ WebSocket 创建失败:', e.message); process.exit(2); }

  ws.addEventListener('open', () => {
    console.log('✅ WS 已连接 (subprotocol=' + (ws.protocol || '-') + ')，发送 CONNECT ...');
    ws.send(buildConnect(cid, 60));
  });
  ws.addEventListener('message', (ev) => {
    let data;
    if (ev.data instanceof ArrayBuffer) data = Buffer.from(ev.data);
    else if (ArrayBuffer.isView(ev.data)) data = Buffer.from(ev.data.buffer, ev.data.byteOffset, ev.data.byteLength);
    else if (ev.data && typeof ev.data.arrayBuffer === 'function') { ev.data.arrayBuffer().then(ab => handle(Buffer.from(ab))); return; }
    else data = Buffer.from(String(ev.data), 'binary');
    handle(data);
  });
  ws.addEventListener('error', (e) => console.error('❌ WS 错误:', e.message || e.type || e));
  ws.addEventListener('close', (e) => {
    state.connected = false; state.subscribed = false;
    console.log('🔌 连接关闭 code=' + e.code + ' reason=' + (e.reason || '') + '，5 秒后重连…');
    clearInterval(pingTimer);
    setTimeout(connect, 5000);
  });
}

function handle(data) {
  buf = Buffer.concat([buf, data]);
  const { packets, rest } = parsePackets(buf);
  buf = rest;
  packets.forEach(onPacket);
}

function onPacket(p) {
  if (p.type === 0x20) {
    const rc = p.payload[1];
    if (rc === 0) {
      state.connected = true;
      saveState();                       // 连接状态即时落盘，大屏云端链路才不会显示过期
      console.log('✅ CONNACK 成功，订阅 ' + TOPIC);
      ws.send(buildSubscribe(1, TOPIC, 0));
      // MQTT keepalive：发 PINGREQ
      clearInterval(pingTimer);
      pingTimer = setInterval(() => {
        try { ws.send(Buffer.from([0xc0, 0x00])); } catch (e) { }
      }, 30000);
    } else {
      console.log('❌ CONNACK rc=' + rc);
    }
  } else if (p.type === 0x90) {
    state.subscribed = true;
    saveState();
    console.log('✅ SUBACK 成功，监听到设备数据\n');
  } else if (p.type === 0x30) {
    const tl = p.payload.readUInt16BE(0);
    const topic = p.payload.slice(2, 2 + tl).toString('utf8');
    const qos = (p.flags >> 1) & 3;
    let off = 2 + tl; if (qos > 0) off += 2;
    const body = p.payload.slice(off);

    const meta = deviceIdFromTopic(topic);
    if (meta.kind !== 'json' && meta.kind !== 'dgus') {
      if (VERBOSE) console.log('· ' + topic + ' (忽略: ' + meta.kind + ')');
      return;
    }
    // 只处理本产品的设备
    if (meta.productId && String(meta.productId) !== String(PRODUCT.productId)) {
      if (VERBOSE) console.log('· ' + topic + ' (非本产品, 忽略)');
      return;
    }

    // 本机上行服务(dwin_cloud_uplink.js)发布的数据不再回灌，
    // 否则会形成「电脑 → 云 → 桥接器 → 电脑」自循环并刷出假设备。
    if (String(meta.serial || '').toUpperCase() === 'PCUPLINK') {
      if (VERBOSE) console.log('· 忽略本机上行回环: ' + topic);
      return;
    }

    state.msgs++;
    let items = [];
    if (meta.kind === 'json') {
      let obj = null;
      try { obj = JSON.parse(body.toString('utf8')); } catch (e) {
        // 可能是 base64 编码的 JSON
        try { obj = JSON.parse(Buffer.from(body.toString('utf8').trim(), 'base64').toString('utf8')); } catch (e2) { obj = null; }
      }
      if (obj && (obj.__source === 'pc_uplink' || obj.source === 'pc_uplink')) {
        if (VERBOSE) console.log('· 忽略本机上行回环: ' + topic);
        return;
      }
      if (obj) items = parseJsonPayload(obj);
      if (VERBOSE) console.log('📨 ' + topic + '  JSON=' + JSON.stringify(obj).slice(0, 300));
    } else {
      const r = parseDgusPayload(body);
      items = r.items;
      if (VERBOSE) console.log('📨 ' + topic + '  ' + r.kind + ' len=' + body.length
        + ' head=' + body.slice(0, 40).toString('hex'));
    }

    if (!items.length) {
      if (VERBOSE) console.log('   （未匹配到已知数据点）');
      return;
    }
    state.points += items.length;
    console.log('★ ' + topic);
    console.log('   ' + items.map(i => `${i.ident}(0x${i.addr.toString(16).toUpperCase()})=${i.value}`).join('  '));

    const dev = state.devices[meta.deviceId] || (state.devices[meta.deviceId] = { topic, points: 0, lastSeen: new Date().toISOString() });
    dev.points += items.length;
    dev.lastSeen = new Date().toISOString();
    state.lastPayloads.unshift({ topic, items, at: dev.lastSeen });
    state.lastPayloads = state.lastPayloads.slice(0, 30);

    if (!DRY) report(items, meta.deviceId, topic);
    saveState();
  } else if (p.type === 0xc0) {
    // PINGRESP
  }
}

function saveState() {
  try {
    fs.writeFileSync(OUT_JSON, JSON.stringify(state, null, 2), 'utf8');
  } catch (e) { }
}

process.on('SIGINT', () => { console.log('\n[EXIT] 停止'); try { ws.close(); } catch (e) { } process.exit(0); });
process.on('SIGTERM', () => { try { ws.close(); } catch (e) { } process.exit(0); });

connect();
