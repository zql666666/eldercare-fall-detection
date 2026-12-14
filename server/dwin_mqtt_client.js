/*
 * dwin_mqtt_client.js — 极简 MQTT 3.1.1 over WebSocket 客户端（零依赖）
 *
 * 为什么自己写：
 *   - pypi 镜像没有 paho-mqtt，npm 也未必有；Node 22 自带 WebSocket，够用。
 *   - 迪文云调试页用的是 Paho MQTT over WebSocket（mqttws31.min.js），
 *     broker: 47.99.38.207:31884，路径 /mqtt，协议 mqttv3.1。
 *
 * 协议要点（MQTT 3.1.1）：
 *   CONNECT  0x10 + 剩余长度 + 协议名 "MQTT"(0,4) + 版本 4 + flags + keepalive + clientId
 *   CONNACK  0x20 + len + [sessionPresent, returnCode]
 *   SUBSCRIBE 0x82 + len + packetId + [topic, qos]
 *   SUBACK   0x90 + len + packetId + returnCodes
 *   PUBLISH  0x30 + len + [flags] + topic + [packetId if qos>0] + payload
 *
 * 用法：
 *   node dwin_mqtt_client.js --host 47.99.38.207 --port 31884 --subscribe "<topic>" [--duration 30]
 *   node dwin_mqtt_client.js --probe      # 只测连通+连上 broker
 */
'use strict';

const HOST = '47.99.38.207';
const PORT = '31884';
const PATH = '/mqtt';

// ---------- 参数 ----------
function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const has = (n) => process.argv.includes('--' + n);

const HOST_ = arg('host', HOST);
const PORT_ = arg('port', PORT);
const TOPIC = arg('subscribe', '');
const DURATION = parseInt(arg('duration', '30'), 10);
const PROBE = has('probe');

// ---------- MQTT 报文构造 ----------
function encodeRemainingLength(len) {
  const bytes = [];
  do {
    let digit = len % 128;
    len = Math.floor(len / 128);
    if (len > 0) digit |= 0x80;
    bytes.push(digit);
  } while (len > 0);
  return Buffer.from(bytes);
}
function utf8(str) {
  const b = Buffer.from(str, 'utf8');
  const len = b.length;
  return Buffer.concat([Buffer.from([len >> 8, len & 0xff]), b]);
}
function buildConnect(clientId, keepalive) {
  const variable = Buffer.concat([
    utf8('MQTT'),           // protocol name
    Buffer.from([4]),       // protocol level 3.1.1
    Buffer.from([0x02]),    // connect flags: clean session
    Buffer.from([keepalive >> 8, keepalive & 0xff]),
    utf8(clientId),
  ]);
  return Buffer.concat([Buffer.from([0x10]), encodeRemainingLength(variable.length), variable]);
}
function buildSubscribe(packetId, topic, qos) {
  const variable = Buffer.concat([
    Buffer.from([packetId >> 8, packetId & 0xff]),
    utf8(topic),
    Buffer.from([qos]),
  ]);
  return Buffer.concat([Buffer.from([0x82]), encodeRemainingLength(variable.length), variable]);
}
function buildPublish(topic, payloadStr, qos) {
  const topicBuf = Buffer.from(topic, 'utf8');
  const payload = Buffer.from(payloadStr, 'utf8');
  let flags = 0x30 | (qos << 1);
  let variable;
  if (qos > 0) {
    variable = Buffer.concat([
      Buffer.from([topicBuf.length >> 8, topicBuf.length & 0xff]),
      topicBuf, Buffer.from([0, 1]), payload,
    ]);
  } else {
    variable = Buffer.concat([
      Buffer.from([topicBuf.length >> 8, topicBuf.length & 0xff]),
      topicBuf, payload,
    ]);
  }
  return Buffer.concat([Buffer.from([flags]), encodeRemainingLength(variable.length), variable]);
}

// ---------- 报文解析 ----------
function parsePackets(buf) {
  const packets = [];
  let off = 0;
  while (off < buf.length) {
    if (buf.length - off < 2) break;
    const type = buf[off] & 0xf0;
    // 解码 remaining length（可变长）
    let multiplier = 1, len = 0, i = off + 1, bytes = 0;
    let digit;
    do {
      if (i >= buf.length) return { packets, rest: buf.slice(off) };
      digit = buf[i++];
      len += (digit & 127) * multiplier;
      multiplier *= 128;
      bytes++;
      if (bytes > 4) break;
    } while ((digit & 128) !== 0);
    const total = (i - off) + len;
    if (buf.length - off < total) return { packets, rest: buf.slice(off) };
    packets.push({ type, flags: buf[off] & 0x0f, payload: buf.slice(i, i + len) });
    off += total;
  }
  return { packets, rest: buf.slice(off) };
}

function parsePublish(pl) {
  // topicLen(2) + topic + [packetId(2) if qos>0] + payload
  const topicLen = pl.readUInt16BE(0);
  const topic = pl.slice(2, 2 + topicLen).toString('utf8');
  let payloadStart = 2 + topicLen;
  const qos = (pl && (arguments)) ? 0 : 0;
  return { topic, payload: pl.slice(payloadStart) };
}

