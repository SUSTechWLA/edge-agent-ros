'use strict';
const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const menu = one('.menu');
const t = (key, vars) => EdgeI18N.t(key, vars);
const put = (el, key, vars) => EdgeI18N.put(el, key, vars);
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  EdgeI18N.attr(menu,'aria-label', open?'home.nav.close':'home.nav.open');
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

// SDD-117. Architecture explanations reference separate experiments, never live control.
function architecture(){
  const map=one('#arch-map'), wires=one('.arch-wires');
  const paths=all('#system [data-path]'), nodes=all('#arch-map [data-node]');
  const docs='https://github.com/SUSTechWLA/edge-agent-ros/blob/main/docs/';
  const sources={
    learn:['home.src.learn','harness.html#learning'],
    run:['home.src.run','survey/index.html?at=indoor'],
    proof:['home.src.proof','missions/index.html?at=restart'],
    skill:['home.src.skill','https://github.com/SUSTechWLA/edge-agent-ros/blob/main/skill_consolidator/README.md'],
    gate:['home.src.gate',docs+'testing/sdd142-survey.md'],
    code:['home.src.code',docs+'testing/event-driven-evolution.md'],
    gap:['home.src.gap',docs+'plugin-evolution-operations.md'],
    release:['home.src.release',docs+'plugin-manager.md'],
    catalog:['home.src.catalog',docs+'specs/SDD-074-deterministic-skill-workflows.md']
  };
  const details={
    run:['home.detail.run.level','home.detail.run.function','home.detail.run.explain','home.detail.run.caseTitle','home.detail.run.caseText','home.detail.run.limit','run'],
    learn:['home.detail.learn.level','home.detail.learn.function','home.detail.learn.explain','home.detail.learn.caseTitle','home.detail.learn.caseText','home.detail.learn.limit','learn'],
    code:['home.detail.code.level','home.detail.code.function','home.detail.code.explain','home.detail.code.caseTitle','home.detail.code.caseText','home.detail.code.limit','code'],
    reject:['home.detail.reject.level','home.detail.reject.function','home.detail.reject.explain','home.detail.reject.caseTitle','home.detail.reject.caseText','home.detail.reject.limit','gate'],
    intent:['home.detail.intent.level','home.detail.intent.function','home.detail.intent.explain','home.detail.intent.caseTitle','home.detail.intent.caseText','home.detail.intent.limit','run'],
    harness:['home.detail.harness.level','home.detail.harness.function','home.detail.harness.explain','home.detail.harness.caseTitle','home.detail.harness.caseText','home.detail.harness.limit','learn'],
    control:['home.detail.control.level','home.detail.control.function','home.detail.control.explain','home.detail.control.caseTitle','home.detail.control.caseText','home.detail.control.limit','run'],
    proof:['home.detail.proof.level','home.detail.proof.function','home.detail.proof.explain','home.detail.proof.caseTitle','home.detail.proof.caseText','home.detail.proof.limit','proof'],
    traces:['home.detail.traces.level','home.detail.traces.function','home.detail.traces.explain','home.detail.traces.caseTitle','home.detail.traces.caseText','home.detail.traces.limit','skill'],
    skill:['home.detail.skill.level','home.detail.skill.function','home.detail.skill.explain','home.detail.skill.caseTitle','home.detail.skill.caseText','home.detail.skill.limit','skill'],
    gap:['home.detail.gap.level','home.detail.gap.function','home.detail.gap.explain','home.detail.gap.caseTitle','home.detail.gap.caseText','home.detail.gap.limit','gap'],
    coding:['home.detail.coding.level','home.detail.coding.function','home.detail.coding.explain','home.detail.coding.caseTitle','home.detail.coding.caseText','home.detail.coding.limit','code'],
    candidate:['home.detail.candidate.level','home.detail.candidate.function','home.detail.candidate.explain','home.detail.candidate.caseTitle','home.detail.candidate.caseText','home.detail.candidate.limit','gap'],
    gate:['home.detail.gate.level','home.detail.gate.function','home.detail.gate.explain','home.detail.gate.caseTitle','home.detail.gate.caseText','home.detail.gate.limit','gate'],
    publish:['home.detail.publish.level','home.detail.publish.function','home.detail.publish.explain','home.detail.publish.caseTitle','home.detail.publish.caseText','home.detail.publish.limit','release'],
    registry:['home.detail.registry.level','home.detail.registry.function','home.detail.registry.explain','home.detail.registry.caseTitle','home.detail.registry.caseText','home.detail.registry.limit','catalog']
  };
  const fields=['level','function','explain','case-title','case-text','limit'];
  const source=one('#arch-source');
  details.all=['home.detail.all.level','home.detail.all.function','home.detail.all.explain','home.detail.all.caseTitle','home.detail.all.caseText','home.detail.all.limit','learn'];

  // Edges name their owners explicitly. Only the selected evidence path is animated.
  const links=[
    ['intent','harness','run'],['harness','control','run'],['control','proof','run'],
    ['proof','harness','run','reconcile'],
    ['proof','traces','learn'],['traces','skill','learn'],['skill','candidate','learn'],
    ['harness','gap','code'],['gap','coding','code'],['coding','candidate','code'],
    ['candidate','gate','version'],['gate','publish','version'],['publish','registry','version'],
    ['registry','harness','version','bind'],['gate','registry','reject','keep']
  ];
  const groups={run:['run'],learn:['learn','version'],code:['code','version'],reject:['version','reject']};
  let active='all';
  function paint(){
    const lit=new Set();
    map.classList.toggle('highlight',active!=='all');
    links.forEach(([from,to,lane],i)=>{
      const edge=wires.children[i];
      const on=active==='all'||(groups[active]?groups[active].includes(lane):[from,to].includes(active));
      edge.classList.toggle('visible',on);
      edge.firstElementChild.classList.toggle('is-lit',on);
      if(on){lit.add(from);lit.add(to)}
    });
    nodes.forEach(b=>b.classList.toggle('muted',!lit.has(b.dataset.node)));
  }
  function choose(key,{scroll=true}={}){
    active=key;
    for(const b of [...nodes,...paths])b.setAttribute('aria-pressed',String((b.dataset.node||b.dataset.path)===key));
    fields.forEach((id,index)=>put(one('#'+id),details[key][index]));
    const [title,url]=sources[details[key][6]];
    put(source,title);
    source.href=url;
    paint();
    // Keep the selected node in context and expose its explanation below a small diagram.
    if(scroll && !groups[key] && key!=='all' && matchMedia('(max-width:1110px)').matches){
      one('#arch-detail').scrollIntoView({block:'nearest',behavior:'instant'});
    }
  }
  const svg=(name,attrs)=>{
    const el=document.createElementNS('http://www.w3.org/2000/svg',name);
    for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);
    return el;
  };
  // Use the actual button bounds so text resizing and the mobile two-column layout
  // keep each arrow attached to its source and destination.
  function draw(){
    const frame=map.getBoundingClientRect();
    const rect={};
    for(const el of nodes){
      const b=el.getBoundingClientRect();
      const x=b.left-frame.left,y=b.top-frame.top;
      rect[el.dataset.node]={x,y,r:x+b.width,b:y+b.height,c:x+b.width/2,m:y+b.height/2};
    }
    const narrow=rect.proof.y>rect.intent.y+1;
    wires.replaceChildren();
    for(const [from,to,lane,kind] of links){
      const a=rect[from],b=rect[to],w=frame.width;
      let points,label;
      if(kind==='reconcile'&&!narrow){
        points=[[a.c,a.y],[a.c,20],[b.c,20],[b.c,b.y]];
        label=[(a.c+b.c)/2,24,t('home.wire.reconcile')];
      }else if(kind==='bind'&&narrow){
        points=[[a.x,a.m],[7,a.m],[7,13],[b.c,13],[b.c,b.y]];
        label=[w*.38,16,t('home.wire.bind')];
      }else if(kind==='bind'||kind==='reconcile'){
        const mid=(a.y+b.b)/2;
        points=[[a.c,a.y],[a.c,mid],[b.c-15,mid],[b.c-15,b.b]];
        if(!narrow)label=[(a.c+b.c)/2,mid+4,t('home.wire.bind')];
      }else if(kind==='keep'&&!narrow){
        const y=frame.height-19;
        points=[[a.c,a.b],[a.c,y],[11,y],[11,b.m],[b.x,b.m]];
        label=[(a.c+11)/2,y+4,t('home.wire.keepFail')];
      }else if(kind==='keep'){
        const mid=(a.b+b.y)/2;
        points=[[a.c-18,a.b],[a.c-18,mid],[b.c,mid],[b.c,b.y]];
        label=[w/2,mid+3,t('home.wire.keep')];
      }else if(narrow&&to==='gap'){
        points=[[a.r,a.m],[w-7,a.m],[w-7,b.m],[b.r,b.m]];
      }else if(Math.abs(a.y-b.y)<1){
        points=a.c<b.c?[[a.r,a.m],[b.x,b.m]]:[[a.x,a.m],[b.r,b.m]];
      }else{
        const x=a.c+(from==='harness'||(narrow&&from==='gate')?14:0);
        points=a.m<b.m?[[x,a.b],[x,b.y]]:[[x,a.y],[x,b.b]];
      }
      const [x,y]=points.at(-1),[px,py]=points.at(-2);
      const angle=Math.atan2(y-py,x-px)*180/Math.PI;
      const g=svg('g',{class:'arch-'+lane});
      const path=svg('path',{'data-edge':from+'-'+to,d:'M'+points.map(p=>p.join(' ')).join(' L')});
      g.append(path,svg('polygon',{points:'0,0 -7,-4 -7,4',transform:'translate('+x+' '+y+') rotate('+angle+')'}));
      if(label){
        const text=svg('text',{x:label[0],y:label[1]});
        text.textContent=label[2];
        g.append(text);
      }
      wires.append(g);
    }
    paint();
  }
  document.addEventListener('edge:langchange',()=>{choose(active,{scroll:false});draw();});
  draw();
  for(const b of [...nodes,...paths])b.onclick=()=>choose(b.dataset.node||b.dataset.path);
  new ResizeObserver(draw).observe(map);
}
architecture();
function preview() {
  const clip=one('#still'),button=one('#clip');
  let disabled=reduced.matches;
  const label=()=>{
    put(button,clip.paused?'home.preview.play':'home.preview.pause');
    button.setAttribute('aria-pressed',String(!clip.paused));
  };
  function start(){
    if(!clip.hasAttribute('src'))clip.src='survey/preview.mp4';
    clip.play().catch(label);
  }
  button.onclick=()=>{disabled=!clip.paused;disabled?clip.pause():start()};
  clip.onplay=clip.onpause=label;
  const watch=new IntersectionObserver(entries=>{
    for(const e of entries){
      if(!e.isIntersecting)clip.pause();
      else if(!disabled)start();
    }
  },{threshold:.2});
  watch.observe(clip);
  reduced.addEventListener('change',e=>{if(e.matches){disabled=true;clip.pause()}});
}
preview();

