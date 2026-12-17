// SDD-133 AC-1/2/3. Run from the repository root, add --live for a Pages smoke test.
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
  '.jpg':'image/jpeg', '.webp':'image/webp', '.png':'image/png', '.bin':'application/octet-stream','.json':'application/json'};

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


async function poster(browser,site){
  const page=await browser.newPage({viewport:{width:1880,height:1100},deviceScaleFactor:1.5,locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  // Retain just the final rendered canvas in this offline capture. Browser UI is not part of the poster.
  await page.addInitScript(()=>{
    const original=HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext=function(type,options){
      if(type==='webgl2')options={...options,preserveDrawingBuffer:true};
      return original.call(this,type,options);
    };
  });
  await page.goto(site.base+'explore/index.html');
  await page.waitForSelector('body.ready',{timeout:70000});
  const data=await page.locator('#world').evaluate(c=>c.toDataURL('image/webp',.945));
  assert(data.startsWith('data:image/webp;base64,'));
  const bytes=Buffer.from(data.split(',')[1],'base64');
  assert(bytes.length>50000&&bytes.length<2*1024*1024);
  // Retain only the encoded sRGB frame. Some Edge versions include a display ICC profile.
  let payload;
  for(let i=12;i<bytes.length;){
    const size=bytes.readUInt32LE(i+4),end=i+8+size+(size&1);
    if(bytes.toString('ascii',i,i+4)==='VP8 ')payload=bytes.subarray(i,end);
    i=end;
  }
  assert(payload);
  const poster=Buffer.concat([bytes.subarray(0,12),payload]);
  poster.writeUInt32LE(poster.length-8,4);
  fs.writeFileSync(path.join(root,'explore/poster.webp'),poster);
  console.log('WebP',poster.length);
  await page.close();
}

async function verify(browser,site,width,height){
  const page=await browser.newPage({viewport:{width,height},hasTouch:width<600,reducedMotion:'reduce',locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  page.setDefaultTimeout(live?95000:50000);
  const failures=[];
  page.on('pageerror',e=>failures.push(e.message));
  page.on('console',m=>{if(m.type()==='error')failures.push(m.text().slice(0,400))});
  page.on('response',r=>{if(r.status()>=400)failures.push(r.url()+' '+r.status())});
  const out='.ci-results/sdd133/';
  fs.mkdirSync(out,{recursive:true});
  const start=Date.now();
  try{
    await page.goto(site.base+'explore/index.html',{waitUntil:'domcontentloaded'});
    await page.waitForSelector('body.ready');
    console.log(width,live?'online':'local','initial ready',Date.now()-start,'ms');
    async function shot(name){
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
      await page.screenshot({path:out+(live?'live-':'')+width+'-'+name+'.png'});
      const clipped=await page.evaluate(()=>Array.from(document.querySelectorAll('button,header,.links,#panel'))
        .filter(el=>el.getClientRects().length&&el.closest('#list')===null)
        .filter(el=>{const b=el.getBoundingClientRect();return b.left<-.5||b.right>innerWidth+1||b.bottom>innerHeight+1})
        .map(el=>el.id||el.innerText));
      assert.deepEqual(clipped,[],name);
    }
    const check=async(mode,level=1)=>page.waitForSelector('#viewport[data-mode="'+mode+'"][data-level="'+level+'"]');
    const visit=async(id,mode,level=1)=>{
      await page.evaluate(id=>{location.hash=id},id);
      await check(mode,level);
    };
    await check('all');
    assert.equal(await page.locator('#list button').count(),34);
    await shot('all');
    await page.click('#browse');await page.fill('#filter','图书');
    assert.equal(await page.locator('#list button:visible').count(),1);
    await page.click('[data-key="NW"]');await check('focus');
    assert.match(await page.innerText('#title'),/图书/);
    await page.click('#enter');await check('walk');
    await page.click('#enter');await page.waitForSelector('#use:visible');
    await page.click('#use');await page.waitForFunction(()=>document.querySelector('#use').textContent.includes('复位'));
    await shot('library');
    await page.click('#slice');await check('slice');
    await page.selectOption('#floor','3');await check('slice',3);
    await page.click('#secondary');await page.waitForFunction(()=>document.querySelector('#caption').textContent.includes('仿真参考线'));
    await shot('route');
    const rect=await page.locator('#world').boundingBox();
    const pick=(x,y)=>width<600?page.touchscreen.tap(rect.x+rect.width*x,rect.y+rect.height*y):
      page.mouse.click(rect.x+rect.width*x,rect.y+rect.height*y);
    await pick(.50,.48);
    await page.waitForFunction(()=>document.querySelector('#caption').textContent.includes('栅格试算'),null,{timeout:6000});
    const accepted=await page.textContent('#caption');
    await pick(.49,.53);
    await page.waitForFunction(()=>document.querySelector('#message').textContent.includes('原路线已保留'),null,{timeout:6000});
    assert.equal(await page.textContent('#caption'),accepted);
    await page.click('#enter');await check('walk',3);
    await page.click('#all');await check('all');
    await page.click('#labels');assert.equal(await page.isVisible('#markers'),false);
    await page.click('#labels');
    await page.click('#sun');await shot('dusk');
    await page.click('#sun');
    await visit('E4-13-lobby','walk',13);
    await page.click('#down');await check('walk',12);
    await page.click('#up');await check('walk',13);
    await shot('top');
    await visit('E1-1-lobby','walk');
    await page.waitForSelector('#use:visible');
    await page.keyboard.press('e');
    await page.waitForFunction(()=>document.querySelector('#use').textContent.includes('关闭'));
    await shot('door');
    if(width<600){
      await page.touchscreen.tap(32,110);
      await page.keyboard.press('Escape');
      await visit('E1-1-exhibit','walk');
      await page.waitForFunction(()=>document.querySelector('#use').textContent.includes('展台'));
      await shot('packet');
    }
    if(!live){
      await visit('NW-65-lobby','all');
      await page.click('#help');await page.waitForSelector('#guide[open]');await page.click('#dismiss');
      await page.click('#walk');await check('walk');
      await page.keyboard.down('w');await page.waitForTimeout(600);await page.keyboard.up('w');
      await page.keyboard.press('Escape');await check('all');
    }
    assert.deepEqual(failures,[]);
    console.log('Verified',width,'selection, exhibits, floors, trial, lighting, door');
  } finally {await page.close()}
}

async function errors(browser,site){
  for(const key of ['webgl','rooms.bin','trees.bin']){
    const p=await browser.newPage({viewport:{width:380,height:740},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    if(key==='webgl')await p.addInitScript(()=>{window.WebGL2RenderingContext=undefined});
    else if(key==='trees.bin')await p.route('**/trees.bin',r=>r.fulfill({body:'bad'}));
    else site.blocked=key;
    await p.goto(site.base+'explore/index.html',{waitUntil:'domcontentloaded'});
    await p.waitForSelector('#fallback:visible',{timeout:35000});
    assert(!await p.isVisible('#enter'));
    assert.equal(await p.getAttribute('#fallback a:first-child','href'),'poster.webp');
    site.blocked='';await p.close();
    console.log('Fallback OK',key);
  }
}
(async()=>{
  const site=live?{base:'https://sustechwla.github.io/edge-agent-ros/'}:await host();
  let browser;
  try{
    const opts={channel:process.env.BROWSER_CHANNEL||'msedge',headless:true,
      args:['--enable-unsafe-swiftshader','--use-angle=swiftshader']};
    if(live && process.env.PAGES_PROXY)opts.proxy={server:process.env.PAGES_PROXY};
    browser=await chromium.launch(opts);
    if(!live&&process.argv.includes('--poster'))return await poster(browser,site);
    await verify(browser,site,1440,900);
    await verify(browser,site,390,844);
    if(!live)await errors(browser,site);
  }finally{await browser?.close();if(!live)site.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
