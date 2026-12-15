// SDD-144. Only reduced local estimates, grid cells, telemetry and scored events leave the run.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

// Retrospective pins for the retained metadata bytes. These runs did not sign the YAML.
const sharedOrigin='0a1399fbb72c27dbf6bb902f8e9d3a84ac20e3fd5ab1f04f303d0ab9b000fa36';
const trials={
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
  if(version==='3.0.6'){
    assert.equal(receipt?.provider_version,version,'receipt version');
    assert.equal(receipt.state,'BLOCKED','receipt state');
    for(const name of ['occupancy.yaml','occupancy.pgm','trace.csv']){
      assert.match(hashes?.[name]||'',/^[0-9a-f]{64}$/,name);
      assert.equal(receipt.hashes?.[name],hashes[name],name);
    }
  }
  const expected=version==='3.0.6'?hashes['occupancy.yaml']:hash;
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
  assert.equal(s.stop,'continuity_lost');
  assert.equal(s.held_frames,1);
  assert.equal(s.unmatched_tail,1);
  assert.equal(s.frames,11499);
  assert.equal(r.phase,'hold');
  assert.equal(+r.seq,s.frames-1);
  assert.equal(+r.t,s.frames/10);
  for(const k of ['x','y','z','yaw'])assert.equal(r[k],'',k);
  for(const k of ['lio_ns','registered','known','near','plans','points','revisions','vx','wz','charge']){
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

function pack(id) {
  const root=join(process.argv[2],id);
  const s=JSON.parse(readFileSync(join(root,'score.json')));
  assert.equal(s.run,id);
  assert.equal(s.profile,'field');
  assert.equal(s.task_state,'BLOCKED');
  assert.equal(s.coverage_pass,false);
  const terminalTrial=id==='atlas16';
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
  const version=JSON.parse(file('dispatch.json')).version;
  const sealed=version==='3.0.6';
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
  let terminal;
  if(terminalTrial){
    const world=readFileSync(join(root,'world','actual.csv'));
    assert.equal(createHash('sha256').update(world).digest('hex'),s.hashes['actual.csv'],'actual.csv');
    const [columns,...actual]=world.toString().trim().split(/\r?\n/);
    const record=(columns,line)=>{
      const fields=line.split(',');
      assert.equal(columns.length,fields.length);
      return Object.fromEntries(columns.map((name,i)=>[name,fields[i]]));
    };
    terminal=terminalHold(s,record(keys,rows.pop()),record(columns.split(','),actual.at(-1)));
  }
  const trace=rows.map((line,i)=>{
    const values=line.split(',');
    const r=Object.fromEntries(keys.map((k,j)=>[k,values[j]]));
    const phase=modes.indexOf(r.phase);
    assert.ok(phase>=0 && +r.seq===i && +r.t===(i+1)/10);
    function unit(name,k=1){
      assert.ok(r[name]!=='' && Number.isFinite(+r[name]),name);
      return Math.round(+r[name]*k);
    }
    const pose=phase===0?[null,null,null]:[unit('x',1000),unit('y',1000),unit('yaw',1000)];
    return [...pose,phase,unit('soc',10000),unit('current',100),unit('contact'),
      unit('near'),unit('plans'),unit('nf'),unit('nr'),unit('depth'),unit('known'),
      unit('goal_x',100),unit('goal_y',100),...(sealed?filteredCounts(r):[])];
  });
  const cycles=s.cycles.map(c=>[c.interrupt,c.first_current,c.resume,c.rejoin,c.new_near]);
  const sources=['occupancy.pgm','trace.csv'].map(k=>s.hashes[k]);
  if(sealed)sources.push(s.hashes['occupancy.yaml']);
  const data={id,sources,width:+width,height:+height,ox:+ox,oy:+oy,grid,trace,cycles,
    metres:s.metres,capacity:s.capacity_wh,xyP95:s.xy_p95_m,reason:s.stop,
    verified:s.verified_rejoins,docked:s.ended_docked,tail:s.unmatched_tail};
  if(terminal){
    assert.equal(trace.filter(r=>r[0]!==null).length,s.trajectory_frames);
    assert.equal(trace.at(-1)[12],s.roam.known);
    assert.equal(trace.at(-1)[7],s.roam.near);
    assert.equal(trace.at(-1)[8],s.roam.plans);
    assert.equal(s.capacity_wh,1000);
    assert.equal(s.initial_soc,1);
    data.terminal=terminal;
    data.coverage={rooms:s.room_ids.length,targetRooms:33,upper:s.near_visible_upper,reachable:s.reachable};
  }
  const bytes=JSON.stringify(data);
  console.log(id,bytes.length,createHash('sha256').update(bytes).digest('hex'));
  return bytes;
}
if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url){
  const ids=Object.keys(trials);
  const packets=ids.map(pack);
  ids.forEach((id,i)=>writeFileSync(new URL('../../site/survey/'+id+'.json',import.meta.url),packets[i]));
}
