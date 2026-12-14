#!/usr/bin/env node
/*
 * dwin_mqtt_publish.js —— 向迪文云 MQTT broker 发布测试数据（模拟屏设备上报）
 *
 * 用途：
 *   1) 在屏还没配网时，用它验证「MQTT → 服务端 → 大屏」整条链路是否通。
 *   2) 作为对照，确认我们订阅的 topic 命名空间/数据格式和云端一致。
 *
 * 用法：
 *   node dwin_mqtt_publish.js --topic /dw/1/tx/3884/28/7078/SERIAL/DEV/dgus
 *   node dwin_mqtt_publish.js --json '{"temperature":27,"humidity":55,"human_detect":1}'
 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return (i >= 0 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--'))
    ? process.argv[i + 1] : dflt;
}
const HOST = arg('host', '47.99.38.207');
const PORT = arg('port', '31884');
const BPATH = arg('path', '/mqtt');
// 真值源 dwin_cloud_live.json：serial=3884_28_7078，5 个点用真实 identifier
let LIVE = {};
try { LIVE = JSON.parse(fs.readFileSync(path.join(__dirname, 'dwin_cloud_live.json'), 'utf8')); } catch (e) { }
const P = (LIVE.product || { productId: 7078, venderId: 3884, catid: 28 });
const NS = `/dw/1/tx/${P.venderId}/${P.catid}/${P.productId}/`;
const SERIAL = P.serial || '3884_28_7078';
const TOPIC = arg('topic', NS + SERIAL + '/1_1_TESTDEV/json');
const PAYLOAD = arg('json', '{"temperature":27,"humidity":58,"human_detect":1,"smoke_num":0,"illuminance":320,"__time":' + Math.floor(Date.now() / 1000) + '}');
const COUNT = parseInt(arg('count', '3'), 10);
const INTERVAL = parseInt(arg('interval', '3'), 10) * 1000;

function encLen(len){const b=[];do{let d=len%128;len=Math.floor(len/128);if(len>0)d|=0x80;b.push(d);}while(len>0);return Buffer.from(b);}
function utf8(s){const b=Buffer.from(s,'utf8');return Buffer.concat([Buffer.from([b.length>>8,b.length&0xff]),b]);}
function buildConnect(cid,ka){const v=Buffer.concat([utf8('MQTT'),Buffer.from([4,0x02,ka>>8,ka&0xff]),utf8(cid)]);return Buffer.concat([Buffer.from([0x10]),encLen(v.length),v]);}
function buildPublish(topic,str,qos){
  const tb=Buffer.from(topic,'utf8'), pb=Buffer.from(str,'utf8');
  let v;
  if(qos>0){ v=Buffer.concat([Buffer.from([tb.length>>8,tb.length&0xff]),tb,Buffer.from([0,1]),pb]); }
  else { v=Buffer.concat([Buffer.from([tb.length>>8,tb.length&0xff]),tb,pb]); }
  return Buffer.concat([Buffer.from([0x30|(qos<<1)]),encLen(v.length),v]);
}
function parsePackets(buf){
  const pk=[];let off=0;
  while(off<buf.length){
    if(buf.length-off<2)break;
    const type=buf[off]&0xf0;let mult=1,len=0,i=off+1,bytes=0,digit;
    do{if(i>=buf.length)return{pk,rest:buf.slice(off)};digit=buf[i++];len+=(digit&127)*mult;mult*=128;bytes++;if(bytes>4)break;}while((digit&128)!==0);
    const total=(i-off)+len; if(buf.length-off<total)return{pk,rest:buf.slice(off)};
    pk.push({type,flags:buf[off]&0x0f,payload:buf.slice(i,i+len)}); off+=total;
  }
  return{pk,rest:buf.slice(off)};
}

const cid='yolopub_'+Date.now()+'_'+Math.floor(Math.random()*10000);
console.log('→ broker :', 'ws://'+HOST+':'+PORT+BPATH);
console.log('→ topic :', TOPIC);
console.log('→ payload:', PAYLOAD);
console.log('');
const ws=new WebSocket('ws://'+HOST+':'+PORT+BPATH,['mqtt']);
ws.binaryType='arraybuffer';
let buf=Buffer.alloc(0), ready=false, n=0;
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
ws.addEventListener('close',e=>{console.log('🔌 关闭 code='+e.code);process.exit(0);});
function handle(data){
  buf=Buffer.concat([buf,data]);
  const {pk,rest}=parsePackets(buf); buf=rest;
  pk.forEach(p=>{
    if(p.type===0x20){
      const rc=p.payload[1];
      if(rc===0){ ready=true; console.log('✅ CONNACK 成功'); startPublish(); }
      else console.log('❌ CONNACK rc='+rc);
    } else if(p.type===0x90){ console.log('✅ SUBACK'); }
  });
}
function startPublish(){
  const timer=setInterval(()=>{
    if(n>=COUNT){ clearInterval(timer); console.log('\n✅ 已发布 '+n+' 条'); setTimeout(()=>{try{ws.close();}catch(e){}process.exit(0);},800); return; }
    n++;
    // 温度轻微波动，便于验证「变化才上报」逻辑
    let obj;
    try{ obj=JSON.parse(PAYLOAD); }catch(e){ obj={}; }
    obj.temperature=(obj.temperature||26)+(n%3===0?1:(n%3===1?-1:0));
    obj.__time=Math.floor(Date.now()/1000);
    const s=JSON.stringify(obj);
    ws.send(buildPublish(TOPIC,s,0));
    console.log('📤 #'+n+' → '+s);
  }, INTERVAL);
}
