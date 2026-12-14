/** SDD-117. Run without a package install, a browser, or any private mission files. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';

const root = new URL('../docs/site/', import.meta.url);
const base = new URL('https://sustechwla.github.io/edge-agent-ros/');
const required = [
  'index.html', 'site.css', 'site.js', 'robot.js', 'robot.webp', 'favicon.svg', 'cover.png',
  'player/index.html', 'player/LICENSE-three.txt', 'mission-windows.csv',
];
const allowed = new Set([...required, '404.html', 'LICENSE-three.txt']);
const text = file => readFileSync(new URL(file, root), 'utf8').replace(/\r\n/g, '\n');

function inventory(prefix = '') {
  const folder = new URL(prefix, root);
  assert.ok(lstatSync(folder).isDirectory(), 'Expected a plain directory: ' + prefix);
  const files = new Set();
  for (const name of readdirSync(folder)) {
    const path = prefix + name;
    if (path === 'player') {
      for (const child of inventory('player/')) files.add(child);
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
    if (path === 'player/index.html' && /^window-[1-9]\d*$/.test(id)) {
      assert.ok(Number(id.slice(7)) <= 216, 'Invalid replay index: ' + id);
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
  assert.ok(home.includes('href="mission-windows.csv"'), 'No public download');
  for (const n of [4, 5, 18, 216]) {
    assert.ok(home.includes('data-window="' + n + '"'), 'Missing replay selector: ' + n);
    checkLink('index.html', 'player/index.html#window-' + n, files, true);
  }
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
