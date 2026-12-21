// SDD-141. Public site contract with no retired demonstration dependencies.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';

const root = new URL('../docs/site/', import.meta.url);
const base = new URL('https://sustechwla.github.io/edge-agent-ros/');
const harnessEvents = ['route','restart','learning'];
const harnessFiles = ['harness.html','harness.css','harness.js','harness-data.js',
  'harness-observer.js','harness-world.js','harness-overview.webp','harness-scene.js'];
const buildingIds = ['atrium', 'detour', 'recharge'];
const buildingClips = buildingIds.map(id => 'buildings/'+id+'.mp4');
const lab=JSON.parse(textLab());
function textLab(){
  return readFileSync(new URL('lab-data.js',root),'utf8').trim().replace(/^window\.FIELD_LAB=/,'').slice(0,-1);
}
const required = [
  ...['index.html','survey.css','survey.js','preview.mp4','preview.webp',
    'manifest.json','cloud.bin','trace.bin','raw.html','raw.js','raw.css','survey.i18n.js',
    'path-e.bin','path-j-1.bin','path-j-2.bin','dock-o.json','dock-j.json','dock-k.json','dock-extended.json','dock-i.json','dock-h.json','dock-e.json','dock-f.json','dock-c.json','dock-d.json','cycle33.json','cycle30.json','cycle31.json','cycle32.json',
    'cycle26.json','cycle27.json','cycle16.json','cycle17.json','cycle18.json','cycle19.json','atlas10.json','atlas11.json','atlas16.json'
  ].map(name=>'survey/'+name),
  ...['index.html','atlas.js','atlas.css','atlas.i18n.js','indoor.bin','outdoor.bin'].map(name=>'atlas/'+name),
  ...['index.html','mission.css','mission.js','mission.json','decisions.json','camera.mp4','survey.mp4',
    'endurance.mp4','endurance.webp','endurance.json','cloud.bin','poster.webp','preview.mp4','preview.webp','missions.i18n.js'].map(name=>'missions/'+name),
  ...['index.html','explore.css','explore.js','explore.i18n.js','poster.webp','manifest.json',
      'core.bin','trees.bin','rooms.bin','nav.bin'].map(name=>'explore/'+name),
  'lab.html','lab.css','lab.js','lab-data.js',
  ...['door','bench'].flatMap(id=>['mp4','webp'].map(ext=>'player/media/'+id+'-130.'+ext)),
  'player/index.html',
  ...harnessFiles,
  'index.html', 'site.css', 'site.js', 'i18n.js', 'index.i18n.js', 'lab.i18n.js', 'harness.i18n.js',
  'robot.js', 'robot.webp', 'favicon.svg', 'xiaochi.svg', 'cover.png',
  'study.js', 'trek-map.js',
  'buildings/runs.js', 'buildings/media.js', ...buildingClips,
  ...buildingIds.map(id => 'buildings/'+id+'.webp'),
  'LICENSE-XLeRobot.txt', 'LICENSE-three.txt',
];
const allowed = new Set([...required, '404.html']);
const text = file => readFileSync(new URL(file, root), 'utf8').replace(/\r\n/g, '\n');
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

