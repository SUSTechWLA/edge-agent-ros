// The wheel-arm study is an illustration, not a pose trace. Only the payload state is indexed by the log.
import * as T from 'three';
import {RoundedBoxGeometry} from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import {RoomEnvironment} from 'three/examples/jsm/environments/RoomEnvironment.js';
import {OrbitControls} from 'three/examples/jsm/controls/OrbitControls.js';

const V=(x,y,z)=>new T.Vector3(x,y,z);
export function createRover(canvas,{capture=false,lite=false,onInteract=()=>{},onError=()=>{}}={}) {
const options={alpha:true, antialias:true, powerPreference:'low-power',preserveDrawingBuffer:capture};
const context=canvas.getContext('webgl2',options);
if(!context)return null;
const renderer=new T.WebGLRenderer({...options,canvas,context});
const scene = new T.Scene(), camera=new T.OrthographicCamera();
const env=new T.PMREMGenerator(renderer),room=new RoomEnvironment();
const lightMap=env.fromScene(room,0.04);
scene.environment=lightMap.texture;
env.dispose();
room.dispose();
scene.environmentIntensity=.88;
renderer.shadowMap.enabled=true;
renderer.shadowMap.type=T.PCFSoftShadowMap;
renderer.shadowMap.autoUpdate=false;
renderer.shadowMap.needsUpdate=true;
const controls=new OrbitControls(camera,canvas);
controls.enablePan=false;
controls.minZoom=.6;controls.maxZoom=2.75;
controls.maxPolarAngle=Math.PI*.485;
controls.target.set(.10,1.59,0);
controls.autoRotateSpeed=.82;
const group=(parent,x=0,y=0,z=0)=>{const obj=new T.Group();obj.position.set(x,y,z);parent.add(obj);return obj};
const world=group(scene),bot=group(world),arm=group(bot),scan=group(world);

const mat=(color,metalness=.25,roughness=.42)=>new T.MeshStandardMaterial({color,metalness,roughness});
const light=color=>new T.MeshBasicMaterial({color});
const white=mat(0xd9e6e9,.39,.28),edge=mat(0x8397a2,.67,.32),silver=mat(0x9fadb2,.8,.23),dark=mat(0x18242e,.58,.31),
carbon=mat(0x0a1017,.19,.5),tire=mat(0x0b1117,.12,.78),tread=mat(0x1d2832,.26,.7),
teal=light(0x4af7db),amber=mat(0xff6927,.25,.3),lens=mat(0x082d39,.74,.15),gold=light(0xff9e55);
const geos = new Map();
function shape(p,g,m,x,y,z){
  const mesh=new T.Mesh(g,m);mesh.position.set(x,y,z);p.add(mesh);mesh.castShadow=true;mesh.receiveShadow=true;return mesh;
}
function box(p,m,x,y,z,a,b,c,r=.02){
  const key=[a,b,c,r].join('b');if(!geos.has(key))geos.set(key,r>0?new RoundedBoxGeometry(a,b,c,lite?1:2,Math.min(a/2,b/2,c/2,r)):new T.BoxGeometry(a,b,c));
  return shape(p,geos.get(key),m,x,y,z)
}
function cyl(p,m,x,y,z,r,h,axis='y',n=32){
  const key=[r,h,n].join('c');if(!geos.has(key))geos.set(key,new T.CylinderGeometry(r,r,h,n));
  const v=shape(p,geos.get(key),m,x,y,z);
  if(axis==='x')v.rotation.z=Math.PI/2;
  if(axis==='z')v.rotation.x=Math.PI/2;
  return v
}
function torus(p,m,x,y,z,r,t,axis='z'){
  const item=shape(p,new T.TorusGeometry(r,t,8,56),m,x,y,z);
  if(axis==='y')item.rotation.x=Math.PI/2;return item
}
function tube(p,m,points,r){
  const curve=new T.CatmullRomCurve3(points.map(a=>V(...a)));
  return shape(p,new T.TubeGeometry(curve,24,r,7,false),m,0,0,0)
}
function decal(p,text,x,y,z,w,h,size=96){
  const art=document.createElement('canvas');art.width=700;art.height=140;
  const ctx=art.getContext('2d');ctx.font='bold '+size+'px Arial';ctx.fillStyle='#142630';ctx.fillText(text,10,108);
  const map=new T.CanvasTexture(art);map.colorSpace=T.SRGBColorSpace;
  const q=shape(p,new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({map,transparent:true}),x,y,z);q.castShadow=false;
}
box(bot,carbon,0,.61,0,2.98,.57,1.51,.13);
box(bot,dark,-.015,.91,0,3.10,.21,1.68,.085);
box(bot,white,0,1.086,0,3.19,.304,1.79,.09);
box(bot,dark,0,1.242,0,2.96,.075,1.59,.04);
box(bot,edge,0,1.29,0,2.74,.04,1.42,.02);
for(let s of [-1,1]){
  box(bot,carbon,1.591,1.074,s*.545,.036,.164,.52,.025);
  box(bot,teal,1.613,1.087,s*.545,.016,.044,.4,.008);
  box(bot,dark,1.45,.725,s*.42,.4,.21,.33,.04);
  box(bot,amber,1.672,.717,s*.42,.055,.13,.195,.02);
  box(bot,dark,0,.836,s*.91,1.05,.18,.11,.02);
  for(let k=0;k<8;k++)box(bot,carbon,-.352+.1*k,.83,s*.97,.045,.111,.02,.006).rotation.z=-.3;
  box(bot,white,-.14,.614,s*.801,.73,.2,.09,.03);
  for(let i=0;i<5;i++)box(bot,dark,-1.3+i*.078,1.08,s*.893,.035,.135,.015,.002).rotation.z=-.35;
  box(bot,teal,.873,1.07,s*.897,.377,.033,.013,.003);
  for(let a of [-1,1]){
    const wheel=group(bot,a*1.05,.525,s*.89);
    cyl(wheel,tire,0,0,0,.48,.45,'z',56);
    torus(wheel,tire,0,0,s*.172,.388,.105);
    for(let i=0;i<32;i++){
      let u=i*Math.PI/16;
      const q=group(wheel);q.rotation.z=u;
      for(let sign of [-1,1])box(q,tread,0,.486,.106*sign,.075,.073,.204,.009).rotation.y=sign*.24;
    }
    cyl(wheel,dark,0,0,.257*s,.345,.072,'z',48);
    torus(wheel,silver,0,0,s*.3,.312,.016);
    cyl(wheel,edge,0,0,s*.3,.233,.028,'z',12);
    cyl(wheel,carbon,0,0,s*.315,.185,.054,'z',12);
    cyl(wheel,silver,0,0,s*.334,.101,.05,'z',12);
    for(let i=0;i<6;i++){
      const hub=group(wheel);hub.rotation.z=i*Math.PI/3;
      cyl(hub,white,0,.26,.303*s,.019,.034,'z',6);
      box(hub,dark,0,.174,s*.334,.061,.142,.028,.006);
    }
    cyl(wheel,amber,0,0,s*.36,.053,.016,'z',12);
    for(let j=0;j<3;j++)cyl(bot,dark,a*1.25,1.32,s*(.32+j*.155),.025,.02,'y',6)
  }
}
decal(bot,'EDGE   /   01',.12,1.081,.898,.98,.167);
for(let k=0;k<8;k++)box(bot,dark,-1.18+k*.11,1.32,-.27,.052,.022,.62,.008);
const sensor=group(bot,-1.09,1.31,.28);
box(sensor,dark,0,.08,0,.52,.12,.5,.06);
cyl(sensor,silver,0,.19,0,.22,.15);
cyl(sensor,lens,0,.35,0,.202,.185);
cyl(sensor,teal,0,.42,0,.212,.024);
cyl(sensor,white,0,.49,0,.22,.113);
cyl(sensor,dark,0,.55,0,.11,.014);
for(let z of [-.625,.625]){
  cyl(bot,carbon,-1.34,1.48,z,.04,.32);
  cyl(bot,edge,-1.34,1.67,z,.025,.117);
  cyl(bot,dark,-1.34,1.92,z,.016,.45);
}
const eyes=group(bot,1.33,1.45,0);
box(eyes,dark,0,-.07,0,.16,.18,.48,.032);
box(eyes,white,0,.073,0,.259,.21,.885,.059);
box(eyes,carbon,.131,.074,0,.045,.148,.83,.029);
for(let z of [-.315,-.146,.315]){
  cyl(eyes,silver,.161,.075,z,.057,.02,'x');
  cyl(eyes,lens,.177,.075,z,.046,.02,'x');
}
box(eyes,teal,.161,.075,.103,.029,.021,.058,.004);
for(let [y,r,h,m] of [[1.37,.466,.118,dark],[1.469,.401,.09,silver],[1.535,.388,.044,teal],[1.643,.364,.177,white],[1.761,.321,.066,carbon]]){
  cyl(arm,m,-.255,y,0,r,h,'y',48)
}
const A=[-.25,1.93],B=[-.804,3.023],C=[.46,3.584],D=[1.397,3.1];
function link([x,y],[u,v],w){
  const length=Math.hypot(x-u,y-v), p=group(arm,(u+x)/2,(y+v)/2);
  p.rotation.z=-Math.atan2(u-x,v-y);
  box(p,carbon,0,0,0,w*.89,length,w*1.05,.075);
  for(let s of [-1,1]){
    box(p,white,0,0,s*w*.428,w,length-.052,w*.33,.059);
    box(p,edge,.015,0,s*w*.593,w*.26,length*.484,.013,.009);
    for(let j of [-1,1])cyl(p,dark,.018,j*length*.19,s*w*.613,.021,.016,'z',6);
  }
  box(p,dark,0,0,0,w*1.02,.099,w*1.188,.025);
  box(p,teal,0,.008,w*.601,w*.61,.023,.016,.006);
}
function joint([x,y],r){
  cyl(arm,dark,x,y,0,r,r*2.48,'z',48);
  for(let s of [-1,1]){
    cyl(arm,white,x,y,s*r*1.12,r*.95,r*.54,'z',48);
    cyl(arm,carbon,x,y,s*r*1.41,r*.759,r*.08,'z',48);
    cyl(arm,edge,x,y,s*r*1.457,r*.48,r*.1,'z',32);
    torus(arm,teal,x,y,s*r*1.512,r*.415,.011);
    cyl(arm,dark,x,y,s*r*1.53,r*.239,r*.098,'z',12);
    for(let j=0;j<6;j++)cyl(arm,silver,x+Math.sin(j*Math.PI/3)*r*.61,y+Math.cos(j*Math.PI/3)*r*.61,s*r*1.49,r*.052,r*.06,'z',6)
  }
}
link(A,B,.42);link(B,C,.37);link(C,D,.308);
joint(A,.28);joint(B,.241);joint(C,.208);joint(D,.183);
tube(arm,carbon,[[-.58,1.65,-.08],[-.914,2.063,-.11],[-1.1,2.85,-.104],[-.95,3.32,-.09],[-.434,3.51,-.07],[.34,3.75,-.089],[.81,3.72,-.08],[1.31,3.39,-.065],[1.52,3.11,-.07]],.038);
tube(arm,amber,[[-.412,1.65,.125],[-.759,2.23,.113],[-1.08,2.922,.114],[-.951,3.254,.098],[-.416,3.475,.091],[.32,3.738,.09],[.762,3.702,.094],[1.26,3.374,.08],[1.478,3.11,.08]],.019);
const claw=group(arm,D[0],D[1],0);claw.rotation.z=.22;
cyl(claw,dark,0,-.22,0,.138,.235);
cyl(claw,amber,0,-.293,0,.146,.054);
box(claw,white,0,-.4,0,.35,.174,.37,.042);
for(let s of [-1,1]){
  box(claw,carbon,0,-.565,s*.183,.167,.24,.079,.019).rotation.x=-s*.449;
  box(claw,edge,0,-.776,s*.224,.122,.263,.066,.018);
  box(claw,dark,0,-.82,s*.187,.149,.18,.052,.009);
  cyl(claw,amber,.084,-.55,s*.18,.035,.03,'x',8)
}
const cube=box(claw,new T.MeshStandardMaterial({color:0xff6a24,emissive:0xba3514,emissiveIntensity:.57}),0,-.854,0,.316,.306,.318,.026);
cube.add(new T.LineSegments(new T.EdgesGeometry(new T.BoxGeometry(.318,.309,.318)),new T.LineBasicMaterial({color:0xffce89})));
const direct=new T.DirectionalLight(0xfff6ea,2.2);
direct.position.set(3,7,4);direct.castShadow=true;direct.shadow.mapSize.set(lite?512:1024,lite?512:1024);
Object.assign(direct.shadow.camera,{left:-4,right:4,top:4,bottom:-4,near:.15,far:17});
direct.shadow.normalBias=.007;scene.add(direct);
const rim=new T.DirectionalLight(0x6ee8fc,3.1);rim.position.set(-2,3,-4);scene.add(rim);
const floor=new T.Mesh(new T.PlaneGeometry(15,15),new T.ShadowMaterial({opacity:.62}));
floor.rotation.x=-Math.PI/2;floor.receiveShadow=true;world.add(floor);
for(let r of [2.22,2.28,2.94,3,3.75]){
  const line=new T.Mesh(new T.RingGeometry(r,r+(r==2.28?.018:.006),160),new T.MeshBasicMaterial({color:0x44e5df,transparent:true,opacity:r<2.4?.65:.24,side:T.DoubleSide}));
  line.rotation.x=-Math.PI/2;scan.add(line)
}
let seed=713;
const rand=()=>((seed=seed*16807%2147483647)-1)/2147483646;
const cloud=[],rgb=[];
for(let i=0;i<(lite?7000:24000);i++){
  const a=rand()*Math.PI*2,r=2.54+rand()*4.3;
  const y=Math.max(0,r-3.2)**1.45*.149*(Math.sin(a*12+r)+1.14)*(.65+rand()*.35);
  cloud.push(Math.sin(a)*r,y-.01,Math.cos(a)*r);
  rgb.push(.024+y*.11,.22+y*.352,.31+y*.24);
}
const geo=new T.BufferGeometry();geo.setAttribute('position',new T.Float32BufferAttribute(cloud,3));geo.setAttribute('color',new T.Float32BufferAttribute(rgb,3));
scan.add(new T.Points(geo,new T.PointsMaterial({vertexColors:true,size:.013,transparent:true,opacity:.66})));
for(let i=0;i<80;i++){
  const a=i/80*Math.PI*2;
  const tick=box(scan,i%10===0?gold:teal,2.46*Math.sin(a),.004,2.46*Math.cos(a),.013,.005,i%5===0?.145:.048,0);tick.rotation.y=a;tick.castShadow=false;
}

// Batch identical meshes separately for each rigid transform; wheels and sensors remain explodable.
const wheels=bot.children.filter(q=>q.isGroup&&Math.abs(q.position.y-.525)<.0001);
const rigid=[arm,sensor,eyes,...wheels,bot,scan];
scene.updateMatrixWorld(true);
for(const pivot of rigid){
  const buckets=new Map(), inverse=pivot.matrixWorld.clone().invert();
  const collect=node=>{
    if(node!==pivot && rigid.includes(node))return;
    if(node.isMesh&&!node.isInstancedMesh&&!node.children.length&&!node.material.transparent){
      const key=node.geometry.id+':'+node.material.id;
      if(!buckets.has(key))buckets.set(key,[]);
      buckets.get(key).push(node);
    }
    for(const child of node.children)collect(child);
  };
  collect(pivot);
  for(const list of buckets.values()){
    if(list.length<3)continue;
    const first=list[0], batch=new T.InstancedMesh(first.geometry,first.material,list.length);
    batch.castShadow=first.castShadow;
    batch.receiveShadow=first.receiveShadow;
    list.forEach((q,i)=>{
      batch.setMatrixAt(i,q.matrixWorld.clone().premultiply(inverse));
      q.removeFromParent();
    });
    pivot.add(batch);
  }
}
const mats=new Map();
bot.traverse(q=>{if(q.isMesh)mats.set(q,q.material)});
const meshWire=new T.MeshBasicMaterial({color:0x6af4db,wireframe:true,transparent:true,opacity:.20});
let visible=true,spin=false,disposed=false,frame=0,dirty=true,needsSize=true;
let amount=0,goal=0,lastTime=0,transition=null;
let pixelCap=lite?1.15:1.6;
const minInterval=lite?1000/15:1000/30;
function resize(){
  const w=canvas.clientWidth,h=canvas.clientHeight;
  if(!w||!h)return;
  renderer.setPixelRatio(capture?1:Math.min(devicePixelRatio,pixelCap,Math.sqrt(2300000/(w*h))));
  renderer.setSize(w,h,false);
  const span=Math.max(5.1,5.08*h/w);
  camera.top=span/2;camera.bottom=-span/2;camera.left=-span*w/h/2;camera.right=-camera.left;
  camera.updateProjectionMatrix();
  needsSize=false;
}
function schedule(){
  if(!frame&&!capture&&visible&&!disposed&&!document.hidden)frame=requestAnimationFrame(draw);
}
function invalidate(){dirty=true;schedule()}
function draw(t){
  frame=0;
  if(!visible||disposed||document.hidden)return;
  try {
    if(needsSize)resize();
    const dt=Math.max(0,Math.min(t-lastTime,100));
    if(!dirty&&dt<minInterval){if(spin||transition)schedule();return}
    if(transition){
      const x=Math.min(1,Math.max(0,(t-transition.start)/520));
      const s=x*x*(3-2*x);
      position(transition.base+(goal-transition.base)*s);
      if(x===1)transition=null;
    }
    if(spin){
      controls.autoRotate=true;
      controls.update(dt/1000);
      controls.autoRotate=false;
    }
    const started=performance.now();
    renderer.render(scene,camera);
    if((spin||transition)&&performance.now()-started>65&&pixelCap>1){
      pixelCap=1;needsSize=true;
    }
    lastTime=t;
    dirty=false;
    if(spin||transition)schedule();
  } catch(err){onError(err)}
}
function aim(a=.625,t=.396){
  camera.position.set(8*Math.sin(a)*Math.cos(t)+controls.target.x,
    8*Math.sin(t)+controls.target.y,8*Math.cos(a)*Math.cos(t));
  camera.lookAt(controls.target);
  controls.update();
  invalidate();
}
function zoom(z){
  camera.zoom=T.MathUtils.clamp(z,controls.minZoom,controls.maxZoom);
  camera.updateProjectionMatrix();
  invalidate();
}
function position(x){
  amount=x;
  arm.position.y=x*.70;
  sensor.position.y=1.31+x*.5;
  eyes.position.y=1.45+x*.32;
  for(const wheel of wheels)wheel.position.z=Math.sign(wheel.position.z)*(.89+x*.54);
  const target=1.59+.27*x;
  camera.position.y+=target-controls.target.y;
  controls.target.y=target;
  renderer.shadowMap.needsUpdate=true;
  controls.update();
  zoom(1-.135*x);
}
function finish(){
  if(transition){transition=null;position(goal)}
}
function wire(enabled){
  mats.forEach((m,q)=>q.material=enabled?meshWire:m);
  floor.visible=!enabled;
  renderer.shadowMap.needsUpdate=true;
  invalidate();
}
function payload(ok){
  if(cube.visible===ok)return;
  cube.visible=ok;
  renderer.shadowMap.needsUpdate=true;
  invalidate();
}
function suspend(yes){
  visible=!yes;
  if(yes){cancelAnimationFrame(frame);frame=0;finish()}
  else {lastTime=performance.now();needsSize=true;invalidate()}
}
function stopAuto(){
  spin=false;
  finish();
  onInteract();
}
controls.addEventListener('start',stopAuto);
controls.addEventListener('change',invalidate);
const monitor=new ResizeObserver(()=>{needsSize=true;invalidate()});
monitor.observe(canvas);
function dispose(){
  if(disposed)return;
  disposed=true;
  cancelAnimationFrame(frame);
  monitor.disconnect();
  controls.dispose();
  const buffers=new Set(), paints=new Set([meshWire,...mats.values()]);
  scene.traverse(o=>{
    if(o.geometry)buffers.add(o.geometry);
    if(o.material)paints.add(o.material);
    if(o.isInstancedMesh)o.dispose();
  });
  buffers.forEach(o=>o.dispose());
  paints.forEach(m=>{m.map?.dispose();m.dispose()});
  direct.shadow.dispose();
  lightMap.dispose();
  renderer.dispose();
}
resize();aim();
return {
  payload,wire,suspend,dispose,
  spin(value){spin=value;lastTime=performance.now();if(spin)schedule()},
  zoom(factor){stopAuto();zoom(camera.zoom*factor)},
  rotate(dx,dy){
    stopAuto();
    aim(controls.getAzimuthalAngle()+dx,
      T.MathUtils.clamp(Math.PI/2-controls.getPolarAngle()+dy,.048,1.55));
  },
  reset(){goal=0;transition=null;position(0);wire(false);aim()},
  top(){stopAuto();aim(.001,1.53)},
  expand(enabled,reduced){
    goal=+enabled;
    transition={start:performance.now(),base:amount};
    if(reduced)finish();
    invalidate();
  },
  poster(ok){
    if(!capture)throw Error('Only available during packaging');
    payload(ok);
    renderer.render(scene,camera);
    return canvas.toDataURL('image/webp',.92);
  }
};
}
