// SDD-137 AC-2/3/4/5/6. No site server, private run directory, middleware or browser required.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

const raw = readFileSync(new URL('../docs/site/harness-data.js', import.meta.url));
const text = raw.toString('ascii');
const prefix = 'window.HARNESS_RUN=';
assert.ok(text.startsWith(prefix) && text.endsWith(';\n'));
const run = JSON.parse(text.slice(prefix.length, -2));
const modes = ['RTK_ALIGNING_YAW','RTK_FIXED','GNSS_HOLD_PENDING',
  'INDOOR_ODOM_HOLD','GNSS_REACQUIRING','RTK_FIXED'];

async function lab() {
  await import('../docs/site/harness.js');
  const api = globalThis.HarnessLab;
  assert.equal(typeof api?.score, 'function');
  assert.equal(typeof api?.parse, 'function');
  return api;
}

function within(x, lo, hi) {
  assert.ok(Number.isFinite(x) && x >= lo && x <= hi, x+' outside ['+lo+', '+hi+']');
}

test('reviewed export contains only the local presentation, with bounded size and exact provenance', () => {
  assert.ok(raw.length < 2_000_000);
  assert.equal(createHash('sha256').update(raw).digest('hex'),
    '00ac1a9390f02f81dc83a7a457e24d3e2a4d86ee7bb287ba4a53b36eb5ef3b98');
  assert.deepEqual(Object.keys(run).sort(),
    ['cloud','comparison','duration','model','moves','restart','returnAt','stations','summary','trail','v']);
  assert.equal(run.v, 1);
  assert.equal(run.duration, 266.9);
  assert.deepEqual(run.summary, {count:80390,exposure:1,voxelCm:12,frames:267,lidarRgb:189241,
    rgbd:131467,rawPoses:2670,modelCalls:1,updates:1236});
  // Every scalar except the binary and the five enumerated modes is a bounded number or boolean.
  JSON.stringify(run, (key,value) => {
    if (key === 'cloud') return undefined;
    if (typeof value === 'string') assert.ok(modes.includes(value), 'unexpected text in public record');
    if (typeof value === 'number') within(value, -1e6, 1e6);
    return value;
  });
});

test('11-byte local cells appear once, at their first display tick, with quantized camera RGB', () => {
  const cloud = Buffer.from(run.cloud, 'base64');
  assert.equal(cloud.toString('base64'), run.cloud);
  assert.equal(cloud.length, run.summary.count * 11);
  let prior = -1;
  const visible = new Set(), times = new Set(), colors = new Set();
  for (let i = 0; i < cloud.length; i += 11) {
    const tick = cloud.readUInt16LE(i);
    within(tick, prior, run.duration*10);
    prior = tick;
    times.add(tick);
    const xyz = [2,4,6].map(k => cloud.readInt16LE(i+k));
    for (const cm of xyz) {
      within(cm, -6000, 6000);
      assert.equal(Math.abs(cm) % run.summary.voxelCm, run.summary.voxelCm / 2);
    }
    visible.add(xyz.join(','));
    for (const k of [8,9,10]) assert.equal(cloud[i+k] % 8, 4);
    colors.add(cloud.readUIntLE(i+8, 3));
  }
  assert.equal(visible.size, run.summary.count);
  assert.equal(times.size, run.summary.frames);
  assert.ok(colors.size > 100);
});

test('the local trail, GNSS outage, checkpoint, observations and return share a single clock', () => {
  const {trail, model, moves, stations, restart, returnAt, duration} = run;
  assert.equal(trail.length, 1337);
  assert.deepEqual(trail[0].slice(0,4), [0,0,0,0]);
  assert.equal(trail.at(-1)[0], duration);
  assert.equal(trail.at(-1)[5], run.summary.updates);
  const transitions = [];
  for (const [i,row] of trail.entries()) {
    assert.equal(row.length, 6);
    const [t,x,y,yaw,mode,updates] = row;
    within(t, 0, duration);
    within(Math.hypot(x,y), 0, 31);
    within(yaw, -3.142, 3.142);
    assert.ok(Number.isInteger(updates));
    if (i) {
      within(t-trail[i-1][0], .099, .201);
      assert.ok(updates >= trail[i-1][5]);
    }
    if (transitions.at(-1) !== mode) transitions.push(mode);
    if (modes.slice(2,5).includes(mode)) assert.equal(updates, 20);
  }
  assert.deepEqual(transitions, modes);
  assert.ok(0 < model[0] && model[0] < model[1] && model[1] < moves[0].t);
  assert.ok(stations[0].t < restart[0] && restart[0] < restart[1] && restart[1] < moves[1].t);
  assert.equal(stations.length, 6);
  assert.equal(moves.length, 6);
  assert.deepEqual(stations.map(s => s.skill), [false,true,true,true,true,true]);
  assert.deepEqual(moves.map(m => m.op), [3,5,7,9,11,13]);
  assert.deepEqual(moves.map(m => m.chosen), [0,10,0,0,10,0]);
  for (const [i,m] of moves.entries()) {
    const station = stations[i];
    assert.ok(m.t < m.end && m.end <= station.t && station.t < (moves[i+1]?.t ?? returnAt));
    assert.equal(m.meters, 5);
    assert.equal(m.depths.length, 19);
    assert.equal(m.ranges.length, 360);
    for (const d of m.depths) within(d, 0, 20);
    for (const r of m.ranges) within(r, .05, 20);
    within(station.clearance, .05, 20);
    within(m.yaw, -3.142, 3.142);
    within(Math.hypot(station.x-m.x,station.y-m.y), 4.9, 5.1);
  }
  assert.ok(returnAt < duration && Math.hypot(trail.at(-1)[1],trail.at(-1)[2]) < .02);
});

