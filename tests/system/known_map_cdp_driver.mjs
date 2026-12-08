// JSONL driver for the five-stage loopback ROS/Console acceptance.
import {createInterface} from 'node:readline';
import {mkdir,readdir,readFile,rename,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {setTimeout as sleep} from 'node:timers/promises';
import {openChromium,waitFor} from './chromium_cdp.mjs';

function installProbe() {
  const probe=window.knownMapProbe={requests:[],clicks:[],inputs:[],drop:false,documentId:crypto.randomUUID()};
  const nativeFetch=window.fetch.bind(window);
  window.fetch=async (input,init={})=>{
    const url=new URL(input instanceof Request?input.url:input,location.href);
    const path=url.pathname+url.search,method=init.method || input.method || 'GET';
    const row={path,method};
    if(init.body && typeof init.body==='string'){
      try{row.body=JSON.parse(init.body);}catch{/* not a JSON request */}
    }
    probe.requests.push(row);
    if(sessionStorage.getItem('known-map-offline-lookup')==='true' && path.startsWith('/agent/tasks?')){
      row.status=503;
      return Response.json({error:'simulated task lookup outage'},{status:503});
    }
    const response=await nativeFetch(input,init);
    row.status=response.status;
    if(probe.drop && method==='POST' && path==='/agent/tasks'){
      probe.drop=false;
      sessionStorage.setItem('known-map-offline-lookup','true');
      await response.arrayBuffer();
      throw new TypeError('accepted response lost');
    }
    return response;
  };
  document.addEventListener('click',event=>{
    const b=event.target.closest?.('button');
    if(b)probe.clicks.push({trusted:event.isTrusted,id:b.id,key:b.dataset.entityKey,
      entity_id:b.dataset.entityId || b.dataset.trwEntityId,revision:b.dataset.mapRevision,atlas:b.dataset.monitorAtlas});
  },true);
  document.addEventListener('input',event=>{
    if(event.target.id==='task-text')probe.inputs.push({trusted:event.isTrusted,text:event.target.value});
  },true);
  document.addEventListener('submit',event=>{
    if(probe.reconnectOnSubmit && event.target.id==='task-form'){
      sessionStorage.setItem('known-map-offline-lookup','false');
      probe.reconnectOnSubmit=false;
    }
  },true);
}

const url=new URL(process.argv[2]);
const exchangeRoot=process.argv[3];
if(!['localhost','127.0.0.1','[::1]'].includes(url.hostname))throw new Error('expected the loopback K6 acceptance site');
const browser=await openChromium();
const {send,evaluate}=browser;
const product=(await send('Browser.getVersion')).result.product;
const field="document.getElementById('task-text')";
const modal="document.getElementById('task-modal')";
const expr=JSON.stringify;
const element=selector=>'document.querySelector('+expr(selector)+')';
const frames=exchangeRoot && join(exchangeRoot,'frames');
const captureStart=Date.now();
let frameNumber=0;
let frameBusy=false;

async function capture(label) {
  if(!frames || frameBusy)return;
  frameBusy=true;
  try{
    const {result:{data}}=await send('Page.captureScreenshot',{format:'jpeg',quality:76});
    const name=String(++frameNumber).padStart(5,'0')+'-'+String(Date.now()-captureStart).padStart(8,'0')+'-'+label+'.jpg';
    await writeFile(join(frames,name),Buffer.from(data,'base64'));
  }finally{frameBusy=false;}
}

// Use Chromium's input dispatch so focus, hit testing, default form actions and production
// event delegation take the same path as an operator. Do not invoke click handlers directly.
async function click(target) {
  const p=await waitFor(()=>evaluate(`(()=>{
    const e=${target};
    if(!e || e.disabled)return null;
    e.scrollIntoView({block:'center',inline:'center',behavior:'instant'});
    const r=e.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
    return r.width && r.height && e.contains(document.elementFromPoint(x,y))?{x,y}:null;
  })()`),'clickable '+target).catch(async error=>{
    const context=await evaluate(`(()=>{const e=${target},r=e?.getBoundingClientRect();return {
      route:location.hash,modal:document.querySelector('dialog[open]')?.id,rect:r?.toJSON(),
      hit:r && document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.outerHTML.slice(0,200)};})()`);
    throw new Error(error.message+' '+JSON.stringify(context));
  });
  await send('Input.dispatchMouseEvent',{type:'mousePressed',...p,button:'left',clickCount:1});
  await send('Input.dispatchMouseEvent',{type:'mouseReleased',...p,button:'left',clickCount:1});
}

async function ready(previous=null) {
  await waitFor(()=>evaluate(`window.knownMapProbe?.documentId && knownMapProbe.documentId!==${expr(previous)}
    && document.readyState!=='loading' && typeof initialStateRead!=='undefined'
    && document.getElementById('conn')?.textContent==='服务已连接'`),'writable production Console');
  await evaluate('initialStateRead.then(()=>true)');
}

async function closeDrawer() {
  if(await evaluate("!document.getElementById('hil-drawer-backdrop').hidden"))
    await click(element('#hil-drawer .hil-drawer-close'));
}

async function pick(binding) {
  if(await evaluate(modal+'.open'))await click(element('#close-task'));
  await closeDrawer();
  await click(element('#monitor-six-map-deck [data-monitor-atlas="landmarks"]'));
  const ribbon='#monitor-semantic-ribbon ';
  const key='landmark:'+binding.entity_id;
  const chip=`Array.from(document.querySelectorAll('${ribbon}[data-entity-key]')).find(e=>e.dataset.entityKey===${expr(key)})`;
  await waitFor(()=>evaluate(`knownMapProbe.requests.some(r=>r.path==='/api/exploration-mission?view=published' && r.status===200) && !!(${chip})`),'published landmark '+key);
  if(!await evaluate(`(${chip}).getAttribute('aria-pressed')==='true'`))await click(chip);
  const go=`Array.from(document.querySelectorAll('${ribbon}[data-nl-prompt]')).find(e=>e.dataset.entityId===${expr(binding.entity_id)}
    && e.dataset.mapRevision===${expr(binding.map_revision)} && e.dataset.nlPrompt.startsWith('前往'))`;
  await click(go);
  const actual=await evaluate(`(()=>{const d=${field}.dataset;return [d.entityId,d.entityLabel,d.mapId,d.mapRevision];})()`);
  if(!await evaluate(modal+'.open') || expr(actual)!==expr([binding.entity_id,binding.label,binding.map_id,binding.map_revision]))
    throw new Error('rendered selection differs from requested published entity: '+expr(actual));
}

async function refresh() {
  await waitFor(()=>evaluate('!requestBusy && !refreshingTask'),'previous Console reads');
  await evaluate('(async()=>{await poll();if(taskRecord)await refreshTask(taskRecord.id,true);await refreshMotionWitness(true);})()');
}

async function snapshot() {
  return evaluate(`(()=>({ok:true,task_id:taskRecord?.id || null,pending_id:pendingTask()?.id || null,
    task_state:taskRecord?.state || null,motion:taskRecord?describeTaskMotionState(taskRecord,liveOk?live:null,motionMission):null,
    motion_rows:Array.from(document.querySelectorAll('#task-motion-readout>div'),e=>e.textContent),
    feedback:document.getElementById('task-feedback').textContent,notice:document.getElementById('notice').textContent,
    draft:${field}.value,requests:knownMapProbe.requests,clicks:knownMapProbe.clicks,inputs:knownMapProbe.inputs}))()`);
}

async function audit() {
  const checks=[];
  async function check(label, action) {
    try{
      const detail=await action();
      checks.push({label,outcome:'observed',detail});
      await capture(label);
    }catch(error){checks.push({label,outcome:'failed',error:error.message});}
  }
  await closeDrawer();
  await check('module-status',async()=>{
    await click(element('#module-status-btn'));
    const result=await evaluate("document.getElementById('module-dialog-summary').textContent");
    await capture('module-dialog');
    await click(element('#module-dialog-close'));
    if(!/，0 条宿主错误/.test(result))throw new Error(result);
    return result;
  });
  for(const name of ['occupancy','landmarks','safety_envelope','roam','orthophoto','topology']){
    await check('map-'+name,async()=>{
      const selector='#monitor-six-map-deck [data-monitor-atlas="'+name+'"]';
      await click(element(selector));
      await waitFor(()=>evaluate(element(selector)+".getAttribute('aria-selected')==='true'"),name);
      return evaluate("document.getElementById('monitor-atlas-summary').textContent");
    });
  }
  for(const [link,view] of [['nav-sessions','sessions'],['nav-review','review'],['nav-events','events']]){
    await check(view,async()=>{
      await click(element('#'+link));
      await waitFor(()=>evaluate("!document.getElementById("+expr(view)+").hidden"),view);
      return evaluate("document.getElementById('page-title').textContent");
    });
  }
  await check('task-event-filter',async()=>{
    const taskId=await evaluate('taskRecord?.id');
    await click(element('#task-filter'));
    await send('Input.insertText',{text:taskId});
    await click(element('#filter'));
    return await waitFor(()=>evaluate(`knownMapProbe.requests.find(r=> r.method==='GET' &&
      r.path.startsWith('/api/events?') && r.path.includes(${expr(taskId)}) && r.status===200)?.path`),'filtered event read',3500);
  });
  await check('compare',async()=>{
    await click(element('#nav-compare'));
    await waitFor(()=>evaluate("location.pathname.endsWith('/review-compare.html') && !!document.querySelector('#tab-compare')"),'compare page');
    await click(element('#tab-compare'));
    const target=await evaluate("document.querySelector('#tab-compare').getAttribute('aria-pressed')");
    if(target!=='true')throw new Error('comparison tab was not activated');
    return await evaluate("document.getElementById('status').textContent");
  });
  await send('Page.navigate',{url:new URL('/#monitor',url).href});
  await ready();
  return checks;
}

async function run(cmd) {
  await evaluate('knownMapProbe.requests=[];knownMapProbe.clicks=[];knownMapProbe.inputs=[]');
  if(cmd.action==='submit' && cmd.offline_lookup===false)await evaluate('knownMapProbe.reconnectOnSubmit=true');
  else if(cmd.offline_lookup!==undefined)await evaluate("sessionStorage.setItem('known-map-offline-lookup',"+expr(String(Boolean(cmd.offline_lookup)))+")");
  if(cmd.action==='reload'){
    const previous=await evaluate('knownMapProbe.documentId');
    await send('Page.reload',{ignoreCache:true});
    await ready(previous);
  }else if(cmd.action==='pick'){
    await pick(cmd.entity_binding);
  }else if(cmd.action==='candidate'){
    await refresh();
    await closeDrawer();
    const buttons='.trw-card[data-kind="ambiguous"] button[data-trw-entity-id]';
    const bindings=await evaluate(`Array.from(document.querySelectorAll(${expr(buttons)}), b=>b.dataset.trwEntityId)`);
    if(bindings.length!==2 || new Set(bindings).size!==2)throw new Error('expected two distinct candidate IDs: '+expr(bindings));
    const sel=cmd.entity_binding;
    await click(element(buttons+'[data-trw-entity-id="'+sel.entity_id+'"]'));
    const selected=await evaluate(`(()=>{const d=${field}.dataset;return [d.entityId,d.entityLabel,d.mapId,d.mapRevision];})()`);
    if(!await evaluate(modal+'.open') || expr(selected)!==expr([sel.entity_id,sel.label,sel.map_id,sel.map_revision]))
      throw new Error('workbench selection does not preserve the published binding: '+expr(selected));
  }else if(cmd.action==='submit'){
    if(cmd.entity_binding)await pick(cmd.entity_binding);
    if(!await evaluate(modal+'.open')){
      await closeDrawer();
      await click(element('#open-task'));
    }
    if(cmd.text && !cmd.entity_binding){
      await evaluate(field+'.focus();'+field+'.select()');
      await send('Input.insertText',{text:cmd.text});
    }
    await evaluate('knownMapProbe.drop='+Boolean(cmd.drop_response));
    await capture('task-draft');
    await click(element('#task-submit'));
    await waitFor(()=>evaluate('!submitBusy'),'task submit or reconciliation response');
    await capture('task-submitted');
  }else if(cmd.action==='pause' || cmd.action==='resume'){
    if(await evaluate('taskRecord?.id')!==cmd.task_id)throw new Error('current task ID differs from requested control');
    if(await evaluate(modal+'.open'))await click(element('#close-task'));
    await closeDrawer();
    await click(element('#task-status .btn-'+cmd.action));
    await waitFor(()=>evaluate(`knownMapProbe.requests.some(r=>r.method==='POST' && r.path===${expr('/agent/'+cmd.action)}
      && r.body?.id===${expr(cmd.task_id)} && r.status>=200 && r.status<300)`),cmd.action+' receipt');
    await refresh();
  }else if(cmd.action==='poll'){
    await refresh();
    await capture('task-state');
  }else if(cmd.action==='audit'){
    return {ok:true,checks:await audit(),browser:product};
  }else if(!['state','exit'].includes(cmd.action))throw new Error('unknown action '+cmd.action);
  return {...await snapshot(),browser:product};
}

async function dispatch(cmd) {
  try{return await run(cmd);}
  catch(error){return {...await snapshot().catch(()=>({})),ok:false,error:error.message};}
}

async function receiveFiles() {
  const directory=join(exchangeRoot,'browser-exchange');
  const handled=new Set();
  while(true){
    const available=await readdir(directory).catch(error=>{if(error.code==='ENOENT')return [];throw error;});
    for(const name of available.filter(file=>file.endsWith('.request.json') && !handled.has(file))){
      const cmd=JSON.parse(await readFile(join(directory,name),'utf8'));
      const response=await dispatch(cmd);
      const output=join(directory,name.replace('.request.json','.response.json'));
      await writeFile(output+'.tmp',JSON.stringify(response,null,2)+'\n');
      await rename(output+'.tmp',output);
      handled.add(name);
    }
    if(await readFile(join(exchangeRoot,'site-result.json')).catch(()=>null))return;
    await sleep(130);
  }
}

let recording;
try{
  await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await send('Page.addScriptToEvaluateOnNewDocument',{source:'('+installProbe.toString()+')()'});
  await send('Page.navigate',{url:new URL('/#monitor',url).href});
  await ready();
  if(exchangeRoot){
    await mkdir(frames,{recursive:true});
    await capture('connected');
    recording=setInterval(()=>capture('live').catch(()=>{}),850);
    await receiveFiles();
  }else{
    for await(const line of createInterface({input:process.stdin,crlfDelay:Infinity})){
      if(!line.trim())continue;
      const cmd=JSON.parse(line);
      process.stdout.write(JSON.stringify(await dispatch(cmd))+'\n');
      if(cmd.action==='exit')break;
    }
  }
}finally{clearInterval(recording);await browser.close();}
