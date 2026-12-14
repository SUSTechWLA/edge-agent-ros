// SDD-124, 126. Run at repository root with Playwright. Default: directly open the
// offline player. --live checks Pages. --full-mission also plays through both orders.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const live=process.argv.includes('--live');
const all=process.argv.includes('--full-mission');
const player=live?'https://sustechwla.github.io/edge-agent-ros/player/index.html':
  pathToFileURL(path.resolve('docs/site/player/index.html')).href;
const out='.ci-results/showcase/'+(live?'live':'test')+'-perception-';
fs.mkdirSync(path.dirname(out),{recursive:true});
const source=fs.readFileSync('docs/evidence/sdd126/mission.json','utf8').replaceAll('\r\n','\n');
// The browser serializes -0 to 0 in the trace. Verify the original bytes separately on download.
const run=JSON.parse(source,(_,value)=>Object.is(value,-0)?0:value);
const eyes=require('../docs/evidence/sdd126/eyes.json');
const frustum=require('../docs/evidence/sdd126/frustum.json');
const chapters=['plan','detour','touch','resume','skill','reuse','report'];
const frameOf=id=>Math.round(run.events.find(e=>e.id===id).t/run.dt);
const video='#rgbEyes video';

async function synced(page,n){
  // Use the actual decoded video instead of a timestamp label.
  await page.waitForFunction(({n,t,video})=>{
    const v=document.querySelector(video);
    return +document.querySelector('#rgbSeek').value===n&&document.querySelector('#rgbLoading').hidden&&
      v?.currentSrc.endsWith('/media/survey-126.mp4')&&
      !v.error&&!v.seeking&&v.readyState>=2&&Math.abs(v.currentTime-t)<.055;
  },{n,t:n*run.dt,video},{timeout:30000});
  const event=run.events.findLast(e=>e.t<=n*run.dt+1e-6);
  assert.equal(await page.innerText('#rgbTitle'),event.title,'Title at frame '+n);
  const trace=JSON.parse(await page.textContent('#rgbTrace'));
  assert.deepEqual(trace.event,event,'Trace at frame '+n);
  const p=frustum.samples[n];
  assert.equal(trace.front.frame,n);
  assert.deepEqual(trace.front.camera,p.slice(0,3));
  assert.deepEqual(trace.front.forward,p.slice(3,6));
  assert.deepEqual(trace.front.corners.flat(),p.slice(6));
  assert.equal(await page.textContent('#rgbNow'),'#'+n+'  /  '+(n/10).toFixed(1)+' s');
  const hits=trace.rays_m.filter(v=>v!==null);
  assert.equal(await page.textContent('#rgbNear'),hits.length?Math.min(...hits).toFixed(2):'—');
  assert.deepEqual(trace.sample,run.samples[n]);
  assert.deepEqual(trace.rays_m,run.perception[n][0]);
  assert.deepEqual(trace.joints_rad,run.perception[n][1]);
  assert.equal(await page.textContent('#rgbSpeed'),run.samples[n][2].toFixed(2));
  assert.equal(await page.textContent('#rgbOrder'),n>=frameOf('reuse')?run.followup:run.proposal.order);
  assert.equal(await page.textContent('#rgbNote'),event.note);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+page.url());
}

async function pixels(locator){
  // Read what the browser presented. Drawing a file:// video onto a canvas
  // directly can taint it, and WebGL clears the buffer after presentation.
  const encoded=(await locator.screenshot({type:'jpeg',quality:90})).toString('base64');
  return locator.page().evaluate(async data=>{
    const bitmap=await createImageBitmap(new Blob([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],{type:'image/jpeg'}));
    const canvas=document.createElement('canvas');
    canvas.width=96;canvas.height=54;
    const ctx=canvas.getContext('2d');
    ctx.drawImage(bitmap,0,0,96,54);
    bitmap.close();
    return Array.from(ctx.getImageData(0,0,96,54).data);
  },encoded);
}

function different(a,b,what,rect=[0,0,96,54]){
  const [x,y,w,h]=rect;
  let changed=0;
  for(let j=y;j<y+h;j++)for(let i=x;i<x+w;i++){
    const p=4*(j*96+i);
    if(Math.abs(a[p]-b[p])+Math.abs(a[p+1]-b[p+1])+Math.abs(a[p+2]-b[p+2])>36)changed++;
  }
  assert(changed>w*h*.03,what+' has only '+changed+' changed pixels');
}

