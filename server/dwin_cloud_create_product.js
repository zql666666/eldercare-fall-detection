/*
 * 迪文云开发平台 —— 一键创建「智慧养老多参数监护产品」及 5 个数据点
 * ---------------------------------------------------------------------------
 * ⚠️ 历史一次性建产品脚本：里面的 0x1009~0x100D / smoke_alarm 是创建时的初稿，
 *    云端实际配置已被改成 0x2000/0x2100/0x2300/0x2450/0x2700 与 smoke_num。
 *    请勿再直接重跑本脚本覆盖云端；真值源见 dwin_cloud_live.json。
 * ---------------------------------------------------------------------------
 * 用法：
 *   1. 在【已登录】的 http://merchant.dwinhmi.com.cn/ 页面按 F12 打开开发者工具
 *   2. 切到 Console（控制台），粘贴本文件全部内容，回车
 *   3. 看到「✅ 全部完成」即创建成功；同时会自动下载 dwin_product_<id>.json
 *      （里面含 productId / 第三方接口 Token，把它发给助手即可继续对接服务器）
 *
 * 原理：复用页面 sessionStorage 里平台自己的登录态（token / venderId / username），
 *      调用与网页「添加新产品」「添加参数」按钮完全相同的接口和参数。
 *      不读取、不上传你的密码；token 只在你本机出现（控制台输出 + 下载文件），
 *      不会发送到任何第三方。
 *
 * 接口来源（2026-11-04 从平台前端 app.js 核对）：
 *   hostUrl            <- /serverconfig.json  -> http://api.admin.dwinhmi.com.cn
 *   产品分类           POST /merchant/getProductCategory
 *   产品列表           POST /merchant/listProduct
 *   创建产品           POST /merchant/addProduct
 *   新增数据点         POST /merchant/setJsonCommand
 *   第三方接口信息     POST /merchant/getApiInfo
 *   鉴权/请求      复用页面自身的 $http.APIASK（axios 以 JSON 字符串 body 发送，
 *                  自动附带 token / venderId / venderName）。
 *                  ⚠️ 不要自己用 fetch+FormData：后端读的是 JSON body，
 *                     FormData 字段会全部丢失（countInfo 会报 Undefined index: venderId）。
 *
 * 表单枚举（前端实测）：
 *   cpu          : "T5" | "T5L"                 -> 选 T5L
 *   deviceType   : "1"（平台唯一选项）
 *   connectType  : 1（WiFi 接入）
 *   data_type    : 1=无符号整数 9=有符号整数 4=浮点 3=双字节 2=ASCII 6=GBK 5=Unicode 8=Hex
 *   CM_wr        : 0=可读写 1=只读
 *   CM_length    : 单位 WORD，无符号整数取 1
 *   CM_offset    : 16 进制变量地址，前端 parseInt(hex,16) 后以十进制整数提交
 * ---------------------------------------------------------------------------
 */
