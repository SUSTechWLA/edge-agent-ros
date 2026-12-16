// SDD-143. Independent reader for the public estimate, sensor clock and first returns.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {readGridOrigin,filteredCounts,terminalHold,cloudHold,control,rejection,budgetCut,pendingResume,repeatInputs} from '../docs/site-src/survey/export-raw.mjs';
import {gunzipSync} from 'node:zlib';

const root=new URL('../docs/site/survey/',import.meta.url);
const asset=f=>readFileSync(new URL(f,root));
const sha=b=>createHash('sha256').update(b).digest('hex');
const file=asset('manifest.json'),manifest=JSON.parse(file);
const {count,totalM,duration,globalPoints,localPoints,field,step,rooms,cell,charges}=manifest;
function decode(name){
  const meta=manifest.files[name],raw=asset(name);
  assert.equal(raw.length,meta.bytes);
  assert.equal(sha(raw),meta.sha256);
  const data=gunzipSync(raw,{maxOutputLength:100*1024*1024});
  assert.equal(data.length,meta.rawBytes);
  return data;
}
const a=decode('trace.bin'),stride=64;
const position=p=>[a.readInt16LE(p+60),a.readInt16LE(p+62)];
const soc=p=>a.readUInt16LE(p+46)/100;
test('only one sealed survey bundle and relative coordinates are sent to the browser',()=>{
  assert.ok(asset('survey.js').includes(sha(file)));
  assert.equal(manifest.schema,'edge.survey.display.v2');
  assert.deepEqual(Object.keys(manifest.files).sort(),['cloud.bin','trace.bin']);
  assert.doesNotMatch(String(file),/\.las|\.glb|[a-z]:[\\/]|https?:\/\/|planar/i);
  assert.deepEqual(Object.keys(manifest.sources).sort(),['audit','frames','labels','trace']);
  for(const digest of Object.values(manifest.sources))assert.match(digest,/^[0-9a-f]{64}$/);
  assert.ok(count>10000&&totalM>10000&&duration>totalM);
  assert.ok(field.reachable<=field.total&&field.near<=field.seen&&field.seen<=field.reachable);
  assert.ok(field.visited>0&&field.visited<=field.near);
  assert.equal(field.seen,field.reachable);
  assert.equal(field.near,field.reachable);
  assert.equal(field.reachable,13831090);
  assert.equal(Object.keys(rooms).length,34);
  assert.equal(step,.1);
});
test('displayed positions stay on a continuous route and cover the verified floors',()=>{
  assert.equal(a.length,count*stride);
  let m=0,t=0,x=0,y=0,free=0,near=0,crossed=0,lastRoom=0;
  const passed=new Set(),phases=new Set(),visited=new Set();
  for(let j=0;j<count;j++){
    const p=j*stride,elapsed=a.readDoubleLE(p),d=a.readDoubleLE(p+8),[u,v]=position(p);
    const room=a[p+30],phase=a[p+31],f=a.readUInt32LE(p+32),n=a.readUInt32LE(p+36);
    assert.ok(Number.isFinite(a.readFloatLE(p+24)));
    assert.ok(j?elapsed>t&&d>=m:elapsed===0&&d===0);
    assert.ok(u===x||v===y);
    const residual=Math.hypot(a.readFloatLE(p+16)-u*step,a.readFloatLE(p+20)-v*step);
    assert.ok(Math.abs(residual-a.readFloatLE(p+48))<.0001);
    const delta=(u-x)+8192*(v-y),dir=(x===u?8192:1)*Math.sign(delta);
    for(let k=0;k!==delta;k+=dir)visited.add(x+8192*y+k);
    assert.ok(Math.abs((Math.abs(u-x)+Math.abs(v-y))*step-(d-m))<.001);
    assert.ok((phase===5||j===0)===(d===m));
    assert.ok(f>=free&&n>=near&&n<=f);
    if(room){assert.ok(rooms[room]);passed.add(room)}
    crossed+=Number(room!==lastRoom);lastRoom=room;
    phases.add(phase);t=elapsed;m=d;x=u;y=v;free=f;near=n;
    visited.add(x+8192*y);
  }
  assert.ok(!x&&!y);
  assert.equal(visited.size,field.visited);
  assert.equal(crossed,field.crossings);
  assert.equal(passed.size,field.rooms);
  assert.equal(passed.size,33);
  assert.equal(passed.has(5),false);
  assert.equal(m,totalM);assert.equal(t,duration);
  assert.equal(free,field.seen);
  assert.equal(near,field.near);
  assert.deepEqual(phases,new Set([0,1,2,3,4,5,6]));
});
test('every return to charge has stationary observations, energy gain and a subsequent resumption',()=>{
  let stage=0,repeats=0,target,previousPhase=0,checkpoint;
  for(let p=0;p<a.length;p+=stride){
    const phase=a[p+31],power=soc(p);
    assert.ok(power>=10&&power<=100);
    if(phase===4&&previousPhase!==4){
      assert.equal(stage,0);
      target=position(p-stride);stage=4;
    }
    if(phase===5){
      assert.ok(stage===4||stage===5);
      if(stage===4)checkpoint=a.readUInt32LE(p-stride+36);
      assert.ok(position(p).every(v=>!v)&&position(p-stride).every(v=>!v));
      assert.equal(a.readUInt32LE(p+36),checkpoint);
      assert.equal(a[p+44],5);
      assert.ok(power>soc(p-stride));
      // The times are rounded float32 sensor stamps, including during stationary charging.
      const t=a.readDoubleLE(p),previous=a.readDoubleLE(p-stride);
      const halfUlp=v=>2**(Math.floor(Math.log2(v))-24);
      assert.ok(Math.abs(t-previous-120)<=halfUlp(t)+halfUlp(previous)+.00001);
      stage=5;
    }else if(p)assert.ok(power<=soc(p-stride));
    if(phase===6&&previousPhase!==6){
      assert.equal(stage,5);
      assert.ok(soc(p-stride)>=94);
      assert.ok(a.readUInt32LE(p+36)>=checkpoint);
      stage=6;repeats++;
    }
    if(stage===6&&phase!==6){
      assert.deepEqual(position(p-stride),target);stage=0;
    }
    previousPhase=phase;
  }
  assert.equal(stage,0);
  assert.equal(repeats,charges);
  assert.ok(repeats>1);
});
test('semantic revisions, station labels and independent horizontal errors match the recorded estimates',()=>{
  let revision=0,squared=0,peak=0;
  const classes=new Set(),tiles=new Map();
  for(let p=0;p<a.length;p+=stride){
    const rev=a.readUInt32LE(p+40),label=a[p+44],err=a.readFloatLE(p+48);
    assert.ok(rev===revision||rev===revision+1);
    const tile=Math.round(a.readFloatLE(p+16))+','+Math.round(a.readFloatLE(p+20));
    if(rev!==revision){
      assert.ok(label&&tiles.get(tile)!==label);
      tiles.set(tile,label);
    }
    assert.equal(tiles.get(tile)||0,label);
    assert.ok(err>=0&&Number.isFinite(err));
    classes.add(label);
    squared+=err**2;peak=Math.max(err,peak);
    revision=rev;
  }
  assert.equal(revision,manifest.revision);assert.equal(tiles.size,manifest.tiles);
  assert.ok(revision>0);
  assert.deepEqual(classes,new Set([0,1,2,3,4,5]));
  assert.ok(Math.abs(peak-manifest.peakError)<.0001);
  assert.ok(Math.abs(Math.sqrt(squared/count)-manifest.ate)<.0001);
});
test('each displayed point is bounded by the sensor range at the first assigned station',()=>{
  const b=decode('cloud.bin');
  assert.equal(b.length,9*(globalPoints+localPoints));
  assert.ok(globalPoints<=manifest.cloudPoints&&manifest.cloudPoints<=manifest.hits3d);
  assert.ok(manifest.hits3d<=manifest.rays3d&&manifest.rays3d===512*count);
  let g=0,l=0;
  for(let i=0;i<count;i++){
    const p=i*stride,x=a.readFloatLE(p+16),y=a.readFloatLE(p+20),z=a.readFloatLE(p+24)+manifest.sensorHeight;
    const global=a.readUInt32LE(p+52),local=a.readUInt32LE(p+56);
    assert.ok(global>=g&&local>=l&&global<=globalPoints&&local<=localPoints);
    assert.equal(local-l,8);
    const limit=(manifest.rangeM+2*cell)**2;
    function check(start,end){
      for(let k=start*9;k<end*9;k+=9){
        const dx=b.readInt16LE(k)*cell-x,dy=b.readInt16LE(k+2)*cell-y,dz=b.readInt16LE(k+4)*cell-z;
        assert.ok(dx*dx+dy*dy+dz*dz<=limit,'future or out of range at '+i);
      }
    }
    check(g,global);check(globalPoints+l,globalPoints+local);
    g=global;l=local;
  }
  assert.equal(g,globalPoints);assert.equal(l,localPoints);
});
test('page exposes observation provenance and individual energy events',()=>{
  const doc=asset('index.html').toString();
  for(const key of ['start','indoor','near','dock','charge','resume','return','finish'])assert.ok(doc.includes('data-at="'+key+'"'));
  assert.doesNotMatch(doc,/planar|等里程|理想位姿|SDD-142/);
  assert.match(doc,/室内为仿真补建/);
  assert.match(doc,/估计位姿/);
  assert.match(doc,/仿真时间/);
});
test('local poster and 20 second preview are usable without WebGL',()=>{
  const clip=asset('preview.mp4'),poster=asset('preview.webp');
  // Pin this reviewed recording to its input. The retired movie also had 240 frames.
  assert.deepEqual([sha(file),sha(clip),sha(poster)],[
    '24230c871c28d35b40a5e27fe479bdad790f202e1081b7146718aa4187ee1ba1',
    'f6fdc4ea424f9718bd187f5eaac9d5fe454681eccdf09f123cd5d06db897942b',
    '114b30bedcd6419235b4f9d19304cb425ec623c27d7db32684a652c65702ee0b'
  ]);
  assert.equal(poster.toString('ascii',8,12),'WEBP');
  assert.equal(clip.toString('ascii',4,8),'ftyp');
  const p=clip.indexOf('stsz'),h=clip.indexOf('mdhd');
  assert.ok(p>0&&p<clip.indexOf('mdat')&&h>0);
  assert.equal(clip.readUInt32BE(p+12),240);
  assert.equal(clip.readUInt32BE(h+20)/clip.readUInt32BE(h+16),20);
  assert.match(asset('index.html').toString(),/preview\.mp4/);
});

