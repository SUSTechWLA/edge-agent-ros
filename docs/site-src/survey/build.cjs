// Rebuild from the already reviewed public package, without the private simulator.
'use strict';
const fs=require('node:fs'),path=require('node:path'),{createHash}=require('node:crypto');
const publicDir=path.resolve(__dirname,'../../site/survey');
function manifest(dir){
  const raw=fs.readFileSync(path.join(publicDir,dir,'manifest.json'));
  if(raw.length>16384)throw Error('Display envelope too large');
  return {sha256:createHash('sha256').update(raw).digest('hex'),bytes:raw.length};
}
const digest=manifest('.'),planar=manifest('planar');
const js=require('esbuild').buildSync({
  absWorkingDir:__dirname,entryPoints:['main.js'],bundle:true,write:false,define:{__RECEIPT__:JSON.stringify(digest),__PLANAR__:JSON.stringify(planar)},
  target:'es2021',format:'iife',minify:true,legalComments:'inline',
  supported:{'template-literal':false},charset:'utf8',
  banner:{js:'/*! Three.js MIT, see ../LICENSE-three.txt. XLeRobot Apache-2.0, see ../LICENSE-XLeRobot.txt. */'}
}).outputFiles[0].text;
const file=path.join(publicDir,'survey.js');
if(process.argv.includes('--check')){
  if(fs.readFileSync(file,'utf8').replaceAll('\r\n','\n')!==js)throw Error('Rebuild survey.js');
}else fs.writeFileSync(file,js);
console.log('survey.js',Buffer.byteLength(js),'bytes',digest);
