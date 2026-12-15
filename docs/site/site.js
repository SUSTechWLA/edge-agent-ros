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
select('camera',index=>{
  one('#still').src='player/media/'+(index?'head':'follow')+'.webp';
  one('#still').alt='XLeRobot 配送'+(index?'车载':'随行')+'视角';
  one('#lens').textContent=index?'从车头观察前方通道':'看机器人和周围环境';
},0);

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
