import {fetchBytes,decompress} from '../explore/loader.js';
import {display} from './scene.js';
import {timeline,clamp,past,chart} from './timeline.js';
const planar=new URLSearchParams(location.search).get('mode')==='planar';
const prefix=planar?'planar/':'';

const $=id=>document.getElementById(id);
const write=(id,v)=>$(id).textContent=v;
const fmt=x=>Math.round(x).toLocaleString('en-US');
const percent=(n,d)=>n===d?'100%':(Math.floor(n/d*10000)/100).toFixed(2)+'%';
const km=m=>(m/1000).toFixed(3);
let invalid=false;
function failure(err){
  invalid=true;
  write('status','交互回放暂不可用');
  write('hint',err?.message||'请刷新后重试');
  $('loaded').hidden=true;$('loading').hidden=false;$('retry').hidden=false;
  for(const b of document.querySelectorAll('#replay button:not(#retry),input,select'))b.disabled=true;
}
$('retry').onclick=()=>location.reload();
$('view').addEventListener('webglcontextlost',()=>failure(Error('三维画面已中断，请重新加载')));
function information(d){
  const f=d.field;
  write('metrics',`从同一起点可达的 ${fmt(f.reachable)} 个车心格中，轨迹直接经过 ${fmt(f.visited)} 格，${f.radius} 米内走访 ${fmt(f.near)} 格，局部扫描看见 ${fmt(f.seen)} 格。每格边长 ${d.step*100} 厘米，百分比按任务结束后的独立核对计算。`);
  write('limitations',`另外 ${fmt(f.total-f.reachable)} 个自由格不在起点的连通区域内。此次仅覆盖开门条件下相连的室外和首层。未验证跨层、坡道动力学、续航和实车定位。`);
  write('cloud',`机器人用二维局部观测选择下一步。沿本次行程离线计算 ${fmt(d.observations)} 次三维扫描，获得 ${fmt(d.rawPoints)} 个首回波，融合为 ${fmt(d.fusedPoints)} 个 10 cm 体素点。网页按表面类型抽稀，按首次观测顺序提供 ${fmt(d.globalPoints)} 个缩略点，远景进一步抽稀。`);
}
async function boot(){
  $(planar?'planar':'strict').setAttribute('aria-current','page');
  $('receipt').href=prefix+'manifest.json';
  write('boundary',planar?'不限制高差 · 34 栋':'33 栋可达 · MW 未连通');
  if(!window.WebGL2RenderingContext)throw Error('浏览器未开启 WebGL 2，下方仍可观看速览');
  if(!globalThis.crypto?.subtle||!globalThis.DecompressionStream)throw Error('请通过 HTTPS 或本机服务打开，使用支持解压的浏览器');
  const tag=planar?__PLANAR__:__RECEIPT__;
  const receipt=JSON.parse(new TextDecoder().decode(await fetchBytes(prefix+'manifest.json',tag.bytes,tag.sha256)));
  const files=receipt.files;
  if(receipt.schema!=='edge.survey.display.v1'||receipt.field.planar!==planar||receipt.count<1||receipt.observations<1)throw Error('未知回放版本');
  information(receipt);
  let received=0;
  const total=files['trace.bin'].bytes+files['cloud.bin'].bytes;
  async function asset(name){
    const {bytes,sha256,rawBytes}=files[name];
    if(rawBytes>100*1024*1024||bytes>46*1024*1024)throw Error('资源超出浏览器预算');
    const buffer=await fetchBytes(prefix+name,bytes,sha256,n=>{
      received+=n;
      $('loaded').value=received/total;
      if(!invalid)write('hint',`${(received/1048576).toFixed(1)} / ${(total/1048576).toFixed(1)} MB　·　${Math.floor(100*received/total)}%`);
    });
    return decompress(buffer,rawBytes);
  }
  const [trace,cloud]=await Promise.all([asset('trace.bin'),asset('cloud.bin')]);
  if(trace.length!==receipt.count*32+receipt.observations*28||cloud.length!==(receipt.globalPoints+receipt.localPoints)*9)
    throw Error('观测记录长度与轨迹不匹配');
  write('status','正在创建三维视图…');
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  const t=timeline(receipt,trace);
  const draw=display(t,cloud);
  const graph=chart($('gain'),t);
  const {meta:{step,totalM,rooms,field},names,jump}=t;
  let current,playing=false,visible=true,prior,raf,changed=true;
  let frame=0;
  const doors=new Map();
  const actions=[
    '从起点接收首批局部观测，建立可通行区域。',
    '沿已知可通行格前往观测边缘，继续探明未知区域。',
    '回到已看见、还没有靠近的区域，补齐近访空白。',
    '可达区域已探完，沿自建图回到任务起点。'
  ];
  function estimate(){
    const s=current;
    write('distance',km(s.m));write('now',km(s.m));write('area',fmt(s.free*step*step));
    write('counts',`累计 ${fmt(s.global)} 点`);
    write('region',s.room?`${rooms[s.room]} · 首层`:'室外');
    write('scan',`扫描 ${fmt(s.i+1)} / ${fmt(t.scan.length)}`);
    write('place',`X ${s.x.toFixed(1)}　Y ${(-s.z).toFixed(1)}`);
    write('action',s.action);
    write('reason',s.m===totalM?'已回到起点。下方可逐栋复查进入首层的时刻和覆盖范围。':actions[s.phase]);
    $('known').value=s.free/field.reachable;$('swept').value=s.near/field.reachable;
    write('seen',percent(s.free,field.reachable));write('near',percent(s.near,field.reachable));
    let visited=0;
    for(const [id,el] of doors){
      const included=names.get(id)<=s.m;
      el.classList.toggle('past',included);
      if(id===s.room)el.setAttribute('aria-current','true');else el.removeAttribute('aria-current');
      if(included)visited++;
    }
    write('visits',visited+' / '+Object.keys(rooms).length);
    $('seek').value=s.m;
    $('seek').setAttribute('aria-valuetext',s.m.toFixed(2)+' 米，'+s.action);
    $('replay').dataset.frame=String(s.i);
    graph(s.m);
  }
  function play(value){
    playing=value;prior=0;
    write('play',playing?'Ⅱ 暂停':current?.m===totalM?'↻ 重播':'▶ 播放');
    $('play').setAttribute('aria-pressed',String(playing));
  }
  function move(m){
    current=t.state(m);
    if(current.m===totalM)play(false);
    changed=true;
  }
  function select(m){
    move(m);play(false);
  }
  const seek=$('seek');seek.max=String(totalM);
  write('end',km(totalM));
  for(const [id,m] of names){
    const button=document.createElement('button'),caption=document.createElement('span');
    caption.textContent=(m/1000).toFixed(2)+' km';
    button.textContent=rooms[id];button.append(caption);
    button.title='跳到 '+rooms[id]+' 首层';
    button.onclick=()=>{
      select(m);$('follow').click();$('replay').scrollIntoView({block:'start',behavior:'instant'});
    };
    doors.set(id,button);$('doors').append(button);
  }
  for(const button of document.querySelectorAll('[data-at]')){
    const key=button.dataset.at;
    if(jump[key]==null)button.hidden=true;
    button.onclick=()=>{select(jump[key]);if(key==='indoor')$('follow').click();else $('all').click()};
  }
  seek.oninput=()=>select(Number(seek.value));
  seek.onkeydown=e=>{
    if(!['ArrowRight','ArrowLeft'].includes(e.key))return;
    e.preventDefault();$(e.key==='ArrowRight'?'next':'prev').click();
  };
  $('prev').onclick=()=>select(t.scan[Math.max(0,current.i-+(current.m===current.scanM))]);
  $('next').onclick=()=>select(t.scan[Math.min(t.scan.length-1,current.i+1)]);
  $('play').onclick=()=>{
    if(current.m===totalM)move(0);
    play(!playing);
  };
  const query=new URLSearchParams(location.search);
  const key=query.get('at'),index=query.get('i');
  let chosen=Object.hasOwn(jump,key)?jump[key]:t.scan[past(t.scan,totalM*.6084)];
  if(index!==null&&/^\d{1,7}$/.test(index))chosen=t.scan[clamp(Number(index),0,t.scan.length-1)];
  select(chosen);
  if(key==='indoor')$('follow').click();
  if(query.get('play')==='1'&&!matchMedia('(prefers-reduced-motion: reduce)').matches)play(true);
  function tick(now){
    if(invalid||!visible||document.hidden)return;
    if(playing&&prior&&now>prior)move(current.m+(now-prior)*parseFloat($('speed').value)*.0005);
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
