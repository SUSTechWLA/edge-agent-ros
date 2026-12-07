import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const SCRIPT_PATH = path.resolve('console/web/interaction-center.js');
const SCRIPT_SRC = fs.readFileSync(SCRIPT_PATH, 'utf8');

class MockElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.id = '';
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.open = false;
    this.value = '';
    this.placeholder = '';
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this._text = '';
    this._innerHTML = '';
    this.onclick = null;
    this.oninput = null;
    this.onsubmit = null;
    this.onkeydown = null;
  }

  set textContent(v) {
    this._text = String(v ?? '');
    this.children = [];
  }

  get textContent() {
    if (this.children.length) {
      return this.children.map(c => (typeof c === 'string' ? c : c.textContent)).join('');
    }
    return this._text;
  }

  set innerHTML(v) {
    this._innerHTML = String(v ?? '');
  }

  get innerHTML() {
    return this._innerHTML;
  }

  setAttribute(k, v) {
    this.attributes[k] = String(v);
  }

  getAttribute(k) {
    return this.attributes[k];
  }

  append(...items) {
    for (const item of items) {
      if (item && item.isFragment) this.children.push(...item.children);
      else this.children.push(item);
    }
  }

  replaceChildren(...items) {
    this.children = [];
    this._text = '';
    this.append(...items);
  }

  findAll(predicate, out = []) {
    if (predicate(this)) out.push(this);
    for (const child of this.children) {
      if (child && typeof child.findAll === 'function') child.findAll(predicate, out);
    }
    return out;
  }

  findById(id) {
    return this.findAll(el => el.id === id)[0] || null;
  }

  requestSubmit() {
    if (typeof this.onsubmit === 'function') {
      this.onsubmit({ preventDefault() {} });
    }
  }
}

function createHarness(apiHandler) {
  const roots = {
    'hil-topbar-btn': Object.assign(new MockElement('button'), { id: 'hil-topbar-btn', hidden: true }),
    'hil-attention-bar': Object.assign(new MockElement('aside'), { id: 'hil-attention-bar', hidden: true }),
    'hil-drawer-backdrop': Object.assign(new MockElement('div'), { id: 'hil-drawer-backdrop', hidden: true }),
    'hil-drawer': Object.assign(new MockElement('aside'), { id: 'hil-drawer', hidden: true }),
    'calibration': Object.assign(new MockElement('section'), { id: 'calibration', hidden: true }),
    'calibration-panel': Object.assign(new MockElement('aside'), { id: 'calibration-panel', hidden: true }),
    'cal-board': Object.assign(new MockElement('details'), { id: 'cal-board', hidden: true, open: false }),
    'cal-board-id': Object.assign(new MockElement('input'), { id: 'cal-board-id' }),
  };
  const storage = new Map();
  const apiCalls = [];
  const doc = {
    title: '机器人观测台 · Edge Agent ROS',
    activeElement: null,
    getElementById(id) {
      if (roots[id]) return roots[id];
      for (const root of Object.values(roots)) {
        const hit = root.findById(id);
        if (hit) return hit;
      }
      return null;
    },
    createElement(tag) {
      return new MockElement(tag);
    },
    createDocumentFragment() {
      return {
        isFragment: true,
        children: [],
        append(...items) {
          for (const item of items) {
            if (item && item.isFragment) this.children.push(...item.children);
            else this.children.push(item);
          }
        },
      };
    },
    createTextNode(text) {
      return { textContent: String(text) };
    },
    addEventListener() {},
  };

  const sandbox = {
    document: doc,
    window: {},
    location: { hash: '#monitor' },
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    URLSearchParams,
    Date,
    Number,
    Array,
    Object,
    Map,
    Set,
    JSON,
    Math,
    console,
    setTimeout: () => 0,
    api: async (url, opts = {}) => {
      apiCalls.push({ url, opts });
      return apiHandler(url, opts);
    },
    refreshCalibration: async () => {},
    renderTask: () => {},
  };
  sandbox.window = sandbox;
  vm.runInNewContext(SCRIPT_SRC, sandbox);
  return {
    InteractionCenter: sandbox.window.InteractionCenter,
    roots,
    doc,
    apiCalls,
    sandbox,
  };
}

test('SDD-072 AC-3: idle console stays 100% hidden with zero visual intrusion', () => {
  const { InteractionCenter, roots, doc } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  InteractionCenter.syncFromState({ interactions: { pending_count: 0, resolved_count: 0 } }, true, false);
  assert.equal(roots['hil-topbar-btn'].hidden, true);
  assert.equal(roots['hil-attention-bar'].hidden, true);
  assert.equal(roots['hil-drawer'].hidden, true);
  assert.equal(doc.title, '机器人观测台 · Edge Agent ROS');
});

