// The homepage robot bundle is independent of all replay data and media.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const esbuild = require('esbuild');

const renderer = esbuild.buildSync({
  absWorkingDir: __dirname,
  entryPoints: ['rover.js'],
  supported: {'template-literal': false}, // Keep shader whitespace stable across checkouts.
  bundle: true,
  minify: true,
  write: false,
  legalComments: 'inline',
  target: 'es2021',
  format: 'iife',
  globalName: 'EdgeModel'
}).outputFiles[0].text;
const site = path.resolve(__dirname, '../../site');
const notice = fs.readFileSync(path.resolve(require.resolve('three'), '../../LICENSE'), 'utf8');
const source = '/*! Three.js MIT, see LICENSE-three.txt */\n' + renderer;
const file = path.join(site, 'robot.js');
assert.equal(fs.readFileSync(path.join(site, 'LICENSE-three.txt'), 'utf8').replaceAll('\r\n', '\n'),
  notice.replaceAll('\r\n', '\n'), 'Check the bundled Three.js license');
if (process.argv.includes('--check')) {
  assert.ok(fs.readFileSync(file, 'utf8').replaceAll('\r\n', '\n') === source, 'Stale robot.js');
} else fs.writeFileSync(file, source);
console.log('robot.js', Buffer.byteLength(source), 'bytes');
