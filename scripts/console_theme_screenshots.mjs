// Screenshot the console pages in both themes for visual review.
// Usage: node scripts/console_theme_screenshots.mjs <output-dir> [--only index.html] [--theme light|dark|both]
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, extname, join, normalize, resolve } from 'node:path';
import { once } from 'node:events';

const [outDir = 'artifacts/verification/console-theme', ...rest] = process.argv.slice(2);
const only = rest.includes('--only') ? rest[rest.indexOf('--only') + 1].split(',') : null;
const themeArg = rest.includes('--theme') ? rest[rest.indexOf('--theme') + 1] : 'both';
const themes = themeArg === 'both' ? ['light', 'dark'] : [themeArg];
const skipShots = rest.includes('--skip-shots');
const strict = rest.includes('--strict');
const probeSource = readFileSync(new URL('./console_theme_probe.js', import.meta.url), 'utf8');
const contrast = {};
const root = resolve('console/web');
const types = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8' };

const server = createServer(async (req, res) => {
  const path = normalize(decodeURIComponent(new URL(req.url, 'http://x').pathname)).replace(/^([/\\])+/, '');
  const file = join(root, path || 'index.html');
  if (!file.startsWith(root)) { res.writeHead(403).end(); return; }
  try {
    const body = await readFile(file);
    res.writeHead(200, { 'content-type': types[extname(file)] || 'application/octet-stream' }).end(body);
  } catch { res.writeHead(404).end('not found'); }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const base = 'http://127.0.0.1:' + server.address().port + '/';

const binary = [process.env.CHROME_PATH,
  join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe'),
  '/usr/bin/google-chrome', '/usr/bin/chromium'].find(f => f && existsSync(f));
if (!binary) throw new Error('Set CHROME_PATH to an installed Chrome or Edge browser.');

const profile = mkdtempSync(join(tmpdir(), 'edge-theme-'));
const browser = spawn(binary, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-extensions',
  '--no-sandbox', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
  '--user-data-dir=' + profile, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true });
const portFile = join(profile, 'DevToolsActivePort');
const deadline = Date.now() + 20000;
while (!existsSync(portFile) && Date.now() < deadline) await new Promise(r => setTimeout(r, 100));
const port = readFileSync(portFile, 'utf8').split('\n')[0].trim();
const targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
const page = targets.find(t => t.type === 'page');
const socket = new WebSocket(page.webSocketDebuggerUrl);
await once(socket, 'open');
let id = 0;
const pending = new Map();
socket.addEventListener('message', ev => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
});
const send = (method, params = {}) => new Promise(done => {
  const mid = ++id;
  pending.set(mid, done);
  socket.send(JSON.stringify({ id: mid, method, params }));
});
const evaluate = async expression => (await send('Runtime.evaluate', { expression, awaitPromise: true })).result?.result?.value;
await send('Page.enable');
await send('Runtime.enable');
await send('Page.addScriptToEvaluateOnNewDocument', { source: probeSource });

const pages = [
  ['index.html#monitor', 'monitor'], ['index.html#sessions', 'sessions'], ['index.html#review', 'review'],
  ['index.html#events', 'events'], ['campus-mission.html', 'campus'],
  ['exploration-mission.html', 'exploration'], ['field-review.html', 'field-review'],
  ['review-compare.html', 'review-compare'], ['index.html#calibration', 'calibration'],
].filter(([file]) => !only || only.includes(file));

mkdirSync(outDir, { recursive: true });
for (const theme of themes) {
  for (const [file, name] of pages) {
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 950, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: base + file });
    await new Promise(r => setTimeout(r, 1200));
    await evaluate("window.edgeTheme ? window.edgeTheme.set('" + theme + "') : document.documentElement.dataset.theme='" + theme + "'");
    await new Promise(r => setTimeout(r, 700));
    if (!skipShots) {
      const shot = await send('Page.captureScreenshot', { format: 'png' });
      const target = join(outDir, name + '-' + theme + '.png');
      mkdirSync(dirname(target), { recursive: true });
      writeFileSync(target, Buffer.from(shot.result.data, 'base64'));
      console.log(target);
    }
    contrast[name + '-' + theme] = JSON.parse(await evaluate('JSON.stringify(window.__edgeThemeProbe())'));
  }
}
writeFileSync(join(outDir, 'contrast.json'), JSON.stringify(contrast, null, 2) + '\n');
let blocking = 0;
for (const [key, report] of Object.entries(contrast)) {
  const active = report.findings.filter(f => !f.disabled);
  blocking += active.length;
  console.log('contrast ' + key + ': checked ' + report.checked + ', below threshold ' + active.length +
    ' (inactive controls ' + (report.findings.length - active.length) +
    '), inline colour styles ' + report.inline.length);
  for (const f of active.slice(0, 14)) {
    const range = f.gradient ? ' [' + f.worst + '..' + f.best + ' over gradient]' : '';
    console.log('  ' + f.ratio + ' < ' + f.required + range + '  ' + f.selector + '  "' + f.text + '"  ' + f.color + ' on ' + f.background);
  }
}
socket.close();
browser.kill();
server.close();
if (strict && blocking) {
  console.error('contrast check failed: ' + blocking + ' text pairs below threshold');
  process.exitCode = 1;
}