(async function () {
  'use strict';

  // ===== 可配置区 =====
  const DRY_RUN = false;          // 改成 true = 只预览计划，不向平台提交任何写操作
  const PRODUCT = {
    productName : '智慧养老多参数监护终端',
    productModel: 'T5L-WIFI10-ELDER',
    deviceType  : '1',
    connectType : 1,
    cpu         : 'T5L',
    remarks     : '烟雾报警/光照/湿度/温度/人体识别；对接 MaixCAM 跌倒检测，变量空间 0x1000~0x100D'
  };

  // 与 D:\Yolo 项目 dgus.py 变量空间对齐：0x1009=烟雾、0x100A=温度已存在，
  // 0x100B/100C/100D 为本次新规划（后续需在 HMI 工程与 22 文件里补显示控件/上传映射）
  const POINTS = [
    { name: '烟雾报警', identifier: 'smoke_alarm',  addr: 0x1009, note: '0=正常 1=报警；也可写浓度值 0~1000' },
    { name: '环境温度', identifier: 'temperature',  addr: 0x100A, note: '整数摄氏度；需要一位小数请 ×10 上报' },
    { name: '光照强度', identifier: 'illuminance',  addr: 0x100B, note: '整数 lux，0~65535' },
    { name: '环境湿度', identifier: 'humidity',     addr: 0x100C, note: '整数 %RH，0~100' },
    { name: '人体识别', identifier: 'human_detect', addr: 0x100D, note: '0=无人 1=检测到人体' }
  ];

  const tag = '[迪文云]';
  const log = (...a) => console.log(tag, ...a);
  const warn = (...a) => console.warn(tag, ...a);

  // ===== 1. 读取登录态 =====
  let state, urls;
  try {
    state = JSON.parse(sessionStorage.getItem('dwin_state') || 'null');
    urls = JSON.parse(sessionStorage.getItem('dwin_urls') || 'null');
  } catch (e) {
    console.error(tag, '登录态解析失败：', e);
    return;
  }
  if (!state || !state.token || !urls || !urls.hostUrl) {
    console.error(tag, [
      '未检测到登录态。请确认：',
      '  ① 当前页面是 http://merchant.dwinhmi.com.cn/ 且【已经登录】；',
      '  ② 不是在 file:// 本地文件或别的网站里运行本脚本；',
      '  ③ 若刚登录，刷新一次页面再试。'
    ].join('\n'));
    return;
  }
  log('已登录账号：', state.username, '| venderId =', state.venderId, '| API =', urls.hostUrl);
  log('模式：', DRY_RUN ? 'DRY_RUN（只预览，不提交）' : '正式创建');

  // ===== 2. 请求封装：优先复用页面自身的 $http.APIASK =====
  // 实测教训：手写 fetch + FormData 时后端收不到 venderId
  //   （countInfo 直接回 "Undefined index: venderId"，addProduct 回 []），
  //   而无参数的 getProductCategory 却正常 —— 说明参数没送达。
  // APIASK 与「添加新产品」按钮用的是同一条通道，会自动附带
  //   token / venderId / venderName 并使用平台既有的 axios 配置，稳妥得多。
  const _app = document.querySelector('#app');
  const _vm = _app && (_app.__vue__ || (_app.firstElementChild && _app.firstElementChild.__vue__));
  const APIASK = _vm && _vm.$http && _vm.$http.APIASK;
  if (!APIASK) {
    console.error(tag, '未找到平台自身的 $http.APIASK。请确认：① 在迪文云页面内运行；② 页面已完全加载。');
    return;
  }
  const api = async (path, extra) => {
    // APIASK 会就地给参数对象补 token/venderId/venderName，所以传副本
    const resp = await APIASK(path, Object.assign({}, extra || {}));
    if (!resp || !resp.data) throw new Error(path + ' 无响应：' + JSON.stringify(resp).slice(0, 200));
    const j = resp.data;
    if (j.errorCode) {
      const msg = '平台错误 ' + j.errorCode + ' ' + (j.errorInfo || '');
      throw new Error(j.errorCode === 10010 ? msg + '（登录已失效，请重新登录平台）' : msg);
    }
    return j;
  };
  const isOk = j => j && (j.code === 0 || j.code === '0' || (j.code === undefined && !!j.data));
  const need = (j, what) => {
    if (!isOk(j)) throw new Error(what + '失败：' + JSON.stringify(j).slice(0, 400));
    return j.data;
  };

  // ===== 3. 取产品分类，自动挑一个叶子节点（el-cascader 的 value） =====
  const collectLeaves = (nodes, path) => {
    const out = [];
    (nodes || []).forEach(n => {
      if (!n || typeof n !== 'object') return;
      const label = n.label || n.name || n.catName || n.category || String(n.value || n.id || '');
      const kids = n.children || n.child || n.sub || n.list || n.childs;
      const here = (path || []).concat(label);
      if (Array.isArray(kids) && kids.length) {
        out.push.apply(out, collectLeaves(kids, here));
      } else if (n.value !== undefined || n.id !== undefined || n.catid !== undefined) {
        out.push({ catid: n.value !== undefined ? n.value : (n.id !== undefined ? n.id : n.catid), path: here });
      }
    });
    return out;
  };

  let cat = null;
  try {
    const cats = need(await api('/merchant/getProductCategory', {}), '读取产品分类');
    const leaves = collectLeaves(Array.isArray(cats) ? cats : (cats.list || cats.data || []));
    // 按优先级挑分类：医疗/养老 > 安防/传感 > 其它 > 仪器仪表…
    // 不要用宽泛的「智能」，否则会误中「智能净水器」这类无关分类
    const PREFER = [/医疗|养老|老年|老人|健康|监护|看护/, /安防|消防|传感|检测/, /其它|其他/, /仪器仪表|智能家电/];
    for (const re of PREFER) {
      cat = leaves.find(x => re.test(x.path.join('/')));
      if (cat) break;
    }
    cat = cat || leaves[0] || null;
    log('分类候选：', leaves.length, '个；选用：', cat ? cat.path.join(' / ') + ' (catid=' + cat.catid + ')' : '无');
    if (!cat) throw new Error('分类树为空，无法创建产品（账号可能尚未通过审核）');
  } catch (e) {
    console.error(tag, e.message);
    console.error(tag, '如果提示「分类为空」，多半是账号还没通过迪文审核，审核通过后再跑本脚本。');
    return;
  }

  // ===== 4. 打印执行计划 =====
  const plan = POINTS.map(p => ({
    变量名: p.name, 标识符: p.identifier,
    地址: '0x' + p.addr.toString(16).toUpperCase(),
    类型: '无符号整数 / 1 WORD / 可读写', 说明: p.note
  }));
  log('即将创建的产品：', PRODUCT.productName, '| 型号', PRODUCT.productModel, '| CPU', PRODUCT.cpu);
  console.table(plan);
  if (DRY_RUN) { log('DRY_RUN 已开启，未提交任何写操作。把 DRY_RUN 改成 false 即可正式创建。'); return; }

  // ===== 5. 创建产品（幂等：同名已存在则复用，不重复建） =====
  let productId = null, reused = false;
  try {
    const lp = await api('/merchant/listProduct', { catid: '' });
    const d = lp && lp.data;
    const rows = Array.isArray(d) ? d : (d && (d.list || d.rows || d.data)) || [];
    if (Array.isArray(rows)) {
      const hit = rows.find(r => r && (r.productName === PRODUCT.productName || r.name === PRODUCT.productName));
      if (hit) { productId = hit.id || hit.productId; reused = true; }
    }
  } catch (e) { warn('产品列表读取跳过（不影响创建）：', e.message); }

  if (!productId) {
    const d = need(await api('/merchant/addProduct', {
      merchantId : state.venderId,
      productName: PRODUCT.productName,
      catid      : cat.catid,
      productModel: PRODUCT.productModel,
      deviceType : PRODUCT.deviceType,
      connectType: PRODUCT.connectType,
      cpu        : PRODUCT.cpu,
      remarks    : PRODUCT.remarks
    }), '创建产品');
    productId = d && (d.id || d.productId);
    if (!productId) throw new Error('创建成功但未返回 productId：' + JSON.stringify(d));
    log('✅ 产品已创建，productId =', productId);
  } else {
    log('♻️ 已存在同名产品，复用 productId =', productId, '（不会重复创建）');
  }

  // ===== 6. 逐个新增数据点（先读已有列表，避免重跑时重复创建） =====
  const existingIds = new Set();
  try {
    const jl = await api('/merchant/getJsonCommandList', { productId: productId });
    ((jl && jl.data) || []).forEach(x => { if (x && x.identifier) existingIds.add(x.identifier); });
    log('已有数据点：', existingIds.size, '个',
        existingIds.size ? '（' + Array.from(existingIds).join(', ') + '）' : '');
  } catch (e) { warn('读取已有数据点失败（不影响新增）：', e.message); }

  const pointResults = [];
  for (const p of POINTS) {
    if (existingIds.has(p.identifier)) {
      pointResults.push({ 变量名: p.name, 地址: '0x' + p.addr.toString(16).toUpperCase(), 结果: '已存在', 返回: '跳过' });
      continue;
    }
    try {
      const r = await api('/merchant/setJsonCommand', {
        id        : '',                 // 空 = 新增
        productId : productId,
        name      : p.name,
        identifier: p.identifier,
        CM_offset : p.addr,             // 十进制整数，等价于前端 parseInt('1009',16)
        CM_length : 1,                  // 1 WORD
        CM_wr     : 0,                  // 0 = 可读写
        data_type : 1,                  // 1 = 无符号整数
        rule      : [],                 // 前端表单必带；缺了后端会挂起/超时
        note      : p.note
      });
      const good = isOk(r);
      pointResults.push({ 变量名: p.name, 地址: '0x' + p.addr.toString(16).toUpperCase(), 结果: good ? '成功' : '失败', 返回: good ? '' : JSON.stringify(r).slice(0, 120) });
      if (!good) warn('数据点', p.name, '返回异常：', JSON.stringify(r).slice(0, 200));
    } catch (e) {
      pointResults.push({ 变量名: p.name, 地址: '0x' + p.addr.toString(16).toUpperCase(), 结果: '异常', 返回: e.message });
      warn('数据点', p.name, '异常：', e.message);
    }
  }
  console.table(pointResults);

  // ===== 7. 顺手取第三方接口凭据（对接 PC 服务器要用） =====
  let apiInfo = null;
  try {
    const d = need(await api('/merchant/getApiInfo', { productId: productId }), '读取第三方接口信息');
    apiInfo = d;
    log('🔑 第三方接口信息已取得（详见下载的 JSON）');
  } catch (e) { warn('第三方接口信息读取跳过：', e.message); }

  // ===== 8. 汇总 + 下载结果文件 =====
  const result = {
    createdAt : new Date().toISOString(),
    vender    : state.username,
    venderId  : state.venderId,
    productId : productId,
    reused    : reused,
    product   : PRODUCT,
    category  : cat,
    points    : POINTS.map((p, i) => Object.assign({}, p, {
      addrHex: '0x' + p.addr.toString(16).toUpperCase(),
      CM_offset: p.addr, CM_length: 1, CM_wr: 0, data_type: 1,
      result: pointResults[i] && pointResults[i].结果
    })),
    apiInfo   : apiInfo
  };
  console.log(tag, '完整结果：', result);
  // 供 CDP 接管器读取（浏览器里有 window；Node 模拟测试里没有）
  if (typeof window !== 'undefined') { window.__DWIN_RESULT__ = result; }

  try {
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'dwin_product_' + productId + '.json';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    log('📥 结果文件已下载：' + a.download);
  } catch (e) {
    warn('自动下载失败，请手动复制上面打印的「完整结果」：', e.message);
  }

  const failed = pointResults.filter(x => x.结果 === '失败' || x.结果 === '异常').length;
  if (failed === 0) {
    log('✅ 全部完成：产品 1 个 + 数据点 5 个（烟雾/温度/光照/湿度/人体识别）。');
  } else {
    warn('⚠️ 有 ' + failed + ' 个数据点未成功，请看上表「返回」列，把内容发给助手定位。');
  }
  log('下一步：到「产品管理 → 22 文件下载」拿到带产品 ID 的 22 文件烧进屏；把下载的 JSON 发给助手以对接服务器。');
})();
