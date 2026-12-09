'use strict';
const el=id=>document.getElementById(id);
const fmt=(n,d=2)=>Number.isFinite(n)?(Math.abs(n)<0.5*10**(-d)?0:n).toFixed(d):'—';
const clock=utc=>{const d=new Date(typeof utc==='number'?utc*1000:utc);return Number.isFinite(d.valueOf())?d.toLocaleTimeString('zh-CN',{hour12:false}):'—';};
function node(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;}
function fields(container,pairs){
  const deflist=container.tagName==='DL', frag=document.createDocumentFragment();
  for(const [key,v] of pairs){if(deflist)frag.append(node('dt','',key),node('dd','',v));else{const div=node('div','field');div.append(node('span','',key),node('b','mono',v));frag.append(div);}}
  container.replaceChildren(frag);
}
async function api(path,opts={}){
  const res=await fetch(path,{cache:'no-store',signal:AbortSignal.timeout(8500),...opts});
  let data;try{data=await res.json();}catch{throw new Error('服务响应格式异常（HTTP '+res.status+'）');}
  if(!res.ok){
    const error=new Error(typeof data.error==='string'?data.error:data.detail||'服务返回 HTTP '+res.status);
    error.status=res.status;error.code=data.code;error.observeOnly=data.observe_only===true;throw error;
  }
  return data;
}
const icons={map:'<path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3Z M9 3v15 M15 6v15"/>',scan:'<path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/><circle cx="12" cy="12" r="4"/><path d="m12 12 5-5"/>',layers:'<path d="m3 8 9-5 9 5-9 5-9-5Zm0 4 9 5 9-5m-18 4 9 5 9-5"/>',activity:'<path d="M2 13h5l3-7 4 12 3-6h5"/>',task:'<path d="M5 4h14v16H5z M8 8h8M8 12h8M8 16h5"/>'};
document.querySelectorAll('[data-icon]').forEach(i=>i.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true">'+icons[i.dataset.icon]+'</svg>');
const svc=name=>{const host=window.edgePlugins;if(!host)return undefined;try{return host.service(name);}catch{return undefined;}};
const modulesReady=(window.edgePlugins&&window.edgePlugins.started)||Promise.resolve();
let modulesMounted=false;
modulesReady.then(()=>{modulesMounted=true;});
let live=null, replay=null, replayRecord=null, liveOk=false, requestBusy=false, sensor='scan', lidarView='3d', recent=[], page=[], selected=null, eventRequest=0;
let pageBefore=null, eventFilters=new URLSearchParams(), observedKinds=new Set(), taskRecord=null, taskDraft=null, submitBusy=false;
const filterInputs={task_id:'task-filter',mission_id:'mission-filter',kind:'kind-filter',trace_id:'trace-filter',
  module:'module-filter',code:'code-filter',trigger_kind:'trigger-kind-filter',trigger_id:'trigger-filter'};
const rawHash=()=>location.hash.slice(1).split('?')[0];
const section=()=>{
  const name=rawHash();
  if(!name||name==='sessions')return 'sessions';
  if(name==='calibration')return 'calibration';
  if(name==='collab-eval')return 'collab-eval';
  return name==='review'||name==='events'?name:'monitor';
};
const displayed=()=>replay||live;
const monotonicMs=()=>typeof performance!=='undefined' && typeof performance.now==='function'?performance.now():Date.now();
function liveTelemetryFresh(snap=live, nowMonoMs=null){
  if(!snap || typeof snap!=='object')return false;
  if(!Number.isFinite(snap._clientMonoMs))return true;
  const mono=Number.isFinite(nowMonoMs)?nowMonoMs:monotonicMs();
  const elapsedS=Math.max(0,(mono-snap._clientMonoMs)/1000);
  const odomTtl=Number.isFinite(snap?.sources?.odom?.ttl_s)?snap.sources.odom.ttl_s:1;
  const opTtl=Number.isFinite(snap?.sources?.operation?.ttl_s)?snap.sources.operation.ttl_s:1.5;
  return elapsedS<=Math.max(odomTtl,opTtl);
}
window.liveTelemetryFresh=liveTelemetryFresh;
const taskWritesEnabled=()=>liveOk && !!live && live.task_proxy_mode!=='observe' && !replay && liveTelemetryFresh(live);
function taskWriteBlockReason(){
  if(replay)return '历史回放模式下不能下发任务，请先点击「返回实时」。';
  if(!liveOk)return '数据连接中断，暂时不能下发任务，页面会自动重试。';
  if(live?.task_proxy_mode==='observe')return '当前工作台是只读观测台，未连接任务代理，不能下发任务。';
  if(!liveTelemetryFresh(live))return '实时状态遥测已过期，页面正在等待最新遥测后再下发任务。';
  return '当前不能下发任务。';
}
let taskDialogBlockNote='', monitorTaskBannerId=null;
function syncTaskDialog(){
  const modal=el('task-modal');if(!modal||!modal.open)return;
  const reason=taskWritesEnabled()?'':taskWriteBlockReason();
  const feedback=el('task-feedback');
  if(reason){
    if(feedback.textContent!==reason)feedback.textContent=reason;
    feedback.dataset.tone='warn';taskDialogBlockNote=reason;
  }else if(taskDialogBlockNote){
    if(feedback.textContent===taskDialogBlockNote)feedback.textContent='';
    delete feedback.dataset.tone;taskDialogBlockNote='';
  }
  el('task-submit').disabled=!!reason||submitBusy;
}
window.syncTaskDialog=syncTaskDialog;
function syncMonitorTaskBanner(){
  const bar=el('monitor-task-banner');
  if(!bar)return;
  const show=Boolean(!replay && section()==='monitor' && monitorTaskBannerId && taskRecord && taskRecord.id===monitorTaskBannerId);
  bar.hidden=!show;
  const wb=svc('ui.task-result-workbench');
  if(!show){
    wb?.clear?.();
    return;
  }
  const st=taskRecord.state||'PLANNING';
  const tone=st==='SUCCEEDED'?'ok':['BLOCKED','FAILED','REJECTED','RECOVERY_REQUIRED'].includes(st)?'warn':'info';
  bar.dataset.tone=tone;
  const summary=[taskRecord.detail||'',taskRecord.text||''].filter(Boolean).join(' · ');
  const textEl=el('monitor-task-banner-text');
  if(textEl)textEl.textContent='任务 '+taskRecord.id+' · '+st+(summary?' · '+summary:'');
  const link=el('monitor-task-session');
  if(link)link.href='#sessions?'+new URLSearchParams({task:taskRecord.id});
  const atlas=svc('ui.roam-atlas');
  const boundary=['BLOCKED','REJECTED','FAILED'].includes(taskRecord.state);
  if(wb && liveOk && boundary && Date.now()-capabilitiesAttemptAt>=10000)capabilities();
  if(wb && liveOk && (boundary || taskRecord.presentation?.map_overlay || taskRecord.steps?.some(s=>s.tool==='preview_survey_route'))){
    atlas?.refreshPublishedMap?.()?.then?.(updated=>{if(updated)syncMonitorTaskBanner();});
  }
  wb?.update?.(taskRecord,{
    snapshot:{...displayed(),publication:liveOk ? atlas?.getPublishedMap?.() : null},
    capabilities:liveOk && Date.now()-capabilitiesReadAt<15000 ? cachedCapabilities : null,
    motionInfo:describeTaskMotionState(taskRecord, liveOk?displayed():null, motionMission),
    writesEnabled:taskWritesEnabled(),
    onPrefill:(text,binding)=>openPrefilledTaskDialog(text,binding),
    onOpenSensor:id=>svc('ui.cockpit')?.openSensorPopover?.(id),
    onSwitchView:mode=>{
      const ck=svc('ui.cockpit');
      if(!ck)return;
      if(mode==='2d'){ck.setViewMode?.('2d');if(displayed())svc('ui.map')?.update?.(displayed());}
      else{ck.setViewMode?.('3d');ck.setCameraPreset?.(mode||'chase');}
    },
    onPause:id=>{if(taskWritesEnabled())pauseTaskById(id).catch(err=>setNotice('暂停未确认 · '+err.message));},
    onResume:id=>{if(taskWritesEnabled())resumeTaskById(id).catch(err=>setNotice('恢复未确认 · '+err.message));},
    onPreviewRoute:route=>{
      svc('ui.cockpit')?.setPreviewRoute?.(route);
      if(displayed())svc('ui.map')?.update?.(displayed());
    },
    onDismiss:()=>{monitorTaskBannerId=null;syncMonitorTaskBanner();},
  });
}
function openPrefilledTaskDialog(text,binding=null){
  const input=el('task-text'), modal=el('task-modal');
  if(input){
    clearSelectedEntity();
    if(typeof text==='string')input.value=text;
    if(binding && typeof binding==='object' && ['entity_id','label','map_id','map_revision'].every(k=>typeof binding[k]==='string' && binding[k].trim())){
      Object.assign(input.dataset,{
        entityId:binding.entity_id.trim(),
        entityLabel:binding.label.trim(),
        mapId:binding.map_id.trim(),
        mapRevision:binding.map_revision.trim(),
        boundText:input.value.trim(),
      });
    }
  }
  if(modal && modal.showModal && !modal.open)modal.showModal();
  syncTaskDialog();
  if(input && taskWritesEnabled())input.focus();
  if(taskWritesEnabled())capabilities();
}
window.openPrefilledTaskDialog=openPrefilledTaskDialog;
async function readTask(id,limit){
  if(!live)await initialStateRead;
  const query=new URLSearchParams({id});
  if(limit!=null)query.set('limit',limit);
  if(live && live.task_proxy_mode!=='observe'){
    try{return await api('/agent/tasks?'+query);}
    catch(error){if(error.status!==403 || error.code!=='console.observe_only')throw error;}
  }
  return api('/api/task-detail?'+query);
}
function health(out,source){
  if(!replay && live && !liveOk){out.className='badge warn';out.textContent='连接中断';return;}
  if(source?.status==='error'){out.className='badge warn';out.textContent='来源异常';return;}
  if(source?.status==='stale' && !source.available){out.className='badge warn';out.textContent='超时未采样';return;}
  out.className='badge '+(source?.available?(source.fresh?'ok':'warn'):'');
  out.textContent=source?.available?(source.fresh?'有新数据':'数据过期'):'等待数据';
}
let extraCatalog='';
function syncSensorPicker(extras){
  const entries=Object.entries(extras).map(([id,source])=>[id,source.name||id]).sort(([a],[b])=>a.localeCompare(b));
  const catalog=JSON.stringify(entries), select=el('extra-sensor');
  if(catalog!==extraCatalog){
    extraCatalog=catalog;
    select.replaceChildren(new Option('选择传感器',''),...entries.map(([id,name])=>new Option(name+' · '+id,id)));
  }
  el('extra-picker').hidden=entries.length===0;
  const id=sensor.startsWith('extra:')?sensor.slice(6):'';
  if(id && !Object.hasOwn(extras,id))sensor='scan';
  select.value=sensor.startsWith('extra:')?id:'';
  document.querySelectorAll('[data-sensor]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.sensor===sensor)));
}
function renderExtra(id,item){
  health(el('raw-health'),item);
  el('raw-topic').textContent=item.topic||'未指定话题';
  if(el('raw-lidar-tabs'))el('raw-lidar-tabs').hidden=true;
  if(el('raw-cloud3d-wrap'))el('raw-cloud3d-wrap').hidden=true;
  el('polar').hidden=true;
  el('raw-values').textContent=item.error||item.name||id;
  fields(el('raw-fields'),[
    ['消息类型',item.type||'—'],['坐标系',item.frame||'—'],
    ['ROS 采样时间',Number.isFinite(item.stamp_s)?fmt(item.stamp_s,6)+' s':'无源时间戳'],
    ['样本年龄 / 过期阈值',fmt(item.age_s,1)+' / '+fmt(item.ttl_s,1)+' s']
  ]);
  const warning=el('raw-warning');
  let message=item.truncated?'采集端已截断负载。以下预览仅含保留的字段和数据。':'';
  if(document.querySelector('.payload').open){
    const limit=16000;
    const json=item.data==null?'暂无采样':JSON.stringify(item.data,null,2);
    const clipped=json.length>limit;
    el('raw-json').textContent=clipped?json.slice(0,limit)+'\n…':json;
    if(clipped)message+=(message?' ':'')+'页面预览限前 '+limit+' 个字符。';
  }
  warning.textContent=message;
  warning.hidden=!message;
}
function renderRaw(state){
  const extras=state?.extra_sources||{};
  syncSensorPicker(extras);
  if(sensor.startsWith('extra:')){
    const id=sensor.slice(6);
    renderExtra(id,extras[id]);return;
  }
  el('raw-warning').hidden=true;
  const item=state?.sources?.[sensor],d=item?.data||null;
  const isScan=sensor==='scan';
  const tabs=el('raw-lidar-tabs'), wrap3d=el('raw-cloud3d-wrap');
  if(tabs){
    tabs.hidden=!isScan;
    tabs.querySelectorAll('[data-lidar-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.lidarView===lidarView)));
  }
  const show3d=isScan && lidarView==='3d';
  if(wrap3d)wrap3d.hidden=!show3d;
  el('raw-topic').textContent=show3d && state?.cockpit?.hotspots?.front_mid360?.fresh
    ? (state.cockpit.hotspots.front_mid360.topic+' + '+(item?.topic||'/scan'))
    : (item?.topic||('/'+sensor));
  health(el('raw-health'),item);
  el('polar').hidden=!isScan||show3d||!d;
  let pairs=[],description='';
  if(isScan && d){
    svc('ui.map')?.polar(d);
    let shown3d=0;
    const cockpit3d=svc('ui.cockpit');
    if(show3d && cockpit3d?.renderRawLidar3D){
      cockpit3d.renderRawLidar3D(state);
      shown3d=document.getElementById('raw-cloud3d')?._totalPts||document.getElementById('raw-cloud3d')?._projectedPts?.length||0;
      description='';
    }
    const hits=d.ranges.filter(v=>Number.isFinite(v)&&v>=d.range_min&&v<d.range_max);
    const cloudN=shown3d||(Array.isArray(state?.cockpit?.cloud_3d)?state.cockpit.cloud_3d.length:0);
    pairs=[['2D 扫描波束 / 3D 采样点',hits.length+' / '+d.ranges.length+(cloudN?' · '+cloudN+' 点':'')],['最近回波',hits.length?fmt(Math.min(...hits))+' m':'无回波']];
  }else if(isScan && show3d && svc('ui.cockpit')?.renderRawLidar3D){
    svc('ui.cockpit').renderRawLidar3D(state);
    description='';
  }else if(sensor==='imu' && d){pairs=[['z 轴角速度',fmt(d.angular_z,3)+' rad/s'],['XY 加速度',fmt(d.linear_x)+' / '+fmt(d.linear_y)+' m/s²']];description='机体惯性测量';}
  else if(sensor==='odom' && d){pairs=[['轮式位置 XY',fmt(d.x)+' / '+fmt(d.y)+' m'],['线速度 / 角速度',fmt(d.v)+' m/s · '+fmt(d.w)+' rad/s']];description='轮式里程计读数';}
  else description='尚未收到该来源的采样';
  el('raw-values').textContent=description;
  pairs.push(['坐标系',d?.frame||'—'],['样本年龄 / 频率',(Number.isFinite(item?.age_s)?fmt(item.age_s,1)+' s':'—')+' · '+(Number.isFinite(item?.rate_hz)?fmt(item.rate_hz,1)+' Hz':'—')]);
  fields(el('raw-fields'),pairs);
  if(document.querySelector('.payload').open)el('raw-json').textContent=d?JSON.stringify({topic:item.topic,stamp_s:item.stamp_s,data:d},null,2):'等待采样';
}
const SVG_NS='http://www.w3.org/2000/svg';
const metricHistory=[];
const METRIC_HISTORY_MAX=48;
function pushMetricHistory(s){
  if(replay)return;
  const pose=s?.sources?.pose?.data, odom=s?.sources?.odom?.data;
  metricHistory.push({x:pose?.x,y:pose?.y,yaw:pose?pose.yaw*180/Math.PI:undefined,v:odom?.v});
  if(metricHistory.length>METRIC_HISTORY_MAX)metricHistory.shift();
}
function sourceTone(item){
  if(replay)return item?.available?'replay':'idle';
  if(liveOk && item?.available && item?.fresh)return 'fresh';
  if(item?.available||item?.status==='stale'||item?.status==='error')return 'stale';
  return 'idle';
}
// A trend hint only: no axis, no scale, no interaction. The readout beside it owns the numbers.
function setTrendNote(svg,text){
  if(!svg)return;
  const note=svg.parentElement&&svg.parentElement.querySelector('.metric-trend-note');
  svg.toggleAttribute('hidden',!!text);
  if(note){note.hidden=!text;if(text)note.textContent=text;}
}
function sparkline(id,series){
  const svg=el(id);if(!svg)return;
  setTrendNote(svg,'');
  const drawn=[];
  for(const {values,cls} of series){
    const pts=values.filter(Number.isFinite);
    if(pts.length<2)continue;
    const min=Math.min(...pts),max=Math.max(...pts),span=(max-min)||1;
    drawn.push([pts,min,span,cls]);
  }
  if(!drawn.length){svg.replaceChildren();svg.dataset.empty='true';return;}
  delete svg.dataset.empty;
  const frag=document.createDocumentFragment();
  for(const [pts,min,span,cls] of drawn){
    const line=document.createElementNS(SVG_NS,'polyline');
    line.setAttribute('class','spark-line'+(cls?' '+cls:''));
    line.setAttribute('points',pts.map((v,i)=>(2+116*(i/(pts.length-1))).toFixed(1)+','+(24-22*((v-min)/span)).toFixed(1)).join(' '));
    frag.append(line);
  }
  svg.replaceChildren(frag);
}
function renderMetrics(s,pose,odom){
  el('metric-pos').textContent=pose?fmt(pose.x):'—';
  el('metric-pos-y').textContent=pose?fmt(pose.y):'—';
  el('metric-yaw').textContent=pose?fmt(pose.yaw*180/Math.PI,1):'—';
  el('metric-speed').textContent=odom?fmt(odom.v,3):'—';
  el('metric-action').textContent=s?(s.active_operation||'无活动动作'):'—';
  const src=s?.sources||{}, poseTone=sourceTone(src.pose), odomTone=sourceTone(src.odom);
  el('metric-state-pos').dataset.state=poseTone;
  el('metric-state-yaw').dataset.state=poseTone;
  el('metric-state-speed').dataset.state=odomTone;
  const sparks=['metric-spark-pos','metric-spark-yaw','metric-spark-speed'];
  if(replay){
    for(const id of sparks){const svg=el(id);if(svg){svg.replaceChildren();svg.dataset.empty='replay';setTrendNote(svg,'回放');}}
    return;
  }
  sparkline('metric-spark-pos',[{values:metricHistory.map(p=>p.x)},{values:metricHistory.map(p=>p.y),cls:'b'}]);
  sparkline('metric-spark-yaw',[{values:metricHistory.map(p=>p.yaw)}]);
  sparkline('metric-spark-speed',[{values:metricHistory.map(p=>p.v)}]);
}
function renderSourceFreshness(s){
  const strip=el('source-freshness-strip');
  if(!strip)return;
  const src=s?.sources||{};
  const specs=[
    ['pose','融合位姿'],['map','占据地图'],['scan','激光扫描'],
    ['odom','轮式里程计'],['imu','惯导 IMU'],['semantics','场景先验']
  ];
  const rank={stale:0,idle:1,fresh:2,replay:2};
  const pills=[];
  for(const [key,label] of specs){
    const item=src[key];
    if(key==='semantics' && !item?.available)continue;
    const state=sourceTone(item);
    const pill=node('span','fresh-pill');
    pill.dataset.state=state;
    const age=Number.isFinite(item?.age_s)?fmt(item.age_s,1)+'s':(item?.available?(item.fresh?'实时':'过期'):'等待');
    const ttl=Number.isFinite(item?.ttl_s)?item.ttl_s:0;
    const ratio=Number.isFinite(item?.age_s)&&ttl>0?Math.max(0,Math.min(1,item.age_s/ttl)):0;
    const bar=node('i','fresh-bar');
    bar.style.setProperty('--age',(ratio*100).toFixed(0)+'%');
    pill.append(node('span','fresh-name',label),node('span','fresh-age',replay?(item?.available?'快照':'无'):age),bar);
    pills.push({pill,rank:rank[state]??2});
  }
  pills.sort((a,b)=>a.rank-b.rank);
  strip.replaceChildren(...pills.map(entry=>entry.pill));
}
let activeCalibrationTaskId='', pendingCalibrationTaskId='', stationTaskId='';
const calibrationPageAttempts=new Map();
const calibrationPageStorage='edge-calibration-pages-v1';
function calibrationPageResult(id, result){
  // Storage can be unavailable in private browsing. Keep the in-page guard in either case.
  let recent=[];
  try{
    const saved=JSON.parse(localStorage.getItem(calibrationPageStorage)||'[]');
    if(Array.isArray(saved))recent=saved;
  }catch{}
  if(result){
    calibrationPageAttempts.set(id,result);
    try{localStorage.setItem(calibrationPageStorage,JSON.stringify([...recent.filter(r=>r?.[0]!==id),[id,result]].slice(-40)));}catch{}
    return result;
  }
  return recent.find(r=>r?.[0]===id)?.[1] || calibrationPageAttempts.get(id);
}
function calibrationPageUrl(id, boardForm=false){
  const params=new URLSearchParams({standalone:'1'});
  if(id)params.set('task',id);
  if(boardForm)params.set('form','board');
  return './index.html#calibration?'+params.toString();
}
const calibrationWindowName=id=>'edge-calibration-studio-'+(id || 'station');
function openCalibrationWindow(url,id){
  try{return window.open(url,calibrationWindowName(id));}catch{return null;}
}
function calibrationRouteParams(){
  return new URLSearchParams(section()==='calibration'?location.hash.split('?')[1]:'');
}
function syncCalibrationEntryLinks(){
  const onCalTab=section()==='calibration';
  const calAvailable=Boolean(live?.calibration_status_available);
  el('nav-calibration').hidden=!onCalTab;
  const monCalOpen=el('monitor-cal-open-tab');
  if(monCalOpen){
    monCalOpen.hidden=!calAvailable || !!replay || !activeCalibrationTaskId;
    monCalOpen.href=calibrationPageUrl(activeCalibrationTaskId);
    monCalOpen.target=calibrationWindowName(activeCalibrationTaskId);
  }
}
function showCalibrationNewPageBanner(id,boardForm=false){
  const box=el('calibration-open-notice'), link=el('calibration-open-link');
  if(!box.hidden && box.dataset.task===id && !boardForm)return;
  box.dataset.task=id;
  link.href=calibrationPageUrl(id,boardForm);
  link.target=calibrationWindowName(id);
  box.hidden=false;
}
function observeCalibrationTask(id){
  if(!id || replay || section()==='calibration' || document.hidden || pendingCalibrationTaskId===id)return;
  const previous=calibrationPageResult(id);
  if(previous==='blocked')showCalibrationNewPageBanner(id);
  else if(!previous)window.openCalibrationPage(id);
}
function render(){
  const s=displayed(),src=s?.sources||{},pose=src.pose?.data,odom=src.odom?.data,grid=src.map?.data,diag=src.perception?.data;
  el('env').textContent=s?.environment==='simulation'?'仿真':['hardware','robot'].includes(s?.environment)?'实机':'ROS 2';
  el('robot').textContent=s?.robot_id||'Edge';
  el('clock').textContent=s?.now?clock(s.now):'—';el('clock-label').textContent=replay?'历史快照时间':'状态更新时间';
  el('conn').textContent=replay?'历史回放':liveOk?'服务已连接':live?'服务连接中断':'等待服务';
  el('conn-pip').className='pip '+(replay?'history':liveOk?'ok':live?'bad':'');
  renderMetrics(s,pose,odom);
  el('history-bar').hidden=!replay;el('open-task').disabled=!taskWritesEnabled();syncTaskDialog();
  el('open-task').hidden=live?.task_proxy_mode==='observe';
  const calAvailable=Boolean(live?.calibration_status_available);
  const onCalTab=section()==='calibration';
  const requested=calibrationRouteParams().get('task');
  const otherTask=Boolean(requested && stationTaskId && stationTaskId!==requested);
  syncCalibrationEntryLinks();
  el('calibration-panel').hidden=!onCalTab || !!replay || !calAvailable || otherTask;
  const calEmpty=el('calibration-empty');
  if(calEmpty){
    calEmpty.hidden=!onCalTab || (!replay && calAvailable && !otherTask);
    const msgEl=el('calibration-empty-msg');
    if(msgEl){
      msgEl.textContent=otherTask ? '工位当前关联其他任务。本次任务的进度与结果可在任务会话中查看。'
        : replay ? '历史回放模式下不展示实时标定工位，请点击顶部“返回实时”恢复。'
        : live ? '当前站点未启用传感器标定工位。' : '正在连接机器人并读取标定工位状态…';
    }
  }
  svc('ui.calibration-guide')?.setPanelVisible?.(!el('calibration-panel').hidden);
  if (calAvailable && !replay && liveOk) refreshCalibration();
  else svc('ui.calibration-guide')?.offline();
  svc('ui.interaction-center')?.syncFromState(live, taskWritesEnabled(), Boolean(replay));
  el('task-status').querySelectorAll('button').forEach(btn=>{btn.hidden=!taskWritesEnabled();});
  if(replay){
    const telemetry=replay.telemetry_at===null?' · 此事件没有同期遥测':Number.isFinite(replay.telemetry_at)?' · 遥测 '+clock(replay.telemetry_at):'';
    el('history-msg').textContent='历史回放　#'+replayRecord.seq+'　'+clock(replayRecord.utc)+'　'+replayRecord.kind+telemetry;
  }
  el('task-panel').hidden=!!replay||!taskRecord;
  if(taskRecord && !replay)syncTaskMotionReadout();
  el('recent-title').textContent=replay?'当时的归档事件':'最近状态变化';
  if(section()==='review'){const review=svc('ui.run-review');review?.liveStatus(live,liveOk);review?.syncWriteMode?.(taskWritesEnabled());}
  if(section()==='sessions'){const sessions=svc('ui.sessions');sessions?.liveStatus(live,liveOk);sessions?.syncWriteMode?.(taskWritesEnabled());}
  if(section()!=='monitor')return;
  renderSourceFreshness(s);
  svc('ui.scan-map')?.update(s, Boolean(replay));
  svc('ui.cockpit')?.update(s, {
    replay: Boolean(replay),
    writesEnabled: taskWritesEnabled(),
    writeBlockReason: taskWritesEnabled() ? '' : taskWriteBlockReason(),
  });
  syncMonitorTaskBanner();
  svc('ui.map')?.update(s);renderRaw(s);
  health(el('fusion-health'),src.pose);
  el('fusion-desc').textContent=!pose?'等待融合位姿与建图数据':diag?.mode==='wheel_only'?'当前采用轮式里程计推进位姿，激光观测用于建图。':'轮速估计平移，惯导与轮式航向共同估计朝向。激光观测用于建图。';
  const fusionMode={wheel_imu:'轮速 + IMU',wheel_only:'仅轮式里程计'}[diag?.mode]||diag?.mode||'—';
  const ck=s?.cockpit||{};
  const calLabel=ck.calibration_state==='calibrated'?'已精标定外参':ck.calibration_state==='uncalibrated_nominal'?'标称外参融合（未精标定）':'待确认';
  const tfPair=pose?.frame ? `${pose.frame} → ${pose.child_frame||ck.body_frame||'base_foot'}` : '—';
  const spanM=grid ? `${grid.width} × ${grid.height}（${fmt(grid.width*grid.resolution,1)} × ${fmt(grid.height*grid.resolution,1)} m）` : '—';
  const activeSrc=Array.isArray(ck.active_scan_sources)&&ck.active_scan_sources.length ? ck.active_scan_sources.join(' + ') : '—';
  fields(el('fusion-fields'),[
    ['位姿来源',src.pose?.topic||'—'],
    ['融合模式',fusionMode],
    ['坐标变换',tfPair],
    ['外参标定态',calLabel],
    ['在线融合源',activeSrc],
    ['地图来源',src.map?.topic||'—'],
    ['栅格范围',spanM],
    ['地图分辨率',grid?fmt(grid.resolution,3)+' m/格':'—']
  ]);
  const clrCard=el('fusion-clearance-card');
  if(clrCard){
    const perim=ck.perimeter_m||{};
    const dirs=[['front','前方净空'],['left','左侧净空'],['right','右侧净空'],['rear','后方净空']];
    if(dirs.some(([k])=>Number.isFinite(perim[k]))){
      clrCard.hidden=false;
      const frag=document.createDocumentFragment();
      const head=node('div','fusion-clr-title');
      head.append(node('span','','四向周界净空分布'),node('small','','P5 实测回波 · 2.5 m 满量程'));
      frag.append(head);
      for(const [k,lbl] of dirs){
        const v=perim[k];
        const row=node('div','fusion-clr-row');
        row.dataset.level=!Number.isFinite(v)?'idle':v<0.45?'danger':v<0.85?'warn':'safe';
        const track=node('div','fusion-clr-track'), fill=node('i','fusion-clr-fill');
        fill.style.width=(Number.isFinite(v)?Math.max(5,Math.min(100,Math.round((v/2.5)*100))):0)+'%';
        track.append(fill);
        row.append(node('span','',lbl),track,node('b','',Number.isFinite(v)?fmt(v,2)+' m':'—'));
        frag.append(row);
      }
      clrCard.replaceChildren(frag);
    }else{
      clrCard.hidden=true;
    }
  }
}
document.querySelectorAll('[data-sensor]').forEach(btn=>btn.onclick=()=>{
  sensor=btn.dataset.sensor;renderRaw(displayed());
});
document.querySelectorAll('[data-lidar-view]').forEach(btn=>btn.onclick=()=>{
  lidarView=btn.dataset.lidarView;renderRaw(displayed());
});
el('extra-sensor').onchange=e=>{sensor=e.target.value?'extra:'+e.target.value:'scan';renderRaw(displayed());};
document.querySelector('.payload').addEventListener('toggle',()=>renderRaw(displayed()));
const DETAIL_ZH={
  'wheel displacement and gyro yaw with wheel heading correction':'轮速位移与陀螺偏航融合（含轮式航向修正）',
  'wheel displacement only':'仅轮式里程计位姿推算',
  'unreachable':'当前为独立感知观测模式（未连接任务代理）'
};
function eventsRows(where,records,message){
  const frag=document.createDocumentFragment();
  for(const ev of records){
    const b=node('button','event-row'), k=node('span','event-key'), pip=node('i',ev.level);
    k.append(pip,document.createTextNode(ev.kind));k.title=ev.kind;
    const rawDetail=ev.detail||ev.source;
    const shownDetail=DETAIL_ZH[rawDetail]||rawDetail;
    const desc=node('span','event-detail',shownDetail);desc.title=rawDetail;
    b.append(node('time','event-time',clock(ev.utc)),k,desc,node('span','arrow','›'));
    b.setAttribute('aria-label','查看事件 '+ev.seq+' '+ev.kind+' '+(ev.detail||''));
    b.onclick=()=>showEvent(ev);frag.append(b);
  }
  if(!records.length)frag.append(node('div','empty-state',message));
  el(where).replaceChildren(frag);
}
function showEvent(ev){
  selected=ev;el('event-title').textContent='事件 #'+ev.seq;el('event-summary').textContent=ev.detail||ev.kind;
  const agentEvent=ev.source==='mission_agent/tasks';
  const details=[['发生时间',ev.utc],['类型 / 等级',ev.kind+' · '+ev.level],['采集来源',ev.source],['观测会话',ev.session_id],
    ['模块',ev.module],['诊断码',ev.code],['所属层',ev.layer],['调用链 ID',ev.trace_id],['事件 ID',ev.event_id],
    ['触发类型',ev.trigger_kind],['触发 ID',ev.trigger_id],['触发来源',ev.trigger_source],
    ['自然语言任务',ev.task_id||ev.data?.task_id||(agentEvent?ev.mission_id:null)],
    ['ROS 委托',agentEvent?null:ev.mission_id],['动作 ID',ev.operation_id],['调用 ID',ev.call_id],
    ['直接前因',ev.cause_seq?'事件 #'+ev.cause_seq:(ev.parent_event_id?'待归档 · '+ev.parent_event_id:'未记录')]];
  fields(el('event-fields'),details.filter(([,v])=>v!=null));
  if(ev.cause_seq){
    const jump=node('button','cause','查看事件 #'+ev.cause_seq);
    jump.onclick=async()=>{try{const r=await api('/api/events?before='+(ev.cause_seq+1)+'&limit=1');if(r.events[0]?.seq!==ev.cause_seq)throw new Error('找不到该事件');showEvent(r.events[0]);}catch(e){el('replay-error').textContent=e.message;}};
    el('event-fields').lastChild.replaceChildren(jump);
  }
  const taskId=ev.task_id||ev.data?.task_id||(agentEvent?ev.mission_id:null);
  const taskLink=el('event-task-review');
  taskLink.hidden=!taskId;
  if(taskId){
    taskLink.href='#review?'+new URLSearchParams({task:taskId});
    taskLink.onclick=()=>el('event-modal').close();
  }
  el('event-json').textContent=JSON.stringify(ev,null,2);el('replay-error').textContent='';el('replay').disabled=false;
  if(!el('event-modal').open)el('event-modal').showModal();
}
el('close-modal').onclick=()=>el('event-modal').close();
function pageQuery(){
  return new URLSearchParams(eventFilters);
}
function registerKinds(records){
  for(const r of records)observedKinds.add(r.kind);
  el('kind-options').replaceChildren(...[...observedKinds].sort().map(k=>{const option=node('option');option.value=k;return option;}));
}
async function loadPage(before=null){
  const ticket=++eventRequest,q=pageQuery();q.set('limit','31');if(before!=null)q.set('before',before);
  el('export').href='/api/export?'+pageQuery().toString();
  try{
    const result=await api('/api/events?'+q);if(ticket!==eventRequest)return;
    pageBefore=before;page=result.events.slice(0,30);registerKinds(page);
    eventsRows('event-rows',page,'没有符合条件的记录');
    el('older').disabled=result.events.length<=30;el('newer').disabled=before==null;
    el('page-range').textContent=page.length?'#'+page[0].seq+' – #'+page[page.length-1].seq:'0 条';
  }catch(e){if(ticket===eventRequest)eventsRows('event-rows',[],'读取事件失败 · '+e.message);}
}
function applyFilter(){
  eventFilters=new URLSearchParams();
  if(el('events-view').value!=='all')eventFilters.set('view',el('events-view').value);
  for(const [key,id] of Object.entries(filterInputs)){const value=el(id).value.trim();if(value)eventFilters.set(key,value);}
  loadPage();
}
function clearFilterInputs(){Object.values(filterInputs).forEach(id=>el(id).value='');el('events-view').value='all';}
el('events-view').onchange=applyFilter;
el('filter').onclick=applyFilter;el('clear-filter').onclick=()=>{clearFilterInputs();applyFilter();};
Object.values(filterInputs).forEach(id=>el(id).onkeydown=e=>{if(e.key==='Enter')applyFilter();});
el('older').onclick=()=>{if(page.length)loadPage(page.at(-1).seq);};el('newer').onclick=()=>loadPage();
function route(){
  if(['field','live'].includes(rawHash())){
    const q=location.hash.includes('?')?'?'+location.hash.split('?').slice(1).join('?'):'';
    history.replaceState(null,'','#monitor'+q);
  }
  const current=section();
  const hashQuery=location.hash.includes('?') ? new URLSearchParams(location.hash.split('?').slice(1).join('?')) : null;
  const isStandaloneCal=current==='calibration' && hashQuery?.get('standalone')==='1';
  if(current!=='monitor') svc('ui.cockpit')?.closeAllPopovers();
  const titles={monitor:'机器人观测台',calibration:'传感器标定工位',events:'事件记录',review:'运行复盘',sessions:'任务会话','collab-eval':'多模型协作评测'};
  for(const [key,nav] of Object.entries({monitor:'nav-live',calibration:'nav-calibration',events:'nav-events',review:'nav-review',sessions:'nav-sessions','collab-eval':'nav-collab-eval'})){
    const sec=el(key), navEl=el(nav);
    if(sec)sec.hidden=key!==current;
    if(navEl){if(key===current)navEl.setAttribute('aria-current','page');else navEl.removeAttribute('aria-current');}
  }
  const navSessions=el('nav-sessions');
  if(navSessions){
    navSessions.textContent=isStandaloneCal?'← 主观测台':'任务会话';
    navSessions.href=isStandaloneCal?'./index.html#sessions':'#sessions';
  }
  for(const navId of ['nav-live','nav-review','nav-events','nav-collab-eval','nav-compare']){
    const item=el(navId);
    if(item)item.hidden=isStandaloneCal;
  }
  document.title=(isStandaloneCal?'传感器标定工位':titles[current])+' · Edge Agent ROS';
  el('page-title').textContent=titles[current];
  if(['review','sessions','calibration','collab-eval'].includes(current) && replay)replay=replayRecord=null;
  svc('ui.run-review')?.route(current==='review');
  svc('ui.sessions')?.route(current==='sessions');
  svc('ui.collab-eval')?.route(current==='collab-eval');
  if(['review','sessions','monitor','calibration','collab-eval'].includes(current))requestAnimationFrame(()=>window.scrollTo(0,0));
  if(current==='events')loadPage(pageBefore);
  if(current==='monitor' && !replay)renderRecent();
  render();
  if(current==='calibration'){
    const calTaskId=hashQuery?.get('task')?.trim();
    if(calTaskId && calTaskId!==taskRecord?.id)refreshTask(calTaskId,true);
    if(live?.calibration_status_available && !replay && liveOk)refreshCalibration(true);
  }
}
function openRequestedBoardForm(){
  const params=calibrationRouteParams(), board=el('cal-board');
  if(params.get('form')!=='board' || el('calibration-panel').hidden || !board || board.hidden)return;
  params.delete('form');
  history.replaceState(null,'','#calibration?'+params.toString());
  board.open=true;
  board.scrollIntoView({block:'center'});
  el('cal-board-id').focus({preventScroll:true});
}
window.openCalibrationPage=(id='', {boardForm=false}={})=>{
  const url=calibrationPageUrl(id,boardForm);
  if(section()==='calibration' && (!id || !calibrationRouteParams().get('task') || calibrationRouteParams().get('task')===id)){
    location.hash=url.split('#')[1];
    if(boardForm)openRequestedBoardForm();
    return window;
  }
  const win=openCalibrationWindow(url,id);
  calibrationPageResult(id,win?'opened':'blocked');
  if(win)el('calibration-open-notice').hidden=true;
  else showCalibrationNewPageBanner(id,boardForm);
  return win;
};
el('calibration-open-link').onclick=event=>{
  const link=event.currentTarget, id=el('calibration-open-notice').dataset.task;
  if(openCalibrationWindow(link.href,id)){
    event.preventDefault();
    calibrationPageResult(id,'opened');
    el('calibration-open-notice').hidden=true;
  }
};
window.addEventListener('hashchange',()=>{if(modulesMounted)route();});
window.addEventListener('load',()=>{if(['review','sessions','monitor','calibration'].includes(section()))requestAnimationFrame(()=>window.scrollTo(0,0));});
el('nav-review').addEventListener('click',event=>{
  if(location.hash==='#review'){event.preventDefault();window.scrollTo(0,0);}
});
el('nav-sessions').addEventListener('click',event=>{
  if(location.hash==='#sessions'){event.preventDefault();window.scrollTo(0,0);}
});
el('nav-calibration')?.addEventListener('click',event=>{
  if(section()==='calibration'){event.preventDefault();window.scrollTo(0,0);}
});
el('nav-collab-eval')?.addEventListener('click',event=>{
  if(section()==='collab-eval'){event.preventDefault();window.scrollTo(0,0);}
});
window.edgePlugins?.on?.('collab.open-events',payload=>{
  clearFilterInputs();
  if(payload?.task_id && el('task-filter'))el('task-filter').value=String(payload.task_id);
  else if(payload?.trace_id && el('trace-filter'))el('trace-filter').value=String(payload.trace_id);
  eventFilters=new URLSearchParams();
  if(payload?.task_id)eventFilters.set('task_id',String(payload.task_id));
  else if(payload?.trace_id)eventFilters.set('trace_id',String(payload.trace_id));
  pageBefore=null;
  location.hash='#events';
  loadPage();
});
window.edgePlugins?.on?.('collab.open-review',payload=>{
  if(payload?.task_id){
    location.hash='#review?task='+encodeURIComponent(String(payload.task_id));
  }else{
    location.hash='#review';
  }
});
el('replay').onclick=async()=>{
  if(!selected)return;const ev=selected,fromReview=['review','sessions'].includes(section())?location.hash:null;el('replay').disabled=true;
  try{
    const s=await api('/api/replay?at='+encodeURIComponent(ev.seq));
    const log=await api('/api/events?before='+(ev.seq+1)+'&limit=5');
    const back=el('replay-review');back.hidden=!fromReview;
    if(fromReview){back.href=fromReview;back.textContent=fromReview.startsWith('#sessions')?'返回任务会话':'返回本次复盘';}
    replay=s;replayRecord=ev;el('event-modal').close();location.hash='monitor';route();
    eventsRows('recent-rows',log.events,'该时刻暂无事件');window.scrollTo({top:0,behavior:'smooth'});
  }catch(e){el('replay-error').textContent='无法回放 · '+e.message;}finally{el('replay').disabled=false;}
};
el('resume').onclick=()=>{replay=replayRecord=null;render();renderRecent();poll();};
function setNotice(text){el('notice').hidden=!text;el('notice').textContent=text||'';}
let lastCursor=null, recentCursor=null, recentBusy=false, recentError='';
function renderRecent(){
  eventsRows('recent-rows',recentError?[]:recent,recentError||'尚无已归档的状态变化');
}
async function updateRecent(cursor){
  if(recentBusy || cursor===recentCursor)return;
  recentBusy=true;
  try{
    const data=await api('/api/events?view=changes&limit=5');
    recent=data.events;recentCursor=cursor;recentError='';registerKinds(recent);
  }catch(e){recentError='最近状态变化暂不可读 · '+e.message;}
  finally{recentBusy=false;}
  if(!replay && section()==='monitor')renderRecent();
}
async function poll(){
  if(requestBusy)return;requestBusy=true;
  let s=null;
  try{
    s=await api('/api/state');
    if(s && typeof s==='object')s._clientMonoMs=monotonicMs();
    live=s;liveOk=true;liveExpiredApplied=false;setNotice('');pushMetricHistory(s);render();renderModuleChip();
    // Task ledger commits can follow the final archived event. Poll the session projection on its own cadence.
    if(section()==='sessions')svc('ui.sessions')?.refresh();
    if(s.cursor!==lastCursor){
      if(section()==='review' && lastCursor!=null)svc('ui.run-review')?.refresh();
      if(section()==='events' && pageBefore==null && !el('event-modal').open)loadPage();
      lastCursor=s.cursor;
    }
    updateRecent(s.cursor);
  }catch(e){liveOk=false;setNotice('数据连接中断 · '+e.message+'。页面将自动重试。');render();return;}
  finally{requestBusy=false;}
  // SDD-095 P1-6: Side-queries run AFTER releasing requestBusy so slow Survey/Agent calls never block /api/state ticks.
  const sideWork=[];
  if(taskWritesEnabled() && !submitBusy && pendingTask())sideWork.push(reconcilePendingTask());
  if(taskRecord && !replay && section()==='monitor' && s?.exploration_mission_available!==false)sideWork.push(refreshMotionWitness());
  if(sideWork.length)await Promise.all(sideWork);
}
const taskId=()=>typeof crypto.randomUUID==='function'?crypto.randomUUID():'task-'+Date.now().toString(36)+'-'+crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
async function pauseTaskById(id, reason=''){
  if(!id)throw new Error('缺少任务 ID');
  const payload={id};
  if(typeof reason==='string' && reason.trim())payload.reason=reason.trim().slice(0,240);
  const updated=await api('/agent/pause',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  if(!taskRecord || taskRecord.id===id)renderTask(updated);
  const sessions=svc('ui.sessions');sessions?.observeTask(updated);sessions?.refresh(true);
  svc('ui.run-review')?.refresh();
  if(live?.calibration_status_available && !replay && liveOk)await refreshCalibration(true);
  setNotice('');
  return updated;
}
async function resumeTaskById(id){
  if(!id)throw new Error('缺少任务 ID');
  const updated=await api('/agent/resume',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
  if(!taskRecord || taskRecord.id===id)renderTask(updated);
  const sessions=svc('ui.sessions');sessions?.observeTask(updated);sessions?.refresh(true);
  svc('ui.run-review')?.refresh();
  if(live?.calibration_status_available && !replay && liveOk)await refreshCalibration(true);
  setNotice('');
  return updated;
}
window.pauseTaskById=pauseTaskById;
let motionMission=null;
let motionReadAt=0,motionReadId='',motionReadSequence=0,motionReadBusy=false,liveExpiredApplied=false;
function motionTaskContext(task){
  const legs=(task?.steps||[]).filter(s=>s?.tool==='navigate_survey_place').map(s=>[s.operation_id,s.status||s.state]);
  return JSON.stringify([task?.id, task?.state, legs]);
}
async function refreshMotionWitness(force=false){
  const id=taskRecord?.id;
  if(!id || !taskRecord.steps?.some(step=>step?.tool==='navigate_survey_place'))return;
  if(!force && (motionReadBusy || (id===motionReadId && Date.now()-motionReadAt<1200)))return;
  motionReadBusy=true;motionReadId=id;motionReadAt=Date.now();
  const sequence=++motionReadSequence;
  try{
    const data=await api('/api/exploration-mission?'+new URLSearchParams({task_id:id}));
    if(taskRecord?.id!==id || sequence!==motionReadSequence)return;
    motionMission=data?.mission?.task_id===id && data?.projection?.stale!==true?data.mission:null;
  }catch{
    if(taskRecord?.id!==id || sequence!==motionReadSequence)return;
    motionMission=null;
  }finally{
    if(sequence===motionReadSequence)motionReadBusy=false;
  }
  syncTaskMotionReadout();
}
function describeTaskMotionState(task, stateSnap, mission=null, nowMonoMs=null){
  if(!task || typeof task!=='object')return null;
  const steps=Array.isArray(task.steps)?task.steps:[];
  const motionTools=new Set(['move_to_pose','navigate_survey_place','survey_area','relocalize_outdoor_pose','inspect']);
  const motionSteps=steps.filter(st=>st && typeof st==='object' && (st.physical_pin || motionTools.has(st.tool)));
  const activeStep=[...motionSteps].reverse().find(st=>['RUNNING','WAITING'].includes(st.status||st.state)) || motionSteps.at(-1);
  const opId=activeStep?.operation_id || '';
  const terminal=['SUCCEEDED','FAILED','CANCELED','REJECTED'].includes(task.state);
  const blocked=['BLOCKED','RECOVERY_REQUIRED'].includes(task.state);
  const dispatchStatus=task.state==='PAUSED'?'paused':terminal?'ended':blocked?'blocked':'active';
  const dispatchText={paused:'已停止派发新步骤',ended:'任务已结束',blocked:'任务受阻，等待处理',active:'允许按计划派发步骤'}[dispatchStatus];
  const monoNow=Number.isFinite(nowMonoMs)?nowMonoMs:monotonicMs();
  const clientElapsedS=Number.isFinite(stateSnap?._clientMonoMs)?Math.max(0,(monoNow-stateSnap._clientMonoMs)/1000):0;
  const odomSrc=stateSnap?.sources?.odom;
  const odomData=odomSrc?.data;
  const pair=Number.isFinite(odomData?.v) && Number.isFinite(odomData?.w)
    ?[odomData.v,odomData.w]:[odomData?.speed,odomData?.yaw_rate];
  const seconds=value=>Number.isFinite(value)?value:typeof value==='string'?Date.parse(value)/1000:NaN;
  const sample=seconds(odomSrc?.stamp_s),received=seconds(odomSrc?.received_at),now=seconds(stateSnap?.now);
  const ttl=Number.isFinite(odomSrc?.ttl_s)?odomSrc.ttl_s:1;
  const baseOdomAge=Number.isFinite(odomSrc?.receive_age_s)?odomSrc.receive_age_s:(Number.isFinite(odomSrc?.age_s)?odomSrc.age_s:0);
  const currentReceipt=(!(received>0 && now>0) || (now>=received && (now-received+clientElapsedS)<=ttl)) &&
    (clientElapsedS<=0 || (baseOdomAge+clientElapsedS)<=ttl);
  const stampBasis=sample>0?'ROS 采样':received>0?'控制台接收':now>0?'状态快照':'';
  const fresh=odomSrc?.fresh===true && currentReceipt && !!stampBasis && pair.every(Number.isFinite);
  const speed=fresh?pair[0]:null,yawRate=fresh?pair[1]:null;
  const linked=!!opId && mission?.projection?.stale!==true && mission?.task_id===task.id && mission.operation_id===opId;
  const leg=linked?mission.motion_operation_id:null;
  const receipt=linked?mission.stop_witness:null;
  const verified=Boolean(leg && receipt?.verified===true && receipt.source==='edge.gateway' &&
    receipt.task_id===task.id && receipt.tool_operation_id===opId && receipt.operation_id===leg &&
    receipt.gateway_operation_id===leg+'/waypoint/1' &&
    /^\d*[1-9]\d*$/.test(String(receipt.stamp_ns)) && receipt.quiet_samples>=3);
  const moving=fresh && (Math.abs(speed)>0.02 || Math.abs(yawRate)>0.05);
  const authority=stateSnap?.sources?.operation;
  const channelId=authority?.data?.id;
  const holder=[stateSnap?.active_operation,channelId].find(value=>typeof value==='string' && value && value!=='idle');
  const authorityReceived=seconds(authority?.received_at),authorityTtl=Number.isFinite(authority?.ttl_s)?authority.ttl_s:1.5;
  const baseAuthorityAge=Number.isFinite(authority?.receive_age_s)?authority.receive_age_s:(Number.isFinite(authority?.age_s)?authority.age_s:0);
  const authorityCurrent=authority?.fresh===true &&
    (!(authorityReceived>0 && now>0) || (now>=authorityReceived && (now-authorityReceived+clientElapsedS)<=authorityTtl)) &&
    (clientElapsedS<=0 || (baseAuthorityAge+clientElapsedS)<=authorityTtl);
  const idle=authorityCurrent && (channelId==='' || channelId==='idle') && !holder;
  const motionStatus=moving?'moving':fresh && verified && idle?'stopped':'unknown';
  const liveOdometryStatus=fresh?(moving?'moving':'low'):'unknown';
  const stamp=fresh?String(sample>0?sample:received>0?received:now):'';
  const liveOdometryText=fresh
    ?(moving?'底盘正在移动':'实时轮速处于低速阈值内')+' · '+fmt(speed,3)+' m/s · '+fmt(yawRate,3)+' rad/s · '+stampBasis+' '+stamp+
      ' · 阈值 |v| ≤ 0.02 m/s、|w| ≤ 0.05 rad/s'
    :'当前物理运动状态未知，等待新鲜的线速度和角速度';
  const operationWitnessStatus=verified?'verified':'unknown';
  const operationWitnessText=[verified?'停稳见证已核实':'停稳见证未知',
    opId?'原操作 '+opId:'',leg?'运动段 '+leg:'',
    verified?receipt.gateway_operation_id+' · '+receipt.stamp_ns+' ns':'',
    holder?(authorityCurrent?'控制权仍被占用 ':'控制权待核对，最近操作 ')+holder:!idle?'控制权空闲状态待核对':'',
  ].filter(Boolean).join(' · ');
  return {dispatchStatus,dispatchText,motionStatus,motionText:liveOdometryText+' ｜ '+operationWitnessText,
    liveOdometryStatus,liveOdometryText,operationWitnessStatus,operationWitnessText,
    operationId:opId,legId:leg,speedMps:speed,yawRateRadS:yawRate,stamp,stampBasis,activeHolder:holder||null,
    stopWitness:verified?receipt:null};
}
window.describeTaskMotionState=describeTaskMotionState;
function syncTaskMotionReadout(){
  const box=el('task-motion-readout');
  if(!box || !taskRecord)return;
  const info=describeTaskMotionState(taskRecord, liveOk?displayed():null, motionMission);
  if(!info)return;
  renderMotionReadout(box,info);
}
function renderMotionReadout(box,info){
  box.dataset.motionStatus=info.motionStatus;
  box.replaceChildren(node('div','','任务派发 · '+info.dispatchText),
    node('div','','实时里程计 · '+info.liveOdometryText),node('div','','原操作回执 · '+info.operationWitnessText));
}
window.resumeTaskById=resumeTaskById;
function renderTask(task){
  if(motionTaskContext(taskRecord)!==motionTaskContext(task)){
    ++motionReadSequence;motionReadAt=0;
    // A pause can still be decelerating on the last observed leg. Its prior stop receipt must be read again.
    motionMission=task.state==='PAUSED' && motionMission?.task_id===task.id ? {...motionMission,stop_witness:null} : null;
  }
  taskRecord=task;el('task-panel').hidden=!!replay;
  svc('ui.interaction-center')?.observeTask(task,taskWritesEnabled());
  const steps=Array.isArray(task.steps)?task.steps:[];
  const stateTone=task.state==='SUCCEEDED'?' ok':task.state==='PAUSED'?' paused':['BLOCKED','RECOVERY_REQUIRED','FAILED'].includes(task.state)?' warn':'';
  const stateText=task.state==='PAUSED'?'已暂停 · PAUSED':task.state;
  const title=node('p','task-line'),id=node('code','',task.id),badge=node('span','badge'+stateTone,stateText);
  title.append(id,badge);
  if(section()==='monitor'){
    const sessLink=node('a','more','任务会话 →');
    sessLink.href='#sessions?'+new URLSearchParams({task:task.id});
    title.append(' ',sessLink);
  }
  const content=node('div','task-detail',[task.detail,task.provider?'规划来源 '+task.provider:''].filter(Boolean).join(' · '));
  const motionBox=node('div','task-detail');
  motionBox.id='task-motion-readout';
  const motionInfo=describeTaskMotionState(task, liveOk?displayed():null, motionMission);
  if(motionInfo)renderMotionReadout(motionBox,motionInfo);
  let targetSummary=null;
  const navStep=[...steps].reverse().find(st=>st && typeof st==='object' && ['navigate_survey_place','preview_survey_route'].includes(st.tool));
  const dest=navStep?.evidence?.destination;
  const binding=task.entity_binding;
  if(binding || dest){
    const parts=[];
    if(binding)parts.push('点选实体 '+binding.label+' ['+binding.entity_id+'] · 地图 '+binding.map_id+' @ '+binding.map_revision.slice(0,10));
    if(dest?.entity_id || dest?.name)parts.push('解析目标 '+(dest.name||'')+(dest.entity_id?' ['+dest.entity_id+']':'')+(dest.zone_label?' ('+dest.zone_label+')':''));
    if(navStep?.tool==='preview_survey_route' && navStep.evidence?.motion_dispatched===false){
      const e=navStep.evidence, path=e.planned_path;
      if(Number.isFinite(e.planned_length_m))parts.push('试算路程 '+fmt(e.planned_length_m,2)+' m');
      if(Array.isArray(path) && path.length){
        const point=p=>Array.isArray(p) && p.length>=2 && p.slice(0,2).every(Number.isFinite)?'('+fmt(p[0])+', '+fmt(p[1])+')':null;
        const start=point(path[0]), end=point(path.at(-1));
        if(start && end)parts.push('路线 '+start+' → '+end+' m（'+(e.map_ref?.frame||'地图')+'，'+path.length+' 个路径点）');
      }
      if(Number.isFinite(e.estimated_travel_time_s))parts.push('预计行驶 '+fmt(e.estimated_travel_time_s,1)+' s');
      else if(e.travel_time_reason==='no_verified_route_speed')parts.push('缺少已核验行驶速度，耗时未知');
    }
    if(Array.isArray(navStep?.evidence?.observed_xy))parts.push('实停 ('+fmt(navStep.evidence.observed_xy[0],2)+', '+fmt(navStep.evidence.observed_xy[1],2)+') m');
    if(navStep?.evidence?.map_ref?.revision)parts.push('地图 '+String(navStep.evidence.map_ref.revision).slice(0,10));
    if(parts.length)targetSummary=node('p','task-detail',parts.join(' · '));
  }
  const list=node('ol','task-steps');
  for(const step of steps){
    const row=node('li','',typeof step==='string'?step:[step.capability||step.tool,step.status||step.state,step.detail].filter(Boolean).join(' · '));
    if(step?.feedback?.rationale)row.append(node('p','task-detail',step.feedback.rationale));
    if(step?.tool==='status' && step.status_frame==='WGS84' && step.evidence?.frame==='WGS84' &&
        Number.isFinite(step.evidence.longitude) && Number.isFinite(step.evidence.latitude)){
      const e=step.evidence;
      row.append(node('p','task-detail','WGS84 · 经度 '+fmt(e.longitude,7)+'° · 纬度 '+fmt(e.latitude,7)+'° · '+e.source));
    }else if(step?.tool==='status' && step.status_frame!=='WGS84' && step.evidence?.source && Number.isFinite(step.evidence.x) && Number.isFinite(step.evidence.y)){
      const e=step.evidence;
      row.append(node('p','task-detail',
        (e.frame||'未知坐标系')+' · 位置 ('+fmt(e.x)+', '+fmt(e.y)+') m · 朝向 '+fmt(e.yaw*180/Math.PI,1)+'° · 速度 '+fmt(e.speed,3)+' m/s'));
    }
    if(typeof step==='object' && (step.args||step.evidence)){const more=node('details');more.append(node('summary','','参数与证据'),node('pre','',JSON.stringify({args:step.args,evidence:step.evidence,operation_id:step.operation_id},null,2)));row.append(more);}
    list.append(row);
  }
  const children=[title,node('p','',task.text||''),content,motionBox];
  if(targetSummary)children.push(targetSummary);
  children.push(list);
  el('task-status').replaceChildren(...children);
  syncMonitorTaskBanner();
  const canPause=Boolean(task.can_pause || ['PLANNING','RUNNING','WAITING','BLOCKED','RECOVERY_REQUIRED'].includes(task.state));
  const canResume=Boolean(task.can_resume || task.state==='PAUSED');
  if(live?.task_proxy_mode!=='observe' && (task.can_retry || canPause || canResume)){
    const row=node('div','task-action-row');
    if(canResume){
      const resumeBtn=node('button','primary btn-resume','恢复任务');
      resumeBtn.type='button';
      resumeBtn.hidden=!taskWritesEnabled();
      resumeBtn.onclick=async()=>{
        if(!taskWritesEnabled() || taskRecord?.id!==task.id)return;
        resumeBtn.disabled=true;
        try{await resumeTaskById(task.id);}
        catch(err){resumeBtn.disabled=false;setNotice('恢复未确认 · '+err.message);}
      };
      row.append(resumeBtn);
    }
    if(canPause){
      const pauseBtn=node('button','btn-pause','暂停任务');
      pauseBtn.type='button';
      pauseBtn.hidden=!taskWritesEnabled();
      pauseBtn.onclick=async()=>{
        if(!taskWritesEnabled() || taskRecord?.id!==task.id)return;
        pauseBtn.disabled=true;
        try{await pauseTaskById(task.id);}
        catch(err){pauseBtn.disabled=false;setNotice('暂停未确认 · '+err.message);}
      };
      row.append(pauseBtn);
    }
    if(task.can_retry){
      const retry=node('button','','故障已处理，续办原步骤');
      retry.type='button';
      retry.hidden=!taskWritesEnabled();
      retry.onclick=async()=>{
        if(!taskWritesEnabled() || taskRecord?.id!==task.id)return;
        retry.disabled=true;
        try{
          const updated=await api('/agent/retry',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({id:task.id})});
          if(!taskRecord || taskRecord.id===task.id)renderTask(updated);
        }catch(err){retry.disabled=false;setNotice('续办未确认 · '+err.message);}
      };
      row.append(retry);
    }
    el('task-status').append(row);
  }
}
let cachedCapabilities=null;
let capabilitiesReadAt=0,capabilitiesAttemptAt=0,capabilitiesLoading=false;
async function capabilities(){
  if(capabilitiesLoading)return;
  capabilitiesLoading=true;capabilitiesAttemptAt=Date.now();
  try{const r=await api('/agent/capabilities');
    cachedCapabilities=Array.isArray(r.capabilities)?r.capabilities:null;
    capabilitiesReadAt=Date.now();
    el('cap-list').textContent='可用能力　'+(r.capabilities||[]).map(x=>x.id).join(' · ');
    if(monitorTaskBannerId && taskRecord)syncMonitorTaskBanner();
  }catch(e){cachedCapabilities=null;capabilitiesReadAt=0;el('cap-list').textContent='能力目录暂不可用 · '+e.message;}
  finally{capabilitiesLoading=false;}
}
el('open-task').onclick=()=>{if(!taskWritesEnabled() || el('task-modal').open)return;el('task-modal').showModal();syncTaskDialog();el('task-text').focus();capabilities();};
el('close-task').onclick=()=>el('task-modal').close();
el('monitor-task-jump')?.addEventListener('click',()=>el('task-panel')?.scrollIntoView?.({behavior:'smooth',block:'nearest'}));
el('monitor-task-dismiss')?.addEventListener('click',()=>{monitorTaskBannerId=null;syncMonitorTaskBanner();});
// The cockpit ground probe opens this dialog directly, so sync on open instead of waiting for the next poll.
el('task-modal').addEventListener('toggle',()=>syncTaskDialog());
const calibrationDraft='请帮我标定当前传感器';
el('calibration-draft').onclick=()=>{
  if(!taskWritesEnabled())return;
  el('task-text').value=calibrationDraft;
  el('open-task').click();
};
el('clock-draft').onclick=()=>{
  if(!taskWritesEnabled())return;
  el('task-text').value='请帮我标定当前雷达和相机的软件时间偏移';
  el('open-task').click();
};

let calibrationNextRead=0, calibrationReading=false;
async function refreshCalibration(force=false){
  if(calibrationReading || (!force && Date.now()<calibrationNextRead))return;
  calibrationReading=true;
  const labels={NEEDS_CALIBRATION:'传感器尚待标定', CALIBRATING:'正在标定',
    VERIFIED:'已验证标定结果', RECOVERY_REQUIRED:'标定需要复核', PAUSED_FOR_OPERATOR:'标定正在等待现场配合'};
  let title, message, canStart=false;
  try{
    const status=await api('/api/calibration-status');
    if (replay || !liveOk || !live?.calibration_status_available) return;
    stationTaskId=status.task_id || '';
    const selected = calibrationRouteParams().get('task') || status.task_id || svc('ui.sessions')?.selectedTaskId();
    let motion = null, resultRows=[], corridor=null, observedFactsTask = null;
    if (selected && status.method) {
      try {
        const facts=await api('/api/task-context?'+new URLSearchParams({task_id:selected,limit:'0'}),
                              {signal:AbortSignal.timeout(1600)});
        const corridorReader=svc('ui.calibration-corridor');
        if (facts.task?.id===selected && selected===(calibrationRouteParams().get('task') || status.task_id || svc('ui.sessions')?.selectedTaskId())) {
          observedFactsTask = facts.task;
          svc('ui.sessions')?.observeTask(facts.task);
          svc('ui.interaction-center')?.observeTask(facts.task, taskWritesEnabled());
          motion=svc('ui.calibration-motion')?.(facts.task,status,live?.sources?.odom)||null;
          resultRows=svc('ui.calibration-results')?.(facts.task,status)||[];
          if (typeof corridorReader === 'function') {
            corridor=corridorReader(facts.task,status,live);
          }
        }
      } catch { /* Station observations remain accessible independently of the task ledger. */ }
    }
    const effectiveStatus = (observedFactsTask && observedFactsTask.id === status.task_id && observedFactsTask.state === 'PAUSED')
      ? {...status, user_paused: true}
      : status;
    if (!corridor && typeof svc('ui.calibration-corridor') === 'function') {
      corridor=svc('ui.calibration-corridor')(null,effectiveStatus,live);
    }
    if (replay || !liveOk || !live?.calibration_status_available) return;
    const completed=observedFactsTask?.id===status.task_id && ['SUCCEEDED','FAILED','CANCELED','REJECTED'].includes(observedFactsTask?.state);
    const activelyRunningCal = !completed && Boolean(
      effectiveStatus.state === 'CALIBRATING' || motion?.active ||
      (effectiveStatus.state === 'PAUSED_FOR_OPERATOR' && !effectiveStatus.user_paused &&
       observedFactsTask && ['PLANNING','RUNNING','WAITING','BLOCKED'].includes(observedFactsTask.state))
    );
    activeCalibrationTaskId = activelyRunningCal ? String(motion?.active ? motion.id : effectiveStatus.task_id || '') : '';
    syncCalibrationEntryLinks();
    if(activeCalibrationTaskId)observeCalibrationTask(activeCalibrationTaskId);
    else if(status.task_id===el('calibration-open-notice').dataset.task && (completed || status.state==='VERIFIED'))
      el('calibration-open-notice').hidden=true;
    title=effectiveStatus.user_paused ? '标定任务已暂停' : (motion ? (motion.active ? 'Agent 自主标定' : '自主标定任务结果') : labels[effectiveStatus.state]);
    svc('ui.calibration-guide')?.render(effectiveStatus, taskWritesEnabled(), live, motion, resultRows, corridor);
    openRequestedBoardForm();
    svc('ui.cockpit')?.setCalibrationCorridor?.(corridor);
    svc('ui.map')?.setCalibrationCorridor?.(corridor);
    if(section()!=='calibration' || el('calibration-panel').hidden)return;
    message=effectiveStatus.user_paused ? (effectiveStatus.message || '标定任务已手动暂停，进度已保存。') : (motion ? motion.id : effectiveStatus.message);
    if((!motion || motion.same) && effectiveStatus.samples>0)message+=' 已保存 '+effectiveStatus.samples+' 组板姿。';
    const clockText=el('calibration-clock'), clockButton=el('clock-draft');
    if(status.method?.clock_supported === false){
      clockText.textContent='本方法标定相机与各雷达的空间外参。时间偏移和 IMU 外参需要单独标定。';
      clockButton.hidden=true;
    }else try{
      const clock=await api('/api/calibration-clock');
      const rows=Object.entries(clock.sources||{}).map(([id,s])=>
        id+' '+(s.offset_ns/1e6).toFixed(1)+' ms（估计不确定度 '+(s.uncertainty_ns/1e6).toFixed(1)+' ms）');
      clockText.textContent=clock.state==='VERIFIED'&&rows.length
        ?'时间标定已验证，仅适用于本次采样窗口。'+rows.join(' · ')
        :'时间标定待验证。'+(clock.message||clock.reason||'');
      clockButton.hidden=status.state!=='VERIFIED'||!taskWritesEnabled();
    }catch(_){
      clockText.textContent='当前无法读取时间标定状态。';
      clockButton.hidden=true;
    }
    canStart=['NEEDS_CALIBRATION','VERIFIED'].includes(status.state) && !status.active_operation && !motion?.active;
    if (canStart && taskWritesEnabled()) {
      let enabled=false;
      try {
        const query=new URLSearchParams({goal_tool:'verify_sensor_extrinsics',text:calibrationDraft});
        const catalog=await api('/agent/capabilities?'+query,{signal:AbortSignal.timeout(1600)});
        enabled=catalog.goal_motion?.goal_tool==='verify_sensor_extrinsics' && catalog.goal_motion.tools?.length>0;
      } catch { /* The neutral calibration draft is available even when the directory is offline. */ }
      el('calibration-draft').textContent=enabled ? '填写自主换位标定任务' : '填写标定任务';
    }
  }catch(error){
    svc('ui.calibration-guide')?.offline();
    svc('ui.cockpit')?.setCalibrationCorridor?.(null);
    svc('ui.map')?.setCalibrationCorridor?.(null);
    title='标定状态未知';
    message=error.message;
    el('clock-draft').hidden=true;
    el('calibration-clock').textContent='';
  }finally{
    calibrationReading=false;
    calibrationNextRead=Date.now()+1500;
  }
  if(el('calibration-title').textContent!==title)el('calibration-title').textContent=title;
  if(el('calibration-message').textContent!==message)el('calibration-message').textContent=message;
  el('calibration-draft').hidden=!canStart || !taskWritesEnabled();
}
const pendingKey='edge-pending-task';
let reconcileRead=null, recoveredDraft=null;
function pendingTask(){
  try{
    const row=JSON.parse(localStorage.getItem(pendingKey));
    return typeof row?.id==='string' && typeof row?.text==='string'?row:null;
  }catch{return null;}
}
function clearPending(id){
  if(pendingTask()?.id===id)localStorage.removeItem(pendingKey);
}
function clearSelectedEntity(){
  const data=el('task-text').dataset;
  for(const key of ['entityId','entityLabel','mapId','mapRevision','boundText'])delete data[key];
}
function restoreDraft(row){
  const field=el('task-text');
  if(field.value && field.value!==row.text)return;
  field.value=row.text;
  const bound=row.entity_binding;
  if(bound)Object.assign(field.dataset,{entityId:bound.entity_id,entityLabel:bound.label,mapId:bound.map_id,mapRevision:bound.map_revision,boundText:row.text});
}
function sameCommand(row,text,binding){
  return row?.text===text && ['entity_id','label','map_id','map_revision'].every(key=>
    (row.entity_binding?.[key]??null)===(binding?.[key]??null));
}
el('task-text').addEventListener('input',clearSelectedEntity);
el('task-example').onclick=()=>{el('task-text').value='依次巡检 (0.8,0) 和 (0.8,0.7)，然后报告状态';clearSelectedEntity();el('task-text').focus();};
el('task-form').onsubmit=async e=>{
  e.preventDefault();if(submitBusy)return;const text=el('task-text').value.trim();if(!text)return;
  if(!taskWritesEnabled()){const reason=taskWriteBlockReason();el('task-feedback').textContent=reason;el('task-feedback').dataset.tone='warn';taskDialogBlockNote=reason;return;}
  const data=el('task-text').dataset;
  if(data.boundText && text!==data.boundText)clearSelectedEntity();
  const binding=data.entityId?{entity_id:data.entityId,label:data.entityLabel,map_id:data.mapId,map_revision:data.mapRevision}:null;
  if(binding && !Object.values(binding).every(v=>typeof v==='string' && v.trim())){
    el('task-feedback').textContent='点选缺少实体或地图修订，请在已发布地图重新选择。';return;
  }
  submitBusy=true;el('task-submit').disabled=true;
  let calPopup=null;
  try{
    const pending=pendingTask();
    if(pending){
      const result=await reconcilePendingTask();
      if(result==='accepted'){
        el('task-feedback').textContent='原任务已受理 '+pending.id;return;
      }
      if(result!=='missing' || pendingTask()?.id!==pending.id || pending.text!==text ||
         (binding && !sameCommand(pending,text,binding))){
        el('task-feedback').textContent='请先核对上次提交的任务 '+pending.id+'，已保留原任务 ID。';return;
      }
      taskDraft={id:pending.id,text:pending.text,...(pending.entity_binding?{entity_binding:pending.entity_binding}:{})};
    }
    if(recoveredDraft?.text===text && (!binding || sameCommand(recoveredDraft,text,binding))){
      el('task-feedback').textContent='原任务已受理 '+recoveredDraft.id;
      recoveredDraft=null;return;
    }
    if(!pending && !sameCommand(taskDraft,text,binding))taskDraft={text,id:taskId(),...(binding?{entity_binding:binding}:{})};
    localStorage.setItem(pendingKey,JSON.stringify({...taskDraft,savedAt:Date.now()}));
    const hil=svc('ui.interaction-center');
    const calTask=hil?.isCalibrationTask({text})||false;
    pendingCalibrationTaskId=taskDraft.id;
    // Reserve an empty tab during the gesture. Bind the workbench only after the Agent accepts the task.
    const reserve=calTask && section()!=='calibration' && !calibrationPageResult(taskDraft.id);
    calPopup=reserve ? openCalibrationWindow('about:blank',taskDraft.id) : null;
    el('task-feedback').textContent='正在提交…';
    const r=await api('/agent/tasks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(taskDraft)});
    if(section()==='monitor')monitorTaskBannerId=r.id;
    renderTask(r);
    localStorage.setItem('edge-last-task',r.id);clearPending(r.id);
    el('task-modal').close();
    svc('ui.cockpit')?.closeSensorPopover?.('ground_probe',false);
    el('task-text').value='';clearSelectedEntity();el('task-feedback').textContent='';taskDraft=null;recoveredDraft=null;
    const detectedCal=(!['FAILED','REJECTED','CANCELED','SUCCEEDED'].includes(r.state) &&
      (calTask || hil?.isCalibrationTask(r)));
    if(detectedCal){
      activeCalibrationTaskId=r.id;
      syncCalibrationEntryLinks();
      if(calPopup && !calPopup.closed){
        calPopup.location.replace(calibrationPageUrl(r.id));
        calibrationPageResult(r.id,'opened');
      }else if(section()==='calibration'){
        location.hash=calibrationPageUrl(r.id).split('#')[1];
        calibrationPageResult(r.id,'opened');
      }else if(reserve){
        // A closed tab is an operator decision. A blocked popup gets a persistent link.
        calibrationPageResult(r.id,calPopup?'opened':'blocked');
        if(!calPopup)showCalibrationNewPageBanner(r.id);
      }else if(!calibrationPageResult(r.id)){
        window.openCalibrationPage(r.id);
      }
      if(section()==='sessions')location.hash='sessions?'+new URLSearchParams({task:r.id});
      refreshCalibration(true);
    }else{
      if(calPopup && !calPopup.closed){try{calPopup.close();}catch{/* ignore */}}
      if(section()==='calibration')refreshCalibration(true);
      else if(section()!=='monitor')location.hash='sessions?'+new URLSearchParams({task:r.id});
    }
  }catch(err){
    if(calPopup && !calPopup.closed){try{calPopup.close();}catch{/* ignore */}}
    if([400,413,422].includes(err.status) && taskDraft)clearPending(taskDraft.id);
    el('task-feedback').textContent='下发未确认 · '+err.message+(pendingTask()?'。待核对任务 ID '+pendingTask().id:'');
  }
  finally{pendingCalibrationTaskId='';submitBusy=false;el('task-submit').disabled=false;}
};
let refreshingTask=false;
async function refreshTask(id,silent=false){
  if(!id||refreshingTask)return;refreshingTask=true;
  const previous=taskRecord;
  try{const r=await readTask(id);if(taskRecord===previous)renderTask(r);}
  catch(e){if(!silent)setNotice('无法查询任务 · '+e.message);}finally{refreshingTask=false;}
}
el('refresh-task').onclick=()=>refreshTask(taskRecord?.id);
el('trace-task').onclick=()=>{if(!taskRecord)return;clearFilterInputs();el('task-filter').value=taskRecord.id;pageBefore=null;applyFilter();location.hash='events';};
function moduleStatus(){
  const host=window.edgePlugins;
  if(!host)return null;
  const status=host.status();
  return {mounted:status.plugins.length,declared:status.declared??status.plugins.length,plugins:status.plugins,services:status.services,errors:status.errors};
}
function renderModuleChip(){
  const btn=el('module-status-btn');if(!btn)return;
  const info=moduleStatus();
  if(!info){btn.hidden=true;return;}
  btn.hidden=false;
  const text='模块 '+info.mounted+'/'+info.declared+(info.errors.length?' · '+info.errors.length+' 错误':'');
  if(btn.textContent!==text)btn.textContent=text;
  btn.dataset.tone=info.errors.length?'warn':'ok';
}
function moduleTable(head,rows){
  const table=node('table','module-table'),thead=node('thead'),headRow=node('tr'),tbody=node('tbody');
  for(const cell of head)headRow.append(node('th','',cell));
  thead.append(headRow);
  for(const row of rows){const line=node('tr');for(const cell of row)line.append(node('td','',String(cell)));tbody.append(line);}
  table.append(thead,tbody);
  return table;
}
function renderModuleDialog(){
  const info=moduleStatus();
  if(!info){el('module-dialog-summary').textContent='页面插件宿主未加载。';return;}
  el('module-dialog-summary').textContent='已挂载 '+info.mounted+' / 清单声明 '+info.declared+' 个插件，'+info.services.length+' 个服务，'+info.errors.length+' 条宿主错误。';
  el('module-dialog-plugins').replaceChildren(moduleTable(['id','类型','版本','状态','来源'],info.plugins.map(p=>[p.id,p.kind,p.version,p.state,p.source])));
  el('module-dialog-services').replaceChildren(moduleTable(['服务','提供方','版本'],info.services.map(x=>[x.name,x.pluginId,x.version])));
  el('module-dialog-errors').replaceChildren(info.errors.length?moduleTable(['错误码','消息'],info.errors.map(e=>[e.code,e.message])):node('p','module-empty','没有宿主错误'));
}
function openModuleDialog(){
  const dialog=el('module-dialog');if(!dialog)return;
  renderModuleDialog();
  if(!dialog.open)dialog.showModal();
}
el('module-status-btn').onclick=openModuleDialog;
el('module-dialog-close').onclick=()=>el('module-dialog').close();
window.addEventListener('keydown',event=>{
  if(event.defaultPrevented||event.ctrlKey||event.metaKey||event.altKey)return;
  const target=event.target;
  if(target&&(target.tagName==='INPUT'||target.tagName==='TEXTAREA'||target.tagName==='SELECT'||target.isContentEditable))return;
  const dialog=el('module-dialog');
  if(dialog&&dialog.open){if(event.key==='m')dialog.close();return;}
  const tabs={'1':'sessions','2':'monitor','3':'review','4':'events'};
  if(tabs[event.key]){location.hash=tabs[event.key];return;}
  if(event.key==='t'){const theme=window.edgeTheme;if(theme)theme.set(theme.get()==='dark'?'light':'dark');return;}
  if(event.key==='m')openModuleDialog();
});
const initialStateRead=modulesReady.then(()=>poll());
initialStateRead.then(async()=>{
  if(live?.environment!=='simulation')return;
  try{const views=await api('/api/campus-mission/views');el('nav-campus').hidden=!views.campus_2d;}
  catch{/* This deployment can serve the console without a campus map. */}
});
const draft = new URLSearchParams(location.search).get('task_draft')?.trim();
if(draft && draft.length<=2048)initialStateRead.then(()=>{
  if(!taskWritesEnabled())return;
  el('task-text').value=draft;
  el('open-task').click();
});
async function reconcilePendingTask(){
  if(reconcileRead)return reconcileRead;
  const pending=pendingTask();
  if(!pending || !taskWritesEnabled())return 'unknown';
  const {id,text,entity_binding}=pending;
  taskDraft={id,text,...(entity_binding?{entity_binding}:{})};
  restoreDraft(taskDraft);
  reconcileRead=(async()=>{
    try{
      const found=await api('/agent/tasks?'+new URLSearchParams({id}));
      if(found?.id!==id || !sameCommand(found,text,entity_binding)){
        setNotice('原任务的命令或地图绑定不匹配，待核对 '+id);
        return 'unknown';
      }
      localStorage.setItem('edge-last-task',id);
      clearPending(id);
      recoveredDraft=taskDraft;
      taskDraft=null;
      if(section()==='monitor')monitorTaskBannerId=id;
      renderTask(found);
      if(el('task-text').value===text){
        el('task-text').value='';clearSelectedEntity();
        if(el('task-modal').open)el('task-modal').close();
      }
      setNotice('已找回原任务 '+id);
      return 'accepted';
    }catch(err){
      const missing=err.status===404;
      setNotice((missing?'后端尚无该任务，可沿用原 ID 重试 ':'提交状态未知，正在按原 ID 对账 ')+id);
      return missing?'missing':'unknown';
    }
  })();
  try{return await reconcileRead;}finally{reconcileRead=null;}
}
modulesReady.then(()=>{renderModuleChip();route();if(!pendingTask())refreshTask(localStorage.getItem('edge-last-task'),true);});
function expireStaleLiveReadouts(){
  if(replay || !liveOk || !live)return;
  syncTaskMotionReadout();
  if(!liveTelemetryFresh(live)){
    if(!liveExpiredApplied){
      liveExpiredApplied=true;
      const openBtn=el('open-task');
      if(openBtn)openBtn.disabled=!taskWritesEnabled();
      syncTaskDialog();
      syncMonitorTaskBanner();
    }
  }
}
window.expireStaleLiveReadouts=expireStaleLiveReadouts;
let pollTick=0;
setInterval(()=>{
  if(document.hidden||!modulesMounted)return;
  pollTick=(pollTick+1)%3;
  poll();
  expireStaleLiveReadouts();
},360);
setInterval(()=>{
  if(!document.hidden && modulesMounted)expireStaleLiveReadouts();
},250);
function refreshTrackedTask(){
  if(!modulesMounted || document.hidden || replay)return;
  if(taskWritesEnabled() && !submitBusy && pendingTask())void reconcilePendingTask();
  if(taskRecord && section()==='monitor' && live?.exploration_mission_available!==false)void refreshMotionWitness();
  if(taskRecord && !['SUCCEEDED','CANCELED','FAILED','REJECTED'].includes(taskRecord.state))return refreshTask(taskRecord.id,true);
}
setInterval(refreshTrackedTask,1200);
