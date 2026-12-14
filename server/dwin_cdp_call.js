/*
 * 通过 CDP 在已登录的迪文云页面里调用后端接口，并把原始 JSON 返回
 * 用法：node dwin_cdp_call.js <apiPath> [jsonParams]
 * 例：node dwin_cdp_call.js /merchant/selectDevice '{"page":1}'
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;
const API = process.argv[2];
const PARAMS = process.argv[3] ? JSON.parse(process.argv[3]) : {};

function getJSON(url){return new Promise((res,rej)=>{const r=http.get(url,x=>{let s='';x.on('data',c=>s+=c);x.on('end',()=>{try{res(JSON.parse(s));}catch(_){rej(new Error('非JSON'));}});});r.setTimeout(8000,()=>r.destroy(new Error('超时')));r.on('error',rej);});}
function connect(wsUrl){return new Promise((resolve,reject)=>{
  if(typeof WebSocket==='undefined'){reject(new Error('需Node22+'));return;}
  let ws;try{ws=new WebSocket(wsUrl);}catch(e){reject(e);return;}
  let seq=0;const pending=new Map();const logs=[];
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq;const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||60000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,logs,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败')));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.method==='Runtime.consoleAPICalled'){const ps=(m.params.args||[]).map(a=>a.value!==undefined?String(a.value):(a.description||a.type||''));logs.push('['+(m.params.type||'log')+'] '+ps.join(' '));}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

const INJECT = `(async function(){
  const api=${JSON.stringify(API)};
  const params=${JSON.stringify(PARAMS)};
  const _app=document.querySelector('#app');
  const _vm=_app&&(_app.__vue__||(_app.firstElementChild&&_app.firstElementChild.__vue__));

  // 优先走 Vue 的 $http（自动补 token/venderId/venderName）
  if(_vm && _vm.$http && typeof _vm.$http.APIASK==='function'){
    try{
      const r=await _vm.$http.APIASK(api,params);
      let raw=null; try{ raw=JSON.parse(JSON.stringify(r)); }catch(_){ raw=String(r); }
      if(raw && raw!=='NetworkError' && raw && raw.errorCode!==10010){
        return {via:'APIASK', ok:true, raw:raw, payload:(r&&r.data&&r.data.data)};
      }
    }catch(e){}
  }

  // 兜底：直接 fetch，手动补齐 headers
  try{
    const st=JSON.parse(sessionStorage.getItem('dwin_state')||'{}');
    const urls=JSON.parse(sessionStorage.getItem('dwin_urls')||'{}');
    const base=urls.hostUrl||'http://api.admin.dwinhmi.com.cn';
    const url=base+api;
    const body=Object.assign({},params,{token:st.token,venderId:st.venderId,venderName:st.username});
    const resp=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const txt=await resp.text();
    let j=null; try{ j=JSON.parse(txt); }catch(_){}
    return {via:'fetch', ok:true, url:url, payload:(j&&j.data), code:(j&&j.code), raw:(j||txt).toString().slice(0,3000)};
  }catch(e){ return {ok:false, err:String(e&&e.message||e)}; }
})()`;

async function main(){
  let targets;try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  console.log('👉 '+tab.url);
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable'); c.logs.length=0;
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  try{await c.send('Runtime.discardConsoleEntries',{},3000);}catch(_){}
  const ev=await c.send('Runtime.evaluate',{expression:INJECT,awaitPromise:true,returnByValue:true},60000);
  if(ev&&ev.exceptionDetails) console.error('⚠️',JSON.stringify(ev.exceptionDetails).slice(0,600));
  const v=ev&&ev.result&&ev.result.value;
  if(c.logs.length){ console.log('--- console ---'); c.logs.slice(0,20).forEach(l=>console.log('  '+l)); }
  c.close();
  if(!v){console.error('❌ 无返回值');process.exitCode=4;return;}
  console.log('\n════ 返回 ════');
  const s=JSON.stringify(v,null,2);
  console.log(s.length>12000 ? s.slice(0,12000)+'\n...(截断)' : s);
  fs.writeFileSync(path.join(__dirname,'dwin_last_call.json'),JSON.stringify(v,null,2),'utf8');
  console.log('\n💾 dwin_last_call.json');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
