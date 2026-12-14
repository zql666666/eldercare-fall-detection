#!/usr/bin/env node
/*
 * screen_publish.js —— 服务端 -> 迪文云 -> 迪文屏 的一次性 MQTT 下行发射器
 * ============================================================================
 *
 * 由 screen_link.py 通过 subprocess 调用（不经过 shell，参数用 JSON 字符串传）：
 *   node screen_publish.js --messages '[{"topic":"...","payload":"..."}, ...]'
 *
 * 为什么是「一次性」进程：
 *   Python 标准库没有 WebSocket 客户端；Node 22 内置 WebSocket。
 *   每次下发建一次 MQTT 3.1.1 over WS 出站连接，发完即退，逻辑简单、无状态、
 *   失败不会拖垮服务端。时间数据默认 5 秒一次，连接开销完全可接受。
 *
 * 下行 topic 格式（由 dwin_mqtt_scan.json 里 708 条真实 rx 流量逆向得到）：
 *   /dw/1/rx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/dgus
 *   /dw/1/rx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/json
 *
 * 输出：stdout 一行 JSON，供 Python 解析：{"ok":true,"sent":2,...} / {"ok":false,...}
 */
'use strict';

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}

const fs = require('node:fs');
const path = require('node:path');
const LIVE_CFG = path.join(__dirname, 'dwin_cloud_live.json');

let LIVE = {};
try { LIVE = JSON.parse(fs.readFileSync(LIVE_CFG, 'utf8')); } catch (e) { /* 用默认值 */ }
const BR = LIVE.broker || {};
const HOST = arg('host', BR.host || '47.99.38.207');
const PORT = arg('port', String(BR.port || 31884));
const BPATH = arg('path', BR.path || '/mqtt');
const TIMEOUT = (parseInt(arg('timeout', '8'), 10) || 8) * 1000;

let MESSAGES = [];
try { MESSAGES = JSON.parse(arg('messages', '[]')); } catch (e) {
  console.log(JSON.stringify({ ok: false, error: 'bad --messages json: ' + e.message }));
  process.exit(0);
}
if (!Array.isArray(MESSAGES) || MESSAGES.length === 0) {
  console.log(JSON.stringify({ ok: false, error: 'no messages' }));
  process.exit(0);
}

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
function buildPublish(topic, str) {
  const tb = Buffer.from(topic, 'utf8'), pb = Buffer.from(str, 'utf8');
  const v = Buffer.concat([Buffer.from([tb.length >> 8, tb.length & 0xff]), tb, pb]);
  return Buffer.concat([Buffer.from([0x30]), encLen(v.length), v]);
}
function parsePackets(buf) {
  const pk = []; let off = 0;
  while (off < buf.length) {
    if (buf.length - off < 2) break;
    const type = buf[off] & 0xf0;
    let mult = 1, len = 0, i = off + 1, bytes = 0, digit;
    do {
      if (i >= buf.length) return { pk, rest: buf.slice(off) };
      digit = buf[i++]; len += (digit & 127) * mult; mult *= 128; bytes++;
      if (bytes > 4) break;
    } while ((digit & 128) !== 0);
    const total = (i - off) + len;
    if (buf.length - off < total) return { pk, rest: buf.slice(off) };
    pk.push({ type, payload: buf.slice(i, i + len) });
    off += total;
  }
  return { pk, rest: buf.slice(off) };
}

const cid = 'yolodown_' + Date.now() + '_' + Math.floor(Math.random() * 10000);
const url = 'ws://' + HOST + ':' + PORT + BPATH;
let buf = Buffer.alloc(0);
let connack = false;
let sent = 0;
let finished = false;

function done(obj) {
  if (finished) return;
  finished = true;
  console.log(JSON.stringify(obj));
  try { ws.close(); } catch (e) { /* ignore */ }
  setTimeout(() => process.exit(0), 30);
}

const timer = setTimeout(() => done({ ok: false, sent, error: 'timeout', broker: url }), TIMEOUT);

let ws;
try {
  ws = new WebSocket(url, ['mqtt']);
} catch (e) {
  clearTimeout(timer);
  console.log(JSON.stringify({ ok: false, error: 'WebSocket 构造失败: ' + e.message }));
  process.exit(0);
}
ws.binaryType = 'arraybuffer';

ws.addEventListener('open', () => { ws.send(buildConnect(cid, 60)); });
ws.addEventListener('error', (e) => {
  clearTimeout(timer);
  done({ ok: false, sent, error: 'WS 错误: ' + (e.message || String(e)) });
});
ws.addEventListener('close', () => {
  if (!finished) { clearTimeout(timer); done({ ok: sent > 0, sent, error: sent > 0 ? '' : '连接被关闭' }); }
});
ws.addEventListener('message', (ev) => {
  let data;
  if (ev.data instanceof ArrayBuffer) data = Buffer.from(ev.data);
  else if (ArrayBuffer.isView(ev.data)) data = Buffer.from(ev.data.buffer, ev.data.byteOffset, ev.data.byteLength);
  else if (ev.data && typeof ev.data.arrayBuffer === 'function') {
    ev.data.arrayBuffer().then(ab => handle(Buffer.from(ab))).catch(() => {});
    return;
  } else data = Buffer.from(String(ev.data), 'binary');
  handle(data);
});

function handle(data) {
  buf = Buffer.concat([buf, data]);
  const { pk, rest } = parsePackets(buf);
  buf = rest;
  for (const p of pk) {
    if (p.type === 0x20) {                       // CONNACK
      const rc = p.payload[1];
      if (rc !== 0) {
        clearTimeout(timer);
        done({ ok: false, sent, error: 'CONNACK returnCode=' + rc });
        return;
      }
      connack = true;
      for (const m of MESSAGES) {
        if (!m || !m.topic) continue;
        ws.send(buildPublish(String(m.topic), String(m.payload == null ? '' : m.payload)));
        sent++;
      }
      // 留一点时间让帧 flush 出去
      setTimeout(() => { clearTimeout(timer); done({ ok: true, sent, broker: url }); }, 250);
    }
  }
}