// SDD-144 AC-5. A recharge alone must never be counted as successful exploration.
const splitPath=()=>Buffer.concat([asset('path-j-1.bin'),asset('path-j-2.bin')]);
test('raw sensor playback preserves sealed trials and distinguishes stopped runs',()=>{
  const js=asset('raw.js').toString(),html=asset('raw.html').toString();
  assert.match(html,/全园未通过/);
  assert.match(html,/dock-g 六轮中五轮有效.*缺少下一帧零速回执/);
  assert.doesNotMatch(html,/value="dock-g"|run=dock-g/);
  assert.match(html,/终局占据图/);
  assert.match(asset('index.html').toString(),/简化仿真/);
  for(const [id,frames,reason,gains] of [
    ['path-j',75606,'!coverage_stalled',[]],
    ['path-e',40783,'continuity_lost',[]],
    ['dock-o',8128,'!range_limited_at_dock',[1950,1704,505,258,121,197,68,7,168,0]],
    ['dock-j',4500,'frame_budget',[939,215,157,60,6,17]],
    ['dock-k',4500,'frame_budget',[948,150,144,75,18]],
    ['dock-extended',2741,'!range_limited_at_dock',[954,424,0]],
    ['dock-i',3320,'!range_limited_at_dock',[935,385,4,0]],
    ['dock-h',1766,'!range_limited_at_dock',[947,0]],
    ['dock-e',3369,'!range_limited_at_dock',[982,120,286,0]],
    ['dock-f',3259,'!no_progress',[935,385,4,0]],
    ['dock-c',2543,'!range_limited_at_dock',[1081,292,0]],
    ['dock-d',2523,'!range_limited_at_dock',[926,97,0]],
    ['cycle33',2397,'!range_limited_at_dock',[924,1,0]],
    ['cycle30',1811,'!return_reserve',[1077,287]],
    ['cycle31',263,'missing_critical_receipt',[]],
    ['cycle32',1827,'!return_reserve',[1067,280]],
    ['cycle26',2104,'!range_limited_at_dock',[1326,0]],
    ['cycle27',2017,'!range_limited_at_dock',[1307,0]],
    ['cycle16',2139,'!range_limited_at_dock',[1301,0]],
    ['cycle17',2098,'!range_limited_at_dock',[1256,0]],
    ['cycle18',528,'missing_critical_receipt',[]],
    ['cycle19',2192,'!range_limited_at_dock',[1274,0]],
    ['atlas10',16976,'!invalid_pose_time_or_energy',[]],
    ['atlas11',10470,'!no_progress',[]],
    ['atlas16',11498,'continuity_lost',[]]
  ]){
    const split=id==='path-j',full=split||id==='path-e';
    const bytes=split?splitPath():asset(id+(full?'.bin':'.json'));
    const d=JSON.parse(full?gunzipSync(bytes,{maxOutputLength:(split?10:5)*1024*1024}):bytes);
    const motion=full||id.startsWith('dock-');
    assert.ok(js.includes((motion?"'"+id+"'":id)+":'"+sha(bytes)+"'"));
    assert.ok(html.includes('value="'+id+'"'));
    assert.equal(d.id,id);
    assert.equal(d.trace.length,frames);
    assert.equal(d.reason,reason);
    assert.equal(d.tail,1);
    assert.deepEqual(d.cycles.map(c=>c[4]),gains);
    assert.equal(d.verified,gains.filter(n=>n>0).length);
    if(gains.length)assert.equal(d.docked,reason==='!range_limited_at_dock');
    const filtered=motion||id.startsWith('cycle3')||id==='atlas16';
    assert.equal(d.sources.length,full||reason==='frame_budget'||id==='dock-extended'||id==='dock-o'?6:motion?5:filtered?3:2);
    if(split){
      assert.deepEqual(Object.keys(d).sort(),['capacity','coverage','cycles','docked','grid','height','id',
        'metres','ox','oy','reason','rejection','sources','tail','trace','verified','width','xyP95','zP95']);
      assert.ok(d.sources.every(hash=>/^[a-f0-9]{64}$/.test(hash)));
      assert.equal(d.trace.filter(r=>r[0]!==null).length,75576);
      assert.equal(d.trace.at(-1)[7],218944);
      assert.equal(d.trace.at(-1)[3],9);
      assert.deepEqual(d.trace.at(-1).slice(18),[0,0]);
      assert.equal(d.capacity,1000);
      assert.equal(d.metres,1745.0634);
      assert.equal(d.xyP95,.337783);
      assert.equal(d.zP95,.954857);
      assert.deepEqual(d.coverage,{rooms:0,targetRooms:33,upper:224927,reachable:13831090});
      assert.deepEqual(d.rejection,{seq:75605,ackSeq:75606,wheels:[.26,1.75]});
      const retreat=d.trace.slice(74705,75605);
      assert.equal(retreat.length,900);
      assert.ok(retreat.every(r=>r[3]===7));
      assert.equal(retreat.at(-1)[7]-retreat[0][7],11);
      const offsets=retreat.map(p=>Math.hypot(p[0]-retreat[0][0],p[1]-retreat[0][1]));
      assert.ok(Math.abs(Math.max(...offsets)-1114.7)<1.5&&Math.abs(offsets.at(-1)-924.3)<1.5);
    }else if(full){
      assert.equal(d.trace.at(-1)[7],125456);
      assert.equal(d.trace.filter(r=>r[0]!==null).length,40753);
      assert.equal(d.trace.at(-1)[3],2);
      assert.equal(d.terminal.seq,frames);
      assert.equal(d.terminal.ackSeq,frames+1);
      assert.equal(d.capacity,1000);
      assert.equal(d.metres,888.986);
      assert.equal(d.xyP95,.048288);
      assert.deepEqual(d.coverage,{rooms:0,targetRooms:33,upper:128544,reachable:13831090});
      assert.deepEqual(Object.keys(d).sort(),['capacity','coverage','cycles','docked','grid','height','id',
        'metres','ox','oy','reason','sources','tail','terminal','trace','verified','width','xyP95']);
      assert.ok(d.sources.every(hash=>/^[a-f0-9]{64}$/.test(hash)));
    }else if(motion){
      const expected={seq:frames-1,ackSeq:frames};
      if(reason==='frame_budget'){
        const pending=id==='dock-k';
        assert.deepEqual(d.cutoff,{...expected,wheels:pending?[5.24,5.25]:[4.54,4.6000000000000005]});
        assert.equal(d.rejection,undefined);
        assert.equal(d.trace.at(-1)[3],pending?5:2);
        assert.equal(!!d.return_pending,pending);
      }else{
        if(!['dock-c','dock-d'].includes(id))expected.wheels=id==='dock-f'?[.75,-.75]:[0,0];
        assert.deepEqual(d.rejection,expected);
        assert.equal(d.cutoff,undefined);
        assert.equal(d.trace.at(-1)[3],9);
      }
      assert.equal(d.trace.at(-1)[6],+d.docked);
      assert.deepEqual(d.trace.at(-1).slice(18),[0,0]);
      assert.equal(d.trace.filter(r=>r[3]===9).length,reason==='frame_budget'?0:1);
      assert.deepEqual(d.trace[58].slice(18),({
        'dock-c':[410,262],'dock-d':[421,221],'dock-e':[410,262],'dock-f':[421,221],'dock-h':[410,263],'dock-i':[421,221],'dock-j':[420,226],
        'dock-o':[421,221],'dock-k':[410,261],'dock-extended':[421,221]
      })[id]);
      assert.ok(d.trace.some(r=>r[19]<0));
      assert.ok(d.trace.some(r=>r[19]>0));
      assert.equal(d.cycles.length,gains.length);
      assert.ok(d.trace[d.cycles[0][2]][4]>=9400);
      if(id==='dock-o'){
        assert.deepEqual(d.cycles.map(c=>d.trace[c[2]][4]),[9409,9422,9427,9922,9913,9900,9922,9407,9916,9926]);
        assert.equal(d.cycles[9][3],7860);
        assert.equal(d.trace[7860][3],2);
        assert.equal(d.trace[7861][3],3);
        assert.equal(d.trace.at(-1)[7],6092);
      }else for(const c of d.cycles.slice(1))assert.ok(d.trace[c[2]][4]>=9900);
      assert.equal(d.verified,reason==='frame_budget'?gains.length:gains.length-1);
      if(['dock-f','dock-i','dock-extended'].includes(id)){
        const last=d.cycles.at(-1)[3];
        assert.equal(d.trace[last][3],3);
        assert.equal(d.trace.slice(last).some(r=>r[3]===2),false);
      }
    }else assert.ok(!d.rejection);
    const cells=[0,0,0];
    for(const n of d.grid)cells[n%3]+=Math.floor(n/3);
    assert.equal(cells[0]+cells[1]+cells[2],d.width*d.height);
    assert.equal(cells[1]+cells[2],d.trace.at(-1)[12]);
    // The first 30 rows precede pose estimation. Never draw a world pose as a substitute.
    for(const [i,row] of d.trace.entries()){
      assert.equal(row.length,motion?20:filtered?18:15);
      if(motion){
        assert.ok(Math.abs(row[18])<=500&&Math.abs(row[19])<=600);
        if(row[3]===4)assert.deepEqual(row.slice(18),[0,0]);
      }
      if(filtered){
        assert.ok(row[15]>=100&&row[15]<=row[9]);
        assert.ok(row[16]>=100&&row[16]<=row[10]);
        assert.ok(row[17]>=1&&row[17]<=Math.min(19200,row[11]));
      }
      assert.ok(row.slice(3).every(Number.isSafeInteger));
      assert.ok(row[4]>=0&&row[4]<=10000);
      const [x,y]=row;
      if(i<30)assert.deepEqual(row.slice(0,3),[null,null,null]);
      else{
        assert.ok(row.slice(0,3).every(Number.isSafeInteger));
        assert.ok(x/1000>=d.ox&&x/1000<=d.ox+d.width/10);
        assert.ok(y/1000>=d.oy&&y/1000<=d.oy+d.height/10);
      }
    }
    for(const [interrupt,current,resume,rejoin,gain] of d.cycles){
      assert.ok(interrupt<current&&current<resume&&resume<rejoin);
      assert.equal(d.trace[interrupt][3],3);
      for(let i=current;i<=resume;i++){
        const row=d.trace[i];
        assert.ok(row[5]>0&&row[6]===1&&row[4]>d.trace[i-1][4]);
      }
      assert.equal(d.trace[resume][3],5);
      let last=rejoin;
      for(let i=rejoin;i<d.trace.length&&d.trace[i][3]!==3;i++){
        if(d.trace[i][3]===2)last=i;
      }
      assert.equal(d.trace[last][7]-d.trace[rejoin][7],gain);
    }
  }
});