test('the learning comparison separates observation planning from the main intent call', () => {
  assert.deepEqual(run.comparison, [
    {run:147,learning:true,stations:6,plannerCalls:1,skillHits:5,steps:15,seconds:262.625},
    {run:148,learning:false,stations:6,plannerCalls:6,skillHits:0,steps:15,seconds:260.948}
  ]);
});

test('all six decisions and all 114 corridor depths recompute from each measured sweep', async () => {
  const {score} = await lab();
  for (const m of run.moves) {
    const result = score(m.ranges, m.meters, false);
    assert.equal(result.choice, m.chosen);
    assert.equal(result.depths.length, m.depths.length);
    for (const [i,d] of result.depths.entries()) {
      // Source returns were archived at 0.1 mm resolution before re-computation.
      within(Math.abs(d-m.depths[i]), 0, .0002);
    }
  }
});

test('unknown beams and incomplete scans cannot authorize even straight travel', async () => {
  const {score} = await lab();
  const input = run.moves[0].ranges;
  assert.equal(score(input.with(0, .0001).with(359, 20)).depths.length, 19);
  const invalid = [null, [], input.slice(1), [...input, 4], Array(360)];
  for (const value of [null,undefined,0,-1,20.0001,Infinity,NaN,'2']) {
    for (const index of [0,180,359]) invalid.push(input.with(index, value));
  }
  for (const scan of invalid) for (const straight of [true,false]) {
    const result = score(scan, 2, straight);
    assert.equal(result.choice, null);
    assert.deepEqual(result.depths, []);
  }
});

test('temporary roadblocks change admissible headings without altering the original scan', async () => {
  const {score} = await lab();
  const ranges = run.moves[0].ranges;
  const original = ranges.slice();
  assert.equal(score(ranges, 5, true).choice, 0);
  assert.equal(score(ranges, 5, true, [2,0]).choice, null);
  const alternate = score(ranges, 5, false, [2,0]).choice;
  assert.ok(Number.isFinite(alternate) && alternate !== 0);
  assert.equal(score(ranges, 5, true, [2,3]).choice, 0);
  assert.equal(score(ranges, 20, false).choice, null);
  assert.deepEqual(ranges, original);
  assert.equal(score(ranges).choice, 0);
});

test('bounded demonstration parser rejects unknown, negated and out-of-range commands', async () => {
  const {parse} = await lab();
  assert.deepEqual(parse('直行2米'), {meters:2,straight:true});
  assert.deepEqual(parse('自主探索5米'), {meters:5,straight:false});
  assert.deepEqual(parse('直行0.2米'), {meters:.2,straight:true});
  assert.deepEqual(parse('自主探索20米'), {meters:20,straight:false});
  assert.deepEqual(parse('explore 5 m'), {meters:5,straight:false});
  assert.deepEqual(parse('straight 2 m'), {meters:2,straight:true});
  assert.deepEqual(parse('STRAIGHT 20M'), {meters:20,straight:true});
  assert.equal(parse('explore 21 m'), null);
  for (const command of [null, undefined, 3, ['直行2米'], '', '原地等待', '直行', '请勿直行2米', '不要自主探索5米', '直行-2米',
    '直行0米', '自主探索0.1米', '直行21米', '直行2公里', '直行2米然后返回']) {
    assert.equal(parse(command), null, String(command));
  }
});

const observerAsset = readFileSync(new URL('../docs/site/harness-observer.js', import.meta.url));
const observerText = observerAsset.toString('ascii');
const observerPrefix = 'window.HARNESS_OBSERVER=';
assert.ok(observerText.startsWith(observerPrefix) && observerText.endsWith(';\n'));
const observer = JSON.parse(observerText.slice(observerPrefix.length, -2));

