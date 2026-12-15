// SDD-131 AC-3/4. Run from the repository root, add --live for a Pages smoke test.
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
    const name = pathname.slice(prefix.length) || 'index.html';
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


async function verify(browser,site,width,height) {
  const page=await browser.newPage({viewport:{width,height}});
  page.setDefaultTimeout(live?60000:16000);
  const errors=[],resources=new Set();
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>resources.add(new URL(r.url()).pathname));
  const url=site.base+'player/index.html';
  const frame=async i=>{
    await page.waitForFunction(index=>document.querySelector('#deck').dataset.frame===String(index)
        &&document.querySelector('#deck').ariaBusy==='false',i);
    const data=await page.evaluate(()=>{
      const get=id=>document.getElementById(id);
      const p=get('mainView').getContext('2d').getImageData(0,0,960,540).data;
      let hash=0;
      for(let i=0;i<p.length;i+=632) hash=(Math.imul(hash,31)+p[i])>>>0;
      return {load:+get('load').textContent,hash,m:+get('miles').textContent,
        width:document.body.scrollWidth,frame:+get('seek').value,stamp:get('clock').textContent};
    });
    assert.equal(data.frame,i);assert(data.hash>0);assert(data.width<=width);
    return data;
  };
  const shot=async tag=>{
    fs.mkdirSync('.ci-results/sdd131',{recursive:true});
    await page.screenshot({path:'.ci-results/sdd131/'+(live?'live-':'')+width+'-'+tag+'.png',fullPage:true});
  };
  try {
    await page.goto(url+'#perception-v2@129',{waitUntil:'domcontentloaded'});
    const events=await page.evaluate(()=>window.officeRun.events);
    const at=(name,n=0)=>events.filter(e=>e.kind===name)[n].at;
    const first=await frame(at('load'));
    assert.equal(first.load,650);
    assert.equal(first.stamp,'00:09.1');assert(await page.isVisible('#retired'));
    await shot('pickup');
    await page.click('#swap');
    assert.notEqual((await frame(first.frame)).hash,first.hash);
    await page.click('#swap');
    await page.click('#back');
    assert.equal((await frame(first.frame-1)).load,0);
    await page.click('#next');await frame(first.frame);
    await page.click('#scale');assert.equal(await page.getAttribute('#scale','aria-pressed'),'true');
    await page.click('#scale');
    await page.selectOption('#rate','2');await page.click('#play');
    await page.waitForFunction(f=>+document.querySelector('#seek').value>f+4,first.frame);
    await page.click('#play');
    assert(await page.evaluate(()=>document.querySelector('video').paused));
    for(const [slug,kind,n] of [['exit','door_start',0],['detour','closure'],['entry','door_start',1],
          ['handoff','recipient_verified'],['return','door_start',2],['home','door_start',3],['finish','finish']]){
      await page.click('#go-'+slug);
      const result=await frame(at(kind,n));
      assert.equal(result.load,result.frame<at('unload')?650:0);
      assert.equal(await page.isVisible('#retired'),false);
      if(slug==='finish')assert.equal(result.m,361.09);
      if(['handoff','detour'].includes(slug))await shot(slug);
    }
    const seek=i=>page.locator('#seek').evaluate((s,j)=>{s.value=j;s.dispatchEvent(new Event('input'))},i);
    await seek(at('door_crossing'));await frame(at('door_crossing'));
    assert(+(await page.innerText('#gap'))>3);
    await seek(at('replanned'));await frame(at('replanned'));await shot('detour2');
    await seek(at('unload'));assert.equal((await frame(at('unload'))).load,0);
    await page.evaluate(()=>{for(const key of ['exit','entry','return','finish','pickup'])
      document.getElementById('go-'+key).click()});
    await frame(first.frame);
    // SDD-137: the comparison uses the pinned frame, even when the camera changes.
    const pixels=id=>page.locator(id).evaluate(c=>c.toDataURL());
    await page.click('#road');
    await frame(at('closure'));
    assert.match(await page.textContent('#why'),/4\.9.*1\.58.*2\.6/);
    await page.click('#pin');
    const base=await pixels('#before');
    await page.click('#advance');await frame(883);
    assert.notEqual(await pixels('#after'),base);
    assert.match(await page.innerText('#measures'),/\+1\.58/);
    await page.click('#swap');
    assert.equal(await pixels('#before'),base);
    await page.click('#moments button:nth-child(3)');await frame(at('replanned'));
    const planned=await pixels('#map');
    await page.click('#prior');
    assert.notEqual(await pixels('#map'),planned);
    await page.click('#restore');await frame(at('closure'));
    await page.click('#clear');
    await page.click('#receipt');await frame(at('recipient_verified'));
    await page.click('#pin');
    await page.click('#moments button:nth-child(2)');await frame(at('unload'));
    assert.match(await page.innerText('#measures'),/-650/);
    await page.click('#clear');
    assert.deepEqual(errors,[]);
    assert(![...resources].some(x=>/survey-126|field\.js|overview\.js|continuous|\/run-/.test(x)));
    if(!live && width===1440){
      for(const key of ['#handoff','','#frame-0','#window-9']){
        await page.goto('about:blank');
        await page.goto(url+key,{waitUntil:'domcontentloaded'});
        await frame(key==='#handoff'?at('recipient_verified'):key==='#window-9'?first.frame:0);
      }
      for(const missing of ['office.mp4','office-map.webp','office-data.js']){
        site.blocked=missing;
        await page.reload({waitUntil:'domcontentloaded'});
        await page.waitForSelector('#failure:visible');
        assert(!await page.isVisible('#deck'));
      }
      site.blocked='';
      assert(site.failures>=3);
    }
    console.log(width, 'delivery, two cameras, stops, clocks, map, seek, fail-closed OK');
  } finally {await page.close()}
}