async function drag(page,locator,from,to){
  await locator.scrollIntoViewIfNeeded();
  const {x,y,width,height}=await locator.boundingBox();
  await page.mouse.move(x+width*from,y+height/2);
  await page.mouse.down();
  await page.mouse.move(x+width*to,y+height/2,{steps:6});
  await page.mouse.up();
}

async function lastFrame(page){
  // Force the media clock past the last frame in a single task, before the
  // next animation frame. A 229.0 s container has its last sample at 228.9 s.
  const last=run.samples.length-1;
  await page.locator('#rgbSeek').fill(String(last-3));
  await synced(page,last-3);
  await page.evaluate(selector=>{
    document.querySelector('#rgbPlay').click();
    const v=document.querySelector(selector);
    v.currentTime=v.duration;
  },video);
  await synced(page,last);
  assert.equal(new URL(page.url()).hash,'#perception-v2@'+last);
  await page.click('#rgbPlay');
  await page.waitForFunction(()=>+document.querySelector('#rgbSeek').value<20);
  await page.click('#rgbPlay');
  await page.locator('#rgbSeek').fill('0');
  await synced(page,0);
}

async function playBothOrders(page){
  await page.locator('#rgbSeek').fill('0');
  await synced(page,0);
  await page.selectOption('#rgbRate','4');
  await page.click('#rgbPlay');
  const events=await page.evaluate(async selector=>{
    const v=document.querySelector(selector),seen=new Set(),deadline=performance.now()+110000;
    while(performance.now()<deadline){
      seen.add(JSON.parse(document.querySelector('#rgbTrace').textContent).event.id);
      const seek=document.querySelector('#rgbSeek');
      if(v.ended||v.error||(v.paused&&seek.value===seek.max))break;
      await new Promise(resolve=>setTimeout(resolve,40));
    }
    return [...seen];
  },video);
  assert.deepEqual(events,run.events.map(e=>e.id));
  await synced(page,run.samples.length-1);
  console.log('Both orders played on one clock, '+events.length+' events in order');
}

