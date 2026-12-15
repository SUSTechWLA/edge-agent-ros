// SDD-130 AC-1/2/3. Run from the repository root, add --live for a Pages smoke test.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require('playwright');
const live = process.argv.includes('--live');
const root = path.resolve(__dirname, '../docs/site');
const prefix = '/edge-agent-ros/';
const mime = {'.css':'text/css', '.js':'text/javascript', '.html':'text/html', '.svg':'image/svg+xml',
  '.jpg':'image/jpeg', '.webp':'image/webp', '.png':'image/png', '.mp4':'video/mp4'};

// Serve the actual site beneath the same project prefix. Let the decoder perform
// real byte seeks instead of substituting a mock HTMLMediaElement.
async function host() {
  const state = {blocked:'', ranges:0, failures:0};
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url,'http://localhost').pathname;
    const name = pathname.slice(prefix.length);
    const file = path.resolve(root,name);
    const type = mime[path.extname(file)];
    const endWith = code => res.writeHead(code,{'Cache-Control':'no-store'}).end();
    if (!pathname.startsWith(prefix) || !file.startsWith(root + path.sep) ||
        !type || !fs.statSync(file,{throwIfNoEntry:false})?.isFile()) return endWith(404);
    if (state.blocked && name.endsWith(state.blocked)) {
      state.failures++;
      return endWith(503);
    }
    const size=fs.statSync(file).size;
    let start=0, end=size-1;
    const range=req.headers.range;
    const headers={'Content-Type':type,'Accept-Ranges':'bytes','Cache-Control':'no-store'};
    if (range) {
      const match=/^bytes=(\d+)-(\d*)$/.exec(range);
      if (!match) return endWith(416);
      start=Number(match[1]);
      if(match[2])end=Math.min(end,Number(match[2]));
      if(start>end)return endWith(416);
      headers['Content-Range']='bytes '+start+'-'+end+'/'+size;
      if(type==='video/mp4')state.ranges++;
    }
    res.writeHead(range?206:200,{...headers,'Content-Length':end-start+1});
    if(req.method==='HEAD')return res.end();
    const stream=fs.createReadStream(file,{start,end});
    res.on('close',()=>stream.destroy());
    stream.on('error',()=>res.destroy());
    stream.pipe(res);
  });
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  state.base='http://127.0.0.1:'+server.address().port+prefix;
  state.close=()=>server.close();
  return state;
}

async function at(page,key,index) {
  await page.waitForFunction(([k,i])=>{
    const v=document.querySelector('#surface video');
    const state=document.body.dataset;
    return state.clip===k && state.frame===String(i) && v && !v.seeking && v.paused && v.readyState>=2 &&
      !document.querySelector('#seek').disabled;
  },[key,index]);
  const info=await page.evaluate(()=>{
    const $=id=>document.getElementById(id);
    const v=$('surface').querySelector('video'),key=document.body.dataset.clip;
    const r=window.FIELD_LAB[key],i=Number(document.body.dataset.frame);
    return {
      clip:document.querySelector('nav [aria-current="page"]')?.id,
      src:new URL(v.currentSrc).pathname, videos:$('surface').querySelectorAll('video').length,
      frame:+$('seek').value, max:+$('seek').max, sample:r.samples[i], fps:r.fps,
      last:r.samples.length-1, decoded:Math.min(r.samples.length-1,Math.floor(v.currentTime*r.fps+1e-4)),
      values:[0,1,2].map(n=>$('value'+n).textContent),
      chapter:$('events').querySelector('[aria-current="step"] span')?.textContent,
      phase:$('phase').textContent, clock:$('clock').textContent, story:$('story').textContent,
      accessible:$('seek').getAttribute('aria-valuetext'),failed:!$('failure').hidden,
      prevDisabled:$('prev').disabled,nextDisabled:$('next').disabled,
      overflow:document.documentElement.scrollWidth>innerWidth
    };
  });
  assert.equal(info.clip,key);
  assert.equal(info.videos,1);
  assert.equal(info.src,prefix+'player/media/'+key+'-130.mp4');
  assert.equal(info.frame,index);
  assert.equal(info.decoded,index,'decoded media clock');
  assert.equal(info.max,info.last);
  assert.equal(info.chapter,info.phase);
  assert(info.story && info.story!=='undefined');
  assert.equal(info.accessible,info.clock+' '+info.phase);
  assert.equal(info.prevDisabled,index===0);
  assert.equal(info.nextDisabled,index===info.last);
  assert.equal(info.overflow,false,'horizontal overflow at '+key+' '+index);
  assert.equal(info.failed,false);
  const r=info.sample;
  const expected=key==='route'?[r[1],r[2],r[4]??r[3]]:
    key==='door'?[r[2],r[1],2*Math.max(0,Math.min(r[3],r[4]))]:[r[5],r[6],r[1]];
  const units=key==='route'?['m','m/s',r[4]===null?'kg':'m']:
    key==='door'?['mm','N','m']:['mm','mm','N'];
  const tolerance=key==='route'?[.05,.005,.005]:key==='door'?[.05,.005,.005]:[.005,.005,.0005];
  info.values.forEach((text,n)=>{
    const [value,unit]=text.split(' ');
    assert.equal(unit,units[n]);
    assert(Math.abs(Number(value)-expected[n])<=tolerance[n]+1e-8,key+' '+index+' '+text);
  });
  const sec=r[0];
  const clock=key==='route'?[Math.floor(sec/60).toString().padStart(2,'0'),(sec%60).toFixed(1).padStart(4,'0')].join(':'):
    sec.toFixed(2)+' s';
  assert.equal(info.clock,clock);
  return info;
}

