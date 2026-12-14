
const $ = id => document.getElementById(id);
const esc = s => String(s==null?'—':s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const hhmm = t => t ? new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false}) : '—';

function row(k,v,cls){return `<div class="row"><span>${esc(k)}</span><b class="${cls||''}">${esc(v)}</b></div>`;}

function render(s){
  $('clock').textContent = new Date().toLocaleTimeString('zh-CN',{hour12:false});
  $('sub').textContent = `联动服务 127.0.0.1:${s.service.port} · 运行 ${s.service.uptime_sec}s · 下发模式 ${s.service.mode}`;
  const c=s.cloud;
  $('link').innerHTML =
    row('主服务端 8800', s.service.main_ok?'✓ 已连接':'✗ '+(s.service.main_error||'断开'), s.service.main_ok?'ok':'bad') +
    row('迪文云 Broker', c.connected?'✓ 可达（最近下行 '+(c.broker_reachable_now?'成功':'未验证')+'）':'✗ 未连接', c.connected?'ok':'bad') +
    row('Broker 地址', c.broker,'mut') +
    row('桥接订阅 / 云上行消息', (c.subscribed?'✓ 已订阅':'✗ 未订阅')+' · '+c.msgs+' 条',c.subscribed?'ok':'bad') +
    row('云真实设备 / 本地在线房间', c.device_count+' 台 / '+c.local_online+' 个', c.real_data?'ok':'warn') +
    row('入库数据点 / 状态文件年龄', c.saved_points+' 条 / '+(c.age_sec==null?'—':c.age_sec+' 秒前刷新'),'mut');
  const pr=s.probe||{};
  $('verdict').className='verdict'+(c.real_data?'':' warnbox');
  $('verdict').textContent=(pr.running?'⏳ 自检进行中（暂停下发，约 16 秒） · ':'')+'结论：'+c.verdict;

  const u=(s.units||[])[0]||{};
  const items=[['temp','🌡 温度','℃'],['humidity','💧 湿度','%RH'],['smoke','💨 烟雾',''],
               ['human_detect','🧍 人体',''],['illuminance','☀ 光照','lux'],['persons','👥 人数','人']];
  $('metrics').innerHTML=items.map(([k,l,unit])=>
    `<div class="kpi"><div class="lab">${l}</div><div class="val">${u[k]==null?'—':esc(u[k])+(unit?' '+unit:'')}</div></div>`).join('');
  $('room').textContent=(u.unit||'—')+' · '+(u.online?'设备在线':'设备离线（下列为库中最后留存值，非实时）');
  $('room').className=u.online?'ok':'warn';

  // ---- 自动读取（服务端每几秒主动 READ 一次，不是被动等推送）----
  const rd=s.read||{}, pts=(s.config||{}).read_points||[], rv=rd.values||{};
  $('readInt').textContent=(s.config||{}).read_interval_sec||5;
  const http=rd.http||{};
  $('readInfo').innerHTML =
    row('周期 / 累计轮次', ((s.config||{}).read_interval_sec||5)+' 秒 / '+(rd.count||0)+' 轮（成功 '+(rd.ok_count||0)+' / 失败 '+(rd.fail_count||0)+'）') +
    row('最近一次读取', hhmm(rd.last_ts)+' · 耗时 '+(rd.last_duration_ms||0)+'ms · /tx 应答 '+((rd.last_result||{}).received||0)+' 条') +
    row('本轮读到', (rd.replies||0)+' / '+pts.length+' 点', (rd.replies>0?'ok':'warn')) +
    row('结论', rd.verdict||'—', (rd.replies>0?'ok':'warn')) +
    row('官方 jsonCommand 补发（限频 120s）', '累计 '+(http.count||0)+' 次 · 最近 code='+esc(http.last_code==null?'—':http.last_code), 'mut');
  $('readMetrics').innerHTML=pts.map(p=>{
    const v=rv[p.identifier];
    const at=v&&v.at?new Date(v.at).toLocaleTimeString('zh-CN',{hour12:false}):'无应答';
    return `<div class="kpi"><div class="lab">${esc(p.label||p.identifier)} · ${esc(p.addr)}</div>`+
      `<div class="val">${v==null?'—':esc(v.value)+(p.unit?' '+p.unit:'')}</div>`+
      `<div class="lab">${esc(at)} · ${esc(v?v.source:'—')}</div></div>`;
  }).join('')||'<div class="kpi"><div class="lab">未配置读取点</div></div>';
  $('readReq').textContent='本轮 READ 报文：'+((rd.last_requests||[]).map(m=>m.payload).join('  |  ')||'—');

  const f=s.fall, res=f.last_result||{}, rr=f.last_rearm_result||{};
  const ar=s.auto_rearm||{}, arSec=ar.sec||0, arLeft=ar.remaining||0;
  const arText = !ar.enabled ? '未启用（设 type.autoRearmSec=0 以外的值开启）'
    : (f.armed ? `已启用 · 击发满 ${arSec} 秒自动复位`
               : `约 ${arLeft} 秒后自动复位（共 ${arSec} 秒）`);
  const rearmText = rr.written
    ? `type=${rr.value} 已写 ${rr.points||0} 点 · ${rr.ok?'成功':'失败'} · ${hhmm(f.last_rearm_ts)} · ${esc(f.last_rearm_detail||'')}`
    : `尚未复位（击发满 ${arSec||30} 秒自动复位，或点按钮立即把 type 写回 0，报警页/状态一并归零）`;
  $('fall').innerHTML =
    `<div class="row"><span>状态</span><b><span class="pill ${f.armed?'on':'off'}">${f.armed?'待命 · 未触发':'已击发 · type=1 已写入'}</span></b></div>` +
    row('自动复位', arText, f.armed?'mut':'bad') +
    row('触发次数 / 最近触发', f.fire_count+' 次 / '+hhmm(f.last_fire_ts)) +
    row('触发来源', f.last_detail) +
    row('变量地址', s.config.type_addr+' ('+s.config.type_identifier+')') +
    row('复位写屏', rearmText, rr.written?(rr.ok?'ok':'bad'):'mut') +
    row('最近下发结果', f.last_result?(res.ok?'成功':'失败：'+esc(res.error||'')):'尚未下发', f.last_result?(res.ok?'ok':'bad'):'mut');
  $('fallFrame').textContent='触发帧：'+((f.last_frames||[]).slice(0,3).join(' ')||'—')+
    '   |   复位帧：'+((f.last_rearm_frames||[]).slice(0,4).join(' ')||'—');

  const r=s.rtc, v=r.last_values||{};
  const hh=(v.hour1||0)*10+(v.hour2||0), mm=(v.minute1||0)*10+(v.minute2||0);
  const vtext=Object.keys(v).length? `${v.year||0}-${String(v.month||0).padStart(2,'0')}-${String(v.day||0).padStart(2,'0')} ${String(hh).padStart(2,'0')}:${String(mm).padStart(2,'0')}`:'—';
  $('rtc').innerHTML =
    row('下发周期', s.config.rtc_interval_sec+' 秒') +
    row('累计 / 成功 / 失败', `${r.count} / ${r.ok_count||0} / ${r.fail_count||0}`) +
    row('最近下发', hhmm(r.last_ts)) +
    row('当前下发值', vtext) +
    row('RTC 地址', s.config.rtc_addrs.join(' ')) +
    row('最近结果', r.last_result?(r.last_result.ok?'成功':'失败'):'—', r.last_result?(r.last_result.ok?'ok':'bad'):'mut');
  $('rtcFrame').textContent='帧：'+((r.last_frames||[]).slice(0,5).join(' ')||'—');

  $('logs').textContent=(s.logs||[]).slice(-10).map(e=>`${e.time} [${e.level}] ${e.msg}`).join('\n')||'暂无日志';
}

async function tick(){
  try{ const r=await fetch('/api/monitor/snapshot',{cache:'no-store'}); render(await r.json()); }
  catch(e){ $('sub').textContent='联动服务不可用：'+e.message+'（请先运行 screen_link.py）'; }
}
async function act(path,body){
  try{ await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}); tick(); }
  catch(e){ alert('请求失败：'+e.message); }
}
setInterval(tick,1000); tick();
