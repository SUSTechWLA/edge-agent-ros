// All views are derived from the same recorded 100 ms sample. No remote player or control service.
import {selectMode,correspondingFrame} from './timeline.js';
const $=id=>document.getElementById(id);
const el=key=>$('rgb'+key);
const asFrame=t=>Math.round(t*10);
const clock=n=>[Math.floor(n/600),Math.floor(n/10)%60].map(v=>('0'+v).slice(-2)).join(':');
const chapterNames={plan:'模型拆解',detour:'发现封路',touch:'撤回重抓',resume:'断点续办',skill:'保存流程',reuse:'免模型复查',report:'交付报告'};
const tools={navigate:'导航',dock_check:'核对停稳',pick_place:'取放工件',verify_delivery:'拍照复核'};
const motion={reach:'接近',grasp:'闭爪',lift:'抬升',align:'对齐',lower:'下降',release:'松爪',retreat:'撤回'};
const shape={standard:'标准件',slim:'细件',cylinder:'圆柱件'};
const label={pick:'抓前',retry:'重拍',verify:'验收',revisit:'复查'};
const TAU=Math.PI*2;

const optics=JSON.parse(__FRUSTUM_EXPORT__);
// Use the same north station origin and 40 cm cell centers as the LAS crop.
const toGrid=(x,y)=>[x/.4+67,y/.4+43];
function footprint([x,y,z,dx,dy,dz,...xy]){
  return {
    camera:[x,y,z],forward:[dx,dy,dz],center:[x-z*dx/dz,y-z*dy/dz],
    corners:[0,2,4,6].map(k=>xy.slice(k,k+2))
  };
}

function raster(bytes,bounds){
  const c=document.createElement('canvas'),ctx=c.getContext('2d');
  const [x0,y0,x1,y1]=bounds;
  const resolution=Math.min(16,1900/Math.max(x1-x0,y1-y0));
  c.width=Math.round((x1-x0)*resolution);c.height=Math.round((y1-y0)*resolution);
  const image=ctx.createImageData(c.width,c.height);
  const v=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  for(let i=0;i<bytes.length;i+=9){
    const x=Math.floor((67+v.getInt16(i,true)/40-x0)*resolution);
    const y=Math.floor((y1-43-v.getInt16(i+2,true)/40)*resolution);
    if(x<0||y<0||x>=c.width||y>=c.height)continue;
    const p=(y*c.width+x)*4;
    image.data.set(bytes.subarray(i+6,i+9),p);image.data[p+3]=240;
    if(resolution<4&&x+1<c.width&&y+1<c.height){
      for(const offset of [4,4*c.width,4*c.width+4])image.data.copyWithin(p+offset,p,p+4);
    }
  }
  ctx.putImageData(image,0,0);
  return c;
}

const localBounds=[-.5,-.5,117.5,73.5];
function overhead({n,samples,full,plan,stations,rays,blocked,sight,overview},map){
  const canvas=$('flatScene'),ctx=canvas.getContext('2d');
  const w=canvas.width=canvas.clientWidth*2,h=canvas.height=canvas.clientHeight*2;
  const [x,y]=samples[n];
  const [a,b,c,d]=overview?.bounds||localBounds;
  const scale=full ? .84*Math.min(w/(c-a),h/(d-b)):Math.min(w/28,h/21);
  const X=v=>w/2+(v-(full?(a+c)/2:x))*scale,Y=v=>h/2-(v-(full?(b+d)/2:y))*scale;
  ctx.fillStyle='#09212a';ctx.fillRect(0,0,w,h);
  if(map)ctx.drawImage(map,X(a),Y(d),(c-a)*scale,(d-b)*scale);
  function path(arr,color,width,dashed=false,fill=null){
    ctx.strokeStyle=color;ctx.lineWidth=width;
    ctx.setLineDash(dashed?[10,10]:[]);
    ctx.beginPath();for(const [a,b] of arr)ctx.lineTo(X(a),Y(b));
    if(fill){ctx.closePath();ctx.fillStyle=fill;ctx.fill()}
    ctx.stroke();
  }
  if(!full){
    for(const [k,r] of rays.entries())if(r!==null){
      const a=TAU*k/72;
      path([[x,y],[x+Math.cos(a)*r/.4,y+Math.sin(a)*r/.4]],'#88d7ffa8',2);
    }
    path(sight.corners.map(pt=>toGrid(...pt)),'#ffcf68',3,false,'#ffd05333');
    path([toGrid(...sight.camera),toGrid(...sight.center)],'#ffcf68',4);
  }
  path(samples.slice(0,n+1),'#50f6dc',5);path(plan,'#fff',4,true);
  ctx.font='bold 24px sans-serif';
  function marker([a,b],color,name,r){
    ctx.beginPath();ctx.fillStyle=color;ctx.arc(X(a),Y(b),r,0,TAU);ctx.fill();
    ctx.fillText(name,X(a)+15,Y(b)-15);
  }
  if(overview){
    const [left,bottom,right,top]=localBounds;
    path([[left,bottom],[right,bottom],[right,top],[left,top]],'#ffcf68',3,false,'#ffd05322');
    marker([right,top],'#ffcf68','任务区',3);
  }else{
    for(const site of stations)marker(site.xy,'white',site.name,6);
    if(blocked)marker(blocked,'#ff9359','封路',9);
  }
  marker([x,y],'#60ffe0','',overview?7:13);
}

