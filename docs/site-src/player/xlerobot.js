// Derived from Vector-Wangel/XLeRobot (Apache-2.0, see LICENSE-XLeRobot.txt).
// Indexed and quantized visual meshes. This is a presentation pose, not a policy.
import * as T from 'three';
import model from './xlerobot.json' with {type:'json'};
import {mountRig} from './mid360.js';

export function decode(mesh) {
  const bytes=Uint8Array.from(atob(mesh.data),c=>c.charCodeAt(0));
  const data=new DataView(bytes.buffer);
  const position=new Float32Array(mesh.count*3);
  for(let i=0;i<position.length;i++){
    position[i]=mesh.offset[i%3]+mesh.step[i%3]*data.getUint16(2*i,true);
  }
  const indices=new Uint16Array(bytes.length/2-position.length);
  for(let i=0;i<indices.length;i++)indices[i]=data.getUint16(2*(i+position.length),true);
  const geometry=new T.BufferGeometry();
  geometry.setAttribute('position',new T.BufferAttribute(position,3));
  geometry.setIndex(new T.BufferAttribute(indices,1));
  // STL includes hard tooling edges. Flat triangle normals avoid rounded-over fasteners.
  const flat=geometry.toNonIndexed();
  geometry.dispose();
  flat.computeVertexNormals();
  return flat;
}

export function mount({bot,group,shape,mat,box,cyl,white,teal,amber,dark,carbon,tire,silver}) {
  const frame=group(bot);
  frame.rotation.x=-Math.PI/2;
  frame.scale.setScalar(3.45);
  const ceramic=mat(0xbacfd5,.26,.3), graphite=mat(0x2e4755,.52,.32);
  const palette={raskogbody:ceramic,raskogwheel1:graphite,raskogwheel2:tire,
    Base:graphite,Rotation_Pitch:amber,Fixed_Jaw:graphite,Moving_Jaw:amber,
    topbase1:graphite,tophead3:ceramic,tophead5:white,tophead6:carbon,
    XLeRobot_camera1:dark,XLeRobot_camera2:carbon};
  const pose={Rotation:1.26,Pitch:1.28,Elbow:1.12,Wrist_Pitch:1.12,Wrist_Roll:.35,Jaw:.78,
    Rotation_2:-.46,Pitch_2:1.21,Elbow_2:.63,Wrist_Pitch_2:1.37,Wrist_Roll_2:1.5,Jaw_2:.64};
  const links={root:frame};
  for(const [name,parent,child,xyz,rpy,axis] of model.joints){
    const joint=group(links[parent],...xyz);
    joint.rotation.set(...rpy,'ZYX');
    if(pose[name])joint.rotateOnAxis(new T.Vector3(...axis),pose[name]);
    links[child]=joint;
  }
  const cache=new Map(),wheels=group(links.base_link);
  for(const [link,key,xyz,rpy,scale] of model.visuals){
    const material=palette[key]||(/Motor|topbase2|tophead4/.test(key)?carbon:white);
    if(!cache.has(key))cache.set(key,decode(model.meshes[key]));
    const mesh=shape(key.startsWith('raskogwheel')?wheels:links[link],cache.get(key),material,...xyz);
    mesh.rotation.set(...rpy,'ZYX');
    mesh.scale.set(...scale);
  }
  // Decorative details are viewer-only. No additions to the simulation or collision model.
  const base=links.base_link,pan=links.head_pan_link,tilt=links.head_tilt_link;
  // The grasping camera follows the original two revolute joints. Both have zero rest rpy.
  function aimHead(yaw,pitch){
    pan.rotation.z=yaw;
    tilt.rotation.y=pitch;
  }
  aimHead(-.32,.12);
  const sensors=mountRig({base,mast:links.top_base_link,group,shape,mat,box,cyl,carbon,dark,silver,amber,teal});
  const glass=mat(0x153646,.6,.14);
  for(const y of [-.031,0,.031]){
    cyl(tilt,silver,.036,y,.027,.009,.004,'x');
    cyl(tilt,glass,.039,y,.027,.007,.005,'x');
    cyl(tilt,teal,.042,y,.027,.003,.001,'x');
  }
  for(const z of [.18,.45,.73]){
    box(base,graphite,.155,0,z,.018,.34,.052,.008);
    box(base,teal,.165,-.126,z,.003,.044,.006,.001);
    for(let k=0;k<9;k++)box(base,carbon,.165,.061+.011*k,z,.003,.004,.028,.001);
    for(const s of [-1,1]){
      for(const side of [-1,1])box(base,dark,.081*side,s*.201,z,.078,.014,.024,.004);
      for(const y of [-.154,.154])cyl(base,silver,.165,y,z+.014*s,.0028,.004,'x',6);
    }
  }
  // Viewer-only edge compute housing, strain relief, indicators and faceplates.
  box(base,dark,0,0,.249,.282,.356,.211,.019);
  box(base,graphite,.138,0,.28,.019,.348,.113,.012);
  for(let j=0;j<27;j++)box(base,carbon,.15,-.15+j*.008,.279,.009,.004,.068,.001);
  box(base,carbon,.15,.113,.28,.008,.082,.07,.004);
  for(let i=0;i<3;i++)box(base,i===2?amber:teal,.155,.09+i*.021,.29,.004,.013,.006,.001);
  const harness=group(base);
  for(const s of [-1,1]){
    for(let k=0;k<17;k++)box(base,graphite,-.108+k*.013,s*.179,.288,.007,.007,.089,.002);
    const line=new T.CatmullRomCurve3([[-.045,.122,.776],[-.04,.15,.813],[.03,.16,.848],
      [.073,.149,.844],[.102,.143,.83]].map(([x,y,z])=>new T.Vector3(x,s*y,z)));
    shape(harness,new T.TubeGeometry(line,30,.004,8,false),carbon,0,0,0);
  }
  const face=document.createElement('canvas');
  face.width=640;face.height=96;
  const ink=face.getContext('2d');
  ink.fillStyle='#dcf6ff';ink.font='bold 76px Arial';ink.fillText('XLeRobot',10,77);
  ink.fillStyle='#6cf7d9';ink.font='bold 52px Arial';ink.fillText('/  EDGE',410,70);
  const print=new T.CanvasTexture(face);print.colorSpace=T.SRGBColorSpace;
  for(const [z,scale] of [[.73,.94]]){
    const badge=shape(base,new T.PlaneGeometry(.152*scale,.026*scale),
      new T.MeshBasicMaterial({map:print,transparent:true}),.165,-.012,z);
    badge.rotation.set(Math.PI/2,0,Math.PI/2,'ZYX');badge.castShadow=false;
  }
  const parts=[[links.Base,.05,-.18,.12],[links.Base_2,.05,.18,.12],[links.top_base_link,-.11,0,.17],[wheels,0,0,-.09]];
  const rest=parts.map(([part])=>part.position.clone());
  return {
    base,...sensors,pan,tilt,aimHead,graspOptical:links.head_camera_rgb_optical_frame,
    pivots:parts.map(([part])=>part),
    separate(amount){
      harness.visible=amount<.01;
      parts.forEach(([part,x,y,z],i)=>part.position.copy(rest[i]).addScaledVector(new T.Vector3(x,y,z),amount));
    }
  };
}
