// SDD-117 AC-1d. Check the assembled visual meshes, never a hardware calibration.
import assert from 'node:assert/strict';
import * as T from 'three';
import {RoundedBoxGeometry} from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import model from './xlerobot.json' with {type:'json'};
import {mount} from './xlerobot.js';

// Use the viewer's primitive dimensions without starting a browser or GPU renderer.
function add(parent,obj,x=0,y=0,z=0){
  obj.position.set(x,y,z);
  parent.add(obj);
  return obj;
}
const group=(parent,...xyz)=>add(parent,new T.Group(),...xyz);
const shape=(parent,g,m,...xyz)=>add(parent,new T.Mesh(g,m),...xyz);
const box=(p,m,x,y,z,a,b,c,r=.02)=>shape(p,r>0
  ?new RoundedBoxGeometry(a,b,c,2,Math.min(a/2,b/2,c/2,r)):new T.BoxGeometry(a,b,c),m,x,y,z);
function cyl(p,m,x,y,z,r,h,axis='y',n=32){
  const obj=shape(p,new T.CylinderGeometry(r,r,h,n),m,x,y,z);
  if(axis==='x')obj.rotation.z=Math.PI/2;
  if(axis==='z')obj.rotation.x=Math.PI/2;
  return obj;
}
globalThis.document={createElement:()=>({getContext:()=>({fillText(){}})})};
const bot=new T.Group(),mat=color=>new T.MeshStandardMaterial({color});
const {base,rig,lidar,rgb,rgbWindow,pan,tilt,graspOptical,aimHead,pivots,separate}=
  mount({bot,group,shape,mat,box,cyl});
assert.ok(base&&rig&&lidar&&rgb&&rgbWindow&&pan&&tilt&&graspOptical,'missing sensor or gimbal');
assert.ok(rig.parent.parent===base&&pivots.includes(rig.parent)&&pan.parent===rig.parent,'fixed mast');
assert.ok(lidar.parent===rig&&rgb.parent===rig&&tilt.parent===pan,'independent tracking and grasp branches');
const relative=(parent,child)=>parent.matrixWorld.clone().invert().multiply(child.matrixWorld);
function checkPose(parent,child,xyz,scale=1) {
  const target=new T.Matrix4().makeScale(scale,scale,scale).setPosition(...xyz);
  const actual=relative(parent,child).elements;
  assert.ok(target.elements.every((v,i)=>Math.abs(actual[i]-v)<1e-8),
    `expected +X forward at [${xyz}], got ${actual}`);
}
function pose(yaw,pitch,amount=0){
  separate(amount);
  aimHead(yaw,pitch);
  bot.updateMatrixWorld(true);
  checkPose(base,rig.parent,[.2-.11*amount,0,.73+.17*amount]);
  checkPose(base,lidar,[-.011-.11*amount,0,1.365+.17*amount],.001);
  checkPose(lidar,rgb,[6,0,-76]);
  checkPose(lidar,rgbWindow,[47,0,-76]); // Front glass, not the optical centre.
  return relative(base,graspOptical);
}
for(const amount of [0,.25,.5,.75,1,.5,0])pose(-.32,.12,amount);
const old=pose(-.32,.12),zero=pose(0,0);
assert.ok(new T.Vector3().setFromMatrixPosition(zero).distanceTo(new T.Vector3(.108,.02,1.19065))<1e-8);
assert.ok(new T.Vector3(0,0,1).transformDirection(zero).x>.999999,'grasp optical +Z must face forward at zero');
const delta=new T.Vector3().setFromMatrixPosition(zero).distanceTo(new T.Vector3().setFromMatrixPosition(old))*1000;
const angle=T.MathUtils.radToDeg(new T.Quaternion().setFromRotationMatrix(zero)
  .angleTo(new T.Quaternion().setFromRotationMatrix(old)));
assert.ok(Math.abs(delta-29.8545)<.001&&Math.abs(angle-19.5711)<.001,'old gimbal reference');

