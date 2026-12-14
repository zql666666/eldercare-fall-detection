/*
 * dwin_mqtt_scan.js — 扫描云端 MQTT，找出属于指定产品/厂商的设备 topic
 *
 * 用途：屏配网上线后，用它确认「你的设备在 MQTT 上的 topic 是什么」，
 *       以及验证设备数据是否真的在上报。
 *
 * topic 结构（2026-11-05 实测自云端真实流量）：
 *   /dw/1/tx/{venderId}/{catid}/{productId}/{serial}/{deviceId}/dgus   设备上报(DGUS帧)
 *   /dw/1/tx/system/alive                                            心跳
 *   /dw/1/rx/...                                                     云->设备下行
 *
 * 用法：
 *   node dwin_mqtt_scan.js --vender 3884 --catid 28 --product 7078 --duration 60
 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');

const HOST = '47.99.38.207';
const PORT = '31884';
const PATH_ = '/mqtt';

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const VENDER = arg('vender', '');
const CATID = arg('catid', '');
const PRODUCT = arg('product', '');
const DURATION = parseInt(arg('duration', '60'), 10);
const FILTER = arg('filter', '');   // 额外的 topic 子串过滤
const SAVE = arg('save', '');

// ---------- MQTT 报文 ----------
function encLen(len){const b=[];do{let d=len%128;len=Math.floor(len/128);if(len>0)d|=0x80;b.push(d);}while(len>0);return Buffer.from(b);}
function utf8(s){const b=Buffer.from(s,'utf8');return Buffer.concat([Buffer.from([b.length>>8,b.length&0xff]),b]);}
function buildConnect(cid,ka){const v=Buffer.concat([utf8('MQTT'),Buffer.from([4,0x02,ka>>8,ka&0xff]),utf8(cid)]);return Buffer.concat([Buffer.from([0x10]),encLen(v.length),v]);}
function buildSubscribe(pid,topic,qos){const v=Buffer.concat([Buffer.from([pid>>8,pid&0xff]),utf8(topic),Buffer.from([qos])]);return Buffer.concat([Buffer.from([0x82]),encLen(v.length),v]);}
function parsePackets(buf){
  const packets=[];let off=0;
  while(off<buf.length){
    if(buf.length-off<2)break;
    const type=buf[off]&0xf0;
    let mult=1,len=0,i=off+1,bytes=0,digit;
    do{ if(i>=buf.length)return{packets,rest:buf.slice(off)}; digit=buf[i++];len+=(digit&127)*mult;mult*=128;bytes++;if(bytes>4)break;}while((digit&128)!==0);
    const total=(i-off)+len;
    if(buf.length-off<total)return{packets,rest:buf.slice(off)};
    packets.push({type,flags:buf[off]&0x0f,payload:buf.slice(i,i+len)});
    off+=total;
  }
  return{packets,rest:buf.slice(off)};
}

const cid='yoloscan_'+Date.now()+'_'+Math.floor(Math.random()*10000);
const url='ws://'+HOST+':'+PORT+PATH_;
console.log('╔══════════════════════════════════════════╗');
console.log('║  迪文云 MQTT 设备扫描器  (零依赖 Node)     ║');
console.log('╚══════════════════════════════════════════╝');
console.log('broker  :',url);
console.log('筛选条件: vender='+(VENDER||'*')+' catid='+(CATID||'*')+' product='+(PRODUCT||'*')+(FILTER?(' filter='+FILTER):''));
console.log('扫描时长:',DURATION,'秒');
console.log('');

const topics=new Map();   // topic -> {count, lastPayload, firstSeen}
let buf=Buffer.alloc(0),connected=false,subAck=false,msgCount=0;

const ws=new WebSocket(url,['mqtt']);
ws.binaryType='arraybuffer';
ws.addEventListener('open',()=>{ console.log('✅ WS 已连接'); ws.send(buildConnect(cid,60)); });
ws.addEventListener('message',(ev)=>{
  let data;
  if(ev.data instanceof ArrayBuffer)data=Buffer.from(ev.data);
  else if(ArrayBuffer.isView(ev.data))data=Buffer.from(ev.data.buffer,ev.data.byteOffset,ev.data.byteLength);
  else if(ev.data&&typeof ev.data.arrayBuffer==='function'){ev.data.arrayBuffer().then(ab=>handle(Buffer.from(ab)));return;}
  else data=Buffer.from(String(ev.data),'binary');
  handle(data);
});
ws.addEventListener('error',e=>console.error('❌ WS 错误:',e.message||e.type));
ws.addEventListener('close',e=>console.log('🔌 关闭 code='+e.code));

function handle(data){
  buf=Buffer.concat([buf,data]);
  const {packets,rest}=parsePackets(buf); buf=rest;
  packets.forEach(p=>{
    if(p.type===0x20){
      const rc=p.payload[1];
      if(rc===0){connected=true;console.log('✅ CONNACK 成功，订阅 # ...');
        ws.send(buildSubscribe(1,'#',0));
      } else console.log('❌ CONNACK rc='+rc);
    } else if(p.type===0x90){
      subAck=true;console.log('✅ SUBACK 成功，开始监听');
    } else if(p.type===0x30){
      msgCount++;
      const tl=p.payload.readUInt16BE(0);
      const topic=p.payload.slice(2,2+tl).toString('utf8');
      const qos=(p.flags>>1)&3;
      let off=2+tl; if(qos>0)off+=2;
      const body=p.payload.slice(off).toString('utf8');
      if(!topics.has(topic))topics.set(topic,{count:0,last:body,at:Date.now()});
      const t=topics.get(topic); t.count++; t.last=body; t.at=Date.now();
      // 命中筛选
      let hit=true;
      if(VENDER)hit=hit&&topic.includes('/'+VENDER+'/');
      if(CATID)hit=hit&&topic.includes('/'+CATID+'/');
      if(PRODUCT)hit=hit&&topic.includes('/'+PRODUCT+'/');
      if(FILTER)hit=hit&&topic.includes(FILTER);
      if(hit){
        console.log('\n★ 命中 ★ topic='+topic);
        console.log('   payload('+body.length+'B): '+body.slice(0,400));
      }
    }
  });
}

setTimeout(()=>{
  console.log('\n════ 扫描结束 ════');
  console.log('收到消息总数:',msgCount,'| 不同 topic 数:',topics.size);
  console.log('\n──── 全部 topic（按出现次数排序，前 30）────');
  const arr=[...topics.entries()].sort((a,b)=>b[1].count-a[1].count);
  arr.slice(0,30).forEach(([t,v])=>console.log('  '+String(v.count).padStart(5)+'x  '+t));
  // 提取可能的设备列表（tx 路径、且带 dgus 或类似后缀）
  console.log('\n──── 设备类 topic 汇总 ────');
  const devs=new Set();
  arr.forEach(([t])=>{ const m=t.match(/^\/dw\/1\/tx\/(\d+)\/(\d+)\/(\d+)\/([^\/]+)\/([^\/]+)\/(.+)$/); if(m)devs.add(JSON.stringify({vender:m[1],catid:m[2],product:m[3],serial:m[4],device:m[5],kind:m[6]})); });
  [...devs].slice(0,40).forEach(d=>console.log('  '+d));
  if(SAVE){
    fs.writeFileSync(path.join(__dirname,SAVE),JSON.stringify({
      scannedAt:new Date().toISOString(), connected, subAck, msgCount,
      topics:[...topics.entries()].map(([t,v])=>({topic:t,count:v.count,last:v.last})),
    },null,2),'utf8');
    console.log('\n💾 已保存 '+SAVE);
  }
  try{ws.close();}catch(_){}
  process.exit(0);
},DURATION*1000);
