// SDD-143 AC-5. Local and deployed smoke tests and the optional homepage timelapse.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {chromium}=require('playwright');
const args=process.argv.slice(2),live=args.includes('--live'),record=args.includes('--record');
const root=path.resolve(__dirname,'../docs/site/survey');
const out=path.resolve(process.env.SURVEY_OUT||'artifacts/verification/sdd143-pages');
fs.mkdirSync(out,{recursive:true});
const type={'.js':'text/javascript','.html':'text/html','.json':'application/json','.css':'text/css',
  '.mp4':'video/mp4','.webp':'image/webp','.bin':'application/octet-stream','.svg':'image/svg+xml'};
async function host(){
  if(live)return {url:'https://sustechwla.github.io/edge-agent-ros/survey/index.html',close(){}};
  const server=http.createServer((req,res)=>{
    const p=new URL(req.url,'http://127.0.0.1').pathname;
    const name=p==='/edge-agent-ros/favicon.svg'?'../favicon.svg':p.replace(/^\/edge-agent-ros\/survey\//,'');
    const file=path.resolve(root,name),mime=type[path.extname(file)];
    if((name!=='../favicon.svg'&&path.dirname(file)!==root)||!mime||!fs.existsSync(file)){
      return res.writeHead(404).end();
    }
    res.writeHead(200,{'Content-Type':mime,'Content-Length':fs.statSync(file).size});
    const stream=fs.createReadStream(file);
    res.on('close',()=>stream.destroy());
    stream.on('error',()=>res.destroy());stream.pipe(res);
  });
  await new Promise((ok,fail)=>server.on('error',fail).listen(0,'127.0.0.1',ok));
  return {url:'http://127.0.0.1:'+server.address().port+'/edge-agent-ros/survey/index.html',close(){server.close()}};
}
const ready=async page=>{
  await page.waitForFunction(()=>document.querySelector('#replay')?.dataset.redraw||
    !document.querySelector('#retry')?.hidden,null,{timeout:120000});
  assert.ok(await page.isHidden('#loading'),await page.innerText('#loading'));
};
const render=async(page,m)=>{
  const prior=await page.evaluate(v=>{
    const el=document.querySelector('#seek');el.value=v;el.dispatchEvent(new Event('input'));
    return document.querySelector('#replay').dataset.redraw;
  },m);
  await page.waitForFunction(([v,previous])=>Math.abs(Number(document.querySelector('#seek').value)-v)<.05&&
    document.querySelector('#replay').dataset.redraw!==previous,[m,prior]);
};
async function movie(browser,url){
  const frames=fs.mkdtempSync(path.join(out,'survey-'));
  const page=await browser.newPage({viewport:{width:1280,height:938}});
  await page.goto(url+'?at=start');
  await ready(page);
  const clip=await page.locator('.stage').boundingBox();
  clip.width=Math.floor(clip.width/2)*2;clip.height=Math.floor(clip.height/2)*2;
  const m=Number(await page.getAttribute('#seek','max'));
  for(let n=0;n<240;n++){
    await render(page,n===239?m:m*n/239);
    await page.screenshot({clip,path:path.join(frames,String(n).padStart(3,'0')+'.png')});
    if(n%40===0)console.log(frames,'frame',n);
  }
  await page.close();
  const encode=(...args)=>require('node:child_process').execFileSync(process.env.FFMPEG_PATH||'ffmpeg',
    ['-v','error','-nostdin','-threads','1','-y',...args]);
  encode('-framerate','12','-i',path.join(frames,'%03d.png'),'-an','-c:v','libx264','-threads','2',
    '-crf','25','-g','24','-pix_fmt','yuv420p','-movflags','+faststart',path.join(root,'preview.mp4'));
  encode('-i',path.join(frames,'184.png'),'-c:v','libwebp','-quality','91',path.join(root,'preview.webp'));
  console.log('240 frames, 20 s, full range',m,fs.statSync(path.join(root,'preview.mp4')).size);
}
async function smoke(browser,url,w){
  const page=await browser.newPage({viewport:{width:w,height:w>850?956:844},reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  page.on('response',r=>{if(r.status()>=400)errors.push(r.status()+' '+r.url())});
  page.setDefaultTimeout(60000);
  const buildings=33;
  const {charges,tiles}=JSON.parse(fs.readFileSync(path.join(root,'manifest.json')));
  await page.goto(url+(w===820?'?at=charge':w<600?'?at=indoor':''));await ready(page);
  assert.equal(await page.locator('#cycles>div').count(),charges);
  if(w===820)assert.equal(await page.innerText('#action'),'停靠充电');
  const check=async()=>{
    const problems=await page.evaluate(()=>{
      const overflow=document.body.scrollWidth>innerWidth;
      const boxes=['.figures','.key','.head','#decision','#chapters','.controls','#mini'].map(q=>{
        const el=document.querySelector(q);
        return el.scrollWidth>el.clientWidth+1?q:'';
      }).filter(Boolean);
      return overflow?['body',...boxes]:boxes;
    });
    assert.deepEqual(problems,[],'layout at '+page.viewportSize().width);
  };
  const photo=async suffix=>page.screenshot({path:path.join(out,(live?'live':'local')+'-'+w+suffix+'.png')});
  await check();await photo('');
  assert.equal(await page.locator('#doors button').count(),buildings);
  if(w<600)assert.match(await page.innerText('#region'),/首层/);
  if(args.includes('--quick')){
    await page.click('#color');await page.waitForTimeout(400);await photo('-rgb');
    await page.click('#mini');await page.waitForTimeout(400);await photo('-rgb-follow');
    await page.close();return
  }
  await page.click('#sem');
  assert.equal(await page.getAttribute('#sem','aria-pressed'),'true');
  assert.equal(await page.isVisible('#legend'),true);
  let saved=0,power=0;
  for(const [jump,pattern] of [['finish',/完成返航/],['return',/返回起点/],['near',/补扫/],['dock',/低电回桩/],
                                ['charge',/停靠充电/],['resume',/恢复探索/],['start',/开始扫描/]]){
    await page.click('[data-at="'+jump+'"]');
    await page.locator('#action').filter({hasText:pattern}).waitFor();
    await check();
    if(jump==='finish'){
      assert.equal(await page.innerText('#seen'),'100%');assert.equal(await page.innerText('#near'),'100%');
      assert.equal(await page.innerText('#charges'),String(charges));
      await page.waitForFunction(n=>document.querySelector('#legend').dataset.tiles===String(n),tiles);
      await photo('-end');
      await page.click('#sem');
    }
    if(jump==='charge'){
      assert.equal(await page.innerText('#charges'),'1');
      assert.equal(await page.innerText('#semantic'),'充电桩');
      saved=Number((await page.innerText('#rev')).replace(/\D/g,''));
      power=parseFloat(await page.innerText('#battery'));
      const frame=await page.getAttribute('#replay','data-frame');
      const distance=await page.innerText('#distance');
      await page.click('#next');
      await page.waitForFunction(i=>Number(document.querySelector('#replay').dataset.frame)===i,Number(frame)+1);
      assert.equal(await page.innerText('#distance'),distance);
      assert.ok(parseFloat(await page.innerText('#battery'))>power);
      if(w===1440||w===390)await photo('-charge');
    }
    if(jump==='resume'){
      assert.ok(Number((await page.innerText('#rev')).replace(/\D/g,''))>=saved&&saved>0);
      assert.ok(parseFloat(await page.innerText('#battery'))>power);
    }
  }
  assert.equal(await page.locator('#doors button.past').count(),0);
  assert.equal(await page.innerText('#charges'),'0');
  await page.click('#sem');
  await page.waitForFunction(()=>document.querySelector('#legend').dataset.tiles==='1');
  await page.click('#sem');
  assert.equal(await page.getAttribute('#replay','data-frame'),'0');
  await page.click('#next');await page.waitForSelector('#replay[data-frame="1"]');
  await page.click('#prev');await page.waitForSelector('#replay[data-frame="0"]');
  await page.selectOption('#speed','128×');await page.click('#play');
  await page.waitForFunction(()=>Number(document.getElementById('seek').value)>20);
  await page.click('#play');assert.equal(await page.getAttribute('#play','aria-pressed'),'false');
  await page.locator('#moreCycles').click();
  assert.equal(await page.locator('#cycles>div:visible').count(),charges);
  await page.locator('#moreCycles').click();
  assert.equal(await page.locator('#cycles>div:visible').count(),3);
  await page.locator('#cycles div:last-child button:last-of-type').click();
  await page.locator('#action').filter({hasText:'恢复探索'}).waitFor();
  assert.equal(await page.innerText('#charges'),String(charges));
  await page.locator('#doors button').last().click();
  await page.waitForFunction(n=>document.querySelectorAll('#doors .past').length===n,buildings);
  assert.equal(await page.getAttribute('#follow','aria-pressed'),'true');
  await page.click('#color');assert.match(await page.innerText('#color'),/RGB/);
  await page.click('#trail');await page.click('#in');await page.focus('#big');
  await page.keyboard.press('ArrowLeft');await photo('-follow');
  await page.click('#mini');assert.equal(await page.getAttribute('#all','aria-pressed'),'true');
  await page.click('#above');await page.click('#reset');await check();
  await render(page,Number(await page.getAttribute('#seek','max'))*.5);
  if(w===1440){
    for(const width of [1280,1024,860,720,430]){
      await page.setViewportSize({width,height:720});
      await check();
      const play=await page.locator('#play').boundingBox();
      if(width>850)assert.ok(play.y+play.height<=720,'play below fold at '+width);
    }
  }
  assert.deepEqual(errors,[]);
  console.log(w,'views, energy, semantics, visits, seek, playback and reverse OK');
  await page.close();
}
async function rawReplay(browser,url,width){
  const page=await browser.newPage({viewport:{width,height:860}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{window.WebGL2RenderingContext=undefined});
  await page.goto(new URL('raw.html',url).href);
  await page.locator('#replay').waitFor({timeout:8000});
  assert.equal(await page.inputValue('#run'),'cycle33');
  for(const id of ['cycle33','atlas16','cycle30','cycle31','cycle32','cycle26','cycle27','cycle16','cycle17','cycle18','cycle19','atlas10','atlas11']){
    if(id!=='cycle33')await page.selectOption('#run',id);
    await page.locator('#replay').waitFor({timeout:8000});
    assert.equal(await page.getAttribute('#data','href'),id+'.json');
    const sealed=id.startsWith('cycle3')||id==='atlas16';
    assert.equal(await page.innerText('#version'),sealed?'3.0.6 开发复测':/^cycle2/.test(id)?'3.0.4 开发复测':'3.0.0 开发试验');
    assert.equal(await page.isVisible('#filtered'),sealed);
    assert.equal(await page.innerText('#depthLabel'),sealed?'采样 / 有效深度':'有效深度像素');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.equal(await page.inputValue('#seek'),'0');
    await page.locator('#seek').focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await page.innerText('#seq'),'#00001');
    await page.locator('#events button').last().click();
    assert.match(await page.innerText('#stop'),/BLOCKED/);
    if(id==='atlas16'){
      assert.match(await page.innerText('#recap'),/未核验车体静止.*室内标记命中 1\/33.*近访几何上界 25,172 \/ 13,831,090/);
      await page.getByRole('button',{name:'最后定位'}).click();
      assert.equal(await page.innerText('#seq'),'#11497');
      assert.equal(await page.innerText('#near'),'24701');
      await page.getByRole('button',{name:'定位中断'}).click();
      assert.equal(await page.innerText('#seq'),'#11498');
      assert.equal(await page.innerText('#phase'),'定位中断，指令归零');
      assert.match(await page.innerText('#why'),/缺少同期里程计，无法配对定位/);
      for(const k of ['#near','#area','#plans'])assert.equal(await page.innerText(k),'—');
      assert.equal(await page.innerText('#laser'),'12742 / 10862');
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:path.join(out,'raw-atlas16-'+width+'.png')});
    }
    if(id==='cycle33'){
      assert.match(await page.innerText('#recap'),/3 次充电，2 次有效续扫.*924、1、0 格.*仅 \+1 格/);
      await page.getByRole('button',{name:'重返 2'}).click();
      assert.match(await page.innerText('#why'),/探索新增 0 格/);
      await page.getByRole('button',{name:'仅 +1 格'}).click();
      assert.equal(await page.innerText('#seq'),'#01405');
      assert.match(await page.innerText('#why'),/探索新增 1 格/);
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:path.join(out,'raw-306-'+width+'.png')});
      await page.getByRole('button',{name:'补能 3'}).click();
      assert.equal(await page.innerText('#contact'),'接通');
    }
    if(id==='cycle30'||id==='cycle32'){
      assert.match(await page.innerText('#recap'),/途中停止，未到桩/);
      assert.doesNotMatch(await page.innerText('#recap'),/回桩停止/);
    }
    if(id==='cycle26'){
      await page.click('#play');
      await page.waitForFunction(()=>+document.querySelector('#seek').value>2,null,{timeout:3000});
      await page.click('#play');
      await page.locator('#events button').nth(2).click();
      assert.equal(await page.innerText('#contact'),'接通');
      assert.equal(await page.innerText('#seq'),'#00260');
      await page.locator('#events button').nth(5).click();
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:path.join(out,'raw-'+width+'.png')});
      await page.click('#zoom');
      assert.equal(await page.getAttribute('#zoom','aria-pressed'),'true');
    }
    if(id==='cycle18'||id==='cycle31')assert.match(await page.innerText('#recap'),/未续扫/);
    if(id==='atlas11')assert.match(await page.innerText('#recap'),/进展/);
  }
  if(!live){
    await page.route('**/cycle16.json',r=>r.fulfill({body:'{}'}));
    await page.selectOption('#run','cycle16');
    await page.getByText(/无法核对/).waitFor({timeout:3000});
    assert.equal(await page.isVisible('#replay'),false);
    assert.equal(await page.isVisible('#data'),false);
  }
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(width,'raw sensor replay, keyboard, trial isolation and integrity OK');
}
(async()=>{
  const server=await host();
  const flags=['--enable-unsafe-swiftshader','--use-angle=swiftshader'];
  if(live&&process.env.PAGES_PROXY)flags.push('--proxy-server='+process.env.PAGES_PROXY);
  const browser=await chromium.launch({headless:true,channel:process.env.BROWSER_CHANNEL||undefined,args:flags});
  try{
    if(record){assert(!live);return await movie(browser,server.url)}
    for(const w of [1440,390,320])await rawReplay(browser,server.url,w);
    if(args.includes('--raw'))return;
    for(const w of (args.includes('--quick')?[1440,390]:[1440,390,320,820]))await smoke(browser,server.url,w);
    if(!live&&!args.includes('--quick'))for(const mode of ['no-webgl','corrupt','missing']){
      const page=await browser.newPage({viewport:{width:390,height:810}});
      if(mode==='no-webgl')await page.addInitScript(()=>{window.WebGL2RenderingContext=undefined});
      else if(mode==='missing')await page.route('**/cloud.bin',r=>r.fulfill({status:404,body:'missing'}));
      else await page.route('**/trace.bin',r=>r.fulfill({body:'invalid'}));
      await page.goto(server.url);
      await page.locator('#retry').waitFor();
      assert.equal(await page.isDisabled('#play'),true);
      assert(await page.isVisible('#movie video'));assert(await page.isVisible('#results'));
      console.log(mode,'frozen controls and fallback OK');
      await page.close();
    }
  }finally{await browser.close();server.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
