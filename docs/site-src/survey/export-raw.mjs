// SDD-144. Only reduced local estimates, grid cells, telemetry and scored events leave the run.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {gzipSync} from 'node:zlib';
import {pathToFileURL} from 'node:url';

// Retrospective pins for the retained metadata bytes. These runs did not sign the YAML.
const sharedOrigin='0a1399fbb72c27dbf6bb902f8e9d3a84ac20e3fd5ab1f04f303d0ab9b000fa36';
const trials={
  'path-j':['3.1.11'],
  'dock-o':['3.1.10'],
  'path-e':['3.1.5'],
  'dock-j':['3.1.5'],'dock-k':['3.1.5'],'dock-extended':['3.1.5'],
  'dock-i':['3.1.4'],
  'dock-h':['3.1.3'],
  'dock-e':['3.1.2'],'dock-f':['3.1.2'],
  'dock-c':['3.1.1'],'dock-d':['3.1.1'],
  atlas16:['3.0.6'],
  cycle33:['3.0.6'],cycle30:['3.0.6'],cycle31:['3.0.6'],cycle32:['3.0.6'],
  cycle26:['3.0.4',sharedOrigin],
  cycle27:['3.0.4',sharedOrigin],
  cycle16:['3.0.0',sharedOrigin],
  cycle17:['3.0.0','4156d9f6a1411c3a584c9fc122295b3147d86c7d7eb3c733e1f0c46fe3f025fa'],
  cycle18:['3.0.0',sharedOrigin],
  cycle19:['3.0.0',sharedOrigin],
  atlas10:['3.0.0','e211ccc5520c05b0e404ac4f9387a18ea923e9108dce6f23a1edc838668a0c36'],
  atlas11:['3.0.0','829d6ed9d70eca06e34ef0e6904c74729266d348400bdfd0b05b75a487f1e16a']
};

export function readGridOrigin(id,version,bytes,hashes,receipt){
  assert.ok(Object.hasOwn(trials,id),'unknown trial');
  const [expectedVersion,hash]=trials[id];
  assert.equal(version,expectedVersion,'dispatch version');
  // The 3.0.6 recorder binds all three inputs. Never substitute a retrospective pin.
  if(!hash){
    assert.equal(receipt?.provider_version,version,'receipt version');
    assert.equal(receipt.state,'BLOCKED','receipt state');
    for(const name of ['occupancy.yaml','occupancy.pgm','trace.csv']){
      assert.match(hashes?.[name]||'',/^[0-9a-f]{64}$/,name);
      assert.equal(receipt.hashes?.[name],hashes[name],name);
    }
  }
  const expected=hash??hashes['occupancy.yaml'];
  assert.equal(createHash('sha256').update(bytes).digest('hex'),expected,id+' occupancy.yaml');
  const yaml=bytes.toString();
  assert.match(yaml,/^image: occupancy\.pgm$/m);
  assert.match(yaml,/^resolution: 0\.1$/m);
  const [,ox,oy]=/^origin: \[(-?[\d.]+), (-?[\d.]+), 0\]$/m.exec(yaml);
  return [+ox,+oy];
}

export function filteredCounts(r){
  const counts=['nf_usable','nr_usable','depth_sampled'].map(k=>{
    assert.match(r[k]??'',/^\d+$/,k);
    return Number(r[k]);
  });
  const [front,rear,depth]=counts;
  assert.ok(front>=100&&front<=+r.nf&&rear>=100&&rear<=+r.nr,'usable lidar');
  assert.ok(depth>=1&&depth<=Math.min(+r.depth,19200),'sampled depth');
  return counts;
}

// This failed run ends with one sensor event without a pose. Keep it outside the trace.
export function terminalHold(s,r,ack){
  assert.equal(s.run,'atlas16');
  assert.equal(s.frames,11499);
  assert.equal(r.lio_ns,'0');
  return unpairedHold(s,r,ack);
}