test('each survey binds its retained YAML to the trial, including a one-cell origin shift',()=>{
  for(const id of ['cycle26','cycle27','cycle16','cycle17','cycle18','cycle19','atlas10','atlas11']){
    const {ox,oy}=JSON.parse(asset(id+'.json'));
    const version=/^cycle2/.test(id)?'3.0.4':'3.0.0';
    const yaml=x=>Buffer.from(['image: occupancy.pgm','resolution: 0.1',
      'origin: ['+x+', '+oy+', 0]','negate: 0','occupied_thresh: 0.65',
      'free_thresh: 0.196','mode: trinary',''].join('\n'));
    assert.deepEqual(readGridOrigin(id,version,yaml(ox)),[ox,oy]);
    assert.throws(()=>readGridOrigin(id,version,yaml((ox+0.1).toFixed(2))),/occupancy\.yaml/);
    assert.throws(()=>readGridOrigin(id,'3.0.2',yaml(ox)),/dispatch version/);
  }
});

test('sealed runs require run-time receipts for the grid, YAML and paired trace',()=>{
  for(const id of ['path-j','dock-o','path-e','dock-j','dock-k','dock-extended','dock-i','dock-h','dock-e','dock-f','dock-c','dock-d','cycle30','cycle31','cycle32','cycle33','atlas16']){
    const {ox,oy,sources}=JSON.parse(id==='path-j'?gunzipSync(splitPath(),{maxOutputLength:10*1024*1024}):id==='path-e'?gunzipSync(asset(id+'.bin'),{maxOutputLength:5*1024*1024}):asset(id+'.json'));
    const version={
      'dock-c':'3.1.1','dock-d':'3.1.1','dock-e':'3.1.2','dock-f':'3.1.2',
      'dock-h':'3.1.3','dock-i':'3.1.4','dock-j':'3.1.5','dock-k':'3.1.5','dock-extended':'3.1.5','path-e':'3.1.5','path-j':'3.1.11','dock-o':'3.1.10'
    }[id]||'3.0.6';
    const yaml=Buffer.from(['image: occupancy.pgm','resolution: 0.1',
      'origin: ['+ox+', '+oy+', 0]','negate: 0','occupied_thresh: 0.65',
      'free_thresh: 0.196','mode: trinary',''].join('\n'));
    const hashes={'occupancy.pgm':sources[0],'trace.csv':sources[1],'occupancy.yaml':sources[2]};
    const receipt={provider_version:version,state:'BLOCKED',hashes};
    assert.deepEqual(readGridOrigin(id,version,yaml,hashes,receipt),[ox,oy]);
    assert.throws(()=>readGridOrigin(id,version,yaml,hashes),/receipt version/);
    assert.throws(()=>readGridOrigin(id,'3.0.4',yaml,hashes,receipt),/dispatch version/);
    const moved=Buffer.from(yaml.toString().replace(String(ox),String(ox+0.1)));
    assert.throws(()=>readGridOrigin(id,version,moved,hashes,receipt),/occupancy\.yaml/);
    for(const name of Object.keys(hashes)){
      const corrupt={...hashes,[name]:'a'.repeat(64)};
      assert.throws(()=>readGridOrigin(id,version,yaml,hashes,{...receipt,hashes:corrupt}));
      assert.throws(()=>readGridOrigin(id,version,yaml,corrupt,receipt));
    }
  }
});

