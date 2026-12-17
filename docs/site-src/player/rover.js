import {mount} from './xlerobot.js';
import * as T from 'three';
import {RoundedBoxGeometry} from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import {RoomEnvironment} from 'three/examples/jsm/environments/RoomEnvironment.js';
import {OrbitControls} from 'three/examples/jsm/controls/OrbitControls.js';


export function createRover(canvas,{capture=false,lite=false,onInteract=()=>{},onError=()=>{},onLidar}={}) {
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
const homeHeight=2.15;
controls.target.set(0,homeHeight,0);
controls.autoRotateSpeed=.43;
const group=(parent,x=0,y=0,z=0)=>{const obj=new T.Group();obj.position.set(x,y,z);parent.add(obj);return obj};
const world=group(scene),bot=group(world),scan=group(world);

const mat=(color,metalness=.25,roughness=.42)=>new T.MeshStandardMaterial({color,metalness,roughness});
const light=color=>new T.MeshBasicMaterial({color});
const white=mat(0xd9e6e9,.39,.28),silver=mat(0x9fadb2,.8,.23),dark=mat(0x18242e,.58,.31),
carbon=mat(0x0a1017,.19,.5),tire=mat(0x0b1117,.12,.78),
teal=light(0x4af7db),amber=mat(0xff6927,.25,.3),gold=light(0xff9e55);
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
const assembly=mount({bot,group,shape,mat,box,cyl,white,teal,amber,dark,carbon,tire,silver});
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
const rigid=[...assembly.pivots,assembly.pan,assembly.tilt,bot,scan];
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
let amount=0,detail=0,bend=0,lastTime=0,transition=null;
const anchor=new T.Vector3();
let pixelCap=lite?1.15:1.6;
const minInterval=lite?1000/15:1000/30;
function resize(){
  const w=canvas.clientWidth,h=canvas.clientHeight;
  if(!w||!h)return;
  renderer.setPixelRatio(capture?1:Math.min(devicePixelRatio,pixelCap,Math.sqrt(2300000/(w*h))));
  renderer.setSize(w,h,false);
  const span=Math.max(5.94,4.4*h/w);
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
      const {from,expanded,near,focus,initial,pitch}=transition;
      position(T.MathUtils.lerp(from,expanded,s),T.MathUtils.lerp(near,focus,s),T.MathUtils.lerp(initial,pitch,s));
      if(x===1)transition=null;
    }
    if(spin){
      controls.autoRotate=true;
      controls.update(dt/1000);
      controls.autoRotate=false;
    }
    const started=performance.now();
    renderer.render(scene,camera);
    if(onLidar){
      assembly.lidar.getWorldPosition(anchor).project(camera);
      onLidar((1+anchor.x)/2,(1-anchor.y)/2,detail);
    }
    if((spin||transition)&&performance.now()-started>65&&pixelCap>1){
      pixelCap=1;needsSize=true;
    }
    lastTime=t;
    dirty=false;
    if(spin||transition)schedule();
  } catch(err){onError(err)}
}
function aim(a=1.26,t=.255){
  camera.position.set(8*Math.sin(a)*Math.cos(t)+controls.target.x,
    8*Math.sin(t)+controls.target.y,8*Math.cos(a)*Math.cos(t)+controls.target.z);
  camera.lookAt(controls.target);
  controls.update();
  invalidate();
}
function zoom(z){
  camera.zoom=T.MathUtils.clamp(z,controls.minZoom,controls.maxZoom);
  camera.updateProjectionMatrix();
  invalidate();
}
function position(x,focus,grasp=0){
  amount=x;detail=focus;bend=grasp;
  assembly.aimHead(-.32+.62*bend,.12+.82*bend);
  assembly.separate(x);
  const target=new T.Vector3(0,homeHeight+.13*x,0);
  if(focus){
    assembly.lidar.getWorldPosition(anchor);
    anchor.y-=.38; // Keep the fixed pair and the moving grasp camera in view.
    target.lerp(anchor,focus);
  }
  camera.position.sub(controls.target).add(target);
  controls.target.copy(target);
  controls.maxZoom=focus?9:2.75;
  renderer.shadowMap.needsUpdate=true;
  controls.update();
  // Interpolate the visible height so the sensor stays framed throughout a close-up.
  zoom(1/(1+.225*x-.779*focus));
}
function finish(){
  if(transition){
    const {expanded,focus,pitch}=transition;
    transition=null;
    position(expanded,focus,pitch);
  }
}
function changeView(expanded,focus,reduced,pitch=0){
  transition={start:performance.now(),from:amount,near:detail,expanded,focus,initial:bend,pitch};
  if(reduced)finish();
  invalidate();
}
function wire(enabled){
  mats.forEach((m,q)=>q.material=enabled?meshWire:m);
  floor.visible=!enabled;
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
  wire,suspend,dispose,
  spin(value){spin=value;lastTime=performance.now();if(spin)schedule()},
  zoom(factor){stopAuto();zoom(camera.zoom*factor)},
  rotate(dx,dy){
    stopAuto();
    aim(controls.getAzimuthalAngle()+dx,
      T.MathUtils.clamp(Math.PI/2-controls.getPolarAngle()+dy,.048,1.55));
  },
  reset(){transition=null;position(0,0);wire(false);aim()},
  top(){stopAuto();aim(.001,1.53)},
  expand(enabled,reduced){
    changeView(+enabled,0,reduced);
  },
  lidar(enabled,reduced){
    stopAuto();
    if(enabled)aim(2.17,.17);
    changeView(0,+enabled,reduced);
  },
  grasp(enabled,reduced){
    stopAuto();
    changeView(0,1,reduced,+enabled);
  },
  poster(){
    if(!capture)throw Error('Only available during packaging');

    renderer.render(scene,camera);
    return canvas.toDataURL('image/webp',.92);
  }
};
}
