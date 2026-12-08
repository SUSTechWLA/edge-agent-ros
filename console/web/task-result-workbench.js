// SDD-092: Hot-swappable Console UI plugin "task-result-workbench@2.2.0".
// Schema-driven declarative block rendering engine for "edge.task_presentation.v1".
// Any backend tool, skill, Agent planner, or future plugin can return a structured
// presentation JSON payload and have it rendered dynamically with consistent luxury
// robotics HUD aesthetics and strict XSS/write-mode safety.
'use strict';

export const PRESENTATION_SCHEMA = 'edge.task_presentation.v1';

const ALLOWED_TONES = new Set(['ok', 'info', 'warn', 'danger']);
const WRITE_ACTION_KINDS = new Set(['prefill', 'new_task', 'pause', 'resume']);
const ALLOWED_ACTION_KINDS = new Set(['prefill', 'new_task', 'copy', 'open_sensor', 'switch_view', 'clear_preview', 'pause', 'resume', 'link']);
const DATA_IMG_RE = /^data:image\/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]{1,2800000}$/;
const SAFE_LINK_RE = /^(?:#[A-Za-z0-9_?=&/%.-]{0,256}|\/(?!\/)[A-Za-z0-9_?=&/%.-]{0,256})$/;
const MOTION_TOOLS = new Set(['navigate_survey_place', 'inspect', 'survey_area', 'move_to_pose', 'relocalize_outdoor_pose']);

const TOOL_LABELS = {
  status: '读取机器人状态',
  preview_survey_route: '只读路线试算',
  navigate_survey_place: '语义与拓扑导航',
  inspect: '局部坐标巡检',
  survey_area: '自主探索建图',
  relocalize_outdoor_pose: '全局重定位',
  manage_scan_session: '扫描会话控制',
};

const RTK_QUALITY_LABELS = {
  4: 'RTK_FIXED · 厘米级固定解',
  5: 'RTK_FLOAT · 浮点解',
  2: 'DGPS · 差分定位',
  1: 'GPS · 单点定位',
  0: 'NO_FIX · 无定位解',
};

const MISSING_CAP_LABELS = {
  image: '相机图像抓拍 (image)',
  video: '视频录制 (video)',
  grasp: '机械臂抓取操作 (grasp)',
  temperature: '温度/红外测量 (temperature)',
  battery: '电池电量遥测 (battery)',
  audio: '语音录放/广播 (audio)',
  recognition: '车牌/人脸/仪表识别 (recognition)',
  actuation: '外部设备开关/阀门控制 (actuation)',
  errand: '外部购送/跑腿服务 (errand)',
  aerial: '空中飞行越障 (aerial)',
  communication: '外部通信呼叫 (communication)',
  data_destruction: '受保护地图/账本销毁 (data_destruction)',
};

function explainUncompletable(detail) {
  const raw = String(detail || '').trim();
  if (raw.includes('当前能力目录缺少任务要求的产物或测量：')) {
    const tail = raw.split('：')[1]?.trim() || '';
    const readable = tail.split(/[、,，\s]+/).filter(Boolean).map(k => MISSING_CAP_LABELS[k] || k).join('、') || tail;
    return {
      category: '无法完成 · 缺少能力插件',
      reasonShort: `缺少能力：${readable}`,
      text: `无法完成该任务：当前站点能力目录未提供所需能力（${readable}）。系统已在规划阶段安全拦截，未派发任何底盘运动。`,
      suggestion: '核对所需能力的注册状态，或选择目录中已有的指令',
    };
  }
  if (['需要连接部署方配置的模型规划器', '规划器输出缺少合法步骤', 'adapter unavailable', '当前能力无法完成此任务'].some(t => raw.includes(t))) {
    return {
      category: '无法完成 · 超出当前指令范围',
      reasonShort: '规划器未提供可执行步骤',
      text: `无法完成该任务：${raw}。`,
      suggestion: '可修改指令，或核对规划器状态后重试',
    };
  }
  if (['未找到', 'unknown_place', '不在已确认', '没有匹配', '无法识别', '无此地点'].some(t => raw.includes(t))) {
    return {
      category: '无法完成 · 地图无此目标',
      reasonShort: raw.slice(0, 96),
      text: `无法完成该任务：${raw}。当前已发布地图中未找到对应地点，本任务未派发运动。`,
      suggestion: '请在地图「2 语义地标」层点选已建图设施，或改用已确认地点名称',
    };
  }
  return {
    category: '无法完成 · 安全边界拦截',
    reasonShort: raw.slice(0, 96) || '触发能力或安全边界拦截',
    text: `无法完成该任务：${raw || '当前机器人能力或安全护栏不允许执行该请求，未派发任何运动。'}`,
    suggestion: '请核对失败说明后点击「修改指令重试」',
  };
}

const SKIP_INTROSPECT = new Set([
  'presentation', 'planned_path', 'path', 'raw', 'points', 'cells', 'cells_rle', 'trace_id', 'operation_id', 'map_ref',
]);

function fin(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

function fmtNum(v, digits = 2) {
  return fin(v) ? Number(v).toFixed(digits) : '—';
}

function clip(v, limit = 240) {
  if (v == null) return '';
  const s = String(v).trim();
  return s.length <= limit ? s : s.slice(0, limit - 1) + '…';
}

function safeTone(v, fallback = 'info') {
  const s = String(v || '').trim().toLowerCase();
  return ALLOWED_TONES.has(s) ? s : fallback;
}

function safeMediaSrc(src) {
  if (typeof src !== 'string') return null;
  const s = src.trim();
  if (!s) return null;
  if (s.startsWith('/') && !s.startsWith('//') && s.length <= 512 && !/[\r\n\x00]/.test(s)) return s;
  if (DATA_IMG_RE.test(s)) return s;
  return null;
}

function safeLinkHref(href) {
  if (typeof href !== 'string') return null;
  const s = href.trim();
  return SAFE_LINK_RE.test(s) ? s : null;
}

function formatProviderBadge(provider) {
  const raw = String(provider || '').trim();
  if (!raw) return '等待规划';
  if (raw === 'local' || raw.startsWith('local/')) return '0-LLM 本地确定性规划';
  if (raw.startsWith('skill/') || raw.startsWith('skill:')) return '0-LLM Skill · ' + raw.slice(6);
  if (raw.startsWith('planner.')) return '0-LLM 规则护栏 · ' + raw.slice(8);
  return 'LLM 编排 · ' + raw;
}

function stepStatusInfo(status) {
  const s = String(status || 'PENDING').toUpperCase();
  if (s === 'SUCCEEDED' || s === 'VERIFIED') return { code: 'ok', text: '已核验' };
  if (s === 'RUNNING' || s === 'WAITING') return { code: 'active', text: '执行中' };
  if (s === 'PAUSED') return { code: 'warn', text: '已暂停' };
  if (s === 'BLOCKED' || s === 'FAILED' || s === 'REJECTED' || s === 'CANCELED') return { code: 'warn', text: '已阻断' };
  return { code: 'pending', text: '待执行' };
}

function humanKey(key) {
  const k = String(key || '').trim();
  const suffixes = [['_mps', ' (m/s)'], ['_m', ' (m)'], ['_s', ' (s)'], ['_ms', ' (ms)'], ['_pct', ' (%)'], ['_deg', ' (°)'], ['_c', ' (°C)'], ['_v', ' (V)']];
  for (const [suf, unit] of suffixes) {
    if (k.endsWith(suf) && k.length > suf.length) return k.slice(0, -suf.length).replace(/_/g, ' ').trim() + unit;
  }
  return k.replace(/_/g, ' ').trim();
}

function introspectEvidenceBlocks(evidence, title = '结构化结果') {
  if (!evidence || typeof evidence !== 'object' || Array.isArray(evidence)) return [];
  const metrics = [];
  const gauges = [];
  const kv = [];
  const extras = [];
  for (const [k, val] of Object.entries(evidence).slice(0, 36)) {
    if (SKIP_INTROSPECT.has(k) || k.startsWith('_')) continue;
    const label = humanKey(k);
    if (typeof val === 'boolean') {
      kv.push({ key: label, value: val ? '是' : '否', tone: val ? 'ok' : 'warn' });
    } else if (fin(val)) {
      if (k.endsWith('_pct') && val >= 0 && val <= 100) {
        gauges.push({ label, value_text: `${val.toFixed(1)}%`, ratio: val / 100, tone: val >= 40 ? 'ok' : val >= 20 ? 'warn' : 'danger' });
      } else {
        const text = Number.isInteger(val) ? String(val) : Number(val.toFixed(3)).toString();
        if (metrics.length < 4) metrics.push({ label, value: text, mono: true, emphasis: metrics.length < 2 });
        else kv.push({ key: label, value: text, mono: true });
      }
    } else if (typeof val === 'string' && val.trim()) {
      const s = val.trim();
      if (s.length > 120) extras.push({ type: 'text', title: label, body: clip(s, 2000) });
      else if (metrics.length < 4 && s.length <= 36) metrics.push({ label, value: s });
      else kv.push({ key: label, value: s });
    } else if (Array.isArray(val) && val.length && val.slice(0, 10).every(r => r && typeof r === 'object' && !Array.isArray(r))) {
      const cols = [];
      for (const r of val.slice(0, 10)) {
        for (const ck of Object.keys(r)) {
          if (!cols.includes(ck) && cols.length < 6) cols.push(ck);
        }
      }
      if (cols.length) {
        extras.push({
          type: 'table',
          title: label,
          columns: cols.map(humanKey),
          rows: val.slice(0, 20).map(r => cols.map(c => ({ text: clip(r[c] ?? '—', 96) }))),
        });
      }
    }
  }
  const out = [];
  if (metrics.length) out.push({ type: 'metrics', title: extras.length ? '' : title, items: metrics });
  if (gauges.length) out.push({ type: 'gauge_list', items: gauges });
  out.push(...extras);
  if (kv.length) out.push({ type: 'kv_list', items: kv.slice(0, 24) });
  return out.slice(0, 6);
}

function normalizeMapOverlay(raw, taskId) {
  if (!raw || typeof raw !== 'object' || raw.kind !== 'route_preview') return null;
  const pts = (Array.isArray(raw.points) ? raw.points : [])
    .slice(0, 400)
    .map(p => (Array.isArray(p) && p.length >= 2 && fin(p[0]) && fin(p[1])
      ? [Number(p[0]), Number(p[1])]
      : (p && fin(p.x) && fin(p.y) ? [Number(p.x), Number(p.y)] : null)))
    .filter(Boolean);
  if (pts.length < 2) return null;
  const destName = clip(raw.destination_name || raw.destinationName || '', 64);
  const lengthM = fin(raw.length_m) ? raw.length_m : (fin(raw.lengthM) ? raw.lengthM : null);
  return {
    kind: 'route_preview',
    taskId: taskId || raw.taskId || '',
    frame: clip(raw.frame || '', 48),
    map_ref: raw.map_ref ? {id: raw.map_ref.id, revision: raw.map_ref.revision, frame: raw.map_ref.frame} : null,
    label: clip(raw.label || '试算路线（未派发）', 80),
    destinationName: destName,
    destination_name: destName,
    lengthM,
    length_m: lengthM,
    points: pts,
  };
}

function sanitizeEntityBinding(raw) {
  if (!raw || Object.keys(raw).length !== 4) return null;
  const {entity_id, label, map_id, map_revision} = raw;
  if (typeof label !== 'string' || !label.trim() || label.trim().length > 128 ||
      typeof entity_id !== 'string' || !/^[A-Za-z0-9_.:-]{3,80}$/.test(entity_id) ||
      ![map_id,map_revision].every(v => typeof v === 'string' && /^[A-Za-z0-9_.:-]{1,128}$/.test(v))) return null;
  return { entity_id, label, map_id, map_revision };
}

function motionDispatchStatus(task, steps) {
  const motionIndices = [];
  for (let i = 0; i < steps.length; i++) {
    const s = steps[i];
    if (Boolean(s?.physical_pin) || MOTION_TOOLS.has(String(s?.tool || ''))) motionIndices.push(i);
  }
  const state = String(task?.state || 'PLANNING').toUpperCase();
  if (!motionIndices.length) return state === 'RECOVERY_REQUIRED' ? 'unknown' : 'confirmed_zero';
  const events = Array.isArray(task?.events) ? task.events : [];
  const dispatchedOps = new Set();
  const dispatchedSteps = new Set();
  for (const ev of events) {
    if (!ev || typeof ev !== 'object') continue;
    if (['dispatch', 'tool.request', 'ros.request'].includes(String(ev.kind || ''))) {
      if (ev.operation_id) dispatchedOps.add(String(ev.operation_id));
      if (Number.isInteger(ev.step)) dispatchedSteps.add(ev.step);
    }
  }
  let hasUnknown = state === 'RECOVERY_REQUIRED';
  for (const idx of motionIndices) {
    const s = steps[idx];
    const ev = s?.evidence && typeof s.evidence === 'object' ? s.evidence : {};
    const st = String(s?.status || s?.state || 'PENDING').toUpperCase();
    if (
      ev.motion_dispatched === true ||
      ev.motion_operation_id ||
      s.ros_binding === 'bound'
    ) {
      return 'dispatched';
    }
    if (ev.motion_dispatched === false) continue;
    const opId = String(s?.operation_id || '');
    if (
      opId ||
      dispatchedSteps.has(idx) ||
      (opId && dispatchedOps.has(opId)) ||
      st !== 'PENDING'
    ) {
      hasUnknown = true;
    }
  }
  return hasUnknown ? 'unknown' : 'confirmed_zero';
}

function normalizeCapabilitiesMap(capabilities) {
  const out = {};
  if (!capabilities) return out;
  let list = null;
  if (Array.isArray(capabilities)) list = capabilities;
  else if (typeof capabilities === 'object') {
    if (Array.isArray(capabilities.capabilities)) list = capabilities.capabilities;
    else {
      for (const [k, v] of Object.entries(capabilities)) {
        if (v && typeof v === 'object') out[String(v.id || k).trim()] = v;
      }
      return out;
    }
  }
  for (const cap of list || []) {
    if (cap && typeof cap === 'object' && cap.id) out[String(cap.id).trim()] = cap;
  }
  return out;
}

function extractPublishedPlaces(snapshot) {
  const places = [];
  const seen = new Set();
  const pushPlace = (name, meta = {}) => {
    const n = clip(name, 64);
    if (!n) return;
    const key = `${meta.entity_id || ''}|${n}`;
    if (seen.has(key)) return;
    seen.add(key);
    const binding = sanitizeEntityBinding({
      entity_id: meta.entity_id,
      label: n,
      map_id: meta.map_id,
      map_revision: meta.map_revision,
    });
    if (binding) places.push({
      name: n,
      zone_label: clip(meta.zone_label || '', 64),
      ...(binding ? { entity_id: binding.entity_id, entity_binding: binding } : {}),
    });
  };
  const pub = snapshot?.publication;
  const pubRef = pub?.map_ref;
  if (Array.isArray(pub?.map_atlas?.landmarks)) {
    for (const lm of pub.map_atlas.landmarks.slice(0, 16)) {
      const st = String(lm?.status || lm?.state || '').toLowerCase();
      if (st === 'confirmed') {
        pushPlace(lm.name || lm.label, {
          entity_id: lm.entity_id || lm.id,
          map_id: pubRef?.id,
          map_revision: pubRef?.revision,
          zone_label: lm.zone_label || '',
        });
      }
    }
  }
  return places.slice(0, 8);
}

function deriveReadyChips(capabilities, snapshot) {
  const caps = normalizeCapabilitiesMap(capabilities);
  if (!Object.keys(caps).length) return [];
  const places = extractPublishedPlaces(snapshot);
  const chips = [];
  if (caps.status?.effect === 'read') {
    chips.push({ label: '查询当前位置与速度', prefill: '现在速度多少？', sub: 'status · 只读', requires_write: true });
    const rtk = snapshot?.sources?.rtk;
    if (rtk?.fresh === true) {
      chips.push({ label: '查询 WGS84 经纬度', prefill: '查一下当前经纬度', sub: 'status · RTK', requires_write: true });
    }
  }
  if (caps.preview_survey_route?.effect === 'read' && places.length) {
    const p0 = places[0];
    chips.push({
      label: `试算到 ${p0.name} 的路线`,
      prefill: `${p0.name}怎么走？`,
      sub: 'preview_survey_route · 只读',
      requires_write: true,
      ...(p0.entity_binding ? { entity_id: p0.entity_binding.entity_id, entity_binding: p0.entity_binding } : {}),
    });
  }
  if (caps.navigate_survey_place && places.length) {
    const p0 = places[0];
    chips.push({
      label: `前往 ${p0.name}`,
      prefill: `前往${p0.name}`,
      sub: p0.zone_label || 'navigate_survey_place',
      requires_write: true,
      ...(p0.entity_binding ? { entity_id: p0.entity_binding.entity_id, entity_binding: p0.entity_binding } : {}),
    });
  }
  for (const cid of Object.keys(caps).sort()) {
    if (chips.length >= 4) break;
    if (['status', 'preview_survey_route', 'navigate_survey_place', 'inspect', 'survey_area'].includes(cid)) continue;
    const cap = caps[cid];
    if (cap?.effect === 'read' && (!cap.parameters || !Object.keys(cap.parameters).length)) {
      const desc = clip(cap.description || cid, 40);
      chips.push({ label: desc, prefill: desc, sub: `${cid} · 只读`, requires_write: true });
    }
  }
  return chips.slice(0, 4);
}

function sanitizeAction(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const kind = String(raw.kind || '').trim().toLowerCase();
  const label = clip(raw.label, 48);
  if (!ALLOWED_ACTION_KINDS.has(kind) || !label) return null;
  const act = {
    id: clip(raw.id || kind, 48),
    kind,
    label,
    style: raw.style === 'primary' ? 'primary' : 'secondary',
    requires_write: WRITE_ACTION_KINDS.has(kind) || Boolean(raw.requires_write),
  };
  if (kind === 'prefill') {
    const prompt = clip(raw.prompt, 400);
    if (!prompt) return null;
    act.prompt = prompt;
    const binding = sanitizeEntityBinding(raw.entity_binding);
    if (binding) act.entity_binding = binding;
  } else if (kind === 'copy') {
    const text = clip(raw.text, 400);
    if (!text) return null;
    act.text = text;
  } else if (kind === 'open_sensor') {
    const sensor = clip(raw.sensor, 48);
    if (!sensor) return null;
    act.sensor = sensor;
  } else if (kind === 'switch_view') {
    act.mode = clip(raw.mode || 'chase', 24);
  } else if (kind === 'pause' || kind === 'resume') {
    if (raw.task_id) act.task_id = clip(raw.task_id, 96);
  } else if (kind === 'link') {
    const href = safeLinkHref(raw.href);
    if (!href) return null;
    act.href = href;
  }
  return act;
}

function extractCandidates(task, steps) {
  const out = [];
  const seen = new Set();
  const push = (item, ...sourceRefs) => {
    if (!item || !item.name) return;
    const name = String(item.name).trim();
    const key = (item.entity_id || '') + '|' + name;
    if (!name || seen.has(key)) return;
    seen.add(key);
    const refs = [...sourceRefs, item.map_ref, {id:item.map_id, revision:item.map_revision}].filter(r => r && typeof r === 'object');
    const ref = refs.find(r => r.id && r.revision) || {};
    const consistent = refs.every(r => ['id','revision'].every(k => r[k] == null || r[k] === ref[k]));
    const binding = sanitizeEntityBinding({
      entity_id: item.entity_id,
      label: name,
      map_id: consistent ? ref.id : null,
      map_revision: consistent ? ref.revision : null,
    });
    out.push({
      name,
      entityId: item.entity_id || null,
      zoneLabel: item.zone_label || '',
      ocrText: item.ocr_text || '',
      topoDistanceM: fin(item.topo_distance_m) ? item.topo_distance_m : null,
      entityBinding: (item.state || item.status) === 'confirmed' ? binding : null,
    });
  };
  for (const st of steps) {
    const evRef = st?.evidence?.map_ref || null;
    const dest = st?.evidence?.destination;
    const destRef = dest?.map_ref || evRef;
    if (dest?.state === 'ambiguous' && Array.isArray(dest.candidates)) dest.candidates.forEach(c => push(c, evRef, destRef));
    if (Array.isArray(st?.evidence?.candidates)) st.evidence.candidates.forEach(c => push(c, evRef));
  }
  if (!out.length && typeof task?.detail === 'string') {
    const m = task.detail.match(/(?:完整名称|候选|指定编号)[：:]\s*([^\n。]+)/);
    if (m && m[1]) {
      for (const part of m[1].split(/[、,，/]+/)) {
        const name = part.trim();
        if (name && name.length <= 48) push({ name });
      }
    }
  }
  return out.slice(0, 8);
}

function zoneLabelAt(snapshot, x, y) {
  if (!fin(x) || !fin(y)) return '';
  return snapshot?.sources?.semantics?.data?.zones?.find(z =>
    Array.isArray(z?.bounds) && z.bounds.length === 4 &&
    x >= z.bounds[0] && x <= z.bounds[2] && y >= z.bounds[1] && y <= z.bounds[3]
  )?.label || '';
}

function buildStepperBlock(task, steps, isError) {
  const items = [{
    label: '意图解析',
    sub: formatProviderBadge(task.provider),
    status: steps.length > 0 ? 'ok' : isError ? 'warn' : 'active',
  }];
  for (const st of steps.slice(0, 11)) {
    const mapped = stepStatusInfo(st.status || st.state);
    let label = TOOL_LABELS[st.tool] || st.tool || '步骤';
    if (st.tool === 'status' && (st.status_frame === 'WGS84' || st.evidence?.frame === 'WGS84')) {
      label = '读取 WGS84 经纬度';
    }
    let sub = mapped.text;
    if (st.args?.place) sub = clip(st.args.place, 26);
    else if (Array.isArray(st.args?.points) && st.args.points.length) {
      const p0 = st.args.points[0];
      sub = Array.isArray(p0) && p0.length >= 2 ? `(${fmtNum(p0[0])}, ${fmtNum(p0[1])}) m` : `${st.args.points.length} 点`;
    } else if (st.evidence?.destination?.name) {
      sub = clip(st.evidence.destination.name, 26);
    }
    items.push({ label, sub, status: mapped.code });
  }
  return { type: 'stepper', items };
}

export function normalizePresentation(task, snapshot = null, opts = {}) {
  if (!task || typeof task !== 'object' || !task.id) return null;
  const taskId = String(task.id);
  const state = String(task.state || 'PLANNING').toUpperCase();
  const steps = Array.isArray(task.steps) ? task.steps.filter(s => s && typeof s === 'object') : [];
  const tools = steps.map(s => String(s.tool || ''));
  const hasMotionTool = steps.some(s => Boolean(s.physical_pin) || MOTION_TOOLS.has(String(s.tool || '')));
  const motionStatus = motionDispatchStatus(task, steps);
  const terminal = ['SUCCEEDED', 'FAILED', 'BLOCKED', 'CANCELED', 'REJECTED'].includes(state);
  const isError = ['BLOCKED', 'FAILED', 'REJECTED', 'RECOVERY_REQUIRED'].includes(state);
  const engineBadge = formatProviderBadge(task.provider);
  const queryText = clip(task.text || '', 140);
  const defaultTitle = queryText ? `「${queryText}」` : `任务 ${taskId}`;
  const stepperBlock = buildStepperBlock(task, steps, isError);
  const liveCaps = opts?.capabilities || null;

  // 1. Prefer authoritative server/plugin edge.task_presentation.v1 JSON payload!
  let rawPres = null;
  if (task.presentation?.schema === PRESENTATION_SCHEMA) {
    rawPres = task.presentation;
  } else {
    for (let i = steps.length - 1; i >= 0; i--) {
      if (steps[i]?.evidence?.presentation?.schema === PRESENTATION_SCHEMA) {
        rawPres = steps[i].evidence.presentation;
        break;
      }
    }
  }

  const ledgerCard = ['status_query', 'boundary', 'ambiguous', 'route_preview', 'motion_fault', 'recovery_required'].includes(rawPres?.kind);
  if (rawPres && !ledgerCard && (!isError || motionStatus === 'confirmed_zero')) {
    const blocks = (Array.isArray(rawPres.blocks) ? rawPres.blocks : []).slice(0, 12).map(b => ({ ...b }));
    if (!blocks.some(b => b?.type === 'stepper')) blocks.unshift(stepperBlock);
    const actions = (Array.isArray(rawPres.actions) ? rawPres.actions : []).slice(0, 8).map(sanitizeAction).filter(Boolean);
    const overlay = normalizeMapOverlay(rawPres.map_overlay, taskId);

    const headline = clip(rawPres.headline || '', 360);
    const safeZeroMotion = Boolean(rawPres.zero_motion) && motionStatus === 'confirmed_zero';

    return {
      schema: PRESENTATION_SCHEMA,
      taskId,
      task_id: taskId,
      state,
      terminal,
      kind: clip(rawPres.kind || 'custom', 48),
      tone: safeTone(rawPres.tone, state === 'SUCCEEDED' ? 'ok' : isError ? 'warn' : 'info'),
      category: clip(rawPres.category || '任务结果', 48),
      engine_badge: clip(rawPres.engine_badge || engineBadge, 64),
      providerBadge: clip(rawPres.engine_badge || engineBadge, 64),
      zero_motion: safeZeroMotion,
      zeroMotion: safeZeroMotion,
      title: clip(rawPres.title || defaultTitle, 160),
      queryText,
      headline,
      blocks,
      actions,
      map_overlay: overlay,
      previewRoute: overlay,
    };
  }

  // 2. Isomorphic client-side fallback for older Agents or offline tests without task.presentation
  const tone = state === 'SUCCEEDED' ? 'ok' : (isError || state === 'PAUSED') ? 'warn' : 'info';
  const statusSteps = steps.filter(s => s.tool === 'status');
  const lastStatus = statusSteps.at(-1) || null;
  const previewStep = steps.find(s => s.tool === 'preview_survey_route') || null;
  const navStep = [...steps].reverse().find(s => s.tool === 'navigate_survey_place') || null;
  const inspectStep = [...steps].reverse().find(s => s.tool === 'inspect') || null;
  const isGnss = Boolean(lastStatus && (lastStatus.status_frame === 'WGS84' || lastStatus.evidence?.frame === 'WGS84'));
  const isPureStatus = steps.length > 0 && tools.every(t => t === 'status');
  const isPurePreview = steps.length > 0 && tools.every(t => t === 'preview_survey_route');
  const isCompound = steps.length >= 2 && hasMotionTool;
  const candidates = isError ? extractCandidates(task, steps) : [];
  const isAmbiguous = isError && (candidates.length > 0 || /对应多个地点|歧义/.test(String(task.detail || '')));

  let kind = 'motion';
  let category = '任务执行';
  let zeroMotion = false;
  if (isAmbiguous && motionStatus === 'confirmed_zero') { kind = 'ambiguous'; category = '多目标消歧'; zeroMotion = true; }
  else if (isPureStatus && isGnss) { kind = 'gnss_query'; category = 'WGS84 经纬度查询'; zeroMotion = true; }
  else if (isError && motionStatus === 'confirmed_zero') { kind = 'boundary'; category = '安全边界拦截'; zeroMotion = true; }
  else if (isError && motionStatus !== 'confirmed_zero') {
    kind = (state === 'RECOVERY_REQUIRED' || motionStatus === 'unknown') ? 'recovery_required' : 'motion_fault';
    category = motionStatus === 'unknown' ? '运动待核查 · 禁止盲目重发' : '运动执行受阻';
    zeroMotion = false;
  }
  else if (isPurePreview) { kind = 'route_preview'; category = '只读路线试算'; zeroMotion = true; }
  else if (isPureStatus) { kind = 'status_query'; category = '实时状态查询'; zeroMotion = true; }
  else if (isCompound) { kind = 'compound'; category = '多步复合任务'; }
  else if (navStep) { kind = 'navigation'; category = /所有|全部|逐个|巡检/.test(queryText) ? '批量设施巡检' : '语义导航'; }
  else if (inspectStep) { kind = 'inspect'; category = '局部坐标巡检'; }
  else if (steps.length) { kind = 'custom_tool'; category = TOOL_LABELS[tools.at(-1)] || tools.at(-1) || '工具查询'; zeroMotion = !hasMotionTool; }

  const blocks = [stepperBlock];
  const actions = [];
  let overlay = null;
  let headline = clip(task.detail || '', 320);

  if (kind === 'gnss_query' && lastStatus?.evidence) {
    const ev = lastStatus.evidence;
    const lat = ev.latitude, lon = ev.longitude;
    const latStr = fin(lat) ? `${Math.abs(lat).toFixed(7)}° ${lat >= 0 ? 'N' : 'S'}` : '—';
    const lonStr = fin(lon) ? `${Math.abs(lon).toFixed(7)}° ${lon >= 0 ? 'E' : 'W'}` : '—';
    const q = ev.fix_quality;
    const qLabel = Number.isInteger(q) && RTK_QUALITY_LABELS[q] ? RTK_QUALITY_LABELS[q] : (ev.fix_status ? String(ev.fix_status) : (q != null ? `Q=${q}` : '未知'));
    const qTone = (q === 4 || String(ev.fix_status || '').toUpperCase().includes('FIXED')) ? 'ok' : (q === 5 || String(ev.fix_status || '').toUpperCase().includes('FLOAT')) ? 'info' : 'warn';
    const ageStr = fin(ev.age_s) ? `${ev.age_s.toFixed(2)} s` : '—';
    blocks.push({
      type: 'metrics',
      columns: 4,
      items: [
        { label: '纬度 · Latitude', value: latStr, mono: true, emphasis: true },
        { label: '经度 · Longitude', value: lonStr, mono: true, emphasis: true },
        { label: 'GNSS / RTK 解算质量', value: qLabel, tone: qTone },
        { label: '观测源与鲜度', value: `${ev.source || '/rtk/gngga'} · ${ageStr}`, mono: true },
      ],
    });
    if (fin(lat) && fin(lon)) {
      headline = `已获取实时 WGS84 坐标 ${latStr}，${lonStr}`;
      actions.push({ id: 'copy-gnss', kind: 'copy', label: '复制经纬度', style: 'primary', requires_write: false, text: `${lat.toFixed(7)}, ${lon.toFixed(7)}` });
    } else if (!headline) {
      headline = '当前无有效 WGS84 经纬度读数';
    }
    actions.push({ id: 'open-rtk', kind: 'open_sensor', label: '打开 GPS-RTK 浮窗', style: 'secondary', requires_write: false, sensor: 'rtk' });
  } else if (kind === 'status_query' && lastStatus?.evidence) {
    const ev = lastStatus.evidence;
    const src = ev;
    const x = fin(src.x) ? src.x : null;
    const y = fin(src.y) ? src.y : null;
    const yaw = fin(src.yaw) ? src.yaw : null;
    const v = fin(src.speed) ? src.speed : (fin(src.v) ? src.v : null);
    const w = fin(src.yaw_rate) ? src.yaw_rate : (fin(src.w) ? src.w : null);
    const frame = src.frame || '坐标系未上报';
    const headingDeg = fin(yaw) ? Number(((yaw * 180) / Math.PI).toFixed(1)) : null;
    const zone = zoneLabelAt(snapshot, x, y);
    let motionVal = '等待速度读数';
    let motionTone = 'warn';
    let motionHead = '已读取实时位姿状态';
    if (fin(v) && fin(w)) {
      const nearZero = Math.abs(v) <= 0.02 && Math.abs(w) <= 0.05;
      motionVal = nearZero ? '单帧静止读数（仅本次采样）' : '底盘行驶中（单帧采样）';
      motionTone = nearZero ? 'ok' : 'info';
      motionHead = nearZero ? '单帧采样速度近零（只读查询）' : '底盘正在移动（只读采样）';
    } else if (fin(v)) {
      if (Math.abs(v) > 0.02) {
        motionVal = '底盘行驶中（单帧线速非零）';
        motionTone = 'info';
        motionHead = '底盘正在移动（仅单帧线速读数）';
      } else {
        motionVal = '角速未上报（未判定停稳）';
        motionTone = 'warn';
        motionHead = '已读取单帧线速，缺少角速读数（未判定停稳）';
      }
    } else if (fin(w)) {
      motionVal = Math.abs(w) > 0.05 ? '本次采样底盘转动' : '线速未上报（未判定停稳）';
      motionTone = Math.abs(w) > 0.05 ? 'info' : 'warn';
      motionHead = '已读取单帧角速，缺少线速读数';
    }
    const velText = (fin(v) && fin(w)) ? `${fmtNum(v, 3)} m/s · ${fmtNum(w, 3)} rad/s` : (fin(v) ? `${fmtNum(v, 3)} m/s · 角速未上报` : fin(w) ? `线速未上报 · ${fmtNum(w, 3)} rad/s` : '—');
    blocks.push({
      type: 'metrics',
      columns: 4,
      items: [
        { label: `当前位置 (${frame})`, value: fin(x) && fin(y) ? `(${fmtNum(x)}, ${fmtNum(y)}) m` : '—', mono: true, emphasis: true, sub: zone },
        { label: '当前航向角', value: fin(headingDeg) ? `${headingDeg.toFixed(1)}°` : '—', mono: true, ...(fin(headingDeg) ? { visual: { kind: 'compass', deg: headingDeg } } : {}) },
        { label: '采样线速 / 角速', value: velText, mono: true },
        { label: '本次采样运动态', value: motionVal, tone: motionTone },
      ],
    });
    headline = (zone ? `位于「${zone}」· ` : '') + motionHead;
    actions.push(
      { id: 'focus-robot', kind: 'switch_view', label: '3D 视角聚焦车辆', style: 'primary', requires_write: false, mode: 'chase' },
      { id: 'open-chassis', kind: 'open_sensor', label: '查看底盘与轮速浮窗', style: 'secondary', requires_write: false, sensor: 'chassis' }
    );
  } else if (kind === 'route_preview' && previewStep?.evidence) {
    const ev = previewStep.evidence;
    const dest = ev.destination || {};
    const destName = dest.name || previewStep.args?.place || '目标地点';
    const destTag = [dest.ocr_text ? `[${dest.ocr_text}]` : '', dest.zone_label || ''].filter(Boolean).join(' · ');
    const lenM = fin(ev.planned_length_m) ? ev.planned_length_m : null;
    const path = Array.isArray(ev.planned_path) ? ev.planned_path : [];
    const frame = ev.map_ref?.frame || ev.start_pose?.frame || 'odom';
    const etaSub = fin(ev.estimated_travel_time_s) ? `预计行驶 ${ev.estimated_travel_time_s.toFixed(1)} s` : (ev.travel_time_reason === 'no_verified_route_speed' ? '缺核验速度，耗时未知' : '');
    blocks.push({
      type: 'metrics',
      columns: 4,
      items: [
        { label: '解析目标实体', value: destName, emphasis: true, sub: destTag || (dest.entity_id || '') },
        { label: '规划试算路程', value: lenM != null ? `${lenM.toFixed(2)} m` : '—', mono: true, emphasis: true, sub: etaSub },
        { label: '路径点数与坐标系', value: `${path.length} 点 · ${frame}`, mono: true },
        { label: '通行核验与安全态', value: ev.route_state === 'COMPLETE' || ev.route_state === 'WAYPOINT' ? '可通行 · 零运动派发' : (ev.route_state || '已试算 · 零运动派发'), tone: 'ok' },
      ],
    });
    overlay = normalizeMapOverlay({
      kind: 'route_preview',
      frame,
      map_ref: ev.map_ref,
      label: `试算 · ${destName}${lenM != null ? ' · ' + lenM.toFixed(1) + 'm' : ''}`,
      destination_name: destName,
      length_m: lenM,
      points: path,
    }, taskId);
    headline = lenM != null ? `到「${destName}」试算路径长 ${lenM.toFixed(2)} m（未下发任何运动指令）` : `已完成「${destName}」只读路线试算`;
    const previewBinding = sanitizeEntityBinding({
      entity_id: dest.entity_id,
      label: destName,
      map_id: ev.map_ref?.id,
      map_revision: ev.map_ref?.revision,
    });
    actions.push(
      {
        id: 'dispatch-preview',
        kind: 'prefill',
        label: `立即前往 ${destName} →`,
        style: 'primary',
        requires_write: true,
        prompt: `前往${destName}`,
        ...(previewBinding && dest.state === 'resolved' ? { entity_binding: previewBinding } : {}),
      },
      { id: 'view-2d', kind: 'switch_view', label: '2D 全图看试算路线', style: 'secondary', requires_write: false, mode: '2d' },
      { id: 'clear-preview', kind: 'clear_preview', label: '清除试算路线', style: 'secondary', requires_write: false }
    );
  } else if (kind === 'ambiguous') {
    blocks.push({ type: 'callout', tone: 'warn', text: headline || '检测到多个同名候选，请选择明确目标。' });
    if (candidates.length) {
      blocks.push({
        type: 'choice_chips',
        prompt: '请选择明确目标（点击预填确认）：',
        items: candidates.map(c => ({
          label: `前往 ${c.name}`,
          sub: [c.ocrText, c.zoneLabel, c.topoDistanceM != null ? `${c.topoDistanceM.toFixed(1)}m` : ''].filter(Boolean).join(' · '),
          candidate: c.name,
          zone_label: c.zoneLabel,
          entity_id: c.entityId,
          ...(c.entityBinding ? { entity_binding: c.entityBinding } : {}),
          prefill: `前往${c.name}`,
          requires_write: true,
        })),
      });
    }
  } else if (kind === 'boundary') {
    const exp = explainUncompletable(headline);
    category = exp.category;
    headline = exp.text;
    if (stepperBlock.items.length === 1) {
      stepperBlock.items = [
        { label: '意图与能力核验', sub: '未通过 · 无法执行', status: 'warn' },
        { label: '底盘安全护栏', sub: '本任务零运动派发', status: 'ok' },
      ];
    }
    blocks.push({ type: 'callout', tone: 'warn', title: '任务无法完成 · 本任务未派发运动', text: exp.text });
    blocks.push({
      type: 'kv_list',
      items: [
        { key: '执行判定', value: '无法完成（未派发运动）', tone: 'warn' },
        { key: '拦截原因', value: exp.reasonShort },
        { key: '建议处理 / 扩展路径', value: exp.suggestion },
      ],
    });
    const readyChips = deriveReadyChips(liveCaps, snapshot);
    if (readyChips.length) {
      blocks.push({
        type: 'choice_chips',
        prompt: '当前站点已注册能力示例（来自能力目录与已发布地图）：',
        items: readyChips,
      });
    }
    if (queryText) actions.push({ id: 'edit-retry', kind: 'prefill', label: '修改指令重试', style: 'primary', requires_write: true, prompt: queryText });
    actions.push({ id: 'new-task', kind: 'new_task', label: '下发全新任务', style: 'secondary', requires_write: true });
  } else if (kind === 'recovery_required' || kind === 'motion_fault') {
    const motionStep = [...steps].reverse().find(s => Boolean(s.physical_pin) || MOTION_TOOLS.has(String(s.tool || '')));
    const ev = motionStep?.evidence || {};
    const opId = String(motionStep?.operation_id || ev.motion_operation_id || '');
    const isUnknown = kind === 'recovery_required';
    blocks.push({
      type: 'callout',
      tone: isUnknown ? 'danger' : 'warn',
      title: isUnknown ? '运动结果待核查 · 切勿盲目重复派发' : '运动执行受阻 / 已中止（非零运动）',
      text: headline || (isUnknown
        ? '运动步骤的物理执行结果未知，请按原操作核对调度记录和控制器见证。'
        : '运动步骤已派发但在执行期间受阻中止，请核对控制器与原运动面板的实际位姿与停车证据。'),
    });
    const kvItems = [
      { key: '运动派发事实', value: isUnknown && motionStatus === 'dispatched' ? '已派发运动，结果待核对' : isUnknown ? '派发或结果待核对' : '已派发运动后中止', tone: isUnknown ? 'danger' : 'warn' },
      { key: '账本状态', value: state, mono: true },
    ];
    if (opId) kvItems.push({ key: '原操作 ID', value: opId, mono: true });
    if (Array.isArray(ev.observed_xy) && ev.observed_xy.length >= 2) kvItems.push({ key: '最后观测位姿', value: `(${fmtNum(ev.observed_xy[0])}, ${fmtNum(ev.observed_xy[1])}) m`, mono: true });
    else kvItems.push({ key: '停稳核验', value: '以原运动面板与控制器为准', tone: 'warn' });
    blocks.push({ type: 'kv_list', items: kvItems });
    actions.push({ id: 'open-review', kind: 'link', label: '打开运行复盘核对原操作', style: 'primary', requires_write: false, href: `#review?task=${taskId}` });
  } else if (kind === 'navigation' || kind === 'inspect' || kind === 'compound') {
    const primary = navStep || inspectStep;
    const ev = primary?.evidence || {};
    const dest = ev.destination || {};
    const doneSteps = steps.filter(s => ['SUCCEEDED', 'VERIFIED'].includes(String(s.status || s.state || '').toUpperCase())).length;
    const items = [];
    if (dest.name || primary?.args?.place) items.push({ label: '当前目标', value: dest.name || primary.args.place, emphasis: true, sub: dest.zone_label || dest.entity_id || '' });
    if (Array.isArray(ev.observed_xy) && ev.observed_xy.length >= 2) items.push({ label: '最后观测位置', value: `(${fmtNum(ev.observed_xy[0])}, ${fmtNum(ev.observed_xy[1])}) m`, mono: true, tone: 'ok' });
    items.push({ label: '步骤进度', value: `${doneSteps} / ${steps.length} 步`, mono: true, tone: state === 'SUCCEEDED' ? 'ok' : 'info' });
    blocks.push({ type: 'metrics', columns: Math.min(4, Math.max(2, items.length)), items });
    if (steps.length >= 2) {
      blocks.push({ type: 'gauge_list', items: [{ label: '任务步骤完成度', value_text: `${doneSteps} / ${steps.length} 步`, ratio: doneSteps / steps.length, tone: doneSteps === steps.length ? 'ok' : 'info' }] });
    }
  } else if (steps.length) {
    blocks.push(...introspectEvidenceBlocks(steps.at(-1)?.evidence, category));
  }

  const canPause = Boolean(task.can_pause || ['PLANNING', 'RUNNING', 'WAITING', 'BLOCKED', 'RECOVERY_REQUIRED'].includes(state));
  const canResume = Boolean(task.can_resume || state === 'PAUSED');
  if (canPause && !['boundary', 'ambiguous'].includes(kind) && !(zeroMotion && isError)) actions.push({ id: 'pause', kind: 'pause', label: '暂停任务', style: 'secondary', requires_write: true, task_id: taskId });
  if (canResume) actions.push({ id: 'resume', kind: 'resume', label: '恢复任务', style: 'primary', requires_write: true, task_id: taskId });

  return {
    schema: PRESENTATION_SCHEMA,
    taskId,
    task_id: taskId,
    state,
    terminal,
    kind,
    tone,
    category,
    engine_badge: engineBadge,
    providerBadge: engineBadge,
    zero_motion: zeroMotion,
    zeroMotion,
    title: defaultTitle,
    queryText,
    headline,
    blocks,
    actions,
    map_overlay: overlay,
    previewRoute: overlay,
  };
}

// Backwards-compatible summary helper (SDD-092 tests & consumers)
export function summarizeTaskResult(task, snapshot = null, opts = {}) {
  const pres = normalizePresentation(task, snapshot, opts);
  if (!pres) return null;
  const metricsBlock = pres.blocks.find(b => b.type === 'metrics');
  const chipsBlock = pres.blocks.find(b => b.type === 'choice_chips');
  const copyAct = pres.actions.find(a => a.kind === 'copy');
  const dispatchAct = pres.actions.find(a => a.id === 'dispatch-preview');
  return {
    ...pres,
    categoryLabel: pres.category,
    metrics: (metricsBlock?.items || []).map(it => ({ ...it, compassDeg: it.visual?.kind === 'compass' ? it.visual.deg : null })),
    candidates: (chipsBlock?.items || []).map(c => ({
      name: c.candidate || c.label.replace(/^前往\s*/, ''),
      zoneLabel: c.zone_label || c.sub || '',
      prefill: c.prefill,
      entityId: c.entity_id || c.entity_binding?.entity_id || null,
      entityBinding: c.entity_binding || null,
    })),
    copyText: copyAct?.text || '',
    dispatchPrompt: dispatchAct?.prompt || '',
  };
}

function elNode(doc, tag, className = '', text = '') {
  const n = doc.createElement(tag);
  if (className) n.className = className;
  if (text !== '') n.textContent = text;
  return n;
}

function createCompassSvg(doc, deg) {
  const ns = 'http://www.w3.org/2000/svg';
  const create = typeof doc.createElementNS === 'function' ? t => doc.createElementNS(ns, t) : t => doc.createElement(t);
  const svg = create('svg');
  svg.setAttribute('viewBox', '0 0 28 28');
  svg.setAttribute('class', 'trw-compass');
  svg.setAttribute('aria-hidden', 'true');
  const circle = create('circle');
  circle.setAttribute('cx', '14');
  circle.setAttribute('cy', '14');
  circle.setAttribute('r', '11');
  const arrow = create('polygon');
  arrow.setAttribute('points', '14,4 18,16 14,13 10,16');
  arrow.setAttribute('transform', `rotate(${(90 - Number(deg || 0)).toFixed(1)} 14 14)`);
  svg.appendChild(circle);
  svg.appendChild(arrow);
  return svg;
}

function blockHeading(doc, title) {
  return title ? elNode(doc, 'div', 'trw-block-title', title) : null;
}

function renderBuiltinBlock(doc, block, env) {
  const { writesEnabled, context } = env;
  const type = String(block?.type || '').toLowerCase();

  if (type === 'stepper' && Array.isArray(block.items) && block.items.length) {
    const ol = elNode(doc, 'ol', 'trw-stepper');
    ol.setAttribute('aria-label', '任务执行步骤进度');
    block.items.forEach((step, idx) => {
      if (idx > 0) ol.append(elNode(doc, 'li', 'trw-step-sep', '›'));
      const li = elNode(doc, 'li', 'trw-step');
      li.dataset.status = step.status || 'pending';
      const mark = elNode(doc, 'span', 'trw-step-mark',
        step.status === 'ok' ? '✓' : step.status === 'warn' ? '!' : step.status === 'active' ? '●' : String(idx + 1));
      const body = elNode(doc, 'div', 'trw-step-body');
      body.append(elNode(doc, 'span', 'trw-step-label', step.label || '步骤'));
      if (step.sub) body.append(elNode(doc, 'span', 'trw-step-sub', step.sub));
      li.append(mark, body);
      ol.append(li);
    });
    return ol;
  }

  if (type === 'callout' && block.text) {
    const box = elNode(doc, 'div', 'trw-callout');
    box.dataset.tone = safeTone(block.tone, 'info');
    if (block.title) box.append(elNode(doc, 'strong', 'trw-callout-title', block.title));
    box.append(elNode(doc, 'p', 'trw-callout-text', block.text));
    return box;
  }

  if (type === 'metrics' && Array.isArray(block.items) && block.items.length) {
    const wrap = elNode(doc, 'div', 'trw-block');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    const grid = elNode(doc, 'div', 'trw-metrics');
    if (block.columns) grid.dataset.cols = String(block.columns);
    for (const m of block.items) {
      const tile = elNode(doc, 'div', 'trw-tile');
      if (m.tone) tile.dataset.tone = safeTone(m.tone);
      tile.append(elNode(doc, 'span', 'trw-tile-label', m.label || ''));
      const valRow = elNode(doc, 'div', 'trw-tile-val-row');
      if (m.visual?.kind === 'compass' && fin(m.visual.deg)) valRow.append(createCompassSvg(doc, m.visual.deg));
      valRow.append(elNode(doc, 'strong', 'trw-tile-value' + (m.mono ? ' trw-mono' : '') + (m.emphasis ? ' trw-emphasis' : ''), m.value ?? '—'));
      tile.append(valRow);
      if (m.sub) tile.append(elNode(doc, 'span', 'trw-tile-sub', m.sub));
      grid.append(tile);
    }
    wrap.append(grid);
    return wrap;
  }

  if (type === 'gauge_list' && Array.isArray(block.items) && block.items.length) {
    const wrap = elNode(doc, 'div', 'trw-block trw-gauges');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    for (const g of block.items) {
      const row = elNode(doc, 'div', 'trw-gauge-row');
      row.dataset.tone = safeTone(g.tone, 'info');
      const top = elNode(doc, 'div', 'trw-gauge-top');
      top.append(elNode(doc, 'span', 'trw-gauge-label', g.label || ''), elNode(doc, 'strong', 'trw-gauge-val trw-mono', g.value_text || '—'));
      const track = elNode(doc, 'div', 'trw-gauge-track');
      const fill = elNode(doc, 'div', 'trw-gauge-fill');
      const pct = fin(g.ratio) ? Math.max(2, Math.min(100, Math.round(g.ratio * 100))) : 0;
      if (fill.style) fill.style.width = pct + '%';
      fill.setAttribute('data-pct', String(pct));
      track.append(fill);
      row.append(top, track);
      if (g.sub) row.append(elNode(doc, 'span', 'trw-tile-sub', g.sub));
      wrap.append(row);
    }
    return wrap;
  }

  if (type === 'table' && Array.isArray(block.columns) && block.columns.length && Array.isArray(block.rows) && block.rows.length) {
    const wrap = elNode(doc, 'div', 'trw-block');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    const scroller = elNode(doc, 'div', 'trw-table-wrap');
    const table = elNode(doc, 'table', 'trw-table');
    const thead = elNode(doc, 'thead');
    const headTr = elNode(doc, 'tr');
    for (const col of block.columns) headTr.append(elNode(doc, 'th', '', String(col)));
    thead.append(headTr);
    const tbody = elNode(doc, 'tbody');
    for (const row of block.rows) {
      const tr = elNode(doc, 'tr');
      for (const cell of row) {
        const td = elNode(doc, 'td');
        const obj = cell && typeof cell === 'object' ? cell : { text: String(cell ?? '—') };
        if (obj.tone) {
          const badge = elNode(doc, 'span', 'trw-cell-badge', obj.text || '—');
          badge.dataset.tone = safeTone(obj.tone);
          td.append(badge);
        } else {
          if (obj.mono) td.className = 'trw-mono';
          td.textContent = obj.text || '—';
        }
        tr.append(td);
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    scroller.append(table);
    wrap.append(scroller);
    return wrap;
  }

  if (type === 'kv_list' && Array.isArray(block.items) && block.items.length) {
    const wrap = elNode(doc, 'div', 'trw-block');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    const dl = elNode(doc, 'dl', 'trw-kv-grid');
    for (const item of block.items) {
      const cell = elNode(doc, 'div', 'trw-kv-item');
      cell.append(elNode(doc, 'dt', 'trw-kv-key', item.key || ''));
      const dd = elNode(doc, 'dd', 'trw-kv-val' + (item.mono ? ' trw-mono' : ''), item.value ?? '—');
      if (item.tone) dd.dataset.tone = safeTone(item.tone);
      cell.append(dd);
      dl.append(cell);
    }
    wrap.append(dl);
    return wrap;
  }

  if (type === 'choice_chips' && Array.isArray(block.items) && block.items.length) {
    const wrap = elNode(doc, 'div', 'trw-candidates');
    if (block.prompt || block.title) wrap.append(elNode(doc, 'span', 'trw-cand-label', block.prompt || block.title));
    const row = elNode(doc, 'div', 'trw-cand-row');
    for (const c of block.items) {
      const btn = elNode(doc, 'button', 'trw-cand-btn');
      btn.type = 'button';
      const chipBinding = sanitizeEntityBinding(c.entity_binding);
      btn.disabled = !writesEnabled || Boolean(c.candidate && !chipBinding);
      if (c.candidate) btn.dataset.trwCandidate = c.candidate;
      if (chipBinding) { btn.dataset.trwMapId=chipBinding.map_id; btn.dataset.trwMapRevision=chipBinding.map_revision; }
      if (c.entity_id || c.entity_binding?.entity_id) btn.dataset.trwEntityId = c.entity_id || c.entity_binding.entity_id;
      btn.textContent = c.label + (c.sub ? ` (${c.sub})` : '');
      btn.onclick = () => { if (!btn.disabled) context?.onPrefill?.(c.prefill || c.label, chipBinding); };
      row.append(btn);
    }
    wrap.append(row);
    return wrap;
  }

  if (type === 'media' && Array.isArray(block.items) && block.items.length) {
    const valid = block.items.map(it => ({ ...it, src: safeMediaSrc(it?.src) })).filter(it => it.src);
    if (!valid.length) return null;
    const wrap = elNode(doc, 'div', 'trw-block');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    const grid = elNode(doc, 'div', 'trw-media-grid');
    for (const m of valid) {
      const fig = elNode(doc, 'figure', 'trw-media-card');
      const img = elNode(doc, 'img', 'trw-media-img');
      img.setAttribute('src', m.src);
      img.setAttribute('alt', m.alt || '观测图像');
      img.setAttribute('loading', 'lazy');
      fig.append(img);
      if (m.caption || m.meta) {
        const cap = elNode(doc, 'figcaption', 'trw-media-cap', [m.caption, m.meta].filter(Boolean).join(' · '));
        fig.append(cap);
      }
      grid.append(fig);
    }
    wrap.append(grid);
    return wrap;
  }

  if (type === 'text' && block.body) {
    const wrap = elNode(doc, 'div', 'trw-block trw-text-block');
    const h = blockHeading(doc, block.title);
    if (h) wrap.append(h);
    wrap.append(elNode(doc, 'p', 'trw-text-body', block.body));
    return wrap;
  }

  // json_fallback or unregistered custom block type
  if (block && typeof block === 'object') {
    const wrap = elNode(doc, 'div', 'trw-block trw-json-block');
    const h = blockHeading(doc, block.title || (type && type !== 'json_fallback' ? `扩展块 · ${type}` : '结构化数据'));
    if (h) wrap.append(h);
    const pre = elNode(doc, 'pre', 'trw-json-pre', JSON.stringify(block.data !== undefined ? block.data : block, null, 2));
    wrap.append(pre);
    return wrap;
  }
  return null;
}

export function apply(ctx) {
  const root = ctx.slot('task-result');
  const doc = root.ownerDocument;
  const customRenderers = new Map();
  let lastModel = null;
  let lastContext = null;
  let collapsed = false;
  let showJson = false;
  let activePreviewTaskId = null;
  let previewSignature = '';
  let dismissedPreviewTaskId = null;
  let lastRenderSig = '';
  let copyTimer = null;

  function clearPreview(userInitiated = false) {
    if (userInitiated && lastModel?.taskId) dismissedPreviewTaskId = lastModel.taskId;
    if (activePreviewTaskId !== null) {
      activePreviewTaskId = null;
      previewSignature = '';
      try { lastContext?.onPreviewRoute?.(null); } catch { /* ignore */ }
    }
  }

  function renderBlock(block, env) {
    const type = String(block?.type || '').toLowerCase();
    const custom = customRenderers.get(type);
    if (typeof custom === 'function') {
      try {
        const el = custom(block, { doc, writesEnabled: env.writesEnabled, context: env.context });
        if (el) return el;
      } catch (err) {
        const box = elNode(doc, 'div', 'trw-callout');
        box.dataset.tone = 'warn';
        box.append(elNode(doc, 'p', 'trw-callout-text', `扩展块「${type}」渲染异常，已安全降级：${err?.message || 'unknown'}`));
        return box;
      }
    }
    return renderBuiltinBlock(doc, block, env);
  }

  function renderCard(model, context) {
    root.replaceChildren();
    if (!model) {
      root.hidden = true;
      return;
    }
    root.hidden = false;
    const writesEnabled = context?.writesEnabled !== false;
    const card = elNode(doc, 'section', 'trw-card');
    card.dataset.tone = model.tone;
    card.dataset.kind = model.kind;
    card.dataset.state = model.state;
    card.dataset.schema = model.schema;
    card.setAttribute('aria-label', '自然语言任务过程与结果工作台');

    // 1. Header bar
    const head = elNode(doc, 'div', 'trw-head');
    const titleGroup = elNode(doc, 'div', 'trw-title-group');
    const pulse = elNode(doc, 'span', 'trw-dot');
    pulse.dataset.state = model.terminal ? (model.tone === 'ok' ? 'ok' : 'warn') : 'active';
    pulse.setAttribute('aria-hidden', 'true');
    titleGroup.append(
      pulse,
      elNode(doc, 'span', 'trw-pill trw-pill-cat', model.category),
      elNode(doc, 'span', 'trw-pill trw-pill-eng', model.engine_badge)
    );
    if (model.zero_motion) titleGroup.append(elNode(doc, 'span', 'trw-pill trw-pill-shield', '零运动派发'));
    titleGroup.append(elNode(doc, 'strong', 'trw-query', model.title));

    const headActions = elNode(doc, 'div', 'trw-head-actions');
    const jsonBtn = elNode(doc, 'button', 'trw-mini-btn' + (showJson ? ' trw-mini-active' : ''), 'JSON');
    jsonBtn.type = 'button';
    jsonBtn.dataset.trwAction = 'toggle-json';
    jsonBtn.setAttribute('aria-pressed', String(showJson));
    jsonBtn.onclick = () => {
      showJson = !showJson;
      lastRenderSig = '';
      renderCard(lastModel, lastContext);
    };
    const toggleBtn = elNode(doc, 'button', 'trw-mini-btn', collapsed ? '展开详情' : '收起详情');
    toggleBtn.type = 'button';
    toggleBtn.dataset.trwAction = 'toggle';
    toggleBtn.onclick = () => {
      collapsed = !collapsed;
      lastRenderSig = '';
      renderCard(lastModel, lastContext);
    };
    const closeBtn = elNode(doc, 'button', 'trw-mini-btn trw-close-btn', '×');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', '关闭结果工作台');
    closeBtn.dataset.trwAction = 'dismiss';
    closeBtn.onclick = () => {
      clearPreview(false);
      root.replaceChildren();
      root.hidden = true;
      lastModel = null;
      lastRenderSig = '';
      context?.onDismiss?.();
    };
    headActions.append(jsonBtn, toggleBtn, closeBtn);
    head.append(titleGroup, headActions);
    card.append(head);

    if (collapsed) {
      if (model.headline) card.append(elNode(doc, 'p', 'trw-headline trw-headline-compact', model.headline));
      root.append(card);
      return;
    }

    // 2. Render stepper first, then headline, then all declarative JSON blocks in order
    const env = { writesEnabled, context };
    let headlineInserted = false;
    const hasCallout = model.blocks.some(b => b.type === 'callout');
    for (const block of model.blocks) {
      const rendered = renderBlock(block, env);
      if (rendered) card.append(rendered);
      if (!headlineInserted && block.type === 'stepper' && model.headline && !hasCallout) {
        card.append(elNode(doc, 'p', 'trw-headline', model.headline));
        headlineInserted = true;
      }
    }
    if (!headlineInserted && model.headline && !hasCallout) {
      card.append(elNode(doc, 'p', 'trw-headline', model.headline));
    }

    // 3. Optional live protocol JSON inspector
    if (showJson) {
      const jsonWrap = elNode(doc, 'div', 'trw-block trw-json-block');
      jsonWrap.append(
        elNode(doc, 'div', 'trw-block-title', `协议载荷 · ${model.schema}`),
        elNode(doc, 'pre', 'trw-json-pre', JSON.stringify({
          schema: model.schema,
          kind: model.kind,
          tone: model.tone,
          category: model.category,
          zero_motion: model.zero_motion,
          headline: model.headline,
          blocks: model.blocks,
          map_overlay: model.map_overlay || undefined,
          actions: model.actions,
        }, null, 2))
      );
      card.append(jsonWrap);
    }

    // 4. Dynamic action footer
    const foot = elNode(doc, 'div', 'trw-actions');
    for (const act of model.actions) {
      if (act.kind === 'link' && act.href) {
        const a = elNode(doc, 'a', 'trw-btn' + (act.style === 'primary' ? ' trw-btn-primary' : ''), act.label);
        a.href = act.href;
        a.dataset.trwAction = act.id;
        foot.append(a);
        continue;
      }
      const btn = elNode(doc, 'button', 'trw-btn' + (act.style === 'primary' ? ' trw-btn-primary' : ''), act.label);
      btn.type = 'button';
      btn.dataset.trwAction = act.id;
      btn.disabled = Boolean(act.requires_write) && !writesEnabled;
      if (act.kind === 'prefill') {
        const actBinding = sanitizeEntityBinding(act.entity_binding);
        if (act.id === 'dispatch-preview' && !actBinding) btn.disabled = true;
        btn.onclick = () => { if (!btn.disabled) context?.onPrefill?.(act.prompt, actBinding); };
      } else if (act.kind === 'new_task') {
        btn.onclick = () => context?.onPrefill?.('', null);
      } else if (act.kind === 'copy') {
        btn.onclick = () => {
          try { navigator?.clipboard?.writeText?.(act.text); } catch { /* ignore */ }
          btn.textContent = '已复制 ✓';
          if (copyTimer) clearTimeout(copyTimer);
          copyTimer = setTimeout(() => { btn.textContent = act.label; }, 1800);
        };
      } else if (act.kind === 'open_sensor') {
        btn.onclick = () => context?.onOpenSensor?.(act.sensor);
      } else if (act.kind === 'switch_view') {
        btn.onclick = () => context?.onSwitchView?.(act.mode || 'chase');
      } else if (act.kind === 'clear_preview') {
        btn.onclick = () => clearPreview(true);
      } else if (act.kind === 'pause') {
        btn.onclick = () => context?.onPause?.(act.task_id || model.taskId);
      } else if (act.kind === 'resume') {
        btn.onclick = () => context?.onResume?.(act.task_id || model.taskId);
      }
      foot.append(btn);
    }
    const sessLink = elNode(doc, 'a', 'trw-link', '查看完整会话 →');
    sessLink.href = '#sessions?' + new URLSearchParams({ task: model.taskId });
    foot.append(sessLink);
    card.append(foot);

    root.append(card);
  }

  function update(task, context = {}) {
    lastContext = context;
    if (!task) {
      clearPreview(false);
      lastModel = null;
      lastRenderSig = '';
      root.replaceChildren();
      root.hidden = true;
      return null;
    }
    const prevId = lastModel?.taskId;
    if (prevId && prevId !== task.id) {
      collapsed = false;
      showJson = false;
      dismissedPreviewTaskId = null;
    }
    const model = normalizePresentation(task, context.snapshot || null, { capabilities: context.capabilities || null });
    lastModel = model;
    const expected = model?.map_overlay?.map_ref;
    const current = context.snapshot?.publication?.map_ref;
    const mapMatches = expected?.id && expected.revision && expected.frame && expected.id === current?.id &&
      expected.revision === current.revision && expected.frame === current.frame && expected.frame === model.map_overlay.frame;
    if (mapMatches && model.taskId !== dismissedPreviewTaskId) {
      const signature = JSON.stringify(model.map_overlay);
      const needPush = previewSignature !== signature;
      activePreviewTaskId = model.taskId;
      if (needPush) {
        previewSignature = signature;
        try { context.onPreviewRoute?.(model.map_overlay); } catch { /* ignore */ }
      }
    } else if (activePreviewTaskId) {
      clearPreview(false);
    }
    const sig = JSON.stringify({ model, writesEnabled: Boolean(context?.writesEnabled), collapsed, showJson, customKeys: [...customRenderers.keys()] });
    if (sig !== lastRenderSig) {
      lastRenderSig = sig;
      renderCard(model, context);
    }
    return model;
  }

  function clear() {
    clearPreview(false);
    lastModel = null;
    lastRenderSig = '';
    dismissedPreviewTaskId = null;
    root.replaceChildren();
    root.hidden = true;
  }

  function registerBlockRenderer(type, fn) {
    const key = String(type || '').trim().toLowerCase();
    if (!key || typeof fn !== 'function') throw new TypeError('block renderer requires non-empty type and function');
    customRenderers.set(key, fn);
    if (lastModel) {
      lastRenderSig = '';
      renderCard(lastModel, lastContext);
    }
    return () => {
      if (customRenderers.get(key) === fn) customRenderers.delete(key);
      if (lastModel) {
        lastRenderSig = '';
        renderCard(lastModel, lastContext);
      }
    };
  }

  ctx.provide('ui.task-result-workbench', {
    update,
    clear,
    registerBlockRenderer,
    normalizePresentation,
    summarizeTaskResult,
    getLastModel: () => lastModel,
    schema: PRESENTATION_SCHEMA,
  });

  ctx.onDispose(() => {
    if (copyTimer) clearTimeout(copyTimer);
    customRenderers.clear();
    clearPreview(false);
    root.replaceChildren();
    root.hidden = true;
    lastModel = null;
    lastRenderSig = '';
  });
}