test('filtered observation counts reject missing, inconsistent and unbounded values',()=>{
  const r={nf:'112',nr:'175',depth:'20000',nf_usable:'100',nr_usable:'175',depth_sampled:'19200'};
  assert.deepEqual(filteredCounts(r),[100,175,19200]);
  for(const bad of [{nf_usable:'113'},{nr_usable:'99'},{depth_sampled:'19201'},
    {nf_usable:''},{nr_usable:'100.7'},{depth_sampled:'0'},{depth:'19000'}]){
    assert.throws(()=>filteredCounts({...r,...bad}));
  }
});

test('atlas16 keeps a strictly checked zero-command event outside the usable trajectory',()=>{
  const d=JSON.parse(asset('atlas16.json'));
  assert.deepEqual(d.coverage,{rooms:1,targetRooms:33,upper:25172,reachable:13831090});
  assert.equal(d.capacity,1000);
  assert.equal(d.trace.length,d.terminal.seq);
  assert.equal(d.trace.filter(r=>r[0]!==null).length,11468);
  assert.equal(d.trace.at(-1)[7],24701);
  const score={run:d.id,stop:d.reason,held_frames:1,frames:11499,unmatched_tail:d.tail};
  const row={seq:'11498',t:'1149.9',phase:'hold',x:'',y:'',z:'',yaw:'',
    lio_ns:'0',registered:'0',known:'0',near:'0',plans:'0',points:'0',revisions:'0',
    vx:'0',wz:'0',charge:'0',soc:'0.9330830555551172',current:'-8.75',contact:'0',
    nf:'12742',nr:'10862',depth:'139250',nf_usable:'10929',nr_usable:'10862',depth_sampled:'8725'};
  const ack={seq:'11499',vx:'0',wz:'0',charge:'0'};
  assert.deepEqual(terminalHold(score,row,ack),d.terminal);
  assert.deepEqual(d.terminal.command,[0,0]);
  for(const k of [0,1,2,7,8,12,13,14])assert.equal(d.terminal.sample[k],null);
  for(const bad of [{seq:'11497'},{x:'0'},{registered:'1'},{known:'123729'},{vx:'0.1'},{wz:''},{charge:'1'}]){
    assert.throws(()=>terminalHold(score,{...row,...bad},ack));
  }
  for(const bad of [{seq:'11498'},{vx:'0.1'},{wz:'0.1'},{charge:'1'}]){
    assert.throws(()=>terminalHold(score,row,{...ack,...bad}));
  }
  for(const bad of [{run:'atlas11'},{held_frames:2},{stop:'!no_progress'},{unmatched_tail:0}]){
    assert.throws(()=>terminalHold({...score,...bad},row,ack));
  }
});