function unpairedHold(s,r,ack){
  assert.equal(s.stop,'continuity_lost');
  assert.equal(s.held_frames,1);
  assert.equal(s.unmatched_tail,1);
  assert.equal(r.phase,'hold');
  assert.equal(+r.seq,s.frames-1);
  assert.equal(+r.t,s.frames/10);
  for(const k of ['x','y','z','yaw'])assert.equal(r[k],'',k);
  for(const k of ['registered','known','near','plans','points','revisions','vx','wz','charge']){
    assert.equal(r[k],'0',k);
  }
  assert.equal(+ack.seq,s.frames);
  assert.equal(ack.vx,'0');
  assert.equal(ack.wz,'0');
  assert.equal(ack.charge,'0');
  const sensors=[r.soc,r.current,r.contact,r.nf,r.nr,r.depth];
  assert.ok(sensors.every(v=>v!==''&&Number.isFinite(+v)));
  const sample=[null,null,null,8,Math.round(+r.soc*10000),Math.round(+r.current*100),+r.contact,
    null,null,+r.nf,+r.nr,+r.depth,null,null,null,...filteredCounts(r)];
  return {seq:+r.seq,sample,command:[+ack.vx,+ack.wz]};
}

// A valid odometry timestamp does not establish a synchronized pose/cloud pair.
export function cloudHold(s,r,ack,status){
  assert.equal(s.run,'path-e');
  assert.equal(s.frames,40784);
  assert.equal(status.frames,s.frames);
  assert.equal(status.ros_sensor_frames,s.frames);
  assert.equal(status.stop,s.stop);
  assert.equal(status.complete,false);
  assert.equal(status.unpaired_frames,1);
  assert.equal(status.phase,'hold');
  const event=unpairedHold(s,r,ack);
  const stamp=number(r,'lio_ns');
  assert.ok(Number.isSafeInteger(stamp)&&Math.abs((stamp-1e12)/1e9-Number(r.t))<.01);
  assert.equal(stamp,status.adapter.last_stamp_ns.lio);
  assert.equal(number(ack,'t'),(s.frames+1)/10);
  assert.ok(number(ack,'current')<=0&&number(ack,'soc')<=number(r,'soc'));
  const stop=status.stop_request;
  assert.equal(stop.acknowledged,true);
  assert.equal(stop.seq,s.frames);
  const wheels=[stop.left,stop.right];
  assert.ok(wheels.every(w=>Number.isFinite(w)&&Math.abs(w)<=12));
  event.sample.push(...control(r,ack));
  return {...event,kind:'unpaired_cloud',ackSeq:stop.seq,wheels};
}

// SDD-145. Only the control receipt crosses the export boundary. World poses
// remain private. A non-zero request cannot be rounded down to prove a stop.
function number(row,key) {
  assert.ok(typeof row[key]==='string'&&row[key].trim()!==''&&Number.isFinite(+row[key]),key);
  return +row[key];
}
export function control(r,ack){
  assert.equal(number(ack,'seq'),number(r,'seq')+1,'command sequence');
  const cmd=['vx','wz','charge'].map(k=>{
    const value=number(r,k);
    assert.ok(Math.abs(value-number(ack,k))<1e-12,'command '+k);
    return value;
  });
  assert.ok(Math.abs(cmd[0])<=.5&&Math.abs(cmd[1])<=.6,'command bounds');
  assert.equal(cmd[2],+(r.phase==='charge'),'charge command');
  if(r.phase==='charge')assert.ok(cmd[0]===0&&cmd[1]===0,'moving charge');
  return cmd.slice(0,2).map(x=>Math.round(1000*x));
}
function zeroReceipt(s,r,ack,status){
  assert.equal(s.held_frames,0);
  assert.equal(s.unmatched_tail,1);
  assert.equal(status.phase,r.phase);
  assert.equal(number(ack,'t'),(s.frames+1)/10);
  assert.ok(number(ack,'current')<=0&&number(ack,'soc')<=number(r,'soc'),'charging after rejection');
  assert.equal(number(r,'seq'),s.frames-1);
  assert.equal(number(r,'t'),s.frames/10);
  for(const k of ['x','y','z','yaw'])number(r,k);
  assert.ok(number(r,'registered')>0,'registered');
  assert.ok(Math.abs((number(r,'lio_ns')-1e12)/1e9-Number(r.t))<.01,'lio_ns');
  const stop=status.stop_request;
  assert.equal(status.stop,s.stop);
  assert.equal(stop.acknowledged,true);
  assert.equal(stop.seq,s.frames);
  control(r,ack);
  for(const k of ['vx','wz','charge']) {
    assert.equal(number(r,k),0,'rejection '+k);
    assert.equal(number(ack,k),0,'ack '+k);
  }
  const event={seq:+r.seq,ackSeq:stop.seq};
  if(s.stop_request!==undefined){
    assert.deepEqual(stop,s.stop_request,'scored stop receipt');
    event.wheels=[stop.left,stop.right];
    assert.ok(event.wheels.every(w=>Number.isFinite(w)&&Math.abs(w)<=12),'wheel feedback');
  }
  return event;
}

