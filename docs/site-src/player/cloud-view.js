// SDD-124. Read-only projection of the LAS survey and the simulated XLeRobot.
// World axes in metres: +X east, +Y north, +Z up. LAS is a reference layer.
// All overlays depend exclusively on the supplied clock sample or camera pose.
import * as T from 'three';
import {OrbitControls} from 'three/examples/jsm/controls/OrbitControls.js';
import model from './xlerobot.json';

const TAU=2*Math.PI;
const AQUA=0x53ffe1, AMBER=0xff9c45, SKY=0x94deff;
const arm=['Rotation','Pitch','Elbow','Wrist_Pitch','Wrist_Roll','Jaw'];
const jointOrder=[...arm,...arm.map(k=>k+'_2'),'head_pan_joint','head_tilt_joint'];
const basic=(color,opacity=1)=>new T.MeshBasicMaterial({
  color,transparent:opacity<1,opacity,depthWrite:opacity===1,side:T.DoubleSide
});
function add(parent,child,x=0,y=0,z=0){
  child.position.set(x,y,z);
  parent.add(child);
  return child;
}

// Same quantized Apache-2.0 meshes as the homepage, without its decorative
// housing, exploded assembly, pose presets or presentation scale.
function meshGeometry(source){
  const bytes=Uint8Array.from(atob(source.data),v=>v.charCodeAt(0));
  const view=new DataView(bytes.buffer);
  const xyz=new Float32Array(source.count*3);
  for(let i=0;i<xyz.length;i++){
    xyz[i]=source.offset[i%3]+view.getUint16(i*2,true)*source.step[i%3];
  }
  const indices=new Uint16Array(bytes.length/2-xyz.length);
  for(let i=0;i<indices.length;i++)indices[i]=view.getUint16((i+xyz.length)*2,true);
  const geometry=new T.BufferGeometry();
  geometry.setAttribute('position',new T.BufferAttribute(xyz,3));
  geometry.setIndex(new T.BufferAttribute(indices,1));
  return geometry;
}

function xleRobot(scene){
  const root=add(scene,new T.Group());
  root.rotation.z=Math.PI/2;
  const links={root}, meshCache=new Map(), axes=[];
  for(const [name,parent,child,xyz,rpy,axis] of model.joints){
    const node=links[child]=add(links[parent],new T.Group(),...xyz);
    node.rotation.set(...rpy,'ZYX');
    const index=jointOrder.indexOf(name);
    if(index>=0)axes.push({node,index,rest:node.quaternion.clone(),axis:new T.Vector3(...axis)});
  }
  const paint=color=>new T.MeshPhongMaterial({color,flatShading:true,specular:0x3a535d,shininess:28});
  const white=paint(0xe5f2f8),metal=paint(0x425d68),dark=paint(0x122435),orange=paint(0xff7023);
  const paints={raskogbody:paint(0xc9e4ef),raskogwheel1:metal,raskogwheel2:dark,Base:metal,
    Rotation_Pitch:orange,Fixed_Jaw:metal,Moving_Jaw:orange,topbase1:metal,tophead6:dark,
    XLeRobot_camera1:dark,XLeRobot_camera2:dark};
  for(const [link,key,xyz,rpy,scale] of model.visuals){
    if(!meshCache.has(key))meshCache.set(key,meshGeometry(model.meshes[key]));
    const paint=paints[key]||(/Motor|topbase2|tophead4/.test(key)?dark:white);
    const node=add(links[link],new T.Mesh(meshCache.get(key),paint),...xyz);
    node.rotation.set(...rpy,'ZYX');
    node.scale.set(...scale);
  }
  return (position,joints)=>{
    root.position.copy(position);
    for(const {node,index,rest,axis} of axes){
      node.quaternion.copy(rest);
      node.rotateOnAxis(axis,joints[index]);
    }
  };
}