let surveyRequest,overviewRequest;
function asset(src,key){
  return new Promise((resolve,reject)=>{
    const script=document.createElement('script');
    script.src=src;
    script.onload=()=>{try{
      const survey=globalThis[key];
      const bytes=Uint8Array.from(atob(survey.base64),ch=>ch.charCodeAt(0));
      if(bytes.length!==9*survey.meta.count)throw Error('point count');
      survey.base64=null;
      resolve({survey,bytes});
    }catch(e){reject(e)}};
    script.onerror=()=>reject(Error('LAS asset'));
    document.head.append(script);
  });
}
function loadSurvey(){
  return surveyRequest??=asset('field.js?v=126','Survey');
}
function loadOverview(){
  return overviewRequest??=asset('overview.js','SurveyOverview').then(({survey,bytes})=>{
    const [min,max]=survey.meta.bounds_cm;
    return {meta:survey.meta,bytes,bounds:[...toGrid(min[0]/100,min[1]/100),...toGrid(max[0]/100,max[1]/100)]};
  });
}

export function perception(clear){
  const root=$('perception'),canvas=el('Scene'),flat=$('flatScene');
  const raw=el('Data').textContent;
  const d=JSON.parse(raw),{samples,perception,events,legs,stations,calls,proposal}=d;
  const last=samples.length-1,detour=asFrame(events.find(e=>e.id==='detour').t);
  const first=asFrame(d.second_start),navigations=calls.filter(c=>c.tool==='navigate');
  const seek=el('Seek'),play=el('Play'),lens=root.querySelector('.rgb-lens');
  const chapters=Object.keys(chapterNames).map(id=>events.find(e=>e.id===id));
  const chapterButtons=chapters.map(e=>{
    const b=document.createElement('button');
    b.dataset.step=e.id;
    const stamp=document.createElement('span');stamp.textContent=clock(asFrame(e.t));
    b.append(stamp,chapterNames[e.id]);b.onclick=()=>jumpTo(e);
    return b;
  });
  el('Chapters').replaceChildren(...chapterButtons);
  seek.max=last;el('Duration').textContent=clock(last);
  const lengths=[0];
  for(let i=1;i<=last;i++){
    lengths.push(lengths[i-1]+.4*Math.hypot(samples[i][0]-samples[i-1][0],samples[i][1]-samples[i-1][1]));
  }
  let cursor=0,idx=0,video=null,playing=false,failed=false,pending=false,raf=0,timer=0,full=false;
  let renderer=null,backdrop=null,token=0,lastTick,position,wide=false,overview=null,mapToken=0;
  const link=suffix=>{try{history.replaceState(null,'','#perception'+suffix)}catch{}};
  function route(n){
    const i=navigations.findIndex(c=>n>=asFrame(c.start)&&n<asFrame(c.end));
    if(i===-1)return [];
    const leg=legs[i],row=samples[n],after=leg.replan_at!=null&&n>=detour;
    const pts=after?leg.actual.slice(leg.replan_at):leg.initial;
    let best=0;
    const dist=p=>Math.hypot(row[0]-p[0],row[1]-p[1]);
    for(let j=1;j<pts.length;j++)if(dist(pts[j])<dist(pts[best]))best=j;
    return [row,...pts.slice(best+(dist(pts[best])<.1?1:0))];
  }
  const localTimes=calls.filter(c=>c.tool==='pick_place'||c.tool==='verify_delivery');
  function paint(){
    if(root.hidden)return;
    const [rays,joints,items]=perception[cursor];
    const t=cursor/10;
    const distance=Math.min(...localTimes.map(c=>Math.max(0,c.start-t,t-c.end)));
    const zoom=Math.max(0,1-distance/1.4);
    const close=zoom*zoom*(3-2*zoom);
    const frame={n:cursor,samples,rays,joints,items,full,stations,plan:route(cursor),blocked:cursor>=detour?d.blocked:null,
      sight:footprint(optics.samples[cursor]),close,overview:wide?overview:null};
    if(renderer){
      try{renderer.draw(frame);return}catch{fallback()}
    }
    if(wide)overview.raster??=raster(overview.bytes,overview.bounds);
    overhead(frame,wide?overview.raster:backdrop);
  }
  function mapLabels(){
    const loaded=wide||renderer||backdrop;
    // The overall survey and the detailed mission area are different crops.
    // Never label either extent with distance travelled by the robot.
    el('Frame').hidden=full;
    if(full){
      const [x0,y0,x1,y1]=wide?overview.bounds:localBounds;
      const span=cells=>(cells*.4).toFixed(wide?0:1);
      el('Source').textContent=(wide?'全场':'任务区')+' · '+span(x1-x0)+' × '+span(y1-y0)+' m';
    }else el('Source').textContent=loaded?'实采 LAS · '+(renderer?'RGB':'俯视'):'仿真测距 · 俯视';
    el('Follow').setAttribute('aria-pressed',!full);
    el('Full').setAttribute('aria-pressed',full&&!wide);
    el('Wide').setAttribute('aria-pressed',wide);
    el('Reset').hidden=!renderer;
    el('Range').hidden=full;
    el('Foot').hidden=full&&!wide;
    el('Foot').textContent=wide?'任务区':'前视投影';
    el('Risk').hidden=wide;
  }
  function mapMode(mode){
    const status=el('MapStatus');
    const id=++mapToken;
    status.hidden=true;
    if(mode==='wide'&&!overview){
      status.textContent='正在读取全场点云';status.hidden=false;
      loadOverview().then(data=>{
        overview=data;
        if(!root.hidden&&id===mapToken)mapMode('wide');
      }).catch(()=>{
        overviewRequest=null;
        if(root.hidden||id!==mapToken)return;
        status.textContent='全场点云不可用 · 保留当前视图';status.hidden=false;
      });
      return;
    }
    wide=mode==='wide';full=mode!=='follow';
    mapLabels();paint();
  }
  function fallback(){
    renderer?.dispose();renderer=null;
    canvas.hidden=true;flat.hidden=false;
    mapLabels();
  }
  function survey(){
    const id=++token;
    fallback();paint();
    loadSurvey().then(async ({survey,bytes})=>{
      if(root.hidden||token!==id)return;
      const floor=new Image();
      floor.src=survey.terrain;
      try{await floor.decode()}catch{/* Point samples remain usable without a texture. */}
      if(root.hidden||token!==id)return;
      const terrain=floor.naturalWidth===2360&&floor.naturalHeight===1480?floor:null;
      const recover=()=>{
        if(token!==id)return;
        backdrop??=raster(bytes,localBounds);
        fallback();paint();
      };
      try{
        canvas.hidden=false;flat.hidden=true;
        renderer=survey.cloudView(canvas,bytes,survey.meta,recover,terrain);
        if(!renderer)return recover();
        mapLabels();
        paint();
      }catch{recover()}
    }).catch(()=>{if(id===token){fallback();paint()}});
  }
  function read(n){
    cursor=Math.max(0,Math.min(last,n));
    seek.value=cursor;
    el('URL').hidden=true;
    const t=cursor/10,row=samples[cursor],rays=perception[cursor][0];
    idx=events.findLastIndex(e=>e.t<=t);
    const event=events[idx],repeat=cursor>=first;
    const current=calls.find(c=>c.start<=t&&t<c.end);
    const done=calls.filter(c=>c.end<=t&&c.ok);
    const verified=d.inspections.filter(x=>x.t<=t&&x.ok);
    const seen=d.optical.findLast(o=>o.t<=t);
    const pts=rays.filter(r=>r!==null);
    const head=repeat?'02  /  两站复查':'01  /  四站交付';
    el('Phase').textContent=head+'   ·   '+String(idx+1).padStart(2,'0')+' / '+events.length+'   ·   事件 '+event.t.toFixed(1)+' s';
    el('Title').textContent=event.title;
    el('Title').dataset.status=event.status;
    el('Note').textContent=event.note;
    el('Context').textContent=event.id==='repair'||event.id==='touch'?'触碰后撤回、重拍、重试':'两张工单 · 同一时间轴';
    el('Job').textContent=repeat?'追加工单':'用户工单';
    el('Order').textContent=repeat?d.followup:proposal.order;
    el('Clock').textContent=clock(cursor)+'.'+cursor%10;
    el('Now').textContent='#'+cursor+'  /  '+t.toFixed(1)+' s';
    el('Frame').textContent='已走 '+lengths[cursor].toFixed(1)+' m';
    el('Risk').textContent=cursor>=detour?'已标出封路':'';
    el('Speed').textContent=row[2].toFixed(2);
    el('Near').textContent=pts.length?Math.min(...pts).toFixed(2):'—';
    el('Contact').textContent=['无','固定指','活动指','双指'][row[4]];
    const manipulating=current?.tool==='pick_place';
    el('Lift').textContent=manipulating?row[3].toFixed(1):'—';
    const stage=d.results.find(r=>r.start_ns<=t*1e9&&t*1e9<r.end_ns)?.effects.find(x=>x.ns>t*1e9)?.stage;
    el('Tool').textContent=current?stations[current.station].name+' · '+(motion[stage]||tools[current.tool]):
      repeat?'流程复用':t<6.5?'本地模型规划':event.id==='resume'?'恢复会话':'总结与复用';
    el('Station').textContent='已核验 '+verified.filter(x=>x.repeat===repeat).length+' / '+(repeat?2:4);
    const latest=verified.at(-1);
    let stamp='调用工具前先核对计划',finding='用户提出目标。模型从可用工具中选择执行顺序，系统逐项核对。';
    if(t>=3){stamp=proposal.model+' · '+Math.round(proposal.elapsed_ms)+' ms';finding='导航 → 停稳 → 抓放 → 复验。沿用首单模型提案。'}
    if(current?.tool==='navigate'||current?.tool==='dock_check'){
      stamp='本帧回波 '+pts.length+' / 72 · 量程 2.4 m';
      finding=event.id==='detour'?'原路线出现障碍，从受阻位置改道。':'前往'+stations[current.station].name+'，'+(repeat?'复查工件，跳过抓取。':'停稳后采集工位 RGB-D。');
    }else if(event.id==='touch'){
      stamp='接触触发 · '+(d.touch.ns/1e9).toFixed(3)+' s';finding='固定指瞬时触碰，已撤回。当前帧显示撤回后的接触状态。';
    }else if(seen&&current){
      stamp=label[seen.phase]+' RGB-D · '+seen.t.toFixed(1)+' s · '+(seen.t===t?'本帧':(t-seen.t).toFixed(1)+' s 前');
      finding=seen.station!==current.station?'移开机械臂，等待本站的新观测。':latest?.t===seen.t?
        '视觉复测偏差 '+latest.xy_mm.toFixed(2)+' mm，方向差 '+latest.angle_deg.toFixed(2)+'°。':
        shape[seen.shape]+'顶面 '+seen.points+' 个深度点，轮廓 '+seen.swath_mm.join(' × ')+' mm。';
    }else if(t>=d.first_end){
      stamp='已核验工具步骤 '+done.length+' · '+(repeat?'复查单':'首单');
      finding=repeat?'复查单调用模型 0 次，抓取 0 次。':'仅提取已验收的导航、停稳和拍照复查。';
    }else if(event.id==='resume'){stamp='进程恢复';finding='前两站的 14 段动作已入账，跳过已完成步骤。'}
    if(current?.tool==='pick_place' && seen?.station!==current.station)stamp='等待本站 RGB-D';
    el('Vision').textContent=stamp;el('Finding').textContent=finding;
    el('Prev').disabled=idx===0;el('Next').disabled=idx===events.length-1;
    chapterButtons.forEach((b,i)=>b.setAttribute('aria-pressed',i===Math.max(0,chapters.findLastIndex(e=>e.t<=t))));
    el('Decision').textContent=repeat?'地图、机器人、标定及工具版本一致。第二单复用受限流程，肩关节让开视野再复位，不重复抓取。':
      '本地 '+proposal.model+' 在限定工具和两种受支持的工单顺序内提议计划。回放使用留存的模型回执，导航和抓放由确定性程序执行。';
    const active=current&&{tool:current.tool,operation_id:current.operation_id,task_id:current.task_id,start:current.start,station:current.station};
    el('Trace').textContent=JSON.stringify({event,t,front:{frame:cursor,fovy_deg:optics.fovy_deg,...footprint(optics.samples[cursor])},active,last_verified:done.at(-1),sample:row,rays_m:rays,joints_rad:perception[cursor][1],
      optical:seen,touch:t>=d.touch.ns/1e9?d.touch:undefined,plan:t>=3?proposal.plan:undefined,
      reuse:repeat?d.skill.summary:undefined},null,2);
    paint();
  }
  function pause(){
    playing=false;video?.pause();cancelAnimationFrame(raf);play.textContent='▶ 播放';
  }
  function tick(now){
    if(!playing||root.hidden||pending)return;
    if(failed){
      position+=Math.max(0,now-lastTick)*Number(el('Rate').value)/100;
      lastTick=now;
    }else position=video.currentTime*10;
    const n=Math.min(last,Math.floor(position+1e-5));
    // The container ends one sample interval after the last frame.
    // Seek even if the final animation callback comes before "ended".
    if(n===last){jump(last);return}
    if(n!==cursor)read(n);
    raf=requestAnimationFrame(tick);
  }
  function start(){
    if(document.hidden||root.hidden)return;
    playing=true;play.textContent='Ⅱ 暂停';
    if(pending)return;
    cancelAnimationFrame(raf);position=cursor;lastTick=performance.now();
    const v=video;
    if(!failed)v.play().catch(e=>{if(video===v&&e.name!=='AbortError')pause()});
    raf=requestAnimationFrame(tick);
  }
  function showLens(mode){
    const labels={head:'前视',actor:'跟拍',wrist:'腕视',all:'三视角'};
    lens.dataset.lens=mode;el('All').hidden=mode==='all';
    el('LensSource').textContent=mode==='all'?'LAS 重建 + 仿真':labels[mode]+' · LAS 重建 + 仿真';
    lens.closest('.rgb-deck').classList.toggle('rgb-compare',mode!=='all');
    paint();
  }
  function showAll(){showLens('all')}
  function unavailable(){
    if(failed||root.hidden)return;
    clearTimeout(timer);pending=false;failed=true;
    video?.pause();showAll();el('LensSource').textContent='相机不可用';
    el('Loading').textContent='相机不可用 · 仅回放感知记录';
    el('Loading').hidden=false;
    if(playing)start();
  }
  function ready(){
    if(failed||!pending||video.seeking||video.readyState<2)return;
    if(Math.abs(video.currentTime-cursor/10)>.055)return unavailable();
    clearTimeout(timer);pending=false;
    el('Loading').hidden=true;
    if(playing)start();
  }
  function locate(){
    if(failed)return;
    pending=true;
    clearTimeout(timer);timer=setTimeout(unavailable,18000);
    el('Loading').textContent='正在读取重建画面';
    el('Loading').hidden=false;
    if(video.readyState===0)return;
    if(!Number.isFinite(video.duration)||Math.abs(video.duration-d.duration)>.15)return unavailable();
    if(video.currentTime!==cursor/10)video.currentTime=cursor/10;
    ready();
  }
  function load(){
    failed=false;showAll();
    const v=video=document.createElement('video');
    v.muted=true;v.playsInline=true;v.preload='auto';
    v.defaultPlaybackRate=v.playbackRate=Number(el('Rate').value);
    v.setAttribute('aria-label','真彩 LAS 重建与 XLeRobot 仿真，左侧前视，右上跟拍，右下腕视');
    el('Eyes').replaceChildren(v);
    const on=(event,cb)=>v.addEventListener(event,()=>{if(v===video)cb()});
    on('loadedmetadata',locate);on('seeked',ready);on('loadeddata',ready);on('canplay',ready);
    on('error',unavailable);
    on('ended',()=>{if(playing&&!pending&&!failed&&v.ended)jump(last)});
    v.src='media/survey-126.mp4';
  }
  function jump(n,suffix='-v2@'+n){
    pause();read(n);link(suffix);locate();
  }
  function jumpTo(e){if(e)jump(asFrame(e.t),'-'+e.id)}
  function leave(){
    if(root.hidden)return;
    ++token;++mapToken;el('MapStatus').hidden=true;pause();clearTimeout(timer);pending=false;
    const v=video;video=null;
    if(v){v.removeAttribute('src');v.load();v.remove()}
    showAll();root.hidden=true;renderer?.dispose();renderer=null;
    $('explore').setAttribute('aria-pressed','false');
  }
  function open(hash=''){
    clear();
    const mount=root.hidden;
    root.hidden=false;
    selectMode('explore');
    if(mount){load();survey()}
    const e=events.find(e=>hash==='#perception-'+e.id);
    const old=hash.match(/^#perception@(\d+)$/);
    const n=old?correspondingFrame(+old[1],__OLD_EVENTS__,events,samples.length):
      Number(hash.match(/^#perception-v2@(\d+)$/)?.[1]);
    if(e)jumpTo(e);
    else if(n!==null&&n>=0&&n<=last){
      jump(n);
      if(old)el('Context').textContent='旧链接 '+(+old[1]/10).toFixed(1)+' s → 同阶段 '+(n/10).toFixed(1)+' s';
    }
    else jump(0,'');
  }
  play.onclick=()=>{
    if(playing){pause();link('-v2@'+cursor);return}
    if(cursor===last)jump(0,'');
    start();
  };
  seek.oninput=()=>jump(+seek.value);
  el('Prev').onclick=()=>jumpTo(events[idx-1]);
  el('Next').onclick=()=>jumpTo(events[idx+1]);
  el('Rate').onchange=()=>{if(video)video.defaultPlaybackRate=video.playbackRate=Number(el('Rate').value)};
  el('Follow').onclick=()=>mapMode('follow');
  el('Wide').onclick=()=>mapMode('wide');
  el('Full').onclick=()=>mapMode(full&&!wide?'follow':'region');
  el('Reset').onclick=()=>renderer?.reset();
  for(const b of lens.querySelectorAll('button[data-lens]'))b.onclick=()=>{
    showLens(b.dataset.lens);el('All').focus({preventScroll:true});
  };
  el('All').onclick=showAll;
  document.addEventListener('keydown',e=>{if(!root.hidden&&!failed&&e.key==='Escape')showAll()});
  el('Copy').onclick=()=>{
    pause();link('-v2@'+cursor);
    el('URL').value=location.href;el('URL').hidden=false;el('URL').select();
    navigator.clipboard?.writeText(location.href).catch(()=>{});
  };
  el('Download').onclick=()=>{
    const a=document.createElement('a');
    const url=URL.createObjectURL(new Blob([raw],{type:'application/json'}));
    a.href=url;a.download='mission.json';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),10000);
  };
  $('explore').onclick=()=>{if(root.hidden)open('#perception-v2@'+cursor)};
  document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
  window.addEventListener('pagehide',pause);
  new ResizeObserver(paint).observe(canvas.parentNode);
  return {open,leave};
}
