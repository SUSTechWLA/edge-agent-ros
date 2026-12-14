// node build.cjs. All dependencies are from the parent project's local node_modules.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const esbuild=require('esbuild'),crypto=require('node:crypto');
const read=name=>fs.readFileSync(path.resolve(__dirname,name),'utf8');
const job=JSON.parse(read('../../evidence/sdd122/mission.json'));
const clips=JSON.parse(read('clips.json'));
assert.equal(job.stages.length,10);
for(const stage of job.stages)if(stage.run_id)assert.ok(clips[stage.run_id],stage.run_id);
for(const [id,clip] of Object.entries(clips)){
  assert.ok(job.records[id] && /^[a-z0-9-]+$/.test(id));
  assert.equal(crypto.createHash('sha256').update(fs.readFileSync(path.resolve(__dirname,'../../site/player/media',id+'.mp4'))).digest('hex'),clip.sha256);
}
// Emit escaped newlines in shader strings so significant whitespace survives Git checkouts.
const opts={supported:{'template-literal':false},absWorkingDir:__dirname,nodePaths:[path.resolve(require.resolve('three'),'../../..')],bundle:true,minify:true,write:false,legalComments:'inline',target:'es2021'};
const input=name=>read(name).replace(/\r\n/g,'\n');
const world=input('../../evidence/sdd123/world.json');
const run=JSON.parse(world);
assert.equal(run.schema,'edge.xle.continuous.v1');
assert.equal(crypto.createHash('sha256').update(fs.readFileSync(path.resolve(__dirname,'../../site/player/media/continuous.mp4'))).digest('hex'),run.video_sha256);
const payload='{"task":'+input('../../evidence/sdd122/mission.json')+
  ',"route":'+input('../../evidence/sdd122/route.json')+',"clips":'+input('clips.json')+'}';
// SDD-126. Fail before writing assets if two views of the run disagree.
const evidence=name=>'../../evidence/sdd126/'+name;
const hash=bytes=>crypto.createHash('sha256').update(bytes).digest('hex');
const site=path.resolve(__dirname,'../../site');
const field=input(evidence('mission.json'));
const previous=JSON.parse(input('../../evidence/sdd124/mission.json'));
const previousEvents=previous.events.map(({id,t})=>[id,Math.round(t*10)]);
previousEvents.push([null,previous.samples.length]);
const optics=input(evidence('frustum.json'));
const session=JSON.parse(field),front=JSON.parse(optics);
const eyes=JSON.parse(input(evidence('eyes.json')));
const audit=JSON.parse(input(evidence('audit.json')));
const meta=JSON.parse(input('../../evidence/sdd124/cloud.json'));
const bin=fs.readFileSync(path.resolve(__dirname,'../../evidence/sdd124/cloud.bin'));
const texture=fs.readFileSync(path.resolve(__dirname,evidence('terrain.webp')));
assert.equal(hash(texture),eyes.terrain_sha256);
const overview=JSON.parse(input(evidence('overview.json')));
const wide=fs.readFileSync(path.resolve(__dirname,evidence('overview.bin')));
assert.equal(session.schema,'edge.xle.perception.v1');
assert.equal(eyes.schema,'edge.xle.eyes.v2');
assert.equal(eyes.background,'survey_rgb');
assert.equal(eyes.las_group_visible,false);
assert.equal(eyes.cloud_sha256,meta.sha256);
assert.equal(eyes.source_sha256['frames.npz'],audit.frames_sha256);
assert.equal(eyes.mission_sha256,hash(field));
assert.equal(audit.report_sha256,hash(field));
assert.equal(eyes.frustum_sha256,hash(optics));
assert.equal(front.schema,'edge.xle.frustum.v1');
assert.equal(front.camera,'front');
assert.equal(front.mission_sha256,hash(field));
assert.equal(front.frames_sha256,audit.frames_sha256);
assert.equal(front.fps,eyes.fps);
assert.equal(eyes.fps,10);
assert.deepEqual(eyes.dimensions,[960,540]);
assert.deepEqual(front.size,eyes.tiles_xywh.front.slice(2));
assert.equal(front.frames,eyes.frames);
assert.equal(front.samples.length,eyes.frames);
assert.equal(session.samples.length,eyes.frames);
assert.equal(session.perception.length,eyes.frames);
for(const [i,row] of front.samples.entries()){
  const [x,y]=session.samples[i];
  assert.ok(row.length===14&&row.every(Number.isFinite)&&row[2]>0&&row[5]<0,'front frame '+i);
  assert.ok(Math.hypot(row[0]-(x-67)*.4,row[1]-(y-43)*.4)<.2,'camera mount '+i);
}
assert.equal(hash(fs.readFileSync(path.join(site,'player/media/survey-126.mp4'))),eyes.video_sha256);
assert.equal(hash(bin),meta.sha256);
assert.equal(bin.length,meta.count*9);
assert.equal(overview.schema,'edge.xle.overview.v1');
assert.deepEqual(overview.source_sha256,meta.source_sha256);
assert.equal(hash(wide),overview.sha256);
assert.equal(wide.length,overview.count*9);
assert.ok(!field.replaceAll('<memory>','').includes('<'),'no HTML allowed in raw session');
assert.ok(!optics.includes('<'),'no HTML in camera geometry');
const script=esbuild.buildSync({...opts,entryPoints:['player.js'],define:{__OLD_EVENTS__:JSON.stringify(previousEvents),__FRUSTUM_EXPORT__:JSON.stringify(optics),__WORLD_EXPORT__:JSON.stringify(world),__MISSION_EXPORT__:JSON.stringify(payload)}}).outputFiles[0].text;
const css=esbuild.buildSync({...opts,entryPoints:['player.css']}).outputFiles[0].text;
const license=fs.readFileSync(path.resolve(require.resolve('three'),'../../LICENSE'),'utf8');
const renderer=esbuild.buildSync({...opts,entryPoints:['rover.js'],format:'iife',globalName:'EdgeModel'}).outputFiles[0].text;
fs.writeFileSync(path.join(site,'robot.js'),'/*! Three.js MIT, see LICENSE-three.txt */\n'+renderer);
fs.writeFileSync(path.join(site,'LICENSE-three.txt'),license);
fs.writeFileSync(path.join(site,'player/overview.js'),'globalThis.SurveyOverview='+JSON.stringify({meta:overview,base64:wide.toString('base64')})+';\n');
const view=esbuild.buildSync({...opts,entryPoints:['cloud-view.js'],format:'iife',globalName:'Survey'}).outputFiles[0].text;
const bundle='/*! Three.js MIT, see LICENSE-three.txt */\n'+view+'\nSurvey.terrain="data:image/webp;base64,'+texture.toString('base64')+'";\nSurvey.meta='+JSON.stringify(meta)+';\nSurvey.base64="'+bin.toString('base64')+'";\n';
fs.writeFileSync(path.join(site,'player/field.js'),bundle);
const html=read('player.html').replace('SESSION_HERE',()=>field).replace('STYLE_HERE',()=>css)
  .replace('JS_HERE',()=>script.replace(/<\/script/gi,'<\\/script'))+'\n<!-- '+license+' -->\n';
assert.equal((html.match(/<\/script>/g)||[]).length,2);
const out=path.resolve(__dirname,'../../site/player');
fs.mkdirSync(out,{recursive:true});
fs.writeFileSync(path.join(out,'index.html'),html);
fs.writeFileSync(path.join(out,'LICENSE-three.txt'),license);
console.log(Buffer.byteLength(html),'bytes',crypto.createHash('sha256').update(html).digest('hex'));
