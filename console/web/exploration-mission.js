const el = id => typeof document !== 'undefined' ? document.getElementById(id) : null;
const simulation = environment => environment === 'simulation';
const interactiveEnvironment = environment => environment === 'simulation' || environment === 'hardware';
let activeEnvironment = 'simulation';
const point = value => Array.isArray(value) && value.length >= 2 && value.slice(0, 2).every(Number.isFinite);
const number = (value, digits = 2) => Number.isFinite(value) ? Number(value.toFixed(digits)).toFixed(digits) : '—';
const pair = value => point(value) ? `(${number(value[0])}, ${number(value[1])}) m` : '—';
const xy = pose => pose && [pose.x, pose.y];
const timestamp = value => {
  if (value === null || value === undefined) return '—';
  const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
  return Number.isFinite(date.valueOf()) ? date.toLocaleTimeString('zh-CN', {hour12: false}) : '—';
};
const formatDuration = sec => {
  if (!Number.isFinite(sec) || sec < 0) return '—';
  const total = Math.floor(sec);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m > 0 ? `${m}分${String(s).padStart(2, '0')}秒` : `${number(sec, 1)} s`;
};

function compactTrailPoints(trail, position, maxPoints = 2400) {
  if (!point(position)) return trail;
  const previous = trail.at(-1);
  if (!previous || Math.hypot(position[0] - previous[0], position[1] - previous[1]) > .035) {
    trail.push(position);
    if (trail.length > maxPoints) {
      const next = [trail[0]];
      for (let i = 1; i < trail.length - 1; i += 2) next.push(trail[i]);
      next.push(trail.at(-1));
      trail.splice(0, trail.length, ...next);
    }
  }
  return trail;
}

function createLabelPlacer(ctx, rightEdge, bottomEdge) {
  const boxes = [];
  const collide = (x, y, w, h, pad = 3) => (
    x < 4 || y < 4 || x + w > rightEdge - 4 || y + h > bottomEdge - 24 ||
    boxes.some(b => x < b[0] + b[2] + pad && x + w > b[0] - pad && y < b[1] + b[3] + pad && y + h > b[1] - pad)
  );
  return {
    boxes,
    reserveDot(x, y, r) {
      if (Number.isFinite(x) && Number.isFinite(y)) {
        boxes.push([x - r - 1, y - r - 1, 2 * r + 2, 2 * r + 2]);
      }
    },
    place(x, y, radius, text) {
      if (!text || !Number.isFinite(x) || !Number.isFinite(y)) return null;
      ctx.font = '600 12.5px "Microsoft YaHei", sans-serif';
      const w = Math.ceil(ctx.measureText(text).width) + 4;
      const h = 16;
      const candidates = [
        [x + radius + 6, y - h / 2],
        [x - radius - w - 6, y - h / 2],
        [x - w / 2, y - radius - h - 4],
        [x - w / 2, y + radius + 4],
      ];
      for (const [cx, cy] of candidates) {
        if (!collide(cx, cy, w, h)) {
          boxes.push([cx, cy, w, h]);
          return {x: cx + 2, y: cy + h / 2, box: [cx, cy, w, h]};
        }
      }
      return null;
    },
  };
}

function hitTestMapAtlasEntity(worldXY, mission, toleranceM = 1.25, mode = 'occupancy') {
  if (!point(worldXY) || !mission?.map_atlas) return null;
  const [wx, wy] = worldXY;
  const atlas = mission.map_atlas;
  const checkLandmarks = () => {
    for (const lm of atlas.landmarks || []) {
      const anchor = lm.anchor;
      const ent = lm.entrance_pose;
      const dAnchor = point(anchor) ? Math.hypot(wx - anchor[0], wy - anchor[1]) : Infinity;
      const dEnt = point(ent) ? Math.hypot(wx - ent[0], wy - ent[1]) : Infinity;
      if (Math.min(dAnchor, dEnt) <= toleranceM) {
        const envTxt = lm.environment === 'outdoor' ? '室外' : '室内';
        const baseTxt = lm.view_count > 0 ? `${lm.view_count} 视角 · 基线 ${number(lm.baseline_m || 0, 2)} m` : '场地登记地标';
        return {
          kind: 'landmark',
          id: lm.id || lm.name,
          label: lm.name,
          xy: point(ent) ? ent.slice(0, 2) : anchor,
          detail: `${envTxt}语义地标「${lm.name}」（${lm.status === 'confirmed' ? '已核验' : '待补扫'} · ${baseTxt}）`,
          commands: lm.status === 'confirmed' ? [`前往${lm.name}`] : [],
        };
      }
    }
    return null;
  };
  const checkAvoid = () => {
    for (const [idx, av] of (atlas.safety_envelope?.avoid_regions || []).entries()) {
      if (point(av.center) && Math.hypot(wx - av.center[0], wy - av.center[1]) <= Math.max(av.radius + 0.35, toleranceM * 0.7)) {
        return {
          kind: 'avoid',
          id: `avoid.${idx + 1}`,
          label: `禁行/暂缓风险区 #${idx + 1}`,
          xy: av.center,
          detail: `禁行掩码区 (${number(av.center[0])}, ${number(av.center[1])}) m · 隔离半径 ${number(av.radius, 2)} m`,
          commands: [],
        };
      }
    }
    return null;
  };
  const checkStructures = () => {
    for (const st of atlas.topology?.structures || []) {
      const b = st.bounds;
      const inBox = Array.isArray(b) && b.length === 4 && wx >= b[0] && wx <= b[2] && wy >= b[1] && wy <= b[3];
      const nearCenter = point(st.center) && Math.hypot(wx - st.center[0], wy - st.center[1]) <= toleranceM * 1.1;
      if (inBox || nearCenter) {
        return {
          kind: 'structure',
          id: st.id,
          label: st.name,
          xy: st.center || [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2],
          loopable: Boolean(st.loopable),
          detail: `建筑拓扑「${st.name}」· ${st.loopable ? '支持 360° 闭合环绕巡检' : '断头路建筑（零误动作环绕拦截）'}`,
          commands: st.loopable
            ? [`顺时针绕着${st.name}转一圈`, `逆时针绕着${st.name}转一圈`]
            : [`顺时针绕着${st.name}转一圈`],
        };
      }
    }
    return null;
  };
  const checkTopoNodes = () => {
    for (const node of atlas.topology?.nodes || []) {
      if (point(node.xy) && Math.hypot(wx - node.xy[0], wy - node.xy[1]) <= Math.min(0.85, toleranceM)) {
        return {
          kind: 'topo_node',
          id: node.id,
          label: node.label,
          xy: node.xy,
          detail: `拓扑节点「${node.label}」(${number(node.xy[0], 1)}, ${number(node.xy[1], 1)}) m`,
          commands: node.is_landmark ? [`前往${node.label}`] : [],
        };
      }
    }
    return null;
  };
  const order = mode === 'topology'
    ? [checkStructures, checkTopoNodes, checkLandmarks, checkAvoid]
    : mode === 'safety_envelope'
      ? [checkAvoid, checkLandmarks, checkTopoNodes, checkStructures]
      : [checkLandmarks, checkAvoid, checkTopoNodes, checkStructures];
  for (const fn of order) {
    const found = fn();
    if (found) return found;
  }
  return null;
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {compactTrailPoints, createLabelPlacer, hitTestMapAtlasEntity};
}

const statuses = {
  STARTING: ['正在准备', 'busy'], QUEUED: ['任务排队', 'busy'], PLANNING: ['正在规划', 'busy'],
  RUNNING: ['执行中', 'busy'], EXPLORING: ['自主探索中', 'busy'], NAVIGATING: ['长程导航中', 'busy'],
  WAITING: ['等候结果', 'busy'], WAITING_OPERATOR: ['等待人工复核', 'warning'],
  SUCCEEDED: ['任务完成', 'good'], COMPLETE: ['任务完成', 'good'], PARTIAL: ['部分覆盖', 'warning'],
  RECOVERY_REQUIRED: ['等待核验停稳', 'warning'], BLOCKED: ['任务受阻·边界上报', 'warning'],
  CANCELED: ['已取消', 'neutral'], FAILED: ['任务失败', 'error'], REJECTED: ['能力边界拦截', 'warning']
};
const phases = {
  starting: '准备观测和机体执行链', admitted: 'Agent 已绑定任务能力', blank_map: '从空白栅格开始',
  empty_map: '从空白栅格开始', observing: '读取最新占用栅格与位姿',
  selecting: '评估可达观察点', exploring: '沿可通行区域推进探索', moving: '机器人执行当前路段',
  refocus: '自主换角度补扫', rescan: '自主换角度补扫', review: '待复核区域已标记',
  waiting_operator: '暂停在当前安全位置', blocked: '任务受阻并保留安全状态',
  resumed: '继续原建图任务', publishing: '保存带版本的地图与标注',
  map_published: '地图和语义已归档', navigation: '使用发布地图走廊接力导航', navigating: '沿校园走廊滚动接力导航',
  dynamic_hold: '保持停驶，等待通道复查', dynamic_recheck: 'Agent 正在复查通道',
  rechecking_clearance: 'Agent 正在复查通道净空',
  dynamic_resumed: '使用原地图继续导航', dynamic_blocked: '持续堵塞，已核验停车',
  complete: '保留地图与停稳记录', arrived: '到达终点停靠位并已核验停稳'
};
const dynamicStates = {
  dynamic_hold: ['动态避障停车', '停车等待', 'warning'],
  dynamic_recheck: ['Agent 复查通道', '复查中', 'warning'],
  dynamic_resumed: ['继续原导航', '已续跑', 'good'],
  dynamic_blocked: ['通道持续堵塞', '已停车', 'warning']
};
const surfaceNames = {
  paved: ['铺装主步道', 'good'],
  indoor: ['室内走廊', 'good'],
  survey_footpath: ['街口测绘步道', 'good'],
  gravel: ['林带砾石道', 'warning'],
  curb_step: ['台阶路缘区', 'warning'],
};
const plannerLabels = {
  local: '本地确定性规则',
  'http-planner': '外部规划适配器',
  map_import: '站点地图预置',
};
const eventNames = {
  'task.created': '接收自然语言任务', 'agent.dispatched': 'Agent 派发能力',
  'exploration.started': '开始自主探索', 'exploration.blank_map': '初始化空白地图',
  'exploration.frontier': '选择可达前沿', 'exploration.dispatch': '执行短程目标',
  'exploration.receipt': '已核验到点', 'exploration.coverage': '更新观测覆盖',
  'exploration.refocus': '自主换角度补扫', 'exploration.anomaly': '发现观测异常',
  'exploration.intervention': '请求人工复核', 'exploration.resumed': '继续原任务',
  'exploration.published': '发布地图版本', 'semantic.confirmed': '确认语义地点',
  'navigation.route': '基于已发布地图规划', 'navigation.arrived': '核验到点和停稳'
};
Object.assign(eventNames, {
  task_admitted: '接收并绑定自然语言任务', empty_map: '初始化空白地图', observed: '更新观测覆盖', frontier_selected: '选择可达前沿',
  alternate_view: '自主换角度补扫', anomaly: '发现观测异常', intervention_requested: '请求人工复核',
  resumed: '继续原任务', semantic_confirmed: '确认语义地点', publishing: '发布地图版本',
  destination_resolved: '核对全链路目标停靠位', route_planned: '生成走廊准入接力路线',
  motion_verified: '机体核验路段停稳', stop_arrived: '核验到达途经站点', stop_requested: '按原操作请求安全停车',
  motion_rejected: '底盘门禁拒绝本段移动', obstacle: '观测到障碍', finished: '收到任务终态',
  semantic_candidate: '发现候选门牌', refocus_unavailable: '没有安全的替代观察点', anomaly_resolved: '新观测解除疑问'
});
for (const [kind, [label]] of Object.entries(dynamicStates)) eventNames[kind] = label;
const pendingStates = new Set(['PLANNING', 'STARTING', 'QUEUED', 'RUNNING', 'EXPLORING', 'NAVIGATING',
  'WAITING', 'WAITING_OPERATOR', 'RECOVERY_REQUIRED']);