// Pinned XLeRobot simulation/Maniskill/assets/xlerobot/xlerobot_front.urdf joint limits.
// At zero, pan rotates around +Z at (22,0,730) and tilt around +Y at (53,0,1168.15) mm.
assert.equal(model.urdf,'c1d7393bafabe76c77f634f00f3d46984996d953566edaa584fdd3045d817ce0');
const yawRange=[-1.57,1.57],pitchRange=[-.76,1.45];
checkPose(base,pan,[.022,0,.73]);
checkPose(base,tilt,[.053,0,1.16815]);
// Extrema of a cos(t)+b sin(t) lie at endpoints or a stationary point in this interval.
function extrema(a,b,[lo,hi]){
  const q=Math.atan2(b,a),v=[lo,hi,q,q-Math.PI,q+Math.PI].filter(t=>lo<=t&&t<=hi)
    .map(t=>a*Math.cos(t)+b*Math.sin(t));
  return [Math.min(...v),Math.max(...v)];
}
const swept=new T.Box3(),point=new T.Vector3();
pan.traverse(mesh=>{
  if(!mesh.isMesh)return;
  const moving=tilt.getObjectById(mesh.id),toBase=relative(base,mesh),vertices=mesh.geometry.attributes.position;
  for(let i=0;i<vertices.count;i++){
    const {x,y,z}=point.fromBufferAttribute(vertices,i).applyMatrix4(toBase).multiplyScalar(1000);
    const u=x-53,w=z-1168.15;
    const xs=moving?extrema(u,w,pitchRange).map(t=>31+t):[x-22];
    const zs=moving?extrema(w,-u,pitchRange).map(t=>1168.15+t):[z,z];
    for(const r of xs){
      const xx=extrema(r,-y,yawRange),yy=extrema(y,r,yawRange);
      for(const j of [0,1])swept.expandByPoint(point.set(22+xx[j],yy[j],zs[j]));
    }
  }
});
assert.ok(swept.min.z<1070&&swept.max.z>1215,'expected original gimbal geometry');

// Coordinates in scanner O, millimetres. Check the -7° lower edge and all new part bounds.
const slope=Math.tan(T.MathUtils.degToRad(7)),housing=new T.Box3(),origin=new T.Vector3(-11,0,1365);
let clearance=Infinity,front=-Infinity,count=0,cables=0,gap=Infinity;
function checkGap(bounds){
  bounds.translate(origin);
  const free=Math.max(bounds.min.z-swept.max.z,swept.min.x-bounds.max.x,swept.min.z-bounds.max.z);
  assert.ok(free>0,`gimbal swept box overlaps part at ${JSON.stringify(bounds)}`);
  gap=Math.min(gap,free);
}
for(const part of rig.children){
  part.traverse(mesh=>{
    if(!mesh.isMesh)return;
    mesh.material.side=T.DoubleSide;
    if(mesh.geometry.type==='TubeGeometry')cables++;
    const vertices=mesh.geometry.attributes.position,toO=relative(lidar,mesh),bounds=new T.Box3();
    for(let i=0;i<vertices.count;i++){
      const {x,y,z}=point.fromBufferAttribute(vertices,i).applyMatrix4(toO);
      bounds.expandByPoint(point);
      if(part===lidar)continue;
      clearance=Math.min(clearance,-Math.hypot(x,y)*slope-z);
      if(part===rgb)housing.expandByPoint(point);
      else if(z+origin.z>=1263-1e-5)front=Math.max(front,x);
      count++;
    }
    // A single box around a cable also encloses the empty space between its bends.
    if(mesh.geometry.type!=='TubeGeometry')return checkGap(bounds);
    const index=mesh.geometry.index;
    for(let i=0;i<index.count;i+=3){
      bounds.makeEmpty();
      for(let j=0;j<3;j++)bounds.expandByPoint(point.fromBufferAttribute(vertices,index.getX(i+j)).applyMatrix4(toO));
      checkGap(bounds);
    }
  });
}
assert.ok(cables>=2,'expected both sensor leads on the fixed bracket');
assert.ok(housing.min.distanceTo(new T.Vector3(-11,-18,-94))<1e-5 &&
  housing.max.distanceTo(new T.Vector3(47,18,-58))<1e-5,'fixed camera housing or front glass moved');
assert.ok(Number.isFinite(clearance)&&clearance>0,`scan boundary margin ${clearance} mm`);
assert.ok(Number.isFinite(front)&&front<=42+1e-5,`upper support front x=${front} mm`);

