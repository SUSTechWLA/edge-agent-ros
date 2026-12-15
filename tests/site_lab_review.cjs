// SDD-130 AC-4. The original site_lab.cjs checks HTTP range requests, retries and chapters.
// This suite opens the same media locally, including fragment links and review intervals.
'use strict';
const assert=require('node:assert/strict');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const base=pathToFileURL(path.resolve(__dirname,'../docs/site/lab.html')).href;
const cases={
  route:{alert:[345.3,275],halt:[350.2,299],replan:[352.8,311],unload:[527.7,513]},
  door:{'door-touch':[1.614,33],'door-press':[1.814,37],'door-retract':[4,80],'door-open':[6.418,129]},
  bench:{'bench-touch':[1.286,26],'bench-withdraw':[2.9,58],'bench-stable':[3.428,69],'bench-end':[4.95,99]}
};

async function paused(page,key,index) {
  await page.waitForFunction(([key,index])=>{
    const v=document.querySelector('video');
    return document.body.dataset.clip===key && document.body.dataset.frame===String(index) &&
      v?.readyState>=2 && v.paused && !v.seeking;
  },[key,index]);
  const check=await page.evaluate(key=>{
    const v=document.querySelector('video'),record=window.FIELD_LAB[key];
    const frame=Math.floor(v.currentTime*record.fps);
    return {
      frame, progress:Number(document.querySelector('#seek').value),
      current:document.querySelector('#checkpoints [aria-current]')?.dataset.event,
      clock:document.querySelector('#clock').textContent, description:document.querySelector('#alignment').textContent,
      before:record.samples[frame-1]?.[0],time:record.samples[frame][0],
      overflow:document.documentElement.scrollWidth>innerWidth,
      answer:document.querySelector('#answer').textContent, active:document.querySelector('#events [aria-current] span').textContent
    };
  },key);
  assert.equal(check.frame,index);
  assert.equal(check.progress,index);
  assert.equal(check.overflow,false);
  assert(check.active && check.answer);
  return check;
}
async function point(page,key,id) {
  const [time,index]=cases[key][id];
  const c=await paused(page,key,index);
  assert.equal(c.current,id);
  assert(c.before<time && time<=c.time,'must seek to the first sample at or after the event');
  assert(c.description.includes('画面 '+c.clock+'（帧 '+index+'）'));
  if(id==='halt')assert(c.description.includes('05:50.2 → 画面 05:50.3'));
  if(id==='door-open')assert(c.description.includes('6.418 s → 画面 6.45 s'));
}
async function review(page) {
  await page.selectOption('#rate','2');
  await page.click('#review');
  await page.waitForFunction(()=>{
    const v=document.querySelector('video');
    return !v.paused && v.playbackRate===0.5 && Number(document.body.dataset.frame)<275;
  });
  assert.equal(await page.inputValue('#rate'),'0.5');
  await paused(page,'route',324);
  assert.equal(await page.inputValue('#rate'),'2');
  assert.equal(await page.locator('video').evaluate(v=>v.playbackRate),2);
  assert.equal(await page.isDisabled('#rate'),false);
  await page.click('#review');
  await page.waitForFunction(()=>!document.querySelector('video').paused);
  await page.locator('#seek').fill('512');
  await paused(page,'route',512);
  assert.equal(await page.textContent('#value2'),'1 kg');
  await page.click('#next');await point(page,'route','unload');
  assert.equal(await page.textContent('#value2'),'0 kg');
  await page.click('#begin');
  await page.waitForFunction(()=>!document.querySelector('video').paused && Number(document.body.dataset.frame)<60);
  await page.click('#play');
  await page.click('#review');
  await page.waitForFunction(()=>!document.querySelector('video').paused);
  await page.click('#door');
  await paused(page,'door',0);
  assert.equal(await page.inputValue('#rate'),'2');
  assert.equal(await page.isDisabled('#rate'),false);
  assert.equal(await page.textContent('#review'),'▶ 慢放复查');
}
async function verify(browser,width,height,start) {
  const page=await browser.newPage({viewport:{width,height},hasTouch:width<600,reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(12000);
  // Exercise both outcomes of copying the link without writing to the OS clipboard.
  await page.addInitScript(()=>Object.defineProperty(navigator,'clipboard',{value:{
    writeText:async value=>{if(innerWidth<600)throw new Error('denied');window.frameLink=value}
  }}));
  const visit=id=>page.goto(base+(id?'#'+id:''),{waitUntil:'domcontentloaded'});
  try {
    await visit(start);
    const key=width===1440?'route':width===390?'door':'bench';
    await point(page,key,start||'alert');
    if(process.env.LAB_SCREENSHOT_DIR){
      await page.screenshot({path:path.join(process.env.LAB_SCREENSHOT_DIR,'review-'+width+'.png'),fullPage:true});
    }
    await visit('stop');
    const c=await paused(page,'route',264);
    assert.equal(c.clock,'05:43.0');
    assert.equal(c.current,undefined);
    assert.match(await page.textContent('#difference'),/4\.9 s/);
    assert.match(await page.textContent('#interpretation'),/1\.59 m/);
    for(const [clip,entries] of Object.entries(cases)){
      await page.click('#'+clip);
      await paused(page,clip,0);
      for(const id of Object.keys(entries)){
        const target=page.locator('[data-event="'+id+'"]');
        if(width<600)await target.tap();else await target.click();
        await point(page,clip,id);
        const box=await page.locator('video').boundingBox();
        assert(box.y>=-1 && box.y+box.height<=height,'video visible after event jump');
      }
      const frame=Object.values(entries).at(-1)[1];
      const units={route:['m/s','m','kg'],door:['N','mm','m'],bench:['mm','mm','N']}[clip];
      for(const [j,unit] of units.entries()){
        const button=page.locator('#signals button').nth(j);
        await button.click();
        assert.equal(await button.getAttribute('aria-pressed'),'true');
        assert((await page.textContent('#chartTitle')).endsWith(' '+unit));
        await paused(page,clip,frame);
      }
      await page.click('#share');
      const link=width<600?await page.inputValue('#shareUrl'):await page.evaluate(()=>window.frameLink);
      assert.equal(link,base+'#'+clip+'@'+frame);
      await page.click('#prev');await paused(page,clip,frame-1);
      await page.goto(link);await paused(page,clip,frame);
      if(width===1440)for(const id of Object.keys(entries)){
        await visit(id);await point(page,clip,id);
      }
    }
    await visit('bench@100');await paused(page,'route',0);
    if(width===1440)await review(page);
    assert.deepEqual(errors,[]);
    console.log('OK',width,height,'12 event jumps, 9 signal views, 3 frame links',
      width===1440?'all event links, slow playback, auto-stop, seek and switch':'touch and clipboard fallback');
  }finally{await page.close()}
}

(async()=>{
  const b=await chromium.launch({channel:process.env.BROWSER_CHANNEL||'msedge',headless:true});
  try{
    console.log('Chromium',b.version());
    await verify(b,1440,900,'');
    await verify(b,390,844,'door-open');
    await verify(b,320,640,'bench-stable');
  }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
