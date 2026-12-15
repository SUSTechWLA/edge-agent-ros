// SDD-142. Pack the accepted run once. No runtime model, site mesh or endpoint is published.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),zlib=require('node:zlib');
const {createHash}=require('node:crypto');
const sha=b=>createHash('sha256').update(b).digest('hex');
const planar=process.argv.includes('--planar'),src=process.argv[2];
const dir=path.resolve(__dirname,'../../site/survey',planar?'planar':'.');
fs.mkdirSync(dir,{recursive:true});
if(!src)throw Error('Usage: node docs/site-src/survey/pack.cjs <reviewed run directory>');
const read=f=>fs.readFileSync(path.join(src,planar?'':'strict',f)),json=f=>JSON.parse(read(f).toString().replace(/^\uFEFF/,''));
function csv(f,h){
  const lines=read(f).toString().trim().split(/\r?\n/);
  assert.equal(lines.shift(),h);
  const fields=h.split(',').length;
  return lines.map((line,i)=>{
    const row=line.split(',').map(Number);
    assert.ok(row.length===fields&&row[0]===i&&row.every(Number.isFinite));
    return row;
  });
}
const audit=json('audit.json'),site=JSON.parse(fs.readFileSync(path.join(src,'field-checked','field.json'))),cloud=json('web-final/cloud.json');
const trace=csv('trace.csv','j,x,y,z,yaw,m,free,near,room,phase');
const poses=csv('poses.csv','i,x,y,z,yaw,m');
const global=read('web-final/cloud.bin'),local=read('web-final/local.bin');
const count=trace.length,observations=poses.length,totalM=trace.at(-1)[5];
assert.equal(observations,cloud.frames.length);
assert.equal(observations,cloud.poseCount);
assert.equal(observations,count);
assert.equal(observations,audit.scans);
assert.equal(sha(read('poses.csv')),cloud.posesSHA256.toLowerCase());
assert.equal(sha(global),cloud.cloudSHA256.toLowerCase());
assert.equal(sha(local),cloud.localSHA256.toLowerCase());
assert.deepEqual(cloud.origin,[0,0,0]);
assert.equal(cloud.scale,.02);
assert.ok(Math.abs(audit.metres-totalM)<.005);
const data=Buffer.alloc(32*count+28*observations);
const rooms={},arrived=new Set();
for(const entry of site.doors){
  assert.ok(Number.isInteger(entry.id)&&entry.id>0&&entry.id<=255&&/^[A-Za-z0-9]+$/.test(entry.key));
  rooms[entry.id]=entry.key;
}
assert.equal(Object.keys(rooms).length,34);
for(const [j,x,y,z,yaw,m,free,near,room,phase] of trace){
  const p=32*j;
  assert.ok(j?m>trace[j-1][5]:m===0);
  assert.ok(room===0||rooms[room]);if(room)arrived.add(room);
  assert.ok([0,1,2,3].includes(phase));
  data.writeDoubleLE(m,p);data.writeFloatLE(x,p+8);data.writeFloatLE(y,p+12);data.writeFloatLE(z,p+16);
  data.writeInt16LE(Math.round(1e4*Math.atan2(Math.sin(yaw),Math.cos(yaw))),p+20);
  data[p+22]=room;data[p+23]=phase;
  data.writeUInt32LE(free,p+24);data.writeUInt32LE(near,p+28);
}
let globalPoints=0,localPoints=0;
for(const [i,x,y,z,,m] of poses){
  const p=count*32+i*28,[g,l]=cloud.frames[i];
  assert.ok(i?m>poses[i-1][5]:m===0);
  for(const c of [1,2,3,4,5])assert.equal(poses[i][c],trace[i][c]);
  assert.ok(Number.isInteger(g)&&g>=0&&Number.isInteger(l)&&l>=0&&l<=512);
  data.writeDoubleLE(m,p);data.writeFloatLE(x,p+8);data.writeFloatLE(y,p+12);data.writeFloatLE(z,p+16);
  data.writeUInt32LE(globalPoints+=g,p+20);
  data.writeUInt32LE(localPoints+=l,p+24);
}
assert.equal(globalPoints,cloud.displayPoints);
assert.equal(9*globalPoints,global.length);assert.equal(9*localPoints,local.length);
assert.equal(poses.at(-1)[5],totalM);
assert.deepEqual(arrived,new Set(audit.rooms));
assert.equal(trace.at(-1)[6],audit.seen);assert.equal(trace.at(-1)[7],audit.near);
const payload={},files={};
for(const [f,raw] of [['trace.bin',data],['cloud.bin',Buffer.concat([global,local])]]){
  const compressed=zlib.gzipSync(raw,{level:6});
  assert.ok(compressed.length<=1024*1024*(f==='trace.bin'?10:46));
  files[f]={sha256:sha(compressed),bytes:compressed.length,rawBytes:raw.length};
  payload[f]=compressed;
}
const {step,reachable,total,visited,near,radius,seen,crossings}=audit;
assert.equal(arrived.size,planar?34:33);
assert.equal(arrived.has(5),planar);
const {rawPoints,fusedPoints,sensorHeight,rangeM,beamsPerFrame,displayVoxel,voxel}=cloud;
assert.ok([step,reachable,total,visited,near,radius,seen,rawPoints,fusedPoints,sensorHeight,rangeM,beamsPerFrame,displayVoxel,voxel].every(v=>Number.isFinite(v)&&v>0));
const receipt={
  schema:'edge.survey.display.v1',count,totalM,observations,globalPoints,localPoints,cell:cloud.scale,
  step,rooms,field:{reachable,total,visited,near,radius,seen,rooms:arrived.size,crossings,planar},
  rawPoints,fusedPoints,sensorHeight,rangeM,beamsPerFrame,displayVoxel,voxel,displayLODM:cloud.displayLODM,
  sources:{scene:cloud.sourceSHA256,poses:sha(read('poses.csv')),trace:sha(read('trace.csv')),audit:sha(read('audit.json'))},
  files
};
for(const [f,b] of Object.entries(payload))fs.writeFileSync(path.join(dir,f),b);
fs.writeFileSync(path.join(dir,'manifest.json'),JSON.stringify(receipt,null,2)+'\n');
console.log('Compressed package',files);
