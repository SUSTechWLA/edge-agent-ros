// Each clip owns its decoded-frame clock. No robot connection, timers or global map.
'use strict';
(() => {
  const I18N = window.EdgeI18N;
  const $ = id => document.getElementById(id);
  const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
  const plain = (id, value) => {
    const el = $(id);
    el.removeAttribute('data-i18n'); el.removeAttribute('data-i18n-vars');
    if (el.textContent !== value) el.textContent = value;
  };
  const put = (id, key, vars) => I18N.put($(id), key, vars);
  const putValue = (el, value) => {
    if (typeof value === 'string') {
      el.removeAttribute('data-i18n'); el.removeAttribute('data-i18n-vars');
      if (el.textContent !== value) el.textContent = value;
    } else I18N.put(el, value.key, value.vars);
  };
  const data = window.FIELD_LAB;
  if (!data) {
    $('failure').hidden = false;
    $('retry').onclick = () => location.reload();
    return;
  }
  const main = {
    door: {kind: 'lab.kind.door', title: 'lab.title.door', camera: 'lab.camera.door',
      finding: 'lab.finding.door', limits: 'lab.limits.door'},
    bench: {kind: 'lab.kind.bench', title: 'lab.title.bench', camera: 'lab.camera.bench',
      finding: 'lab.finding.bench', limits: 'lab.limits.bench'}
  };
  function chapters(key, record) {
    const e = record.events;
    const rows = key === 'door' ? [
      [0, 'lab.door.ch0.name', 'lab.door.ch0.story'],
      [e.touch_s, 'lab.door.ch1.name', 'lab.door.ch1.story'],
      [e.pressed_s, 'lab.door.ch2.name', 'lab.door.ch2.story'],
      [e.retracted_s, 'lab.door.ch3.name', 'lab.door.ch3.story'],
      [e.opened_s, 'lab.door.ch4.name', 'lab.door.ch4.story']
    ] : [
      [0, 'lab.bench.ch0.name', 'lab.bench.ch0.story'],
      [e.touch_s, 'lab.bench.ch1.name', 'lab.bench.ch1.story'],
      [2.9, 'lab.bench.ch2.name', 'lab.bench.ch2.story'],
      [e.stable_s, 'lab.bench.ch3.name', 'lab.bench.ch3.story'],
      [4.7, 'lab.bench.ch4.name', 'lab.bench.ch4.story']
    ];
    return rows.map(([t,name,story])=>[Math.ceil(t*record.fps),name,story]);
  }
  const val = (v,n) => (Math.abs(v)<.5*10**(-n)?0:v).toFixed(n);
  // The physical event can precede its first visible 20 Hz sample.
  const reviews = {
    door:{
      outcome:'lab.outcome.door', answer:'lab.answer.door', label:'lab.checkTitle.door', range:[29,132],
      points:[
        ['door-touch',data.door.events.touch_s,'lab.door.point.touch',r=>val(r[1],2)+' N','lab.door.point.touch.story'],
        ['door-press',data.door.events.pressed_s,'lab.door.point.press',r=>val(r[2],2)+' mm','lab.door.point.press.story'],
        ['door-retract',data.door.events.retracted_s,'lab.door.point.retract',r=>({key:'lab.value.opening',vars:{value:val(opening(r),2)}}),'lab.door.point.retract.story'],
        ['door-open',data.door.events.opened_s,'lab.door.point.open',r=>({key:'lab.value.opening',vars:{value:val(opening(r),2)}}),'lab.door.point.open.story']
      ],
      compare:([,a,,b])=>[
        {key:'lab.door.compare.difference',vars:{delay:val(b.time-a.time,3)}},
        {key:'lab.door.compare.interpretation',vars:{opening:val(opening(a.row),2),left:val(b.row[3],3),right:val(b.row[4],3)}}
      ],
      signals:[['lab.signal.force','N',r=>r[1],3],['lab.signal.travel','mm',r=>r[2],2],['lab.signal.opening','m',opening,3]]
    },
    bench:{
      outcome:'lab.outcome.bench', answer:'lab.answer.bench', label:'lab.checkTitle.bench', range:[21,76],
      points:[
        ['bench-touch',data.bench.events.touch_s,'lab.bench.point.touch',r=>val(r[1],3)+' N','lab.bench.point.touch.story'],
        ['bench-withdraw',2.9,'lab.bench.point.withdraw',r=>val(r[5],2)+' mm','lab.bench.point.withdraw.story'],
        ['bench-stable',data.bench.events.stable_s,'lab.bench.point.stable',r=>val(r[5],2)+' mm','lab.bench.point.stable.story'],
        ['bench-end',data.bench.samples.at(-1)[0],'lab.bench.point.end',r=>val(r[5],2)+' mm','lab.bench.point.end.story']
      ],
      compare:([,a,,b])=>[
        {key:'lab.bench.compare.difference',vars:{extra:val(b.row[5]-90,2)}},
        {key:'lab.bench.compare.interpretation',vars:{delta:val(Math.abs(b.row[5]-a.row[5]),6)}}
      ],
      signals:[['lab.signal.forward','mm',r=>r[5],2],['lab.signal.side','mm',r=>r[6],3],['lab.signal.force','N',r=>r[1],3]]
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
  const moment=t=>t.toFixed(3)+' s';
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
    const p=s.points.findLast(point=>point.frame<=i);
    s.frame=i;
    document.body.dataset.frame=i;
    put('step','lab.step.'+key,{n:String(n+1).padStart(2,'0'),total:String(marks.length).padStart(2,'0')});
    const highlight=p && p.frame>=marks[n][0];
    put('phase',marks[n][1]);
    put('story',highlight?p.story:marks[n][2]);
    Array.from($('events').children).forEach((btn,j)=>{
      if(j===n)btn.setAttribute('aria-current','step');else btn.removeAttribute('aria-current');
    });
    Array.from($('checkpoints').children).forEach((btn,j)=>{
      if(s.points[j].frame===i)btn.setAttribute('aria-current','true');else btn.removeAttribute('aria-current');
    });
    const t=r[0].toFixed(2)+' s';
    text('clock',t);
    text('timer',(i/fps).toFixed(2)+' / '+(rows.length/fps).toFixed(2)+' s');
    if(p?.frame===i) put('alignment','lab.alignment.event',{eventTime:moment(p.time),clock:t,frame:String(i)});
    else put('alignment','lab.alignment.idle',{frame:String(i)});
    $('seek').value=i;$('seek').setAttribute('aria-valuetext',t+' '+I18N.t(marks[n][1]));
    const metrics=key==='door'?
      [['lab.metric.plate',val(r[2],1)+' mm'],['lab.metric.force',val(r[1],2)+' N'],['lab.metric.opening',val(opening(r),2)+' m']]:
      [['lab.metric.forward',val(r[5],2)+' mm'],['lab.metric.side',val(r[6],2)+' mm'],['lab.metric.force',val(r[1],3)+' N']];
    metrics.forEach(([k,v],j)=>{put('name'+j,k);text('value'+j,v)});
    $('prev').disabled=i===0;$('next').disabled=i===s.last;
    $('shareUrl').hidden=true;put('share','lab.share');
    plot(s);
  }
  function buttons(s) {
    if(current!==s)return;
    const v=s.video;
    put('play',!v.paused?'lab.play.pause':s.frame===s.last?'lab.play.replay':'lab.play');
    put('review',s.stopAt!==null?'lab.review.stop':'lab.review');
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
    for(let j=0;j<3;j++)plain('name'+j,'');
    delete document.body.dataset.frame;
    $('curve').getContext('2d').clearRect(0,0,$('curve').width,$('curve').height);
    for(const id of ['clock','timer','step','value0','value1','value2','chartTitle'])plain(id,'—');
    for(const id of ['alignment','story','difference','interpretation'])plain(id,'');
    for(const id of controls)$(id).disabled=true;
    for(const id of ['events','checkpoints','signals'])$(id).replaceChildren();
    $('big').hidden=true;$('shareUrl').hidden=true;
    put('review','lab.review');put('play','lab.play');put('share','lab.share');
  }
  function fail(s) {
    if(current!==s)return;
    s.failed=true;s.video.pause();s.frame=-1;
    reset();
    $('failure').hidden=false;
    put('phase','lab.failure.phase');put('story','lab.failure.story');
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
    const rec=data[id],marks=chapters(id,rec),rows=rec.samples,review=reviews[id];
    const s=current={key:id,marks,video:v,frame:-1,rows,last:rows.length-1,fps:rec.fps,
      pending:initial,initial,rate,points:checkpoints(id),stopAt:null,autoPlay:false};
    buttons(s);
    document.body.dataset.clip=id;
    $('surface').replaceChildren(v);
    $('failure').hidden=true;
    $('seek').max=s.last;
    put('phase','lab.phase.loading');
    for(const k of Object.keys(main)){
      if(k===id)$(k).setAttribute('aria-current','page');else $(k).removeAttribute('aria-current');
    }
    put('kind',main[id].kind);put('title',main[id].title);put('camera',main[id].camera);
    put('finding',main[id].finding);put('limits',main[id].limits);
    put('outcome',review.outcome);put('answer',review.answer);put('checkTitle',review.label);
    const [difference,interpretation]=review.compare(s.points);
    I18N.put($('difference'),difference.key,difference.vars);
    I18N.put($('interpretation'),interpretation.key,interpretation.vars);
    put('chartHint','lab.chartHint');
    for(const [i,nameKey] of marks){
      const b=document.createElement('button'),label=document.createElement('span'),time=document.createElement('time');
      I18N.put(label,nameKey);time.textContent=rows[i][0].toFixed(2)+' s';
      b.append(label,time);b.onclick=()=>jump(s,i);$('events').append(b);
    }
    const signalAt=frame=>id==='door'?(frame>=s.points[2].frame?2:frame>=s.points[1].frame?1:0):
      frame===s.points[0].frame?2:0;
    for(const p of s.points){
      const b=document.createElement('button'),time=document.createElement('time');
      const label=document.createElement('span'),value=document.createElement('strong');
      time.textContent=moment(p.time);I18N.put(label,p.name);putValue(value,p.value);
      b.dataset.event=p.id;
      b.append(time,label,value);b.onclick=()=>{setSignal(s,signalAt(p.frame));jump(s,p.frame)};
      $('checkpoints').append(b);
    }
    review.signals.forEach(([nameKey],i)=>{
      const b=document.createElement('button');I18N.put(b,nameKey);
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
    I18N.attr(v,'aria-label','lab.video.aria.'+id);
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
      if(s===current&&frame===s.frame)put('share','lab.share.copied');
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
  document.addEventListener('edge:langchange',()=>{
    const s=current;
    if(!s||s.failed||s.frame<0)return;
    const n=s.marks.findLastIndex(m=>m[0]<=s.frame);
    const clock=s.rows[s.frame][0].toFixed(2)+' s';
    $('seek').setAttribute('aria-valuetext',clock+' '+I18N.t(s.marks[n][1]));
  });
  new ResizeObserver(()=>{if(current&&!current.failed)plot(current)}).observe($('curve'));
  function visit(){
    const id=location.hash.slice(1)||'door';
    if(Object.hasOwn(main,id))return load(id);
    const frame=/^(door|bench)@(\d+)$/.exec(id);
    if(frame&&+frame[2]<data[frame[1]].samples.length)return load(frame[1],+frame[2]);
    for(const key of Object.keys(main)){
      const point=checkpoints(key).find(p=>p.id===id);
      if(point)return load(key,point.frame);
    }
    load('door');
  }
  addEventListener('hashchange',visit);visit();
})();
