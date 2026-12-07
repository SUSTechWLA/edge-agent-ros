// Capture the SDD-088 instrument readouts from a running console and archive them as evidence.
// Usage: node scripts/console_instrument_probe.mjs [base-url] [out-dir]
// Read-only: it only reads the page and issues the console's own GET requests (state, events, replay).
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { once } from 'node:events';

const base = (process.argv[2] || 'http://127.0.0.1:8921/').replace(/\/+$/, '') + '/';
const outDir = process.argv[3] || 'artifacts/verification/console-instruments';
const sleep = ms => new Promise(done => setTimeout(done, ms));

const binary = [process.env.CHROME_PATH,
  join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe'),
  '/usr/bin/google-chrome', '/usr/bin/chromium'].find(f => f && existsSync(f));
if (!binary) throw new Error('Set CHROME_PATH to an installed Chrome or Edge browser.');

// Runs inside the page; keep it free of outer variables.
const snapshotSource = () => {
  const q = id => document.getElementById(id);
  const sparks = ['metric-spark-pos', 'metric-spark-yaw', 'metric-spark-speed'].map(id => {
    const s = q(id);
    return s ? { lines: s.querySelectorAll('polyline').length, hidden: s.hasAttribute('hidden'), empty: s.dataset.empty || '' } : null;
  });
  const notes = ['metric-note-pos', 'metric-note-yaw', 'metric-note-speed'].map(id => {
    const n = q(id);
    return n ? { hidden: n.hidden, text: n.textContent } : null;
  });
  const pills = Array.from(document.querySelectorAll('#source-freshness-strip .fresh-pill'));
  const status = window.edgePlugins ? window.edgePlugins.status() : null;
  return JSON.stringify({
    hash: location.hash,
    theme: document.documentElement.dataset.theme || '(default)',
    pos: q('metric-pos').textContent,
    posY: q('metric-pos-y').textContent,
    yaw: q('metric-yaw').textContent,
    speed: q('metric-speed').textContent,
    action: q('metric-action').textContent,
    sparks: sparks,
    notes: notes,
    freshBars: document.querySelectorAll('#source-freshness-strip .fresh-bar').length,
    freshStates: pills.map(p => p.dataset.state),
    freshAges: pills.map(p => p.querySelector('.fresh-age').textContent),
    chip: q('module-status-btn').textContent,
    chipTone: q('module-status-btn').dataset.tone,
    dialogOpen: q('module-dialog').open,
    connection: q('conn').textContent,
    historyBarHidden: q('history-bar').hidden,
    mounted: status ? status.plugins.length : 0,
    declared: status ? status.declared : 0,
    services: status ? status.services.length : 0,
    hostErrors: status ? status.errors : null,
  });
};
const SNAPSHOT = '(' + snapshotSource.toString() + ')()';

const profile = mkdtempSync(join(tmpdir(), 'edge-instrument-'));
const browser = spawn(binary, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-extensions',
  '--no-sandbox', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
  '--user-data-dir=' + profile, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true });
const portFile = join(profile, 'DevToolsActivePort');
const deadline = Date.now() + 20000;
while (!existsSync(portFile) && Date.now() < deadline) await sleep(100);
const port = readFileSync(portFile, 'utf8').split('\n')[0].trim();
const targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
const target = targets.find(t => t.type === 'page');
const socket = new WebSocket(target.webSocketDebuggerUrl);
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
const snapshot = async () => JSON.parse(await evaluate(SNAPSHOT));
const shot = async name => {
  const png = await send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(outDir, name), Buffer.from(png.result.data, 'base64'));
  console.log(join(outDir, name));
};
const waitFor = async (expression, timeout = 40000) => {
  const end = Date.now() + timeout;
  while (Date.now() < end) { if (await evaluate(expression)) return true; await sleep(300); }
  return false;
};

mkdirSync(outDir, { recursive: true });
await send('Page.enable');
await send('Runtime.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 950, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '#monitor' });
const ready = await waitFor("!!(window.edgePlugins && window.edgePlugins.status().plugins.length > 0 && document.getElementById('metric-pos') && /[0-9]/.test(document.getElementById('metric-pos').textContent))");
await sleep(8000);

const report = { spec: 'SDD-088', console: base, ready: ready, capturedAt: new Date().toISOString() };
report.live = await snapshot();
await shot('monitor-light.png');
await evaluate("window.edgeTheme ? window.edgeTheme.set('dark') : document.documentElement.dataset.theme='dark'");
await sleep(800);
report.dark = await snapshot();
await shot('monitor-dark.png');
await evaluate("window.edgeTheme ? window.edgeTheme.set('light') : document.documentElement.dataset.theme='light'");
await sleep(600);

await evaluate("document.getElementById('module-status-btn').click()");
await sleep(600);
report.dialog = {
  open: (await snapshot()).dialogOpen,
  summary: await evaluate("document.getElementById('module-dialog-summary').textContent"),
  pluginRows: await evaluate("document.querySelectorAll('#module-dialog-plugins tbody tr').length"),
  serviceRows: await evaluate("document.querySelectorAll('#module-dialog-services tbody tr').length"),
  errorRows: await evaluate("document.querySelectorAll('#module-dialog-errors tbody tr').length"),
  writeControls: await evaluate("document.querySelectorAll('#module-dialog form, #module-dialog input, #module-dialog select, #module-dialog textarea, #module-dialog button[type=submit]').length"),
};
await shot('module-dialog.png');
await evaluate("document.getElementById('module-dialog').close()");
await sleep(400);

// SDD-089: the task dialog must explain why it cannot submit instead of ignoring the click.
await evaluate("(() => { const m = document.getElementById('task-modal'); if (m && !m.open) m.showModal(); })()");
await sleep(1500);
report.taskDialog = {
  open: await evaluate("document.getElementById('task-modal').open"),
  feedback: await evaluate("document.getElementById('task-feedback').textContent"),
  tone: await evaluate("document.getElementById('task-feedback').dataset.tone || ''"),
  submitDisabled: await evaluate("document.getElementById('task-submit').disabled"),
  taskProxyMode: await evaluate("document.getElementById('open-task').hidden ? 'observe' : 'agent'"),
};
await shot('task-dialog-readonly.png');
await evaluate("document.getElementById('task-modal').close()");
await sleep(400);

await evaluate("location.hash='events'");
await sleep(2500);
const eventRows = await evaluate("document.querySelectorAll('#event-rows .event-row').length");
report.replay = null;
if (eventRows > 0) {
  await evaluate("document.querySelector('#event-rows .event-row').click()");
  await sleep(700);
  await evaluate("document.getElementById('replay').click()");
  await sleep(3000);
  report.replay = await snapshot();
  await shot('replay.png');
  await evaluate("document.getElementById('resume').click()");
  await sleep(3000);
  report.afterResume = await snapshot();
}
report.eventRows = eventRows;

writeFileSync(join(outDir, 'summary.json'), JSON.stringify(report, null, 2) + '\n');
console.log(join(outDir, 'summary.json'));
socket.close();
browser.kill();