/*
 * CDP 探针：查看页面登录态 / sessionStorage / localStorage
 * 用法：node dwin_cdp_probe.js
 */
'use strict';
const http = require('node:http');
const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;

function getJSON(url){return new Promise((res,rej)=>{const r=http.get(url,x=>{let s='';x.on('data',c=>s+=c);x.on('end',()=>{try{res(JSON.parse(s));}catch(_){rej(new Error('非JSON'));}});});r.setTimeout(8000,()=>r.destroy(new Error('超时')));r.on('error',rej);});}
function connect(wsUrl){return new Promise((resolve,reject)=>{
  if(typeof WebSocket==='undefined'){reject(new Error('需Node22+'));return;}
  let ws;try{ws=new WebSocket(wsUrl);}catch(e){reject(e);return;}
  let seq=0;const pending=new Map();
  const send=(m,p,t)=>new Promise((res,rej)=>{const id=++seq;const timer=setTimeout(()=>{pending.delete(id);rej(new Error(m+'超时'));},t||60000);pending.set(id,{res,rej,timer});try{ws.send(JSON.stringify({id,method:m,params:p||{}}));}catch(e){clearTimeout(timer);pending.delete(id);rej(e);}});
  ws.addEventListener('open',()=>resolve({send,close:()=>ws.close()}));
  ws.addEventListener('error',e=>reject(new Error('WS失败')));
  ws.addEventListener('message',ev=>{let m;try{m=JSON.parse(ev.data);}catch(_){return;}
    if(m.id&&pending.has(m.id)){const p=pending.get(m.id);clearTimeout(p.timer);pending.delete(m.id);if(m.error)p.rej(new Error(JSON.stringify(m.error)));else p.res(m.result);}});
});}

const EXPR = `(function(){
  const out={};
  try{ out.session={}; for(let i=0;i<sessionStorage.length;i++){const k=sessionStorage.key(i); out.session[k]=(sessionStorage.getItem(k)||'').slice(0,300);} }catch(e){ out.sessionErr=e.message; }
  try{ out.local={}; for(let i=0;i<localStorage.length;i++){const k=localStorage.key(i); out.local[k]=(localStorage.getItem(k)||'').slice(0,300);} }catch(e){ out.localErr=e.message; }
  try{ out.cookie=(document.cookie||'').slice(0,300); }catch(e){}
  out.url=location.href;
  out.title=document.title;
  // 找登录表单
  try{
    const ins=[...document.querySelectorAll('input')].map(i=>({type:i.type,name:i.name,ph:i.placeholder,val:(i.value||'').slice(0,40)}));
    out.inputs=ins;
  }catch(e){}
  return out;
})()`;

async function main(){
  let targets;try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  console.log('👉 '+tab.url+' | '+tab.title);
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable');
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  const rr=await c.send('Runtime.evaluate',{expression:EXPR,returnByValue:true},30000);
  c.close();
  console.log(JSON.stringify(rr&&rr.result&&rr.result.value,null,2));
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