async function missingVideo(browser){
  const page=await browser.newPage({viewport:{width:414,height:810}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const base='https://replay.invalid/player/';
  let missing=false;
  // A private intercepted origin permits a reproducible video failure without
  // renaming files or modifying the shipping page. No requests go to a server.
  await page.route('**/*',route=>{
    const url=route.request().url();
    if(url===base+'index.html'||url===base+'field.js?v=126'){
      return route.fulfill({path:'docs/site/player/'+url.slice(base.length).split('?')[0]});
    }
    if(url===base+'media/survey-126.mp4')missing=true;
    else errors.push(url);
    return route.abort();
  });
  await page.goto(base+'index.html#mission-practice');
  await page.waitForFunction(()=>document.querySelector('#rgbLoading').textContent.includes('相机不可用'));
  assert(missing);
  assert(await page.isVisible('#rgbLoading'));
  assert.equal(await page.inputValue('#rgbSeek'),String(frameOf('repair')));
  assert.equal(await page.isVisible('#toPractice'),true);
  assert.equal(JSON.parse(await page.textContent('#rgbTrace')).event.id,'repair');
  await page.locator('#rgbSeek').fill(String(frameOf('touch')));
  await page.click('#rgbPlay');
  await page.waitForFunction(n=>+document.querySelector('#rgbSeek').value>=n,frameOf('repair'));
  await page.click('#rgbPlay');
  assert.equal(JSON.parse(await page.textContent('#rgbTrace')).event.id,'repair');
  assert(await page.isVisible('#rgbLoading'));
  await page.screenshot({path:out+'missing-video.png',fullPage:true});
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('Missing video: playback and trace remained available');
}

async function practiceLinks(page,shot){
  const task=require('../docs/evidence/sdd122/mission.json');
  const stage=task.stages.find(e=>e.id==='practice');
  async function only(id) {
    assert.deepEqual(await page.locator('.modes [aria-pressed="true"]').evaluateAll(items=>items.map(b=>b.id)),[id]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  }
  async function recovery(){
    await synced(page,frameOf('repair'));
    assert.equal(new URL(page.url()).hash,'#perception-repair');
    await only('explore');
    assert.equal(await page.locator('#media video').count(),0);
    assert(await page.isVisible('#toPractice'));
    assert.match(await page.innerText('#rgbOrigin'),/连续仿真/);
    assert.match(await page.innerText('#rgbOrigin'),/重拍/);
    await page.waitForFunction(()=>document.querySelector('#rgbSource').textContent.includes('实采 LAS'));
  }
  async function practice(id){
    await page.waitForFunction(run=>!document.querySelector('#brief').hidden&&document.querySelector('#practiceRun').value===run,id);
    await only('mission');
    assert.equal(await page.locator(video).count(),0);
    assert.equal(await page.isVisible('#perception'),false);
    assert.match(await page.innerText('#experimentOrigin'),/独立实验/);
    assert.equal(await page.textContent('#order'),task.order);
    const row=task.records[id];
    assert.equal(JSON.parse(await page.locator('#evidence pre').last().textContent()).run_id,id);
    assert.match(await page.innerText('#practiceStatus'),new RegExp(id));
    if(id===stage.run_id){
      await page.waitForFunction(run=>{
        const v=document.querySelector('#media video');
        return v?.currentSrc.endsWith('/media/'+run+'.mp4')&&!v.seeking&&v.readyState>=2;
      },id);
      assert(await page.isVisible('#map'));
      assert.equal(await page.isVisible('#practiceResult'),false);
    }else{
      assert.equal(await page.locator('#media video').count(),0);
      assert.equal(await page.isVisible('#footage'),false);
      assert.equal(await page.isVisible('#overview'),false);
      assert.match(await page.innerText('#practiceStatus'),/未收录影像/);
      const result=await page.innerText('#practiceResult');
      assert(result.includes('闭爪接触 '+row.grip_contacts+' / 2 指'));
      assert(result.includes(row.success?'落位偏差 '+row.position_error_mm.toFixed(2)+' mm':'抓持丢失'));
      assert.match(result,/0 mm 组通过 0 \/ 4，5 mm 组通过 4 \/ 4/);
    }
  }
  await page.goto('about:blank');
  await page.goto(player+'#mission-practice',{timeout:60000});
  await recovery();await shot('repair');
  await page.click('#toPractice');
  await practice(stage.run_id);
  assert.equal(new URL(page.url()).hash,'#experiment-practice');
  await shot('experiment');
  for(const id of stage.run_ids){
    await page.selectOption('#practiceRun',id);
    await practice(id);
    assert.equal(new URL(page.url()).hash,'#experiment-practice/'+id);
  }
  await page.goBack();await recovery();
  await page.goForward();await practice(stage.run_ids.at(-1));
  await page.goto(player+'#mission-practice/'+stage.run_ids[0],{timeout:60000});
  await practice(stage.run_ids[0]);
  assert.equal(new URL(page.url()).hash,'#experiment-practice/'+stage.run_ids[0]);
  await page.reload({timeout:60000});await practice(stage.run_ids[0]);
  await page.click('#receiptTitle');
  assert(await page.isVisible('#evidence'));
  await shot('receipt');
  await page.goto(player+'#mission-practice/source-direct-0',{timeout:60000});
  await page.waitForFunction(()=>location.hash==='#experiment-start');
  assert.equal(await page.isVisible('#practicePicker'),false);
  await page.click('#toRecovery');await recovery();
  await page.goto(player+'#mission-practice/'+stage.run_id,{timeout:60000});await practice(stage.run_id);
  await page.click('#explore');await synced(page,frameOf('repair'));
  await only('explore');
}

async function registeredView(page,canvas,shot,desktop){
  // The original bookmark is 4.6 s after the recovery observation, not the
  // same frame number in the rerun. Verify the displayed state and video.
  await page.goto(player+'#perception@482',{timeout:60000});
  await synced(page,446);
  assert.equal(new URL(page.url()).hash,'#perception-v2@446');
  assert.equal(await page.innerText('#rgbContext'),'旧链接 48.2 s → 同阶段 44.6 s');
  assert.equal(await page.innerText('#rgbTool'),'广场 · 对齐');
  assert.match(await page.innerText('#rgbVision'),/40\.0 s · 4\.6 s 前/);
  assert.match(await page.innerText('#rgbLensSource'),/LAS 重建/);
  assert(await page.isVisible('#rgbFoot'));
  assert.match(await page.textContent('#rgbFrame'),/^已走 /);
  await shot('registered');
  if(desktop){
    const data=await pixels(page.locator(video));
    // Sample the yellow road hatch and the red workpiece in the front tile.
    // The old grey-box render cannot satisfy the first condition.
    let yellow=0,red=0;
    for(let y=16;y<=24;y++)for(let x=18;x<=46;x++){
      const i=4*(y*96+x),r=data[i],g=data[i+1],b=data[i+2];
      if(x<29&&r-b>30&&g-b>20)yellow++;
      if(x>=42&&r-g>60)red++;
    }
    assert(yellow>60&&red>=3,'Missing road / cargo: '+yellow+' / '+red);
  }
  const head=page.locator('button[data-lens="head"]');
  const tile=await head.boundingBox();
  await head.click();
  await synced(page,446);
  const lens=await page.locator('.rgb-lens').boundingBox();
  assert(lens.width>tile.width*1.25&&Math.abs(lens.width/lens.height-4/3)<.01);
  assert(await canvas.isVisible());
  await shot('front');
  if(desktop){
    const viewport=page.viewportSize();
    for(const width of [320,390,801,960,1024,1440]){
      await page.setViewportSize({...viewport,width});
      assert(await page.evaluate(()=>
        document.querySelector('.rgb-hud').getBoundingClientRect().right<
          document.querySelector('.rgb-tools').getBoundingClientRect().left&&
          document.documentElement.scrollWidth<=innerWidth),'Map controls overlap at '+width);
    }
    await page.setViewportSize(viewport);
  }
  await page.keyboard.press('Escape');
  assert.equal(await page.getAttribute('.rgb-lens','data-lens'),'all');
  const local=await pixels(canvas);
  await page.click('#rgbWide');
  await page.waitForSelector('#rgbWide[aria-pressed="true"]');
  await synced(page,446);
  different(local,await pixels(canvas),'Entire survey');
  assert.equal(await page.textContent('#rgbSource'),'全场 · 409 × 427 m');
  assert.equal(await page.isVisible('#rgbFrame'),false);
  await shot('wide');
  await page.click('#rgbFollow');
  assert.equal(await page.getAttribute('#rgbWide','aria-pressed'),'false');
  assert(await page.isVisible('#rgbFoot'));
}

async function verify(browser,width,height,hash,fallback=false){
  const desktop=width===1440;
  const page=await browser.newPage({viewport:{width,height}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',res=>{if(res.status()>=400)errors.push(res.url()+' '+res.status())});
  page.on('request',req=>{
    if(/^https?:/.test(req.url())&&(!live||!req.url().startsWith(new URL('./',player).href)))errors.push(req.url());
  });
  if(fallback)await page.addInitScript(()=>{
    const original=HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext=function(type,...opts){
      if(type==='webgl2'||type==='webgl')return null;
      return original.call(this,type,...opts);
    };
  });
  const file=out+width;
  const shot=async suffix=>{
    await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}));
    await page.screenshot({path:file+'-'+suffix+'.png',fullPage:true});
  };
  await page.goto(player+hash,{timeout:60000});
  const first=hash==='#perception-detour'?frameOf('detour'):0;
  await synced(page,first);
  assert.equal(new URL(page.url()).hash,first?hash:'#perception');
  assert.equal(await page.getAttribute('#explore','aria-pressed'),'true');
  assert(await page.isVisible('#perception'));
  assert.equal(await page.isVisible('#continuous'),false);
  await page.waitForFunction(()=>document.querySelector('#rgbSource').textContent.includes('实采 LAS'));
  await page.waitForSelector(fallback?'#flatScene':'#rgbScene');
  assert.equal(await page.isVisible('#rgbScene'),!fallback);
  assert.equal(await page.isVisible('#flatScene'),fallback);
  assert.deepEqual(await page.locator(video).evaluate(v=>[v.videoWidth,v.videoHeight]),eyes.dimensions);
  assert.equal(+await page.getAttribute('#rgbSeek','max'),run.samples.length-1);
  const canvas=page.locator(fallback?'#flatScene':'#rgbScene');
  const firstView=await pixels(canvas);
  const firstVideo=desktop?await pixels(page.locator(video)):null;
  await shot('open');
  if(desktop){
    await page.selectOption('#rgbRate','2');
    await page.click('#rgbPlay');
    await page.waitForFunction(()=>+document.querySelector('#rgbSeek').value>3);
    await page.click('#rgbPlay');
    assert(await page.locator(video).evaluate(v=>v.paused&&v.playbackRate===2));
    await page.selectOption('#rgbRate','1');
  }
  for(const id of chapters){
    await page.click('#rgbChapters button[data-step="'+id+'"]');
    await synced(page,frameOf(id));
    assert.equal(new URL(page.url()).hash,'#perception-'+id);
    if(id==='detour'){
      const follow=await pixels(canvas);
      if(!first)different(firstView,follow,'Navigation');
      assert.equal(await page.getAttribute('#rgbFull','aria-pressed'),'false');
      await page.click('#rgbFull');
      assert.equal(await page.getAttribute('#rgbFull','aria-pressed'),'true');
      assert.equal(await page.textContent('#rgbSource'),'任务区 · 47.2 × 29.6 m');
      assert.equal(await page.isVisible('#rgbFrame'),false);
      different(follow,await pixels(canvas),'Overview');
      await shot('overview');
      await page.click('#rgbFull');
      assert.equal(await page.getAttribute('#rgbFull','aria-pressed'),'false');
      if(desktop){
        await shot('detour');
        await drag(page,canvas,.5,.64);
        different(follow,await pixels(canvas),'Orbit at a fixed timestamp');
        await page.click('#rgbReset');
        await synced(page,frameOf(id));
      }
    }
    if(id==='touch'&&desktop){
      const manip=await pixels(page.locator(video));
      for(const [tile,rect] of Object.entries(eyes.tiles_xywh)){
        different(firstVideo,manip,'Camera '+tile,rect.map(x=>x/10));
      }
      for(const lens of ['head','actor','wrist']){
        await page.click('button[data-lens="'+lens+'"]');
        assert.equal(await page.getAttribute('.rgb-lens','data-lens'),lens);
        await page.click('#rgbAll');
        assert.equal(await page.getAttribute('.rgb-lens','data-lens'),'all');
      }
    }
    if(['touch','reuse'].includes(id)&&!fallback)await shot(id);
  }
  // Seek forward and backward across a contact, including one-frame keyboard control.
  if(desktop){
    await drag(page,page.locator('#rgbSeek'),.98,.39);
    const sample=+await page.inputValue('#rgbSeek');
    assert(Math.abs(sample/run.samples.length-.39)<.025,'Pointer drag missed');
    await synced(page,sample);
  }
  const n=frameOf('touch')-1;
  await page.locator('#rgbSeek').fill(String(n));
  await synced(page,n);
  await page.locator('#rgbSeek').press('ArrowRight');
  await synced(page,n+1);
  await page.click('#rgbDetails summary');
  assert(await page.isVisible('#rgbTrace'));
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.click('#rgbDetails summary');
  if(desktop){
    await page.evaluate(k=>{location.hash='#perception-v2@'+k},n);
    await synced(page,n);
    await page.reload({timeout:60000});
    await synced(page,n);
    await page.click('#rgbDetails summary');
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true}));
    await page.click('#rgbCopy');
    assert.equal(await page.inputValue('#rgbURL'),player+'#perception-v2@'+n);
    const download=page.waitForEvent('download');
    await page.click('#rgbDownload');
    const bytes=fs.readFileSync(await (await download).path(),'utf8');
    assert(bytes===source,'Downloaded mission must preserve source bytes');
    await lastFrame(page);
    if(all)await playBothOrders(page);
  }
  // Only the active recording should keep a video element.
  const restore=+await page.inputValue('#rgbSeek');
  await page.click('#world');
  await page.waitForSelector('#continuous');
  assert.equal(await page.isVisible('#perception'),false);
  assert.equal(await page.locator(video).count(),0);
  await page.click('#explore');
  await synced(page,restore);
  assert.equal(await page.locator('#worldVideo video').count(),0);
  await registeredView(page,canvas,shot,desktop);
  await practiceLinks(page,shot);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(width,fallback?'2D':'WebGL','chapters, media, traces and mode switching OK');
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL||undefined,
    args:['--enable-unsafe-swiftshader'],
    ...(live&&process.env.PAGES_PROXY?{proxy:{server:process.env.PAGES_PROXY}}:{})});
  try{
    await verify(browser,1440,920,'#window-9');
    await verify(browser,390,844,'#perception-detour');
    await verify(browser,320,700,'',true);
    if(!live)await missingVideo(browser);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