// The raster is north-up (top row = +Y). UV axes and the 10 cm mesh grid
// use the same crop edges and height interpolation as the offline renderer.
function terrainLayer(scene,image,floor){
  const map=new T.Texture(image);
  map.colorSpace=T.SRGBColorSpace;
  map.anisotropy=4;
  map.needsUpdate=true;
  const material=new T.MeshBasicMaterial({map,alphaTest:.5});
  const group=add(scene,new T.Group());
  // Separate tiles for frustum culling when inspecting an individual workstation.
  for(let y=0;y<296;y+=64)for(let x=0;x<472;x+=64){
    const width=Math.min(64,472-x),height=Math.min(64,296-y);
    const geo=new T.PlaneGeometry(width/10,height/10,width,height);
    const {position,uv}=geo.attributes;
    for(let j=0;j<=height;j++)for(let i=0;i<=width;i++){
      const index=j*(width+1)+i;
      const u=(x+i)/472,v=1-(y+j)/296;
      const px=(x+i)/10-27,py=12.2-(y+j)/10;
      position.setXYZ(index,px,py,floor(px/.4+67,py/.4+43));
      uv.setXY(index,u,v);
    }
    add(group,new T.Mesh(geo,material));
  }
  return {group,map};
}

function pointCloud(scene,bytes,terrain,floor){
  if(!bytes.length||bytes.length%9)throw new Error('Invalid LAS projection length');
  // Integer centimetres and 8-bit colours stay packed on the GPU.
  const n=bytes.length/9,pos=new Int16Array(n*3),rgb=new Uint8Array(n*3);
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  const liesOnGround=new Uint8Array(n);
  for(let i=0;i<n;i++){
    for(let j=0;j<3;j++){
      pos[i*3+j]=view.getInt16(i*9+j*2,true);
      rgb[i*3+j]=bytes[i*9+6+j];
    }
    if(terrain){
      const z=floor(pos[i*3]/40+67,pos[i*3+1]/40+43);
      liesOnGround[i]=Math.abs(pos[i*3+2]*.01-z)<.07?1:0;
    }
  }
  const geometry=new T.BufferGeometry();
  geometry.setAttribute('position',new T.BufferAttribute(pos,3));
  geometry.setAttribute('color',new T.BufferAttribute(rgb,3,true));
  geometry.setAttribute('liesOnGround',new T.BufferAttribute(liesOnGround,1));
  const uniforms={
    floorMap:{value:terrain?.map||null},pixels:{value:1},target:{value:new T.Vector3()},overview:{value:0},spacing:{value:.068}
  };
  const material=new T.ShaderMaterial({
    uniforms,vertexColors:true,
    vertexShader:`
      uniform float pixels;
      uniform float spacing;
      uniform sampler2D floorMap;
      attribute float liesOnGround;
      uniform vec3 target;
      uniform float overview;
      varying vec3 rgb;
      void main(){
        vec3 p=position*.01;
        vec4 eye=modelViewMatrix*vec4(p,1.);
        vec4 focus=modelViewMatrix*vec4(target,1.);
        float distanceXY=distance(p.xy,target.xy);
        float fade=1.-smoothstep(8.,22.,distanceXY)*(1.-overview);
        // Open a sight line through near-camera walls and overhanging foliage.
        float front=smoothstep(focus.z+.2,focus.z+1.4,eye.z);
        float over=smoothstep(.075,.32,p.z-target.z);
        float cut=max(front*over,smoothstep(0.,.18,eye.z+.70))*(1.-overview);
        vec2 screen=(eye.xy/max(-eye.z,.01)-focus.xy/max(-focus.z,.01));
        vec2 uvFloor=(p.xy+vec2(27.,17.4))/vec2(47.2,29.6);
        if(fade<=.01||eye.z>-.45||cut>.90||
            (liesOnGround>.5 && texture2D(floorMap,uvFloor).a>=.5)||
            (overview<.5 && eye.z>focus.z+.08 && length(screen)<.15 && p.z>target.z+.09)){
          gl_Position=vec4(2.,2.,2.,1.);
          gl_PointSize=1.;
          return;
        }
        gl_Position=projectionMatrix*eye;
        gl_PointSize=clamp(pixels*spacing/(-eye.z),1.8,30.)*(1.-cut);
        rgb=mix(vec3(.023,.069,.096),color,fade*(1.-cut));
      }`,
    fragmentShader:`
      varying vec3 rgb;
      void main(){
        vec2 d=gl_PointCoord-.5;
        if(dot(d,d)>.25)discard;
        // These bytes already carry the original sRGB transfer function.
        gl_FragColor=vec4(rgb,1.);
      }`
  });
  const points=add(scene,new T.Points(geometry,material));
  points.frustumCulled=false;
  return {...uniforms,points};
}

