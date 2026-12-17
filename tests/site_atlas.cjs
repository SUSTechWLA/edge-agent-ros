// SDD-141. Run from the repository root. --live checks GitHub Pages after deployment.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const http=require('node:http');
const {chromium}=require('playwright');
const live=process.argv.includes('--live');

async function serve(){
  if(live)return {base:'https://sustechwla.github.io/edge-agent-ros/',close(){}};
  const server=http.createServer((req,res)=>{
    const pathname=new URL(req.url,'http://127.0.0.1').pathname;
    const m=/^\/edge-agent-ros\/((?:favicon|xiaochi)\.svg|i18n\.js|atlas\/(?:[a-z][a-z0-9.]*\.(?:bin|css|html|js)))$/.exec(pathname);
    const file=m&&path.resolve(__dirname,'../docs/site',m[1]);
    if(!file||!fs.existsSync(file)){res.writeHead(404).end();return}
    const types={'.js':'text/javascript','.css':'text/css','.html':'text/html','.bin':'application/octet-stream','.svg':'image/svg+xml'};
    res.writeHead(200,{'Content-Type':types[path.extname(file)],'Cache-Control':'no-store'});
    fs.createReadStream(file).pipe(res);
  });
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  return {base:'http://127.0.0.1:'+server.address().port+'/edge-agent-ros/',close:()=>server.close()};
}

async function verify(browser,base,width){
  const page=await browser.newPage({viewport:{width,height:width===390?844:928},hasTouch:width<600,locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  page.setDefaultTimeout(live?95000:25000);
  const errors=[],requested=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=400)errors.push(r.status()+' '+r.url())});
  page.on('request',r=>{
    if(!r.url().startsWith(base))errors.push(r.url());
    if(r.url().endsWith('.bin'))requested.push(r.url().split('/').at(-1));
  });
  await page.goto(base+'atlas/index.html#NW_3');
  await page.waitForSelector('#replay:visible');
  assert.deepEqual(requested,['indoor.bin']);
  assert.equal(await page.locator('#zone option').count(),113);
  const target='.ci-results/sdd141/atlas';
  fs.mkdirSync(target,{recursive:true});
  const shot=async tag=>{
    const issues=await page.evaluate(()=>{
      const clipped=[...document.querySelectorAll('select,button,header,figure,article,nav,a,canvas')]
        .filter(e=>e.getClientRects().length).filter(e=>{
          const rect=e.getBoundingClientRect();return rect.left<-.5||rect.right>innerWidth+.5;
        });
      return [document.documentElement.scrollWidth>innerWidth,...clipped.map(e=>e.id||e.textContent)];
    });
    assert.deepEqual(issues,[false]);
    await page.screenshot({path:target+'/'+(live?'live-':'')+width+'-'+tag+'.png',fullPage:true});
  };
  assert.match(await page.getAttribute('#venue','href'),/#NW-3-slice/);
  await page.click('#play');
  await page.waitForFunction(()=>document.querySelector('#time').valueAsNumber>=2);
  await page.click('#play');
  await page.click('#home');
  assert.match(await page.innerText('#phase'),/返航/);
  await shot('inside');
  await page.click('#roam');
  await page.click('#home');
  assert.match(await page.innerText('#phase'),/返回/);
  assert.match(await page.innerText('#detail'),/经验/);
  await page.click('#obstacle');
  assert.equal(await page.inputValue('#speed'),'0.5');
  assert.match(await page.innerText('#detail'),/否决/);
  await shot('detour');
  await page.locator('#time').press('ArrowRight');
  assert.match(await page.innerText('#phase'),/拒绝/);
  await page.click('#home');
  assert.match(await page.innerText('#phase'),/重算/);
  await page.selectOption('#zone','outdoor');
  await page.waitForSelector('#replay:visible');
  assert.match(await page.innerText('#scope'),/室外/);
  await page.click('#home');
  assert.match(await page.innerText('#stats'),/78,?421/);
  await shot('outside');
  if(width<600)await page.locator('#roam').tap();
  await page.selectOption('#zone','E4_13');
  await page.waitForSelector('#replay:visible');
  assert.match(await page.innerText('#scope'),/E4/);
  assert.equal(await page.inputValue('#time'),'0');
  assert.equal(await page.getAttribute('#survey','aria-pressed'),'true');
  assert.deepEqual(requested,['indoor.bin','outdoor.bin']);
  assert.deepEqual(errors,[]);
  console.log(width,'113 cases, exploration, return, reuse, obstruction, recovery, floor jump, responsive layout OK');
  await page.close();
}
async function damaged(browser,base){
  const p=await browser.newPage({viewport:{width:320,height:720},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  await p.route('**/outdoor.bin',r=>r.fulfill({body:Buffer.from('cut')}));
  await p.goto(base+'atlas/index.html#outdoor');
  await p.waitForSelector('#failure:visible');
  assert(!await p.isVisible('#replay'));
  await p.selectOption('#zone','E1_1');
  await p.waitForSelector('#replay:visible');
  assert.match(await p.innerText('#scope'),/E1/);
  await p.unroute('**/outdoor.bin');
  const bad=fs.readFileSync(path.resolve(__dirname,'../docs/site/atlas/outdoor.bin'));
  bad[bad.length-6]^=4;
  await p.route('**/outdoor.bin',r=>r.fulfill({body:bad}));
  await p.selectOption('#zone','outdoor');
  await p.waitForSelector('#failure:visible');
  assert(!await p.isVisible('#replay'));
  await p.unroute('**/outdoor.bin');
  await p.click('#retry');
  await p.waitForSelector('#replay:visible');
  assert.match(await p.innerText('#scope'),/室外/);
  await p.goto(base+'atlas/index.html#not-a-level');
  await p.waitForFunction(()=>document.querySelector('#scope').textContent.startsWith('NW'));
  await p.close();
  console.log('truncation, corrupt data, retry and invalid case OK');
}
(async()=>{
  const web=await serve();
  const opts={channel:process.env.BROWSER_CHANNEL||'msedge',headless:true};
  if(live&&process.env.PAGES_PROXY)opts.proxy={server:process.env.PAGES_PROXY};
  let browser;
  try{
    browser=await chromium.launch(opts);
    for(const width of [1280,390])await verify(browser,web.base,width);
    if(!live)await damaged(browser,web.base);
  }finally{await browser?.close();web.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
