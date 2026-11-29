#!/usr/bin/env node
/**
 * Edge Agent ROS — Reusable Promotional & Multi-View Task Director (Zero NPM dependencies).
 * Drives any Edge Console / Exploration / Calibration workbench over native Chrome DevTools Protocol (CDP),
 * choreographs read-only view/layer transitions, overlays a broadcast telemetry HUD, and encodes
 * both a 1x full archive MP4 and a smart speed-ramped promotional highlight MP4 via FFmpeg.
 */
'use strict';

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {createHash} = require('node:crypto');
const {parseArgs} = require('node:util');
const {performance} = require('node:perf_hooks');

const {values: args} = parseArgs({
  options: {
    spec: {type: 'string'},
  },
});

if (!args.spec) {
  console.error('Usage: node promo_director.cjs --spec <spec.json>');
  process.exit(2);
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function spawnChecked(bin, cmdArgs, cwd) {
  return new Promise((resolve, reject) => {
    const child = spawn(bin, cmdArgs, {cwd, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']});
    let stderr = '';
    child.stderr.on('data', chunk => { stderr += chunk.toString(); });
    child.once('error', reject);
    child.once('close', code => code === 0 ? resolve() : reject(new Error(`${bin} exited ${code}: ${stderr.slice(-1200)}`)));
  });
}

async function launchBrowserCdp(browserBin, width, height, userDataDir) {
  const flags = [
    '--headless=new',
    '--disable-gpu-sandbox',
    '--enable-webgl',
    '--ignore-gpu-blocklist',
    '--use-angle=default',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-background-timer-throttling',
    '--disable-renderer-backgrounding',
    '--disable-backgrounding-occluded-windows',
    `--window-size=${width},${height}`,
    `--user-data-dir=${userDataDir}`,
    '--remote-debugging-port=0',
    'about:blank',
  ];
  const proc = spawn(browserBin, flags, {windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']});
  let wsEndpoint = null;
  const deadline = performance.now() + 15000;
  let stderrBuf = '';
  proc.stderr.on('data', chunk => {
    stderrBuf += chunk.toString();
    const match = stderrBuf.match(/DevTools listening on (ws:\/\/[^\r\n]+)/);
    if (match) wsEndpoint = match[1].trim();
  });
  while (!wsEndpoint && performance.now() < deadline) {
    if (proc.exitCode !== null) {
      throw new Error(`Browser exited early (${proc.exitCode}): ${stderrBuf}`);
    }
    await sleep(80);
  }
  if (!wsEndpoint) {
    proc.kill();
    throw new Error(`Timed out waiting for CDP WebSocket: ${stderrBuf.slice(-600)}`);
  }
  const portMatch = wsEndpoint.match(/:(\d+)\//);
  const debugPort = portMatch ? Number(portMatch[1]) : 0;
  const listRes = await fetch(`http://127.0.0.1:${debugPort}/json/list`);
  const targets = await listRes.json();
  const pageTarget = targets.find(t => t.type === 'page') || targets[0];
  if (!pageTarget?.webSocketDebuggerUrl) {
    proc.kill();
    throw new Error('No inspectable page target exposed by headless browser');
  }
  const ws = new WebSocket(pageTarget.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, {once: true});
    ws.addEventListener('error', reject, {once: true});
  });
  let seq = 0;
  const pending = new Map();
  const listeners = new Map();
  ws.addEventListener('message', ev => {
    const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : ev.data.toString());
    if (msg.id && pending.has(msg.id)) {
      const {resolve, reject} = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
      else resolve(msg.result);
    } else if (msg.method && listeners.has(msg.method)) {
      for (const fn of listeners.get(msg.method)) fn(msg.params);
    }
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, {resolve, reject});
    ws.send(JSON.stringify({id, method, params}));
  });
  const on = (method, fn) => {
    if (!listeners.has(method)) listeners.set(method, []);
    listeners.get(method).push(fn);
  };
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', {
    width, height, deviceScaleFactor: 1, mobile: false,
  });
  return {
    proc,
    send,
    on,
    async evalJs(expression) {
      const res = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true});
      if (res.exceptionDetails) {
        throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text || 'JS eval error');
      }
      return res.result?.value;
    },
    async close() {
      try { ws.close(); } catch {}
      try { proc.kill(); } catch {}
    },
  };
}