function atlas(text,color){
  const canvas=document.createElement('canvas');
  canvas.width=320;canvas.height=96;
  const g=canvas.getContext('2d');
  g.fillStyle='rgba(3,18,24,.94)';
  g.strokeStyle=color;
  g.lineWidth=3;
  g.beginPath();
  g.roundRect(2,2,316,92,20);
  g.fill();
  g.stroke();
  g.fillStyle=color;g.font='bold 47px system-ui, sans-serif';
  g.textAlign='center';g.textBaseline='middle';
  g.fillText(text,160,48);
  const texture=new T.CanvasTexture(canvas);
  texture.colorSpace=T.SRGBColorSpace;
  return texture;
}

function pins(scene,frame,world){
  const markers=[];
  const postGeometry=new T.CylinderGeometry(.012,.012,1,6);
  function marker(name,grid,incident=false){
    const pos=world(grid);
    const hue=incident?AMBER:SKY;
    const group=add(scene,new T.Group(),pos.x,pos.y,pos.z);
    const ghost=basic(hue,.66);
    const pole=add(group,new T.Mesh(postGeometry,ghost));
    pole.rotation.x=Math.PI/2;
    const sprite=new T.Sprite(new T.SpriteMaterial({
      map:atlas(name,incident?'#ffa960':'#c8f2ff'),transparent:true,depthTest:false,depthWrite:false
    }));
    sprite.renderOrder=20;
    add(group,sprite);
    if(incident){
      const box=new T.BoxGeometry(.4,.4,.72);
      add(group,new T.Mesh(box,basic(AMBER,.46)),0,0,.36);
      add(group,new T.LineSegments(new T.EdgesGeometry(box),new T.LineBasicMaterial({color:AMBER})),0,0,.36);
    }else add(group,new T.Mesh(new T.RingGeometry(.31,.33,48),ghost),0,0,.09);
    markers.push({group,pole,sprite,incident});
  }
  frame.stations.forEach((s,i)=>marker((i+1)+'  '+s.name,s.xy));
  return (frame,pos,camera,h)=>{
    const blocked=frame.blocked;
    if(blocked&&!markers.some(q=>q.incident))marker('封路',blocked,true);
    const occupied=[];
    // When labels would overlap, preserve the nearest working station.
    markers.sort((a,b)=>a.group.position.distanceToSquared(pos)-b.group.position.distanceToSquared(pos));
    for(const {group,sprite,pole,incident} of markers){
      const dist=group.position.distanceTo(pos);
      group.visible=!frame.overview&&(incident?!!blocked:frame.full||frame.close<.65||dist>.6)&&(frame.full||dist<6.5);
      if(!group.visible)continue;
      const height=frame.full?1.9:1.04+.57*(1-T.MathUtils.smoothstep(dist,.8,2));
      sprite.position.z=height;
      pole.scale.y=height;
      pole.position.z=height/2;
      const eye=sprite.getWorldPosition(new T.Vector3()).applyMatrix4(camera.matrixWorldInverse);
      const size=-eye.z*2*Math.tan(camera.fov*Math.PI/360)*Math.min(24/h,.064);
      sprite.scale.set(size*10/3,size,1);
      // Keep the current vehicle and the simulated obstacle readable at any pitch.
      const center=pos.clone(); center.z+=.62;
      center.applyMatrix4(camera.matrixWorldInverse);
      const px=h/(2*Math.tan(camera.fov*Math.PI/360));
      const closeX=Math.abs(eye.x/eye.z-center.x/center.z)*px;
      const closeY=Math.abs(eye.y/eye.z-center.y/center.z)*px;
      const raise=closeX<60&&closeY<Math.max(23,px*.58/-center.z);
      const x=px*eye.x/-eye.z, y=px*eye.y/-eye.z;
      const selected=[raise?32:0,raise?62:30].find(offset=>
        Math.abs(y+offset)<h*.5-14&&!occupied.some(p=>Math.abs(p.x-x)<82&&Math.abs(p.y-y-offset)<28));
      sprite.visible=selected!==undefined&&-eye.z>.1&&Math.abs(x)<h*camera.aspect*.5-41;
      if(sprite.visible){
        sprite.center.set(.5,.5-selected/Math.min(24,h*.064));
        occupied.push({x,y:y+selected});
      }
    }
  };
}