test('SDD-072 AC-3: calibration tilt + zone_clear project SVG diagrams, steps, and deduplicate agent task', () => {
  const { InteractionCenter, roots, doc } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  // Board tilt pause + same task_id blocked agent task should deduplicate to single rich calibration card
  InteractionCenter.observeTask({
    id: 'cal-task-7',
    state: 'BLOCKED',
    can_retry: true,
    text: '请帮我标定当前传感器',
    detail: '等待现场配合',
  }, true);
  InteractionCenter.observeCalibration({
    state: 'PAUSED_FOR_OPERATOR',
    phase: 'PAUSED_FOR_OPERATOR',
    task_id: 'cal-task-7',
    chassis_locked: true,
    samples: 4,
    method: { geometry_type: 'four_holes', min_fit: 3, min_holdout: 2 },
    board_geometry: { profile_sha256: 'abc123', confirmed: true },
    capture_feedback: {
      board_deficit: {
        code: 'pitch_toward_robot',
        target_tilt_deg: 15,
        reference_direction: '板上边缘朝车头方向',
        hold_condition: '四个角码和四个孔同时可见',
        instruction: '车辆已停稳并锁止。请将板上边缘向车头方向倾斜约 15°。',
      },
    },
  }, true);

  const st = InteractionCenter.getState();
  assert.equal(st.pending.length, 1);
  assert.equal(st.pending[0].visual_hint, 'tilt_pitch_toward');
  assert.equal(roots['hil-topbar-btn'].hidden, false);
  assert.equal(roots['hil-attention-bar'].hidden, false);
  assert.match(doc.title, /^【待介入 \(1\)】/);

  InteractionCenter.openDrawer();
  const svgHost = roots['hil-drawer'].findAll(el => el.className === 'hil-diagram-stage')[0];
  assert.ok(svgHost, 'drawer should render visual diagram');
  assert.match(svgHost.innerHTML, /<svg /);
  assert.match(svgHost.innerHTML, /15°/);
  const steps = roots['hil-drawer'].findAll(el => el.tagName === 'LI');
  assert.equal(steps.length, 3);

  // Switch to zone_clear -> safety urgency takes priority
  InteractionCenter.observeCalibration({
    state: 'PAUSED_FOR_OPERATOR',
    phase: 'PAUSED_FOR_OPERATOR',
    task_id: 'cal-task-7',
    chassis_locked: true,
    operator_zone_clear_required: true,
    method: { geometry_type: 'four_holes' },
  }, true);
  assert.equal(roots['hil-topbar-btn'].dataset.state, 'safety');
  assert.equal(roots['hil-attention-bar'].dataset.urgency, 'safety');
});

test('SDD-072 AC-3: general Agent Q&A preserves user draft across polls and resolves via POST /api/interactions/respond', async () => {
  let serverState = {
    pending: [{
      schema_version: 1,
      request_id: 'agent-ask-99',
      source: 'agent',
      source_label: '智能规划',
      route: 'interaction_hub',
      kind: 'text_answer',
      urgency: 'blocking',
      title: '前方通道临时施工，请告知替代目的地或处理方案',
      summary: '激光雷达检测到施工围挡，常规路线无法通行。',
      why: '机器人需要人类确认绕行路线或改期。',
      robot_state_badge: '车辆已停稳 · 等待决策',
      visual_hint: 'question',
      voice_cue: '前方通道施工，请提供绕行方案',
      steps: ['查看实时三维地图中的围挡位置', '选择预设策略或在下方输入你的自定义方案'],
      options: [
        { id: 'detour_east', label: '改走东侧走廊', description: '绕行约 18 米', style: 'primary' },
      ],
      allow_free_text: true,
      text_placeholder: '输入你的替代方案…',
      context: { task_id: 'task-99' },
      created_at: 1700000100,
    }],
    recent_resolved: [],
  };

  const { InteractionCenter, roots, doc, apiCalls } = createHarness(async (url, opts) => {
    if (url === '/api/interactions') return serverState;
    if (url === '/api/interactions/respond') {
      const body = JSON.parse(opts.body);
      const req = serverState.pending[0];
      const resolution = {
        request_id: body.request_id,
        status: 'resolved',
        request: req,
        response: { option_id: body.option_id || null, text: body.text || '', responded_at: 1700000120 },
        resolved_at: 1700000120,
      };
      serverState = { pending: [], recent_resolved: [resolution] };
      return { ok: true, resolution };
    }
    throw new Error('unexpected url: ' + url);
  });

  InteractionCenter.syncFromState({ interactions: { pending_count: 1, resolved_count: 0, top_id: 'agent-ask-99' } }, true, false);
  await new Promise(r => setTimeout(r, 15));

  assert.equal(InteractionCenter.getState().pending.length, 1);
  InteractionCenter.openDrawer('agent-ask-99');

  // Type draft into textarea and simulate repeated 360ms state polls — draft must stay untouched!
  const textarea = roots['hil-drawer'].findById('hil-free-text-input');
  assert.ok(textarea, 'free-text textarea should render');
  textarea.value = '请先返回门口等待 2 分钟，我来搬开围挡';
  textarea.oninput();
  InteractionCenter.syncFromState({ interactions: { pending_count: 1, resolved_count: 0, top_id: 'agent-ask-99' } }, true, false);
  assert.equal(roots['hil-drawer'].findById('hil-free-text-input').value, '请先返回门口等待 2 分钟，我来搬开围挡');

  // Submit free-text answer
  const form = roots['hil-drawer'].findAll(el => el.tagName === 'FORM')[0];
  form.requestSubmit();
  await new Promise(r => setTimeout(r, 20));

  const post = apiCalls.find(c => c.url === '/api/interactions/respond');
  assert.ok(post, 'should POST response to /api/interactions/respond');
  assert.equal(JSON.parse(post.opts.body).text, '请先返回门口等待 2 分钟，我来搬开围挡');
  assert.equal(InteractionCenter.getState().pending.length, 0);
  assert.equal(InteractionCenter.getState().resolved.length, 1);
  assert.equal(roots['hil-attention-bar'].hidden, true);
  assert.equal(roots['hil-topbar-btn'].dataset.state, 'history');
  assert.equal(doc.title, '机器人观测台 · Edge Agent ROS');
});

