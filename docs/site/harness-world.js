// SDD-137. Read-only observer. One-way synchronization from the player, including the odometry reading for comparison.
(() => {
  'use strict';
  const I18N=window.EdgeI18N;
  const tr=(key,vars)=>I18N.t(key,vars);
  const $=id=>document.getElementById(id);
  const status=key=>{
    const el=$('observerStatus');
    if(key){ I18N.put(el,key); el.hidden=false; return; }
    el.removeAttribute('data-i18n'); el.removeAttribute('data-i18n-vars');
    if(el.textContent!=='')el.textContent='';
    el.hidden=true;
  };
  const record=window.HARNESS_OBSERVER;
  const map=$('atlas'),scene=$('scene'),image=new Image();
  const rad=Math.PI/180,clamp=(n,a,b)=>Math.min(b,Math.max(a,n));
  const press=(id,v)=>$(id).setAttribute('aria-pressed',String(v));
  let localX=0,localY=0,index=0,beams=true,mode='map',render,loading,scan;
  let zoom=1,cx=15,cy=0,scale,angle=.62,pitch=.52,radius=3.65;
  const setLayout=layout=>{
    $('views').dataset.layout=layout;
    for(const el of $('layout').children)el.setAttribute('aria-pressed',String(el.dataset.layout===layout));
  };
  function fail() {
    $('layout').hidden=$('globalView').hidden=$('telemetry').hidden=true;
    setLayout('local');
    status('harness.world.status.fail');
  }
  try {
    scan=new DataView(Uint8Array.from(atob(record.scans),c=>c.charCodeAt(0)).buffer);
    if(record.v!==1||record.world.length!==1337||scan.byteLength!==record.world.length*180||
       record.joints.length!==268)throw Error('Observer mismatch');
  }catch{fail();return}

  // A sweep spans 95 ms. Approximate each packet using previous and current world poses.
  function endpoints(i) {
    if(!beams)return [];
    const row=record.world[i],prev=record.world[Math.max(i-1,0)];
    const [t,x,y,yaw]=row,points=[];
    const turn=Math.atan2(Math.sin(yaw-prev[3]),Math.cos(yaw-prev[3]));
    for(let k=0;k<90;k++){
      const distance=scan.getUint16((i*90+k)*2,true)/100;
      if(!distance)continue;
      const deg=(4*k+180)%360;
      const fraction=i?Math.min(1,(95-5*Math.floor(deg/18))/1000/(t-prev[0])):0;
      const a=yaw-turn*fraction;
      const u=x-(x-prev[1])*fraction-.011*Math.cos(a)+.02329*Math.sin(a);
      const v=y-(y-prev[2])*fraction-.011*Math.sin(a)-.02329*Math.cos(a);
      points.push([u+distance*Math.cos(a+deg*rad),v+distance*Math.sin(a+deg*rad)]);
    }
    return points;
  }

  function overhead(row,hits) {
    const ratio=Math.min(devicePixelRatio,2),w=map.clientWidth,h=map.clientHeight;
    if(!w||!h)return;
    if(map.width!==Math.round(w*ratio)||map.height!==Math.round(h*ratio)){
      map.width=Math.round(w*ratio);map.height=Math.round(h*ratio);
    }
    const c=map.getContext('2d');
    c.setTransform(ratio,0,0,ratio,0,0);
    scale=Math.min(w/43,h/23)*zoom;
    const X=x=>w/2+scale*(x-cx),Y=y=>h/2-scale*(y-cy);
    const [,x,y,a]=row,u=X(x),v=Y(y);
    c.fillStyle='#081720';c.fillRect(0,0,w,h);
    c.drawImage(image,X(-28),Y(24),86*scale,48*scale);
    c.fillStyle='#081d3233';c.fillRect(0,0,w,h);
    c.lineWidth=1;
    for(const [hx,hy] of hits){
      c.beginPath();c.moveTo(u,v);c.lineTo(X(hx),Y(hy));
      c.strokeStyle='#2dffcd3d';c.stroke();
      c.fillStyle='#37ffe1';c.fillRect(X(hx)-1.4,Y(hy)-1.4,3,3);
    }
    c.beginPath();
    for(let j=0;j<=index;j++){
      const [,px,py]=record.world[j];
      c.lineTo(X(px),Y(py));
    }
    c.lineWidth=5;c.strokeStyle='#1a1b21b3';c.stroke();
    c.lineWidth=2.7;c.strokeStyle='#ffc06c';c.stroke();
    c.fillStyle='#f7bd69';c.beginPath();c.arc(X(0),Y(0),5,0,Math.PI*2);c.fill();
    c.save();
    c.translate(u,v);c.rotate(-a);
    c.fillStyle='#07212a';c.strokeStyle='#6dffe1';c.lineWidth=2;
    c.beginPath();c.arc(0,0,13,0,2*Math.PI);c.fill();c.stroke();
    c.fillStyle='#7bffdc';
    c.beginPath();c.moveTo(21,0);c.lineTo(11,6);c.lineTo(11,-6);c.fill();
    c.fillStyle='#fff';c.fillRect(-7,-6,13,12);
    c.fillStyle='#166673';c.fillRect(-5,-4,5,8);
    c.fillStyle='#ffb85e';c.fillRect(3,-8,5,4);c.fillRect(3,4,5,4);c.restore();
    const bar=scale>16?2:5;
    c.strokeStyle='#fff';c.lineWidth=2;c.beginPath();
    c.moveTo(14,h-14);c.lineTo(14+bar*scale,h-14);c.stroke();
    c.fillStyle='#fff';c.font='12px monospace';c.fillText(bar+' m',14,h-20);
  }

  function draw() {
    if($('globalView').hidden)return;
    const row=record.world[index],hits=endpoints(index);
    const diff=100*Math.hypot(row[1]-localX,row[2]-localY);
    I18N.put($('telemetry'),'harness.world.telemetry',{diff:diff.toFixed(2),spin:(row[5]/rad).toFixed(1),contact:String(row[7])});
    if($('views').dataset.layout==='local')return;
    $('worldState').textContent=Math.abs(row[4]).toFixed(2)+' m/s · '+row[6].toFixed(1)+' m';
    const caption=(beams?tr('harness.world.caption.scan'):'')+
      (mode==='map'?tr('harness.world.caption.map'):tr('harness.world.caption.scene'));
    if($('worldCaption').textContent!==caption)$('worldCaption').textContent=caption;
    if(mode==='map')overhead(row,hits);
    else render(index,angle,pitch,radius,hits);
  }
  function choose(next) {
    mode=next;
    scene.hidden=mode==='map';map.hidden=!scene.hidden;
    press('chase',mode==='3d');press('overview',mode==='map');
    draw();
  }
  function loadScene() {
    if(window.HarnessScene)return Promise.resolve();
    return new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.onload=resolve;script.onerror=reject;
      script.src='harness-scene.js';
      document.head.appendChild(script);
    });
  }
  function fallback(){
    choose('map');
    status('harness.world.status.fallback');
    $('chase').disabled=true;
  }
  $('chase').onclick=async()=>{
    if(render)return choose('3d');
    if(loading)return;
    loading=true;
    I18N.put($('chase'),'harness.world.chase.loading');
    status('harness.world.status.loading');
    try{
      await loadScene();
      render=await window.HarnessScene.create(scene,record);
      status('');
      choose('3d');
    }catch(error){console.warn(error.message);fallback()}
    finally{loading=false;I18N.put($('chase'),'harness.world.chase')}
  };
  scene.onwebglcontextlost=fallback;
  $('overview').onclick=()=>choose('map');
  $('beams').onclick=()=>{beams=!beams;press('beams',beams);draw()};
  $('globalReset').onclick=()=>{zoom=1;cx=15;cy=0;angle=.62;pitch=.52;radius=3.65;draw()};
  function magnify(f){
    if(mode==='map')zoom=clamp(zoom*f,.5,5);
    else radius=clamp(radius/f,1.7,18);
    draw();
  }
  $('globalPlus').onclick=()=>magnify(1.25);
  $('globalMinus').onclick=()=>magnify(.8);
  for(const canvas of [scene,map]){
    const move=(dx,dy)=>{
      if(mode==='map'){
        cx=clamp(cx-dx/scale,-28,58);cy=clamp(cy+dy/scale,-24,24);
      }else{
        angle-=dx*.009;pitch=clamp(pitch+dy*.009,.12,1.52);
      }
      draw();
    };
    let start;
    canvas.onpointerdown=e=>{canvas.setPointerCapture(e.pointerId);start=[e.clientX,e.clientY]};
    canvas.onpointermove=e=>{
      if(!canvas.hasPointerCapture(e.pointerId))return;
      move(e.clientX-start[0],e.clientY-start[1]);
      start=[e.clientX,e.clientY];
    };
    canvas.onwheel=e=>{e.preventDefault();magnify(e.deltaY>0?.88:1/.88)};
    canvas.onkeydown=e=>{
      if(!e.key.startsWith('Arrow'))return;
      e.preventDefault();
      move(({ArrowLeft:-20,ArrowRight:20}[e.key]||0),({ArrowUp:-20,ArrowDown:20}[e.key]||0));
    };
  }
  for(const b of $('layout').children)b.onclick=()=>{setLayout(b.dataset.layout);draw()};
  document.addEventListener('edge:langchange',()=>{if(!$('globalView').hidden)draw()});
  let valid=true;
  document.addEventListener('harness:frame',e=>{
    const n=e.detail.index;
    if(record.world[n]?.[0]!==e.detail.time){valid=false;fail();return}
    localX=e.detail.x;localY=e.detail.y;
    index=n;
    draw();
  });
  image.onerror=fail;
  image.onload=()=>{
    if(!valid||image.naturalWidth!==2580||image.naturalHeight!==1440)return fail();
    $('layout').hidden=$('globalView').hidden=$('telemetry').hidden=false;
    setLayout('both');
    const resize=new ResizeObserver(draw);
    resize.observe(map);resize.observe(scene);
    draw();
  };
  image.src='harness-overview.webp';
})();