const currentId = typeof location !== 'undefined' ? new URL(location.href).searchParams.get('task_id') : null;
let requested = currentId || '';
let pending = null;
let knownTasks = [];
let displayed = null;
let draft = null;
let connected = false;
let submitting = false;
let deciding = false;
let reading = false;
let local = typeof location !== 'undefined' ? new URL(location.href).searchParams.get('view') !== 'global' : true;
let campus3d = false;
let viewChosen = typeof location !== 'undefined' ? new URL(location.href).searchParams.has('view') : false;
let mapLayerMode = 'occupancy';
var atlasMap = 'occupancy';
let previewLocomotion = null;
let envelopeProbeRadiusM = 0.55;
let orthophotoAlpha = 0.25;
let hoverWorldXY = null;
let selectedAtlasEntity = null;
var followGlobal = false;

function activeGridOpacity(defaultAlpha = 1) {
  if (atlasMap === 'orthophoto') return orthophotoAlpha;
  if (atlasMap === 'landmarks' || atlasMap === 'topology') return Math.min(defaultAlpha, 0.78);
  return defaultAlpha;
}

const atlasModeDescriptions = {
  occupancy: '① 2D 占据几何图：移动光标测量到最近障碍物的实时激光净距探针，点击栅格检视占据证据。',
  landmarks: '② 多视角语义地标图：展示多视角相机视线扇区与可停靠入口朝向箭头，点击任意地标可一键填入导航指令。',
  safety_envelope: '③ 安全包络与标定溯源图：渲染净距热力场与禁行圆域，移动鼠标实时试摆 LingAo 车身双环碰撞包络。',
  roam: '④ ROAM 四通道语义代价图：支持风险/偏好/台阶越障子层与「轮式 LingAo ↔ 四足 Go1」实时越障仿真切换。',
  orthophoto: '⑤ 真彩正射与三维点云层：拖动叠透率滑块丝滑对比真彩地表纹理与语义栅格配准，或切换局部三维高度点。',
  topology: '⑥ 拓扑路网与建筑环绕图：直观呈现大模型推理所用的路面边与建筑轮廓，点击建筑或节点即可一键生成绕楼/前往指令。',
};
const campus = typeof createCampusAtlas === 'function' ? createCampusAtlas(() => paintMap(displayed)) : null;
let renderKey = '';
let anomalyKey = '';
let recoveryKey = '';
let semanticKey = '';
let boundaryKey = '';
let lhKey = '';
let agentState = null;
const trails = new Map();

const show = (id, text) => { const node = el(id); if (node) node.textContent = text; };

async function api(path, body) {
  const signal = AbortSignal.timeout(5500);
  const response = await fetch(path, body ? {
    method: 'POST', signal, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  } : {cache: 'no-store', signal});
  let data;
  try { data = await response.json(); }
  catch { throw new Error(`无法读取服务回执 · HTTP ${response.status}`); }
  if (!response.ok) throw new Error(data.error?.message || data.error || data.detail || data.code || `HTTP ${response.status}`);
  return data;
}

function selectTask(id) {
  requested = id || '';
  pending = null;
  agentState = null;
  const next = new URL(location.href);
  if (requested) next.searchParams.set('task_id', requested);
  else next.searchParams.delete('task_id');
  history.replaceState(null, '', next);
  if (displayed?.id !== requested) paint(null);
}

function updateControls() {
  const active = knownTasks.some(task => pendingStates.has(String(task.status || '').toUpperCase())) ||
    pendingStates.has(String(displayed?.status || '').toUpperCase()) ||
    pendingStates.has(String(agentState?.state || '').toUpperCase());
  el('submit-task').disabled = !connected || submitting || active || Boolean(pending && pending.id === requested);
  for (const button of el('intervention-actions').querySelectorAll('button')) {
    button.disabled = !connected || deciding;
  }
}

function updateTasks() {
  const choices = new Map(knownTasks.filter(row => typeof row.id === 'string').map(row => [row.id, row]));
  if (pending) choices.set(pending.id, pending);
  if (agentState?.id && !choices.has(agentState.id)) choices.set(agentState.id, {id: agentState.id, text: agentState.text, status: agentState.state});
  if (displayed?.id && !choices.has(displayed.id)) choices.set(displayed.id, displayed);
  const selected = requested || displayed?.id;
  const select = el('task-select');
  const key = JSON.stringify([...choices].map(([id, row]) => [id, row.text]));
  if (select.dataset.key !== key) {
    select.replaceChildren(...[...choices.values()].map(row => {
      const option = document.createElement('option');
      option.value = row.id;
      option.textContent = row.text || row.id;
      return option;
    }));
    select.dataset.key = key;
  }
  select.hidden = choices.size < 2;
  if (choices.has(selected)) select.value = selected;
}

function paintEvents(mission) {
  const events = Array.isArray(mission?.events) ? mission.events : [];
  const runs = [];
  for (const event of events) {
    const previous = runs.at(-1);
    const sameObstacle = event.kind === 'obstacle' && previous?.kind === event.kind &&
      previous?.detail === event.detail && previous?.data?.operation_id === event.data?.operation_id;
    if (sameObstacle) runs[runs.length - 1] = {...event, repeats: (previous.repeats || 1) + 1};
    else runs.push(event);
  }
  const newest = runs.slice(-50).reverse();
  const signature = JSON.stringify([mission?.id, ...newest]);
  if (renderKey === signature) return;
  renderKey = signature;
  const entries = newest.map(event => {
    const li = document.createElement('li');
    li.dataset.kind = event.kind || '';
    li.dataset.seq = event.seq ?? '';
    const tone = Object.hasOwn(dynamicStates, event.kind) ? dynamicStates[event.kind][2] :
      /refocus|review|wait|anomal|interven|block|retry|fault|obstacle|stop_requested|motion_rejected/i.test(event.kind) ? 'warning' : '';
    if (tone) li.dataset.tone = tone;
    const time = document.createElement('time');
    time.textContent = timestamp(event.stamp ?? event.timestamp ?? event.utc);
    const strong = document.createElement('strong');
    strong.textContent = event.label || eventNames[event.kind] || event.detail || event.kind || '任务更新';
    li.append(time, strong);
    if (event.detail && event.detail !== strong.textContent) {
      const detail = document.createElement('p');
      detail.textContent = event.repeats ? `${event.detail} · ${event.repeats} 次观测` : event.detail;
      li.append(detail);
    }
    return li;
  });
  if (!entries.length) {
    const placeholder = document.createElement('p');
    placeholder.className = 'subdued';
    placeholder.textContent = '等待任务证据';
    entries.push(placeholder);
  }
  el('events').replaceChildren(...entries);
  show('trace-info', events.length ? `${events.length} 条执行记录 · 最新在上` : '等待任务事件');
  show('event-details', events.length ? JSON.stringify(newest.slice(0, 12), null, 2) : '—');
}

function paintBoundaryDiagnosis(mission) {
  const panel = el('boundary-panel');
  if (!panel) return;
  let diag = mission?.diagnosis || null;
  if (!diag && !mission && agentState && ['REJECTED', 'FAILED', 'BLOCKED'].includes(String(agentState.state || '').toUpperCase())) {
    const errMsg = agentState.error?.message || agentState.detail || '当前请求超出已登记工具或能力边界';
    diag = {
      severity: 'warning',
      boundary_kind: 'capability_boundary',
      title: '任务边界上报：Agent 能力目录准入拦截（零误动作）',
      summary: errMsg,
      system_state: {
        pose: '保持原位静止',
        speed: '0.00 m/s',
        locomotion: 'LingAo LAUGV-50C · 4WD 轮式差速',
        distance_traveled_m: 0,
        stops_progress: '0 / 0',
        map_revision: '—',
      },
      suggestions: [
        '未向底盘下发任何运动副作用；请核对指令是否属于当前站点已授权的导航或探索能力',
        '若需跨能力扩展（如新增传感器算子或只读工具），请走受管插件设计/审批流水线后再下发',
      ],
      candidate_commands: [],
    };
  }
  panel.hidden = !diag;
  if (!diag) {
    boundaryKey = '';
    delete panel.dataset.boundaryKind;
    return;
  }
  const sig = JSON.stringify([mission?.id || agentState?.id, diag]);
  if (sig === boundaryKey) return;
  boundaryKey = sig;
  panel.dataset.severity = diag.severity || 'warning';
  panel.dataset.boundaryKind = diag.boundary_kind || 'boundary';
  show('boundary-title', diag.title || '系统状态与任务边界上报');
  const badge = el('boundary-badge');
  badge.dataset.tone = diag.severity === 'error' ? 'error' : 'warning';
  const badgeLabels = {
    ambiguous_place: '零误动作 · 歧义拦截',
    unknown_place: '零误动作 · 未知地点',
    unknown_structure: '零误动作 · 未知建筑',
    gnss_off_network: '零误动作 · GPS 偏离路网',
    localization_unaligned: '零误动作 · 定位待收敛',
    locomotion_terrain_boundary: '零误动作 · 地形边界',
    topology_loop_disconnected: '零误动作 · 拓扑断环拦截',
    topology_llm_rejected: '零误动作 · 环绕校验拒绝',
    capability_boundary: '零误动作 · 能力边界',
    dynamic_obstacle_hold: '安全刹停 · 净空复查',
    stop_verification_required: '物理门禁 · 待核停稳',
    operator_review_required: '暂停等待 · 人工决策',
    sensor_freshness_boundary: '安全停车 · 观测门禁',
  };
  badge.textContent = badgeLabels[diag.boundary_kind] || '任务边界上报';
  show('boundary-summary', diag.summary || '');
  const st = diag.system_state || {};
  const stateRows = [
    ['当前位姿', st.pose || '—'],
    ['当前车速', st.speed || '未知'],
    ['底盘构型', st.locomotion || '—'],
    ['累计实走', Number.isFinite(st.distance_traveled_m) ? `${number(st.distance_traveled_m, 2)} m` : '—'],
    ['巡航站点', st.stops_progress || '—'],
    ['地图版本', st.map_revision || '—'],
  ];
  el('boundary-state').replaceChildren(...stateRows.map(([k, v]) => {
    const div = document.createElement('div');
    const dt = document.createElement('dt'); dt.textContent = k;
    const dd = document.createElement('dd'); dd.textContent = v;
    div.append(dt, dd);
    return div;
  }));
  const sugs = Array.isArray(diag.suggestions) ? diag.suggestions : [];
  el('boundary-suggestions').replaceChildren(...sugs.map(text => {
    const li = document.createElement('li');
    li.textContent = text;
    return li;
  }));
  const cands = Array.isArray(diag.candidate_commands) ? diag.candidate_commands : [];
  const candWrap = el('boundary-candidates');
  candWrap.hidden = !cands.length;
  candWrap.replaceChildren(...cands.map(cmd => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = `改发：${cmd}`;
    btn.onclick = () => {
      el('task-text').value = cmd;
      el('task-text').focus();
    };
    return btn;
  }));
}

