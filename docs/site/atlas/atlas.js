// SDD-141. Only centre-space observations and derived paths. No ROS client or motion controls.
'use strict';
const packages={"indoor":{"size":10764268,"sha256":"fd74aba8d40bc4720c4b6a0fae0e3b46610b8e756fa612aee2ec49f6a92efdf4"},"outdoor":{"size":2732622,"sha256":"1d36fc284c8813dcaaaff8bb7b4070b06cd7eb07784088138598993ecda756d8"}};
const sites={"NW":4,"NM":5,"W1":2,"W2":2,"MW":3,"MW2":2,"NC":2,"NE4":2,"NE3":3,"NE2":4,"NE1":5,"E1":5,"E2":5,"E3":5,"WS":2,"WT":6,"G1":2,"G2":2,"G3":2,"G4":2,"G5":2,"G6":2,"G7":1,"G8":1,"SW":2,"East":3,"N1":5,"N2":3,"N3":4,"N4":5,"E4":13,"E5":3,"Hall":2,"Annex":1};
const $=id=>document.getElementById(id);
const i18n=window.EdgeI18N;
const tr=(key,vars,fallback)=>i18n.t(key,vars,fallback);
const put=(el,key,vars)=>i18n.put(el,key,vars);
const zone=$('zone'),slider=$('time'),globalCanvas=$('global'),local=$('scan');
const rgb=['#08202b','#245367','#88b1bb','#63efc9','#ffaf70','#b6aaee'];
const decoder=new TextDecoder('utf-8',{fatal:true}),cache=new Map();
const siteName=code=>tr('atlas.site.'+code.toLowerCase(),null,code);
const zoneChoices=[],zoneGroups=[];
const outdoorOption=new Option('','outdoor');
zone.add(outdoorOption);
for(const [building,count] of Object.entries(sites).sort(([a],[b])=>a.localeCompare(b,'en',{numeric:true}))){
  const group=document.createElement('optgroup');
  zoneGroups.push({node:group,code:building});
  for(let i=1;i<=count;i++){
    const option=new Option('',building+'_'+i);
    zoneChoices.push({node:option,code:building,level:i});
    group.append(option);
  }
  zone.append(group);
}
function labelZones(){
  outdoorOption.textContent=tr('atlas.zone.outdoor');
  for(const {node,code} of zoneGroups)node.label=code+' · '+siteName(code);
  for(const {node,code,level} of zoneChoices)node.textContent=tr('atlas.zone.floor',{code,name:siteName(code),n:level});
}
labelZones();
let loaded=0,live=false,version=0,item,mode='survey',latest=0,raf=0;
const validKey=k=>Array.from(zone.options).some(o=>o.value===k);
function pause(){
  live=false;put($('play'),'atlas.play');
  if(raf)cancelAnimationFrame(raf);
  raf=0;
}
function phase(next){
  if(!loaded)return;
  pause();mode=next;
  const speeds=mode==='survey'?[3,15,90,400]:mode==='roam'?[.5,2,5,15]:[.25,.5,1];
  $('speed').replaceChildren(...speeds.map(v=>{
    const option=new Option();
    option.value=String(v);
    put(option,'atlas.speed.unit',{n:String(v)});
    return option;
  }));
  $('speed').selectedIndex=1;
  for(const k of ['survey','roam','obstacle'])$(k).setAttribute('aria-pressed',String(k===next));
  slider.max=mode==='survey'?item.history.length-1:mode==='roam'?item.paths.length-1:2;
  slider.value=0;
  put($('home'),mode==='obstacle'?'atlas.restore':'atlas.home');
  paint();
}
async function exactBytes(stream,size){
  if(!Number.isInteger(size)||size<1||size>36*1024*1024)throw Error('invalid size');
  const bytes=new Uint8Array(size);
  const reader=stream.getReader();
  let used=0;
  try{
    for(;;){
      const {done,value}=await reader.read();
      if(done)break;
      if(used+value.length>size)throw Error('stream limit');
      bytes.set(value,used);used+=value.length;
    }
  }finally{if(used!==size)await reader.cancel();reader.releaseLock()}
  if(used!==size)throw Error('incomplete data');
  return bytes;
}
async function download(name){
  const spec=packages[name];
  const response=await fetch('./'+name+'.bin',{redirect:'error',credentials:'omit'});
  if(!response.ok||!response.body)throw Error('offline');
  const bytes=await exactBytes(response.body,spec.size);
  const digest=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
  if(hex!==spec.sha256)throw Error('unexpected edition');
  const end=4+new DataView(bytes.buffer).getUint32(0,true);
  const table=JSON.parse(decoder.decode(bytes.subarray(4,end)));
  if(table.schema!=='edge.atlas.web.v1')throw Error('unknown schema');
  return {rows:table.rows,data:bytes.subarray(end)};
}
function get(name){
  if(!cache.has(name))cache.set(name,download(name).catch(error=>{cache.delete(name);throw error}));
  return cache.get(name);
}
async function inflate(bytes,[start,size,total]){
  const stream=new Blob([bytes.subarray(start,start+size)]).stream().pipeThrough(new DecompressionStream('gzip'));
  return exactBytes(stream,total);
}
async function select(){
  pause();loaded=0;item=null;
  const token=++version,key=zone.value;
  const [building,floor]=key.split('_');
  $('venue').href='../explore/index.html#'+(key==='outdoor'?'all':building+'-'+floor+'-slice');
  $('replay').hidden=$('failure').hidden=true;
  $('loading').hidden=false;
  put($('loading'),'atlas.loading.read',{zone:zone.selectedOptions[0].text});
  for(const k of ['survey','roam','obstacle'])$(k).disabled=true;
  try{
    if(!window.DecompressionStream||!window.crypto?.subtle)throw Error('unsupported');
    const {rows,data}=await get(key==='outdoor'?'outdoor':'indoor');
    if(token!==version)return;
    const selected=rows[key];
    const [map,events]=await Promise.all([inflate(data,selected.first),inflate(data,selected.events)]);
    if(token!==version)return;
    item={...selected,...JSON.parse(decoder.decode(events)),times:new Uint16Array(map.buffer)};
    $('loading').hidden=true;
    $('replay').hidden=false;
    for(const k of ['survey','roam','obstacle'])$(k).disabled=false;
    loaded=token;
    phase('survey');
  }catch(error){
    if(token!==version)return;
    loaded=0;item=null;
    $('loading').hidden=$('replay').hidden=true;
    $('failure').hidden=false;
    put($('reason'),error.message==='unsupported'?'atlas.error.unsupported':'atlas.error.package');
  }
}
function stats(rows){
  $('stats').replaceChildren(...rows.map(([labelKey,valueKey,value])=>{
    const row=document.createElement('div'),name=document.createElement('span'),valueEl=document.createElement('strong');
    row.className='stat';put(name,labelKey);
    if(valueKey)put(valueEl,valueKey);else valueEl.textContent=value;
    row.append(name,valueEl);return row;
  }));
}
function plot(ctx,points,project,color,width){
  ctx.strokeStyle=color;ctx.lineWidth=width;ctx.lineJoin='round';
  ctx.beginPath();for(const p of points)ctx.lineTo(...project(p));ctx.stroke();
}
function dot(ctx,p,color,r){ctx.beginPath();ctx.arc(...p,r,0,2*Math.PI);ctx.fillStyle=color;ctx.fill()}
function background(ctx,inverse,sweep){
  const {width:w,height:h}=ctx.canvas;
  const image=ctx.createImageData(w,h),dest=new Uint32Array(image.data.buffer);
  const [left,top]=inverse(0,0),[right,bottom]=inverse(w,h);
  for(let y=0;y<h;y++){
    const b=Math.round(top+(bottom-top)*y/h);
    if(b<0||b>=item.h)continue;
    for(let x=0;x<w;x++){
      const a=Math.round(left+(right-left)*x/w);
      if(a<0||a>=item.w)continue;
      const v=item.times[b*item.w+a];
      if(v&&v<2*sweep+2)dest[y*w+x]=(v&1)?0xffbdb88b:0xff604a22;
    }
  }
  ctx.putImageData(image,0,0);
}
function paint(){
  if(!loaded)return;
  const {w,h,step,history,metrics:m,paths,obstacle}=item;
  const k=Number(slider.value),survey=mode==='survey',route=mode==='roam';
  const [pos,,,returning,seen]=history[survey?k:history.length-1];
  const sweep=survey?k+1:history.length;
  const coord=i=>[i%w,Math.floor(i/w)];
  const scalePoint=p=>p.map(x=>x/step);
  const end=survey?coord(pos):route?paths[k][0].at(-1):scalePoint(obstacle.block_m);
  let preview=160,center=end;
  if(!survey){
    const detail=route?paths[k][0]:[...paths[0][0],...obstacle.alternative.map(scalePoint),...item.wall];
    const bounds=[0,1].map(i=>detail.map(p=>p[i])).map(a=>[Math.min(...a),Math.max(...a)]);
    center=bounds.map(([a,b])=>(a+b)/2);
    preview=6+Math.max(...bounds.map(([a,b])=>(b-a)/2));
  }
  const ratio=Math.min(1.5,window.devicePixelRatio||1);
  globalCanvas.width=Math.round(globalCanvas.clientWidth*ratio);
  globalCanvas.height=Math.round(globalCanvas.clientHeight*ratio);
  const X=globalCanvas.width,Y=globalCanvas.height;
  const ctx=globalCanvas.getContext('2d'),c=local.getContext('2d');
  const factor=Math.min((X-28)/w,(Y-96)/h);
  const overview=([x,y])=>[X/2+(x-w/2)*factor,Y/2+(h/2-y)*factor];
  const margin=220/preview;
  const close=([x,y])=>[230+(x-center[0])*margin,230+(center[1]-y)*margin];
  background(ctx,(x,y)=>[(x-X/2)/factor+w/2,(Y/2-y)/factor+h/2],sweep);
  background(c,(x,y)=>[(x-230)/margin+center[0],(230-y)/margin+center[1]],sweep);
  const label=zone.selectedOptions[0].text;
  put($('scope'),survey?'atlas.scope.survey':'atlas.scope.route',{zone:label});
  put($('counter'),survey?'atlas.counter.survey':route?'atlas.counter.roam':'atlas.counter.obstacle',{n:k+1,total:Number(slider.max)+1});
  put($('measure'),'atlas.measure',{cm:Math.round(step*100)});
  if(survey){
    const remaining=m.cells-seen;
    const path=[];
    for(let i=0;i<=k;i++)path.push(...history[i][1]);
    plot(ctx,path,v=>overview(coord(v)),rgb[5],1.1);
    plot(c,path.slice(-150),v=>close(coord(v)),rgb[5],2);
    let contacts=0;
    for(const [j,offset] of item.sparse[k].entries()){
      if(offset===null){
        const angle=(12*j+.25)*Math.PI/720;
        plot(c,[[230,230],[230+220*Math.cos(angle),230-220*Math.sin(angle)]],p=>p,'#65b9cf44',1);
        continue;
      }
      contacts++;
      const p=close(coord(pos+offset));
      plot(c,[[230,230],p],p=>p,'#58f3ca55',1);dot(c,p,rgb[3],2.8);
    }
    put($('legend'),'atlas.legend.survey');
    put($('snap'),'atlas.snap.survey',{range:160*step,hits:contacts});
    put($('phase'),returning?'atlas.phase.return':k?'atlas.phase.explore':'atlas.phase.first');
    stats([['atlas.stat.coverage',null,(seen/m.cells*100).toFixed(2)+'%'],['atlas.stat.observed',null,seen.toLocaleString()],
      ['atlas.stat.uncovered',null,remaining.toLocaleString()],['atlas.stat.travel',null,(history[k][2]*step).toFixed(1)+' m']]);
    put($('detail'),'atlas.detail.survey');
  }else{
    const stages=['atlas.stage.detour','atlas.stage.cut','atlas.stage.restore'];
    put($('snap'),route?'atlas.snap.roam':'atlas.snap.obstacle');
    if(route)put($('phase'),k<paths.length/2?'atlas.phase.outbound':'atlas.phase.inbound');
    else put($('phase'),stages[k]);
    const last=route?k:0;
    for(let j=0;j<=last;j++){
      const [points,warm]=paths[j];
      const tone=route?(warm?rgb[4]:rgb[3]):rgb[5];
      plot(ctx,points,overview,tone,2.4);
      if(j===last)plot(c,points,close,tone,4);
    }
    if(route){
      put($('detail'),paths[k][1]?'atlas.detail.roam.reuse':'atlas.detail.roam.replan');
    }else{
      if(k===0){
        const alternative=obstacle.alternative.map(scalePoint);
        plot(c,alternative,close,rgb[3],3);
        plot(ctx,alternative,overview,rgb[3],1.6);
      }
      if(k===1){
        plot(c,item.wall,close,rgb[4],margin);
        plot(ctx,item.wall,overview,rgb[4],3);
      }
      put($('detail'),['atlas.detail.obstacle.0','atlas.detail.obstacle.1','atlas.detail.obstacle.2'][k]);
    }
    put($('legend'),route?'atlas.legend.roam':'atlas.legend.obstacle');
    stats([['atlas.stat.distance',null,m.roamM.toFixed(1)+' m'],['atlas.stat.reuse',null,m.reuse+' / '+m.segments],
      ['atlas.stat.detour',m.detours?'atlas.value.detour':'atlas.value.stay'],
      ['atlas.stat.cut',m.cutHolds?'atlas.value.refuse':'atlas.value.pending']]);
  }
  if(survey||route||k===0){
    const tone=survey||route?rgb[3]:rgb[4];
    for(const [g,z] of [[ctx,overview(end)],[c,close(end)]]){
      dot(g,z,'#071721',8);dot(g,z,tone,5);
    }
  }
}
for(const k of ['survey','roam','obstacle'])$(k).onclick=()=>phase(k);