test('paired commands, a blocked plan and an independent zero request receipt',()=>{
  const move={seq:'58',phase:'explore',vx:'.410057254534477',wz:'.2622852954957124',charge:'0'};
  const ack={...move,seq:'59',wz:'.262285295495712'};
  assert.deepEqual(control(move,ack),[410,262]);
  for(const bad of [{seq:'58'},{vx:''},{wz:'nan'},{wz:'-.26'},{charge:'1'}]){
    assert.throws(()=>control(move,{...ack,...bad}));
  }
  for(const bad of [{vx:'.51'},{wz:'-.61'},{charge:'1'},{phase:'charge',charge:'1'}]){
    assert.throws(()=>control({...move,...bad},{...ack,...bad}));
  }
  const d=JSON.parse(asset('dock-c.json'));
  const score={frames:2543,stop:d.reason,held_frames:0,unmatched_tail:1};
  const row={seq:'2542',t:'254.3',x:'-.002',y:'.065',z:'.001',yaw:'-1.555',
    soc:'.422333',registered:'11586',lio_ns:'1254299989998',phase:'rejected',vx:'0',wz:'0',charge:'0'};
  const end={seq:'2543',t:'254.4',soc:'.422111',current:'-1.67',vx:'0',wz:'0',charge:'0'};
  const status={stop:d.reason,phase:'rejected',rejection:{seq:2542,reason:d.reason,lio_ns:+row.lio_ns},
    stop_request:{seq:2543,acknowledged:true}};
  assert.deepEqual(rejection(score,row,end,status),d.rejection);
  const stop={...status.stop_request,left:.75,right:-.75};
  const signed={...score,stop_request:stop};
  const config={budget:2543,seed:143},cutScore={...signed,seed:143,stop:'frame_budget'};
  const spent={phase:'resume',stop:cutScore.stop,stop_request:stop};
  const last={...row,phase:'resume'};
  assert.deepEqual(budgetCut(cutScore,last,end,spent,config),{...d.rejection,wheels:[.75,-.75]});
  assert.throws(()=>budgetCut(cutScore,row,end,spent,config));
  assert.throws(()=>budgetCut(cutScore,last,end,status,config));
  assert.throws(()=>budgetCut(cutScore,last,{...end,wz:'0.000001'},spent,config));
  assert.throws(()=>budgetCut(cutScore,last,end,spent,{...config,budget:2544}));
  assert.throws(()=>budgetCut(cutScore,last,end,spent,{...config,seed:3197}));
  assert.throws(()=>budgetCut(cutScore,last,end,{...spent,rejection:status.rejection},config));
  assert.deepEqual(rejection(signed,row,end,{...status,stop_request:stop}).wheels,[.75,-.75]);
  assert.throws(()=>rejection(signed,row,end,status));
  for(const bad of [{left:'0'},{right:13},{left:NaN}]){
    const b={stop_request:{...stop,...bad}};
    assert.throws(()=>rejection({...signed,...b},row,end,{...status,...b}));
  }
  for(const bad of [{seq:'2541'},{phase:'hold'},{registered:'0'},{x:''},{z:'nan'},
    {lio_ns:'1254100000000'},{charge:'1'},{vx:'1e-13'},{wz:'1e-13'}]){
    assert.throws(()=>rejection(score,{...row,...bad},end,status));
  }
  for(const bad of [{seq:'2542'},{t:'254.3'},{current:'1e-13'},{soc:'.43'},{vx:'1e-13'},{wz:'1e-13'},{charge:'1'}]){
    assert.throws(()=>rejection(score,row,{...end,...bad},status));
  }
  for(const bad of [{stop_request:{seq:2543,acknowledged:false}},{stop_request:{seq:2542,acknowledged:true}},
    {rejection:{...status.rejection,reason:'other'}},{stop:'other'},{phase:'hold'}]){
    assert.throws(()=>rejection(score,row,end,{...status,...bad}));
  }
});

