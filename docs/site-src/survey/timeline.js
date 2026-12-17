// SDD-143. A strictly increasing sensor clock also represents time stopped at the dock.
export const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
export const STRIDE=64;
export const labels=['survey.semantic.none','survey.semantic.open','survey.semantic.corridor','survey.semantic.narrow','survey.semantic.crossing','survey.semantic.dock'];
export const hues=[0x9bb5c2,0x5df6d2,0x65c1ff,0xfd947b,0xdfadff,0xffcb65];
export const phases=['survey.phase.start','survey.phase.explore','survey.phase.near','survey.phase.return','survey.phase.dock','survey.phase.charge','survey.phase.resume'];
export function past(array,value){
  let a=0,b=array.length;
  while(a+1<b){
    const i=(a+b)>>>1;
    if(array[i]<=value)a=i;
    else b=i;
  }
  return a;
}
export function clock(seconds){
  const n=Math.floor(seconds);
  return [Math.floor(n/3600),Math.floor(n/60)%60,n%60].map(x=>String(x).padStart(2,'0')).join(':');
}
export function timeline(meta,raw){
  const data=new DataView(raw.buffer,raw.byteOffset,raw.byteLength);
  const {count,duration}=meta;
  const d=new Float64Array(count),scan=new Float64Array(count),soc=new Float32Array(count);
  const tiles=new Map(),updates=[];
  const names=new Map(),cycles=[],jump={start:0,finish:duration};
  const line=new Float32Array(count*3),semantic=new Uint8Array(count);
  const phase=i=>data.getUint8(STRIDE*i+31);
  for(let i=0;i<count;i++){
    const p=i*STRIDE,r=data.getUint8(p+30),mode=phase(i);
    scan[i]=data.getFloat64(p,true);d[i]=data.getFloat64(p+8,true);
    line[3*i]=data.getFloat32(p+16,true);
    line[3*i+1]=data.getFloat32(p+24,true)+.08;
    line[3*i+2]=-data.getFloat32(p+20,true);
    semantic[i]=data.getUint8(p+44);
    soc[i]=data.getUint16(p+46,true)/100;
    const rev=data.getUint32(p+40,true);
    if(rev>updates.length){
      const x=Math.round(line[3*i]),y=Math.round(-line[3*i+2]);
      const id=x+8192*y;
      if(!tiles.has(id))tiles.set(id,{slot:tiles.size,x,y,z:line[3*i+1],label:0});
      const tile=tiles.get(id);
      updates.push({slot:tile.slot,prior:tile.label,label:semantic[i]});
      tile.label=semantic[i];
    }
    if(r&&!names.has(r))names.set(r,i);
    if(r)jump.indoor??=scan[i];
    if(mode===2)jump.near??=scan[i];
    if(mode===3)jump.return??=scan[i];
    if(mode===4)jump.dock??=scan[i];
    if(mode===5)jump.charge??=scan[i];
    if(mode===6)jump.resume??=scan[i];
    if(i&&mode===5&&phase(i-1)!==5)cycles.push({start:i});
    if(mode===6&&cycles.length)cycles[cycles.length-1].resume??=i;
  }
  if(tiles.size!==meta.tiles||updates.length!==meta.revision)throw Error(window.EdgeI18N.t('survey.err.semantic'));
  const global=i=>i<0?0:data.getUint32(STRIDE*i+52,true);
  const local=i=>i<0?0:data.getUint32(STRIDE*i+56,true);
  const free=i=>data.getUint32(i*STRIDE+32,true);
  const recharges=cycles.map(c=>c.start);
  const state=elapsed=>{
    elapsed=clamp(elapsed,0,duration);
    const i=past(scan,elapsed),k=Math.min(count-1,i+1);
    const u=i===k?0:(elapsed-scan[i])/(scan[k]-scan[i]);
    const coord=n=>line[3*i+n]*(1-u)+line[3*k+n]*u;
    const p=STRIDE*i,mode=phase(i);
    return {i,j:i,elapsed,m:d[i]+u*(d[k]-d[i]),room:data.getUint8(p+30),phase:mode,
      action:i===count-1?'survey.action.finish':phases[mode],free:free(i),near:data.getUint32(p+36,true),
      soc:soc[i],semantic:semantic[i],rev:data.getUint32(p+40,true),err:data.getFloat32(p+48,true),
      charges:recharges.length&&i>=recharges[0]?past(recharges,i)+1:0,
      x:coord(0),z:coord(2),y:coord(1),yaw:data.getInt16(p+28,true)*.0001,
      lx:line[3*i],lz:line[3*i+2],ly:line[3*i+1]-.08+meta.sensorHeight,
      global:global(i),first:global(i-1),local:local(i),start:local(i-1)};
  };
  return {state,d,scan,soc,semantic,cycles,line,jump,names,free,global,local,tiles,updates,meta};
}
export function chart(el,t){
  let old='',base,ctx,w,h;
  return elapsed=>{
    const ratio=Math.min(window.devicePixelRatio,2);
    const size=[el.clientWidth,el.clientHeight,ratio].join('/');
    if(size!==old){
      old=size;w=el.clientWidth;h=el.clientHeight;
      el.width=Math.round(w*ratio);el.height=Math.round(h*ratio);
      ctx=el.getContext('2d');
      ctx.setTransform(ratio,0,0,ratio,0,0);
      base=document.createElement('canvas');base.width=el.width;base.height=el.height;
      const graph=base.getContext('2d');
      graph.setTransform(ratio,0,0,ratio,0,0);
      graph.strokeStyle='#1d414b';graph.lineWidth=1;
      for(const level of [.25,.5,.75]){
        graph.beginPath();graph.moveTo(0,h*level);graph.lineTo(w,h*level);graph.stroke();
      }
      const x=i=>t.scan[i]/t.meta.duration*w;
      graph.fillStyle='#ffc4782a';
      for(const c of t.cycles)graph.fillRect(x(c.start),0,Math.max(1,x(c.resume)-x(c.start)),h);
      const draw=(fn,color)=>{
        graph.beginPath();
        for(let i=0;i<t.scan.length;i++)graph.lineTo(x(i),h-2-fn(i)*(h-4));
        graph.strokeStyle=color;graph.lineWidth=1.6;graph.stroke();
      };
      draw(i=>t.soc[i]/100,'#ffc478');
      draw(i=>t.free(i)/t.meta.field.reachable,'#62f5db');
    }
    ctx.clearRect(0,0,w,h);
    const cursor=elapsed/t.meta.duration*w;
    ctx.fillStyle='#112e35';ctx.fillRect(0,0,cursor,h);
    ctx.drawImage(base,0,0,w,h);
    ctx.fillStyle='#05161d73';ctx.fillRect(cursor,0,w-cursor,h);
  };
}