// Endpoints are the simulator's returns. Distant / missing measurements get
// a subdued spoke extending only to the specified 2.4 m cutoff, never a dot.
function rangeLayer(scene){
  const scan=add(scene,new T.Group());
  const line=new T.BufferGeometry();
  const segments=new T.BufferAttribute(new Float32Array(72*6),3).setUsage(T.DynamicDrawUsage);
  const tints=new T.BufferAttribute(new Float32Array(72*6),3).setUsage(T.DynamicDrawUsage);
  line.setAttribute('position',segments);
  line.setAttribute('color',tints);
  const beam=new T.LineSegments(line,new T.LineBasicMaterial({
    vertexColors:true,transparent:true,opacity:.39,depthWrite:false
  }));
  add(scan,beam).frustumCulled=false;
  const hits=new T.InstancedMesh(new T.SphereGeometry(.025,7,5),basic(AQUA),72);
  hits.frustumCulled=false;
  const matrix=new T.Matrix4();
  add(scan,hits);
  const pad=add(scene,new T.Group());
  const ring=(r,w,color,alpha)=>add(pad,new T.Mesh(new T.RingGeometry(r,r+w,96),basic(color,alpha)));
  add(pad,new T.Mesh(new T.CircleGeometry(.46,64),basic(0x02161e,.74)));
  ring(.42,.021,AQUA,.97).renderOrder=4;
  ring(.47,.009,AQUA,.6);
  ring(.98,.012,AQUA,.43);
  ring(1.98,.012,AQUA,.33);
  const color=new T.Color(AQUA);
  return (position,origin,rays,full,close)=>{
    scan.visible=!full&&rays?.length===72;
    pad.scale.setScalar(full?1.45:1);
    pad.position.copy(position);
    pad.position.z+=.072;
    if(!scan.visible)return;
    beam.material.opacity=.39-.24*close;
    scan.position.copy(origin);
    scan.position.z+=.38;
    let count=0;
    for(let i=0;i<72;i++){
      const value=rays[i],hit=Number.isFinite(value),d=hit?value:2.4;
      const angle=i*TAU/72,cos=Math.cos(angle),sin=Math.sin(angle);
      const x=cos*d,y=sin*d;
      segments.setXYZ(i*2,cos*.33,sin*.33,0);
      segments.setXYZ(i*2+1,x,y,0);
      tints.setXYZ(i*2,.004,.08,.081);
      tints.setXYZ(i*2+1,color.r,color.g*(hit?1:.42),color.b*(hit?1:.45));
      if(hit)hits.setMatrixAt(count++,matrix.makeTranslation(x,y,0));
    }
    segments.needsUpdate=tints.needsUpdate=true;
    hits.count=count;hits.instanceMatrix.needsUpdate=true;
  };
}

// These rays come from MuJoCo's registered front camera, not the orbit camera.
// Their intersections are on the flat simulated ground. Drape the outline
// over the scan's local floor only for display. It is not a visibility mask.
function sightLayer(scene,world){
  const group=add(scene,new T.Group());
  const gold=0xffce60;
  const samples=24;
  const line=(segments,opacity)=>{
    const geo=new T.BufferGeometry();
    const coords=new T.BufferAttribute(new Float32Array(segments*6),3).setUsage(T.DynamicDrawUsage);
    geo.setAttribute('position',coords);
    const material=new T.LineBasicMaterial({color:gold,transparent:true,opacity,depthWrite:false});
    const wire=add(group,new T.LineSegments(geo,material));
    wire.frustumCulled=false;
    return (i,start,end)=>{
      coords.setXYZ(i*2,start.x,start.y,start.z);
      coords.setXYZ(i*2+1,end.x,end.y,end.z);
      coords.needsUpdate=true;
    };
  };
  const outline=line(4*samples,.99),rays=line(4,.44),axis=line(1,.82);
  const camera=add(group,new T.Mesh(new T.SphereGeometry(.024,12,8),basic(gold)));
  const end=add(group,new T.Mesh(new T.RingGeometry(.048,.066,24),basic(gold)));
  function floor([x,y]){
    const point=world([x/.4+67,y/.4+43]);
    point.z+=.108;
    return point;
  }
  return (frame,position)=>{
    group.visible=!frame.full;
    if(!group.visible)return;
    const sight=frame.sight;
    camera.position.set(...sight.camera);
    camera.position.z+=position.z;
    end.position.copy(floor(sight.center));
    axis(0,camera.position,end.position);
    sight.corners.forEach(([x,y],i)=>{
      const [a,b]=sight.corners[(i+1)%4];
      let point=floor([x,y]);
      rays(i,camera.position,point);
      for(let j=1;j<=samples;j++){
        const next=floor([x+(a-x)*j/samples,y+(b-y)*j/samples]);
        outline(i*samples+j-1,point,next);
        point=next;
      }
    });
  };
}

