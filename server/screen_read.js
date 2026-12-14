#!/usr/bin/env node
/*
 * screen_read.js —— 服务端「主动读屏」一次性探针（与写屏操作对称）
 * ============================================================================
 *
 * 由 screen_link.py 每 N 秒调用一次（subprocess，参数用 JSON 字符串传，不走 shell）：
 *   node screen_read.js --points '[{"identifier":"temperature","addr":"0x2000"}]' \
 *                       --wait 3 --timeout 12
 *
 * 一次调用做三件事：
 *   1) 连接迪文云 MQTT broker（MQTT 3.1.1 over WebSocket，Node 22 内置 WebSocket）
 *   2) SUBSCRIBE /dw/1/tx/{v}/{c}/{p}/#  —— 监听屏/云回送的数据
 *   3) PUBLISH 读命令到 /dw/1/rx/{v}/{c}/{p}/{serial}/{deviceId}/json
 *        {"__command_type":"READ","temperature":"","humidity": ...}
 *      这是迪文云真实抓包里出现过的 READ 报文格式（见 dwin_mqtt_scan.json），
 *      与官方文档 pushCommand 的 type:"jsonCommand" 等价，但不需要 HTTP 白名单。
 *      同时可选在 /dgus 通道发 DGUS 0x83 读变量帧作为第二条读路径。
 *   4) 等待 wait 秒，解析 /tx 上回送的数值（JSON 与 0x83/0x82 帧都认），
 *      stdout 输出一行 JSON 交回 Python。
 *
 * 为什么高频读取走 MQTT 而不是 pushCommand HTTP 接口：
 *   2026-11-11 实测，官方 type:"jsonCommand" 首次调用返回 {"code":0,
 *   "data":{"command":[]}}，紧接着同一台设备再请求即返回
 *   code 10020「请求过于频繁，单台设备每次请求需间隔120秒」。
 *   也就是该接口天然限频 120 秒/台设备，做不了「每几秒读一次」。
 *   MQTT 出站连接不受此限频（也不受 IP 白名单约束），
 *   且已有 screen_publish.js 长期验证可用。官方 jsonCommand 由 screen_link.py
 *   按 >=120 秒间隔作为补充通道调用，两者互补。
 *
 * 输出：{"ok":true,"sent":6,"received":4,"values":{...},"requests":[...],...}
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const has = (n) => process.argv.includes('--' + n);

const LIVE_CFG = path.join(__dirname, 'dwin_cloud_live.json');
let LIVE = {};
try { LIVE = JSON.parse(fs.readFileSync(LIVE_CFG, 'utf8')); } catch (e) { /* 用内置兜底 */ }

const BR = LIVE.broker || {};
const HOST = arg('host', BR.host || '47.99.38.207');
const PORT = arg('port', String(BR.port || 31884));
const BPATH = arg('path', BR.path || '/mqtt');
const URL_WS = `ws://${HOST}:${PORT}${BPATH}`;

const P = LIVE.product || {};
const DEV = {
  venderId: P.venderId || 3884,
  catid: P.catid || 28,
  productId: P.productId || 7078,
  serial: P.deviceSerial || '781c3c826b5d',
  deviceId: P.deviceId || '1_161910_BtIqBniH',
};
try { Object.assign(DEV, JSON.parse(arg('device', '{}'))); } catch (e) { /* ignore */ }

let POINTS = [];
try { POINTS = JSON.parse(arg('points', '[]')); } catch (e) { POINTS = []; }
if (!Array.isArray(POINTS)) POINTS = [];
POINTS = POINTS.filter(p => p && p.identifier).map(p => ({
  identifier: String(p.identifier),
  addr: Number(typeof p.addr === 'string' ? parseInt(p.addr, 16) : (p.addr || 0)),
}));

const WAIT_MS = Math.max(500, parseFloat(arg('wait', '3')) * 1000 || 3000);
const TIMEOUT_MS = Math.max(WAIT_MS + 2000, parseFloat(arg('timeout', '12')) * 1000 || 12000);
const SEND_DGUS = !has('no-dgus');
const VERBOSE = has('verbose');