test('SDD-073 AC-3/AC-4: HIL attention bar offers pause button and silences alerts once task is PAUSED', async () => {
  const { InteractionCenter, roots, doc, apiCalls } = createHarness(async (url, opts) => {
    if (url === '/api/interactions') return { pending: [], recent_resolved: [] };
    if (url === '/api/interactions/respond') {
      const body = JSON.parse(opts.body);
      return {
        ok: true,
        route: body.route,
        task: { id: body.context.task_id, state: 'PAUSED', can_pause: false, can_resume: true },
        resolution: { request_id: body.request_id, status: 'resolved', resolved_at: 1700000200 },
      };
    }
    throw new Error('unexpected url: ' + url);
  });

  InteractionCenter.observeCalibration({
    state: 'PAUSED_FOR_OPERATOR',
    phase: 'PAUSED_FOR_OPERATOR',
    task_id: 'cal-pause-1',
    chassis_locked: true,
    samples: 1,
    method: { geometry_type: 'four_holes', min_fit: 3, min_holdout: 2 },
    capture_feedback: { condition: 'board_missing_in_lidar', guidance: '请将板右侧边缘偏转 15°' },
  }, true);

  assert.equal(InteractionCenter.getState().pending.length, 1);
  assert.match(doc.title, /^【待介入 \(1\)】/);
  const pauseBtn = roots['hil-attention-bar'].findById('hil-bar-pause');
  assert.ok(pauseBtn, 'attention bar should render a pause task button when task_id is present');

  await pauseBtn.onclick();
  await new Promise(r => setTimeout(r, 20));

  const post = apiCalls.find(c => c.url === '/api/interactions/respond');
  assert.ok(post, 'clicking pause in HIL bar should dispatch agent_pause');
  assert.equal(JSON.parse(post.opts.body).route, 'agent_pause');
  assert.equal(JSON.parse(post.opts.body).context.task_id, 'cal-pause-1');
  assert.equal(InteractionCenter.getState().pending.length, 0);
  assert.equal(roots['hil-attention-bar'].hidden, true);
  assert.equal(doc.title, '机器人观测台 · Edge Agent ROS');

  // Station user_paused=true also silences projection directly.
  assert.equal(InteractionCenter._projectCalibration({
    state: 'PAUSED_FOR_OPERATOR',
    phase: 'PAUSED_FOR_OPERATOR',
    task_id: 'cal-pause-1',
    user_paused: true,
    method: { geometry_type: 'four_holes' },
  }), null);
  assert.equal(InteractionCenter._projectTask({ id: 'cal-pause-1', state: 'PAUSED' }), null);
});

