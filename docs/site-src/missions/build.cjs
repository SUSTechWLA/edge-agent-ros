// SDD-141. Only public, quantized assets are consumed. No private model needed.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const output = path.resolve(__dirname,'../../site/missions/mission.js');
const js = require('esbuild').buildSync({
  absWorkingDir:__dirname,entryPoints:['main.js'],bundle:true,write:false,
  target:'es2021',format:'iife',minify:true,legalComments:'inline',
  supported:{'template-literal':false},charset:'utf8',
  banner:{js:'/*! Three.js MIT, see ../LICENSE-three.txt. XLeRobot Apache-2.0, see ../LICENSE-XLeRobot.txt. */'}
}).outputFiles[0].text;
if(process.argv.includes('--check')){
  if(fs.readFileSync(output,'utf8').replaceAll('\r\n','\n')!==js)throw Error('Rebuild mission.js');
}else fs.writeFileSync(output,js);
console.log('mission.js',Buffer.byteLength(js),'bytes');
