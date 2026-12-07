// Exercise the shipped browser UI against an isolated live simulation.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';
import { checkReview } from './review_browser.mjs';
import { checkSessions } from './session_browser.mjs';
import { checkMap3D } from './map3d_browser.mjs';
import { checkCampusTexture, checkCampusFallback } from './campus_texture_browser.mjs';
import { checkCampusRoute } from './campus_route_browser.mjs';
import { checkCampusReview } from './campus_review_browser.mjs';
import { checkCampusSensors } from './campus_sensor_browser.mjs';
import { checkRgbd } from './rgbd_browser.mjs';

const [url, output, screenshotOption] = process.argv.slice(2);
if (screenshotOption && !['--screenshots','--monitor','--monitor-desktop','--map3d','--rgbd','--sensor-views','--campus','--campus-texture','--campus-route','--campus-fallback','--campus-review','--campus-sensors'].includes(screenshotOption)) throw new Error('Unknown browser test option');
const desktopMonitor = screenshotOption === '--monitor-desktop';
const campusReview=screenshotOption==='--campus-review';
const campusFallback = screenshotOption === '--campus-fallback';
const campusRoute = screenshotOption === '--campus-route';
const campusTexture = screenshotOption === '--campus-texture' || campusRoute;
const campusOnly = screenshotOption === '--campus';
const mapOnly = screenshotOption === '--map3d';
const rgbdOnly = screenshotOption === '--rgbd';
const sensorViews = screenshotOption === '--sensor-views';
const binary = [process.env.CHROME_PATH, '/usr/bin/google-chrome', '/usr/bin/chromium',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe')]
  .find(file => file && existsSync(file));
if (!binary) throw new Error('Set CHROME_PATH to an installed Chrome or Edge browser.');
if (!mapOnly && !rgbdOnly && !campusOnly && !campusTexture && !campusFallback && !campusReview) {
  const state = await (await fetch(new URL('/api/state', url))).json();
  if (state.environment !== 'simulation') throw new Error('A simulation endpoint is required.');
}
const profile = mkdtempSync(join(tmpdir(), 'edge-browser-test-'));
const renderFlags = campusTexture || campusFallback ? ['--use-angle=swiftshader','--enable-unsafe-swiftshader'] : ['--disable-gpu'];
const browser = spawn(binary, ['--headless=new',...renderFlags,'--no-first-run','--disable-extensions',
  '--no-sandbox','--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],
  {stdio:['ignore','ignore','pipe'],windowsHide:true});
let diagnostics = '';
browser.stderr.on('data', chunk => { diagnostics = (diagnostics + chunk).slice(-3000); });
const exited = once(browser,'exit');
const pending = new Map();
let id = 0, session, socket;
const errors = [], viewports = [], writeRequests = [];
let liveFrameRequests = 0;
async function connectBrowser() {
  const portFile = join(profile,'DevToolsActivePort');
  const deadline = Date.now()+20000;
  while (Date.now()<deadline && browser.exitCode === null && !browser.signalCode) {
    if (existsSync(portFile)) {
      const [port,path] = readFileSync(portFile,'utf8').trim().split(/\r?\n/);
      if (/^\d+$/.test(port) && path?.startsWith('/devtools/browser/')) {
        const connection = new WebSocket('ws://127.0.0.1:'+port+path);
        await once(connection,'open',{signal:AbortSignal.timeout(10000)});
        return connection;
      }
    }
    await delay(100);
  }
  throw new Error('Browser did not start: '+diagnostics);
}
function send(method, params={}, sessionId=session) {
  return new Promise((resolve,reject) => {
    const current = ++id;
    const timer = setTimeout(() => { pending.delete(current); reject(new Error('timeout: '+method+' '+diagnostics)); }, 10000);
    pending.set(current, packet => {
      clearTimeout(timer);
      if (packet.error) reject(new Error(packet.error.message)); else resolve(packet.result);
    });
    socket.send(JSON.stringify({id:current,method,params,sessionId}));
  });
}
async function evaluate(expression) {
  const r = await send('Runtime.evaluate',{expression,returnByValue:true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || expression);
  return r.result.value;
}
async function waitFor(expression, label=expression, timeoutMs=20000) {
  const deadline = Date.now()+timeoutMs;
  while (Date.now()<deadline) {
    if (await evaluate(expression)) return;
    await delay(150);
  }
  throw new Error('UI condition failed: '+label);
}

async function inspectColoredLidarReturn() {
  const state = await (await fetch(new URL('/api/state',url))).json();
  const cloud = state.cockpit.colored_lidar_cloud;
  if (cloud?.source_id !== 'lidar_camera_rgb' || !cloud.count || !cloud.image_topic) {
    throw new Error('Missing registered lidar/color source on the simulation');
  }
  const colors = Buffer.from(cloud.rgb8_b64,'base64');
  const measured = new Set();
  for (let i=0; i<colors.length; i+=3) measured.add(colors.readUIntBE(i,3));
  // Pick a painted pixel from the source palette. No dependence on the camera preset or projection math.
  const positions = await evaluate(`(() => {
    const canvas = document.querySelector('#map3d-canvas'), r = canvas.getBoundingClientRect();
    const data = canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
    const palette = new Set(${JSON.stringify([...measured])});
    const bins = new Map();
    for (let y=0; y<canvas.height; y+=2) for (let x=0; x<canvas.width; x+=2) {
      const i = 4*(y*canvas.width+x), red=data[i], green=data[i+1], blue=data[i+2];
      if (!palette.has((red<<16)|(green<<8)|blue)) continue;
      const key = Math.floor(y/16)*canvas.width+Math.floor(x/16);
      if (!bins.has(key)) bins.set(key,{x:r.left+(x+.5)*r.width/canvas.width, y:r.top+(y+.5)*r.height/canvas.height,
        chroma:Math.max(red,green,blue)-Math.min(red,green,blue)});
    }
    return [...bins.values()].sort((a,b)=>b.chroma-a.chroma)
      .filter(p => document.elementFromPoint(p.x,p.y) === canvas).slice(0,160);
  })()`);
  for (const {x,y} of positions) {
    await send('Input.dispatchMouseEvent',{type:'mouseMoved',x,y});
    const hover = await evaluate("document.querySelector('#map-inspect').textContent");
    if (!/激光|雷达|Mid-360/i.test(hover) || !/RGB|像素|真彩/i.test(hover)) continue;
    await send('Input.dispatchMouseEvent',{type:'mousePressed',button:'left',clickCount:1,x,y});
    await send('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',clickCount:1,x,y});
    const info = await evaluate("document.querySelector('[data-sensor-popover=spatial_probe]')?.innerText || ''");
    if (info) await evaluate("document.querySelector('[data-sensor-popover=spatial_probe] .pop-close').click()");
    if (info.includes(cloud.image_topic) && /RGB/i.test(info) && /像素/.test(info)) {
      return {hover, detail:info, topic:cloud.topic, image_topic:cloud.image_topic, source_frame:cloud.source_frame};
    }
  }
  throw new Error('Could not inspect a visible camera-colored lidar return with its pixel and image source');
}

async function checkMonitorDesktop(width, height) {
  // Start a fresh document so hash navigation, default camera and native scrolling are exercised.
  await send('Page.navigate', {url:'about:blank'});
  await waitFor("location.href === 'about:blank'");
  const entry = new URL('/#monitor', url).href;
  await send('Page.navigate', {url:entry});
  await waitFor("document.querySelector('#nav-live')?.getAttribute('aria-current') === 'page' && document.querySelector('#monitor-cloud-summary')?.dataset.key");
  await waitFor("EdgeCockpit.getSceneStats().lidarRgbCount > 0 && +document.querySelector('#monitor-semantic-count').textContent > 0",
    'Camera-colored lidar points and a registered observation on the desktop simulation', 45000);
  await waitFor("!document.querySelector('#monitor-color-image').hidden && document.querySelector('#monitor-color-image img').naturalWidth > 0",
    'Camera frame paired with the displayed lidar sample');

  const layout = await evaluate(`(() => {
    const rect = element => {
      const box = element.getBoundingClientRect();
      return {x:Math.round(box.x), y:Math.round(box.y), width:Math.round(box.width), height:Math.round(box.height)};
    };
    const boxes = Object.fromEntries(Object.entries({
      navigation:'#nav-live', environment:'#env', pose:'#metric-pos', map:'#map3d-canvas',
      color:'#monitor-cloud-mode', semantics:'#monitor-semantic-markers', instruments:'#monitor-instruments', camera_image:'#monitor-color-image img'
    }).map(([name, selector]) => [name, rect(document.querySelector(selector))]));
    const instruments = [...document.querySelectorAll('#monitor-instruments [data-open-sensor], #monitor-instruments [data-sector-btn]')];
    const visible = b => b.width > 0 && b.height > 0 && b.x >= 0 && b.y >= 0 &&
      b.x + b.width <= document.documentElement.clientWidth + 1 && b.y + b.height <= innerHeight + 1;
    return {boxes, scroll_y:scrollY, document_width:document.documentElement.scrollWidth,
      in_view:Object.entries(boxes).filter(([key]) => key !== 'instruments').every(([,b]) => visible(b)),
      readable_instruments:instruments.filter(el => visible(rect(el))).length,
      camera_state:document.querySelector('[data-open-sensor=d435] .chip-status').textContent,
      camera_source:document.querySelector('#monitor-color-image img').title,
      camera_size:document.querySelector('#monitor-color-image-size').textContent,
      frame:document.querySelector('#map-frame').textContent, cloud_summary:document.querySelector('#monitor-cloud-summary').innerText,
      surface:{width:document.querySelector('#map3d-canvas').width, height:document.querySelector('#map3d-canvas').height}};
  })()`);
  const map = layout.boxes.map;
  if (layout.scroll_y !== 0 || layout.document_width > width || !layout.in_view || layout.readable_instruments !== 10 ||
      layout.boxes.instruments.x < map.x + map.width - 1 || layout.surface.width !== map.width ||
      layout.surface.height !== map.height || !/新鲜|有新帧/.test(layout.camera_state)) {
    throw new Error('Desktop initial viewport ' + width + '×' + height + ': ' + JSON.stringify(layout));
  }
  mkdirSync(dirname(output),{recursive:true});
  const capture = await send('Page.captureScreenshot',{format:'png'});
  writeFileSync(join(dirname(output),'desktop-' + width + 'x' + height + '.png'),Buffer.from(capture.data,'base64'));
  if (width === 1440) {
    await evaluate("{ const c=document.querySelector('#monitor-cloud-mode'); c.value='source'; c.dispatchEvent(new Event('change')); }");
    const source = await send('Page.captureScreenshot',{format:'png'});
    writeFileSync(join(dirname(output),'desktop-source-' + width + 'x' + height + '.png'),Buffer.from(source.data,'base64'));
  }

  // Change modes within a single frame so new laser samples cannot alter the comparison.
  const modes = await evaluate(`(() => ['source','height','rgb'].map(mode => {
    const control = document.querySelector('#monitor-cloud-mode');
    control.value = mode;
    control.dispatchEvent(new Event('change'));
    const scene = EdgeCockpit.getSceneStats();
    return {mode:document.querySelector('#monitor-cloud-summary').dataset.key.split('|')[1],
      points:scene.cloudCount, rgbd:scene.rgbCount-scene.lidarRgbCount, lidar_rgb:scene.lidarRgbCount};
  }))()`);
  if (modes.some((sample,i) => sample.mode !== ['source','height','rgb'][i] ||
      sample.points !== modes[0].points || sample.rgbd !== modes[0].rgbd ||
      sample.lidar_rgb !== modes[0].lidar_rgb || !sample.lidar_rgb)) throw new Error('Point layer modes: ' + JSON.stringify(modes));

  const point = await inspectColoredLidarReturn();
  await evaluate("document.querySelector('#monitor-semantic-evidence summary').click()");
  await waitFor("document.querySelector('#monitor-semantic-evidence').open && /观测候选/.test(document.querySelector('#monitor-semantic-evidence li')?.textContent)");
  const evidence = await evaluate("document.querySelector('#monitor-semantic-evidence li').textContent");
  if (!/证据 [a-f0-9]{64}/.test(evidence)) throw new Error('Missing semantic evidence');
  await evaluate("document.querySelector('#monitor-semantic-evidence summary').click(); document.querySelector('[data-open-sensor=d435]').click()");
  await waitFor("document.querySelector('[data-sensor-popover=d435] .pop-img')?.naturalWidth > 0", 'RGB camera preview');
  const camera = await evaluate(`(() => { const image = document.querySelector('[data-sensor-popover=d435] .pop-img');
    return {width:image.naturalWidth,height:image.naturalHeight,
      age:document.querySelector('[data-sensor-popover=d435] .pop-age').textContent};
  })()`);
  await evaluate("document.querySelector('[data-sensor-popover=d435] .pop-close').click()");
  return {entry, width, height, layout, modes, point, evidence, camera};
}
try {
  socket = await connectBrowser();
  socket.addEventListener('message', event => {
    const packet = JSON.parse(event.data);
    if (pending.has(packet.id)) { pending.get(packet.id)(packet); pending.delete(packet.id); }
    if (packet.method === 'Runtime.exceptionThrown') errors.push(packet.params.exceptionDetails.text);
    if (packet.method === 'Network.requestWillBeSent' && packet.params.request.url.includes('/api/live-sensor-frame')) {
      liveFrameRequests++;
    }
    if (packet.method === 'Network.requestWillBeSent' &&
        !['GET','HEAD','OPTIONS'].includes(packet.params.request.method)) {
      writeRequests.push(packet.params.request.method);
    }
  });
  const target = await send('Target.createTarget',{url:'about:blank'});
  session = (await send('Target.attachToTarget',{targetId:target.targetId,flatten:true})).sessionId;
  await send('Runtime.enable');
  await send('Network.enable');
  if (!campusFallback && !desktopMonitor) await send('Page.navigate',{url});
  if (!desktopMonitor && !mapOnly && !rgbdOnly && !campusOnly && !campusTexture && !campusFallback && !campusReview) {
    await waitFor("document.querySelector('#sessions') && !document.querySelector('#sessions').hidden",
                  'Readable sessions are the default landing page');
  }
  for (const width of desktopMonitor ? [1440,1920] : campusFallback ? [980] : [1440,390]) {
    const height = desktopMonitor ? (width === 1440 ? 900 : 1080) : 860;
    await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
    if (desktopMonitor) {
      viewports.push(await checkMonitorDesktop(width,height));
      continue;
    }
    if (screenshotOption === '--monitor') {
      await evaluate("document.querySelector('#nav-live').click()");
      await waitFor("document.querySelectorAll('#monitor-instruments [data-open-sensor]').length === 6");
      await evaluate("document.querySelector('[data-cam-preset=chase]').click()");
      await waitFor("!document.querySelector('#monitor-cloud-tools').hidden && EdgeCockpit.getSceneStats().cloudCount >= 0");
      for (const mode of ['source', 'height', 'rgb']) {
        await evaluate(`{ const el = document.querySelector('#monitor-cloud-mode'); el.value = ${JSON.stringify(mode)}; el.dispatchEvent(new Event('change')); }`);
        await waitFor(`document.querySelector('#monitor-cloud-summary').dataset.key.split('|')[1] === ${JSON.stringify(mode)}`);
      }
      await evaluate("if (!document.querySelector('#monitor-envelope').checked) document.querySelector('#monitor-envelope').click()");
      await waitFor("!document.querySelector('#monitor-envelope-key').hidden");
      await evaluate("document.querySelector('#monitor').scrollIntoView()");
      const checkBounds = () => evaluate(`(() => {
        const rect = selector => document.querySelector(selector).getBoundingClientRect();
        const plot = rect('#map-stage'), rail = rect('#monitor-instruments');
        return {viewport: innerWidth, content: document.documentElement.scrollWidth,
          instruments_beside_or_below: rail.left >= plot.right - 1 || rail.top >= plot.bottom - 1,
          toolbar_outside_plot: rect('.monitor-toolbar').bottom <= plot.top + 1,
          visible_directions: [...document.querySelectorAll('[data-sector-btn]')].filter(b => b.offsetWidth > 0).length};
      })()`);
      const bounds = await checkBounds();
      if (bounds.content > width + 1 || !bounds.instruments_beside_or_below || !bounds.toolbar_outside_plot || bounds.visible_directions !== 4)
        throw new Error('Monitor layout: ' + JSON.stringify(bounds));
      const shot = async name => {
        const frame = await send('Page.captureScreenshot',{format:'png'});
        writeFileSync(join(dirname(output),name + '-' + width + '.png'), Buffer.from(frame.data,'base64'));
      };
      await shot('monitor');
      if (width < 730) {
        await evaluate("document.querySelector('#monitor-instruments').scrollIntoView({block:'center'})");
        await shot('instruments');
      }
      await evaluate("document.querySelector('[data-cam-preset=\\'2d\\']').click()");
      await waitFor("document.querySelector('#monitor-envelope').disabled && document.querySelector('#map-stage').dataset.viewMode === '2d'");
      await waitFor("document.querySelector('#monitor-cloud-tools').hidden");
      const click = selector => evaluate(`{ const button = document.querySelector(${JSON.stringify(selector)}); button.focus(); button.click(); }`);
      await click('[data-open-sensor=d435]');
      await waitFor("document.activeElement.matches('.pop-close')");
      await send('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
      await send('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
      await waitFor("!document.querySelector('.sensor-popover') && document.activeElement.matches('[data-open-sensor=d435]')");
      if (width < 861) {
        await waitFor("!document.querySelector('#cockpit-open-key2').getClientRects().length");
        await click('[data-open-sensor=d435]');
        await click('[data-open-sensor=front_mid360]');
        await waitFor("document.querySelectorAll('.sensor-popover').length === 1 && document.querySelector('[data-sensor-popover=front_mid360]')");
        await waitFor("document.querySelector('.sensor-popover').getBoundingClientRect().right <= document.documentElement.clientWidth");
      } else {
        await click('#cockpit-open-key2');
        await waitFor("document.querySelectorAll('.sensor-popover').length === 2");
        await waitFor("document.querySelector('[data-sensor-popover=d435]').getBoundingClientRect().right < document.querySelector('[data-sensor-popover=front_mid360]').getBoundingClientRect().left");
      }
      await shot('sensor-dialogs');
      await send('Network.setBlockedURLs',{urls:['*/api/live-sensor-frame*']});
      try {
        await waitFor("[...document.querySelectorAll('.pop-age')].every(e => e.textContent.includes('连接中断'))");
        await waitFor("[...document.querySelectorAll('.popover-canvas-wrap')].every(e => !e.getClientRects().length)");
      } finally {
        await send('Network.setBlockedURLs',{urls:[]});
      }
      await waitFor("[...document.querySelectorAll('.pop-age')].every(e => !e.textContent.includes('连接中断'))");
      await click('#nav-events');
      await waitFor("!document.querySelector('.sensor-popover')", 'Changing workspace closes sensor views');
      const requestsBeforeReplay = liveFrameRequests;
      await delay(1400);
      await waitFor("document.querySelector('#event-rows .event-row')");
      await click('#event-rows .event-row');
      await waitFor("document.querySelector('#event-modal').open");
      await click('#replay');
      await waitFor("!document.querySelector('#history-bar').hidden && document.querySelector('[data-open-sensor=d435]').disabled");
      await waitFor("EdgeCockpit.openSensorPopover('d435') === null && document.querySelector('[data-hotspot]').getAttribute('aria-describedby') === 'history-msg'");
      if (requestsBeforeReplay !== liveFrameRequests) throw new Error('Live frame requested outside the monitor or during replay');
      await click('#resume');
      await waitFor("!document.querySelector('[data-open-sensor=d435]').disabled");
      viewports.push({width,...bounds});
      continue;
    }
    if(screenshotOption==='--campus-sensors'){
      viewports.push(await checkCampusSensors({url,width,output,evaluate,waitFor,send}));
      continue;
    }
    if (campusReview) {
      viewports.push(await checkCampusReview({url,width,output,evaluate,waitFor,send}));
      continue;
    }
    if (campusFallback) {
      viewports.push(await checkCampusFallback({url,output,evaluate,waitFor,send}));
      continue;
    }
    if (campusTexture) {
      const check=campusRoute?checkCampusRoute:checkCampusTexture;
      viewports.push(await check({url,width,output,evaluate,waitFor,send}));
      continue;
    }
    if (campusOnly) {
      const response = await fetch(new URL('/manifest.json',url));
      const ids = ['overview',...(await response.json()).areas.map(area=>area.id)];
      await waitFor("document.querySelectorAll('.choices button').length === "+ids.length,"all declared campus views");
      const imageWidths = {};
      for (const id of ids) {
        await evaluate(`document.querySelector('button[data-id="${id}"]').click()`);
        await waitFor(`!document.querySelector('#shot').hidden && new URL(document.querySelector('#shot').src).pathname.endsWith('/${id}.png') && document.querySelector('#shot').naturalWidth >= 300`);
        imageWidths[id] = await evaluate("document.querySelector('#shot').naturalWidth");
      }
      const content = await evaluate('document.documentElement.scrollWidth');
      if (content > width+1) throw new Error('campus horizontal overflow at '+width);
      if (width === 1440) {
        const screenshot = await send('Page.captureScreenshot',{format:'png'});
        writeFileSync(join(dirname(output),'campus-overview.png'), Buffer.from(screenshot.data,'base64'));
      }
      viewports.push({width, imageWidths, document_width:content});
      continue;
    }
    if (mapOnly) {
      viewports.push(await checkMap3D({url,width,output,evaluate,waitFor,send}));
      continue;
    }
    if (rgbdOnly) {
      viewports.push(await checkRgbd({width,output,evaluate,waitFor,send}));
      continue;
    }
    await evaluate("document.querySelector('#nav-live').click()");
    if (sensorViews) {
      await waitFor("['map3d','camera','rgbd'].every(id => document.querySelector('#'+id+'-link')?.offsetWidth > 0)",
                    'independently registered map, camera and RGB-D views are visible');
      const links = await evaluate("Object.fromEntries(['map3d','camera','rgbd'].map(id=>[id,document.getElementById(id+'-link').href]))");
      for (const [name, href] of Object.entries(links)) {
        if (new URL(href).hostname !== new URL(url).hostname) throw new Error('view on unexpected host: '+name);
      }
      const content = await evaluate('document.documentElement.scrollWidth');
      if (content > width+1) throw new Error('horizontal overflow at '+width);
      viewports.push({width, links, document_width:content});
      continue;
    }
    await waitFor("document.querySelector('#metric-pos')?.textContent.match(/[0-9]/) && document.querySelector('#map')?.width > 0");
    await evaluate("document.querySelector('#open-task').click()");
    await waitFor("document.querySelector('#task-modal').open && document.querySelector('#cap-list').textContent.includes('navigate_place')");
    await evaluate("document.querySelector('#close-task').click(); document.querySelector('#nav-events').click()");
    await waitFor("location.hash==='#events' && !document.querySelector('#events').hidden");
    const content = await evaluate('document.documentElement.scrollWidth');
    if (content > width+1) throw new Error('horizontal overflow: '+content+' at '+width);
    const screenshot = async name => {
      if (!screenshotOption) return;
      const {data} = await send('Page.captureScreenshot',{format:'png'});
      writeFileSync(join(dirname(output),'review-'+name+'-'+width+'.png'),Buffer.from(data,'base64'));
    };
    const review = await checkReview({url, width, evaluate, waitFor, send, screenshot});
    const sessions = await checkSessions({url, width, evaluate, waitFor, send, screenshot});
    await evaluate("document.querySelector('#nav-live').click()");
    await waitFor("!document.querySelector('#monitor').hidden");
    viewports.push({width,document_width:content,live_pose:true,tool_dialog:true,event_navigation:true,review,sessions});
  }
  if (errors.length) throw new Error(errors.join(','));
  if (writeRequests.length) throw new Error('Read-only browsing made a write request: '+writeRequests);
  writeFileSync(output,JSON.stringify({passed:true,viewports,errors,writeRequests},null,2)+'\n');
} finally {
  if (socket?.readyState === WebSocket.OPEN) {
    try { await send('Browser.close',{},null); } catch { browser.kill(); }
    socket.close();
  } else if (browser.exitCode === null && !browser.signalCode) { browser.kill(); }
  if (browser.exitCode === null && !browser.signalCode) {
    const stopped = await Promise.race([exited.then(()=>true),delay(2000).then(()=>false)]);
    if (!stopped) { browser.kill(); await exited; }
  }
  // Chrome helpers can finish a profile write just after the main process exits.
  // The asynchronous remover retries ENOTEMPTY on Linux as the helpers release it.
  await rm(profile,{recursive:true,force:true,maxRetries:12,retryDelay:200});
}
