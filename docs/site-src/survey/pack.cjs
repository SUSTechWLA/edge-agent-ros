// SDD-143. Only accept a sealed sensor run and a label dictionary for independent evaluation.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),zlib=require('node:zlib');
const {createHash}=require('node:crypto');
const sha=b=>createHash('sha256').update(b).digest('hex');
const [, ,src,labels]=process.argv;
if(!src||!labels)throw Error('Usage: node docs/site-src/survey/pack.cjs <publish> <field.json>');
const dir=path.resolve(__dirname,'../../site/survey');
const read=f=>fs.readFileSync(path.join(src,f));
const json=b=>JSON.parse(b.toString('utf8').replace(/^\uFEFF/,''));
const proof=read('audit.json'),audit=json(proof);
const labelsRaw=fs.readFileSync(labels),rooms={};
for(const {id,key} of json(labelsRaw).doors){
  assert.ok(Number.isInteger(id)&&id>0&&id<=255&&/^[A-Za-z0-9]+$/.test(key)&&!rooms[id]);
  rooms[id]=key;
}
assert.equal(new Set(Object.values(rooms)).size,34);
const csv=read('trace.csv'),frames=read('frames.bin');
const lines=csv.toString('utf8').trim().split(/\r?\n/);
assert.equal(lines.shift(),'j,x,y,z,yaw,m,free,near,room,phase,soc,semantic,rev,err,t,cell');
const {step,reachable,total,visited,near,radius,seen,crossings,charges,ate,peakError,cloudPoints,rays3d,hits3d}=audit;
assert.ok([step,reachable,total,visited,near,radius,seen,crossings,charges,cloudPoints,rays3d,hits3d].every(v=>Number.isFinite(v)&&v>0));
assert.ok(ate>=0&&peakError>=ate&&Number.isFinite(peakError));
const count=lines.length,scale=.02,sensorHeight=1.15,rangeM=40,stride=64;
assert.equal(count,audit.scans);
const data=Buffer.alloc(count*stride);
// Preserve the planner's own cell. The continuous estimate includes a filter residual.
const middle=Number(lines[0].split(',').at(-1)),width=Math.sqrt(2*middle+1);
assert.ok(Number.isInteger(width)&&width>0&&width%2===1);
const ends=[],arrived=new Set(),tiles=new Map();
let offset=0,globalPoints=0,localPoints=0;
for(let i=0;i<count;i++){
  const n=frames.readUInt32LE(offset),l=frames.readUInt32LE(offset+4);
  assert.ok(n<=512&&l===8);
  globalPoints+=n;localPoints+=l;
  ends.push([globalPoints,localPoints]);
  offset+=8+16*(n+l);
}
assert.equal(offset,frames.length);
assert.ok(globalPoints>0&&globalPoints<=cloudPoints&&localPoints>0);
const cloud=Buffer.allocUnsafe(9*(globalPoints+localPoints));
let totalM=0,duration=0,nearPrev=0,freePrev=0,revision=0,recharges=0;
let phasePrev=0,roomPrev=0,crossed=0,maxError=0,g=0,l=0;
offset=0;
for(let i=0;i<count;i++){
  const values=lines[i].split(',');
  assert.ok(values.length===16&&values.every(item=>item.trim().length));
  const row=values.map(Number);
  assert.ok(row.every(Number.isFinite));
  const [j,x,y,z,yaw,m,free,near,room,phase,soc,semantic,rev,err,t,index]=row;
  assert.equal(j,i);
  assert.ok(i?t>duration&&m>=totalM:t===0&&m===0);
  assert.ok([room,phase,semantic,rev,free,near].every(Number.isSafeInteger));
  assert.ok(free>=freePrev&&near>=nearPrev&&near<=free&&rev>=revision);
  assert.ok(room===0||rooms[room]);if(room)arrived.add(room);
  assert.ok(phase>=0&&phase<=6&&semantic>=0&&semantic<=5);
  assert.ok(soc>=0&&soc<=100&&err>=0);
  const tile=Math.round(x)+','+Math.round(y);
  if(rev!==revision){
    assert.ok(rev===revision+1&&semantic!==0&&semantic!==tiles.get(tile));
    tiles.set(tile,semantic);
  }
  assert.equal(tiles.get(tile)||0,semantic);
  if(phase===5&&phasePrev!==5)recharges++;
  if(room!==roomPrev)crossed++;
  const p=stride*j;
  data.writeDoubleLE(t,p);data.writeDoubleLE(m,p+8);
  data.writeFloatLE(x,p+16);data.writeFloatLE(y,p+20);data.writeFloatLE(z,p+24);
  data.writeInt16LE(Math.round(1e4*Math.atan2(Math.sin(yaw),Math.cos(yaw))),p+28);
  data[p+30]=room;data[p+31]=phase;
  data.writeUInt32LE(free,p+32);data.writeUInt32LE(near,p+36);
  data.writeUInt32LE(rev,p+40);data[p+44]=semantic;
  data.writeUInt16LE(Math.round(soc*100),p+46);data.writeFloatLE(err,p+48);
  const [ge,le]=ends[j];
  data.writeUInt32LE(ge,p+52);data.writeUInt32LE(le,p+56);
  assert.ok(Number.isInteger(index)&&index>=0&&index<width*width);
  const dx=index%width-middle%width,dy=Math.floor(index/width)-Math.floor(middle/width);
  data.writeInt16LE(dx,p+60);data.writeInt16LE(dy,p+62);
  offset+=8;
  function point(k){
    const a=frames.readFloatLE(offset),b=frames.readFloatLE(offset+4),c=frames.readFloatLE(offset+8);
    const rgb=frames.readUInt32LE(offset+12);
    assert.ok(rgb<=0xffffff&&Math.hypot(a-x,b-y,c-z-sensorHeight)<=rangeM+.02,'invalid echo at '+j);
    cloud.writeInt16LE(Math.round(a/scale),9*k);
    cloud.writeInt16LE(Math.round(b/scale),9*k+2);
    cloud.writeInt16LE(Math.round(c/scale),9*k+4);
    cloud.writeUIntBE(rgb,k*9+6,3);
    offset+=16;
  }
  while(g<ge)point(g++);
  while(l<le)point(globalPoints+l++);
  totalM=m;duration=t;revision=rev;roomPrev=room;phasePrev=phase;
  nearPrev=near;freePrev=free;maxError=Math.max(err,maxError);
}
assert.equal(offset,frames.length);
assert.ok(Math.abs(totalM-audit.metres)<.005&&Math.abs(duration-audit.elapsedSimS)<.05);
assert.ok(Math.abs(maxError-peakError)<.001);
assert.deepEqual(arrived,new Set(audit.rooms));
assert.equal(freePrev,seen);assert.equal(nearPrev,near);
assert.equal(crossed,crossings);assert.equal(recharges,charges);
assert.equal(globalPoints,audit.displayPoints);
assert.equal(revision,audit.semantic.revisions);
assert.equal(tiles.size,audit.semantic.tiles);
assert.equal(revision-tiles.size,audit.semantic.reclassified);
const files={},payload={};
for(const [f,raw] of [['trace.bin',data],['cloud.bin',cloud]]){
  const packed=zlib.gzipSync(raw,{level:6});
  assert.ok(raw.length<=100*1024*1024&&packed.length<=1024*1024*(f==='trace.bin'?10:46),'oversize '+f+' '+packed.length);
  files[f]={sha256:sha(packed),bytes:packed.length,rawBytes:raw.length};
  payload[f]=packed;
}
// Sensor time is stored as float32. The witness sums the original simulated steps in double.
const receipt={
  schema:'edge.survey.display.v2',count,totalM,duration,globalPoints,localPoints,cell:scale,
  step,rooms,field:{reachable,total,visited,near,radius,seen,rooms:arrived.size,crossings},
  charges,revision,tiles:tiles.size,ate,peakError,sensorHeight,rangeM,cloudPoints,rays3d,hits3d,
  sources:{labels:sha(labelsRaw),frames:sha(frames),trace:sha(csv),audit:sha(proof)},files
};
for(const [f,b] of Object.entries(payload))fs.writeFileSync(path.join(dir,f),b);
fs.writeFileSync(path.join(dir,'manifest.json'),JSON.stringify(receipt,null,2)+'\n');
console.log('Compressed package',files);