async function seek(page,key,frame) {
  await page.locator('#seek').fill(String(frame));
  return at(page,key,frame);
}

async function events(page,key) {
  const frames=await page.evaluate(key=>{
    const clip=window.FIELD_LAB[key], e=clip.events;
    if(key==='route')return clip.chapters.map(c=>c.frame);
    const times=key==='door'?[0,e.touch_s,e.pressed_s,e.retracted_s,e.opened_s]:
      [0,e.touch_s,2.9,e.stable_s,4.7];
    return times.map(t=>Math.ceil(t*clip.fps));
  },key);
  const buttons=page.locator('#events button');
  assert.equal(frames.length,key==='route'?8:5);
  assert.equal(await buttons.count(),frames.length);
  for(const [n,frame] of frames.entries()) {
    if(live && ![0,Math.floor(frames.length/2),frames.length-1].includes(n))continue;
    const b=buttons.nth(n);
    await b.click();
    const info=await at(page,key,frame);
    assert.equal(await b.getAttribute('aria-current'),'step');
    assert.equal(await b.locator('time').textContent(),info.clock);
    if(key==='door'){
      if(n<4)assert.equal(parseFloat(info.values[2]),0);
      if(n===2)assert(parseFloat(info.values[0])>=8 && parseFloat(info.values[1])>=1);
      if(n===4)assert(parseFloat(info.values[2])>=3.08);
    }
    if(key==='bench' && n>=3)assert(Math.abs(parseFloat(info.values[0])-90.43)<.02);
  }
}

async function controls(page,key) {
  const {last}=await at(page,key,0);
  await page.click('#next');await at(page,key,1);
  await page.click('#prev');await at(page,key,0);
  await page.focus('#seek');
  await page.keyboard.press('ArrowRight');await at(page,key,1);
  await page.evaluate(()=>document.activeElement.blur());
  await page.keyboard.press('ArrowLeft');await at(page,key,0);
  await page.selectOption('#rate','2');
  await page.click('#play');
  await page.waitForFunction(()=>+document.body.dataset.frame>=4 && !document.querySelector('video').paused);
  await page.click('#play');
  assert(await page.locator('#surface video').evaluate(v=>v.paused && v.playbackRate===2));
  await seek(page,key,last-5);
  await page.click('#play');
  await page.waitForFunction(()=>document.querySelector('#surface video').ended);
  await at(page,key,last);
  await page.click('#play');
  await page.waitForFunction(last=>+document.body.dataset.frame<last/2 && !document.querySelector('video').paused,last);
  await page.click('#play');
  const end=await seek(page,key,last);
  if(key==='route'){
    assert.equal(end.clock,'23:08.4');
    assert.deepEqual(end.values,['505.2 m','0.00 m/s','0 kg']);
  }
}