const RX_BASE = `/dw/1/rx/${DEV.venderId}/${DEV.catid}/${DEV.productId}/${DEV.serial}/${DEV.deviceId}`;
const TX_PREFIX = `/dw/1/tx/${DEV.venderId}/${DEV.catid}/${DEV.productId}/`;
const SUB_TOPIC = TX_PREFIX + '#';

// ---------------------------------------------------------------- MQTT 3.1.1 编解码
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
function buildPublish(topic, str) {
  const tb = Buffer.from(topic, 'utf8'), pb = Buffer.from(str, 'utf8');
  const v = Buffer.concat([Buffer.from([tb.length >> 8, tb.length & 0xff]), tb, pb]);
  return Buffer.concat([Buffer.from([0x30]), encLen(v.length), v]);
}
function parsePackets(buf) {
  const pk = []; let off = 0;
  while (off < buf.length) {
    if (buf.length - off < 2) break;
    const type = buf[off] & 0xf0, flags = buf[off] & 0x0f;
    let mult = 1, len = 0, i = off + 1, bytes = 0, digit;
    do {
      if (i >= buf.length) return { pk, rest: buf.slice(off) };
      digit = buf[i++]; len += (digit & 127) * mult; mult *= 128; bytes++;
      if (bytes > 4) break;
    } while ((digit & 128) !== 0);
    const total = (i - off) + len;
    if (buf.length - off < total) return { pk, rest: buf.slice(off) };
    pk.push({ type, flags, payload: buf.slice(i, i + len) });
    off += total;
  }
  return { pk, rest: buf.slice(off) };
}
function hex4(n) { return (n & 0xffff).toString(16).toUpperCase().padStart(4, '0'); }

// ---------------------------------------------------------------- 读取报文
function buildRequests() {
  const out = [];
  if (has('combined')) {
    // 一条报文带全部标识符：官方文档示例就是 {"__command_type":"READ","switch":"","temperature":""}
    // 相比 5 条单独 READ，云端压力小得多，高频轮询更不容易被限频。
    const cmd = { __command_type: 'READ' };
    for (const p of POINTS) cmd[p.identifier] = '';
    out.push({ topic: RX_BASE + '/json', payload: JSON.stringify(cmd), kind: 'json-read-combined' });
  } else {
    // 一个标识符一条 READ，完全对齐云端抓包里的真实报文：
    //   {"yewei":"","__command_type":"READ"}  /  {"switch":"","__command_type":"READ"}
    for (const p of POINTS) {
      const cmd = { __command_type: 'READ' };
      cmd[p.identifier] = '';
      out.push({ topic: RX_BASE + '/json', payload: JSON.stringify(cmd), kind: 'json-read' });
    }
  }
  if (SEND_DGUS && POINTS.length) {
    // DGUS 0x83 读变量帧：5A A5 04 83 <addrH addrL> <读几个字>
    const frames = POINTS.map(p => '5AA50483' + hex4(p.addr) + '01').join('');
    out.push({ topic: RX_BASE + '/dgus', payload: frames, kind: 'dgus-read' });
  }
  return out;
}
const REQUESTS = buildRequests();
// 调试用：额外附带的 PUBLISH 报文（例如一条写帧，用来验证订阅通道确实能收到回显）
try {
  const extra = JSON.parse(arg('extra', '[]'));
  if (Array.isArray(extra)) {
    for (const m of extra) {
      if (m && m.topic) REQUESTS.push({ topic: String(m.topic), payload: String(m.payload || ''), kind: 'extra' });
    }
  }
} catch (e) { /* ignore */ }

// ---------------------------------------------------------------- 应答解析
const BY_IDENT = {};
const BY_ADDR = {};
for (const p of POINTS) {
  BY_IDENT[p.identifier.toLowerCase()] = p;
  if (p.addr) BY_ADDR[p.addr] = p;
}
const values = {};          // identifier -> {value, addr, at, topic, source}
const samples = [];         // 原始应答摘要（最多 30 条）
let received = 0;           // 收到的 /tx 报文数

