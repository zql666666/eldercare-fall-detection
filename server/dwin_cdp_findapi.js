/*
 * 迪文云前端接口逆向 v2
 *  1) 从 Vue Router 拿路由表（找「第三方接口」配置页）
 *  2) 枚举 webpack chunk 映射，抓取全部业务 chunk 源码
 *  3) 汇总所有 /merchant/xxx 接口路径，用于定位真正的「保存 API 信息」接口
 * 前置：调试 Edge(9222) 已登录迪文云
 * 用法：node dwin_cdp_findapi.js
 */
'use strict';
const http = require('node:http');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;

function getJSON(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => { let s=''; res.on('data',c=>s+=c); res.on('end',()=>{try{resolve(JSON.parse(s));}catch(_){reject(new Error('非JSON'));}}); });
    req.setTimeout(5000,()=>req.destroy(new Error('超时'))); req.on('error',reject);
  });
}
function connect(wsUrl){return new Promise((resolve,reject)=>{
  if(typeof WebSocket==='undefined'){reject(new Error('需Node22+'));return;}
  let ws;try{ws=new WebSocket(wsUrl);}catch(e){reject(e);return;}
  let seq=0;const pending=new Map();const logs=[];
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq;const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||45000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,logs,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败')));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.method==='Runtime.consoleAPICalled'){const ps=(m.params.args||[]).map(a=>a.value!==undefined?String(a.value):(a.description||a.type||''));logs.push('['+(m.params.type||'log')+'] '+ps.join(' '));}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

const INJECT = `(async function(){
  const out={routes:[], merchantPaths:[], chunkFiles:[], apiInfoFiles:[], errors:[]};
  const _app=document.querySelector('#app');
  const _vm=_app&&(_app.__vue__||(_app.firstElementChild&&_app.firstElementChild.__vue__));

  // ---- 1. 路由表 ----
  try{
    const rt=_vm.$router;
    const walk=(rs,pre)=>(rs||[]).forEach(r=>{
      const p=(pre||'')+'/'+(r.path||'');
      out.routes.push(p+(r.name?'  ['+r.name+']':''));
      if(r.children&&r.children.length) walk(r.children,p);
    });
    walk(rt.options.routes,'');
  }catch(e){ out.errors.push('routes: '+e.message); }

  // ---- 2. 枚举全部 chunk ----
  const scripts=[...new Set(performance.getEntriesByType('resource').filter(e=>e.initiatorType==='script').map(e=>e.name))];
  const files=new Set(scripts);
  for(const u of scripts){
    try{
      const txt=await fetch(u).then(r=>r.text());
      const re=/["']([0-9a-zA-Z_.-]{1,60}\\.[0-9a-f]{6,}\\.js)["']/g; let m;
      while((m=re.exec(txt))){ try{ files.add(new URL(m[1], u).href); }catch(_){} }
    }catch(e){}
  }
  out.chunkFiles=files.size;

  // ---- 3. 抓全部 chunk，搜 /merchant/ 路径 ----
  const list=[...files];
  const merchant=new Set();
  let idx=0;
  const worker=async()=>{
    while(idx<list.length){
      const u=list[idx++];
      try{
        const txt=await fetch(u).then(r=>r.text());
        const re=/\\/merchant\\/[a-zA-Z0-9_]+/g; let m;
        while((m=re.exec(txt))){ merchant.add(m[0]); }
        if(txt.indexOf('ApiInfo')>=0) out.apiInfoFiles.push(u.split('/').pop());
      }catch(e){}
    }
  };
  await Promise.all([worker(),worker(),worker(),worker(),worker(),worker()]);
  out.merchantPaths=[...merchant].sort();

  window.__APIFIND2__=out;
})();`;

async function main(){
  let targets; try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  console.log('👉 接管：'+(tab.title||'')+' | '+tab.url);
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable'); c.logs.length=0;
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  try{await c.send('Runtime.discardConsoleEntries',{},3000);}catch(_){}
  await c.send('Runtime.evaluate',{expression:'window.__APIFIND2__=null'});
  console.log('🔍 抓取全部 chunk 并汇总 /merchant/ 接口清单 ...');
  const ev=await c.send('Runtime.evaluate',{expression:INJECT,awaitPromise:true,returnByValue:true},180000);
  if(ev&&ev.exceptionDetails)console.error('⚠️ 异常',JSON.stringify(ev.exceptionDetails).slice(0,500));
  const rr=await c.send('Runtime.evaluate',{expression:'window.__APIFIND2__||null',returnByValue:true});
  c.close();
  const r=rr&&rr.result&&rr.result.value;
  if(!r){console.error('❌ 无结果');return;}
  console.log('chunk 文件数:',r.chunkFiles,'| 抓到 /merchant/ 路径:',(r.merchantPaths||[]).length);
  console.log('含 ApiInfo 的文件:',(r.apiInfoFiles||[]).join(', '));
  console.log('──── 路由表 ────');
  (r.routes||[]).forEach(x=>console.log('  '+x));
  console.log('──── /merchant/ 接口清单 ────');
  (r.merchantPaths||[]).forEach(x=>console.log('  '+x));
  console.log('────────────────────');
  if(r.errors&&r.errors.length)console.log('错误:',r.errors.join(' | '));
  try{
    require('node:fs').writeFileSync(
      require('node:path').join(__dirname,'dwin_api_paths.json'),
      JSON.stringify({merchantPaths:r.merchantPaths||[],routes:r.routes||[],
                     apiInfoFiles:r.apiInfoFiles||[],chunkFiles:r.chunkFiles},
                    null,2),'utf8');
    console.log('💾 已保存 dwin_api_paths.json');
  }catch(e){console.log('💾 保存失败:',e.message);}
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
