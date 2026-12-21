// SDD-141. Run from the repository root with Playwright. Pass --live after deployment.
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
  const page = await browser.newPage({viewport:{width,height},reducedMotion:fallback?'reduce':'no-preference',locale:'zh-CN',timezoneId:'Asia/Shanghai'});
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  page.on('response',res=>{if(res.status()>=400)errors.push(res.url()+res.status())});
  await page.route('**/*',route=>{
    const url=route.request().url();
    if(!url.startsWith(base)){errors.push(url);return route.abort()}
    if(live)return route.continue();
    const name=new URL(url).pathname.slice(new URL(base).pathname.length)||'index.html';
    // Match Pages byte serving so the browser can seek before it has buffered the full clip.
    if (name.endsWith('.mp4')) {
      const file=fs.readFileSync(path.resolve('docs/site',name));
      const range=/^bytes=(\d+)-(\d*)$/.exec(route.request().headers().range);
      if (range) {
        const start=Number(range[1]), end=range[2] ? Number(range[2]) : file.length-1;
        return route.fulfill({status:206,contentType:'video/mp4',headers:{
          'Accept-Ranges':'bytes','Content-Range':'bytes '+start+'-'+end+'/'+file.length,
        },body:file.subarray(start,end+1)});
      }
    }
    return route.fulfill({path:path.resolve('docs/site',name)});
  });
  await page.addInitScript(disabled=>{
    Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true});
    if(disabled)window.WebGL2RenderingContext=undefined;
  },fallback);
  await page.goto(base,{waitUntil:'networkidle'});
  assert.deepEqual(errors,[]);
  // These deep links must work without the model renderer or JS navigation.
  const linksIn=selector=>page.locator(selector+' a').evaluateAll(links=>links.map(a=>a.getAttribute('href')));
  assert.deepEqual(await linksIn('#top .intro .actions'),['#showcase','#showcase','explore/index.html']);
  assert.deepEqual(await linksIn('#top .flow'),['#showcase','#showcase','#showcase']);
  assert.deepEqual(await linksIn('#mission-questions'),['missions/index.html?at=blocked','missions/index.html?at=restart','#learning']);
  for(const target of ['survey/raw.html','atlas/index.html']) assert.ok(await page.locator('a[href="'+target+'"]').count());
  assert.deepEqual(await linksIn('#sensor .flow'),
    ['dock-e','dock-f','dock-i'].map(id=>'survey/raw.html?run='+id));
  assert.match(await page.innerText('#sensor'),/5 Wh.*未通过/);
  assert.deepEqual(await linksIn('#mission .flow'),
    ['start','indoor','dock','charge','resume','finish'].map(id=>'survey/index.html?at='+id));
  // SDD-117 AC-1a. A distant arrow looks like a separate paging control.
  const entries=await page.locator('#sensor .flow a, #mission .flow a').evaluateAll(links=>links.map(link=>{
    const icon=link.querySelector('svg');
    const title=document.createRange();
    title.setStartAfter(link.querySelector('b'));
    title.setEndBefore(icon);
    const box=link.getBoundingClientRect(),text=title.getBoundingClientRect(),arrow=icon.getBoundingClientRect();
    return {label:link.innerText,visible:box.left>=0 && box.right<=innerWidth && text.width>0 &&
      text.left>=box.left && text.right<=box.right && arrow.right<=box.right,
      gap:arrow.width ? arrow.left-text.right : null};
  }));
  for(const {label,visible,gap} of entries){
    assert.ok(visible,width+'px clipped entry '+label);
    if(gap!==null)assert.ok(gap>=0 && gap<=20,width+'px '+label+' arrow gap '+gap);
  }
  const hero=await page.innerText('#top');
  assert.match(hero,/远行\s*Trek/);
  assert.match(hero,/仿真中.*临时改口.*走廊封闭.*电量不足/);
  assert.match(await page.innerText('#mission'),/仿真中.*XLeRobot.*空图.*局部感知.*起点/);
  assert.match(await page.innerText('#mission-questions'),/学会|学习|技能/);
  assert.match(await page.innerText('#atlas'),/LAS.*重建.*仿真补建/);
  assert.match(await page.innerText('#mission'),/207\.65\s*km/);
  if(width<=480 || width===1024){
    const [main,floors,atlas]=await page.locator('#top .intro .actions a').evaluateAll(links=>
      links.map(a=>a.getBoundingClientRect().toJSON()));
    assert.ok(main.bottom < floors.top && floors.top===atlas.top);
    assert.ok(main.left===floors.left && main.right===atlas.right && Math.abs(floors.width-atlas.width)<1);
  }
  if(fallback){
    assert.equal(await page.isVisible('.toolbar'),false);
    assert(await page.isVisible('#model img'));
    assert.match(await page.innerText('.model-tag'),/MID-360.*RGB-D/);
    assert(await page.isVisible('.model-tag a'));
    assert.equal(await page.locator('#model img').evaluate(img=>img.naturalWidth),1152);
    assert(await page.isHidden('.lidar-tag'));
  }else{
    await page.waitForSelector('#model.loaded');
    await page.waitForSelector('.lidar-tag:visible');
  }
  const file=out+'/'+(live?'live-':'test-')+'home-'+width;
  await page.screenshot({path:file+'.png'});
  if(width===1440)await page.screenshot({path:file+'-full.png',fullPage:true});
  if(!fallback){
    // AC-1b. The tracked label starts over the mast, survives exploded view and
    // is replaced by a simulation caption when the camera focuses on the sensor.
    const checkTag=async()=>{
      await page.waitForSelector('.lidar-tag:visible');
      const {x,y,right}=await page.locator('.lidar-tag').evaluate(tag=>{
        const css=tag.style;
        return {x:parseFloat(css.getPropertyValue('--lx')),y:parseFloat(css.getPropertyValue('--ly')),
          right:tag.getBoundingClientRect().right};
      });
      assert.ok(x>35&&x<65&&y>4&&y<21&&right<=width,JSON.stringify({width,x,y,right}));
    };
    await checkTag();
    assert.match(await page.innerText('.lidar-tag'),/MID-360 \+ RGB/);
    assert(await page.isHidden('#grasp'));
    assert.equal(await page.innerText('#lidar'),'共架特写');
    await page.focus('#lidar');
    await page.keyboard.press('Enter');
    assert.equal(await page.getAttribute('#lidar','aria-pressed'),'true');
    assert.equal(await page.getAttribute('#orbit','aria-pressed'),'false');
    assert.match(await page.innerText('.model-tag'),/MID-360.*RGB.*云台 RGB-D/);
    assert.match(await page.getAttribute('.model-tag a','href'),/xlerobot-sensor-rig\.md$/);
    assert.ok(await page.locator('.model-tag a').evaluate(a=>{
      const b=a.getBoundingClientRect();
      return b.right<=innerWidth && b.left>=0 && a.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
    }));
    await page.waitForFunction(()=>document.querySelector('.lidar-tag').hidden);
    await page.waitForTimeout(650);
    await page.locator('.studio').screenshot({path:file+'-lidar.png',style:'header{visibility:hidden!important}'});
    await page.focus('#grasp');
    await page.keyboard.press('Enter');
    assert.equal(await page.getAttribute('#grasp','aria-pressed'),'true');
    await page.waitForTimeout(650);
    await page.locator('.studio').screenshot({path:file+'-grasp.png',style:'header{visibility:hidden!important}'});
    await page.click('#lidar');
    assert(await page.isHidden('#grasp'));
    assert.equal(await page.getAttribute('#grasp','aria-pressed'),'false');
    await checkTag();
    await page.click('#lidar');
    await page.click('#explode');await page.click('#mesh');
    assert.equal(await page.getAttribute('#lidar','aria-pressed'),'false');
    await checkTag();
    assert.equal(await page.getAttribute('#mesh','aria-pressed'),'true');
    await page.click('#lidar');
    assert.equal(await page.getAttribute('#explode','aria-pressed'),'false');
    await page.click('#reset');
    assert.equal(await page.getAttribute('#lidar','aria-pressed'),'false');
    await checkTag();
    assert.equal(await page.getAttribute('#mesh','aria-pressed'),'false');
    assert.equal(await page.getAttribute('#explode','aria-pressed'),'false');
    await page.focus('#model canvas');await page.keyboard.press('ArrowLeft');
    assert.equal(await page.getAttribute('#orbit','aria-pressed'),'false');
  }
  const noOverflow=async()=>assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
  // SDD-179. Check the rendered title and the anchor itself after each language change.
  const research = page.locator('#research');
  const paper = research.locator('.actions a').first();
  for (const [step,english] of [false,true,false].entries()) {
    const slug = english ? 'Paper-English' : 'Paper';
    assert.equal(await paper.getAttribute('href'),'https://github.com/SUSTechWLA/edge-agent-ros/wiki/'+slug);
    assert.equal(await research.locator('.paper-title').isVisible(),!english);
    const label = (await research.innerText()).replace(/\s+/g,' ');
    assert.equal(label.split('Language-Driven Embodied Autonomy for Long-Horizon Complex Tasks in Open-World Environments').length,2);
    assert.ok(await research.evaluate(el=>el.scrollWidth<=el.clientWidth));
    const missions = page.locator('#adaptive');
    assert.ok(await missions.evaluate(el=>el.scrollWidth<=el.clientWidth));
    assert.ok(await missions.locator('table').evaluate(el=>el.scrollWidth<=el.parentElement.clientWidth));
    assert.deepEqual(await missions.locator('dd').allTextContents(), english
      ? ['Labels delivered', 'Marker delivered'] : ['送达标签纸', '送达记号笔']);
    assert.match(await missions.locator('.adaptive-limit').innerText(),/8\/10.*5\/10/);
    await noOverflow();
    if (step < 2) await page.click('[data-lang-toggle]');
  }
  // SDD-157. Verify decoded frames and timestamps as well as the text beside them.
  const movie = page.locator('#study-video');
  const waitForPlayback = () => page.waitForFunction(() => {
    const v = document.querySelector('#study-video');
    if (v.error) throw new Error(v.error.message);
    return v.currentTime > 0 && !v.paused && v.readyState >= 2;
  });
  await page.click('[data-start-replay]');
  await waitForPlayback();
  await page.click('#study-play');
  assert.ok(await movie.evaluate(v => v.paused));
  for (const [key,building,metres,event,value,spot] of [
    ['atrium','E2','19.7','revise','0.6',/换成车间/],
    ['detour','Hall','40.9','detour','11.8',/13\.2/],
    ['recharge','W2','30.1','charge','5.4',/31%/],
  ]) {
    await page.click('[data-case="'+key+'"]');
    assert.equal(await page.getAttribute('[data-scene][aria-pressed=true]','data-scene'),key);
    assert.equal(await page.innerText('#study-total'),building+' / '+metres+' m');
    assert.match(await page.innerText('#study-meta'),/仿真回放/);
    if (fallback) {
      assert.ok(await movie.evaluate(v=>v.paused));
      await page.click('#study-play');
    }
    await waitForPlayback();
    assert.ok(await movie.evaluate((v,k)=>v.currentSrc.endsWith('/'+k+'.mp4') && v.videoWidth>=1152,key));
    const jump = async kind => {
      await page.click('[data-event="'+kind+'"]');
      await page.waitForFunction(() => {
        const v = document.querySelector('#study-video');
        return v.readyState >= 2 && !v.seeking && v.paused;
      });
      assert.equal(await page.getAttribute('#study-events [aria-current]','data-event'),kind);
      const position = await movie.evaluate((v,k) => {
        const {steps,fps}=window.TREK_MEDIA[k];
        return (steps[Math.floor(v.currentTime*fps+1e-5)]/10).toFixed(1)+' m';
      }, key);
      assert.equal(await page.innerText('#study-distance'),position);
    };
    await jump(event);
    assert.match(await page.innerText('#study-heading'),spot);
    assert.equal(await page.innerText('#study-distance'),value+' m');
    if (width===1440 && key==='atrium' && await page.isVisible('#study-full')) {
      await page.click('#study-full');
      await page.waitForSelector('#study-player:fullscreen #study-subtitles:visible');
      assert.match(await page.innerText('#study-subtitles'),/换成车间/);
      await page.click('#study-full');
      await page.waitForFunction(()=>!document.fullscreenElement);
    }
    if (width===1440 || width===390) {
      await page.locator('#showcase').screenshot({path:file+'-'+key+'.png',animations:'disabled',style:'header,.skip{visibility:hidden!important}'});
    }
    await jump('workshop');
    const time = await movie.evaluate(v=>v.currentTime);
    await page.click('[data-lang-toggle]');
    assert.match(await page.innerText('#study-detail'),/workshop.*review/i);
    assert.equal(await movie.evaluate(v=>v.currentTime),time);
    assert.equal(await page.getAttribute('#study-events [aria-current]','data-event'),'workshop');
    await noOverflow();
    await jump('lab');
    assert.equal(await page.innerText('#study-distance'),metres+' m');
    await page.click('[data-lang-toggle]');
    assert.match(await page.innerText('#study-detail'),/车间.*实验室.*复核/);
    await page.locator('#study-seek').press('Home');
    await page.waitForFunction(()=>document.querySelector('#study-video').currentTime===0);
    assert.equal(await page.innerText('#study-distance'),'0.0 m');
    await noOverflow();
  }
  await page.locator('[data-scene=recharge]').press('ArrowRight');
  assert.equal(await page.getAttribute('[data-scene][aria-pressed=true]','data-scene'),'atrium');
  await page.click('[data-event=query]');
  assert.match(await page.innerText('#study-detail'),/仓库、实验室/);
  await page.click('[data-event=retry]');
  assert.match(await page.innerText('#study-detail'),/只改了一次/);
  await page.locator('#showcase').screenshot({path:file+'-trek.png',animations:'disabled',style:'header,.skip{visibility:hidden!important}'});
  await page.evaluate(()=>window.scrollTo({top:0,behavior:'instant'}));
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
  await page.locator('#mission').scrollIntoViewIfNeeded();
  await page.locator('#still').evaluate(el=>el.scrollIntoView({behavior:'instant',block:'center'}));
  // Wait for the observer instead of racing its autoplay with a second toggle.
  if(fallback) {
    assert.equal(await page.getAttribute('#still','src'),null);
    await page.click('#clip');
  }
  await page.waitForFunction(()=>{
    const v=document.querySelector('#still');
    if(v.error)throw new Error(v.error.message);
    return v.currentTime>0 && !v.paused;
  });
  await page.click('#clip');
  await page.waitForFunction(()=>document.querySelector('#still').paused);
  await noOverflow();
  await sectionShot('#mission','-mission');
  // SDD-117 AC-4/5. Bring each control clear of the fixed header on narrow screens.
  const map=page.locator('#system #arch-map');
  const nodes=map.locator('button[data-node]');
  const paths=page.locator('#system button[data-path]');
  const edges=map.locator('svg.arch-wires path[data-edge]');
  const heading=page.locator('#system #function');
  assert.equal(await nodes.count(),12);
  assert.deepEqual(await paths.evaluateAll(buttons=>buttons.map(b=>b.dataset.path)),
    ['all','run','learn','code','reject']);
  const choose=async button=>{
    await button.evaluate(el=>el.scrollIntoView({behavior:'instant',block:'center'}));
    await button.click();
    assert.equal(await button.getAttribute('aria-pressed'),'true',width+'px '+await button.innerText());
    assert.equal(await page.locator('#system button[aria-pressed="true"]').count(),1);
    const title=(await heading.innerText()).trim();
    assert.ok(title);
    await noOverflow();
    return title;
  };
  const nodeTitles=new Set();
  for(const button of await nodes.all())nodeTitles.add(await choose(button));
  assert.equal(nodeTitles.size,12);
  assert.ok(await edges.evaluateAll(lines=>lines.filter(line=>line.getTotalLength()>0).length)>=12);
  const connections=await edges.evaluateAll(lines=>lines.map(p=>p.dataset.edge));
  assert.deepEqual(connections.filter(id=>id.startsWith('coding-')),['coding-candidate']);
  for(const edge of ['proof-harness','skill-candidate','candidate-gate','gate-publish','gate-registry','registry-harness']){
    assert(connections.includes(edge),'missing architecture edge '+edge);
  }
  const pathTitles=new Set(),highlights=new Set();
  for(const button of await paths.all()){
    pathTitles.add(await choose(button));
    const key=await button.getAttribute('data-path');
    const lit=await edges.evaluateAll(lines=>lines.filter(line=>line.classList.contains('is-lit'))
      .map(line=>line.dataset.edge).sort());
    assert.ok(lit.length>0,key);
    assert.equal(lit.length===await edges.count(),key==='all',key);
    if(key!=='all')assert(lit.includes({run:'harness-control',learn:'skill-candidate',code:'gap-coding',reject:'gate-registry'}[key]));
    if(key==='code')assert(!lit.includes('harness-control'));
    highlights.add(lit.join(','));
  }
  assert.equal(pathTitles.size,5);
  assert.equal(highlights.size,5);
  await paths.first().press('Enter');
  assert.equal(await paths.first().getAttribute('aria-pressed'),'true');
  await sectionShot('#system','-system');
  await noOverflow();
  if(width===1440){
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.setViewportSize({width:320,height:820});
    await page.goto(base+'index.html?view=rig',{waitUntil:'networkidle'});
    await page.waitForSelector('#model.loaded.detail');
    assert.equal(await page.getAttribute('#orbit','aria-pressed'),'false');
    for(const button of await page.locator('.toolbar button').all()){
      const rect=await button.boundingBox();
      assert.ok(rect&&rect.x>=0&&rect.x+rect.width<=320,'rig control outside 320 px viewport');
    }
    const canvas=page.locator('#model canvas');
    // Exclude the overlapping control bar, including pointer hover and focus paint.
    async function render(){
      const {x,y,width,height}=await canvas.boundingBox();
      const part=(top,h)=>page.screenshot({clip:{x,y:y+height*top,width,height:height*h}});
      return {rig:await part(.14,.38),head:await part(.57,.32)};
    }
    const before=await render();
    await page.click('#grasp');
    const down=await render();
    assert.ok(down.rig.equals(before.rig),'tracking sensors must remain stationary');
    assert.ok(!down.head.equals(before.head),'gimbal command must visibly move the rendered camera');
    await page.click('#grasp');
    assert.ok((await render()).head.equals(before.head),'return to initial pose');
    await page.setViewportSize({width:791,height:930});
    const map=await page.locator('.intro .actions a').last().boundingBox();
    const tools=await page.locator('.toolbar').boundingBox();
    assert.ok(tools.x>=map.x+map.width,'rig controls overlap the map link');
    await page.click('#reset');
    assert(await page.isHidden('#grasp'));
    await noOverflow();
  }
  if (!live && width===320) {
    await page.route('**/buildings/detour.mp4',route=>route.abort());
    await page.click('[data-scene=detour]');
    // Metadata may already have failed and disabled play before this click.
    await page.locator('#study-play').evaluate(button=>button.click());
    await page.waitForSelector('#study-error:visible');
    assert.ok(await page.isDisabled('#study-play'));
    await page.click('[data-event=closure]');
    assert.match(await page.innerText('#study-detail'),/封闭路段/);
    await page.click('[data-scene=recharge]');
    assert.ok(await page.isHidden('#study-error'));
    await page.click('#study-play');
    await waitForPlayback();
  }
  assert.deepEqual(errors,[]);
  console.log(width,fallback?'fallback':'3D','Building replays, Harness entry, mission preview and architecture verified');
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
