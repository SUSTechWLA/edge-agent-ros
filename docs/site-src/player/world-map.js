// SDD-123. Only the occupancy texture is shared with the offline route experiment.
// All moving marks come from the continuous run's measured positions.
import {tile,route} from './survey.js';

const teal='#62ebce',orange='#ffae71';
function context(canvas){
  const w=canvas.clientWidth,h=canvas.clientHeight,d=Math.min(2,window.devicePixelRatio||1);
  if(!w||!h)return;
  if(canvas.width!==Math.round(w*d)||canvas.height!==Math.round(h*d)){
    canvas.width=Math.round(w*d);canvas.height=Math.round(h*d);
  }
  const c=canvas.getContext('2d');
  c.setTransform(d,0,0,d,0,0);
  c.clearRect(0,0,w,h);
  return {c,w,h};
}

export function paintPath(canvas,{samples,stations,blocked,legs},cursor,follow,scan,detoured){
  const surface=context(canvas);
  if(!surface)return;
  const {c,w,h}=surface;
  const point=samples[cursor];
  const center=follow?point:[60,37];
  const size=follow?Math.min(w,h)/18:Math.min(h/52,w/45);
  const xy=([x,y])=>[w/2+(x-center[0])*size,h/2+(center[1]-y)*size];
  c.imageSmoothingEnabled=false;
  c.drawImage(tile,...xy([-.5,route.grid.length-.5]),tile.width*size/10,tile.height*size/10);
  const mask=c.createRadialGradient(w/2,h/2,0,w/2,h/2,Math.max(w,h)*.65);
  mask.addColorStop(0,'#04151e10');mask.addColorStop(1,'#04151ec9');
  c.fillStyle=mask;c.fillRect(0,0,w,h);
  function trail(start,end,color,thickness,dash=[]){
    c.lineWidth=thickness;c.strokeStyle=color;c.lineJoin='round';
    c.setLineDash(dash);c.beginPath();
    for(let i=start;i<=end;i++)c.lineTo(...xy(samples[i]));
    c.stroke();c.setLineDash([]);
  }
  function pointAt(p,r,color){
    c.beginPath();c.arc(...xy(p),r,0,Math.PI*2);
    c.fillStyle=color;c.fill();
  }
  trail(cursor,samples.length-1,'#a1cad0',2,[3,4]);
  trail(0,cursor,'#051c21',5);
  trail(0,cursor,teal,2.5);
  if(scan){
    const [sx,sy]=xy(scan.xy);
    for(const [i,r] of scan.rays.entries()){
      if(r===null)continue;
      const a=Math.PI*2*i/scan.rays.length;
      const hit=[scan.xy[0]+Math.cos(a)*r/route.res,scan.xy[1]+Math.sin(a)*r/route.res];
      c.lineWidth=.9;c.strokeStyle='#6eeed45c';c.beginPath();c.moveTo(sx,sy);
      c.lineTo(...xy(hit));c.stroke();
      pointAt(hit,follow?2:1.2,'#91fff7d1');
    }
  }
  if(detoured)drawClosure();
  function drawClosure(){
    c.beginPath();c.setLineDash([4,4]);
    for(const p of legs[0].initial.slice(legs[0].replan_at))c.lineTo(...xy(p));
    c.strokeStyle='#ea9868d6';c.lineWidth=1.5;c.stroke();c.setLineDash([]);
    const [bx,by]=xy(blocked);
    pointAt(blocked,10,'#ff945232');
    pointAt(blocked,5,orange);
    c.strokeStyle='#391d15';c.lineWidth=1.5;
    c.beginPath();c.moveTo(bx-2,by-2);c.lineTo(bx+2,by+2);
    c.moveTo(bx-2,by+2);c.lineTo(bx+2,by-2);c.stroke();
  }
  c.font='600 12px system-ui';c.textBaseline='middle';
  for(const {name,xy:p} of stations){
    const [x,y]=xy(p);
    if(x<0||x>w||y<0||y>h)continue;
    const width=c.measureText(name).width+16;
    const left=x<.54*w||x+width+15>w?x-width-13:x+13;
    c.fillStyle='#04181eee';
    c.beginPath();c.roundRect(left,y-11,width,22,5);c.fill();
    c.fillStyle='#deecf3';c.fillText(name,left+8,y);
    pointAt(p,5,'#092026');pointAt(p,3,'#e4e9ee');
  }
  pointAt(point,15,'#63ffe534');pointAt(point,9,teal);
  pointAt(point,6,'#05232b');pointAt(point,3,'#fff');
  c.fillStyle='#deecf3';c.font='11px monospace';
  c.fillText('2 m',14,h-24);c.fillRect(14,h-14,2*size/route.res,2);
}

// Scale each signal independently. The native input above this plot is the only seek target.
export function paintSignals(canvas,{samples,events,duration}){
  const surface=context(canvas);
  if(!surface)return;
  const {c,w,h}=surface;
  for(const [key,color] of [[2,teal],[3,orange]]){
    const values=samples.map(row=>row[key]);
    const lo=Math.min(0,...values),hi=Math.max(0,...values);
    if(lo===hi)continue;
    c.beginPath();
    values.forEach((v,i)=>c.lineTo(w*i/(values.length-1),h-3-(h-7)*(v-lo)/(hi-lo)));
    c.lineWidth=1.4;c.strokeStyle=color;c.stroke();
    c.lineTo(w,h);c.lineTo(0,h);c.closePath();c.fillStyle=color+'1b';c.fill();
  }
  for(const event of events){
    c.fillStyle=['blocked','failed'].includes(event.status)?orange:'#b9d5de42';
    c.fillRect(event.t*w/duration,0,1,h);
  }
}
