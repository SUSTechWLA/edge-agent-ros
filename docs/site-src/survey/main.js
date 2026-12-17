import {fetchBytes,decompress} from '../explore/loader.js';
import {display} from './scene.js';
import {timeline,clamp,past,chart,clock,hues,labels,STRIDE} from './timeline.js';

const $=id=>document.getElementById(id);
const tr=(key,vars,fallback)=>window.EdgeI18N.t(key,vars,fallback);
const put=(el,key,vars)=>window.EdgeI18N.put(el,key,vars);
const attr=(el,name,key,vars)=>window.EdgeI18N.attr(el,name,key,vars);
const write=(id,v)=>$(id).textContent=v;
const fmt=x=>Math.round(x).toLocaleString('en-US');
const percent=(n,d)=>n===d?'100%':(Math.floor(n/d*10000)/100).toFixed(2)+'%';
const km=m=>(m/1000).toFixed(3);
const metres=v=>(Math.abs(v)<.05?0:v).toFixed(1);
let invalid=false;
const loaderErrors={'explore.error.fetch':'survey.err.fetch','explore.error.data':'survey.err.map'};
function failure(err){
  invalid=true;
  const key=err?.i18nKey&&loaderErrors[err.i18nKey];
  const message=key?tr(key,err.i18nVars):(err?.message||tr('survey.fail.refresh'));
  put($('status'),'survey.fail.title');
  put($('hint'),'survey.fail.hint',{message});
  $('loaded').hidden=true;$('loading').hidden=false;$('retry').hidden=false;
  for(const b of document.querySelectorAll('#replay button:not(#retry),input,select,#cycles button,#doors button'))b.disabled=true;
}
$('retry').onclick=()=>location.reload();
$('view').addEventListener('webglcontextlost',()=>failure(Error(tr('survey.err.contextlost'))));
function information(d){
  const f=d.field;
  put($('boundary'),'survey.boundary',{km:km(d.totalM),charges:d.charges,rooms:f.rooms});
  put($('metrics'),'survey.metrics',{reachable:fmt(f.reachable),visited:fmt(f.visited),radius:f.radius,near:fmt(f.near),seen:fmt(f.seen)});
  put($('limitations'),'survey.limitations',{other:fmt(f.total-f.reachable)});
  put($('position'),'survey.position',{step:fmt(d.step*100),ate:(d.ate*100).toFixed(2),peak:(d.peakError*100).toFixed(2)});
  put($('classification'),'survey.classification',{revision:fmt(d.revision),tiles:fmt(d.tiles),changed:fmt(d.revision-d.tiles)});
  put($('cloud'),'survey.cloud',{count:fmt(d.count),hits:fmt(d.hits3d),points:fmt(d.cloudPoints),global:fmt(d.globalPoints)});
}
async function boot(){
  if(!window.WebGL2RenderingContext)throw Error(tr('survey.err.webgl'));
  if(!globalThis.crypto?.subtle||!globalThis.DecompressionStream)throw Error(tr('survey.err.https'));
  const tag=__RECEIPT__;
  const receipt=JSON.parse(new TextDecoder().decode(await fetchBytes('manifest.json',tag.bytes,tag.sha256)));
  const files=receipt.files;
  if(receipt.schema!=='edge.survey.display.v2'||receipt.count<1||!(receipt.duration>0))throw Error(tr('survey.err.version'));
  information(receipt);
  let received=0;
  const total=files['trace.bin'].bytes+files['cloud.bin'].bytes;
  async function asset(name){
    const {bytes,sha256,rawBytes}=files[name];
    if(rawBytes>100*1024*1024||bytes>46*1024*1024)throw Error(tr('survey.err.budget'));
    const buffer=await fetchBytes(name,bytes,sha256,n=>{
      received+=n;
      $('loaded').value=received/total;
      if(!invalid)put($('hint'),'survey.loading.progress',{received:(received/1048576).toFixed(1),total:(total/1048576).toFixed(1),percent:Math.floor(100*received/total)});
    });
    return decompress(buffer,rawBytes);
  }
  const [trace,cloud]=await Promise.all([asset('trace.bin'),asset('cloud.bin')]);
  if(trace.length!==receipt.count*STRIDE||cloud.length!==(receipt.globalPoints+receipt.localPoints)*9)
    throw Error(tr('survey.err.length'));
  put($('status'),'survey.loading.building');
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  const t=timeline(receipt,trace);
  const {meta:{step,duration,rooms,field},names,jump,cycles}=t;
  if(cycles.length!==receipt.charges||cycles.some(c=>!(c.resume>c.start&&t.soc[c.resume]>t.soc[c.start])))
    throw Error(tr('survey.err.cycles'));
  const draw=display(t,cloud);
  const graph=chart($('gain'),t);
  let current,playing=false,visible=true,prior,raf,changed=true;
  let frame=0;
  const doors=new Map(),buttons=[];
  const actions=[
    'survey.action.0',
    'survey.action.1',
    'survey.action.2',
    'survey.action.3',
    'survey.action.4',
    'survey.action.5',
    'survey.action.6'
  ];
  function estimate(){
    const s=current;
    write('distance',km(s.m));write('now',clock(s.elapsed));write('area',fmt(s.free*step*step));
    write('charges',s.charges);
    write('battery',s.soc.toFixed(1)+'%');
    put($('counts'),'survey.counts',{points:fmt(s.global)});
    if(s.room)put($('region'),'survey.region.indoor',{room:rooms[s.room]});else put($('region'),'survey.region.outdoor');
    put($('scan'),'survey.scan',{i:fmt(s.i+1),total:fmt(t.scan.length)});
    write('place','X '+metres(s.lx)+'　Y '+metres(-s.lz)+' m');
    put($('action'),s.action);
    $('decision').dataset.phase=String(s.phase);
    put($('reason'),s.elapsed===duration?'survey.reason.finished':actions[s.phase]);
    put($('semantic'),labels[s.semantic]);
    $('semantic').style.color='#'+hues[s.semantic].toString(16).padStart(6,'0');
    put($('rev'),'survey.rev',{n:fmt(s.rev)});
    $('known').value=s.free/field.reachable;$('swept').value=s.near/field.reachable;
    write('seen',percent(s.free,field.reachable));write('near',percent(s.near,field.reachable));
    let visited=0;
    for(const [id,el] of doors){
      const included=names.get(id)<=s.i;
      el.classList.toggle('past',included);
      if(id===s.room)el.setAttribute('aria-current','true');else el.removeAttribute('aria-current');
      if(included)visited++;
    }
    buttons.forEach((el,i)=>{
      el.classList.toggle('past',cycles[i].resume<=s.i);
      el.classList.toggle('charging',cycles[i].start<=s.i&&s.i<cycles[i].resume);
    });
    write('visits',visited+' / '+Object.keys(rooms).length);
    $('seek').value=s.elapsed;
    $('seek').setAttribute('aria-valuetext',tr('survey.seek.valuetext',{clock:clock(s.elapsed),action:tr(s.action),battery:s.soc.toFixed(1)}));
    $('replay').dataset.frame=String(s.i);
    graph(s.elapsed);
  }
  document.addEventListener('edge:langchange',()=>{if(current){estimate();changed=true}});
  function play(value){
    playing=value;prior=0;
    put($('play'),playing?'survey.play.pause':current?.elapsed===duration?'survey.play.replay':'survey.play.play');
    $('play').setAttribute('aria-pressed',String(playing));
  }
  function move(elapsed){
    current=t.state(elapsed);
    if(current.elapsed===duration)play(false);
    changed=true;
  }
  function select(elapsed){
    move(elapsed);play(false);
  }
  function inspect(i){
    select(t.scan[i]);$('follow').click();$('replay').scrollIntoView({block:'start',behavior:'instant'});
  }
  const seek=$('seek');seek.max=String(duration);
  write('end',clock(duration));
  for(const [id,i] of names){
    const button=document.createElement('button'),caption=document.createElement('span');
    caption.textContent=(t.d[i]/1000).toFixed(2)+' km';
    button.textContent=rooms[id];button.append(caption);
    attr(button,'title','survey.doors.jump',{room:rooms[id]});
    button.onclick=()=>inspect(i);
    doors.set(id,button);$('doors').append(button);
  }
  cycles.forEach(({start,resume},n)=>{
    const group=document.createElement('div'),heading=document.createElement('strong');
    group.append(heading);buttons.push(group);
    put(heading,'survey.cycles.heading',{n:n+1,km:(t.d[start]/1000).toFixed(2)});
    const log=document.createElement('span');
    put(log,'survey.cycles.log',{clock:clock(t.scan[start-1]),near:fmt(t.state(t.scan[start-1]).near*step*step)});
    group.append(log);
    for(const [key,i] of [['survey.cycles.charge',start],['survey.cycles.resume',resume]]){
      const btn=document.createElement('button');
      put(btn,key,{soc:t.soc[i].toFixed(1)});btn.title=clock(t.scan[i]);
      btn.onclick=()=>inspect(i);group.append(btn);
    }
    $('cycles').append(group);
  });
  if(cycles.length>3){
    const toggle=$('moreCycles');
    toggle.hidden=false;put(toggle,'survey.cycles.expandAll',{n:cycles.length});
    toggle.onclick=()=>{
      const open=$('cycles').classList.toggle('open');
      put(toggle,open?'survey.cycles.collapse':'survey.cycles.expandAll',{n:cycles.length});toggle.setAttribute('aria-expanded',String(open));
      if(!open)$('energy').scrollIntoView({block:'start'});
    };
  }
  for(const button of document.querySelectorAll('[data-at]')){
    const key=button.dataset.at;
    if(jump[key]==null)button.hidden=true;
    button.onclick=()=>{select(jump[key]);$(key==='indoor'||key==='charge'?'follow':'all').click()};
  }
  seek.oninput=()=>select(Number(seek.value));
  seek.onkeydown=e=>{
    if(!['ArrowRight','ArrowLeft'].includes(e.key))return;
    e.preventDefault();$(e.key==='ArrowRight'?'next':'prev').click();
  };
  $('prev').onclick=()=>select(t.scan[Math.max(0,current.i-+(current.elapsed===t.scan[current.i]))]);
  $('next').onclick=()=>select(t.scan[Math.min(t.scan.length-1,current.i+1)]);
  $('play').onclick=()=>{
    if(current.elapsed===duration)move(0);
    play(!playing);
  };
  const query=new URLSearchParams(location.search);
  const key=query.get('at'),index=query.get('i');
  let opening=past(t.scan,duration*.6084);
  while(opening<t.scan.length-1&&(![1,2].includes(t.state(t.scan[opening]).phase)||!t.semantic[opening]))opening++;
  let chosen=Object.hasOwn(jump,key)?jump[key]:t.scan[opening];
  if(index!==null&&/^\d{1,7}$/.test(index))chosen=t.scan[clamp(Number(index),0,t.scan.length-1)];
  select(chosen);
  if(key==='indoor'||key==='charge')$('follow').click();
  if(query.get('play')==='1'&&!matchMedia('(prefers-reduced-motion: reduce)').matches)play(true);
  function tick(now){
    if(invalid||!visible||document.hidden)return;
    if(playing&&prior&&now>prior)move(current.elapsed+(now-prior)*parseFloat($('speed').value)*.001);
    prior=now;
    try{
      if(changed)estimate();
      draw(current,changed);
      if(changed)$('replay').dataset.redraw=String(++frame);
      changed=false;
    }catch(e){failure(e);return}
    raf=requestAnimationFrame(tick);
  }
  const refresh=()=>{cancelAnimationFrame(raf);prior=0;changed=true;raf=requestAnimationFrame(tick)};
  document.addEventListener('visibilitychange',refresh);
  new ResizeObserver(()=>changed=true).observe($('gain'));
  new IntersectionObserver(([e])=>{visible=e.isIntersecting;refresh()}).observe($('replay'));
  $('loading').hidden=true;$('play').disabled=seek.disabled=false;tick(performance.now());
}
boot().catch(failure);
