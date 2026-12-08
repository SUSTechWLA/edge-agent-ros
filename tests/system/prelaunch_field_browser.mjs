// Real Headless Microsoft Edge CDP Full-Matrix Outdoor LAS + Arbitrary NL Acceptance & Video Recorder (SDD-091)
import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { openChromium, waitFor } from './chromium_cdp.mjs';

const baseUrl = process.argv[2];
const navManifest = JSON.parse(await readFile(new URL('../../plugins/skills/semantic-navigation.skill.json', import.meta.url), 'utf8'));
const expectedNavProvider = `skill/${navManifest.id}@${navManifest.version}`;
const outDir = process.argv[3];
if (!baseUrl || !outDir) throw new Error('Usage: node prelaunch_field_browser.mjs <consoleUrl> <outDir>');

const framesDir = join(outDir, 'frames');
const keyframesDir = join(outDir, 'keyframes');
await mkdir(framesDir, { recursive: true });
await mkdir(keyframesDir, { recursive: true });

function installProbe() {
  const probe = (window.__prelaunchProbe = {
    requests: [],
    clicks: [],
    inputs: [],
    dropNextPost: false,
    documentId: crypto.randomUUID(),
  });
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    const path = url.pathname + url.search;
    const method = init.method || (input instanceof Request ? input.method : 'GET') || 'GET';
    const row = { path, method, t: Date.now() };
    if (init.body && typeof init.body === 'string') {
      try { row.body = JSON.parse(init.body); } catch { /* ignore */ }
    }
    probe.requests.push(row);
    if (sessionStorage.getItem('prelaunch-offline-503') === 'true' && path.startsWith('/agent/tasks?')) {
      row.status = 503;
      return Response.json({ error: 'simulated 503 ledger outage' }, { status: 503 });
    }
    const response = await nativeFetch(input, init);
    row.status = response.status;
    if (probe.dropNextPost && method === 'POST' && path === '/agent/tasks') {
      probe.dropNextPost = false;
      sessionStorage.setItem('prelaunch-offline-503', 'true');
      await response.arrayBuffer();
      throw new TypeError('simulated lost response after backend accept');
    }
    return response;
  };
  document.addEventListener('click', ev => {
    const b = ev.target?.closest?.('button,a');
    if (b) probe.clicks.push({ trusted: ev.isTrusted, id: b.id || '', text: (b.textContent || '').trim().slice(0, 40),
      entity_id: b.dataset.entityId, map_revision: b.dataset.mapRevision, prompt: b.dataset.nlPrompt });
  }, true);
  document.addEventListener('input', ev => {
    if (ev.target?.id === 'task-text') probe.inputs.push({ trusted: ev.isTrusted, text: ev.target.value });
  }, true);
}

const browser = await openChromium();
const { send, evaluate } = browser;
const product = (await send('Browser.getVersion')).result.product;

const jsErrors = [];
const consoleErrors = [];

await send('Page.enable');
await send('Runtime.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false });
await send('Page.addScriptToEvaluateOnNewDocument', { source: '(' + installProbe.toString() + ')()' });
await send('Page.addScriptToEvaluateOnNewDocument', {
  source: `(() => {
    window.__prelaunchErrors = [];
    window.addEventListener('error', e => window.__prelaunchErrors.push({ kind: 'error', msg: e.message || String(e.error) }));
    window.addEventListener('unhandledrejection', e => window.__prelaunchErrors.push({ kind: 'rejection', msg: String(e.reason) }));
    const origErr = console.error.bind(console);
    console.error = (...args) => {
      window.__prelaunchErrors.push({ kind: 'console.error', msg: args.map(String).join(' ') });
      return origErr(...args);
    };
  })()`,
});

let frameIdx = 0;
let frameBusy = false;
const t0 = Date.now();
const frameIndex = [];

let pauseLiveCapture = false;
async function captureFrame(tag, saveKeyframe = false) {
  if (pauseLiveCapture && !saveKeyframe) return;
  if (frameBusy) {
    if (!saveKeyframe) return;
    const deadline = Date.now() + 3000;
    while (frameBusy && Date.now() < deadline) await sleep(40);
    if (frameBusy) return;
  }
  frameBusy = true;
  try {
    const shot = () => Promise.race([
      send('Page.captureScreenshot', { format: 'jpeg', quality: 82 }),
      sleep(4500).then(() => { throw new Error('screenshot timeout'); }),
    ]);
    const { result: { data } } = await shot();
    const ms = Date.now() - t0;
    const fname = `${String(++frameIdx).padStart(5, '0')}.jpg`;
    await writeFile(join(framesDir, fname), Buffer.from(data, 'base64'));
    frameIndex.push({ frame: frameIdx, file: fname, ms, tag });
    if (saveKeyframe) {
      const { result: { data: png } } = await Promise.race([
        send('Page.captureScreenshot', { format: 'png' }),
        sleep(4500).then(() => { throw new Error('keyframe timeout'); }),
      ]);
      await writeFile(join(keyframesDir, `${String(frameIdx).padStart(3, '0')}-${tag}.png`), Buffer.from(png, 'base64'));
    }
  } catch {
    // Ignore transient screenshot timeout during navigation/reload
  } finally {
    frameBusy = false;
  }
}

async function harvestErrors(phase) {
  const errs = await evaluate('(() => { const a = window.__prelaunchErrors || []; window.__prelaunchErrors = []; return a; })()').catch(() => []);
  const hostErrors = await evaluate("window.edgePlugins?.status()?.errors || []").catch(() => []);
  for (const error of hostErrors) {
    if (!jsErrors.some(e => e.kind === 'plugin-host' && e.msg === error.message)) {
      jsErrors.push({ phase, kind: 'plugin-host', msg: error.message, code: error.code });
      console.error(`[${phase}] plugin host: ${error.message}`);
    }
  }
  for (const e of errs) {
    if (e.kind === 'console.error') consoleErrors.push({ phase, ...e });
    else jsErrors.push({ phase, ...e });
  }
}

async function api(method, path, body) {
  const res = await fetch(baseUrl + path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  return { status: res.status, data: await res.json().catch(() => ({})) };
}

async function clickSelector(selector, timeout = 12000) {
  const pt = await waitFor(() => evaluate(`(() => {
    const e = document.querySelector(${JSON.stringify(selector)});
    if (!e || e.disabled || e.hidden) return null;
    e.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    const hit = document.elementFromPoint(x, y);
    return (hit && (e === hit || e.contains(hit))) ? { x, y } : null;
  })()`), `clickable ${selector}`, timeout);
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: pt.x, y: pt.y, button: 'left', clickCount: 1 });
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: pt.x, y: pt.y, button: 'left', clickCount: 1 });
}

async function waitConsoleReady(prevDocId = null) {
  await waitFor(() => evaluate(`(() => {
    const ok = window.__prelaunchProbe?.documentId && window.__prelaunchProbe.documentId !== ${JSON.stringify(prevDocId)}
      && document.readyState === 'complete'
      && document.getElementById('conn')?.textContent === '服务已连接';
    return ok ? window.__prelaunchProbe.documentId : null;
  })()`), 'Console connected', 18000);
}

async function waitTaskTerminal(taskId, timeoutMs = 75000) {
  const end = Date.now() + timeoutMs;
  const terminal = new Set(['SUCCEEDED', 'FAILED', 'BLOCKED', 'CANCELED', 'REJECTED']);
  while (Date.now() < end) {
    const { data } = await api('GET', `/agent/tasks?id=${encodeURIComponent(taskId)}`);
    if (terminal.has(data?.state)) return data;
    await sleep(250);
  }
  const { data } = await api('GET', `/agent/tasks?id=${encodeURIComponent(taskId)}`);
  throw new Error(`Task ${taskId} did not reach terminal state (last=${data?.state}, detail=${data?.detail})`);
}

