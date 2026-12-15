import {display} from './scene.js';

const $=id=>document.getElementById(id);
const read=(id,text)=>$(id).textContent=text;
const clock=s=>[Math.floor(s/60),Math.floor(s%60)].map(v=>String(v).padStart(2,'0')).join(':');
const pick=(a,t,key=e=>e.t)=>{
  let l=0,r=a.length;
  while(l<r){const m=(l+r)>>1;if(key(a[m])<=t)l=m+1;else r=m}
  return l-1;
};
const rowTime=row=>row[0];
function ctx(id){
  const c=$(id),ratio=Math.min(2,window.devicePixelRatio);
  const w=c.clientWidth,h=c.clientHeight;
  if(c.width!==Math.round(w*ratio)||c.height!==Math.round(h*ratio)){
    c.width=Math.round(w*ratio);c.height=Math.round(h*ratio);
  }
  const g=c.getContext('2d');
  g.setTransform(ratio,0,0,ratio,0,0);g.clearRect(0,0,w,h);return {g,w,h};
}

let range=10;
function radar(scan){
  const {g,w,h}=ctx('radar'),s=Math.min(w,h)*.46;
  g.translate(w/2,h/2);
  g.strokeStyle='#224953';g.lineWidth=1;
  for(let i=1;i<=4;i++){
    g.beginPath();g.arc(0,0,s*i/4,0,Math.PI*2);g.stroke();
  }
  g.beginPath();g.moveTo(-w/2,0);g.lineTo(w/2,0);g.moveTo(0,-h/2);g.lineTo(0,h/2);g.stroke();
  if(!scan){read('scan','测距缺失');return}
  const raw=atob(scan[1]);let min=Infinity;
  for(let i=0;i<360;i++){
    const r=(raw.charCodeAt(2*i)+256*raw.charCodeAt(2*i+1))/1000;
    if(!r)continue;
    min=Math.min(min,r);
    const a=(i-180)*Math.PI/180,k=Math.min(r/range,1)*s;
    const x=-Math.sin(a)*k,y=-Math.cos(a)*k;
    g.strokeStyle='#48ffd426';g.beginPath();g.moveTo(0,0);g.lineTo(x,y);g.stroke();
    if(r<=range){g.fillStyle=r<1?'#ffb159':'#82ffe4';g.fillRect(x-1.25,y-1.25,2.5,2.5)}
  }
  g.fillStyle='#fff';g.beginPath();g.moveTo(0,-8);g.lineTo(-5,6);g.lineTo(0,3);g.lineTo(5,6);g.fill();
  read('scan',Number.isFinite(min)?'最近 '+min.toFixed(2)+' m':'无有效回波');
}
function plot(d,t,stops){
  const {g,w,h}=ctx('chart'),x=time=>w*time/d.duration;
  for(let y=0;y<4;y++){g.fillStyle='#173641';g.fillRect(0,y*h/4,w,1)}
  g.strokeStyle='#60eed3';g.lineWidth=1.6;g.beginPath();
  for(const [time,,,,,error] of d.trail){
    if(error!=null)g.lineTo(x(time),h-2-error*9*h);
  }
  g.stroke();g.fillStyle='#081b2299';g.fillRect(x(t),0,w-x(t),h);
  for(const e of stops){
    g.fillStyle='#ffb172';g.fillRect(x(e.t)-1,3,2,h-3);
  }
}
function inspect(e){
  const g=$('crop').getContext('2d');
  e.crop.forEach((r,y)=>[...r].forEach((c,x)=>{
    g.fillStyle=({'#':'#d9e9e9','?':'#10212a','R':'#ffad57','.':'#318d87'})[c];
    g.fillRect(x*14,y*14,13,13);
  }));
  const a=e.diagnosis;
  read('diagnosis',clock(e.t)+' · 模型建议重规划，耗时 '+(a.latencyMs/1000).toFixed(2)+' 秒，超过当时 '+(a.windowMs/1000).toFixed(2)+' 秒的窗口。本次离线分析未参与控制。');
  for(const id of ['block1','block2'])$(id).setAttribute('aria-pressed',$(id).dataset.t===String(e.t));
}
function reasoning(event,choice,route){
  const stopped=event?.kind==='blocked';
  const current=!!route&&choice;
  read('engine',stopped?'已撤销 · 等待新观测':!current?
    (event?.kind==='finish'?'任务核验通过':event?.kind==='arrive'?'到站核验':'等待规划'):
    choice.source==='roam_coverage'?(choice.sector==='opening'?'ROAM · 寻找开口':'ROAM · 探索边界'):
    choice.source==='roam_verified_reuse'?'旧路线重新核验':choice.key.includes('/resume/')?'ROAM · 重规划':'ROAM · 全局规划');
  read('revision',current?'r'+choice.revision+' · '+Math.round(choice.scanAgeMs)+' ms':'—');
  read('target',current?route.at(-1).map(x=>x.toFixed(2)).join(' / '):'—');
  read('direct',current?(choice.direct?'直线可行':'直线未通过'):stopped?'旧路线失效':'—');
  $('direct').dataset.no=String(stopped||!!current&&!choice.direct);
  read('elapsed',current?choice.planningMs.toFixed(2)+' ms':'—');
}
function explain(e,choice){
  if(!e)return ['正在同步传感器','在 G8 门内启动，初始地图为空。'];
  if(e.kind==='finish'&&e.state==='SUCCEEDED')return e.op==='navigation'
    ?['已返航 · 两个地标均到达','已停回 G8，最终距起点 3.47 厘米。两次受阻均恢复，未记录碰撞。']
    :['建图完成','保存已观测的地图，转交导航。'];
  if(e.kind==='blocked')return ['通路受阻 · 已停稳','新观测否决旧路线，停止当前动作。下方可查看此刻的二维局部图。'];
  if(e.kind==='restart')return ['重启后续办',e.detail+'，核对执行状态后继续返航。'];
  if(e.kind==='plan'){
    if(e.source==='roam_coverage')return ['探索第 '+(Number(e.op.split('/').pop())-1)+' 段 · 选择新视点',(choice.sector==='opening'?'发现可通过的开口':'选择已知与未知区域的边界')+'，附近有 '+choice.unknown+' 个潜在未知格。'+(choice.direct?'可直达，':'直线未通过，沿已核验通道')+'计划走 '+choice.lengthM.toFixed(2)+' 米。'];
    if(e.linked_operations)return ['复用已走过的路线','从建图轨迹提取 '+e.linked_operations.length+' 段路径，用当前观测重新检查。通路改变时仍会停止。'];
    if(e.label==='重新规划')return ['ROAM 重新规划','在更新的栅格上重算通道，保留原任务目标。'];
    return ['导航至下一地标','用刚刚建好的地图规划路径。'];
  }
  return [e.label,e.detail];
}
async function asset(url,kind){
  const r=await fetch(url);
  if(!r.ok)throw Error(url+' 未加载');
  return r[kind]();
}
async function boot(){
  const [d,bytes,log]=await Promise.all([asset('mission.json','json'),asset('cloud.bin','arrayBuffer'),asset('decisions.json','json')]);
  const plans=d.events.filter(e=>e.kind==='plan');
  if(d.run!==log.run||plans.length!==log.decisions.length||
     plans.some((e,i)=>e.t!==log.decisions[i].t||e.op!==log.decisions[i].op||
       e.source!==log.decisions[i].source))throw Error('决策记录不匹配');
  if(d.run!=='142'||d.summary.cloudPoints*10!==bytes.byteLength)throw Error('数据与运行身份不符');
  if(crypto.subtle){
    const hash=await crypto.subtle.digest('SHA-256',bytes);
    if(Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('')!==d.files['cloud.bin'].sha256)
      throw Error('点云校验失败，请刷新页面');
  }
  let draw=()=>{};
  try{draw=display($('map'),d,bytes);$('message').hidden=true}
  catch(e){read('message',e.message);document.querySelector('.switch').hidden=true}
  const video=$('camera'),events=d.events,blocks=events.filter(e=>e.kind==='blocked');
  const steps=[...events,...d.transits.map(r=>({...r,kind:'portal',op:'门线核验',label:(r.direction==='out'?'离开 ':'进入 ')+r.building,
    detail:'通过门线，仿真几何余量 '+r.marginM.toFixed(2)+' 米。'})),
    {kind:'outage',t:d.outage.t,op:'定位观测',label:'短时失去卫星定位',detail:'注入 4 秒失锁，保持局部里程计。'},
    {kind:'restore',t:d.outage.t+d.outage.duration,op:'定位观测',label:'停止注入失锁',detail:'等待卫星观测满足重接条件。'}].sort((a,b)=>a.t-b.t);
  const chapters={mapping:['空图出发',0],outside:['出楼',d.transits[0].t],indoor:['进 G4',d.transits[1].t],
    return:['复用',events.find(e=>e.linked_operations).t],blocked:['受阻',blocks[0].t],
    restart:['重启',events.find(e=>e.kind==='restart').t],finish:['到站',events.at(-1).t]};
  $('seek').max=d.duration;read('end',' / '+clock(d.duration));read('limit','10 cm');
  read('order',d.instruction);
  let prior=-1,active=-2,state,preview=false,dirty=true,t=0;
  function paint(){
    const now=Math.min(video.currentTime,d.duration);
    const tick=Math.floor(now*10+.00001);
    if(!dirty&&prior===tick){draw(state,false);return}
    prior=tick;t=now;dirty=false;
    const index=pick(d.trail,t,rowTime),row=d.trail[index];
    const scan=d.scans[pick(d.scans,t,rowTime)],frame=d.frames[pick(d.frames,t)];
    const image=d.frames[pick(d.frames,Math.floor(t*5+.00001)/5)];
    const count=frame?frame.offset+frame.count:0;
    const last=pick(steps,t),e=steps[last];
    let route=null;
    for(let j=last;j>=0;j--){
      const item=steps[j];
      if(['blocked','arrive','finish'].includes(item.kind))break;
      if(item.path){route=item.path;break}
    }
    if(last!==active){
      active=last;
      const choice=log.decisions[pick(log.decisions,t)];
      reasoning(e,choice,route);
      for(const b of $('decisions').children)b.setAttribute('aria-pressed',!!route&&Number(b.dataset.t)===choice?.t);
      const [title,desc]=explain(e,choice);
      read('op',(e?.op||'G8')+'　/　'+clock(e?.t||0));read('event',title);read('desc',desc);
      if(e?.crop)inspect(e);
    }
    $('missing').hidden=!!image&&!video.seeking;
    read('match',frame?'本帧 RGB '+frame.rgb+' / '+frame.count+' 点':'等待首帧');
    read('sample',image?'RGB · '+image.sample.toFixed(2)+' s':'等待 RGB');
    read('total',clock(t)+'　'+count.toLocaleString('en-US')+' 点');
    read('place',({INDOOR_ODOM_HOLD:'室内里程计',RTK_FIXED:'RTK 固定解',GNSS_REACQUIRING:'卫星重接',GNSS_HOLD:'里程计保持'})[row[4]]||row[4]);
    read('speed',Math.abs(row[7]).toFixed(2)+' m/s');
    read('travel',row[6].toFixed(2)+' m');
    read('xy',row[1].toFixed(2)+' / '+row[2].toFixed(2)+' m');
    read('error',row[5]==null?'—':(100*row[5]).toFixed(2)+' cm');
    read('time',clock(t));$('seek').value=t;
    radar(scan&&t-scan[0]<.21?scan:null);plot(d,t,[...blocks,events.find(e=>e.kind==='restart')]);
    state={row,index,count,route,frame};draw(state,true);
  }
  function frame(){paint();requestAnimationFrame(frame)}
  function button(){read('play',preview?'▶ 从头播放':video.paused?'▶ 播放':'Ⅱ 暂停')}
  function jump(value,initial=false){
    video.pause();preview=initial;
    video.currentTime=Math.max(0,Math.min(d.duration,value));
    dirty=true;paint();button();
  }
  for(const [name,[label,time]] of Object.entries(chapters)){
    const b=document.createElement('button');b.textContent=label;b.dataset.at=name;
    b.onclick=()=>{jump(time+.01);history.replaceState(null,'','?at='+name)};
    $('jumps').append(b);
  }
  for(const entry of log.decisions){
    const b=document.createElement('button');
    b.dataset.t=entry.t;
    const name=entry.source==='roam_verified_reuse'?'复用':entry.source==='roam_coverage'?
      (entry.sector==='opening'?'开口':'探索'):entry.key.includes('/resume/')?'重算':'规划';
    const title=document.createElement('b');
    title.textContent=clock(entry.t)+' · '+name;
    const fact=document.createElement('span');
    fact.textContent='r'+entry.revision+' · '+entry.lengthM.toFixed(2)+' m';
    b.append(title,fact);
    b.onclick=()=>{
      jump(entry.t+.01);
      document.querySelector('.stage').scrollIntoView({behavior:'instant',block:'start'});
    };
    $('decisions').append(b);
  }
  blocks.forEach((e,i)=>{
    const b=$('block'+(i+1));b.dataset.t=e.t;
    b.onclick=()=>{jump(e.t+.01);inspect(e)};
  });
  inspect(blocks[0]);
  $('play').onclick=()=>{
    if(video.paused){
      if(preview||video.ended)jump(0);
      video.play().catch(()=>read('play','▶ 重试'));
    }else video.pause();
  };
  $('range').onclick=()=>{range=range===10?4:10;read('range',range+' m');dirty=true};
  $('prev').onclick=()=>jump((steps[pick(steps,t-.15)]?.t||0)+.01);
  $('next').onclick=()=>jump((steps[pick(steps,t+.02)+1]?.t||d.duration)+.01);
  $('seek').oninput=e=>jump(+e.target.value);
  $('rate').onchange=()=>video.playbackRate=parseFloat($('rate').value);
  window.addEventListener('resize',()=>dirty=true);
  video.onplay=video.onpause=button;
  video.onseeked=()=>dirty=true;
  video.onloadedmetadata=()=>{
    $('play').disabled=$('seek').disabled=false;
    $('rate').onchange();
    const key=new URLSearchParams(location.search).get('at');
    const selected=Object.prototype.hasOwnProperty.call(chapters,key);
    jump(selected?chapters[key][1]+.01:chapters.return[1]+.2,!selected);
    frame();
  };
  video.onerror=()=>{read('missing','视频未加载，请使用下方完整录像');$('missing').hidden=false};
  video.src='camera.mp4';
}
async function endurance(){
  const record=await asset('endurance.json','json');
  if(record.id!==146||!record.passed||!record.local.loopback||record.laps!==7)throw Error('未通过长程复核');
  const player=$('long');
  read('durations',record.distanceM.toFixed(2)+' 米 · '+record.visits+' 次穿门 · 返航偏差 '+(100*record.finalM).toFixed(2)+' 厘米。');
  const labels={blocked:'停稳',replan:'模型建议重算',wait:'模型建议等待',resume:'恢复',restart:'重启',finish:'完成'};
  for(const e of record.chapters){
    if(!labels[e.kind]||e.op==='mapping')continue;
    const b=document.createElement('button');
    b.textContent=clock(e.t)+' '+labels[e.kind];
    b.onclick=()=>{
      videoPause();
      player.currentTime=Math.max(0,e.t-1);
      player.play().catch(()=>{});
    };
    $('moments').append(b);
  }
}
function videoPause(){for(const v of document.querySelectorAll('video'))v.pause()}
for(const v of document.querySelectorAll('video'))v.addEventListener('play',()=>{
  for(const other of document.querySelectorAll('video'))if(other!==v)other.pause();
});
endurance().catch(()=>read('durations','时间索引未加载，可直接查看下方录像。'));
boot().catch(e=>{$('message').hidden=false;read('message',e.message+' · 下方可打开完整录像')});
