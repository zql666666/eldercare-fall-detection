/*
 * 迪文云 CDP 配置器 v2 —— 给产品 7078 填「回调地址 + IP 白名单」
 * ---------------------------------------------------------------------------
 * 前置：调试 Edge(9222) 已登录迪文云（merchant.dwinhmi.com.cn）
 *
 * 用法（D:\Yolo\server，Node 22+）：
 *   node dwin_cdp_config.js --dry                       # 只读：看当前配置
 *   node dwin_cdp_config.js                             # 填默认（175.13.120.8:8901）
 *   node dwin_cdp_config.js --callback http://x:8901/cloud/callback --whitelist 1.2.3.4
 *
 * 接口（由前端 app.js 逆向确认，2026-11-05）：
 *   POST /merchant/getApiInfo       {productId}            -> 读当前配置
 *   POST /merchant/updateCallback   {productId, callback}  -> 设置回调地址
 *   POST /merchant/setIpWhiteList   {productId, ipWhiteList} -> 设置 IP 白名单
 *   成功判据：响应 data.code === 0
 * ---------------------------------------------------------------------------
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const CDP_BASE = 'http://127.0.0.1:9222';
const OUT = path.join(__dirname, 'dwin_cloud_config.json');
const argv = process.argv.slice(2);
const PRODUCT_ID = 7078;
const DRY = argv.includes('--dry');
function argVal(a, k) { const i = a.indexOf(k); return i >= 0 ? a[i + 1] : null; }
const CALLBACK = argVal(argv, '--callback') || 'http://175.13.120.8:8901/cloud/callback';
const WHITELIST = argVal(argv, '--whitelist') || '175.13.120.8';

function getJSON(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => { let s=''; res.on('data',c=>s+=c); res.on('end',()=>{try{resolve(JSON.parse(s));}catch(_){reject(new Error('非JSON: '+s.slice(0,160)));}}); });
    req.setTimeout(8000,()=>req.destroy(new Error('超时'))); req.on('error',reject);
  });
}
function connect(wsUrl){return new Promise((resolve,reject)=>{
  if(typeof WebSocket==='undefined'){reject(new Error('需Node22+'));return;}
  let ws;try{ws=new WebSocket(wsUrl);}catch(e){reject(e);return;}
  let seq=0;const pending=new Map();const logs=[];
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq;const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||45000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,logs,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败：'+(e.message||e.type||''))));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.method==='Runtime.consoleAPICalled'){const ps=(m.params.args||[]).map(a=>a.value!==undefined?String(a.value):(a.description||a.type||''));logs.push('['+(m.params.type||'log')+'] '+ps.join(' '));}
    if(m.method==='Runtime.exceptionThrown'){const d=m.params.exceptionDetails||{};logs.push('[EXCEPTION] '+(d.text||''));}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

const SITE = /dwinhmi\.com\.cn/i;

const INJECT = `(async function(){
  const productId = __PID__;
  const callback = __CB__;
  const ipWL = __WL__;
  const dry = __DRY__;
  const out = { steps: [] };
  const _app = document.querySelector('#app');
  const _vm = _app && (_app.__vue__ || (_app.firstElementChild && _app.firstElementChild.__vue__));
  const APIASK = _vm && _vm.$http && _vm.$http.APIASK;
  if (!APIASK) { out.error = 'NO_APIASK'; window.__DWIN_CONFIG__ = out; return; }
  const api = async (p, body) => {
    const r = await APIASK(p, Object.assign({}, body || {}));
    const d = r && r.data;
    return { code: d && d.code, data: d && d.data, raw: d };
  };

  // 1. 读当前
  try { const c = await api('/merchant/getApiInfo', { productId: productId }); out.current = c.raw; }
  catch (e) { out.getErr = e.message; }

  if (dry) { out.dry = true; window.__DWIN_CONFIG__ = out; return; }

  // 2. 设置回调地址
  try {
    const r = await api('/merchant/updateCallback', { productId: productId, callback: callback });
    out.callbackSet = { code: r.code, data: r.data };
  } catch (e) { out.callbackSet = { error: e.message }; }

  // 3. 设置 IP 白名单（逗号串 / 数组 两种格式依次尝试）
  const ips = String(ipWL).split(',').map(s => s.trim()).filter(Boolean);
  out.wlTries = [];
  for (const w of [ips.join(','), ips]) {
    const fmt = Array.isArray(w) ? 'array' : 'csv-string';
    try {
      const r = await api('/merchant/setIpWhiteList', { productId: productId, ipWhiteList: w });
      out.wlTries.push({ fmt: fmt, code: r.code, data: r.data });
      if (r.code === 0) { out.wlSuccessFmt = fmt; break; }
    } catch (e) { out.wlTries.push({ fmt: fmt, error: e.message }); }
  }

  // 4. 复查
  try { const c = await api('/merchant/getApiInfo', { productId: productId }); out.after = c.raw; }
  catch (e) { out.afterErr = e.message; }
  window.__DWIN_CONFIG__ = out;
})();`
  .replace('__PID__', String(PRODUCT_ID))
  .replace('__CB__', JSON.stringify(CALLBACK))
  .replace('__WL__', JSON.stringify(WHITELIST))
  .replace('__DRY__', DRY ? 'true' : 'false');

async function main(){
  let targets; try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上 9222：'+e.message);process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无可接管页面');process.exitCode=3;return;}
  if(!SITE.test(tab.url))console.warn('⚠️ 接管标签不是迪文云页，登录态可能为空');
  console.log('👉 接管：'+(tab.title||'')+' | '+tab.url);
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable'); c.logs.length=0;
  // 页面若在后台被 Edge 冻结，Runtime.evaluate 会挂起超时 -> 先唤醒标签页
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  try{await c.send('Runtime.discardConsoleEntries',{},3000);}catch(_){}
  await c.send('Runtime.evaluate',{expression:'window.__DWIN_CONFIG__=null'});
  console.log('🚀 '+(DRY?'只读探查':'写入回调+白名单')+' (callback='+CALLBACK+' whitelist='+WHITELIST+')');
  let ev = null;
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      ev = await c.send('Runtime.evaluate', {expression:INJECT, awaitPromise:true, returnByValue:true, userGesture:true}, 45000);
      break;
    } catch (e) {
      console.warn('⚠️ 第'+attempt+'次执行失败：'+e.message+(attempt<2?'，重试中…':''));
      if (attempt < 2) { try { await c.send('Page.bringToFront'); } catch(_) {} await new Promise(r=>setTimeout(r,1200)); }
    }
  }
  if(ev&&ev.exceptionDetails)console.error('⚠️ 脚本异常：'+JSON.stringify(ev.exceptionDetails).slice(0,600));
  const rr=await c.send('Runtime.evaluate',{expression:'window.__DWIN_CONFIG__||null',returnByValue:true});
  c.close();
  console.log('──── 页面控制台 ────'); c.logs.forEach(l=>console.log('  '+l.slice(0,300))); console.log('────────────────────');
  const result=rr&&rr.result&&rr.result.value;
  if(!result){console.error('⚠️ 没拿到结果');process.exitCode=4;return;}
  fs.writeFileSync(OUT, JSON.stringify(result,null,2),'utf8');
  console.log('✅ 已落盘：'+OUT);
  if(result.dry){ console.log('   当前配置：',JSON.stringify(result.current&&result.current.data||result.current)); return; }
  console.log('   updateCallback ->',JSON.stringify(result.callbackSet));
  console.log('   setIpWhiteList ->',JSON.stringify(result.wlTries));
  const a=result.after&&result.after.data;
  console.log('   复查 callback      =',a&&a.callback);
  console.log('   复查 ipWhiteList  =',JSON.stringify(a&&a.ipWhiteList));
  const ok = a && a.callback===CALLBACK && a.ipWhiteList;
  console.log(ok?'   ✅ 云端配置已生效':'   ⚠️ 需人工核对（见上面输出）');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
