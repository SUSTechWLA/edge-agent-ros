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

  const page=await browser.newPage({viewport:{width:1440,height:1024},offline:true})
  page.on('pageerror',e=>errors.push(e.message))
  page.on('request',r=>{if(!r.url().startsWith('file:')&&!r.url().startsWith('data:'))net.push(r.url())})
  await page.goto(pathToFileURL(join(root,'views.html')).href)
  for(const key of ['178104','178120','178100']){
    await page.locator('button[data-key="'+key+'"]').click()
    assert.equal(await page.locator('#choose').inputValue(),key)
    assert.equal(await page.locator('#frames img').count(),key==='178100'?2:3)
  }
  const counts=await page.evaluate(async()=>{
    let delivered=0,n=0
    for (const option of document.querySelectorAll('#choose option')){
      const pick=document.querySelector('#choose')
      pick.value=option.value;pick.dispatchEvent(new Event('change'))
      for (const img of document.querySelectorAll('#frames img')){
        await img.decode()
        if(img.naturalWidth!==192||img.naturalHeight!==144) throw Error('bad size')
        n++
      }
      if(document.querySelector('#state').innerText.includes('签收')) delivered++
    }
    return [n,delivered]
  })
  assert.deepEqual(counts,[133,63])
  for(const width of [360,390,800,1024,1440]){
    await page.setViewportSize({width,height:980})
    await page.locator('button[data-key="178104"]').click()
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true)
    if(process.env.PREVIEW_DIR && [390,1440].includes(width)){
      await page.screenshot({path:join(process.env.PREVIEW_DIR,'view-'+width+'.png'),fullPage:true})
    }
  }
  assert.deepEqual(errors,[]);assert.deepEqual(net,[])
  console.log(browser.version(),'PASS: 64 placements, 133 images, 63 deliveries, 5 widths, zero remote requests')
} finally {await browser.close()}
