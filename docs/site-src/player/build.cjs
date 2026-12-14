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
const script=esbuild.buildSync({...opts,entryPoints:['player.js'],define:{__WORLD_EXPORT__:JSON.stringify(world),__MISSION_EXPORT__:JSON.stringify(payload)}}).outputFiles[0].text;
const css=esbuild.buildSync({...opts,entryPoints:['player.css']}).outputFiles[0].text;
const license=fs.readFileSync(path.resolve(require.resolve('three'),'../../LICENSE'),'utf8');
const renderer=esbuild.buildSync({...opts,entryPoints:['rover.js'],format:'iife',globalName:'EdgeModel'}).outputFiles[0].text;
const site=path.resolve(__dirname,'../../site');
fs.writeFileSync(path.join(site,'robot.js'),'/*! Three.js MIT, see LICENSE-three.txt */\n'+renderer);
fs.writeFileSync(path.join(site,'LICENSE-three.txt'),license);
const html=read('player.html').replace('STYLE_HERE',()=>css)
  .replace('JS_HERE',()=>script.replace(/<\/script/gi,'<\\/script'))+'\n<!-- '+license+' -->\n';
assert.equal((html.match(/<\/script>/g)||[]).length,1);
const out=path.resolve(__dirname,'../../site/player');
fs.mkdirSync(out,{recursive:true});
fs.writeFileSync(path.join(out,'index.html'),html);
fs.writeFileSync(path.join(out,'LICENSE-three.txt'),license);
console.log(Buffer.byteLength(html),'bytes',crypto.createHash('sha256').update(html).digest('hex'));
