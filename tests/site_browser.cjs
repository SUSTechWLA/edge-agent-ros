const fs=require('node:fs'), path=require('node:path'),{chromium}=require('playwright'), assert=require('node:assert/strict');
// Run from the repository root with Playwright. Pass --live to check the deployed site.
fs.mkdirSync('.ci-results/showcase',{recursive:true});
const online=process.argv.includes('--live'), base='https://sustechwla.github.io/edge-agent-ros/';
(async()=>{
const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true,args:['--enable-unsafe-swiftshader','--use-angle=swiftshader',...(online&&process.env.PAGES_PROXY?['--proxy-server='+process.env.PAGES_PROXY]:[])]});
try{
 for(let [width,height,disabled] of [[1440,900,false],[390,844,false],[320,690,true],[1024,740,true]]){
 const page=await browser.newPage({viewport:{width,height},reducedMotion:disabled?'reduce':'no-preference'});
 const errors=[],requests=[];
 page.on('pageerror',err=>errors.push(err.message));
 page.on('response',res=>{if(res.status()>=400)errors.push(res.url()+res.status())});
 await page.route('**/*',route=>{
    const url=route.request().url();requests.push(url);
    if(!url.startsWith(base)){errors.push(url);return route.abort()}
    if(online)return route.continue();
    let file=new URL(url).pathname.slice('/edge-agent-ros/'.length)||'index.html';
    return route.fulfill({path:path.resolve('docs/site',file)});
 });
 await page.addInitScript(()=>Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true}));
 if(disabled)await page.addInitScript(()=>{window.WebGL2RenderingContext=undefined;const fn=HTMLCanvasElement.prototype.getContext;HTMLCanvasElement.prototype.getContext=function(kind,...a){return kind==='webgl2'?null:fn.call(this,kind,...a)}});
 await page.goto(base+(disabled?'?window=999':'?window=18'),{waitUntil:'networkidle',timeout:30000});
 assert.equal(await page.inputValue('#scrub'),disabled?'4':'18');
 if(!disabled)await page.waitForSelector('#model.loaded',{timeout:6500});
 else assert.equal(await page.isVisible('.toolbar'),false);
 const file='.ci-results/showcase/'+(online?'live-':'test-')+width;
 await page.screenshot({path:file+'.png'});
 if(width===1440)await page.screenshot({path:file+'-full.png',fullPage:true});
 if(!disabled){
 await page.click('#explode'); await page.click('#mesh');
 assert.equal(await page.getAttribute('#mesh','aria-pressed'),'true');
 await page.click('#reset');assert.equal(await page.getAttribute('#mesh','aria-pressed'),'false')
 }
 const overflow=await page.evaluate(()=>document.body.scrollWidth>innerWidth);
 assert.equal(overflow,false);
 const result=await page.evaluate(()=>{
   const sel=s=>document.querySelector(s);
   const slider=sel('#scrub');
   let fail=0;
   for(let i=1;i<=216;i++){
    slider.value=i;slider.dispatchEvent(new Event('input'));
    if(!sel('#jump').href.endsWith('#window-'+i))fail++;
   }
   const gains=[17,43,89].map(n=>{sel('[data-seed="'+n+'"]').click();return sel('.bars div:last-child b').textContent});
   const stack=[0,1,2,3].map(n=>{sel('[data-layer="'+n+'"]').click();return sel('#function').textContent});
   return {fail,gains,stack}
 });
 assert.equal(result.fail,0);assert.deepEqual(result.gains,['49/72','69/72','46/72']);assert.equal(new Set(result.stack).size,4);
 if(width<790){await page.click('.menu');await page.click('a[href="#mission"]');assert.equal(await page.getAttribute('.menu','aria-expanded'),'false')}
 await page.click('[data-window="4"]');
 for(const [filter,count] of [['failed',4],['recovered',18],['charge',37],['pause',8],['all',216]]){
    await page.selectOption('#filter',filter);
    assert.equal((await page.innerText('#position')).split(' / ')[1],String(count));
    const pos=await page.inputValue('#scrub');
    const dir=await page.isDisabled('#next')?'#prev':'#next';
    await page.click(dir);
    assert.notEqual(await page.inputValue('#scrub'),pos);
 }
 await page.selectOption('#filter','pause');
 await page.click('[data-window="18"]');
 assert.equal(await page.inputValue('#filter'),'all');
 await page.click('#share');
 assert.equal(await page.inputValue('#address'),base+'?window=18#mission');
 assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
 await page.locator('.tape').screenshot({path:file+'-mission.png'});
 await page.locator('#scrub').focus();
 await page.keyboard.press('ArrowRight');
 assert.equal(await page.inputValue('#scrub'),'19');
 await page.click('[data-window="18"]');
 await page.click('#jump');
 await page.waitForURL('**/player/index.html#window-18');
 await page.waitForLoadState('networkidle');
 if(width===1440)await page.screenshot({path:file+'-player.png'});
 assert.equal(await page.evaluate(()=>document.body.scrollWidth>innerWidth),false);
 assert.deepEqual(errors,[]);
 console.log(width,disabled?'fallback':'3D',result.fail,requests.length);
 await page.close();
 }
}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
