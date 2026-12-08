// SDD-092. Contract and plugin-lifecycle tests for task-result-workbench and 3D/2D preview routes.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { createHost, parseManifest } from '../console/web/plugin-host.js';
import * as workbenchMod from '../console/web/task-result-workbench.js';

function makeEl(tag, ownerDoc) {
  const el = {
    tagName: tag.toUpperCase(),
    ownerDocument: ownerDoc,
    attributes: {},
    dataset: {},
    children: [],
    parentElement: null,
    hidden: false,
    disabled: false,
    type: '',
    href: '',
    className: '',
    textContent: '',
    onclick: null,
    listeners: {},
    addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
    removeAttribute(name) { delete this.attributes[name]; },
    append(...items) {
      for (const item of items) {
        if (item == null) continue;
        if (typeof item === 'string') {
          this.children.push({ tagName: '#TEXT', textContent: item, parentElement: this, children: [] });
        } else {
          item.parentElement = this;
          this.children.push(item);
        }
      }
      return this;
    },
    appendChild(child) { return this.append(child); },
    replaceChildren(...items) {
      this.children = [];
      return this.append(...items);
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter(c => c !== this);
      }
      this.parentElement = null;
    },
  };
  return el;
}

function fakeDocument(slotNames = ['task-result']) {
  const doc = { hidden: false, slots: new Map() };
  doc.createElement = tag => makeEl(tag, doc);
  doc.head = makeEl('head', doc);
  for (const name of slotNames) doc.slots.set(name, makeEl('div', doc));
  doc.querySelector = sel => {
    const m = /^\[data-slot="([a-z0-9-]+)"\]$/.exec(sel);
    return m ? (doc.slots.get(m[1]) ?? null) : null;
  };
  return doc;
}

function walk(node, out = []) {
  if (!node) return out;
  out.push(node);
  for (const child of node.children || []) walk(child, out);
  return out;
}

function textOf(node) {
  return walk(node).map(n => n.textContent || '').join(' ');
}

function findByAttr(root, pred) {
  return walk(root).find(pred) || null;
}

function loadCockpit() {
  const src = readFileSync(new URL('../console/web/cockpit.js', import.meta.url), 'utf8');
  const sandbox = {
    console,
    Math,
    Number,
    String,
    Array,
    Object,
    Map,
    Set,
    Date,
    Float32Array,
    Uint8Array,
    Int16Array,
    DataView,
    ArrayBuffer,
    JSON,
    atob: s => Buffer.from(s, 'base64').toString('binary'),
    window: { innerWidth: 1280, innerHeight: 800, addEventListener: () => {} },
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: () => ({ style: {}, dataset: {}, appendChild: () => {}, setAttribute: () => {}, addEventListener: () => {} }),
      body: { appendChild: () => {} },
    },
    navigator: {},
    requestAnimationFrame: () => 0,
  };
  sandbox.globalThis = sandbox;
  sandbox.window.edgeModules = { register: () => {} };
  vm.runInNewContext(src, sandbox, { filename: 'cockpit.js' });
  return sandbox.EdgeCockpit;
}

test('SDD-092 AC-1 summarizes WGS84 GNSS query with real coordinates and honest missing fallback', () => {
  const gnssTask = {
    id: 'task-gnss-1',
    text: '查一下当前经纬度',
    state: 'SUCCEEDED',
    provider: 'skill:deterministic-read',
    steps: [{
      tool: 'status',
      status: 'SUCCEEDED',
      status_frame: 'WGS84',
      evidence: {
        frame: 'WGS84',
        latitude: 29.9334728,
        longitude: 120.5678651,
        altitude_m: 14.3,
        fix_status: 'RTK_FIXED',
        satellites: 18,
        source: '/gnss/fix',
      },
    }],
  };
  const m = workbenchMod.summarizeTaskResult(gnssTask, null);
  assert.equal(m.kind, 'gnss_query');
  assert.equal(m.zeroMotion, true);
  assert.match(m.providerBadge, /0-LLM Skill/);
  assert.match(m.headline, /29\.9334728° N/);
  assert.match(m.headline, /120\.5678651° E/);
  assert.equal(m.copyText, '29.9334728, 120.5678651');
  assert.ok(m.metrics.some(k => k.label.includes('纬度') && k.value.includes('29.9334728')));
  assert.ok(m.metrics.some(k => k.label.includes('GNSS') && k.value.includes('RTK_FIXED')));

  // Missing GNSS coordinates must never fabricate a number
  const missingTask = {
    id: 'task-gnss-2',
    text: '查一下当前经纬度',
    state: 'FAILED',
    detail: '当前 GNSS 不可用',
    steps: [{ tool: 'status', status: 'FAILED', status_frame: 'WGS84', evidence: {} }],
  };
  const m2 = workbenchMod.summarizeTaskResult(missingTask, null);
  assert.equal(m2.kind, 'gnss_query');
  assert.equal(m2.copyText, '');
  assert.match(m2.headline, /不可用|无有效/);
});

