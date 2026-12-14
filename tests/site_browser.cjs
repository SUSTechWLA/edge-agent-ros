const fs=require('node:fs'), path=require('node:path'),{chromium}=require('playwright'), assert=require('node:assert/strict');
// Run from the repository root with Playwright. Pass --live to check the deployed site.
fs.mkdirSync('.ci-results/showcase',{recursive:true});
const online=process.argv.includes('--live'), base='https://sustechwla.github.io/edge-agent-ros/';

const {pathToFileURL}=require('node:url');
// Playwright's default fulfill(path) sends 200. Chromium then exposes a zero-length
// seekable range even for a complete file and silently returns the opening frame.
function serve(route,fault){
  const url=route.request().url(),file=path.resolve('docs/site',new URL(url).pathname.slice('/edge-agent-ros/'.length)||'index.html');
  if(!file.endsWith('.mp4'))return route.fulfill({path:file});
  if(fault==='missing')return route.abort();
  const range=route.request().headers().range;
  if(!range||fault==='no-range')return route.fulfill({path:file});
  const body=fs.readFileSync(file),m=range.match(/^bytes=(\d+)-(\d*)$/);
  assert(m,range);
  const start=+m[1],end=Math.min(m[2]?+m[2]:body.length-1,body.length-1);
  if(start>end)return route.fulfill({status:416,headers:{'content-range':'bytes */'+body.length}});
  return route.fulfill({status:206,contentType:'video/mp4',body:body.subarray(start,end+1),
    headers:{'accept-ranges':'bytes','content-range':'bytes '+start+'-'+end+'/'+body.length}});
}
async function transfer(page,file,all=false){
  const samples=all ? [4,5,18,216] : [4];
  for(const n of samples){
    if(!await page.isVisible('#conditions'))await page.click('#xl');
    await page.click('[data-case="'+n+'"]');
    for(const pose of ['high','low']){
      const id='xl-'+String(n).padStart(3,'0')+'-'+pose;
      await page.click('#'+pose);
      await page.waitForFunction(id=>{
        const v=document.querySelector('#media video');
        return location.hash==='#'+id && document.querySelector('#slate').hidden &&
          v.currentSrc.endsWith('/media/'+id+'.mp4') && !v.seeking && v.readyState>=2;
      },id,{timeout:25000});
      assert.equal(await page.isVisible('#historyTrack'),false);
      assert.equal(await page.innerText('#status'),pose==='high'?'核验通过':'未通过');
      await page.locator('#stops button').filter({hasText:'抬升'}).click();
      await page.waitForSelector('#slate',{state:'hidden'});
      assert.equal(await page.innerText('#clock'),'14.30');
      assert.equal(+await page.innerText('#height')>35,pose==='high');
      if(n===4&&pose==='high')await page.screenshot({path:file+'-xlerobot.png',fullPage:true});
      assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
    }
  }

}
async function synced(page,n,series=false){
  await page.waitForFunction(({n,series})=>{
    const video=document.querySelector('#media video');
    return location.hash==='#run-'+n &&
      video?.currentSrc.endsWith('/media/'+'run-'+String(n).padStart(3,'0')+'.mp4') &&
      video.readyState>=2 && !video.seeking && !video.error && document.querySelector('#slate').hidden &&
      Number(document.querySelector('#number').value)===n &&
      Math.abs(video.currentTime-Number(document.querySelector('#clock').textContent))<.16;
  },{n,series},{timeout:15000});
}
async function seriesTest(page,file,all=false){
  const rows=JSON.parse(fs.readFileSync('docs/site-src/player/xle-series.json','utf8'));
  async function verify(n){
    await synced(page,n,true);
    const row=rows[n-1];
    assert.equal(await page.innerText('#window'),'XLeRobot　·　WINDOW '+String(n).padStart(3,'0')+' / 216');
    assert.equal(await page.innerText('#height'),row.effects[2][2].toFixed(2));
    assert.equal(await page.innerText('#offsetRead'),(row.dx_m*1000).toFixed(2)+' mm');
    assert.equal(await page.innerText('#score'),row.effects.at(-1)[3].toFixed(4)+' mm');
    assert.equal(await page.innerText('#error'),(row.error_m*1000).toFixed(2)+' mm');
    assert.equal(await page.innerText('#clock'),'14.30');
    assert.equal(await page.inputValue('#slider'),String(n));
  }
  await verify(9);
  assert.equal(await page.getAttribute('#series','aria-pressed'),'true');
  assert.equal(await page.isVisible('#windows'),false);
  assert.equal(await page.isVisible('#compare'),false);
  assert.match(await page.innerText('#seriesNote'),/216 窗独立运行/);
  assert.doesNotMatch(await page.innerText('main'),/电量|补能|充电|触发练习|策略晋级|72 小时调度/);
  assert.match(await page.innerText('#stamp'),/XLeRobot/);
  assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
  await page.screenshot({path:file+'-run-009.png',fullPage:true});
  await page.click('#prev');await verify(8);
  await page.click('#next');await verify(9);
  await page.focus('#slider');await page.keyboard.press('ArrowRight');await verify(10);
  await page.locator('#slider').fill('9');await verify(9);
  for(const camera of ['scene','front','wrist']){
    await page.click('[data-camera='+camera+']');
    assert.equal(await page.getAttribute('.screen','data-view'),camera);
    await page.click('#all');
  }
  // Confirm all three image regions change, independently of the DOM labels.
  // File URLs can taint video canvases, so check pixels on the same-origin site.
  const pixels=()=>page.locator('#media video').evaluate(video=>{
    const c=document.createElement('canvas');
    c.width=144;c.height=64;
    const ctx=c.getContext('2d',{willReadFrequently:true});
    ctx.drawImage(video,0,0,c.width,c.height);
    return [[0,0,112,64],[112,0,32,32],[112,32,32,32]].map(rect=>
      Array.from(ctx.getImageData(...rect).data));
  });
  const before=page.url().startsWith(base)?await pixels():null;
  const initial=await page.locator('#map').evaluate(c=>c.toDataURL());
  await page.locator('#time').fill('1800');
  await synced(page,9,true);
  assert.equal(await page.innerText('#clock'),'1.80');
  assert.equal(await page.innerText('#height'),'—');
  assert.notEqual(await page.locator('#map').evaluate(c=>c.toDataURL()),initial);
  if(before){
    const after=await pixels();
    for(let i=0;i<3;i++){
      const changed=after[i].filter((v,j)=>Math.abs(v-before[i][j])>8).length;
      assert(changed>after[i].length*.01,'No visible frame change in camera '+i);
    }
  }
  await page.click('#zoom');
  assert.equal(await page.getAttribute('#zoom','aria-pressed'),'true');
  await page.click('#zoom');
  await page.locator('#stops button').filter({hasText:'抓合'}).click();
  await synced(page,9,true);
  assert.equal(await page.innerText('#contact'),'固定指 · 活动指 · 取件台');
  assert.equal(await page.locator('#joints .valid').count(),6);
  await page.click('[data-run=first]');await verify(1);
  assert(await page.isDisabled('#prev'));
  await page.click('[data-run=last]');await verify(216);
  assert(await page.isDisabled('#next'));
  const maximum=metric=>rows.reduce((a,b)=>metric(a)>=metric(b)?a:b).window;
  const peak=Math.max(...rows.map(r=>r.effects.at(-1)[3]));
  for(const row of rows.filter(r=>r.effects.at(-1)[3]===peak)){
    await page.click('[data-run=peak]');await verify(row.window);
  }
  await page.click('[data-run=offset]');await verify(maximum(r=>Math.abs(r.dx_m)));
  // A stale media event must not swap in the archive or another trial.
  await page.evaluate(()=>{
    const stale=document.querySelector('#media video');
    for(const id of ['mission','xl','series','mission','series'])document.getElementById(id).click();
    location.hash='#run-9';
    stale.dispatchEvent(new Event('error'));
    stale.dispatchEvent(new Event('ended'));
  });
  await verify(9);
  if(all){
    await page.locator('#time').fill('18500');
    await synced(page,9,true);
    await page.click('#play');
    await synced(page,10,true);
    await page.waitForFunction(()=>!document.querySelector('#media video').paused);
    await page.click('#play');
    if(process.argv.includes('--all-windows')){
      for(let n=1;n<=216;n++){
        await page.locator('#slider').fill(String(n));
        await verify(n);
      }
      console.log('All 216 XLeRobot videos and corresponding observations verified');
    }
  }
}
async function continuousTest(page,file,all){
  const source=fs.readFileSync('docs/evidence/sdd123/world.json','utf8').replaceAll('\r\n','\n');
  const run=JSON.parse(source);
  const read=async n=>{
    await page.waitForFunction(n=>{
      const v=document.querySelector('#worldVideo video');
      return v?.currentSrc.endsWith('/media/continuous.mp4')&&v.readyState>=2&&!v.seeking&&
        document.querySelector('#worldSlate').hidden&&Math.abs(v.currentTime-n/10)<.055;
    },n,{timeout:25000});
    assert.equal(await page.inputValue('#worldSeek'),String(n));
    const [,,speed,height,mask,a,b,c]=run.samples[n];
    for(const [id,value] of Object.entries({worldSpeed:speed.toFixed(2),worldHeight:height.toFixed(1),
      worldGrip:['无','固定指','活动指','双指'][mask],worldShoulder:a.toFixed(1),worldElbow:b.toFixed(1),worldJaw:c.toFixed(1)})){
      assert.equal(await page.innerText('#'+id),value,'Frame '+n+', '+id);
    }
    assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
  };
  const map=()=>page.locator('#path').evaluate(c=>c.toDataURL());
  await read(0);
  assert.equal(new URL(page.url()).hash,'#continuous');
  assert.equal(await page.textContent('#worldOrder'),run.order);
  assert.equal(await page.getAttribute('#world','aria-pressed'),'true');
  assert.equal(await page.locator('#events button').count(),run.events.length);
  assert.equal(await page.locator('#commands button').count(),28);
  await page.screenshot({path:file+'-continuous.png',fullPage:true});
  const initial=await map();
  await page.click('#worldPlay');
  await page.waitForFunction(()=>+document.querySelector('#worldSeek').value>1);
  await page.click('#worldPlay');
  assert(await page.locator('#worldVideo video').evaluate(v=>v.paused));
  await page.click('#worldAfter');
  await read(Math.round(run.events[1].t*10));
  await page.click('#worldBefore');await read(0);
  for(const event of run.events){
    if(!all&&!['detour','touch','resume','report'].includes(event.id))continue;
    await page.click('[data-event="'+event.id+'"]');
    await read(Math.round(event.t*10));
    assert.equal(new URL(page.url()).hash,'#continuous-'+event.id);
    assert.equal(await page.innerText('#worldTitle'),event.title);
    assert.equal(await page.innerText('#worldNote'),event.note);
    assert.deepEqual(JSON.parse(await page.textContent('#worldTrace')).event,event);
    if(event.id==='detour'){
      assert.notEqual(await map(),initial);
      assert(await page.isVisible('#scanInfo'));
      const overview=await map();
      await page.click('#follow');
      assert.notEqual(await map(),overview);
      await page.screenshot({path:file+'-continuous-detour.png',fullPage:true});
      await page.click('#follow');
    }
    if(event.id==='touch')assert.match(await page.innerText('#effect'),/提前接触/);
  }
  await page.locator('#arrivals button').nth(2).click();
  await read(Math.round(run.legs[2].t*10));
  await page.click('#checking summary');
  await page.locator('#commands button').nth(2).click();
  const lift=run.results[0].effects.find(e=>e.stage==='lift');
  const sample=Math.round(lift.ns/1e8);
  await read(sample);
  assert.equal(await page.innerText('#worldGrip'),'双指');
  assert.match(await page.innerText('#effect'),/抬升/);
  await page.screenshot({path:file+'-continuous-lift.png',fullPage:true});
  await page.focus('#worldSeek');await page.keyboard.press('ArrowRight');await read(sample+1);
  await page.locator('#worldSeek').fill(String(sample));await read(sample);
  if(all){
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true}));
    await page.click('#worldCopy');
    assert.equal(await page.inputValue('#worldURL'),page.url());
    await page.reload({timeout:45000});await read(sample);
    const download=page.waitForEvent('download');
    await page.click('#worldDownload');
    assert(fs.readFileSync(await (await download).path(),'utf8')===source,'World source bytes changed');
    if(process.argv.includes('--full-mission')){
      await page.locator('#worldSeek').fill('0');await read(0);
      await page.selectOption('#worldRate','4');
      await page.click('#worldPlay');
      const seen=await page.evaluate(async()=>{
        const active=new Set(),deadline=performance.now()+90000;
        while(!document.querySelector('#worldVideo video').ended&&performance.now()<deadline){
          active.add(document.querySelector('#events [aria-pressed=true]').dataset.event);
          await new Promise(resolve=>setTimeout(resolve,40));
          if(document.querySelector('#worldVideo video').paused&&!document.querySelector('#worldVideo video').ended)break;
        }
        return [...active];
      });
      assert.deepEqual(seen,run.events.map(e=>e.id));
      assert.equal(await page.inputValue('#worldSeek'),String(run.samples.length-1));
      console.log('All events crossed on one media clock');
    }
  }
  await page.click('#mission');
  assert.equal(await page.locator('#worldVideo video').count(),0);
  assert.equal(await page.isVisible('#continuous'),false);
  console.log('World playback and telemetry OK');
}

