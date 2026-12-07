/* User-owned mapping sessions. All spatial layers come from the selected Survey snapshot. */
(function (root) {
  const $ = id => root.document?.getElementById(id);
  const finite = Number.isFinite;
  const validPoint = p => Array.isArray(p) && p.length === 2 && p.every(finite);
  const isStamp = s => typeof s === 'string' && /^[0-9]{1,20}$/.test(s);
  const names = {STARTING:'等待采样',RESETTING:'正在建立坐标系',OPEN:'扫描中',PAUSED:'已暂停',
    FAULT:'采集受阻',SEALED:'已保存'};
  const layers = {global:true,local:true,trail:true,markers:true};
  let selected = '', meta = null, overview = null, local = null, sessions = [];
  let autoSelect = true, replay = false, mayWrite = false, available = false, busy = false, refreshAt = 0;
  let generation = 0, activeId = null, message = '', commandMessage='', following = false, drag = null, camera = null, screen = null;
  let tileBusy = false, refreshBusy = false, lastPoseStamp = '', poseChangedAt = 0;
  const tiles = new Map(), httpCache = new Map(), images = new WeakMap();
  const limits = {tiles:16, cache:72};
  const api = '/api/scan-session';
  const current = () => Boolean(selected && !replay);
  const redraw = () => root.EdgeMap?.redraw?.();
  function put(cache, key, value, limit) {
    cache.delete(key); cache.set(key,value);
    if (cache.size > limit) cache.delete(cache.keys().next().value);
  }
  async function read(params, cacheable=true) {
    const query = new URLSearchParams(params).toString(), url = api + (query ? '?' + query : '');
    const cached = cacheable && httpCache.get(url);
    const res = await root.fetch(url,{cache:'no-store', headers:cached?.etag ? {'If-None-Match':cached.etag} : {},
      signal:AbortSignal.timeout(3500)});
    if (res.status === 304 && cached) return cached.body;
    if (!res.ok) throw Object.assign(new Error('地图服务返回 HTTP ' + res.status), {status:res.status});
    const body = await res.json();
    if (body?.schema_version !== 1) throw new Error('此站尚未提供扫描会话接口');
    if (cacheable) put(httpCache,url,{etag:res.headers.get('ETag'),body},limits.cache);
    return body;
  }
  function world(meta, x, y) {
    const [ox,oy,yaw] = meta.origin, c=Math.cos(yaw), s=Math.sin(yaw), r=meta.resolution;
    return [ox+r*(c*x-s*y), oy+r*(s*x+c*y)];
  }
  function cell(meta, x, y) {
    const [ox,oy,yaw] = meta.origin, c=Math.cos(yaw), s=Math.sin(yaw), r=meta.resolution;
    return [(c*(x-ox)+s*(y-oy))/r, (-s*(x-ox)+c*(y-oy))/r];
  }
  function trailSegments(rows, breaks) {
    const cuts=(Array.isArray(breaks)?breaks:[]).filter(isStamp).map(BigInt).sort((a,b)=>a<b?-1:a>b?1:0);
    const segments=[];
    let cut=0, previous=null;
    for(const row of rows.slice(-512)) {
      if(!Array.isArray(row) || !isStamp(row[0]) || !finite(row[1]) || !finite(row[2])) continue;
      const stamp=BigInt(row[0]);
      if(previous!==null && stamp<=previous) continue;
      let start=previous===null;
      while(cut<cuts.length && cuts[cut]<=stamp) {
        if(previous===null || cuts[cut]>previous) start=true;
        cut++;
      }
      if(start) segments.push([]);
      segments[segments.length-1].push(row);
      previous=stamp;
    }
    return segments;
  }
  function validGeometry(m) {
    return m && finite(m.resolution) && m.resolution>0 && m.tile_size===64 && isStamp(m.epoch_ns) &&
      typeof m.frame==='string' && Boolean(m.frame) && Array.isArray(m.origin) && m.origin.length===3 &&
      m.origin.every(finite) && Array.isArray(m.bounds_cells) && m.bounds_cells.length===4 &&
      m.bounds_cells.every(Number.isSafeInteger) && m.bounds_cells[0]<=m.bounds_cells[2] && m.bounds_cells[1]<=m.bounds_cells[3];
  }
  function belongs(m, result, localProof=false) {
    if (!validGeometry(m) || result?.scan_id!==m.scan_id || result.frame!==m.frame || result.epoch_ns!==m.epoch_ns) return false;
    return !localProof || ['map_source','pose_source','source_node','clock_domain'].every(k=>
      typeof m[k]==='string' && m[k] && result[k]===m[k]);
  }
  function validGrid(g) {
    return g && Number.isSafeInteger(g.width) && Number.isSafeInteger(g.height) && g.width>0 && g.height>0 &&
      g.width*g.height<=262144 && finite(g.resolution) && g.resolution>0 && g.origin?.length===3 &&
      g.origin.every(finite) && Array.isArray(g.cells) && g.cells.length===g.width*g.height &&
      g.cells.every(v=>Number.isInteger(v) && v>=-1 && v<=100);
  }
  function tileWindow(m, bounds) {
    const [xmin,ymin,xmax,ymax] = bounds;
    const corners=[[xmin,ymin],[xmin,ymax],[xmax,ymin],[xmax,ymax]].map(p=>cell(m,...p));
    const b=m.bounds_cells, s=m.tile_size;
    const x0=Math.floor(Math.max(b[0],Math.min(...corners.map(p=>p[0])))/s);
    const x1=Math.floor(Math.min(b[2]-1,Math.max(...corners.map(p=>p[0])))/s);
    const y0=Math.floor(Math.max(b[1],Math.min(...corners.map(p=>p[1])))/s);
    const y1=Math.floor(Math.min(b[3]-1,Math.max(...corners.map(p=>p[1])))/s);
    if (x0>x1 || y0>y1) return [];
    if ((x1-x0+1)*(y1-y0+1)>limits.tiles) return null;
    const result=[];
    for (let y=y0; y<=y1; ++y) for (let x=x0; x<=x1; ++x) result.push([x,y]);
    return result;
  }
  function identity(m) {
    return JSON.stringify([m.scan_id,m.frame,m.epoch_ns,m.origin,m.resolution,m.map_source,m.pose_source,m.clock_domain]);
  }
  function resetSpatial() {
    tiles.clear(); local=null; overview=null; camera=null; drag=null; following=false; screen=null;
    lastPoseStamp=''; poseChangedAt=0;
  }
  function select(id, automatic=false) {
    if (!automatic) autoSelect=false;
    generation++; selected=id; meta=null; message=''; resetSpatial(); refreshAt=0;
    if (id && !replay) root.EdgeCockpit?.setCameraPreset?.('2d');
    controls(); redraw(); refresh();
  }
  function selectLocal() { if (selected) select(''); }
  function controls() {
    if (!$('scan-map-list')) return;
    const list=$('scan-map-list'), options=[['','实时局部感知'],...sessions.map(s=>
      [s.scan_id,(s.label || s.scan_id) + ' · ' + (names[s.state] || s.state)])];
    if (selected && !options.some(o=>o[0]===selected)) options.push([selected,selected]);
    const key=JSON.stringify(options);
    if (list.dataset.options!==key) {
      list.replaceChildren(...options.map(([id,label])=>new Option(label,id)));
      list.dataset.options=key;
    }
    list.value=selected; list.disabled=replay;
    const state=meta?.state;
    if ($('monitor')) $('monitor').dataset.scanMap=String(current());
    $('scan-start').disabled=!mayWrite || !available || replay || busy || Boolean(activeId);
    for (const [action,show] of [['pause',state==='OPEN'],['resume',state==='PAUSED'],
      ['end',['OPEN','PAUSED','FAULT','STARTING','RESETTING'].includes(state)]]) {
      const btn=$('scan-'+action); btn.hidden=!show || replay; btn.disabled=!mayWrite || busy;
    }
    $('scan-layer-tools').hidden=!current();
    $('scan-follow').disabled=!local?.pose || state!=='OPEN';
    $('scan-follow').setAttribute('aria-pressed',String(following));
    $('scan-map-status').textContent=replay?'历史回放':commandMessage || message || (selected && meta ?
      (names[state] || state) + (meta.frame?' · '+meta.frame:'') +
      (meta.motion_status?.state==='returned_stopped' && state!=='SEALED'?' · 已返航停稳，可继续扫描或结束保存':'') :
      sessions.length?'可选择扫描会话或已存地图':'暂无扫描地图');
    const receipt=meta?.motion_status;
    $('scan-map-status').title=receipt?.state==='returned_stopped' && isStamp(receipt.stamp_ns)?
      '返航停稳测量时间（ns） '+receipt.stamp_ns:'';
  }
  async function refresh() {
    if (refreshBusy || replay || root.document?.hidden || (root.location?.hash || '')!=='#monitor' ||
        Date.now()<refreshAt) return;
    refreshBusy=true; refreshAt=Date.now()+1800;
    const stamp=generation, id=selected;
    try {
      const index=await read({});
      if (stamp!==generation || replay) return;
      sessions=(index.sessions || []).filter(s=>s && typeof s.scan_id==='string');
      for (const action of ['start','pause','resume','end']) {
        const key='edge.scan.pending.'+action;
        const pending=JSON.parse(root.sessionStorage.getItem(key) || 'null');
        const state=sessions.find(s=>s.scan_id===pending?.scan_id)?.state;
        if (state && (action==='start' || {pause:'PAUSED',resume:'OPEN',end:'SEALED'}[action]===state))
          root.sessionStorage.removeItem(key);
      }
      activeId=index.active_scan_id || null; available=!index.code;
      if (!available) message='本站未配置扫描地图服务';
      else if (!busy) message='';
      if (!id && activeId && autoSelect) { select(activeId, true); return; }
      if (!id) return;
      const result=await read({id});
      if (stamp!==generation || replay) return;
      const next=result.session;
      if (next?.scan_id!==id) throw new Error('扫描会话身份不符');
      if (!meta || identity(meta)!==identity(next)) resetSpatial();
      meta=next;
      if (!validGeometry(next)) { message='等待首个已配准的地图窗口'; return; }
      const getOverview=()=>read({id,view:'overview'}).then(data=>{
        if (stamp===generation && belongs(meta,data,true) && Number.isSafeInteger(data.tile_stride) && data.tile_stride>0 &&
            Array.isArray(data.bins) && data.bins.length<=16384) overview=data;
      });
      const getLocal=()=>read({id,view:'local'},false).then(data=>{
        if (stamp!==generation) return;
        const p=data.pose, g=data.local_grid;
        local=belongs(meta,data,true) ? {
          pose:p?.frame===meta.frame && [p.x,p.y,p.yaw].every(finite) && isStamp(p.stamp_ns)?p:null,
          grid:g?.frame===meta.frame && isStamp(g.stamp_ns) && validGrid(g)?g:null} : null;
        if (local?.pose?.stamp_ns!==lastPoseStamp) { lastPoseStamp=local?.pose?.stamp_ns; poseChangedAt=Date.now(); }
        else if (Date.now()-poseChangedAt>3500) local=null;
      }).catch(()=>{ if (stamp===generation) local=null; });
      if (meta.state!=='OPEN') { local=null; following=false; }
      await Promise.all([getOverview(), ...(meta.state==='OPEN'?[getLocal()]:[])]);
    } catch (e) {
      if (stamp===generation) { local=null; message=e.message; if (!id) available=false; }
    } finally {
      refreshBusy=false; controls(); redraw();
      if (stamp!==generation && !replay) refresh();
    }
  }
  async function fetchTiles(coords) {
    if (tileBusy || !coords || !meta) return;
    const stamp=generation, id=selected, rev=meta.revision;
    const missing=coords.filter(([x,y])=>{
      const hit=tiles.get(x+','+y); return hit?.at!==rev || (hit.retry && hit.retry<Date.now());
    });
    if (!missing.length) return;
    tileBusy=true;
    try {
      for (let i=0; i<missing.length && stamp===generation; i+=4) {
        await Promise.all(missing.slice(i,i+4).map(async ([x,y])=>{
          try {
            const data=await read({id,tile_x:x,tile_y:y});
            if (stamp===generation && belongs(meta,data,true) && data.tile_x===x && data.tile_y===y &&
                validGrid(data.grid) && data.grid.frame===meta.frame && data.grid.width===64 && data.grid.height===64)
              put(tiles,x+','+y,{at:rev,grid:data.grid},limits.cache);
            else if (stamp===generation) put(tiles,x+','+y,{at:rev},limits.cache);
          } catch (e) { if (stamp===generation) put(tiles,x+','+y,{at:rev,retry:e.status===404?0:Date.now()+2000},limits.cache); }
        }));
      }
    } finally { tileBusy=false; if (stamp===generation) redraw(); }
  }
  function texture(g, overlay) {
    if (images.has(g)) return images.get(g);
    const c=root.document.createElement('canvas'); c.width=g.width; c.height=g.height;
    const ctx=c.getContext('2d'), pixels=ctx.createImageData(g.width,g.height);
    g.cells.forEach((v,i)=>{
      if (v<0) return;
      const k=i*4, t=v/100, p=pixels.data;
      p[k]=overlay?29+210*t:42+150*t; p[k+1]=overlay?143+49*t:87+90*t;
      p[k+2]=overlay?146-25*t:83+85*t; p[k+3]=overlay?155:245;
    });
    ctx.putImageData(pixels,0,0); images.set(g,c); return c;
  }
  function fit() { camera=null; following=false; controls(); redraw(); }
  function draw({ctx,w,h}) {
    if (!current()) return false;
    const m=meta;
    $('map-empty').hidden=Boolean(validGeometry(m));
    if (!validGeometry(m)) { $('map-empty').textContent=message||'等待扫描地图'; return true; }
    $('map-frame').textContent=m.frame+' · m';
    const extent=JSON.stringify([m.bounds_cells,w,h]);
    if (!camera || (camera.fit && !following && camera.extent!==extent)) {
      const [a,b,c,d]=m.bounds_cells, pts=[[a,b],[c,b],[a,d],[c,d]].map(p=>world(m,...p));
      const xs=pts.map(p=>p[0]), ys=pts.map(p=>p[1]), x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
      camera={x:(x0+x1)/2,y:(y0+y1)/2,pp:Math.min((w-34)/Math.max(2,x1-x0),(h-34)/Math.max(2,y1-y0)),fit:true,extent};
    }
    if (following && local?.pose) { camera.x=local.pose.x; camera.y=local.pose.y; }
    const pp=camera.pp, dx=x=>(x-camera.x)*pp+w/2, dy=y=>h/2-(y-camera.y)*pp;
    screen={w,h,dx,dy,pp}; const halfX=w/(2*pp), halfY=h/(2*pp);
    const coords=tileWindow(m,[camera.x-halfX,camera.y-halfY,camera.x+halfX,camera.y+halfY]);
    const grid=(g,overlay=false)=>{
      ctx.save(); ctx.translate(dx(g.origin[0]),dy(g.origin[1])); ctx.scale(pp,-pp); ctx.rotate(g.origin[2]);
      ctx.imageSmoothingEnabled=false; ctx.drawImage(texture(g,overlay),0,0,g.width*g.resolution,g.height*g.resolution);ctx.restore();
    };
    if (layers.global && overview && !coords) {
      ctx.save();ctx.translate(dx(m.origin[0]),dy(m.origin[1]));ctx.scale(pp,-pp);ctx.rotate(m.origin[2]);
      const size=overview.tile_stride*m.tile_size*m.resolution;
      for (const bin of overview.bins) {
        if (!Array.isArray(bin) || bin.length!==4 || !bin.every(Number.isFinite) || bin[2]<=0) continue;
        ctx.fillStyle=bin[3]/bin[2]>.2?'#729487':'#33635a'; ctx.fillRect(bin[0]*size,bin[1]*size,size,size);
      }
      ctx.restore();
    }
    if (layers.global && coords) {
      for (const [x,y] of coords) { const g=tiles.get(x+','+y)?.grid; if (g) grid(g); }
      fetchTiles(coords);
    }
    if (layers.local && local?.grid) grid(local.grid,true);
    const trail=m.measured_trail;
    if (layers.trail && Array.isArray(trail)) {
      ctx.beginPath();ctx.strokeStyle='#e9d188';ctx.lineWidth=2;
      for (const segment of trailSegments(trail,m.trail_breaks_ns)) {
        segment.forEach((r,i)=>{if(i===0) ctx.moveTo(dx(r[1]),dy(r[2])); else ctx.lineTo(dx(r[1]),dy(r[2]));});
      }
      ctx.stroke();
    }
    if (layers.markers) for (const mark of (m.markers || []).slice(0,128)) {
      if (!finite(mark.x) || !finite(mark.y)) continue;
      ctx.fillStyle='#bceee5';ctx.beginPath();ctx.arc(dx(mark.x),dy(mark.y),4,0,Math.PI*2);ctx.fill();
      ctx.font='11px sans-serif';ctx.fillText(String(mark.label || mark.id).slice(0,32),dx(mark.x)+6,dy(mark.y)-3);
    }
    if(local?.pose) {
      const p=local.pose;
      ctx.save();ctx.translate(dx(p.x),dy(p.y));ctx.rotate(-p.yaw);ctx.fillStyle='#d6fb80';
      ctx.beginPath();ctx.moveTo(10,0);ctx.lineTo(-6,-6);ctx.lineTo(-4,0);ctx.lineTo(-6,6);ctx.closePath();ctx.fill();ctx.restore();
    }
    const scale=10**Math.floor(Math.log10(70/pp));$('scale-line').style.width=(scale*pp)+'px';$('scale-text').textContent=+scale.toPrecision(3)+' m';
    $('map-notes').textContent=(coords?'地图块':'覆盖概览 · 放大查看占据栅格')+
      (m.state==='SEALED'?' · 已存地图':local?.pose?' · 已配准实测车姿':' · 当前无已配准车姿');
    return true;
  }
  function zoom(factor, px, py) {
    if (!camera || !screen) return;
    const old=camera.pp; camera.pp=Math.min(1500,Math.max(.002,old*factor));camera.fit=false;
    if (finite(px)&&finite(py)) {
      camera.x+=(px-screen.w/2)*(1/old-1/camera.pp); camera.y-=(py-screen.h/2)*(1/old-1/camera.pp);
    }
    redraw();
  }
  function down(x,y) { if(camera) drag={x,y,cx:camera.x,cy:camera.y,moved:false}; }
  function move(x,y) {
    if (!drag || !camera) return;
    if(Math.hypot(x-drag.x,y-drag.y)<3 && !drag.moved) return;
    drag.moved=true; following=false;camera.fit=false;
    camera.x=drag.cx-(x-drag.x)/camera.pp;camera.y=drag.cy+(y-drag.y)/camera.pp;controls();redraw();
  }
  function inspect(px,py) {
    if(!camera || !screen || drag?.moved) return;
    const x=camera.x+(px-screen.w/2)/camera.pp, y=camera.y-(py-screen.h/2)/camera.pp;
    const mark=(layers.markers?meta?.markers||[]:[]).find(p=>Math.hypot(x-p.x,y-p.y)*camera.pp<14);
    const [cx,cy]=cell(meta,x,y).map(Math.floor), tx=Math.floor(cx/64),ty=Math.floor(cy/64);
    const tile=layers.global && tiles.get(tx+','+ty)?.grid;
    const v=tile && tile.cells[(cy-ty*64)*64+cx-tx*64];
    const occupancy=typeof v==='number'?' · '+(v<0?'未观测':v>=50?'占据':'空闲观测'):'';
    $('map-inspect').textContent=x.toFixed(2)+', '+y.toFixed(2)+' m'+occupancy+(mark?' · '+(mark.label||mark.id)+' · '+(mark.status||'观测'):'');
  }
  async function command(action) {
    if (!mayWrite || replay || busy || !available) return;
    const storage=root.sessionStorage, cacheKey='edge.scan.pending.'+action;
    let old;try { old=JSON.parse(storage.getItem(cacheKey)); } catch {}
    const uuid=()=>root.crypto?.randomUUID?.() || (Date.now().toString(36)+'-'+Math.random().toString(36).slice(2));
    const id=action==='start'?old?.scan_id || 'scan-'+uuid():selected;
    if (!id) return;
    const body=old?.scan_id===id?old:{scan_id:id,action,operation_id:'scan-op-'+uuid()};
    storage.setItem(cacheKey,JSON.stringify(body));busy=true;commandMessage='正在提交扫描操作';controls();
    try {
      const res=await root.fetch(api,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(6000)});
      const response=await res.json(); if(!res.ok) {
        if (res.status>=400 && res.status<500) storage.removeItem(cacheKey);
        throw new Error(response.error || response.reason || '扫描操作被拒绝');
      }
      if (response.schema_version!==1 || response.action!==action || response.operation_id!==body.operation_id ||
          response.scan_id!==id) throw new Error('扫描回执身份不符，等待原操作对账');
      storage.removeItem(cacheKey);commandMessage='';if(action==='start') select(id);
    } catch(e) { commandMessage=e.message; }
    finally { busy=false;refreshAt=0;controls();refresh(); }
  }
  function update(snapshot, historical) {
    if (historical && !replay) { generation++;resetSpatial();meta=null; }
    replay=historical;mayWrite=Boolean(snapshot?.task_proxy_mode==='agent' && !replay);
    refresh();controls();
  }
  const widget=$('scan-map-tools');
  if(widget) {
    $('scan-map-list').addEventListener('change',e=>select(e.target.value));
    for(const name of ['start','pause','resume','end']) $('scan-'+name).addEventListener('click',()=>command(name));
    $('scan-fit').addEventListener('click',fit);
    $('scan-follow').addEventListener('click',()=>{following=!following;if(following&&camera)camera.pp=Math.max(35,camera.pp);controls();redraw();});
    widget.querySelectorAll('[data-scan-layer]').forEach(input=>input.addEventListener('change',()=>{
      layers[input.dataset.scanLayer]=input.checked;redraw();
    }));
  }
  const exported={current,draw,selectLocal,select,fit,zoom,down,move,up:()=>{drag=null;},inspect,update,
    validGeometry,tileWindow,world,cell,belongs,validGrid,trailSegments};
  root.EdgeScanMap=exported;
  if(typeof module!=='undefined')module.exports=exported;
})(typeof window!=='undefined'?window:globalThis);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.scan-map', window.EdgeScanMap);
