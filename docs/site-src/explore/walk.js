// SDD-133. A visitor's eye above a precomputed clearance mask, never a motion command.
import {entrance,fixture,slidingDoor} from './venues.js';

const tr=(key,vars)=>{const i=globalThis.EdgeI18N;return i?i.t(key,vars):key};
const i18nError=(key,vars)=>Object.assign(new Error(tr(key,vars)),{i18nKey:key,i18nVars:vars});

function decode(raw){
  if(Uint8Array.fromBase64)return Uint8Array.fromBase64(raw);
  const encoded=atob(raw),bytes=new Uint8Array(encoded.length);
  for(let i=0;i<encoded.length;i++)bytes[i]=encoded.charCodeAt(i);
  return bytes;
}

function occupancy(grid,[east,north],step) {
  const [height,width]=grid.shape;
  let bytes;
  return (x,y)=>{
    const col=Math.round((x-east)/step),row=Math.round((y-north)/step);
    if(col<0||row<0||col>=width||row>=height)return false;
    if(!bytes){
      bytes=decode(grid.data);
      if(bytes.length!==Math.ceil(width*height/8))throw i18nError('explore.error.walkMask');
    }
    const i=col+row*width;
    return !!(bytes[i>>3]&(1<<(i&7)));
  };
}

function landscape(world) {
  const free=occupancy(world,world.origin,world.step);
  // Every other sample of the outdoor grid stores a signed millimetre height.
  const rows=(world.shape[0]+1)/2,cols=(world.shape[1]+1)/2;
  let heights;
  const height=(x,y)=>{
    if(!heights){
      heights=new Int16Array(decode(world.height).buffer);
      if(heights.length!==rows*cols)throw i18nError('explore.error.terrain');
    }
    const bound=(v,n)=>Math.min(n-1.00001,Math.max(0,v));
    const col=bound((x-world.origin[0])/(world.step*2),cols);
    const row=bound((y-world.origin[1])/(world.step*2),rows);
    const pos=Math.floor(row)*cols+Math.floor(col),u=col%1,v=row%1;
    const sample=i=>heights[i]*(1-u)+heights[i+1]*u;
    return (sample(pos)*(1-v)+sample(pos+cols)*v)/1000;
  };
  return {free,height};
}

// A room's shell occludes the exterior mask. Only the entrance bridges that gap.
// Upstairs layers have separate masks and no implicit stair or lift connections.
export function navigation(nav,isOpen=()=>false) {
  const {rooms,floors}=nav, outside=landscape(nav.world);
  const ids=Object.keys(rooms);
  const indoor=new Map();
  function local(key,level,x,y){
    const id=key+'_'+level;
    const r=level===1?rooms[key]:floors?.[id];
    if(!r)return null;
    if(!indoor.has(id))indoor.set(id,occupancy(r.walk,r.origin,.05));
    return indoor.get(id)(x,y)?{key,z:r.base}:null;
  }
  function sample(x,y,key=null,level=1){
    if(!Number.isFinite(x)||!Number.isFinite(y)||!Number.isInteger(level)||level<1)return null;
    if(level!==1)return local(key,level,x,y);
    for(const k of ids){
      const d=rooms[k].door;
      const a=x-d.center[0],b=y-d.center[1],[u,v]=d.outward;
      const along=a*u+b*v,cross=a*v-b*u;
      if((k==='E1'||k==='W1')&&!isOpen(k)&&Math.abs(along)<.509&&Math.abs(cross)<d.width*.5+.42)return null;
      if(Math.abs(along)<.85&&Math.abs(cross)<d.width*.5-.48){
        return {key:along<0?k:null,z:rooms[k].base};
      }
      const point=local(k,1,x,y);
      if(point)return point;
    }
    return outside.free(x,y)?{key:null,z:outside.height(x,y)}:null;
  }
  function at(key,level,x,y) {
    const point=sample(x,y,key,level);
    if(!point||point.key!==key)return null;
    const r=rooms[key],dir=r?.look;
    const yaw=dir?Math.atan2(dir[1],dir[0]):0;
    return {x,y,z:point.z,key,level,yaw};
  }
  // Choose an open view through a 76° cone. The first segment of a route can
  // be a short turn beside a wall, which makes a poor initial viewpoint.
  function openView(p,preferred){
    const ranges=Array.from({length:48},(_,i)=>{
      const yaw=preferred+Math.PI*i/24,u=Math.cos(yaw),v=Math.sin(yaw);
      let d=.15;
      while(d<10&&local(p.key,p.level,p.x+u*d,p.y+v*d))d+=.15;
      return Math.sqrt(d);
    });
    let best=-Infinity,index=0;
    for(let i=0;i<ranges.length;i++){
      let score=.35*Math.cos(i*Math.PI/24);
      for(let j=-5;j<=5;j++)score+=ranges[(i+j+48)%48]*(1.4-.13*Math.abs(j));
      if(score>best){best=score;index=i;}
    }
    return preferred+index*Math.PI/24;
  }
  function spawn(key,where='lobby',level=1) {
    const r=rooms[key];
    if(!r)throw i18nError('explore.error.noBuilding');
    const d=r.door,[u,v]=d.outward;
    let pose;
    if(where==='outside'){
      // Keep a direct, unobstructed approach to the selected door.
      for(let i=0;i<=55;i++){
        const gap=1.05+i*.05;
        const p=at(null,1,d.center[0]+u*gap,d.center[1]+v*gap);
        if(!p)break;
        pose=p;
      }
      if(pose)pose.yaw=Math.atan2(-v,-u);
    }else if(where==='exhibit'){
      pose=at(key,1,...r.pad);
    }else{
      const floor=level===1?r:floors?.[key+'_'+level];
      if(!floor)throw i18nError('explore.error.noFloor');
      pose=at(key,level,...floor.start);
      if(pose){
        const next=floor.line?.find(([x,y])=>Math.hypot(x-pose.x,y-pose.y)>.62);
        const heading=next?Math.atan2(next[1]-pose.y,next[0]-pose.x):Math.atan2(-v,-u);
        pose.yaw=level>1?openView(pose,heading):Math.atan2(-v,-u);
      }
    }
    if(!pose)throw i18nError('explore.error.spawn');
    return pose;
  }
  function move(pose,dx,dy){
    const dist=Math.hypot(dx,dy);
    if(!Number.isFinite(dist)||!dist||dist>500)return pose;
    // Probe every half cell to prevent crossing a closed door on a long frame.
    const n=Math.ceil(dist/.025),u=dx/n,v=dy/n;
    const p={...pose};
    function advance(a,b){
      const x=p.x+a,y=p.y+b;
      const point=sample(x,y,p.key,p.level);
      if(!point||Math.abs(point.z-p.z)>=.102)return false;
      Object.assign(p,point,{x,y});
      return true;
    }
    for(let i=0;i<n;i++){
      if(advance(u,v))continue;
      if(!u||!v||(!advance(u,0)&&!advance(0,v)))break;
    }
    return p;
  }
  return {sample,at,spawn,move};
}