async function fallbackTest(browser){
  const p=await browser.newPage(),errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  let fault='no-range';
  await p.route('**/*',r=>r.request().url().startsWith(base)?serve(r,fault):r.abort());
  await p.goto(base+'player/index.html#run-4');
  await p.waitForFunction(()=>document.querySelector('#play').textContent.includes('重试'));
  assert(await p.isVisible('#slate'));
  assert.match(await p.innerText('#slate'),/定位/);
  fault='missing';
  await p.click('#next');
  await p.waitForFunction(()=>document.querySelector('#play').textContent.includes('重试'));
  assert(await p.isVisible('#slate'));
  await p.locator('#time').fill('1200');
  assert.equal(await p.innerText('#clock'),'1.20');
  assert.equal(await p.innerText('#height'),'—');
  fault=null;
  await p.click('#play');
  await synced(p,5,true);
  assert.equal(await p.innerText('#clock'),'1.20');
  fault='missing';
  await p.click('#world');
  await p.waitForFunction(()=>document.querySelector('#worldPlay').textContent.includes('重试'));
  await p.click('[data-event="detour"]');
  assert(await p.isVisible('#worldSlate'));
  assert(await p.isVisible('#scanInfo'));
  fault=null;
  await p.click('#worldPlay');
  await p.waitForFunction(()=>document.querySelector('#worldSlate').hidden);
  assert.equal(await p.locator('#worldVideo video').evaluate(v=>v.currentTime),+await p.inputValue('#worldSeek')/10);
  assert.deepEqual(errors,[]);
  await p.close();
}

