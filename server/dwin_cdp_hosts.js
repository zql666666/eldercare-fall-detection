/*
 * 在所有业务 chunk 中搜索：
 *   - dwinhmi.com.cn 相关的 host:port（含 mqtt/ws 端口）
 *   - MQTT 连接相关关键字（onMessageArrived / Paho / connect( / subscribe）
 *   - Redis 通道相关
 * 用法：node dwin_cdp_hosts.js
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;

function getJSON(url){return new Promise((res,rej)=>{const r=http.get(url,x=>{let s='';x.on('data',c=>s+=c);x.on('end',()=>{try{res(JSON.parse(s));}catch(_){rej(new Error('非JSON'));}});});r.setTimeout(8000,()=>r.destroy(new Error('超时')));r.on('error',rej);});}
function getText(url,depth){depth=depth||0;return new Promise((res,rej)=>{const r=http.get(url,x=>{
  if(x.statusCode>=300&&x.statusCode<400&&x.headers.location&&depth<5){x.destroy();res(getText(new URL(x.headers.location,url).href,depth+1));return;}
  let s='';x.setEncoding('utf8');x.on('data',c=>s+=c);x.on('end',()=>res({body:s,code:x.statusCode}));});
  r.setTimeout(25000,()=>r.destroy(new Error('超时')));r.on('error',rej);});}
function connect(wsUrl){return new Promise((resolve,reject)=>{
  if(typeof WebSocket==='undefined'){reject(new Error('需Node22+'));return;}
  let ws;try{ws=new WebSocket(wsUrl);}catch(e){reject(e);return;}
  let seq=0;const pending=new Map();
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq;const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||45000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败')));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

async function main(){
  let targets;try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable');
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  const rr=await c.send('Runtime.evaluate',{expression:`JSON.stringify([...new Set(performance.getEntriesByType('resource').filter(e=>e.initiatorType==='script').map(e=>e.name))])`,returnByValue:true});
  c.close();
  const scripts=JSON.parse(rr.result.value);
  const files=new Set(scripts);
  const chunkRe=/["']([0-9a-zA-Z_.-]{1,60}\.[0-9a-f]{6,}\.js)["']/g;
  for(const u of scripts){try{const {body}=await getText(u);let m;while((m=chunkRe.exec(body))){try{files.add(new URL(m[1],u).href);}catch(_){}}}catch(e){}}

  // 主动补抓：把所有已知 chunk 文件名的兄弟文件也抓一遍（同一目录）
  const list=[...files];
  const hosts=new Map(), mqttHits=[], redisHits=[];
  let idx=0;
  const worker=async()=>{
    while(idx<list.length){
      const u=list[idx++];
      let body;try{({body}=await getText(u));}catch(e){continue;}
      const fn=u.split('/').pop();
      // host:port / 域名
      let m; const hRe=/[a-zA-Z0-9.-]*dwinhmi\.com\.cn(?::\d{2,5})?/g;
      while((m=hRe.exec(body))) hosts.set(m[0],(hosts.get(m[0])||new Set()).add(fn));
      // 端口字面量 + mqtt 组合
      const pRe=/(?:mqtt|MQTT)[^;{}]{0,160}/g;
      while((m=pRe.exec(body))){ if(m[0].length<170) mqttHits.push({file:fn,txt:m[0].replace(/\s+/g,' ')}); if(mqttHits.length>120) break; }
      if(/redis|Redis/.test(body)){
        const rRe=/[a-zA-Z0-9_$]*(?:redis|Redis)[a-zA-Z0-9_$]*[^;{}]{0,120}/g;
        while((m=rRe.exec(body))){ redisHits.push({file:fn,txt:m[0].replace(/\s+/g,' ')}); if(redisHits.length>60) break; }
      }
    }
  };
  await Promise.all([worker(),worker(),worker(),worker(),worker(),worker(),worker(),worker()]);

  console.log('════ dwinhmi 域名/端口 ════');
  [...hosts.keys()].sort().forEach(h=>console.log('  '+h+'   <- '+[...hosts.get(h)].join(',')));

  console.log('\n════ MQTT 相关片段 ('+mqttHits.length+') ════');
  const seen=new Set();
  mqttHits.forEach(h=>{const k=h.txt.slice(0,60);if(seen.has(k))return;seen.add(k);
    console.log('  ['+h.file+'] '+h.txt);});

  console.log('\n════ Redis 相关片段 ('+redisHits.length+') ════');
  const seen2=new Set();
  redisHits.forEach(h=>{const k=h.txt.slice(0,60);if(seen2.has(k))return;seen2.add(k);
    console.log('  ['+h.file+'] '+h.txt);});

  fs.writeFileSync(path.join(__dirname,'dwin_hosts.json'),JSON.stringify({hosts:[...hosts.keys()],mqtt:mqttHits,redis:redisHits},null,2),'utf8');
  console.log('\n💾 dwin_hosts.json');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
