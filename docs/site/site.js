'use strict';
const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const menu = one('.menu');
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  menu.setAttribute('aria-label', open?'关闭导航':'打开导航');
  menu.textContent = open?'×':'☰';
  one('#links').classList.toggle('open',open);
}
menu.onclick = () => toggleMenu(menu.getAttribute('aria-expanded')!=='true');
one('header').addEventListener('click', e=>{ if(e.target.closest('a'))toggleMenu(false) });
document.addEventListener('keydown', e=>{ if(e.key==='Escape')toggleMenu(false) });
function select(attr, callback, initial) {
  const buttons=all('[data-'+attr+']');
  const pick=id=>{
    for(const btn of buttons) {
      const active=Number(btn.dataset[attr])===id;
      btn.classList.toggle('active',active);
      btn.setAttribute('aria-pressed',String(active));
    }
    callback(id);
  };
  for(const btn of buttons) btn.onclick=()=>pick(Number(btn.dataset[attr]));
  pick(initial);
  return pick;
}

const layers=[
  ['04 / LANGUAGE','理解目标，提出候选','模型接收有来源和时间的观测摘要，提出已登记的对象和工具。目标有歧义时先向用户澄清。','模型提案没有运动权限。'],
  ['03 / SKILLS','复用已经验证的流程','在目录中找到适用技能后，把移动、停稳、抓放和交付核验编排成有顺序的步骤。固定流程可以跳过模型推理。','技能能复用，旧任务的许可不能复用。'],
  ['02 / SPATIAL','复核地图与操作空间','检查地图版本、目标位置和通行条件。底盘到站后，还要确认停稳状态和夹具的可达范围。','证据过期时先补观测，不继续抓放。'],
  ['01 / CONTROL','执行动作，核对结果','执行接收端再次核对当前授权。若回执丢失，按原操作号查证。另用场景观测检查抓持、释放与物体稳定性。','执行回执只能证明动作发生过。']
];
select('layer',index=>{
  ['level','function','explain','limit'].forEach((id,k)=>{
    one('#'+id).textContent=(k===3?'边界　':'')+layers[index][k];
  });
},0);
const seeds={17:[36,49,64,49,17,2],43:[42,48,69,69,21,0],89:[31,46,66,46,21,1]};
select('seed',seed=>{
  const row=seeds[seed];
  one('#verdict').textContent=row[3]===row[2]?'通过验证，采用候选':'保留既有策略';
  one('#gain').textContent='候选在独立测试中新增 '+row[4]+' 次成功，丢失 '+row[5]+' 次原有成功。';
  all('.bars div').forEach((bar,k)=>{
    bar.querySelector('b').textContent=row[k]+'/72';
    bar.querySelector('i').style.width=100*row[k]/72+'%';
  });
},17);

