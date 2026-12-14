// node build.cjs. All dependencies are from the parent project's local node_modules.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const esbuild=require('esbuild'),crypto=require('node:crypto');
const read=name=>fs.readFileSync(path.resolve(__dirname,name),'utf8');
const csv=read('../../site/mission-windows.csv').replace(/^\uFEFF/,'').trim().split(/\r?\n/);
const fields=csv.shift().split(',');
assert.equal(fields.join(','),'window,start_h,end_h,result,reason,learning,reconciled,distance_m,error_m,begin_pct,end_pct,charge_ms,interrupted_ms,learning_ms,active_ms,decision');
assert.equal(csv.length,216);
const entries=csv.map((text,i)=>{
  const tokens=text.split(',');
  assert.equal(tokens.length,fields.length);
  const allowed={result:['SUCCEEDED','FAILED'],reason:['grip_lost','verified'],learning:['parent','trigger','promoted'],decision:['PROCEED','DIVERT_TO_CHARGE']};
  const row={};
  fields.forEach((k,j)=>{
    const t=tokens[j];
    if(allowed[k]){
      assert.ok(allowed[k].includes(t));
      row[k]=t;
    }else{
      assert.ok(t.trim().length&&Number.isFinite(+t)&&+t>=0);
      row[k]=+t;
    }
  });
  assert.equal(row.window,i+1);
  assert.ok(Math.abs(row.start_h-i/3)<1e-6&&Math.abs(row.end_h-(i+1)/3)<1e-6);
  assert.ok(row.begin_pct<=100&&row.end_pct<=100&&row.active_ms+row.charge_ms+row.interrupted_ms+row.learning_ms<=1200000);
  assert.equal(row.result,i<4?'FAILED':'SUCCEEDED');
  assert.equal(row.learning,i<3?'parent':i===3?'trigger':'promoted');
  assert.equal(row.learning_ms,i===3?97660:0);
  return row;
});
const sum=k=>entries.reduce((t,r)=>t+r[k],0);
assert.equal(sum('active_ms'),4061000);
assert.equal(sum('reconciled'),18);
assert.equal(sum('charge_ms'),37*900000);
assert.equal(sum('interrupted_ms'),8*30000);
assert.equal(entries.findIndex(r=>r.interrupted_ms),17);
// Emit escaped newlines in shader strings so significant whitespace survives Git checkouts.
const opts={supported:{'template-literal':false},absWorkingDir:__dirname,nodePaths:[path.resolve(require.resolve('three'),'../../..')],bundle:true,minify:true,write:false,legalComments:'inline',target:'es2021'};
const script=esbuild.buildSync({...opts,entryPoints:['player.js'],loader:{'.webp':'dataurl'}}).outputFiles[0].text;
const css=esbuild.buildSync({...opts,entryPoints:['player.css']}).outputFiles[0].text;
const license=fs.readFileSync(path.resolve(require.resolve('three'),'../../LICENSE'),'utf8');
const renderer=esbuild.buildSync({...opts,entryPoints:['rover.js'],format:'iife',globalName:'EdgeModel'}).outputFiles[0].text;
const site=path.resolve(__dirname,'../../site');
fs.writeFileSync(path.join(site,'robot.js'),'/*! Three.js MIT, see LICENSE-three.txt */\n'+renderer);
fs.writeFileSync(path.join(site,'LICENSE-three.txt'),license);
const home=fs.readFileSync(path.join(site,'index.html'),'utf8');
const chart=entries.map(r=>[r.end_pct,r.interrupted_ms,r.reconciled,r.charge_ms,r.result==='SUCCEEDED']);
fs.writeFileSync(path.join(site,'index.html'),home.replace(/(<script id="evidence" type="application\/json">).*?(<\/script>)/,(_,a,b)=>a+JSON.stringify(chart)+b));
const html=read('player.html').replace('STYLE_HERE',()=>css).replace('DATA_HERE',()=>JSON.stringify(entries))
  .replace('JS_HERE',()=>script.replace(/<\/script/gi,'<\\/script'))+'\n<!-- '+license+' -->\n';
assert.equal((html.match(/<\/script>/g)||[]).length,2);
const out=path.resolve(__dirname,'../../site/player');
fs.mkdirSync(out,{recursive:true});
fs.writeFileSync(path.join(out,'index.html'),html);
fs.writeFileSync(path.join(out,'LICENSE-three.txt'),license);
console.log(Buffer.byteLength(html),'bytes',crypto.createHash('sha256').update(html).digest('hex'));