function paintLongHorizon(mission) {
  const panel = el('long-horizon-panel');
  if (!panel) return;
  const lh = mission?.long_horizon;
  panel.hidden = !lh;
  if (!lh) { lhKey = ''; return; }
  const sig = JSON.stringify([mission?.id, mission?.status, lh]);
  if (sig === lhKey) return;
  lhKey = sig;
  const [surfLabel, surfTone] = surfaceNames[lh.current_surface] || [lh.current_surface || '铺装步道', 'good'];
  show('lh-chassis', `${lh.locomotion_label || 'LingAo LAUGV-50C'} · 离地 ${Math.round((lh.ground_clearance_m || 0.057) * 1000)}mm · 四足可扩展`);
  const sBadge = el('lh-surface-badge');
  sBadge.textContent = surfLabel;
  sBadge.dataset.tone = surfTone;
  const pct = Number.isFinite(lh.progress_pct) ? Math.max(0, Math.min(100, lh.progress_pct)) : 0;
  show('lh-progress-pct', `${number(pct, 1)}%`);
  el('lh-progress-fill').style.width = `${pct}%`;
  show('lh-progress-label', mission?.kind === 'map_import' ? '全域路网就绪（支持单次数百米多站巡航）' : '长程巡航总进度');
  const pSource = plannerLabels[lh.planner_source] || (typeof lh.planner_source === 'string' && lh.planner_source.startsWith('ollama/') ? `本地模型 ${lh.planner_source.slice(7)}` : lh.planner_source || '本地规则');
  const metrics = [
    ['累计实走里程', `${number(lh.distance_traveled_m || 0, 2)} m`],
    ['规划总程 / 剩余', lh.planned_total_m > 0 ? `${number(lh.planned_total_m, 1)} m / 剩 ${number(lh.remaining_m || 0, 1)} m` : '—'],
    ['持续运行耗时', formatDuration(lh.elapsed_s || 0)],
    ['已核验走廊段', `${lh.completed_legs || 0} 段` + (lh.remaining_legs > 0 ? ` · 待走 ${lh.remaining_legs} 段` : '')],
    ['越障准入门限', `steppable ≥ ${number(lh.min_steppable ?? 0.70, 2)}`],
    ['任务规划来源', pSource],
  ];
  const loc = lh.localization || mission?.localization;
  if (loc && typeof loc === 'object') {
    const slamTag = loc.slam_backend && loc.slam_backend !== 'auto' ? String(loc.slam_backend).toUpperCase() : 'SLAM';
    const modeNames = {
      RTK_FIXED: `RTK FIXED + ${slamTag} 紧对齐`,
      RTK_FLOAT_HOLD: `RTK FLOAT · ${slamTag} 平滑保持`,
      INDOOR_ODOM_HOLD: `室内无GPS · ${slamTag} 零跳变保持`,
      INDOOR_LIVO_HOLD: `室内无GPS · ${slamTag} 零跳变保持`,
      RTK_ALIGNING_YAW: '单天线轨迹航向解算中',
      PRIOR_ALIGNED: `先验点云 + ${slamTag} 已对齐`,
      UNALIGNED: '待全局重定位收敛',
    };
    const driftTxt = Number.isFinite(loc.drift_correction_m) ? ` · 纠偏 ${number(loc.drift_correction_m, 2)}m` : '';
    metrics.push(['定位融合状态', `${modeNames[loc.mode] || loc.mode || slamTag}${driftTxt}`]);
    if (loc.slam_backend && loc.slam_backend !== 'auto') {
      metrics.push(['里程计 / SLAM 后端', String(loc.slam_backend)]);
    }
    if (loc.sensors?.front_mid360 && loc.sensors?.rear_mid360) {
      metrics.push(['双雷达非对称分工', '前MID360(+40°)+D435建图 · 后MID360仅避障']);
    }
  }
  const topo = lh.topology_plan || mission?.topology_plan;
  if (topo && typeof topo === 'object') {
    const wNames = {
      clockwise: '顺时针闭环',
      counter_clockwise: '逆时针闭环',
      auto: '区域全覆盖遍历',
    };
    const engTxt = topo.llm_verified ? `LLM 核验通过 (${topo.engine})` : (topo.engine || '确定性拓扑图');
    const areaTxt = topo.enclosed_area_m2 > 0
      ? `${wNames[topo.winding] || topo.winding} · ${number(topo.winding_deg || 0, 0)}° · 包围 ${number(topo.enclosed_area_m2, 0)} m²`
      : (wNames[topo.winding] || '全站点遍历');
    metrics.push(['拓扑推理引擎', engTxt]);
    metrics.push(['环路几何核验', areaTxt]);
    if (topo.rationale) {
      metrics.push(['拓扑推理依据', topo.rationale]);
    }
  }
  el('lh-metrics').replaceChildren(...metrics.map(([k, v]) => {
    const div = document.createElement('div');
    const dt = document.createElement('dt'); dt.textContent = k;
    const dd = document.createElement('dd'); dd.textContent = v;
    div.append(dt, dd);
    return div;
  }));
  const stops = Array.isArray(lh.tour_stops) ? lh.tour_stops : [];
  const list = el('tour-stops-list');
  list.hidden = stops.length === 0;
  const statusMap = {arrived: '已到点 ✓', active: '当前前往 →', pending: '待前往', blocked: '边界拦截 ✕'};
  list.replaceChildren(...stops.map((st, idx) => {
    const li = document.createElement('li');
    li.dataset.stopStatus = st.status || 'pending';
    const left = document.createElement('span');
    const badgeIdx = document.createElement('span');
    badgeIdx.className = 'tour-stop-idx';
    badgeIdx.textContent = String(st.index || idx + 1);
    left.append(badgeIdx, document.createTextNode(st.name || st.query || `站点 ${idx + 1}`));
    const right = document.createElement('span');
    right.className = 'tour-stop-meta';
    right.textContent = statusMap[st.status] || st.status || '';
    li.append(left, right);
    return li;
  }));
}

function paintIntervention(mission) {
  const anomaly = mission?.anomaly;
  const actions = (Array.isArray(anomaly?.actions) ? anomaly.actions : [])
    .filter(item => item?.id === 'skip' || item?.id === 'retry');
  const waiting = actions.length > 0 &&
    !/resolved|dismissed|skipped|closed/i.test(anomaly.status || '') && Boolean(mission.id && anomaly.id);
  el('intervention').hidden = !waiting;
  if (!waiting) { anomalyKey = ''; return; }
  show('anomaly-detail', anomaly.reason || '等待人工选择处理方式');
  show('anomaly-position', pair(anomaly.xy));
  const key = JSON.stringify([mission.id, anomaly.id, actions]);
  if (key === anomalyKey) return;
  anomalyKey = key;
  show('decision-status', '');
  el('intervention-actions').replaceChildren(...actions.map(action => {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.decision = action.id;
    button.textContent = action.label || ({skip: '保留未知，继续任务', retry: '再次补扫'})[action.id];
    button.onclick = () => decide(mission.id, anomaly.id, action.id);
    return button;
  }));
}

const environmentNames = {indoor:'室内', outdoor:'室外', transition:'室内外过渡区'};

function poseZone(mission) {
  const scene = mission?.scene_geometry, pose = mission?.pose, ref = mission?.map_ref;
  if (!ref?.revision || scene?.map_ref?.id !== ref.id || scene?.map_ref?.revision !== ref.revision ||
      !pose || pose.frame !== ref.frame || scene.frame !== pose.frame || !point(xy(pose)) ||
      !Array.isArray(scene.zones)) return '';
  const matches = scene.zones.filter(zone => {
    const b = zone?.bounds;
    return Array.isArray(b) && b.length===4 && b.every(Number.isFinite) &&
      pose.x>=b[0] && pose.y>=b[1] && pose.x<b[2] && pose.y<b[3];
  });
  if (!matches.length) return '';
  const chosen = matches.sort((a, b) => ((a.bounds[2] - a.bounds[0]) * (a.bounds[3] - a.bounds[1])) - ((b.bounds[2] - b.bounds[0]) * (b.bounds[3] - b.bounds[1])))[0];
  return [environmentNames[chosen.kind], chosen.label].filter(Boolean).join(' · ');
}

function paintDestination(mission) {
  const data = mission?.destination;
  const panel = el('destination-panel');
  panel.hidden = !data?.state;
  if (panel.hidden) return;
  const states = {resolved:'已确认', ambiguous:'需要区分地点', unknown:'未找到地点',
    unconfirmed:'地点待核验', unavailable:'地点暂不可用'};
  show('destination-state', states[data.state] || '等待核验');
  el('destination-state').dataset.tone = data.state === 'resolved' ? 'good' : 'warning';
  const sources = {simulation_layout_node:'校园布局登记', simulation_site_annotation:'仿真场地标注',
    gazebo_rgbd_fiducial:'仿真 RGB-D 标记观测'};
  const location = place => [environmentNames[place.environment], place.zone_label].filter(Boolean).join(' · ');
  show('destination-name', data.state === 'resolved' ? data.name : data.query);
  const messages = {ambiguous:'请在指令中补充区域或使用完整地点名。', unknown:'此地图尚未登记该地点。',
    unconfirmed:'需要核实地点和停靠位后才能规划。', unavailable:'当前地图或定位证据不足，无法确认停靠位。'};
  const details = [location(data), sources[data.source_kind] || data.source_kind,
    point(data.entrance_pose) && '停靠位 '+pair(data.entrance_pose)];
  show('destination-detail', data.state==='resolved' ? details.filter(Boolean).join(' · ') : messages[data.state] || '');
  const choices = Array.isArray(data.candidates) && data.state==='ambiguous' ? data.candidates : [];
  const list = el('destination-choices');
  list.hidden = !choices.length;
  const labels = choices.map(place => [place.name,location(place)].filter(Boolean).join(' · '));
  const key = JSON.stringify(labels);
  if (list.dataset.key!==key) {
    list.replaceChildren(...labels.map(label => {
      const item=document.createElement('li'); item.textContent=label; return item;
    }));
    list.dataset.key=key;
  }
}

function paintDynamicRecovery(mission) {
  const card = el('dynamic-recovery');
  const event = mission?.kind === 'navigate' && Array.isArray(mission.events) &&
    mission.events.findLast(item => Object.hasOwn(dynamicStates, item.kind));
  card.hidden = !event;
  if (!event) {
    recoveryKey = '';
    delete card.dataset.kind;
    return;
  }
  const key = JSON.stringify([mission.id, mission.map_ref, event]);
  if (key === recoveryKey) return;
  recoveryKey = key;
  const [label, state, tone] = dynamicStates[event.kind];
  const data = event.data || {};
  card.dataset.kind = event.kind;
  card.dataset.seq = event.seq ?? '';
  card.dataset.tone = tone;
  el('dynamic-state').dataset.tone = tone;
  show('dynamic-state', state);
  show('dynamic-detail', event.detail || label);
  const revision = mission.map_ref?.revision;
  const facts = [
    ['原导航', mission.operation_id, mission.operation_id],
    ['固定地图版本', typeof revision === 'string' ? revision.slice(0, 12) : '', revision],
    ['执行路段', data.operation_id, data.operation_id],
    ['网关实例', typeof data.gateway_boot_id === 'string' ? data.gateway_boot_id.slice(0, 12) : '', data.gateway_boot_id],
    ['通道净距', Number.isFinite(data.clearance_m) ? `${number(data.clearance_m, 3)} m` : ''],
    ['要求净距', Number.isFinite(data.required_clearance_m) ? `${number(data.required_clearance_m, 3)} m` : ''],
    ['连续清空采样', Number.isInteger(data.clear_samples) ? [data.clear_samples, data.required_samples].filter(Number.isInteger).join(' / ') : '']
  ];
  el('dynamic-facts').replaceChildren(...facts.filter(([, value]) => value).map(([name, value, full]) => {
    const row = document.createElement('div');
    const title = document.createElement('dt');
    const evidence = document.createElement('dd');
    title.textContent = name;
    evidence.textContent = value;
    if (full) evidence.title = full;
    row.append(title, evidence);
    return row;
  }));
}

