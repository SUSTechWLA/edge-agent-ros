// Each clip owns its decoded-frame clock. No robot connection, timers or global map.
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
  const data = window.FIELD_LAB;
  if (!data) {
    $('failure').hidden = false;
    $('retry').onclick = () => location.reload();
    return;
  }
  const main = {
    route: ['开场前，送达计时箱', '运输剪辑', '随行镜头 · 变速剪辑',
      '505.23 m 往返 · 18 次驻留 · 4 次开门',
      '23 分 08.4 秒的仿真剪辑。自采 LAS 重建室外，室内与门厅为推测布局。行车时按轮矩仿真，停稳后分段求解机械臂接触，装卸由模拟人员完成。画面左上角标注镜头，右上角显示原任务时钟。'],
    door: ['按下触板，何时能通行？', '定点实验 01', 'MuJoCo · E1 门内',
      '双扇均需打开至少 1.54 m',
      '完整场景中的独立 7 秒实验。右爪与触板接触，压力至少 1 N、行程至少 8 mm，持续 40 ms 才算按下。确认撤臂后才驱动电动门。固定车位，未测试手拉门。'],
    bench: ['把工件推入目标框', '定点实验 02', 'MuJoCo · E1 工作台',
      '240 g 自由刚体 · 目标前移 90 mm',
      '完整场景中的独立 5 秒实验。箱子由接触推动，目标框没有碰撞。控制器已知物品起始位置。该实验验证推送和撤臂后的稳定性，未验证抓起或自主装卸。']
  };
  const narration = {
    load: '在东区器材室接收计时箱。模拟人员完成装载后，托盘载荷从 0 变为 1 kg。',
    press: '先在门内停稳。右臂按下触板并收回，双扇开到位后，底盘才穿过门厅。',
    road: '沿北路向西看台行驶。运输全程保留载荷，逐站检查通道。',
    stop: '临时管制区出现在原路线上。任务在 05:45.3 收到通报，在 05:50.2 停稳。',
    detour: '已完成的站点保持不变。重新规划去程和返程，绕开橙色警戒带所标出的禁行区。',
    enter: '在西馆门外再次停靠。这次从另一侧操作触板，直到车尾出清才能关门。',
    deliver: '抵达西看台服务厅。模拟人员在 08:47.7 取下计时箱，托盘载荷恢复为零。',
    return: '从西馆出门，复核沿途通道，再次穿过东馆服务门，回到器材室交班。'
  };
  function chapters(key, record) {
    if (key === 'route') return record.chapters.map(c => [c.frame, c.title, narration[c.id]]);
    const e = record.events;
    const rows = key === 'door' ? [
      [0, '右臂接近触板', '右爪前伸。仅仅靠近触板，门扇仍保持关闭。'],
      [e.touch_s, '接触触板', '从机械臂与触板的接触点读取法向力，同时检查触板行程。'],
      [e.pressed_s, '按压有效', '压力和行程连续满足判据。机械臂先松开触板并退回，门扇暂时不动。'],
      [e.retracted_s, '确认撤臂', '触板已释放，机械臂已收回。门电机启动，分别读取两扇门的位移。'],
      [e.opened_s, '净开口达标', '两扇门分别通过 1.54 m 判据。保守开口取较小位移的两倍。实际过门见跨楼运输。']
    ] : [
      [0, '对准工件', '固定底盘，沿工作台轴线伸出右爪，预留接触前的减速距离。'],
      [e.touch_s, '指尖推动箱体', '接触力来自指尖与箱体的碰撞。绿色框标出期望落点，可以拖动曲线查看前移量。'],
      [2.9, '撤臂，观察滑移', '右爪开始返回，检查箱体是否仍有台面支撑，位置和朝向是否超出容差。'],
      [e.stable_s, '工件稳定', '连续 250 个物理步满足位置、姿态、速度与支撑条件，且指尖不再接触工件。'],
      [4.7, '回到收臂位', '结束时沿推送方向移动 90.43 mm。两处服务门全程保持关闭。']
    ];
    return rows.map(([t,name,story])=>[Math.ceil(t*record.fps),name,story]);
  }
  const stamp = sec => String(Math.floor(sec/60)).padStart(2,'0')+':'+(sec%60).toFixed(1).padStart(4,'0');
  const val = (v,n) => (Math.abs(v)<.5*10**(-n)?0:v).toFixed(n);
  let current;
  function plot(s) {
    const c=$('curve'), w=c.clientWidth, h=c.clientHeight, ratio=Math.min(devicePixelRatio,2);
    if(!w || !h)return;
    const g=c.getContext('2d');
    if(c.width!==Math.round(w*ratio)||c.height!==Math.round(h*ratio)){
      c.width=Math.round(w*ratio); c.height=Math.round(h*ratio);
    }
    g.setTransform(ratio,0,0,ratio,0,0);
    g.clearRect(0,0,w,h);
    const x=i=>3+(w-6)*i/s.last, y=v=>h-5-v/s.max*(h-12);
    g.beginPath();
    for(const [i] of s.marks){g.moveTo(x(i),0);g.lineTo(x(i),h)}
    g.strokeStyle='#31545e';g.stroke();
    const trace = new Path2D();
    s.line.forEach((v,i)=>trace.lineTo(x(i),y(v)));
    g.lineWidth=1.7;g.strokeStyle='#4b7985';g.stroke(trace);
    if(s.frame<0)return;
    const at=x(s.frame);
    g.save();g.beginPath();g.rect(0,0,at,h);g.clip();
    g.strokeStyle='#72efd8';g.stroke(trace);trace.lineTo(w,h);trace.lineTo(0,h);
    g.fillStyle='#48cfba26';g.fill(trace);g.restore();
    g.beginPath();g.moveTo(at,0);g.lineTo(at,h);g.strokeStyle='#eafffb';g.stroke();
    g.beginPath();g.arc(at,y(s.line[s.frame]),3.3,0,2*Math.PI);g.fillStyle='#ffb571';g.fill();
  }
  function paint(s,i) {
    if(s!==current||s.failed||s.frame===i)return;
    const {key,rows,marks,fps}=s,r=rows[i];
    const n=marks.findLastIndex(m=>m[0]<=i);
    s.frame=i;
    document.body.dataset.frame=i;
    text('step',String(n+1).padStart(2,'0')+' / '+String(marks.length).padStart(2,'0')+'　'+main[key][1]);
    text('phase',marks[n][1]);text('story',marks[n][2]);
    Array.from($('events').children).forEach((btn,j)=>{
      if(j===n)btn.setAttribute('aria-current','step');else btn.removeAttribute('aria-current');
    });
    const route=key==='route';
    const t=route?stamp(r[0]):r[0].toFixed(2)+' s';
    text('clock',t);
    text('timer',(i/fps).toFixed(2)+' / '+(rows.length/fps).toFixed(2)+' s');
    $('seek').value=i;$('seek').setAttribute('aria-valuetext',t+' '+marks[n][1]);
    const metrics=route?
      [['累计里程',val(r[1],1)+' m'],['车速',val(r[2],2)+' m/s'],r[4]===null?['托盘载荷',r[3]+' kg']:['保守开口',val(r[4],2)+' m']]:
      key==='door'?
      [['触板行程',val(r[2],1)+' mm'],['接触力',val(r[1],2)+' N'],['保守开口',val(2*Math.max(0,Math.min(r[3],r[4])),2)+' m']]:
      [['前移',val(r[5],2)+' mm'],['横移',val(r[6],2)+' mm'],['接触力',val(r[1],3)+' N']];
    metrics.forEach(([k,v],j)=>{text('name'+j,k);text('value'+j,v)});
    $('prev').disabled=i===0;$('next').disabled=i===s.last;
    plot(s);
  }
  function buttons(s) {
    if(current!==s)return;
    const v=s.video;
    text('play',!v.paused?'Ⅱ 暂停':s.frame===s.last?'↻ 重播':'▶ 播放');
    $('big').hidden=!v.paused||s.frame!==0||s.failed;
  }
  function fail(s) {
    if(current!==s)return;
    s.failed=true;s.video.pause();
    $('seek').value=0;$('seek').removeAttribute('aria-valuetext');
    for(let j=0;j<3;j++)text('name'+j,'');
    s.frame=-1;delete document.body.dataset.frame;
    $('failure').hidden=false;
    $('curve').getContext('2d').clearRect(0,0,$('curve').width,$('curve').height);
    text('phase','画面暂不可用');text('story','请重试或切换到其他实验。');
    for(const id of ['clock','timer','step','value0','value1','value2'])text(id,'—');
    for(const id of ['play','prev','next','seek','big'])$(id).disabled=true;
    $('big').hidden=true;$('events').replaceChildren();
  }
  function seek(s,i) {
    if(current!==s||s.failed)return;
    i=Math.max(0,Math.min(s.last,i));
    const v=s.video;
    v.pause();s.pending=i;
    if(v.readyState<1)return;
    if(i===s.frame&&!v.seeking){s.pending=null;buttons(s);return}
    v.currentTime=(i+.12)/s.fps;
  }
  function load(id,initial) {
    if(current){const old=current.video;current=null;old.pause();old.removeAttribute('src');old.load()}
    const v=document.createElement('video');
    v.muted=true;v.playsInline=true;v.preload='auto';
    const rec=data[id],marks=chapters(id,rec),rows=rec.samples,route=id==='route';
    const line=rows.map(r=>Math.max(0,route?r[2]:r[1]));
    const s=current={key:id,marks,video:v,frame:-1,rows,last:rows.length-1,fps:rec.fps,
      pending:initial||0,line,max:Math.max(.05,...line)};
    document.body.dataset.clip=id;delete document.body.dataset.frame;
    $('surface').replaceChildren(v);
    $('failure').hidden=true;$('big').hidden=true;$('big').disabled=false;
    for(const name of ['play','prev','next','seek'])$(name).disabled=true;
    $('seek').max=s.last;$('seek').value=0;$('seek').removeAttribute('aria-valuetext');
    text('phase','正在加载画面');text('story','');text('step','MUJOCO');
    for(const name of ['clock','timer','value0','value1','value2'])text(name,'—');
    for(let j=0;j<3;j++)text('name'+j,'');
    const [title,kind,lens,finding,limits]=main[id];
    for(const k of Object.keys(main)){
      if(k===id)$(k).setAttribute('aria-current','page');else $(k).removeAttribute('aria-current');
    }
    text('kind',kind);text('title',title);text('camera',lens);text('finding',finding);text('limits',limits);
    text('chartTitle',route?'车速  /  m·s⁻¹':'瞬时接触力  /  N');
    $('events').replaceChildren();
    for(const [i,name] of marks){
      const b=document.createElement('button'),label=document.createElement('span'),t=document.createElement('time');
      label.textContent=name;t.textContent=route?stamp(rows[i][0]):rows[i][0].toFixed(2)+' s';
      b.append(label,t);b.onclick=()=>seek(s,i);$('events').append(b);
    }
    plot(s);
    function submit(seconds) {
      if(s!==current||v.seeking||s.failed)return;
      const i=Math.min(s.last,Math.max(0,Math.floor(seconds*s.fps+1e-4)));
      if(s.pending!==null&&s.pending!==i)return;
      s.pending=null;
      $('play').disabled=false;$('seek').disabled=false;paint(s,i);buttons(s);
    }
    v.addEventListener('loadedmetadata',()=>{
      if(s!==current)return;
      if(!Number.isFinite(v.duration)||Math.abs(v.duration-rows.length/s.fps)>1.05/s.fps)return fail(s);
      if(s.pending)seek(s,s.pending);
    });
    v.addEventListener('loadeddata',()=>submit(v.currentTime));
    v.addEventListener('seeked',()=>submit(v.currentTime));
    if(v.requestVideoFrameCallback){
      const frame=(_,info)=>{
        if(s!==current||s.failed)return;
        if(!v.paused)submit(info.mediaTime);
        v.requestVideoFrameCallback(frame);
      };
      v.requestVideoFrameCallback(frame);
    }else v.ontimeupdate=()=>submit(v.currentTime);
    v.onplay=()=>buttons(s);v.onpause=()=>buttons(s);
    v.onended=()=>submit(v.duration);
    v.onerror=()=>fail(s);
    v.onclick=()=>toggle();
    v.setAttribute('aria-label',title+'，静音仿真回放');
    v.src='player/media/'+id+'-130.mp4';v.playbackRate=+$('rate').value;
  }
  function toggle(){
    const s=current,v=s.video;
    if(s.failed||$('play').disabled)return;
    if(!v.paused){v.pause();return}
    if(s.frame===s.last){s.pending=null;v.currentTime=0}
    v.play().catch(e=>{if(e.name!=='AbortError')fail(s)});
  }
  $('play').onclick=$('big').onclick=toggle;
  $('seek').oninput=e=>seek(current,+e.target.value);
  $('rate').onchange=e=>current.video.playbackRate=+e.target.value;
  $('retry').onclick=()=>load(current.key);
  const step=d=>seek(current,(current.pending??current.frame)+d);
  $('next').onclick=()=>step(1);$('prev').onclick=()=>step(-1);
  const panel=document.querySelector('.player');
  $('expand').hidden=!document.fullscreenEnabled;
  $('expand').onclick=()=>{if(document.fullscreenElement)document.exitFullscreen();else panel.requestFullscreen()};
  addEventListener('keydown',e=>{
    if(e.ctrlKey||e.metaKey||e.altKey||e.target.closest('input,select,button,a'))return;
    if(e.key===' ')toggle();
    else if(e.key==='ArrowLeft')step(-1);
    else if(e.key==='ArrowRight')step(1);
    else return;
    e.preventDefault();
  });
  new ResizeObserver(()=>{if(current&&!current.failed)plot(current)}).observe($('curve'));
  function visit(){
    const id=location.hash.slice(1);
    if(Object.hasOwn(main,id))load(id);
    else load('route',data.route.chapters.find(c=>c.id===id)?.frame);
  }
  addEventListener('hashchange',visit);visit();
})();
