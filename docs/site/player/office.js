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
  for (const id of ['deck','stages','topics','inspection','comparison']) $(id).hidden=true;
  $('failure').textContent = text + ' 请刷新页面重试。';
  $('failure').hidden = false;
}

function replay(run) {
  if (!run || run.schema !== 'edge.office.delivery.v1') return fail('缺少配送记录。');
  const {samples:rows, fps, events} = run;
  if (!Array.isArray(rows) || !rows.length || !Array.isArray(events) ||
      rows.some((r,i)=>!Array.isArray(r)||r.length!==7||!r.every(Number.isFinite)||(i>0 && r[0]<=rows[i-1][0])) ||
      events.some((e,j)=>!Number.isInteger(e.at)||!rows[e.at]||(j>0 && e.at<=events[j-1].at))) {
    return fail('无法核对工单的事件与采样时刻。');
  }
  const at = (kind,n=0) => events.filter(e=>e.kind===kind)[n].at;
  const load = at('load'), verify = at('recipient_verified'), unload = at('unload');
  const closed = at('closure'), stopped = at('stopped'), detour = at('replanned');
  const arrival = at('handoff_complete'), finish = at('finish');
  if (finish!==rows.length-1 || ![0,1,2,3].every(j=>['door_start','door_opened','door_crossing']
        .every(name=>rows[at(name,j)][6]>=0))) return fail('工单的开度证据不完整。');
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
    $('play').disabled=$('pin').disabled=true;
    if(anchor!==null)$('comparison').setAttribute('aria-busy','true');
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

  // These are questions about this recorded job. A click can only seek the decoder.
  // Compare in simulation time, not the non-uniform timeline of the encoded movie.
  const stamp = i => rows[i][0];
  const span = (a,b) => (stamp(b)-stamp(a)).toFixed(1);
  const speed = i => Math.abs(rows[i][4]);
  const grams = i => i>=load && i<unload ? run.cargo_g : 0;
  const separation = i => rows[i][6]<0 ? null : rows[i][6];
  const doorway = ['东楼出口','西楼入口','西楼出口','东楼入口'];
  const trigger = [closed,at('door_start'),verify];
  const cases = ['road','door','receipt'];
  let review = '', selected = [], original = false, anchor = null;
  $('order').textContent = run.task;
  function evidence(i) {
    const gate = doorway.findIndex((_,j) => i>=at('door_start',j) && i<=at('door_closed',j));
    const key = gate>=0 ? 'door'+gate : i>=verify && i<at('door_start',2) ? 'receipt' : 'road';
    if (review!==key) {
      review=key;
      let question, why;
      if (gate>=0) {
        const start=at('door_start',gate), open=at('door_opened',gate), through=at('door_crossing',gate);
        question=doorway[gate]+' · 什么时候能过门？';
        why='先驻车按门，等开度确认后再通过。从启动门控到开度确认用了 '+span(start,open)+' 秒。';
        selected=[[start,'启动门控',separation(start).toFixed(2)+' m'],
          [open,'开度确认',separation(open).toFixed(2)+' m'],
          [through,'通过门区',speed(through).toFixed(2)+' m/s']];
      } else if (key==='receipt') {
        question='收件人确认，资料就算交付了吗？';
        why='核对包号、岗位和接收确认后，资料仍在车上。'+span(verify,unload)+' 秒后卸件，空托盘再等 '+span(unload,arrival)+' 秒完成交接。';
        selected=[[verify,'确认收件',grams(verify)+' g'],[unload,'模拟卸件',grams(unload)+' g'],
          [arrival,'交接完成',grams(arrival)+' g']];
      } else {
        question='接到封路通知，何时才改道？';
        why='制停用了 '+span(closed,stopped)+' 秒，前行 '+(rows[stopped][5]-rows[closed][5]).toFixed(2)+' 米。驻留 '+span(stopped,detour)+' 秒，车速保持在 0.03 m/s 以内才重算。';
        selected=[[closed,'封路通知'],[stopped,'进入驻留'],[detour,'重算路线']]
          .map(([n,label])=>[n,label,speed(n).toFixed(3)+' m/s']);
      }
      $('question').textContent=question;
      $('why').textContent=why;
      cases.forEach(id=>$(id).setAttribute('aria-pressed',String(key.startsWith(id))));
      $('moments').replaceChildren(...selected.map(([n,name,value])=>{
        const b=document.createElement('button');
        const t=document.createElement('small'), metric=document.createElement('strong');
        t.textContent=clock(n);
        metric.textContent=value;
        b.dataset.frame=n;
        b.append(t,name,metric);
        b.title='跳至 '+clock(n)+' · '+name;
        b.onclick=()=>jump(n,'frame-'+n);
        return b;
      }));
      $('inspection').hidden=$('topics').hidden=false;
    }
    selected.forEach(([n],j)=>{
      const b=$('moments').children[j];
      if ((b.getAttribute('aria-current')==='true')!==(i===n)) b.setAttribute('aria-current',String(i===n));
    });
  }
  cases.forEach((id,i)=>$(id).onclick=()=>jump(trigger[i],['detour','exit','handoff'][i]));
  $('prior').onclick=()=>{
    original=!original;
    $('prior').textContent=original?'隐藏原计划':'叠加原计划';
    $('prior').setAttribute('aria-pressed',String(original));
    chart();
  };

  const measures=[
    ['里程 m',i=>rows[i][5],2],['车速 m/s',speed,3],['载荷 g',grams,0],['门净宽 m',separation,2]
  ].map(([name,read,digits])=>{
    const row=document.createElement('tr');
    const label=document.createElement('th');
    label.scope='row';label.textContent=name;
    row.append(label);
    const cells=Array.from({length:3},()=>row.insertCell());
    $('measures').append(row);
    return {read,digits,cells};
  });
  function still(id) {
    // Both previews always use the left (follow) half of the last decoded pair.
    $(id).getContext('2d').drawImage(pair,0,0,960,540,0,0,480,270);
  }
  function compare() {
    if(anchor===null)return;
    still('after');
    $('comparison').setAttribute('aria-busy','false');
    $('now').textContent=clock(frame);
    const next=events.find(e=>e.at>frame);
    $('advance').disabled=!next;
    $('advance').title=next?'跳至 '+clock(next.at):'已到最后一帧';
    $('elapsed').textContent=anchor===frame ? '已固定。点另一个时刻，或拖动进度条。' :
      '当前画面比基准'+(frame>anchor?'晚 ':'早 ')+span(Math.min(frame,anchor),Math.max(frame,anchor))+' 秒';
    for(const {read,digits,cells} of measures) {
      const a=read(anchor), b=read(frame);
      const diff=a===null||b===null ? null : +(b-a).toFixed(digits);
      cells[0].textContent=a===null?'—':a.toFixed(digits);
      cells[1].textContent=b===null?'—':b.toFixed(digits);
      cells[2].textContent=diff===null?'—':(diff>0?'+':'')+diff.toFixed(digits);
    }
  }
  $('pin').onclick=()=>{
    if(frame<0 || pending!==null || failed)return;
    film.pause();
    anchor=frame;
    $('comparison').hidden=false;
    $('baseline').textContent=clock(frame);
    $('pin').setAttribute('aria-expanded','true');
    $('pin').textContent='更新基准帧';
    still('before');
    compare();
    $('comparison').scrollIntoView({block:'nearest'});
  };
  $('restore').onclick=()=>jump(anchor,'frame-'+anchor);
  $('advance').onclick=()=>{
    const next=events.find(e=>e.at>(pending ?? frame));
    if(next)jump(next.at,'frame-'+next.at);
  };
  $('clear').onclick=()=>{
    anchor=null;
    $('comparison').hidden=true;
    $('pin').setAttribute('aria-expanded','false');
    $('pin').textContent='固定此帧对比';
    $('pin').focus({preventScroll:true});
  };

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
    const available=frame>=detour && frame<at('observe',1);
    $('prior').hidden=!available;
    if(available && original)line(run.original,'#ff9e80',true);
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
      const name=doorway[j];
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
    $('play').disabled=$('pin').disabled=false;
    if(film.paused)$('play').textContent=i===finish?'↺ 回首帧':'▶ 播放';
    slider.value=i;
    slider.setAttribute('aria-valuetext',clock(i));
    $('clock').textContent=clock(i);
    $('miles').textContent=mileage.toFixed(2);
    $('speed').textContent=Math.abs(speed).toFixed(2);
    $('load').textContent=grams(i);
    $('gap').textContent=gap<0?'—':gap.toFixed(2);
    let stage=0;
    while(stage+1<stages.length && i>=stages[stage+1][2])stage++;
    $('step').textContent=stages[stage][1];
    chapters.forEach((b,j)=>b.setAttribute('aria-current',String(j===stage)));
    [$('status').textContent,$('detail').textContent]=summary(i);
    evidence(i);compare();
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
