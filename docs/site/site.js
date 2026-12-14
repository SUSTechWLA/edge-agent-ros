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
const {stages,groups,route}=JSON.parse(one('#evidence').textContent);

// Grid rows run south to north. Keep the cells square even on a narrow screen.
function drawRoute(index){
  const canvas=one('#route'), ctx=canvas.getContext('2d');
  if(!ctx)return;
  const width=canvas.clientWidth,height=canvas.clientHeight,dpr=Math.min(devicePixelRatio,2);
  canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
  ctx.scale(dpr,dpr);
  const cell=Math.min(width/62,height/66);
  const x=n=>width/2+(n-59)*cell, y=n=>height/2-(n-37)*cell;
  route.grid.forEach((row,j)=>{
    if(y(j)<-cell||y(j)>height+cell)return;
    for(let i=0;i<row.length;i++){
      if(row[i]==='?'||x(i)<-cell||x(i)>width+cell)continue;
      ctx.fillStyle=row[i]==='#'?'#43636f':'#102d39';
      ctx.fillRect(x(i)-cell/2,y(j)-cell/2,cell-.4,cell-.4);
    }
  });
  const teal='#75f4d5',amber='#ffae6e';
  ctx.lineJoin=ctx.lineCap='round';
  function trace(path,stroke,thickness,dash=[]){
    ctx.beginPath();
    path.forEach(([a,b])=>ctx.lineTo(x(a),y(b)));
    ctx.lineWidth=thickness;ctx.strokeStyle=stroke;ctx.setLineDash(dash);ctx.stroke();
  }
  const revised=index>=2;
  if(index>0){
    const path=revised?route.path:route.original;
    trace(path,'#07151e',6);
    if(revised)trace(route.original,'#c0d5e1',1.7,[4,4]);
    const inspecting=index>=3&&index<=7;
    trace(path,inspecting?'#328584':teal,2.2);
    if(inspecting)trace(path.slice(0,route.visits[0]+1),teal,3);
  }
  if(revised){
    for(const [a,b] of route.blocked){
      ctx.save();ctx.translate(x(a),y(b));ctx.rotate(Math.PI/4);
      ctx.fillStyle=amber;ctx.fillRect(-4,-4,8,8);
      ctx.strokeStyle='#301f18';ctx.lineWidth=1.2;ctx.strokeRect(-4,-4,8,8);
      ctx.restore();
    }
  }
  const point=index<=1?0:index===2?route.stop_index:index<=7?route.visits[0]:route.visits.at(-1);
  const [a,b]=route.path[point];
  ctx.fillStyle='#59ffda24';ctx.strokeStyle=teal;ctx.lineWidth=1;
  ctx.beginPath();ctx.arc(x(a),y(b),12,0,2*Math.PI);ctx.fill();ctx.stroke();
  ctx.beginPath();ctx.arc(x(a),y(b),4,0,2*Math.PI);ctx.fillStyle=teal;ctx.fill();
  ctx.font='600 '+(width<350?11:13)+'px "Segoe UI",sans-serif';
  ctx.textBaseline='middle';
  for(const {name,xy:[i,j]} of route.stations){
    const active=i===a&&j===b;
    const right=i>=59,labelWidth=ctx.measureText(name).width;
    const left=x(i)+(right?17:-17-labelWidth);
    ctx.fillStyle='#07171eed';ctx.fillRect(left-5,y(j)-10,labelWidth+10,20);
    ctx.fillStyle=active?teal:'#e0eef2';ctx.fillText(name,left,y(j)+.5);
    ctx.beginPath();ctx.arc(x(i),y(j),4,0,2*Math.PI);
    ctx.fillStyle=active?teal:'#081822';ctx.strokeStyle=teal;ctx.lineWidth=2;ctx.fill();ctx.stroke();
  }
  one('#route-label').textContent=['巡检工位','原路线','封路改道'][index]??(index<8?'首站 · 广场':'四站复核');
  one('figure').dataset.mode=index===0?'stations':index===1?'planned':'revised';
}

