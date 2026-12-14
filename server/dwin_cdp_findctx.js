/*
 * 迪文云前端源码检索 —— 抓取业务 chunk，提取指定接口的调用上下文（参数名）
 * 用法：node dwin_cdp_findctx.js [keyword1 keyword2 ...]
 *   例：node dwin_cdp_findctx.js updateCallback setIpWhiteList
 * Node 侧直接 http 抓取（无 CORS 限制），仅通过 CDP 取脚本清单。
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;
const KEYS = process.argv.slice(2).filter(a => !a.startsWith('--'));
const TARGETS = KEYS.length ? KEYS : ['updateCallback', 'setIpWhiteList'];
const CTX = 1100;

function getJSON(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => { let s=''; res.on('data',c=>s+=c); res.on('end',()=>{try{resolve(JSON.parse(s));}catch(_){reject(new Error('非JSON'));}}); });
    req.setTimeout(8000,()=>req.destroy(new Error('超时'))); req.on('error',reject);
  });
}
function getText(url, depth) {
  depth = depth || 0;
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location && depth < 5) {
        res.destroy();
        resolve(getText(new URL(res.headers.location, url).href, depth + 1)); return;
      }
      let s=''; res.setEncoding('utf8'); res.on('data',c=>s+=c);
      res.on('end',()=> resolve({ body:s, code:res.statusCode }));
    });
    req.setTimeout(25000,()=>req.destroy(new Error('超时 '+url)));
    req.on('error',reject);
  });
}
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
  let targets; try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable');
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  const rr=await c.send('Runtime.evaluate',{
    expression:`JSON.stringify([...new Set(performance.getEntriesByType('resource').filter(e=>e.initiatorType==='script').map(e=>e.name))])`,
    returnByValue:true
  });
  c.close();
  const scripts=JSON.parse(rr.result.value);
  console.log('已加载脚本:',scripts.length);

  // 抓主脚本 + 从中提取 chunk 名
  const files=new Set(scripts);
  const chunkRe=/["']([0-9a-zA-Z_.-]{1,60}\.[0-9a-f]{6,}\.js)["']/g;
  for(const u of scripts){
    try{
      const {body}=await getText(u);
      let m; while((m=chunkRe.exec(body))){ try{ files.add(new URL(m[1],u).href);}catch(_){} }
    }catch(e){}
  }
  console.log('含 chunk 候选，总文件数:',files.size);

  // 抓全部并搜关键词
  const list=[...files];
  const hits=[];
  let idx=0;
  const worker=async()=>{
    while(idx<list.length){
      const u=list[idx++];
      let body;
      try{ ({body}=await getText(u)); }catch(e){ continue; }
      for(const k of TARGETS){
        let pos=0, n=0;
        while((pos=body.indexOf(k,pos))>=0 && n<4){
          const s=Math.max(0,pos-CTX), e=Math.min(body.length,pos+k.length+CTX);
          hits.push({ file:u.split('/').pop(), key:k, ctx:body.slice(s,e) });
          pos+=k.length; n++;
        }
      }
    }
  };
  await Promise.all([worker(),worker(),worker(),worker(),worker(),worker()]);
  console.log('\n════ 命中 '+hits.length+' 处 ════\n');
  hits.forEach((h,i)=>{
    console.log('──── ['+(i+1)+'] '+h.key+'  @'+h.file+' ────');
    console.log(h.ctx.replace(/\s+/g,' '));
    console.log('');
  });
  fs.writeFileSync(path.join(__dirname,'dwin_api_ctx.json'), JSON.stringify(hits,null,2),'utf8');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