test('SDD-059 AC-41: observed missing holes override an older tilt prompt through timeout, speech and resume', () => {
  const { InteractionCenter } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  const status = {
    state: 'PAUSED_FOR_OPERATOR', phase: 'PAUSED_FOR_OPERATOR', task_id: 'same-task',
    operator_zone_clear_required: true, chassis_locked: true, samples: 0,
    method: { geometry_type: 'four_holes', min_fit: 3, min_holdout: 2 },
    board_geometry: { confirmed: true, profile_sha256: 'abc' },
    capture_feedback: { condition: 'board_missing_in_lidar', camera: { marker_ids: [1, 2, 3, 4] },
      lidars: { front: { condition: 'board_missing_in_lidar' } },
      operator_deficit: { code: 'yaw_right_toward_robot', target_tilt_deg: 15, current_tilt_deg: [-2.7, -8.4],
        instruction: '请继续偏转约15°' }, guidance: '上次暂停时要求继续偏转约15°' },
  };
  const card = InteractionCenter._projectCalibration(status);
  assert.equal(card.route, 'calibration_resume');
  assert.equal(card.context.task_id, 'same-task');
  assert.equal(card.visual_hint, 'board_common');
  assert.match(card.summary, /相机已识别四个角码，前雷达尚未识别完整四孔/);
  assert.match(card.voice_cue, /前雷达尚未识别完整四孔/);
  assert.match(card.why, /已保存 0 组/);
  assert.doesNotMatch(JSON.stringify(card), /15°|偏转/);
  assert.doesNotMatch(card.summary, /0 个孔心/);
  status.capture_feedback.lidars.front.observed_hole_count = 2;
  assert.match(InteractionCenter._projectCalibration(status).summary, /识别到 2 个孔心/);
  status.state = 'CALIBRATING';
  status.phase = 'WAITING_FOR_TILT';
  status.capture_feedback.condition = 'hold_still';
  assert.equal(InteractionCenter._projectCalibration(status), null);
  status.capture_feedback.condition = 'new_sample_recorded';
  assert.equal(InteractionCenter._projectCalibration(status), null);
});

test('SDD-059 AC-39: operator_deficit + WAITING_FOR_TILT keeps stable tilt card and SVG diagram without zone_clear hijack', () => {
  const { InteractionCenter, roots } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  InteractionCenter.observeCalibration({
    state: 'CALIBRATING',
    phase: 'WAITING_FOR_TILT',
    task_id: 'cal-ac39',
    chassis_locked: true,
    operator_zone_clear_required: true,
    samples: 2,
    method: { geometry_type: 'four_holes', min_fit: 3, min_holdout: 2 },
    board_geometry: { profile_sha256: 'abc123', confirmed: true },
    capture_feedback: {
      condition: 'waiting_for_board_tilt',
      operator_deficit: {
        code: 'yaw_right_toward_robot',
        target_tilt_deg: 15,
        reference_direction: '将板右侧边缘向车头方向偏转',
        hold_condition: '保持四个角码和四个孔可见',
        instruction: '车辆已停稳并锁止。请将板右侧边缘向车头方向偏转约 15°。',
      },
    },
  }, true);

  const st = InteractionCenter.getState();
  assert.equal(st.pending.length, 1);
  assert.equal(st.pending[0].request_id, 'cal-assist:cal-ac39:yaw_right_toward_robot');
  assert.equal(st.pending[0].visual_hint, 'tilt_yaw_right');
  assert.equal(st.pending[0].route, 'calibration_resume');
  InteractionCenter.openDrawer('cal-assist:cal-ac39:yaw_right_toward_robot');
  const svgHost = roots['hil-drawer'].findAll(el => el.className === 'hil-diagram-stage')[0];
  assert.ok(svgHost, 'drawer should render tilt_yaw_right SVG diagram');
  assert.match(svgHost.innerHTML, /<svg /);
  assert.match(svgHost.innerHTML, /15°/);
});

test('SDD-071 AC-19: the board form opens in its task workbench and preserves the monitor', async () => {
  const { InteractionCenter, roots, sandbox } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  let pageRequest;
  sandbox.openCalibrationPage = (id, options) => { pageRequest = {id, boardForm: options.boardForm}; };
  InteractionCenter.observeCalibration({
    state: 'PAUSED_FOR_OPERATOR',
    phase: 'PAUSED_FOR_OPERATOR',
    task_id: 'cal-form-1',
    method: { geometry_type: 'four_holes', min_fit: 3, min_holdout: 2 },
    board_geometry: { profile_sha256: 'deadbeef123456', confirmed: false },
    capture_feedback: { condition: 'board_geometry_required' },
  }, true);

  const st = InteractionCenter.getState();
  assert.equal(st.pending.length, 1);
  assert.equal(st.pending[0].route, 'calibration_board_form');
  InteractionCenter.openDrawer(st.pending[0].request_id);
  const optBtn = roots['hil-drawer'].findAll(el => el.tagName === 'BUTTON' && el.dataset?.optionId === 'open_board_form')[0];
  assert.ok(optBtn, 'drawer should render board geometry form jump button');
  await optBtn.onclick();
  assert.deepEqual(pageRequest, {id:'cal-form-1',boardForm:true});
  assert.equal(sandbox.location.hash, '#monitor');
  assert.equal(roots['calibration-panel'].hidden, true);
});

