/*
 * 迪文云 CDP 接管器 —— 让助手直接操作你已登录的 Edge 页面
 * ---------------------------------------------------------------------------
 * 前置：双击 start_edge_debug.bat（启动带 --remote-debugging-port=9222 的 Edge）
 *
 * 用法（在 D:\Yolo\server 下，Node 22+）：
 *   node dwin_cdp_run.js                 # 只探测：列标签 + 检查登录态（零写入）
 *   node dwin_cdp_run.js --dry-run      # 跑建档脚本的预览模式（零写入）
 *   node dwin_cdp_run.js --run          # 正式创建产品 + 5 个数据点
 *   node dwin_cdp_run.js --json         # 把探测结果以 JSON 打印（便于脚本消费）
 *
 * 原理：CDP(Chrome DevTools Protocol) 的 Runtime.evaluate 把建档脚本注入
 *      迪文云标签页的主世界执行，复用页面 sessionStorage 里的登录态；
 *      Runtime.consoleAPICalled 收集控制台日志；
 *      脚本把结果挂到 window.__DWIN_RESULT__，接管器读回并落盘。
 *      只用 Node 内置模块，无需安装任何依赖（Node 22 自带 WebSocket）。
 * ---------------------------------------------------------------------------
 */
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const CDP_BASE = 'http://127.0.0.1:9222';
const SCRIPT = path.join(__dirname, 'dwin_cloud_create_product.js');
const OUT = path.join(__dirname, 'dwin_cloud_result.json');
const argv = process.argv.slice(2);
const MODE = argv.includes('--run') ? 'run' : (argv.includes('--dry-run') ? 'dry' : 'probe');
const AS_JSON = argv.includes('--json');
const SITE = /dwinhmi\.com\.cn/i;

function getJSON(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, res => {
      let s = '';
      res.on('data', c => { s += c; });
      res.on('end', () => {
        try { resolve(JSON.parse(s)); }
        catch (_) { reject(new Error('响应不是 JSON: ' + s.slice(0, 160))); }
      });
    });
    req.setTimeout(5000, () => req.destroy(new Error('请求超时')));
    req.on('error', reject);
  });
}

/** 连接 CDP WebSocket，返回 { send, logs, close } */
function connect(wsUrl) {
  return new Promise((resolve, reject) => {
    if (typeof WebSocket === 'undefined') {
      reject(new Error('需要 Node 22+（内置 WebSocket），当前版本 ' + process.version));
      return;
    }
    let ws;
    try { ws = new WebSocket(wsUrl); }
    catch (e) { reject(e); return; }

    let seq = 0;
    const pending = new Map();
    const logs = [];

    const send = (method, params, timeoutMs) => new Promise((res, rej) => {
      const id = ++seq;
      const timer = setTimeout(() => {
        pending.delete(id);
        rej(new Error(method + ' 超时（' + (timeoutMs || 45000) + 'ms）'));
      }, timeoutMs || 45000);
      pending.set(id, { res, rej, timer });
      try { ws.send(JSON.stringify({ id, method, params: params || {} })); }
      catch (e) { clearTimeout(timer); pending.delete(id); rej(e); }
    });

    ws.addEventListener('open', () => resolve({ send, logs, close: () => ws.close() }));
    ws.addEventListener('error', e => reject(new Error('WebSocket 连接失败：' + (e.message || e.type || 'unknown'))));
    ws.addEventListener('message', ev => {
      let m;
      try { m = JSON.parse(ev.data); } catch (_) { return; }

      if (m.method === 'Runtime.consoleAPICalled') {
        const parts = (m.params.args || []).map(a =>
          a.value !== undefined ? String(a.value) : (a.description || a.type || ''));
        logs.push('[' + (m.params.type || 'log') + '] ' + parts.join(' '));
      } else if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails || {};
        logs.push('[EXCEPTION] ' + (d.text || '') + ' ' + ((d.exception && d.exception.description) || ''));
      }

      if (m.id && pending.has(m.id)) {
        const p = pending.get(m.id);
        clearTimeout(p.timer);
        pending.delete(m.id);
        if (m.error) p.rej(new Error(JSON.stringify(m.error)));
        else p.res(m.result);
      }
    });
  });
}

const PROBE_EXPR = `(function(){
  try {
    var s = JSON.parse(sessionStorage.getItem('dwin_state') || 'null');
    var u = JSON.parse(sessionStorage.getItem('dwin_urls')  || 'null');
    return JSON.stringify({
      url: location.href,
      loggedIn: !!(s && s.token),
      user: s && s.username,
      venderId: s && s.venderId,
      hostUrl: u && u.hostUrl
    });
  } catch (e) { return JSON.stringify({ url: location.href, error: e.message }); }
})()`;

