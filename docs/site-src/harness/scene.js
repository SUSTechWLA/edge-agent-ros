// SDD-137. An observer only. Draw public exterior meshes and recorded joint samples.
import * as T from 'three';
import {VERSION,fetchBytes,decompress,models} from '../explore/loader.js';
import {decode} from '../player/xlerobot.js';
import model from '../player/xlerobot.json';

const joints=['Rotation','Pitch','Elbow','Wrist_Pitch','Wrist_Roll','Jaw',
  'Rotation_2','Pitch_2','Elbow_2','Wrist_Pitch_2','Wrist_Roll_2','Jaw_2','head_pan_joint','head_tilt_joint'];
const position=([t,x,y],height=.015)=>new T.Vector3(x-4,height,-3.6-y);
export function robot() {
  const bot=new T.Group(),root=new T.Group(),links={root},cache=new Map(),axes=[];
  root.rotation.x=-Math.PI/2;
  bot.add(root);
  for(const [name,parent,child,xyz,rpy,axis] of model.joints) {
    const link=links[child]=new T.Group();
    links[parent].add(link);
    link.position.set(...xyz);
    link.rotation.set(...rpy,'ZYX');
    const index=joints.indexOf(name);
    if(index>=0)axes.push({link,index,basis:link.quaternion.clone(),axis:new T.Vector3(...axis)});
  }
  if(axes.length!==14)throw Error('Unknown articulation');
  for(const [link,key,xyz,rpy,scale] of model.visuals) {
    if(!cache.has(key))cache.set(key,decode(model.meshes[key]));
    const color=/Jaw|Rotation_Pitch/.test(key)?0xff8724:/wheel|Motor|Base|camera|topbase/.test(key)?0x1b3441:0xddeaf0;
    const mesh=new T.Mesh(cache.get(key),new T.MeshStandardMaterial({color,roughness:.57}));
    mesh.position.set(...xyz);
    mesh.rotation.set(...rpy,'ZYX');
    mesh.scale.set(...scale);
    links[link].add(mesh);
  }
  return {bot,articulate(row){
    for(const {link,index,basis,axis} of axes) {
      link.quaternion.copy(basis);
      link.rotateOnAxis(axis,row[index+1]);
    }
  }};
}

export async function create(canvas,record) {
  const context=canvas.getContext('webgl2',{antialias:true,alpha:false});
  if(!context)throw Error('WebGL 2 unavailable');
  const meta=JSON.parse(new TextDecoder().decode(await fetchBytes('explore/manifest.json',586,VERSION)));
  const file=meta.files['core.bin'];
  const bytes=await fetchBytes('explore/core.bin',file.bytes,file.sha256);
  const map=new T.Group();
  await models(await decompress(bytes,file.rawBytes),map);
  // Cull distant triangles once for the small third-person viewport.
  for(const mesh of map.children){
    const g=mesh.geometry,a=g.attributes.position,idx=g.index.array,kept=[];
    for(let k=0;k<idx.length;k+=3){
      const near=j=>a.getX(j)>-50 && a.getX(j)<73 && Math.abs(a.getZ(j)+3.6)<48;
      if(near(idx[k])||near(idx[k+1])||near(idx[k+2]))kept.push(idx[k],idx[k+1],idx[k+2]);
    }
    g.setIndex(kept);
    mesh.visible=kept.length>0;
  }
  const gl=new T.WebGLRenderer({canvas,context,antialias:true});
  gl.setPixelRatio(Math.min(devicePixelRatio,1.5));
  const scene=new T.Scene(),camera=new T.PerspectiveCamera(48,1,.045,440);
  scene.background=new T.Color(0xaad6ea);
  scene.fog=new T.Fog(0xd5eaf1,35,150);
  const sun=new T.DirectionalLight(0xfff1dc,2.3);
  sun.position.set(-4,8,-3);
  const {bot,articulate}=robot();
  scene.add(map,bot,sun,new T.HemisphereLight(0xf2faff,0xb4c4c5,1.8));
  const ring=new T.Mesh(new T.RingGeometry(.48,.51,64),
    new T.MeshBasicMaterial({color:0x12ffce,side:T.DoubleSide,transparent:true,opacity:.85}));
  ring.rotation.x=-Math.PI/2;
  bot.add(ring);
  ring.position.y=.085;
  const shadow=new T.Mesh(new T.CircleGeometry(.38,32),
    new T.MeshBasicMaterial({color:0x17252b,transparent:true,opacity:.5}));
  shadow.rotation.x=-Math.PI/2;
  shadow.position.y=-.012;
  bot.add(shadow);
  const track=new T.BufferGeometry().setFromPoints(record.world.map(row=>position(row,.097)));
  scene.add(new T.Line(track,new T.LineBasicMaterial({color:0xffaf28})));
  const lasers=new T.BufferGeometry(),points=new T.BufferAttribute(new Float32Array(270),3);
  lasers.setAttribute('position',points);
  scene.add(new T.Points(lasers,new T.PointsMaterial({color:0x00ffd9,size:.075})));
  const center=new T.Vector3();
  let oldW,oldH;
  return function draw(i,angle,pitch,radius,hits) {
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if(!w||!h)return;
    if(w!==oldW||h!==oldH) {
      oldW=w;oldH=h;gl.setSize(w,h,false);
      camera.aspect=w/h;
      camera.updateProjectionMatrix();
    }
    const row=record.world[i];
    bot.position.copy(position(row));
    bot.rotation.y=row[3];
    const sample=record.joints.findLast(j=>j[0]<=row[0]);
    if(sample)articulate(sample);
    track.setDrawRange(0,i+1);
    for(let k=0;k<hits.length;k++)points.setXYZ(k,hits[k][0]-4,.23,-3.6-hits[k][1]);
    lasers.setDrawRange(0,hits.length);
    points.needsUpdate=true;
    lasers.computeBoundingSphere();
    center.copy(bot.position);
    center.y+=.66;
    const theta=row[3]+angle,planar=radius*Math.cos(pitch);
    camera.position.set(center.x-planar*Math.cos(theta),center.y+radius*Math.sin(pitch),center.z+planar*Math.sin(theta));
    camera.lookAt(center);
    gl.render(scene,camera);
  };
}