export function rejection(s,r,ack,status){
  assert.equal(r.phase,'rejected');
  assert.equal(status.rejection.seq,+r.seq);
  assert.equal(status.rejection.reason,s.stop);
  assert.equal(status.rejection.lio_ns,+r.lio_ns);
  return zeroReceipt(s,r,ack,status);
}

export function budgetCut(s,r,ack,status,config){
  assert.equal(s.stop,'frame_budget');
  assert.equal(config.budget,s.frames);
  assert.equal(config.seed,s.seed);
  assert.ok(!status.rejection&&s.stop_request);
  assert.ok(['explore','return','resume','observe','reacquire','backtrack'].includes(r.phase));
  return zeroReceipt(s,r,ack,status);
}

function record(columns,line){
  const fields=line.split(',');
  assert.equal(columns.length,fields.length);
  return Object.fromEntries(columns.map((name,i)=>[name,fields[i]]));
}

// A paid charge is not a rejoin. Keep the unfinished trip separate from
// completed cycles and reject any intervening phase or missing current sample.
export function pendingResume(trace,after){
  const next=(phase,start)=>trace.findIndex((r,i)=>i>start&&r[3]===phase);
  const interrupt=next(3,after),charge=next(4,interrupt),resume=next(5,charge);
  assert.ok(interrupt>after&&charge>interrupt&&resume>charge+1);
  assert.ok(trace.slice(interrupt,charge).every(r=>r[3]===3));
  assert.ok(trace.slice(charge,resume).every(r=>r[3]===4&&r[6]===1));
  for(let i=charge+1;i<=resume;i++){
    const r=trace[i];
    assert.ok(r[5]>0&&r[6]===1&&r[4]>trace[i-1][4],'incomplete charging evidence');
  }
  assert.ok(trace[resume][4]>=9400&&trace.slice(resume).every(r=>r[3]===5));
  return {interrupt,firstCurrent:charge+1,resume};
}

function configuration(root,score){
  const bytes=readFileSync(join(root,'run.json'));
  assert.equal(createHash('sha256').update(bytes).digest('hex'),score.hashes['run.json'],'run.json');
  const config=JSON.parse(bytes);
  assert.equal(config.seed,score.seed);
  assert.equal(config.capacity,score.capacity_wh);
  assert.equal(config.soc,score.initial_soc);
  return config;
}

export function repeatInputs(baseline,extended){
  const {budget:a,continuous:first,...before}=baseline;
  const {budget:b,continuous:second,...after}=extended;
  assert.deepEqual([a,first,b,second],[4500,false,18000,true]);
  assert.equal(before.seed,143);
  assert.equal(Object.keys(before.hashes).length,32);
  for(const hash of Object.values(before.hashes))assert.match(hash,/^[0-9a-f]{64}$/i);
  assert.deepEqual(before,after,'inputs beyond budget and stop-on-gap');
}

