// SDD-129. A single decoded frame owns both cameras, the route and the instrument panel.
(()=>{
'use strict';
const $=id=>document.getElementById(id);
const {samples,events,fps,task,distance,closure,original,detour,stops}=window.PATROL;
const last=samples.length-1,video=$('stream'),slider=$('slider');
const point=k=>events.find(e=>e.kind===k).frame;
const load=point('load'),unload=point('unload'),alertAt=point('closure'),retry=point('replanned');
const map=new Image(),poster=new Image();
const chapters=[
  [0,'取件','东区器材室'],[1,'出楼','东侧停车区'],[6,'临停','北路临时管制'],
  [8,'绕行','西看台入口'],[11,'交接','西看台服务间'],[13,'返场','跑道与器材室']
];
const log=[
  ['开场前，送达计时箱','到交接台领取计时箱','车从东区器材室出发。到台前停稳，由模拟工作人员把橙色计时箱放上中层托盘。'],
  ['带箱驶出器材室','已装载 1 kg 计时箱','运输箱加入车体质量和惯量。底盘转向门厅，沿地面导向线从北侧服务门驶出。'],
  ['转向北路','东侧停车区已停稳','前视与随行使用同一时刻的车体位姿。沿停车区出口向西，开始检查北路通道。'],
  ['沿北路前往看台','停车区出口复核','出口停稳后，沿场馆外围驶向北门转角。地图中的青色实线记录已走路线。'],
  ['通过北门转角','第一处观察点已完成','按工单在指定位置停稳并朝向通道。这里只核验底盘到位与朝向，不判断道路是否畅通。'],
  ['沿跑道北弯西行','第二处观察点已完成','下一处观察点在西看台外侧。跟随车辆左转，沿跑道外缘接近北路。'],
  ['前方临时管制','收到模拟封路通知','橙色框是通知指定的禁行区，虚线是原计划。车辆先在区外减速，等待停稳后再改道。'],
  ['在管制区外停稳','保持静止，重算后续路线','当前路段与返程都可能经过管制区。先保留已完成的站点，再检查剩余路线。'],
  ['绕到管制区南侧','去程和返程均已改道','白色虚线是重算后的去程。管制在返程继续生效，车辆从南侧绕行后继续送件。'],
  ['抵达西看台外侧','第三处观察点已完成','已绕开管制区。接下来驶向看台入口，准备转入室内。'],
  ['带箱进入西看台','入楼前确认方向','从服务门进入交接走廊，转向室内交接台。橙色箱仍在机器人中层托盘上。'],
  ['计时箱已交接','卸载完毕，空车离开','模拟工作人员取下橙箱，车辆恢复空载参数。接下来从原门退出，继续检查西侧步行入口。'],
  ['驶向西侧步行入口','出楼后完成停稳复核','在看台外侧转向西门，准备记录斑马线位置。'],
  ['复查起跑区与弯道','已在西门斑马线停稳','向东返回跑道起点。返场阶段仍需检查起跑区和北弯，管制区继续有效。'],
  ['沿跑道外缘返回','起跑区观察已完成','车头对准起跑区完成驻留。继续沿弯道前往下一处标线观察点。'],
  ['绕开管制区返场','北弯观察已完成','沿重新规划的回程跨越场地北侧，避开仍在生效的管制区，回到东侧停车区。'],
  ['回到东区器材室','进入同一扇服务门','沿门厅通道返回最初装箱的位置。停车并复核位置与方向后结束任务。'],
  ['返场完成','14 段行程全部完成','同一台 XLeRobot 从室内出发，完成载物、临停、跨楼交接和返场。下方可查阅动力学参数与测试边界。']
];
let current=0,active=-1,wide=false,reverse=false,failed=false,presented=false,waiting=null;
const clock=t=>[Math.floor(t/60),Math.floor(t)%60].map(v=>String(v).padStart(2,'0')).join(':');
const set=(id,text)=>{$(id).textContent=text};
const index=t=>Math.min(last,Math.max(0,Math.floor(t*fps+.0001)));
const ready=i=>i.complete&&i.naturalWidth>0;
function context(name){
  const c=$(name),w=c.clientWidth,h=c.clientHeight,s=Math.min(2,devicePixelRatio);
  if(c.width!==Math.round(w*s)||c.height!==Math.round(h*s)){c.width=Math.round(w*s);c.height=Math.round(h*s)}
  const g=c.getContext('2d');g.setTransform(s,0,0,s,0,0);
  return [g,w,h];
}
function chart(){
  const [g,w,h]=context('map');
  g.clearRect(0,0,w,h);
  if(!ready(map))return;
  const [,x,y,a]=samples[current],z=wide?Math.min(w/172,h/84):Math.max(w/36,h/24);
  const center=(q,b,n)=>n/z>b?b/2:Math.min(b-n/z/2,Math.max(n/z/2,q));
  const cx=center(x,172,w),cy=center(y,84,h);
  const xy=([u,v])=>[w/2+(u-cx)*z,h/2+(v-cy)*z];
  g.drawImage(map,...xy([0,0]),172*z,84*z);
  g.fillStyle='#02122336';g.fillRect(0,0,w,h);
  function route(data,width,color,dash=[]){
    g.beginPath();g.lineJoin='round';g.lineCap='round';g.setLineDash(dash);
    for(const row of data)g.lineTo(...xy(row));
    g.strokeStyle=color;g.lineWidth=width;g.stroke();g.setLineDash([]);
  }
  if(current>=alertAt){
    const [[l,b],[r,t]]=closure,[u,v]=xy([l,t]);
    g.fillStyle='#ff6d355e';g.strokeStyle='#ff995d';g.lineWidth=2;
    g.fillRect(u,v,(r-l)*z,(b-t)*z);g.strokeRect(u,v,(r-l)*z,(b-t)*z);
    if(current<events[9].frame){
      const path=current<retry?original:detour;
      route(path,3,'#00181a92');route(path,2,current<retry?'#ffb270':'white',[5,6]);
    }
  }
  const path=samples.slice(0,current+1).map(s=>[s[1],s[2]]);
  route(path,wide?4:6,'#081b21c4');route(path,wide?2:3,'#56f6d7');
  for(const [i,label] of [[1,'取'],[8,'送']]){
    const [u,v]=xy(stops[i].point);
    g.fillStyle='#082129';g.beginPath();g.arc(u,v,10,0,7);g.fill();
    g.font='bold 11px system-ui';g.textAlign='center';g.fillStyle='#fcf5d5';g.fillText(label,u,v+4);
  }
  g.save();g.translate(...xy([x,y]));g.rotate(-a);
  g.beginPath();g.moveTo(12,0);g.lineTo(-8,8);g.lineTo(-4,0);g.lineTo(-8,-8);g.closePath();
  g.lineJoin='round';g.strokeStyle='#092433';g.lineWidth=5;g.stroke();g.fillStyle='white';g.fill();g.restore();
}
function progress(){
  const [g,w,h]=context('bar'),y=h/2,x=f=>7+(w-14)*f/last;
  g.clearRect(0,0,w,h);g.fillStyle='#34505b';g.fillRect(7,y-2,w-14,4);
  g.fillStyle='#69eed1';g.fillRect(7,y-2,x(current)-7,4);
  for(const e of events){
    g.fillStyle=['closure','stopped','replanned'].includes(e.kind)?'#ffab70':'#afcbd2';
    g.fillRect(x(e.frame)-1,y-5,2,10);
  }
  g.fillStyle='#f6fcff';g.beginPath();g.arc(x(current),y,7,0,7);g.fill();
}
function paint(i,source){
  if(source){
    for(const [id,right] of [['camera',reverse],['aux',!reverse]]){
      $(id).getContext('2d').drawImage(source,right?960:0,0,960,540,0,0,960,540);
    }
  }
  current=i;slider.value=i;
  const [t,,, ,v,d,leg]=samples[i],k=events.findLastIndex(e=>e.frame<=i);
  set('elapsed',clock(t)+'.'+(Math.floor((t+.000001)*10)%10));
  set('distance',i===last?distance.toFixed(2):d.toFixed(1));
  set('speed',v.toFixed(2));set('load',i>=load&&i<unload?'1 kg':'空载');
  set('clock',clock(i===last?samples.length/fps:i/fps)+' / '+clock(samples.length/fps));
  set('receipt','行程 '+Math.max(1,leg)+' / 14');
  set('state',i===last?'已返场':i>=alertAt&&i<retry?'管制 · '+(k===6?'制停中':'已停稳'):
    (v<.012?'驻留':'前往')+' · '+stops[Math.max(1,leg)].name);
  slider.setAttribute('aria-valuetext','仿真时间 '+$('elapsed').textContent);
  $('prev').disabled=i===0;$('next').disabled=i===last;
  if(active!==k){
    active=k;
    const c=chapters.findLastIndex(a=>k>=a[0]);
    set('phase','0'+(c+1)+' / '+chapters[c][2]);
    set('title',log[k][0]);set('action',log[k][1]);set('note',log[k][2]);
    set('key',i<alertAt?'青色实线 · 已行驶':k<9?(i<retry?'橙框管制 · 原路线':'橙框管制 · 新路线'):'橙框管制 · 青线实走');
    [...$('events').children].forEach((b,j)=>j===c?b.setAttribute('aria-current','step'):b.removeAttribute('aria-current'));
  }
  chart();progress();
}
function refresh(){
  if(video.readyState<2||video.seeking||failed)return;
  presented=true;
  paint(index(video.currentTime),video);
}
function seek(i){
  video.pause();waiting=Math.max(0,Math.min(last,i));
  if(failed){paint(waiting);return}
  if(video.readyState>=1){
    if(!video.seeking&&video.readyState>=2&&Math.abs(video.currentTime-(waiting+.1)/fps)<.0001){waiting=null;refresh()}
    else video.currentTime=(waiting+.1)/fps;
  }
}
function syncButton(){
  set('play',current===last||video.ended?'↺ 重播':video.paused?'▶ 播放':'Ⅱ 暂停');
}
async function toggle(){
  if(failed)return;
  if(!video.paused){video.pause();return}
  if(current===last||video.ended)seek(0);
  try{await video.play()}catch(e){if(e.name!=='AbortError')fail()}
}
function fail(){
  failed=true;video.pause();
  for(const id of ['camera','aux'])$(id).getContext('2d').clearRect(0,0,960,540);
  $('error').hidden=false;$('play').disabled=true;$('swap').disabled=true;
  paint(waiting??current);
}
function timeLink(){
  const hash=location.hash.slice(1);
  const i=/^frame-\d{1,6}$/.test(hash)?Number(hash.slice(6)):events.find(e=>e.kind===hash||e.id===hash)?.frame;
  if(Number.isInteger(i)&&i<=last)seek(i);
}
for(const [index,name] of chapters){
  const e=events[index],btn=document.createElement('button'),small=document.createElement('small');
  small.textContent=clock(e.t);btn.append(small,name);btn.onclick=()=>seek(e.frame);$('events').append(btn);
}
$('zoom').onclick=()=>{
  wide=!wide;set('zoom',wide?'跟随':'看全程');set('mapName',wide?'全程 ↑ 北':'局部地图 ↑ 北');chart();
};
$('swap').onclick=()=>{
  reverse=!reverse;
  set('viewName',reverse?'02　头部前视':'01　随行');
  $('camera').setAttribute('aria-label',$('viewName').textContent);
  set('altName',reverse?'01　随行':'02　头部前视');
  if(presented)refresh();else if(ready(poster))paint(0,poster);
};
$('play').onclick=toggle;
$('prev').onclick=()=>seek(events.findLast(e=>e.frame<current)?.frame??0);
$('next').onclick=()=>seek(events.find(e=>e.frame>current)?.frame??last);
$('rate').onchange=e=>{video.playbackRate=Number(e.target.value)};
$('share').onclick=async()=>{
  history.replaceState(null,'','#frame-'+current);
  try{await navigator.clipboard.writeText(location.href);set('share','已复制')}
  catch{set('share','请复制地址栏')}
  setTimeout(()=>set('share','复制此刻链接'),2000);
};
window.onhashchange=timeLink;
window.onkeydown=e=>{
  if(e.target.matches('input,button,select,a,summary')||e.altKey||e.ctrlKey||e.metaKey)return;
  if(e.code==='Space'){e.preventDefault();toggle()}
  if(e.code==='ArrowLeft'||e.code==='ArrowRight')seek(current+(e.code==='ArrowLeft'?-fps:fps));
};
slider.max=last;slider.oninput=()=>seek(Number(slider.value));
video.onpause=video.onplay=syncButton;
video.onloadedmetadata=()=>{if(waiting!==null)seek(waiting)};
video.onloadeddata=refresh;
video.onseeked=()=>{waiting=null;refresh();syncButton()};
video.onended=()=>{refresh();syncButton()};
video.onerror=fail;
if(video.requestVideoFrameCallback){
  const frame=(_,m)=>{
    if(!failed&&!video.seeking&&!video.paused&&waiting===null){presented=true;paint(index(m.mediaTime),video)}
    video.requestVideoFrameCallback(frame);
  };
  video.requestVideoFrameCallback(frame);
}else video.ontimeupdate=refresh;
map.onload=chart;
map.onerror=()=>{set('mapName','地图暂不可用');$('zoom').disabled=true};
map.src='player/media/map-129.webp';
poster.onload=()=>{if(!presented&&!failed&&waiting===null&&current===0)paint(0,poster)};
poster.src='player/media/poster-129.webp';
window.addEventListener('resize',()=>{chart();progress()});
set('order',task);paint(0);timeLink();
if(video.error)fail();else if(waiting===null)refresh();
})();
