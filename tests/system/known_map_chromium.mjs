// Browser-only SDD-089/K4 acceptance. The disposable service below never controls a robot.
import assert from 'node:assert/strict';
import {existsSync,readFileSync,writeFileSync} from 'node:fs';
import {createServer} from 'node:http';
import {openChromium,waitFor as wait} from './chromium_cdp.mjs';

const webRoot=new URL('../../console/web/',import.meta.url);
const mime={js:'text/javascript',css:'text/css',html:'text/html',json:'application/json'};
let task,readsBlocked=true,ledger503=0,postCount=0,witness=null,paused=0;
const postedIds=new Set();
const op='survey-operation-1',leg='survey-leg-1';
const server=createServer(async(req,res)=>{
  const path=new URL(req.url,'http://localhost').pathname;
  const now=Date.now()/1000;
  let value={events:[]};
  if(path==='/api/state'){
    value={environment:'simulation',robot_id:'browser-fixture',task_proxy_mode:'agent',now,cursor:1,
      sources:{odom:{fresh:true,available:true,stamp_s:now,received_at:now,ttl_s:1,data:{v:0,w:0}}}};
  }else if(path==='/agent/tasks' && req.method==='POST'){
    let text='';for await(const chunk of req)text+=chunk;
    const request=JSON.parse(text);postedIds.add(request.id);
    task??={...request,state:'RUNNING',steps:[{tool:'navigate_survey_place',status:'RUNNING',operation_id:op}]};
    ++postCount;res.destroy();return;
  }else if(path==='/agent/tasks'){
    if(readsBlocked){++ledger503;res.statusCode=503;value={error:'temporary task ledger outage'};}
    else value=task;
  }else if(path==='/agent/pause'){
    ++paused;task.state='PAUSED';value=task;
  }else if(path==='/api/exploration-mission'){
    value={mission:task?{task_id:task.id,operation_id:op,motion_operation_id:leg,stop_witness:witness}:null};
  }else if(!path.startsWith('/api/') && !path.startsWith('/agent/')){
    const url=new URL(path==='/'?'index.html':'.'+path,webRoot);
    if(!url.href.startsWith(webRoot.href) || !existsSync(url)){res.writeHead(404);res.end();return;}
    res.setHeader('Content-Type',mime[path.split('.').at(-1)] || (path==='/'?'text/html':'application/octet-stream'));
    res.end(readFileSync(url));return;
  }
  res.setHeader('Content-Type','application/json');res.end(JSON.stringify(value));
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
let browser;
try{
  browser=await openChromium();
  const {send,evaluate}=browser;
  const base='http://127.0.0.1:'+server.address().port;
  await send('Page.navigate',{url:base+'/#monitor'});
  await wait(()=>evaluate("document.getElementById('conn')?.textContent==='服务已连接'"),'writable console');
  await evaluate("document.getElementById('open-task').click(); document.getElementById('task-text').value='前往测试门厅'; document.getElementById('task-submit').click()");
  await wait(()=>evaluate("document.getElementById('task-feedback').textContent.includes('下发未确认')"),'lost response');
  const id=task.id;
  const beforeRefreshPosts=postCount;
  const beforeReload=ledger503;
  await send('Page.reload');
  await wait(()=>ledger503>beforeReload,'503 on old ID after reload');
  assert.equal(await evaluate("JSON.parse(localStorage.getItem('edge-pending-task')).id"),id);
  readsBlocked=false;
  await wait(()=>evaluate("localStorage.getItem('edge-last-task')==="+JSON.stringify(id)),'automatic reconciliation');
  assert.equal(postedIds.size,1);
  assert.equal(postCount,beforeRefreshPosts);
  await evaluate("document.querySelector('#task-status .btn-pause').click()");
  const readRows="Array.from(document.querySelectorAll('#task-motion-readout>div'),n=>n.textContent)";
  const low=await wait(async()=>{const r=await evaluate(readRows);return r[0]?.includes('停止派发') && r[1]?.includes('低速阈值') && r[2]?.includes('未知') && r;},'three physical status rows');
  witness={verified:true,task_id:id,tool_operation_id:op,operation_id:leg,gateway_operation_id:leg+'/waypoint/1',
    source:'edge.gateway',quiet_samples:3,stamp_ns:String(Date.now())+'000000'};
  const confirmed=await wait(async()=>{const r=await evaluate(readRows);return r[2]?.includes('停稳见证已核实') && r;},'independent synthetic leg receipt');
  const report={scope:'Headless Chromium, production HTML/JS, loopback synthetic HTTP fixture, no ROS or robot',
    browser:(await send('Browser.getVersion')).result.product,captured_at:new Date().toISOString(),
    task_id:id,logical_task_ids:[...postedIds],post_count:postCount,posts_after_refresh:postCount-beforeRefreshPosts,
    unavailable_reads:ledger503,pause_posts:paused,low,confirmed};
  if(process.argv[2])writeFileSync(process.argv[2],JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify(report));
}finally{
  server.closeAllConnections();server.close();await browser?.close();
}
