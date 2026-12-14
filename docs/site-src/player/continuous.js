import {paintPath,paintSignals} from './world-map.js';

const source=__WORLD_EXPORT__;
const run=JSON.parse(source);
const {events,samples,stations,dt,legs,results,scans}=run;
const obstruction=events.find(e=>e.id==='detour');
const titles={start:'拆解',route:'探路',detour:'改道',plaza:'广场',touch:'撤回',repair:'重试',
  'plaza-check':'复验',avenue:'林荫道','avenue-check':'核验',resume:'续办',
  court:'庭院','court-check':'核验',north:'北路口','north-check':'核验',report:'报告'};
const stages={reach:'接近',grasp:'抓合',lift:'抬升',align:'对齐',lower:'落位',release:'松爪',retreat:'撤回'};
const facts=results.flatMap((r,i)=>r.effects.map(e=>({...e,station:stations[i].name})));
const $=id=>document.getElementById(id);
const labels={passed:'通过',partial:'部分通过',blocked:'受阻',failed:'失败',recovered:'已恢复',active:'执行中'};
const pad=n=>String(n).padStart(2,'0');
const time=s=>{
  const tenths=Math.round(10*s);
  return pad(Math.floor(tenths/600))+':'+pad(Math.floor(tenths%600/10))+'.'+tenths%10;
};
const node=(tag,txt)=>{const n=document.createElement(tag);n.textContent=txt;return n};
const warn=status=>['blocked','failed','partial'].includes(status);

