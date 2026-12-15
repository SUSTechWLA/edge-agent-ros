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
    route: ['途中封路，计时箱送到了吗？', '运输剪辑', '随行镜头 · 变速剪辑',
      '505.23 m 往返 · 18 次驻留 · 4 次开门',
      '原任务 23 分 08.4 秒，剪成 28.5 秒。自采 LAS 重建室外，室内与门厅为推测布局。行车时按轮矩仿真，停稳后分段求解机械臂接触，装卸由模拟人员完成。里程按仿真采样显示。画面右上角为任务时间，下方为剪辑进度。'],
    door: ['按下触板，何时能通行？', '定点实验 01', 'MuJoCo · E1 门内',
      '固定车位 · 双扇分别打开至少 1.54 m',
      '完整场景中的独立 7 秒实验。右爪与触板接触，压力至少 1 N、行程至少 8 mm，持续 40 ms 才算按下。确认撤臂后才驱动电动门。固定车位，未测试手拉门。'],
    bench: ['把工件推入目标框', '定点实验 02', 'MuJoCo · E1 工作台',
      '240 g 自由刚体 · 目标前移 90 mm',
      '完整场景中的独立 5 秒实验。箱子由接触推动，目标框没有碰撞。控制器已知物品起始位置。该实验验证推送和撤臂后的稳定性，未验证抓起或自主装卸。']
  };
  const narration = {
    load: '在东区器材室接收计时箱。模拟人员完成装载后，托盘载荷从 0 变为 1 kg。',
    press: '先在门内停稳。右臂按下触板并收回，双扇开到位后，底盘才穿过门厅。',
    road: '沿北路向西看台行驶。运输全程保留载荷，逐站检查通道。',
    stop: '前方是临时管制区。画面从通报前 2.3 秒开始，留意车速如何变化。',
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
      [e.opened_s, '净开口达标', '两扇门分别通过 1.54 m 判据。实际过门见跨楼运输。']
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
  // Event times come from the published experiment report. Do not infer a stop
  // from rounded video speed, or an opening authorization from a single frame.
  const reviews = {
    route:{
      outcome:'已交付', answer:'08:47.7，模拟人员在西看台卸下 1 kg 计时箱。机器人空载返场，全程 505.23 m。',
      label:'追查封路处置', range:[264,324],
      points:[
        ['alert',345.3,'收到封路通报',r=>val(r[2],3)+' m/s','前方临时封路，车仍在行驶。警戒带是场景标记，触发重规划的是注入的通报。'],
        ['halt',350.2,'确认停稳',r=>val(r[2],3)+' m/s','任务记录已确认停稳，计时箱仍在托盘上。05:50.3 的样本仍有微小残速。'],
        ['replan',352.8,'重算往返路线',r=>val(r[1],2)+' m','已完成的站点保留，去程和返程都绕开管制区。重算后车速逐渐回升。'],
        ['unload',527.7,'西看台交接',r=>'载荷 '+r[3]+' kg','模拟人员取下计时箱。对照第 512 帧和第 513 帧，载荷由 1 kg 变为 0 kg。']
      ],
      compare:([a,b])=>['从通报到停稳，用了 '+val(b.time-a.time,1)+' s',
        '两处取样的累计里程相差 '+val(b.row[1]-a.row[1],2)+' m。期间包括继续行驶和减速，不能把这段距离当作纯制动距离。'],
      signals:[['车速','m/s',r=>r[2],3],['里程','m',r=>r[1],2],['载荷','kg',r=>r[3],0]]
    },
    door:{
      outcome:'开度达标', answer:'按压有效后仍需撤臂并等候双扇打开。6.418 s 达标，底盘固定，未驶过门口。',
      label:'核对开门顺序', range:[29,132],
      points:[
        ['door-touch',data.door.events.touch_s,'右爪接触',r=>val(r[1],2)+' N','接触瞬间还不能判定按压有效。需同时满足 1 N 和 8 mm 两项下限，持续 40 ms。'],
        ['door-press',data.door.events.pressed_s,'按压有效',r=>val(r[2],2)+' mm','系统已记录按压有效，双扇仍保持关闭。下一步必须释放触板并撤回右臂。'],
        ['door-retract',data.door.events.retracted_s,'撤臂确认',r=>'开口 '+val(opening(r),2)+' m','撤臂已确认。电机开始开门，左右门扇的位移都要达到 1.54 m。'],
        ['door-open',data.door.events.opened_s,'双扇到位',r=>'开口 '+val(opening(r),2)+' m','左右门扇位移均已达到 1.54 m，满足开口要求。实际穿行见独立的运输剪辑。']
      ],
      compare:([,a,,b])=>['按压有效后又等了 '+val(b.time-a.time,3)+' s',
        '按压时开口为 '+val(opening(a.row),2)+' m。达标后的首帧，左右门扇各移动 '+val(b.row[3],3)+' m、'+val(b.row[4],3)+' m。保守开口取较小位移的两倍。'],
      signals:[['接触力','N',r=>r[1],3],['行程','mm',r=>r[2],2],['开口','m',opening,3]]
    },
    bench:{
      outcome:'落点稳定', answer:'目标前移 90 mm，实测前移 90.43 mm、横移 0.17 mm。3.428 s 完成稳定性检查。',
      label:'核对推箱结果', range:[21,76],
      points:[
        ['bench-touch',data.bench.events.touch_s,'指尖接触',r=>val(r[1],3)+' N','右爪接触 240 g 的箱子。绿色框只标记目标，不会挡住箱子。'],
        ['bench-withdraw',2.9,'开始撤臂',r=>val(r[5],2)+' mm','箱子已到达目标附近。此刻仍需观察指尖是否离开，以及撤臂后会不会滑移。'],
        ['bench-stable',data.bench.events.stable_s,'稳定达标',r=>val(r[5],2)+' mm','连续 250 个物理步满足位置、姿态、速度和支撑条件，指尖已离开工件。'],
        ['bench-end',data.bench.samples.at(-1)[0],'末帧复查',r=>val(r[5],2)+' mm','本段结束时，箱子仍在台面上。该实验只验证推送，未验证抓起或自主装卸。']
      ],
      compare:([,a,,b])=>['比目标多前移 '+val(b.row[5]-90,2)+' mm',
        '撤臂起点到末帧，前移量变化 '+val(Math.abs(b.row[5]-a.row[5]),6)+' mm。稳定判据来自物理步记录，无法仅从 20 fps 的画面推断。'],
      signals:[['前移','mm',r=>r[5],2],['横移','mm',r=>r[6],3],['接触力','N',r=>r[1],3]]
    }
  };
  function opening(r) {return 2*Math.max(0,Math.min(r[3],r[4]))}
  function checkpoints(key) {
    const rows=data[key].samples;
    return reviews[key].points.map(([id,time,name,format,story])=>{
      const frame=rows.findIndex(row=>row[0]>=time);
      const row=rows[frame];
      return {id,time,name,value:format(row),story,frame,row};
    });
  }
  const moment=(key,t)=>key==='route'?stamp(t):t.toFixed(3)+' s';
  let current;
  function setSignal(s,index) {
    s.signal=reviews[s.key].signals[index];
    s.line=s.rows.map(s.signal[2]);
    s.max=Math.max(.001,...s.line);
    Array.from($('signals').children).forEach((el,j)=>el.setAttribute('aria-pressed',String(index===j)));
    plot(s);
  }
  function plot(s) {
    const c=$('curve'), w=c.clientWidth, h=c.clientHeight, ratio=Math.min(devicePixelRatio,2);
    if(!w || !h || s.failed)return;
    const g=c.getContext('2d');
    if(c.width!==Math.round(w*ratio)||c.height!==Math.round(h*ratio)){
      c.width=Math.round(w*ratio); c.height=Math.round(h*ratio);
    }
    g.setTransform(ratio,0,0,ratio,0,0);
    g.clearRect(0,0,w,h);
    const x=i=>4+(w-8)*i/s.last, y=v=>h-5-v/s.max*(h-12);
    const [from,to]=reviews[s.key].range;
    g.fillStyle='#ebac5c17';g.fillRect(x(from),0,x(to)-x(from),h);
    g.beginPath();
    for(const {frame} of s.points){g.moveTo(x(frame),0);g.lineTo(x(frame),h)}
    g.lineWidth=1;g.strokeStyle='#ffb16c85';g.stroke();
    const trace = new Path2D();
    s.line.forEach((v,i)=>trace.lineTo(x(i),y(v)));
    g.lineWidth=1.7;g.strokeStyle='#4b7985';g.stroke(trace);
    if(s.frame<0)return;
    text('chartTitle',val(s.line[s.frame],s.signal[3])+' '+s.signal[1]);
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
    const route=key==='route', p=s.points.findLast(point=>point.frame<=i);
    s.frame=i;
    document.body.dataset.frame=i;
    text('step',String(n+1).padStart(2,'0')+' / '+String(marks.length).padStart(2,'0')+'　'+main[key][1]);
    const highlight=p && p.frame>=marks[n][0];
    text('phase',marks[n][1]);text('story',highlight?p.story:marks[n][2]);
    Array.from($('events').children).forEach((btn,j)=>{
      if(j===n)btn.setAttribute('aria-current','step');else btn.removeAttribute('aria-current');
    });
    Array.from($('checkpoints').children).forEach((btn,j)=>{
      if(s.points[j].frame===i)btn.setAttribute('aria-current','true');else btn.removeAttribute('aria-current');
    });
    const t=route?stamp(r[0]):r[0].toFixed(2)+' s';
    text('clock',t);
    text('timer',(i/fps).toFixed(2)+' / '+(rows.length/fps).toFixed(2)+' s');
    text('alignment',p?.frame===i ? '事件 '+moment(key,p.time)+' → 画面 '+t+'（帧 '+i+'）' :
      '点选事件，跳到该时刻或其后首帧。当前帧 '+i+'。');
    $('seek').value=i;$('seek').setAttribute('aria-valuetext',t+' '+marks[n][1]);
    const metrics=route?
      [['累计里程',val(r[1],1)+' m'],['车速',val(r[2],2)+' m/s'],r[4]===null?['托盘载荷',r[3]+' kg']:['保守开口',val(r[4],2)+' m']]:
      key==='door'?
      [['触板行程',val(r[2],1)+' mm'],['接触力',val(r[1],2)+' N'],['保守开口',val(opening(r),2)+' m']]:
      [['前移',val(r[5],2)+' mm'],['横移',val(r[6],2)+' mm'],['接触力',val(r[1],3)+' N']];
    metrics.forEach(([k,v],j)=>{text('name'+j,k);text('value'+j,v)});
    $('prev').disabled=i===0;$('next').disabled=i===s.last;
    $('shareUrl').hidden=true;text('share','复制此帧链接');
    plot(s);
  }
  function buttons(s) {
    if(current!==s)return;
    const v=s.video;
    text('play',!v.paused?'Ⅱ 暂停':s.frame===s.last?'↻ 重播':'▶ 播放');
    text('review',s.stopAt!==null?'Ⅱ 停止复查':'▶ 慢放复查');
    $('rate').disabled=s.stopAt!==null;
    $('rate').value=s.stopAt===null?s.rate:'0.5';
    $('big').hidden=!v.paused||s.frame!==0||s.failed;
  }
  function stopReview(s) {
    s.stopAt=null;s.autoPlay=false;
    s.video.playbackRate=+s.rate;
    buttons(s);
  }
  const controls=['play','begin','prev','next','seek','big','review','share'];
  function reset() {
    $('seek').value=0;$('seek').removeAttribute('aria-valuetext');
    for(let j=0;j<3;j++)text('name'+j,'');
    delete document.body.dataset.frame;
    $('curve').getContext('2d').clearRect(0,0,$('curve').width,$('curve').height);
    for(const id of ['clock','timer','step','value0','value1','value2','chartTitle'])text(id,'—');
    for(const id of ['alignment','story','difference','interpretation'])text(id,'');
    for(const id of controls)$(id).disabled=true;
    for(const id of ['events','checkpoints','signals'])$(id).replaceChildren();
    $('big').hidden=true;$('shareUrl').hidden=true;
    text('review','▶ 慢放复查');text('play','▶ 播放');text('share','复制此帧链接');
  }
  function fail(s) {
    if(current!==s)return;
    s.failed=true;s.video.pause();s.frame=-1;
    reset();
    $('failure').hidden=false;
    text('phase','画面暂不可用');text('story','请重试或切换到其他实验。');
  }
  function play(s) {
    s.video.play().catch(e=>{if(e.name!=='AbortError')fail(s)});
  }
  function seek(s,i,autoPlay=false,stopAt=null) {
    if(current!==s||s.failed)return;
    i=Math.max(0,Math.min(s.last,i));
    const v=s.video;
    v.pause();s.pending=i;s.autoPlay=autoPlay;s.stopAt=stopAt;
    v.playbackRate=stopAt===null?+s.rate:0.5;
    buttons(s);
    if(v.readyState<1)return;
    if(i===s.frame&&!v.seeking&&Math.floor(v.currentTime*s.fps)===i){
      s.pending=null;buttons(s);
      if(s.autoPlay){s.autoPlay=false;play(s)}
      return;
    }
    v.currentTime=(i+.12)/s.fps;
  }
  function jump(s,frame) {
    seek(s,frame);
    if(panel.getBoundingClientRect().top<0)panel.scrollIntoView({block:'start'});
  }
  function load(id,initial=0) {
    const rate=current?.rate??$('rate').value;
    if(current){const old=current.video;current=null;old.pause();old.removeAttribute('src');old.load()}
    reset();
    const v=document.createElement('video');
    v.muted=true;v.playsInline=true;v.preload='auto';
    const rec=data[id],marks=chapters(id,rec),rows=rec.samples,route=id==='route',review=reviews[id];
    const s=current={key:id,marks,video:v,frame:-1,rows,last:rows.length-1,fps:rec.fps,
      pending:initial,initial,rate,points:checkpoints(id),stopAt:null,autoPlay:false};
    buttons(s);
    document.body.dataset.clip=id;
    $('surface').replaceChildren(v);
    $('failure').hidden=true;
    $('seek').max=s.last;
    text('phase','正在加载画面');
    const [title,kind,lens,finding,limits]=main[id];
    for(const k of Object.keys(main)){
      if(k===id)$(k).setAttribute('aria-current','page');else $(k).removeAttribute('aria-current');
    }
    text('kind','XLeRobot　/　'+kind);text('title',title);text('camera',lens);text('finding',finding);text('limits',limits);
    text('outcome',review.outcome);text('answer',review.answer);text('checkTitle',review.label);
    const [difference,interpretation]=review.compare(s.points);
    text('difference',difference);text('interpretation',interpretation);
    text('chartHint',route?'拖动复查 · 剪辑会跳时，橙色为复查段':'拖动复查 · 橙色为复查段');
    for(const [i,name] of marks){
      const b=document.createElement('button'),label=document.createElement('span'),t=document.createElement('time');
      label.textContent=name;t.textContent=route?stamp(rows[i][0]):rows[i][0].toFixed(2)+' s';
      b.append(label,t);b.onclick=()=>jump(s,i);$('events').append(b);
    }
    const signalAt=frame=>id==='route'?(frame>=s.points[3].frame?2:0):
      id==='door'?(frame>=s.points[2].frame?2:frame>=s.points[1].frame?1:0):
      frame===s.points[0].frame?2:0;
    for(const p of s.points){
      const b=document.createElement('button'),t=document.createElement('time');
      const label=document.createElement('span'),value=document.createElement('strong');
      t.textContent=moment(id,p.time);label.textContent=p.name;value.textContent=p.value;
      b.dataset.event=p.id;
      b.append(t,label,value);b.onclick=()=>{setSignal(s,signalAt(p.frame));jump(s,p.frame)};
      $('checkpoints').append(b);
    }
    review.signals.forEach(([name],i)=>{
      const b=document.createElement('button');b.textContent=name;
      b.onclick=()=>setSignal(s,i);
      $('signals').append(b);
    });
    setSignal(s,signalAt(initial));
    function submit(seconds) {
      if(s!==current||v.seeking||s.failed)return;
      const i=Math.min(s.last,Math.max(0,Math.floor(seconds*s.fps+1e-4)));
      if(s.pending!==null&&s.pending!==i)return;
      if(s.stopAt!==null && i>=s.stopAt) {
        // A slow decoder may skip the last review frame. Seek it explicitly.
        const end=s.stopAt;
        v.pause();stopReview(s);seek(s,end);return;
      }
      s.pending=null;
      for(const key of ['play','seek','begin','big','review','share'])$(key).disabled=false;
      paint(s,i);buttons(s);
      if(s.autoPlay){s.autoPlay=false;play(s)}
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
    if(!v.paused||s.autoPlay){v.pause();stopReview(s);return}
    if(s.pending!==null){s.autoPlay=true;return}
    if(s.frame===s.last){seek(s,0,true);return}
    play(s);
  }
  $('play').onclick=$('big').onclick=toggle;
  $('begin').onclick=()=>seek(current,0,true);
  $('review').onclick=()=>{
    const s=current;
    if(s.stopAt!==null){s.video.pause();stopReview(s);return}
    const [from,to]=reviews[s.key].range;
    if(panel.getBoundingClientRect().top<0)panel.scrollIntoView({block:'start'});
    seek(s,from,true,to);buttons(s);
  };
  $('seek').oninput=e=>seek(current,+e.target.value);
  $('rate').onchange=()=>{current.rate=$('rate').value;stopReview(current)};
  $('retry').onclick=()=>load(current.key,current.initial);
  $('share').onclick=async()=>{
    const s=current;
    s.video.pause();stopReview(s);
    const url=new URL(location.href),frame=s.frame;
    url.hash=s.key+'@'+frame;
    try{
      await navigator.clipboard.writeText(url.href);
      if(s===current&&frame===s.frame)text('share','已复制帧链接');
    }catch{
      if(s!==current||frame!==s.frame)return;
      const input=$('shareUrl');input.hidden=false;input.value=url.href;input.select();
    }
  };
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
    const id=location.hash.slice(1)||'alert';
    if(Object.hasOwn(main,id))return load(id);
    const frame=/^(route|door|bench)@(\d+)$/.exec(id);
    if(frame&&+frame[2]<data[frame[1]].samples.length)return load(frame[1],+frame[2]);
    for(const key of Object.keys(main)){
      const point=checkpoints(key).find(p=>p.id===id);
      if(point)return load(key,point.frame);
    }
    load('route',data.route.chapters.find(c=>c.id===id)?.frame);
  }
  addEventListener('hashchange',visit);visit();
})();