// Assumed RGB 69° × 42° pinhole, +Z optical forward. No moving arms or scene.
// Compare each hit with the original fixed mast and chassis meshes along the same ray.
const stock=[];
function collect(node){
  if(node===rig||node===pan||(pivots.includes(node)&&node!==rig.parent))return;
  if(node.isMesh){node.material.side=T.DoubleSide;stock.push(node)}
  node.children.forEach(collect);
}
collect(base);
assert.ok(stock.length,'missing original fixed geometry');
// Comparison fixture: only the rejected wide support, in the same reference frame.
// It is never bundled into the site. Omit the upper deck above the moving camera.
const wide=group(rig.parent),metal=new T.MeshBasicMaterial({side:T.DoubleSide});
wide.position.copy(rig.position);wide.scale.copy(rig.scale);
for(const side of [-1,1]){
  box(wide,metal,-66,side*39,-240,20,16,376,1.4);
  box(wide,metal,-66,side*47,-216,5,.5,312,.2);
  for(const z of [-340,-414]){
    box(wide,metal,-13,side*39,z,126,16,26,1.5);
    box(wide,metal,12,side*29.5,z,55,4,22,1);
    for(const x of [-66,-21,45]){
      cyl(wide,metal,x,side*47.75,z,3.3,1.5,'y',24);
      cyl(wide,metal,x,side*48.75,z,1.55,.6,'y',6);
    }
  }
}
for(const z of [-340,-414]){
  box(wide,metal,-21,0,z,10,62,26,1);
  box(wide,metal,45,0,z,9,62,26,1);
}
// The fixed RGB window is at base x=36, z=1289 mm. A nominal 50° vertical field
// has its lowest forward ray above even the furthest corner of the moving envelope.
const margin=1289-(swept.max.x-36)*Math.tan(T.MathUtils.degToRad(25))-swept.max.z;
assert.ok(margin>0,'moving head obstructs the design field of the tracking camera');
const dense=process.argv.includes('--dense');
const [nx,ny,cols,rows]=dense?[64,44,6,4]:[32,22,4,3];
const perView=(2*cols+1)*(2*rows+1);
let wideNew=0;
const ray=new T.Raycaster(),hit=[],stockHit=[],half=deg=>Math.tan(T.MathUtils.degToRad(deg/2));
// Presentation regression limits only. They are not robot motion limits.
const clearTilt=1.25,maxNewHits=0,wideHit=[];
function sample(yaw,pitch,showcase=false){
  const optical=pose(yaw,pitch),world=base.matrixWorld.clone().multiply(optical);
  ray.ray.origin.setFromMatrixPosition(world);
  let blocked=0,prior=0,existing=0;
  const w=showcase?4:cols,h=showcase?3:rows;
  for(let x=-w;x<=w;x++)for(let y=-h;y<=h;y++){
    ray.ray.direction.set(x*half(69)/w,y*half(42)/h,1).transformDirection(world);
    hit.length=0;
    ray.intersectObject(rig,true,hit);
    wideHit.length=0;
    if(!showcase)ray.intersectObject(wide,true,wideHit);
    if(!showcase&&!hit.length&&!wideHit.length)continue;
    stockHit.length=0;
    ray.intersectObjects(stock,false,stockHit);
    if(wideHit.length&&!stockHit.length)wideNew++;
    if(stockHit.length&&(showcase||hit.length))existing++;
    if(showcase)assert.ok(!hit.length&&(!stockHit.length||y===3),`showcase obstruction at ${x},${y}`);
    if(hit.length){
      assert.ok(pitch>clearTilt&&y>=h-1,`unexpected obstruction at ${yaw},${pitch}, pixel ${x},${y}`);
      if(stockHit.length&&stockHit[0].distance<hit[0].distance)prior++;
      blocked++;
    }
  }
  return {blocked,prior,existing};
}
let views=0,blocked=0,prior=0,existing=0,obscured=0,firstPitch=Infinity;
for(let i=0;i<=nx;i++)for(let j=0;j<=ny;j++){
  const pitch=T.MathUtils.lerp(...pitchRange,j/ny);
  const s=sample(T.MathUtils.lerp(...yawRange,i/nx),pitch);
  views++;
  blocked+=s.blocked;
  prior+=s.prior;
  existing+=s.existing;
  if(s.blocked){obscured++;firstPitch=Math.min(firstPitch,pitch)}
}
const grasp=sample(.30,.94,true);
assert.ok(blocked-existing<=maxNewHits,`newly blocked sample count ${blocked-existing}`);
assert.ok(grasp.existing<=1,'showcase chassis obstruction increased');
console.log(`Fixed RGB to gimbal margin (50° vertical) ${margin.toFixed(2)} mm. Newly blocked samples: wide ${wideNew}, single ${blocked-existing}.`);
assert.equal(wideNew,dense?46:19,'wide support control fixture changed');
const fmt=v=>v.toArray().map(x=>x.toFixed(2)).join(',');
console.log(`Gimbal Δ ${delta.toFixed(2)} mm / ${angle.toFixed(2)}°, swept [${fmt(swept.min)}] to [${fmt(swept.max)}] mm, `+
  `box gap ≥${gap.toFixed(2)} mm. Fixed: 7 separation steps, ${count} vertices, -7° vertical margin ${clearance.toFixed(2)} mm, `+
  `window projection ${(47-front).toFixed(2)} mm. Grasp (.30,.94) rig clear 63/63, stock hits ${grasp.existing}. `+
  `RGB axis clear of rig in ${views} views. Rig hits ${blocked}/${views*perView}: stock first ${prior}, `+
  `stock behind rig ${existing-prior}, newly blocked ${blocked-existing}.`+
  (blocked?` Lower image rows in ${obscured} views, first sampled tilt ${firstPitch.toFixed(4)} rad.`:''));