function timeline(data) {
  const y=pct=>94-(pct-35)*2.55;
  let points='0,'+y(65), failures='',events='';
  for(const [i,[pct,lost,,,ok]] of data.entries()){
    const x=(i+1)*5;
    points+=' '+x+','+y(pct);
    if(lost)events+='<circle cx="'+x+'" cy="'+y(pct)+'" r="4" fill="#ffae6e"/>';
    failures+='<rect x="'+(x-5)+'" y="115" width="3.8" height="10" fill="'+(ok?'#67decb':'#ffa668')+'"/>';
  }
  one('#graph').innerHTML='<defs><linearGradient id="fade" x2="0" y2="1"><stop stop-color="#3ce1c3" stop-opacity=".23"/><stop offset="1" stop-color="#3ce1c3" stop-opacity="0"/></linearGradient></defs>'+
    [15,45,75,105].map(b=>'<path d="M0 '+b+'h1080" stroke="#294452"/>').join('')+
    '<polygon fill="url(#fade)" points="'+points+' 1080,105 0,105"/><polyline points="'+points+'" stroke="#61e7d1" stroke-width="2.2" stroke-linejoin="round"/>'+
    events+failures+'<path id="needle" d="M0 0v128" stroke="white" stroke-width="2"/><circle id="cursor" r="5.5" fill="#062327" stroke="white" stroke-width="2.5"/>';
  const slider=one('#scrub');
  const filter=one('#filter'),share=one('#share'),address=one('#address');
  const matches={
    all:()=>true, failed:r=>!r[4], recovered:r=>r[2]===1, charge:r=>r[3]>0, pause:r=>r[1]>0
  };
  const options=Array.from(filter.options);
  const sets=Object.fromEntries(options.map(opt=>{
    const ids=data.flatMap((row,i)=>matches[opt.value](row)?[i+1]:[]);
    opt.disabled=!ids.length;
    return [opt.value,ids];
  }));
  let current=4,ids=sets.all,index=3,copySequence=0;
  function fromAddress(){
    const key=new URLSearchParams(location.search).get('window');
    return /^[1-9]\d{0,2}$/.test(key)&&Number(key)<=data.length ? Number(key) : 4;
  }
  const pick=select('window', n=>{
    current=n;
    if(!sets[filter.value].includes(n))filter.value='all';
    ids=sets[filter.value];
    index=ids.indexOf(n);
    one('#position').textContent=(index+1)+' / '+ids.length;
    one('#prev').disabled=index===0;
    one('#next').disabled=index===ids.length-1;
    copySequence++;
    share.textContent='复制此刻链接';
    one('#notice').textContent='';
    address.hidden=true;
    const [pct,interrupted,recovered,charge,ok]=data[n-1];
    const hour=String(Math.floor(n/3)).padStart(2,'0')+':'+String(n%3*20).padStart(2,'0');
    const stamp='窗口 '+String(n).padStart(3,'0')+' / 216　·　'+hour+'　·　'+pct.toFixed(2)+'%';
    let headline=ok?'交付核验通过':'抓持核验未通过';
    let reason=ok?'双指接触、抬升高度和最终落位均通过检查。':'工件最终放稳，但抓持阶段未通过核验。';
    if(charge){
      headline=interrupted?'充电中断，复核后续办':'进站补能，返回工位';
      reason=(interrupted?'接触中断 30 秒，期间只扣耗电。恢复后重新确认接触和电流。':'确认接触与电流，累计补能 15 分钟。')+'本轮交付成功。';
    }
    if(recovered)reason+=' 丢失的动作回执已按原操作号对账。';
    if(n===4){headline='四次失抓，触发练习';reason='回执已找回。夹爪闭合时只有一指接触工件，随后仅抬高 28.69 mm。练习后，组合验证从 9/16 提升至 16/16。'}
    if(n===5){headline='更换策略，首次成功';reason='双指接触工件，抬高 54.44 mm，超过 35 mm 门槛。抓持和落位首次同时通过核验。'}
    if(n===216){headline='72 小时调度完成';reason='216 次落位均通过，212 次通过完整交付核验。累计补能 37 次，18 次丢失的动作回执均已对账。'}
    one('#stamp').textContent=stamp;
    one('#result').textContent=headline;
    one('#reason').textContent=reason;
    one('#jump').href='player/index.html#window-'+n;
    one('#archive').href='player/index.html#so-'+n;
    one('#needle').setAttribute('transform','translate('+(5*n)+')');
    one('#cursor').setAttribute('cx',n*5);
    one('#cursor').setAttribute('cy',y(pct));
    slider.value=String(n);
    slider.setAttribute('aria-valuetext',stamp+' '+headline);
  },fromAddress());
  function resetFilter(n){filter.value='all';pick(n)}
  for(const b of all('[data-window]'))b.onclick=()=>resetFilter(Number(b.dataset.window));
  slider.oninput=()=>resetFilter(Number(slider.value));
  filter.onchange=()=>{
    const options=sets[filter.value];
    pick(options.find(n=>n>=current)??options[0]);
  };
  one('#prev').onclick=()=>{if(index>0)pick(ids[index-1])};
  one('#next').onclick=()=>{if(index<ids.length-1)pick(ids[index+1])};
  share.onclick=async()=>{
    const url=new URL('./',location.href);
    url.searchParams.set('window',String(current));
    url.hash='mission';
    const request=++copySequence;
    try {
      await navigator.clipboard.writeText(url.href);
      if(request!==copySequence)return;
      share.textContent='链接已复制';
      one('#notice').textContent='已复制窗口 '+current+' 的链接';
    } catch {
      if(request!==copySequence)return;
      address.value=url.href;
      address.hidden=false;
      address.select();
      one('#notice').textContent='请手动复制下方网址';
    }
  };
  window.addEventListener('pageshow',e=>{if(e.persisted)pick(current)});
  one('#finder').hidden=false;
  one('#plot').hidden=false;
}
timeline(JSON.parse(one('#evidence').textContent));

function studio(){
  const host=one('#model'),canvas=host.querySelector('canvas'),tools=one('.toolbar');
  let view=null,spin=!reduced.matches,active=true,exploded=false,wire=false;
  const setSpin=on=>{
    spin=on;
    one('#orbit').textContent=on?'暂停旋转':'自动旋转';
    one('#orbit').setAttribute('aria-pressed',String(on));
    view?.spin(on);
  };
  function fallback(){
    tools.hidden=true;
    canvas.hidden=true;
    host.classList.remove('loaded');
    view?.dispose();
    view=null;
  }
  const refresh=()=>view?.suspend(document.hidden||!active);
  function load(){
    try{
      view=window.EdgeModel.createRover(canvas,{
        lite:matchMedia('(max-width:790px)').matches,
        onInteract:()=>setSpin(false),onError:fallback
      });
      if(!view)return fallback();

      canvas.addEventListener('webglcontextlost',fallback,{once:true});
      setSpin(spin);
      one('#orbit').onclick=()=>setSpin(!spin);
      one('#explode').onclick=e=>{
        exploded=!exploded;
        view.expand(exploded,reduced.matches);
        e.currentTarget.setAttribute('aria-pressed',String(exploded));
        e.currentTarget.textContent=exploded?'收起':'分解';
      };
      one('#mesh').onclick=e=>{
        wire=!wire;view.wire(wire);e.currentTarget.setAttribute('aria-pressed',String(wire));
      };
      one('#reset').onclick=()=>{
        view.reset();wire=exploded=false;
        one('#explode').textContent='分解';
        ['#explode','#mesh'].forEach(id=>one(id).setAttribute('aria-pressed','false'));
        setSpin(false);
      };
      canvas.onkeydown=e=>{
        const delta={ArrowDown:[0,-.14],ArrowUp:[0,.14],ArrowLeft:[-.18,0],ArrowRight:[.18,0]}[e.key];
        if(delta){e.preventDefault();view.rotate(...delta)}
      };
      document.addEventListener('visibilitychange',refresh);
      reduced.addEventListener('change',e=>{if(e.matches)setSpin(false)});
      new IntersectionObserver(([item])=>{active=item.isIntersecting;refresh()}).observe(host);
      refresh();
      tools.hidden=false;
      requestAnimationFrame(()=>{ if(view)host.classList.add('loaded') });
    }catch{fallback()}
  }
  if(navigator.connection?.saveData||!window.WebGL2RenderingContext)return fallback();
  const script=document.createElement('script');
  script.onload=load;script.onerror=fallback;script.src='robot.js';
  document.head.appendChild(script);
}
studio();
