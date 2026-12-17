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
  let intercept;
  const server=http.createServer((req,res)=>{
    const p=new URL(req.url,'http://127.0.0.1').pathname;
    const icon=/^\/edge-agent-ros\/((?:favicon|xiaochi)\.svg|i18n\.js)$/.exec(p);
    const name=icon?'../'+icon[1]:p.replace(/^\/edge-agent-ros\/survey\//,'');
    const file=path.resolve(root,name),mime=type[path.extname(file)];
    if((!icon&&path.dirname(file)!==root)||!mime||!fs.existsSync(file)){
      return res.writeHead(404).end();
    }
    if(intercept?.(name,res))return;
    res.writeHead(200,{'Content-Type':mime,'Content-Length':fs.statSync(file).size});
    const stream=fs.createReadStream(file);
    res.on('close',()=>stream.destroy());
    stream.on('error',()=>res.destroy());stream.pipe(res);
  });
  await new Promise((ok,fail)=>server.on('error',fail).listen(0,'127.0.0.1',ok));
  return {url:'http://127.0.0.1:'+server.address().port+'/edge-agent-ros/survey/index.html',intercept(handler){intercept=handler},close(){server.close()}};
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
  const page=await browser.newPage({viewport:{width:1280,height:938},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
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
  const page=await browser.newPage({viewport:{width:w,height:w>850?956:844},reducedMotion:'reduce',locale:'zh-CN',timezoneId:'Asia/Shanghai'});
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
// The local server holds both real response streams open. Their close events
// prove cancellation rather than just the absence of stale data in the DOM.
async function splitChecks(browser,local){
  const page=await browser.newPage({viewport:{width:390,height:860},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  const parts=[1,2].map(n=>fs.readFileSync(path.join(root,'path-j-'+n+'.bin')));
  const sent=128*1024;
  const jobs=new Map(),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  local.intercept((name,res)=>{
    const i=['path-j-1.bin','path-j-2.bin'].indexOf(name);
    if(i<0)return false;
    const bytes=parts[i];
    const cancelled=new Promise(resolve=>res.once('close',()=>resolve(!res.writableEnded)));
    jobs.set(i,{cancelled,finish(extra=0){res.end(bytes.subarray(sent,bytes.length+extra))}});
    res.writeHead(200,{'Content-Type':type['.bin'],'Cache-Control':'no-store'});
    res.write(bytes.subarray(0,sent));
    return true;
  });
  const begin=async()=>{
    jobs.clear();
    await page.selectOption('#run','path-j');
    await page.getByText(/正在读取分片 0 \/ 2.*已接收 10%/).waitFor({timeout:3000});
    assert.equal(jobs.size,2,'both downloads must start before a response completes');
    for(const k of ['#replay','#data','#part2'])assert.equal(await page.isVisible(k),false);
  };
  const aborted=async indices=>{
    let timer;
    try{
      const deadline=new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(Error('old downloads still open')),3000);
      });
      const closed=Promise.all(indices.map(i=>jobs.get(i).cancelled));
      assert.ok((await Promise.race([closed,deadline])).every(Boolean));
    }finally{clearTimeout(timer)}
  };
  const restore=async()=>{
    await page.selectOption('#run','dock-c');
    await page.locator('#replay').waitFor({timeout:8000});
    assert.equal(await page.getAttribute('#data','href'),'dock-c.json');
  };
  try{
    await page.goto(new URL('raw.html?run=unknown',local.url).href);
    await begin();
    jobs.get(1).finish();
    await page.getByText(/正在读取分片 1 \/ 2.*已接收 55%/).waitFor({timeout:3000});
    assert.equal(await page.isVisible('#replay'),false);
    jobs.get(0).finish();
    await page.locator('#replay').waitFor({timeout:8000});
    assert.equal(await page.getAttribute('#seek','max'),'75605');
    assert.equal(await page.getAttribute('#part2','href'),'path-j-2.bin');

    await restore();
    await begin();
    await restore();
    await aborted([0,1]);
    assert.equal(await page.isVisible('#loading'),false);
    assert.equal(await page.isVisible('#part2'),false);

    await begin();
    jobs.get(0).finish(-1);
    await page.getByText(/无法核对/).waitFor({timeout:3000});
    await aborted([1]);
    for(const k of ['#replay','#data','#part2'])assert.equal(await page.isVisible(k),false);
    await restore();

    // A different gzip timestamp leaves the decompressed JSON valid. Only
    // the pinned digest of the concatenated bytes should reject this.
    parts[0][4]^=1;
    await begin();
    jobs.get(0).finish();
    jobs.get(1).finish();
    await page.getByText(/无法核对/).waitFor({timeout:3000});
    for(const k of ['#replay','#data','#part2'])assert.equal(await page.isVisible(k),false);
    assert.deepEqual(errors,[]);
    console.log('split replay: concurrent requests, reverse completion, cancellation, size and SHA-256 OK');
  }finally{
    local.intercept(null);
    await page.close();
  }
}
async function rawReplay(browser,url,width){
  const page=await browser.newPage({viewport:{width,height:860},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{window.WebGL2RenderingContext=undefined});
  await page.goto(new URL('raw.html',url).href);
  await page.locator('#replay').waitFor({timeout:8000});
  const preferred='dock-j';
  assert.equal(await page.inputValue('#run'),preferred);
  const level=page.locator('.level[href="raw.html?run=dock-o"]');
  assert.ok(await level.isVisible());
  assert.match(await level.innerText(),/连续 9 次有效续扫，第 10 次无新增/);
  await level.click();
  await page.locator('#replay').waitFor({timeout:8000});
  assert.equal(await page.inputValue('#run'),'dock-o');
  assert.equal(await page.evaluate(()=>performance.getEntriesByType('resource').some(r=>r.name.endsWith('/path-e.bin'))),false);
  assert.match(await page.innerText('.repeat'),/dock-j 有效续扫 6 次.*dock-extended 仅 2 次/);
  assert.ok(await page.locator('.repeat a[href="raw.html?run=dock-extended"]').isVisible());
  assert.match(await page.innerText('.compare'),/dock-g 六轮中五轮有效.*未制作回放/);
  // Capture the viewport with the terminal evidence. Long pages need not
  // fit into a single compositor surface.
  const blockedShot=async name=>{
    await page.locator('.result').scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(out,'raw-'+name+'-'+width+'.png')});
  };
  const dock={
    'dock-o':['3.1.10 重力对齐',[1950,1704,505,258,121,197,68,7,168,0],6092,'0.421'],
    'dock-j':['3.1.5 长程复测',[939,215,157,60,6,17],2636,'0.420'],
    'dock-k':['3.1.5 长程复测',[948,150,144,75,18],2703,'0.410'],
    'dock-extended':['3.1.5 长程复测',[954,424,0],2630,'0.421'],
    'dock-i':['3.1.4 回桩复测',[935,385,4,0],2626,'0.421'],
    'dock-h':['3.1.3 返航复测',[947,0],2072,'0.410'],
    'dock-e':['3.1.2 目标排序',[982,120,286,0],2616,'0.410'],
    'dock-f':['3.1.2 目标排序',[935,385,4,0],2626,'0.421'],
    'dock-c':['3.1.1 续扫复测',[1081,292,0],2650,'0.410'],
    'dock-d':['3.1.1 续扫复测',[926,97,0],2095,'0.421']
  };
  await page.goto(new URL('raw.html?run=unknown',url).href);
  await page.getByText(/未找到该试次/).waitFor({timeout:3000});
  assert.equal(await page.isVisible('#replay'),false);
  await page.goto(new URL('raw.html?run=dock-d',url).href);
  await page.locator('#replay').waitFor({timeout:8000});
  assert.equal(await page.inputValue('#run'),'dock-d');
  await page.goto(new URL('raw.html?run=dock-c',url).href);
  for(const id of ['dock-c',...Object.keys(dock).filter(id=>id!=='dock-c'),'path-j','path-e','cycle33','atlas16','cycle30','cycle31','cycle32','cycle26','cycle27','cycle16','cycle17','cycle18','cycle19','atlas10','atlas11']){
    if(id!=='dock-c')await page.selectOption('#run',id);
    await page.locator('#replay').waitFor({timeout:8000});
    const split=id==='path-j',full=split||id==='path-e';
    assert.equal(await page.getAttribute('#data','href'),split?'path-j-1.bin':id+(full?'.bin':'.json'));
    assert.equal(await page.isVisible('#part2'),split);
    const motion=full||id.startsWith('dock-');
    const sealed=motion||id.startsWith('cycle3')||id==='atlas16';
    assert.equal(new URL(page.url()).searchParams.get('run'),id);
    assert.equal(await page.isVisible('#motion'),motion);
    assert.equal(await page.innerText('#sdd'),motion?'SDD-145':'SDD-144');
    assert.equal(await page.innerText('#version'),split?'3.1.11 满电探索':full?'3.1.5 长程复测':motion?dock[id][0]:sealed?'3.0.6 开发复测':/^cycle2/.test(id)?'3.0.4 开发复测':'3.0.0 开发试验');
    assert.equal(await page.isVisible('#filtered'),sealed);
    assert.equal(await page.innerText('#depthLabel'),sealed?'采样 / 有效深度':'有效深度像素');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.equal(await page.inputValue('#seek'),'0');
    await page.locator('#seek').focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await page.innerText('#seq'),'#00001');
    await page.locator('#events button').last().click();
    assert.match(await page.innerText('#stop'),/BLOCKED/);
    if(split){
      assert.equal(await page.getAttribute('#part2','href'),'path-j-2.bin');
      assert.equal(await page.innerText('#seq'),'#75605');
      assert.equal(await page.innerText('#clock'),'02:06:00.6 / 02:06:00.6');
      assert.equal(await page.innerText('#phase'),'覆盖进度停滞');
      assert.match(await page.innerText('#why'),/撤退 90 秒.*新增 11 格/);
      assert.match(await page.innerText('#recap'),/1745\.06 m.*33\.78.*95\.49.*0\/33.*1\.626%/);
      assert.match(await page.innerText('#stop'),/coverage_stalled.*#75605 有定位回执.*#75606.*0\.26 \/ 1\.75 rad\/s/);
      assert.equal(await page.innerText('#angular'),'转向 0.000 rad/s');
      assert.equal(await page.innerText('#near'),'218944');
      await blockedShot('path-j-stop');
      await page.getByRole('button',{name:'末段撤退'}).click();
      assert.equal(await page.innerText('#seq'),'#74705');
      assert.equal(await page.innerText('#near'),'218933');
      await page.getByRole('button',{name:'撤退末帧'}).click();
      assert.equal(await page.innerText('#seq'),'#75604');
      assert.match(await page.innerText('#why'),/90\.0 秒.*新增 11 格/);
      await page.getByRole('button',{name:'120 分钟'}).click();
      assert.equal(await page.innerText('#clock'),'02:00:00.0 / 02:06:00.6');
      assert.equal(await page.innerText('#near'),'209857');
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:path.join(out,'raw-path-j-'+width+'.png')});
    }else if(full){
      assert.equal(await page.innerText('#seq'),'#40783');
      assert.equal(await page.innerText('#clock'),'01:07:58.4 / 01:07:58.4');
      assert.equal(await page.innerText('#phase'),'配准点云未配对');
      assert.match(await page.innerText('#why'),/有同期里程计时标.*此帧无可用定位/);
      assert.match(await page.innerText('#recap'),/888\.986 m.*室内标记命中 0\/33.*128,544 \/ 13,831,090 格（0\.929%）/);
      assert.match(await page.innerText('#stop'),/#40783 缺少定位.*#40784.*0\.75 \/ -0\.75 rad\/s/);
      assert.equal(await page.innerText('#angular'),'转向 0.000 rad/s');
      assert.equal(await page.innerText('#linear'),'线速 0.000 m/s');
      for(const k of ['#near','#area','#plans'])assert.equal(await page.innerText(k),'—');
      await blockedShot('path-e-stop');
      await page.getByRole('button',{name:'最后定位'}).click();
      assert.equal(await page.innerText('#seq'),'#40782');
      assert.equal(await page.innerText('#angular'),'右转 -0.600 rad/s');
      assert.equal(await page.innerText('#near'),'125456');
      await page.getByRole('button',{name:'60 分钟'}).click();
      assert.equal(await page.innerText('#clock'),'01:00:00.0 / 01:07:58.4');
      assert.equal(await page.innerText('#near'),'108432');
      await page.locator('#seek').focus();
      await page.keyboard.press('ArrowLeft');
      assert.equal(await page.innerText('#clock'),'59:59.9 / 01:07:58.4');
      await page.keyboard.press('ArrowRight');
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.screenshot({path:path.join(out,'raw-path-e-'+width+'.png')});
    }else if(motion){
      const pending=id==='dock-k',budget=id==='dock-j'||pending;
      assert.match(await page.innerText('#phase'),pending?/续程中耗尽帧数预算/:budget?/探索中耗尽帧数预算/:/定位有效，决策阻断/);
      const [,gains,near,vx]=dock[id],n=gains.length;
      const why=await page.innerText('#why');
      if(pending){
        assert.match(why,/第 6 次充电后未抵达暂停点/);
        assert.match(await page.innerText('#recap'),/6 次充电，5 次重返，5 次有效续扫/);
        assert.equal(await page.getByRole('button',{name:'重返 6'}).count(),0);
      }else assert.ok(why.includes('探索新增 '+gains.at(-1)+' 格。'));
      assert.match(await page.innerText('#stop'),/收到指令，未核验车体静止/);
      if(budget){
        assert.match(why,/轮速仍非零，未再回桩/);
        assert.match(await page.innerText('#stop'),pending?/frame_budget.*#4499.*#4500.*5\.24 \/ 5\.25 rad\/s/:/frame_budget.*#4499.*#4500.*4\.54 \/ 4\.60 rad\/s/);
        assert.equal(await page.innerText('#contact'),'断开');
        assert.equal(await page.getByRole('button',{name:'决策阻断'}).count(),0);
      }else if(id==='dock-f'){
        assert.match(why,/未到桩/);
        assert.match(await page.innerText('#stop'),/轮速反馈.*0\.75 \/ -0\.75 rad\/s/);
        assert.equal(await page.innerText('#contact'),'断开');
      }else{
        assert.ok(why.includes('第 '+(n+1)+' 次回桩后未充电'));
        assert.equal(await page.innerText('#contact'),'接通');
      }
      assert.ok((await page.innerText('#recap')).includes(gains.join('、')+' 格'));
      assert.equal(await page.innerText('#near'),String(near));
      assert.equal(await page.innerText('#linear'),'线速 0.000 m/s');
      assert.equal(await page.innerText('#angular'),'转向 0.000 rad/s');
      if(pending){
        await page.getByRole('button',{name:'补能 6'}).click();
        assert.equal(await page.innerText('#seq'),'#04073');
        assert.equal(await page.innerText('#contact'),'接通');
        await page.getByRole('button',{name:'续程 6'}).click();
        assert.equal(await page.innerText('#seq'),'#04295');
        assert.equal(await page.innerText('#phase'),'返回暂停点');
      }
      if(id==='dock-o'){
        assert.match(await page.innerText('#recap'),/10 次充电，10 次重返，9 次有效续扫/);
        assert.match(await page.innerText('#stop'),/#8127.*#8128/);
        await page.getByRole('button',{name:'+168 格'}).click();
        assert.match(await page.innerText('#why'),/第 9 次重返后，探索新增 168 格/);
        await page.evaluate(()=>window.scrollTo(0,0));
        await page.screenshot({path:path.join(out,'raw-dock-o-'+width+'.png')});
      }
      if(gains[2]>1){
        await page.getByRole('button',{name:'+'+gains[2]+' 格'}).click();
        assert.ok((await page.innerText('#why')).includes('第 3 次重返后，探索新增 '+gains[2]+' 格'));
      }
      await page.getByRole('button',{name:'重返 '+n}).click();
      assert.match(await page.innerText('#why'),/探索新增 0 格/);
      if(['dock-f','dock-i','dock-extended'].includes(id))assert.match(await page.innerText('#why'),/立即返航，未进入探索/);
      else if(!budget)await page.getByRole('button',{name:'末次返航'}).click();
      assert.equal(await page.innerText('#phase'),budget?'探索新区域':'为返程留电');
      if(id==='dock-f'||id==='dock-i'){
        await page.getByRole('button',{name:'转向复核'}).click();
        assert.equal(await page.innerText('#seq'),'#03036');
        assert.equal(await page.innerText('#linear'),'线速 0.000 m/s');
        assert.equal(await page.innerText('#angular'),id==='dock-i'?'右转 -0.450 rad/s':'左转 0.450 rad/s');
        assert.match(await page.innerText('#why'),id==='dock-i'?/继续转向/:/切换转向/);
      }
      await page.locator('#seek').evaluate(e=>{e.value=58;e.dispatchEvent(new Event('input'))});
      assert.equal(await page.innerText('#linear'),'线速 '+vx+' m/s');
      assert.match(await page.innerText('#angular'),/左转/);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      if(id==='dock-e'||id==='dock-f'){
        await page.getByRole('button',{name:'决策阻断'}).click();
        await blockedShot(id);
      }
      if(id===preferred){
        await page.evaluate(()=>window.scrollTo(0,0));
        await page.screenshot({path:path.join(out,'raw-command-'+width+'.png')});
        await page.getByRole('button',{name:budget?'预算截止':'决策阻断'}).click();
        await blockedShot('blocked');
      }
    }else{
      assert.equal(await page.textContent('#linear'),'');
      assert.equal(await page.textContent('#angular'),'');
    }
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
      assert.match(await page.innerText('#recap'),/3 次充电，3 次重返，2 次有效续扫.*924、1、0 格.*仅 \+1 格/);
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
    await page.route('**/path-j-2.bin',r=>r.fulfill({body:'altered second chunk'}));
    await page.selectOption('#run','path-j');
    await page.getByText(/无法核对/).waitFor({timeout:3000});
    for(const k of ['#replay','#data','#part2'])assert.equal(await page.isVisible(k),false);
    await page.route('**/path-e.bin',r=>r.fulfill({body:'corrupt'}));
    await page.selectOption('#run','path-e');
    await page.getByText(/无法核对/).waitFor({timeout:3000});
    assert.equal(await page.isVisible('#replay'),false);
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
    if(!live)await splitChecks(browser,server);
    for(const w of [1440,390,320])await rawReplay(browser,server.url,w);
    if(args.includes('--raw'))return;
    for(const w of (args.includes('--quick')?[1440,390]:[1440,390,320,820]))await smoke(browser,server.url,w);
    if(!live&&!args.includes('--quick'))for(const mode of ['no-webgl','corrupt','missing']){
      const page=await browser.newPage({viewport:{width:390,height:810},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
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
