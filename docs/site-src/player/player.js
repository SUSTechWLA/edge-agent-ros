import series from './xle-series.json';
import transfers from './transfer.json';
import world from './telemetry.json';
import {motion,terrain,drawPower,drawPlacement} from './timeline.js';

const $ = id => document.getElementById(id);
const historyRows = JSON.parse($('records').textContent);
const sources={series, xl:transfers, history:historyRows};
const pad = n => String(n).padStart(3,'0');
const trialId=row=>'xl-'+pad(row.window)+'-'+(row.flat?'low':'high');
const toClock = minutes => [Math.floor(minutes/60), minutes%60].map(v=>String(v).padStart(2,'0')).join(':');
const sec = ms => (ms/1000).toFixed(2);
const names = ['肩旋','肩抬','肘屈','腕屈','腕旋','夹爪'];
const contacts = ['固定指','活动指','取件台','托盘','地面','其他接触'];
const errors=series.map(r=>r.effects.at(-1)[3]);
const offsets=series.map(r=>Math.abs(r.dx_m));
const peakError=Math.max(...errors);
const peaks=errors.flatMap((v,i)=>v===peakError?[i]:[]);
const runs={first:0,offset:offsets.indexOf(Math.max(...offsets)),peak:peaks[0],last:series.length-1};
let mode,rows;
function readLink(){
  const i=transfers.findIndex(r=>'#'+trialId(r)===location.hash);
  if(i!==-1)return openWindow(i,false,null,'xl');
  const match=location.hash.match(/^#(window|so)-([1-9]\d{0,2})$/);
  if(!match||Number(match[2])>series.length)return openWindow(8,false,null,'series');
  openWindow(Number(match[2])-1,false,null,match[1]==='so'?'history':'series');
}
const screen = document.querySelector('.screen');
let index, clip, data, track, wide=false, cursor=0, failed=false, wantsPlay=false, pending=false, raf=0, loadTimer=0;
const bars = names.map(name=>{
  const item = document.createElement('div');
  item.innerHTML='<span>'+name+'</span><b>—</b><i></i>';
  $('joints').append(item);
  return item;
});

function readings(ms) {
  cursor=Math.max(0,Math.min(ms,rows[index].active_ms));
  const frame=track.sample(cursor);
  $('time').value=cursor;
  $('time').style.setProperty('--progress',cursor/rows[index].active_ms*100+'%');
  $('clock').textContent=sec(cursor);
  $('phase').textContent=frame.label;
  const [x,,speed]=frame.xy;
  $('x').textContent=x.toFixed(3);
  $('speed').textContent=speed===null ? '—' : speed.toFixed(3);
  $('sample').textContent=frame.check ? '采样 '+sec(frame.arm+frame.check[0])+' s' : '等待接近工件';
  $('height').textContent=frame.check ? frame.check[2].toFixed(2) : '—';
  $('contact').textContent=frame.check ? contacts.filter((v,k)=>frame.check[1]&(1<<k)).join(' · ') || '无接触' : '暂无接触记录';
  const angles = data.joints[frame.joint-1];
  $('jointTime').textContent=angles ? '回执 '+sec(frame.arm+frame.joint*900)+' s' : '等待本轮回执';
  bars.forEach((el,i)=>{
    const angle=angles?.[i]*180/Math.PI;
    el.children[1].textContent=angles ? angle.toFixed(1)+'°' : '—';
    el.children[2].style.setProperty('--angle',angles?Math.max(0,Math.min(100,50+angle/3.6))+'%':'0%');
    el.classList.toggle('valid',!!angles);
  });
  [...$('stops').children].forEach((btn,i)=>btn.setAttribute('aria-pressed',i===frame.checkpoint));
  terrain($('map'),world,frame,wide);
}

function drawTimeline(){
  if(mode==='series'){
    const [min,max]=drawPlacement($('power'),errors,index,peaks);
    const axis=$('power').parentElement.dataset;
    axis.max=max.toFixed(2);
    axis.min=min.toFixed(2);
  }
  if(mode==='history')drawPower($('power'),rows,index);
}

function switchMode(next){
  mode=next;
  rows=sources[mode];
  const pair=mode==='xl', archive=mode==='history';
  for(const id of Object.keys(sources))$(id).setAttribute('aria-pressed',id===mode);
  $('historyTrack').hidden=pair;
  $('historyTrack').classList.toggle('series',mode==='series');
  if(archive){
    const axis=$('power').parentElement.dataset;
    delete axis.max;
    delete axis.min;
  }
  for(const id of ['trialInfo','compare','conditions'])$(id).hidden=!pair;
  for(const id of ['seriesInfo','runs','seriesNote'])$(id).hidden=mode!=='series';
  for(const id of ['archiveInfo','windows'])$(id).hidden=!archive;
  $('stamp').textContent=archive?'MuJoCo　/　SO-101　·　仿真重渲染':'MuJoCo　/　XLeRobot　·　独立复跑';
  $('metric2').textContent=archive?'末电量':'初始偏移';
  $('metric3').textContent=archive?'累计通过':'落位偏差';
  if(pair)return;
  $('trackTitle').textContent=archive?'72 小时调度':'落位偏差';
  $('legend').innerHTML=archive?'<i></i>电量　<em>●</em> 充电中断　<em>▰</em> 未通过':
    '216 次独立仿真　<em>● 峰值 '+peaks.map(i=>'#'+pad(i+1)).join(' / ')+'</em>';
  $('power').setAttribute('aria-label',archive?'窗口末电量与核验结果':'216 窗落位偏差，单位毫米');
  $('slider').setAttribute('aria-label',archive?'切换 20 分钟调度窗口':'切换独立仿真窗口');
  const ticks=archive?['00 h','12 h','24 h','36 h','48 h','60 h','72 h']:['001','036','072','108','144','180','216'];
  $('ticks').replaceChildren(...ticks.map(value=>{
    const span=document.createElement('span');span.textContent=value;return span;
  }));
}

function compare(row){
  for(const b of document.querySelectorAll('[data-case]'))b.setAttribute('aria-pressed',Number(b.dataset.case)===row.window);
  $('low').setAttribute('aria-pressed',row.flat);
  $('high').setAttribute('aria-pressed',!row.flat);
  $('pair').replaceChildren(...transfers.filter(r=>r.window===row.window).map(r=>{
    const btn=document.createElement('button');
    btn.setAttribute('aria-pressed',r===row);
    const state=r.lifted&&r.placed?'通过':'失败';
    btn.innerHTML='<b>'+(r.flat?'低位':'高位')+'接近</b><span>抬升时 '+r.effects[2][2].toFixed(2)+' mm</span><b>'+state+'</b>';
    btn.onclick=()=>chooseTrial(r.window,r.flat);
    return btn;
  }));
}
function chooseTrial(n,low){
  const i=transfers.findIndex(r=>r.window===n && r.flat===low);
  openWindow(i<0?1:i,false,mode==='xl'?cursor:null,'xl');
}

function archiveSummary(row,ok){
  const n=row.window;
  $('window').textContent='SO-101　·　WINDOW '+pad(n)+' / 216';
  $('headline').textContent=n===4?'第四次失败，触发练习':n===5?'新策略首次交付':n===216?'长程任务收尾':
    row.interrupted_ms?'充电中断后恢复':row.charge_ms?'补能后交付':!ok?'抓持核验失败':'工件交付';
  $('policy').textContent=(n<5?'原策略':'晋级策略')+(row.reconciled?'　·　原号对账':'');
  let story=!ok?'抓合时缺少固定指接触，抬升 '+data.effects[2][2].toFixed(2)+' mm。':
    '双指接触通过，抬升 '+data.effects[2][2].toFixed(2)+' mm，落位偏差 '+data.effects.at(-1)[3].toFixed(2)+' mm。';
  if(n===4)story+='隔离练习与验证用时 '+sec(row.learning_ms)+' 秒，下一窗切换策略。';
  if(data.charge.length)story+='补能 '+row.charge_ms/60000+' 分钟。'+(row.interrupted_ms?
    '供电 '+data.charge.map(s=>s[2]+' A').join(' → ')+'，中断 '+row.interrupted_ms/1000+' 秒。':'');
  $('story').textContent=story;
  $('battery').textContent=row.end_pct.toFixed(1)+'%';
  $('score').textContent=rows.slice(0,n).filter(r=>r.result==='SUCCEEDED').length+' / '+n;
  $('schedule').textContent=toClock(index*20)+' – '+toClock(n*20);
  document.querySelectorAll('[data-index]').forEach(btn=>btn.setAttribute('aria-pressed',+btn.dataset.index===index));
}

function summary(row){
  const ok=data.placed&&data.lifted;
  $('status').textContent=ok?'核验通过':'未通过';
  $('status').classList.toggle('warn',!ok);
  $('grip').textContent=data.lifted?'✓ 抓持通过':'× 抓持未通过';
  $('place').textContent=data.placed?'✓ 落位通过':'× 落位未通过';
  $('grip').classList.toggle('warn',!data.lifted);
  $('place').classList.toggle('warn',!data.placed);
  $('error').textContent=(row.error_m*1000).toFixed(2)+' mm';
  $('duration').textContent=sec(row.active_ms);
  $('time').max=row.active_ms;
  if(mode==='history')archiveSummary(row,ok);
  else {
    const n=pad(row.window), pair=mode==='xl';
    $('window').textContent='XLeRobot　·　'+(pair?'条件 '+n+'　/　'+(row.flat?'低位':'高位')+'接近':'WINDOW '+n+' / 216');
    $('headline').textContent=ok?'右臂完成抓放':'接近时工件跌落';
    $('policy').textContent='几何逆解 · '+(row.flat?'低位':'高位')+'接近';
    $('story').textContent=ok?'双指夹持，工件抬升 '+row.effects[2][2].toFixed(2)+' mm。松爪后由托盘独立支撑。':
      '低位接近时夹爪碰落工件，抓合未形成双指接触。切到高位接近，对照同一初始位置。';
    $('battery').textContent=(row.dx_m*1000).toFixed(2)+' mm';
    $('score').textContent=row.effects.at(-1)[3].toFixed(4)+' mm';
    if(pair){compare(row);return}
    $('schedule').textContent='#'+n+' · '+$('score').textContent;
    for(const btn of document.querySelectorAll('[data-run]')){
      const target=runs[btn.dataset.run];
      const isPeak=btn.dataset.run==='peak';
      btn.title=isPeak?'轮换并列峰值窗口 '+peaks.map(i=>pad(i+1)).join(' / '):'窗口 '+pad(target+1);
      btn.setAttribute('aria-pressed',isPeak?peaks.includes(index):target===index);
    }
  }
  $('slider').value=$('number').value=row.window;
  $('prev').disabled=index===0;
  $('next').disabled=index===rows.length-1;
  drawTimeline();
}

function pause(){
  wantsPlay=false;
  clip?.pause();
  cancelAnimationFrame(raf);
  $('play').textContent=failed?'↻ 重试':'▶ 播放';
}
function tick(){
  if(!wantsPlay || clip.paused || failed || pending)return;
  // Use the most recently displayed 10 or 20 fps sample. No time passes while the decoder stalls.
  const frameMs=mode==='xl'?50:100;
  const ms=Math.min(rows[index].active_ms,Math.floor(clip.currentTime*1000/frameMs+1e-5)*frameMs);
  if(ms>cursor)readings(ms);
  raf=requestAnimationFrame(tick);
}
function unavailable(message='画面未载入 · 仍可拖动查看记录。离线使用请完整解压。'){
  clearTimeout(loadTimer);
  failed=true;
  pause();
  $('slate').hidden=false;
  $('slate').textContent=message;
}
function play(){
  if(failed || document.hidden)return;
  wantsPlay=true;
  $('play').textContent='Ⅱ 暂停';
  if(pending)return; // Preserve the requested timestamp until the matching video frame is ready.
  const current=clip;
  current.play().catch(err=>{
    if(current===clip && wantsPlay && err.name!=='AbortError'){
      if(err.name==='NotAllowedError')pause();
      else unavailable();
    }
  });
}
function ready(){
  if(!pending || failed || clip.seeking || clip.readyState<2)return;
  // A server ignoring Range can report seeked at t=0 for every request.
  if(Math.abs(clip.currentTime-cursor/1000)>.055){
    unavailable('画面无法定位到当前时刻 · 可重试或完整解压离线包。');
    return;
  }
  clearTimeout(loadTimer);
  pending=false;
  $('slate').hidden=true;
  if(wantsPlay)play();
}
function locate(){
  if(failed)return;
  clearTimeout(loadTimer);
  loadTimer=setTimeout(()=>unavailable('画面载入超时 · 可重试或拖动查看记录。'),20000);
  pending=true;
  $('slate').hidden=false;
  $('slate').textContent='正在读取仿真画面…';
  if(!clip.readyState)return;
  if(!Number.isFinite(clip.duration)||Math.abs(clip.duration-rows[index].active_ms/1000)>.16){unavailable();return}
  if(clip.currentTime!==cursor/1000)clip.currentTime=cursor/1000;
  ready();
}
function seek(ms){
  pause();
  readings(ms);
  if(!failed)locate();
}
function openWindow(id, autoplay=false, start=null, source=mode){
  if(!Number.isInteger(id)||!sources[source]?.[id])return;
  pause();
  if(source!==mode)switchMode(source);
  const previous=clip;
  index=id;
  const row=rows[index], trial=mode==='xl', archive=mode==='history';
  data=archive?world.rows[index]:row;
  track=motion(data);
  failed=false;
  summary(row);
  $('stops').replaceChildren(...track.checkpoints.map(([label,ms])=>{
    const button=document.createElement('button');
    button.textContent=label;
    button.title=label+' · '+sec(ms)+' s';
    button.onclick=()=>seek(ms);
    return button;
  }));
  const video=document.createElement('video');
  clip=video;
  if(previous){previous.removeAttribute('src');previous.load()}
  video.muted=true;
  video.playsInline=true;
  video.preload='auto';
  video.defaultPlaybackRate=video.playbackRate=Number($('rate').value);
  video.setAttribute('aria-label',trial?'XLeRobot 条件 '+row.window+(row.flat?'低位':'高位'):
    (archive?'SO-101':'XLeRobot')+' 第 '+row.window+' 窗仿真回放');
  $('media').replaceChildren(video);
  seek(start??(autoplay ? 0 : track.arm+2700));
  // Each load owns its callbacks. An aborted previous request must never update this window.
  const on=(event,fn)=>video.addEventListener(event,()=>{if(video===clip)fn()});
  on('loadedmetadata',locate);
  on('loadeddata',ready);
  on('seeked',ready);
  on('canplay',ready);
  on('error',unavailable);
  on('playing',()=>{
    if(document.hidden||failed||!wantsPlay||pending){video.pause();return}
    cancelAnimationFrame(raf);
    tick();
  });
  on('ended',()=>{
    if(!wantsPlay||failed||pending||!video.ended)return;
    pause();
    readings(row.active_ms);
    if(!trial && !document.hidden && index+1<rows.length)openWindow(index+1,true);
  });
  const clipId=trial?trialId(row):(archive?'':'run-')+pad(row.window);
  const fragment=trial?'#'+clipId:(archive?'#so-':'#window-')+row.window;
  video.src='media/'+clipId+'.mp4';
  if(autoplay)play();
  try{history.replaceState(null,'',fragment)}catch{}
}

for(const id of ['history','series'])$(id).onclick=()=>{
  if(mode!==id)openWindow(rows[index].window-1,false,null,id);
};
$('xl').onclick=()=>{if(mode!=='xl')chooseTrial(rows[index].window,false)};
$('low').onclick=()=>chooseTrial(data.window,true);
$('high').onclick=()=>chooseTrial(data.window,false);
for(const b of document.querySelectorAll('[data-case]'))b.onclick=()=>chooseTrial(+b.dataset.case,data.flat);
$('play').onclick=()=>{
  if(failed){openWindow(index,false,cursor);return}
  if(wantsPlay){pause();return}
  if(cursor>=rows[index].active_ms)seek(0);
  play();
};
$('rate').onchange=()=>{clip.defaultPlaybackRate=clip.playbackRate=Number($('rate').value)};
$('time').oninput=e=>seek(+e.target.value);
$('prev').onclick=()=>openWindow(index-1);
$('next').onclick=()=>openWindow(index+1);
$('number').onchange=e=>{
  openWindow(+e.target.value-1);
  e.target.value=index+1;
};
$('number').onkeydown=e=>{if(e.key==='Enter')e.target.blur()};
$('slider').oninput=e=>openWindow(+e.target.value-1);
$('zoom').onclick=()=>{
  wide=!wide;
  $('zoom').setAttribute('aria-pressed',String(wide));
  $('zoom').textContent=wide?'局部':'全图';
  terrain($('map'),world,track.sample(cursor),wide);
};
document.querySelectorAll('[data-index]').forEach(b=>b.onclick=()=>openWindow(+b.dataset.index,false,null,'history'));
document.querySelectorAll('[data-run]').forEach(b=>b.onclick=()=>{
  const target=b.dataset.run==='peak'?peaks[(peaks.indexOf(index)+1)%peaks.length]:runs[b.dataset.run];
  openWindow(target,false,null,'series');
});
function view(camera){
  screen.dataset.view=camera;
  $('all').hidden=camera==='all';
}
document.querySelectorAll('[data-camera]').forEach(b=>b.onclick=()=>view(b.dataset.camera));
$('all').onclick=()=>view('all');
document.addEventListener('keydown',e=>{if(e.key==='Escape')view('all')});
document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
window.addEventListener('pagehide',pause);
window.addEventListener('hashchange',readLink);
readLink();
new ResizeObserver(()=>{
  terrain($('map'),world,track.sample(cursor),wide);
  drawTimeline();
}).observe(document.querySelector('main'));
