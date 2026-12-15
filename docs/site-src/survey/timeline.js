// SDD-142. "m" is distance along the measured path, not elapsed wall time.
export const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
export function past(array,value){
  let a=0,b=array.length;
  while(a+1<b){
    const i=(a+b)>>>1;
    if(array[i]<=value)a=i;
    else b=i;
  }
  return a;
}
export function timeline(meta,raw){
  const data=new DataView(raw.buffer,raw.byteOffset,raw.byteLength);
  const {count,observations,totalM}=meta;
  const d=new Float64Array(count),scan=new Float64Array(observations);
  const names=new Map(),phases=['开始扫描','探索前沿','补扫空白','返回起点'];
  const jump={start:0,finish:totalM};
  const line=new Float32Array(count*3);
  for(let i=0;i<count;i++){
    const p=i*32,r=data.getUint8(p+22),mode=data.getUint8(p+23);
    d[i]=data.getFloat64(p,true);
    line[3*i]=data.getFloat32(p+8,true);
    line[3*i+1]=data.getFloat32(p+16,true)+.08;
    line[3*i+2]=-data.getFloat32(p+12,true);
    if(r&&!names.has(r))names.set(r,d[i]);
    if(r)jump.indoor??=d[i];
    if(mode===2)jump.near??=d[i];
    if(mode===3)jump.return??=d[i];
  }
  const scans=32*count;
  for(let i=0;i<observations;i++)scan[i]=data.getFloat64(scans+i*28,true);
  const global=i=>i<0?0:data.getUint32(scans+i*28+20,true);
  const local=i=>i<0?0:data.getUint32(scans+i*28+24,true);
  const free=j=>data.getUint32(j*32+24,true);
  const state=m=>{
    m=clamp(m,0,totalM);
    const j=past(d,m),i=past(scan,m);
    const k=Math.min(count-1,j+1),u=j===k?0:(m-d[j])/(d[k]-d[j]);
    const coord=n=>line[3*j+n]*(1-u)+line[3*k+n]*u;
    const p=scans+i*28;
    const phase=data.getUint8(32*j+23);
    return {j,i,m,scanM:scan[i],room:data.getUint8(32*j+22),phase,
      action:m===totalM?'完成返航':phases[phase],free:free(j),near:data.getUint32(32*j+28,true),
      x:coord(0),z:coord(2),y:coord(1),
      yaw:data.getInt16(32*(u?k:j)+20,true)*.0001,
      lx:data.getFloat32(p+8,true),lz:-data.getFloat32(p+12,true),ly:data.getFloat32(p+16,true)+meta.sensorHeight,
      global:global(i),first:global(i-1),local:local(i),start:local(i-1)};
  };
  return {state,d,scan,line,jump,names,free,global,local,meta};
}
export function chart(el,t){
  let old='',bars=[],ctx,w,h;
  return (m)=>{
    const ratio=Math.min(window.devicePixelRatio,2);
    const size=[el.clientWidth,el.clientHeight,ratio].join('/');
    if(size!==old){
      old=size;w=el.clientWidth;h=el.clientHeight;
      el.width=Math.round(w*ratio);el.height=Math.round(h*ratio);
      ctx=el.getContext('2d');
      ctx.setTransform(ratio,0,0,ratio,0,0);
      bars=[];let prev=0;
      for(let i=0;i<w;i+=4){
        const next=t.free(past(t.d,t.meta.totalM*(i+4)/w));
        bars.push(Math.sqrt(next-prev));prev=next;
      }
      const peak=Math.max(1,...bars);
      bars=bars.map(n=>Math.max(2,n*(h-3)/peak));
    }
    ctx.clearRect(0,0,w,h);
    const cursor=m/t.meta.totalM*w;
    ctx.fillStyle='#112e35';ctx.fillRect(0,0,cursor,h);
    for(let i=0;i<bars.length;i++){
      ctx.fillStyle=i*4<=cursor?'#64f3d3':'#2e5964';
      ctx.fillRect(4*i,h-bars[i],2.75,bars[i]);
    }
    ctx.fillStyle='#ffa75c';
    for(const v of t.names.values())ctx.fillRect(v/t.meta.totalM*w,0,1,4);
  };
}
