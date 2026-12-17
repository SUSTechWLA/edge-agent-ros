// One local frame. No ground-truth map, future tiles or interpolated poses.
import * as T from 'three';
import {robot} from '../harness/scene.js';

const i18n=window.EdgeI18N;
const put=(el,key)=>i18n.put(el,key);
const pt=([x,y],h=.09)=>new T.Vector3(x,h,-y);
export function display(el,d,bytes){
  const gl=el.getContext('webgl2',{antialias:true});
  if(!gl)throw Object.assign(Error(i18n.t('missions.error.webgl')),{i18nKey:'missions.error.webgl'});
  const engine=new T.WebGLRenderer({canvas:el,context:gl,antialias:true});
  engine.setClearColor(0x061318);
  engine.setPixelRatio(Math.min(devicePixelRatio,1.7));
  const scene=new T.Scene(),cam=new T.OrthographicCamera(-1,1,1,-1,.01,180);
  const floor=new T.GridHelper(110,110,0x27505c,0x153039);
  floor.position.y=-.2;scene.add(floor);
  const light=new T.DirectionalLight(0xfff9f6,1.8);
  light.position.set(3,7,2);
  const {bot,articulate}=robot();
  articulate([0,...d.joints]);
  scene.add(light,new T.HemisphereLight(0xecffff,0x81c9ff,1.2),bot);
  const n=bytes.byteLength/10;
  const xyz=new Float32Array(n*3),rgb=new Float32Array(n*3),heat=new Float32Array(n*3);
  const view=new DataView(bytes),c=new T.Color();
  for(let i=0,p=0;i<n;i++,p+=10){
    const z=view.getInt16(p+4,true)*.01;
    xyz[3*i]=view.getInt16(p,true)*.01;
    xyz[3*i+1]=z;
    xyz[3*i+2]=-view.getInt16(p+2,true)*.01;
    const h=T.MathUtils.clamp(z*.47,0,1);
    c.setHSL(.55-.46*h,.84,.30+.46*h,T.SRGBColorSpace).toArray(heat,i*3);
    if(view.getUint8(p+9))c.setRGB(view.getUint8(p+6)/255,view.getUint8(p+7)/255,view.getUint8(p+8)/255,T.SRGBColorSpace);
    c.toArray(rgb,i*3);
  }
  const colors=[rgb,heat].map(v=>new T.BufferAttribute(v,3));
  const cloud=new T.BufferGeometry();
  cloud.setAttribute('position',new T.BufferAttribute(xyz,3));
  cloud.setAttribute('color',colors[0]);
  const material=new T.PointsMaterial({size:2.15,vertexColors:true,sizeAttenuation:false});
  const points=new T.Points(cloud,material);
  // Reuse exactly the current sample's GPU buffers; no second copy of the site.
  const recent=new T.BufferGeometry();
  recent.setAttribute('position',cloud.getAttribute('position'));
  recent.setAttribute('color',colors[0]);
  const focus=new T.Points(recent,new T.PointsMaterial({vertexColors:true,size:3.5,sizeAttenuation:false}));
  let slice=0;
  document.getElementById('slice').onclick=e=>{
    slice=(slice+1)%3;
    put(e.currentTarget,['missions.slice.current','missions.slice.only','missions.slice.all'][slice]);dirty=true;
  };
  material.transparent=true;
  scene.add(points,focus);
  const top=(m,order)=>{m.renderOrder=order;m.material.depthTest=false;m.material.depthWrite=false;m.material.transparent=true;scene.add(m);return m};
  // The estimate and truth are deliberately not separated for readability.
  const ring=(r,w,color)=>top(new T.Mesh(new T.RingGeometry(r,r+w,64),new T.MeshBasicMaterial({color})),6);
  const origin=ring(.46,.047,0x61ffdc),truth=ring(.24,.035,0xcc96ff);
  origin.rotation.x=truth.rotation.x=-Math.PI/2;
  const goal=ring(.26,.054,0xffba68);
  goal.rotation.x=-Math.PI/2;
  const line=(geometry,material)=>top(new T.Line(geometry,material),4);
  const track=line(new T.BufferGeometry().setFromPoints(d.trail.map(a=>pt([a[1],a[2]]))),
    new T.LineBasicMaterial({color:0x66ffdd}));
  // Polyline dashes have a real width in world units even when they overlap the driven route.
  const plan=top(new T.Mesh(new T.BufferGeometry(),new T.MeshBasicMaterial({color:0xffb65e,side:T.DoubleSide})),5);
  function dashes(path){
    const verts=[];
    for(let i=1;i<path.length;i++){
      const a=pt(path[i-1]),b=pt(path[i]),length=a.distanceTo(b);
      const v=b.clone().sub(a).normalize(),side=new T.Vector3(-v.z,0,v.x).multiplyScalar(.046);
      for(let k=0;k<length;k+=.48){
        const start=a.clone().addScaledVector(v,k),end=a.clone().addScaledVector(v,Math.min(length,k+.31));
        for(const [p,sign] of [[start,-1],[start,1],[end,1],[start,-1],[end,1],[end,-1]])
          verts.push(...p.clone().addScaledVector(side,sign).toArray());
      }
    }
    return new T.BufferGeometry().setAttribute('position',new T.Float32BufferAttribute(verts,3));
  }
  const source=new T.Vector3();
  let mode='follow',heading=.78,pitch=.82,zoom=1,tint=0,last,dirty=true,prior;
  function select(m){
    mode=m;
    heading=m==='over'?0:.78; pitch=m==='over'?1.567:.82; zoom=1;
    for(const key of ['follow','over','atlas'])document.getElementById(key).setAttribute('aria-pressed',key===m);
    dirty=true;
  }
  for(const key of ['follow','over','atlas'])document.getElementById(key).onclick=()=>select(key);
  document.getElementById('color').onclick=e=>{
    tint=1-tint;cloud.setAttribute('color',colors[tint]);recent.setAttribute('color',colors[tint]);
    put(e.currentTarget,tint?'missions.control.color.height':'missions.control.color');dirty=true;
  };
  const pointers=new Map();
  const separation=()=>{const [a,b]=pointers.values();return Math.hypot(a[0]-b[0],a[1]-b[1])};
  el.onpointerdown=e=>{el.setPointerCapture(e.pointerId);last=[e.clientX,e.clientY];pointers.set(e.pointerId,last)};
  el.onpointermove=e=>{
    if(!last||!el.hasPointerCapture(e.pointerId))return;
    const old=pointers.size===2?separation():0;
    pointers.set(e.pointerId,[e.clientX,e.clientY]);
    if(old){
      zoom=T.MathUtils.clamp(zoom*old/Math.max(1,separation()),.3,3.3);dirty=true;return;
    }
    heading-=(e.clientX-last[0])*.009;
    pitch=T.MathUtils.clamp(pitch+(e.clientY-last[1])*.007,.14,1.568);
    last=[e.clientX,e.clientY];dirty=true;
  };
  el.onlostpointercapture=e=>{pointers.delete(e.pointerId);last=pointers.values().next().value};
  el.addEventListener('wheel',e=>{
    e.preventDefault();zoom=T.MathUtils.clamp(zoom*Math.exp(.001*e.deltaY),.3,3.3);dirty=true;
  },{passive:false});
  new ResizeObserver(()=>dirty=true).observe(el);
  let size='';
  return (state,force)=>{
    if(!state||(!dirty&&!force))return;
    const {row,index,count,route}=state;
    const w=el.clientWidth,h=el.clientHeight;
    if(!w||!h)return;
    if(size!==w+'x'+h){engine.setSize(w,h,false);size=w+'x'+h}
    dirty=false;
    const offset=state.frame?.offset||0;
    material.opacity=slice===0?.48:1;
    cloud.setDrawRange(0,slice===0?offset:count);
    recent.setDrawRange(offset,count-offset);
    points.visible=slice!==1;focus.visible=slice!==2;
    track.geometry.setDrawRange(0,index+1);
    if(route!==prior){
      prior=route;plan.visible=!!route;
      if(route){
        plan.geometry.dispose();plan.geometry=dashes(route);
        goal.position.copy(pt(route.at(-1)));
      }
    }
    goal.visible=plan.visible=!!route;
    bot.position.set(row[1],.045,-row[2]);bot.rotation.y=row[3];
    origin.position.copy(bot.position);
    truth.visible=row[8]!=null;if(truth.visible)truth.position.set(row[8],.055,-row[9]);
    const full=mode==='atlas';
    const half=(full?Math.max(22,30*h/w):Math.max(6.1,6*h/w))*zoom;
    bot.scale.setScalar(Math.min(4,Math.max(1,half*.32)));
    origin.scale.setScalar(bot.scale.x);
    material.size=full?1.5:Math.min(4.2,2.3/zoom);
    focus.material.size=material.size*1.6;
    if(full)source.set(7.5,0,-4.5);
    else source.copy(bot.position).add(new T.Vector3(0,.4,0));
    cam.position.setFromSphericalCoords(85,Math.PI/2-pitch,heading).add(source);
    cam.lookAt(source);
    cam.top=half;cam.bottom=-half;cam.left=-half*w/h;cam.right=half*w/h;
    cam.updateProjectionMatrix();
    engine.render(scene,cam);
  };
}
