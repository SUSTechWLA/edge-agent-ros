import * as T from 'three';
import {planRoute} from './route.js';

export const point=(x,y,z)=>new T.Vector3(x,z,-y);
export const clamp=(v,l,h)=>Math.max(l,Math.min(v,h));

export function floorChart(scene){
  const root=new T.Group();
  scene.add(root);
  function clear(){
    for(const item of root.children){
      item.geometry.dispose();
      item.material.uniforms?.mask?.value?.dispose();
      item.material.dispose();
    }
    root.clear();
  }
  function draw(grid,x,y){
    const path=x===undefined&&y===undefined?{
      line:grid.line,
      distance:grid.line.slice(1).reduce((d,[a,b],i)=>d+Math.hypot(a-grid.line[i][0],b-grid.line[i][1]),0)
    }:planRoute(grid,x,y);
    if(!path)return null;
    clear();
    const [h,w]=grid.walk.shape, [x0,y0]=grid.origin;
    const bits=atob(grid.walk.data);
    const pixels=new Uint8Array(w*h);
    for(let i=0;i<pixels.length;i++)pixels[i]=bits.charCodeAt(i>>3)&(1<<(i&7))?255:0;
    const tex=new T.DataTexture(pixels,w,h,T.RedFormat);
    tex.needsUpdate=true;
    const area=new T.Mesh(new T.PlaneGeometry(w*.05,h*.05),new T.ShaderMaterial({
      uniforms:{mask:{value:tex}},transparent:true,depthWrite:false,
      vertexShader:'varying vec2 v; void main(){v=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}',
      fragmentShader:`uniform sampler2D mask; varying vec2 v;
        void main(){if(texture2D(mask,v).r<.5)discard;gl_FragColor=vec4(.02,.94,.71,.34);}`
    }));
    area.rotation.x=-Math.PI/2;
    area.position.copy(point(x0+(w-1)*.025,y0+(h-1)*.025,grid.base+.045));
    root.add(area);
    function add(geometry,color){
      const m=new T.Mesh(geometry,new T.MeshBasicMaterial({color,depthTest:false,transparent:true}));
      m.renderOrder=3;root.add(m);return m;
    }
    const pts=path.line.map(([a,b])=>point(a,b,grid.base+.12));
    if(pts.length>1){
      const curve=new T.CurvePath();
      for(let i=1;i<pts.length;i++)curve.add(new T.LineCurve3(pts[i-1],pts[i]));
      add(new T.TubeGeometry(curve,Math.max(40,Math.ceil(path.distance*20)),.085,6,false),0x074a53);
    }
    for(const [loc,color] of [[pts[0],0x00fbd2],[pts.at(-1),0xff922c]]){
      const pin=add(new T.SphereGeometry(.33,16,10),color);
      pin.position.copy(loc);pin.renderOrder=5;
      const ring=add(new T.TorusGeometry(.51,.058,6,24),0x10242f);
      ring.position.copy(loc);ring.rotation.x=Math.PI/2;
    }
    return path;
  }
  return {clear,draw};
}

// Keep only the current floor's raster when visitors cycle through all buildings.
let lastGrid=null;
export function radar(canvas,nav,pose){
  const ctx=canvas.getContext('2d'),room=nav.rooms[pose.key];
  const indoor=!!room,scale=360/(indoor?19:78);
  const [x,y]=[pose.x,pose.y];
  ctx.fillStyle='#081e29';ctx.fillRect(0,0,360,360);
  if(indoor){
    const grid=pose.level===1?room:nav.floors[pose.key+'_'+pose.level];
    if(grid!==lastGrid){
      if(lastGrid?.tile){lastGrid.tile.width=0;lastGrid.tile.height=0;delete lastGrid.tile}
      lastGrid=grid;
    }
    if(!grid.tile){
      const [h,w]=grid.walk.shape,raw=atob(grid.walk.data);
      const tile=document.createElement('canvas');tile.width=w;tile.height=h;
      const pc=tile.getContext('2d'),image=pc.createImageData(w,h);
      for(let i=0;i<w*h;i++)if(raw.charCodeAt(i>>3)&(1<<(i&7))){
        image.data.set([42,101,111,255],4*((h-1-Math.floor(i/w))*w+i%w));
      }
      pc.putImageData(image,0,0);grid.tile=tile;
    }
    const [u,v]=grid.origin,s=.05*scale;
    ctx.drawImage(grid.tile,180+(u-x)*scale-s/2,180+(y-v)*scale-(grid.tile.height-.5)*s,
      grid.tile.width*s,grid.tile.height*s);
    if(pose.level===1){
      ctx.fillStyle='#ffb56f';ctx.beginPath();
      ctx.arc(180+(room.pad[0]-x)*scale,180+(y-room.pad[1])*scale,9,0,Math.PI*2);ctx.fill();
    }
  }else{
    for(const b of Object.values(nav.rooms)){
      ctx.fillStyle='#275563';ctx.strokeStyle='#6c939d';ctx.lineWidth=2;
      ctx.beginPath();
      for(const [u,v] of b.ring)ctx.lineTo(180+(u-x)*scale,180+(y-v)*scale);
      ctx.closePath();ctx.fill();ctx.stroke();
      ctx.fillStyle='#ffbc72';
      ctx.fillRect(175+(b.door.center[0]-x)*scale,175+(y-b.door.center[1])*scale,10,10);
    }
  }
  ctx.save();ctx.translate(180,180);ctx.rotate(-pose.yaw);
  const grad=ctx.createRadialGradient(0,0,10,0,0,170);
  grad.addColorStop(0,'#70f9d875');grad.addColorStop(1,'#70f9d800');
  ctx.fillStyle=grad;ctx.beginPath();ctx.moveTo(0,0);ctx.arc(0,0,172,-.61,.61);ctx.fill();
  ctx.fillStyle='#8cffec';ctx.strokeStyle='#092331';ctx.lineWidth=4;
  ctx.beginPath();ctx.moveTo(23,0);ctx.lineTo(-15,16);ctx.lineTo(-9,0);ctx.lineTo(-15,-16);ctx.closePath();ctx.fill();ctx.stroke();
  ctx.restore();
}