function inventory(prefix = '') {
  const folder = new URL(prefix, root);
  assert.ok(lstatSync(folder).isDirectory(), 'Expected a plain directory: ' + prefix);
  const files = new Set();
  for (const name of readdirSync(folder)) {
    const path = prefix + name;
    if (path === 'player' || path === 'player/media' || ['explore','missions','atlas','survey','buildings'].includes(path)) {
      for (const child of inventory(path + '/')) files.add(child);
      continue;
    }
    assert.ok(allowed.has(path), 'Unexpected public file: ' + path);
    const stat = lstatSync(new URL(path, root));
    assert.ok(stat.isFile() && stat.nlink === 1, 'Expected a standalone file: ' + path);
    // Explicit ceilings for the reviewed motion exports and compressed display meshes.
    const limit = {
      'survey/trace.bin': 8, 'survey/cloud.bin': 46, 'survey/preview.mp4': 12,
      'missions/mission.json': 3, 'missions/cloud.bin': 5, 'missions/survey.mp4': 10,
      'missions/camera.mp4': 4, 'missions/endurance.mp4': 46, 'missions/preview.mp4': 10,
      'atlas/indoor.bin': 11, 'atlas/outdoor.bin': 3,
      'explore/core.bin': 6,
      'explore/trees.bin': 18,
      'explore/rooms.bin': 1,
    }[path] ?? (buildingClips.includes(path) ? 12 : 2);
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

test('Xiaochi uses the approved full mark in headers and the compact icon in tabs', () => {
  assert.equal(sha256(text('xiaochi.svg')), 'b3df2613b72e0ee4e5c5634ac650f7d23a7f202263d9dfd374902ca38ff6a014');
  assert.equal(sha256(text('favicon.svg')), 'e172518189c8384536073f4b1b4fa780811d1fbefd9f55404e667e771bf6e2a0');
  const pages=required.filter(file=>file.endsWith('.html') && file!=='player/index.html');
  assert.equal(pages.length,8);
  for(const file of pages){
    const html=text(file);
    const icon=html.match(/<link rel="icon"[^>]*href="([^"]+)"/);
    const brand=html.match(/<a [^>]*class="(?:brand|logo)"[^>]*><img [^>]*src="([^"]+)"/);
    const url=new URL(file,base);
    assert.equal(new URL(icon?.[1],url).href, new URL('favicon.svg?v=xiaochi-1',base).href,file);
    assert.equal(new URL(brand?.[1],url).href, new URL('xiaochi.svg',base).href,file);
  }
  assert.match(text('index.html'),/og:image" content="[^"]+cover\.png\?v=trek-1"/);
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

function checkClip(path, digest, frames, fps) {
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
  const trak = header.indexOf('trak'), stts = header.indexOf('stts');
  assert.ok(trak > 0 && header.lastIndexOf('trak') === trak && stts > 0, path);
  assert.ok(dref > 0 && mdhd > 0 && stsz > 0 && stsd > 0 && avc > stsd && header.indexOf('avcC') > avc, path);
  assert.equal(header.readUInt32BE(dref + 8), 1, path);
  assert.equal(header.toString('ascii', dref + 16, dref + 20), 'url ', path);
  assert.equal(header.readUInt32BE(dref + 20), 1, path); // Self-contained reference.
  assert.equal(header[mdhd + 4], 0, path);
  const timescale = header.readUInt32BE(mdhd + 16);
  assert.ok(timescale > 0, path);
  assert.equal(header.readUInt32BE(stsz + 12), frames, path);
  assert.equal(header.readUInt32BE(stts + 8), 1, path); // Constant frame duration.
  assert.equal(header.readUInt32BE(stts + 12), frames, path);
  assert.equal(header.readUInt32BE(stts + 16) * fps, timescale, path);
  assert.equal(header.readUInt32BE(mdhd + 20) * fps, frames * timescale, path);
  return [header.readUInt16BE(avc + 28), header.readUInt16BE(avc + 30)];
}

let mapRooms;
function checkMapFragment(id) {
  if (id==='all') return;
  const match=/^([A-Za-z0-9]+)-([1-9]\d*)-(focus|outside|lobby|exhibit|slice)$/.exec(id);
  assert.ok(match,'Invalid map location: '+id);
  const [,key,floor,mode]=match;
  mapRooms??=JSON.parse(gunzipSync(readFileSync(new URL('explore/nav.bin',root)),{maxOutputLength:32*1024*1024})).rooms;
  assert.ok(Object.hasOwn(mapRooms,key) && Number(floor)<=mapRooms[key].levels,'Unknown map floor: '+id);
  assert.ok(floor==='1' || ['lobby','slice'].includes(mode),'Invalid upper floor view: '+id);
}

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
    if(path==='explore/index.html' && !id.startsWith('ico-')){
      checkMapFragment(id);
    }else if(path==='harness.html' && harnessEvents.includes(id)){
      const panel = text(path);
      assert.ok(panel.includes('href="#'+id+'"') && panel.includes('id="'+id+'Panel"'),
                'Missing Harness action or panel: '+id);
    }else if(path==='lab.html'){
      assert.ok(['bench','door','door-touch','door-press','door-retract','door-open','bench-touch','bench-withdraw','bench-stable','bench-end'].includes(id),'Invalid lab step: '+id);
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
  assert.match(controller, /\.src\s*=\s*['"]robot\.js(?:\?v=[\w.-]+)?['"]/);
  assert.doesNotMatch(controller, /\b(?:fetch|XMLHttpRequest|sendBeacon)\s*\(/);
  for (const [, value] of controller.matchAll(/\.src\s*=\s*['"]([^'"]+)['"]/g)) {
    if (value==='player/media/') {
      for (const camera of ['head','follow']) checkLink('index.html',value+camera+'.webp',files);
    } else checkLink('index.html', value, files);
  }
  assert.ok(home.includes('href="explore/index.html"'), 'No interactive map');
  const visit=id=>checkLink('index.html','explore/index.html#'+id,files,true);
  for(const id of ['all','E1-1-focus','W1-1-outside','NW-1-exhibit','E4-13-slice','N1-2-lobby']) visit(id);
  for(const id of ['Z-1-lobby','N1-0-lobby','E4-14-slice','W2-2-outside','E1-2-exhibit','Hall-1-unknown'])
    assert.throws(()=>visit(id), /Invalid map location|Unknown map floor|Invalid upper floor view/);
  assert.ok(home.includes('href="harness.html"'), 'No sensor-driven Harness experiment');
  for (const id of harnessEvents) {
    const href = 'harness.html#' + id;
    assert.ok(home.includes('href="' + href + '"'), 'No direct Harness entry for ' + id);
    checkLink('index.html', href, files, true);
  }
  assert.throws(()=>checkLink('index.html','harness.html#pickup',files,true), /missing fragment/);
  assert.ok(home.includes('href="missions/index.html"'));
  assert.doesNotMatch(home,/office\.mp4|player\/index\.html|办公配送/);
  assert.match(text('player/index.html'),/0;url=\.\.\/survey\/index\.html/);
  assert.match(home,/href="survey\/index.html"[\s\S]*207\.65 km/);
  assert.ok(controller.includes('survey/preview.mp4'));
  assert.ok(home.includes('href="lab.html#door"'), 'No contact experiment');
  assert.doesNotMatch(home+text('lab.html'),/patrol\.html|route-130|计时箱运输|patrol-129/);
  assert.match(home,/从空图出发[\s\S]*同图重放 15 组规划请求，6 组复用，9 组回退/);
  for (const target of ['lab.html#bench','missions/index.html#endurance','missions/index.html','missions/index.html?at=blocked','atlas/index.html']) assert.ok(home.includes(target),target);
  assert.doesNotMatch(home,/SO-?101|#so-|mission-windows\.csv/i);
  for (const src of [home,controller,text('player/index.html'),text('lab.html')]) {
    assert.doesNotMatch(src, /(?:survey-126|continuous|run-\d{3}|xl-\d{3}-(?:high|low))\.mp4|(?:field|overview)\.js\b/);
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

test('a fixed LiDAR and RGB pair remains separate from the RGB-D grasp gimbal', () => {
  const home=text('index.html'),renderer=text('robot.js');
  const part=text('../site-src/player/mid360.js'),body=text('../site-src/player/xlerobot.js');
  assert.match(body,/mountRig\(\{base,mast:links\.top_base_link,/);
  assert.match(body,/pan=links\.head_pan_link/);
  assert.match(body,/tilt=links\.head_tilt_link/);
  assert.match(body,/graspOptical:links\.head_camera_rgb_optical_frame/);
  assert.match(part,/mast\.worldToLocal\(base\.localToWorld\(origin\)\)/);
  const origin=part.match(/const origin=new T\.Vector3\(([^)]+)\)/);
  assert.deepEqual(origin[1].split(',').map(Number),[-.011,0,1.365]);
  assert.match(part,/lidar=group\(rig\)/);
  assert.match(part,/rgb=group\(rig,6,0,-76\)/);
  for(const id of ['Livox MID-360','Fixed RGB','1.365']) assert.ok(renderer.includes(id),id);
  assert.match(home,/MID-360 \+ RGB.*云台 RGB-D/);
  assert.match(home,/<button id="grasp"[^>]*>云台俯视<\/button>/);
  assert.match(home,/<img src="robot\.webp[^"]*" alt="[^"]*MID-360[^"]*RGB-D/);
  assert.match(home,/<canvas aria-label="[^"]*MID-360[^"]*RGB-D/);
  assert.match(home,/og:image:alt[^>]+MID-360[^>]+RGB-D/);
  assert.match(home,/<button id="lidar"[^>]*>共架特写<\/button>/);
  assert.match(home,/href="[^"]*xlerobot-sensor-rig\.md"/);
  for (const file of ['../../README.md','../README.en.md']) assert.match(text(file),/orbit\.webp" alt="[^"]*MID-360[^"]*RGB-D/);
});

test('the public entry points embed a compact, animated model and a reduced-motion poster', () => {
  for (const file of ['../../README.md','../README.en.md']) {
    const doc = text(file);
    assert.match(doc, /assets\/showcase\/orbit\.webp/);
    assert.match(doc, /git clone --depth 1 https:\/\/github\.com\/SUSTechWLA\/edge-agent-ros\.git/);
    assert.match(doc, /survey\/index\.html/);
    assert.doesNotMatch(doc, /player\/index\.html#(?:perception|mission|continuous|experiment)/);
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

test('SDD-130 binds each rendered frame to its own relative measurements and source',()=>{
  const rec=JSON.parse(text('../evidence/sdd130/record.json'));
  assert.equal(sha256(text('lab-data.js')),rec.sha256);
  assert.deepEqual(Object.keys(lab),['door','bench']);
  assert.deepEqual(Object.keys(rec.clips),['door','bench']);
  for(const id of Object.keys(lab)){
    const clip=rec.clips[id],{samples,fps}=lab[id];
    assert.equal(clip.frames,samples.length);
    assert.equal(clip.fps,fps);
    const path='player/media/'+id+'-130';
    assert.deepEqual(checkClip(path+'.mp4',clip.mp4,samples.length,fps),[960,540]);
    assert.equal(sha256(readFileSync(new URL(path+'.webp',root))),clip.webp);
    for(const [i,row] of samples.entries()){
      assert.equal(row.length,9);
      assert.ok(row.every(Number.isFinite));
      if(i)assert.ok(row[0]>samples[i-1][0]);
      assert.equal(row[0],i/fps);
    }
    assert.equal(clip.unrelated_doors_closed,true);
    assert.deepEqual(clip.events,lab[id].events);
    assert.ok(clip.contact_steps>0&&clip.peak_n>0);
    assert.ok(Math.abs(Math.max(...samples.map(s=>s[8]))-clip.peak_n)<.00001);
  }
  const {door,bench}=lab;
  const e=door.events;
  assert.ok(e.touch_s<e.pressed_s&&e.pressed_s<e.retracted_s&&e.retracted_s<e.opened_s);
  assert.ok(door.samples.every(([t,,,l,r])=>t>e.retracted_s||Math.max(l,r)<.001));
  assert.ok(Math.min(...door.samples.at(-1).slice(3,5))>=1.54);
  assert.ok(bench.samples.every(([,,,l,r])=>l===0&&r===0));
  assert.ok(Math.abs(bench.samples.at(-1)[5]-90.428)<.01);
});

function frozenMap() {
  // Read the assignment as data. The public package needs no private trial files or runtime.
  const source = text('trek-map.js');
  assert.equal(sha256(source), 'd5bfbb7e74ec945841867551bffb632027402642ba1de0dc129d062b4a2687cf');
  const match = /^window\.TREK_MAP = (\{[^\n]*\});\n$/.exec(source);
  assert.ok(match, 'Expected only a single JSON assignment');
  return JSON.parse(match[1]);
}

function legCells(leg) {
  const cells = [leg.points[0]];
  for (const [a,b] of leg.points.slice(1)) {
    const [x,y] = cells.at(-1);
    assert.notEqual(a === x, b === y, 'Expected a nonempty four-connected segment');
    const n = Math.abs(a-x) + Math.abs(b-y);
    for (let i=1; i<=n; i++) cells.push([x+i*Math.sign(a-x), y+i*Math.sign(b-y)]);
  }
  assert.equal((cells.length-1)/10, leg.metres);
  return cells;
}

test('SDD-156: the frozen Trek replay follows the local floor, revised stops, closure and dock', () => {
  const map = frozenMap();
  assert.equal(map.schema, 'trek.floor_geometry.v1');
  assert.deepEqual([map.width, map.height, map.cell_m], [161, 146, 0.1]);
  const expected = {atrium:['E2',197], detour:['Hall',409], recharge:['W2',301]};
  assert.deepEqual(Object.keys(map.scenes).sort(), Object.keys(expected).sort());

  // The local SVG uses half-cell boundaries. Recover even/odd row crossings from M/H/V/Z.
  function mask(path) {
    assert.match(path, /^(?:M-?\d+\.5 -?\d+\.5(?:[HV]-?\d+\.5)+Z)+$/);
    const rows = Array.from({length:map.height}, () => []);
    for (const ring of path.slice(0,-1).split('Z')) {
      const tokens = ring.match(/[MHV]|-?\d+\.5/g);
      const x0 = Number(tokens[1]), y0 = Number(tokens[2]);
      let x = x0, y = y0;
      function edge(a,b) {
        assert.ok(a >= -.5 && a < map.width && b >= -.5 && b < map.height);
        assert.ok(x === a || y === b);
        for (let row = Math.ceil(Math.min(y,b)); row < Math.max(y,b); row++) rows[row].push(x);
        x = a; y = b;
      }
      for (let i=3; i<tokens.length; i+=2) {
        const v = Number(tokens[i+1]);
        if (tokens[i] === 'H') edge(v,y);
        else edge(x,v);
      }
      edge(x0,y0);
    }
    return ([x,y]) => rows[y].filter(v => v < x).length % 2 === 1;
  }

  for (const [key, [building, steps]] of Object.entries(expected)) {
    const {floor, targets, stations, legs, barrier, withdrawn, metres, ...info} = map.scenes[key];
    assert.equal(info.building, building);
    assert.deepEqual(stations, [
      {name:'前台',result:'clear'}, {name:'车间',result:'unknown'}, {name:'实验室',result:'occupied'},
    ]);
    assert.deepEqual(Object.keys(targets).sort(), ['充电桩','前台','仓库','车间','实验室'].sort());
    const {indoor, outdoor, blocked, restricted} = Object.fromEntries(
      Object.entries(floor).map(([k,d]) => [k,mask(d)]));
    const dock = targets.充电桩;
    assert.ok(outdoor(dock));
    for (const name of ['前台','仓库','车间','实验室']) assert.ok(indoor(targets[name]));
    function walk(leg) {
      const cells = legCells(leg);
      for (const p of cells) {
        assert.ok(p.every(Number.isInteger) && p[0]>=0 && p[0]<map.width && p[1]>=0 && p[1]<map.height);
        assert.ok((indoor(p) || outdoor(p)) && !blocked(p) && !restricted(p), building+' invalid cell '+p);
      }
      return cells;
    }
    assert.deepEqual(legs.map(l => l.kind), key === 'recharge'
      ? ['navigate','return','charge','rejoin','navigate','navigate'] : ['navigate','navigate','navigate']);
    const closed = barrier && mask(barrier.d);
    if (key === 'detour') {
      assert.equal(barrier.stage,2);
      assert.equal(withdrawn.op,'trip/step/2');
      assert.deepEqual(withdrawn.points[0],targets.前台);
      assert.deepEqual(withdrawn.points.at(-1),targets.车间);
      const old = walk(withdrawn);
      assert.ok(old.some(closed), 'The withdrawn route must cross the new closure');
      assert.equal(walk(legs[1]).length - old.length,132);
    } else {
      assert.equal(withdrawn,null);
      assert.equal(barrier,null);
    }
    let position = dock, stage = 1, total = 0;
    for (const leg of legs) {
      assert.equal(leg.stage, stage);
      assert.equal(leg.op, 'trip/step/'+stage);
      assert.equal(leg.place, stations[stage-1].name);
      const cells = walk(leg);
      assert.deepEqual(cells[0],position);
      if (closed && stage >= barrier.stage) assert.ok(!cells.some(closed));
      total += cells.length-1;
      position = cells.at(-1);
      if (leg.kind === 'navigate') {
        assert.deepEqual(position,targets[leg.place]);
        stage++;
      } else {
        assert.equal(stage,2);
        assert.deepEqual(position,leg.kind === 'rejoin' ? targets.前台 : dock);
        assert.equal(cells.length === 1,leg.kind === 'charge');
      }
    }
    assert.equal(stage,4);
    assert.equal(total,steps);
    assert.equal(metres,total/10);
  }
});

function buildingData(file, name) {
  const match = /^window\.(\w+)\s*=\s*(\{[\s\S]*\});$/.exec(text('buildings/'+file).trim());
  assert.equal(match?.[1], name, 'Expected one JSON assignment in '+file);
  return JSON.parse(match[2]);
}

test('SDD-157: dialogue, arrivals, detour and charging match the reviewed trial behind each replay', () => {
  const map = frozenMap();
  const runs = buildingData('runs.js', 'TREK_RUNS');
  assert.deepEqual(Object.keys(runs).sort(), ['cell_m','fixture','scenes','schema']);
  assert.equal(runs.schema, 'trek.building_replays.v1');
  assert.equal(runs.fixture, map.fixture);
  assert.equal(runs.cell_m, map.cell_m);
  assert.deepEqual(Object.keys(runs.scenes).sort(), buildingIds);
  const via = {
    atrium: [],
    detour: [{step:27, kind:'closure'}, {step:118, kind:'detour'}],
    recharge: [{step:27, kind:'return'}, {step:54, kind:'charge', before:186, after:600}, {step:81, kind:'rejoin'}],
  };
  for (const id of buildingIds) {
    const {building, checkpoint_sha256, legs, targets, metres} = map.scenes[id];
    const cells = [targets.充电桩, ...legs.flatMap(leg => legCells(leg).slice(1))];
    const steps = cells.length-1;
    const workshop = {atrium:117, detour:289, recharge:211}[id];
    assert.deepEqual(cells[27], targets.前台);
    assert.deepEqual(cells[workshop], targets.车间);
    assert.deepEqual(cells[steps], targets.实验室);
    if (id === 'detour') assert.deepEqual(cells[118], [14,55]); // Just outside the closed span.
    if (id === 'recharge') {
      assert.deepEqual(cells[54], targets.充电桩);
      assert.deepEqual(cells[81], cells[27]);
    }

    // The two E2 exports have the same motion checkpoint. Only SDD-155 recorded in-motion replies.
    const moving = id === 'atrium';
    const initial = id === 'recharge' ? 240 : 4000;
    const capacity = id === 'recharge' ? 600 : 4000;
    const remaining = id === 'recharge' ? capacity-(steps-54) : initial-steps;
    assert.deepEqual(runs.scenes[id], {
      building, checkpoint_sha256, steps, metres, initial, capacity, remaining,
      source: moving ? 'docs/evidence/sdd155/moving.json' : map.source,
      source_sha256_lf: moving ? 'a05e2b533573acc684f97efd5d5e524d2c7b3b0399ee56293f82b6adcc3e1e8b' : map.source_sha256_lf,
      events: [
        {step:0, kind:'start'}, {step:moving ? 2 : 0, kind:'query'},
        {step:moving ? 6 : 0, kind:'revise'}, {step:moving ? 10 : 0, kind:'retry'},
        {step:27, kind:'front', result:'clear'}, ...via[id],
        {step:workshop, kind:'workshop', result:'unknown'}, {step:steps, kind:'lab', result:'occupied'},
      ],
    }, building);
  }
});

test('SDD-157: each H.264 frame maps to a recorded step with no jumps, reversals or missing events', () => {
  const runs = buildingData('runs.js', 'TREK_RUNS');
  const media = buildingData('media.js', 'TREK_MEDIA');
  assert.equal(sha256(text('buildings/media.js')), '3fddc8908ba5befa26b3fc6bba671323fdf648c246d738432c2b546286c4e533');
  assert.deepEqual(Object.keys(media).sort(), buildingIds);
  const hashes = new Set();
  for (const id of buildingIds) {
    assert.deepEqual(Object.keys(media[id]).sort(), ['fps','mp4','steps','webp']);
    const {fps, steps, mp4, webp} = media[id];
    const run = runs.scenes[id];
    assert.equal(fps, 20, id);
    assert.ok(Array.isArray(steps) && steps[0] === 0 && steps.at(-1) === run.steps, id);
    for (const [frame, step] of steps.entries()) {
      assert.ok(Number.isSafeInteger(step), id+' frame '+frame);
      if (frame) assert.ok([0,1].includes(step-steps[frame-1]), id+' frame '+frame);
    }
    for (const {step, kind} of run.events) assert.ok(steps.includes(step), id+' '+kind);
    const path = 'buildings/'+id;
    const [width, height] = checkClip(path+'.mp4', mp4, steps.length, fps);
    assert.ok(width >= 1152 && width*9 === height*16, id);
    const poster = readFileSync(new URL(path+'.webp', root));
    assert.equal(sha256(poster), webp, id);
    assert.equal(poster.toString('ascii', 0, 4), 'RIFF', id);
    assert.equal(poster.toString('ascii', 8, 12), 'WEBP', id);
    assert.equal(poster.readUInt32LE(4)+8, poster.length, id);
    hashes.add(mp4);
    hashes.add(webp);
  }
  assert.equal(hashes.size, 2*buildingIds.length, 'Each scene requires its own video and poster');
});

test('SDD-157: the homepage loads the replay manifests and replaces the floor diagram with a video', () => {
  const home = text('index.html');
  assert.match(home, /<video\b[^>]*\bid="study-video"/);
  assert.doesNotMatch(home+text('study.js'), /trek-map\.js|TREK_MAP|study-map/);
  for (const path of ['buildings/runs.js','buildings/media.js']) {
    const index = home.indexOf('src="'+path);
    assert.ok(index >= 0 && index < home.indexOf('src="study.js'), path);
  }
});

test('SDD-179 AC-4: adaptive mission results stay separate from the Wiki 09 archive', () => {
  const home = text('index.html');
  assert.match(home, /<nav\b[^>]*>[\s\S]*?href="#adaptive"/);
  assert.match(home, /href="site\.css\?v=adaptive-1"/);
  const section = home.split('<section id="adaptive"')[1].split('</section>')[0];
  const repo = 'https://github.com/SUSTechWLA/edge-agent-ros/';
  for (const path of ['wiki/Adaptive-Missions', 'blob/main/docs/testing/sdd194-missions.md']) {
    assert.ok(section.includes('href="' + repo + path + '"'), path);
  }
  const counts = [...section.matchAll(/home\.adaptive\.(\w+)">[^<]+<\/th><td>(\d+\/\d+)<\/td><td>(\d+\/\d+)<\/td>/g)];
  assert.deepEqual(counts.map(match => match.slice(1)), [
    ['local', '39/50', '1/10'], ['cloud', '49/50', '5/10'], ['hybrid', '49/50', '5/10']
  ]);
  assert.match(section, /<code>u74<\/code>[\s\S]*?送达标签纸[\s\S]*?<code>u96<\/code>[\s\S]*?送达记号笔/);
  assert.doesNotMatch(section, /Wiki 09|Trek-Paper-Wiki09|<script|<iframe/);
});

test('SDD-179 research links point to the same Wiki 09 release and its evidence', () => {
  const section = text('index.html').split('<section id="research"')[1].split('</section>')[0];
  const links = Array.from(section.matchAll(/<a\b[^>]*href="([^"]+)"/g), m => m[1]);
  const wiki = 'https://github.com/SUSTechWLA/edge-agent-ros/wiki/';
  const download = 'https://raw.githubusercontent.com/wiki/SUSTechWLA/edge-agent-ros/downloads/Trek-Paper-Wiki09.';
  for (const page of ['Paper', 'Paper-Versions', 'Paper-Changes', 'Replay-Guide', 'Paper-Evaluation',
                      'Paper-Language', 'Paper-RUA', 'Experiments', 'Product', 'Field-Study']) {
    assert.ok(links.includes(wiki + page), page);
  }
  for (const ext of ['pdf', 'zip']) assert.ok(links.includes(download + ext), ext);
  assert.match(section, /\/blob\/[a-f0-9]{40}\/research\/trek-09\/README\.md/);
  assert.doesNotMatch(section, /Edge-Agent-ROS-Paper\.zip|Deterministic-First Embodied Autonomy/);
});
