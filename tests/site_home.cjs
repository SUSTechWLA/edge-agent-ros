// SDD-131, SDD-137. Run from the repository root with Playwright. Pass --live after deployment.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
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
  await page.goto(base,{waitUntil:'networkidle'});
  assert.deepEqual(errors,[]);
  // These deep links must work without the model renderer or JS navigation.
  const replay='player/index.html';
  const linksIn=selector=>page.locator(selector+' a').evaluateAll(links=>links.map(a=>a.getAttribute('href')));
  assert.deepEqual(await linksIn('#top .intro .actions'),['harness.html',replay,'explore/index.html']);
  assert.deepEqual(await linksIn('#top .flow'),['route','restart','learning'].map(id=>'harness.html#'+id));
  assert.deepEqual(await linksIn('#mission .flow'),
    ['pickup','exit','detour','entry','handoff','return'].map(id=>replay+'#'+id));
  const hero=await page.innerText('#top');
  assert.match(hero,/仿真中.*XLeRobot.*局部感知.*六站.*重启/);
  assert.match(hero,/学会|学习|技能/);
  assert.match(await page.innerText('#atlas'),/LAS.*重建.*仿真补建/);
  assert.match(await page.innerText('#mission'),/361\.09\s*m/);
  if(width<=480 || width===1024){
    const [main,office,atlas]=await page.locator('#top .intro .actions a').evaluateAll(links=>
      links.map(a=>a.getBoundingClientRect().toJSON()));
    assert.ok(main.bottom < office.top && office.top===atlas.top);
    assert.ok(main.left===office.left && main.right===atlas.right && Math.abs(office.width-atlas.width)<1);
  }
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
  for(const [index,key] of ['follow','head'].entries()){
    await page.click('[data-camera="'+index+'"]');
    await page.waitForFunction(name=>document.querySelector('#still').src.endsWith(name+'.webp')
      &&document.querySelector('#still').naturalWidth>0,key);
    await noOverflow();
  }
  await sectionShot('#mission','-mission');
  const layers=new Set();
  for(const b of await page.locator('[data-layer]').all()){
    await b.click();layers.add(await page.innerText('#function'));
  }
  assert.equal(layers.size,4);
  await noOverflow();
  assert.deepEqual(errors,[]);
  console.log(width,fallback?'fallback':'3D','Harness entry, delivery previews and architecture verified');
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
