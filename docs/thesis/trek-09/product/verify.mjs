// Optional UI regression, isolated headless Chromium. No connection to existing tabs.
import {createRequire} from 'node:module'
import {join,dirname} from 'node:path'
import {homedir} from 'node:os'
import {fileURLToPath,pathToFileURL} from 'node:url'
import {existsSync} from 'node:fs'
import assert from 'node:assert/strict'
const require=createRequire(import.meta.url),root=dirname(fileURLToPath(import.meta.url))
const bundled=join(homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const {chromium}=require(process.env.PLAYWRIGHT_PATH||(existsSync(bundled)?bundled:'playwright'))
const edge='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||(existsSync(edge)?edge:undefined),args:['--disable-background-networking']})
const errors=[],net=[]
try{
  const page=await browser.newPage({viewport:{width:1440,height:960},offline:true})
  page.on('pageerror',e=>errors.push(e.message))
  page.on('request',r=>{if(!r.url().startsWith('file:'))net.push(r.url())})
  await page.goto(pathToFileURL(join(root,'index.html')).href)
  const seq=()=>page.locator('#number').inputValue()
  const click=selector=>page.locator(selector).click({timeout:4000})
  assert.equal(await seq(),'393')
  for(const w of [1440,1280,1024,840,768,414,390,320]){
    await page.setViewportSize({width:w,height:960})
    const layout=await page.evaluate(()=>({w:document.documentElement.scrollWidth,n:document.querySelectorAll('#graph text').length,buttons:[...document.querySelectorAll('button')].filter(n=>n.scrollWidth>n.clientWidth+2).map(n=>n.innerText)}))
    console.log(w,layout)
    if(process.argv.includes('--preview')&&[1440,390].includes(w))await page.screenshot({path:join(root,'preview-'+w+'.png'),fullPage:true})
    assert.equal(layout.w,w)
    assert(layout.n>0)
    assert.deepEqual(layout.buttons,[])
  }
  await page.setViewportSize({width:1366,height:860})
  for(const n of [1,10,45,85,168,228,382,520]){
    await click('#moments [data-jump="'+n+'"]')
    assert.equal(await seq(),String(n))
  }
  await click('#moments [data-jump="10"]')
  await click('#chain [data-jump="11"]')
  assert.match(await page.innerText('#headline'),/live\/5/)
  assert.match(await page.innerText('#energy'),/790/)
  await click('#paired');assert.equal(await seq(),'10')
  await click('#paired');assert.equal(await seq(),'11')
  await click('#next');assert.equal(await seq(),'12')
  await click('#prev');assert.equal(await seq(),'11')
  await click('#play');await page.waitForFunction(()=>document.querySelector('#number').value>11)
  await click('#play')
  await page.locator('#act').fill('116')
  await page.locator('#act').press('Enter')
  assert.equal(await seq(),'235')
  await click('#raw');assert.match(await page.innerText('#json'),/live\/116/);await click('#close')
  await click('#about');assert.match(await page.innerText('#dlgBody'),/events.json/);await click('#close')
  for(const [filter,count] of [['current',58],['alert',17],['history',8]]){
    await click('[data-filter="'+filter+'"]')
    assert.equal(await page.locator('#tiles button').count(),count)
  }
  await click('[data-id="a28"]');await click('#detail [data-jump="390"]')
  assert.equal(await seq(),'390')
  await click('[data-filter="current"]')
  await page.selectOption('#object','swap')
  await click('#detail [data-jump="393"]')
  assert.equal(await seq(),'393')
  const invalid=await page.evaluate(()=>{
    const bad=[]
    for(let i=1;i<=520;i++){
      const slide=document.querySelector('#slider')
      slide.value=String(i);slide.dispatchEvent(new Event('input'))
      const e=records[i]
      if(e.changes.length!==e.s.pending_sites||!document.querySelector('#headline').textContent||
        document.querySelector('#number').value!=i||
        parseInt(document.querySelector('#energy').textContent)!==e.energy||
        document.querySelector('.console').textContent.includes('undefined'))bad.push(i)
    }
    return bad
  })
  assert.deepEqual(invalid,[])
  assert.deepEqual(errors,[]);assert.deepEqual(net,[])
  console.log(browser.version(),'PASS: all events, 8 milestones, 3 lists, 8 widths, zero remote requests')
}finally{await browser.close()}
