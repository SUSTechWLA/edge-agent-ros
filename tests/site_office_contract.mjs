// SDD-131, SDD-137. Offline contract for the one approved dispatch and its two simultaneous views.
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {test} from 'node:test';
import assert from 'node:assert/strict';

const root=new URL('../docs/site/player/',import.meta.url);
const read=name=>readFileSync(new URL(name,root));
const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const record=JSON.parse(read('../../evidence/sdd131/record.json'));
const proof=read('../../evidence/sdd131/drive.json');
const drive=JSON.parse(proof);
const script=read('office-data.js');
const run=JSON.parse(script.toString().trim().replace(/^window\.officeRun=/,'').slice(0,-1));

test('one reviewed run binds the entire transfer, map, clock and both camera views',()=>{
  assert.equal(record.schema,'edge.office.delivery.v1');
  assert.equal(record.schema,run.schema);
  assert.equal(drive.task_id,'office-E1-W1-131');
  assert.equal(record.source,drive.patrol_sha256);
  assert.equal(record.world,drive.world_sha256);
  assert.equal(hash(proof),record.drive);
  assert.equal(hash(script),record.script);
  assert.deepEqual(Object.keys(record.assets).sort(),['follow.webp','head.webp','office-map.webp','office.mp4']);
  for(const [name,digest] of Object.entries(record.assets))
    assert.equal(hash(read('media/'+name)),digest,name);
  const movie=read('media/office.mp4');
  const head=movie.subarray(0,movie.indexOf('mdat'));
  const avc=head.indexOf('avc1',head.indexOf('stsd')), stsz=head.indexOf('stsz'), mdhd=head.indexOf('mdhd');
  assert(avc>0 && stsz>0 && mdhd>0);
  assert.equal(head.readUInt16BE(avc+28),1920);
  assert.equal(head.readUInt16BE(avc+30),540);
  assert.equal(head.readUInt32BE(stsz+12),record.samples);
  assert.equal(record.samples,run.samples.length);
  assert.equal(run.fps,24);
  assert.equal(head.readUInt32BE(mdhd+20)*run.fps,head.readUInt32BE(mdhd+16)*record.samples);
});

test('route, four interlocks and load changes use original physical times',()=>{
  const {samples,events}=run;
  assert.equal(run.package_id,'A5-031');
  assert.equal(run.cargo_g,650);
  assert.equal(samples[0][0],0);
  assert.equal(samples.at(-1)[0],drive.duration);
  assert.equal(samples.at(-1)[5],drive.distance_m);
  assert.equal(drive.duration*500,drive.steps);
  const row=(kind,j=0)=>samples[events.filter(e=>e.kind===kind)[j].at];
  for(const [key,time] of Object.entries(drive.timeline))assert.equal(row(key)[0],time);
  for(const [i,door] of drive.doors.entries()){
    for(const key of ['start','opened','crossing','clear','closing','closed'])
      assert.equal(row('door_'+key,i)[0],door[key]);
    assert(row('door_crossing',i)[6]>3);
  }
  assert.deepEqual(drive.doors.map(d=>d.id),['E1','W1','W1','E1']);
  for(const [i,s] of samples.entries()){
    assert(s.length===7 && s.every(Number.isFinite));
    assert(s[1]>=0 && s[1]<=172 && s[2]>=0 && s[2]<=84);
    if(i>0){
      const dt=s[0]-samples[i-1][0];
      assert(dt>0 && dt<=.50001);
      assert(s[5]>=samples[i-1][5]);
    }
  }
  // The road stop has the controller's 0.03 m/s dwell tolerance. Transfer uses 0.005.
  for(const s of samples.filter(s=>s[0]>=drive.timeline.stopped && s[0]<=drive.timeline.replanned))
    assert(s[4]<=.03);
  for(const kind of ['load','unload','replanned'])assert(row(kind)[4]<.005);
  assert(row('closure')[0]<row('stopped')[0] && row('stopped')[0]<row('replanned')[0]);
  assert(Math.abs(row('unload')[5]-row('load')[5]-drive.loaded_m)<.001);
  assert(row('recipient_verified')[0]<row('unload')[0] && row('unload')[0]<row('handoff_complete')[0]);
  for(const fault of ['wrong_recipient','missing_ack']){
    assert.equal(drive.failure_trials[fault].retained_kg,.65);
    assert.equal(drive.failure_trials[fault].time,row('recipient_verified')[0]);
  }
});

test('six delivery links remain attached to the independent office record',()=>{
  const home=read('../index.html').toString();
  const mission=home.match(/<section\b[^>]*\bid=["']mission["'][^>]*>([\s\S]*?)<\/section>/i)?.[1];
  assert.ok(mission,'Missing office delivery section');
  const flow=mission.match(/<div\b[^>]*\bclass=["'][^"']*\bflow\b[^"']*["'][^>]*>([\s\S]*?)<\/div>/i)?.[1];
  assert.ok(flow,'Missing delivery chapter links');
  assert.deepEqual([...flow.matchAll(/<a\b[^>]*\bhref=["']([^"']+)["']/gi)].map(m=>m[1]),
    ['pickup','exit','detour','entry','handoff','return'].map(id=>'player/index.html#'+id));
  const office=read('index.html').toString();
  assert.match(office,/<a\b[^>]*\bhref=["']\.\.\/harness\.html["']/i);
  assert.doesNotMatch(office,/harness-data\.js/);
  assert.doesNotMatch(read('../harness.html').toString(),/office-data\.js|media\/office\.mp4/);
});

test('the delivery header exposes a direct project-home link without a JS history dependency',()=>{
  const header=read('index.html').toString().match(/<header\b[^>]*>([\s\S]*?)<\/header>/i)?.[1];
  assert.ok(header);
  const link=header.match(/<a\b[^>]*href="\.\.\/"[^>]*>([\s\S]*?)<\/a>/i);
  assert.ok(link,'missing project-home anchor');
  assert.match(link[1].replace(/<[^>]+>/g,''),/返回首页/);
});

test('the site does not request retired dependencies',()=>{
  for(const name of ['index.html','office.js','../index.html','../site.js','../patrol.html','../lab.html',
                     '../harness.html','../harness.js','../harness-data.js']){
    const code=read(name).toString();
    assert.doesNotMatch(code,/perception-v2|survey-126|#mission-|continuous\.mp4|run-\d+\.mp4|field\.js|overview\.js/);
  }
});
