import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const source = readFileSync(new URL('../console/web/map.js', import.meta.url), 'utf8');

function renderer() {
  const elements = new Map(), hits = [], strokes = [], fills = [];
  let path = [];
  const noop = () => {};
  const ctx = {
    setTransform: noop, clearRect: noop, fillText: noop, translate: noop,
    rotate: noop, scale: noop, save: noop, restore: noop, arc: noop,
    closePath: noop, drawImage: noop, putImageData: noop,
    createImageData: (w, h) => ({data: new Uint8ClampedArray(w * h * 4)}),
    beginPath() { path = []; },
    moveTo(x, y) { path.push(['move', x, y]); },
    lineTo(x, y) { path.push(['line', x, y]); },
    stroke() { strokes.push([...path]); },
    fill() { fills.push([...path]); },
    fillRect(x, y) { hits.push([x, y]); },
  };
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      style: {}, dataset: {}, addEventListener: noop, getContext: () => ctx,
      clientWidth: 480, clientHeight: 328,
    });
    return elements.get(id);
  }
  const sandbox = {window: {}, document: {
    getElementById: element, createElement: () => ({getContext: () => ctx}), querySelectorAll: () => [],
  }};
  runInNewContext(source, sandbox);
  return {api: sandbox.window.EdgeMap, element, hits, strokes, fills};
}

const scan = {
  frame: 'laser', mounted_frame: 'base', mount: {x: 0.25, y: 0, yaw: 0},
  angle_min: 0, angle_increment: Math.PI / 2, range_min: 0.1, range_max: 8,
};
const pose = {frame: 'odom', child_frame: 'base', x: 1, y: 2, yaw: Math.PI / 2};
const grid = {frame: 'odom', origin_x: 0, origin_y: 0, origin_yaw: 0,
  resolution: 1, width: 2, height: 2, cells: [0, 0, -1, -1]};
const snapshot = ranges => ({sources: {scan: {stamp_s: 12, fresh: true, data: {...scan, ranges}}}});

test('scan-only view draws separate measured rays in sensor coordinates and leaves gaps blank', () => {
  const {api, element, hits, strokes, fills} = renderer();
  api.update(snapshot([2, null, 1, 8, 0.04]));
  assert.equal(element('map-frame').textContent, 'laser · m');
  assert.match(element('map-notes').textContent, /仅显示激光回波/);
  assert.equal(element('map-empty').hidden, true);
  assert.equal(hits.length, 2);
  assert.equal(fills.length, 0);
  const rays = strokes.at(-1);
  assert.deepEqual(rays.map(point => point[0]), ['move', 'line', 'move', 'line']);
  assert.deepEqual(rays[0], rays[2]);
  assert.ok(rays[1][1] > rays[0][1] && rays[3][1] < rays[2][1]);
});

test('a scan with only invalid or missing returns displays no occupied or free area', () => {
  const {api, element, hits, fills} = renderer();
  api.update(snapshot([null, NaN, -Infinity, 0.05, 8, 9]));
  assert.equal(hits.length, 0);
  assert.equal(fills.length, 0);
  assert.equal(element('map-empty').hidden, false);
  assert.match(element('map-notes').textContent, /无有效回波/);
});

test('map overlay requires the matching child frame, mount and a time-aligned body pose', () => {
  const {api, element, hits} = renderer();
  const state = snapshot([1]);
  state.sources.map = {fresh: true, data: grid};
  api.update(state);
  assert.equal(hits.length, 0);
  assert.match(element('map-notes').textContent, /等待外参与采样时刻/);
  state.sources.pose = {stamp_s: 11.7, data: pose};
  assert.equal(api.registeredScanPose(state, 'odom'), null);
  state.sources.pose.stamp_s = 12;
  state.sources.scan.data.mounted_frame = 'another-base';
  assert.equal(api.registeredScanPose(state, 'odom'), null);
  state.sources.scan.data.mounted_frame = 'base';
  state.sources.scan.data.mount = null;
  assert.equal(api.registeredScanPose(state, 'odom'), null);
  state.sources.scan.data.mount = scan.mount;
  assert.equal(api.registeredScanPose(state, 'map'), null);
  const sensor = api.registeredScanPose(state, 'odom');
  assert.equal(sensor.x, 1);
  assert.equal(sensor.y, 2.25);
  assert.equal(sensor.yaw, Math.PI / 2);
  api.update(state);
  assert.equal(hits.length, 1);
});

test('zoom and fit leave the 2D scale alone in 3D and work on legacy 2D pages', () => {
  const {api, element} = renderer();
  api.update(snapshot([2, 2]));
  const width = () => element('scale-line').style.width;
  const initial = width();
  element('zoom-in').onclick();
  const enlarged = width();
  assert.notEqual(enlarged, initial);
  element('map-stage').dataset.viewMode = '3d';
  for (const button of ['zoom-in', 'zoom-out', 'fit']) {
    element(button).onclick();
    assert.equal(width(), enlarged);
  }
  element('map-stage').dataset.viewMode = '2d';
  element('fit').onclick();
  assert.equal(width(), initial);
});