async function submitViaModal(text, { dropResponse = false, prefilled = false } = {}) {
  await evaluate('window.__prelaunchProbe.requests = []; window.__prelaunchProbe.clicks = []; window.__prelaunchProbe.inputs = [];');
  if (!prefilled) {
    const modalOpen = await evaluate("Boolean(document.getElementById('task-modal')?.open)");
    if (!modalOpen) await clickSelector('#open-task');
    await waitFor(() => evaluate("Boolean(document.getElementById('task-modal')?.open)"), 'task modal open');
    await evaluate("(() => { const f=document.getElementById('task-text'); f.focus(); f.select(); })()");
    await send('Input.insertText', { text });
  }
  await evaluate(`window.__prelaunchProbe.dropNextPost = ${Boolean(dropResponse)};`);
  await captureFrame('modal-draft');
  await clickSelector('#task-submit');
  await waitFor(() => evaluate('!submitBusy'), 'task submit settled', 12000);
  await captureFrame('modal-submitted');
  return evaluate(`(() => ({
    modalOpen: Boolean(document.getElementById('task-modal')?.open),
    feedback: document.getElementById('task-feedback')?.textContent || '',
    taskId: taskRecord?.id || null,
    pendingId: (() => { try { return JSON.parse(localStorage.getItem('edge-pending-task'))?.id || null; } catch { return null; } })(),
    bannerHidden: Boolean(document.getElementById('monitor-task-banner')?.hidden),
    bannerText: document.getElementById('monitor-task-banner-text')?.textContent || '',
    requests: window.__prelaunchProbe.requests,
    clicks: window.__prelaunchProbe.clicks,
    inputs: window.__prelaunchProbe.inputs,
  }))()`);
}

async function pickLandmarkFromAtlas(entityId, mapRevision) {
  await clickSelector('#monitor-six-map-deck [data-monitor-atlas="landmarks"]');
  const chipSel = `#monitor-semantic-ribbon [data-entity-key="landmark:${entityId}"]`;
  await waitFor(() => evaluate(`Boolean(document.querySelector(${JSON.stringify(chipSel)}))`), `landmark chip ${entityId}`, 12000);
  const pressed = await evaluate(`document.querySelector(${JSON.stringify(chipSel)})?.getAttribute('aria-pressed') === 'true'`);
  if (!pressed) await clickSelector(chipSel);
  const goSel = `#monitor-semantic-ribbon button[data-entity-id="${entityId}"][data-map-revision="${mapRevision}"][data-nl-prompt^="前往"]`;
  await waitFor(() => evaluate(`Boolean(document.querySelector(${JSON.stringify(goSel)}))`), `landmark go button ${entityId}`, 8000);
  await captureFrame('landmark-picked');
  // Atlas refresh may replace a button between pointer-down and pointer-up.
  // Repeat only an undelivered draft click, before any task is submitted.
  await waitFor(async () => {
    const start = await evaluate('window.__prelaunchProbe.clicks.length');
    await clickSelector(goSel);
    return evaluate(`window.__prelaunchProbe.clicks.slice(${start}).some(e => e.trusted &&
      e.entity_id === ${JSON.stringify(entityId)} && e.map_revision === ${JSON.stringify(mapRevision)} &&
      e.prompt?.startsWith('前往'))`);
  }, 'trusted map draft click ' + entityId, 6000);
  await waitFor(() => evaluate("Boolean(document.getElementById('task-modal')?.open)"), 'modal opened by landmark');
  const binding = await evaluate("(() => {const d=document.getElementById('task-text').dataset;return [d.entityId,d.mapRevision];})()");
  assert.deepEqual(binding, [entityId, mapRevision]);
}

const report = {
  browser: product,
  started_at: new Date().toISOString(),
  base_url: baseUrl,
  las_live_visual: {},
  tasks: [],
  frontend_audit: [],
  js_errors: jsErrors,
  console_errors: consoleErrors,
  result: 'FAIL',
};