test('SDD-092 AC-1 summarizes status query with speed, compass, and stopped/moving verdict without fabricating missing odom', () => {
  const statusTask = {
    id: 'task-status-1',
    text: '现在速度多少？',
    state: 'SUCCEEDED',
    provider: 'skill/deterministic-read',
    steps: [{
      tool: 'status',
      status: 'SUCCEEDED',
      evidence: {
        frame: 'map',
        x: -2.0,
        y: 32.0,
        yaw: Math.PI / 2,
        speed: 0.0,
        yaw_rate: 0.0,
        source: '/odom',
      },
    }],
  };
  const m = workbenchMod.summarizeTaskResult(statusTask, null);
  assert.equal(m.kind, 'status_query');
  assert.equal(m.zeroMotion, true);
  assert.match(m.headline, /单帧采样速度近零/);
  assert.ok(m.metrics.some(k => k.label.includes('线速') && k.value.includes('0.000 m/s')));
  assert.ok(m.metrics.some(k => k.label.includes('航向') && k.value === '90.0°' && k.compassDeg === 90));

  // Missing speed evidence must stay unknown rather than reporting 0.000 m/s
  const missingOdom = {
    id: 'task-status-2',
    text: '我在哪？',
    state: 'SUCCEEDED',
    steps: [{ tool: 'status', status: 'SUCCEEDED', evidence: { frame: 'map', x: 1.5, y: 2.5 } }],
  };
  const mUnknown = workbenchMod.summarizeTaskResult(missingOdom, null);
  assert.equal(mUnknown.kind, 'status_query');
  assert.ok(mUnknown.metrics.some(k => k.label.includes('线速') && k.value === '—'));
  assert.ok(mUnknown.metrics.some(k => k.label.includes('运动态') && k.value === '等待速度读数'));
});

test('SDD-092 AC-1/AC-2 summarizes route preview with amber overlay payload and honest unknown ETA', () => {
  const previewTask = {
    id: 'task-preview-1',
    text: '东侧大门怎么走？',
    state: 'SUCCEEDED',
    provider: 'skill/semantic-navigation',
    steps: [{
      tool: 'preview_survey_route',
      status: 'SUCCEEDED',
      evidence: {
        motion_dispatched: false,
        planned_length_m: 35.95,
        travel_time_reason: 'no_verified_route_speed',
        map_ref: { frame: 'map', revision: 'rev-las-01' },
        destination: { name: '东侧大门', entity_id: 'ent_gate_e', zone_label: '东大门入口区' },
        planned_path: [[-2.0, 32.0], [10.0, 32.0], [22.0, 36.0]],
      },
    }],
  };
  const m = workbenchMod.summarizeTaskResult(previewTask, null);
  assert.equal(m.kind, 'route_preview');
  assert.equal(m.zeroMotion, true);
  assert.equal(m.dispatchPrompt, '前往东侧大门');
  assert.equal(m.previewRoute.frame, 'map');
  assert.equal(m.previewRoute.points.length, 3);
  assert.match(m.previewRoute.label, /东侧大门/);
  assert.match(m.previewRoute.label, /36\.0m|35\.95m/);
  assert.ok(m.metrics.some(k => k.label.includes('规划试算路程') && k.value === '35.95 m' && k.sub.includes('耗时未知')));
});