test('Live calibration keeps the workspace free and the status sidebar can reopen its task page', () => {
  const { InteractionCenter, roots, sandbox } = createHarness(async () => ({ pending: [], recent_resolved: [] }));
  const openedCalPages = [], detected=[];
  sandbox.observeCalibrationTask = id => detected.push(id);
  sandbox.openCalibrationPage = (id, opts) => { openedCalPages.push({ id, opts }); };

  InteractionCenter.observeTask({
    id: 'cal-live-001',
    state: 'RUNNING',
    text: '请完成传感器自主标定',
    provider: 'skill/sensor_calibration@1.0.0',
    steps: [
      { tool: 'sensor_calibration_status', status: 'SUCCEEDED', feedback: { rationale: '读取当前状态', skill: { rule: 'cal.initial_status' } } },
      { tool: 'record_board_sample', status: 'RUNNING', feedback: { rationale: '采集第 1 组板姿', skill: { rule: 'cal.record_board_sample' } } },
    ],
  }, true);

  assert.equal(InteractionCenter.getState().drawerOpen, false);
  assert.deepEqual(detected,['cal-live-001']);
  InteractionCenter.openDrawer();
  assert.equal(roots['hil-drawer'].hidden, false);
  assert.equal(roots['hil-topbar-btn'].hidden, false);
  assert.equal(roots['hil-topbar-btn'].dataset.state, 'running');
  assert.match(roots['hil-drawer'].textContent, /0-LLM Skill/);
  assert.match(roots['hil-drawer'].textContent, /record_board_sample/);

  const calBtn = roots['hil-drawer'].findById('hil-live-open-cal');
  assert.ok(calBtn, 'live calibration task should offer dedicated calibration page jump button');
  calBtn.onclick();
  assert.equal(openedCalPages.length, 1);
  assert.equal(openedCalPages[0].id, 'cal-live-001');
  assert.equal(openedCalPages[0].opts?.newWindow, true);

  // Respect manual close on subsequent polls of the same active task
  InteractionCenter.closeDrawer();
  assert.equal(InteractionCenter.getState().drawerOpen, false);
  InteractionCenter.observeTask({
    id: 'cal-live-001',
    state: 'RUNNING',
    text: '请完成传感器自主标定',
    provider: 'skill/sensor_calibration@1.0.0',
    steps: [{ tool: 'sensor_calibration_status', status: 'SUCCEEDED' }],
  }, true);
  assert.equal(InteractionCenter.getState().drawerOpen, false);
});

test('BLOCKED task with operator_in_zone renders safety zone-clear button; generic BLOCKED prefers task.detail and offers retry button', () => {
  const { InteractionCenter } = createHarness(async () => ({ pending: [], recent_resolved: [] }));

  InteractionCenter.observeTask({
    id: 'cal-zone-blocked-1',
    state: 'BLOCKED',
    detail: 'operator has not confirmed exiting the vehicle motion zone',
    text: '请完成传感器自主标定',
    steps: [{ tool: 'plan_capture_views', status: 'SUCCEEDED', feedback: { rationale: '基于当前周界净空与靶板法向规划下一组候选取景位' } }],
  }, true);
  let st = InteractionCenter.getState();
  assert.equal(st.pending.length, 1);
  assert.equal(st.pending[0].urgency, 'safety');
  assert.equal(st.pending[0].route, 'calibration_zone_clear');
  assert.equal(st.pending[0].options[0].id, 'confirm_zone_clear');

  InteractionCenter.observeTask({
    id: 'generic-blocked-2',
    state: 'BLOCKED',
    detail: '目标点暂时被临时推车阻挡',
    text: '巡检走廊',
    steps: [{ tool: 'status', status: 'SUCCEEDED', feedback: { rationale: '上一步状态正常' } }],
  }, true);
  st = InteractionCenter.getState();
  assert.equal(st.pending.length, 1);
  assert.equal(st.pending[0].summary, '目标点暂时被临时推车阻挡');
  assert.equal(st.pending[0].options[0].id, 'retry_task');
  assert.equal(st.pending[0].options[0].route, 'agent_retry');
});