function timeline(){
  const slider=one('#scrub'), buttons=all('[data-stage]'),share=one('#share'),address=one('#address');
  const statuses={passed:'通过',failed:'未通过',recovered:'已恢复',blocked:'部分受阻',partial:'部分通过'};
  let current=0,copySequence=0;
  function pick(n,writeAddress=true){
    current=n;
    const stage=stages[n],number=String(n+1).padStart(2,'0');
    buttons.forEach((button,i)=>{
      button.setAttribute('aria-pressed',String(i===n));
      button.dataset.state=stages[i].status;
    });
    one('.event').dataset.state=stage.status;
    one('#stamp').textContent=number+' / '+stages.length+'　·　'+statuses[stage.status];
    one('#result').textContent=stage.title;one('#reason').textContent=stage.detail;
    one('#facts').replaceChildren(...stage.facts.map(([label,value])=>{
      const row=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');
      dt.textContent=label;dd.textContent=value;row.append(dt,dd);return row;
    }));
    one('#position').textContent=number+' / '+stages.length;
    slider.style.setProperty('--progress',100*n/(stages.length-1)+'%');
    slider.value=String(n+1);slider.setAttribute('aria-valuetext',stage.title);
    one('#prev').disabled=n===0;one('#next').disabled=n===stages.length-1;
    one('#jump').href='player/index.html#mission-'+stage.id;
    copySequence++;share.textContent='复制阶段链接';one('#notice').textContent='';address.hidden=true;
    drawRoute(n);
    if(writeAddress){
      const url=new URL(location.href);
      url.searchParams.set('stage',stage.id);url.hash='mission';
      try{history.replaceState(null,'',url)}catch{/* Restricted file URL */}
    }
  }
  function initial(){
    const id=new URLSearchParams(location.search).get('stage');
    pick(Math.max(0,stages.findIndex(s=>s.id===id)),false);
  }
  initial();
  buttons.forEach((button,i)=>{button.onclick=()=>pick(i)});
  all('[data-step]').forEach(link=>{
    link.onclick=event=>{
      if(event.button||event.metaKey||event.ctrlKey||event.altKey||event.shiftKey)return;
      event.preventDefault();
      pick(Number(link.dataset.step),false);
      one('#mission').scrollIntoView();
      try {history.pushState(null,'',link.href)}catch{/* local file URL */}
    };
  });
  window.addEventListener('popstate',initial);
  slider.oninput=()=>pick(slider.valueAsNumber-1);
  one('#prev').onclick=()=>pick(current-1);
  one('#next').onclick=()=>pick(current+1);
  share.onclick=async()=>{
    const url=new URL(location.href);
    url.search='';url.searchParams.set('stage',stages[current].id);url.hash='mission';
    const request=++copySequence;
    try{
      await navigator.clipboard.writeText(url.href);
      if(request!==copySequence)return;
      share.textContent='链接已复制';one('#notice').textContent='已复制'+stages[current].title+'的链接';
    }catch{
      if(request!==copySequence)return;
      address.value=url.href;address.hidden=false;address.select();
      one('#notice').textContent='请手动复制下方网址';
    }
  };
  one('#finder').hidden=false;
  new ResizeObserver(()=>drawRoute(current)).observe(one('#route'));
}

function results(){
  for(const [i,g] of groups.entries()){
    const button=document.createElement('button'),label=document.createElement('span');
    const cells=document.createElement('span'),score=document.createElement('strong');
    label.textContent=g.label;cells.className='cells';
    button.dataset.group=i;button.dataset.kept=g.kept;
    for(const [j,ok] of g.trials.entries()){
      const cell=document.createElement('span');
      if(!ok)cell.className='miss';
      cell.title='布局 '+(j+1)+' · '+(ok?'通过':'未通过');
      cells.append(cell);
    }
    score.textContent=g.trials.filter(Boolean).length+'/'+g.trials.length;
    button.append(label,cells,score);one('#groups').append(button);
  }
  select('group',i=>{
    const g=groups[i], failed=g.trials.flatMap((ok,j)=>ok?[]:[j+1]);
    one('#target').textContent=g.target.toUpperCase();
    one('#verdict').textContent=g.kept?'保留原策略':'获得仿真换版资格';
    one('#gain').textContent=g.label+'。原策略通过 '+g.parent+' 个布局，调整后通过 '+(g.trials.length-failed.length)+' 个。'+
      (g.kept?'第 '+failed.join('、')+' 个布局仍然失抓。':'全部通过，结论只适用于当前工位和工件。');
  },groups.findIndex(g=>g.target==='xl-plaza-slim'));
}
timeline();
results();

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
