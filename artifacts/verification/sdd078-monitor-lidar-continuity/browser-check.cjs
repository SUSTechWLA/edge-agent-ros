// Node 22+, an installed Chromium browser, and read access to the real monitor.
// node browser-check.cjs --url http://HOST:8765/#monitor --duration 60 --output report.json
'use strict';
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const { existsSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { parseArgs } = require('node:util');

const { values } = parseArgs({ options: {
  url: { type: 'string', default: 'http://192.168.0.144:8765/#monitor' },
  duration: { type: 'string', default: '60' },
  output: { type: 'string' },
} });

// Executed in the page. Measure each distinct snapshot consumed by the UI once.
async function measure(durationMs) {
  const start = performance.now();
  let lastSnapshot, lastSnapshotAt = start, largestGap = 0, count = 0;
  const ranges = {};
  const unavailable = { front: 0, rear: 0, d435: 0, laserRgb: 0, pairedImage: 0, rgbView: 0 };
  const stamps = { first: null, last: null, advances: 0, regressions: 0, max_gap_ms: 0 };
  let lastAdvanceAt = start;
  function range(name, value) {
    const bound = ranges[name] ||= { min: value, max: value };
    bound.min = Math.min(bound.min, value);
    bound.max = Math.max(bound.max, value);
  }
  while (performance.now() - start < durationMs) {
    if (live && live !== lastSnapshot) {
      const now = performance.now();
      largestGap = Math.max(largestGap, now - lastSnapshotAt);
      lastSnapshotAt = now;
      lastSnapshot = live;
      count++;
      const ck = live.cockpit || {};
      const scene = EdgeCockpit.getSceneStats();
      const byLabel = new Map();
      for (const tag of document.querySelectorAll('#monitor-cloud-summary .cloud-source-key')) {
        const parts = tag.textContent.trim().match(/^(.*)\s+(\d+)$/);
        if (parts) byLabel.set(parts[1], Number(parts[2]));
      }
      const points = { front: byLabel.get('前 Mid-360') || 0, rear: byLabel.get('后 Mid-360') || 0,
        d435: (byLabel.get('D435 深度估投') || 0) + (byLabel.get('D435 配准点云') || 0),
        laserRgb: scene.lidarRgbCount };
      for (const [name, value] of Object.entries(points)) {
        range(name, value);
        if (!(value > 0)) unavailable[name]++;
      }
      range('total', scene.cloudCount);
      const figure = document.querySelector('#monitor-color-image');
      const stamp = ck.colored_lidar_cloud?.stamp_ns;
      const img = figure?.querySelector('img');
      if (!stamp || !ck.colored_lidar_cloud.image_topic || ck.lidar_color_image?.stamp_ns !== stamp ||
          ck.lidar_color_image.topic !== ck.colored_lidar_cloud.image_topic || !figure || figure.hidden ||
          img?.dataset.stamp !== stamp) unavailable.pairedImage++;
      if (scene.mode !== '3d' || document.querySelector('#monitor-cloud-mode')?.value !== 'rgb' ||
          !document.querySelector('#map3d-canvas')?.getBoundingClientRect().height) unavailable.rgbView++;
      if (typeof stamp === 'string' && /^[1-9]\d*$/.test(stamp)) {
        if (stamps.last === null || BigInt(stamp) > BigInt(stamps.last)) {
          stamps.max_gap_ms = Math.max(stamps.max_gap_ms, now - lastAdvanceAt);
          lastAdvanceAt = now;
          if (stamps.last !== null) stamps.advances++;
        } else if (BigInt(stamp) < BigInt(stamps.last)) stamps.regressions++;
        stamps.first ??= stamp;
        stamps.last = stamp;
      }
    }
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  const end = performance.now();
  stamps.max_gap_ms = Math.round(Math.max(stamps.max_gap_ms, end - lastAdvanceAt));
  return { elapsed_ms: Math.round(end - start), rendered_snapshots: count, rendered_points: ranges,
    missing_snapshots: unavailable, max_snapshot_gap_ms: Math.round(Math.max(largestGap, end - lastSnapshotAt)),
    paired_rgb_stamp_ns: stamps };
}

async function run() {
  const duration = Number(values.duration);
  if (!Number.isFinite(duration) || duration < 2 || duration > 86400) throw Error('--duration must be 2–86400 seconds');
  const url = new URL(values.url);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw Error('Use a monitor URL without credentials');
  const binary = [process.env.CHROME_PATH, '/usr/bin/chromium', '/usr/bin/google-chrome',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    path.join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
    path.join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe')].find(p => p && existsSync(p));
  if (!binary) throw Error('Set CHROME_PATH to an installed Chromium browser');
  const profile = await fs.mkdtemp(path.join(tmpdir(), 'edge-readonly-monitor-'));
  const browser = spawn(binary, ['--headless=new', '--no-first-run', '--edge-skip-compat-layer-relaunch', '--disable-sync', '--disable-extensions',
    '--disable-background-networking', '--disable-gpu', '--remote-debugging-port=0',
    '--remote-debugging-address=127.0.0.1', '--user-data-dir=' + profile, 'about:blank'],
    { stdio: 'ignore', windowsHide: true });
  const exited = once(browser, 'exit');
  let socket, send;
  try {
    const portFile = path.join(profile, 'DevToolsActivePort');
    for (let i = 0; i < 150 && !existsSync(portFile); i++) await delay(100);
    const port = (await fs.readFile(portFile, 'utf8')).split(/\r?\n/)[0];
    const targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
    socket = new WebSocket(targets.find(target => target.type === 'page').webSocketDebuggerUrl);
    await once(socket, 'open', { signal: AbortSignal.timeout(5000) });
    let id = 0, pageErrors = 0, blockedWrites = 0, stateHttpErrors = 0;
    const pending = new Map();
    send = (method, params = {}, timeout = 10000) => new Promise((resolve, reject) => {
      const key = ++id;
      const timer = setTimeout(() => { pending.delete(key); reject(Error(method + ' timed out')); }, timeout);
      pending.set(key, packet => { clearTimeout(timer); packet.error ? reject(Error(packet.error.message)) : resolve(packet.result); });
      socket.send(JSON.stringify({ id: key, method, params }));
    });
    socket.onmessage = ({ data }) => {
      const packet = JSON.parse(data);
      if (packet.id) {
        pending.get(packet.id)?.(packet);
        pending.delete(packet.id);
      } else if (packet.method === 'Runtime.exceptionThrown') pageErrors++;
      else if (packet.method === 'Network.responseReceived') {
        const response = packet.params.response;
        if (new URL(response.url).pathname === '/api/state' && response.status >= 400) stateHttpErrors++;
      } else if (packet.method === 'Fetch.requestPaused') {
        const { request, requestId } = packet.params;
        const allowed = ['GET', 'HEAD', 'OPTIONS'].includes(request.method);
        if (!allowed) blockedWrites++;
        send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest',
          allowed ? { requestId } : { requestId, errorReason: 'BlockedByClient' }).catch(() => {});
      }
    };
    const evaluate = async (expression, timeout) => {
      const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, timeout);
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || 'Page evaluation failed');
      return result.result.value;
    };
    await send('Runtime.enable');
    await send('Network.enable');
    await send('Fetch.enable', { patterns: [{ urlPattern: url.origin + '/*' }] });
    await send('Emulation.setDeviceMetricsOverride', { width: 1560, height: 960, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: url.href });
    const ready = "typeof live !== 'undefined' && !!live?.cockpit && !!window.EdgeCockpit?.getSceneStats && !!document.querySelector('#monitor-cloud-summary')";
    for (let i = 0; i < 100 && !await evaluate(ready); i++) await delay(200);
    if (!await evaluate(ready)) throw Error('Monitor did not render a live snapshot within 20 seconds');
    const startedAt = new Date().toISOString();
    const stats = await evaluate('(' + measure.toString() + ')(' + duration * 1000 + ')', duration * 1000 + 20000);
    const passed = stats.rendered_snapshots >= 2 && stats.max_snapshot_gap_ms <= 3500 &&
      Object.values(stats.missing_snapshots).every(value => value === 0) && stats.paired_rgb_stamp_ns.advances > 0 &&
      stats.paired_rgb_stamp_ns.regressions === 0 && stats.paired_rgb_stamp_ns.max_gap_ms <= 3500 &&
      pageErrors === 0 && stateHttpErrors === 0 && blockedWrites === 0;
    const report = { started_at: startedAt, duration_seconds: duration, browser: (await send('Browser.getVersion')).product,
      url: url.origin + url.pathname + url.hash, ...stats, page_errors: pageErrors, state_http_errors: stateHttpErrors,
      blocked_write_requests: blockedWrites, passed };
    const json = JSON.stringify(report, null, 2) + '\n';
    if (values.output) await fs.writeFile(values.output, json);
    process.stdout.write(json);
    if (!passed) process.exitCode = 1;
  } finally {
    if (socket?.readyState === WebSocket.OPEN) {
      if (send) await send('Browser.close', {}, 1000).catch(() => {});
      socket.close();
    }
    await Promise.race([exited, delay(1000)]);
    if (browser.exitCode === null && !browser.signalCode) browser.kill();
    await Promise.race([exited, delay(1000)]);
    if (path.dirname(path.resolve(profile)) === path.resolve(tmpdir()) && path.basename(profile).startsWith('edge-readonly-monitor-'))
      await fs.rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
        .catch(() => console.error('Temporary browser profile could not be cleaned: ' + profile));
  }
}
run().catch(error => { console.error(error.message); process.exitCode = 2; });