test('same-seed repeat remains visible and pins the two changed run settings',()=>{
  const html=asset('raw.html').toString();
  assert.match(html,/class="repeat".*dock-j 有效续扫 6 次.*dock-extended 仅 2 次.*尚未稳定复现/);
  const hashes=Object.fromEntries(Array.from({length:32},(_,i)=>[String(i),'d'.repeat(64)]));
  const a={budget:4500,seed:143,continuous:false,hashes};
  const b={...a,budget:18000,continuous:true};
  repeatInputs(a,b);
  for(const bad of [{budget:4500},{continuous:false},{seed:3197},{hashes:{...hashes,0:'e'.repeat(64)}}]){
    assert.throws(()=>repeatInputs(a,{...b,...bad}));
  }
});

test('sixth charge in dock-k is real but the return to exploration is still pending',()=>{
  const d=JSON.parse(asset('dock-k.json'));
  const last=d.cycles.at(-1)[3];
  assert.equal(d.cycles.length,5);
  assert.deepEqual(d.pending,{interrupt:3799,firstCurrent:4073,resume:4295});
  assert.deepEqual(pendingResume(d.trace,last),d.pending);
  for(const [i,k,v] of [[4072,6,0],[4073,5,0],[4135,4,0],[4295,4,9000],[4499,3,2]]){
    const copy=d.trace.slice();
    copy[i]=copy[i].slice();
    copy[i][k]=v;
    assert.throws(()=>pendingResume(copy,last));
  }
});