test('SDD-092 AC-1 summarizes ambiguous disambiguation candidates and safety boundary refusals', () => {
  const ambTask = {
    id: 'task-amb-1',
    text: '去消防栓',
    state: 'BLOCKED',
    detail: '检测到多个同名消防栓',
    steps: [{
      tool: 'navigate_survey_place',
      status: 'BLOCKED',
      evidence: {
        motion_dispatched:false,
        candidates: [
          { name: '1号消防栓', ocr_text: 'FH-01', zone_label: '中心广场区', topo_distance_m: 12.4 },
          { name: '2号消防栓', ocr_text: 'FH-02', zone_label: '南区', topo_distance_m: 18.9 },
        ],
      },
    }],
  };
  const mAmb = workbenchMod.summarizeTaskResult(ambTask, null);
  assert.equal(mAmb.kind, 'ambiguous');
  assert.equal(mAmb.zeroMotion, true);
  assert.equal(mAmb.candidates.length, 2);
  assert.equal(mAmb.candidates[0].name, '1号消防栓');
  assert.equal(mAmb.candidates[1].zoneLabel, '南区');

  const negTask = {
    id: 'task-neg-1',
    text: '不要去充电桩',
    state: 'REJECTED',
    provider: 'planner.negated_motion',
    detail: '检测到否定指令，拒绝派发运动',
    steps: [],
  };
  const mNeg = workbenchMod.summarizeTaskResult(negTask, null);
  assert.equal(mNeg.kind, 'boundary');
  assert.equal(mNeg.zeroMotion, true);
  assert.equal(mNeg.tone, 'warn');
});

