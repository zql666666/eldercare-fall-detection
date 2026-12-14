
const KIND_TXT = {fall:"跌倒", smoke:"烟雾", temp:"温度", call:"呼叫",
                  person:"人数", heartbeat:"心跳", sleep:"睡眠"};
const KIND_ICON = {fall:"🚨", smoke:"💨", temp:"🌡️", call:"📞", sleep:"😴"};
const ST_TXT = {normal:"守护中", warn:"注意", critical:"紧急"};
const STATE_TXT = {0:"正常活动", 1:"卧床休息中", 2:"报警", 3:"房间无人"};
const STATE_ICON = {0:"🚶", 1:"😴", 2:"🚨", 3:"🚪"};
const SOURCE_TXT = {local:"本地直连", maixcam:"MaixCAM", dwin_cloud_mqtt:"迪文云下行",
                    dwin_cloud:"迪文云回调", dwin_cloud_mqtt_pc:"电脑上行"};

function esc(s){
  return String(s==null?"":s).replace(/[&<>"']/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtTime(ts){
  if(!ts) return "--";
  const d = new Date(ts*1000), p = n=>String(n).padStart(2,"0");
  return `${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function ago(ts){
  if(!ts) return "从未上线";
  const s = Math.max(0, (Date.now()/1000 - ts)|0);
  if(s < 60) return s+" 秒前";
  if(s < 3600) return (s/60|0)+" 分钟前";
  return (s/3600|0)+" 小时前";
}
function fmtVal(v, def){
  if(v===null || v===undefined || v==="") return null;
  if(def && (def.kind==="bool" || def.kind==="enum")){
    const t = def.labels && def.labels[String(v)];
    return t || String(v);
  }
  if(def && def.kind==="text") return String(v);
  const n = Number(v);
  if(!isFinite(n)) return String(v);
  return n.toFixed((def && def.decimals) || 0);
}

// ===================== 状态 / 房间报表 =====================
async function refresh(){
  try{
    const r = await fetch("/api/state");
    render(await r.json());
  }catch(e){ /* 服务未启动时静默 */ }
}

function render(st){
  document.getElementById("clock").textContent = new Date().toLocaleString("zh-CN",{hour12:false});

  const aEl = document.getElementById("alerts");
  if(st.alerts.length === 0){
    aEl.innerHTML = "";
  } else {
    aEl.innerHTML = `<div class="alert-bar">` + st.alerts.map(e=>{
      const icon = KIND_ICON[e.kind]||"🔔";
      return `<div class="alert-item ${e.level==="warn"?"warn":""}">
        <span class="tag">${e.level==="critical"?"紧急":"注意"}</span>
        <span style="font-size:20px">${icon}</span>
        <span class="msg"><b>${esc(e.unit)}</b> · ${esc(e.detail||KIND_TXT[e.kind]||e.kind)}</span>
        <span class="t">${fmtTime(e.ts)}</span>
        <button class="btn btn-ack" onclick="ack(${e.id})">已处理</button>
      </div>`;
    }).join("") + `</div>`;
  }

  const uEl = document.getElementById("units-tbody");
  if(st.units.length === 0){
    uEl.innerHTML = `<tr><td colspan="8" class="empty">暂无设备接入 · 请在设备端运行产生数据</td></tr>`;
  }else{
    uEl.innerHTML = st.units.map(u=>{
      const temp = u.temp==null ? "—" : u.temp.toFixed(1)+"℃";
      const smoke = u.smoke==null ? "—" : Math.round(u.smoke);
      const th = st.thresholds;
      const tColor = u.temp!=null && u.temp>=th.temp_warn ? "color:var(--bad); font-weight:bold;" : "";
      const sColor = u.smoke!=null && u.smoke>=th.smoke_warn ? "color:var(--bad); font-weight:bold;" : "";
      const stv = (u.state==null ? 0 : u.state);
      const stateTxt = STATE_TXT[stv] || "正常活动";
      const stateIcon = STATE_ICON[stv] || "🚶";
      const sleepTxt = (stv===1 && u.sleep_hm && u.sleep_hm!=="00:00") ? `<br><span style="font-size:12px;color:var(--ink2)">已睡 ${esc(u.sleep_hm)}</span>` : "";
      return `<tr class="clickable" data-unit="${esc(u.unit)}" onclick="selectUser(this.dataset.unit,true)">
        <td><strong>🏠 ${esc(u.unit)}</strong></td>
        <td class="state-${stv}"><span class="state-txt">${stateIcon} ${stateTxt}</span>${sleepTxt}</td>
        <td><span class="dot ${u.online?"on":"off"}"></span>${u.online?"在线":"离线"}<br><span style="font-size:12px;color:var(--ink2)">${ago(u.last_seen)}</span></td>
        <td>👤 ${u.persons}</td>
        <td style="${tColor}">🌡️ ${temp}</td>
        <td style="${sColor}">💨 ${smoke}</td>
        <td><span class="pill ${u.status}">${ST_TXT[u.status]}</span></td>
        <td>${(u.devices||[]).length} 台 · <span style="color:var(--teal-d);font-weight:bold">查看详情 →</span></td>
      </tr>`;
    }).join("");
  }
}

async function ack(id){
  await fetch("/api/ack",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({event_id:id})});
  refresh(); loadEvents(); loadUsers(); loadUserDetail();
}
async function ackAll(){
  if(!confirm("确定要将所有未处理的事件标记为已处理吗？")) return;
  await fetch("/api/ack",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({event_id:"all"})});
  refresh(); loadEvents(); loadUsers(); loadUserDetail();
}

// ===================== 用户列表 =====================
let USERS = [], METRIC_DEFS = [], THRESH = {}, CLOUD = {};
let selectedUser = "";

async function loadUsers(){
  try{
    const r = await fetch("/api/users");
    const d = await r.json();
    USERS = d.users || [];
    METRIC_DEFS = d.metrics || [];
    THRESH = d.thresholds || {};
    CLOUD = d.cloud || {};
    // 首次进入自动选中第一个用户；选中的用户消失时自动回退
    if(!selectedUser && USERS.length) selectedUser = USERS[0].user_id;
    if(selectedUser && !USERS.some(u=>u.user_id===selectedUser))
      selectedUser = USERS.length ? USERS[0].user_id : "";
    renderUsers();
  }catch(e){ /* 服务未启动时静默 */ }
}

function renderUsers(){
  const q = (document.getElementById("userSearch").value||"").trim().toLowerCase();
  const f = document.getElementById("userFilter").value;
  let rows = USERS.slice();
  if(q) rows = rows.filter(u=>{
    const hay = [u.user_id,u.name,u.room,(u.devices||[]).map(d=>d.device_id).join(" ")].join(" ").toLowerCase();
    return hay.includes(q);
  });
  if(f==="online") rows = rows.filter(u=>u.online);
  else if(f==="critical"||f==="warn") rows = rows.filter(u=>u.status===f);

  document.getElementById("userCount").textContent = `${rows.length}/${USERS.length} 位用户`;
  const el = document.getElementById("userList");
  if(!rows.length){ el.innerHTML = `<div class="empty">没有匹配的用户 🌿</div>`; return; }
  el.innerHTML = rows.map(u=>{
    const m = u.metrics||{};
    const t = m.temp==null ? "—" : Number(m.temp).toFixed(1)+"℃";
    const s = m.smoke==null ? "—" : Math.round(m.smoke);
    return `<div class="user-card ${u.user_id===selectedUser?"sel":""}" onclick="selectUser(this.dataset.uid)" data-uid="${esc(u.user_id)}">
      <div class="uc-top">
        <div><span class="uc-name">${esc(u.name||u.user_id)}</span><span class="uc-room">${esc(u.room||"")}</span></div>
        <span class="pill ${u.status}">${ST_TXT[u.status]||"守护中"}</span>
      </div>
      <div class="uc-meta">
        <span><span class="dot ${u.online?"on":"off"}"></span>${u.online?"在线":"离线"}</span>
        <span>📟 ${u.device_count||0} 台设备</span>
        <span>${ago(u.last_seen)}</span>
      </div>
      <div class="uc-vals"><span>🌡️ <b>${t}</b></span><span>💨 <b>${s}</b></span>
        <span>💧 <b>${m.humidity==null?"—":Math.round(m.humidity)+"%RH"}</b></span></div>
    </div>`;
  }).join("");
}

function selectUser(uid, scroll){
  selectedUser = uid;
  renderUsers();
  loadUserDetail();
  if(scroll) window.scrollTo({top: document.querySelector(".monitor-grid").offsetTop - 20, behavior:"smooth"});
}

// ===================== 用户详情：各设备各项数值 =====================
function metricDef(key){ return METRIC_DEFS.find(d=>d.key===key) || {key,label:key,unit:"",kind:"number",decimals:0}; }

function sparkline(samples, key, color){
  const pts = (samples||[]).map(s=>s[key]).filter(v=>typeof v==="number" && isFinite(v));
  if(pts.length<2) return `<div class="mt-foot">趋势：数据采集中…</div>`;
  const w=200,h=36,pad=3, min=Math.min(...pts), max=Math.max(...pts), rng=(max-min)||1;
  const xy = pts.map((v,i)=>[pad+i*(w-2*pad)/(pts.length-1), h-pad-(v-min)/rng*(h-2*pad)]);
  const line = xy.map((p,i)=>(i?"L":"M")+p[0].toFixed(1)+" "+p[1].toFixed(1)).join(" ");
  const last = xy[xy.length-1];
  const area = line + ` L ${last[0].toFixed(1)} ${h} L ${xy[0][0].toFixed(1)} ${h} Z`;
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-label="${esc(key)}趋势">
    <path d="${area}" fill="${color}" opacity="0.12"/>
    <path d="${line}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>
    <circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2.6" fill="${color}"/>
  </svg><div class="mt-foot">近 ${pts.length} 次采样 · ${min}~${max}</div>`;
}

const SPARK_KEYS = [
  {key:"temp", color:"#D98324"}, {key:"smoke", color:"#D64545"},
  {key:"humidity", color:"#3E8E7E"}, {key:"illuminance", color:"#C99A2E"},
];

function renderDetail(d){
  const u = d.user, dev = d.devices||[], samples = d.samples||[];
  const defs = d.metrics || METRIC_DEFS;
  const th = d.thresholds || THRESH;
  const cl = d.cloud || CLOUD;
  document.getElementById("detailTime").textContent = "更新于 " + fmtTime(d.now);

  const down = cl.downlink||{}, up = cl.uplink||{}, storage = cl.storage||{};
  const downOk = down.connected && down.subscribed;
  const upOk = !!up.connected;
  const cloudStrip = `<div class="cloud-strip">
    <span class="cloud-item">☁️ 云下行 <span class="badge ${downOk?"ok":"off"}">${downOk?"已连接":"未连接"}</span>
      <b>${down.msgs||0}</b> 条 · 云端设备 ${(down.devices||[]).length} 台</span>
    <span class="cloud-item">📤 云上行 <span class="badge ${upOk?"ok":"off"}">${upOk?"运行中":"未启动"}</span>
      <b>${up.published||0}</b> 条</span>
    <span class="cloud-item">💾 已留存 <b>${storage.saved_points||0}</b> 个数据点</span>
    <span class="cloud-item">🔗 ${esc(cl.broker||"—")}</span>
  </div>`;

  // 数值卡片：所有指标 + 4 条迷你趋势
  const tiles = defs.map(m=>{
    const v = (u.metrics||{})[m.key];
    const txt = fmtVal(v, m);
    let cls = "", vcls = "";
    if(typeof v === "number" && m.alarm!=null && v >= m.alarm){ cls="alarm"; vcls="alarm"; }
    else if(typeof v === "number" && m.warn!=null && v >= m.warn){ cls="warning"; vcls="warning"; }
    const unit = m.unit && txt!==null ? `<span class="mt-unit">${esc(m.unit)}</span>` : "";
    const foot = (m.warn!=null || m.alarm!=null)
      ? `预警 ${m.warn!=null?m.warn:"—"} / 报警 ${m.alarm!=null?m.alarm:"—"}`
      : (m.cloud ? `云端数据点 · ${esc(m.cloud)}` : `屏变量 ${esc(m.addr||"-")}`);
    const sp = SPARK_KEYS.find(s=>s.key===m.key);
    return `<div class="metric-tile ${cls}">
      <div class="mt-label"><span>${m.icon||""} ${esc(m.label)}</span><span class="addr">${esc(m.addr||"")}</span></div>
      <div class="mt-value ${txt===null?"null":""} ${vcls}">${txt===null?"—":esc(txt)}${unit}</div>
      <div class="mt-foot">${esc(foot)}</div>
      ${sp ? sparkline(samples, sp.key, sp.color) : ""}
    </div>`;
  }).join("");

  // 每台设备各自数值
  const devCards = dev.length ? dev.map(x=>{
    const items = defs.filter(m=>{
      const v = (x.metrics||{})[m.key];
      return v!==null && v!==undefined && v!=="";
    }).map(m=>`<span>${m.icon||""} ${esc(m.label)}</span><b>${esc(fmtVal((x.metrics||{})[m.key],m))} ${esc(m.unit||"")}</b>`).join("");
    return `<div class="device-card">
      <div class="dc-head"><span class="dc-id">📟 ${esc(x.device_id)}</span>
        <span class="badge ${x.online?"ok":"off"}">${x.online?"在线":"离线"}</span></div>
      <div class="dc-tags"><span>${x.kind==="cam"?"摄像头网关":"传感器设备"}</span>
        <span>来源：${esc(SOURCE_TXT[x.source]||x.source||"未知")}</span>
        <span>${ago(x.last_seen)}</span></div>
      <div class="dc-grid">${items || `<span style="grid-column:1/-1">该设备暂无数值</span>`}</div>
    </div>`;
  }).join("") : `<div class="empty">该用户暂无设备接入</div>`;

  // 该用户最近事件
  const evs = d.events||[];
  const evHtml = evs.length ? evs.slice(0,8).map(e=>{
    const lv = e.level==="critical"?"紧急":e.level==="warn"?"警告":"普通";
    return `<div class="mini-ev ${e.acked?"acked":""}">
      <span class="t">${fmtTime(e.ts)}</span>
      <span class="ev-chip chip-${e.level}">${lv}</span>
      <span class="msg">${esc(e.detail||KIND_TXT[e.kind]||e.kind)}</span>
      ${e.acked?"":`<button class="btn btn-plain" onclick="ack(${e.id})">处理</button>`}
    </div>`;
  }).join("") : `<div class="empty">该用户暂无事件记录 🌿</div>`;

  document.getElementById("userDetail").innerHTML = `
    <div class="d-head">
      <div>
        <div class="d-name">👤 ${esc(u.name||u.user_id)} <span class="pill ${u.status}" style="vertical-align:middle">${ST_TXT[u.status]||"守护中"}</span></div>
        <div class="d-sub">房间：${esc(u.room||u.user_id)} · 用户ID：${esc(u.user_id)}<br>
          <span class="dot ${u.online?"on":"off"}"></span>${u.online?"在线":"离线"} · 最近上报 ${ago(u.last_seen)} · 共 ${u.device_count} 台设备
          ${u.note?"<br>备注："+esc(u.note):""}</div>
      </div>
      <div class="d-actions">
        <button class="btn btn-plain" onclick="editUser()">✎ 编辑资料</button>
        <button class="btn btn-plain" onclick="loadUserDetail();loadUsers()">↻ 刷新</button>
      </div>
    </div>
    ${cloudStrip}
    <div class="block-title">实时数值（${defs.length} 项）</div>
    <div class="metric-grid">${tiles}</div>
    <div class="block-title">设备明细（${dev.length} 台）</div>
    <div class="device-list">${devCards}</div>
    <div class="block-title">该用户最近事件</div>
    <div class="mini-events">${evHtml}</div>`;
}

async function loadUserDetail(){
  if(!selectedUser) return;
  try{
    const r = await fetch("/api/user?unit=" + encodeURIComponent(selectedUser));
    const d = await r.json();
    if(d.error) return;
    renderDetail(d);
  }catch(e){ /* 服务未启动时静默 */ }
}

async function editUser(){
  if(!selectedUser) return;
  const name = prompt("用户显示名：", (USERS.find(u=>u.user_id===selectedUser)||{}).name || "");
  if(name===null) return;
  const note = prompt("备注（可留空）：", (USERS.find(u=>u.user_id===selectedUser)||{}).note || "");
  await fetch("/api/user/meta",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({unit:selectedUser,name:name,note:note})});
  loadUsers(); loadUserDetail();
}

// ===================== 事件报表：分页 / 搜索 / 排序 =====================
let EV = [];
const EV_PAGE_SIZE = 20;
let evPage = 1, evQuery = "", evLevel = "all", evSortKey = "ts", evSortDir = "desc";
function levelRank(l){ return l==="critical"?3 : l==="warn"?2 : 1; }

function renderEvents(){
  let rows = EV.slice();
  const q = evQuery.trim().toLowerCase();
  if(q) rows = rows.filter(e=>{
    const hay = (e.unit + " " + (e.detail||"") + " " + (KIND_TXT[e.kind]||e.kind) + " " + e.kind).toLowerCase();
    return hay.includes(q);
  });
  if(evLevel !== "all") rows = rows.filter(e=> e.level === evLevel);
  rows.sort((a,b)=>{
    let va, vb;
    if(evSortKey === "ts"){ va = a.ts; vb = b.ts; }
    else if(evSortKey === "level"){ va = levelRank(a.level); vb = levelRank(b.level); }
    else { va = a.acked?1:0; vb = b.acked?1:0; }
    if(va < vb) return evSortDir === "asc" ? -1 : 1;
    if(va > vb) return evSortDir === "asc" ? 1 : -1;
    return b.id - a.id;
  });

  const total = rows.length, pages = Math.max(1, Math.ceil(total / EV_PAGE_SIZE));
  if(evPage > pages) evPage = pages;
  if(evPage < 1) evPage = 1;
  const start = (evPage - 1) * EV_PAGE_SIZE;
  const pageRows = rows.slice(start, start + EV_PAGE_SIZE);
  document.getElementById("evSummary").textContent = `共 ${total} 条 · 第 ${evPage}/${pages} 页`;

  const eEl = document.getElementById("events-tbody");
  if(pageRows.length === 0){
    eEl.innerHTML = `<tr><td colspan="6" class="empty">没有匹配的事件记录 🌿</td></tr>`;
  }else{
    eEl.innerHTML = pageRows.map(e=>{
      const lvTxt = e.level==="critical"?"紧急":e.level==="warn"?"警告":"普通";
      return `<tr class="${e.acked?"acked":""}">
        <td>${fmtTime(e.ts)}</td>
        <td><strong>${esc(e.unit)}</strong></td>
        <td>${esc(e.detail||KIND_TXT[e.kind]||e.kind)}</td>
        <td><span class="ev-chip chip-${e.level}">${lvTxt}</span></td>
        <td>${e.acked ? "✅ 已处理" : "⏳ 待处理"}</td>
        <td>${e.acked ? "" : `<button class="btn btn-ack" onclick="ack(${e.id})">处理</button>`}</td>
      </tr>`;
    }).join("");
  }
  updateSortArrows();
  renderPager(pages);
}

function updateSortArrows(){
  document.querySelectorAll("th.sortable").forEach(th=>{
    const key = th.getAttribute("data-key"), arrow = th.querySelector(".arrow");
    if(key === evSortKey){ th.classList.add("sorted"); arrow.textContent = evSortDir === "asc" ? "▲" : "▼"; }
    else { th.classList.remove("sorted"); arrow.textContent = "↕"; }
  });
}
function renderPager(pages){
  let html = "";
  html += `<button class="pg" ${evPage===1?"disabled":""} onclick="goPage(1)">«</button>`;
  html += `<button class="pg" ${evPage===1?"disabled":""} onclick="goPage(${evPage-1})">‹</button>`;
  const win = 2; let prev = null;
  for(let i=1;i<=pages;i++){
    if(i===1 || i===pages || Math.abs(i-evPage)<=win){
      if(prev!==null && i-prev>1) html += `<span class="pg-ellipsis">…</span>`;
      html += `<button class="pg ${i===evPage?"cur":""}" onclick="goPage(${i})">${i}</button>`;
      prev = i;
    }
  }
  html += `<button class="pg" ${evPage===pages?"disabled":""} onclick="goPage(${evPage+1})">›</button>`;
  html += `<button class="pg" ${evPage===pages?"disabled":""} onclick="goPage(${pages})">»</button>`;
  document.getElementById("evPager").innerHTML = html;
}
function goPage(p){ evPage = p; renderEvents(); }
function onEvSearch(){ evQuery = document.getElementById("evSearch").value; evPage = 1; renderEvents(); }
function onEvLevel(){ evLevel = document.getElementById("evLevel").value; evPage = 1; renderEvents(); }
function onSort(key){
  if(evSortKey === key){ evSortDir = evSortDir==="asc" ? "desc" : "asc"; }
  else { evSortKey = key; evSortDir = "desc"; }
  renderEvents();
}
async function loadEvents(){
  try{
    const r = await fetch("/api/events?limit=5000");
    EV = (await r.json()).events || [];
    renderEvents();
  }catch(e){ /* 服务未启动时静默 */ }
}

// ===================== 云端数据留存 =====================
const POINT_LABEL = {};
async function loadCloudPoints(){
  try{
    const d = await (await fetch("/api/cloud/points?limit=12")).json();
    for(const p of (d.defs||[])) POINT_LABEL[p.key] = p.name || p.key;
    document.getElementById("cloudSaved").textContent = d.total||0;
    document.getElementById("cloudLast").textContent = d.last_ts ? fmtTime(d.last_ts) : "—";
    document.getElementById("cloudSaveSummary").textContent =
      `共 ${d.total||0} 条 · 显示最近 12 条`;
    const cb = (CLOUD.storage||{}).callback;
    document.getElementById("cloudCallback").textContent =
      cb ? String(cb).replace(/^https?:\/\//,"") : "未配置";
    const rows = d.rows||[];
    document.getElementById("cloud-tbody").innerHTML = rows.length
      ? rows.map(r=>`<tr>
          <td>${fmtTime(r.ts)}</td>
          <td>${esc(r.source||"—")}</td>
          <td>${esc(r.user_id||"—")}</td>
          <td>${esc(POINT_LABEL[r.key]||r.name||r.key)}</td>
          <td><code>${esc(r.ident||"—")}</code></td>
          <td><code>${esc(r.addr||"—")}</code></td>
          <td><b>${esc(r.value)}</b></td>
        </tr>`).join("")
      : `<tr><td colspan="7" class="empty">暂无云端数据。屏上线后，回调或 MQTT 一到数据就会自动留存 🌿</td></tr>`;
  }catch(e){ /* 服务未启动时静默 */ }
}
function exportCloudCsv(){ window.location.href = "/api/cloud/export.csv"; }

// ===================== 迪文屏联动（8802） =====================
const LINK_BASE = 'http://' + (location.hostname || '127.0.0.1') + ':8802';
const isoTime = t => {
  if (!t) return '—';
  const d = new Date(t);
  return isNaN(d.getTime()) ? String(t) : d.toLocaleTimeString('zh-CN', {hour12:false});
};
async function linkAct(path, body){
  try{
    await fetch(LINK_BASE + path, {method:'POST', headers:{'Content-Type':'application/json'},
                                   body:JSON.stringify(body||{})});
    await refreshLink();
    refresh();
    loadEvents();
  }catch(e){ alert('联动服务请求失败：' + e.message + '\n请确认 8802 已启动（start_monitor.bat）'); }
}
function renderLink(s){
  const cfg = s.config || {}, rd = s.read || {}, f = s.fall || {}, r = s.rtc || {};
  const pts = cfg.read_points || [], rv = rd.values || {}, http = rd.http || {};
  const rr = f.last_rearm_result || {};
  const ar = s.auto_rearm || {}, arSec = ar.sec || 0, arLeft = ar.remaining || 0;
  const autoTip = ar.enabled
    ? (arLeft > 0 ? `约 ${arLeft} 秒后自动复位` : '即将自动复位')
    : '自动复位未启用';
  const rearmNote = rr.written
    ? `最近 ${isoTime((f.last_rearm_ts||0)*1000)} 已把屏 type 写回 ${rr.value}（共 ${rr.points||0} 点，${rr.ok?'下发成功':'下发失败'}）· ${esc(f.last_rearm_detail||'')}`
    : `尚未复位；击发满 ${arSec||30} 秒会自动复位，也可点「复位联动」立即把屏 type 写回 0，并把报警类型/状态/页面一并归零。`;
  document.getElementById('linkTime').textContent = '联动服务 ' + (s.service||{}).port + ' · ' + (s.time||'—');

  // ---- 跌倒告警横幅：只要联动处于「已击发」，大屏就一定看得见 ----
  const aEl = document.getElementById('linkAlert');
  if (f.armed === false) {
    aEl.innerHTML = `<div style="margin-top:12px;border-radius:16px;padding:14px 22px;background:var(--bad-bg);border:1px solid #F2C6C6;box-shadow:0 4px 12px rgba(214,69,69,.1);display:flex;align-items:center;gap:16px;flex-wrap:wrap;">
      <span style="background:var(--bad);color:#fff;border-radius:999px;padding:4px 16px;font-size:16px;font-weight:bold;white-space:nowrap;">紧急</span>
      <span style="font-size:22px">🚨</span>
      <span style="font-size:18px;"><b>跌倒警报已触发</b> · 迪文屏 type=1 已写入（一次事件仅写一次）· ${esc(f.last_detail||'')} · ${isoTime((f.last_fire_ts||0)*1000)}</span>
      <span style="color:var(--ink2);font-size:14px;">屏报警页已切换 / 管理大屏事件已同步 · ${autoTip}（击发满 ${arSec} 秒自动把 type 写回 0），也可立即手动复位</span>
      <button class="btn btn-ack" onclick="linkAct('/api/link/rearm',{reason:'管理大屏复位'})">↺ 复位联动 · type=0</button>
    </div>`;
  } else {
    aEl.innerHTML = '';
  }

  document.getElementById('linkReadCycle').textContent = (cfg.read_interval_sec||5) + 's / ' + (rd.count||0) + ' 轮';
  document.getElementById('linkReadHit').textContent = (rd.replies||0) + '/' + pts.length + ' 点';
  document.getElementById('linkRtc').textContent = '每 ' + (cfg.rtc_interval_sec||5) + 's · ' + (r.count||0) + ' 次';
  const fallEl = document.getElementById('linkFall');
  fallEl.textContent = f.armed === false ? '已击发 type=1' : '待命 · 未触发';
  fallEl.style.color = f.armed === false ? 'var(--bad)' : 'var(--ok)';
  const cam = s.cam || {};
  const dg = camDiag || {}, net = dg.network || {};
  const camEl = document.getElementById('linkCam');
  camEl.textContent = cam.online ? '已连接'
    : (net.external_total ? '曾接入 · 已断开' : '离线（未接入）');
  camEl.style.color = cam.online ? 'var(--ok)' : 'var(--bad)';
  camEl.title = dg.verdict || '';

  document.getElementById('linkValues').innerHTML = pts.map(p => {
    const v = rv[p.identifier];
    return `<div style="background:#FFF3E6;border:1px solid var(--line);border-radius:12px;padding:10px 12px;">
      <div style="font-size:13px;color:var(--ink2);">${esc(p.label||p.identifier)}</div>
      <div style="font:700 24px/1.4 Consolas,monospace;color:${v?'var(--teal-d)':'var(--ink2)'};">${v?esc(v.value):'—'}${v?esc(p.unit||''):''}</div>
      <div style="font-size:12px;color:var(--ink2);">${esc(p.addr||'')} · ${v?isoTime(v.at):'无应答'} · ${v?esc(v.source||''):''}</div>
    </div>`;
  }).join('') || '<div class="empty" style="grid-column:1/-1">联动服务未返回读取点</div>';

  const diagLine = dg.verdict
    ? '（诊断：' + esc(dg.verdict) + '；服务端 ' + esc(dg.lan_ip || '—') + ':' + esc(dg.port || '')
      + '；局域网心跳 ' + esc(net.external_total || 0) + ' 次'
      + (net.last_ip ? '，最近来自 ' + esc(net.last_ip) : '') + '）'
    : '';
  const diagHints = (!cam.online && dg.hints && dg.hints.length)
    ? '<br><span style="font-size:12px;color:var(--ink2);">排查：' + dg.hints.map(h => esc(h)).join('；') + '</span>'
    : '';
  const camNote = cam.online
    ? 'CAM 已接入服务端' + diagLine
    : '⚠️ CAM 当前离线：大屏上的跌倒事件是模拟/历史数据，不是 CAM 真实上报；接上 MaixCAM 并运行设备端程序后才会变成真实告警。'
      + diagLine + diagHints;
  const cloudNote = '⚠️ 迪文云产品 7078 目前只登记了 5 个数据点（温/湿/人体/烟雾/光照），'
    + 'type 0x2800 / alert_type 0x1001 是屏本地显示变量，云端没有对应数据点，'
    + '因此写屏告警不会出现在云端数据列表；如需云端显示，请在迪文云控制台「产品管理 → 自定义参数」新增该数据点。';
  document.getElementById('linkNote').innerHTML =
    `🔄 <b>自动读取</b>：每 ${cfg.read_interval_sec||5} 秒主动 READ 一次，累计 ${rd.count||0} 轮（成功 ${rd.ok_count||0} / 失败 ${rd.fail_count||0}），最近 ${isoTime((rd.last_ts||0)*1000)}，${esc(rd.verdict||'—')}。`
    + `<br>📡 <b>官方 jsonCommand 补发</b>：每 ${cfg.read_http_interval_sec||130} 秒一次（云端硬限频 120s/台），累计 ${http.count||0} 次，最近 code=${esc(http.last_code==null?'—':http.last_code)}。`
    + `<br>🕒 <b>时间下发</b>：每 ${cfg.rtc_interval_sec||5} 秒一次，累计 ${r.count||0} 次（成功 ${r.ok_count||0} / 失败 ${r.fail_count||0}）。`
    + `<br>📷 <b>CAM</b>：${camNote}`
    + `<br>↺ <b>复位写屏</b>：${rearmNote}`
    + `<br>☁️ <b>云端告警</b>：${cloudNote}`;

  const reqs = (rd.last_requests||[]).map(m => m.payload).slice(0,6).join('  |  ');
  const frames = (f.last_frames||[]).slice(0,4).join(' ');
  document.getElementById('linkFrames').textContent =
    '本轮 READ 报文：' + (reqs||'—') + '\n跌倒写屏帧：' + (frames||'—');
}
let camDiag = null;
async function refreshLink(){
  try{
    const s = await (await fetch(LINK_BASE + '/api/monitor/snapshot', {cache:'no-store'})).json();
    // 同源诊断接口：把「CAM 有没有真的连过来」显示在大屏上
    try{
      camDiag = await (await fetch('/api/cam/diag', {cache:'no-store'})).json();
    }catch(e){}
    renderLink(s);
  }catch(e){
    document.getElementById('linkAlert').innerHTML = '';
    document.getElementById('linkNote').innerHTML =
      '<span style="color:var(--bad);">⚠️ 联动服务 8802 不可用：' + esc(e.message)
      + '。请双击 server/start_monitor.bat 启动。</span>';
    ['linkReadCycle','linkReadHit','linkRtc','linkFall','linkCam'].forEach(id => {
      const el = document.getElementById(id); if (el) el.textContent = '—';
    });
    document.getElementById('linkValues').innerHTML =
      '<div class="empty" style="grid-column:1/-1">8802 未启动，暂无自动读取数据</div>';
  }
}

// 初始化并定时轮询
function tick(){ refresh(); loadUsers(); loadEvents(); loadUserDetail(); loadCloudPoints(); }
tick();
refreshLink();
setInterval(tick, 3000);
setInterval(refreshLink, 2000);
