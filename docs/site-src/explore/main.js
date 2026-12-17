import * as T from 'three';
import {corrections,sills} from './reference.js';
import {loadExplore} from './loader.js';
import {surfaces} from './materials.js';
import {createWalk} from './walk.js';
import {studio} from './render.js';
import {point,clamp,floorChart,radar} from './floor.js';

const $=id=>document.getElementById(id);
const i18n=window.EdgeI18N;
const tr=(key,vars,fallback)=>i18n.t(key,vars,fallback);
const dataKey=value=>{
  let hash=2166136261;
  for(let i=0;i<value.length;i++){hash^=value.charCodeAt(i);hash=Math.imul(hash,16777619)}
  return 'explore.data.'+(hash>>>0).toString(36);
};
const tData=value=>tr(dataKey(value),null,value);
const known=key=>Object.prototype.hasOwnProperty.call(window.EDGE_I18N_DICT||{},key);
const putData=(el,value)=>{
  const key=dataKey(value);
  if(known(key))i18n.put(el,key);
  else{el.removeAttribute('data-i18n');el.textContent=value}
  return el;
};
const setOwn=(el,value)=>{
  el.removeAttribute('data-i18n');el.removeAttribute('data-i18n-html');el.removeAttribute('data-i18n-vars');
  if(el.textContent!==value)el.textContent=value;
};
const i18nError=(key,vars)=>Object.assign(Error(tr(key,vars)),{i18nKey:key,i18nVars:vars});
const active=(id,on)=>$(id).setAttribute('aria-pressed',String(on));
const canvas=$('world'),host=$('viewport'),pi=Math.PI;
const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;
let messageTimer,dead=false,noticeRender=null;
function notice(render){
  noticeRender=typeof render==='function'?render:()=>tr(render);
  const el=$('message');setOwn(el,noticeRender());el.hidden=false;clearTimeout(messageTimer);
  messageTimer=setTimeout(()=>{el.hidden=true;noticeRender=null},2400);
}
function fail(error){
  dead=true;document.body.classList.remove('ready');
  $('splash').hidden=false;$('fallback').hidden=false;
  document.querySelector('progress').hidden=true;
  if(error&&error.i18nKey)i18n.put($('phase'),error.i18nKey,error.i18nVars);
  else i18n.put($('phase'),'explore.error.load');
}
$('retry').onclick=()=>location.reload();
canvas.addEventListener('webglcontextlost',()=>fail(i18nError('explore.error.gpu')));

function bounds(room){
  const x=room.ring.map(p=>p[0]),y=room.ring.map(p=>p[1]);
  const left=Math.min(...x),right=Math.max(...x),top=Math.max(...y),bottom=Math.min(...y);
  return {x:(left+right)/2,y:(top+bottom)/2,w:right-left,h:top-bottom,z:room.heights.at(-1)[1]};
}
const whole={x:-44,y:3,z:0,w:384,h:426};
function distance(cam,box,az,pitch,pad){
  // Fit the four projected corners, including the near edge of a tilted model.
  const v=Math.tan(cam.fov*pi/360),h=cam.aspect*v;
  let d=0;
  for(const a of [-box.w/2,box.w/2])for(const b of [-box.h/2,box.h/2]){
    const depth=a*Math.sin(az)-b*Math.cos(az);
    const right=a*Math.cos(az)+b*Math.sin(az);
    const near=depth*Math.cos(pitch);
    d=Math.max(d,near+Math.abs(right)/h,near+Math.abs(depth*Math.sin(pitch))/v);
  }
  return Math.max(5,pad*d);
}