test('path-e preserves an odometry stamp without implying a cloud match, pose or standstill',()=>{
  const d=JSON.parse(gunzipSync(asset('path-e.bin'),{maxOutputLength:5*1024*1024}));
  const score={run:'path-e',frames:40784,held_frames:1,unmatched_tail:1,stop:'continuity_lost'};
  const row={seq:'40783',t:'4078.4',phase:'hold',x:'',y:'',z:'',yaw:'',lio_ns:'5078399995003',
    registered:'0',known:'0',near:'0',plans:'0',points:'0',revisions:'0',vx:'0',wz:'0',charge:'0',
    soc:'.76225388',current:'-8.75',contact:'0',nf:'11518',nr:'8295',depth:'185474',
    nf_usable:'9751',nr_usable:'8295',depth_sampled:'11641'};
  const ack={seq:'40784',t:'4078.5',vx:'0',wz:'0',charge:'0',soc:'.762248',current:'-8.75'};
  const status={frames:40784,ros_sensor_frames:40784,phase:'hold',stop:score.stop,complete:false,
    unpaired_frames:1,adapter:{last_stamp_ns:{lio:+row.lio_ns}},
    stop_request:{seq:40784,acknowledged:true,left:.75,right:-.75}};
  assert.deepEqual(cloudHold(score,row,ack,status),d.terminal);
  assert.deepEqual(d.terminal,{kind:'unpaired_cloud',seq:40783,ackSeq:40784,command:[0,0],
    sample:[null,null,null,8,7623,-875,0,null,null,11518,8295,185474,null,null,null,9751,8295,11641,0,0],
    wheels:[.75,-.75]});
  for(const bad of [{lio_ns:'0'},{lio_ns:'5078399995004'},{known:'1'},{registered:'12'},{x:'0'},{phase:'explore'}])
    assert.throws(()=>cloudHold(score,{...row,...bad},ack,status));
  for(const bad of [{seq:'40783'},{vx:'1e-13'},{charge:'1'},{current:'.1'}])
    assert.throws(()=>cloudHold(score,row,{...ack,...bad},status));
  for(const bad of [{unpaired_frames:2},{complete:true},{stop_request:{...status.stop_request,acknowledged:false}}])
    assert.throws(()=>cloudHold(score,row,ack,{...status,...bad}));
  assert.throws(()=>terminalHold(score,row,ack));
});
