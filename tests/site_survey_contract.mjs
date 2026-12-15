// SDD-142. Independent reader for the public trajectory and simultaneous returns.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {gunzipSync} from 'node:zlib';

const root=new URL('../docs/site/survey/',import.meta.url);
const asset=f=>readFileSync(new URL(f,root));
for(const planar of [false,true]){
const read=f=>asset((planar?'planar/':'')+f);
const scope=planar?'plane ':'strict ';
const sha=b=>createHash('sha256').update(b).digest('hex');
const file=read('manifest.json'),manifest=JSON.parse(file);
const {count,totalM,observations,globalPoints,localPoints,field,step,rooms,cell}=manifest;
function decode(name){
  const meta=manifest.files[name],raw=read(name);
  assert.equal(raw.length,meta.bytes);
  assert.equal(sha(raw),meta.sha256);
  const data=gunzipSync(raw,{maxOutputLength:100*1024*1024});
  assert.equal(data.length,meta.rawBytes);
  return data;
}
test(scope+'survey assets belong to the same read-only scope; no scan or model files in the manifest',()=>{
  assert.ok(asset('survey.js').includes(sha(file)));
  assert.equal(manifest.schema,'edge.survey.display.v1');
  assert.deepEqual(Object.keys(manifest.files).sort(),['cloud.bin','trace.bin']);
  assert.doesNotMatch(String(file),/\.las|\.glb|[a-z]:[\\/]|https?:\/\//i);
  assert.ok(count===observations&&observations>10000&&totalM>10000);
  assert.ok(field.reachable<=field.total&&field.near<=field.seen&&field.seen<=field.reachable);
  assert.ok(field.visited>0&&field.visited<=field.near);
  assert.equal(field.seen,field.reachable);
  assert.equal(field.near,field.reachable);
  assert.equal(Object.keys(rooms).length,34);
});
test(scope+'no hidden teleport, no route reversal and observed area never shrinks',()=>{
  const a=decode('trace.bin');
  assert.equal(a.length,count*32+observations*28);
  let m=0,x=0,y=0,free=0,near=0,crossed=0,lastRoom=0;
  const passed=new Set(),phases=new Set();
  for(let j=0;j<count;j++){
    const p=j*32,d=a.readDoubleLE(p),u=a.readFloatLE(p+8),v=a.readFloatLE(p+12);
    const room=a[p+22],phase=a[p+23],f=a.readUInt32LE(p+24),n=a.readUInt32LE(p+28);
    assert.ok(Number.isFinite(a.readFloatLE(p+16)));
    assert.ok(j?d>m&&Math.hypot(x-u,y-v)<=d-m+.003:d===0);
    assert.ok(f>=free&&n>=near&&n<=f);
    if(room){assert.ok(rooms[room]);passed.add(room)}
    crossed+=Number(room!==lastRoom);lastRoom=room;
    phases.add(phase);m=d;x=u;y=v;free=f;near=n;
  }
  assert.equal(x,a.readFloatLE(8));assert.equal(y,a.readFloatLE(12));
  assert.equal(crossed,field.crossings);
  assert.equal(crossed,planar?140:144);
  assert.equal(passed.size,field.rooms);
  assert.equal(passed.size,planar?34:33);
  assert.equal(passed.has(5),planar);
  assert.equal(near,planar?14064069:13831090);
  assert.equal(field.planar,planar);
  assert.equal(totalM,planar?194444.4:191889.8);
  assert.equal(m,totalM);
  assert.equal(free,field.seen);
  assert.equal(near,field.near);
  assert.ok(phases.has(1)&&phases.has(2)&&phases.has(3));
});
test(scope+'each displayed sample is bounded by a real range and current scan',()=>{
  const a=decode('trace.bin'),b=decode('cloud.bin');
  assert.equal(b.length,9*(globalPoints+localPoints));
  let m=0,g=0,l=0,j=0;
  for(let i=0;i<observations;i++){
    const p=count*32+i*28,d=a.readDoubleLE(p),x=a.readFloatLE(p+8),y=a.readFloatLE(p+12),
      z=a.readFloatLE(p+16)+manifest.sensorHeight,global=a.readUInt32LE(p+20),local=a.readUInt32LE(p+24);
    assert.ok((i?d>m:d===0)&&global>=g&&local>=l&&global<=globalPoints&&local<=localPoints);
    assert.ok(local-l<=512);assert.equal(d,a.readDoubleLE(i*32));
    for(const offset of [8,12,16])assert.equal(a.readFloatLE(p+offset),a.readFloatLE(i*32+offset));
    while(j<count-1&&a.readDoubleLE((j+1)*32)<=d)j++;
    assert.ok(Math.hypot(x-a.readFloatLE(j*32+8),y-a.readFloatLE(j*32+12))<=d-a.readDoubleLE(j*32)+.004);
    const limit=(manifest.rangeM+2*cell)**2;
    function check(start,end){
      for(let k=start*9;k<end*9;k+=9){
        const dx=b.readInt16LE(k)*cell-x,dy=b.readInt16LE(k+2)*cell-y,dz=b.readInt16LE(k+4)*cell-z;
        assert.ok(dx*dx+dy*dy+dz*dz<=limit,'future or out of range at '+i);
      }
    }
    check(g,global);check(globalPoints+l,globalPoints+local);
    g=global;l=local;m=d;
  }
  assert.equal(g,globalPoints);assert.equal(l,localPoints);assert.equal(m,totalM);assert.ok(step>0);
});
}
test('local poster and 20 second preview are usable without WebGL',()=>{
  const clip=asset('preview.mp4'),poster=asset('preview.webp');
  assert.equal(poster.toString('ascii',8,12),'WEBP');
  assert.equal(clip.toString('ascii',4,8),'ftyp');
  const p=clip.indexOf('stsz'),h=clip.indexOf('mdhd');
  assert.ok(p>0&&p<clip.indexOf('mdat')&&h>0);
  assert.equal(clip.readUInt32BE(p+12),240);
  assert.equal(clip.readUInt32BE(h+20)/clip.readUInt32BE(h+16),20);
  assert.match(asset('index.html').toString(),/preview\.mp4/);
});