// SDD-123 fixture dimensions and offsets in metres. Object transforms are
// recorded freejoint samples. Keep the keyed tab rigidly attached to its part.
function tables(scene,frame,world){
  const metal=new T.MeshLambertMaterial({color:0x42627a});
  const guide=basic(AQUA), cargo=basic(0xff3913),key=basic(0xffa629);
  const carton=new T.BoxGeometry(.037,.026,.036);
  const cylinder=new T.CylinderGeometry(.015,.015,.036,20).rotateX(Math.PI/2);
  const slim=new T.BoxGeometry(.033,.024,.036);
  const tab=new T.BoxGeometry(.006,.014,.022);
  const foot=new T.BoxGeometry(.104,.088,.028);
  const tray=new T.BoxGeometry(.088,.04,.10);
  const pole=new T.BoxGeometry(.064,.036,.64);
  const rail=new T.BoxGeometry(.07,.0056,.01);
  const mark=new T.CylinderGeometry(.006,.006,.004,12).rotateX(Math.PI/2);
  const items=frame.stations.map((s,i)=>{
    const pos=world(s.xy),dx=.20475734,dy=.34550169;
    for(const [x,y] of [[.07027235,.34599915],[dx,dy]]){
      add(scene,new T.Mesh(foot,metal),pos.x+x,pos.y+y,pos.z+.014);
      add(scene,new T.Mesh(pole,metal),pos.x+x,pos.y+y,pos.z+.32);
      add(scene,new T.Mesh(tray,metal),pos.x+x,pos.y+y,pos.z+.69);
    }
    for(const sign of [-1,1]){
      const x=pos.x+dx, y=pos.y+dy, c=Math.cos(.48), t=Math.sin(.48);
      add(scene,new T.Mesh(rail,guide),x-sign*.025*t,y+sign*.025*c,pos.z+.745).rotation.z=.48;
      add(scene,new T.Mesh(mark,basic(sign<0?0xff45d8:0x6aff4e)),x+sign*.035*c,y+sign*.035*t,pos.z+.742);
    }
    const geo=[carton,carton,cylinder,slim][i];
    const mesh=add(scene,new T.Mesh(geo,geo===cylinder?key:cargo));
    add(mesh,new T.Mesh(tab,key),[.021,.021,.0175,.019][i],0,.003);
    return {mesh,ground:pos.z};
  });
  return poses=>items.forEach(({mesh,ground},i)=>{
    const p=poses?.[i];
    mesh.visible=!!p;
    if(p){
      mesh.position.set(p[0],p[1],p[2]+ground);
      mesh.quaternion.set(p[4],p[5],p[6],p[3]);
    }
  });
}

function paths(scene,world){
  const segment=new T.BoxGeometry(1,1,.008);
  const layer=(color,opacity)=>add(scene,new T.InstancedMesh(segment,basic(color,opacity),4096));
  const done=layer(AQUA,.92),plan=layer(0xffffff,.86);
  done.frustumCulled=plan.frustumCulled=false;
  function path(mesh,points,end,width,dashed){
    const matrix=new T.Matrix4();
    let a=world(points[0]),count=0;
    for(let i=1;i<end&&count<mesh.instanceMatrix.count;i++){
      const b=world(points[i]);
      const d=Math.hypot(b.x-a.x,b.y-a.y);
      if(d<.025&&i+1<end)continue;
      matrix.makeRotationZ(Math.atan2(b.y-a.y,b.x-a.x));
      matrix.scale(new T.Vector3(dashed?d*.52:d+.012,width,1));
      matrix.setPosition((a.x+b.x)/2,(a.y+b.y)/2,(a.z+b.z)/2+(dashed?.088:.076));
      mesh.setMatrixAt(count++,matrix);
      a=b;
    }
    mesh.count=count;
    mesh.instanceMatrix.needsUpdate=true;
  }
  return ({samples,n,full,overview,plan:next})=>{
    done.material.depthTest=plan.material.depthTest=!overview;
    path(done,samples,n+1,overview?1.35:full?.15:.052,false);
    plan.visible=!!next?.length;
    if(plan.visible)path(plan,next,next.length,overview?.68:full?.11:.042,true);
  };
}

