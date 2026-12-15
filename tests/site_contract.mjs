/** SDD-117–119, 122–126. Run without a package install, a browser, or any private mission files. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { correspondingFrame, linkTarget, motion } from '../docs/site-src/player/timeline.js';

const root = new URL('../docs/site/', import.meta.url);
const base = new URL('https://sustechwla.github.io/edge-agent-ros/');
const stages = ['start','route','detour','inspect','failure','practice','promote','resume','transfer','report'];
const runIds = ['source-direct-0', 'source-probe1-0', 'validation-challenge-0', 'xl-plaza-slim-challenge-0',
                'xl-avenue-standard-challenge-0', 'xl-courtyard-cylinder-challenge-0'];
const clips = runIds.map(id => 'player/media/' + id + '.mp4');
const series = Array.from({length:216}, (_,i) => 'player/media/run-' + String(i + 1).padStart(3, '0') + '.mp4');
const transferCases = [4, 5, 18, 216].flatMap(n => [[n, true], [n, false]]);
const transferIds = transferCases.map(([n, flat]) =>
  'xl-' + String(n).padStart(3, '0') + (flat ? '-low' : '-high'));
const transferClips = transferIds.map(id => 'player/media/' + id + '.mp4');
const movie='player/media/continuous.mp4';
const patrolFiles=['patrol.html','patrol.css','patrol.js','patrol-data.js',
  'player/media/patrol-129.mp4','player/media/map-129.webp','player/media/poster-129.webp'];
const lab=JSON.parse(textLab());
function textLab(){
  return readFileSync(new URL('lab-data.js',root),'utf8').trim().replace(/^window\.FIELD_LAB=/,'').slice(0,-1);
}
const required = [
  'lab.html','lab.css','lab.js','lab-data.js',
  ...['route','door','bench'].flatMap(id=>['mp4','webp'].map(ext=>'player/media/'+id+'-130.'+ext)),
  ...patrolFiles,
  movie,'player/media/survey-126.mp4','player/field.js','player/overview.js',
  'index.html', 'site.css', 'site.js', 'robot.js', 'robot.webp', 'favicon.svg', 'cover.png',
  'player/index.html', 'player/LICENSE-three.txt', 'LICENSE-XLeRobot.txt', 'LICENSE-three.txt',
  ...clips, ...transferClips, ...series,
];
const allowed = new Set([...required, '404.html']);
const text = file => readFileSync(new URL(file, root), 'utf8').replace(/\r\n/g, '\n');
const patrol=JSON.parse(text('patrol-data.js').trim().replace(/^window\.PATROL=/,'').slice(0,-1));
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

function inventory(prefix = '') {
  const folder = new URL(prefix, root);
  assert.ok(lstatSync(folder).isDirectory(), 'Expected a plain directory: ' + prefix);
  const files = new Set();
  for (const name of readdirSync(folder)) {
    const path = prefix + name;
    if (path === 'player' || path === 'player/media') {
      for (const child of inventory(path + '/')) files.add(child);
      continue;
    }
    assert.ok(allowed.has(path), 'Unexpected public file: ' + path);
    const stat = lstatSync(new URL(path, root));
    assert.ok(stat.isFile() && stat.nlink === 1, 'Expected a standalone file: ' + path);
    // The continuous streams, point cloud and synchronized data each have their own budgets. All archive clips remain bounded at 2 MiB.
    const limit=path==='player/media/route-130.mp4'?8:path==='player/media/patrol-129.mp4' ? 32 : path===movie ? 24 : path==='player/media/survey-126.mp4' ? 15 : path==='player/field.js' ? 12 : path==='player/overview.js' ? 6 : path==='player/index.html' ? 4 : 2;
    assert.ok(stat.size > 0 && stat.size <= limit * 1024 * 1024, 'Check asset size: ' + path);
    files.add(path);
  }
  return files;
}

test('only the reviewed public assets are present, without links to external files', () => {
  const files = inventory();
  for (const path of required) assert.ok(files.has(path), 'Missing ' + path);
  // Preserve the upstream Apache 2.0 license distributed with the XLeRobot geometry.
  assert.equal(sha256(text('LICENSE-XLeRobot.txt')), 'c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4');
  for (const path of files) {
    if (path.endsWith('LICENSE-three.txt')) {
      assert.match(text(path), /MIT License/i);
      assert.match(text(path), /three\.js authors/i);
    }
  }
  const webp = readFileSync(new URL('robot.webp', root));
  assert.equal(webp.toString('ascii', 0, 4), 'RIFF');
  assert.equal(webp.toString('ascii', 8, 12), 'WEBP');
  assert.equal(webp.readUInt32LE(4) + 8, webp.length);
});

test('the software license matches the SPDX license text and four ROS manifests', () => {
  // spdx/license-list-data text/AGPL-3.0-only.txt and text/Apache-2.0.txt (LF)
  assert.equal(sha256(text('../Apache-2.0.txt')), '074e6e32c86a4c0ef8b3ed25b721ca23aca83df277cd88106ef7177c354615ff');
  assert.equal(sha256(text('../LICENSE.md')), 'd8a6cc31abc16b6748c7a21f21611f5a1ec33f67d22ca23d7da1c19b95496bee');
  for (const pkg of ['edge_core', 'edge_gateway', 'edge_interfaces', 'edge_perception_cpp']) {
    const manifest = text('../../src/' + pkg + '/package.xml');
    const licenses = [...manifest.matchAll(/<license\b[^>]*>(.*?)<\/license>/gs)].map(m => m[1].trim());
    assert.deepEqual(licenses, [pkg === 'edge_interfaces' ? 'Apache-2.0' : 'AGPL-3.0-only'], pkg);
  }
});

const perception = JSON.parse(text('../evidence/sdd126/mission.json'));
test('the served RGB points and 3-camera stream match the source scan and one physics audit', () => {
  const meta=JSON.parse(text('../evidence/sdd124/cloud.json'));
  const bytes=readFileSync(new URL('../evidence/sdd124/cloud.bin',root));
  const field=text('player/field.js');
  assert.equal(bytes.length,9*meta.count);
  assert.equal(meta.count,779125);
  assert.equal(sha256(bytes),meta.sha256);
  assert.equal(meta.occupancy_sha256,perception.identity.las);
  assert.deepEqual(meta.stations.map(s=>s.xy),perception.stations.map(s=>s.xy));
  assert.ok(field.includes('Survey.meta='+JSON.stringify(meta)+';'));
  assert.ok(field.includes('Survey.base64="'+bytes.toString('base64')+'";'));
  const raw=text('../evidence/sdd126/mission.json');
  const audit=JSON.parse(text('../evidence/sdd126/audit.json'));
  const video=JSON.parse(text('../evidence/sdd126/eyes.json'));
  assert.equal(sha256(raw),audit.report_sha256);
  assert.equal(video.schema,'edge.xle.eyes.v2');
  assert.equal(video.background,'survey_rgb');
  assert.equal(video.las_group_visible,false);
  assert.equal(video.mission_sha256,sha256(raw));
  assert.equal(video.cloud_sha256,meta.sha256);
  const terrain=readFileSync(new URL('../evidence/sdd126/terrain.webp',root));
  assert.equal(video.terrain_sha256,sha256(terrain));
  assert.ok(field.includes('Survey.terrain="data:image/webp;base64,'+terrain.toString('base64')+'";'));
  const wide=readFileSync(new URL('../evidence/sdd126/overview.bin',root));
  const manifest=text('../evidence/sdd126/overview.json'),overview=JSON.parse(manifest);
  assert.equal(video.overview_sha256,sha256(manifest));
  assert.equal(perception.survey_scope.overview_sha256,sha256(manifest));
  assert.equal(perception.survey_scope.proposal_mode,'frozen_validated_proposal');
  assert.equal(overview.count,495000);
  assert.equal(overview.points_total,332019490);
  assert.equal(overview.points_by_source.reduce((a,b)=>a+b,0),overview.points_total);
  assert.deepEqual(overview.source_sha256,meta.source_sha256);
  assert.equal(overview.near_sha256,meta.sha256);
  assert.equal(wide.length,9*overview.count);
  assert.equal(sha256(wide),overview.sha256);
  assert.ok(text('player/overview.js')==='globalThis.SurveyOverview='+JSON.stringify({meta:overview,base64:wide.toString('base64')})+';\n');
  const beams=JSON.parse(text('../evidence/sdd126/beams.json'));
  assert.equal(beams.run_id,video.run_id);
  assert.equal(beams.frames,video.frames);
  assert.equal(beams.report_sha256,sha256(raw));
  assert.equal(beams.points_sha256,perception.range_sensor.points_sha256);
  assert.equal(beams.beams,72*video.frames);
  assert.deepEqual(beams.counts,{survey:1437,fixture:5111,closure:686,missing:157646});
  assert.equal(perception.perception.reduce((n,[rays])=>n+rays.filter(v=>v===null).length,0),beams.counts.missing);
  assert.equal(video.source_sha256['frames.npz'],audit.frames_sha256);
  assert.equal(video.frames,audit.samples);
  assert.equal(video.frames,perception.samples.length);
  assert.equal(video.frames,perception.perception.length);
  assert.equal(audit.ticks,perception.duration*500);
  assert.equal(video.fps,10);
  assert.equal(perception.dt,1/video.fps);
  assert.ok(text('player/index.html').includes('type="application/json">'+raw+'</script>'));
  checkClip('player/media/survey-126.mp4',video.video_sha256,perception.duration*1000,{width:960,height:540,frameMs:100});
  for(const [rays,pose,items] of perception.perception){
    assert.equal(rays.length,72);
    assert.ok(rays.every(v=>v===null||Number.isFinite(v)&&v>=0&&v<=2.4));
    assert.ok(pose.length===14&&pose.every(Number.isFinite));
    assert.ok(items.length===4&&items.every(p=>p.length===7&&p.every(Number.isFinite)));
  }
});

test('the footprint, camera clock and cargo pixels agree with the archived camera poses',()=>{
  const raw=text('../evidence/sdd126/frustum.json'),optics=JSON.parse(raw);
  const video=JSON.parse(text('../evidence/sdd126/eyes.json'));
  const diag=JSON.parse(text('../evidence/sdd126/diagnostics.json'));
  assert.equal(diag.frustum_sha256,sha256(raw));
  assert.equal(video.frustum_sha256,sha256(raw));
  for(const [file,digest] of Object.entries(diag.sources))assert.equal(digest,video.source_sha256[file]);
  assert.equal(optics.schema,'edge.xle.frustum.v1');
  assert.equal(optics.mission_sha256,video.mission_sha256);
  assert.equal(optics.frames_sha256,video.source_sha256['frames.npz']);
  assert.equal(optics.camera,'front');
  assert.equal(optics.fps,video.fps);
  assert.equal(optics.frames,video.frames);
  assert.equal(optics.samples.length,optics.frames);
  assert.deepEqual(optics.size,video.tiles_xywh.front.slice(2));
  assert.equal(optics.fovy_deg,72);
  for(const [i,row] of optics.samples.entries()){
    const [x,y]=perception.samples[i];
    assert.ok(row.length===14&&row.every(Number.isFinite)&&row[2]>0&&row[5]<0);
    assert.ok(Math.abs(Math.hypot(...row.slice(3,6))-1)<1e-6);
    assert.ok(Math.abs(Math.hypot(row[0]-(x-67)*.4,row[1]-(y-43)*.4)-.10577)<.001,'camera mount '+i);
  }
  assert.equal(diag.repair_plus_4_6s_index,446);
  assert.ok(diag.landmarks.some(l=>l.index===446));
  assert.equal(diag.ground.length,perception.optical.length);
  for(const {aligned,east_shift_20cm:shifted} of diag.ground){
    assert.ok(aligned.matched_count>0&&aligned.mean_rgb_mae<shifted.mean_rgb_mae);
  }
  // Recover the camera basis independently from the four ground intersections
  // used for the overlay, then project the simulated object, including its height.
  const dot=(a,b)=>a.reduce((total,v,i)=>total+v*b[i],0);
  const diff=(a,b)=>a.map((v,i)=>v-b[i]);
  const unit=a=>a.map(v=>v/Math.hypot(...a));
  // Pixel centers have integer indices. For an even-sized image the
  // principal point lies halfway between the two center pixels.
  const [cx,cy]=optics.size.map(n=>(n-1)/2);
  const focal=optics.size[1]/2/Math.tan(optics.fovy_deg*Math.PI/360);
  for(const {index,station,xy_pixels} of diag.landmarks){
    const row=optics.samples[index],p=row.slice(0,3),f=row.slice(3,6);
    const [tl,tr,bl]=[6,8,12].map(k=>{
      const ray=diff([row[k],row[k+1],0],p);
      return ray.map(v=>v/dot(ray,f));
    });
    const right=unit(diff(tr,tl)),up=unit(diff(tl,bl));
    const v=diff(perception.perception[index][2][station].slice(0,3),p);
    const xy=[cx+focal*dot(right,v)/dot(f,v),cy-focal*dot(up,v)/dot(f,v)];
    assert.ok(Math.hypot(...diff(xy,xy_pixels.cargo))<.01,'cargo projection '+index+' '+xy+' / '+xy_pixels.cargo);
  }
});

test('legacy bookmarks preserve event and elapsed time while v2 frames keep their exact index',()=>{
  const old=JSON.parse(text('../evidence/sdd124/mission.json'));
  const previous=old.events.map(e=>[e.id,Math.round(e.t*10)]);
  previous.push([null,old.samples.length]);
  const map=n=>correspondingFrame(n,previous,perception.events,perception.samples.length);
  assert.equal(map(482),446);
  assert.equal(map(436),400);
  assert.equal(map(-1),null);
  assert.equal(map(old.samples.length),null);
  for(const [i,e] of old.events.entries()){
    assert.equal(map(previous[i][1]),Math.round(perception.events.find(v=>v.id===e.id).t*10));
  }
  assert.deepEqual(linkTarget('#perception-v2@446'),{mode:'perception',hash:'#perception-v2@446'});
});

test('the model plan, obstacle, interrupted reach, resumption, release and reinspection have receipts',()=>{
  const d=perception;
  assert.equal(d.schema,'edge.xle.perception.v1');
  assert.equal(d.proposal.calls,1);
  assert.deepEqual(JSON.parse(d.proposal.reply.message.content),d.proposal.plan);
  assert.deepEqual(d.proposal.plan.stations,d.sequence.slice(0,4).map(i=>d.stations[i].name));
  assert.equal(d.events.length,26);
  for(const [i,e] of d.events.entries()){
    assert.ok(!i||e.t>d.events[i-1].t);
    assert.equal(e.parent_event_id,i?d.events[i-1].operation_id:d.task_id);
  }
  assert.ok(d.legs[0].initial.some(p=>String(p)===String(d.blocked)));
  assert.ok(d.legs.every(l=>l.actual.every(p=>String(p)!==String(d.blocked))));
  assert.ok(d.resumed&&d.touch.gap_mm<0&&d.clearance_m>0);
  assert.equal(d.results.length,4);
  assert.equal(new Set(d.results.flatMap(r=>r.operations)).size,28);
  assert.ok(d.results.every(r=>r.success&&r.eligible&&r.lifted&&r.placed));
  assert.equal(d.optical.length,11);
  for(const o of d.optical){
    assert.ok(o.goal[2]>=.737&&o.goal[2]<=.743);
    assert.ok(o.deck.blocks>=60&&o.deck.tilt_deg<=.20&&o.deck.rmse_mm<=.35);
    assert.equal(o.calibration_residual_mm.length,3);
  }
  assert.ok(d.inspections.length===6&&d.inspections.every(x=>x.ok&&x.xy_mm<=14&&x.angle_deg<=10));
  assert.deepEqual(d.sequence,[0,1,2,3,2,3]);
  assert.equal(new Set(d.calls.map(x=>x.operation_id)).size,22);
  assert.ok(d.calls.every((c,i)=>c.ok&&c.repeat===(i>=16)&&c.task_id===(i>=16?d.followup_task_id:d.proposal.task_id)));
  assert.deepEqual(d.skill.summary.sequence,['navigate','dock_check','verify_delivery']);
  assert.deepEqual(d.calls.slice(16).map(c=>c.tool),[...d.skill.summary.sequence,...d.skill.summary.sequence]);
  assert.deepEqual(d.outcomes.map(x=>x.llm_calls),[0,0]);
});

const mission = JSON.parse(text('../evidence/sdd122/mission.json'));
const route = JSON.parse(text('../evidence/sdd122/route.json'));
const telemetry = JSON.parse(text('../site-src/player/clips.json'));

function checkLeg(encoded, leg, where) {
  const bytes = Buffer.from(encoded, 'base64');
  assert.equal(bytes.toString('base64'), encoded, where);
  assert.ok(leg.length > 1 && bytes.length === leg.length * 8, where);
  let distance = 0;
  for (const [j, point] of leg.entries()) {
    const offset = j * 8;
    assert.deepEqual(point, [bytes.readInt32LE(offset) / 1e6, bytes.readInt16LE(offset + 4) / 1e6,
                             j ? bytes.readInt16LE(offset + 6) / 1000 : null], where);
    if (j) distance += Math.hypot(point[0] - leg[j-1][0], point[1] - leg[j-1][1]);
  }
  return distance;
}

function checkTrace(row, where, activeMs, errorM, maskLimit) {
  const {out, dock, arm, sample} = motion(row);
  const distance = checkLeg(row.out, out, where) + checkLeg(row.dock, dock, where);
  const moves = out.length + dock.length - 2; // Each leg includes its origin.
  assert.equal(arm, moves * 50 + 500, where);
  assert.equal(arm + 7200, activeMs, where);
  // Reconstructed from positions quantized to micrometres.
  assert.ok(Math.abs(Math.hypot(...dock.at(-1).slice(0, 2)) - errorM) < 1e-6, where);
  const bay = (out.length - 1) * 50;
  assert.deepEqual(sample(0).xy, out[0], where);
  assert.deepEqual(sample(bay + 499).xy, out.at(-1), where);
  assert.deepEqual(sample(bay + 500).xy, dock[0], where);
  assert.deepEqual(sample(arm).xy, dock.at(-1), where);
  assert.equal(row.joints.length, 7, where);
  for (const [j, angles] of row.joints.entries()) {
    assert.ok(angles.length === 6 && angles.every(Number.isFinite), where);
    assert.equal(sample(arm + (j + 1) * 900 - 1).joint, j, where);
    assert.equal(sample(arm + (j + 1) * 900).joint, j + 1, where);
  }
  const e = row.effects;
  assert.deepEqual(e.map(a => a[0]), [900,1800,2700,3600,4500,5400,6200,6250,6300], where);
  for (const [j, frame] of e.entries()) {
    assert.ok(frame.length === 5 && frame.every(Number.isFinite), where);
    assert.ok(Number.isInteger(frame[1]) && frame[1] >= 0 && frame[1] < maskLimit, where);
    assert.deepEqual(sample(arm + frame[0] - 1).check, e[j - 1], where);
    assert.deepEqual(sample(arm + frame[0]).check, frame, where);
  }
  const gripped = e.slice(1,4).every(a => (a[1] & 3) === 3);
  assert.equal(row.lifted, gripped && e[2][2] > 35 && e[3][2] > 35, where);
  // Only radial and angular errors are public. Check necessary conditions for
  // the recorded placement verdict, without claiming a full 3-D re-score.
  const last = e.slice(-3);
  assert.equal(typeof row.placed, 'boolean', where);
  if (row.placed) {
    for (const a of last) {
      assert.ok(a[1] === 8 && a[3] <= 14 && a[4] <= 10, where);
      for (const b of last) {
        assert.ok(Math.hypot(a[2] - b[2], a[3] - b[3]) <= 1 && Math.abs(a[4] - b[4]) <= 1, where);
      }
    }
  }
  return {bay, moves, distance, gripped};
}

test('the local fixture and the four-station replay have distinct pinned LAS grids', () => {
  const raw = text('../site-src/player/station.json');
  assert.equal(sha256(raw), '4b60a4941ed17e6e7ed8e34184b71ea8c996e2c68b923798ba117ccba5dcbe57');
  const {grid, origin, res} = JSON.parse(raw);
  assert.deepEqual(origin, [-4,-4]);
  assert.equal(res, .4);
  assert.equal(grid.length, 20);
  for (const line of grid) assert.match(line, /^[.?#]{23}$/);
  assert.equal(sha256(text('../evidence/sdd122/route.json')), '0c1c4ecf597f461eae99f5e90fa59cc9a2932a58a1031e0c54713bac221d1d0a');
  assert.equal(route.schema, 'xle.field.replay.v1');
  assert.equal(route.res, .4);
  assert.equal(route.grid.length, 74);
  for (const line of route.grid) assert.match(line, /^[.?#]{118}$/);
  assert.deepEqual(route.visits.map(i => route.path[i]), route.stations.map(s => s.xy));
  assert.deepEqual(route.stations.map(s => s.name), ['广场','林荫道','庭院','北路口']);
  assert.equal(route.scans.length, 4);
  for (const scan of route.scans) {
    assert.equal(scan.length, 72);
    for (const [range, hit] of scan) assert.ok(range > 0 && range <= 6 && /^[.?#]$/.test(hit));
  }
  const blocked = new Set(route.blocked.map(String));
  assert.equal(blocked.size, 1);
  const end = route.stop_index + 1;
  assert.deepEqual(route.path.slice(0,end), route.original.slice(0,end));
  assert.ok(route.original.slice(end).some(p => blocked.has(String(p))));
  assert.ok(route.path.every(p => !blocked.has(String(p))));
  for (const [leg, metres] of [[route.original, route.original_m],[route.path, route.distance_m]]) {
    let distance = 0;
    assert.deepEqual(leg[0], route.stations.at(-1).xy);
    assert.deepEqual(leg[0], leg.at(-1));
    for (const [i,[x,y]] of leg.entries()) {
      assert.equal(route.grid[y][x], '.');
      if (!i) continue;
      const step = Math.hypot(x-leg[i-1][0], y-leg[i-1][1]);
      assert.ok(step > 0 && step <= Math.SQRT2);
      distance += step * route.res;
    }
    assert.equal(+distance.toFixed(4), metres);
  }
  assert.deepEqual([route.original_m, route.distance_m], [41.148, 42.748]);
});

test('the order, interruption and individual transfer decisions agree with all 124 records', () => {
  assert.equal(sha256(text('../evidence/sdd122/mission.json')), 'e9cae9534de2f123914f920a8b2c2e0538511bd4ab02e63740fe62f1beafec9f');
  const {plan, stages: history, summary, records, transfers} = mission;
  assert.equal(mission.schema, 'edge.xlerobot.mission.v1');
  assert.equal(mission.task_id, 'xl-' + mission.trace_id.slice(0,16));
  assert.deepEqual(plan.map(p=>p.id), stages);
  assert.deepEqual(history.map(s=>s.id), stages);
  assert.deepEqual(history.map(s=>s.status),
    ['passed','passed','recovered','passed','failed','passed','passed','recovered','blocked','partial']);
  for (const [i,s] of history.entries()) {
    assert.deepEqual(plan[i].depends_on, i ? [stages[i-1]] : []);
    assert.equal(s.operation_id, mission.task_id + '/' + s.id);
    assert.equal(s.parent_event_id, i ? history[i-1].event_id : null);
    assert.equal(s.receipt_state, s.id === 'promote' ? 'reconciled' : 'verified');
    if (s.run_id) assert.ok(Object.hasOwn(telemetry,s.run_id));
  }
  assert.equal(new Set(history.map(s=>s.event_id)).size, stages.length);
  assert.equal(Object.keys(records).length, 124);
  assert.deepEqual(new Set(history.flatMap(s=>s.run_ids)), new Set(Object.keys(records)));
  for (const key of ['receipt_set_sha256','evidence_sha256']) {
    const hashes = Object.values(records).map(r=>r[key]);
    assert.equal(new Set(hashes).size, 124);
    for (const hash of hashes) assert.match(hash, /^[0-9a-f]{64}$/);
  }
  for (const [id,row] of Object.entries(records)) {
    assert.equal(row.run_id,id);
    assert.equal(row.receipts,7);
    assert.ok(row.dock_mm >= 0 && row.dock_mm < 20);
    assert.equal(row.success, row.reason === 'verified');
    assert.equal(row.success, row.grip_contacts === 2 && row.lift_mm > 35 && row.lifted && row.placed
      && row.position_error_mm <= 14 && row.angle_error_deg <= 10);
  }
  const [start,,detour,,failure,practice,promote,resume,transfer,report] = history;
  assert.deepEqual(start.metrics.sites, route.stations.map(st=>st.id));
  assert.equal(detour.metrics.distance_m,route.distance_m);
  assert.equal(failure.metrics.incident_count,4);
  assert.deepEqual(practice.metrics.probes.map(p=>[p.clearance_mm,p.successes,p.total]), [[0,0,4],[5,4,4]]);
  assert.equal(practice.metrics.candidate_sha256,promote.metrics.candidate_sha256);
  assert.equal(resume.metrics.injected,true);
  assert.equal(resume.metrics.reconciled_op,promote.operation_id);
  assert.equal(resume.metrics.confirmed_sha256,promote.receipt_sha256);
  assert.deepEqual(transfer.metrics.transfers,transfers);
  assert.deepEqual([summary.reconciled,summary.duplicates,summary.records,summary.status],[1,0,124,'partial']);
  assert.equal(report.metrics.transfer_successes,summary.transfer_successes);
  const layouts = new Set(failure.run_ids.map(id=>records[id].layout));
  assert.equal(layouts.size,4);
  for (const t of [promote.metrics,...transfers]) {
    const failed = [];
    let successes = 0, parent = 0, gains = 0, losses = 0;
    for (let i=0;i<8;i++) {
      const old = records[t.target+'-direct-'+i], fresh = records[t.target+'-challenge-'+i];
      assert.equal(old.layout,fresh.layout);
      assert.ok(!layouts.has(fresh.layout));
      layouts.add(fresh.layout);
      assert.equal(fresh.clearance_m,.005);
      assert.equal(fresh.scope,t.scope);
      successes += Number(fresh.success);
      parent += Number(old.success);
      gains += Number(!old.success && fresh.success);
      losses += Number(old.success && !fresh.success);
      if (!fresh.success || fresh.approach_contact || Math.abs(fresh.reach_mm)>2 ||
          Math.abs(fresh.pregrasp_mm-5)>2) failed.push(fresh.run_id);
    }
    assert.deepEqual([t.successes,t.parent,t.gains,t.losses,t.total],[successes,parent,gains,losses,8]);
    assert.deepEqual(t.failed_run_ids,failed);
    assert.equal(t.action, !failed.length && gains && !losses ? 'eligible_in_simulation' : 'keep_parent');
  }
  assert.equal(layouts.size,60);
  assert.deepEqual([summary.validation_successes,summary.validation_total],[8,8]);
  assert.deepEqual([summary.eligible,summary.groups,summary.transfer_successes,summary.transfer_total],[4,6,45,48]);
  assert.equal(transfers.reduce((sum,t)=>sum+t.successes,0),45);
  assert.deepEqual(summary.failed_run_ids,transfers.flatMap(t=>t.failed_run_ids));
  assert.equal(summary.failed_run_ids.length,3);
});

function checkClip(path, digest, activeMs, {width, height, frameMs}) {
  const data = readFileSync(new URL(path, root));
  assert.equal(sha256(data), digest, path);
  assert.equal(data.toString('ascii', 4, 8), 'ftyp', path);
  // These frozen MP4s have one self-contained video track, a version-0
  // media header and a sample size table before the payload.
  const payload = data.indexOf('mdat');
  assert.ok(payload > 0, path);
  const header = data.subarray(0, payload);
  const dref = header.indexOf('dref'), mdhd = header.indexOf('mdhd'), stsz = header.indexOf('stsz');
  const stsd = header.indexOf('stsd'), avc = header.indexOf('avc1', stsd);
  assert.ok(dref > 0 && mdhd > 0 && stsz > 0 && stsd > 0 && avc > stsd && header.indexOf('avcC') > avc, path);
  assert.equal(header.readUInt32BE(dref + 8), 1, path);
  assert.equal(header.toString('ascii', dref + 16, dref + 20), 'url ', path);
  assert.equal(header.readUInt32BE(dref + 20), 1, path); // Self-contained reference.
  assert.equal(header.readUInt16BE(avc + 28), width, path);
  assert.equal(header.readUInt16BE(avc + 30), height, path);
  assert.equal(header[mdhd + 4], 0, path);
  const frames = header.readUInt32BE(stsz + 12);
  const duration = header.readUInt32BE(mdhd + 20) * 1000 / header.readUInt32BE(mdhd + 16);
  assert.equal(duration, frames * frameMs, path);
  assert.equal(frames, Math.ceil(activeMs / frameMs) + 1, path); // Include the initial frame.
}

test('one continuous world binds frame count, timestamps, occupancy, contact and four receipts', () => {
  const raw=text('../evidence/sdd123/world.json');
  const run=JSON.parse(raw);
  const {schema,task_id,video_sha256,dt,samples,duration,events,stations,scans,legs,results,touch}=run;
  const html=text('player/index.html');
  assert.equal(schema,'edge.xle.continuous.v1');
  assert.equal(dt,.1);
  assert.equal(Math.round(duration*1000),100*(samples.length-1));
  checkClip(movie,video_sha256,Math.round(duration*1000),{width:1280,height:720,frameMs:100});
  for(const token of [task_id,video_sha256,'media/continuous.mp4','worldSeek','worldTrace','worldDownload']){
    assert.ok(html.includes(token),token);
  }
  let distance=0;
  for(const [i,row] of samples.entries()){
    assert.ok(row.length===8&&row.every(Number.isFinite));
    const [x,y,speed,,mask]=row;
    assert.equal(route.grid[Math.round(y)][Math.round(x)],'.');
    assert.notDeepEqual([Math.round(x),Math.round(y)],run.blocked);
    assert.ok(speed>=0&&Number.isInteger(mask)&&mask>=0&&mask<=3);
    if(i){
      const jump=Math.hypot(x-samples[i-1][0],y-samples[i-1][1])*route.res;
      assert.ok(jump<.15,'Discontinuous position at '+i);
      distance+=jump;
    }
  }
  assert.ok(Math.abs(distance-run.distance_m)<.1);
  assert.equal(events[0].t,0);
  assert.equal(events.at(-1).id,'report');
  assert.equal(new Set(events.map(e=>e.id)).size,events.length);
  for(const [i,e] of events.entries()){
    assert.equal(e.task_id,task_id);
    assert.ok(e.operation_id&&html.includes(e.operation_id));
    assert.deepEqual(linkTarget('#continuous-'+e.id),{mode:'world',id:e.id,sample:0});
    assert.ok(e.t>=0&&e.t<=duration&&(!i||e.t>events[i-1].t));
    assert.equal(e.parent_event_id,i?events[i-1].operation_id:task_id);
    assert.ok(['passed','failed','recovered','blocked','active'].includes(e.status));
  }
  for(const id of ['detour','touch','repair','resume'])assert.ok(events.some(e=>e.id===id));
  assert.ok(touch.ns/1e9<=events.find(e=>e.id==='touch').t);
  assert.ok(touch.gap_mm<0&&touch.contacts.some(k=>['fixed','moving'].includes(k)));
  assert.equal(stations.length,4);
  assert.ok(scans.length>4);
  for(const s of scans){
    assert.equal(s.rays.length,72);
    assert.ok(s.rays.every(r=>r===null||(Number.isFinite(r)&&r>=0&&r<=2.4)));
    const [x,y]=samples[Math.round(s.t/dt)];
    assert.ok(Math.hypot(s.xy[0]-x,s.xy[1]-y)<.001);
  }
  const operations=[];
  for(const [i,station] of stations.entries()){
    assert.deepEqual(station.xy,route.stations[i].xy);
    const [x,y]=samples[Math.round(legs[i].t/dt)];
    assert.ok(Math.hypot(station.xy[0]-x,station.xy[1]-y)*route.res<.02);
    const r=results[i];
    assert.equal(r.operations.length,7);
    assert.deepEqual([...new Set(r.effects.map(e=>e.operation_id))],r.operations);
    assert.equal(r.success,station.status==='passed');
    assert.equal(r.position_error_mm,station.error_mm);
    if(r.success){
      const lift=r.effects.find(e=>e.stage==='lift');
      const lifted=samples[Math.round(lift.ns/1e9/dt)];
      assert.ok(lifted[3]>35&&lifted[4]===3);
      assert.ok(r.position_error_mm<=14&&r.angle_error_deg<=10&&r.lifted&&r.placed);
    }
    operations.push(...r.operations);
  }
  assert.equal(new Set(operations).size,operations.length);
  assert.equal(run.status,stations.every(s=>s.status==='passed')?'passed':'partial');
});

test('six mission clips bind to the original observation, pose, traces and simulated time', () => {
  assert.equal(sha256(text('../site-src/player/clips.json')), 'dcd48f7499bce5eaf6e4a9e85f48fa3917ad14e387e9992aa7ec051c396295fe');
  assert.deepEqual(Object.keys(telemetry),runIds);
  let frames = 0;
  for (const [i,id] of runIds.entries()) {
    const row = telemetry[id], record = mission.records[id];
    assert.equal(row.run_id,id);
    assert.equal(row.evidence_sha256,record.evidence_sha256);
    const group = id.replace(/-(?:direct|challenge|probe1)-0$/,'');
    assert.equal(row.dx_m, mission.groups[group].cases[0].dx_m);
    assert.equal(row.clearance_m,record.clearance_m);
    assert.ok(Math.abs(1000*row.error_m - record.dock_mm) < 1e-8);
    for (const field of ['lifted','placed','reason']) assert.equal(row[field],record[field]);
    assert.equal(row.effects[0][2],record.reach_mm);
    const contact = row.effects[1][1];
    assert.equal(Number(!!(contact&1)) + Number(!!(contact&2)), record.grip_contacts);
    assert.equal(row.effects[2][2],record.lift_mm);
    assert.deepEqual(row.effects.at(-1).slice(3),[record.position_error_mm,record.angle_error_deg]);
    const {gripped} = checkTrace(row,id,row.active_ms,row.error_m,64);
    assert.equal(gripped,record.success);
    checkClip(clips[i],row.sha256,row.active_ms,{width:864,height:384,frameMs:100});
    frames += row.active_ms/100 + 1;
  }
  assert.equal(frames,1129);
});

function checkEmbedded(player, rows, paths) {
  let cursor = 0;
  for (const [i, row] of rows.entries()) {
    for (const token of [row.out, row.dock, row.sha256]) {
      const pos = player.indexOf(token, cursor);
      assert.ok(pos >= cursor, 'Missing or reordered telemetry for ' + paths[i]);
      cursor = pos + token.length;
    }
  }
}

test('the player embeds the matching local tracks and forbids remote media', () => {
  const player = text('player/index.html');
  assert.ok(/media-src 'self'(?: file:)?;/.test(player), 'Keep the player media local');
  assert.ok(player.includes('media/') && player.includes('.mp4'), 'Missing clip path');
  checkEmbedded(player, Object.values(telemetry), clips);
  for (const id of runIds) assert.ok(player.includes(id),id);
  assert.doesNotMatch(player,/SO-?101|#so-|mission-windows\.csv|id="history"/i);
});

test('the featured XLeRobot pairs reproduce the matching high runs and preserve low failures', () => {
  const source = text('../site-src/player/transfer.json');
  assert.equal(sha256(source), '85a3e95647e1be81b6dd76f67f727187e51ca9838f35e55c5b861018112affe6');
  const rows = JSON.parse(source);
  assert.deepEqual(rows.map(r => [r.window, r.flat]), transferCases);
  assert.equal(new Set(rows.map(r => r.dx_m)).size, 4);
  const original = JSON.parse(text('../site-src/player/xle-series.json'));
  const digests = new Set(original.map(r => r.sha256));
  for (const [i, row] of rows.entries()) {
    const path = transferClips[i];
    const previous = original[row.window - 1];
    assert.ok(!digests.has(row.sha256), 'Reused clip: ' + path);
    digests.add(row.sha256);
    if (row.flat) {
      assert.ok(row.out !== previous.out && row.dock !== previous.dock, path);
      assert.notDeepEqual(row.effects, previous.effects, path);
      assert.notDeepEqual(row.joints, previous.joints, path);
    } else {
      for (const key of ['out','dock','effects','joints']) assert.deepEqual(row[key],previous[key],path);
    }
    assert.ok(Number.isFinite(row.dx_m) && Number.isFinite(row.error_m), path);
    // Preserve opposite outcomes on the same offset.
    if (!row.flat) assert.equal(row.dx_m, rows[i-1].dx_m, path);
    const {gripped} = checkTrace(row, path, row.active_ms, row.error_m, 64);
    assert.equal(row.reason, gripped ? 'verified' : 'grip_lost', path);
    assert.equal(row.lifted, !row.flat, path);
    assert.equal(row.placed, !row.flat, path);
    if (row.flat) {
      const [, contacts, height] = row.effects.at(-1);
      assert.ok((contacts & (16 | 32)) && !(contacts & 8) && height < 0, path);
    }
    checkClip(path, row.sha256, row.active_ms, {width: 1152, height: 512, frameMs: 50});
  }
});

test('the player includes all separate XLeRobot reruns', () => {
  const player = text('player/index.html');
  assert.ok(player.includes('xl-') && player.includes('XLeRobot'), 'Missing transfer selector');
  assert.deepEqual([...player.matchAll(/<button\b[^>]*\bdata-case="(\d+)"/g)].map(m => +m[1]), [4, 5, 18, 216]);
  for (const id of ['mission', 'series', 'xl', 'low', 'high']) {
    assert.ok(player.includes('id="' + id + '"'), 'Missing experiment control: ' + id);
  }
  checkEmbedded(player, JSON.parse(text('../site-src/player/transfer.json')), transferClips);
});

test('homepage charts, stage controls and standalone evidence stay in sync', () => {
  const player = text('player/index.html');
  const home = text('index.html');
  const charts = [...home.matchAll(/<script\b[^>]*\bid=["']evidence["'][^>]*>([\s\S]*?)<\/script>/gi)];
  assert.equal(charts.length, 1, 'Missing or duplicated chart data');
  const chart = JSON.parse(charts[0][1]);
  assert.deepEqual(chart.stages.map(s=>s.id),stages);
  assert.deepEqual([...home.matchAll(/<button\b[^>]*\bdata-stage="([^"]+)"/g)].map(m=>m[1]),stages);
  assert.deepEqual([...home.matchAll(/<button\b[^>]*\bdata-layer="([^"]+)"/g)].map(m=>+m[1]),[0,1,2,3]);
  for (const [i,s] of mission.stages.entries()) {
    for (const key of ['title','detail','status']) assert.equal(chart.stages[i][key], s[key]);
    assert.ok(player.includes(s.receipt_sha256),'Missing stage receipt '+s.id);
  }
  for (const key of ['grid','stations','original','path','blocked','visits','stop_index']) {
    assert.deepEqual(chart.route[key],route[key]);
  }
  const station = JSON.parse(text('../site-src/player/station.json'));
  for (const line of [...route.grid,...station.grid]) assert.ok(player.includes(line),'Missing map crop');
  for (const record of Object.values(mission.records)) {
    assert.ok(player.includes(record.evidence_sha256) && player.includes(record.receipt_set_sha256),record.run_id);
  }
  for (const id of ['mission','system','learning','research','orbit','reset','mesh','explode','share',
                    'scrub','prev','next','jump','groups']) assert.ok(home.includes('id="'+id+'"'),id);
  assert.equal(chart.groups.length,6);
  for (const [i,group] of chart.groups.entries()) {
    const t = mission.transfers[i];
    assert.equal(group.target,t.target);
    assert.equal(group.kept,t.action === 'keep_parent');
    assert.deepEqual(group.trials,Array.from({length:8},(_,n)=>mission.records[t.target+'-challenge-'+n].success));
  }
  assert.ok(player.includes("connect-src 'none'"), 'Keep the standalone player offline');
  assert.ok(player.includes('hashchange') && player.includes('mission-') && player.includes('run-'));
  assert.match(player,/<button id="explore"/);
  assert.doesNotMatch(player.match(/<div class="modes"[^>]*>([\s\S]*?)<\/div>/)[1],/aria-pressed="true"/);
  assert.ok(player.includes('href="#experiment-practice"')&&player.includes('href="#perception-repair"'));
  assert.ok(player.includes('id="world"'));
  assert.deepEqual([...player.matchAll(/<button\b[^>]*\bdata-camera="([^"]+)"/g)].map(m=>m[1]),['scene','front','wrist']);
  for (const id of ['order','chapters','before','after','flow','field','all','map','slate','time','proof',
                    'results','recovery','copy','download','media','play','joints','slider']) {
    assert.ok(player.includes('id="'+id+'"'),id);
  }
});

test('the player resolves mission, archive and paired deep links with a safe default', () => {
  for(const hash of ['','#window-9','#window-216','#perception-repair','#perception@436']){
    assert.deepEqual(linkTarget(hash), {mode:'perception',hash});
  }
  assert.deepEqual(linkTarget('#mission-practice'), {mode:'perception',hash:'#perception-repair'});
  assert.ok(perception.events.some(e=>e.id==='repair'));
  for (const hash of ['#run-0','#run-217','#mission-','#xl-004','#xl-04-high']) {
    const dest = linkTarget(hash);
    assert.deepEqual(dest,{mode:'world',sample:0,id:null},hash);
  }
  assert.deepEqual(linkTarget('#continuous@495'),{mode:'world',sample:495,id:null});
  for (const key of stages) {
    const dest={mode:'mission',key,id:null};
    assert.deepEqual(linkTarget('#experiment-'+key),dest);
    if(key!=='practice')assert.deepEqual(linkTarget('#mission-'+key),dest);
  }
  for(const id of mission.stages.find(s=>s.id==='practice').run_ids){
    for(const prefix of ['mission','experiment']){
      assert.deepEqual(linkTarget('#'+prefix+'-practice/'+id),{mode:'mission',key:'practice',id});
    }
  }
  for (const id of runIds.slice(3)) {
    assert.deepEqual(linkTarget('#mission-transfer/'+id),{mode:'mission',key:'transfer',id});
  }
  for (let index=0;index<216;index++) assert.deepEqual(linkTarget('#run-'+(index+1)),{mode:'series',index});
  for (const key of transferIds) assert.deepEqual(linkTarget('#'+key),{mode:'xl',key});
});

function checkLink(file, value, files, navigation = false) {
  if (value === 'data:,' || value.startsWith('data:image/')) return;
  const url = new URL(value, new URL(file, base));
  if (navigation && url.origin !== base.origin) {
    assert.equal(url.protocol, 'https:', 'Non-HTTPS navigation: ' + value);
    return;
  }
  assert.equal(url.origin, base.origin, 'Assets must load locally: ' + value);
  assert.ok(url.pathname.startsWith(base.pathname), 'Outside the project: ' + value);
  const path = decodeURIComponent(url.pathname.slice(base.pathname.length)) + (url.pathname.endsWith('/') ? 'index.html' : '');
  assert.ok(files.has(path), file + ' links to missing ' + value);
  if (url.hash && path.endsWith('.html')) {
    const id = decodeURIComponent(url.hash.slice(1));
    if(path==='lab.html'){
      assert.ok(['route','bench','door'].includes(id)||lab.route.chapters.some(c=>c.id===id),'Invalid lab step: '+id);
    }else if(path==='patrol.html'){
      assert.ok(patrol.events.some(e=>e.kind===id||e.id===id),'Invalid patrol event: '+id);
    }else if(path==='player/index.html'&&/^perception-v2@\d+$/.test(id)){
      assert.ok(Number(id.split('@')[1])<perception.samples.length,'Unknown perception frame: '+id);
    } else if(path==='player/index.html'&&id.startsWith('perception-')){
      assert.ok(perception.events.some(e=>'perception-'+e.id===id),'Unknown perception stage: '+id);
    } else if (path === 'player/index.html' && /^(mission|experiment)-/.test(id)) {
      const [key,variant,...more] = id.slice(id.indexOf('-')+1).split('/');
      assert.ok(stages.includes(key) && !more.length, 'Invalid mission stage: ' + id);
      if (variant !== undefined) {
        assert.ok((key==='transfer' && runIds.slice(3).includes(variant)) ||
          (key==='practice' && mission.stages.find(s=>s.id===key).run_ids.includes(variant)),
          'Invalid experiment record: ' + id);
      }
    } else if (path === 'player/index.html' && /^(?:window|run)-[1-9]\d*$/.test(id)) {
      assert.ok(Number(id.split('-')[1]) <= 216, 'Invalid replay index: ' + id);
    } else if (path === 'player/index.html' && id.startsWith('xl-')) {
      assert.ok(transferIds.includes(id), 'Invalid XLeRobot rerun: ' + id);
    } else {
      assert.ok([...text(path).matchAll(/\bid=["']([^"']+)["']/gi)].some(m => m[1] === id),
                path + ' missing fragment ' + id);
    }
  }
}

test('relative assets, anchors and replay entry points work at the repository subpath', () => {
  const files = inventory();
  for (const file of files) {
    if (!/\.(html|svg|js|css)$/.test(file)) continue;
    const src = text(file);
    assert.doesNotMatch(src, /(?:\b(?:WebSocket|EventSource|RTCPeerConnection)\s*\(|\/cmd_vel\b|\/rosbridge\b|\/agent\/(?:tasks|tools)\b|navigator\.(?:serial|usb|bluetooth)\b)/i, file);
    assert.doesNotMatch(src, /(?:[a-z]:[\\/]+(?:users|project)[\\/]|\/home\/[^/]+\/|https?:\/\/(?:localhost|127\.0\.0\.1)\b)/i, file);
    if (file.endsWith('.js')) {
      const js = spawnSync(process.execPath, ['--input-type=module', '--check'], {input: src, encoding: 'utf8'});
      assert.equal(js.status, 0, file + ': ' + js.stderr?.slice(0, 300));
    }
    if (file.endsWith('.css')) {
      for (const m of src.matchAll(/url\(\s*['"]?([^'")\s]+)['"]?\s*\)/gi)) checkLink(file, m[1], files);
    }
    if (!/\.(html|svg)$/.test(file)) continue;
    const markup = src.replace(/<script\b([^>]*)>[\s\S]*?<\/script>/gi, '<script$1></script>');
    assert.doesNotMatch(markup, /<(?:base|iframe|form|object|embed)\b/i, file);
    for (const [tag, name] of markup.matchAll(/<([a-z][\w:-]*)\b[^>]*>/gi)) {
      for (const [, attr, value] of tag.matchAll(/\s(src|href|poster)\s*=\s*["']([^"']+)["']/gi)) {
        checkLink(file, value, files, name.toLowerCase() === 'a' && attr.toLowerCase() === 'href');
      }
    }
  }
  const home = text('index.html');
  const controller = text('site.js');
  assert.match(controller, /player\/index\.html#experiment-/);
  assert.match(controller, /\.src\s*=\s*['"]robot\.js['"]/);
  assert.doesNotMatch(controller, /\b(?:fetch|XMLHttpRequest|sendBeacon)\s*\(/);
  for (const [, value] of controller.matchAll(/\.src\s*=\s*['"]([^'"]+)['"]/g)) checkLink('index.html', value, files);
  assert.ok(home.includes('class="btn" href="lab.html"'), 'No field experiment');
  assert.ok(home.includes('href="patrol.html"'), 'No continuous baseline');
  assert.ok(home.includes('href="player/index.html#experiment-transfer"'), 'No transfer link');
  assert.doesNotMatch(home,/SO-?101|#so-|mission-windows\.csv/i);
  for(const prefix of ['mission','experiment']){
    for (const key of stages) checkLink('index.html','player/index.html#'+prefix+'-'+key,files,true);
    for (const id of mission.stages.find(s=>s.id==='practice').run_ids){
      checkLink('index.html','player/index.html#'+prefix+'-practice/'+id,files,true);
    }
    for(const id of ['source-direct-0','source-probe1-4','source-probe1-0/extra']){
      assert.throws(()=>checkLink('index.html','player/index.html#'+prefix+'-practice/'+id,files,true));
    }
  }
  for (const id of transferIds) checkLink('index.html', 'player/index.html#' + id, files, true);
  for (const id of ['xl-004', 'xl-04-low', 'xl-006-low', 'xl-216-extra']) {
    assert.throws(() => checkLink('index.html', 'player/index.html#' + id, files, true), /Invalid XLeRobot/);
  }
  for (const n of [4, 5, 18, 216]) {
    checkLink('index.html', 'player/index.html#window-' + n, files, true);
    checkLink('index.html', 'player/index.html#run-' + n, files, true);
  }
  for (const id of runIds.slice(3)) checkLink('index.html', 'player/index.html#mission-transfer/'+id, files, true);
  for (const id of ['mission-invented','mission-start/unbound','mission-transfer/source-direct-0',
                    'mission-transfer/'+runIds[4]+'/extra','run-0','run-217','so-4']) {
    assert.throws(() => checkLink('index.html','player/index.html#'+id,files,true));
  }
});

test('the homepage embeds both arms, cameras and chassis of the pinned XLeRobot assembly', () => {
  const model = JSON.parse(text('../site-src/player/xlerobot.json'));
  const renderer = text('robot.js');
  assert.equal(model.revision, '7af6d56384391a04f5e9ec4978639eb59c0bf113');
  assert.equal(model.urdf, 'c1d7393bafabe76c77f634f00f3d46984996d953566edaa584fdd3045d817ce0');
  assert.ok(renderer.includes(model.revision) && renderer.includes(model.urdf));
  assert.equal(model.joints.length, 31);
  const mounts = Object.fromEntries(model.joints.map(([name, , , xyz]) => [name, xyz]));
  assert.deepEqual(mounts.arm_base_joint, [.065, -.133, .76]);
  assert.deepEqual(mounts.arm_base_joint_2, [.065, .133, .76]);
  assert.deepEqual(mounts.top_base_joint, [.2, 0, .73]);
  const links = new Set(['root']);
  for (const [name, parent, child] of model.joints) {
    assert.ok(links.has(parent) && !links.has(child), name);
    links.add(child);
  }
  for (const link of ['base_link', 'Moving_Jaw', 'Moving_Jaw_2', 'Right_Arm_Camera', 'Left_Arm_Camera', 'head_camera_link']) {
    assert.ok(links.has(link), link);
  }
  assert.equal(model.visuals.length, 39);
  for (const [link, key] of model.visuals) assert.ok(links.has(link) && Object.hasOwn(model.meshes, key), key);
  assert.equal(Object.keys(model.meshes).length, 24);
  let triangles = 0;
  for (const [key, mesh] of Object.entries(model.meshes)) {
    assert.ok(renderer.includes(mesh.data) && renderer.includes(mesh.sha256), key);
    const bytes = Buffer.from(mesh.data, 'base64');
    const start = mesh.count * 6; // Three unsigned 16-bit coordinates per vertex.
    assert.ok(start > 0 && bytes.length > start && (bytes.length - start) % 6 === 0, key);
    for (let j = start; j < bytes.length; j += 2) assert.ok(bytes.readUInt16LE(j) < mesh.count, key);
    triangles += (bytes.length - start) / 6;
  }
  assert.equal(triangles, 97584);
});

test('the public entry points embed a compact, animated model and a reduced-motion poster', () => {
  for (const file of ['../../README.md','../README.en.md']) {
    const doc = text(file);
    assert.match(doc, /assets\/showcase\/orbit\.webp/);
    assert.match(doc, /git clone --depth 1 https:\/\/github\.com\/SUSTechWLA\/edge-agent-ros\.git/);
    assert.match(doc, /node docs\/site-src\/inspect\.cjs failure/);
    assert.doesNotMatch(doc, /ChaosOrderAI|localhost:8910/);
  }
  assert.match(text('../../README.md'), /prefers-reduced-motion: reduce/);
  assert.match(text('../../README.md'), /^## 快速运行$/m);
  const gif = readFileSync(new URL('../assets/showcase/orbit.webp',root));
  assert.equal(gif.readUInt32LE(4)+8,gif.length);
  assert.ok(gif.length < 2 * 1024 * 1024 && gif.includes(Buffer.from('ANIM')));
  for (const [file,w,h] of [['cover.png',1280,640],['../assets/showcase/poster.png',1280,504]]) {
    const bytes=readFileSync(new URL(file, root));
    assert.ok(bytes.length < 1024*1024);
    assert.equal(bytes.readUInt32BE(16),w);
    assert.equal(bytes.readUInt32BE(20),h);
  }
  assert.match(text('index.html'),/og:image" content="https:\/\/sustechwla\.github\.io\/edge-agent-ros\/cover\.png/);
});

test('offline inspection exposes all ten receipts, the failed pickup and the partial outcome', () => {
  function run(file,arg) {
    return spawnSync(process.execPath,[file,arg],{cwd:new URL('../site-src/',root),encoding:'utf8'});
  }
  for (const stage of mission.stages) {
    const res=run('inspect.cjs',stage.id);
    assert.equal(res.status,0,res.stderr);
    for (const part of [mission.order,stage.title,stage.status,stage.operation_id,stage.receipt_sha256]) {
      assert.ok(res.stdout.includes(part),stage.id);
    }
    if (stage.id === 'failure') assert.match(res.stdout,/grip_lost[\s\S]+Pregrasp -19\.46 mm/);
    if (stage.id === 'report') for (const id of mission.summary.failed_run_ids) assert.ok(res.stdout.includes(id));
  }
  for (const invalid of ['0','217','-2','1.5','a','04']) assert.equal(run('inspect.cjs',invalid).status,2);
  const chart=run('chart.cjs','--check');
  assert.equal(chart.status,0,chart.stderr);
});

test('the eight featured runs are drawn from 216 complete paired XLeRobot trials', () => {
  const csv=text('../evidence/sdd119/xlerobot.csv');
  assert.equal(createHash('sha256').update(csv).digest('hex'),'d811794dd6616fc886599e97a0a874e84dcbf64ddee127a265794dae987dc8bf');
  const samples=JSON.parse(text('../site-src/player/transfer.json'));
  const [head,...runs]=csv.trim().split('\n');
  assert.equal(runs.length,432);
  let dx, images=0;
  for(const [i,line] of runs.entries()){
    const fields=line.split(',');
    assert.equal(fields.length,head.split(',').length);
    const [n,pose,x,out,dock,grip,lift,align,placed,passed,reason,error,angle,receipts,ms,frames]=fields;
    assert.equal(+n,1+Math.floor(i/2));
    const low=i%2===0;
    assert.equal(pose,low?'low':'high');
    if(low)dx=+x;
    assert.equal(+x,dx);
    assert.ok(Math.abs(dx)<.002 && +out<20 && +dock<20);
    assert.equal(+receipts,7);
    assert.equal(+ms,18800);
    assert.equal(reason,low?'grip_lost':'verified');
    assert.equal(+placed,Number(!low));
    assert.equal(+passed,Number(!low));
    if(!low)assert.ok(+grip===2 && +lift>35 && +align>35 && +error<1.2 && +angle<1);
    const sample=samples.find(r=>r.window===+n&&r.flat===low);
    assert.equal(+frames,sample?189:0);
    images+=+frames;
    if(!sample)continue;
    assert.equal(sample.dx_m,+x);
    assert.equal(sample.effects[2][2],+lift);
    assert.equal(sample.effects.at(-1)[3],+error);
    assert.equal(sample.reason,reason);
  }
  assert.equal(images,1512);
});

test('each archive window uses XLeRobot imagery and the matching high approach record', () => {
  const source=text('../site-src/player/xle-series.json');
  assert.equal(sha256(source),'707e152d7e639ae11fd6b27cadb32883ae87a27e523e1904c18f7aa6b9a9dc43');
  const rows=JSON.parse(source);
  const csv=text('../evidence/sdd119/xlerobot.csv').trim().split('\n').slice(1).filter(line=>line.split(',')[1]==='high');
  assert.equal(rows.length,216);
  assert.equal(csv.length,216);
  const others=[...Object.values(telemetry),...JSON.parse(text('../site-src/player/transfer.json'))];
  const digests=new Set(others.map(r=>r.sha256));
  assert.equal(digests.size,14);
  for(const [i,row] of rows.entries()){
    const [n,,dx,,dock,,lift,align,placed,passed,reason,error,angle,,duration]=csv[i].split(',');
    assert.equal(i+1,row.window);
    assert.equal(row.window,+n);
    assert.equal(row.flat,false);
    assert.equal(row.dx_m,+dx);
    assert.ok(Math.abs(1000*row.error_m-dock)<.00001);
    assert.equal(row.effects[2][2],+lift);
    assert.equal(row.effects[3][2],+align);
    assert.equal(row.placed,Boolean(+placed));
    assert.equal(row.placed && row.lifted,Boolean(+passed));
    assert.deepEqual(row.effects.at(-1).slice(3),[+error,+angle]);
    assert.equal(row.reason,reason);
    assert.equal(row.active_ms,+duration);
    assert.ok(!digests.has(row.sha256));
    digests.add(row.sha256);
    assert.equal(checkTrace(row,series[i],row.active_ms,row.error_m,64).gripped,true);
    checkClip(series[i],row.sha256,row.active_ms,{width:864,height:384,frameMs:100});
  }
  const html=text('player/index.html');
  assert.ok(html.includes('id="series"'));
  checkEmbedded(html,rows,series);
  assert.equal(rows[8].effects[2][2],54.4745);
});

test('SDD-129 links a single load, closure, stop, replan, handover and return to the decoded frame clock',()=>{
  const record=JSON.parse(text('../evidence/sdd129/record.json'));
  const {samples,events,fps}=patrol;
  assert.equal(sha256(text('patrol-data.js')),record.data_sha256);
  assert.equal(patrol.schema,'edge.xle.patrol.v1');
  assert.equal(samples.length,record.frames);
  assert.equal(fps,24);
  assert.equal(samples.at(-1)[0],record.nominal.duration);
  assert.equal(patrol.distance,record.nominal.distance_m);
  assert.equal(patrol.stops.length,15);
  assert.deepEqual(events.filter(e=>e.kind!=='observe').map(e=>e.kind),
    ['start','load','closure','stopped','replanned','unload','finish']);
  assert.deepEqual(events.map(e=>e.leg),[0,1,2,3,4,5,6,6,6,6,7,8,9,10,11,12,13,14]);
  for(const e of events){
    assert.equal(e.t,samples[e.frame][0]);
    assert.deepEqual(Object.keys(e).sort(),['frame','id','kind','leg','t']);
  }
  const [[l,b],[r,t]]=patrol.closure;
  assert.ok(patrol.original.some(([x,y])=>l<x&&x<r&&t<y&&y<b));
  for(const [i,row] of samples.entries()){
    const [time,x,y,,,distance]=row;
    assert.equal(row.length,7);assert.ok(row.every(Number.isFinite));
    assert.ok(x>0&&x<172&&y>0&&y<84);
    if(i)assert.ok(time>samples[i-1][0]&&distance>=samples[i-1][5]);
    if(i>=events[6].frame)assert.ok(x<l||x>r||y<t||y>b);
  }
  const name='patrol-129.mp4';
  checkClip('player/media/'+name,record.media[name],Math.floor((samples.length-1)*1000/fps),
    {width:1920,height:540,frameMs:1000/fps});
  for(const f of ['map-129.webp','poster-129.webp'])
    assert.equal(sha256(readFileSync(new URL('player/media/'+f,root))),record.media[f]);
});

test('SDD-130 binds each rendered frame to its own relative measurements and source',()=>{
  const rec=JSON.parse(text('../evidence/sdd130/record.json'));
  assert.equal(sha256(text('lab-data.js')),rec.sha256);
  assert.deepEqual(Object.keys(lab),['route','door','bench']);
  for(const id of Object.keys(lab)){
    const clip=rec.clips[id],{samples,fps}=lab[id];
    assert.equal(clip.frames,samples.length);
    assert.equal(clip.fps,fps);
    const path='player/media/'+id+'-130';
    checkClip(path+'.mp4',clip.mp4,Math.floor((samples.length-1)*1000/fps),
      {width:960,height:540,frameMs:1000/fps});
    assert.equal(sha256(readFileSync(new URL(path+'.webp',root))),clip.webp);
    for(const [i,row] of samples.entries()){
      assert.equal(row.length,id==='route'?5:9);
      assert.ok(row.every((v,j)=>Number.isFinite(v)||(id==='route'&&j===4&&v===null)));
      if(i)assert.ok(row[0]>samples[i-1][0]);
      if(id!=='route')assert.equal(row[0],i/fps);
    }
    if(id==='route')continue;
    assert.equal(clip.unrelated_doors_closed,true);
    assert.deepEqual(clip.events,lab[id].events);
    assert.ok(clip.contact_steps>0&&clip.peak_n>0);
    assert.ok(Math.abs(Math.max(...samples.map(s=>s[8]))-clip.peak_n)<.00001);
  }
  const {route,door,bench}=lab;
  assert.deepEqual(route.chapters.map(c=>c.id),['load','press','road','stop','detour','enter','deliver','return']);
  assert.deepEqual(route.chapters.map(c=>c.frame),[0,84,192,264,312,376,480,520]);
  assert.equal(route.samples.at(-1)[0],1388.4);
  assert.equal(route.samples.at(-1)[1],rec.distance);
  assert.ok(route.samples.every((s,i)=>!i||s[1]>=route.samples[i-1][1]));
  assert.deepEqual(route.samples.filter((s,i)=>!i||s[3]!==route.samples[i-1][3]).map(s=>s[3]),[0,1,0]);
  const e=door.events;
  assert.ok(e.touch_s<e.pressed_s&&e.pressed_s<e.retracted_s&&e.retracted_s<e.opened_s);
  assert.ok(door.samples.every(([t,,,l,r])=>t>e.retracted_s||Math.max(l,r)<.001));
  assert.ok(Math.min(...door.samples.at(-1).slice(3,5))>=1.54);
  assert.ok(bench.samples.every(([,,,l,r])=>l===0&&r===0));
  assert.ok(Math.abs(bench.samples.at(-1)[5]-90.428)<.01);
});