// ---------- 主流程 ----------
const clientId = 'yolo_' + Date.now() + '_' + Math.floor(Math.random() * 10000);
const url = 'ws://' + HOST_ + ':' + PORT_ + PATH;
console.log('╔══════════════════════════════════════════╗');
console.log('║   迪文云 MQTT 客户端 (MQTT3.1.1 over WS)   ║');
console.log('╚══════════════════════════════════════════╝');
console.log('broker :', url);
console.log('clientId:', clientId);
console.log('topic  :', TOPIC || '(未指定)');
console.log('');

let ws, packets = [], connected = false, subscribed = false;
let buf = Buffer.alloc(0);

// broker 可能要求 WebSocket subprotocol。前端 Paho 用 ["mqtt"]（3.1.1）或 ["mqttv3.1"]（3.1）
const SUBPROTO = arg('subprotocol', 'mqtt');
const trySubprotocols = (SUBPROTO === 'auto' ? ['mqtt', 'mqttv3.1'] : [SUBPROTO]);
let wsAttempt = 0;

function handleBytes(data) {
  if (process.env.MQTT_RAW) console.log('RAW ' + data.length + 'B: ' + data.toString('hex').slice(0, 200));
  buf = Buffer.concat([buf, data]);
  const { packets: ps, rest } = parsePackets(buf);
  buf = rest;
  ps.forEach(onPacket);
}

function openWs() {
  const sp = trySubprotocols[wsAttempt];
  try {
    ws = (trySubprotocols.length > 1)
      ? new WebSocket(url, trySubprotocols)
      : new WebSocket(url, [sp]);
    ws.binaryType = 'arraybuffer';
  } catch (e) {
    console.error('❌ 无法创建 WebSocket:', e.message);
    process.exit(2);
  }
  ws.addEventListener('open', () => {
    console.log('✅ WebSocket 已连接 (subprotocol=' + (ws.protocol || '(none)') + ')，发送 MQTT CONNECT ...');
    sendConnect();
  });
  ws.addEventListener('message', (ev) => {
    // Node 的 WebSocket 默认把二进制帧转成字符串（"[object Blob]"）。
    // broker 走的是 Blob，必须用 binaryType='arraybuffer' 才能拿到真实字节。
    let data;
    if (ev.data instanceof ArrayBuffer) data = Buffer.from(ev.data);
    else if (ArrayBuffer.isView(ev.data)) data = Buffer.from(ev.data.buffer, ev.data.byteOffset, ev.data.byteLength);
    else if (ev.data && typeof ev.data.arrayBuffer === 'function') {
      // 异步 Blob：排队处理
      ev.data.arrayBuffer().then(ab => handleBytes(Buffer.from(ab)));
      return;
    }
    else data = Buffer.from(String(ev.data), 'binary');
    handleBytes(data);
  });
  ws.addEventListener('error', (e) => {
    console.error('❌ WebSocket 错误:', e.message || e.type || e);
  });
  ws.addEventListener('close', (e) => {
    console.log('🔌 连接关闭 code=' + e.code + ' reason=' + (e.reason || ''));
  });
}

function sendConnect() {
  const pkt = buildConnect(clientId, 60);
  console.log('→ CONNECT (clientId=' + clientId + ', keepalive=60s)');
  ws.send(pkt);
}

function trySubscribe() {
  if (!TOPIC) return;
  const pkt = buildSubscribe(1, TOPIC, 0);
  console.log('→ SUBSCRIBE "' + TOPIC + '" qos=0');
  ws.send(pkt);
}

function onPacket(p) {
  switch (p.type) {
    case 0x20: { // CONNACK
      const rc = p.payload[1];
      if (rc === 0) {
        connected = true;
        console.log('✅ CONNACK: 连接成功 (returnCode=0)');
        trySubscribe();
      } else {
        console.log('❌ CONNACK: 连接被拒绝 returnCode=' + rc);
        process.exitCode = 3;
        try { ws.close(); } catch (_) {}
      }
      break;
    }
    case 0x90: { // SUBACK
      subscribed = true;
      console.log('✅ SUBACK: 订阅成功 grantedQos=' + p.payload[2]);
      break;
    }
    case 0x30: { // PUBLISH
      const topicLen = p.payload.readUInt16BE(0);
      const topic = p.payload.slice(2, 2 + topicLen).toString('utf8');
      const qos = (p.flags >> 1) & 3;
      let off = 2 + topicLen;
      if (qos > 0) off += 2;
      const body = p.payload.slice(off).toString('utf8');
      console.log('📨 PUBLISH topic=' + topic);
      console.log('   payload: ' + body.slice(0, 2000));
      try {
        const j = JSON.parse(body);
        console.log('   解析: ' + JSON.stringify(j).slice(0, 800));
        if (typeof window !== 'undefined') window.__MQTT_LAST__ = j;
      } catch (_) {}
      break;
    }
    case 0x40: console.log('ℹ️  PUBACK'); break;
    case 0xE0: console.log('⚠️ DISCONNECT from broker'); break;
    case 0xC0: console.log('⚠️ PINGRESP'); break;
    default: console.log('ℹ️ packet type=0x' + p.type.toString(16) + ' len=' + p.payload.length);
  }
}

try {
  openWs();
} catch (e) {
  console.error('❌ 无法创建 WebSocket:', e.message);
  process.exit(2);
}

const t = setTimeout(() => {
  console.log('\n════ 结束（' + DURATION + 's 到时）════');
  console.log('连接状态: connected=' + connected + ' subscribed=' + subscribed);
  try { ws.close(); } catch (_) {}
  process.exit(connected ? 0 : 4);
}, DURATION * 1000);
