'use strict';
const $=id=>document.getElementById(id);
const labels=['静止锚定','观察周边','探索新区域','为返程留电','停靠补能','返回暂停点','重新获取观测','撤出停滞区域','定位中断，指令归零'];
const reasons=['等待激光惯导的车姿估计，保持静止。','先融合观测，等待可用路径。','沿已见空间选取下一段路线，浅色十字表示当前目标。',
  '按返程代价沿已观测路线回桩。','核对触点、电流和电量变化后再出发。','沿保存的路线前往暂停点，抵达后重新评估余量。',
  '暂停探索，重新确认局部通行条件。','局部探索缺少进展，尝试沿已观察的路径退回。',
  '缺少同期里程计，无法配对定位。已发出停车指令，未核验车体静止。'];
const colors=['#68efcf','#68efcf','#68efcf','#ffbc65','#ffbc65','#ba9aff','#72b5fa','#72b5fa'];
const clock=i=>new Date((i+1)*100).toISOString().slice(14,21);
let run,grid,frame,events,raf,last,position,generation=0;
function layer(d){
  const c=document.createElement('canvas');
  c.width=d.width;c.height=d.height;
  const ctx=c.getContext('2d');
  const pixels=ctx.createImageData(c.width,c.height);
  const palette=[[0,0,0,0],[35,69,82,255],[174,208,216,255]];
  let i=0;
  for(const n of d.grid){
    for(let j=0;j<Math.floor(n/3);j++)pixels.data.set(palette[n%3],4*i++);
  }
  if(i!==c.width*c.height)throw Error('grid');
  ctx.putImageData(pixels,0,0);
  return c;
}
function canvas(id){
  const c=$(id),w=c.clientWidth,h=c.clientHeight,d=Math.min(2,window.devicePixelRatio||1);
  if(c.width!==Math.round(w*d)||c.height!==Math.round(h*d)){
    c.width=Math.round(w*d);c.height=Math.round(h*d);
  }
  const g=c.getContext('2d');
  g.setTransform(d,0,0,d,0,0);
  g.lineWidth=1;g.lineCap='butt';
  g.clearRect(0,0,w,h);
  return [g,w,h];
}
function map(){
  const [g,w,h]=canvas('map'),r=run.trace[frame];
  const follow=$('zoom').getAttribute('aria-pressed')==='true'&&r[0]!==null;
  const k=follow?Math.min(w,h)/11:Math.min((w-8)/run.width,(h-22)/run.height)*10;
  const cx=follow?r[0]/1000:run.ox+run.width/20,cy=follow?r[1]/1000:run.oy+run.height/20;
  const X=m=>w/2+k*(m-cx),Y=m=>h/2-k*(m-cy);
  g.imageSmoothingEnabled=false;
  g.drawImage(grid,X(run.ox),Y(run.oy+run.height/10),run.width*k/10,run.height*k/10);
  const tick=k>14?2:5,step=tick*k;
  g.beginPath();
  for(let x=X(0)%step;x<w;x+=step){g.moveTo(x,0);g.lineTo(x,h)}
  for(let y=Y(0)%step;y<h;y+=step){g.moveTo(0,y);g.lineTo(w,y)}
  g.strokeStyle='#87ccdb1a';g.stroke();
  let color;
  g.lineWidth=3;g.lineJoin='round';g.lineCap='round';
  for(let i=1;i<=frame;i++){
    const p=run.trace[i-1],q=run.trace[i];
    if(p[0]===null||q[0]===null)continue;
    if(color!==colors[q[3]]){
      if(color)g.stroke();
      g.beginPath();g.moveTo(X(p[0]/1000),Y(p[1]/1000));
      color=colors[q[3]];g.strokeStyle=color;
    }
    g.lineTo(X(q[0]/1000),Y(q[1]/1000));
  }
  if(color)g.stroke();
  g.save();g.translate(X(0),Y(0));g.rotate(Math.PI/4);
  g.strokeStyle='#fff';g.lineWidth=2;g.strokeRect(-5,-5,10,10);g.restore();
  if(r[3]===2){
    const x=X(r[13]/100),y=Y(r[14]/100);
    g.strokeStyle='white';g.beginPath();g.moveTo(x-5,y);g.lineTo(x+5,y);
    g.moveTo(x,y-5);g.lineTo(x,y+5);g.stroke();
  }
  if(r[0]!==null){
    g.save();g.translate(X(r[0]/1000),Y(r[1]/1000));g.rotate(-r[2]/1000);
    g.fillStyle=colors[r[3]]+'33';g.beginPath();g.arc(0,0,17,0,2*Math.PI);g.fill();
    g.strokeStyle='#031216';g.lineWidth=2;
    g.beginPath();g.moveTo(13,0);g.lineTo(-8,-8);g.lineTo(-5,0);g.lineTo(-8,8);g.closePath();
    g.fillStyle=colors[r[3]];g.fill();g.stroke();g.restore();
  }
  g.fillStyle='white';g.fillRect(w-12-step,h-16,step,2);
  g.font='12px monospace';g.textAlign='right';g.fillText(tick+' m',w-12,h-22);
}
function graph(){
  const [g,w,h]=canvas('charge'),rows=run.trace;
  const X=i=>8+(w-16)*i/(rows.length-1);
  g.strokeStyle='#365561';
  for(const y of [2,h/2,h-2])g.strokeRect(0,y,w,0);
  g.beginPath();
  rows.forEach((r,i)=>g.lineTo(X(i),h-2-r[4]*(h-4)/10000));
  g.strokeStyle='#63e7cd';g.lineWidth=1.6;g.stroke();
  g.fillStyle='#ffffff';
  g.fillRect(X(frame)-1,0,2,h);
}
function show(i){
  frame=i;
  const r=run.trace[i],cycles=run.cycles;
  const latest=events.findLast(([at])=>at<=i);
  for(const b of $('events').children)b.setAttribute('aria-current',String(+b.value===latest[0]));
  $('seq').textContent='#'+String(i).padStart(5,'0');
  $('phase').textContent=labels[r[3]];
  const lastReturn=cycles.findLastIndex(c=>i>=c[3]);
  const cycle=cycles[lastReturn];
  let why=reasons[r[3]];
  if(cycle&&r[3]===2){
    const gain=r[7]-run.trace[cycle[3]][7];
    why='第 '+(lastReturn+1)+' 次重返后，探索新增 '+gain+' 格。浅色十字表示当前目标。';
  }
  if(cycle&&r[3]===3){
    why='第 '+(lastReturn+1)+' 次重返后，探索新增 '+cycle[4]+' 格。沿已观测路线返航。';
  }
  $('why').textContent=why;
  $('soc').textContent=(r[4]/100).toFixed(1)+' %';
  $('amp').textContent=(r[5]/100).toFixed(2)+' A';
  $('contact').textContent=r[6]?'接通':'断开';
  $('laser').textContent=r[9]+' / '+r[10];
  const filtered=r.length===18;
  $('filtered').hidden=!filtered;
  $('usable').textContent=filtered?r[15]+' / '+r[16]:'';
  $('depthLabel').textContent=filtered?'采样 / 有效深度':'有效深度像素';
  $('depth').textContent=filtered?r[17]+' / '+r[11]:r[11];
  $('area').textContent=r[12]===null?'—':(r[12]/100).toFixed(2)+' m²';
  $('near').textContent=r[7]??'—';$('plans').textContent=r[8]??'—';
  $('clock').textContent=clock(i)+' / '+clock(run.trace.length-1);
  $('seek').value=i;
  $('seek').setAttribute('aria-valuetext',clock(i));
  map();graph();
}
function pause(){
  cancelAnimationFrame(raf);raf=null;$('play').textContent='▶ 播放';
}
function tick(now){
  // A click can fall after this frame's animation timestamp on first paint.
  position+=Math.max(0,now-last)*parseInt($('speed').value,10)/100;
  last=Math.max(now,last);
  const next=Math.min(run.trace.length-1,Math.floor(position));
  if(next!==frame)show(next);
  if(next===run.trace.length-1)pause();
  else raf=requestAnimationFrame(tick);
}
function mount(d){
  // The final hold is a sensor event with no pose, map update or planning counters.
  if(d.terminal)d.trace.push(d.terminal.sample);
  run=d;grid=layer(d);
  $('question').textContent=d.terminal?'定位中断后怎么办？':'补能后还能继续探索吗？';
  $('replay').hidden=false;
  const end=d.trace.length-1,count=d.cycles.length;
  const first=mode=>d.trace.findIndex(r=>r[3]===mode);
  events=[[0,'空图启动']];
  if(count){
    if(count<3)events.push([d.cycles[0][0],'首次返航']);
    d.cycles.forEach(([,current,,rejoin,gain],n)=>{
      events.push([current,'补能 '+(n+1)],[rejoin,'重返 '+(n+1)]);
      if(gain===1){
        const base=d.trace[rejoin][7];
        const at=d.trace.findIndex((r,i)=>i>rejoin&&r[3]===2&&r[7]===base+1);
        if(at>0)events.push([at,'仅 +1 格']);
      }
    });
  }
  else if(d.reason==='missing_critical_receipt')events.push([first(2),'开始探索'],[first(3),'返航'],[first(4),'补能']);
  else events.push([first(2),'开始探索'],[first(6),'重新观测'],[Math.floor(end/2),'途中'],[first(7),'撤回']);
  events=events.filter(([i])=>i>=0).sort((a,b)=>a[0]-b[0]);
  if(d.terminal)events.push([end-1,'最后定位'],[end,'定位中断']);
  else events.push([end,'末帧']);
  $('events').replaceChildren(...events.map(([i,title])=>{
    const button=document.createElement('button');
    button.textContent=title;button.title=clock(i);button.value=i;
    button.onclick=()=>{pause();show(i)};
    return button;
  }));
  const outcome={
    continuity_lost:'缺少定位回执，停车指令已送达，未核验车体静止。',
    '!range_limited_at_dock':'行程余量不足，回桩停止。',
    '!return_reserve':'返航余量低于要求，途中停止，未到桩。',
    missing_critical_receipt:'首次补能期间缺少关键定位回执，任务在桩上中止，未续扫。',
    '!no_progress':'探索未能继续取得进展，任务中止。',
    '!invalid_pose_time_or_energy':'位姿、时间或能量校验未通过，任务中止。'
  };
  const gains=d.cycles.map(c=>c[4]);
  const summary=(count?count+' 次充电，'+d.verified+' 次有效续扫。各轮新增 '+gains.join('、')+' 格。':'')+
    (gains[1]===1?'第二轮仅 +1 格，不能据此认定持续改善。':'')+outcome[d.reason];
  $('recap').textContent=d.capacity+' Wh 模拟电池。'+summary+'仿真里程 '+d.metres.toFixed(2)+' m，水平定位误差 P95 为 '+(100*d.xyP95).toFixed(2)+' cm。';
  if(d.coverage){
    const c=d.coverage;
    $('recap').textContent+='室内标记命中 '+c.rooms+'/'+c.targetRooms+'，近访几何上界 '+
      c.upper.toLocaleString('en-US')+' / '+c.reachable.toLocaleString('en-US')+' 格。';
  }
  $('stop').textContent='BLOCKED　/　'+d.reason.replace(/^!/,'')+'　·　'+(d.terminal?
    '末帧仅展示传感器读数和停车指令，不补算位置':'末尾 '+d.tail+' 帧未与端侧配对，未纳入回放');
  $('data').href=d.id+'.json';$('data').hidden=false;
  $('seek').max=end;
  show(0);
}
async function load(){
  const n=++generation,id=$('run').value;
  $('version').textContent=$('run').selectedOptions[0].parentElement.label;
  pause();run=null;$('replay').hidden=true;$('data').hidden=true;
  $('loading').hidden=false;$('loading').textContent='正在核对记录…';
  try{
    const response=await fetch(id+'.json');
    if(!response.ok)throw Error('packet');
    const bytes=await response.arrayBuffer();
    const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
    if(hash!==hashes[id])throw Error('hash');
    if(n!==generation)return;
    mount(JSON.parse(new TextDecoder().decode(bytes)));
    $('loading').hidden=true;
  }catch{
    if(n!==generation)return;
    run=null;$('replay').hidden=true;$('data').hidden=true;
    $('loading').textContent='本次记录缺失或无法核对。请通过 HTTPS 重新加载，或切换试次。';
  }
}
const hashes={
  atlas16:'2238a913625a7a7263a82d67000dee0a5a34208cb059fff9397616ba4e2708ef',
  cycle33:'7a661faa65db4c09107271e5ad30ca20960fbfb512c105e31477ba5c7579c904',
  cycle30:'ca72b0324a3471d5d83f1f46de32ffc0af0ece9a3c9afc1d3fa7fa98bbf6c56a',
  cycle31:'05367ce6593d2fd0025fef9197a388d037343ef097f6494089f42bb5413556f7',
  cycle32:'f636dd3f171e09ac5956ca94cc86952a59f4b393fcaafc78c21b9a82ba8ec46e',
  cycle26:'1adbb5fd907ff5b3400d879ec2a3b1fc635745a405c79fd76dcabecec458881e',
  cycle27:'f0e3325149b25aae0d7d838300498a7afa9355cca5ebcfe0dd18c0dfd1ffec7c',
  cycle16:'e0934d899b6a96d874f0e75729875df4a61d8aab7036fd730fd8e5c539b87dea',
  cycle17:'705adb2ff05fd1dc7d26b01ad1d874c4b83be82ae1f834addb82a092e54efbca',
  cycle18:'ac53350eaeb4cda65bbee58595d8527b8f0313ed1c6d770bf3b1a96547f6308d',
  cycle19:'f5010cf9a21b6030f4960102e2f79d13b147a74874ca7926a3d6257dfbe5b2fc',
  atlas10:'7824b82a83a676215d22e3cb7453fd7cd88047b03608d6ea61e80cece2f24dfc',
  atlas11:'643de1adca2a720893f77d1d2b6c637d995409762034476e4ba4ea3ef4610526'
};
$('run').onchange=load;
$('play').onclick=()=>{
  if(raf)return pause();
  if(frame===run.trace.length-1)show(0);
  position=frame;last=performance.now();$('play').textContent='Ⅱ 暂停';
  raf=requestAnimationFrame(tick);
};
$('seek').oninput=()=>{pause();show(+$('seek').value)};
$('zoom').onclick=()=>{
  const follow=$('zoom').getAttribute('aria-pressed')!=='true';
  $('zoom').setAttribute('aria-pressed',String(follow));
  $('zoom').textContent=follow?'全图':'局部跟随';map();
};
document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
window.addEventListener('resize',()=>{if(run){map();graph()}});
load();
