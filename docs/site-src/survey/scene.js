// SDD-143. Both viewports share one WebGL context and the same immutable on-board samples.
import * as T from 'three';
import {robot} from '../harness/scene.js';
import {clamp,hues,past} from './timeline.js';
const tr=(key,vars,fallback)=>window.EdgeI18N.t(key,vars,fallback);
const put=(el,key,vars)=>window.EdgeI18N.put(el,key,vars);
const byId=id=>document.getElementById(id);
const vertexShader=`
attribute vec3 tint;
varying vec3 dye;
uniform bool byHeight;
uniform float size;
uniform float ground;
uniform bool enlarged;
void main(){
  vec4 pos=modelViewMatrix*vec4(position,1.);
  gl_Position=projectionMatrix*pos;
  float z=position.y;
  vec3 sea=vec3(.07,.42,.54);
  vec3 mint=vec3(.31,.93,.83);
  vec3 sand=vec3(.99,.82,.45);
  vec3 coral=vec3(.99,.51,.26);
  dye=byHeight?mix(mix(mix(sea,mint,smoothstep(-.10,2.2,z)),
      sand,smoothstep(2.,6.,z)),coral,smoothstep(6.,16.,z)):tint;
  if(enlarged){
    float gain=1.-smoothstep(ground+4.,ground+8.,z);
    dye=mix(dye,vec3(.05,.13,.17),.51*(1.-gain));
    if(z>ground+4.)gl_Position=vec4(2.,2.,2.,1.);
  }
  gl_PointSize=size;
}`;
const fragmentShader=`
varying vec3 dye;
void main(){
  vec2 p=gl_PointCoord*2.-1.;
  if(dot(p,p)>1.) discard;
  gl_FragColor=vec4(dye,1.);
}`;
function layer(scene,bytes,t){
  const n=t.meta.globalPoints,scale=t.meta.cell;
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  const xyz=new Float32Array(n*3),rgb=new Uint8Array(n*3);
  const cells=new Map(),tile=20;
  const box=new Float32Array(t.scan.length*4);
  let x0=Infinity,x1=-Infinity,z0=Infinity,z1=-Infinity,k=0;
  for(let i=0;i<t.scan.length;i++){
    const count=t.global(i);
    for(;k<count;k++){
      const p=k*9,x=scale*view.getInt16(p,true),z=-scale*view.getInt16(p+2,true);
      xyz[3*k]=x;xyz[3*k+1]=scale*view.getInt16(p+4,true);xyz[3*k+2]=z;
      rgb[3*k]=bytes[p+6];rgb[3*k+1]=bytes[p+7];rgb[3*k+2]=bytes[p+8];
      const u=Math.floor(x/tile),v=Math.floor(z/tile),key=u*8192+v;
      let bucket=cells.get(key);
      if(!bucket){bucket={x:(u+.5)*tile,z:(v+.5)*tile,list:[]};cells.set(key,bucket)}
      bucket.list.push(k);
      x0=Math.min(x0,x);x1=Math.max(x1,x);z0=Math.min(z0,z);z1=Math.max(z1,z);
    }
    box.set([x0,x1,z0,z1],4*i);
  }
  const material=new T.ShaderMaterial({vertexShader,fragmentShader,uniforms:{
    size:{value:2},byHeight:{value:true},ground:{value:0},enlarged:{value:false}}});
  const position=new T.BufferAttribute(xyz,3),tint=new T.BufferAttribute(rgb,3,true);
  const batch=new T.Group();scene.add(batch);
  function object(idx,parent){
    const geo=new T.BufferGeometry();
    geo.setAttribute('position',position);geo.setAttribute('tint',tint);
    if(idx)geo.setIndex(new T.BufferAttribute(idx,1));
    const cloud=new T.Points(geo,material);
    cloud.frustumCulled=false;parent.add(cloud);
    return cloud;
  }
  // Group only for culling. Each tile retains its chronological point indices.
  const list=Array.from(cells.values());
  for(const b of list){
    b.ids=Uint32Array.from(b.list);
    b.list=null;
    b.cloud=object(b.ids,batch);
  }
  const whole=object(null,scene);
  // At overview scale an entire block spans only a few pixels. Never sample future indices.
  const stride=Math.max(1,Math.ceil(n/560000));
  const coarse=object(Uint32Array.from({length:Math.ceil(n/stride)},(_,i)=>i*stride),scene);
  const sparks=new T.BufferGeometry(),rays=new T.BufferGeometry();
  const hits=new T.BufferAttribute(new Float32Array(3*512),3);
  const endpoints=new T.BufferAttribute(new Float32Array(6*512),3);
  sparks.setAttribute('position',hits);rays.setAttribute('position',endpoints);
  const dots=new T.Points(sparks,new T.PointsMaterial({color:0xffca69,sizeAttenuation:false,size:4,depthTest:false,transparent:true}));
  const beams=new T.LineSegments(rays,new T.LineBasicMaterial({color:0xffbe61,transparent:true,opacity:.28,depthTest:false}));
  beams.frustumCulled=dots.frustumCulled=false;
  beams.renderOrder=2;dots.renderOrder=3;
  scene.add(dots,beams);
  let last=-1;
  function update(s){
    if(last===s.i)return;
    last=s.i;
    const count=s.local-s.start;
    if(count>512)throw Error(tr('survey.err.returns'));
    for(let i=0;i<count;i++){
      const p=(n+s.start+i)*9;
      const x=scale*view.getInt16(p,true),z=-scale*view.getInt16(p+2,true),y=scale*view.getInt16(p+4,true);
      hits.setXYZ(i,x,y,z);
      endpoints.setXYZ(2*i,s.lx,s.ly,s.lz);
      endpoints.setXYZ(2*i+1,x,y,z);
    }
    hits.needsUpdate=endpoints.needsUpdate=true;
    sparks.setDrawRange(0,count);rays.setDrawRange(0,count*2);
  }
  function draw(s,focus,half,w,h,ratio,height,mini,pitch,follow){
    const detailed=half<55;
    const low=!detailed&&(mini||half>90);
    batch.visible=detailed;
    whole.visible=!detailed&&!low;coarse.visible=low;
    if(detailed){
      const radius=Math.hypot(half*w/h,half/Math.sin(pitch))+tile+18/Math.tan(pitch);
      for(const b of list){
        if(Math.hypot(focus.x-b.x,focus.z-b.z)>radius||b.ids[0]>=s.global){b.cloud.visible=false;continue}
        b.cloud.visible=true;
        b.cloud.geometry.setDrawRange(0,past(b.ids,s.global-1)+1);
      }
    }else{
      if(low)coarse.geometry.setDrawRange(0,Math.ceil(s.global/stride));
      else whole.geometry.setDrawRange(0,s.global);
    }
    const px=clamp((h/half)*.115,mini?1.35:1.65,6);
    material.uniforms.size.value=px*ratio;
    material.uniforms.byHeight.value=height;
    material.uniforms.ground.value=s.y;
    material.uniforms.enlarged.value=follow;
    dots.material.size=half>60?2.1:4.0;
    beams.material.opacity=half>60?.36:.22;
  }
  return {box,draw,update};
}
const paint=(color,opacity=1)=>({color,transparent:true,opacity,depthTest:false,depthWrite:false});
export function display(t,bytes){
  const canvas=byId('view'),big=byId('big'),mini=byId('mini');
  const gl=canvas.getContext('webgl2',{antialias:true,alpha:true});
  if(!gl)throw Error(tr('survey.err.webgl2'));
  const renderer=new T.WebGLRenderer({canvas,context:gl,alpha:true,antialias:true});
  const ratio=Math.min(devicePixelRatio,1.6);
  renderer.setPixelRatio(ratio);
  renderer.autoClear=false;
  const scene=new T.Scene(),cam=new T.OrthographicCamera(-1,1,1,-1,.1,4000);
  const terrain=layer(scene,bytes,t);
  const grid=new T.GridHelper(1800,180,0x164350,0x12303b);
  grid.position.y=-2.7;scene.add(grid);
  const light=new T.DirectionalLight(0xfff6e9,2.1);light.position.set(2,5,3);
  scene.add(light,new T.HemisphereLight(0xf1ffff,0x74c6fb,1.7));
  const {bot}=robot();
  bot.traverse(part=>{
    if(part.isMesh){part.material.transparent=true;part.renderOrder=7}
  });
  // Clear only the previous cloud's depth before the magnified observer icon.
  const marker=new T.Group();
  const disk=new T.Mesh(new T.RingGeometry(.55,.6,64),new T.MeshBasicMaterial({...paint(0x77ffdd),side:T.DoubleSide}));
  const back=new T.Mesh(new T.CircleGeometry(.55,64),new T.MeshBasicMaterial({...paint(0x061722,.8),side:T.DoubleSide}));
  disk.rotation.x=back.rotation.x=-Math.PI/2;
  back.renderOrder=5;disk.renderOrder=6;
  disk.onBeforeRender=()=>renderer.clearDepth();
  marker.add(disk,back,bot);scene.add(marker);
  const dot=new T.Mesh(new T.SphereGeometry(1,16,10),new T.MeshBasicMaterial(paint(0xffffff)));
  dot.renderOrder=8;scene.add(dot);
  const aim=new T.Group();
  for(const [inner,outer,color,opacity] of [[0,2.55,0x04171c,.8],[1.84,2.07,0x67ffe1,1],[3.0,3.12,0xaffff8,.8]]){
    const ring=new T.Mesh(new T.RingGeometry(inner,outer,48),new T.MeshBasicMaterial(paint(color,opacity)));
    ring.renderOrder=6;aim.add(ring);
  }
  scene.add(aim);
  const positions=new T.BufferAttribute(t.line,3);
  const stroke=(color,opacity,order)=>{
    const g=new T.BufferGeometry().setAttribute('position',positions);
    const line=new T.Line(g,new T.LineBasicMaterial(paint(color,opacity)));
    line.renderOrder=order;line.frustumCulled=false;scene.add(line);
    return line;
  };
  const route=stroke(0x54f8d2,.48,1),tail=stroke(0xd4fff5,1,2);
  // Display the current state of each semantic tile. Reverse seeks undo later revisions.
  const tilePositions=new Float32Array(3*t.tiles.size),tints=new Float32Array(3*t.tiles.size);
  const colors=hues.map(hex=>new T.Color(hex));
  for(const v of t.tiles.values())tilePositions.set([v.x,v.z,-v.y],3*v.slot);
  const paletteBuffer=new T.BufferAttribute(tints,3);
  const semantics=new T.Points(new T.BufferGeometry().setAttribute('position',new T.BufferAttribute(tilePositions,3))
    .setAttribute('color',paletteBuffer),
    new T.PointsMaterial({...paint(0xffffff,.86),vertexColors:true,sizeAttenuation:false}));
  semantics.frustumCulled=false;semantics.renderOrder=1;scene.add(semantics);
  let revision=0,tileCount=0;
  function classify(until){
    if(revision===until)return;
    while(revision<until){
      const {slot,prior,label}=t.updates[revision++];
      colors[label].toArray(tints,3*slot);
      if(!prior)tileCount++;
    }
    while(revision>until){
      const {slot,prior}=t.updates[--revision];
      if(prior)colors[prior].toArray(tints,3*slot);else tileCount--;
    }
    paletteBuffer.needsUpdate=true;
    semantics.geometry.setDrawRange(0,tileCount);
    byId('legend').dataset.tiles=String(tileCount);
  }
  // Dock appears only when the first contact has been recorded.
  const dock=new T.Group();
  const pad=new T.Mesh(new T.RingGeometry(.72,.97,32),new T.MeshBasicMaterial(paint(0xffcb65)));
  const centerPad=new T.Mesh(new T.CircleGeometry(.72,32),new T.MeshBasicMaterial(paint(0x16232a)));
  const bolt=new T.Shape();
  bolt.moveTo(.22,.56);bolt.lineTo(-.38,-.06);bolt.lineTo(-.08,-.06);
  bolt.lineTo(-.22,-.56);bolt.lineTo(.38,.06);bolt.lineTo(.08,.06);bolt.closePath();
  const flash=new T.Mesh(new T.ShapeGeometry(bolt),new T.MeshBasicMaterial(paint(0xffcb65)));
  pad.renderOrder=centerPad.renderOrder=3;flash.renderOrder=4;
  dock.add(pad,centerPad,flash);scene.add(dock);
  if(t.cycles.length)dock.position.fromArray(t.line,3*t.cycles[0].start);
  const active=new T.Line(new T.BufferGeometry().setAttribute('position',new T.BufferAttribute(new Float32Array(6),3)),
    new T.LineBasicMaterial(paint(0xe0fff7)));
  active.renderOrder=2;active.frustumCulled=false;scene.add(active);
  const center=new T.Vector3(),offset=new T.Vector3();
  let mode='all',spin=0,tilt=0,zoom=1,track=true,showLabels=false,palette=0,dirty=true,rects;
  const reset=()=>{spin=tilt=0;zoom=1;dirty=true};
  const zoomBy=v=>{zoom=clamp(v*zoom,.05,2);dirty=true};
  function select(view){
    mode=view;reset();
    for(const id of ['all','follow','above'])byId(id).setAttribute('aria-pressed',String(id===view));
    put(byId('alt'),view==='follow'?'survey.alt.cumulative':'survey.alt.local');
  }
  for(const id of ['all','follow','above'])byId(id).onclick=()=>select(id);
  mini.onclick=()=>select(mode==='follow'?'all':'follow');
  byId('reset').onclick=reset;
  byId('in').onclick=()=>zoomBy(.74);byId('out').onclick=()=>zoomBy(1/.74);
  byId('trail').onclick=e=>{track=!track;e.currentTarget.setAttribute('aria-pressed',String(track));dirty=true};
  byId('sem').onclick=e=>{
    showLabels=!showLabels;e.currentTarget.setAttribute('aria-pressed',String(showLabels));
    byId('legend').hidden=!showLabels;dirty=true;
  };
  const palettes=['survey.palette.dual','survey.palette.rgb','survey.palette.height'];
  byId('color').onclick=e=>{
    palette=(palette+1)%palettes.length;
    put(e.currentTarget,palettes[palette]);
    dirty=true;
  };
  const pointers=new Map();
  const gap=()=>{const [a,b]=pointers.values();return Math.hypot(a.x-b.x,a.y-b.y)};
  big.onpointerdown=e=>{
    if(e.target.closest('button'))return;
    big.setPointerCapture(e.pointerId);pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  };
  big.onpointermove=e=>{
    const a=pointers.get(e.pointerId);
    if(!a||!big.hasPointerCapture(e.pointerId))return;
    const prior=pointers.size===2?gap():0;
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    if(prior){zoomBy(prior/Math.max(2,gap()));return}
    spin-=(e.clientX-a.x)*.008;
    tilt=clamp(tilt+(e.clientY-a.y)*.007,-1.3,1);dirty=true;
  };
  big.onlostpointercapture=e=>pointers.delete(e.pointerId);
  big.addEventListener('wheel',e=>{e.preventDefault();zoomBy(Math.exp(.001*e.deltaY))},{passive:false});
  big.onkeydown=e=>{
    if(e.target!==big)return;
    const f={ArrowLeft:()=>spin-=.09,ArrowRight:()=>spin+=.09,ArrowUp:()=>tilt+=.07,ArrowDown:()=>tilt-=.07,
             '+':()=>zoomBy(.8),'=':()=>zoomBy(.8),'-':()=>zoomBy(1.25),Home:reset}[e.key];
    if(f){e.preventDefault();f();dirty=true}
  };
  const measure=()=>{
    const r=canvas.getBoundingClientRect();
    renderer.setSize(r.width,r.height,false);
    rects=[big,mini].map(el=>{
      const a=el.getBoundingClientRect();
      return [Math.round(a.left-r.left),Math.round(r.bottom-a.bottom),Math.round(a.width),Math.round(a.height)];
    });
    const clip=rects.map(([x,b,w,h])=>{
      const y=Math.round(r.height-b-h),r1=w>420?15:11;
      return 'M'+(x+r1)+' '+y+'H'+(x+w-r1)+'q'+r1+' 0 '+r1+' '+r1+
        'V'+(y+h-r1)+'q0 '+r1+' '+(-r1)+' '+r1+'H'+(x+r1)+'q'+(-r1)+' 0 '+(-r1)+' '+(-r1)+
        'V'+(y+r1)+'q0 '+(-r1)+' '+r1+' '+(-r1)+'Z';
    }).join(' ');
    canvas.style.clipPath='path("'+clip+'")';
    dirty=true;
  };
  const observer=new ResizeObserver(measure);[canvas,big,mini].forEach(el=>observer.observe(el));
  measure();
  function draw(s,small){
    const [x,y,w,h]=rects[+small];
    if(!w||!h)return;
    const follow=small?mode!=='follow':mode==='follow';
    const top=!small&&mode==='above';
    const pitch=clamp((top?1.569:follow?.78:.65)+(small?0:tilt),.24,1.569);
    const angle=(top?0:follow?.56:-.38)+(small?0:spin);
    const b=terrain.box.subarray(4*s.i,4*s.i+4);
    const vx=b[1]-b[0],vz=b[3]-b[2];
    const c=Math.abs(Math.cos(angle)),a=Math.abs(Math.sin(angle));
    const natural=follow?Math.max(8,7*h/w):
      Math.max(18,(vx*c+vz*a)*h/w,(vx*a+vz*c)*Math.sin(pitch)+12)*.552;
    const half=clamp(natural*(small?1:zoom),3,750);
    if(follow||!s.global)center.set(s.x,s.y+.65,s.z);
    else center.set((b[0]+b[1])*.5,2,(b[2]+b[3])*.5);
    const camD=1600;
    offset.setFromSphericalCoords(camD,Math.PI/2-pitch,angle);
    cam.position.copy(center).add(offset);cam.lookAt(center);
    cam.top=half;cam.bottom=-half;cam.left=-half*w/h;cam.right=half*w/h;
    cam.updateProjectionMatrix();
    marker.visible=follow||half<45;bot.rotation.y=s.yaw;
    marker.scale.setScalar(clamp(half*(small?.36:.23),1,4.0));
    dot.visible=aim.visible=!marker.visible;
    aim.position.copy(dot.position);aim.quaternion.copy(cam.quaternion);
    dot.scale.setScalar(half*(small?6:9)/h);aim.scale.copy(dot.scale);
    const height=palette===2||(palette===0&&!follow);
    if(small)put(byId('alt'),'survey.alt.'+(follow?'local':'global')+(height?'Height':'Rgb'));
    terrain.draw(s,center,half,w,h,ratio,height,small,pitch,follow);
    grid.visible=half>20;
    route.material.opacity=half>70?(height?.18:.13):.66;
    semantics.material.size=(half<40?6.2:small?1.45:2.3)*ratio;
    dock.visible=s.charges>0&&Math.hypot(s.x-dock.position.x,s.z-dock.position.z)>half*(small?58:82)/h;
    dock.scale.setScalar(half*(small?15:23)/h);dock.quaternion.copy(cam.quaternion);
    renderer.setViewport(x,y,w,h);renderer.setScissor(x,y,w,h);
    renderer.setClearColor(0x061820,1);renderer.clear();
    renderer.render(scene,cam);
    if(!small){
      const target=2*half/h*Math.min(w*.22,96),scale=10**Math.floor(Math.log10(target));
      const m=(target>=5*scale?5:target>=2*scale?2:1)*scale;
      byId('scale').style.width=(m*h/(2*half))+'px';byId('scale').textContent=m+' m';
    }
  }
  return (s,changed)=>{
    if(!dirty&&!changed)return;
    dirty=false;
    terrain.update(s);
    marker.position.set(s.x,s.y,s.z);dot.position.copy(marker.position);
    route.visible=tail.visible=active.visible=track;
    semantics.visible=showLabels;
    if(showLabels)classify(s.rev);
    route.geometry.setDrawRange(0,s.j+1);
    const first=Math.min(s.j,past(t.d,Math.max(0,s.m-18)));
    tail.geometry.setDrawRange(first,s.j-first+1);
    const p=active.geometry.getAttribute('position');
    p.copyAt(0,positions,s.j);p.setXYZ(1,s.x,s.y,s.z);p.needsUpdate=true;
    renderer.setScissorTest(false);renderer.setClearColor(0,0);renderer.clear();
    renderer.setScissorTest(true);
    draw(s,false);draw(s,true);
  };
}
