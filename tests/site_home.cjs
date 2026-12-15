// SDD-122–124. Run from the repository root with Playwright. Pass --live after deployment.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const {mission} = require('../docs/site-src/inspect.cjs');
const live = process.argv.includes('--live');
const base = 'https://sustechwla.github.io/edge-agent-ros/';
const out = '.ci-results/showcase';
fs.mkdirSync(out,{recursive:true});

async function verify(browser,width,height,fallback) {
  const page = await browser.newPage({viewport:{width,height},reducedMotion:fallback?'reduce':'no-preference'});
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  page.on('response',res=>{if(res.status()>=400)errors.push(res.url()+res.status())});
  await page.route('**/*',route=>{
    const url=route.request().url();
    if(!url.startsWith(base)){errors.push(url);return route.abort()}
    if(live)return route.continue();
    const name=new URL(url).pathname.slice(new URL(base).pathname.length)||'index.html';
    return route.fulfill({path:path.resolve('docs/site',name)});
  });
  await page.addInitScript(disabled=>{
    Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true});
    if(disabled)window.WebGL2RenderingContext=undefined;
  },fallback);
  await page.goto(base+(fallback?'?stage=unknown':'?stage=detour'),{waitUntil:'networkidle'});
  assert.deepEqual(errors,[]);
  // These deep links must work without the model renderer or JS navigation.
  const replay='player/index.html#perception';
  assert.equal(await page.getAttribute('#top .btn:first-child','href'),'patrol.html');
  assert.equal(await page.getAttribute('#top .btn.outline','href'),replay);
  assert.deepEqual(await page.locator('#top .flow a').evaluateAll(links=>links.map(a=>a.getAttribute('href'))),
    ['load','closure','replanned','unload','lanes','finish'].map(id=>'patrol.html#'+id));
  assert.match(await page.innerText('#top .intro p'),/RGB.*LAS.*重建.*XLeRobot.*连续仿真.*地图和相机/);
  assert.equal(await page.locator('a[href$="docs/evidence/sdd126"]').count(),1);
  assert.equal(await page.locator('#research a[href="player/index.html#continuous"]').count(),1);
  assert.equal(await page.inputValue('#scrub'),fallback?'1':'3');
  if(fallback){
    assert.equal(await page.isVisible('.toolbar'),false);
    assert(await page.isVisible('#model img'));
  }else{
    await page.waitForSelector('#model.loaded');
  }
  const file=out+'/'+(live?'live-':'test-')+'home-'+width;
  await page.screenshot({path:file+'.png'});
  if(width===1440)await page.screenshot({path:file+'-full.png',fullPage:true});
  if(!fallback){
    await page.click('#explode');await page.click('#mesh');
    assert.equal(await page.getAttribute('#mesh','aria-pressed'),'true');
    await page.click('#reset');
    assert.equal(await page.getAttribute('#mesh','aria-pressed'),'false');
    assert.equal(await page.getAttribute('#explode','aria-pressed'),'false');
    await page.focus('#model canvas');await page.keyboard.press('ArrowLeft');
    assert.equal(await page.getAttribute('#orbit','aria-pressed'),'false');
  }
  const noOverflow=async()=>assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
  await noOverflow();
  if(width<790){
    await page.click('.menu');await page.click('nav a[href="#mission"]');
    assert.equal(await page.getAttribute('.menu','aria-expanded'),'false');
  }
  // Clip the whole section without overlaying fixed navigation when it exceeds the viewport.
  const sectionShot=async (selector,suffix)=>{
    const el=page.locator(selector);
    await el.evaluate(element=>element.scrollIntoView({behavior:'instant',block:'center'}));
    await el.screenshot({path:file+suffix+'.png',style:'header,.skip{visibility:hidden!important}'});
  };
  await page.click('[data-stage="detour"]');
  assert.equal(await page.inputValue('#scrub'),'3');
  await sectionShot('.tape','-detour');
  const original = await page.locator('#route').evaluate(c=>c.toDataURL());
  await page.click('[data-stage=route]');
  assert.notEqual(await page.locator('#route').evaluate(c=>c.toDataURL()),original);
  for(const [i,s] of mission.stages.entries()){
    await page.click('[data-stage="'+s.id+'"]');
    assert.equal(await page.innerText('#result'),s.title);
    assert.equal(await page.innerText('#reason'),s.detail);
    assert.equal(await page.inputValue('#scrub'),String(i+1));
    assert.equal(await page.getAttribute('#jump','href'),'player/index.html#experiment-'+s.id);
    assert.equal(await page.isVisible('#jumpRepair'),s.id==='practice');
    assert.equal(await page.getAttribute('#jumpRepair','href'),'player/index.html#perception-repair');
    assert.equal(await page.isDisabled('#prev'),i===0);
    assert.equal(await page.isDisabled('#next'),i===mission.stages.length-1);
    await noOverflow();
  }
  assert.match(await page.innerText('#stamp'),/部分通过/);
  await page.click('#prev');await page.click('#next');
  assert.equal(await page.inputValue('#scrub'),'10');
  await page.locator('#scrub').fill('4');
  await page.focus('#scrub');await page.keyboard.press('ArrowRight');
  assert.equal(await page.inputValue('#scrub'),'5');
  assert.equal(page.url(),base+'?stage=failure#mission');
  await page.click('#share');
  assert.equal(await page.inputValue('#address'),base+'?stage=failure#mission');
  await page.click('#next');
  assert.equal(await page.isVisible('#address'),false);
  await sectionShot('.tape','-practice');
  const layers=new Set();
  for(const b of await page.locator('[data-layer]').all()){
    await b.click();layers.add(await page.innerText('#function'));
  }
  assert.equal(layers.size,4);
  await sectionShot('.bench','-learning');
  for(const [i,t] of mission.transfers.entries()){
    const button=page.locator('[data-group="'+i+'"]');
    await button.click();
    assert.equal(await button.locator('.miss').count(),t.failed_run_ids.length);
    assert.equal(await page.innerText('#verdict'),t.action==='keep_parent'?'保留原策略':'获得仿真换版资格');
    await noOverflow();
  }
  assert.deepEqual(errors,[]);
  console.log(width,fallback?'fallback':'3D','all stages, evidence and sharing verified');
  await page.close();
}

(async()=>{
  const args=['--enable-unsafe-swiftshader','--use-angle=swiftshader'];
  if(live&&process.env.PAGES_PROXY)args.push('--proxy-server='+process.env.PAGES_PROXY);
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true,args});
  try{
    for(const dimensions of [[1440,900,false],[390,844,false],[320,690,true],[1024,740,true]]){
      await verify(browser,...dimensions);
    }
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