export function continuous(clearArchives){
  const root=$('continuous'),seek=$('worldSeek'),slate=$('worldSlate'),start=$('worldPlay');
  const last=samples.length-1;
  let cursor=0,index=-1,video,follow=false,pending=false,failed=false,playing=false,timer,frame;
  const sampleAt=s=>Math.min(last,Math.floor(s/dt+1e-6));
  const eventAt=e=>Math.min(last,Math.ceil(e.t/dt-1e-6));
  const anchors=events.map(eventAt);
  const chapter=(i)=>i>=0&&i<events.length&&jump(anchors[i],'-'+events[i].id,i);
  $('worldOrder').textContent=run.order;
  $('worldDownload').href=URL.createObjectURL(new Blob([source],{type:'application/json'}));
  $('worldLength').textContent=time(run.duration);
  $('worldResult').textContent=labels[run.status]+'　·　'+run.distance_m.toFixed(2)+' m　·　'+samples.length+' 帧';
  seek.max=last;
  $('worldBefore').onclick=()=>chapter(index-1);
  $('worldAfter').onclick=()=>chapter(index+1);
  const buttons=events.map((event,i)=>{
    const b=node('button','');
    b.dataset.event=event.id;
    b.title=event.title;
    b.setAttribute('aria-label',event.title+' '+time(event.t));
    b.append(node('span',time(event.t)),node('b',titles[event.id]||event.title));
    if(warn(event.status))b.classList.add('incident');
    b.onclick=()=>chapter(i);
    return b;
  });
  $('events').replaceChildren(...buttons);
  $('arrivals').replaceChildren(...stations.map(({name,status,error_mm},i)=>{
    const arrival=legs[i].t;
    const b=node('button','');
    b.append(node('b',pad(i+1)+'  '+name),node('span',labels[status]+(error_mm===null?'':' · '+error_mm.toFixed(2)+' mm')));
    if(warn(status))b.classList.add('incident');
    b.title='定位至到站时刻 '+time(arrival);
    b.onclick=()=>jump(sampleAt(arrival));
    return b;
  }));
  $('commands').replaceChildren(...results.map((result,i)=>{
    const list=document.createElement('div');
    list.append(node('b',stations[i].name));
    for(const id of result.operations){
      const action=result.effects.findLast(e=>e.operation_id===id);
      const b=node('button',stages[action.stage]);
      b.append(node('span',time(action.ns/1e9)));b.title=id;
      b.onclick=()=>{
        jump(sampleAt(action.ns/1e9));
        $('panorama').scrollIntoView({block:'start'});
      };
      list.append(b);
    }
    return list;
  }));
  function link(suffix){
    const hash='#continuous'+suffix;
    if(location.hash!==hash)try{history.replaceState(null,'',hash)}catch{}
  }
  $('worldCopy').onclick=async()=>{
    if(playing){pause();link('@'+cursor)}
    const position=cursor;
    const url=new URL(location.href);
    url.hash='continuous@'+position;
    try{
      await navigator.clipboard.writeText(url.href);
      if(position===cursor)$('worldCopy').textContent='已复制';
    }catch{
      const input=$('worldURL');
      input.hidden=false;input.value=url.href;input.select();
    }
  };
  function eventDetails(i){
    const e=events[i];
    index=i;
    $('worldIndex').textContent='事件 '+pad(i+1)+' / '+pad(events.length)+'　·　'+time(e.t);
    $('worldTitle').textContent=e.title;
    $('worldNote').textContent=e.note;
    $('worldState').textContent=labels[e.status];
    $('worldState').classList.toggle('warn',warn(e.status));
    $('worldTrace').textContent=JSON.stringify({task_id:run.task_id,event:e,
      ...(e.id==='touch'?{contact:run.touch}:{}),video_sha256:run.video_sha256},null,2);
    $('worldBefore').disabled=i===0;
    $('worldAfter').disabled=i===events.length-1;
    buttons.forEach((b,j)=>b.setAttribute('aria-pressed',i===j));
    const strip=$('events'),b=buttons[i];
    strip.scrollLeft=b.offsetLeft-(strip.clientWidth-b.clientWidth)/2;
  }
  function map(){
    const t=cursor*dt;
    const scan=scans.findLast(s=>s.t<=t+1e-6&&t-s.t<1.2);
    const changed=obstruction&&t+1e-6>=obstruction.t;
    $('scanInfo').hidden=!scan;
    if(scan)$('scanInfo').textContent='模拟测距  '+time(scan.t);
    root.querySelector('.key').hidden=!changed;
    paintPath($('path'),run,cursor,follow,scan,changed);
  }
  function repaint(){
    if(root.hidden)return;
    map();
    paintSignals($('signals'),run);
  }
  function read(n,selected=null){
    cursor=n;
    const [, , speed,height,mask,shoulder,elbow,jaw]=samples[n];
    const ns=Math.round(n*dt*1e9);
    const action=facts.findLast(e=>e.ns<=ns&&ns-e.ns<1e9);
    const early=run.touch&&ns>=run.touch.ns&&ns-run.touch.ns<1e9;
    const effect=$('effect');
    effect.hidden=!early&&!action;
    if(early)effect.textContent='提前接触   /   '+(run.touch.ns/1e9).toFixed(3)+' s';
    else if(action)effect.textContent=action.station+'   /   '+stages[action.stage]+'回执   ·   '+time(action.ns/1e9);
    $('worldSpeed').textContent=speed.toFixed(2);
    $('worldHeight').textContent=height.toFixed(1);
    $('worldGrip').textContent=['无','固定指','活动指','双指'][mask&3];
    for(const [id,v] of [['worldShoulder',shoulder],['worldElbow',elbow],['worldJaw',jaw]])$(id).textContent=v.toFixed(1);
    $('worldClock').textContent=time(n*dt);
    seek.value=n;
    seek.setAttribute('aria-valuetext',time(n*dt));
    seek.parentElement.style.setProperty('--position',100*n/last+'%');
    $('worldCopy').textContent='复制此刻链接';
    $('worldURL').hidden=true;
    const i=selected??Math.max(0,anchors.findLastIndex(k=>k<=n));
    if(index!==i)eventDetails(i);
    map();
  }

  // One clock: never advance data using wall time. An undecodable or stalled frame
  // leaves the selected sample available for inspection without showing a stale image.
  function caption(){
    start.textContent=failed?'↻ 重试':playing?'Ⅱ 暂停':cursor===last?'↻ 重播':'▶ 播放';
  }
  function pause(){
    playing=false;video?.pause();cancelAnimationFrame(frame);caption();
  }
  function unavailable(message='画面未载入，仍可查看地图和采样记录。'){
    clearTimeout(timer);failed=true;pending=false;pause();
    slate.textContent=message;slate.hidden=false;
  }
  function tick(){
    if(!video||!playing||pending||failed)return;
    const n=sampleAt(video.currentTime);
    if(n!==cursor)read(n);
    frame=requestAnimationFrame(tick);
  }
  function play(){
    if(document.hidden||!video||failed)return;
    playing=true;caption();
    if(pending)return;
    const current=video;
    current.play().catch(err=>{
      if(current!==video||!playing||err.name==='AbortError')return;
      if(err.name==='NotAllowedError')pause();
      else unavailable();
    });
  }
  function ready(){
    if(!pending||video.seeking||video.readyState<2)return;
    if(Math.abs(video.currentTime-cursor*dt)>dt*.5){
      unavailable('画面无法定位到当前时刻，请重试或完整解压离线包。');
      return;
    }
    clearTimeout(timer);pending=false;slate.hidden=true;
    if(playing)play();
  }
  function locate(){
    if(failed)return;
    clearTimeout(timer);pending=true;
    timer=setTimeout(()=>unavailable('画面载入超时，请重试。'),20000);
    slate.hidden=false;slate.textContent='正在读取连续仿真画面…';
    if(!video.readyState)return;
    if(!Number.isFinite(video.duration)||Math.abs(video.duration-samples.length*dt)>.05){
      unavailable('影像长度与采样记录不一致。');return;
    }
    if(video.currentTime!==cursor*dt)video.currentTime=cursor*dt;
    ready();
  }
  function release(){
    pause();clearTimeout(timer);
    const old=video;video=null;
    if(old){old.removeAttribute('src');old.load();old.remove()}
  }
  function load(){
    release();failed=false;caption();
    const v=document.createElement('video');
    video=v;
    v.muted=true;v.playsInline=true;v.preload='auto';
    v.defaultPlaybackRate=v.playbackRate=+$('worldRate').value;
    v.setAttribute('aria-label','XLeRobot 同一次仿真中的四站巡检');
    const on=(name,fn)=>v.addEventListener(name,()=>{if(video===v)fn()});
    on('loadedmetadata',locate);on('loadeddata',ready);on('canplay',ready);on('seeked',ready);
    on('error',()=>unavailable());
    on('playing',()=>{
      if(document.hidden||!playing||pending||failed){v.pause();return}
      cancelAnimationFrame(frame);tick();
    });
    on('ended',()=>{
      if(!playing||pending||!v.ended)return;
      read(last);pause();link('@'+last);
    });
    $('worldVideo').replaceChildren(v);
    v.src='media/continuous.mp4';
    locate();
  }
  function jump(n,suffix='@'+n,selected=null){
    pause();read(n,selected);link(suffix);
    if(!video)load();
    else{caption();locate()}
  }
  function open({sample=0,id=null}={}){
    clearArchives();root.hidden=false;
    for(const b of document.querySelectorAll('.modes button'))b.setAttribute('aria-pressed',b.id==='world');
    const i=events.findIndex(e=>e.id===id);
    if(i>=0)chapter(i);
    else if(sample>0&&sample<=last)jump(sample);
    else jump(0,'',0);
    repaint();
  }
  function leave(){
    if(root.hidden)return;
    release();root.hidden=true;index=-1;
    $('world').setAttribute('aria-pressed','false');
  }
  $('world').onclick=()=>{if(root.hidden)open({sample:cursor})};
  $('worldRate').onchange=()=>{video.defaultPlaybackRate=video.playbackRate=+$('worldRate').value};
  $('follow').onclick=()=>{follow=!follow;$('follow').setAttribute('aria-pressed',follow);repaint()};
  start.onclick=()=>{
    if(failed){load();return}
    if(playing){pause();link('@'+cursor);return}
    if(cursor===last)jump(0,'',0);
    play();
  };
  seek.oninput=()=>jump(+seek.value);
  const observer=new ResizeObserver(repaint);
  observer.observe($('path'));observer.observe($('signals'));
  document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
  window.addEventListener('pagehide',pause);
  return {open,leave};
}
