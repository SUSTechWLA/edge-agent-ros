// SDD-130, SDD-141. Only the two independent contact trials are published.
'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const hash=b=>require('node:crypto').createHash('sha256').update(b).digest('hex');
const site=path.resolve(__dirname,'../site');
const proof=path.resolve(__dirname,'../evidence/sdd130/record.json');
const dataFile=path.join(site,'lab-data.js');
const keys=['door','bench'];
const media=(key,ext)=>path.join(site,'player/media',key+'-130.'+ext);
const checking=process.argv.includes('--check');
const [source]=process.argv.slice(2).filter(arg=>arg!=='--check');
function validate(key,clip,record){
  assert.equal(clip.fps,20);
  assert.equal(record.fps,clip.fps);
  assert.equal(record.frames,key==='door'?140:100);
  assert.equal(clip.samples.length,record.frames);
  assert.deepEqual(clip.events,record.events);
  assert.match(record.model,/^[0-9a-f]{64}$/);
  for(const [i,row] of clip.samples.entries()){
    assert.equal(row.length,9);
    assert.ok(row.every(Number.isFinite));
    assert.equal(row[0],i/clip.fps);
  }
}
if(!source){
  if(!checking)throw Error('Supply samples.json and the two video/poster pairs in a directory, or use --check');
  // The public snapshot proves internal consistency only, not a fresh simulation.
  const record=JSON.parse(fs.readFileSync(proof,'utf8'));
  const js=fs.readFileSync(dataFile,'utf8').replaceAll('\r\n','\n');
  assert.equal(hash(js),record.sha256);
  const data=JSON.parse(js.trim().replace(/^window\.FIELD_LAB=/,'').slice(0,-1));
  assert.deepEqual(Object.keys(data),keys);
  assert.deepEqual(Object.keys(record.clips),keys);
  for(const key of keys){
    const clip=record.clips[key];
    validate(key,data[key],clip);
    for(const ext of ['mp4','webp'])assert.equal(hash(fs.readFileSync(media(key,ext))),clip[ext]);
  }
  console.log('Verified both contact records, 240 samples and four media digests');
}else{
  const read=n=>fs.readFileSync(path.join(source,n));
  const p=JSON.parse(read('samples.json'));
  assert.equal(p.schema,'edge.field.clips.v1');
  const data={},record={schema:'edge.field.public.v1',clips:{}};
  const files=new Map();
  for(const key of keys){
    const item=p[key];
    const samples=item.samples.slice(0,item.frames);
    data[key]={fps:p.fps,samples,events:item.events};
    const bytes=read(key+'.mp4'),cover=read(key+'.webp');
    assert.equal(hash(bytes),item.video_sha256);
    assert.equal(hash(cover),item.poster_sha256);
    const clip=record.clips[key]={fps:p.fps,frames:item.frames,mp4:hash(bytes),webp:hash(cover),
      model:item.model_sha256,peak_n:item.peak_n,steps:item.steps,contact_steps:item.contact_steps,
      events:item.events,box_delta_mm:item.box_delta_mm,unrelated_doors_closed:item.unrelated_doors_closed,mujoco:item.mujoco};
    validate(key,data[key],clip);
    files.set(media(key,'mp4'),bytes);
    files.set(media(key,'webp'),cover);
  }
  const js='window.FIELD_LAB='+JSON.stringify(data)+';\n';
  record.sha256=hash(js);
  files.set(dataFile,js);
  files.set(proof,JSON.stringify(record,null,2)+'\n');
  for(const [file,body] of files){
    if(checking){
      const saved=typeof body==='string'?fs.readFileSync(file,'utf8').replaceAll('\r\n','\n'):fs.readFileSync(file);
      assert.deepEqual(saved,body,file);
    }else{
      fs.mkdirSync(path.dirname(file),{recursive:true});
      fs.writeFileSync(file,body);
    }
  }
}
