// SDD-141. Only centre-space observations and derived paths. No ROS client or motion controls.
'use strict';
const packages={"indoor":{"size":10764268,"sha256":"fd74aba8d40bc4720c4b6a0fae0e3b46610b8e756fa612aee2ec49f6a92efdf4"},"outdoor":{"size":2732622,"sha256":"1d36fc284c8813dcaaaff8bb7b4070b06cd7eb07784088138598993ecda756d8"}};
const sites={"NW":["图书阅览室",4],"NM":["建筑设计室",5],"W1":["西楼会议服务台",2],"W2":["场务器材库",2],"MW":["康复训练中心",3],"MW2":["赛会媒体中心",2],"NC":["访客中心",2],"NE4":["花艺工作间",2],"NE3":["轻食烘焙坊",3],"NE2":["自习空间",4],"NE1":["艺术展馆",5],"E1":["东楼资料室",5],"E2":["包裹中转站",5],"E3":["机电工坊",5],"WS":["衣物服务处",2],"WT":["住宿前台",6],"G1":["西门咨询亭",2],"G2":["饮品吧",2],"G3":["寄存间",2],"G4":["票务服务处",2],"G5":["自行车服务站",2],"G6":["补水站",2],"G7":["志愿者服务亭",1],"G8":["失物招领处",1],"SW":["维修备件中心",2],"East":["音乐排练厅",3],"N1":["模型制作室",5],"N2":["天文科普厅",3],"N3":["纺织设计室",4],"N4":["会议接待区",5],"E4":["商务大厅",13],"E5":["摄影器材室",3],"Hall":["赛事荣誉厅",2],"Annex":["应急服务站",1]};
const $=id=>document.getElementById(id);
const zone=$('zone'),slider=$('time'),globalCanvas=$('global'),local=$('scan');
const rgb=['#08202b','#245367','#88b1bb','#63efc9','#ffaf70','#b6aaee'];
const decoder=new TextDecoder('utf-8',{fatal:true}),cache=new Map();
zone.add(new Option('全场 · 室外','outdoor'));
for(const [building,[label,count]] of Object.entries(sites).sort(([a],[b])=>a.localeCompare(b,'en',{numeric:true}))){
  const group=document.createElement('optgroup');
  group.label=building+' · '+label;
  for(let i=1;i<=count;i++)group.append(new Option(building+' '+label+' · '+i+' 层',building+'_'+i));
  zone.append(group);
}
let loaded=0,live=false,version=0,item,mode='survey',latest=0,raf=0;
const validKey=k=>Array.from(zone.options).some(o=>o.value===k);
function pause(){
  live=false;$('play').textContent='播放';
  if(raf)cancelAnimationFrame(raf);
  raf=0;
}
function phase(next){
  if(!loaded)return;
  pause();mode=next;
  const speeds=mode==='survey'?[3,15,90,400]:mode==='roam'?[.5,2,5,15]:[.25,.5,1];
  $('speed').replaceChildren(...speeds.map(v=>new Option(v+' 步/秒',String(v))));
  $('speed').selectedIndex=1;
  for(const k of ['survey','roam','obstacle'])$(k).setAttribute('aria-pressed',String(k===next));
  slider.max=mode==='survey'?item.history.length-1:mode==='roam'?item.paths.length-1:2;
  slider.value=0;
  $('home').textContent=mode==='obstacle'?'恢复':'返航';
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
  $('loading').textContent='正在读取'+zone.selectedOptions[0].text+'的扫描与规划…';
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
    $('reason').textContent=error.message==='unsupported'?'需要支持安全连接和压缩数据解码的浏览器。':'本区观测包未加载或校验未通过。请重试或选择其他区域。';
  }
}
function stats(rows){
  $('stats').replaceChildren(...rows.map(([k,v])=>{
    const row=document.createElement('div'),value=document.createElement('strong');
    row.className='stat';row.textContent=k;value.textContent=v;row.append(value);return row;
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
  $('scope').textContent=label+'　/　'+(survey?'已观测栅格':'完成的自建图');
  $('counter').textContent=(survey?'扫描 ':route?'规划段 ':'对照 ')+(k+1)+' / '+(Number(slider.max)+1);
  $('measure').textContent='格长 '+Math.round(step*100)+' cm';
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
    $('legend').textContent='紫线 · 已走　青点 · 扫描位姿　浅灰 · 阻挡';
    $('snap').textContent='局部 '+160*step+' m · 命中 '+contacts+' / 120';
    $('phase').textContent=returning?'沿自建图返航':k?'自主探索':'首个观测点';
    stats([['自由格覆盖',(seen/m.cells*100).toFixed(2)+'%'],['已观测',seen.toLocaleString()],
      ['未覆盖',remaining.toLocaleString()],['位移合计',(history[k][2]*step).toFixed(1)+' m']]);
    $('detail').textContent='覆盖分母为本区全部自由格，仅供事后评估。';
  }else{
    const stages=['单格占用 · 改道','整段封路 · 拒绝','障碍解除 · 重算'];
    $('snap').textContent=route?'局部路径':'首段对照 · 独立注入';
    $('phase').textContent=route?(k<paths.length/2?'前往远端':'返回锚点'):stages[k];
    const last=route?k:0;
    for(let j=0;j<=last;j++){
      const [points,warm]=paths[j];
      const tone=route?(warm?rgb[4]:rgb[3]):rgb[5];
      plot(ctx,points,overview,tone,2.4);
      if(j===last)plot(c,points,close,tone,4);
    }
    if(route){
      $('detail').textContent=paths[k][1]?'本段已复验并采用经验路线。':'当前段使用 ROAM 重新规划。';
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
      $('detail').textContent=['橙点占用后，原路线被否决。青线为重算结果。','局部窗口横断，停在不可达状态。紫线仅示原计划。','解除阻断，重新求得原规划。'][k];
    }
    $('legend').textContent=route?'青 · 重新规划　橙 · 经验重用':'紫 · 原计划　橙 · 阻断　青 · 改道';
    stats([['规划里程',m.roamM.toFixed(1)+' m'],['复用段数',m.reuse+' / '+m.segments],
      ['点阻断',m.detours?'可绕行':'停留'],['全截断',m.cutHolds?'拒绝':'待核验']]);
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
  live=true;latest=performance.now();$('play').textContent='暂停';raf=requestAnimationFrame(advance);
};
window.onresize=paint;
document.onvisibilitychange=()=>{if(document.hidden)pause()};

function restore(){
  const k=location.hash.slice(1);
  zone.value=validKey(k)?k:'NW_3';
  select();
}
window.addEventListener('hashchange',restore);
restore();