zone.onchange=()=>{
  history.replaceState(null,'','#'+zone.value);
  select();
};
$('retry').onclick=select;
slider.oninput=()=>{pause();paint()};
$('home').onclick=()=>{
  if(!loaded)return;
  pause();const i=item.history.findIndex(row=>row[3]);
  slider.value=mode==='survey'?(i<0?slider.max:i):mode==='roam'?item.paths.length/2:2;paint();
};
function advance(now){
  if(!live)return;
  const speed=Number($('speed').value),n=Math.floor((now-latest)*speed/1000);
  if(n){
    slider.value=Number(slider.value)+n;
    latest+=n*1000/speed;
    paint();
  }
  if(slider.value===slider.max)pause();else raf=requestAnimationFrame(advance);
}
$('play').onclick=()=>{
  if(live)return pause();
  if(!loaded)return;
  if(slider.value===slider.max){slider.value=0;paint()}
  live=true;latest=performance.now();put($('play'),'atlas.pause');raf=requestAnimationFrame(advance);
};
window.onresize=paint;
document.onvisibilitychange=()=>{if(document.hidden)pause()};
document.addEventListener('edge:langchange',()=>{
  labelZones();
  if(!$('loading').hidden)put($('loading'),'atlas.loading.read',{zone:zone.selectedOptions[0].text});
  if(loaded)paint();
});

function restore(){
  const k=location.hash.slice(1);
  zone.value=validKey(k)?k:'NW_3';
  select();
}
window.addEventListener('hashchange',restore);
restore();