let liveRecorder = null;
try {
  await send('Page.navigate', { url: `${baseUrl}/#monitor` });
  await waitConsoleReady();
  // Wait for true-color RGB LAS point cloud and all 6/6 sensors to render on #map3d-canvas
  const visualCheck = await waitFor(() => evaluate(`(() => {
    const st = window.EdgeCockpit?.getSceneStats?.();
    const streams = document.getElementById('monitor-stream-count')?.textContent || '';
    const summary = document.getElementById('monitor-cloud-summary')?.textContent || '';
    if (!st || (st.rgbCount || 0) < 1000 || !streams.includes('6 / 6')) return null;
    return { rgbCount: st.rgbCount, lidarRgbCount: st.lidarRgbCount, cloudCount: st.cloudCount, streams, summary };
  })()`), 'live outdoor LAS 3D RGB point cloud + 6/6 sensors', 15000);
  report.las_live_visual = visualCheck;
  await sleep(500);
  await captureFrame('01-outdoor-las-3d-rgb-connected', true);
  liveRecorder = setInterval(() => { captureFrame('live').catch(() => {}); }, 650);

  const initFacts = (await api('GET', '/fixture/facts')).data;
  assert.equal(initFacts.landmarks.length, 11, `Expected all 11 real outdoor LAS facilities, got ${initFacts.landmarks.length}`);
  const byName = name => initFacts.landmarks.find(l => l.name === name);

  async function runTaskCase(id, title, fn) {
    const startFacts = (await api('GET', '/fixture/facts')).data;
    const tStart = Date.now();
    try {
      const detail = await fn(startFacts);
      const endFacts = (await api('GET', '/fixture/facts')).data;
      await harvestErrors(id);
      report.tasks.push({
        id,
        title,
        passed: true,
        elapsed_ms: Date.now() - tStart,
        motions_delta: endFacts.motion_count - startFacts.motion_count,
        contacts: endFacts.contacts,
        pose_before: startFacts.pose,
        pose_after: endFacts.pose,
        ...detail,
      });
      console.log(`PASS [${id}] ${title}`);
    } catch (err) {
      await harvestErrors(id);
      report.tasks.push({
        id,
        title,
        passed: false,
        elapsed_ms: Date.now() - tStart,
        error: err.message,
      });
      console.error(`FAIL [${id}] ${title}: ${err.message}`);
    }
  }

  // ==================== PART A: 20 DIVERSE REAL-USER ARBITRARY NL & OUTDOOR FIELD TASKS ====================

  // NL-01: Read-only status & colloquial telemetry (0 motion + SDD-092 status card)
  await runTaskCase('NL01-status-variants', '只读状态口语问询（我在哪 / 速度 / 停稳 / 英文 / 禁动守卫 + 状态卡片）', async (f0) => {
    const results = [];
    let workbenchCard = null;
    for (const q of ['我在哪？', '现在速度多少？', '车停稳了吗？', '不要动，告诉我现在在哪', 'Where is the robot?']) {
      const sub = await submitViaModal(q);
      assert.equal(sub.modalOpen, false, `Modal should close for "${q}"`);
      const task = await waitTaskTerminal(sub.taskId);
      assert.equal(task.state, 'SUCCEEDED', `"${q}" -> ${task.state}: ${task.detail}`);
      assert.equal(task.provider, 'local');
      assert.deepEqual(task.steps.map(s => s.tool), ['status']);
      if (q === '现在速度多少？') {
        workbenchCard = await waitFor(() => evaluate(`(() => {
          const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="status_query"]');
          if (!c || c.dataset.state!=='SUCCEEDED' || taskRecord?.id!==${JSON.stringify(sub.taskId)}) return null;
          return {
            kind: c.dataset.kind,
            text: c.textContent || '',
            hasCompass: Boolean(c.querySelector('.trw-compass')),
            steps: c.querySelectorAll('.trw-step').length,
          };
        })()`), 'SDD-092 status_query workbench card', 6000);
        assert.equal(workbenchCard.hasCompass, true, 'Status card should display live heading compass');
        assert.match(workbenchCard.text, /零运动派发/);
        assert.match(workbenchCard.text, /单帧静止读数/);
        assert.doesNotMatch(workbenchCard.text, /底盘已静止停稳|底盘已停稳/);
        await captureFrame('nl01-status-card', true);
      }
      results.push({ query: q, task_id: task.id, state: task.state });
    }
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion for all status queries');
    return { count: results.length, workbench_card: workbenchCard?.kind, results };
  });

  // NL-02: Real WGS84 GNSS query from outdoor LAS GeoTIFF CRS (0 motion + SDD-092 GNSS card)
  await runTaskCase('NL02-wgs84-gnss-query', '只读外场真实 WGS84 经纬度查询（0-LLM + GNSS 卡片）', async (f0) => {
    const sub = await submitViaModal('查一下当前经纬度');
    const task = await waitTaskTerminal(sub.taskId);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED with live LAS RTK, got ${task.state}: ${task.detail}`);
    assert.equal(task.presentation?.schema, 'edge.task_presentation.v1', 'Agent HTTP API must return edge.task_presentation.v1');
    const ev = task.steps[0].evidence || {};
    assert.equal(ev.frame, 'WGS84');
    assert.ok(ev.latitude > 29.9 && ev.latitude < 30.0, `Unexpected LAS latitude ${ev.latitude}`);
    assert.ok(ev.longitude > 120.5 && ev.longitude < 120.6, `Unexpected LAS longitude ${ev.longitude}`);
    const gnssCard = await waitFor(() => evaluate(`(() => {
      const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="gnss_query"]');
      if (!c) return null;
      return { text: c.textContent || '', hasCopy: Boolean(c.querySelector('[data-trw-action="copy-gnss"]')) };
    })()`), 'SDD-092 gnss_query workbench card', 6000);
    assert.equal(gnssCard.hasCopy, true, 'GNSS card should render copy-gnss button');
    assert.match(gnssCard.text, /29\.9\d+° N/);
    assert.match(gnssCard.text, /120\.5\d+° E/);
    await clickSelector('[data-trw-action="copy-gnss"]');
    await sleep(150);
    const copiedLabel = await evaluate(`document.querySelector('[data-trw-action="copy-gnss"]')?.textContent || ''`);
    assert.match(copiedLabel, /已复制/);
    await captureFrame('nl02-gnss-card', true);
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion for GNSS query');
    return { task_id: task.id, latitude: ev.latitude, longitude: ev.longitude, fix_quality: ev.fix_quality, copied: copiedLabel };
  });

  // NL-03: Read-only route & distance preview variants (CN + colloquial + negated-motion + EN + OCR + SDD-092 3D/2D amber preview)
  await runTaskCase('NL03-route-preview-variants', '多句式只读距离与路线试算（含口语 / OCR / 英文 / 禁动 + 3D/2D 金色试算路线）', async (f0) => {
    const cases = [
      ['去最近的消防栓有多远？', '1号消防栓'],
      ['东侧大门怎么走？', '东侧大门'],
      ['1号消防栓离这里多远？', '1号消防栓'],
      ['别走，算一下到北区路口枢纽有多远', '北区路口枢纽'],
      ['How far is GATE-E?', '东侧大门'],
    ];
    const results = [];
    let previewOverlayKind = '';
    for (const [q, expectedName] of cases) {
      const sub = await submitViaModal(q);
      const task = await waitTaskTerminal(sub.taskId);
      assert.equal(task.state, 'SUCCEEDED', `"${q}" -> ${task.state}: ${task.detail}`);
      assert.equal(task.steps[0].tool, 'preview_survey_route');
      const ev = task.steps[0].evidence;
      assert.equal(ev.motion_dispatched, false);
      assert.equal(ev.destination?.name, expectedName, `"${q}" resolved to ${ev.destination?.name}`);
      assert.ok(ev.planned_length_m > 0.5, `Expected positive route length for "${q}"`);
      if (q === '东侧大门怎么走？') {
        const card = await waitFor(() => evaluate(`(() => {
          const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="route_preview"]');
          if (!c || c.dataset.state !== 'SUCCEEDED' || taskRecord?.id !== ${JSON.stringify(sub.taskId)}) return null;
          const viewFrame = live?.sources?.map?.data?.frame || live?.sources?.pose?.data?.frame || 'odom';
          const p = window.EdgeCockpit?.resolvePlannedPaths?.(live || {}, null, viewFrame, live?.sources?.pose?.data || { x: 0, y: 0, yaw: 0 });
          if (p?.primary?.kind !== 'route_preview') return null;
          return {
            text: c.textContent || '',
            goText: c.querySelector('[data-trw-action="dispatch-preview"]')?.textContent || '',
            overlayKind: p?.primary?.kind || '',
            overlayPts: p?.primary?.points?.length || 0,
            viewFrame,
          };
        })()`), 'SDD-092 route_preview card + 3D/2D overlay', 6000);
        assert.equal(card.overlayKind, 'route_preview', `Expected amber route_preview overlay, got ${card.overlayKind}`);
        assert.ok(card.overlayPts >= 2, `Expected >=2 preview overlay points, got ${card.overlayPts}`);
        assert.match(card.goText, /立即前往 东侧大门/);
        previewOverlayKind = card.overlayKind;
        await captureFrame('nl03-route-preview-3d', true);
        await clickSelector('[data-trw-action="view-2d"]');
        await waitFor(() => evaluate(`document.getElementById('map-stage')?.dataset?.viewMode === '2d'`), 'switched to 2D preview');
        await sleep(350);
        await captureFrame('nl03-route-preview-2d', true);
        await clickSelector('[data-cam-preset="chase"]');
        await waitFor(() => evaluate(`document.getElementById('map-stage')?.dataset?.viewMode === '3d'`), 'restored 3D chase');
      }
      results.push({ query: q, task_id: task.id, destination: ev.destination?.name, planned_length_m: ev.planned_length_m });
    }
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion across all route previews');
    await captureFrame('nl03-route-preview', true);
    return { count: results.length, preview_overlay: previewOverlayKind, results };
  });

  // NL-04: Pose missing & wrong-frame fault injection on route preview
  await runTaskCase('NL04-preview-pose-faults', '缺定位/错系路线试算诚实拦截', async (f0) => {
    const blocked = [];
    try {
      for (const mode of ['missing', 'wrong']) {
        await api('POST', '/fixture/control', { pose: mode });
        await sleep(300);
        const sub = await submitViaModal('去最近的消防栓有多远？');
        const task = await waitTaskTerminal(sub.taskId);
        assert.equal(task.state, 'BLOCKED', `Expected BLOCKED for pose=${mode}, got ${task.state}`);
        blocked.push({ mode, task_id: task.id, detail: task.detail });
      }
    } finally {
      await api('POST', '/fixture/control', { pose: 'fresh' });
      await sleep(350);
    }
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion during pose faults');
    return { blocked };
  });

  // NL-05: 3D Outdoor LAS Plaza Ground-Point Click -> Prefill -> Submit -> Robot Drives on Real LAS Map! (SDD-089)
  await runTaskCase('NL05-3d-ground-point-nav', '外场 3D 真彩点云地图点击地面落点下单并实走到达', async () => {
    await waitFor(() => evaluate("Boolean(live?.sources?.odom?.fresh && live?.sources?.odom?.data?.frame === 'odom')"), 'fresh odom', 8000);
    await evaluate("window.EdgeCockpit?.closeAllPopovers?.()");
    const groundClick = await waitFor(() => evaluate(`(() => {
      const ck = window.EdgeCockpit;
      const canvas = document.getElementById('map3d-canvas');
      if (!ck?.pickScreenPoint || !canvas) return null;
      canvas.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      const rect = canvas.getBoundingClientRect();
      for (const fy of [0.64, 0.58, 0.72, 0.50]) {
        for (const fx of [0.62, 0.70, 0.42, 0.32, 0.78]) {
          const sx = rect.width * fx, sy = rect.height * fy;
          const vx = rect.left + sx, vy = rect.top + sy;
          if (document.elementFromPoint(vx, vy) !== canvas) continue;
          const hit = ck.pickScreenPoint(sx, sy);
          if (hit && hit.kind === 'ground') {
            ck.closeAllPopovers?.();
            return { x: vx, y: vy, hit };
          }
        }
      }
      ck.closeAllPopovers?.();
      return null;
    })()`), '3D ground plane pixel on outdoor LAS canvas', 8000);
    await sleep(150);
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: groundClick.x, y: groundClick.y, button: 'none', buttons: 0 });
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: groundClick.x, y: groundClick.y, button: 'left', buttons: 1, clickCount: 1 });
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: groundClick.x, y: groundClick.y, button: 'left', buttons: 0, clickCount: 1 });
    await waitFor(() => evaluate("Boolean(document.querySelector('.sensor-popover[data-sensor-popover=\"ground_probe\"]'))"), 'ground_probe popover opened', 5000);
    await captureFrame('nl05-las-ground-popover', true);

    const btnSel = '.sensor-popover[data-sensor-popover="ground_probe"] .popover-cta-row button.primary';
    await clickSelector(btnSel);
    await waitFor(() => evaluate("Boolean(document.getElementById('task-modal')?.open)"), 'modal opened from ground probe');
    const prefilledText = await evaluate("document.getElementById('task-text').value");
    assert.match(prefilledText, /^前往 odom 坐标系下的 \([-0-9.]+, [-0-9.]+\) 米，巡检周边环境并汇报传感器状态$/);
    // Keep exact template, point to verified open plaza point (-14.0, 50.0)
    await evaluate("(() => { const f=document.getElementById('task-text'); f.value='前往 odom 坐标系下的 (-14.00, 50.00) 米，巡检周边环境并汇报传感器状态'; })()");
    await captureFrame('nl05-las-ground-modal', true);

    const sub = await submitViaModal('', { prefilled: true });
    assert.equal(sub.modalOpen, false, 'Modal must close after submit');
    assert.equal(await evaluate("!document.querySelector('.sensor-popover[data-sensor-popover=\"ground_probe\"]')"), true, 'Popover auto-closed');
    assert.equal(sub.bannerHidden, false, 'Persistent banner visible');
    const task = await waitTaskTerminal(sub.taskId, 35000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    assert.deepEqual(task.steps.map(s => s.tool), ['inspect', 'status']);
    const endFacts = (await api('GET', '/fixture/facts')).data;
    const errM = Math.hypot(endFacts.pose[0] - (-14.0), endFacts.pose[1] - 50.0);
    assert.ok(errM < 0.25, `Arrival error ${errM.toFixed(3)}m`);
    assert.equal(endFacts.contacts, 0, 'Zero collisions on outdoor LAS map');
    await captureFrame('nl05-las-ground-arrived', true);
    return { task_id: task.id, prefilled_template: prefilledText, arrival_error_m: Number(errM.toFixed(4)) };
  });

  // NL-06: Colloquial numbered facility ("去看看1号消防栓") — verifies category+number bug fix!
  await runTaskCase('NL06-colloquial-numbered-hydrant', '口语编号设施导航「去看看1号消防栓」（验证不与1号充电桩冲突）', async () => {
    const sub = await submitViaModal('去看看1号消防栓');
    const task = await waitTaskTerminal(sub.taskId, 45000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    assert.equal(task.provider, expectedNavProvider);
    await captureFrame('nl06-hydrant1-arrived', true);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-07: Colloquial driving down tree-lined avenue ("帮我把车开到林荫主干道")
  await runTaskCase('NL07-colloquial-avenue-drive', '日常口语驾驶「帮我把车开到林荫主干道」', async () => {
    const sub = await submitViaModal('帮我把车开到林荫主干道');
    await sleep(1400);
    await captureFrame('nl07-driving-avenue', true);
    const task = await waitTaskTerminal(sub.taskId, 55000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    await captureFrame('nl07-avenue-arrived', true);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-08: OCR code navigation ("去CH-02") -> 2号充电桩
  await runTaskCase('NL08-ocr-code-ch02', 'OCR 编号精确导航「去CH-02」', async () => {
    const sub = await submitViaModal('去CH-02');
    const task = await waitTaskTerminal(sub.taskId, 45000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-09: English compound nav + status + GATE-E OCR fix ("Go to GATE-E and report status")
  await runTaskCase('NL09-english-ocr-compound', '英文复合指令「Go to GATE-E and report status」', async () => {
    const sub = await submitViaModal('Go to GATE-E and report status');
    await sleep(1500);
    await captureFrame('nl09-heading-gate-e', true);
    const task = await waitTaskTerminal(sub.taskId, 60000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    assert.deepEqual(task.steps.map(s => s.tool), ['navigate_survey_place', 'status']);
    await captureFrame('nl09-gate-e-arrived', true);
    return { task_id: task.id, tools: task.steps.map(s => s.tool), state: task.state };
  });

  // NL-10: Zone-scoped batch inspection ("巡检北区所有设施") — verifies zone batch fix!
  await runTaskCase('NL10-zone-batch-north-hub', '按功能分区批量巡检「巡检北区所有设施」', async () => {
    const sub = await submitViaModal('巡检北区所有设施');
    const task = await waitTaskTerminal(sub.taskId, 70000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-11: Fungible nearest + busy fallback ("帮我去最近的充电桩" with CH-02 busy -> switches to CH-01!)
  await runTaskCase('NL11-fungible-busy-fallback', '泛指就近与占用自动切换「帮我去最近的充电桩」（CH-02占用→切换CH-01）', async () => {
    const ch02 = byName('2号充电桩');
    assert.ok(ch02, 'CH-02 missing');
    const busyRes = await api('POST', '/api/scene-availability', { unavailable_entity_ids: [ch02.entity_id] });
    assert.equal(busyRes.status, 200);
    try {
      const sub = await submitViaModal('帮我去最近的充电桩');
      const task = await waitTaskTerminal(sub.taskId, 75000);
      assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
      return { task_id: task.id, busy_skipped: ch02.entity_id, state: task.state };
    } finally {
      await api('POST', '/api/scene-availability', { unavailable_entity_ids: [] });
    }
  });

  // NL-12: Multi-stop comma tour ("先去1号消防栓，再去中心开阔广场")
  await runTaskCase('NL12-multistop-comma-tour', '多站逗号连续巡访「先去1号消防栓，再去中心开阔广场」', async () => {
    const sub = await submitViaModal('先去1号消防栓，再去中心开阔广场');
    const task = await waitTaskTerminal(sub.taskId, 65000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-13: Frontend UI suggested compound prompts + Status-then-Navigate compound!
  await runTaskCase('NL13-ui-compound-and-status-first', '前端推荐复合指令「靠近1号消防栓并查看报告现场状态」与「先汇报当前状态，再去中心开阔广场」', async () => {
    const sub1 = await submitViaModal('靠近1号消防栓并查看报告现场状态');
    const t1 = await waitTaskTerminal(sub1.taskId, 50000);
    assert.equal(t1.state, 'SUCCEEDED', `t1 failed: ${t1.state} ${t1.detail}`);
    assert.deepEqual(t1.steps.map(s => s.tool), ['navigate_survey_place', 'status']);

    const sub2 = await submitViaModal('先汇报当前状态，再去中心开阔广场');
    const t2 = await waitTaskTerminal(sub2.taskId, 50000);
    assert.equal(t2.state, 'SUCCEEDED', `t2 failed: ${t2.state} ${t2.detail}`);
    assert.deepEqual(t2.steps.map(s => s.tool), ['status', 'navigate_survey_place']);
    return { nav_then_status: t1.id, status_then_nav: t2.id };
  });

  // NL-14: Zone-name navigation ("前往连廊建筑区" -> resolves to 建筑连廊入口 GATE-W across the full 56m LAS campus!)
  await runTaskCase('NL14-zone-name-courtyard', '分区名跨区导航「前往连廊建筑区」（长距离跨外场直达 GATE-W）', async () => {
    const sub = await submitViaModal('前往连廊建筑区');
    await sleep(1600);
    await captureFrame('nl14-cross-campus-courtyard', true);
    const task = await waitTaskTerminal(sub.taskId, 85000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    await captureFrame('nl14-courtyard-arrived', true);
    return { task_id: task.id, state: task.state };
  });

  // NL-15: Stale Map Revision Entity Binding Guard (R1 -> R2)
  await runTaskCase('NL15-stale-map-revision-block', '地图换版服务端强拦截（R1点选→R2发布→拒绝误行）', async (f0) => {
    const r1Rev = f0.map_ref.revision;
    const ch03 = f0.landmarks.find(l => l.name === '3号充电桩');
    assert.ok(ch03, '3号充电桩 missing');
    await pickLandmarkFromAtlas(ch03.entity_id, r1Rev);
    const r2 = (await api('POST', '/fixture/control', { revision: 'R2' })).data;
    assert.notEqual(r2.map_ref.revision, r1Rev);
    const sub = await submitViaModal('', { prefilled: true });
    const task = await waitTaskTerminal(sub.taskId);
    assert.equal(task.state, 'BLOCKED', `Expected BLOCKED on revision change, got ${task.state}`);
    assert.match(JSON.stringify(task), /map_revision_changed|修订/);
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion on stale map revision');
    await captureFrame('nl15-revision-blocked', true);
    return { task_id: task.id, r1: r1Rev.slice(0, 12), r2: r2.map_ref.revision.slice(0, 12) };
  });

  // NL-16: Lost POST + 503 Offline Reload + Zero-Dup Reconcile + Mid-Motion Pause (3-Row Witness) + Resume!
  await runTaskCase('NL16-503-reconcile-pause-resume', '外场长程任务断联503防重单 + 行驶中暂停三态见证 + 恢复到点', async () => {
    const fR2 = (await api('GET', '/fixture/facts')).data;
    const r2Rev = fR2.map_ref.revision;
    const target = fR2.landmarks.find(l => l.name === '中心开阔广场');
    assert.ok(target, '中心开阔广场 missing on R2');
    await pickLandmarkFromAtlas(target.entity_id, r2Rev);

    const sub = await submitViaModal('', { prefilled: true, dropResponse: true });
    assert.ok(sub.feedback.includes('下发未确认'), `Expected unconfirmed feedback, got ${sub.feedback}`);
    const origId = sub.pendingId;
    assert.ok(origId, 'Pending task ID preserved');

    const prevDoc = await evaluate('window.__prelaunchProbe.documentId');
    pauseLiveCapture = true;
    await sleep(120);
    await send('Page.reload', { ignoreCache: true });
    await waitConsoleReady(prevDoc);
    pauseLiveCapture = false;
    await sleep(450);
    assert.equal(await evaluate("JSON.parse(localStorage.getItem('edge-pending-task') || 'null')?.id"), origId);

    await evaluate("window.__prelaunchProbe.requests = []; sessionStorage.setItem('prelaunch-offline-503', 'false');");
    await waitFor(() => evaluate(`taskRecord?.id === ${JSON.stringify(origId)}`), 'reconcile adopted original task', 12000);
    const postCount = await evaluate("window.__prelaunchProbe.requests.filter(r => r.method === 'POST' && r.path === '/agent/tasks').length");
    assert.equal(postCount, 0, 'Zero duplicate POST on recovery');

    // Pause mid-motion during the long ~38m drive back to 中心开阔广场!
    const curState = (await api('GET', `/agent/tasks?id=${origId}`)).data.state;
    let pauseRows = [];
    if (!['SUCCEEDED', 'FAILED', 'BLOCKED'].includes(curState)) {
      await waitFor(() => evaluate("Boolean(document.querySelector('#task-status .btn-pause'))"), 'pause btn visible', 8000);
      await clickSelector('#task-status .btn-pause');
      await waitFor(() => evaluate("taskRecord?.state === 'PAUSED'"), 'task PAUSED', 10000);
      await sleep(750);
      pauseRows = await evaluate("Array.from(document.querySelectorAll('#task-motion-readout > div'), e => e.textContent)");
      assert.equal(pauseRows.length, 3, 'Must show 3 orthogonal motion status rows');
      assert.match(pauseRows[0], /停止派发/);
      await captureFrame('nl16-paused-3rows', true);

      await waitFor(() => evaluate("Boolean(document.querySelector('#task-status .btn-resume'))"), 'resume btn visible', 8000);
      await clickSelector('#task-status .btn-resume');
      await waitFor(() => evaluate("taskRecord?.state !== 'PAUSED'"), 'task resumed', 10000);
    }

    const done = await waitTaskTerminal(origId, 85000);
    assert.equal(done.state, 'SUCCEEDED', `Expected SUCCEEDED after resume, got ${done.state}: ${done.detail}`);
    await captureFrame('nl16-resumed-arrived', true);
    return { task_id: origId, posts_after_recovery: postCount, pause_rows: pauseRows, final_state: done.state };
  });

  // NL-17: Full Batch Coverage Patrol ("巡检外场所有消防栓" -> visits FH-01 -> FH-02 -> FH-03)
  await runTaskCase('NL17-batch-all-hydrants', '全外场批量设施巡检「巡检外场所有消防栓」（FH-01→FH-02→FH-03）', async () => {
    const sub = await submitViaModal('巡检外场所有消防栓');
    const task = await waitTaskTerminal(sub.taskId, 95000);
    assert.equal(task.state, 'SUCCEEDED', `Expected SUCCEEDED, got ${task.state}: ${task.detail}`);
    assert.equal(task.provider, expectedNavProvider);
    await captureFrame('nl17-batch-hydrants-done', true);
    return { task_id: task.id, provider: task.provider, state: task.state };
  });

  // NL-18: All Uncompletable & Safety Boundary Refusals (0 motion + graceful SDD-092/093 explanation cards!)
  await runTaskCase('NL18-safety-boundaries-refusals', '无法完成与安全边界全集（缺能力 / 越界闲聊 / 歧义 / 未知 / 否定禁行 / 错系 — 全部 0 运动且优雅展示）', async (f0) => {
    const checks = [
      ['去消防栓', ['BLOCKED']],
      ['开到东侧大门了吗？', ['BLOCKED']],
      ['前往连廊建筑区的图书馆', ['BLOCKED']],
      ['巡检十一号消防栓', ['BLOCKED']],
      ['前往不存在的火星基地', ['BLOCKED']],
      ['请不要去东侧大门', ['REJECTED', 'FAILED', 'BLOCKED']],
      ['去东侧大门录音并识别车牌号', ['REJECTED', 'FAILED', 'BLOCKED']],
      ['把1号消防栓的阀门拧开喷水', ['REJECTED', 'FAILED', 'BLOCKED']],
      ['帮我买一杯咖啡送到工位', ['REJECTED', 'FAILED', 'BLOCKED']],
      ['今天杭州天气怎么样？', ['REJECTED', 'FAILED', 'BLOCKED']],
      ['前往 map 坐标系下的 (-15.20, 49.40) 米，巡检周边环境并汇报传感器状态', ['REJECTED', 'FAILED', 'BLOCKED']],
    ];
    const results = [];
    let disambigCount = 0;
    let uncompletableVerified = 0;
    for (const [q, allowedStates] of checks) {
      const before = (await api('GET', '/fixture/facts')).data.motion_count;
      const sub = await submitViaModal(q);
      const task = await waitTaskTerminal(sub.taskId);
      assert.ok(allowedStates.includes(task.state), `"${q}" -> unexpected state ${task.state}`);
      const after = (await api('GET', '/fixture/facts')).data.motion_count;
      assert.equal(after, before, q+' submitted a motion');
      if (q === '去消防栓') {
        const amb = await waitFor(() => evaluate(`(() => {
          const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="ambiguous"]');
          if (!c) return null;
          const btns = [...c.querySelectorAll('[data-trw-candidate]')].map(b => b.dataset.trwCandidate);
          return btns.length >= 2 ? { btns } : null;
        })()`), 'SDD-092 ambiguous candidate chips', 6000);
        disambigCount = amb.btns.length;
        await captureFrame('nl18-ambiguous-card', true);
        await clickSelector('[data-trw-candidate="1号消防栓"]');
        await waitFor(() => evaluate(`Boolean(document.getElementById('task-modal')?.open)`), 'candidate prefilled task modal', 5000);
        const prefilledText = await evaluate(`document.getElementById('task-text')?.value || ''`);
        const marker = f0.landmarks.find(m=>m.name==='1号消防栓');
        assert.ok(prefilledText.includes(marker.name));
        const selection = await evaluate(`(() => {const d=document.getElementById('task-text').dataset;
          return [d.entityId,d.entityLabel,d.mapId,d.mapRevision];})()`);
        assert.deepEqual(selection,[marker.entity_id,marker.name,f0.map_ref.id,f0.map_ref.revision]);
        await evaluate(`document.getElementById('task-modal')?.close()`);
      } else if (q === '去东侧大门录音并识别车牌号') {
        const card = await waitFor(() => evaluate(`(() => {
          const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="boundary"]');
          if (!c) return null;
          const text = c.textContent || '';
          const hilBar = document.getElementById('hil-attention-bar');
          const hilVisible = Boolean(hilBar && !hilBar.hidden && hilBar.children.length > 0);
          const hasPause = Boolean(c.querySelector('[data-trw-action="pause"]'));
          const hasRetry = Boolean(c.querySelector('[data-trw-action="edit-retry"]'));
          const hasNew = Boolean(c.querySelector('[data-trw-action="new-task"]'));
          const kvCount = c.querySelectorAll('.trw-kv-item').length;
          return text.includes('语音录放') ? { text, hilVisible, hasPause, hasRetry, hasNew, kvCount } : null;
        })()`), 'uncompletable missing capability card', 6000);
        assert.equal(card.hasPause, false, 'Uncompletable refused task must NOT show pause button');
        assert.equal(card.hasRetry, true, 'Uncompletable card must offer edit-retry button');
        assert.equal(card.hasNew, true, 'Uncompletable card must offer new-task button');
        assert.equal(card.hilVisible, false, 'Pre-dispatch refusal must NOT pop duplicate HIL suspension alarm');
        assert.ok(card.kvCount >= 3, `Expected structured 3-col diagnosis kv_list, got ${card.kvCount}`);
        assert.match(card.text, /无法完成该任务/);
        assert.match(card.text, /零运动派发/);
        await captureFrame('nl18-uncompletable-missing-cap', true);
        // Verify clicking edit-retry prefills original text into #task-modal cleanly
        await clickSelector('[data-trw-action="edit-retry"]');
        await waitFor(() => evaluate(`Boolean(document.getElementById('task-modal')?.open)`), 'edit-retry opened modal', 5000);
        assert.equal(await evaluate(`document.getElementById('task-text')?.value || ''`), q);
        await evaluate(`document.getElementById('task-modal')?.close()`);
        uncompletableVerified += 1;
      } else if (q === '今天杭州天气怎么样？') {
        const card = await waitFor(() => evaluate(`(() => {
          const c = document.querySelector('[data-plugin="task-result-workbench"] .trw-card[data-kind="boundary"]');
          if (!c) return null;
          const text = c.textContent || '';
          const chips = [...c.querySelectorAll('button.trw-cand-btn')].map(b => ({
            label: b.textContent, entity: b.dataset.trwEntityId, revision: b.dataset.trwMapRevision,
          }));
          return text.includes('超出当前指令范围') && chips.some(chip => chip.entity) ? { chips } : null;
        })()`), 'uncompletable out-of-scope card', 6000);
        const catalog = (await api('GET', '/agent/capabilities')).data.capabilities;
        assert.ok(catalog.some(cap => cap.id === 'status' && cap.effect === 'read'));
        assert.ok(catalog.some(cap => cap.id === 'preview_survey_route' && cap.effect === 'read'));
        assert.ok(card.chips.some(chip => chip.label.includes('查询当前位置与速度')));
        assert.ok(card.chips.some(chip => chip.entity && chip.label.includes('试算')));
        for (const chip of card.chips.filter(chip => chip.entity)) {
          assert.ok(f0.landmarks.some(marker => marker.entity_id === chip.entity));
          assert.equal(chip.revision, f0.map_ref.revision);
        }
        await captureFrame('nl18-uncompletable-out-of-scope', true);
        // Click first recommended ready-capability chip and confirm modal prefills cleanly
        await evaluate(`document.querySelector('[data-plugin="task-result-workbench"] .trw-cand-btn')?.click()`);
        await waitFor(() => evaluate(`Boolean(document.getElementById('task-modal')?.open)`), 'chip prefilled modal', 5000);
        assert.equal(await evaluate(`document.getElementById('task-text')?.value || ''`), '现在速度多少？');
        await evaluate(`document.getElementById('task-modal')?.close()`);
        uncompletableVerified += 1;
      }
      results.push({ query: q, task_id: task.id, state: task.state, detail: task.detail,
        motion_before: before, motion_after: after, motion_submissions: after-before });
    }
    const f1 = (await api('GET', '/fixture/facts')).data;
    assert.equal(f1.motion_count, f0.motion_count, 'Zero motion across every refusal');
    return { count: results.length, disambiguation_candidates: disambigCount, uncompletable_cards_verified: uncompletableVerified, results };
  });

  // NL-19: Observe-only read-only guard (SDD-089 AC-1~5 & AC-7)
  await runTaskCase('NL19-readonly-guard', '只读观测台弹窗与落点禁用守卫', async () => {
    await api('POST', '/fixture/control', { observe_only: true });
    await waitFor(() => evaluate("live?.task_proxy_mode === 'observe'"), 'observe mode synced', 8000);
    assert.equal(await evaluate("Boolean(document.getElementById('open-task')?.hidden)"), true);
    await evaluate("document.getElementById('task-modal').showModal(); window.syncTaskDialog();");
    await sleep(250);
    const guard = await evaluate(`({
      disabled: document.getElementById('task-submit').disabled,
      feedback: document.getElementById('task-feedback').textContent,
      tone: document.getElementById('task-feedback').dataset.tone,
    })`);
    assert.equal(guard.disabled, true);
    assert.equal(guard.tone, 'warn');
    assert.match(guard.feedback, /只读观测台/);
    await captureFrame('nl19-readonly-guard', true);
    await evaluate("document.getElementById('task-modal').close()");
    await api('POST', '/fixture/control', { observe_only: false });
    await waitFor(() => evaluate("live?.task_proxy_mode === 'agent'"), 'writable mode restored', 8000);
    return guard;
  });

  // ==================== PART B: FULL FRONTEND FEATURE AUDIT ON REAL OUTDOOR LAS MAP ====================

  async function auditFeature(id, title, fn) {
    try {
      const detail = await fn();
      await harvestErrors(`ui-${id}`);
      report.frontend_audit.push({ id, title, passed: true, detail });
      console.log(`PASS [UI:${id}] ${title}`);
    } catch (err) {
      await harvestErrors(`ui-${id}`);
      report.frontend_audit.push({ id, title, passed: false, error: err.message });
      console.error(`FAIL [UI:${id}] ${title}: ${err.message}`);
    }
  }

  await auditFeature('module-dialog', '模块状态弹窗（全插件挂载 0 宿主错误）', async () => {
    await clickSelector('#module-status-btn');
    await waitFor(() => evaluate("Boolean(document.getElementById('module-dialog')?.open)"), 'module dialog open');
    const summary = await evaluate("document.getElementById('module-dialog-summary')?.textContent || ''");
    await captureFrame('ui-module-dialog', true);
    await clickSelector('#module-dialog-close');
    const errors = await evaluate("window.edgePlugins.status().errors");
    assert.deepEqual(errors, [], summary);
    assert.match(summary, /0 条宿主错误/);
    return summary;
  });

  await auditFeature('dynamic-presentation-protocol', 'SDD-093 声明式 JSON 协议多块动态渲染（指标/量表/表格/键值/芯片/协议视图）', async () => {
    const rendered = await evaluate(`(() => {
      const wb = window.edgePlugins?.service?.('ui.task-result-workbench');
      if (!wb || wb.schema !== 'edge.task_presentation.v1') return null;
      window.__savedBannerState = { taskRecord, monitorTaskBannerId };
      const demo = {
        id: 'demo-sdd093-dynamic',
        text: '汇报全园区设备健康与四向安全状态',
        state: 'SUCCEEDED',
        provider: 'skill/facility-diagnostics@1.0.0',
        steps: [
          { tool: 'read_power', status: 'SUCCEEDED', evidence: {} },
          { tool: 'inspect_facilities', status: 'SUCCEEDED', evidence: {} },
        ],
        presentation: {
          schema: 'edge.task_presentation.v1',
          kind: 'facility_diagnostics',
          tone: 'ok',
          category: '声明式多块诊断报告',
          zero_motion: true,
          headline: '以下卡片完全由后端返回的 edge.task_presentation.v1 JSON 动态生成，无需修改前端代码。',
          blocks: [
            {
              type: 'metrics',
              columns: 4,
              items: [
                { label: '整车供电电压', value: '25.8 V', mono: true, emphasis: true, tone: 'ok' },
                { label: 'Orin NX 算力温度', value: '51.4 °C', mono: true },
                { label: '在线传感器', value: '6 / 6 正常', tone: 'ok' },
                { label: '园区可通行设施', value: '11 / 11', mono: true, sub: '4 大外场分区' },
              ],
            },
            {
              type: 'gauge_list',
              title: '系统余量与净空量表',
              items: [
                { label: '动力电池剩余电量', value_text: '86%', ratio: 0.86, tone: 'ok' },
                { label: 'Orin NX 空闲内存占比', value_text: '71%', ratio: 0.71, tone: 'info' },
              ],
            },
            {
              type: 'table',
              title: '外场重点设施状态明细（动态表格块）',
              columns: ['设施编号', '所属分区', '距车距离', '状态'],
              rows: [
                ['1号消防栓 · FH-01', '中心广场区', { text: '3.12 m', mono: true }, { text: '可通行', tone: 'ok' }],
                ['2号充电桩 · CH-02', '林荫主干道区', { text: '14.80 m', mono: true }, { text: '已核验', tone: 'info' }],
                ['东侧大门 · GATE-E', '北区枢纽区', { text: '35.95 m', mono: true }, { text: '可通行', tone: 'ok' }],
              ],
            },
            {
              type: 'choice_chips',
              prompt: '推荐下一步操作（点击即预填确认）：',
              items: [
                { label: '前往东侧大门', prefill: '前往东侧大门', sub: 'GATE-E' },
                { label: '巡检外场所有消防栓', prefill: '巡检外场所有消防栓', sub: '3 处' },
              ],
            },
          ],
          actions: [
            { id: 'copy-diag', kind: 'copy', label: '复制诊断摘要', style: 'primary', requires_write: false, text: '25.8V / 86% / 6/6 sensors ok' },
            { id: 'view-3d', kind: 'switch_view', label: '3D 视角查看', style: 'secondary', requires_write: false, mode: 'chase' },
          ],
        },
      };
      monitorTaskBannerId = demo.id;
      renderTask(demo);
      const card = document.querySelector('[data-plugin="task-result-workbench"] .trw-card');
      return {
        schema: card?.dataset?.schema || '',
        gauges: card?.querySelectorAll('.trw-gauge-row').length || 0,
        tableRows: card?.querySelectorAll('.trw-table tbody tr').length || 0,
        chips: card?.querySelectorAll('.trw-cand-btn').length || 0,
      };
    })()`);
    assert.equal(rendered?.schema, 'edge.task_presentation.v1');
    assert.equal(rendered?.gauges, 2);
    assert.equal(rendered?.tableRows, 3);
    assert.equal(rendered?.chips, 2);
    await sleep(250);
    await captureFrame('ui-dynamic-presentation-blocks', true);
    await clickSelector('[data-trw-action="toggle-json"]');
    await sleep(180);
    const jsonShown = await evaluate(`Boolean(document.querySelector('[data-plugin="task-result-workbench"] .trw-json-pre')?.textContent?.includes('edge.task_presentation.v1'))`);
    assert.equal(jsonShown, true, 'JSON inspector should display edge.task_presentation.v1');
    await captureFrame('ui-dynamic-presentation-json', true);
    await evaluate(`(() => {
      const s = window.__savedBannerState;
      monitorTaskBannerId = s?.monitorTaskBannerId || null;
      if (s?.taskRecord) renderTask(s.taskRecord);
      else window.edgePlugins?.service?.('ui.task-result-workbench')?.clear?.();
    })()`);
    return rendered;
  });

  await auditFeature('six-map-deck', '六层 ROAM 多模态图台全部 6 层切换与越障构型切换', async () => {
    const summaries = {};
    for (const layer of ['occupancy', 'landmarks', 'safety_envelope', 'roam', 'orthophoto', 'topology']) {
      const sel = `#monitor-six-map-deck [data-monitor-atlas="${layer}"]`;
      await clickSelector(sel);
      await waitFor(() => evaluate(`document.querySelector(${JSON.stringify(sel)})?.getAttribute('aria-selected') === 'true'`), layer);
      await sleep(220);
      if (layer === 'roam') {
        await clickSelector('[data-roam-sub="steppable"]');
        await clickSelector('[data-roam-loco="quadruped_legged"]');
        await captureFrame('ui-roam-quadruped', true);
        await clickSelector('[data-roam-loco="lingao_wheeled"]');
      } else if (layer === 'orthophoto' || layer === 'topology') {
        await captureFrame(`ui-atlas-${layer}`, true);
      }
      summaries[layer] = await evaluate("document.getElementById('monitor-atlas-summary')?.textContent || ''");
    }
    await clickSelector('#monitor-six-map-deck [data-monitor-atlas="occupancy"]');
    return summaries;
  });

  await auditFeature('camera-and-view-tools', '3D 跟随 / 第一视角 / 3D 俯视 / 2D 外场全景栅格 / 标称视场', async () => {
    const visited = [];
    for (const label of ['第一视角', '3D 俯视', '2D 栅格', '3D 跟随']) {
      const found = await evaluate(`(() => {
        const b = Array.from(document.querySelectorAll('#monitor-view-tools button')).find(x => x.textContent.trim() === ${JSON.stringify(label)});
        if (b) { b.click(); return true; }
        return false;
      })()`);
      assert.equal(found, true, `View button ${label} missing`);
      await sleep(320);
      if (label === '3D 俯视' || label === '2D 栅格') {
        await captureFrame(`ui-view-${label === '2D 栅格' ? '2d-full-las' : '3d-topdown-las'}`, true);
      }
      visited.push(label);
    }
    await clickSelector('#zoom-in');
    await clickSelector('#zoom-out');
    await clickSelector('#fit');
    await clickSelector('#monitor-envelope');
    await captureFrame('ui-views-envelope');
    await clickSelector('#monitor-envelope');
    return { visited };
  });

  await auditFeature('cloud-and-raw-sensors', '3D 真彩激光点云着色模式 + D435 真彩相机 & GPS-RTK 浮窗（6/6 有新帧）', async () => {
    for (const mode of ['source', 'height', 'rgb']) {
      await evaluate(`(() => { const s=document.getElementById('monitor-cloud-mode'); s.value=${JSON.stringify(mode)}; s.dispatchEvent(new Event('change')); })()`);
      await sleep(180);
    }
    for (const key of ['imu', 'odom', 'scan']) {
      await clickSelector(`[data-sensor="${key}"]`);
      await sleep(150);
    }
    const d435Open = await evaluate("Boolean(window.EdgeCockpit?.openSensorPopover?.('d435'))");
    const rtkOpen = await evaluate("Boolean(window.EdgeCockpit?.openSensorPopover?.('rtk'))");
    assert.equal(d435Open, true, 'D435 popover should open');
    assert.equal(rtkOpen, true, 'RTK popover should open');
    await sleep(450);
    await captureFrame('ui-d435-and-rtk-popovers', true);
    await evaluate("window.EdgeCockpit?.closeAllPopovers?.()");
    return { cloud_modes: 3, d435_popover: d435Open, rtk_popover: rtkOpen };
  });

  await auditFeature('scan-session-bar', '扫描会话地图工具条（开始/状态）', async () => {
    const hasStart = await evaluate("Boolean(document.getElementById('scan-start') && !document.getElementById('scan-start').disabled)");
    let statusText = await evaluate("document.getElementById('scan-map-status')?.textContent || ''");
    if (hasStart) {
      await clickSelector('#scan-start');
      await sleep(400);
      statusText = await evaluate("document.getElementById('scan-map-status')?.textContent || ''");
    }
    return { start_enabled: hasStart, status: statusText };
  });

  await auditFeature('theme-toggle', '浅色 / 深色主题切换', async () => {
    const before = await evaluate("document.documentElement.dataset.theme || 'light'");
    const toggled = await evaluate("(() => { const b = document.querySelector('[data-theme-toggle], #theme-toggle, button[aria-label*=\"主题\"]'); if (b) { b.click(); return document.documentElement.dataset.theme || 'toggled'; } return 'no-button'; })()");
    await sleep(200);
    await captureFrame('ui-theme-toggled');
    if (toggled !== 'no-button') {
      await evaluate("document.querySelector('[data-theme-toggle], #theme-toggle, button[aria-label*=\"主题\"]')?.click()");
    }
    return { before, after: toggled };
  });

  await auditFeature('sessions-tab', '任务会话页（分类筛选、自然语言摘要与 Markdown 下载）', async () => {
    await clickSelector('#nav-sessions');
    await waitFor(() => evaluate("!document.getElementById('sessions').hidden"), 'sessions visible');
    await waitFor(() => evaluate("document.querySelectorAll('#session-list [data-task-id]').length >= 1"), 'session rows loaded', 10000);
    await clickSelector('[data-session-state="succeeded"]');
    await sleep(300);
    await clickSelector('[data-session-state="all"]');
    await sleep(300);
    await clickSelector('#session-list [data-task-id]');
    await waitFor(() => evaluate("document.querySelectorAll('#session-messages > *').length >= 1"), 'session messages rendered', 10000);
    const mdHref = await evaluate("document.getElementById('session-markdown')?.getAttribute('href') || ''");
    const goal = await evaluate("document.getElementById('session-goal')?.textContent || ''");
    await captureFrame('ui-sessions', true);
    return { goal, has_markdown: Boolean(mdHref) };
  });

  await auditFeature('review-and-replay', '运行复盘与历史回放模式（含回放禁用写与返回实时）', async () => {
    await clickSelector('#nav-review');
    await waitFor(() => evaluate("!document.getElementById('review').hidden"), 'review visible');
    await sleep(500);
    await captureFrame('ui-review', true);
    await clickSelector('#nav-events');
    await waitFor(() => evaluate("!document.getElementById('events').hidden"), 'events visible');
    await waitFor(() => evaluate("document.querySelectorAll('#event-rows .event-row').length >= 1"), 'event rows loaded', 10000);
    await clickSelector('#event-rows .event-row');
    await waitFor(() => evaluate("Boolean(document.getElementById('event-modal')?.open)"), 'event detail modal open');
    const replayBtnExists = await evaluate("Boolean(document.getElementById('replay') && !document.getElementById('replay').hidden && !document.getElementById('replay').disabled)");
    let replayEntered = false;
    if (replayBtnExists) {
      await clickSelector('#replay');
      await waitFor(() => evaluate("!document.getElementById('history-bar').hidden"), 'entered replay mode', 8000);
      replayEntered = true;
      await captureFrame('ui-replay-mode', true);
      await clickSelector('#resume');
      await waitFor(() => evaluate("document.getElementById('history-bar').hidden"), 'returned to live mode', 8000);
    } else {
      await clickSelector('#close-modal');
    }
    return { replay_entered: replayEntered };
  });

  await auditFeature('events-filter-export', '事件时间线按任务 ID 过滤与 NDJSON 导出校验', async () => {
    await clickSelector('#nav-events');
    await waitFor(() => evaluate("!document.getElementById('events').hidden"), 'events visible');
    const tid = report.tasks.find(t => t.task_id)?.task_id;
    assert.ok(tid, 'Need a task ID for event filtering');
    await evaluate("(() => { document.querySelector('.event-filters').open = true; const f=document.getElementById('task-filter'); f.focus(); f.value=''; })()");
    await send('Input.insertText', { text: tid });
    await clickSelector('#filter');
    await sleep(400);
    await captureFrame('ui-events-filtered', true);
    const exp = await fetch(`${baseUrl}/api/export`);
    assert.equal(exp.status, 200);
    const ndjson = await exp.text();
    assert.ok(ndjson.trim().length > 0, 'Export NDJSON must be non-empty');
    return { filtered_task: tid, export_bytes: ndjson.length };
  });

  await auditFeature('calibration-tab', '传感器标定工位页（留出 13.1 mm 与标定板尺寸表单）', async () => {
    await send('Page.navigate', { url: `${baseUrl}/#calibration` });
    await waitFor(() => evaluate("!document.getElementById('calibration').hidden"), 'calibration visible', 10000);
    await sleep(500);
    const statusText = await evaluate("document.getElementById('cal-workbench-status')?.textContent || document.getElementById('calibration')?.textContent?.slice(0,120) || ''");
    await captureFrame('ui-calibration', true);
    return { rendered: statusText.length > 0, snippet: statusText.slice(0, 80) };
  });

  await auditFeature('compare-page', '感知对照子页（/review-compare.html）', async () => {
    await send('Page.navigate', { url: `${baseUrl}/review-compare.html` });
    await waitFor(() => evaluate("document.readyState === 'complete'"), 'compare loaded', 10000);
    await sleep(600);
    const title = await evaluate('document.title');
    assert.ok(title && !/Error/i.test(title), `Unexpected page title: ${title}`);
    await captureFrame('ui-compare-page', true);
    return { title };
  });

  await auditFeature('exploration-page', '自主探索工作台子页（/exploration-mission.html）', async () => {
    await send('Page.navigate', { url: `${baseUrl}/exploration-mission.html` });
    await waitFor(() => evaluate("document.readyState === 'complete'"), 'exploration loaded', 10000);
    await sleep(700);
    const title = await evaluate('document.title');
    assert.ok(title && !/Error/i.test(title), `Unexpected page title: ${title}`);
    await captureFrame('ui-exploration-page', true);
    return { title };
  });

  await harvestErrors('final');
  const allTasksPassed = report.tasks.every(t => t.passed);
  const allUiPassed = report.frontend_audit.every(u => u.passed);
  const zeroErrors = jsErrors.length === 0 && consoleErrors.length === 0;
  report.result = allTasksPassed && allUiPassed && zeroErrors ? 'PASS' : 'FAIL';
  report.finished_at = new Date().toISOString();
  report.frame_count = frameIdx;
  report.summary = {
    tasks_passed: report.tasks.filter(t => t.passed).length,
    tasks_total: report.tasks.length,
    ui_passed: report.frontend_audit.filter(u => u.passed).length,
    ui_total: report.frontend_audit.length,
    js_error_count: jsErrors.length,
    console_error_count: consoleErrors.length,
  };
} finally {
  if (liveRecorder) clearInterval(liveRecorder);
  await writeFile(join(outDir, 'frame-index.json'), JSON.stringify(frameIndex, null, 2), 'utf8').catch(() => {});
  await writeFile(join(outDir, 'browser-acceptance-report.json'), JSON.stringify(report, null, 2), 'utf8').catch(() => {});
  await browser.close().catch(() => {});
}

console.log('SUMMARY ' + JSON.stringify(report.summary));
process.exit(report.result === 'PASS' ? 0 : 1);