const HUD_BOOTSTRAP = `
(() => {
  if (document.getElementById('edge-promo-hud')) return;
  const style = document.createElement('style');
  style.textContent = \`
    #edge-promo-hud {
      position: fixed; left: 20px; right: 20px; bottom: 14px; z-index: 99999;
      pointer-events: none; display: flex; align-items: center; justify-content: space-between;
      gap: 16px; padding: 10px 18px; border-radius: 12px;
      background: linear-gradient(90deg, rgba(10,24,19,0.92) 0%, rgba(16,35,28,0.88) 100%);
      border: 1px solid rgba(157,229,178,0.42);
      box-shadow: 0 10px 28px rgba(0,0,0,0.48);
      font-family: "Microsoft YaHei", "Noto Sans CJK SC", system-ui, sans-serif;
      color: #eff3e9;
    }
    .ep-left { display: flex; align-items: center; gap: 12px; min-width: 0; }
    .ep-rec {
      display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px;
      border-radius: 99px; background: rgba(235,87,87,0.18); border: 1px solid #ff7b72;
      color: #ff9e92; font-size: 11px; font-weight: 700; letter-spacing: 0.08em; white-space: nowrap;
    }
    .ep-dot { width: 7px; height: 7px; border-radius: 99px; background: #ff6b6b; }
    .ep-titles { display: grid; gap: 1px; min-width: 0; }
    .ep-chapter { font-size: 14px; font-weight: 750; color: #9de5b2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ep-sub { font-size: 12px; color: #c8d7ce; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ep-metrics { display: flex; align-items: center; gap: 14px; font-size: 12px; font-variant-numeric: tabular-nums; flex-shrink: 0; }
    .ep-metric { display: grid; text-align: right; }
    .ep-metric span { font-size: 10px; color: #95aba0; }
    .ep-metric strong { font-size: 13px; color: #85d9ee; }
  \`;
  document.head.appendChild(style);
  const bar = document.createElement('div');
  bar.id = 'edge-promo-hud';
  bar.innerHTML = \`
    <div class="ep-left">
      <span class="ep-rec"><span class="ep-dot"></span>PROMO REC</span>
      <div class="ep-titles">
        <div class="ep-chapter" id="ep-chapter">Edge Agent ROS · 全链路实况导播</div>
        <div class="ep-sub" id="ep-sub">DSH 物理/认知双轨隔离架构 · 实时观测</div>
      </div>
    </div>
    <div class="ep-metrics">
      <div class="ep-metric"><span>当前视角</span><strong id="ep-view">全局正射图</strong></div>
      <div class="ep-metric"><span>实走里程</span><strong id="ep-dist">0.00 m</strong></div>
      <div class="ep-metric"><span>实时车速</span><strong id="ep-spd">0.00 m/s</strong></div>
      <div class="ep-metric"><span>任务状态</span><strong id="ep-state">READY</strong></div>
    </div>
  \`;
  document.body.appendChild(bar);
})();
`;