function studio(){
  const host=one('#model'),canvas=host.querySelector('canvas'),tools=one('.toolbar');
  const tag=one('.lidar-tag'),grasp=one('#grasp');
  let view=null,spin=!reduced.matches,active=true,exploded=false,wire=false,detail=false;
  function mode(expand,focus){
    exploded=expand;detail=focus;
    host.classList.toggle('detail',detail);
    grasp.hidden=!detail;
    grasp.setAttribute('aria-pressed','false');
    put(grasp,'home.toolbar.graspDown');
    put(one('#explode'),exploded?'home.toolbar.collapse':'home.toolbar.explode');
    put(one('#lidar'),detail?'home.toolbar.lidarBack':'home.toolbar.lidarShow');
    one('#explode').setAttribute('aria-pressed',String(exploded));
    one('#lidar').setAttribute('aria-pressed',String(detail));
  }
  const setSpin=on=>{
    spin=on;
    put(one('#orbit'),on?'home.toolbar.orbitPause':'home.toolbar.orbitAuto');
    one('#orbit').setAttribute('aria-pressed',String(on));
    view?.spin(on);
  };
  function fallback(){
    mode(false,false);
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
        onLidar(x,y,focus){
          tag.hidden=focus>0||x>.65||y<.042||y>.86;
          if(!tag.hidden){
            tag.style.setProperty('--lx',x*100+'%');
            tag.style.setProperty('--ly',y*100+'%');
          }
        },
        onInteract:()=>setSpin(false),onError:fallback
      });
      if(!view)return fallback();

      canvas.addEventListener('webglcontextlost',fallback,{once:true});
      if(new URLSearchParams(location.search).get('view')==='rig'){
        mode(false,true);
        view.lidar(true,true);
      }else setSpin(spin);
      one('#orbit').onclick=()=>setSpin(!spin);
      one('#lidar').onclick=()=>{
        mode(false,!detail);
        view.lidar(detail,reduced.matches);
      };
      grasp.onclick=()=>{
        const down=grasp.getAttribute('aria-pressed')!=='true';
        view.grasp(down,reduced.matches);
        grasp.setAttribute('aria-pressed',String(down));
        put(grasp,down?'home.toolbar.graspUp':'home.toolbar.graspDown');
      };
      one('#explode').onclick=()=>{
        mode(!exploded,false);
        view.expand(exploded,reduced.matches);
      };
      one('#mesh').onclick=e=>{
        wire=!wire;view.wire(wire);e.currentTarget.setAttribute('aria-pressed',String(wire));
      };
      one('#reset').onclick=()=>{
        view.reset();wire=false;
        mode(false,false);
        one('#mesh').setAttribute('aria-pressed','false');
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
  script.onload=load;script.onerror=fallback;script.src='robot.js?v=rig-1';
  document.head.appendChild(script);
}
studio();
