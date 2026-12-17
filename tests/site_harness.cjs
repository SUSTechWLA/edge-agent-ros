// SDD-137. Playwright, with --live for the public deployment.
'use strict';
const {chromium}=require('playwright');
const fs=require('node:fs');
const assert=require('node:assert/strict');
const path=require('node:path');
const live=process.argv.includes('--live');
const root='https://sustechwla.github.io/edge-agent-ros/';
const out='.ci-results/sdd137/';
fs.mkdirSync(out,{recursive:true});
async function verify(browser,width,height) {
  const mobile=width<800;
  const p=await browser.newPage({viewport:{width,height},hasTouch:mobile,locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  const errors=[];
  const file=out+(live?'live-':'local-')+width;
  const txt=id=>p.innerText('#'+id);
  const click=sel=>p.locator(sel).click();
  const capture=tag=>p.screenshot({path:file+'-'+tag+'.png',fullPage:true});
  const settle=()=>p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)))));
  const choose=async topic=>{
    await click('.topics [href="#'+topic+'"]');
    await p.waitForSelector('#'+topic+'Panel:visible');
    assert.equal(await p.locator('.panel:visible').count(),1);
    assert.equal(await p.locator('.topics [aria-current]').getAttribute('href'),'#'+topic);
    assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth));
  };
  p.on('pageerror',e=>errors.push(e.message));
  p.on('response',res=>{if(res.status()>=400)errors.push(res.url())});
  await p.route('**/*',r=>{
    const url=r.request().url();
    if(!url.startsWith(root)||r.request().method()!=='GET') {errors.push(url);return r.abort()}
    if(live)return r.continue();
    const name=new URL(url).pathname.slice(new URL(root).pathname.length);
    return r.fulfill({path:path.resolve('docs/site',name)});
  });
  await p.goto(root+'harness.html');
  await p.waitForSelector('#lab:visible');
  await settle();
  assert.match(await txt('cloudCount'),/80,390/);
  assert.match(await txt('verdict'),/直行/);
  assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth));
  await p.waitForSelector('#atlas:visible');
  assert.match(await txt('worldState'),/59.9 m/);
  assert.match(await txt('telemetry'),/位置差 .* cm .*接触 0/);
  await capture('run');
  const overview=()=>p.evaluate(()=>document.getElementById('atlas').toDataURL());
  let paused=await overview();
  await click('#beams');
  assert.notEqual(await overview(),paused);
  await click('#beams');
  assert.equal(await overview(),paused);
  await click('#layout [data-layout=world]');
  assert(await p.isHidden('#map'));
  await click('#layout [data-layout=local]');
  assert(await p.isHidden('#atlas'));
  await click('#layout [data-layout=both]');
  await settle();
  paused=await overview();
  const pointImage=()=>p.evaluate(()=>document.getElementById('map').toDataURL().slice(-28000));
  const before=await pointImage();
  await click('#plus');
  await settle();
  assert.notEqual(await pointImage(),before);
  await click('#home');
  await click('#block');
  assert.match(await txt('verdict'),/左转 40°/);
  await click('.samples button:nth-child(2)');
  assert.match(await txt('verdict'),/停下/);
  await click('#missing');
  assert.match(await txt('verdict'),/拒绝/);
  await click('#reset');
  assert.match(await txt('verdict'),/直行/);
  await p.fill('#phrase','不要直行2米');
  assert.match(await txt('verdict'),/未识别/);
  await p.fill('#phrase','自主探索5米');
  await p.locator('#radar').scrollIntoViewIfNeeded();
  const rect=await p.locator('#radar').boundingBox();
  const x=rect.x+rect.width/2,y=rect.y+rect.height*.6;
  if(mobile)await p.touchscreen.tap(x,y);
  else{
    await p.mouse.move(x-70,y);
    await p.mouse.down();
    await p.mouse.move(x,y,{steps:6});
    await p.mouse.up();
  }
  assert.doesNotMatch(await txt('verdict'),/直行/);
  assert.match(await txt('baseline'),/直行/);
  assert.equal(await overview(),paused,'a trial must not change world history');
  assert.match(await txt('cloudCount'),/80,390/);
  await capture('block');
  await click('#reset');
  for(let i=0;i<6;i++) {
    await p.selectOption('#segment',String(i));
    assert.match(await txt('verdict'),i===1||i===4?/左转 10°/:/直行/);
  }
  await click('#events button:nth-child(2)');
  assert.notEqual(await overview(),paused);
  assert.doesNotMatch(await txt('worldState'),/59.9 m/);
  assert.match(await txt('loc'),/里程计/);
  await click('#events button:nth-child(3)');
  assert.match(await txt('loc'),/固定解/);
  await p.focus('#seek');
  await p.keyboard.press('Home');
  await settle();
  assert.match(await txt('cloudCount'),/^0 /);
  assert.match(await txt('verdict'),/尚未/);
  // A browser may deliver the current frame's older timestamp on the first tick.
  await p.evaluate(()=>{
    const original=window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame=fn=>{
      if(fn.name!=='tick')return original(fn);
      window.requestAnimationFrame=original;
      return original(now=>fn(now-100));
    };
  });
  await click('#play');
  await p.waitForFunction(()=>Number(document.querySelector('#seek').value)>1);
  await click('#play');
  assert.equal(await p.getAttribute('#play','aria-label'),'播放');
  await choose('restart');
  assert.match(await txt('receipt'),/核对/);
  await click('#reboot button:first-child');
  assert.match(await txt('receipt'),/已完成/);
  await click('#reboot button:nth-child(2)');
  assert.match(await txt('receipt'),/中断/);
  await settle();
  const count=Number((await txt('cloudCount')).split(' ')[0].replaceAll(',',''));
  assert(count>0&&count<80390);
  await capture('restart');
  await choose('learning');
  assert.match(await txt('skill'),/复用/);
  await click('#stops button:first-child');
  assert.match(await txt('skill'),/首次/);
  await click('#stops button:last-child');
  assert.match(await txt('reading'),/11.11/);
  assert.match(await txt('compare'),/6 次规划/);
  await capture('learning');
  await choose('route');
  assert.match(await txt('verdict'),/直行/);
  if(width===1440||width===390){
    await p.selectOption('#segment','2');
    await click('#chase');
    await p.waitForSelector('#scene:visible');
    await settle();
    await capture('scene');
    const frame=await txt('worldState');
    await p.focus('#scene');
    await p.keyboard.press('ArrowLeft');
    await click('#globalPlus');
    assert.equal(await txt('worldState'),frame);
    await click('#play');
    await p.waitForFunction(state=>document.querySelector('#worldState').innerText!==state,frame);
    await click('#play');
    await click('#overview');
    assert(await p.isVisible('#atlas'));
  }
  if(width===1440){
    await p.goto(root+'harness.html?view=follow');
    await p.waitForSelector('#scene:visible');
    assert.equal(await p.getAttribute('#views','data-layout'),'both');
    assert.equal(await p.getAttribute('#play','aria-label'),'暂停');
    await click('#play');
    await capture('follow');
  }
  assert.deepEqual(errors,[]);
  if(!live&&width===1440){
    await p.goto(root+'harness.html');
    await p.route('**/explore/manifest.json',r=>r.fulfill({contentType:'application/json',body:'{}'}));
    await p.reload();
    await click('#chase');
    await p.waitForFunction(()=>document.querySelector('#chase').disabled);
    assert(await p.isVisible('#atlas'));
    await p.route('**/harness-observer.js',r=>r.fulfill({contentType:'text/javascript',body:'window.HARNESS_OBSERVER={v:0}'}));
    await p.reload();
    assert(await p.isHidden('#atlas'));
    assert(await p.isVisible('#map'));
    await click('#block');
    assert.match(await txt('verdict'),/左转 40°/);
    await p.route('**/harness-data.js',r=>r.fulfill({contentType:'text/javascript',body:'window.HARNESS_RUN={v:0}'}));
    await p.reload();
    assert(await p.isHidden('#lab'));
    assert.match(await txt('error'),/停止试算/);
  }
  console.log(width+'x'+height,'cloud 0 / '+count+' / 80390, decisions, replay, recovery, skill comparison OK');
  await p.close();
}
(async()=>{
  const options={channel:process.env.BROWSER_CHANNEL||undefined,args:['--enable-unsafe-swiftshader','--use-angle=swiftshader']};
  if(live&&process.env.PAGES_PROXY)options.proxy={server:process.env.PAGES_PROXY};
  const browser=await chromium.launch(options);
  try{
    for(const [w,h] of [[1440,900],[390,844],[320,690],[1024,740]])await verify(browser,w,h);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