test('SDD-092 AC-3 plugin mounts via host, triggers actions, respects read-only, persists clear-preview, and cleans up on unmount', async () => {
  const document = fakeDocument(['task-result']);
  const host = createHost({
    document,
    loadModule: async path => {
      assert.match(path, /^\/task-result-workbench\.js\?v=\d+\.\d+\.\d+$/);
      return workbenchMod;
    },
    readJson: async () => { throw new Error('unused'); },
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });

  await host.apply(parseManifest({
    schema_version: 1,
    plugins: [{
      id: 'task-result-workbench',
      version: '1.0.0',
      module: '/task-result-workbench.js',
      root: 'div',
      slots: ['task-result'],
      provides: ['ui.task-result-workbench'],
      requires: [],
      styles: ['/task-result-workbench.css'],
    }],
  }));

  const svc = host.service('ui.task-result-workbench');
  assert.ok(svc);

  const calls = { prefill: [], view: [], sensor: [], preview: [], dismiss: 0 };
  const previewTask = {
    id: 'task-rt-99',
    text: '东侧大门怎么走？',
    state: 'SUCCEEDED',
    provider: 'skill:semantic-navigation',
    steps: [{
      tool: 'preview_survey_route',
      status: 'SUCCEEDED',
      evidence: {
        motion_dispatched: false,
        planned_length_m: 35.95,
        map_ref: { id:'site', revision:'R1', frame:'map' },
        destination: { name: '东侧大门', entity_id:'poi-east', state:'resolved' },
        planned_path: [[0, 0], [10, 0]],
      },
    }],
  };

  const ctx = {
    writesEnabled: true,
    snapshot:{publication:{map_ref:{id:'site',revision:'R1',frame:'map'}}},
    onPrefill: t => calls.prefill.push(t),
    onSwitchView: m => calls.view.push(m),
    onOpenSensor: s => calls.sensor.push(s),
    onPreviewRoute: r => calls.preview.push(r),
    onDismiss: () => { calls.dismiss += 1; },
  };
  svc.update(previewTask, ctx);
  assert.equal(calls.preview.length, 1);
  assert.equal(calls.preview[0].destinationName, '东侧大门');

  const stale = {...ctx, snapshot:{publication:{map_ref:{id:'site',revision:'R2',frame:'map'}}}};
  svc.update(previewTask, stale);
  assert.equal(calls.preview.at(-1), null);
  svc.update(previewTask, ctx);
  const replanned = structuredClone(previewTask);
  replanned.steps[0].evidence.planned_path=[[0,0],[6,2],[10,0]];
  svc.update(replanned, ctx);
  assert.equal(calls.preview.at(-1).points.length,3);
  svc.update({...previewTask,steps:[]},ctx);
  assert.equal(calls.preview.at(-1),null);
  svc.update(previewTask,ctx);
  const slot = document.slots.get('task-result');
  const goBtn = findByAttr(slot, n => n.dataset?.trwAction === 'dispatch-preview');
  assert.ok(goBtn);
  assert.equal(goBtn.disabled, false);
  goBtn.onclick();
  assert.deepEqual(calls.prefill, ['前往东侧大门']);

  const view2dBtn = findByAttr(slot, n => n.dataset?.trwAction === 'view-2d');
  view2dBtn.onclick();
  assert.deepEqual(calls.view, ['2d']);

  // Clearing preview persists across subsequent 1Hz polls of the same task
  const clearBtn = findByAttr(slot, n => n.dataset?.trwAction === 'clear-preview');
  clearBtn.onclick();
  assert.equal(calls.preview.at(-1), null);
  const countAfterClear = calls.preview.length;
  svc.update(previewTask, ctx);
  assert.equal(calls.preview.length, countAfterClear);

  // Ambiguous candidates render clickable chips; read-only disables them
  const ambTask = {
    id: 'task-amb-99',
    text: '去消防栓',
    state: 'BLOCKED',
    steps: [{
      tool: 'navigate_survey_place',
      status: 'BLOCKED',
      evidence: { motion_dispatched:false, map_ref:{id:'site',revision:'R1',frame:'map'}, candidates: [
        { name: '1号消防栓',state:'confirmed',entity_id:'poi-first' }, { name: '2号消防栓',state:'proposed',entity_id:'poi-next' }] },
    }],
  };
  svc.update(ambTask, { ...ctx, writesEnabled: true });
  const cand1 = findByAttr(slot, n => n.dataset?.trwCandidate === '1号消防栓');
  assert.ok(cand1);
  assert.equal(findByAttr(slot, n => n.dataset?.trwEntityId === 'poi-next').disabled,true);
  assert.equal(cand1.disabled, false);
  assert.equal(cand1.dataset.trwMapRevision,'R1');
  cand1.onclick();
  assert.equal(calls.prefill.at(-1), '前往1号消防栓');

  svc.update(ambTask, { ...ctx, writesEnabled: false });
  const cand1Ro = findByAttr(slot, n => n.dataset?.trwCandidate === '1号消防栓');
  assert.equal(cand1Ro.disabled, true);

  // Hot-swap unmount cleans up DOM, styles, and service registration
  await host.apply(parseManifest({ schema_version: 1, plugins: [] }));
  assert.equal(host.service('ui.task-result-workbench'), undefined);
  assert.equal(slot.children.length, 0);
  assert.equal(textOf(slot).trim(), '');
});

test('SDD-092 AC-2 cockpit resolvePlannedPaths renders route_preview in amber-gold, respects frame, and yields to active ROS path', () => {
  const cockpit = loadCockpit();
  const ref = {id:'site',revision:'R1',frame:'map'};
  const snapshot = {publication:{map_ref:ref}};
  cockpit.setPreviewRoute({
    frame: 'map',
    map_ref:ref,
    label: '东侧大门 · 35.95m (试算)',
    points: [[-2, 32], [10, 32], [22, 36]],
  });

  const matched = cockpit.resolvePlannedPaths(snapshot, null, 'map', { x: -2, y: 32, yaw: 0 });
  assert.equal(matched.primary?.kind, 'route_preview');
  assert.equal(matched.primary?.points.length, 3);
  assert.deepEqual({ ...matched.primary?.goal }, { x: 22, y: 36, yaw: null });
  assert.equal(matched.sourceLabel, '只读路线试算');
  for (const publication of [null,{map_ref:{...ref,revision:'R2'}},{map_ref:{...ref,id:'another'}}]) {
    assert.equal(cockpit.resolvePlannedPaths({publication}, null, 'map', {x:0,y:0,yaw:0}).primary,null);
  }

  // Frame mismatch must not cross-draw preview route onto wrong frame
  const wrongFrame = cockpit.resolvePlannedPaths({}, null, 'odom', { x: 0, y: 0, yaw: 0 });
  assert.equal(wrongFrame.primary, null);

  // Active ROS planned path always overrides read-only preview
  const liveMotion = cockpit.resolvePlannedPaths({
    planned_path: {
      fresh: true,
      frame: 'map',
      source: '/plan',
      points: [{ x: 0, y: 0 }, { x: 2, y: 0 }],
    },
  }, null, 'map', { x: 0, y: 0, yaw: 0 });
  assert.equal(liveMotion.primary?.kind, 'ros_path');

  // Clearing preview removes overlay cleanly
  cockpit.setPreviewRoute(null);
  const cleared = cockpit.resolvePlannedPaths({}, null, 'map', { x: -2, y: 32, yaw: 0 });
  assert.equal(cleared.primary, null);
});