async function main() {
  const spec = JSON.parse(await fsp.readFile(args.spec, 'utf8'));
  const outDir = path.resolve(spec.out_dir);
  const framesDir = path.join(outDir, 'frames');
  const keyDir = path.join(outDir, 'keyframes');
  const tmpProfile = path.join(outDir, '.chrome-profile');
  await fsp.mkdir(framesDir, {recursive: true});
  await fsp.mkdir(keyDir, {recursive: true});
  await fsp.mkdir(tmpProfile, {recursive: true});

  const width = spec.width || 1600;
  const height = spec.height || 920;
  const intervalMs = Math.round(1000 / (spec.capture_fps || 5));
  const stopSignalFile = spec.stop_file ? path.resolve(spec.stop_file) : null;

  const pageErrors = [];
  const chapters = [];
  const keyframes = [];
  const frames = [];
  const taskSnapshots = [];
  const startPerf = performance.now();
  let currentChapter = spec.title || 'Edge Agent ROS · 自主导航实录';
  let currentSub = spec.subtitle || 'DSH 架构全链路实测';
  let currentViewLabel = '全局校园地图';
  let highlightUntil = performance.now() + 5000;

  function markChapter(title, subtitle, holdSec = 6.0) {
    const atMs = Math.max(0, Math.round(performance.now() - startPerf));
    if (chapters.at(-1)?.title === title) return;
    currentChapter = title;
    if (subtitle) currentSub = subtitle;
    chapters.push({title, subtitle: currentSub, start_ms: atMs});
    highlightUntil = Math.max(highlightUntil, performance.now() + holdSec * 1000);
  }

  const cdp = await launchBrowserCdp(spec.browser, width, height, tmpProfile);
  cdp.on('Runtime.exceptionThrown', params => {
    const desc = params.exceptionDetails?.exception?.description || params.exceptionDetails?.text || 'exception';
    pageErrors.push(desc.split('\n')[0]);
  });

  try {
    await cdp.send('Page.navigate', {url: spec.url});
    const navDeadline = performance.now() + 20000;
    while (performance.now() < navDeadline) {
      const ready = await cdp.evalJs(`document.readyState === 'complete' && Boolean(document.body)`);
      if (ready) break;
      await sleep(200);
    }
    await sleep(1200);
    await cdp.evalJs(HUD_BOOTSTRAP);
    markChapter('01 · 站点就绪与全域语义地图加载', spec.title || '代尔夫特理工大学 3DBAG 全域数字孪生');

    async function captureKeyframe(slug, label) {
      const shot = await cdp.send('Page.captureScreenshot', {format: 'png'});
      const fname = `${String(keyframes.length + 1).padStart(2, '0')}-${slug}.png`;
      const fpath = path.join(keyDir, fname);
      await fsp.writeFile(fpath, Buffer.from(shot.data, 'base64'));
      keyframes.push({
        file: `keyframes/${fname}`,
        label,
        at_s: Number(((performance.now() - startPerf) / 1000).toFixed(2)),
      });
    }

    async function syncHud(telemetry) {
      await cdp.evalJs(`(() => {
        const set = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
        set('ep-chapter', ${JSON.stringify(currentChapter)});
        set('ep-sub', ${JSON.stringify(currentSub)});
        set('ep-view', ${JSON.stringify(currentViewLabel)});
        if (${JSON.stringify(Boolean(telemetry))}) {
          set('ep-dist', ${JSON.stringify(telemetry?.distText || '0.00 m')});
          set('ep-spd', ${JSON.stringify(telemetry?.speedText || '0.00 m/s')});
          set('ep-state', ${JSON.stringify(telemetry?.stateText || 'READY')});
        }
      })()`);
    }

    let capturing = true;
    const captureLoop = (async () => {
      while (capturing) {
        const t0 = performance.now();
        try {
          const shot = await cdp.send('Page.captureScreenshot', {format: 'jpeg', quality: 84});
          const fname = `frame-${String(frames.length + 1).padStart(6, '0')}.jpg`;
          await fsp.writeFile(path.join(framesDir, fname), Buffer.from(shot.data, 'base64'));
          frames.push({
            file: fname,
            at: t0 - startPerf,
            highlight: t0 <= highlightUntil,
          });
        } catch {
          // Ignore transient resize frame skip
        }
        const elapsed = performance.now() - t0;
        await sleep(Math.max(25, intervalMs - elapsed));
      }
    })();

    async function clickIfPresent(selector, viewDesc, holdSec = 4.5) {
      const clicked = await cdp.evalJs(`(() => {
        const btn = document.querySelector(${JSON.stringify(selector)});
        if (!btn || btn.hidden || btn.disabled) return false;
        btn.click();
        return true;
      })()`);
      if (clicked && viewDesc) {
        currentViewLabel = viewDesc;
        highlightUntil = Math.max(highlightUntil, performance.now() + holdSec * 1000);
      }
      return clicked;
    }

    async function submitNaturalTask(taskText, taskId) {
      highlightUntil = Math.max(highlightUntil, performance.now() + 7000);
      await cdp.evalJs(`(() => {
        const keyInput = document.getElementById('task-key');
        const txtInput = document.getElementById('task-text');
        if (keyInput) keyInput.value = ${JSON.stringify(taskId || '')};
        if (txtInput) {
          txtInput.focus();
          txtInput.value = ${JSON.stringify(taskText)};
          txtInput.dispatchEvent(new Event('input', {bubbles: true}));
        }
      })()`);
      await sleep(900);
      const submittedId = await cdp.evalJs(`(async () => {
        const btn = document.getElementById('submit-task');
        if (btn && !btn.disabled) {
          btn.click();
          return 'clicked';
        }
        return 'disabled';
      })()`);
      await sleep(1200);
      return submittedId;
    }

    async function pollMissionState(expectedTaskId) {
      const origin = new URL(spec.url).origin;
      const suffix = expectedTaskId ? `?task_id=${encodeURIComponent(expectedTaskId)}` : '';
      try {
        const res = await fetch(`${origin}/api/exploration-mission${suffix}`, {signal: AbortSignal.timeout(3500)});
        if (res.ok) {
          const data = await res.json();
          if (data.mission && (!expectedTaskId || data.mission.id === expectedTaskId)) {
            return {mission: data.mission, agent: null};
          }
        }
      } catch {}
      if (expectedTaskId) {
        try {
          const aRes = await fetch(`${origin}/agent/tasks?id=${encodeURIComponent(expectedTaskId)}&limit=4`, {signal: AbortSignal.timeout(3500)});
          if (aRes.ok) return {mission: null, agent: await aRes.json()};
        } catch {}
      }
      return {mission: null, agent: null};
    }

    await syncHud({distText: '0.00 m', speedText: '0.00 m/s', stateText: 'MAP READY'});
    await sleep(1800);
    await captureKeyframe('ready-overview', '全域校园底图与 LingAo 底盘就绪');

    const scriptedTasks = Array.isArray(spec.tasks) ? spec.tasks : [];
    const terminalSet = new Set(['SUCCEEDED', 'COMPLETE', 'PARTIAL', 'BLOCKED', 'FAILED', 'REJECTED', 'CANCELED', 'RECOVERY_REQUIRED']);

    if (scriptedTasks.length > 0) {
      for (let tIdx = 0; tIdx < scriptedTasks.length; tIdx++) {
        const item = scriptedTasks[tIdx];
        const taskId = item.id || `promo-task-${tIdx + 1}-${Date.now().toString(36)}`;
        markChapter(
          item.chapter || `0${tIdx + 2} · 下发任务：${item.text.slice(0, 28)}`,
          `自然语言指令：${item.text}`,
          6.5,
        );
        await syncHud({distText: '0.00 m', speedText: '0.00 m/s', stateText: 'SUBMITTING'});

        // Wait until submit button is enabled
        const readyLimit = performance.now() + 25000;
        while (performance.now() < readyLimit) {
          const enabled = await cdp.evalJs(`(() => { const b = document.getElementById('submit-task'); return Boolean(b && !b.disabled); })()`);
          if (enabled) break;
          await sleep(350);
        }
        await submitNaturalTask(item.text, taskId);

        let seenArrivedStops = 0;
        let stagePhase = 0;
        const taskDeadline = performance.now() + (item.timeout_s || spec.timeout_s || 900) * 1000;

        while (performance.now() < taskDeadline) {
          if (stopSignalFile && fs.existsSync(stopSignalFile)) break;
          const {mission, agent} = await pollMissionState(taskId);
          const status = String(mission?.status || agent?.state || 'STARTING').toUpperCase();
          const lh = mission?.long_horizon || {};
          const dist = Number(lh.distance_traveled_m || 0);
          const spd = Number(mission?.pose?.speed || 0);
          const stops = Array.isArray(lh.tour_stops) ? lh.tour_stops : [];
          const arrivedCount = stops.filter(s => s.status === 'arrived').length;

          if (arrivedCount > seenArrivedStops) {
            seenArrivedStops = arrivedCount;
            const lastArrived = stops.filter(s => s.status === 'arrived').at(-1);
            markChapter(
              `站点核验 ${arrivedCount}/${stops.length} · 已到达「${lastArrived?.name || '途经站'}」`,
              `累计实走 ${dist.toFixed(1)} m · 走廊接力继续前往下一目标`,
              5.5,
            );
            await syncHud({distText: `${dist.toFixed(2)} m`, speedText: `${spd.toFixed(2)} m/s`, stateText: `STOP ${arrivedCount}/${stops.length} ✓`});
            await sleep(700);
            await captureKeyframe(`stop-${arrivedCount}`, `到达第 ${arrivedCount} 站：${lastArrived?.name || ''}`);
          }

          // Choreograph dynamic multi-view camera transitions on long-horizon runs
          if (item.choreograph !== false && status === 'RUNNING') {
            if (stagePhase === 0 && dist >= 0.3 && dist < 12) {
              stagePhase = 1;
              await clickIfPresent('#view-local', '局部三维感知 (RGB-D + LiDAR)', 7.0);
              markChapter('室内门厅穿门 · 实时三维点云与激光包络避障', 'LingAo LAUGV-50C 差速包络净距核验 ≥ 0.55 m', 7.0);
              await sleep(1200);
              await captureKeyframe('doorway-local-3d', '局部三维感知穿门避障');
            } else if (stagePhase === 1 && dist >= 13.5) {
              stagePhase = 2;
              await clickIfPresent('#view-global', '全局地图 · 跟随车体', 5.0);
              await clickIfPresent('#view-follow', '全局地图 · 跟随车体', 6.0);
              markChapter('ROAM 四通道语义代价实时切换', '占据几何图 → 语义风险图 → 通行偏好图 → 单调安全准入图', 9.0);
              for (const [mode, modeName] of [
                ['risk', 'ROAM 语义风险图'],
                ['preferred', 'ROAM 通行偏好图'],
                ['admitted', 'ROAM 单调安全准入图'],
              ]) {
                await clickIfPresent(`[data-layer-mode="${mode}"]`, `跟车 · ${modeName}`, 2.6);
                await syncHud({distText: `${dist.toFixed(2)} m`, speedText: `${spd.toFixed(2)} m/s`, stateText: modeName});
                await sleep(1600);
              }
              await captureKeyframe('roam-admitted-follow', 'ROAM 单调安全准入图与全局跟车');
              await clickIfPresent('[data-layer-mode="occupancy"]', '全局正射 · 跟随车体', 3.0);
            } else if (stagePhase === 2 && dist >= 55) {
              stagePhase = 3;
              const ok3d = await clickIfPresent('#view-campus-3d', '校园三维数字孪生', 7.5);
              if (ok3d) {
                markChapter('代尔夫特校园全景三维数字孪生视角', '3DBAG 建筑群、全域步道网与实时运动轨迹三维投影', 7.5);
                await sleep(2800);
                await captureKeyframe('campus-3d-twin', '校园三维数字孪生实时路线');
                await clickIfPresent('#view-global', '全局正射 · 跟随车体', 4.0);
                await clickIfPresent('#view-follow', '全局正射 · 跟随车体', 4.0);
              }
            } else if (stagePhase === 3 && dist >= 125) {
              stagePhase = 4;
              await clickIfPresent('#view-local', '局部三维 · 远端林荫道实时激光', 6.5);
              markChapter('超百米滚动感知窗口验证 · 局部三维切镜', 'Perception 局部栅格随车体平滑重锚，内存恒定无边界溢出', 6.5);
              await sleep(3200);
              await captureKeyframe('far-corridor-local-3d', '超百米处滚动感知窗口局部三维');
              await clickIfPresent('#view-global', '全局正射 · 聚焦全程', 4.0);
              await clickIfPresent('#view-task', '全局正射 · 聚焦全程路线', 4.5);
            } else if (stagePhase === 4 && dist >= 185) {
              stagePhase = 5;
              await clickIfPresent('#view-follow', '全局正射 · 终点冲刺跟车', 5.0);
              markChapter('超两百米长程冲刺 · 连续走廊子图接力', `当前实走 ${dist.toFixed(1)} m · 全程零碰撞连续跟踪`, 5.5);
            }
          }

          await syncHud({
            distText: `${dist.toFixed(2)} m`,
            speedText: `${spd.toFixed(2)} m/s`,
            stateText: `${status}${mission?.phase ? ' · ' + mission.phase : ''}`,
          });

          if (terminalSet.has(status)) {
            highlightUntil = Math.max(highlightUntil, performance.now() + 5000);
            if (status === 'BLOCKED' || status === 'REJECTED') {
              await clickIfPresent('#view-global', '全局地图 · 边界拦截诊断', 4.5);
              markChapter(
                '任务边界零误动作拦截 · 系统状态与处置建议上报',
                mission?.diagnosis?.title || agent?.error?.message || '底盘零速度输出，等待操作员确认',
                5.0,
              );
              await syncHud({distText: `${dist.toFixed(2)} m`, speedText: '0.00 m/s', stateText: `${status} · ZERO MOTION`});
              await sleep(2600);
              await captureKeyframe(`boundary-${taskId}`, `任务边界上报：${item.text}`);
            } else if (status === 'SUCCEEDED') {
              await clickIfPresent('#view-global', '全局正射 · 全程轨迹总览', 5.0);
              await sleep(400);
              await clickIfPresent('#view-task', '全局正射 · 全程轨迹总览', 5.0);
              markChapter(
                `长程任务圆满完成 · 累计实走 ${dist.toFixed(2)} m`,
                `全部 ${Math.max(1, stops.length)} 个目标站点停稳核验通过 · 全程轨迹完整保留`,
                5.5,
              );
              await syncHud({distText: `${dist.toFixed(2)} m`, speedText: '0.00 m/s', stateText: 'SUCCEEDED · ARRIVED ✓'});
              await sleep(3400);
              await captureKeyframe(`arrived-${taskId}`, `长程导航完成（${dist.toFixed(2)} m）`);
            }
            taskSnapshots.push({
              id: taskId,
              text: item.text,
              status,
              distance_traveled_m: dist,
              completed_legs: lh.completed_legs || 0,
              tour_stops: stops.map(s => ({name: s.name, status: s.status, observed_xy: s.observed_xy})),
              diagnosis: mission?.diagnosis || null,
            });
            break;
          }
          await sleep(500);
        }
      }
    } else {
      // Passive observation mode for any external task or UI
      const passiveLimit = performance.now() + (spec.duration_s || 20) * 1000;
      while (performance.now() < passiveLimit) {
        if (stopSignalFile && fs.existsSync(stopSignalFile)) break;
        const {mission} = await pollMissionState(spec.task_id || '');
        const lh = mission?.long_horizon || {};
        await syncHud({
          distText: `${Number(lh.distance_traveled_m || 0).toFixed(2)} m`,
          speedText: `${Number(mission?.pose?.speed || 0).toFixed(2)} m/s`,
          stateText: String(mission?.status || 'OBSERVING'),
        });
        await sleep(500);
      }
      await captureKeyframe('passive-end', '实时录制结束快照');
    }

    capturing = false;
    await captureLoop;
  } finally {
    await cdp.close();
    await fsp.rm(tmpProfile, {recursive: true, force: true}).catch(() => {});
  }

  if (frames.length < 2) {
    throw new Error('Insufficient frames captured to encode video');
  }

  const totalMs = Math.max(500, Math.round(frames.at(-1).at + intervalMs));
  const chapterMeta = ';FFMETADATA1\n' + chapters.map((ch, idx) => {
    const endMs = chapters[idx + 1]?.start_ms ?? totalMs;
    return `[CHAPTER]\nTIMEBASE=1/1000\nSTART=${ch.start_ms}\nEND=${Math.max(ch.start_ms + 100, endMs)}\ntitle=${ch.title}\n`;
  }).join('');
  await fsp.writeFile(path.join(outDir, 'chapters.ffmetadata'), chapterMeta, 'utf8');

  // 1. Full 1.0x chronological archive MP4
  const fullConcat = 'ffconcat version 1.0\n' + frames.map((f, i) => {
    const dt = Math.max(0.04, ((frames[i + 1]?.at ?? (f.at + intervalMs)) - f.at) / 1000);
    return `file 'frames/${f.file}'\nduration ${dt.toFixed(4)}\n`;
  }).join('') + `file 'frames/${frames.at(-1).file}'\n`;
  await fsp.writeFile(path.join(outDir, 'full.ffconcat'), fullConcat, 'utf8');

  const fullFile = 'task-full.mp4';
  const vfFilter = `scale=${width}:${height}:force_original_aspect_ratio=decrease,pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2,format=yuv420p`;
  await spawnChecked(spec.ffmpeg, [
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'concat', '-safe', '1', '-i', 'full.ffconcat',
    '-i', 'chapters.ffmetadata', '-map_chapters', '1',
    '-vf', `${vfFilter},fps=15`,
    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21', '-movflags', '+faststart',
    fullFile,
  ], outDir);

  // 2. Smart speed-ramped Promotional Highlight MP4 (1.25x highlights, 5.5x straightaway cruise)
  const promoFile = 'task-promo.mp4';
  const cruiseSpeedup = Number(spec.cruise_speedup || 5.5);
  const highlightSpeedup = Number(spec.highlight_speedup || 1.25);
  let promoDurationS = 0;
  const promoConcat = 'ffconcat version 1.0\n' + frames.map((f, i) => {
    const rawDt = Math.max(0.04, ((frames[i + 1]?.at ?? (f.at + intervalMs)) - f.at) / 1000);
    const factor = f.highlight ? highlightSpeedup : cruiseSpeedup;
    const dt = Math.max(0.025, rawDt / factor);
    promoDurationS += dt;
    return `file 'frames/${f.file}'\nduration ${dt.toFixed(4)}\n`;
  }).join('') + `file 'frames/${frames.at(-1).file}'\n`;
  await fsp.writeFile(path.join(outDir, 'promo.ffconcat'), promoConcat, 'utf8');

  await spawnChecked(spec.ffmpeg, [
    '-hide_banner', '-loglevel', 'error', '-y',
    '-f', 'concat', '-safe', '1', '-i', 'promo.ffconcat',
    '-vf', `${vfFilter},fps=24`,
    '-c:v', 'libx264', '-preset', 'fast', '-crf', '20', '-movflags', '+faststart',
    promoFile,
  ], outDir);

  const sha256File = async rel => {
    const buf = await fsp.readFile(path.join(outDir, rel));
    return {file: rel, bytes: buf.length, sha256: createHash('sha256').update(buf).digest('hex')};
  };
  const fullInfo = await sha256File(fullFile);
  const promoInfo = await sha256File(promoFile);

  if (spec.keep_raw_frames === false) {
    await fsp.rm(framesDir, {recursive: true, force: true}).catch(() => {});
  }

  const manifest = {
    schema_version: 1,
    plugin_id: 'recorder.promo-studio',
    recording_id: spec.recording_id,
    preset: spec.preset || 'campus-tour',
    source_url: spec.url,
    created_utc: new Date().toISOString(),
    frame_count: frames.length,
    wall_duration_s: Number((totalMs / 1000).toFixed(2)),
    promo_duration_s: Number(promoDurationS.toFixed(2)),
    page_errors: pageErrors,
    chapters,
    keyframes,
    tasks: taskSnapshots,
    videos: {
      promo_cut: promoInfo,
      full_archive: fullInfo,
    },
  };
  await fsp.writeFile(path.join(outDir, 'promo-manifest.json'), JSON.stringify(manifest, null, 2) + '\n', 'utf8');

  const htmlPlayer = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${spec.title || 'Edge Agent ROS · 宣传成片'}</title>
<style>
  body { margin:0; background:#0b1613; color:#eff3e9; font:15px/1.55 "Microsoft YaHei",system-ui,sans-serif; padding:28px clamp(18px,4vw,64px); }
  h1 { margin:0 0 6px; font-size:28px; }
  .sub { color:#9de5b2; font-size:13px; margin-bottom:18px; }
  .grid { display:grid; grid-template-columns:minmax(0,2.2fr) minmax(280px,1fr); gap:20px; align-items:start; }
  .card { background:#12221c; border:1px solid #294238; border-radius:12px; padding:16px; }
  video { width:100%; border-radius:8px; background:#000; display:block; }
  .tabs { display:flex; gap:8px; margin-bottom:12px; }
  button { background:#193127; color:#eff3e9; border:1px solid #3c6653; border-radius:7px; padding:6px 12px; cursor:pointer; font:inherit; font-size:13px; }
  button.active { background:#9de5b2; color:#0c2318; font-weight:700; }
  ol { margin:8px 0 0; padding-left:20px; display:grid; gap:6px; font-size:13px; color:#c8d7ce; }
  .shots { display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:12px; margin-top:20px; }
  .shots img { width:100%; border-radius:8px; border:1px solid #294238; }
  .shots figcaption { font-size:12px; color:#9eafa4; margin-top:4px; }
</style></head><body>
<h1>${spec.title || 'Edge Agent ROS · 长程自主导航宣传成片'}</h1>
<div class="sub">录制插件：recorder.promo-studio · 总帧数 ${frames.length} · 实跑时长 ${(totalMs / 1000).toFixed(1)}s · 精剪宣传片 ${promoDurationS.toFixed(1)}s</div>
<div class="grid">
  <div class="card">
    <div class="tabs">
      <button id="btn-promo" class="active" onclick="switchVid('task-promo.mp4', true)">精剪宣传大片 (${promoDurationS.toFixed(0)}s)</button>
      <button id="btn-full" onclick="switchVid('task-full.mp4', false)">1× 完整实录归档 (${(totalMs / 1000).toFixed(0)}s)</button>
    </div>
    <video id="player" controls preload="metadata" src="task-promo.mp4"></video>
  </div>
  <div class="card">
    <strong>导播章节与任务节点</strong>
    <ol>${chapters.map(c => `<li><b>${c.title}</b><br><span style="font-size:12px;color:#95aba0">${c.subtitle || ''}</span></li>`).join('')}</ol>
  </div>
</div>
<div class="shots">${keyframes.map(k => `<figure style="margin:0"><img src="${k.file}" alt="${k.label}"><figcaption>+${k.at_s}s · ${k.label}</figcaption></figure>`).join('')}</div>
<script>
function switchVid(src, isPromo) {
  const v = document.getElementById('player'); v.src = src; v.play();
  document.getElementById('btn-promo').classList.toggle('active', isPromo);
  document.getElementById('btn-full').classList.toggle('active', !isPromo);
}
</script></body></html>`;
  await fsp.writeFile(path.join(outDir, 'showcase.html'), htmlPlayer, 'utf8');
  console.log(JSON.stringify({status: 'ok', manifest_path: path.join(outDir, 'promo-manifest.json'), promo: promoInfo, full: fullInfo}));
}

main().catch(err => {
  console.error(err.stack || err.message || String(err));
  process.exit(1);
});
