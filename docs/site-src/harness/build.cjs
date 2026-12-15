// SDD-137, built only from the existing public map loader and XLeRobot mesh.
'use strict';
const fs=require('node:fs');
const path=require('node:path');
const output=path.resolve(__dirname,'../../site/harness-scene.js');
const source=require('esbuild').buildSync({
  absWorkingDir:__dirname,entryPoints:['scene.js'],write:false,format:'iife',globalName:'HarnessScene',
  minify:true,bundle:true,legalComments:'inline',target:'es2021',supported:{'template-literal':false},
  banner:{js:'/*! Three.js MIT, see LICENSE-three.txt. XLeRobot Apache-2.0, see LICENSE-XLeRobot.txt. */'}
}).outputFiles[0].text;
if(process.argv.includes('--check')){
  if(fs.readFileSync(output,'utf8').replaceAll('\r\n','\n')!==source)throw Error('Rebuild harness-scene.js');
}else fs.writeFileSync(output,source);
console.log('harness-scene.js',Buffer.byteLength(source),'bytes');
