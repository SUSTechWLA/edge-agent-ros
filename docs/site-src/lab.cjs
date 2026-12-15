// SDD-130. Package relative samples and silent renders only.
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const hash=b=>require('node:crypto').createHash('sha256').update(b).digest('hex');
const source=process.argv[2];
if(!source)throw Error('Supply a directory with route.json, samples.json and the reviewed video and poster files');
const read=n=>fs.readFileSync(path.join(source,n));
const site=path.resolve(__dirname,'../site');
const r=JSON.parse(read('route.json')),p=JSON.parse(read('samples.json'));
assert.equal(r.schema,'edge.trial.highlights.v1');
assert.equal(p.schema,'edge.field.clips.v1');
const data={},record={schema:'edge.field.public.v1',duration:r.source_duration,distance:r.source_distance_m,
  drive:r.drive_sha256,world:r.world_sha256,clips:{}};
for(const key of ['route','door','bench']){
  const route=key==='route',item=route?r:p[key];
  const samples=route?r.frames:item.samples.slice(0,item.frames);
  assert.equal(samples.length,route?684:item.frames);
  const fps=route?r.fps:p.fps;
  const values={fps,samples};
  if(route)values.chapters=r.chapters.map(({id,title,frame})=>({id,title,frame}));
  else values.events=item.events;
  data[key]=values;
  const bytes=read(key+'.mp4'),cover=read(key+'.webp');
  assert.equal(hash(bytes),item.video_sha256);
  assert.equal(hash(cover),item.poster_sha256);
  const details={fps,frames:samples.length,mp4:hash(bytes),webp:hash(cover)};
  if(!route)Object.assign(details,{model:item.model_sha256,peak_n:item.peak_n,
    steps:item.steps,contact_steps:item.contact_steps,events:item.events,box_delta_mm:item.box_delta_mm,
    unrelated_doors_closed:item.unrelated_doors_closed,mujoco:item.mujoco});
  record.clips[key]=details;
  const target=path.join(site,'player/media',key+'-130');
  fs.writeFileSync(target+'.mp4',bytes);fs.writeFileSync(target+'.webp',cover);
}
const js='window.FIELD_LAB='+JSON.stringify(data)+';\n';
record.sha256=hash(js);
fs.writeFileSync(path.join(site,'lab-data.js'),js);
const proof=path.resolve(__dirname,'../evidence/sdd130');
fs.mkdirSync(proof,{recursive:true});
fs.writeFileSync(path.join(proof,'record.json'),JSON.stringify(record,null,2)+'\n');
