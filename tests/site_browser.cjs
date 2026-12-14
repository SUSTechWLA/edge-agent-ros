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
        const v=document.querySelector('video');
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
  await page.click('#history');
  await synced(page,samples.at(-1));
}
async function synced(page,n,series=false){
  await page.waitForFunction(({n,series})=>{
    const video=document.querySelector('#media video');
    return location.hash===(series?'#window-':'#so-')+n &&
      video?.currentSrc.endsWith('/media/'+(series?'run-':'')+String(n).padStart(3,'0')+'.mp4') &&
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
    assert.equal(await page.innerText('#battery'),(row.dx_m*1000).toFixed(2)+' mm');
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
  const pixels=()=>page.locator('video').evaluate(video=>{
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
    const stale=document.querySelector('video');
    for(const id of ['history','xl','series','history','series'])document.getElementById(id).click();
    location.hash='#window-9';
    stale.dispatchEvent(new Event('error'));
    stale.dispatchEvent(new Event('ended'));
  });
  await verify(9);
  await page.click('#history');await synced(page,9);
  assert.equal(await page.innerText('#trackTitle'),'72 小时调度');
  await page.click('#series');await verify(9);
  await page.evaluate(()=>{location.hash='#so-9'});
  await synced(page,9);
  assert.equal(await page.innerText('#metric2'),'末电量');
  assert.equal(await page.isVisible('#seriesNote'),false);
  await page.evaluate(()=>{location.hash='#window-9'});
  await verify(9);
  assert.equal(await page.innerText('#metric2'),'初始偏移');
  if(all){
    await page.locator('#time').fill('18500');
    await synced(page,9,true);
    await page.click('#play');
    await synced(page,10,true);
    await page.waitForFunction(()=>!document.querySelector('video').paused);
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
async function exercise(page){
  const stop=async label=>{
    await page.locator('#stops button').getByText(label,{exact:true}).click();
    await synced(page,4);
    assert(await page.locator('video').evaluate(el=>el.paused));
  };
  await synced(page,4);
  assert.equal(await page.innerText('#clock'),'14.35');
  assert.equal(await page.innerText('#height'),'28.69');
  assert.match(await page.innerText('#place'),/落位通过/);
  assert.equal(await page.locator('#place.warn').count(),0);
  assert.match(await page.innerText('#grip'),/抓持未通过/);
  const map=()=>page.locator('#map').evaluate(c=>{
    const ctx=c.getContext('2d'),pixels=ctx.getImageData(0,0,c.width,c.height).data;
    const hits=[0,0,0];let x=0;
    for(let i=0;i<pixels.length;i+=4){
      const rgb=(pixels[i]<<16)+(pixels[i+1]<<8)+pixels[i+2];
      if(rgb===0x71909b)hits[0]++; // occupied
      if(rgb===0x4cf4ce)hits[1]++; // travelled
      if(rgb===0x67ffdf){hits[2]++;x+=(i/4)%c.width} // current sample
    }
    return {hits,x:x/hits[2]};
  });
  const dock=await map();
  assert(dock.hits.every(n=>n>0),JSON.stringify(dock));
  await page.click('#zoom');
  assert.notDeepEqual((await map()).hits,dock.hits);
  await page.click('#zoom');
  await page.click('[data-camera=wrist]');
  assert.equal(await page.getAttribute('.screen','data-view'),'wrist');
  await page.keyboard.press('Escape');
  assert.equal(await page.getAttribute('.screen','data-view'),'all');
  await stop('抓合');
  assert.equal(await page.innerText('#contact'),'活动指 · 取件台');
  await stop('补料');
  assert((await map()).x>dock.x+10);
  await stop('出发');
  assert.equal(await page.innerText('#clock'),'0.00');
  assert.equal(await page.innerText('#height'),'—');
  await page.focus('#time');
  await page.keyboard.press('ArrowRight');
  await synced(page,4);
  assert.equal(await page.innerText('#clock'),'0.05');
  await page.selectOption('#rate','4');
  await page.click('#play');
  await page.waitForFunction(()=>Number(document.querySelector('#clock').textContent)>.5);
  await page.click('#play');
  const paused=await page.locator('video').evaluate(v=>[v.paused,v.currentTime]);
  assert.equal(paused[0],true);
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await page.locator('video').evaluate(v=>v.currentTime),paused[1]);
  await page.focus('#time');
  await page.keyboard.press('End');
  await synced(page,4);
  await page.click('#play'); // Explicit play at the end restarts this same window.
  await page.waitForFunction(()=>{const v=document.querySelector('video');return !v.paused&&v.currentTime>.1&&v.currentTime<6});
  await page.click('#play');
  assert.equal(await page.inputValue('#number'),'4');
  await page.locator('#time').fill('18300');
  await synced(page,4);
  await page.click('#play');
  await synced(page,5);
  await page.waitForFunction(()=>!document.querySelector('video').paused);
  await page.click('#play');
  assert.equal(await page.locator('video').evaluate(v=>v.playbackRate),4);
  assert.equal(await page.innerText('#score'),'1 / 5');
  assert.equal(new URL(page.url()).hash,'#so-5');
  await page.evaluate(()=>{
    const stale=document.querySelector('video');
    [17,0,215].forEach(i=>document.querySelector('[data-index="'+i+'"]').click());
    stale.dispatchEvent(new Event('error'));
    stale.dispatchEvent(new Event('ended'));
  });
  await synced(page,216);
  assert(await page.isDisabled('#next'));
  await page.locator('#time').fill('18300');
  await page.click('#play');
  await page.waitForFunction(()=>document.querySelector('video').ended);
  assert.equal(await page.innerText('#clock'),await page.innerText('#duration'));
  assert.equal(await page.innerText('#score'),'212 / 216');
  await page.locator('#number').fill('4');
  await page.locator('#number').press('Enter');
  await synced(page,4);
  await page.click('#play');
  await page.waitForFunction(()=>!document.querySelector('video').paused);
  // A seek issued during playback pauses and cannot be undone by queued media events.
  await page.evaluate(()=>{
    const buttons=document.querySelectorAll('#stops button');
    for(const i of [3,5,2])buttons[i].click();
  });
  await synced(page,4);
  assert.equal(await page.innerText('#phase'),'返回工位');
  assert(await page.locator('video').evaluate(v=>v.paused));
}
async function fallbackTest(browser){
  const p=await browser.newPage(),errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  let fault='no-range';
  await p.route('**/*',r=>r.request().url().startsWith(base)?serve(r,fault):r.abort());
  await p.goto(base+'player/index.html#window-4');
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
  assert.deepEqual(errors,[]);
  await p.close();
}

(async()=>{
const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true,args:['--enable-unsafe-swiftshader','--use-angle=swiftshader',...(online&&process.env.PAGES_PROXY?['--proxy-server='+process.env.PAGES_PROXY]:[])]});
try{
 for(let [width,height,disabled] of [[1440,900,false],[390,844,false],[320,690,true],[1024,740,true]]){
 const page=await browser.newPage({viewport:{width,height},reducedMotion:disabled?'reduce':'no-preference'});
 const errors=[],requests=[];
 page.on('pageerror',err=>errors.push(err.message));
 page.on('response',res=>{if(res.status()>=400)errors.push(res.url()+res.status())});
 await page.route('**/*',route=>{
    const url=route.request().url();requests.push(url);
    if(!url.startsWith(base)){errors.push(url);return route.abort()}
    if(online)return route.continue();
    return serve(route);
 });
 await page.addInitScript(()=>Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true}));
 if(disabled)await page.addInitScript(()=>{window.WebGL2RenderingContext=undefined;const fn=HTMLCanvasElement.prototype.getContext;HTMLCanvasElement.prototype.getContext=function(kind,...a){return kind==='webgl2'?null:fn.call(this,kind,...a)}});
 await page.goto(base+(disabled?'?window=999':'?window=18'),{waitUntil:'networkidle',timeout:30000});
 assert.equal(await page.inputValue('#scrub'),disabled?'4':'18');
 if(!disabled)await page.waitForSelector('#model.loaded',{timeout:6500});
 else assert.equal(await page.isVisible('.toolbar'),false);
 const file='.ci-results/showcase/'+(online?'live-':'test-')+width;
 await page.screenshot({path:file+'.png'});
 if(width===1440)await page.screenshot({path:file+'-full.png',fullPage:true});
 if(!disabled){
 await page.click('#explode'); await page.click('#mesh');
 assert.equal(await page.getAttribute('#mesh','aria-pressed'),'true');
 await page.click('#reset');assert.equal(await page.getAttribute('#mesh','aria-pressed'),'false')
 }
 const overflow=await page.evaluate(()=>document.body.scrollWidth>innerWidth);
 assert.equal(overflow,false);
 const result=await page.evaluate(()=>{
   const sel=s=>document.querySelector(s);
   const slider=sel('#scrub');
   let fail=0;
   for(let i=1;i<=216;i++){
    slider.value=i;slider.dispatchEvent(new Event('input'));
    if(!sel('#jump').href.endsWith('#window-'+i))fail++;
   }
   const gains=[17,43,89].map(n=>{sel('[data-seed="'+n+'"]').click();return sel('.bars div:last-child b').textContent});
   const stack=[0,1,2,3].map(n=>{sel('[data-layer="'+n+'"]').click();return sel('#function').textContent});
   return {fail,gains,stack}
 });
 assert.equal(result.fail,0);assert.deepEqual(result.gains,['49/72','69/72','46/72']);assert.equal(new Set(result.stack).size,4);
 if(width<790){await page.click('.menu');await page.click('a[href="#mission"]');assert.equal(await page.getAttribute('.menu','aria-expanded'),'false')}
 await page.click('[data-window="4"]');
 for(const [filter,count] of [['failed',4],['recovered',18],['charge',37],['pause',8],['all',216]]){
    await page.selectOption('#filter',filter);
    assert.equal((await page.innerText('#position')).split(' / ')[1],String(count));
    const pos=await page.inputValue('#scrub');
    const dir=await page.isDisabled('#next')?'#prev':'#next';
    await page.click(dir);
    assert.notEqual(await page.inputValue('#scrub'),pos);
 }
 await page.selectOption('#filter','pause');
 await page.click('[data-window="18"]');
 assert.equal(await page.inputValue('#filter'),'all');
 await page.click('#share');
 assert.equal(await page.inputValue('#address'),base+'?window=18#mission');
 assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
 await page.locator('.tape').screenshot({path:file+'-mission.png'});
 await page.locator('#scrub').focus();
 await page.keyboard.press('ArrowRight');
 assert.equal(await page.inputValue('#scrub'),'19');
 await page.click('[data-window="18"]');
 await page.click('#jump');
 await page.waitForURL('**/player/index.html#window-18');
 await page.waitForLoadState('networkidle');
 await synced(page,18,true);
 await page.screenshot({path:file+'-player.png',fullPage:width<790});
 await page.evaluate(()=>{location.hash='#window-9'});
 await seriesTest(page,file,width===1440);
 await transfer(page,file,width===1440);
 if(width===1440){
   await page.click('[data-index="3"]');
   await synced(page,4);
   await page.screenshot({path:file+'-lift.png'});
   await exercise(page);
 }
 assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
 assert.deepEqual(errors,[]);
 console.log(width,disabled?'fallback':'3D',result.fail,requests.length);
 await page.close();
 }
 if(!online){
   const offline=await browser.newPage({viewport:{width:390,height:844}});
   const errors=[];
   offline.on('pageerror',e=>errors.push(e.message));
   await offline.goto(pathToFileURL(path.resolve('docs/site/player/index.html')).href);
   await seriesTest(offline,'.ci-results/showcase/local');
   await transfer(offline,'.ci-results/showcase/local',true);
   await offline.click('[data-index="3"]');
   await exercise(offline);
   assert.deepEqual(errors,[]);
   await offline.close();
   await fallbackTest(browser);
   console.log('Offline file, missing clip, refused seek and retry OK');
 }
}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