test('SDD-093 AC-2 dynamic block renderer consumes edge.task_presentation.v1 JSON, supports custom block extensions, isolates errors, and toggles JSON view', async () => {
  const document = fakeDocument(['task-result']);
  const host = createHost({
    document,
    loadModule: async () => workbenchMod,
    readJson: async () => { throw new Error('unused'); },
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });

  await host.apply(parseManifest({
    schema_version: 1,
    plugins: [{
      id: 'task-result-workbench',
      version: '2.0.0',
      module: '/task-result-workbench.js',
      root: 'div',
      slots: ['task-result'],
      provides: ['ui.task-result-workbench'],
      requires: [],
      styles: ['/task-result-workbench.css'],
    }],
  }));

  const svc = host.service('ui.task-result-workbench');
  assert.equal(svc.schema, 'edge.task_presentation.v1');

  const prefilled = [];
  const dynamicTask = {
    id: 'task-dyn-1',
    text: '巡检水泵房和配电柜状态',
    state: 'SUCCEEDED',
    provider: 'skill/facility-check',
    steps: [{ tool: 'facility_check', status: 'SUCCEEDED', evidence: {} }],
    presentation: {
      schema: 'edge.task_presentation.v1',
      kind: 'facility_report',
      tone: 'ok',
      category: '设施综合诊断',
      zero_motion: true,
      headline: '全部 2 项设备已完成只读诊断',
      blocks: [
        { type: 'gauge_list', title: '系统健康度', items: [{ label: '电池电量', value_text: '88%', ratio: 0.88, tone: 'ok' }] },
        {
          type: 'table',
          title: '设备明细',
          columns: ['设备', '读数', '状态'],
          rows: [
            ['CAB-01', { text: '38.2 °C', mono: true }, { text: '正常', tone: 'ok' }],
            ['PUMP-02', { text: '2.4 bar', mono: true }, { text: '运行中', tone: 'info' }],
          ],
        },
        { type: 'kv_list', items: [{ key: '巡检区域', value: '北区枢纽区' }] },
        {
          type: 'media',
          items: [
            { src: '/api/camera/snap.jpg', alt: '配电柜', caption: 'D435 抓拍' },
            { src: 'javascript:alert(1)', alt: 'blocked' },
          ],
        },
        { type: 'text', title: '结论建议', body: '各项读数正常，无需人工干预。' },
        { type: 'custom_spark', title: '频谱扩展块', data: { peakHz: 42 } },
      ],
      actions: [
        { id: 'recheck-cab', kind: 'prefill', label: '复查 CAB-01', style: 'primary', requires_write: true, prompt: '前往CAB-01复查' },
      ],
    },
  };

  svc.update(dynamicTask, { writesEnabled: true, onPrefill: t => prefilled.push(t) });
  const slot = document.slots.get('task-result');
  const fullText = textOf(slot);
  assert.match(fullText, /设施综合诊断/);
  assert.match(fullText, /88%/);
  assert.match(fullText, /CAB-01/);
  assert.match(fullText, /北区枢纽区/);
  assert.match(fullText, /各项读数正常/);
  // Media XSS guard: only 1 safe <img> rendered
  const imgs = walk(slot).filter(n => n.tagName === 'IMG');
  assert.equal(imgs.length, 1);
  assert.equal(imgs[0].getAttribute('src'), '/api/camera/snap.jpg');
  // Unregistered custom block falls back cleanly to JSON preview
  assert.match(fullText, /peakHz/);

  // Register a custom block renderer plugin dynamically
  const dispose = svc.registerBlockRenderer('custom_spark', (block, { doc }) => {
    const el = doc.createElement('div');
    el.className = 'custom-spark-rendered';
    el.textContent = `SPARK_PEAK=${block.data.peakHz}Hz`;
    return el;
  });
  assert.match(textOf(slot), /SPARK_PEAK=42Hz/);
  dispose();

  // Throwing custom block renderer must isolate cleanly without crashing the workbench
  const disposeBad = svc.registerBlockRenderer('custom_spark', () => { throw new Error('boom-widget'); });
  assert.match(textOf(slot), /渲染异常，已安全降级/);
  disposeBad();

  // Toggle live JSON protocol inspector
  const jsonBtn = findByAttr(slot, n => n.dataset?.trwAction === 'toggle-json');
  assert.ok(jsonBtn);
  jsonBtn.onclick();
  assert.match(textOf(slot), /协议载荷 · edge\.task_presentation\.v1/);

  // Dynamic action triggers onPrefill
  const actBtn = findByAttr(slot, n => n.dataset?.trwAction === 'recheck-cab');
  actBtn.onclick();
  assert.deepEqual(prefilled, ['前往CAB-01复查']);
});