/** One instance per mounted player. No network, timer, independent clock or autospin. */
export function cloudView(canvas,bytes,meta,onError=()=>{},image=null){
  if(!(bytes instanceof Uint8Array)||!meta||bytes.length!==9*meta.count)throw new Error("LAS length mismatch");
  const options={alpha:false,antialias:true,powerPreference:'low-power'};
  const context=canvas.getContext('webgl2',options);
  if(!context)return null;
  const renderer=new T.WebGLRenderer({...options,canvas,context});
  const scene=new T.Scene();
  scene.background=new T.Color(0x061218);
  const camera=new T.PerspectiveCamera(44,1,.06,3200);
  camera.up.set(0,0,1);
  const controls=new OrbitControls(camera,canvas);
  controls.enablePan=false;
  controls.minDistance=1.5;
  controls.maxDistance=45;
  controls.minPolarAngle=.045;
  controls.maxPolarAngle=1.38;
  const ground=meta.ground_cm;
  const terrain=image?terrainLayer(scene,image,floor):null;
  const survey=pointCloud(scene,bytes,terrain,floor);
  let overview,manual=false;
  controls.addEventListener('start',()=>{manual=true});
  const border=new T.BufferGeometry().setFromPoints([[-27,-17.4],[20.2,-17.4],[20.2,12.2],[-27,12.2]]
    .map(([x,y])=>new T.Vector3(x,y,.1)));
  const boundary=add(scene,new T.LineLoop(border,new T.LineBasicMaterial({
    color:0xffce60,depthTest:false,transparent:true,depthWrite:false
  })));
  boundary.renderOrder=9;
  const beacon=add(scene,new T.Sprite(new T.SpriteMaterial({
    map:atlas('任务区','#ffce60'),transparent:true,depthTest:false,depthWrite:false
  })));
  beacon.renderOrder=10;
  const tracker=add(scene,new T.Mesh(new T.CircleGeometry(1,24),new T.MeshBasicMaterial({
    color:AQUA,transparent:true,depthTest:false,depthWrite:false,side:T.DoubleSide
  })));
  tracker.renderOrder=11;
  const robot=xleRobot(scene);
  const scan=rangeLayer(scene);
  const ambient=new T.HemisphereLight(0xd8efff,0x7d9dae,1.85);
  scene.add(ambient);
  add(scene,new T.DirectionalLight(0xfffae7,2.1),3,4,7);
  add(scene,new T.DirectionalLight(0x89efff,1.7),-3,-4,3);
  function floor(x,y){
    x=Math.max(0,Math.min(x,117));y=Math.max(0,Math.min(y,73));
    const i=Math.min(116,Math.max(0,Math.floor(x))),j=Math.min(72,Math.max(0,Math.floor(y)));
    const u=x-i,v=y-j;
    const z=(1-v)*((1-u)*ground[j][i]+u*ground[j][i+1])+v*((1-u)*ground[j+1][i]+u*ground[j+1][i+1]);
    return z*.01;
  }
  function world([x,y]){
    return new T.Vector3((x-67)*.4,(y-43)*.4,floor(x,y));
  }
  const trail=paths(scene,world),sight=sightLayer(scene,world);
  let labels,objects,mode,last,disposed=false,raf=0;
  let width,height;
  function paint(){
    if(!last||disposed||!width||!height)return;
    camera.updateMatrixWorld();
    survey.pixels.value=renderer.domElement.height/(2*Math.tan(camera.fov*Math.PI/360));
    if(overview)overview.pixels.value=survey.pixels.value;
    if(last.overview){
      const mpp=2*camera.position.distanceTo(controls.target)*Math.tan(camera.fov*Math.PI/360)/height;
      const titleHeight=Math.min(18*mpp,28);
      beacon.scale.set(titleHeight*10/3,titleHeight,1);
      beacon.position.set(20.2+2*titleHeight,12.2,1);
      tracker.position.copy(survey.target.value);
      tracker.position.z+=.3;
      tracker.scale.setScalar(Math.min(3*mpp,5));
      tracker.quaternion.copy(camera.quaternion);
    }
    labels(last,survey.target.value,camera,height);
    renderer.render(scene,camera);
  }
  function change(){
    if(!disposed&&!raf)raf=requestAnimationFrame(()=>{
      raf=0;
      try{paint()}catch(e){onError(e)}
    });
  }
  controls.addEventListener('change',change);
  function draw(frame){
    if(disposed)return;
    last=frame;
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if(!w||!h)return;
    if(w!==width||h!==height){
      width=w;height=h;
      renderer.setPixelRatio(Math.min(1.5,devicePixelRatio,Math.sqrt(1500000/(w*h))));
      renderer.setSize(w,h,false);
      camera.aspect=w/h;
      camera.updateProjectionMatrix();
    }
    const {n,samples,joints,rays,full=false,items}=frame;
    if(!labels){
      labels=pins(scene,frame,world);
      objects=tables(scene,frame,world);
    }
    const position=world(samples[n]);
    const site=frame.overview;
    if(site&&!overview){
      overview=pointCloud(scene,site.bytes);
      const [[x0,y0],[x1,y1]]=site.meta.bounds_cm;
      const area=(x1-x0)*(y1-y0)*.0001;
      overview.spacing.value=Math.sqrt(area/site.meta.count)*1.7;
      overview.overview.value=1;
    }
    survey.points.visible=!site;
    if(terrain)terrain.group.visible=!site;
    if(overview)overview.points.visible=!!site;
    boundary.visible=beacon.visible=tracker.visible=!!site;
    const next=site?'site':full?'region':'follow';
    const close=frame.close;
    let center,offset;
    if(full){
      const bounds=site?.meta.bounds_cm||meta.bounds_cm;
      const [lo,hi]=bounds.map(p=>new T.Vector3(...p).multiplyScalar(.01));
      center=lo.clone().lerp(hi,.5);
      const span=hi.clone().sub(lo);
      center.z=0;
      const fit=Math.max(span.x/camera.aspect,span.y);
      const dist=fit*.59/Math.tan(camera.fov*Math.PI/360);
      offset=new T.Vector3(0,-.15*dist,dist+(site?span.z*.45:0));
    }else{
      // Tie the automatic approach to the frame index, including on a deep link.
      // After a user grabs the camera retain their orbit until reset.
      center=position.clone().add(new T.Vector3(.09*close,.22*close,.44+.16*close));
      offset=new T.Vector3(3.68,2.85,2.25).lerp(new T.Vector3(1.47,1.54,1.25),close);
    }
    controls.enablePan=full;
    controls.maxDistance=full?offset.length()*2:45;
    if(mode!==next||!manual){
      mode=next;manual=false;
      camera.position.copy(center).add(offset);
      controls.target.copy(center);
    }else if(!full){
      camera.position.add(center).sub(controls.target);
      controls.target.copy(center);
    }
    controls.update();
    if(raf){cancelAnimationFrame(raf);raf=0}
    survey.target.value.copy(position);
    survey.overview.value=full?1:0;
    robot(position,joints);
    objects(items);
    scan(position,frame.scanXY?world(frame.scanXY):position,rays,full,close);
    sight(frame,position);
    trail(frame);
    paint();
  }
  function lost(event){
    event.preventDefault();
    if(!disposed)onError(new Error('WebGL context lost'));
  }
  canvas.addEventListener('webglcontextlost',lost);
  return {
    draw,
    reset(){
      mode=undefined;
      if(last)draw(last);
    },
    dispose(){
      if(disposed)return;
      disposed=true;
      cancelAnimationFrame(raf);
      canvas.removeEventListener('webglcontextlost',lost);
      controls.removeEventListener('change',change);
      controls.dispose();
      const resources=new Set();
      scene.traverse(node=>{
        if(node.geometry)resources.add(node.geometry);
        if(node.material)resources.add(node.material);
        if(node.material?.map)resources.add(node.material.map);
        if(node.isInstancedMesh)resources.add(node);
      });
      resources.forEach(x=>x.dispose());
      renderer.dispose();
    }
  };
}
