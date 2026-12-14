/** SDD-117–119. Run without a package install, a browser, or any private mission files. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { motion } from '../docs/site-src/player/timeline.js';

const root = new URL('../docs/site/', import.meta.url);
const base = new URL('https://sustechwla.github.io/edge-agent-ros/');
const clips = Array.from({length: 216}, (_, i) => 'player/media/' + String(i + 1).padStart(3, '0') + '.mp4');
const series = clips.map(path => path.replace('media/', 'media/run-'));
const transferCases = [4, 5, 18, 216].flatMap(n => [[n, true], [n, false]]);
const transferIds = transferCases.map(([n, flat]) =>
  'xl-' + String(n).padStart(3, '0') + (flat ? '-low' : '-high'));
const transferClips = transferIds.map(id => 'player/media/' + id + '.mp4');
const required = [
  'index.html', 'site.css', 'site.js', 'robot.js', 'robot.webp', 'favicon.svg', 'cover.png',
  'player/index.html', 'player/LICENSE-three.txt', 'LICENSE-XLeRobot.txt', 'mission-windows.csv',
  ...clips, ...transferClips, ...series,
];
const allowed = new Set([...required, '404.html', 'LICENSE-three.txt']);
const text = file => readFileSync(new URL(file, root), 'utf8').replace(/\r\n/g, '\n');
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
    assert.ok(stat.size > 0 && stat.size <= 2 * 1024 * 1024, 'Check asset size: ' + path);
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

test('the public CSV is the frozen 216-window simulation, including its failures', () => {
  const csv = text('mission-windows.csv');
  const [head, ...lines] = csv.trimEnd().split('\n');
  assert.equal(head, 'window,start_h,end_h,result,reason,learning,reconciled,distance_m,error_m,begin_pct,end_pct,charge_ms,interrupted_ms,learning_ms,active_ms,decision');
  assert.equal(lines.length, 216);
  let failures = 0, charges = 0, breaks = 0, reconciled = 0, physics = 0, level = 65;
  for (const [i, line] of lines.entries()) {
    const cells = line.split(',');
    assert.equal(cells.length, 16);
    const [id, begin, end, result, reason, learning, replay, , , chargeIn, chargeOut, charging, gap, fit, active, decision] = cells;
    assert.equal(+id, i + 1);
    assert.ok(Math.abs(+begin - i / 3) <= .0000005 && Math.abs(+end - (i + 1) / 3) <= .0000005);
    assert.equal(result, i < 4 ? 'FAILED' : 'SUCCEEDED');
    assert.equal(reason, i < 4 ? 'grip_lost' : 'verified');
    assert.equal(learning, i < 3 ? 'parent' : i === 3 ? 'trigger' : 'promoted');
    assert.equal(+fit, i === 3 ? 97660 : 0);
    assert.equal(+replay, Number(i % 12 === 3));
    assert.equal(+chargeIn, level);
    level = +chargeOut;
    assert.ok(level >= 20 && level <= 100);
    assert.equal(decision, +charging ? 'DIVERT_TO_CHARGE' : 'PROCEED');
    assert.ok(+active > 0 && +active + +charging + +gap + +fit <= 1200000);
    failures += Number(result === 'FAILED');
    charges += Number(+charging > 0);
    breaks += Number(+gap > 0);
    reconciled += +replay;
    physics += +active;
  }
  assert.deepEqual({failures, charges, breaks, reconciled, physics},
                   {failures: 4, charges: 37, breaks: 8, reconciled: 18, physics: 4061000});
  // Line endings differ across Windows and Linux checkouts.
  assert.equal(createHash('sha256').update(csv).digest('hex'),
               'ab0d99140dd436dfdc9a737eea42d18a25c312dddd0c7f7340dd27503a347b50');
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

const telemetry = () => JSON.parse(text('../site-src/player/telemetry.json'));
const windows = () => text('mission-windows.csv').trimEnd().split('\n').slice(1).map(s => s.split(','));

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

test('telemetry reproduces movement, pauses and the timestamp of each observation', () => {
  const {grid, origin, res, rows} = telemetry();
  const csv = windows();
  assert.deepEqual(origin, [-4, -4]);
  assert.equal(res, .4);
  assert.equal(grid.length, 20);
  for (const line of grid) assert.match(line, /^[.?#]{23}$/);
  assert.equal(rows.length, csv.length);
  let samples = 0;
  for (const [i, row] of rows.entries()) {
    const where = 'window ' + (i + 1);
    const {bay, moves, distance, gripped} = checkTrace(row, where, +csv[i][14], +csv[i][8], 16);
    samples += moves;
    assert.ok(Math.abs(distance - csv[i][7]) < 3e-6, where);
    assert.equal(row.placed, true, where);
    let cursor = bay, charging = 0, gap = 0;
    for (const [from, to, amps] of row.charge) {
      assert.ok(from === cursor && to > from && (amps === 0 || amps === 8), where);
      if (amps === 0) gap += to - from;
      else charging += to - from;
      cursor = to;
    }
    assert.equal(charging, +csv[i][11], where);
    assert.equal(gap, +csv[i][12], where);
    assert.equal(row.lifted && row.placed, csv[i][3] === 'SUCCEEDED', where);
    assert.equal(gripped ? 'verified' : 'grip_lost', csv[i][4], where);
  }
  assert.equal(samples, 47956);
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

test('the 216 local H.264 clips match the pinned telemetry and each window duration', () => {
  assert.equal(sha256(text('../site-src/player/telemetry.json')),
               '686521387aa089b005d5bb79ca6df41e08ae2ddd46d92714994301433a6f5715');
  const {rows} = telemetry();
  const csv = windows();
  assert.equal(new Set(rows.map(row => row.sha256)).size, clips.length);
  for (const [i, path] of clips.entries()) {
    checkClip(path, rows[i].sha256, +csv[i][14], {width: 864, height: 384, frameMs: 100});
  }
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
  checkEmbedded(player, telemetry().rows, clips);
});

test('XLeRobot reruns are paired and independent of the legacy 216 windows', () => {
  const source = text('../site-src/player/transfer.json');
  assert.equal(sha256(source), '85a3e95647e1be81b6dd76f67f727187e51ca9838f35e55c5b861018112affe6');
  const rows = JSON.parse(source);
  assert.deepEqual(rows.map(r => [r.window, r.flat]), transferCases);
  assert.equal(new Set(rows.map(r => r.dx_m)).size, 4);
  const original = telemetry().rows;
  const digests = new Set(original.map(r => r.sha256));
  for (const [i, row] of rows.entries()) {
    const path = transferClips[i];
    const previous = original[row.window - 1];
    assert.ok(!digests.has(row.sha256), 'Reused clip: ' + path);
    digests.add(row.sha256);
    assert.ok(row.out !== previous.out && row.dock !== previous.dock, path);
    assert.notDeepEqual(row.effects, previous.effects, path);
    assert.notDeepEqual(row.joints, previous.joints, path);
    assert.ok(Number.isFinite(row.dx_m) && Number.isFinite(row.error_m), path);
    // Same offset within each pair. Preserve the observed low-surface
    // failures, even for windows that succeeded on the original platform.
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
  for (const id of ['history', 'xl', 'low', 'high']) {
    assert.ok(player.includes('id="' + id + '"'), 'Missing experiment control: ' + id);
  }
  checkEmbedded(player, JSON.parse(text('../site-src/player/transfer.json')), transferClips);
});

test('the chart and standalone player expose the same 216 windows as the public download', () => {
  const player = text('player/index.html');
  const captures = [...player.matchAll(/<script\b[^>]*\bid=["']records["'][^>]*>([\s\S]*?)<\/script>/gi)];
  assert.equal(captures.length, 1, 'Missing or duplicated player records');
  const rows = JSON.parse(captures[0][1]);
  const charts = [...text('index.html').matchAll(/<script\b[^>]*\bid=["']evidence["'][^>]*>([\s\S]*?)<\/script>/gi)];
  assert.equal(charts.length, 1, 'Missing or duplicated chart data');
  const chart = JSON.parse(charts[0][1]);
  const [header, ...lines] = text('mission-windows.csv').trimEnd().split('\n');
  const fields = header.split(',');
  const labels = new Set(['result', 'reason', 'learning', 'decision']);
  assert.equal(rows.length, lines.length);
  assert.equal(chart.length, lines.length);
  for (const [i, line] of lines.entries()) {
    const cells = line.split(',');
    const expected = Object.fromEntries(fields.map((key, j) => [key, labels.has(key) ? cells[j] : Number(cells[j])]));
    assert.deepEqual(rows[i], expected, 'Replay diverges at window ' + (i + 1));
    assert.deepEqual(chart[i], [expected.end_pct, expected.interrupted_ms, expected.reconciled,
                               expected.charge_ms, expected.result === 'SUCCEEDED'],
                     'Overview diverges at window ' + (i + 1));
  }
  assert.ok(player.includes("connect-src 'none'"), 'Keep the standalone player offline');
  assert.ok(player.includes('hashchange') && player.includes('#window-'), 'Replay location handling missing');
  for (const n of [4, 5, 18, 216]) assert.ok(player.includes('data-index="' + (n - 1) + '"'));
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
    if (path === 'player/index.html' && /^(?:window|so)-[1-9]\d*$/.test(id)) {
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
  assert.match(controller, /player\/index\.html#window-/);
  assert.match(controller, /\.src\s*=\s*['"]robot\.js['"]/);
  assert.doesNotMatch(controller, /\b(?:fetch|XMLHttpRequest|sendBeacon)\s*\(/);
  for (const [, value] of controller.matchAll(/\.src\s*=\s*['"]([^'"]+)['"]/g)) checkLink('index.html', value, files);
  assert.ok(home.includes('href="player/index.html#window-4"'), 'No initial replay link');
  assert.ok(home.includes('href="player/index.html#window-9"'), 'No XLeRobot replay link');
  for (const id of transferIds) checkLink('index.html', 'player/index.html#' + id, files, true);
  for (const id of ['xl-004', 'xl-04-low', 'xl-006-low', 'xl-216-extra']) {
    assert.throws(() => checkLink('index.html', 'player/index.html#' + id, files, true), /Invalid XLeRobot/);
  }
  assert.ok(home.includes('href="mission-windows.csv"'), 'No public download');
  for (const n of [4, 5, 18, 216]) {
    assert.ok(home.includes('data-window="' + n + '"'), 'Missing replay selector: ' + n);
    checkLink('index.html', 'player/index.html#window-' + n, files, true);
    checkLink('index.html', 'player/index.html#so-' + n, files, true);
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
    assert.match(doc, /node docs\/site-src\/inspect\.cjs 4/);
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

test('offline inspection distinguishes a reconciled failure, a success and a charging pause', () => {
  function run(file,arg){
    return spawnSync(process.execPath,[file,arg],{cwd:new URL('../site-src/',root),encoding:'utf8'});
  }
  for(const [id,pattern] of [['4', /FAILED +\/ +grip_lost +\/ +trigger[\s\S]+reconciled: yes/],
                            ['5',/SUCCEEDED +\/ +verified +\/ +promoted/],
                            ['18', /Charge interruption: 30 s/], ['216', /WINDOW 216/]]){
    const res=run('inspect.cjs',id);
    assert.equal(res.status,0,res.stderr);
    assert.match(res.stdout,pattern);
    assert.match(res.stdout,/212\/216 verified/);
    assert.match(res.stdout,/4061 s physics/);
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

test('each default window uses XLeRobot imagery and the matching high approach record', () => {
  const source=text('../site-src/player/xle-series.json');
  assert.equal(sha256(source),'707e152d7e639ae11fd6b27cadb32883ae87a27e523e1904c18f7aa6b9a9dc43');
  const rows=JSON.parse(source);
  const csv=text('../evidence/sdd119/xlerobot.csv').trim().split('\n').slice(1).filter(line=>line.split(',')[1]==='high');
  assert.equal(rows.length,216);
  assert.equal(csv.length,216);
  const old=telemetry().rows;
  const digests=new Set(old.map(r=>r.sha256));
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
    assert.notDeepEqual(row.joints,old[i].joints);
    assert.equal(checkTrace(row,series[i],row.active_ms,row.error_m,64).gripped,true);
    checkClip(series[i],row.sha256,row.active_ms,{width:864,height:384,frameMs:100});
  }
  const html=text('player/index.html');
  assert.ok(html.includes('id="series"'));
  checkEmbedded(html,rows,series);
  assert.equal(rows[8].effects[2][2],54.4745);
});
