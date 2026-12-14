// Only motion samples are continuous. Do not interpolate checks or assign wall time to the video.
export function unpack(text) {
  const bytes = Uint8Array.from(atob(text), c => c.charCodeAt(0));
  const view = new DataView(bytes.buffer);
  return Array.from({ length: bytes.length / 8 }, (_, i) => [
    view.getInt32(i * 8, true) / 1e6, view.getInt16(i * 8 + 4, true) / 1e6,
    i ? view.getInt16(i * 8 + 6, true) / 1000 : null,
  ]);
}

export function motion(row) {
  const out = unpack(row.out), dock = unpack(row.dock);
  const bay = (out.length - 1) * 50, back = bay + 500, arm = back + (dock.length - 1) * 50;
  const stages = ['接近','抓合','抬升','对齐','下放','松爪','撤回','复位'];
  const bayName='远端停稳';
  const checkpoints = [['出发',0], [bayName,bay], ['返程', back + 1250], ['停靠',arm],
    ['抓合',arm+1800], ['抬升',arm+2700], ['对齐',arm+3600], ['落位',arm+5400], ['撤回',arm+6300]];
  function sample(ms) {
    const leg = ms < back ? out : dock;
    const point = Math.min(leg.length-1, Math.floor((ms < back ? ms : ms-back) / 50));
    const relative = ms-arm;
    const label = ms < bay ? '前往远端' : ms < back ? bayName : ms < arm ? '返回工位'
      : stages[Math.min(7,Math.max(0, Math.ceil(relative/900)-1))];
    const check = row.effects.filter(e => e[0] <= relative).at(-1);
    const joint = Math.min(7, Math.floor(relative/900));
    const path = ms < back ? out.slice(0,point+1) : out.concat(dock.slice(0,point+1));
    return {label, path, check, joint, xy:leg[point], arm, checkpoint:checkpoints.filter(([,t])=>ms>=t).length-1};
  }
  return { sample, checkpoints, arm, out, dock };
}

function surface(canvas) {
  const d = Math.min(devicePixelRatio || 1, 2);
  const {width:w,height:h} = canvas.getBoundingClientRect();
  if(canvas.width !== Math.round(w*d) || canvas.height !== Math.round(h*d)){
    canvas.width = Math.round(w*d);
    canvas.height = Math.round(h*d);
  }
  const c = canvas.getContext('2d');
  c.setTransform(d,0,0,d,0,0);
  c.clearRect(0,0,w,h);
  return {c,w,h};
}

export function terrain(canvas, world, frame, wide) {
  const {grid,origin,res} = world;
  const {c,w,h} = surface(canvas);
  // Keep the occupied edge west of the station in the default crop. The overview
  // fits the full measured grid using the same scale on both axes.
  const scale = wide ? Math.min(w/(grid[0].length*res),h/(grid.length*res)) : Math.min(w/7,h/2.8);
  const cx = wide ? origin[0]+(grid[0].length-1)*res/2 : -.15;
  const cy = wide ? origin[1]+(grid.length-1)*res/2 : -.2;
  const x = v => (v-cx)*scale+w/2;
  const y = v => (cy-v)*scale+h/2;
  const cell = res * scale;
  grid.forEach((line,j)=>{
    const top = y(origin[1]+j*res)-cell/2;
    if(top+cell<0 || top>h)return;
    [...line].forEach((v,i)=>{
      const left = x(origin[0]+i*res)-cell/2;
      if(left+cell<0 || left>w)return;
      c.fillStyle = v==='#' ? '#71909b' : v==='?' ? '#142d36' : '#10252d';
      c.fillRect(left+.45,top+.45,cell-.9,cell-.9);
      if(v==='?'){
        c.strokeStyle='#29454d';c.lineWidth=1;c.beginPath();
        for(let k=0;k<cell;k+=7){
          c.moveTo(left+k,top);c.lineTo(left,top+k);
          if(k){c.moveTo(left+cell,top+k);c.lineTo(left+k,top+cell)}
        }
        c.stroke();
      }
    });
  });
  c.lineCap='round';c.strokeStyle='#bedce2';c.lineWidth=1.5;
  c.setLineDash([3,4]);c.beginPath();c.moveTo(x(0),y(0));c.lineTo(x(.65),y(0));c.stroke();c.setLineDash([]);
  c.lineWidth=3;c.strokeStyle='#4cf4ce';c.beginPath();
  let distance=0;
  frame.path.forEach(([px,py],i)=>{
    c.lineTo(x(px),y(py));
    if(i)distance+=Math.hypot(px-frame.path[i-1][0],py-frame.path[i-1][1]);
  });
  c.stroke();
  c.fillStyle='#d6e7ea';c.font='12px system-ui';c.textBaseline='middle';
  for(const [pos,tag,left] of [[0,'工位',true],[.65,'远端',false]]){
    c.fillRect(x(pos)-3,y(0)-3,6,6);c.textAlign=left?'right':'left';
    c.fillText(tag,x(pos)+(left?-15:15),y(0));
  }
  const [px,py] = frame.xy;
  for(const [r,color] of [[14,'#5ef2d533'],[8,'#091d22'],[5,'#67ffdf']]){
    c.beginPath();c.fillStyle=color;c.arc(x(px),y(py),r,0,2*Math.PI);c.fill();
  }
  const unit=wide?2:.5;
  c.fillStyle='#08191fe8';c.fillRect(6,h-33,Math.max(38,unit*scale+12),28);
  c.textAlign='left';c.fillStyle='#bed6d9';c.font='11px monospace';
  c.fillText(unit+' m',12,h-21);c.fillRect(12,h-12,unit*scale,2);
  const label='已行 '+distance.toFixed(2)+' m';
  c.font='12px system-ui';c.textAlign='right';
  c.fillStyle='#08191fe8';c.fillRect(w-99,h-30,93,23);
  c.fillStyle='#74f8d8';c.fillText(label,w-14,h-19);
}

