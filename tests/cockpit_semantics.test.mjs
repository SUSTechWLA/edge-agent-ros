import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import '../console/web/cockpit-semantics.js';

const {markers, draw} = globalThis.EdgeCockpitSemantics;
function readFixture(path) {
  return readFileSync(new URL(path, import.meta.url));
}
const manifest = JSON.parse(readFixture('../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json'));
const observation = manifest.metadata.semantic[0].observations[0];
const mapBytes = readFixture('../scene/campus.json');
const scene = {...JSON.parse(mapBytes), digest: createHash('sha256').update(mapBytes).digest('hex')};
const observed = {...observation, topic: '/sdd058/semantic/observation'};
const pose = {fresh: true, data: {frame: observation.frame, x: 0, y: 0}, stamp_s: observation.stamp_s + .1};
const prior = {fresh: true, received_at: 1800000000, topic: '/edge/semantic_map', data: scene};
const snapshot = (rows = [observed], sources = {pose, semantics: prior}) =>
  ({now: prior.received_at + .2, sources, cockpit: {semantic_observations: rows}});

test('published survey observation retains ROS time and evidence while authored campus labels retain receipt time', () => {
  const rows = markers(snapshot([observed, observed]), pose.data.frame);
  const candidates = rows.filter(row => row.kind === 'observation');
  assert.equal(candidates.length, 1);
  assert.equal(rows[0], candidates[0]);
  assert.deepEqual(candidates[0], {
    label: observation.label, kind: 'observation', x: observation.point[0], y: observation.point[1],
    frame: observation.frame, source: observation.source_id, sourceKind: observation.source_kind,
    topic: observed.topic, stamp: observation.stamp_s, timeBasis: 'ros',
    evidenceRef: observation.evidence_ref, confidence: observation.confidence,
  });
  const place = rows.find(row => row.label === scene.nodes[0].label);
  assert.deepEqual(place, {
    label: scene.nodes[0].label, kind: 'prior', x: scene.nodes[0].xy[0], y: scene.nodes[0].xy[1],
    frame: scene.frame, source: scene.source, topic: prior.topic, stamp: prior.received_at, timeBasis: 'receipt',
    mapId: scene.id, mapRevision: scene.revision, evidenceRef: scene.digest,
    entity_id:scene.nodes[0].id,map_id:scene.id,map_revision:scene.revision,
  });
});

test('same-frame names keep their published identities and only a corroborated observation gains a binding',()=>{
  const sameName={...prior,data:{...scene,frame:pose.data.frame,nodes:[
    {id:'door-west',label:'门',xy:[1,2]},{id:'door-east',label:'门',xy:[4,2]}],features:[]}};
  const observedDoor={...observed,label:'门',point:[4,2],entity_id:'door-east',map_id:scene.id,map_revision:scene.revision};
  const unverified={...observedDoor,entity_id:'unknown-door',evidence_ref:'a'.repeat(64)};
  const unlabeled={...observedDoor,map_revision:undefined,evidence_ref:'b'.repeat(64)};
  const rows=markers(snapshot([observedDoor,unverified,unlabeled],{pose,semantics:sameName}),pose.data.frame);
  assert.deepEqual(rows.filter(r=>r.kind==='prior').map(r=>r.entity_id).sort(),['door-east','door-west']);
  const linked=rows.find(r=>r.kind==='observation' && r.evidenceRef===observedDoor.evidence_ref);
  assert.equal(linked.entity_id,'door-east');assert.equal(linked.map_id,scene.id);assert.equal(linked.map_revision,scene.revision);
  assert.equal(rows.filter(r=>r.kind==='observation' && !r.entity_id).length,2);
  const publication={map_ref:{id:scene.id,revision:scene.revision},map_atlas:{landmarks:[{id:'door-east',name:'门',status:'confirmed'}]}};
  assert.equal(markers(snapshot([observedDoor],{pose}),pose.data.frame,publication)[0].entity_id,'door-east');
  publication.map_ref.revision='new';
  assert.equal(markers(snapshot([observedDoor],{pose}),pose.data.frame,publication)[0].entity_id,undefined);
});