function drawTrail(mission) {
  const position = xy(mission?.pose);
  if (!mission?.id || !point(position)) return [];
  if (!trails.has(mission.id)) {
    if (trails.size >= 16) trails.delete(trails.keys().next().value);
    trails.set(mission.id, []);
  }
  return compactTrailPoints(trails.get(mission.id), position, 2400);
}

function mapGeometry(grid) {
  if (!grid || !Number.isInteger(grid.width) || !Number.isInteger(grid.height) ||
      grid.width <= 0 || grid.height <= 0 || grid.width * grid.height > 262144 ||
      !Array.isArray(grid.cells) || grid.cells.length !== grid.width * grid.height ||
      !Number.isFinite(grid.resolution) || grid.resolution <= 0) return null;
  const origin = Array.isArray(grid.origin) ? grid.origin : [grid.origin_x, grid.origin_y, grid.origin_yaw || 0];
  if (origin.length < 3 || !origin.every(Number.isFinite)) return null;
  const [x, y, yaw] = origin;
  const cos = Math.cos(yaw);
  const sin = Math.sin(yaw);
  return {
    toWorld: (u, v) => [x + grid.resolution * (cos * u - sin * v), y + grid.resolution * (sin * u + cos * v)],
    toGrid: ([px, py]) => [(cos * (px - x) + sin * (py - y)) / grid.resolution,
      (-sin * (px - x) + cos * (py - y)) / grid.resolution]
  };
}