async function main() {
  let targets;
  try {
    targets = await getJSON(CDP_BASE + '/json/list');
  } catch (e) {
    console.error('❌ 连不上 ' + CDP_BASE + '：' + e.message);
    console.error('   请先双击 D:\\Yolo\\server\\start_edge_debug.bat，等 Edge 窗口出来再运行本脚本。');
    process.exitCode = 2;
    return;
  }

  const pages = (targets || []).filter(t => t.type === 'page' && t.webSocketDebuggerUrl);
  if (!pages.length) {
    console.error('❌ 没有可接管的页面标签。');
    process.exitCode = 3;
    return;
  }
  console.log('🔎 发现 ' + pages.length + ' 个标签：');
  pages.forEach((t, i) => console.log('   ' + i + '. ' + (t.title || '(无标题)') + ' | ' + t.url));

  const tab = pages.find(t => SITE.test(t.url)) || pages[0];
  if (!SITE.test(tab.url)) {
    console.warn('⚠️ 接管的标签不是迪文云页面，登录态可能为空。建议在 Edge 里打开 http://merchant.dwinhmi.com.cn/ 后重试。');
  }
  console.log('👉 接管：' + (tab.title || '') + ' | ' + tab.url);

  const c = await connect(tab.webSocketDebuggerUrl);
  await c.send('Runtime.enable');
  // 页面若在后台被 Edge 冻结，Runtime.evaluate 会挂起超时 -> 先唤醒标签页
  try{await c.send('Page.enable');await c.send('Page.bringToFront');}catch(_){}
  // Runtime.enable 会重放缓存的控制台消息 → 丢掉，避免把上次运行的日志算到本次
  c.logs.length = 0;
  try { await c.send('Runtime.discardConsoleEntries', {}, 3000); } catch (_) { /* 旧版本无此命令 */ }
  // 先清场：避免上一次运行残留的 __DWIN_RESULT__ 让本次（尤其 dry-run）误判成功
  await c.send('Runtime.evaluate', { expression: 'window.__DWIN_RESULT__ = null' });

  // ---- 探测模式：只读，不注入建档脚本 ----
  if (MODE === 'probe') {
    const r = await c.send('Runtime.evaluate', { expression: PROBE_EXPR, returnByValue: true });
    let info = {};
    try { info = JSON.parse(r.result && r.result.value); } catch (_) { info = { raw: r }; }
    if (AS_JSON) console.log(JSON.stringify(info, null, 2));
    else {
      console.log('🔐 登录态：', info.loggedIn ? '已登录 ✅  账号 ' + info.user + '  venderId ' + info.venderId : '未登录 ❌');
      if (info.hostUrl) console.log('   API =', info.hostUrl);
      console.log(info.loggedIn
        ? '   可以执行：node dwin_cdp_run.js --run'
        : '   请在这个 Edge 窗口里登录迪文云一次，再运行 --run');
    }
    c.close();
    return;
  }

  // ---- 执行建档脚本 ----
  let src = fs.readFileSync(SCRIPT, 'utf8');
  if (MODE === 'dry') {
    const before = src;
    src = src.replace('const DRY_RUN = false;', 'const DRY_RUN = true;');
    if (src === before) throw new Error('未找到 DRY_RUN 开关，拒绝以非预览方式执行');
  }
  console.log('🚀 注入建档脚本（模式：' + MODE + '）...');
  const ev = await c.send('Runtime.evaluate', {
    expression: src,
    awaitPromise: true,
    returnByValue: true,
    userGesture: true
  }, 60000);
  if (ev && ev.exceptionDetails) {
    console.error('⚠️ 页面脚本抛异常：', JSON.stringify(ev.exceptionDetails).slice(0, 600));
  }

  const rr = await c.send('Runtime.evaluate', {
    expression: 'window.__DWIN_RESULT__ || null',
    returnByValue: true
  });
  c.close();

  console.log('──── 页面控制台 ────');
  c.logs.forEach(l => console.log('  ' + l.slice(0, 400)));
  console.log('────────────────────');

  const result = rr && rr.result && rr.result.value;
  if (result) {
    fs.writeFileSync(OUT, JSON.stringify(result, null, 2), 'utf8');
    console.log('✅ 结果已落盘：' + OUT);
    console.log('   productId = ' + result.productId + ' | 数据点 ' + ((result.points || []).length) + ' 个 | 第三方接口凭据：' + (result.apiInfo ? '已取得 🔑' : '未取得'));
    console.log('   把该文件发给助手，即可继续把迪文云数据接进 community_server.py');
  } else if (MODE === 'dry') {
    console.log('ℹ️ 预览模式不产生结果文件（正常）。上面日志即完整计划，确认后运行 --run。');
  } else {
    console.error('⚠️ 没拿到结果：多半是页面未登录或脚本中途报错，请看上面的页面控制台输出。');
    process.exitCode = 4;
  }
}

main().catch(e => { console.error('❌ ' + e.message); process.exitCode = 1; });
