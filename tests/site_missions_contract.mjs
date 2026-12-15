// SDD-141 AC-1 to AC-8. This test never opens a network or a motion interface.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
import {createHash} from 'node:crypto';

const root=new URL('../docs/site/missions/',import.meta.url);
const read=name=>readFileSync(new URL(name,root));
const json=name=>JSON.parse(read(name));
const digest=bytes=>createHash('sha256').update(bytes).digest('hex');
const receipts=json('../../evidence/sdd141/media.json'),data=json('mission.json');
const plans=json('decisions.json');
const approx=(a,b,tolerance)=>assert.ok(Number.isFinite(a)&&Math.abs(a-b)<=tolerance,a+' != '+b);
const chronology=(list,key)=>list.forEach((e,i)=>{
  assert.ok(key(e)>=0&&key(e)<=data.duration);
  if(i)assert.ok(key(e)>=key(list[i-1]));
});
function movie(path,frames,fps){
  const bytes=read(path);
  assert.equal(bytes.toString('ascii',4,8),'ftyp');
  const samples=bytes.indexOf('stsz'),clock=bytes.indexOf('mdhd'),location=bytes.indexOf('dref');
  assert.ok(bytes.indexOf('moov')<bytes.indexOf('mdat')&&samples>0&&clock>0&&location>0);
  assert.equal(bytes.readUInt32BE(location+20),1);
  assert.equal(bytes.readUInt32BE(samples+12),frames);
  approx(bytes.readUInt32BE(clock+20)/bytes.readUInt32BE(clock+16),frames/fps,.001);
}

test('relative telemetry and both videos come from the same verified run',()=>{
  assert.equal(data.schema,'edge.mission.replay.v1');
  assert.equal(receipts.run,'142');
  assert.equal(data.run,receipts.run);
  assert.deepEqual(data.summary,receipts.summary);
  assert.equal(receipts.files['mission.json'].sha256,'7425a62d86ddaec1ea77984eb71734d190ecf37e74a4a64f50615e862c7ed5b3');
  for(const [path,meta] of Object.entries(receipts.files)){
    const bytes=read(path);
    assert.equal(digest(bytes),meta.sha256,path);
    assert.equal(bytes.length,meta.bytes,path);
    if(path!=='mission.json')assert.deepEqual(data.files[path],meta);
  }
  for(const f of ['survey.mp4','camera.mp4'])movie(f,1260,5);
  movie('preview.mp4',252,12);
  assert.equal(data.joints.length,14);
  assert.equal(data.duration,251.7);
  assert.equal(data.summary.paired,2518);
  assert.equal(data.trail.length,data.summary.paired);
  assert.deepEqual(data.transits.map(p=>p.building+'/'+p.direction),['G8/out','G4/in','G4/out','G8/in']);
  assert.equal(data.outage.denied,20);
  assert.equal(data.outage.duration,4);
  assert.equal(data.scans.length,data.trail.length);
  for(const rows of [data.trail,data.scans])chronology(rows,a=>a[0]);
  const errors=[];
  for(const [i,[t,x,y,yaw,mode,error,distance,speed,tx,ty]] of data.trail.entries()){
    assert.equal(Buffer.from(data.scans[i][1],'base64').length,720);
    approx(t,data.scans[i][0],.11);
    assert.ok([x,y,yaw,tx,ty,speed,distance].every(Number.isFinite)&&mode.length>0);
    approx(Math.hypot(x-tx,y-ty),error,.00002);
    errors.push(error);
  }
  approx(Math.max(...errors),data.summary.peakM,.00001);
  approx(data.trail.at(-1)[6],data.summary.distanceM,.001);
});

test('1 Hz aligned snapshots exhaust the relative cloud without future points',()=>{
  const bytes=read('cloud.bin');
  let count=0,rgb=0;
  assert.equal(data.frames.length,252);
  for(const [index,f] of data.frames.entries()){
    assert.equal(f.offset,count);
    assert.equal(f.t,index+.5);
    assert.ok(f.sample<=f.t&&f.t-f.sample<.15&&f.count>0);
    let colors=0;
    for(let i=count*10;i<(count+f.count)*10;i+=10){
      assert.ok(Math.abs(bytes.readInt16LE(i))<5000&&Math.abs(bytes.readInt16LE(i+2))<5000);
      assert.ok(bytes[i+9]<=1);
      colors+=bytes[i+9];
    }
    assert.equal(colors,f.rgb);
    count+=f.count;rgb+=f.rgb;
  }
  assert.equal(count,data.summary.cloudPoints);assert.equal(rgb,280771);assert.equal(bytes.length,count*10);
});