function pathLine(ctx, points, project, color, width, dash = []) {
  const path = (Array.isArray(points) ? points : []).filter(point);
  if (path.length < 2) return;
  ctx.beginPath();
  path.forEach((pointValue, index) => {
    const [x, y] = project(pointValue);
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.lineWidth = width;
  ctx.strokeStyle = color;
  ctx.lineJoin = ctx.lineCap = 'round';
  ctx.setLineDash(dash);
  ctx.stroke();
  ctx.setLineDash([]);
}

function routeLine(ctx, curve, frame, project) {
  if (!curve || curve.frame !== frame || !point(curve.start) ||
      !Array.isArray(curve.segments) || !curve.segments.length ||
      !curve.segments.every(segment => point(segment?.end) &&
        (segment.control === undefined || point(segment.control)))) return false;

  ctx.beginPath();
  ctx.moveTo(...project(curve.start));
  for (const segment of curve.segments) {
    const end = project(segment.end);
    if (segment.control) ctx.quadraticCurveTo(...project(segment.control), ...end);
    else ctx.lineTo(...end);
  }
  ctx.strokeStyle = '#a5f1b8';
  ctx.lineWidth = 3;
  ctx.lineJoin = ctx.lineCap = 'round';
  ctx.stroke();
  return true;
}

function referencePath(mission) {
  const frame = mission.grid.frame;
  const previous = mission.last_navigation_path;
  const archived = mission.kind === 'navigate' && previous?.frame === frame &&
    typeof previous.operation_id === 'string' && Array.isArray(previous.points) && previous.points.length > 1 &&
    (!mission.path?.length || ['RECHECKING_CLEARANCE', 'DYNAMIC_HOLD', 'DYNAMIC_RECHECK'].includes(mission.phase));
  const points=archived ? previous.points : mission.path;
  return {archived,points:Array.isArray(points)?points:[]};
}

function globalNavigationPath(mission,plan) {
  const ref=mission?.map_ref, binding=plan?.map_ref;
  if(mission?.kind!=='navigate' || !ref?.digest || !ref.id || !ref.revision || !ref.frame || !binding ||
     typeof plan.operation_id!=='string' || !plan.operation_id.startsWith(mission.id+'/') ||
     plan.frame!==ref.frame || plan.frame!==mission.grid?.frame ||
     !['id','revision','digest','frame'].every(key=>binding[key]===ref[key]) ||
     !Array.isArray(plan.points) || plan.points.length<2 ||
     !plan.points.every(p=>point(p) && p.length===2))return null;
  return plan.points;
}

function campusRouteLayers(mission) {
  const first=globalNavigationPath(mission,mission?.initial_global_path);
  const latest=globalNavigationPath(mission,mission?.global_path);
  const live=mission?.status==='RUNNING';
  const current=live ? latest || first : first || latest;
  return {current,first,
    original:live && first && latest && mission.initial_global_path.operation_id!==mission.global_path.operation_id ? first : null,
    leg:live && mission.phase==='NAVIGATING' && mission.path?.length>1 ? mission.path : null,
    title:!live && first ? '出发时的全局规划' : '全局规划路线'};
}

function paintReferenceLine(ctx, mission, project, globalView=false) {
  const frame = mission.grid.frame;
  const {archived,points} = referencePath(mission);
  const layers=globalView && campusRouteLayers(mission);
  if(layers?.current){
    el('initial-legend').hidden=!layers.original;
    el('leg-legend').hidden=!layers.leg;
    el('route-legend').hidden=false;
    show('route-legend',layers.title);
    if(layers.original)pathLine(ctx,layers.original,project,'#a7c99d',3,[7,5]);
    pathLine(ctx,layers.current,project,'#a5f1b8',4.5);
    if(layers.leg)pathLine(ctx,layers.leg,project,'#f6b36e',2.8);
    return;
  }
  el('leg-legend').hidden=true;
  show('route-legend', archived ? '上次派发路线 · 历史参考' : '规划参考线');
  el('route-legend').hidden = !archived && !(mission.route_curve?.frame===frame && mission.route_curve.segments?.length) &&
    !(Array.isArray(mission.path) && mission.path.length>1);
  if (archived) pathLine(ctx,points,project,'#a7c99d',2.5,[9,6]);
  else if (!routeLine(ctx,mission.route_curve,frame,project)) pathLine(ctx,mission.path,project,'#a5f1b8',3);
}

function marker(ctx, position, project, {color, radius = 6, label = '', dashed = false, yaw, rightEdge = ctx.canvas.clientWidth, placer = null}) {
  if (!point(position)) return;
  const [x, y] = project(position);
  if (placer) placer.reserveDot(x, y, radius);
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.fillStyle = '#0f2118';
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  if (dashed) ctx.setLineDash([4, 3]);
  else ctx.fill();
  ctx.stroke();
  ctx.setLineDash([]);
  if (Number.isFinite(yaw)) {
    const front = [x + 17 * Math.cos(yaw), y - 17 * Math.sin(yaw)];
    pathLine(ctx, [[x, y], front], p => p, color, 2);
  }
  if (label) {
    if (placer) {
      const placed = placer.place(x, y, radius, label);
      if (!placed) return;
      ctx.font = '600 12.5px "Microsoft YaHei", sans-serif';
      ctx.textBaseline = 'middle';
      ctx.strokeStyle = '#0a1813';
      ctx.lineWidth = 4;
      ctx.strokeText(label, placed.x, placed.y);
      ctx.fillStyle = color;
      ctx.fillText(label, placed.x, placed.y);
      return;
    }
    ctx.font = '600 13px "Microsoft YaHei", sans-serif';
    ctx.textBaseline = 'middle';
    const textWidth = ctx.measureText(label).width;
    const beside = x + radius + 6;
    const left = beside + textWidth < rightEdge - 6 ? beside : x - radius - textWidth - 6;
    ctx.strokeStyle = '#0a1813';
    ctx.lineWidth = 4;
    ctx.strokeText(label, left, y);
    ctx.fillStyle = color;
    ctx.fillText(label, left, y);
  }
}

function paintMap(mission) {
  const canvas = el('map');
  el('route-inset').hidden=true;
  el('leg-legend').hidden=true;
  el('initial-legend').hidden=true;
  const pack = campus.prepare(mission);
  if (!viewChosen && campus.info) local=false;
  const model=el('campus-model');
  el('view-campus-3d').hidden=!pack;
  el('view-task').hidden=local || !pack || !campus.registered || !validBounds(missionFocusBounds(mission));
  const followBtn = el('view-follow');
  if (followBtn) {
    followBtn.hidden = local || campus3d || !pack;
    followBtn.setAttribute('aria-pressed', String(followGlobal));
  }
  el('campus-caption').hidden=!pack || local;
  if(pack && !local){
    const [a,b,c,d]=pack.bounds;
    show('campus-extent',`全校 ${c-a} × ${d-b} m · ${campus.registered?'任务地图已对齐':'仅场景底图'}`);
  }
  model.hidden=!campus3d;
  canvas.hidden=campus3d;
  canvas.dataset.view = local ? 'local' : 'global';
  el('view-global').setAttribute('aria-pressed', String(!local && !campus3d));
  el('view-campus-3d').setAttribute('aria-pressed',String(campus3d));
  el('view-local').setAttribute('aria-pressed', String(local));
  const rotate=el('view-rotate');
  rotate.hidden=!local;
  document.querySelector('.map-panel h2').textContent=campus3d?'校园三维场景':local?'局部三维感知':campus.info?'全局校园地图':'任务占用地图';
  if(campus3d && pack){
    el('local-hud').hidden=el('map-empty').hidden=true;
    el('local-hint').hidden=false;
    show('local-hint','拖动旋转 · 右拖平移 · 滚轮缩放');
    campus.model(model,mission,pack);
    return;
  }
  for(const k of ['atlasKey','atlasBounds','overlayRegistered','siteOrientation'])delete canvas.dataset[k];
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (canvas.width !== Math.round(width * dpr)) canvas.width = Math.round(width * dpr);
  if (canvas.height !== Math.round(height * dpr)) canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#0b1813';
  ctx.fillRect(0, 0, width, height);
  const grid = mission?.grid;
  const transform = mapGeometry(grid);
  el('local-hud').hidden = !local || !transform;
  el('local-hint').hidden = !transform;
  el('view-reset').disabled = rotate.disabled = !transform;
  const rotating = local && rotate.getAttribute('aria-pressed')==='true';
  const touch = window.matchMedia('(pointer: coarse)').matches;
  const dragHint = rotating ? '拖动旋转' : local && !touch ? '左拖平移 · 右拖旋转' : '拖动平移';
  let focusHint = '';
  if (local && cameras.local.center) focusHint = '自由视角 · ';
  else if (local && mission?.pose && mission.pose.frame===grid?.frame && point(xy(mission.pose))) focusHint = '跟随小车 · ';
  else if (!local && followGlobal) focusHint = '全局跟车 · ';
  show('local-hint', focusHint + dragHint + (touch ? ' · 双指缩放' : ' · 滚轮缩放'));
  if (!local || !transform) {
    for (const key of ['depthPoints','scanPoints','sceneFeatures','observationStamp']) delete canvas.dataset[key];
  }
  const draftEmpty = mission?.coverage?.known === 0;
  if(!local && pack && width && height){
    const aligned=campus.registered && transform;
    el('local-hud').hidden=el('map-empty').hidden=true;
    el('local-hint').hidden=false;
    el('view-reset').disabled=false;
    if(!aligned)el('route-legend').hidden=true;
    drawCampusAtlas(ctx,width,height,pack,aligned?mission:null,aligned?transform:null);
    return;
  }
  if(!local && campus.info && !pack && !transform){
    el('map-empty').hidden=false; show('map-empty','正在读取完整校园纹理');return;
  }
  el('map-empty').hidden = Boolean(transform && !draftEmpty);
  show('map-empty', mission ? (draftEmpty ? '空图 · 等待首帧传感器观测' : '等待有效地图观测') : '等待探索任务开始');
  if (!transform || width<=0 || height<=0) {
    cameraView=null;
    for (const key of ['cameraX','cameraY','cameraYaw','cameraTilt','cameraZoom']) delete canvas.dataset[key];
    el('route-legend').hidden=true;
    return;
  }
  if (local) {
    canvas.dataset.layerMode = mapLayerMode;
    canvas.dataset.atlasMap = atlasMap;
    renderLocalMap(ctx, width, height, mission, transform, gridTiles(grid, mission?.semantic_costmap, mapLayerMode, {
      previewLocomotion,
      envelopeRadiusM: envelopeProbeRadiusM,
    }));
    return;
  }
  const bounds = mission.bounds || mission.roi;
  const cellMin = Infinity;
  let limits = [cellMin, cellMin, -cellMin, -cellMin];
  const include = ([x, y]) => {
    limits = [Math.min(limits[0], x), Math.min(limits[1], y), Math.max(limits[2], x), Math.max(limits[3], y)];
  };
  if (Array.isArray(bounds) && bounds.length === 4 && bounds.every(Number.isFinite) &&
      bounds[0] < bounds[2] && bounds[1] < bounds[3]) {
    limits = bounds.slice();
  } else {
    [transform.toWorld(0, 0), transform.toWorld(grid.width, 0),
      transform.toWorld(grid.width, grid.height), transform.toWorld(0, grid.height)].forEach(include);
  }
  const [x0, y0, x1, y1] = limits;
  const baseScale = Math.min((width - 48) / (x1 - x0), (height - 48) / (y1 - y0));
  if (!Number.isFinite(baseScale) || baseScale <= 0) { cameraView=null; return; }
  const {scale,project} = setCameraView(canvas,'global',[(x0+x1)/2,(y0+y1)/2],baseScale,
    ([x,y])=>[clampCamera(x,x0,x1),clampCamera(y,y0,y1)]);
  ctx.save();
  const viewport = project([x0, y1]);
  ctx.beginPath();
  ctx.rect(viewport[0], viewport[1], (x1 - x0) * scale, (y1 - y0) * scale);
  ctx.clip();
  paintTaskOverlay(ctx,mission,transform,project,scale,project([x1,y1])[0]);
  ctx.restore();
  const scaleMeters = scale > 150 ? .5 : 1;
  pathLine(ctx, [[24, height - 12], [24 + scale * scaleMeters, height - 12]], p => p, '#aec1b6', 1.2);
  ctx.fillStyle = '#aec1b6';
  ctx.font = '11px system-ui';
  ctx.textBaseline = 'middle';
  ctx.fillText(`${scaleMeters} m`, 31 + scale * scaleMeters, height - 12);
}

function drawTaskGrid(ctx,grid,transform,project,opacity,mission=displayed) {
  const p0=project(transform.toWorld(0,0)),pu=project(transform.toWorld(1,0)),pv=project(transform.toWorld(0,1));
  ctx.canvas.dataset.layerMode = mapLayerMode;
  ctx.canvas.dataset.atlasMap = atlasMap;
  ctx.save();
  ctx.imageSmoothingEnabled = false;
  ctx.globalAlpha = activeGridOpacity(opacity);
  ctx.transform(pu[0] - p0[0], pu[1] - p0[1], pv[0] - p0[0], pv[1] - p0[1], p0[0], p0[1]);
  ctx.drawImage(gridTiles(grid, mission?.semantic_costmap, mapLayerMode, {
    previewLocomotion,
    envelopeRadiusM: envelopeProbeRadiusM,
  }), 0, 0);
  ctx.restore();
}

function paintSixMapInteractiveLayers(ctx, mission, transform, project, scale, rightEdge) {
  const atlas = mission?.map_atlas;
  const grid = mission?.grid;
  if (!grid || !transform) return;

  // ⑤ Orthophoto standalone blueprint grid when no external aerial texture pack is loaded
  if (atlasMap === 'orthophoto' && !campus?.info) {
    const [w0, s0] = transform.toWorld(0, 0);
    const [e0, n0] = transform.toWorld(grid.width, grid.height);
    const xMin = Math.floor(Math.min(w0, e0)), xMax = Math.ceil(Math.max(w0, e0));
    const yMin = Math.floor(Math.min(s0, n0)), yMax = Math.ceil(Math.max(s0, n0));
    ctx.save();
    for (let x = xMin; x <= xMax; x++) {
      pathLine(ctx, [[x, yMin], [x, yMax]], project, x % 5 === 0 ? '#5b9e8455' : '#3e6e5c2c', x % 5 === 0 ? 1.3 : 0.8);
    }
    for (let y = yMin; y <= yMax; y++) {
      pathLine(ctx, [[xMin, y], [xMax, y]], project, y % 5 === 0 ? '#5b9e8455' : '#3e6e5c2c', y % 5 === 0 ? 1.3 : 0.8);
    }
    ctx.restore();
  }

  // ① Occupancy interactive clearance laser ruler on hover
  if (atlasMap === 'occupancy' && point(hoverWorldXY)) {
    const [fu, fv] = transform.toGrid(hoverWorldXY);
    const u = Math.floor(fu), v = Math.floor(fv);
    if (u >= 0 && u < grid.width && v >= 0 && v < grid.height) {
      const c00 = project(transform.toWorld(u, v));
      const c10 = project(transform.toWorld(u + 1, v));
      const c11 = project(transform.toWorld(u + 1, v + 1));
      const c01 = project(transform.toWorld(u, v + 1));
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(...c00); ctx.lineTo(...c10); ctx.lineTo(...c11); ctx.lineTo(...c01); ctx.closePath();
      ctx.strokeStyle = '#ffdf88';
      ctx.lineWidth = 1.8;
      ctx.stroke();
      const cInfo = typeof computeGridClearanceMeters === 'function' ? computeGridClearanceMeters(grid) : null;
      const idx = v * grid.width + u;
      const wallIdx = cInfo ? cInfo.nearestIdx[idx] : -1;
      const gap = cInfo ? cInfo.meters[idx] : null;
      if (wallIdx >= 0 && Number.isFinite(gap) && gap > 0.02 && gap < 8.5) {
        const wu = wallIdx % grid.width + 0.5, wv = Math.floor(wallIdx / grid.width) + 0.5;
        const wallWorld = transform.toWorld(wu, wv);
        pathLine(ctx, [hoverWorldXY, wallWorld], project, '#ffcf70', 1.7, [4, 3]);
        const [hx, hy] = project(hoverWorldXY);
        ctx.font = '600 11.5px "Microsoft YaHei", system-ui';
        const txt = `最近障碍 ${gap.toFixed(2)} m`;
        const tw = ctx.measureText(txt).width + 12;
        ctx.fillStyle = '#0c1f18eb';
        ctx.fillRect(hx + 10, hy - 24, tw, 20);
        ctx.strokeStyle = '#ffcf7099';
        ctx.strokeRect(hx + 10, hy - 24, tw, 20);
        ctx.fillStyle = '#ffe5a3';
        ctx.textBaseline = 'middle';
        ctx.fillText(txt, hx + 16, hy - 14);
      }
      ctx.restore();
    }
  }

  // ② Multi-view semantic landmarks: camera sighting fans + entrance docking vectors
  if (atlasMap === 'landmarks' && Array.isArray(atlas?.landmarks)) {
    ctx.save();
    for (const lm of atlas.landmarks) {
      if (!point(lm.anchor)) continue;
      const isFocused = selectedAtlasEntity?.kind === 'landmark' && selectedAtlasEntity.id === (lm.id || lm.name);
      const views = Array.isArray(lm.viewpoints) ? lm.viewpoints : [];
      for (const vp of views) {
        if (!point(vp)) continue;
        pathLine(ctx, [vp.slice(0, 2), lm.anchor], project, isFocused ? '#85d9eecc' : '#ffd88958', isFocused ? 1.9 : 1.2, [3, 3]);
        const [vx, vy] = project(vp.slice(0, 2));
        ctx.beginPath();
        ctx.arc(vx, vy, isFocused ? 3.8 : 2.8, 0, Math.PI * 2);
        ctx.fillStyle = isFocused ? '#85d9ee' : '#ffd889bb';
        ctx.fill();
      }
      if (point(lm.entrance_pose)) {
        const entXY = lm.entrance_pose.slice(0, 2);
        pathLine(ctx, [lm.anchor, entXY], project, '#9de5b2aa', 1.6, [4, 3]);
        const [ex, ey] = project(entXY);
        const yaw = Number(lm.entrance_pose[2]) || 0;
        const [fx, fy] = project([entXY[0] + 0.55 * Math.cos(yaw), entXY[1] + 0.55 * Math.sin(yaw)]);
        pathLine(ctx, [[ex, ey], [fx, fy]], p => p, '#9de5b2', 2.4);
        const ang = Math.atan2(fy - ey, fx - ex);
        ctx.beginPath();
        ctx.moveTo(fx, fy);
        ctx.lineTo(fx - 7 * Math.cos(ang - 0.5), fy - 7 * Math.sin(ang - 0.5));
        ctx.lineTo(fx - 7 * Math.cos(ang + 0.5), fy - 7 * Math.sin(ang + 0.5));
        ctx.closePath();
        ctx.fillStyle = '#9de5b2';
        ctx.fill();
      }
      const [ax, ay] = project(lm.anchor);
      ctx.beginPath();
      ctx.arc(ax, ay, isFocused ? 11 : 8.5, 0, Math.PI * 2);
      ctx.strokeStyle = lm.environment === 'outdoor' ? '#85d9ee' : '#ffd889';
      ctx.lineWidth = isFocused ? 2.6 : 1.8;
      ctx.stroke();
    }
    ctx.restore();
  }

  // ③ Safety envelope: hazard avoid circles + live interactive LingAo dual-ring collision probe
  if (atlasMap === 'safety_envelope') {
    ctx.save();
    for (const av of atlas?.safety_envelope?.avoid_regions || []) {
      if (!point(av.center) || !Number.isFinite(av.radius)) continue;
      const [cx, cy] = project(av.center);
      const rPx = Math.max(8, av.radius * scale);
      ctx.beginPath();
      ctx.arc(cx, cy, rPx, 0, Math.PI * 2);
      ctx.fillStyle = '#e86a5838';
      ctx.fill();
      ctx.strokeStyle = '#ff9c7d';
      ctx.lineWidth = 2;
      ctx.setLineDash([5, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    const probeXY = point(hoverWorldXY) ? hoverWorldXY : (mission?.pose ? xy(mission.pose) : null);
    if (point(probeXY)) {
      const cInfo = typeof computeGridClearanceMeters === 'function' ? computeGridClearanceMeters(grid) : null;
      const [fu, fv] = transform.toGrid(probeXY);
      const u = Math.floor(fu), v = Math.floor(fv);
      const inGrid = u >= 0 && u < grid.width && v >= 0 && v < grid.height;
      const gap = inGrid && cInfo ? cInfo.meters[v * grid.width + u] : null;
      const inAvoid = (atlas?.safety_envelope?.avoid_regions || []).some(
        av => point(av.center) && Math.hypot(probeXY[0] - av.center[0], probeXY[1] - av.center[1]) <= av.radius + 0.30
      );
      const hardR = atlas?.safety_envelope?.footprint_radius_m || 0.30;
      const hardBlocked = !inGrid || grid.cells[v * grid.width + u] > 49 || (Number.isFinite(gap) && gap < hardR) || inAvoid;
      const marginWarn = !hardBlocked && Number.isFinite(gap) && gap < envelopeProbeRadiusM;
      const stroke = hardBlocked ? '#ff6f61' : marginWarn ? '#f6b36e' : '#7ef0a9';
      const fill = hardBlocked ? '#ff594a33' : marginWarn ? '#f6b36e2b' : '#7ef0a924';
      const [px, py] = project(probeXY);
      ctx.beginPath();
      ctx.arc(px, py, Math.max(10, envelopeProbeRadiusM * scale), 0, Math.PI * 2);
      ctx.fillStyle = fill;
      ctx.fill();
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(px, py, Math.max(5, hardR * scale), 0, Math.PI * 2);
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 2.2;
      ctx.stroke();
      const verdict = hardBlocked ? '包络碰撞拦截' : marginWarn ? '窄门谨慎通行' : '包络净空放行';
      const labelTxt = Number.isFinite(gap) && gap < 9.5 ? `${verdict} · 净距 ${gap.toFixed(2)}m` : verdict;
      ctx.font = '600 11.5px "Microsoft YaHei", system-ui';
      const tw = ctx.measureText(labelTxt).width + 12;
      ctx.fillStyle = '#0b1c15ee';
      ctx.fillRect(px + 12, py - 24, tw, 20);
      ctx.strokeStyle = stroke;
      ctx.strokeRect(px + 12, py - 24, tw, 20);
      ctx.fillStyle = stroke;
      ctx.textBaseline = 'middle';
      ctx.fillText(labelTxt, px + 18, py - 14);
    }
    ctx.restore();
  }

  // ⑥ Topological walk_graph + building loop structures
  if (atlasMap === 'topology' && atlas?.topology) {
    const topo = atlas.topology;
    const minStep = previewLocomotion === 'quadruped_legged' ? 0.35 : (mission?.semantic_costmap?.min_steppable ?? 0.70);
    ctx.save();
    for (const st of topo.structures || []) {
      const b = st.bounds;
      if (!Array.isArray(b) || b.length < 4) continue;
      const isFocused = selectedAtlasEntity?.kind === 'structure' && selectedAtlasEntity.id === st.id;
      const corners = [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]].map(project);
      ctx.beginPath();
      corners.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.closePath();
      ctx.fillStyle = st.loopable ? (isFocused ? '#2a6b5358' : '#1d4a3a3d') : '#6e3f283d';
      ctx.fill();
      ctx.strokeStyle = st.loopable ? (isFocused ? '#9de5b2' : '#65b88a') : '#f2a16a';
      ctx.lineWidth = isFocused ? 2.6 : 1.6;
      if (!st.loopable) ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.setLineDash([]);
      if (point(st.center)) {
        const [cx, cy] = project(st.center);
        const tag = `${st.loopable ? '↻ ' : '✕ '}${st.name}`;
        ctx.font = '600 11.5px "Microsoft YaHei", system-ui';
        const tw = ctx.measureText(tag).width + 10;
        ctx.fillStyle = '#0d2018e6';
        ctx.fillRect(cx - tw / 2, cy - 10, tw, 20);
        ctx.fillStyle = st.loopable ? '#d5f7df' : '#ffd5b5';
        ctx.textBaseline = 'middle';
        ctx.fillText(tag, cx - tw / 2 + 5, cy);
      }
    }
    const edgeColors = {paved: '#88e3ab', indoor: '#85d9ee', gravel: '#f2c46d', survey_footpath: '#9ed8c2', curb_step: '#ff8a75'};
    for (const edge of topo.edges || []) {
      if (!point(edge.a) || !point(edge.b)) continue;
      const blockedByStep = Number.isFinite(edge.steppable) && edge.steppable < minStep;
      const focusedNode = selectedAtlasEntity?.kind === 'topo_node' &&
        (edge.from === selectedAtlasEntity.id || edge.to === selectedAtlasEntity.id);
      const col = blockedByStep ? '#ff7b6b' : (focusedNode ? '#ffffff' : (edgeColors[edge.surface] || '#88e3ab'));
      pathLine(ctx, [edge.a, edge.b], project, col, focusedNode ? 3.4 : 2.2, blockedByStep ? [4, 4] : []);
    }
    for (const node of topo.nodes || []) {
      if (!point(node.xy)) continue;
      const isFocused = selectedAtlasEntity?.kind === 'topo_node' && selectedAtlasEntity.id === node.id;
      const [nx, ny] = project(node.xy);
      ctx.beginPath();
      ctx.arc(nx, ny, isFocused ? 6.5 : (node.is_landmark ? 4.8 : 3.4), 0, Math.PI * 2);
      ctx.fillStyle = isFocused ? '#ffffff' : (node.is_landmark ? '#ffe2a1' : '#85d9ee');
      ctx.fill();
      ctx.strokeStyle = '#0c2018';
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    ctx.restore();
  }
}

function paintTaskOverlay(ctx,mission,transform,project,scale,rightEdge,gridOpacity=1) {
  const grid=mission.grid;
  const position=mission.pose?.frame===grid.frame ? xy(mission.pose) : null;
  const placer = createLabelPlacer(ctx, Math.min(rightEdge || ctx.canvas.clientWidth, ctx.canvas.clientWidth), ctx.canvas.clientHeight);
  drawTaskGrid(ctx,grid,transform,project,gridOpacity,mission);
  paintSixMapInteractiveLayers(ctx, mission, transform, project, scale, rightEdge);
  const storedTrail = Array.isArray(mission.trajectory) ? mission.trajectory.filter(point) : [];
  paintReferenceLine(ctx, mission, project, true);
  pathLine(ctx, storedTrail.length ? storedTrail : drawTrail(mission), project, '#69d4e3', 2.4, [5, 4]);
  const issue = mission.anomaly?.xy;
  const isNav = mission.kind === 'navigate';

  // Priority 1: Robot, Anomaly, Current Corridor Goal & Active Lookahead
  if (point(position)) {
    const [rx, ry] = project(position);
    placer.reserveDot(rx, ry, 10);
  }
  marker(ctx, issue, project, {color: '#f2a16a', label: '待复核', dashed: true, radius: 12, rightEdge, placer});
  marker(ctx, mission.goal, project, {color: '#c7edac', label: '目标停靠位', dashed: true, radius: 8, rightEdge, placer});
  if (!isNav || !point(mission.goal) || !point(mission.frontier) ||
      Math.hypot(mission.goal[0] - mission.frontier[0], mission.goal[1] - mission.frontier[1]) * scale > 28) {
    marker(ctx, mission.frontier, project, {color: '#a5f1b8', label: isNav ? '当前局部目标' : '下一观察点', dashed: true, rightEdge, placer});
  }

  // Priority 2: Multi-stop tour itinerary waypoints
  const tourStops = Array.isArray(mission.long_horizon?.tour_stops) ? mission.long_horizon.tour_stops : [];
  const stopEntityIds = new Set();
  if (tourStops.length > 1) {
    for (const st of tourStops) {
      if (st.entity_id) stopEntityIds.add(st.entity_id);
      if (!point(st.goal)) continue;
      const done = st.status === 'arrived';
      const active = st.status === 'active';
      const tag = `${st.index}. ${st.name}${done ? ' ✓' : ''}`;
      marker(ctx, st.goal, project, {
        color: done ? '#9de5b2' : active ? '#85d9ee' : '#ffd599',
        radius: 7,
        dashed: !done,
        label: tag,
        rightEdge,
        placer,
      });
    }
  }

  // Priority 3: Registered POI markers (zero label collision)
  for (const poi of Array.isArray(mission.markers) ? mission.markers : []) {
    if (poi.entity_id && stopEntityIds.has(poi.entity_id)) continue;
    marker(ctx, [poi.x, poi.y], project, {
      color: '#ffe2a1',
      label: poi.label || poi.name,
      rightEdge,
      dashed: !/confirm|verified/i.test(poi.status || ''),
      placer,
    });
  }
  for (const review of Array.isArray(mission.history) ? mission.history : []) {
    if (review.decision === 'skip' && review.id !== mission.anomaly?.id) {
      marker(ctx, review.xy, project, {color: '#e2a070', dashed: true, radius: 9, placer});
    }
  }
  marker(ctx, position, project, {color: '#85d9ee', radius: 8, yaw: mission.pose?.yaw-cameras.global.yaw});
  ctx.canvas.dataset.placedLabels = String(placer.boxes.length);
}

const vocabLabels = {
  clear_floor: '畅通地面', indoor_corridor: '室内走廊', doorway_transition: '门洞过渡区',
  paved_walkway: '铺装主步道', gravel_trail: '林带砾石道', street_footpath: '街口测绘步道',
  caution_barrier: '围栏缓冲带', verified_entrance: '已核验入口',
  deferred_hazard: '避让高危区', pending_review_zone: '待复核区'
};
const sceneRelationNames = {
  guards: '守护隔离', attached_to: '三维附着', inside: '位于', approach_to: '导航接近',
  observed_by: '已观测', adjacent: '邻接'
};

function paintSemanticWorkbench(mission) {
  const sem = mission?.semantic_costmap;
  const scene = mission?.semantic_scene;
  const ttlPill = el('semantic-ttl-pill');
  const panel = el('semantic-scene-panel');
  const freeLegend = document.querySelector('.legend [data-key="free"]');
  if (freeLegend) {
    freeLegend.textContent = {
      occupancy: '自由区',
      landmarks: '语义室内外底图',
      safety_envelope: '高净空畅通走廊',
      risk: '低→高语义风险',
      preferred: '通行偏好走廊',
      steppable: '平坦可越障走廊',
      admitted: '单调安全准入',
      orthophoto: '真彩正射叠透区',
      topology: '拓扑连通底图',
    }[mapLayerMode] || '自由区';
  }
  paintAtlasDeckMetadata(mission);
  if (!sem) {
    ttlPill.hidden = !mission?.grid;
    if (!ttlPill.hidden) {
      ttlPill.dataset.tone = 'neutral';
      ttlPill.textContent = '仅几何观测';
    }
    panel.hidden = true;
    semanticKey = '';
    return;
  }
  ttlPill.hidden = false;
  const stateLabel = sem.stale ? '先验已过期 · 纯几何保底'
    : sem.archived ? '任务归档语义层'
    : `语义先验生效 · TTL ${number(sem.ttl_remaining_s, 1)}s`;
  const tone = sem.stale ? 'warning' : 'good';
  ttlPill.dataset.tone = tone;
  ttlPill.textContent = stateLabel;

  panel.hidden = false;
  const sig = JSON.stringify([mission?.id, sem.source_ref, sem.stale, sem.archived, Math.floor(sem.ttl_remaining_s || 0), sem.summary, sem.locomotion_profile, scene?.edges]);
  if (sig === semanticKey) return;
  semanticKey = sig;
  const badge = el('semantic-prior-badge');
  badge.dataset.tone = tone;
  badge.textContent = sem.stale ? '纯几何降级' : sem.archived ? '已冻结快照' : 'ROAM 四通道生效';
  const s = sem.summary || {};
  show('semantic-prior-summary', sem.stale
    ? '语义层超过有效时间窗，已自动解除语义软禁区并回退到纯激光几何避障。'
    : (s.robot_on_preferred
      ? '机体位于优选通行走廊，虚拟路肩与底盘越障层（steppable）共同约束轨迹；遇障绕行时条件性解除路肩惩罚。'
      : '机体当前处于绕行/一般区域，已自动解除非优选区虚拟路肩以防死锁。'));
  const rows = [
    ['单调准入栅格', Number.isInteger(s.admitted_cells) ? `${s.admitted_cells} / ${s.known_free_cells || 0} 自由格` : ''],
    ['几何一票否决', Number.isInteger(s.geometric_blocked_cells) ? `${s.geometric_blocked_cells} 格` : ''],
    ['语义/越障禁入', Number.isInteger(s.semantic_vetoed_cells) ? `${s.semantic_vetoed_cells} 格` : ''],
    ['优选通行走廊', Number.isInteger(s.preferred_cells) ? `${s.preferred_cells} 格` : ''],
    ['越障层准入', Number.isFinite(sem.min_steppable) && sem.min_steppable > 0 ? `Step ≥ ${number(sem.min_steppable, 2)}` : '全平坦放行'],
    ['当前条件倍率', Number.isFinite(s.robot_cost_multiplier) ? `×${number(s.robot_cost_multiplier, 2)}` : ''],
  ];
  el('semantic-metrics').replaceChildren(...rows.filter(([, v]) => v).map(([k, v]) => {
    const div = document.createElement('div');
    const dt = document.createElement('dt'); dt.textContent = k;
    const dd = document.createElement('dd'); dd.textContent = v;
    div.append(dt, dd);
    return div;
  }));
  el('semantic-vocab').replaceChildren(...(sem.vocabulary || []).map(tag => {
    const chip = document.createElement('span');
    chip.className = 'semantic-chip';
    chip.textContent = vocabLabels[tag] || tag;
    return chip;
  }));
  const nodesById = new Map((scene?.nodes || []).map(n => [n.id, n]));
  const edges = Array.isArray(scene?.edges) ? scene.edges : [];
  el('semantic-relations').replaceChildren(...edges.slice(0, 8).map(([a, rel, b]) => {
    const item = document.createElement('div');
    item.className = 'semantic-rel-row';
    item.dataset.relation = rel;
    const left = nodesById.get(a)?.label || a;
    const right = nodesById.get(b)?.label || b;
    item.textContent = `${left} — ${sceneRelationNames[rel] || rel} → ${right}`;
    return item;
  }));
}

function setAtlasMode(nextAtlas, explicitLayer = null) {
  const changedAtlas = atlasMap !== (nextAtlas || 'occupancy');
  atlasMap = nextAtlas || 'occupancy';
  if (changedAtlas) {
    selectedAtlasEntity = null;
    renderAtlasEntityActions();
  }
  const defaultLayerByAtlas = {
    occupancy: 'occupancy',
    landmarks: 'landmarks',
    safety_envelope: 'safety_envelope',
    roam: ['risk', 'preferred', 'steppable', 'admitted'].includes(mapLayerMode) ? mapLayerMode : 'admitted',
    orthophoto: 'orthophoto',
    topology: 'topology',
  };
  mapLayerMode = explicitLayer || defaultLayerByAtlas[atlasMap] || 'occupancy';
  document.querySelectorAll('[data-atlas-map]').forEach(card => {
    card.setAttribute('aria-selected', String(card.dataset.atlasMap === atlasMap));
  });
  document.querySelectorAll('[data-layer-mode]').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.layerMode === mapLayerMode));
  });
  show('atlas-mode-explain', atlasModeDescriptions[atlasMap] || atlasModeDescriptions.occupancy);
  const roamGroup = el('roam-locomotion-switch');
  const safeGroup = el('safety-envelope-controls');
  const orthoGroup = el('orthophoto-controls');
  if (roamGroup) roamGroup.hidden = !(atlasMap === 'roam' || atlasMap === 'topology' || ['steppable', 'admitted'].includes(mapLayerMode));
  if (safeGroup) safeGroup.hidden = atlasMap !== 'safety_envelope';
  if (orthoGroup) orthoGroup.hidden = atlasMap !== 'orthophoto';
  if (atlasMap === 'topology' && local && campus?.info) {
    local = false;
    viewChosen = true;
    el('view-global')?.setAttribute('aria-pressed', 'true');
    el('view-local')?.setAttribute('aria-pressed', 'false');
  }
  paintMap(displayed);
  paintSemanticWorkbench(displayed);
}

function renderAtlasEntityActions() {
  const wrap = el('atlas-entity-actions');
  if (!wrap) return;
  const cmds = selectedAtlasEntity?.commands || [];
  wrap.hidden = !selectedAtlasEntity;
  if (!selectedAtlasEntity) {
    wrap.replaceChildren();
    return;
  }
  const tag = document.createElement('span');
  tag.className = 'ctrl-label';
  tag.textContent = `已选：${selectedAtlasEntity.label}`;
  const buttons = cmds.map(cmd => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = `填入：${cmd}`;
    b.onclick = () => {
      const input = el('task-text');
      if (input) {
        input.value = cmd;
        input.focus();
      }
    };
    return b;
  });
  wrap.replaceChildren(tag, ...buttons);
}