export function createWalk(nav,scene) {
  const {rooms}=nav,keys=Object.keys(rooms);
  const gates=new Map(['E1','W1'].map(k=>[k,{value:0,target:0,idle:0}]));
  const stands=new Map(),portals=new Map(),lit=new Set();
  const movement=navigation(nav,k=>gates.get(k)?.value===1);
  let animation=0;

  function ensure(key) {
    if(stands.has(key))return;
    const r=rooms[key];
    const station=fixture(key,r);
    scene.add(station.root);
    stands.set(key,station);
    const entry=entrance(scene,key,r);
    portals.set(key,entry);
    const gate=gates.get(key);
    if(gate)gate.draw=slidingDoor(entry,r);
  }
  function show(mode,key,level=1,pose=null){
    const slice=mode==='plan'||mode==='slice';
    for(const k of keys){
      const {door}=rooms[k];
      const near=pose&&Math.hypot(pose.x-door.center[0],pose.y-door.center[1])<30;
      const active=level===1&&((mode==='walk'&&(near||k===pose?.key||k===key))||(slice&&k===key));
      if(active)ensure(k);
      if(!stands.has(k))continue;
      stands.get(k).root.visible=active;
      portals.get(k).visible=active&&!slice;
    }
  }
  function action(p){
    if(!p||p.level!==1)return null;
    const room=rooms[p.key];
    if(room&&Math.hypot(p.x-room.pad[0],p.y-room.pad[1])<1.16){
      const active=lit.has(p.key);
      return {kind:'exhibit',key:p.key,labelKey:active?'explore.walk.exhibit.reset':'explore.walk.exhibit.light',active};
    }
    for(const [key,gate] of gates){
      const d=rooms[key].door;
      const a=p.x-d.center[0],b=p.y-d.center[1],[u,v]=d.outward;
      const dist=Math.abs(a*u+b*v);
      if(dist>2.1||Math.abs(a*v-b*u)>d.width*.5-.18)continue;
      const moving=gate.value!==gate.target,active=gate.target===1;
      const occupied=active&&dist<.57;
      const labelKey=moving?(active?'explore.walk.door.opening':'explore.walk.door.closing'):occupied?'explore.walk.door.clear':active?'explore.walk.door.close':'explore.walk.door.open';
      return {kind:'door',key,labelKey,active,disabled:moving||occupied};
    }
    return null;
  }
  function interact(p){
    const a=action(p);
    if(!a||a.disabled)return a;
    ensure(a.key);
    if(a.kind==='exhibit'){
      if(a.active)lit.delete(a.key);else lit.add(a.key);
      stands.get(a.key).toggle(!a.active);
      animation=.8;
    }else{
      const gate=gates.get(a.key);
      gate.target=a.active?0:1;
      gate.idle=0;
    }
    return action(p);
  }
  function update(dt,p){
    let dirty=false;
    if(animation>0){
      for(const stand of stands.values())stand.update(dt);
      animation=Math.max(0,animation-dt);
      dirty=true;
    }
    for(const [key,g] of gates){
      if(!g.value&&!g.target)continue;
      const [x,y]=rooms[key].door.center;
      const near=p?.level===1&&Math.hypot(p.x-x,p.y-y)<2.5;
      g.idle=near?0:g.idle+dt;
      if(g.idle>1)g.target=0;
      if(g.value===g.target)continue;
      g.value=g.target?Math.min(1,g.value+dt):Math.max(0,g.value-dt);
      g.draw(g.value*g.value*(3-2*g.value));
      dirty=true;
    }
    return dirty;
  }
  return {...movement,show,action,interact,update};
}