test('ROAM decisions, recovery and model replay cannot be mixed with another task',()=>{
  chronology(data.events,e=>e.t);
  const events=kind=>data.events.filter(e=>e.kind===kind);
  assert.equal(plans.run,receipts.run);
  assert.equal(plans.missionSHA256,receipts.files['mission.json'].sha256);
  assert.equal(plans.journalSHA256,'1878d3a6ebf08394741e70dd92dcf61cd9832b1e34544585a93b60a4e5b7f48a');
  assert.equal(plans.decisions.length,11);
  assert.equal(events('plan').length,11);
  assert.equal(new Set(plans.decisions.map(d=>d.key)).size,11);
  for(const [i,p] of plans.decisions.entries()){
    const e=events('plan')[i];
    assert.deepEqual([p.op,p.source,p.t],[e.op,e.source,e.t]);
    assert.ok(p.scanAgeMs<=450&&p.scanAgeMs>=0&&p.planningMs>=0);
    if(i)assert.ok(p.revision>plans.decisions[i-1].revision);
    const [x,y]=e.path.at(-1);
    approx(Math.hypot(x-e.goal[0],y-e.goal[1]),0,.00002);
  }
  assert.deepEqual(plans.decisions.slice(0,6).map(r=>r.unknown),[348,305,352,225,220,208]);
  assert.equal(events('blocked').length,2);
  for(const block of events('blocked')){
    const next=data.events[data.events.indexOf(block)+1];
    assert.equal(next.op,block.op);
    assert.equal(next.source,'roam_global');
    assert.equal(block.crop.length,21);
    assert.ok(block.crop.every(r=>/^[.#R?]{21}$/.test(r)));
    assert.equal(block.crop[10][10],'R');
    const d=block.diagnosis;
    assert.ok(d.offline&&!d.eligible&&d.latencyMs>d.windowMs);
  }
  assert.equal(events('restart').length,1);
  assert.deepEqual(events('finish').map(e=>e.state),['SUCCEEDED','SUCCEEDED']);
  const page=read('index.html').toString();
  assert.match(page,/仿真重渲染/);assert.match(page,/离线/);
  assert.doesNotMatch(page,/office|\/cmd_vel|websocket|实机采集/i);
  assert.ok(!existsSync(new URL('../player/media/office.mp4',root)));
});

test('endurance uses its own local trial and includes the failed attempts in the report',()=>{
  const movieInfo=receipts.longMovie;
  const {runs,learning142}=json('../../evidence/sdd141/summary.json');
  assert.deepEqual(runs.map(r=>r.id),[141,142,143,144,145,146]);
  assert.equal(new Set(runs.map(r=>r.scene)).size,1);
  for(const r of runs){
    assert.equal(r.passed,Object.values(r.checks).every(Boolean));
    assert.equal(r.local.simulationNetwork,'none');
    assert.ok(r.local.loopback);
  }
  assert.deepEqual(runs.filter(r=>r.passed).map(r=>r.id),[142,143,146]);
  assert.equal(runs[1].hashes['edge/survey.jsonl'],plans.journalSHA256);
  assert.equal(runs[1].hashes['sim/world.csv'],receipts.truthSHA256);
  assert.deepEqual([learning142.pairs,learning142.hits,learning142.fallback],[15,6,9]);
  const long=runs.find(r=>String(r.id)===movieInfo.run);
  assert.deepEqual(json('endurance.json'),long);
  assert.ok(long.chapters.some(e=>e.kind==='replan'));
  assert.ok(long.chapters.some(e=>e.kind==='restart'));
  assert.ok(long.local.exclusive&&long.local.model==='qwen2.5:1.5b'&&long.passed);
  assert.equal(long.laps,7);assert.equal(long.visits,16);
  assert.ok(long.diagnoses.length&&long.recoveryDelayS.length);
  assert.equal(long.hashes['sim/world.csv'],movieInfo.truthSHA256);
  assert.equal(long.archives.navigation.dispatched,15);
  assert.ok(long.archives.navigation.events>4096);
  assert.equal(digest(read('endurance.mp4')),movieInfo.files['survey.mp4'].sha256);
  movie('endurance.mp4',movieInfo.videoFrames,movieInfo.fps);
});