function paintAtlasDeckMetadata(mission) {
  const atlas = mission?.map_atlas;
  const stats = atlas?.occupancy_stats;
  show('atlas-meta-occupancy', stats ? `自由 ${stats.free_cells.toLocaleString('zh-CN')} · 障碍 ${stats.occupied_cells.toLocaleString('zh-CN')}` : '0.10m 概率栅格');
  const lms = atlas?.landmarks || [];
  const confCount = lms.filter(x => x.status === 'confirmed').length;
  show('atlas-meta-landmarks', lms.length ? `${confCount}/${lms.length} 处已多视角确认` : '视线基线与入口');
  const calId = atlas?.safety_envelope?.calibration_id || '';
  const avoidCnt = atlas?.safety_envelope?.avoid_regions?.length || 0;
  const shortCal = calId && calId !== 'uncalibrated' ? calId.replace(/^cal\.rev\./, '').slice(0, 10) : '待注入';
  show('atlas-meta-safety', `标定 ${shortCal} · 禁区 ${avoidCnt}`);
  const calPill = el('calibration-provenance-pill');
  if (calPill) {
    calPill.textContent = `标定外参 ${shortCal}`;
    calPill.title = calId;
  }
  const sem = typeof applyPreviewLocomotionProfile === 'function'
    ? applyPreviewLocomotionProfile(mission?.semantic_costmap, previewLocomotion)
    : mission?.semantic_costmap;
  if (sem && Array.isArray(sem.steppable)) {
    const minS = Number.isFinite(sem.min_steppable) ? sem.min_steppable : 0.70;
    const tag = previewLocomotion === 'quadruped_legged' ? 'Go1 预览' : 'LingAo';
    show('atlas-meta-roam', `${tag} · Step ≥ ${number(minS, 2)}`);
  } else {
    show('atlas-meta-roam', '轮/足越障与偏好');
  }
  const hasTex = Boolean(campus?.info || atlas?.orthophoto?.has_campus_atlas);
  show('atlas-meta-orthophoto', hasTex ? `正射就绪 · 叠透 ${Math.round(orthophotoAlpha * 100)}%` : `测绘底纹 · 叠透 ${Math.round(orthophotoAlpha * 100)}%`);
  const topo = atlas?.topology;
  show('atlas-meta-topology', topo && topo.node_count > 0
    ? `${topo.node_count} 节点 · ${topo.edge_count} 边${topo.structure_count ? ` · ${topo.structure_count} 建筑` : ''}`
    : '路网边 · 360° 绕楼');
}

