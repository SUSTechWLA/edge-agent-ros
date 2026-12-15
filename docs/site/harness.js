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
    const match = /^(自主探索|直行)\s*(\d+(?:\.\d+)?)\s*(?:米|m)[。！!]?$/u.exec(text.trim());
    if (!match || +match[2] < .2 || +match[2] > 20) return null;
    return {meters:+match[2], straight:match[1] === '直行'};
  }
  globalThis.HarnessLab = {score, parse};
  if (typeof document === 'undefined') return;
  const $ = id => document.getElementById(id);
  const mint = '#79f4d4', amber = '#ffc06c', red = '#ff917e';
  const mode = {RTK_ALIGNING_YAW:'航向对齐', RTK_FIXED:'RTK 固定解', GNSS_HOLD_PENDING:'固定解丢失',
    INDOOR_ODOM_HOLD:'雷达惯性里程计维持', GNSS_REACQUIRING:'重新确认固定解'};
  const angleText = a => a === 0 ? '直行' : (a > 0 ? '左转 ' : '右转 ') + Math.abs(a) + '°';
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
    $('error').textContent = '观测数据缺失或版本不一致，已停止试算。请刷新页面或查看下方实验记录。';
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
    let frame, depths;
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
      $('cloudCount').textContent = count.toLocaleString('en-US') + ' 个彩色体素';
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
        c.fillText('等待第一份选路快照',ox,oy/2);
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
      c.fillStyle=amber; c.fillText('━ 原选',2,15);
      c.fillStyle=mint; c.fillText('┄ 试算',2,32);
      c.textAlign='center';
      c.fillStyle='#d7edea'; c.fillText('车头 ↑',ox,oy+15);
      c.textAlign='right'; c.fillStyle=red;
      c.fillText(missing?'测距缺失':block?'● 路障':'',w-2,15);
    }
    function calculate() {
      const early = t < moves[0].t;
      for (const control of document.querySelectorAll('#routePanel button, #phrase')) control.disabled=early;
      if (early) {
        $('baseline').textContent='等待原始观测';
        $('verdict').textContent='尚未选路';
        $('why').textContent='播放至第 8 秒或选择一个路段再试。';
        $('tip').textContent='选路前没有可用的快照。';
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
      $('baseline').textContent = '原选 · '+clock(move.t)+' · '+angleText(move.chosen)+' · '+move.meters+' 米';
      $('verdict').classList.toggle('stop',choice===null);
      $('verdict').textContent = !plan ? '未识别指令' : missing ? '拒绝执行 · 缺测' :
        choice===null ? '停下 · 净空不足' : '试算 · '+angleText(choice)+' · '+meters+' 米';
      $('why').textContent = !plan ? '请输入“自主探索5米”或“直行2米”等距离指令。' :
        missing ? '正前方少了一个测距值。未知空间不能当作空地。' :
        valid+' / '+pool+' 个方向可走。'+(choice===null ?
          '可用走廊最长 '+(straight?depths[9]:Math.max(...depths)).toFixed(2)+' 米。' :
          '所选走廊可走 '+depths[9+choice/10].toFixed(2)+' 米，兼顾余量与转角。');
      $('tip').textContent = block ? '路障在前方 '+block[0].toFixed(1)+' 米，'+(Math.abs(block[1])<.05?'正对车头':(block[1]>0?'偏左 ':'偏右 ')+Math.abs(block[1]).toFixed(1)+' 米')+'。拖动可换位置。' : '在雷达图上点按或拖动路障，观察哪条路还能走。';
      $('block').textContent = block ? '移除路障' : '放置路障';
      press($('block'),!!block);
      press($('missing'),missing);
      drawRadar();
    }
    function restore() {
      missing = false;
      block = null;
      $('phrase').value='自主探索5米';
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
    moves.forEach((move,i) => $('segment').add(new Option('第 '+(i+1)+' 段 · '+clock(move.t),i)));
    $('segment').onchange=() => {
      segment=+$('segment').value;
      jump(moves[segment].t);
      calculate();
    };

    const rebootTimes = [stations[0].t, restart[0], restart[1]];
    const recovery = [
      ['子任务已完成','第一站已经读完位置和净空。父任务的第 4 步仍在等待回执。'],
      ['两个 Agent 同时中断','首段已经执行，不能因等待超时重新发出移动指令。底层服务继续采样。'],
      ['按原操作核对回执','恢复任务记录并匹配原操作。沿用第一次读数，接下来从第二段继续。']
    ];
    function selectReboot(i) {
      [...$('reboot').children].forEach((b,j)=>press(b,i===j));
      if (i<0) {
        $('restartTime').textContent='等待首站';
        $('receipt').textContent='尚未到达中断窗口';
        $('reconcile').textContent='点选上方时刻核对中断前后的回执。';
        return;
      }
      $('restartTime').textContent='记录时间 +'+rebootTimes[i].toFixed(2)+' 秒';
      [$('receipt').textContent,$('reconcile').textContent]=recovery[i];
    }
    [...$('reboot').children].forEach((b,i)=>{ b.onclick=()=>jump(rebootTimes[i]); });
    function selectStation(i) {
      [...$('stops').children].forEach((b,j)=>press(b,i===j));
      if (i<0) {
        $('reading').textContent='等待观测';
        $('skill').textContent='尚未到达第一站';
        $('sample').textContent='选择站点可跳到对应的读数。';
        return;
      }
      const s=stations[i];
      $('reading').textContent = '第 '+(i+1)+' 站 · '+clock(s.t)+' · 前向净空 '+s.clearance.toFixed(2)+' 米';
      $('skill').textContent=s.skill?'复用观测技能':'首次规划并保存技能';
      $('sample').textContent='本机坐标 ('+s.x.toFixed(2)+', '+s.y.toFixed(2)+') 米。'+
        (s.skill?'复用读取方法，位置与净空仍由本次传感器给出。':'分别读取位置与净空，通过验收后保存读取方法。');
    }
    stations.forEach((s,i)=>button('stops','站 '+(i+1),()=>jump(s.t)));
    for (const run of data.comparison) {
      const row=document.createElement('div');
      row.className='compare';
      const label=document.createElement('span'), value=document.createElement('strong');
      label.textContent=(run.learning?'开启':'关闭')+' · '+run.run;
      value.textContent=run.plannerCalls+' 次规划   '+run.skillHits+' 次复用';
      const cells=document.createElement('div'), stats=document.createElement('small');
      for (let i=0;i<run.stations;i++) {
        const cell=document.createElement('i');
        if (i>=run.plannerCalls) cell.className='reuse';
        cells.append(cell);
      }
      stats.textContent=run.steps+' 步 · '+run.seconds.toFixed(2)+' 秒 · 12 次读数';
      row.append(label,value,cells,stats);
      $('compare').append(row);
    }

    const events = [['理解指令',run.model[0]],['失去固定解',hold],['恢复定位',fixed],
      ['强制重启',restart[0]],['继续探路',moves[1].t],['转身返航',run.returnAt],['终点',duration]];
    events.forEach(([text,stamp])=>button('events',text,()=>jump(stamp)));
    function update() {
      const i = trail.findLastIndex(p=>p[0]<=t);
      pose = trail[i];
      document.dispatchEvent(new CustomEvent('harness:frame',{detail:{index:i,time:pose[0],x:pose[1],y:pose[2]}}));
      const [,x,y,,loc,updates] = pose;
      $('loc').textContent = mode[loc];
      $('pose').textContent='x '+x.toFixed(2)+' m  ·  y '+y.toFixed(2)+' m  ·  GNSS 更新 '+updates;
      $('time').textContent = clock(t)+' / '+clock(duration);
      $('seek').value=t;
      $('seek').setAttribute('aria-valuetext',t.toFixed(1)+' 秒');
      const station = stations.findLastIndex(s=>s.t<=t);
      const move = moves.findLastIndex(m=>m.t<=t);
      const status = t<restart[0]?0:t<restart[1]?1:2;
      let title, reason;
      if (t<run.model[0]) {
        title='等待指令';
        reason='端侧只接收自身传感器和状态。没有预置目的地或全局路线。';
      } else if (t<run.model[1]) {
        title='本地模型理解口语';
        reason='整轮只调用一次模型。端侧校验候选动作、距离与观测要求。';
      } else if (move<0) {
        title='Harness 接管执行';
        reason='保存起点，检查云台和双夹爪。后续选路只读本机扫描与里程计。';
      } else if (loc==='GNSS_HOLD_PENDING' || loc==='INDOOR_ODOM_HOLD' || loc==='GNSS_REACQUIRING') {
        title=mode[loc]+' · GNSS 更新暂停';
        reason=loc==='GNSS_REACQUIRING'?'重新收到固定解，等待确认后再参与融合。':'保留连续的局部里程计，避免使用不可靠的卫星定位修正。';
      } else if (t>=fixed && t<fixed+2) {
        title='重新接受 RTK 更新';
        reason='模拟失去固定解 4 秒后，定位模块重新确认观测，恢复融合。';
      } else if (t>=stations[0].t && t<moves[1].t) {
        [title,reason]=recovery[status];
      } else if (t>=duration) {
        title='六站完成 · 返回起点';
        reason='Harness 核对 6 个观测子任务与 7 段运动。仿真独立评分为 59.89 米，终点位置偏差 1.22 厘米。';
      } else if (t>=run.returnAt) {
        title='沿自己的轨迹返航';
        reason='从本机记录的去程轨迹生成返程参考线，途中继续检查局部测距。';
      } else if (station===move) {
        title='第 '+(station+1)+' 站 · '+(stations[station].skill?'复用观测技能':'首次观测');
        reason='读取当下位置与前向净空，测得 '+stations[station].clearance.toFixed(2)+' 米。';
      } else {
        const m=moves[move];
        title='第 '+(move+1)+' 段 · '+angleText(m.chosen)+' · '+m.meters+' 米';
        reason=t>=m.end?'已停稳，等待本次观测结果。':'Harness 从 19 个方向检查通行宽度，选中的走廊可走 '+m.depths[9+m.chosen/10].toFixed(2)+' 米。由 ROS 网关执行。';
      }
      $('action').textContent=title;
      $('fact').textContent=title;
      $('proof').textContent=reason;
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
      $('play').textContent=t>=duration?'▶ 重播':'▶ 播放';
      $('play').setAttribute('aria-label','播放');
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
      $('play').textContent='Ⅱ 暂停';
      $('play').setAttribute('aria-label','暂停');
      previous=performance.now();
      animation=requestAnimationFrame(tick);
    };
    document.addEventListener('visibilitychange',()=>{ if (document.hidden) pause(); });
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
