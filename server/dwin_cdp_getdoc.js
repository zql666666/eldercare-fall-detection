/*
 * 迪文云 22 文件 / 产品文档抓取器
 * ---------------------------------------------------------------------------
 * 用法：node dwin_cdp_getdoc.js
 * 输出：
 *   dwin_product_doc.json   原始返回（getProductDoc + getJsonCommandList）
 *   dwin_22bin_mapping.md   可直接照做的 22.bin 映射表 + DGUS 控件清单
 *
 * 接口（前端 app.js 逆向确认）：
 *   POST /merchant/getProductDoc      {pid}            -> 产品文档(含 serial / command)
 *   POST /merchant/getJsonCommandList {productId}      -> 数据点完整定义
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const CDP_BASE = 'http://127.0.0.1:9222';
const SITE = /dwinhmi\.com\.cn/i;
const PID = 7078;
const ROOT = __dirname;

function getJSON(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => { let s=''; res.on('data',c=>s+=c); res.on('end',()=>{try{resolve(JSON.parse(s));}catch(_){reject(new Error('非JSON'));}}); });
    req.setTimeout(8000,()=>req.destroy(new Error('超时'))); req.on('error',reject);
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
  const pid = __PID__;
  const out = {};
  const _app = document.querySelector('#app');
  const _vm = _app && (_app.__vue__ || (_app.firstElementChild && _app.firstElementChild.__vue__));
  const APIASK = _vm && _vm.$http && _vm.$http.APIASK;
  if (!APIASK) { out.error = 'NO_APIASK'; window.__DWIN_DOC__ = out; return; }
  const api = async (p, b) => { const r = await APIASK(p, Object.assign({}, b || {})); return r && r.data; };
  try { out.doc = await api('/merchant/getProductDoc', { pid: pid }); } catch (e) { out.docErr = e.message; }
  try { out.points = await api('/merchant/getJsonCommandList', { productId: pid }); } catch (e) { out.pointsErr = e.message; }
  try { out.exportInfo = await api('/merchant/exportJsonCommand', { productId: pid }); } catch (e) { out.exportErr = e.message; }
  window.__DWIN_DOC__ = out;
})();`.replace('__PID__', String(PID));

function typeName(t) {
  return ({1:'无符号整数',9:'有符号整数',4:'浮点数',3:'双字节整数',2:'ASCII',6:'GBK',5:'Unicode',8:'Hex'})[t] || ('类型'+t);
}
function buildMarkdown(data) {
  const doc = (data.doc && data.doc.data) || {};
  const pts = (data.points && data.points.data) || [];
  const L = [];
  L.push('# 迪文云产品 7078 · 22 文件映射表与烧录信息（云端实拉）');
  L.push('');
  L.push('> 数据由 `dwin_cdp_getdoc.js` 直接从迪文云拉取（产品文档 + 数据点定义），');
  L.push('> 与云端真实配置一致，非手工推断。生成时间：' + new Date().toLocaleString('zh-CN'));
  L.push('');
  L.push('## 一、烧录标识（屏上/WIFI-10 模块用）');
  L.push('');
  L.push('| 项 | 值 | 说明 |');
  L.push('|---|---|---|');
  L.push('| 产品名称 | ' + (doc.productName || '-') + ' | |');
  L.push('| 厂商ID merchant_id | ' + (doc.merchant_id != null ? doc.merchant_id : '-') + ' | 你的账号 venderId |');
  L.push('| 分类 catid | ' + (doc.catid != null ? doc.catid : '-') + ' | 医疗行业 |');
  L.push('| 产品ID id | ' + (doc.id != null ? doc.id : '-') + ' | |');
  L.push('| **serial** | **' + (doc.serial || (doc.merchant_id + '_' + doc.catid + '_' + doc.id)) + '** | **烧进屏/WIFI-10 的产品序列号** |');
  L.push('| 更新时间 | ' + (doc.time || '-') + ' | |');
  L.push('');
  L.push('## 二、22.bin 变量映射（按云端数据点定义）');
  L.push('');
  L.push('在 DGUS 工具的 **22 文件 / 变量配置** 里，把下表地址登记为 WIFI-10 自动上传区。');
  L.push('');
  L.push('| DGUS 地址 | 十进制 | 名称 | 标识符 | 数据类型 | 长度 | 读写 | 云端备注 |');
  L.push('|---|---|---|---|---|---|---|---|');
  const norm = pts.map(p => {
    const rule = p.rule || {};
    let offDec = p.address != null ? Number(p.address) : null;
    if (offDec == null && rule.CM_offset != null) offDec = parseInt(String(rule.CM_offset), 16);
    const dt = rule.data_type != null ? rule.data_type : (p.data_type != null ? p.data_type : 1);
    const len = rule.CM_length != null ? rule.CM_length : (p.length != null ? p.length : 1);
    const wr = rule.CM_wr != null ? rule.CM_wr : (p.CM_wr != null ? p.CM_wr : 0);
    return { p, offDec, hex: offDec != null ? '0x' + offDec.toString(16).toUpperCase() : '-', dt, len, wr };
  });
  for (const n of norm) {
    L.push('| `' + n.hex + '` | ' + (n.offDec != null ? n.offDec : '-') + ' | ' + (n.p.name || '-') +
      ' | `' + (n.p.identifier || '-') + '` | ' + typeName(n.dt) +
      ' | ' + n.len + ' 字' +
      ' | ' + (n.wr === 1 ? '只读' : '可读写') +
      ' | ' + (n.p.note || '') + ' |');
  }
  L.push('');
  L.push('**连续区间建议**：起始 `' + (norm.length ? norm[0].hex : '0x1009') +
         '`，长度 `' + norm.length + '`（1 字/点）——一次覆盖上面全部地址。');
  L.push('');
  if (Array.isArray(doc.command) && doc.command.length) {
    L.push('## 三、云端原始指令表（getProductDoc.command）');
    L.push('');
    L.push('```json');
    L.push(JSON.stringify(doc.command, null, 2));
    L.push('```');
    L.push('');
  }
  L.push('## 四、DGUS 控件清单');
  L.push('');
  L.push('### 4.1 数据回显控件（云端下发/屏上显示）');
  L.push('');
  L.push('| 显示内容 | 控件类型 | 绑定地址 |');
  L.push('|---|---|---|');
  for (const n of norm) {
    L.push('| ' + (n.p.name || '-') + ' | 数值显示' + (n.dt === 1 ? '' : '（按类型调整）') + ' | `' + n.hex + '` |');
  }
  L.push('');
  L.push('### 4.2 配网控件（WIFI-10 固有寄存器，无需登记 22.bin）');
  L.push('');
  L.push('| 控件 | 类型 | 绑定地址 | 说明 |');
  L.push('|---|---|---|---|');
  L.push('| 启动一键配网 | 触摸按键 | 写 `0x498` = `0x5A00` | 按下进入配网 |');
  L.push('| WiFi 名称(SSID) | 数据输入 ASCII | `0x4B0`（32B，末尾 `0xFF`） | 手动配网用 |');
  L.push('| WiFi 密码 | 数据输入 ASCII/掩码 | `0x4C0`（32B，末尾 `0xFF`） | 手动配网用 |');
  L.push('| 网络状态字 | 数值显示 | `0x4A0` | `[D13:D12]`配网 `[D11:D10]`联网 |');
  L.push('| 联网状态图标 | 图标 | `0x4A2` | |');
  L.push('| 模块 MAC | 16进制显示 | `0x482~0x484` | 12 字节 |');
  L.push('');
  L.push('### 4.3 `0x4A0` 位定义');
  L.push('');
  L.push('- `[D15:D14]` WIFI 版本号');
  L.push('- `[D13:D12]` 配网状态：`00`未配网 `01`开始 `02`配网中 `03`成功 `0F`失败');
  L.push('- `[D11:D10]` 网络状态：`00`无账号密码 `01`路由已连 `02`自升级 `03`连服务器 `04`已登录 `05`已连云');
  L.push('');
  L.push('## 五、烧屏步骤');
  L.push('');
  L.push('1. DGUS 工具里按上面「22.bin 变量映射」登记地址，保存并**重新生成 22.bin**。');
  L.push('2. 在屏上写入 serial **`' + (doc.serial || (doc.merchant_id + '_' + doc.catid + '_' + doc.id)) + '`**（WIFI-10 模块凭此归属产品 7078）。');
  L.push('3. 把带产品ID 的 22.bin 拷贝到 U 盘根目录插屏升级，或用 DGUS 工具下载烧录。');
  L.push('4. 屏上放「启动一键配网」按钮 → 用**迪文云 APP**（`http://www.pgyer.com/dwin`）一键配网。');
  L.push('5. 配网成功 → 迪文云「运营管理 → 设备列表」出现该设备（按 MAC 搜索）。');
  L.push('6. 设备调试 → 内存映射调试，可见上面 5 个地址的实时值。');
  L.push('');
  L.push('---');
  L.push('');
  L.push('⚠️ 若同时用「路一」（MaixCAM 经服务端中转），请关闭 `dwin_cloud_bridge.py` 的 `--mirror-screen`，');
  L.push('否则 WIFI-10 与 MaixCAM 两条写屏通道会互相覆盖同一批地址。');
  return L.join('\n');
}

async function main(){
  let targets; try{targets=await getJSON(CDP_BASE+'/json/list');}catch(e){console.error('❌ 连不上9222');process.exitCode=2;return;}
  const pages=(targets||[]).filter(t=>t.type==='page'&&t.webSocketDebuggerUrl);
  const tab=pages.find(t=>SITE.test(t.url))||pages[0];
  if(!tab){console.error('❌ 无页面');process.exitCode=3;return;}
  const c=await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable'); c.logs.length=0;
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  try{await c.send('Runtime.discardConsoleEntries',{},3000);}catch(_){}
  await c.send('Runtime.evaluate',{expression:'window.__DWIN_DOC__=null'});
  console.log('🔍 拉取产品文档 / 数据点 / 导出信息 ...');
  const ev=await c.send('Runtime.evaluate',{expression:INJECT,awaitPromise:true,returnByValue:true},60000);
  if(ev&&ev.exceptionDetails)console.error('⚠️ 异常',JSON.stringify(ev.exceptionDetails).slice(0,500));
  const rr=await c.send('Runtime.evaluate',{expression:'window.__DWIN_DOC__||null',returnByValue:true});
  c.close();
  const data=rr&&rr.result&&rr.result.value;
  if(!data||data.error){console.error('❌ ',data&&data.error);return;}
  fs.writeFileSync(path.join(ROOT,'dwin_product_doc.json'), JSON.stringify(data,null,2),'utf8');
  console.log('✅ dwin_product_doc.json 已落盘');
  const md = buildMarkdown(data);
  fs.writeFileSync(path.join(ROOT,'dwin_22bin_mapping.md'), md, 'utf8');
  console.log('✅ dwin_22bin_mapping.md 已生成');
  const exp = data.exportInfo && data.exportInfo.data;
  if (exp) {
    fs.writeFileSync(path.join(ROOT,'dwin_json_command_export.json'), JSON.stringify(exp,null,2),'utf8');
    console.log('✅ dwin_json_command_export.json 已落盘（云端导出格式，可直接导入 DGUS 指令）');
  }
  const doc=(data.doc&&data.doc.data)||{};
  console.log('   serial =', doc.serial || (doc.merchant_id+'_'+doc.catid+'_'+doc.id));
  console.log('   数据点 =', ((data.points&&data.points.data)||[]).length, '个');
}
main().catch(e=>{console.error('❌ '+e.message);process.exitCode=1;});