function paint(mission) {
  if (displayed?.id!==mission?.id || displayed?.grid?.frame!==mission?.grid?.frame ||
      displayed?.map_ref?.id!==mission?.map_ref?.id ||
      displayed?.map_ref?.revision!==mission?.map_ref?.revision) {
    endMapGesture();
    Object.assign(cameras.local,initialCamera(true));
    if (!followGlobal) Object.assign(cameras.global,initialCamera(false));
    el('view-rotate').setAttribute('aria-pressed','false');
  }
  displayed = mission;
  document.body.dataset.taskId = mission?.id || pending?.id || agentState?.id || '';
  document.body.dataset.taskState = mission?.status || agentState?.state || '';
  document.body.dataset.mapRevision = mission?.map_ref?.revision || '';
  const rawStatus = String(mission?.status || agentState?.state || '').toUpperCase();
  const status = mission?.evidence?.map_status === 'PARTIAL' ? ['部分地图已发布', 'warning'] :
    statuses[rawStatus] || [rawStatus || '等待下发', 'neutral'];
  show('mission-status', status[0]);
  el('mission-status').dataset.tone = status[1];
  show('mission-text', mission?.text || pending?.text || agentState?.text || '等待任务');
  show('mission-id', mission?.id || pending?.id || agentState?.id || '');
  const phase = mission?.phase || '';
  show('mission-phase', phase ? phases[phase.toLowerCase()] || phase : agentState?.error?.message || agentState?.detail || (activeEnvironment === 'hardware' ? '连接实车现场' : '连接仿真现场'));
  show('clock', timestamp(mission?.updated));
  const revision = mission?.map_ref?.revision;
  show('map-source', [mission?.grid?.frame ? `坐标系 ${mission.grid.frame}` : '', revision ? `任务地图 ${revision.slice(0,12)}` : ''].filter(Boolean).join(' · ') || '等待观测帧');
  el('map-source').title = revision || '';
  const coverage = mission?.coverage;
  const known = coverage?.known;
  const total = coverage?.total;
  const lhDist = mission?.long_horizon?.distance_traveled_m;
  show('coverage', mission?.kind === 'navigate' && Number.isFinite(lhDist) && lhDist > 0
    ? `实走 ${number(lhDist, 1)} m · 已核验 ${mission.long_horizon.completed_legs || 0} 段`
    : (Number.isFinite(known) && total > 0 ? `任务区栅格 ${known.toLocaleString('zh-CN')} / ${total.toLocaleString('zh-CN')} 格 · ${number(100 * known / total, 1)}%` : '—'));
  el('coverage').dataset.known = Number.isFinite(known) ? String(known) : '';
  show('pose', pair(xy(mission?.pose)));
  const zone = poseZone(mission);
  show('pose-zone', zone);
  el('pose-zone').hidden = !zone;
  show('speed', Number.isFinite(mission?.pose?.speed) ? `${number(mission.pose.speed, 3)} m/s` : '—');
  paintSpeedTrace(mission?.measured_speeds);
  const tracking = mission?.tracking;
  el('tracking-facts').hidden = !tracking;
  if (tracking) {
    show('tracking-mode', ({regulated_pursuit: '曲线跟踪', heading_alignment: '航向对齐'})[tracking.mode] || tracking.mode);
    show('tracking-v', `${number(tracking.speed, 2)} m/s`);
    show('tracking-w', `${number(tracking.yaw_rate, 2)} rad/s`);
    show('measured-w', Number.isFinite(mission.pose?.yaw_rate) ? `${number(mission.pose.yaw_rate, 2)} rad/s` : '—');
  }
  const isNav = mission?.kind === 'navigate';
  show('frontier-label', isNav ? '当前走廊目标' : '下一观察点');
  show('frontier', pair(isNav ? mission?.goal : mission?.frontier));
  el('goal-legend').hidden = !point(mission?.goal);
  const names = (Array.isArray(mission?.markers) ? mission.markers : []).map(landmark => landmark.label || landmark.name).filter(Boolean);
  const uniqNames = [...new Set(names)];
  show('landmarks', uniqNames.length > 6 ? `共 ${uniqNames.length} 处（${uniqNames.slice(0, 5).join('、')}…）` : (uniqNames.join('、') || '—'));
  el('landmarks').title = uniqNames.join('、');
  paintAtlasDeckMetadata(mission);
  paintMap(mission);
  paintBoundaryDiagnosis(mission);
  paintLongHorizon(mission);
  paintSemanticWorkbench(mission);
  paintEvents(mission);
  paintDestination(mission);
  paintDynamicRecovery(mission);
  paintIntervention(mission);
  updateTasks();
  updateControls();
}