function toNum(v) {
  if (typeof v === 'number' && isFinite(v)) return Math.round(v * 100) / 100;
  if (typeof v === 'boolean') return v ? 1 : 0;
  if (typeof v === 'string' && v.trim() !== '') {
    const n = Number(v);
    if (isFinite(n)) return Math.round(n * 100) / 100;
  }
  return null;
}
function put(p, value, addr, topic, source, at) {
  if (!p || value === null) return;
  const prev = values[p.identifier];
  if (prev && prev.at && at && new Date(at) < new Date(prev.at)) return;
  values[p.identifier] = {
    value, addr: addr || p.addr, at: at || new Date().toISOString(),
    topic, source,
  };
  if (samples.length < 30) samples.push({ ident: p.identifier, value, addr, topic, source, at });
}
function pickJson(obj, topic, at) {
  if (!obj || typeof obj !== 'object') return;
  // 跳过纯命令报文（READ/WRITE 请求回显），它不含数值
  const cmdType = String(obj.__command_type || obj.command_type || '');
  for (const [k, v] of Object.entries(obj)) {
    if (k.startsWith('__')) continue;
    const p = BY_IDENT[k.toLowerCase()] || BY_IDENT[String(v && v.identifier || '').toLowerCase()];
    const num = toNum(v);
    if (p && num !== null) put(p, num, p.addr, topic, cmdType === 'WRITE' ? 'json-echo-write' : 'json-read-reply', at);
  }
  for (const wrap of ['data', 'params', 'point', 'points', 'value', 'command']) {
    const w = obj[wrap];
    if (!w) continue;
    if (Array.isArray(w)) {
      for (const e of w) {
        if (!e || typeof e !== 'object') continue;
        const p = BY_IDENT[String(e.identifier || e.name || e.key || '').toLowerCase()] || BY_ADDR[Number(e.addr || e.address)];
        const num = toNum(e.value);
        if (p && num !== null) put(p, num, Number(e.addr || p.addr), topic, 'json-read-reply', at);
      }
    } else if (typeof w === 'object') {
      for (const [k, v] of Object.entries(w)) {
        if (k.startsWith('__')) continue;
        const p = BY_IDENT[k.toLowerCase()] || BY_ADDR[Number(k)];
        const num = toNum(v);
        if (p && num !== null) put(p, num, p.addr, topic, 'json-read-reply', at);
      }
    }
  }
}
function parseDgusHex(hex, topic, at) {
  let buf;
  try { buf = Buffer.from(hex.replace(/\s+/g, ''), 'hex'); } catch (e) { return; }
  for (let i = 0; i + 7 <= buf.length; i++) {
    if (buf[i] !== 0x5a || buf[i + 1] !== 0xa5) continue;
    const cmd = buf[i + 3];
    const addr = buf.readUInt16BE(i + 4);
    if (cmd === 0x83) {                       // 读变量应答：addr + 字数 + 数据
      const cnt = buf[i + 6] || 1;
      for (let j = 0; j < cnt && i + 7 + 2 * (j + 1) <= buf.length; j++) {
        const a = addr + 2 * j;
        const p = BY_ADDR[a];
        if (p) put(p, buf.readUInt16BE(i + 7 + 2 * j), a, topic, 'dgus-83-read-reply', at);
      }
    } else if (cmd === 0x82) {               // 写帧（可能是我们自己的下发回显）
      const p = BY_ADDR[addr];
      if (p && i + 8 <= buf.length) put(p, buf.readUInt16BE(i + 6), addr, topic, 'dgus-82-echo', at);
    }
  }
}
function handleTx(topic, body, at) {
  if (!topic.startsWith(TX_PREFIX)) return;
  if (topic.includes('/PCUPLINK/')) return;       // 忽略本机上行回环
  received++;
  const text = body.toString('utf8');
  if (topic.endsWith('/json')) {
    let obj = null;
    try { obj = JSON.parse(text); }
    catch (e) {
      try { obj = JSON.parse(Buffer.from(text.trim(), 'base64').toString('utf8')); } catch (e2) { obj = null; }
    }
    if (obj) pickJson(obj, topic, at);
    if (VERBOSE) console.error('  <- ' + topic + '  ' + text.slice(0, 180));
  } else if (topic.endsWith('/dgus')) {
    if (/^[0-9a-fA-F\s]+$/.test(text.slice(0, 256))) parseDgusHex(text, topic, at);
    else parseDgusHex(body.toString('hex'), topic, at);
    if (VERBOSE) console.error('  <- ' + topic + '  ' + text.slice(0, 120));
  }
}