const withCommands=id=>trials[id][0].startsWith('3.1.');
function pack(id) {
  const current=withCommands(id);
  const root=join(process.argv[current?3:2],id);
  const s=JSON.parse(readFileSync(join(root,'score.json')));
  assert.equal(s.run,id);
  assert.equal(s.profile,'field');
  assert.equal(s.task_state,'BLOCKED');
  assert.equal(s.coverage_pass,false);
  const terminalTrial=id==='atlas16'||id==='path-e';
  const stalled=id==='path-j';
  if(!terminalTrial)assert.equal(s.held_frames,0);
  const file=name=>readFileSync(join(root,'edge','run',name));
  const verified=name=>{
    const b=file(name);
    assert.equal(createHash('sha256').update(b).digest('hex'),s.hashes[name],name);
    return b;
  };
  const pgm=verified('occupancy.pgm');
  const [header,width,height]=/^P5\n(\d+) (\d+)\n255\n/.exec(pgm.toString('ascii',0,48));
  const raster=pgm.subarray(header.length);
  assert.equal(raster.length,width*height);
  const dispatch=JSON.parse(file('dispatch.json'));
  const version=dispatch.version;
  const sealed=version==='3.0.6'||current;
  const receipt=sealed?JSON.parse(file('receipt.json')):null;
  const [ox,oy]=readGridOrigin(id,version,file('occupancy.yaml'),s.hashes,receipt);
  // Encode each equal run as length * 3 + class (unknown, free, occupied).
  const grid=[];
  for(let i=0;i<raster.length;){
    const kind=[205,254,0].indexOf(raster[i]);
    assert.ok(kind>=0);
    let j=i+1;
    while(raster[i]===raster[j])j++;
    grid.push((j-i)*3+kind);
    i=j;
  }
  const modes=['anchor','observe','explore','return','charge','resume','reacquire','backtrack'];
  const [headerCSV,...rows]=verified('trace.csv').toString().trim().split(/\r?\n/);
  const keys=headerCSV.split(',');
  if(sealed)assert.deepEqual(keys.slice(-3),['nf_usable','nr_usable','depth_sampled']);
  assert.equal(rows.length,s.frames);
  let terminal,rejected,cutoff,acks;
  if(terminalTrial||current){
    const world=readFileSync(join(root,'world','actual.csv'));
    assert.equal(createHash('sha256').update(world).digest('hex'),s.hashes['actual.csv'],'actual.csv');
    const [columns,...actual]=world.toString().trim().split(/\r?\n/);
    const names=columns.split(',');
    if(!current)terminal=terminalHold(s,record(keys,rows.pop()),record(names,actual.at(-1)));
    else{
      assert.equal(dispatch.operation_id,receipt.operation);
      assert.equal(dispatch.trace.task_id,receipt.task);
      assert.equal(dispatch.trace.trace_id,receipt.trace);
      assert.equal(receipt.dispatches,1);
      assert.equal(s.dispatches,1);
      assert.equal(s.ros_sensor_frames,rows.length);
      assert.equal(actual.length,rows.length+1);
      assert.equal(s.hashes['observations.json'],receipt.hashes['observations.json']);
      const status=JSON.parse(verified('observations.json'));
      acks=actual.slice(1).map(line=>record(names,line));
      const last=record(keys,rows.at(-1));
      if(terminalTrial){
        const config=configuration(root,s);
        assert.equal(config.continuous,true);
        assert.ok(config.budget>s.frames);
        terminal=cloudHold(s,last,acks.at(-1),status);
        rows.pop();
      }else if(s.stop==='frame_budget'){
        assert.equal(version,'3.1.5');
        cutoff=budgetCut(s,last,acks.at(-1),status,configuration(root,s));
      }else rejected=rejection(s,last,acks.at(-1),status);
    }
  }
  const trace=rows.map((line,i)=>{
    const r=record(keys,line);
    const phase=i===rejected?.seq?9:modes.indexOf(r.phase);
    assert.ok(phase>=0 && +r.seq===i && +r.t===(i+1)/10);
    function unit(name,k=1){
      assert.ok(r[name]!=='' && Number.isFinite(+r[name]),name);
      return Math.round(+r[name]*k);
    }
    if(current&&(terminalTrial||stalled)&&i>=30){
      assert.ok(number(r,'registered')>0&&Math.abs((number(r,'lio_ns')-1e12)/1e9-Number(r.t))<.01);
    }
    const pose=phase===0?[null,null,null]:[unit('x',1000),unit('y',1000),unit('yaw',1000)];
    return [...pose,phase,unit('soc',10000),unit('current',100),unit('contact'),
      unit('near'),unit('plans'),unit('nf'),unit('nr'),unit('depth'),unit('known'),
      unit('goal_x',100),unit('goal_y',100),...(sealed?filteredCounts(r):[]),...(current?control(r,acks[i]):[])];
  });
  const cycles=s.cycles.map(c=>[c.interrupt,c.first_current,c.resume,c.rejoin,c.new_near]);
  const sources=['occupancy.pgm','trace.csv'].map(k=>s.hashes[k]);
  if(sealed)sources.push(s.hashes['occupancy.yaml']);
  const data={id,sources,width:+width,height:+height,ox:+ox,oy:+oy,grid,trace,cycles,
    metres:s.metres,capacity:s.capacity_wh,xyP95:s.xy_p95_m,reason:s.stop,
    verified:s.verified_rejoins,docked:s.ended_docked,tail:s.unmatched_tail};
  if(stalled){
    const cfg=configuration(root,s);
    assert.equal(cfg.continuous,true);
    assert.ok(cfg.budget>s.frames);
    assert.equal(s.seed,143);
    assert.equal(s.stop,'!coverage_stalled');
    assert.equal(s.roam.error,'coverage_stalled');
    assert.equal(s.ended_docked,false);
    assert.equal(s.return_pending,false);
    assert.equal(s.frames,75606);
    assert.equal(rejected.seq,75605);
    assert.equal(rejected.ackSeq,75606);
    assert.ok(rejected.wheels.some(w=>w!==0));
    assert.equal(trace[74704][3]===7,false);
    assert.ok(trace.slice(74705,75605).every(r=>r[3]===7));
    assert.equal(trace[75604][7]-trace[74705][7],11);
    assert.ok(Number.isFinite(s.relative_z_p95_m)&&s.relative_z_p95_m>0);
    data.rejection=rejected;
    data.zP95=s.relative_z_p95_m;
  }else if(rejected||cutoff){
    assert.equal(s.capacity_wh,5);
    assert.equal(s.initial_soc,.45);
    assert.equal(s.collisions,0);
    const pending=id==='dock-k';
    assert.equal(s.roam.charges,cycles.length+Number(pending));
    assert.equal(s.roam.resumes,cycles.length);
    assert.equal(s.verified_rejoins,s.cycles.filter(c=>c.error_m<.15&&c.new_near>0&&c.min_soc>.10).length);
    if(cutoff){
      assert.equal(s.roam.error,'');
      assert.equal(trace.at(-1)[3],pending?5:2);
      assert.equal(s.return_pending,pending);
      assert.equal(s.ended_docked,false);
      assert.equal(s.roam.reserve_returns,s.roam.charges);
      if(pending){
        data.return_pending=true;
        data.pending=pendingResume(trace,cycles.at(-1)[3]);
      }
    }else{
      assert.equal(s.stop,'!'+s.roam.error);
      assert.equal(Boolean(rejected.wheels),version!=='3.1.1','scored wheel feedback');
      assert.ok(['!range_limited_at_dock','!no_progress'].includes(s.stop));
      assert.equal(s.ended_docked,s.stop==='!range_limited_at_dock');
      assert.equal(s.return_pending,!s.ended_docked);
      assert.equal(s.roam.reserve_returns,cycles.length+1);
    }
    assert.equal(trace.at(-1)[6],+s.ended_docked,'final observed contact');
    assert.equal(number(acks.at(-1),'contact'),+s.ended_docked,'final scored contact');
    for(const c of s.cycles){
      const {rejoin,immediate_return:immediate=false}=c;
      assert.equal(trace[rejoin][3],immediate?3:2);
      let end=rejoin;
      // Reacquisition may briefly interrupt exploration without a new charge.
      for(let i=rejoin;trace[i]&&trace[i][3]!==3;i++){
        if(trace[i][3]===2)end=i;
      }
      assert.equal(c.new_near,trace[end][7]-trace[rejoin][7]);
      if(immediate)assert.equal(c.new_near,0);
    }
    if(version==='3.1.1'){
      assert.equal(s.stop,'!range_limited_at_dock');
      assert.equal(cycles.length,3);
      assert.equal(cycles.at(-1)[4],0);
    }
    const finalTrip=trace.slice(cycles.at(-1)[3]);
    assert.equal(finalTrip.some(r=>r[3]===3),!cutoff||pending);
    if(!pending)assert.ok(finalTrip.every(r=>r[3]!==4&&r[5]<=0));
    sources.push(s.hashes['observations.json'],s.hashes['actual.csv']);
    if(id==='dock-o'){
      const cfg=configuration(root,s);
      assert.deepEqual([cfg.seed,cfg.budget,cfg.continuous],[143,18000,true]);
      assert.equal(s.stop,'!range_limited_at_dock');
      assert.equal(cycles.length,10);
      assert.equal(s.verified_rejoins,9);
      assert.ok(cycles.slice(0,9).every(c=>c[4]>0));
      assert.equal(cycles[9][4],0);
      sources.push(s.hashes['run.json']);
    }
    if(id==='dock-extended'){
      const baseline=join(process.argv[3],'dock-j');
      repeatInputs(configuration(baseline,JSON.parse(readFileSync(join(baseline,'score.json')))),configuration(root,s));
      assert.equal(s.held_frames,0);
      assert.equal(s.stop,'!range_limited_at_dock');
      sources.push(s.hashes['run.json']);
    }
    if(cutoff){
      sources.push(s.hashes['run.json']);
      data.cutoff=cutoff;
    }else data.rejection=rejected;
  }
  if(terminal||rejected||cutoff){
    assert.equal(trace.filter(r=>r[0]!==null).length,s.trajectory_frames);
    assert.equal(trace.at(-1)[12],s.roam.known);
    assert.equal(trace.at(-1)[7],s.roam.near);
    assert.equal(trace.at(-1)[8],s.roam.plans);
  }
  if(terminal||stalled){
    assert.equal(s.capacity_wh,1000);
    assert.equal(s.initial_soc,1);
    if(current){
      assert.equal(s.collisions,0);
      assert.equal(s.verified_rejoins,0);
      assert.equal(cycles.length,0);
      assert.equal(s.roam.charges,0);
      assert.equal(s.roam.resumes,0);
      sources.push(s.hashes['observations.json'],s.hashes['actual.csv'],s.hashes['run.json']);
    }
    if(terminal)data.terminal=terminal;
    data.coverage={rooms:s.room_ids.length,targetRooms:33,upper:s.near_visible_upper,reachable:s.reachable};
  }
  const json=JSON.stringify(data);
  const bytes=id.startsWith('path-')?gzipSync(json,{level:6}):json;
  const parts=stalled?2:1;
  assert.ok(Math.ceil(bytes.length/parts)<=2*1024*1024,'replay part exceeds 2 MiB');
  console.log(id,bytes.length,createHash('sha256').update(bytes).digest('hex'));
  return bytes;
}
if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url){
  const ids=Object.keys(trials).filter(id=>!withCommands(id)||process.argv[3]);
  const packets=ids.map(pack);
  ids.forEach((id,i)=>{
    if(id==='path-j'){
      const mid=Math.ceil(packets[i].length/2);
      writeFileSync(new URL('../../site/survey/path-j-1.bin',import.meta.url),packets[i].subarray(0,mid));
      writeFileSync(new URL('../../site/survey/path-j-2.bin',import.meta.url),packets[i].subarray(mid));
      return;
    }
    const name=id+(id==='path-e'?'.bin':'.json');
    writeFileSync(new URL('../../site/survey/'+name,import.meta.url),packets[i]);
  });
}
