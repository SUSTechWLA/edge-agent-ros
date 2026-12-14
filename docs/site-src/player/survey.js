import route from '../../evidence/sdd122/route.json';
export {route};

export function localGrid(site){
  const station=route.stations.find(v=>v.id===site);
  const [x,y]=station.xy;
  return {origin:[-10*route.res,-10*route.res],res:route.res,
    grid:route.grid.slice(y-10,y+10).map(line=>line.slice(x-10,x+13))};
}

const tile = document.createElement('canvas');
tile.width=route.grid[0].length*10;
tile.height=route.grid.length*10;
const g=tile.getContext('2d');
g.fillStyle='#08171e';
g.fillRect(0,0,tile.width,tile.height);
route.grid.forEach((row,j)=>[...row].forEach((v,i)=>{
  const x=10*i, y=tile.height-10*(j+1);
  g.fillStyle=v==='#'?'#527382':v==='.'?'#153641':'#0a1b24';
  g.fillRect(x,y,9,9);
  if(v==='#'){g.fillStyle='#71959c';g.fillRect(x,y,9,2)}
  if(v==='?'){g.fillStyle='#18303a';g.fillRect(x+4,y+4,1,1)}
}));
const mint='#6af3d6', amber='#ffad73';

export function drawField(canvas,chapter,t) {
  const {path,original,blocked,stations,visits,stop_index:stop}=route;
  const w=canvas.clientWidth,h=canvas.clientHeight,d=Math.min(2,window.devicePixelRatio||1);
  if(!w||!h)return;
  if(canvas.width!==Math.round(w*d)||canvas.height!==Math.round(h*d)){
    canvas.width=Math.round(w*d);canvas.height=Math.round(h*d);
  }
  const c=canvas.getContext('2d');
  const scale=Math.min(h/59,w/52);
  const xy=([x,y])=>[w/2+(x-60)*scale,h/2+(37-y)*scale];
  c.setTransform(d,0,0,d,0,0);
  c.imageSmoothingEnabled=false;
  c.drawImage(tile,...xy([-.5,route.grid.length-.5]),tile.width*scale/10,tile.height*scale/10);
  const shade=c.createRadialGradient(w/2,h/2,scale*8,w/2,h/2,Math.max(w,h)*.57);
  shade.addColorStop(0,'rgba(4,15,20,0)');shade.addColorStop(1,'rgba(4,15,20,.79)');
  c.fillStyle=shade;c.fillRect(0,0,w,h);
  c.lineCap='round';c.lineJoin='round';
  function dot(p,r,color){
    c.fillStyle=color;c.beginPath();c.arc(...xy(p),r,0,Math.PI*2);c.fill();
  }
  function line(points,color,width,dash=[]){
    c.beginPath();points.forEach(p=>c.lineTo(...xy(p)));
    c.setLineDash(dash);c.strokeStyle=color;c.lineWidth=width;c.stroke();c.setLineDash([]);
  }
  const base=chapter<2?original:path;
  const progress=chapter===0?0:chapter===1?Math.floor(t*stop):
    chapter===2?stop+Math.round((visits[0]-stop)*t):chapter===8?visits[0]+Math.round((path.length-1-visits[0])*t):base.length-1;
  const current=base[progress];
  const here=chapter<2?3:chapter===2?0:visits.findIndex(v=>v>=progress);
  if(chapter>=2){
    line(original,amber,2,[3,5]);
    for(const p of blocked){
      const [x,y]=xy(p);
      dot(p,13,'#fd925548');dot(p,7,'#ff995c');
      c.strokeStyle='#52240d';c.lineWidth=2;c.beginPath();c.moveTo(x-3,y-3);c.lineTo(x+3,y+3);
      c.moveTo(x+3,y-3);c.lineTo(x-3,y+3);c.stroke();
    }
  }
  line(base,'#09191c',5);line(base,'#78c5c8',2,[4,5]);
  line(base.slice(0,progress+1),mint,3);
  // Scans are projected from the static occupancy cells at fixed stations only.
  const focus=stations[here].xy;
  const rays=route.scans[here];
  rays.forEach(([m,kind],i)=>{
    const a=i*2*Math.PI/rays.length;
    const p=[focus[0]+m/route.res*Math.cos(a),focus[1]+m/route.res*Math.sin(a)];
    line([focus,p],i/rays.length<=t?'#4cf4ce38':'#4cf4ce12',1);
    if(kind==='#')dot(p,1.6,'#a6fff5');
  });
  stations.forEach((s,i)=>{
    const [x,y]=xy(s.xy),right=i===3,a=right?x+14:x-14;
    const label='0'+(i+1)+'   '+s.name;
    c.font='bold '+(w<480?12:14)+'px system-ui';
    const size=c.measureText(label).width+18;
    const left=right?a:a-size;
    c.fillStyle=i===here?'#153f40':'#0a1e27';
    c.strokeStyle=i===here?mint:'#41616b';c.lineWidth=1;
    c.beginPath();c.roundRect(left,y-15,size,30,5);c.fill();c.stroke();
    c.fillStyle=i===here?mint:'#e6ffff';c.textBaseline='middle';c.fillText(label,left+9,y);
    dot(s.xy,7,'#04131c');dot(s.xy,4,mint);
  });
  dot(current,15,'#58ffcf2b');dot(current,9,mint);dot(current,6,'#05222d');dot(current,3,'#fff');
  c.fillStyle='#c5d9de';c.font='11px monospace';c.fillText('2 m',17,h-31);c.fillRect(17,h-19,5*scale,2);
  return {here,progress};
}