async function boot(){
  if(!window.WebGL2RenderingContext||!canvas.getContext('webgl2',{alpha:false,antialias:false,powerPreference:'high-performance'}))
    throw i18nError('explore.error.webgl');
  const engine=studio(canvas),{scene,cam}=engine;
  const {root,nav}=await loadExplore((fraction,key)=>{
    document.querySelector('progress').value=fraction*.96;
    i18n.put($('phase'),key,{percent:Math.round(fraction*96)});
  });
  i18n.put($('phase'),'explore.phase.layout');
  const rooms=nav.rooms,keys=Object.keys(rooms),boxes={},pins={},items={},shells=[];
  const {light,groups}=surfaces(root,nav);
  // Keep a single frame for the surface repair, camera and robot reference lines.
  for(const [id,line] of Object.entries(corrections)){
    const [room,n]=id.split('_');
    const grid=n==='1'?rooms[room]:nav.floors[id];
    grid.line=line;
  }
  const strips=new T.BufferGeometry().setFromPoints(sills.map(([x,y,z])=>point(x,y,z)));
  const indices=[];
  for(let i=0;i<sills.length;i+=4)indices.push(i,i+1,i+2,i+2,i+3,i);
  strips.setIndex(indices);strips.computeVertexNormals();
  root.add(new T.Mesh(strips,new T.MeshStandardMaterial({color:0xb2aba0,roughness:.75,side:T.DoubleSide})));
  scene.add(root);
  const walk=createWalk(nav,scene),chart=floorChart(scene);
  const ray=new T.Raycaster(),held=new Set();
  let key='E1',level=1,mode='all',where='lobby',pose=null,evening=0,labels=true;
  let pitch=.79,az=.53,dist=560,center=new T.Vector3(),pathMode=false,trialCaption=null;
  let flight=null,dirty=true,stickX=0,stickY=0,previous=0,prevVisible='';
  const gallery=()=>mode==='all'||mode==='focus';
  const current=()=>level===1?rooms[key]:nav.floors[key+'_'+level];
  const focusPoint=()=>point(boxes[key].x,boxes[key].y,boxes[key].z*.46);

  for(const k of keys){
    const info=rooms[k],label=info.style.label;
    boxes[k]=bounds(info);
    const shell=root.getObjectByName('shell'+k);
    shell.userData.id=k;shells.push(shell);
    const pin=pins[k]=document.createElement('button');
    pin.className='pin';
    const id=document.createElement('b');
    id.textContent=k;pin.append(id,putData(document.createElement('span'),label));pin.onclick=()=>go('focus',k);
    $('markers').append(pin);
    const entry=items[k]=document.createElement('button');
    entry.dataset.key=k;
    const floors=document.createElement('small');i18n.put(floors,'explore.unit.floors',{n:info.levels});
    entry.append(id.cloneNode(true),putData(document.createElement('span'),label),floors);
    entry.onclick=()=>{directory(false);go('focus',k)};
    $('list').append(entry);
  }
  const features=['E1','W1','NW','NE1','N2','E4','W2','G2','E2','E3','MW2','East'];
  // Labels are live projections of each building. Reserve space around controls.
  function projectLabels(){
    $('markers').hidden=!labels||!gallery();
    if($('markers').hidden)return;
    const w=canvas.clientWidth,h=canvas.clientHeight;
    const free=[];
    for(const id of ['panel','picker','floorbar']){
      const b=$(id).getBoundingClientRect(),top=canvas.getBoundingClientRect().top;
      if(b.width)free.push([b.left,b.top-top,b.right,b.bottom-top]);
    }
    let shown=0;
    for(const k of new Set([key,...features,...keys])){
      const b=boxes[k],v=point(b.x,b.y,b.z+.8).project(cam);
      const x=(v.x+1)*w/2,y=(1-v.y)*h/2-16;
      const pin=pins[k],chosen=k===key;
      pin.hidden=false;
      const half=Math.max(64,pin.offsetWidth/2);
      const limit=mode==='focus'?1:w<720?6:dist>350?9:13;
      pin.hidden=(!chosen&&shown>=limit)||v.z>1||v.z<0||x<half+2||x>w-half-2||y<(w<720?86:36)||y>h-32||
        free.some(([a,b,c,d])=>x+half>a&&x-half<c&&y+20>b&&y-35<d);
      if(pin.hidden)continue;
      pin.style.left=x+'px';pin.style.top=y+'px';shown++;
      pin.classList.toggle('is-active',chosen);
      free.push([x-half,y-32,x+half,y+21]);
    }
  }
  const floorParts=[],exterior=[];
  for(const mesh of root.children){
    const match=mesh.name.match(/^(?:rooms|lid)([A-Za-z0-9]+)_(\d+)(Cap)?$/);
    if(!match){exterior.push(mesh);continue}
    floorParts.push({mesh,k:match[1],l:+match[2],cap:!!match[3]});
  }
  function visibility(){
    const moving=mode==='walk',cut=mode==='slice';
    const near=new Set([key]);
    if(moving&&level===1){
      for(const k of keys){
        const [x,y]=rooms[k].door.center;
        if(Math.hypot(pose.x-x,pose.y-y)<30)near.add(k);
      }
    }
    const signature=[mode,key,level,...near].join('/');
    if(signature===prevVisible)return;
    prevVisible=signature;
    for(const part of floorParts){
      part.mesh.visible=part.l===level && (cut?part.k===key&&!part.cap:
        (moving||mode==='focus')&&near.has(part.k));
    }
    // The closed upper-floor shell occludes the landscape and all other buildings.
    for(const mesh of exterior)mesh.visible=!cut&&(!moving||level===1||mesh.userData.id===key);
    walk.show(mode,key,level,pose);
  }
  function directory(open){
    $('directory').hidden=!open;
    $('browse').setAttribute('aria-expanded',String(open));
    if(open){held.clear();$('filter').value='';filter();$('filter').focus()}
    dirty=true;
  }
  function filter(){
    const s=$('filter').value.trim().toLowerCase();
    let count=0;
    for(const k of keys){
      const label=rooms[k].style.label;
      items[k].hidden=!(k+' '+label+' '+tData(label)).toLowerCase().includes(s);
      if(!items[k].hidden)count++;
    }
    $('noMatch').hidden=count>0;
  }
  $('filter').oninput=filter;
  $('filter').onkeydown=e=>{
    if(e.key==='Enter')Object.values(items).find(b=>!b.hidden)?.click();
  };
  $('browse').onclick=()=>directory(true);
  $('close').onclick=()=>directory(false);
  document.addEventListener('pointerdown',e=>{
    if(!$('directory').hidden&&!$('picker').contains(e.target))directory(false);
  });
  function syncTexts(){
    const r=rooms[key],out=mode==='walk'&&!pose.key;
    setOwn($('kicker'),mode==='all'?tr('explore.kicker.all'):
      out?tr('explore.kicker.outside',{key}):
      mode==='focus'?tr('explore.kicker.focus',{key,n:r.levels}):
      tr('explore.kicker.floor',{key,level}));
    setOwn($('title'),mode==='all'?tr('explore.title.map'):tData(r.style.label)+(out?' · '+tr('explore.title.outside'):''));
    const caption=mode==='all'?tr('explore.caption.all'):
      out?tr('explore.caption.outside'):
      pathMode&&trialCaption?tr(trialCaption.key,{d:trialCaption.distance}):
      mode==='slice'?tr('explore.caption.slice'):
      tData(r.style.style)+' · '+tr(mode==='focus'?'explore.caption.focusSuffix':'explore.caption.walkSuffix');
    setOwn($('caption'),caption);
    setOwn($('hint'),tr(gallery()?'explore.hint.gallery':pathMode?'explore.hint.trial':'explore.hint.view'));
    const actions=mode==='all'?['explore.action.enterEast','explore.action.slice','']:
      mode==='focus'?['explore.action.enter','explore.action.slice','explore.action.outside']:
      mode==='slice'?['explore.action.enterFloor',pathMode?'explore.action.endTrial':'explore.action.trial','explore.action.back']:
      [level>1?'explore.action.ground':out?'explore.action.enter':'explore.action.exhibit','explore.action.slice',out?'explore.action.overview':'explore.action.outside'];
    setOwn($('enter').firstElementChild,tr(actions[0]));
    setOwn($('secondary'),tr(actions[1]));
    setOwn($('third'),actions[2]?tr(actions[2]):'');
  }
  function sync(){
    const r=rooms[key],out=mode==='walk'&&!pose.key;
    host.dataset.mode=mode;host.dataset.building=key;host.dataset.level=level;
    active('all',gallery());active('walk',mode==='walk');active('slice',mode==='slice');
    $('labels').disabled=!gallery();
    $('reticle').hidden=$('stick').hidden=$('minimap').hidden=mode!=='walk';
    $('floorbar').hidden=gallery()||out||r.levels===1;
    $('floor').replaceChildren(...Array.from({length:r.levels},(_,i)=>new Option((i+1)+'F',i+1)));
    $('floor').value=level;$('down').disabled=level===1;$('up').disabled=level===r.levels;
    for(const k of keys)items[k].setAttribute('aria-current',String(k===key));
    $('third').hidden=mode==='all'||(mode==='walk'&&level>1);
    $('use').hidden=true;
    syncTexts();
    dirty=true;
  }
  function address(){
    const id=mode==='all'?'all':key+'-'+level+'-'+(mode==='walk'?where:mode);
    if(location.hash!=='#'+id)history.replaceState(null,'','#'+id);
  }
  function reframe(animate=false){
    if(mode==='walk')return;
    cam.fov=mode==='slice'?34:32;
    const b=boxes[key],cut=mode==='slice';
    const aim=mode==='all'?point(whole.x,whole.y,0):cut?
      point(b.x,b.y,rooms[key].heights[level-1][0]+1):focusPoint();
    const a=mode==='all'?(cam.aspect<.85?.12:.61):cut?((b.w>=b.h)===(cam.aspect>=1)?0:pi/2):Math.atan2(rooms[key].door.outward[0],-rooms[key].door.outward[1])+.48;
    const t=mode==='all'?(cam.aspect<.85?1.12:.66):cut?1.12:.60;
    const box=mode==='all'?whole:b;
    const d=distance(cam,box,a,t,mode==='all'?(cam.aspect<.85?1.01:1.08):cam.aspect<1?1.28:1.17)+(mode==='focus'?b.z*1.4+8:0);
    if(animate&&!reduced){
      flight={time:performance.now(),from:center.clone(),to:aim,az,a:Math.atan2(Math.sin(a-az),Math.cos(a-az)),pitch,t,dist,d};
    }else{
      center.copy(aim);az=a;pitch=t;dist=d;
    }
  }
  function go(next,k=key,n=1,spot='lobby',custom=null,write=true){
    const fly=gallery()&&(next==='focus'||next==='all');
    flight=null;held.clear();pathMode=false;trialCaption=null;chart.clear();
    mode=next;key=next==='all'?'E1':k;level=n;where=spot;
    pose=mode==='walk'?(custom||walk.spawn(key,where,n)):null;
    if(pose)pitch=where==='exhibit'?-.24:-.12;
    else reframe(fly);
    sync();visibility();
    if(write)address();
  }
  function restore(){
    const m=/^([a-zA-Z0-9]+)-([1-9]\d?)-(lobby|slice|focus|outside|exhibit)$/.exec(location.hash.slice(1));
    if(m&&(m[2]==='1'||m[3]==='lobby'||m[3]==='slice')&&Object.hasOwn(rooms,m[1])&&+m[2]>=1&&+m[2]<=rooms[m[1]].levels){
      const kind=m[3],n=kind==='slice'||kind==='lobby'?+m[2]:1;
      go(kind==='slice'||kind==='focus'?kind:'walk',m[1],n,kind,null,false);
    }else go('all','E1',1,'lobby',null,false);
    flight=null;
    reframe();
  }
  function trial(x,y){
    const route=chart.draw(current(),x,y);
    if(!route){notice('explore.notice.blockedTarget');return}
    trialCaption={key:x===undefined?'explore.caption.reference':'explore.caption.trial',distance:route.distance.toFixed(2)};
    syncTexts();dirty=true;
  }
  function floor(n){if(n>=1&&n<=rooms[key].levels)go(mode,key,n)}
  $('floor').onchange=()=>floor(+$('floor').value);
  $('up').onclick=()=>floor(level+1);$('down').onclick=()=>floor(level-1);
  $('all').onclick=()=>go('all');$('slice').onclick=()=>go('slice',key,level);
  $('walk').onclick=()=>go('walk',key,level);
  $('minimap').onclick=()=>go(pose?.key?'slice':'all',key,level);
  $('enter').onclick=()=>{
    if(mode==='walk')go('walk',key,1,level>1||!pose.key?'lobby':'exhibit');
    else go('walk',key,level);
  };
  $('secondary').onclick=()=>{
    if(mode!=='slice')return go('slice',key,level);
    pathMode=!pathMode;trialCaption=null;sync();
    if(pathMode)trial();else chart.clear();
  };
  $('third').onclick=()=>mode==='slice'||mode==='walk'&&!pose.key?go('all'):go('walk',key,1,'outside');
  $('labels').onclick=()=>{labels=!labels;active('labels',labels);projectLabels()};
  $('sun').onclick=()=>{
    evening=1-evening;active('sun',!!evening);light.value=evening?.84:1;
    notice(evening?'explore.notice.dusk':'explore.notice.day');dirty=true;
  };
  $('reset').onclick=()=>go(mode,key,level,where);
  $('north').onclick=()=>{flight=null;if(pose)pose.yaw=pi/2;else az=0;dirty=true};
  $('dismiss').onclick=()=>$('guide').close();
  $('help').onclick=()=>{held.clear();$('guide').showModal()};
  if(!document.fullscreenEnabled)$('fullscreen').hidden=true;
  $('fullscreen').onclick=async()=>{
    try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}
    catch{notice('explore.notice.fullscreen')}
  };
  function use(){
    const action=walk.interact(pose);
    if(action?.kind==='exhibit')notice(action.active?()=>tData(rooms[key].style.task)+' · '+tr('explore.use.exhibitActive'):'explore.notice.exhibitReset');
    dirty=true;
  }
  $('use').onclick=use;

  function pick(e){
    if(mode==='walk')return;
    const rect=canvas.getBoundingClientRect();
    ray.setFromCamera(new T.Vector2((e.clientX-rect.left)*2/rect.width-1,1-(e.clientY-rect.top)*2/rect.height),cam);
    if(gallery()){
      const hit=ray.intersectObjects(shells,false)[0];
      if(hit)go('focus',hit.object.userData.id);
      else if(mode==='focus')go('all');
    }else{
      const hit=ray.intersectObject(groups[key+'_'+level].space,false)[0];
      if(!hit)return notice('explore.notice.pickFloor');
      const x=hit.point.x,y=-hit.point.z;
      if(Math.abs(hit.point.y-current().base)>.14)return notice('explore.notice.emptyGround');
      if(pathMode)return trial(x,y);
      const p=walk.at(key,level,x,y);
      if(p)go('walk',key,level,'lobby',p);
      else notice('explore.notice.noSpace');
    }
  }
  const pointers=new Map();
  function pan(dx,dy){
    const m=2*dist*Math.tan(cam.fov*pi/360)/canvas.clientHeight;
    center.x+=(-Math.cos(az)*dx-Math.sin(az)*dy)*m;
    center.z+=(Math.sin(az)*dx-Math.cos(az)*dy)*m;
    const b=mode==='slice'?boxes[key]:whole;
    center.x=clamp(center.x,b.x-b.w*.5,b.x+b.w*.5);
    center.z=clamp(center.z,-b.y-b.h*.5,-b.y+b.h*.5);
  }
  function zoom(s){dist=clamp(dist*s,mode==='slice'?2:12,mode==='slice'?440:2200)}
  canvas.addEventListener('pointerdown',e=>{
    canvas.setPointerCapture(e.pointerId);flight=null;
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY,pan:e.button!==0||e.shiftKey,moved:0});
    if(pointers.size>1)for(const p of pointers.values())p.moved=15;
  });
  canvas.addEventListener('pointermove',e=>{
    const p=pointers.get(e.pointerId);if(!p)return;
    const dx=e.clientX-p.x,dy=e.clientY-p.y;
    p.moved+=Math.hypot(dx,dy);
    const second=[...pointers.values()].find(v=>v!==p);
    if(pose){
      pose.yaw-=dx*.005;pitch=clamp(pitch-dy*.004,-1.49,1.49);
    }else if(second){
      const r=Math.hypot(second.x-e.clientX,second.y-e.clientY);
      if(r>2)zoom(Math.hypot(second.x-p.x,second.y-p.y)/r);
      pan(dx*.5,dy*.5);
    }else if(p.pan)pan(dx,dy);
    else{az-=dx*.005;pitch=clamp(pitch+dy*.005,.13,1.565)}
    p.x=e.clientX;p.y=e.clientY;dirty=true;
  });
  canvas.onpointerup=e=>{
    const p=pointers.get(e.pointerId);pointers.delete(e.pointerId);
    if(p&&p.moved<5&&!p.pan)pick(e);
  };
  canvas.onlostpointercapture=canvas.onpointercancel=e=>pointers.delete(e.pointerId);
  canvas.oncontextmenu=e=>e.preventDefault();
  canvas.addEventListener('wheel',e=>{
    e.preventDefault();if(pose)return;
    flight=null;zoom(Math.exp(clamp(e.deltaY*.0012,-.35,.35)));dirty=true;
  },{passive:false});
  const stick=$('stick');
  function steer(e){
    if(!stick.hasPointerCapture(e.pointerId))return;
    const b=stick.getBoundingClientRect(),x=e.clientX-b.x-b.width/2,y=e.clientY-b.y-b.height/2;
    const max=.32*b.width,scale=Math.max(max,Math.hypot(x,y));
    stickX=x/scale;stickY=y/scale;
    stick.firstElementChild.style.transform='translate('+(stickX*max)+'px,'+(stickY*max)+'px)';
  }
  stick.onpointerdown=e=>{stick.setPointerCapture(e.pointerId);steer(e)};
  stick.onpointermove=steer;
  function release(){stickX=stickY=0;stick.firstElementChild.style.transform=''}
  stick.onlostpointercapture=stick.onpointercancel=stick.onpointerup=release;
  window.addEventListener('keydown',e=>{
    if($('guide').open||e.ctrlKey||e.metaKey||e.altKey)return;
    if(e.key==='Escape'){
      if(!$('directory').hidden)directory(false);
      else go('all');
      return;
    }
    if(e.target.matches('input,select'))return;
    if(e.code==='KeyE'&&!e.repeat&&pose)use();
    if(e.code==='KeyR'&&!e.repeat)$('reset').click();
    if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','KeyW','KeyA','KeyS','KeyD',
        'ShiftLeft','ShiftRight'].includes(e.code)){held.add(e.code);if(e.key.startsWith('Arrow'))e.preventDefault()}
  });
  window.addEventListener('keyup',e=>held.delete(e.code));
  window.addEventListener('blur',()=>{held.clear();release()});
  window.addEventListener('hashchange',restore);
  function advance(dt){
    const is=(a,b)=>Number(held.has(a)||held.has(b));
    const f=is('ArrowUp','KeyW')-is('ArrowDown','KeyS')-stickY;
    const r=is('ArrowRight','KeyD')-is('ArrowLeft','KeyA')+stickX;
    if(!f&&!r)return;
    dirty=true;flight=null;
    if(!pose){pan(-r*420*dt,f*420*dt);return}
    const speed=(is('ShiftLeft','ShiftRight')?4.4:1.85)*dt/Math.max(1,Math.hypot(f,r));
    const c=Math.cos(pose.yaw),s=Math.sin(pose.yaw);
    const p=walk.move(pose,speed*(c*f+s*r),speed*(s*f-c*r));
    const change=p.key!==pose.key;
    pose=p;
    if(change){
      if(p.key)key=p.key;
      where=p.key?'lobby':'outside';sync();address();
    }
  }
  function draw(){
    visibility();cam.up.set(0,1,0);
    if(mode==='all'){
      const w=canvas.clientWidth,h=canvas.clientHeight;
      cam.setViewOffset(w,h,0,.063*h,w,h);
    }else if(cam.view?.enabled)cam.clearViewOffset();
    if(pose){
      cam.fov=cam.aspect<1?86:68;cam.near=.028;cam.far=310;
      cam.position.copy(point(pose.x,pose.y,pose.z+1.52));
      cam.lookAt(cam.position.clone().add(point(Math.cos(pose.yaw),Math.sin(pose.yaw),Math.tan(pitch))));
      radar($('radar'),nav,pose);
      const act=walk.action(pose);
      $('use').hidden=!act;
      if(act){$('use').disabled=!!act.disabled;setOwn($('use'),'E\u3000'+tr(act.labelKey))}
    }else{
      cam.fov=mode==='slice'?34:32;cam.near=Math.max(.055,dist/180);cam.far=Math.max(1800,dist*3);
      const radius=dist*Math.cos(pitch);
      cam.position.copy(center).add(point(Math.sin(az)*radius,-Math.cos(az)*radius,Math.sin(pitch)*dist));
      cam.lookAt(center);
    }
    const b=mode==='slice'?boxes[key]:whole;
    engine.draw(mode,point(b.x,b.y,mode==='slice'?current().base-.62:-5.45),new T.Vector2(b.w/2,b.h/2),evening,exterior);
    $('north').querySelector('svg').style.transform='rotate('+(pose?pose.yaw-pi/2:az)+'rad)';
    projectLabels();dirty=false;
  }
  function loop(now){
    if(dead)return;
    if(!document.hidden){
      const dt=Math.min(.08,(now-previous)/1000);
      if(flight){
        const v=flight,t=clamp((now-v.time)/680,0,1),e=t*t*(3-2*t);
        center.lerpVectors(v.from,v.to,e);
        az=v.az+v.a*e;pitch=T.MathUtils.lerp(v.pitch,v.t,e);
        dist=T.MathUtils.lerp(v.dist,v.d,e);
        dirty=true;
        if(t===1)flight=null;
      }
      advance(dt);
      if(walk.update(dt,pose))dirty=true;
      if(dirty)draw();
    }
    previous=now;requestAnimationFrame(loop);
  }
  document.addEventListener('edge:langchange',()=>{
    syncTexts();
    if(noticeRender&&!$('message').hidden){
      const value=noticeRender();
      if($('message').textContent!==value)$('message').textContent=value;
    }
    if(pose){
      const act=walk.action(pose);
      if(act)setOwn($('use'),'E\u3000'+tr(act.labelKey));
    }
    dirty=true;
  });
  new ResizeObserver(()=>{
    engine.resize();flight=null;reframe();dirty=true;
  }).observe(canvas);
  restore();draw();
  document.body.classList.add('ready');$('splash').hidden=true;dirty=true;
  requestAnimationFrame(loop);
}
boot().catch(fail);