test('future, expired, unregistered and unattributed observations do not enter the layer', () => {
  for (const changes of [
    {stamp_s: pose.stamp_s + .01}, {stamp_s: pose.stamp_s - 3.01}, {stamp_s: null},
    {frame: 'camera_optical'}, {source_id: ''}, {source_kind: ''}, {topic: ''},
    {evidence_ref: 'missing'}, {point: [Infinity, 0]}, {confidence: -1},
  ]) {
    assert.deepEqual(markers(snapshot([{...observed, ...changes}], {pose}), pose.data.frame), []);
  }
  for (const changes of [{stamp_s: 0}, {fresh: false}, {data: {frame: 'base_link', x: 0, y: 0}}]) {
    assert.deepEqual(markers(snapshot([observed], {pose: {...pose, ...changes}, semantics: prior}), pose.data.frame), []);
  }
  assert.equal(markers(snapshot([observed], {odom: pose}), pose.data.frame).length, 1);
  for (const changes of [{received_at: null}, {received_at: prior.received_at - 3.001},
                         {received_at: prior.received_at + 1}, {fresh: false}, {data: {...scene, frame: 'map'}},
                         {data: {...scene, source: ''}}, {data: {...scene, digest: ''}}]) {
    assert.deepEqual(markers(snapshot([], {pose, semantics: {...prior, ...changes}}), pose.data.frame), []);
  }
  assert.deepEqual(markers({sources: {pose}}, pose.data.frame), []);
});

function recordingCanvas() {
  const labels = [];
  return {labels, save() {}, restore() {}, fillRect() {}, strokeRect() {}, beginPath() {}, arc() {}, fill() {},
    measureText: label => ({width: label.length * 12}), fillText: label => labels.push(label)};
}

test('only actually painted labels provide hit bounds, visible status, and position on the ground', () => {
  const canvas = recordingCanvas();
  const rows = [
    {x: -100, y: 5, kind: 'observation', label: '外侧点'},
    {x: 20, y: 40, kind: 'observation', label: '门厅', sourceKind: 'gazebo_campus_rgbd_lidar_sign'},
    {x: 20, y: 40, kind: 'prior', label: '重叠点'},
    {x: 20, y: 100, kind: 'prior', label: '标注点'},
    {x: 20, y: 160, kind: 'observation', label: '门牌', sourceKind: 'fixture'},
    {x: NaN, y: 16, kind: 'observation', label: '无效点'},
  ];
  const hits = [];
  const project = (x, y, z) => { assert.equal(z, 0); return {sx: x, sy: y}; };
  assert.equal(draw(canvas, rows, project, 600, 240, (row, rect) => hits.push({row, rect})), 3);
  assert.deepEqual(canvas.labels, ['仿真候选 · 门厅', '先验 · 标注点', '观测候选 · 门牌']);
  assert.deepEqual(hits.map(h => h.row), [rows[1], rows[3], rows[4]]);
  for (const {row, rect} of hits) {
    assert.equal(rect.h, 18);
    assert.ok(rect.w > 10 && row.x < rect.x && rect.y <= row.y && row.y < rect.y + rect.h);
  }
  const many = Array.from({length: 18}, (_, i) => ({x: 20, y: 30 + 35 * i, kind: 'prior', label: String(i)}));
  assert.equal(draw(canvas, many, project, 500, 800), 12);

  // Distinct nearby anchors (>= 6px apart) dodge vertically instead of dropping names
  const nearbyCanvas = recordingCanvas();
  const nearby = [
    {x: 120, y: 90, kind: 'observation', label: '橙色器材箱', sourceKind: 'sim_color_marker'},
    {x: 132, y: 96, kind: 'observation', label: '左侧实验台', sourceKind: 'sim_color_marker'},
  ];
  assert.equal(draw(nearbyCanvas, nearby, project, 500, 300), 2);
  assert.deepEqual(nearbyCanvas.labels, ['观测候选 · 橙色器材箱', '观测候选 · 左侧实验台']);
});
