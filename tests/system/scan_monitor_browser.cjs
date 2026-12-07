// The real monitoring page against a synthetic scan owner. No robot or ROS inputs.
const http=require('node:http'), fs=require('node:fs/promises'), path=require('node:path');
const assert=require('node:assert/strict');
const puppeteer=require(process.env.PUPPETEER_MODULE||'puppeteer-core');

async function main(){
  const root=path.resolve(__dirname,'../../console/web'), dest=process.argv[2];
  const base={frame:'explore',epoch_ns:'1796300000000000123',map_source:'g-grid',pose_source:'g-pose',
    source_node:'/fixture',clock_domain:'fixture-clock',origin:[0,0,0],resolution:.1,tile_size:64,revision:1};
  let state='OPEN',current='field-A',bad=false,small=false,readOnly=false;
  const calls=[],errors=[];
  const server=http.createServer(async(req,res)=>{
    const u=new URL(req.url,'http://localhost');
    const json=(o,code=200)=>{res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(o));};
    if(u.pathname==='/api/state')return json({environment:'simulation',robot_id:'fixture',sources:{},cursor:0,task_proxy_mode:readOnly?'observe':'agent'});
    if(u.pathname==='/api/scan-session'){
      const id=u.searchParams.get('id'), view=u.searchParams.get('view'), hist=id==='saved-B';
      const scope={...base,scan_id:id,schema_version:1};
      if(req.method==='POST'){
        const chunks=[];for await(const c of req)chunks.push(c);const b=JSON.parse(Buffer.concat(chunks));calls.push(b);
        if(b.action==='start')current=b.scan_id;
        state={start:'OPEN',pause:'PAUSED',resume:'OPEN',end:'SEALED'}[b.action];
        return json({...b,schema_version:1,state});
      }
      if(!id)return json({schema_version:1,active_scan_id:state==='SEALED'?null:current,
        sessions:[{scan_id:current,state},{scan_id:'saved-B',state:'SEALED'}]});
      if(view==='local'){
        const stamp=String(BigInt(Date.now())*1000000n);
        return json({...scope,pose_source:bad?'other-gid':base.pose_source,pose:{frame:base.frame,x:1,y:1,yaw:0,stamp_ns:stamp},
          local_grid:{frame:base.frame,origin:[0,0,0],resolution:.5,width:2,height:2,cells:[100,-1,0,10],stamp_ns:stamp}});
      }
      if(view==='overview')return json({...scope,tile_stride:8,bins:[[0,0,110,60],[-1,-1,140,8]]});
      if(u.searchParams.has('tile_x')){
        const x=Number(u.searchParams.get('tile_x')),y=Number(u.searchParams.get('tile_y'));
        calls.push({tile:[x,y]});return json({...scope,tile_x:x,tile_y:y,
          grid:{frame:base.frame,origin:[x*6.4,y*6.4,0],resolution:.1,width:64,height:64,cells:Array(4096).fill(25)}});
      }
      return json({schema_version:1,session:{...base,scan_id:id,state:hist?'SEALED':state,
        bounds_cells:small?[-64,-64,64,64]:[-6400,-6400,6400,6400],
        measured_trail:[['1796300000000000125',0,0],['1796300000000000126',1,1]],
        markers:[{id:'gate',label:'实测通道',x:1,y:1,status:'confirmed'}]}});
    }
    if(u.pathname.startsWith('/api/')||u.pathname.startsWith('/agent/'))return json({events:[],tasks:[],sessions:[],capabilities:[]});
    const file=u.pathname==='/'?'index.html':u.pathname.slice(1);if(!/^[\w.-]+$/.test(file))return json({},404);
    try {const mime={'.js':'application/javascript','.html':'text/html; charset=utf-8','.css':'text/css'}[path.extname(file)];
      if(!mime)return json({},404);res.writeHead(200,{'Content-Type':mime});res.end(await fs.readFile(path.join(root,file)));}
    catch{if(!res.headersSent)res.writeHead(404);res.end();}
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  let browser;
  try{
    browser=await puppeteer.launch({headless:true,executablePath:process.env.CHROME_PATH});const page=await browser.newPage();
    await page.setViewport({width:1440,height:900});page.on('pageerror',e=>errors.push(e.message));
    await page.goto('http://127.0.0.1:'+server.address().port+'/#monitor');
    const waitText=(sel,s)=>page.waitForFunction((a,b)=>document.querySelector(a)?.textContent.includes(b),{},sel,s);
    await waitText('#map-notes','覆盖概览');await waitText('#map-notes','已配准实测车姿');
    assert.equal(calls.filter(c=>c.tile).length,0);
    await page.click('#scan-follow');await page.waitForFunction(()=>document.querySelector('#scan-follow').getAttribute('aria-pressed')==='true');
    await page.click('#zoom-in');await page.click('#zoom-in');
    await waitText('#map-notes','地图块');
    await page.waitForFunction(()=>document.querySelector('#map-notes').textContent.includes('车姿'));
    await page.click('[data-scan-layer="local"]');await page.click('[data-scan-layer="markers"]');await page.click('[data-scan-layer="markers"]');
    const box=await page.$eval('#map',c=>({x:c.getBoundingClientRect().left+70,y:c.getBoundingClientRect().top+50}));
    await page.mouse.move(box.x,box.y);await page.mouse.down();await page.mouse.move(box.x+100,box.y+20,{steps:4});await page.mouse.up();
    assert.equal(await page.$eval('#scan-follow',b=>b.getAttribute('aria-pressed')),'false');
    await page.click('#scan-fit');await waitText('#map-notes','覆盖概览');
    assert.ok(calls.some(c=>c.tile));
    bad=true;await waitText('#map-notes','无已配准车姿');
    await page.select('#scan-map-list','saved-B');await waitText('#map-notes','已存地图');
    assert.ok(await page.$eval('#scan-follow',b=>b.disabled)); assert.equal(calls.filter(c=>c.action).length,0);
    await page.select('#scan-map-list','field-A');await waitText('#scan-map-status','扫描中');
    for(const [action,label] of [['pause','已暂停'],['resume','扫描中'],['end','已保存']]){
      await page.click('#scan-'+action);await waitText('#scan-map-status',label);
    }
    await page.click('#scan-start');await waitText('#scan-map-status','扫描中');
    assert.deepEqual(calls.filter(c=>c.action).map(c=>c.action),['pause','resume','end','start']);
    assert.equal(new Set(calls.filter(c=>c.action).map(c=>c.operation_id)).size,4);
    small=true;bad=false;await page.click('#scan-fit');await waitText('#map-notes','地图块');
    if(dest){await fs.mkdir(dest,{recursive:true});await page.screenshot({path:path.join(dest,'scan-monitor.png')});}
    readOnly=true;await page.waitForFunction(()=>document.querySelector('#scan-pause').disabled);
    assert.deepEqual(errors,[]);
    const result={scope:'Chromium with a synthetic scan provider',viewport:[1440,900],
      large_map_auto_detail_tiles:0,zoomed_tiles:calls.filter(c=>c.tile).length,
      operator_actions:calls.filter(c=>c.action).map(c=>c.action),wrong_pose_hidden:true,
      saved_map_robot_hidden:true,read_only_controls:true,errors};
    if(dest)await fs.writeFile(path.join(dest,'browser.json'),JSON.stringify(result,null,2)+'\n');
    console.log(JSON.stringify(result));
  }finally{await browser?.close();await new Promise(r=>server.close(r));}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
