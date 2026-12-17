// SDD-141 AC-3/4. Run from the repository root, add --live for a Pages smoke test.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require('playwright');
const live = process.argv.includes('--live');
const root = path.resolve(__dirname, '../docs/site');
const prefix = '/edge-agent-ros/';
const mime = {'.mp4':'video/mp4','.css':'text/css', '.js':'text/javascript', '.html':'text/html', '.svg':'image/svg+xml',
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


(async()=>{
  const server=live?{base:'https://sustechwla.github.io/edge-agent-ros/',close(){}}:await host();
  const args=['--enable-unsafe-swiftshader','--use-angle=swiftshader'];
  if(live&&process.env.PAGES_PROXY)args.push('--proxy-server='+process.env.PAGES_PROXY);
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL||undefined,args});
  const out='artifacts/verification/sdd141-pages';
  fs.mkdirSync(out,{recursive:true});
  try{
    if(process.argv.includes('--record')){
      assert(!live);
      const page=await browser.newPage({viewport:{width:1320,height:970},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
      await page.goto(server.base+'missions/index.html');
      await page.waitForSelector('#play:enabled');
      assert(await page.locator('#message').isHidden());
      // Original stage only. Sample t = n + 0.7 s (one camera tick per second).
      const clip=await page.locator('.stage').boundingBox();
      clip.width=Math.floor(clip.width/2)*2;clip.height=Math.floor(clip.height/2)*2;
      const frames=fs.mkdtempSync(path.resolve(out,'frames-'));
      for(let n=0;n<252;n++){
        await page.evaluate(t=>{
          const seek=document.querySelector('#seek');
          seek.value=t;seek.dispatchEvent(new Event('input'));
        },n+.7);
        await page.waitForFunction(t=>{
          const v=document.querySelector('#camera');
          return !v.seeking&&v.readyState>=2&&Math.abs(v.currentTime-t)<.02&&document.querySelector('#missing').hidden;
        },n+.7);
        await page.screenshot({clip,path:path.join(frames,String(n).padStart(3,'0')+'.png')});
      }
      const encode=(...args)=>require('node:child_process').execFileSync(process.env.FFMPEG_PATH||'ffmpeg',
        ['-v','error','-nostdin','-threads','1','-y',...args]);
      encode('-framerate','12','-i',path.join(frames,'%03d.png'),'-an','-c:v','libx264','-threads','2',
        '-crf','24','-g','24','-pix_fmt','yuv420p','-movflags','+faststart',path.join(root,'missions/preview.mp4'));
      encode('-i',path.join(frames,'137.png'),'-c:v','libwebp','-quality','90',path.join(root,'missions/preview.webp'));
      console.log('Recorded 252 measured samples, 21 seconds at 12 fps',frames);
      return;
    }
    for(const width of [1440,390]){
      const page=await browser.newPage({viewport:{width,height:width>400?970:844},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      page.on('response',r=>{if(r.status()>=400)errors.push(r.url())});
      await page.goto(server.base+'missions/index.html'+(width<400?'?at=blocked':''),{timeout:90000});
      const wait=async()=>page.waitForFunction(()=>!document.getElementById('play').disabled&&
        document.getElementById('camera').readyState>=2&&!document.getElementById('camera').seeking,null,{timeout:90000});
      await wait();
      assert(await page.locator('#message').isHidden(),await page.innerText('#message'));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.match(await page.innerText('#event'),width===390?/受阻/:/复用/);
      await page.screenshot({path:out+'/'+(live?'live-':'local-')+width+'.png'});
      assert.match(await page.textContent('#engine'),width===390?/已撤销/:/重新核验/);
      await page.click('#slice');assert.equal(await page.innerText('#slice'),'仅当前帧');
      await page.click('#slice');assert.equal(await page.innerText('#slice'),'累计全图');
      await page.click('#slice');
      await page.click('#atlas');await page.click('#color');await page.click('#range');
      assert.equal(await page.textContent('#range'),'4 m');
      await page.click('[data-at="indoor"]');await wait();
      assert.match(await page.innerText('#engine'),/探索边界/);
      assert.match(await page.innerText('#revision'),/r194/);
      await page.click('[data-at="finish"]');await wait();
      assert.match(await page.innerText('#event'),/已返航/);
      assert.match(await page.innerText('#travel'),/^49\.0/);
      await page.click('[data-at="mapping"]');await wait();
      assert.match(await page.innerText('#total'),/^00:00\s+0 点$/);
      await page.click('#play');
      await page.waitForFunction(()=>document.querySelector('#camera').currentTime>1);
      await page.click('#play');
      assert.doesNotMatch(await page.innerText('#total'),/\s0 点$/);
      assert.equal(await page.locator('#decisions button').count(),11);
      await page.locator('#decisions button').nth(1).click();await wait();
      assert.match(await page.innerText('#direct'),/直线未通过/);
      assert.match(await page.innerText('#desc'),/305/);
      await page.click('#block2');await wait();
      assert.match(await page.innerText('#diagnosis'),/3\.21/);
      await page.click('[data-at="restart"]');await wait();
      assert.match(await page.innerText('#desc'),/step\/3/);
      const chapters=page.locator('#moments button');
      await chapters.first().waitFor();
      assert((await chapters.count())>=5);
      if(width>400){
        await chapters.first().click();
        await page.waitForFunction(()=>document.querySelector('#long').currentTime>1&&
          document.querySelector('#long').readyState>=2,null,{timeout:60000});
        await page.locator('#long').evaluate(v=>v.pause());
        const old=await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai'});
        await old.goto(server.base+'player/index.html#perception-v2@129');
        await old.waitForURL('**/survey/index.html*',{waitUntil:'domcontentloaded'});
        await old.close();
      }
      assert.deepEqual(errors,[]);
      console.log(width,live?'live':'local','jumps, RGB, poses, WebGL and cross-checks passed');
      await page.close();
    }
    if(!live){
      assert(server.ranges>0);
      server.blocked='cloud.bin';
      const page=await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai'});
      await page.goto(server.base+'missions/index.html');
      await page.waitForFunction(()=>document.querySelector('#message').textContent.includes('未加载'));
      assert(await page.locator('a[href="survey.mp4"]').isVisible());
    }
  }finally{await browser.close();server.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