async function read() {
  if (reading) return;
  reading = true;
  const id = requested;
  try {
    const suffix = id ? `?task_id=${encodeURIComponent(id)}` : '';
    let snapshot;
    try { snapshot = await api('/api/exploration-mission' + suffix); }
    catch (error) {
      if (!id || (id !== pending?.id && id !== agentState?.id)) throw error;
      snapshot = await api('/api/exploration-mission');
    }
    if (id !== requested) return;
    activeEnvironment = snapshot.environment || 'simulation';
    const isHardware = activeEnvironment === 'hardware';
    connected = interactiveEnvironment(snapshot.environment);
    const projection = snapshot.projection;
    const statusTime = projection?.committed_at_s || snapshot.mission?.updated;
    const connection = projection?.stale ? '状态读取暂忙 · 上次保存' + (statusTime ? ' ' + timestamp(statusTime) : '') :
      !connected ? '自主台未就绪' : (isHardware ? '实车在线' : '实时仿真');
    show('connection', connection);
    el('connection').dataset.tone = connected && !projection?.stale ? 'good' : 'warning';
    knownTasks = Array.isArray(snapshot.tasks) ? snapshot.tasks : [];
    const actual = snapshot.mission?.id ? snapshot.mission : null;
    const confirmedMarkers = (actual?.markers || []).filter(m => m.status === 'confirmed');
    const destination = confirmedMarkers[0]?.label || confirmedMarkers[0]?.name;
    const hasFullCampus = confirmedMarkers.length >= 8;
    show('simulation-area', [isHardware ? '实车' : 'Gazebo', snapshot.area || (isHardware ? 'LingAo' : 'Rover')].join(' · '));
    for (const [btnId, example] of [
      ['explore-example', !hasFullCampus && snapshot.area && `探索${snapshot.area}并建图`],
      ['navigate-example', destination && `前往${destination}`],
      ['tour-example', hasFullCampus && '依次前往校园前广场、前广场南侧露台、院系南侧步道、球场西向步道、运动区林荫道、八道运动场入口'],
      ['boundary-example', confirmedMarkers.length >= 2 && '前往等候点'],
    ]) {
      const btn = el(btnId);
      if (btn) {
        show(btnId, example || '');
        btn.hidden = !example;
      }
    }
    const mission = connected && (!id || actual?.id === id) ? actual : null;
    if (pending && mission?.id === pending.id) {
      pending = null;
      agentState = null;
    } else if (connected && (pending || (id && !mission && agentState?.id === id))) {
      const lookupId = pending?.id || id;
      try {
        agentState = await api(`/agent/tasks?id=${encodeURIComponent(lookupId)}&limit=12`);
        if (!pendingStates.has(String(agentState.state || '').toUpperCase())) pending = null;
      } catch { if (!pending) agentState = null; }
    }
    if (id === requested) paint(mission);
  } catch (error) {
    if (id !== requested) return;
    connected = false;
    el('connection').dataset.tone = 'warning';
    show('connection', '观测连接中断');
    show('request-status', error.message);
    paintMap(displayed);
    updateControls();
  } finally { reading = false; }
}

async function decide(taskId, anomalyId, decision) {
  if (!connected || deciding || displayed?.id !== taskId) return;
  deciding = true;
  updateControls();
  try {
    await api('/api/exploration-mission/intervene', {task_id: taskId, anomaly_id: anomalyId, decision});
    show('decision-status', '处理已确认，等待原任务续跑');
    read();
  } catch (error) { show('decision-status', `处理未确认 · ${error.message}`); }
  finally { deciding = false; updateControls(); }
}

if (typeof document !== 'undefined') {
  el('task-form').onsubmit = async event => {
    event.preventDefault();
    if (el('submit-task').disabled) return;
    const text = el('task-text').value.trim();
    if (!text) return;
    const supplied = el('task-key').value;
    if (supplied && !/^[A-Za-z0-9_.-]{1,96}$/.test(supplied)) return show('request-status', '任务 ID 格式无效');
    if (!draft || draft.text !== text) draft = {text, id: supplied || `survey-${crypto.randomUUID()}`};
    submitting = true;
    updateControls();
    show('request-status', '正在提交自然语言任务…');
    try {
      const result = await api('/agent/tasks', draft);
      selectTask(result.id);
      pending = {...draft, id: result.id};
      draft = null;
      agentState = result;
      paint(null);
      el('task-text').value = '';
      el('task-key').value = '';
      show('request-status', result.state === 'REJECTED' ? `已触发任务边界拦截 · ${result.error?.message || ''}` : 'Agent 已接收任务');
      read();
    } catch (error) {
      show('request-status', `下发未确认 · ${error.message}`);
    } finally { submitting = false; updateControls(); }
  };

  el('task-select').onchange = event => { selectTask(event.target.value); read(); };
  for (const button of ['explore-example', 'navigate-example', 'tour-example', 'boundary-example']) {
    const node = el(button);
    if (node) node.onclick = () => { el('task-text').value = node.textContent; el('task-text').focus(); };
  }
  for (const [button, localView] of [['view-global', false], ['view-local', true]]) {
    el(button).onclick = () => {
      endMapGesture();
      campus3d=false;
      viewChosen=true;
      local = localView;
      el('view-global').setAttribute('aria-pressed', String(!local));
      el('view-local').setAttribute('aria-pressed', String(local));
      paintMap(displayed);
    };
  }
  var endMapGesture=bindMapCamera(el('map'), () => paintMap(displayed));
  el('map').addEventListener('pointerdown', () => {
    if (!local && followGlobal) {
      followGlobal = false;
      el('view-follow')?.setAttribute('aria-pressed', 'false');
    }
  });
  document.querySelectorAll('[data-atlas-map]').forEach(card => {
    card.onclick = () => setAtlasMode(card.dataset.atlasMap);
  });
  document.querySelectorAll('[data-layer-mode]').forEach(btn => {
    btn.onclick = () => {
      const mode = btn.dataset.layerMode || 'occupancy';
      const targetAtlas = mode === 'occupancy' ? 'occupancy' : 'roam';
      setAtlasMode(targetAtlas, mode);
    };
  });
  document.querySelectorAll('[data-preview-loco]').forEach(btn => {
    btn.onclick = () => {
      previewLocomotion = btn.dataset.previewLoco || 'lingao_wheeled';
      document.querySelectorAll('[data-preview-loco]').forEach(other => {
        other.setAttribute('aria-pressed', String(other === btn));
      });
      paintAtlasDeckMetadata(displayed);
      paintMap(displayed);
      paintSemanticWorkbench(displayed);
    };
  });
  const envSlider = el('envelope-radius-slider');
  if (envSlider) {
    envSlider.oninput = () => {
      envelopeProbeRadiusM = Number(envSlider.value) / 100;
      show('envelope-radius-val', `${envelopeProbeRadiusM.toFixed(2)} m`);
      paintMap(displayed);
    };
  }
  const orthoSlider = el('ortho-alpha-slider');
  if (orthoSlider) {
    orthoSlider.oninput = () => {
      orthophotoAlpha = Number(orthoSlider.value) / 100;
      show('ortho-alpha-val', `${Math.round(orthophotoAlpha * 100)}%`);
      paintAtlasDeckMetadata(displayed);
      paintMap(displayed);
    };
  }
  const updateCellInspect = event => {
    const canvas = el('map');
    if (canvas.classList.contains('dragging') || !displayed?.grid) return;
    const transform = mapGeometry(displayed.grid);
    const world = pickWorldOnCanvas(canvas, event.clientX, event.clientY);
    hoverWorldXY = world;
    const hit = world ? hitTestMapAtlasEntity(world, displayed, local ? 0.55 : 2.2, atlasMap) : null;
    if (event.type === 'click' && hit) {
      selectedAtlasEntity = hit;
      renderAtlasEntityActions();
    }
    const info = world && transform ? inspectSemanticCell(world, displayed, transform, {previewLocomotion}) : null;
    if (hit) {
      show('map-cell-inspect', `${hit.detail}${info?.inBounds ? ' · ' + info.text : ''}`);
    } else if (info) {
      show('map-cell-inspect', info.text);
    }
    if (['occupancy', 'safety_envelope', 'landmarks', 'topology'].includes(atlasMap) || event.type === 'click') {
      paintMap(displayed);
    }
  };
  el('map').addEventListener('pointerleave', () => {
    hoverWorldXY = null;
    if (['occupancy', 'safety_envelope'].includes(atlasMap)) paintMap(displayed);
  });
  el('map').addEventListener('pointermove', updateCellInspect);
  el('map').addEventListener('click', updateCellInspect);
  el('view-campus-3d').onclick=()=>{
    endMapGesture();viewChosen=true;local=false;campus3d=true;paintMap(displayed);
  };
  el('view-follow').onclick=()=>{
    followGlobal = !followGlobal;
    el('view-follow').setAttribute('aria-pressed', String(followGlobal));
    paintMap(displayed);
  };
  el('view-task').onclick=()=>{
    const bounds=missionFocusBounds(displayed);
    if(!campus.registered || !validBounds(bounds))return;
    followGlobal = false;
    el('view-follow')?.setAttribute('aria-pressed', 'false');
    const [x,y,u,v]=bounds;
    if(campus3d){campus.focusModel(bounds);return;}
    const canvas=el('map'), [w,s,e,n]=campus.info.bounds, sideways=canvas.dataset.siteOrientation==='north-right';
    const fit=(dx,dy)=>Math.min((canvas.clientWidth-48)/(sideways?dy:dx),(canvas.clientHeight-48)/(sideways?dx:dy));
    cameras.global.center=[(x+u)/2,(y+v)/2];
    cameras.global.zoom=clampCamera(fit(u-x,v-y)/fit(e-w,n-s),.55,256);
    paintMap(displayed);
  };
  el('route-inset').onclick=()=>el('view-task').click();
  el('view-reset').addEventListener('click',()=>{
    followGlobal = false;
    el('view-follow')?.setAttribute('aria-pressed', 'false');
    if(campus3d)campus.resetModel();
  });
  el('show-details').onclick = () => {
    el('details').hidden = !el('details').hidden;
    el('show-details').setAttribute('aria-expanded', String(!el('details').hidden));
  };
  new ResizeObserver(() => paintMap(displayed)).observe(el('map'));
  paint(null);
  read();
  setInterval(read, 600);
}
