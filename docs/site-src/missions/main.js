import {display} from './scene.js';

const $=id=>document.getElementById(id);
const i18n=window.EdgeI18N;
const tr=(key,vars,fallback)=>i18n.t(key,vars,fallback);
const put=(el,key,vars)=>i18n.put(el,key,vars);
const dataKey=value=>{
  let hash=2166136261;
  for(let i=0;i<value.length;i++){hash^=value.charCodeAt(i);hash=Math.imul(hash,16777619)}
  return 'missions.data.'+(hash>>>0).toString(36);
};
const tData=value=>tr(dataKey(value),null,value);
const putData=(el,value)=>{
  const key=dataKey(value),dict=window.EDGE_I18N_DICT||{};
  if(Object.prototype.hasOwnProperty.call(dict,key))put(el,key);
  else{el.removeAttribute('data-i18n');el.textContent=value}
  return el;
};
const putKey=(el,key,vars,fallback)=>{
  const dict=window.EDGE_I18N_DICT||{};
  if(fallback!==undefined&&!Object.prototype.hasOwnProperty.call(dict,key)){el.removeAttribute('data-i18n');el.textContent=fallback}
  else put(el,key,vars);
  return el;
};
const i18nError=(key,vars)=>Object.assign(Error(tr(key,vars)),{i18nKey:key,i18nVars:vars});
const read=(id,text)=>{
  const el=$(id);el.removeAttribute('data-i18n');el.removeAttribute('data-i18n-html');el.textContent=text;
};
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
  if(!scan){put($('scan'),'missions.scan.missing');return}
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
  if(Number.isFinite(min))put($('scan'),'missions.scan.nearest',{min:min.toFixed(2)});else put($('scan'),'missions.scan.none');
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
  put($('diagnosis'),'missions.diagnosis',{time:clock(e.t),latency:(a.latencyMs/1000).toFixed(2),window:(a.windowMs/1000).toFixed(2)});
  for(const id of ['block1','block2'])$(id).setAttribute('aria-pressed',$(id).dataset.t===String(e.t));
}
function reasoning(event,choice,route){
  const stopped=event?.kind==='blocked';
  const current=!!route&&choice;
  put($('engine'),stopped?'missions.engine.revoked':!current?
    (event?.kind==='finish'?'missions.engine.verified':event?.kind==='arrive'?'missions.engine.arrived':'missions.engine.waiting'):
    choice.source==='roam_coverage'?(choice.sector==='opening'?'missions.engine.opening':'missions.engine.frontier'):
    choice.source==='roam_verified_reuse'?'missions.engine.reuse':choice.key.includes('/resume/')?'missions.engine.replan':'missions.engine.planning');
  read('revision',current?'r'+choice.revision+' · '+Math.round(choice.scanAgeMs)+' ms':'—');
  read('target',current?route.at(-1).map(x=>x.toFixed(2)).join(' / '):'—');
  const direct=current?(choice.direct?'missions.direct.yes':'missions.direct.no'):stopped?'missions.direct.stale':'';
  if(direct)put($('direct'),direct);else read('direct','—');
  $('direct').dataset.no=String(stopped||!!current&&!choice.direct);
  read('elapsed',current?choice.planningMs.toFixed(2)+' ms':'—');
}
function explain(e,choice){
  if(!e)return [tr('missions.explain.sync.title'),tr('missions.explain.sync.desc')];
  if(e.kind==='finish'&&e.state==='SUCCEEDED')return e.op==='navigation'
    ?[tr('missions.explain.arrived.title'),tr('missions.explain.arrived.desc')]
    :[tr('missions.explain.mapped.title'),tr('missions.explain.mapped.desc')];
  if(e.kind==='blocked')return [tr('missions.explain.blocked.title'),tr('missions.explain.blocked.desc')];
  if(e.kind==='restart')return [tr('missions.explain.restart.title'),tr('missions.explain.restart.desc',{detail:tData(e.detail)})];
  if(e.kind==='plan'){
    if(e.source==='roam_coverage'){
      const side=choice.sector==='opening'?'opening':'frontier',route=choice.direct?'direct':'blocked';
      return [tr('missions.explain.coverage.title',{segment:Number(e.op.split('/').pop())-1}),
        tr('missions.explain.coverage.'+side+'.'+route,{unknown:choice.unknown,length:choice.lengthM.toFixed(2)})];
    }
    if(e.linked_operations)return [tr('missions.explain.reuse.title'),tr('missions.explain.reuse.desc',{segments:e.linked_operations.length})];
    if(choice&&choice.key.includes('/resume/'))return [tr('missions.explain.replan.title'),tr('missions.explain.replan.desc')];
    return [tr('missions.explain.next.title'),tr('missions.explain.next.desc')];
  }
  if(e.i18n)return [tr(e.i18n.titleKey,e.i18n.titleVars),tr(e.i18n.descKey,e.i18n.descVars)];
  return [tData(e.label),tData(e.detail)];
}
async function asset(url,kind){
  const r=await fetch(url);
  if(!r.ok)throw i18nError('missions.error.load',{url});
  return r[kind]();
}
async function boot(){
  const [d,bytes,log]=await Promise.all([asset('mission.json','json'),asset('cloud.bin','arrayBuffer'),asset('decisions.json','json')]);
  const plans=d.events.filter(e=>e.kind==='plan');
  if(d.run!==log.run||plans.length!==log.decisions.length||
     plans.some((e,i)=>e.t!==log.decisions[i].t||e.op!==log.decisions[i].op||
       e.source!==log.decisions[i].source))throw i18nError('missions.error.mismatch');
  if(d.run!=='142'||d.summary.cloudPoints*10!==bytes.byteLength)throw i18nError('missions.error.identity');
  if(crypto.subtle){
    const hash=await crypto.subtle.digest('SHA-256',bytes);
    if(Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('')!==d.files['cloud.bin'].sha256)
      throw i18nError('missions.error.checksum');
  }
  let draw=()=>{};
  try{draw=display($('map'),d,bytes);$('message').hidden=true}
  catch(e){if(e&&e.i18nKey)put($('message'),e.i18nKey,e.i18nVars);else put($('message'),'missions.error.unknown.banner',{message:e?.message||String(e)});document.querySelector('.switch').hidden=true}
  const video=$('camera'),events=d.events,blocks=events.filter(e=>e.kind==='blocked');
  const steps=[...events,...d.transits.map(r=>({...r,kind:'portal',opKey:'missions.op.gate',
    i18n:{titleKey:r.direction==='out'?'missions.step.leave':'missions.step.enter',titleVars:{building:r.building},
      descKey:'missions.step.gate.desc',descVars:{margin:r.marginM.toFixed(2)}}})),
    {kind:'outage',t:d.outage.t,opKey:'missions.op.pose',
      i18n:{titleKey:'missions.step.outage',descKey:'missions.step.outage.desc',descVars:{seconds:d.outage.duration}}},
    {kind:'restore',t:d.outage.t+d.outage.duration,opKey:'missions.op.pose',
      i18n:{titleKey:'missions.step.restore',descKey:'missions.step.restore.desc'}}].sort((a,b)=>a.t-b.t);
  const chapters={mapping:['missions.chapter.mapping',0],outside:['missions.chapter.outside',d.transits[0].t],indoor:['missions.chapter.indoor',d.transits[1].t],
    return:['missions.chapter.return',events.find(e=>e.linked_operations).t],blocked:['missions.chapter.blocked',blocks[0].t],
    restart:['missions.chapter.restart',events.find(e=>e.kind==='restart').t],finish:['missions.chapter.finish',events.at(-1).t]};
  $('seek').max=d.duration;read('end',' / '+clock(d.duration));read('limit','10 cm');
  putData($('order'),d.instruction);
  let prior=-1,active=-2,state,preview=false,dirty=true,t=0;
  const decisionLabels=[];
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
      const opLabel=e?.opKey?tr(e.opKey):(e?.op||'G8');
      read('op',opLabel+'　/　'+clock(e?.t||0));read('event',title);read('desc',desc);
      if(e?.crop)inspect(e);
    }
    $('missing').hidden=!!image&&!video.seeking;
    if(frame)put($('match'),'missions.match.frame',{rgb:frame.rgb,count:frame.count});else put($('match'),'missions.match.wait');
    if(image)put($('sample'),'missions.sample.time',{time:image.sample.toFixed(2)});else put($('sample'),'missions.sample.wait');
    put($('total'),'missions.total',{time:clock(t),points:count.toLocaleString('en-US')});
    putKey($('place'),'missions.mode.'+row[4],undefined,row[4]);
    read('speed',Math.abs(row[7]).toFixed(2)+' m/s');
    read('travel',row[6].toFixed(2)+' m');
    read('xy',row[1].toFixed(2)+' / '+row[2].toFixed(2)+' m');
    read('error',row[5]==null?'—':(100*row[5]).toFixed(2)+' cm');
    read('time',clock(t));$('seek').value=t;
    radar(scan&&t-scan[0]<.21?scan:null);plot(d,t,[...blocks,events.find(e=>e.kind==='restart')]);
    state={row,index,count,route,frame};draw(state,true);
  }
  function frame(){paint();requestAnimationFrame(frame)}
  function button(){put($('play'),preview?'missions.play.restart':video.paused?'missions.play.play':'missions.play.pause')}
  function jump(value,initial=false){
    video.pause();preview=initial;
    video.currentTime=Math.max(0,Math.min(d.duration,value));
    dirty=true;paint();button();
  }
  for(const [name,[label,time]] of Object.entries(chapters)){
    const b=document.createElement('button');put(b,label);b.dataset.at=name;
    b.onclick=()=>{jump(time+.01);history.replaceState(null,'','?at='+name)};
    $('jumps').append(b);
  }
  for(const entry of log.decisions){
    const b=document.createElement('button');
    b.dataset.t=entry.t;
    const nameKey=entry.source==='roam_verified_reuse'?'missions.decision.reuse':entry.source==='roam_coverage'?
      (entry.sector==='opening'?'missions.decision.opening':'missions.decision.explore'):entry.key.includes('/resume/')?'missions.decision.replan':'missions.decision.plan';
    const title=document.createElement('b');
    const titleTime=clock(entry.t);
    title.textContent=titleTime+' · '+tr(nameKey);
    decisionLabels.push({title,titleTime,key:nameKey});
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
      video.play().catch(()=>put($('play'),'missions.play.retry'));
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
  document.addEventListener('edge:langchange',()=>{
    active=-2;dirty=true;paint();button();
    for(const item of decisionLabels)item.title.textContent=item.titleTime+' · '+tr(item.key);
  });
  video.onloadedmetadata=()=>{
    $('play').disabled=$('seek').disabled=false;
    $('rate').onchange();
    const key=new URLSearchParams(location.search).get('at');
    const selected=Object.prototype.hasOwnProperty.call(chapters,key);
    jump(selected?chapters[key][1]+.01:chapters.return[1]+.2,!selected);
    frame();
  };
  video.onerror=()=>{put($('missing'),'missions.camera.error');$('missing').hidden=false};
  video.src='camera.mp4';
}
async function endurance(){
  const record=await asset('endurance.json','json');
  if(record.id!==146||!record.passed||!record.local.loopback||record.laps!==7)throw i18nError('missions.error.endurance');
  const player=$('long');
  put($('durations'),'missions.endurance.durations',{distance:record.distanceM.toFixed(2),visits:record.visits,deviation:(100*record.finalM).toFixed(2)});
  const labels={blocked:'missions.endurance.kind.blocked',replan:'missions.endurance.kind.replan',wait:'missions.endurance.kind.wait',resume:'missions.endurance.kind.resume',restart:'missions.endurance.kind.restart',finish:'missions.endurance.kind.finish'};
  for(const e of record.chapters){
    if(!labels[e.kind]||e.op==='mapping')continue;
    const b=document.createElement('button');
    b.textContent=clock(e.t)+' ';
    const label=document.createElement('span');put(label,labels[e.kind]);b.append(label);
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
endurance().catch(()=>put($('durations'),'missions.endurance.unavailable'));
boot().catch(e=>{
  $('message').hidden=false;
  const key=e&&e.i18nKey?e.i18nKey+'.banner':'';
  const dict=window.EDGE_I18N_DICT||{};
  if(key&&Object.prototype.hasOwnProperty.call(dict,key))put($('message'),key,e.i18nVars);
  else put($('message'),'missions.error.unknown.banner',{message:e?.message||String(e)});
});