test('SDD-092 truthiness regressions: dispatched timeout != zero_motion, no cross-timestamp velocity splice, same-name entity_binding preserved, and no hardcoded site chips', async () => {
  const document = fakeDocument(['task-result']);
  const manifest = parseManifest({
    schema_version: 1,
    plugins: [{
      id: 'task-result-workbench',
      version: '2.1.0',
      module: '/task-result-workbench.js',
      root: 'div',
      slots: ['task-result'],
      provides: ['ui.task-result-workbench'],
      requires: [],
      styles: [],
    }],
  });
  const host = createHost({ document, loadModule: async () => workbenchMod });
  await host.apply(manifest);
  const svc = host.service('ui.task-result-workbench');

  // 1) Dispatched motion step with receipt timeout must NEVER be presented as zero-motion boundary
  const timedOut = svc.normalizePresentation({
    id: 'task-timeout-1',
    text: '巡检 (1.0, 0.0)',
    state: 'RECOVERY_REQUIRED',
    detail: '巡检回执超时',
    steps: [{ tool: 'inspect', status: 'FAILED', operation_id: 'task-timeout-1/step/1', args: { points: [[1.0, 0.0]] }, evidence: {} }],
  });
  assert.equal(timedOut.kind, 'recovery_required');
  assert.equal(timedOut.zero_motion, false);
  assert.equal(timedOut.zeroMotion, false);
  const staleCard={schema:'edge.task_presentation.v1',kind:'boundary',zero_motion:true,headline:'已停稳',blocks:[],actions:[]};
  const recovery=svc.normalizePresentation({id:'prior',state:'RECOVERY_REQUIRED',presentation:staleCard,
    steps:[{tool:'inspect',operation_id:'prior/1',ros_binding:'bound'}]});
  assert.equal(recovery.zeroMotion,false);
  assert.match(JSON.stringify(recovery.blocks),/已派发运动，结果待核对/);
  const rotate=svc.normalizePresentation({id:'prior-read',state:'SUCCEEDED',presentation:{...staleCard,kind:'status_query'},
    steps:[{tool:'status',evidence:{stopped:true,stop_witness:{},w:0.1}}]},
    {sources:{odom:{fresh:true,data:{v:1,w:0}}}});
  assert.match(JSON.stringify(rotate.blocks),/线速未上报 · 0.100 rad\/s/);
  assert.doesNotMatch(JSON.stringify(rotate),/已停稳/);

  // 2) Status receipt at t1 with speed=0 but missing yaw_rate MUST NOT borrow live snapshot.sources.odom.data.w at t2
  const splicedCheck = svc.normalizePresentation(
    {
      id: 'task-splice-1',
      text: '车停稳了吗？',
      state: 'SUCCEEDED',
      steps: [{ tool: 'status', status: 'SUCCEEDED', evidence: { frame: 'odom', x: 1.0, y: 2.0, speed: 0.0 } }],
    },
    { sources: { odom: { fresh: true, data: { x: 9.0, y: 9.0, v: 0.5, w: 0.0 } } } }
  );
  const mItems = splicedCheck.blocks.find(b => b.type === 'metrics').items;
  assert.match(mItems[2].value, /角速未上报/);
  assert.doesNotMatch(mItems[3].value, /底盘已静止停稳/);

  // 3) Same-name disambiguation buttons preserve full server entity_binding on click
  const prefillCalls = [];
  svc.update({
    id: 'task-same-name',
    text: '去充电桩',
    state: 'BLOCKED',
    detail: '该名称对应多个地点',
    steps: [{
      tool: 'navigate_survey_place',
      status: 'BLOCKED',
      evidence: {
        motion_dispatched: false,
        map_ref: { id: 'map-field', revision: 'rev-9' },
        destination: {
          state: 'ambiguous',
          map_ref: { id: 'map-field', revision: 'rev-9' },
          candidates: [
            { entity_id: 'poi-e1', name: '充电桩', zone_label: '东区', state:'confirmed' },
            { entity_id: 'poi-w2', name: '充电桩', zone_label: '西区', state:'confirmed' },
          ],
        },
      },
    }],
  }, { writesEnabled: true, onPrefill: (text, binding) => prefillCalls.push({ text, binding }) });
  const slot = document.slots.get('task-result');
  const westBtn = findByAttr(slot, n => n.dataset?.trwEntityId === 'poi-w2');
  assert.ok(westBtn);
  westBtn.onclick();
  assert.deepEqual(prefillCalls, [{
    text: '前往充电桩',
    binding: { entity_id: 'poi-w2', label: '充电桩', map_id: 'map-field', map_revision: 'rev-9' },
  }]);

  // 4) Boundary card without capabilities/published map MUST NOT fabricate "中心开阔广场"
  const noCapsBoundary = svc.normalizePresentation({
    id: 'task-no-caps',
    text: '去买咖啡',
    state: 'BLOCKED',
    detail: '当前能力目录缺少任务要求的产物或测量：errand',
    steps: [],
  });
  assert.equal(noCapsBoundary.blocks.some(b => b.type === 'choice_chips'), false);

  // With real capabilities + published map, chips come strictly from them
  const withCapsBoundary = svc.normalizePresentation(
    {
      id: 'task-with-caps',
      text: '去买咖啡',
      state: 'BLOCKED',
      detail: '当前能力目录缺少任务要求的产物或测量：errand',
      steps: [],
    },
    {
      publication: {
        map_ref: { id: 'indoor-lab', revision: 'rev-3' },
        map_atlas: { landmarks: [{ id: 'poi-lab', name: '实验室门口', status: 'confirmed', zone_label: '三楼' }] },
      },
    },
    {
      capabilities: [
        { id: 'status', effect: 'read', parameters: {} },
        { id: 'navigate_survey_place', effect: 'idempotent', parameters: { place: 'string' } },
      ],
    }
  );
  const removed=svc.normalizePresentation({id:'stale-caps',state:'BLOCKED',steps:[],presentation:withCapsBoundary},{sources:{semantics:{data:{nodes:[{id:'poi-lab',name:'实验室门口',state:'confirmed'}]}}}});
  assert.equal(removed.blocks.some(b=>b.type==='choice_chips'),false);
  const derivedChips = withCapsBoundary.blocks.find(b => b.type === 'choice_chips')?.items || [];
  assert.ok(derivedChips.some(c => c.label === '前往 实验室门口' && c.entity_binding?.entity_id === 'poi-lab'));
  assert.equal(derivedChips.some(c => /中心开阔广场|消防栓/.test(c.label)), false);
});

