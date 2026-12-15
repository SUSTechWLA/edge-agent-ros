'use strict';
// Two cameras are packed into a single video frame. Only the decoded picture
// advances the dashboard. Seeking never initiates a task or requests a service.
const $ = id => document.getElementById(id);
const film = $('film');
const deck = $('deck');
const slider = $('seek');
const plan = new Image();
let failed = false;

function fail(text) {
  failed = true;
  film.pause();
  deck.hidden = $('stages').hidden = true;
  $('failure').textContent = text + ' 请刷新页面重试。';
  $('failure').hidden = false;
}

function replay(run) {
  if (!run || run.schema !== 'edge.office.delivery.v1') return fail('缺少配送记录。');
  const {samples:rows, fps, events} = run;
  const at = (kind,n=0) => events.filter(e=>e.kind===kind)[n].at;
  const load = at('load'), verify = at('recipient_verified'), unload = at('unload');
  const closed = at('closure'), stopped = at('stopped'), detour = at('replanned');
  const arrival = at('handoff_complete'), finish = at('finish');
  const stages = [
    ['pickup','东楼取件',load], ['exit','按门出楼',at('door_start')],
    ['detour','封路改道',closed], ['entry','进入西楼',at('door_start',1)],
    ['handoff','核对交接',verify], ['return','空载返程',at('door_start',2)],
    ['home','重返东楼',at('door_start',3)], ['finish','任务结束',finish]
  ];
  const clock = i => {
    const tenths = Math.round(rows[i][0]*10);
    const pad = n => String(n).padStart(2,'0');
    return pad(Math.floor(tenths/600))+':'+pad(Math.floor(tenths/10)%60)+'.'+tenths%10;
  };
  let frame = -1, pending = 0, swapped = false, full = false;
  const chapters = stages.map(([id,name,i])=>{
    const button = document.createElement('button');
    button.id='go-'+id;
    const stamp = document.createElement('small');
    stamp.textContent = clock(i);
    button.append(stamp,name);
    button.onclick = () => jump(i,id);
    $('stages').append(button);
    return button;
  });
  function fromAddress() {
    const slug = location.hash.slice(1);
    const stage = stages.find(s=>s[0]===slug);
    const match = /^frame-(\d+)$/.exec(slug);
    $('retired').hidden = !slug || !!stage || !!match;
    return stage ? stage[2] : match ? Math.min(Number(match[1]),finish) : slug ? load : 0;
  }
  pending = fromAddress();
  slider.max=finish;
  $('total').textContent='/ '+clock(finish);
  function jump(i, id) {
    if (failed) return;
    film.pause();
    pending = Math.max(0, Math.min(i,finish));
    if(id) {
      $('retired').hidden=true;
      try {history.replaceState(null,'','#'+id)} catch { /* local read-only URL */ }
    }
    deck.setAttribute('aria-busy','true');
    $('sync').hidden=false;
    $('play').disabled=true;
    slider.value = pending;
    if(film.readyState>=1) film.currentTime=(pending+.25)/fps;
  }
  function step(n) {
    const i = Math.min(finish,Math.max(0,(pending ?? frame)+n));
    jump(i,'frame-'+i);
  }
  slider.oninput = () => jump(+slider.value,'frame-'+slider.value);
  $('back').onclick = () => step(-1);
  $('next').onclick = () => step(1);
  window.addEventListener('hashchange',()=>jump(fromAddress()));
  $('rate').onchange=()=>{film.playbackRate=+$('rate').value};
  $('play').onclick=async()=>{
    if(!film.paused) return film.pause();
    if(frame===finish) {
      jump(0,'frame-0');
      return;
    }
    try { await film.play() } catch(e) {
      if(e.name!=='AbortError') fail('浏览器无法播放这条视频。');
    }
  };
  film.onplay=()=>{$('play').textContent='Ⅱ 暂停'};
  film.onpause=()=>{$('play').textContent=frame===finish?'↺ 回首帧':'▶ 播放'};
  $('swap').onclick=()=>{
    swapped=!swapped;
    $('camera').textContent=swapped?'车载视角':'随行视角';
    $('other').textContent=swapped?'随行视角':'车载视角';
    if(frame>=0 && !film.seeking && pending===null) paint();
  };
  $('scale').onclick=()=>{
    full=!full;
    $('scale').setAttribute('aria-pressed',String(full));
    $('scale').textContent=full?'跟随':'全程';
    chart();
  };
  if(!deck.requestFullscreen) $('expand').hidden=true;
  $('expand').onclick=async()=>{
    try {
      if(document.fullscreenElement) await document.exitFullscreen();
      else await deck.requestFullscreen();
    } catch { $('expand').hidden=true }
  };
  // Keep the exact paused pixels when swapping views even if the decoder has advanced.
  const pair=document.createElement('canvas');
  pair.width=1920;pair.height=540;
  function paint() {
    for(const [id,right] of [['mainView',swapped],['inset',!swapped]]) {
      $(id).getContext('2d').drawImage(pair,right?960:0,0,960,540,0,0,960,540);
    }
  }

  function chart() {
    if (frame<0 || !plan.naturalWidth || failed) return;
    const canvas=$('map'), c=canvas.getContext('2d');
    const w=canvas.clientWidth, h=canvas.clientHeight;
    if(!w||!h)return;
    const dpr=Math.min(2,devicePixelRatio||1);
    if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)) {
      canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
    }
    c.setTransform(dpr,0,0,dpr,0,0);
    const [,x,y,angle]=rows[frame];
    const scale=full?Math.min(w/172,h/84):Math.max(w/50,h/28);
    function axis(x,edge,size) {
      return size<edge*scale? Math.min(0, Math.max(size-edge*scale,size/2-x*scale)) : (size-edge*scale)/2;
    }
    const l=axis(x,172,w), top=axis(y,84,h);
    const pt=([a,b])=>[l+a*scale,top+b*scale];
    c.fillStyle='#07151e';c.fillRect(0,0,w,h);
    c.drawImage(plan,l,top,172*scale,84*scale);
    c.fillStyle='rgba(3,18,27,.32)'; c.fillRect(0,0,w,h);
    if(frame>=closed) {
      const [[a,b],[d,e]]=run.closure.map(pt);
      c.fillStyle='#ff79275c';c.strokeStyle='#ffb174';c.lineWidth=2;
      c.fillRect(a,b,d-a,e-b);c.strokeRect(a,b,d-a,e-b);
    }
    c.lineJoin=c.lineCap='round';
    function line(points,color,dashed=false) {
      c.beginPath();
      points.forEach((p,i)=>i?c.lineTo(...pt(p)):c.moveTo(...pt(p)));
      c.setLineDash(dashed?[5,6]:[]);
      c.strokeStyle='#07161ca8';c.lineWidth=5;c.stroke();
      c.strokeStyle=color;c.lineWidth=dashed?1.8:2.6;c.stroke();
      c.setLineDash([]);
    }
    if(frame<at('observe',1))line(frame<detour?run.original:run.detour,'#fff',true);
    const track=rows.slice(0,frame+1).map(r=>[r[1],r[2]]);
    if(frame>arrival) {
      line(track.slice(0,arrival+1),'#469e94');
      line(track.slice(arrival),'#65ffdb');
    }else line(track,'#65ffdb');
    for(const [coords,label] of [[run.pickup,'东楼'],[run.delivery,'西楼']]){
      const [u,v]=pt(coords);
      if(u<0||u>w||v<0||v>h)continue;
      c.fillStyle='#06202ae8';c.fillRect(u-18,v+12,36,20);
      c.fillStyle='#fff';c.textAlign='center';c.font='12px system-ui';c.fillText(label,u,v+26);
      c.beginPath();c.arc(u,v,4,0,7);c.fill();
    }
    c.save();c.translate(...pt([x,y]));c.rotate(-angle);
    c.fillStyle='#003b45';c.strokeStyle='#66ffdc';c.lineWidth=2;
    c.beginPath();c.arc(0,0,9,0,7);c.fill();c.stroke();
    c.fillStyle='white';c.beginPath();c.moveTo(7,0);c.lineTo(-4,-5);c.lineTo(-2,0);c.lineTo(-4,5);c.fill();
    c.restore();
  }
  new ResizeObserver(chart).observe($('map'));
  plan.onload=chart;
  plan.onerror=()=>fail('本次工单的路线图加载失败。');
  plan.src='media/office-map.webp';

  function summary(i) {
    if(i===finish)return ['已返岗','资料已交接，机器人空载停在东楼前台。'];
    for(let j=0;j<4;j++) {
      if(i<at('door_start',j)||i>=at('door_closed',j))continue;
      const name=['东楼出口','西楼入口','西楼出口','东楼入口'][j];
      if(i<at('door_opened',j))return [name,'停稳后按下触板，撤回手臂，等待双扇门打开。'];
      if(i<at('door_clear',j))return [name,'开度已确认，机器人通过门区。'];
      return [name,'车尾已经通过，门扇可以关闭。'];
    }
    if(i<load)return ['等待装件','驶向东楼前台，由工作人员把资料包放进中层托盘。'];
    if(i<at('door_start'))return ['已装件','资料包已装好，前往东楼出口。'];
    if(i<closed)return ['运输中','沿室外道路前往西楼。资料包仍在托盘内。'];
    if(i<stopped)return ['正在制停','收到临时封路通知，停止沿原计划前进。'];
    if(i<detour)return ['已停车','等待重新规划，不能穿过橙色封闭区。'];
    if(i<at('door_start',1))return ['改道通行','新路线绕过封闭区，继续驶向西楼入口。'];
    if(i<verify)return ['等待核验','驶向西楼前台，核对资料编号、收件岗位和接收确认。'];
    if(i<unload)return ['确认收件','西楼行政值班岗已确认 A5-031。资料仍在车上，等待取件。'];
    if(i<arrival)return ['资料已取走','托盘已空，等待交接结束。'];
    if(i<at('door_start',2))return ['完成交接','收件确认和卸载均已记录，驶向西楼出口。'];
    if(i<at('door_start',3))return ['空载返程','沿室外道路返回东楼，绕开仍在封闭的路段。'];
    return ['返回前台','已进入东楼，前往前台停车返岗。'];
  }
  function display(i) {
    if(failed || film.readyState<2 || film.seeking || i<0 || i>finish)return;
    if(pending!==null && pending!==i)return;
    if(frame===i && pending===null)return;
    frame=i;pending=null;
    const [, , , , speed,mileage,gap]=rows[i];
    pair.getContext('2d').drawImage(film,0,0);
    paint();chart();
    $('sync').hidden=true;
    deck.setAttribute('aria-busy','false');
    deck.dataset.frame=i;
    $('play').disabled=false;
    if(film.paused)$('play').textContent=i===finish?'↺ 回首帧':'▶ 播放';
    slider.value=i;
    slider.setAttribute('aria-valuetext',clock(i));
    $('clock').textContent=clock(i);
    $('miles').textContent=mileage.toFixed(2);
    $('speed').textContent=Math.abs(speed).toFixed(2);
    $('load').textContent=i>=load&&i<unload?run.cargo_g:0;
    $('gap').textContent=gap<0?'—':gap.toFixed(2);
    let stage=0;
    while(stage+1<stages.length && i>=stages[stage+1][2])stage++;
    $('step').textContent=stages[stage][1];
    chapters.forEach((b,j)=>b.setAttribute('aria-current',String(j===stage)));
    [$('status').textContent,$('detail').textContent]=summary(i);
  }
  film.onerror=()=>fail('本次工单的视频加载失败。');
  film.onloadedmetadata=()=>{
    if(film.videoWidth!==1920 || film.videoHeight!==540 || Math.abs(film.duration*fps-rows.length)>.1)
      return fail('视频与本次工单的时间轴不匹配。');
    jump(pending);
  };
  const current=()=>display(Math.min(finish,Math.floor(film.currentTime*fps)));
  film.onseeked=current;
  film.onended=()=>display(finish);
  if(film.requestVideoFrameCallback){
    const update=(_now,meta)=>{
      if(!film.paused) display(Math.round(meta.mediaTime*fps));
      if(!failed) film.requestVideoFrameCallback(update);
    };
    film.requestVideoFrameCallback(update);
  } else {
    const tick=()=>{ if(!film.paused){current();requestAnimationFrame(tick)} };
    film.addEventListener('playing',tick);
  }
  film.src='media/office.mp4';
}
try {replay(window.officeRun)} catch {fail('回放数据不完整。')}
