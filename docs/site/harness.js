/* Edge Agent ROS · Harness replay 1.0.0 */
(() => {
  'use strict';
  const rad = Math.PI / 180;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // A trial has no access to a map, pose history or subsequent measurements.
  function score(ranges, meters = 5, straight = false, block = null) {
    const invalid = {choice:null, depths:[]};
    if (!Array.isArray(ranges) || ranges.length !== 360 || !Number.isFinite(meters)
        || meters < .2 || meters > 20) return invalid;
    const scan = [];
    for (let i = 0; i < 360; i++) {
      let d = ranges[i];
      if (!Number.isFinite(d) || d <= 0 || d > 20) return invalid;
      if (block) {
        const a = (i - 180) * rad;
        const x = block[0] * Math.cos(a) + block[1] * Math.sin(a);
        const y = block[1] * Math.cos(a) - block[0] * Math.sin(a);
        if (x > 0 && Math.abs(y) <= .5) d = Math.min(d, x - Math.sqrt(.25 - y*y));
      }
      scan.push(d);
    }
    const depths = [];
    let choice = null, best = -Infinity;
    for (let angle = -90; angle <= 90; angle += 10) {
      let ahead = 20;
      for (let j = -90; j <= 90; j++) {
        const d = scan[(180 + angle + j + 360) % 360];
        const side = d * Math.abs(Math.sin(j * rad)), pad = .83 + .01 * d;
        if (side < pad) ahead = Math.min(ahead, d * Math.cos(j * rad) - Math.sqrt(pad*pad - side*side));
      }
      depths.push(Math.max(0, ahead));
      if (ahead < meters || (straight && angle !== 0)) continue;
      const merit = Math.min(ahead, meters+2) - .012 * Math.abs(angle);
      if (merit > best || (merit === best && Math.abs(angle) <= Math.abs(choice))) {
        best = merit;
        choice = angle;
      }
    }
    return {choice, depths};
  }

  function parse(text) {
    if (typeof text !== 'string') return null;
    const match = /^(\u81ea\u4e3b\u63a2\u7d22|\u76f4\u884c|explore|straight)\s*(\d+(?:\.\d+)?)\s*(?:\u7c73|m)[\u3002\uff01!]?$/iu.exec(text.trim());
    if (!match || +match[2] < .2 || +match[2] > 20) return null;
    const head = match[1];
    return {meters:+match[2], straight: head === '\u76f4\u884c' || head.toLowerCase() === 'straight'};
  }
  globalThis.HarnessLab = {score, parse};
  if (typeof document === 'undefined') return;
  const I18N = window.EdgeI18N;
  const tr = (key, vars) => I18N.t(key, vars);
  const $ = id => document.getElementById(id);
  const setText = (el, value) => {
    el.removeAttribute('data-i18n'); el.removeAttribute('data-i18n-vars');
    if (el.textContent !== value) el.textContent = value;
  };
  const setTextById = (id, value) => setText($(id), value);
  const put = (target, key, vars) => I18N.put(typeof target === 'string' ? $(target) : target, key, vars);
  const attr = (el, name, key, vars) => I18N.attr(el, name, key, vars);
  const mint = '#79f4d4', amber = '#ffc06c', red = '#ff917e';
  const modeKey = {RTK_ALIGNING_YAW:'harness.mode.align', RTK_FIXED:'harness.mode.fixed',
    GNSS_HOLD_PENDING:'harness.mode.hold', INDOOR_ODOM_HOLD:'harness.mode.odom',
    GNSS_REACQUIRING:'harness.mode.reacquire'};
  const angleText = a => a === 0 ? tr('harness.angle.straight') :
    (a > 0 ? tr('harness.angle.left') : tr('harness.angle.right')) + Math.abs(a) + '°';
  const clock = t => Math.floor(t / 60) + ':' + String(Math.floor(t % 60)).padStart(2,'0');
  const press = (el, on) => el.setAttribute('aria-pressed', String(on));
  const data = window.HARNESS_RUN;
  try {
    if (data?.v !== 1 || data.moves.length !== 6 || data.stations.length !== 6 ||
        !data.trail.length || data.moves.some(m => score(m.ranges, m.meters).choice !== m.chosen))
      throw Error('Unexpected run data');
    const bytes = Uint8Array.from(atob(data.cloud), c => c.charCodeAt(0));
    if (bytes.length !== data.summary.count * 11) throw Error('Cloud size mismatch');
    start(data, new DataView(bytes.buffer));
    $('error').hidden = true;
  } catch (err) {
    $('lab').hidden = true;
    put('error', 'harness.error.invalid');
    console.warn(err.message);
  }

  function button(parent, text, click) {
    const el = document.createElement('button');
    el.textContent = text;
    el.onclick = click;
    $(parent).append(el);
    return el;
  }
  function surface(canvas, ratio) {
    const w = Math.round(canvas.clientWidth * ratio), h = Math.round(canvas.clientHeight * ratio);
    if (w !== canvas.width || h !== canvas.height) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(1,0,0,1,0,0);
    ctx.clearRect(0,0,w,h);
    return ctx;
  }
  function line(c, a, b, color, width = 1) {
    c.strokeStyle = color;
    c.lineWidth = width;
    c.beginPath();
    c.moveTo(...a);
    c.lineTo(...b);
    c.stroke();
  }
  function disk(c,x,y,r,color) {
    c.fillStyle = color;
    c.beginPath();
    c.arc(x,y,r,0,Math.PI*2);
    c.fill();
  }

  function start(run, cloud) {
    const {trail,moves,stations,restart,summary,duration} = run;
    const map = $('map'), radar = $('radar');
    $('lab').hidden = false;
    let t = duration, pose = trail.at(-1), az, el, zoom, follow;
    let playing = false, previous, animation, pending, topic;
    let segment = 5, block = null, missing = false, trial, radarPoint;
    let frame, depths, phraseDefault = '';
    const rgb = Uint8ClampedArray.from({length:256}, (_,v) => 255 * (v/255)**.68);
    const firstTime = name => trail.find(r => r[4] === name)[0];
    const hold = firstTime('INDOOR_ODOM_HOLD');
    const fixed = trail.find(r => r[0] > hold && r[4] === 'RTK_FIXED')[0];
    function invalidate() {
      if (!pending) pending = requestAnimationFrame(() => { pending = 0; drawMap(); });
    }
    function resetView() {
      az = -1.88;
      el = .77;
      zoom = 1;
      follow = false;
      press($('follow'),follow);
      invalidate();
    }
    function magnify(f) {
      zoom = clamp(zoom*f,.4,5);
      invalidate();
    }

    function drawMap() {
      const ratio = Math.min(window.devicePixelRatio || 1, 1.65);
      const c = surface(map,ratio), w = map.width, h = map.height;
      if (!w || !h) return;
      const cx = follow ? pose[1] : (t < run.returnAt ? pose[1]/2 : stations.at(-1).x/2);
      const cy = follow ? pose[2] : 0;
      const dist = follow ? 23 : 32 + Math.max(0,cx)*1.45;
      const f = Math.min(w*1.08,h*1.8)*zoom;
      const sa = Math.sin(az), ca = Math.cos(az), se = Math.sin(el), ce = Math.cos(el);
      function project(x,y,z=0) {
        const dx = x-cx, dy = y-cy, dz = z-1;
        const along = dx*ca + dy*sa, k = f / Math.max(1,dist - ce*along - se*dz);
        return [w*.5 + (-sa*dx + ca*dy)*k, h*.51 + (se*along - ce*dz)*k];
      }
      // A depth buffer keeps foreground returns visible. The cloud is sorted by first observation.
      if (!frame || w !== frame.width || h !== frame.height) {
        frame = c.createImageData(w,h);
        depths = new Float32Array(w*h);
      }
      frame.data.fill(0);
      depths.fill(Infinity);
      const px = frame.data;
      let count = 0;
      for (let i=0; i<cloud.byteLength && cloud.getUint16(i,true) <= t*10; i+=11) {
        count++;
        const x = cloud.getInt16(i+2,true)/100-cx, y = cloud.getInt16(i+4,true)/100-cy;
        const z = cloud.getInt16(i+6,true)/100-1;
        const along = x*ca+y*sa, depth = dist-ce*along-se*z;
        if (depth <= 1) continue;
        const k = f/depth, size = clamp(Math.round(k*.135),2,6);
        const u = Math.floor(w*.5+(-sa*x+ca*y)*k), v = Math.floor(h*.51+(se*along-ce*z)*k);
        if (u<0 || u+size>=w || v<0 || v+size>=h) continue;
        const r=rgb[cloud.getUint8(i+8)], g=rgb[cloud.getUint8(i+9)], b=rgb[cloud.getUint8(i+10)];
        for (let row = v; row<v+size; row++) for (let j=row*w+u; j<row*w+u+size; j++) {
          if (depth>=depths[j]) continue;
          depths[j]=depth;
          px[j*4]=r; px[j*4+1]=g; px[j*4+2]=b; px[j*4+3]=255;
        }
      }
      c.putImageData(frame,0,0);
      for (let i=-20; i<=50; i+=2) {
        line(c,project(i,-18),project(i,18),'#97e1ff15');
        if (i<=18) line(c,project(-20,i),project(50,i),'#97e1ff15');
      }
      put('cloudCount', 'harness.cloudCount', {count: count.toLocaleString('en-US')});
      c.lineJoin='round';
      c.beginPath();
      for (const p of trail) {
        if (p[0]>t) break;
        c.lineTo(...project(p[1],p[2],.1));
      }
      c.strokeStyle='#332412';
      c.lineWidth=5*ratio;
      c.stroke();
      c.strokeStyle=amber;
      c.lineWidth=2.7*ratio;
      c.stroke();
      c.font='bold '+(map.clientWidth<440?10:12)*ratio+'px sans-serif';
      c.textAlign='center';
      c.textBaseline='middle';
      stations.forEach((s,i) => {
        if (s.t>t) return;
        const [x,y]=project(s.x,s.y,.1), y2=y-24*ratio;
        line(c,[x,y],[x,y2],amber,ratio);
        disk(c,x,y,3*ratio,amber);
        disk(c,x,y2,(map.clientWidth<440?8:10)*ratio,amber);
        c.fillStyle='#17242a';
        c.fillText(i+1,x,y2);
      });
      const [,x,y,yaw] = pose;
      const [u,v] = project(x,y,.3), [a,b] = project(x+Math.cos(yaw),y+Math.sin(yaw),.3);
      disk(c,u,v,17*ratio,'#072d31bd');
      c.save();
      c.translate(u,v);
      c.rotate(Math.atan2(b-v,a-u));
      c.scale(ratio,ratio);
      c.fillStyle=mint;
      c.beginPath();
      c.moveTo(15,0); c.lineTo(-10,9); c.lineTo(-6,0); c.lineTo(-10,-9); c.fill();
      c.restore();
    }

    let drag;
    map.onpointerdown = e => {
      map.setPointerCapture(e.pointerId);
      drag = [e.clientX,e.clientY,az,el];
    };
    map.onpointermove = e => {
      if (!drag || !map.hasPointerCapture(e.pointerId)) return;
      az = drag[2]-(e.clientX-drag[0])*.008;
      el = clamp(drag[3]+(e.clientY-drag[1])*.008,.12,1.56);
      invalidate();
    };
    map.onlostpointercapture = () => { drag = null; };
    map.onwheel = e => { e.preventDefault(); magnify(e.deltaY<0 ? 1.12 : 1/1.12); };
    map.onkeydown = e => {
      if (!e.key.startsWith('Arrow')) return;
      e.preventDefault();
      az += ({ArrowLeft:-.12,ArrowRight:.12}[e.key] || 0);
      el = clamp(el+({ArrowDown:-.12,ArrowUp:.12}[e.key] || 0),.12,1.56);
      invalidate();
    };
    $('plus').onclick = () => magnify(1.25);
    $('minus').onclick = () => magnify(.8);
    $('home').onclick = resetView;
    $('follow').onclick = () => { follow = !follow; press($('follow'),follow); invalidate(); };

    function drawRadar() {
      if (topic !== 'route' || radar.clientWidth<40 || radar.clientHeight<40) return;
      const r = Math.min(2, window.devicePixelRatio || 1);
      const c = surface(radar,r);
      c.scale(r,r);
      const w = radar.width/r, h = radar.height/r;
      const ox = w/2, oy = h-17, scale = Math.min(ox-10,oy-15)/8;
      radarPoint = e => {
        const rect = radar.getBoundingClientRect();
        return [clamp((oy-e.clientY+rect.top)/scale, .85, 8), clamp((ox-e.clientX+rect.left)/scale,-7.5,7.5)];
      };
      const xy = (a,d) => [ox-Math.sin(a*rad)*d*scale, oy-Math.cos(a*rad)*d*scale];
      c.font='11px monospace';
      c.textAlign='center';
      for (let d=2;d<=8;d+=2) {
        c.beginPath(); c.arc(ox,oy,d*scale,Math.PI,2*Math.PI);
        c.strokeStyle='#36515d'; c.stroke();
        c.fillStyle='#91a6b4';
        c.fillText(d+'m',ox+d*scale-2,oy+14);
      }
      if (t < moves[0].t) {
        c.textAlign='center';
        c.fillStyle=mint;
        c.fillText(tr('harness.radar.wait'),ox,oy/2);
        return;
      }
      const move = moves[segment];
      const {choice,depths} = trial;
      for (let i=0;i<19;i++) {
        const a=i*10-90;
        const canGo = depths[i]>=trial.meters && (!trial.straight || !a);
        const p = xy(a,Math.min(8,depths[i] || 0));
        line(c,[ox,oy],p,canGo?'#35786c':'#60454a',2);
        disk(c,...p,2,canGo?mint:'#a77071');
      }
      if (!missing) {
        for (let i=90;i<=270;i++) {
          const d=move.ranges[i];
          if (d<=8) disk(c,...xy(i-180,d),1.6,'#9dbccc');
        }
      }
      line(c,[ox,oy],xy(move.chosen,move.meters),amber,5);
      if (choice !== null) {
        c.setLineDash([5,3]);
        const dest = xy(choice,Math.min(8,trial.meters));
        line(c,[ox,oy],dest,mint,2.5);
        c.setLineDash([]);
        disk(c,...dest,4,mint);
      }
      if (block) {
        const x=ox-block[1]*scale,y=oy-block[0]*scale;
        disk(c,x,y,scale*.5,red);
        line(c,[x-4,y],[x+4,y],'#481b19',2);
      }
      disk(c,ox,oy,6,mint);
      c.textAlign='left';
      c.fillStyle=amber; c.fillText(tr('harness.radar.original'),2,15);
      c.fillStyle=mint; c.fillText(tr('harness.radar.trial'),2,32);
      c.textAlign='center';
      c.fillStyle='#d7edea'; c.fillText(tr('harness.radar.heading'),ox,oy+15);
      c.textAlign='right'; c.fillStyle=red;
      c.fillText(missing?tr('harness.radar.missing'):block?tr('harness.radar.block'):'',w-2,15);
    }
    function calculate() {
      const early = t < moves[0].t;
      for (const control of document.querySelectorAll('#routePanel button, #phrase')) control.disabled=early;
      if (early) {
        setTextById('baseline', tr('harness.route.waitBaseline'));
        setTextById('verdict', tr('harness.route.notChosen'));
        setTextById('why', tr('harness.route.earlyReason'));
        setTextById('tip', tr('harness.route.noSnapshot'));
        $('segment').selectedIndex=-1;
        drawRadar();
        return;
      }
      const move = moves[segment];
      const plan = parse($('phrase').value);
      const scan = [...move.ranges];
      if (missing) scan[180] = null;
      trial = plan ? {...score(scan,plan.meters,plan.straight,block),...plan} : {choice:null,depths:[]};
      const {choice,depths,meters,straight} = trial;
      const valid = depths.filter((d,i)=> d>=meters && (!straight || i===9)).length;
      const pool = straight ? 1 : 19;
      setTextById('baseline', tr('harness.baseline', {time:clock(move.t), angle:angleText(move.chosen), meters:move.meters}));
      $('verdict').classList.toggle('stop',choice===null);
      setTextById('verdict', !plan ? tr('harness.verdict.unknown') : missing ? tr('harness.verdict.missing') :
        choice===null ? tr('harness.verdict.stop') : tr('harness.verdict.trial', {angle:angleText(choice), meters}));
      const why = !plan ? tr('harness.why.unknown') :
        missing ? tr('harness.why.missing') :
        tr('harness.why.valid', {valid, pool}) + (choice===null ?
          tr('harness.why.maxCorridor', {max:(straight?depths[9]:Math.max(...depths)).toFixed(2)}) :
          tr('harness.why.chosenCorridor', {clearance:depths[9+choice/10].toFixed(2)}));
      setTextById('why', why);
      if (block) {
        const side = Math.abs(block[1])<.05 ? tr('harness.tip.side.front') :
          tr(block[1]>0?'harness.tip.side.left':'harness.tip.side.right', {offset:Math.abs(block[1]).toFixed(1)});
        setTextById('tip', tr('harness.tip.block', {distance:block[0].toFixed(1), side}));
      } else setTextById('tip', tr('harness.tip.idle'));
      put('block', block ? 'harness.block.remove' : 'harness.block.place');
      press($('block'),!!block);
      press($('missing'),missing);
      drawRadar();
    }
    function restore() {
      missing = false;
      block = null;
      phraseDefault = tr('harness.sample.explore5');
      $('phrase').value=phraseDefault;
      $('phrase').setAttribute('value', phraseDefault);
      calculate();
    }
    radar.onpointerdown = e => {
      if (t < moves[0].t) return;
      radar.setPointerCapture(e.pointerId);
      block = radarPoint(e);
      calculate();
    };
    radar.onpointermove = e => {
      if (t >= moves[0].t && radar.hasPointerCapture(e.pointerId)) {
        block=radarPoint(e);
        calculate();
      }
    };
    $('missing').onclick = () => { missing=!missing; calculate(); };
    $('block').onclick = () => { block=block?null:[2.7,0]; calculate(); };
    $('reset').onclick = restore;
    $('phrase').oninput = calculate;
    $('routePanel').addEventListener('pointerdown',pause);
    $('phrase').onkeydown = e => { if (e.key==='Enter') calculate(); };
    $('calculate').onclick = calculate;
    for (const b of document.querySelectorAll('.samples button')) {
      b.onclick = () => { $('phrase').value=b.textContent; calculate(); };
    }
    moves.forEach((move,i) => {
      const option = new Option('',i);
      $('segment').add(option);
      I18N.put(option, 'harness.segment.option', {index:String(i+1), time:clock(move.t)});
    });
    $('segment').onchange=() => {
      segment=+$('segment').value;
      jump(moves[segment].t);
      calculate();
    };

    const rebootTimes = [stations[0].t, restart[0], restart[1]];
    const recovery = [
      ['harness.recovery.done.title','harness.recovery.done.reason'],
      ['harness.recovery.interrupted.title','harness.recovery.interrupted.reason'],
      ['harness.recovery.reconcile.title','harness.recovery.reconcile.reason']
    ];
    function selectReboot(i) {
      [...$('reboot').children].forEach((b,j)=>press(b,i===j));
      if (i<0) {
        put('restartTime', 'harness.restart.waitTime');
        put('receipt', 'harness.restart.notYet');
        put('reconcile', 'harness.restart.pickTime');
        return;
      }
      put('restartTime', 'harness.restart.time', {seconds:rebootTimes[i].toFixed(2)});
      put('receipt', recovery[i][0]);
      put('reconcile', recovery[i][1]);
    }
    [...$('reboot').children].forEach((b,i)=>{ b.onclick=()=>jump(rebootTimes[i]); });
    function selectStation(i) {
      [...$('stops').children].forEach((b,j)=>press(b,i===j));
      if (i<0) {
        put('reading', 'harness.learning.idleReading');
        put('skill', 'harness.learning.idleSkill');
        put('sample', 'harness.learning.idleSample');
        return;
      }
      const s=stations[i];
      put('reading', 'harness.station.reading', {station:String(i+1), time:clock(s.t), clearance:s.clearance.toFixed(2)});
      put('skill', s.skill ? 'harness.skill.reuse' : 'harness.skill.first');
      I18N.put($('sample'), s.skill ? 'harness.station.sample.reuse' : 'harness.station.sample.first',
        {x:s.x.toFixed(2), y:s.y.toFixed(2)});
    }
    stations.forEach((s,i)=>{
      const b=button('stops','',()=>jump(s.t));
      I18N.put(b,'harness.stop',{index:String(i+1)});
    });
    for (const run of data.comparison) {
      const row=document.createElement('div');
      row.className='compare';
      const label=document.createElement('span'), value=document.createElement('strong');
      I18N.put(label, run.learning?'harness.compare.on':'harness.compare.off', {run:String(run.run)});
      I18N.put(value,'harness.compare.value',{plans:String(run.plannerCalls), reuses:String(run.skillHits)});
      const cells=document.createElement('div'), stats=document.createElement('small');
      for (let i=0;i<run.stations;i++) {
        const cell=document.createElement('i');
        if (i>=run.plannerCalls) cell.className='reuse';
        cells.append(cell);
      }
      I18N.put(stats,'harness.compare.stats',{steps:String(run.steps), seconds:run.seconds.toFixed(2)});
      row.append(label,value,cells,stats);
      $('compare').append(row);
    }

    const events = [['harness.event.understand',run.model[0]],['harness.event.loss',hold],['harness.event.recover',fixed],
      ['harness.event.restart',restart[0]],['harness.event.resume',moves[1].t],['harness.event.return',run.returnAt],['harness.event.end',duration]];
    events.forEach(([key,stamp])=>{
      const b=button('events','',()=>jump(stamp));
      I18N.put(b,key);
    });
    function update() {
      const i = trail.findLastIndex(p=>p[0]<=t);
      pose = trail[i];
      document.dispatchEvent(new CustomEvent('harness:frame',{detail:{index:i,time:pose[0],x:pose[1],y:pose[2]}}));
      const [,x,y,,loc,updates] = pose;
      put('loc', modeKey[loc]);
      put('pose', 'harness.pose', {x:x.toFixed(2), y:y.toFixed(2), updates:String(updates)});
      setText($('time'), clock(t)+' / '+clock(duration));
      $('seek').value=t;
      attr($('seek'),'aria-valuetext','harness.seek.valuetext',{seconds:t.toFixed(1)});
      const station = stations.findLastIndex(s=>s.t<=t);
      const move = moves.findLastIndex(m=>m.t<=t);
      const status = t<restart[0]?0:t<restart[1]?1:2;
      let title, reason;
      if (t<run.model[0]) {
        title=tr('harness.action.wait.title');
        reason=tr('harness.action.wait.reason');
      } else if (t<run.model[1]) {
        title=tr('harness.action.model.title');
        reason=tr('harness.action.model.reason');
      } else if (move<0) {
        title=tr('harness.action.harness.title');
        reason=tr('harness.action.harness.reason');
      } else if (loc==='GNSS_HOLD_PENDING' || loc==='INDOOR_ODOM_HOLD' || loc==='GNSS_REACQUIRING') {
        title=tr('harness.action.gnssPause',{mode:tr(modeKey[loc])});
        reason=loc==='GNSS_REACQUIRING'?tr('harness.action.reacquireReason'):tr('harness.action.holdReason');
      } else if (t>=fixed && t<fixed+2) {
        title=tr('harness.action.rtk.title');
        reason=tr('harness.action.rtk.reason');
      } else if (t>=stations[0].t && t<moves[1].t) {
        title=tr(recovery[status][0]);
        reason=tr(recovery[status][1]);
      } else if (t>=duration) {
        title=tr('harness.action.done.title');
        reason=tr('harness.action.done.reason');
      } else if (t>=run.returnAt) {
        title=tr('harness.action.return.title');
        reason=tr('harness.action.return.reason');
      } else if (station===move) {
        title=tr('harness.action.station',{station:String(station+1),
          skill:tr(stations[station].skill?'harness.action.station.reuse':'harness.action.station.first')});
        reason=tr('harness.action.station.reason',{clearance:stations[station].clearance.toFixed(2)});
      } else {
        const m=moves[move];
        title=tr('harness.action.move',{segment:String(move+1), angle:angleText(m.chosen), meters:m.meters});
        reason=t>=m.end?tr('harness.action.move.wait'):
          tr('harness.action.move.reason',{clearance:m.depths[9+m.chosen/10].toFixed(2)});
      }
      setText($('action'),title);
      setText($('fact'),title);
      setText($('proof'),reason);
      [...$('events').children].forEach((b,i)=>press(b,Math.abs(t-events[i][1])<.05));
      if (topic==='route' && segment!==move) {
        segment=move;
        $('segment').value=segment;
        calculate();
      }
      if (topic==='restart') selectReboot(station<0?-1:status);
      if (topic==='learning') selectStation(station);
      invalidate();
    }
    function pause() {
      playing=false;
      cancelAnimationFrame(animation);
      put('play', t>=duration?'harness.play.replay':'harness.play');
      attr($('play'),'aria-label','harness.play.aria.play');
    }
    function jump(stamp) { t=stamp; pause(); update(); }
    function tick(now) {
      if (!playing) return;
      t=Math.min(duration,t+clamp(now-previous,0,200)*Number($('rate').value)/1000);
      previous=now;
      update();
      if (t>=duration) pause();
      else animation=requestAnimationFrame(tick);
    }
    $('seek').max=duration;
    $('seek').oninput=()=>jump(+$('seek').value);
    $('play').onclick=()=>{
      if (playing) return pause();
      if (t>=duration) t=0;
      playing=true;
      put('play','harness.play.pause');
      attr($('play'),'aria-label','harness.play.aria.pause');
      previous=performance.now();
      animation=requestAnimationFrame(tick);
    };
    document.addEventListener('visibilitychange',()=>{ if (document.hidden) pause(); });
    document.addEventListener('edge:langchange',()=>{
      const nextDefault=tr('harness.sample.explore5');
      if ($('phrase').value===phraseDefault) $('phrase').value=nextDefault;
      phraseDefault=nextDefault;
      $('phrase').setAttribute('value', phraseDefault);
      update();
      if (topic==='route') calculate();
    });
    function open() {
      topic=['restart','learning'].includes(location.hash.slice(1))?location.hash.slice(1):'route';
      document.body.dataset.topic=topic;
      for (const link of document.querySelectorAll('.topics a')) {
        const key=link.hash.slice(1);
        $(key+'Panel').hidden=key!==topic;
        if (key===topic) link.setAttribute('aria-current','page');
        else link.removeAttribute('aria-current');
      }
      resetView();
      segment=5;
      $('segment').value=segment;
      t=duration;
      restore();
      jump(topic==='restart'?restart[1]:topic==='learning'?stations[1].t:
        location.hash==='#route'?moves[5].t:duration);
    }
    window.addEventListener('hashchange',open);
    open();
    if(new URLSearchParams(location.search).get('view')==='follow') {
      jump(stations[1].t);
      $('chase').click();
      if(!matchMedia('(prefers-reduced-motion: reduce)').matches) $('play').click();
    }
    const resize = new ResizeObserver(()=>{ invalidate(); drawRadar(); });
    resize.observe(map);
    resize.observe(radar);
  }
})();