// AC-6. A shared chapter may be the first page visited, even without JavaScript.
async function verifyHome(browser,site,width,height) {
  const mobile=width<600;
  const page=await browser.newPage({viewport:{width,height},javaScriptEnabled:false,isMobile:mobile,hasTouch:mobile});
  try {
    // With scripts disabled DOMContentLoaded can precede the sticky header stylesheet.
    await page.goto(site.base+'player/index.html#handoff',{waitUntil:'load'});
    const home=page.locator('header a.home');
    assert(await home.isVisible(),'missing home link on direct entry');
    assert.match(await home.innerText(),/返回首页/);
    assert.equal(await home.getAttribute('href'),'../');
    const inView=()=>home.evaluate(a=>{
      const r=a.getBoundingClientRect();
      return r.left>=0 && r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight &&
        a.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    });
    assert(await inView(),'home link not reachable on entry');
    await page.evaluate(()=>scrollTo(0,document.documentElement.scrollHeight));
    assert(await page.evaluate(()=>scrollY>0),'expected a scrollable replay');
    assert(await inView(),'home link not reachable at the bottom');
    if(mobile)await home.tap();else await home.click();
    await page.waitForURL(site.base,{waitUntil:'domcontentloaded'});
    assert(await page.isVisible('main #top'));
    console.log(width,'direct handoff to project home without history or JS OK');
  } finally {await page.close()}
}

(async()=>{
  const opts={channel:process.env.BROWSER_CHANNEL || 'msedge',headless:true};
  if(live && process.env.PAGES_PROXY)opts.proxy={server:process.env.PAGES_PROXY};
  const site=live?{base:'https://sustechwla.github.io/edge-agent-ros/'}:await host();
  let browser;
  try {
    browser=await chromium.launch(opts);
    await verifyHome(browser,site,1280,600);
    await verifyHome(browser,site,320,560);
    await verify(browser,site,1440,900);
    if(!live){
      await verify(browser,site,390,844);
      await verify(browser,site,320,712);
      assert(site.ranges>0,'expected a real media byte-range request');
    }
  }finally{
    if(browser)await browser.close();
    if(!live)site.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