// ---------------------------------------------------------------- 主流程
const cid = 'yoloread_' + Date.now() + '_' + Math.floor(Math.random() * 10000);
let ws = null, buf = Buffer.alloc(0), sent = 0, startedAt = 0, finished = false;
let waitTimer = null;
const overall = setTimeout(() => done({ ok: false, error: '整体超时', sent, received }), TIMEOUT_MS);

function done(obj) {
  if (finished) return;
  finished = true;
  clearTimeout(overall);
  if (waitTimer) clearTimeout(waitTimer);
  const res = {
    ok: !!obj.ok,
    sent, received,
    waitedMs: startedAt ? Date.now() - startedAt : 0,
    values, samples,
    requests: REQUESTS.map(m => ({ topic: m.topic, payload: m.payload.slice(0, 300), kind: m.kind })),
    subscribe: SUB_TOPIC,
    broker: URL_WS,
    ...obj,
  };
  delete res.values;      // 避免被 obj 覆盖
  res.values = values;
  console.log(JSON.stringify(res));
  try { ws.close(); } catch (e) { /* ignore */ }
  setTimeout(() => process.exit(0), 30);
}

function sendReads() {
  for (const m of REQUESTS) {
    ws.send(buildPublish(m.topic, m.payload));
    sent++;
    if (VERBOSE) console.error('  -> ' + m.topic + '  ' + m.payload.slice(0, 160));
  }
  startedAt = Date.now();
  waitTimer = setTimeout(() => done({
    ok: true, note: '读取命令已下发，等待应答窗口结束',
    replyPoints: Object.keys(values).length,
  }), WAIT_MS);
}

try {
  ws = new WebSocket(URL_WS, ['mqtt']);
} catch (e) {
  done({ ok: false, error: 'WebSocket 构造失败: ' + e.message });
}
if (ws) {
  ws.binaryType = 'arraybuffer';
  ws.addEventListener('open', () => ws.send(buildConnect(cid, 60)));
  ws.addEventListener('error', (e) => done({ ok: false, error: 'WS 错误: ' + (e.message || e.type || e) }));
  ws.addEventListener('close', () => { if (!finished) done({ ok: sent > 0, error: sent > 0 ? '' : '连接被关闭' }); });
  ws.addEventListener('message', (ev) => {
    let data;
    if (ev.data instanceof ArrayBuffer) data = Buffer.from(ev.data);
    else if (ArrayBuffer.isView(ev.data)) data = Buffer.from(ev.data.buffer, ev.data.byteOffset, ev.data.byteLength);
    else if (ev.data && typeof ev.data.arrayBuffer === 'function') {
      ev.data.arrayBuffer().then(ab => handlePackets(Buffer.from(ab))).catch(() => {});
      return;
    } else data = Buffer.from(String(ev.data), 'binary');
    handlePackets(data);
  });
}

function handlePackets(data) {
  buf = Buffer.concat([buf, data]);
  const { pk, rest } = parsePackets(buf);
  buf = rest;
  for (const p of pk) {
    if (p.type === 0x20) {                                  // CONNACK
      if (p.payload[1] !== 0) { done({ ok: false, error: 'CONNACK rc=' + p.payload[1] }); return; }
      ws.send(buildSubscribe(1, SUB_TOPIC, 0));
    } else if (p.type === 0x90) {                           // SUBACK
      sendReads();
    } else if (p.type === 0x30) {                           // PUBLISH
      const tl = p.payload.readUInt16BE(0);
      const topic = p.payload.slice(2, 2 + tl).toString('utf8');
      let off = 2 + tl;
      if (((p.flags >> 1) & 3) > 0) off += 2;
      handleTx(topic, p.payload.slice(off), new Date().toISOString());
    }
  }
}