async function longMission(page,file,all){
  const job=JSON.parse(fs.readFileSync('docs/evidence/sdd122/mission.json','utf8'));
  assert.equal(await page.textContent('#order'),job.order);
  assert.equal(await page.locator('#chapters [data-step]').count(),10);
  assert.equal(await page.locator('#history').count(),0);
  const select=async id=>page.click('#chapters [data-step='+id+']');
  const noOverflow=async()=>assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false,page.url());
  async function clip(id){
    await page.waitForFunction(run=>{
      const v=document.querySelector('#media video');
      return v?.currentSrc.endsWith('/media/'+run+'.mp4') && !v.seeking && v.readyState>=2 &&
        document.querySelector('#slate').hidden &&
        Math.abs(v.currentTime-Number(document.querySelector('#clock').textContent))<.16;
    },id,{timeout:18000});
  }
  const map=()=>page.locator('#field').evaluate(c=>c.toDataURL());
  const a=await map();
  await page.screenshot({path:file+'-mission.png',fullPage:true});
  await page.click('#flow');
  await page.waitForFunction(()=>document.querySelector('#flow').textContent.includes('暂停'));
  await page.click('#flow');
  await select('route');
  assert.notEqual(await map(),a);
  const b=await map();
  await page.click('#after');
  assert.notEqual(await map(),b);
  assert.match(await page.textContent('#numbers'),/42.75/);
  await noOverflow();
  await page.screenshot({path:file+'-detour.png',fullPage:true});
  for(const s of job.stages.slice(3,7)){
    await select(s.id);
    await clip(s.run_id);
    assert.match(await page.textContent('#receiptTitle'),new RegExp(s.operation_id));
    assert.deepEqual(await page.locator('.modes [aria-pressed="true"]').evaluateAll(buttons=>buttons.map(b=>b.id)),['mission']);
    assert.equal(new URL(page.url()).hash,'#experiment-'+s.id);
    await noOverflow();
    if(s.id==='failure'){
      assert(+await page.innerText('#height')<0);
      await page.screenshot({path:file+'-failure.png',fullPage:true});
    }
    if(s.id==='practice'){
      assert(+await page.innerText('#height')>35);
      await page.screenshot({path:file+'-practice.png',fullPage:true});
    }
  }
  await select('resume');
  assert.match(await page.textContent('#recovery'),/重启后核对/);
  await page.click('#receiptTitle');
  assert.match(await page.textContent('#evidence'),/receipt_sha256/);
  await noOverflow();
  await select('transfer');
  const targets=['xl-plaza-slim-challenge-0','xl-avenue-standard-challenge-0','xl-courtyard-cylinder-challenge-0'];
  const grids=new Set();
  for(const [j,id] of targets.entries()){
    await page.locator('#choices button').nth(j).click();
    await clip(id);
    grids.add(await page.locator('#map').evaluate(c=>c.toDataURL()));
    await noOverflow();
    await page.click('#variants button');
  }
  assert.equal(grids.size,3);
  await select('report');
  assert.equal(await page.textContent('#stepState'),'部分通过');
  assert.equal(await page.locator('#results button').count(),6);
  await page.locator('#results button').nth(1).click();
  assert.match(await page.textContent('.resultDetail'),/slim-challenge-0/);
  await page.screenshot({path:file+'-report.png',fullPage:true});
  if(all){
    const download=page.waitForEvent('download');
    await page.click('#download');
    const contents=fs.readFileSync(await (await download).path(),'utf8');
    const parsed=JSON.parse(contents);
    for(const [key,name] of Object.entries({task:'evidence/sdd122/mission',route:'evidence/sdd122/route',
        clips:'site-src/player/clips'})){
      const raw=fs.readFileSync('docs/'+name+'.json','utf8').replaceAll('\r\n','\n');
      assert.ok(contents.includes(raw),key+' source bytes changed');
      assert.deepEqual(parsed[key],JSON.parse(raw));
    }
  }
  await noOverflow();
  if(all){
    await select('failure');
    await page.selectOption('#rate','4');
    await page.click('#flow');
    await page.waitForFunction(()=>location.hash==='#experiment-practice',null,{timeout:12000});
    await page.click('#flow');
    await page.selectOption('#rate','1');
    if(process.argv.includes('--full-mission')){
      await select('start');
      await page.click('#flow');
      for(const s of job.stages){
        await page.waitForFunction(id=>location.hash==='#experiment-'+id,s.id,{timeout:17000});
        console.log('Flow:',s.id);
      }
      await page.waitForFunction(()=>document.querySelector('#flow').textContent.includes('从头'),null,{timeout:12000});
    }
  }
  await page.evaluate(()=>location.hash='#mission-unknown');
  await page.waitForFunction(()=>location.hash==='#experiment-start');
  await page.click('#series');
}

