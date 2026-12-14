/*
 * 迪文云前端全量 API 路径挖掘 + 设备数据读取接口定位
 *  1) 抓所有业务 chunk 源码
 *  2) 提取全部 APIASK("/xxx/yyy") 调用路径（不限 /merchant/ 前缀）
 *  3) 针对关键词给出上下文
 * 用法：node dwin_cdp_scrape_api.js [keyword...]
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;
const KEYS = process.argv.slice(2).filter(a => !a.startsWith('--'));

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
  let seq=0; const pending=new Map();
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq; const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||45000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败')));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

const API_RE = /APIASK\(\s*["'`]([^"'`]{3,80})["'`]/g;
const PATH_RE = /["'`](\/[a-zA-Z][a-zA-Z0-9_\/-]{3,60})["'`]/g;

async function main(){
  let targets; try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  console.log('👉 '+tab.url);
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable');
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  const rr=await c.send('Runtime.evaluate',{
    expression:`JSON.stringify([...new Set(performance.getEntriesByType('resource').filter(e=>e.initiatorType==='script').map(e=>e.name))])`,
    returnByValue:true});
  c.close();
  const scripts=JSON.parse(rr.result.value);

  const files=new Set(scripts);
  const chunkRe=/["']([0-9a-zA-Z_.-]{1,60}\.[0-9a-f]{6,}\.js)["']/g;
  for(const u of scripts){
    try{ const {body}=await getText(u); let m; while((m=chunkRe.exec(body))){ try{files.add(new URL(m[1],u).href);}catch(_){} } }catch(e){}
  }
  console.log('chunk 总数:',files.size);

  const list=[...files];
  const apiPaths=new Set(), allPaths=new Set(), hits=[];
  let idx=0;
  const worker=async()=>{
    while(idx<list.length){
      const u=list[idx++];
      let body;
      try{ ({body}=await getText(u)); }catch(e){ continue; }
      let m;
      API_RE.lastIndex=0;
      while((m=API_RE.exec(body))) apiPaths.add(m[1]);
      PATH_RE.lastIndex=0;
      while((m=PATH_RE.exec(body))) allPaths.add(m[1]);
      if(KEYS.length){
        for(const k of KEYS){
          let pos=0,n=0;
          while((pos=body.indexOf(k,pos))>=0 && n<3){
            const s=Math.max(0,pos-900), e=Math.min(body.length,pos+k.length+900);
            hits.push({file:u.split('/').pop(),key:k,ctx:body.slice(s,e).replace(/\s+/g,' ')});
            pos+=k.length; n++;
          }
        }
      }
    }
  };
  await Promise.all([worker(),worker(),worker(),worker(),worker(),worker(),worker(),worker()]);

  console.log('\n════ APIASK 路径 ('+apiPaths.size+') ════');
  [...apiPaths].sort().forEach(p=>console.log('  '+p));
  console.log('\n════ 其它 /xxx 路径 ('+allPaths.size+') ════');
  [...allPaths].filter(p=>!apiPaths.has(p)).sort().forEach(p=>console.log('  '+p));

  if(hits.length){
    console.log('\n════ 关键词命中 '+hits.length+' 处 ════');
    hits.forEach((h,i)=>{ console.log('----['+(i+1)+'] '+h.key+' @'+h.file+'----'); console.log(h.ctx); console.log(''); });
  }
  fs.writeFileSync(path.join(__dirname,'dwin_api_all.json'),
    JSON.stringify({apiPaths:[...apiPaths].sort(), allPaths:[...allPaths].sort(), hits},null,2),'utf8');
  console.log('💾 dwin_api_all.json 已保存');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