test('the post-run observer follows the same clock and relative axes through the turn and return', () => {
  assert.ok(observerAsset.length < 500_000);
  assert.equal(createHash('sha256').update(observerAsset).digest('hex'),
    '9f83e5c9b2c9d96222ea1bdf05f0deecefaa6b14c37f46c560c6657e6fea4196');
  assert.deepEqual(Object.keys(observer).sort(), ['joints','scans','sha256','v','world']);
  assert.equal(observer.v, 1);
  assert.deepEqual(Object.keys(observer.sha256).sort(), ['joints','run','scans','world']);
  for (const sha of Object.values(observer.sha256)) assert.match(sha, /^[a-f0-9]{64}$/);
  assert.equal(observer.sha256.run, createHash('sha256').update(raw).digest('hex'));
  const {world} = observer;
  assert.equal(world.length, run.trail.length);
  assert.deepEqual(world[0], [0,0,0,0,0,0,0,0]);
  let farthest = 0;
  for (const [i, row] of world.entries()) {
    assert.equal(row.length, 8);
    const [t,x,y,yaw,v,w,distance,contacts] = row;
    const [time,u,z,heading] = run.trail[i];
    assert.equal(t, time);
    within(Math.hypot(x-u,y-z), 0, .025);
    within(yaw, -3.142, 3.142);
    within(Math.abs(Math.atan2(Math.sin(yaw-heading),Math.cos(yaw-heading))), 0, .002);
    within(Math.abs(v), 0, .281);
    within(Math.abs(w), 0, .421);
    assert.equal(contacts, 0);
    if (i) {
      const [pt,px,py,,,,pd] = world[i-1];
      within(distance-pd, 0, .281*(t-pt)+.0001);
      assert.ok(Math.hypot(x-px,y-py) <= distance-pd+.0003);
    }
    const [,fx,fy] = world[farthest];
    if (Math.hypot(x,y) > Math.hypot(fx,fy)) farthest = i;
  }
  assert.deepEqual(world.find(([t])=>t>=run.returnAt).slice(0,3), [144.2,29.8604,-1.1736]);
  assert.deepEqual(world[farthest].slice(0,3), [149,29.8616,-1.174]);
  assert.deepEqual(world.at(-1), [266.9,.0122,.0006,-3.05156,0,0,59.8922,0]);
});

test('centimetre sweeps retain the observed 4-degree bins at all six departures', () => {
  const packed = Buffer.from(observer.scans, 'base64');
  assert.equal(packed.toString('base64'), observer.scans);
  assert.equal(packed.length, observer.world.length*90*2);
  const cm = (i,k) => packed.readUInt16LE((90*i+k)*2);
  for (let i=0; i<observer.world.length; i++) {
    // The reviewed run has no unknown (zero) returns in these bins.
    for (let k=0; k<90; k++) within(cm(i,k), 1, 2000);
  }
  for (const move of run.moves) {
    const i = observer.world.findLastIndex(([t])=>t<=move.t);
    within(move.t-observer.world[i][0], 0, .201);
    // Up to 0.2 s earlier, while stationary. Account for repeat noise and centimetre rounding.
    for (let k=0; k<90; k++) within(Math.abs(cm(i,k)/100-move.ranges[4*k]), 0, .02);
  }
});

test('the two arms and head retain their native 1 Hz sampling and only one pre-roll pose', () => {
  const {joints} = observer;
  assert.equal(joints.length, 268);
  for (const [i,frame] of joints.entries()) {
    assert.equal(frame.length, 15);
    assert.equal(Math.round(frame[0]*1000), -545+1000*i);
    for (const q of frame.slice(1)) within(Math.abs(q), 0, .28);
  }
  assert.ok(joints.at(-1)[0] <= run.duration && joints.at(-1)[0]+1 > run.duration);
  const gesture = joints.find(([t])=>t===7.455);
  assert.deepEqual([gesture[6], gesture[12], gesture[13]], [.27193,.27193,-.050287]);
});

test('the local decision and command parser work without reading the observer', async () => {
  const {score, parse} = await lab();
  let reads = 0;
  Object.defineProperty(globalThis, 'HARNESS_OBSERVER', {configurable:true, get() {
    reads++;
    throw new Error('a local decision tried to read simulator state');
  }});
  try {
    assert.deepEqual(parse('自主探索5米'), {meters:5,straight:false});
    for (const move of run.moves) assert.equal(score(move.ranges).choice, move.chosen);
    assert.equal(score(run.moves[0].ranges,5,true,[2,0]).choice, null);
    assert.equal(reads, 0);
  } finally {
    delete globalThis.HARNESS_OBSERVER;
  }
});