async function pendingSwitch(page){
  await page.click('#play');
  await page.waitForFunction(()=>!document.querySelector('#surface video').paused);
  const old=await page.locator('#surface video').elementHandle();
  // Interleave scrubbing and clip navigation. A pending seek must not carry over.
  await page.evaluate(()=>{
    const s=document.querySelector('#seek');
    for(const value of [31,19,87]){
      s.value=value;
      s.dispatchEvent(new Event('input'));
    }
    location.hash='door';
  });
  await at(page,'door',0);
  assert(await old.evaluate(v=>v.paused && !v.isConnected && !v.hasAttribute('src')));
  await old.dispose();
  await page.goBack({waitUntil:'domcontentloaded'});
  await at(page,'bench',0);
}

async function failure(page,site) {
  const old=await page.locator('#surface video').elementHandle();
  site.blocked='bench-130.mp4';
  await page.click('#bench');
  await page.waitForSelector('#failure');
  assert(site.failures>0);
  assert.equal(await page.getAttribute('body','data-frame'),null);
  assert.equal(await page.getAttribute('#seek','aria-valuetext'),null);
  assert.equal(await page.inputValue('#seek'),'0');
  for(const id of ['name0','name1','name2'])assert.equal(await page.textContent('#'+id),'');
  for(const id of ['clock','timer','value0','value1','value2'])assert.equal(await page.textContent('#'+id),'—');
  for(const id of ['play','seek','next','prev'])assert(await page.isDisabled('#'+id));
  assert.equal(await page.locator('#events button').count(),0);
  site.blocked='';
  await page.click('#retry');
  await at(page,'bench',0);
  // A late error/seek callback from an obsolete media element cannot overwrite new evidence.
  await old.evaluate(v=>['error','seeked','ended'].forEach(k=>v.dispatchEvent(new Event(k))));
  await at(page,'bench',0);
  await old.dispose();
  await page.click('#next');await at(page,'bench',1);
}

async function verify(browser,site,width,height) {
  const page=await browser.newPage({viewport:{width,height},reducedMotion:width<600?'reduce':'no-preference'});
  page.setDefaultTimeout(live?45000:12000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{
    if(r.status()>=400 && !(site.blocked && r.url().endsWith(site.blocked) && r.status()===503))
      errors.push(r.url()+' '+r.status());
  });
  const visit=id=>page.goto(site.base+'lab.html#'+id,{waitUntil:'domcontentloaded'});
  try {
    await visit('route');
    await at(page,'route',0);
    if(!live)await controls(page,'route');
    await events(page,'route');
    for(const key of ['door','bench']){
      await page.click('#'+key);
      await at(page,key,0);
      if(!live)await controls(page,key);
      await events(page,key);
    }
    if(!live){
      await page.reload({waitUntil:'domcontentloaded'});await at(page,'bench',0);
      await pendingSwitch(page);
      await page.goto('about:blank');await visit('door');await at(page,'door',0);
      await page.goto('about:blank');await visit('stop');
      const stop=await page.evaluate(()=>window.FIELD_LAB.route.chapters.find(c=>c.id==='stop').frame);
      await at(page,'route',stop);
      if(width>600)await failure(page,site);
    }
    assert.deepEqual(errors,[]);
    console.log('OK',width,live?'published':'local','route / door / bench');
  } finally {await page.close()}
}

(async()=>{
  const opts={channel:process.env.BROWSER_CHANNEL || 'msedge',headless:true};
  if(live && process.env.PAGES_PROXY)opts.proxy={server:process.env.PAGES_PROXY};
  const site=live?{base:'https://sustechwla.github.io/edge-agent-ros/'}:await host();
  let browser;
  try {
    browser=await chromium.launch(opts);
    await verify(browser,site,1440,900);
    if(!live){
      await verify(browser,site,390,844);
      assert(site.ranges>0,'expected a real media byte-range request');
    }
  }finally{
    if(browser)await browser.close();
    if(!live)site.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