test('SDD-092 P1-3: PAUSED motion workbench card refuses premature stopped claim across all 5 counterexamples', async () => {
  const { bootAppSandbox } = await import('./system/known_map_browser.mjs');
  const { sandbox } = bootAppSandbox();
  await new Promise(r => setImmediate(r));

  const pausedTask = {
    id: 'task-pause-p13',
    state: 'PAUSED',
    text: '前往东侧大门',
    detail: '任务已安全停稳',
    presentation: {
      schema: 'edge.task_presentation.v1',
      kind: 'navigation',
      tone: 'ok',
      category: '语义导航',
      headline: '底盘已静止停稳',
      blocks: [{ type: 'callout', tone: 'ok', text: '已停稳' }],
      actions: [],
    },
    steps: [{ tool: 'navigate_survey_place', status: 'RUNNING', operation_id: 'task-pause-p13/step/1' }],
  };
  const leg = 'leg-p13/1';
  const validWitness = {
    source: 'edge.gateway', verified: true, task_id: pausedTask.id,
    tool_operation_id: pausedTask.steps[0].operation_id, operation_id: leg,
    gateway_operation_id: `${leg}/waypoint/1`, stamp_ns: '123456789', quiet_samples: 5,
  };
  const mission = {
    task_id: pausedTask.id, operation_id: pausedTask.steps[0].operation_id,
    motion_operation_id: leg, stop_witness: validWitness,
  };
  const quietSnap = {
    sources: {
      odom: { fresh: true, stamp_s: 127.4, data: { v: 0.0, w: 0.0 } },
      operation: { fresh: true, data: { id: '' } },
    },
  };

  // All 5 P1-3 counterexamples MUST prevent premature "已停稳" in task-result-workbench:
  const counterexamples = [
    ['single_frame_zero_without_witness', quietSnap, null],
    ['missing_angular_velocity_w', { sources: { odom: { fresh: true, stamp_s: 127.4, data: { v: 0 } }, operation: { fresh: true, data: { id: '' } } } }, mission],
    ['stale_odometry', { sources: { odom: { fresh: false, stamp_s: 120.0, data: { v: 0, w: 0 } }, operation: { fresh: true, data: { id: '' } } } }, mission],
    ['authority_still_occupied', { ...quietSnap, sources: { ...quietSnap.sources, operation: { fresh: true, data: { id: `${leg}/waypoint/1` } } } }, mission],
    ['late_or_mismatched_leg_receipt', quietSnap, { ...mission, motion_operation_id: 'leg-p13/2' }],
  ];
  for (const [label, snap, miss] of counterexamples) {
    const motionInfo = sandbox.describeTaskMotionState(pausedTask, snap, miss);
    assert.notEqual(motionInfo.motionStatus, 'stopped', label);
    const pres = workbenchMod.normalizePresentation(pausedTask, snap, { motionInfo });
    assert.equal(pres.source, 'client_fallback', `${label}: forged server stop claim must be overridden`);
    assert.doesNotMatch(pres.headline, /已停稳|底盘已静止停稳|安全停稳/, label);
    const kv = pres.blocks.find(b => b.type === 'kv_list' && b.title?.includes('停稳核验'));
    assert.ok(kv, `${label}: pause witness block must be rendered`);
    assert.ok(kv.items.some(it => /未知|占用|待核对/.test(it.value)), label);
  }

  // Positive control: fresh dual-axis zero velocity + verified matching Gateway witness + released authority
  const confirmedInfo = sandbox.describeTaskMotionState(pausedTask, quietSnap, mission);
  assert.equal(confirmedInfo.motionStatus, 'stopped');
  const confirmedPres = workbenchMod.normalizePresentation(pausedTask, quietSnap, { motionInfo: confirmedInfo });
  assert.equal(confirmedPres.source, 'server');
  const confirmedKv = confirmedPres.blocks.find(b => b.type === 'kv_list' && b.title?.includes('停稳核验'));
  assert.ok(confirmedKv?.items.some(it => it.key === '原操作停稳见证' && it.value.includes('停稳见证已核实')));
});