export function drawPlacement(canvas, values, idx, peaks){
  const {c,w,h}=surface(canvas);
  const lower=Math.floor(Math.min(...values)*10)/10;
  const span=Math.max(.1,Math.ceil(Math.max(...values)*10)/10-lower);
  const x=i=>7+(w-14)*i/(values.length-1);
  const y=i=>h-8-(values[i]-lower)/span*(h-16);
  c.strokeStyle='#28434e';
  for(const line of [8,h/2,h-8]){
    c.beginPath();c.moveTo(0,line);c.lineTo(w,line);c.stroke();
  }
  const bar=Math.max(1,Math.min(4,(w-14)/values.length*.66));
  for(let i=0;i<values.length;i++){
    c.fillStyle=peaks.includes(i)?'#ffac7266':'#36d9ba3d';
    c.fillRect(x(i)-bar/2,y(i),bar,h-8-y(i));
    c.fillStyle=peaks.includes(i)?'#ffac72':'#58dcc4';
    c.fillRect(x(i)-bar/2,y(i)-1.5,bar,3);
  }
  for(const i of peaks){
    c.fillStyle='#ffac72';c.beginPath();c.arc(x(i),y(i),4,0,Math.PI*2);c.fill();
  }
  c.fillStyle='#efffff';c.fillRect(x(idx)-1,0,2,h);
  c.beginPath();c.arc(x(idx),y(idx),5,0,Math.PI*2);c.fill();
  return [lower,lower+span];
}


// Old @frame links belong to the planar run. Match the same event before
// applying its elapsed frames, and never cross a shorter event silently.
export function correspondingFrame(n,previous,events,length){
  const i=previous.findLastIndex(([,start])=>start<=n);
  if(!Number.isSafeInteger(n)||i<0||i+1>=previous.length)return null;
  const [id,start]=previous[i];
  const index=events.findIndex(e=>e.id===id);
  if(index<0)return null;
  const frame=Math.round(events[index].t*10);
  const next=events[index+1]?Math.round(events[index+1].t*10):length;
  return Math.min(frame+n-start,next-1);
}

// A single mode owns the controls, clock and media, even on a cold deep link.
export function selectMode(id){
  for(const b of document.querySelectorAll('.modes button'))b.setAttribute('aria-pressed',String(b.id===id));
}

export function linkTarget(hash){
  // The old unqualified practice bookmark opens the comparable retry in the live
  // timeline. Explicit run IDs always retain the original isolated experiment.
  if(hash==='#mission-practice')return {mode:'perception',hash:'#perception-repair'};
  if(!hash||/^#(?:perception(?:[-@].*)?|(?:window|so)-\d+)$/.test(hash))return {mode:'perception',hash};
  const run=hash.match(/^#run-([1-9]\d{0,2})$/);
  if(run && +run[1]<=216)return {mode:'series',index:+run[1]-1};
  if(/^#xl-(004|005|018|216)-(low|high)$/.test(hash))return {mode:'xl',key:hash.slice(1)};
  const stage=hash.match(/^#(?:experiment|mission)-([a-z]+)(?:\/([a-z0-9-]+))?$/);
  if(stage)return {mode:'mission',key:stage[1],id:stage[2]??null};
  const position=hash.match(/^#continuous@(\d{1,7})$/);
  const chapter=hash.match(/^#continuous-([\w.-]+)$/);
  return {mode:'world',sample:position?+position[1]:0,id:chapter?.[1]??null};
}