(async()=>{
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true,
    ...(online&&process.env.PAGES_PROXY?{proxy:{server:process.env.PAGES_PROXY}}:{})});
  try{
    for(const width of [1440,390,320,1024,...(online?[]:[414])]){
      const local=width===414;
      const file='.ci-results/showcase/'+(online?'live':'test')+'-player-'+width;
      const page=await browser.newPage({viewport:{width,height:width>1000?920:820}});
      const errors=[];
      page.setDefaultTimeout(10000);
      page.on('pageerror',err=>{errors.push(err.message);console.error(err.message)});
      if(!online&&!local)await page.route('**/*',r=>r.request().url().startsWith(base)?serve(r):r.abort());
      const url=local?pathToFileURL(path.resolve('docs/site/player/index.html')).href:base+'player/index.html';
      await page.goto(url+'#window-9',{timeout:45000});
      await page.waitForFunction(()=>location.hash==='#perception');
      await page.click('#world');
      await page.waitForFunction(()=>location.hash==='#continuous');
      await continuousTest(page,file,width===1440);
      await page.waitForFunction(()=>location.hash==='#experiment-start');
      await longMission(page,file,width===1440);
      await seriesTest(page,file,width===1440);
      await transfer(page,file,width===1440);
      assert.deepEqual(errors,[]);
      await page.close();
      console.log(width,'10 stages, six video references, playback and archive OK');
    }
    if(!online)await fallbackTest(browser);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
