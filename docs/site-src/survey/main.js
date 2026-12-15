import {fetchBytes,decompress} from '../explore/loader.js';
import {display} from './scene.js';
import {timeline,clamp,past,chart,clock,hues,labels,STRIDE} from './timeline.js';

const $=id=>document.getElementById(id);
const write=(id,v)=>$(id).textContent=v;
const fmt=x=>Math.round(x).toLocaleString('en-US');
const percent=(n,d)=>n===d?'100%':(Math.floor(n/d*10000)/100).toFixed(2)+'%';
const km=m=>(m/1000).toFixed(3);
const metres=v=>(Math.abs(v)<.05?0:v).toFixed(1);
let invalid=false;
function failure(err){
  invalid=true;
  write('status','交互回放暂不可用');
  write('hint',err?.message||'请刷新后重试');
  $('loaded').hidden=true;$('loading').hidden=false;$('retry').hidden=false;
  for(const b of document.querySelectorAll('#replay button:not(#retry),input,select,#cycles button,#doors button'))b.disabled=true;
}
$('retry').onclick=()=>location.reload();
$('view').addEventListener('webglcontextlost',()=>failure(Error('三维画面已中断，请重新加载')));
function information(d){
  const f=d.field;
  write('boundary','全程 '+km(d.totalM)+' km　 /　'+d.charges+' 次补能　 /　'+f.rooms+' 栋首层');
  write('metrics','从同一起点可达的 '+fmt(f.reachable)+' 个车心格中，轨迹直接经过 '+fmt(f.visited)+' 格，'+f.radius+' 米内观测 '+fmt(f.near)+' 格，局部扫描看见 '+fmt(f.seen)+' 格。');
  write('limitations','另外 '+fmt(f.total-f.reachable)+' 个候选格与起点不连通。本轮只计算开门条件下相连的室外与首层。尚未验证上楼、实机定位和实际充电对接。');
  write('position','端侧结合轮编码器、惯性增量和局部通行边界估计位置。全向底盘保持固定朝向，按照 '+fmt(d.step*100)+' cm 网格规划。事后核对水平误差，均方根 '+(d.ate*100).toFixed(2)+' cm，峰值 '+(d.peakError*100).toFixed(2)+' cm。连续位置保留格心残差。这里使用简化噪声，不能推算实车 SLAM 精度。');
  write('classification','端侧按邻近障碍、开口方向、上方回波和充电接触更新分类。共记录 '+fmt(d.revision)+' 次修订，形成 '+fmt(d.tiles)+' 个 1 米语义格，其中 '+fmt(d.revision-d.tiles)+' 次修改了先前分类。');
  write('cloud',fmt(d.count)+' 站在线融合 '+fmt(d.hits3d)+' 个三维回波，全图保留 '+fmt(d.cloudPoints)+' 点。网页按实际观测顺序提供 '+fmt(d.globalPoints)+' 个缩略点，远景进一步抽稀。');
}
async function boot(){
  if(!window.WebGL2RenderingContext)throw Error('浏览器未开启 WebGL 2，下方仍可观看速览');
  if(!globalThis.crypto?.subtle||!globalThis.DecompressionStream)throw Error('请通过 HTTPS 或本机服务打开，使用支持解压的浏览器');
  const tag=__RECEIPT__;
  const receipt=JSON.parse(new TextDecoder().decode(await fetchBytes('manifest.json',tag.bytes,tag.sha256)));
  const files=receipt.files;
  if(receipt.schema!=='edge.survey.display.v2'||receipt.count<1||!(receipt.duration>0))throw Error('未知回放版本');
  information(receipt);
  let received=0;
  const total=files['trace.bin'].bytes+files['cloud.bin'].bytes;
  async function asset(name){
    const {bytes,sha256,rawBytes}=files[name];
    if(rawBytes>100*1024*1024||bytes>46*1024*1024)throw Error('资源超出浏览器预算');
    const buffer=await fetchBytes(name,bytes,sha256,n=>{
      received+=n;
      $('loaded').value=received/total;
      if(!invalid)write('hint',(received/1048576).toFixed(1)+' / '+(total/1048576).toFixed(1)+' MB　·　'+Math.floor(100*received/total)+'%');
    });
    return decompress(buffer,rawBytes);
  }
  const [trace,cloud]=await Promise.all([asset('trace.bin'),asset('cloud.bin')]);
  if(trace.length!==receipt.count*STRIDE||cloud.length!==(receipt.globalPoints+receipt.localPoints)*9)
    throw Error('观测记录长度与轨迹不匹配');
  write('status','正在创建三维视图…');
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  const t=timeline(receipt,trace);
  const {meta:{step,duration,rooms,field},names,jump,cycles}=t;
  if(cycles.length!==receipt.charges||cycles.some(c=>!(c.resume>c.start&&t.soc[c.resume]>t.soc[c.start])))
    throw Error('充电和续扫记录不完整');
  const draw=display(t,cloud);
  const graph=chart($('gain'),t);
  let current,playing=false,visible=true,prior,raf,changed=true;
  let frame=0;
  const doors=new Map(),buttons=[];
  const actions=[
    '在起点接收局部观测，建立自己的地图坐标系。',
    '沿已知可通行格前往观测边缘，探索未知区域。',
    '靠近已看见的空白区域，补充近距离观测。',
    '探索结束，沿已建地图回到起点。',
    '预留返程电量，沿已探明的区域返回充电桩。',
    '保持停靠，保留已建地图，等待电量回升。',
    '继续使用充电前的地图，返回未完成的区域。'
  ];
  function estimate(){
    const s=current;
    write('distance',km(s.m));write('now',clock(s.elapsed));write('area',fmt(s.free*step*step));
    write('charges',s.charges);
    write('battery',s.soc.toFixed(1)+'%');
    write('counts','累计 '+fmt(s.global)+' 点');
    write('region',s.room?rooms[s.room]+' · 首层':'室外');
    write('scan','扫描 '+fmt(s.i+1)+' / '+fmt(t.scan.length));
    write('place','X '+metres(s.lx)+'　Y '+metres(-s.lz)+' m');
    write('action',s.action);
    $('decision').dataset.phase=String(s.phase);
    write('reason',s.elapsed===duration?'已回到起点。向下查看每次补能和到访各楼的时刻。':actions[s.phase]);
    write('semantic',labels[s.semantic]);
    $('semantic').style.color='#'+hues[s.semantic].toString(16).padStart(6,'0');
    write('rev','语义更新 '+fmt(s.rev));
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
    $('seek').setAttribute('aria-valuetext',clock(s.elapsed)+'，'+s.action+'，电量 '+s.soc.toFixed(1)+'%');
    $('replay').dataset.frame=String(s.i);
    graph(s.elapsed);
  }
  function play(value){
    playing=value;prior=0;
    write('play',playing?'Ⅱ 暂停':current?.elapsed===duration?'↻ 重播':'▶ 播放');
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
    button.title='跳到 '+rooms[id]+' 首层';
    button.onclick=()=>inspect(i);
    doors.set(id,button);$('doors').append(button);
  }
  cycles.forEach(({start,resume},n)=>{
    const group=document.createElement('div'),heading=document.createElement('strong');
    group.append(heading);buttons.push(group);
    heading.textContent='第 '+(n+1)+' 次　·　'+(t.d[start]/1000).toFixed(2)+' km';
    const log=document.createElement('span');
    log.textContent=clock(t.scan[start-1])+' 到桩　·　近访 '+fmt(t.state(t.scan[start-1]).near*step*step)+' m²';
    group.append(log);
    for(const [name,i] of [['充电',start],['续扫',resume]]){
      const btn=document.createElement('button');
      btn.textContent=name+'　'+t.soc[i].toFixed(1)+'%';btn.title=clock(t.scan[i]);
      btn.onclick=()=>inspect(i);group.append(btn);
    }
    $('cycles').append(group);
  });
  if(cycles.length>3){
    const toggle=$('moreCycles');
    const title='展开全部 '+cycles.length+' 次补能';
    toggle.hidden=false;toggle.textContent=title;
    toggle.onclick=()=>{
      const open=$('cycles').classList.toggle('open');
      toggle.textContent=open?'收起补能记录':title;toggle.setAttribute('aria-expanded',String(open));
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
