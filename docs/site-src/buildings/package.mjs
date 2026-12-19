// SDD-157. Package the frame indices written by render.py, never an inferred time scale.
import {readFileSync, writeFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';

const site = new URL('../../site/buildings/', import.meta.url);
const work = new URL('../../../.ci-results/replay/', import.meta.url);
const hash = name => createHash('sha256').update(readFileSync(new URL(name, site))).digest('hex');
const data = {};
for (const [id, count] of [['atrium',197],['detour',409],['recharge',301]]) {
  const {fps,steps} = JSON.parse(readFileSync(new URL(id + '.json', work), 'utf8'));
  assert.equal(fps,20);
  assert.equal(steps[0],0);
  assert.equal(steps.at(-1),count);
  assert.ok(steps.every((n,i) => Number.isInteger(n) && (!i || [0,1].includes(n-steps[i-1]))));
  data[id] = {fps,steps,mp4:hash(id + '.mp4'),webp:hash(id + '.webp')};
  console.log(id,steps.length,'frames',steps.length / fps,'s',data[id].mp4);
}
writeFileSync(new URL('media.js', site), 'window.TREK_MEDIA = ' + JSON.stringify(data) + ';\n');
