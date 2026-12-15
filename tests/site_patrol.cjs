// SDD-129 offline playback and optional immutable published copy.
'use strict';
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const live=process.argv.includes('--live'),out='.ci-results/patrol';
const pageURL=live?'https://sustechwla.github.io/edge-agent-ros/patrol.html':
  pathToFileURL(path.resolve('docs/site/patrol.html')).href;
async function run(b,width,height,broken=false){
  const page=await b.newPage({viewport:{width,height},reducedMotion:width<=390?'reduce':'no-preference'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  if(broken)await page.route('**/*.mp4',r=>r.abort());
  const txt=id=>page.textContent('#'+id);
  const current=frame=>page.waitForFunction(f=>Number(document.querySelector('#slider').value)===f&&
    (!document.querySelector('video').seeking||document.querySelector('video').error),frame);
  await page.goto(pageURL+'#closure',{waitUntil:'domcontentloaded',timeout:60000});
  await current(719);
  if(broken){
    await page.waitForSelector('#error');assert(await page.isDisabled('#play'));
    await page.click('#next');await current(772);
  }else{
    await page.waitForFunction(()=>document.querySelector('video').readyState>=2);
    assert.equal(await txt('load'),'1 kg');
    await page.screenshot({path:out+'/'+width+'.jpg',quality:91,fullPage:true});
    assert.equal(await txt('title'),'前方临时管制');
    await page.click('#swap');assert.match(await txt('viewName'),/头部前视/);
    await page.click('#zoom');assert.match(await txt('mapName'),/全程/);
    await page.click('#next');await current(772);
    assert.match(await txt('title'),/停稳/);
    await page.click('#prev');await current(719);
    await page.selectOption('#rate','1.5');
    await page.click('#play');
    await page.waitForFunction(()=>Number(document.querySelector('#slider').value)>730);
    await page.click('#play');assert(await page.locator('video').evaluate(v=>v.paused));
    for(const i of [0,71,236,719,811,1195,1363,1905,2759]){
      await page.locator('#slider').evaluate((e,f)=>{e.value=f;e.dispatchEvent(new Event('input'))},i);
      await current(i);
      assert.equal(await txt('load'),i>=71&&i<1195?'1 kg':'空载');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(i===71&&width>1000)await page.screenshot({path:out+'/inside.jpg'});
    }
    assert.equal(await txt('title'),'返场完成');
    assert.equal(await txt('distance'),'505.32');
    await page.click('#play');await page.waitForFunction(()=>Number(document.querySelector('#slider').value)<90);
    await page.click('#play');await page.click('#share');assert.match(page.url(),/#frame-\d+$/);
    await page.click('#events button:nth-child(5)');await current(1195);
    await page.locator('#slider').evaluate(e=>{e.value=2754;e.dispatchEvent(new Event('input'))});
    await current(2754);await page.click('#play');
    await page.waitForFunction(()=>document.querySelector('video').ended);await current(2759);
  }
  assert.deepEqual(errors,[]);await page.close();console.log('OK',width,broken?'missing video':'dual camera');
}
(async()=>{
  fs.mkdirSync(out,{recursive:true});
  const opts={channel:process.env.BROWSER_CHANNEL||'msedge'};
  if(live&&process.env.PAGES_PROXY)opts.proxy={server:process.env.PAGES_PROXY};
  const b=await chromium.launch(opts);
  try{
    for(const size of [[1440,900],[390,844],[320,690],[801,820],[1040,800,true]])await run(b,...size);
  }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
