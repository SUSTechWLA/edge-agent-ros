// SDD-089: the task dialog must explain why it cannot submit instead of ignoring the click.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const appJs = readFileSync(new URL('../console/web/app.js', import.meta.url), 'utf8');
const appCss = readFileSync(new URL('../console/web/app.css', import.meta.url), 'utf8');
const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
const cockpitJs = readFileSync(new URL('../console/web/cockpit.js', import.meta.url), 'utf8');

function loadCockpitModule() {
  const ctx = {
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    Date,
    RegExp,
    JSON,
    Uint8Array,
    Float32Array,
    Int32Array,
    DataView,
    ArrayBuffer,
    Buffer,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
    },
    window: { addEventListener: () => {}, matchMedia: () => ({ matches: false }) },
  };
  ctx.globalThis = ctx;
  ctx.window.EdgeCockpit = undefined;
  vm.runInNewContext(cockpitJs, ctx, { filename: 'cockpit.js' });
  return ctx.EdgeCockpit;
}

test('SDD-089 the submit handler reports a reason instead of returning silently', () => {
  assert.doesNotMatch(appJs, /if\(submitBusy\|\|!taskWritesEnabled\(\)\)return;/,
    'the write guard must not swallow the click');
  assert.match(appJs, /function taskWriteBlockReason\(/);
  assert.match(appJs, /if\(!taskWritesEnabled\(\)\)\{const reason=taskWriteBlockReason\(\);/,
    'a blocked submit must write the reason into the dialog');
  assert.match(appJs, /function syncTaskDialog\(/);
  assert.match(appJs, /el\('task-submit'\)\.disabled=!!reason\|\|submitBusy;/);
  assert.match(appJs, /syncTaskDialog\(\);/, 'the dialog follows the live write mode on every render');
});

test('SDD-089 every blocked mode has its own readable reason', () => {
  for (const [guard, reason] of [['if(replay)return', '历史回放'],
                                 ['if(!liveOk)return', '数据连接中断'],
                                 ["task_proxy_mode==='observe'", '只读观测台']]) {
    assert.ok(appJs.includes(guard), 'app.js must keep the guard ' + guard);
    assert.ok(appJs.includes(reason), 'app.js must name ' + reason);
  }
});

test('SDD-089 the dialog markup and style carry the reason', () => {
  assert.match(indexHtml, /<p role="status" id="task-feedback">/,
    'the reason must be announced to assistive technology');
  assert.match(indexHtml, /id="task-submit"/);
  assert.match(appCss, /#task-feedback\[data-tone="warn"\]\{color:var\(--warn-fg\)\}/,
    'the blocked reason uses an existing semantic token');
});

test('SDD-089 AC-7 cockpit ground-point task guard enforces write mode and odom control frame', () => {
  const cockpit = loadCockpitModule();
  assert.equal(typeof cockpit?.evaluateGroundPointTask, 'function');

  const writableOdom = {
    task_proxy_mode: 'direct',
    sources: { odom: { fresh: true, data: { frame: 'odom' } } },
  };
  const ok = cockpit.evaluateGroundPointTask(
    { wx: 1.04, wy: -1.52, frame: 'odom' },
    writableOdom,
    { enabled: true, replay: false },
  );
  assert.equal(ok.allowed, true);
  assert.equal(ok.code, 'ok');
  assert.equal(ok.text, '前往 odom 坐标系下的 (1.04, -1.52) 米，巡检周边环境并汇报传感器状态');

  const obs = cockpit.evaluateGroundPointTask(
    { wx: 1.04, wy: -1.52, frame: 'odom' },
    { ...writableOdom, task_proxy_mode: 'observe' },
    { enabled: false, replay: false },
  );
  assert.equal(obs.allowed, false);
  assert.equal(obs.code, 'observe_only');
  assert.match(obs.reason, /只读观测台/);

  const replayBlocked = cockpit.evaluateGroundPointTask(
    { wx: 1.04, wy: -1.52, frame: 'odom' },
    writableOdom,
    { enabled: true, replay: true },
  );
  assert.equal(replayBlocked.allowed, false);
  assert.equal(replayBlocked.code, 'replay');

  const mismatch = cockpit.evaluateGroundPointTask(
    { wx: 1.04, wy: -1.52, frame: 'map' },
    writableOdom,
    { enabled: true, replay: false },
  );
  assert.equal(mismatch.allowed, false);
  assert.equal(mismatch.code, 'frame_mismatch');
  assert.match(mismatch.reason, /不一致/);

  const staleOdom = cockpit.evaluateGroundPointTask(
    { wx: 1.04, wy: -1.52, frame: 'odom' },
    { task_proxy_mode: 'direct', sources: { odom: { fresh: false, data: { frame: 'odom' } } } },
    { enabled: true, replay: false },
  );
  assert.equal(staleOdom.allowed, false);
  assert.equal(staleOdom.code, 'odom_unavailable');
});

test('SDD-089 AC-8 writable submit closes ground popover and renders persistent monitor task banner', () => {
  assert.match(indexHtml, /id="monitor-task-banner"/);
  assert.match(indexHtml, /id="monitor-task-banner-text"/);
  assert.match(appJs, /function syncMonitorTaskBanner\(/);
  assert.match(appJs, /function openPrefilledTaskDialog\(/);
  assert.match(appJs, /svc\('ui\.cockpit'\)\?\.closeSensorPopover\?\.\('ground_probe',false\);/);
  assert.match(appJs, /if\(section\(\)==='monitor'\)monitorTaskBannerId=r\.id;/);
  assert.match(cockpitJs, /prefillBtn\.disabled = !guard\.allowed;/);
  assert.match(cockpitJs, /global\.openPrefilledTaskDialog\(guard\.text\)/);
});