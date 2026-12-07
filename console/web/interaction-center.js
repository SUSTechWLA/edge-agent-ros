'use strict';

/* SDD-072 Universal Human-in-the-Loop (HIL) Interaction Center.
 * Non-intrusive 3-layer UX:
 *   1. Topbar status chip (#hil-topbar-btn) — hidden when 0 pending & 0 history
 *   2. Sticky global attention bar (#hil-attention-bar) — hidden when 0 pending
 *   3. Slide-over step-by-step Action Drawer (#hil-drawer) with inline SVG visuals
 */
const InteractionCenter = (() => {
  const URGENCY_RANK = { safety: 0, blocking: 1, action_needed: 2, info: 3 };
  const URGENCY_LABEL = {
    safety: '安全确认',
    blocking: '等待介入',
    action_needed: '需要配合',
    info: '协同提示',
  };
  const VOICE_STORAGE_KEY = 'edge-hil-voice-enabled';

  const DEFICIT_SPECS = {
    pitch_toward_robot: {
      title: '请将标定板上边缘向车头方向倾斜',
      visual_hint: 'tilt_pitch_toward',
      step_action: '双手扶住标定板两侧，将板上边缘朝车头方向前倾',
      voice_action: '请将标定板上边缘向车头方向倾斜',
    },
    pitch_down: {
      title: '请将标定板上边缘向车头方向倾斜',
      visual_hint: 'tilt_pitch_toward',
      step_action: '双手扶住标定板两侧，将板上边缘朝车头方向前倾',
      voice_action: '请将标定板上边缘向车头方向倾斜',
    },
    pitch_away_from_robot: {
      title: '请将标定板上边缘向远离车头方向后仰',
      visual_hint: 'tilt_pitch_away',
      step_action: '双手扶住标定板两侧，将板上边缘朝远离车头方向后仰',
      voice_action: '请将标定板上边缘向远离车头方向后仰',
    },
    pitch_up: {
      title: '请将标定板上边缘向远离车头方向后仰',
      visual_hint: 'tilt_pitch_away',
      step_action: '双手扶住标定板两侧，将板上边缘朝远离车头方向后仰',
      voice_action: '请将标定板上边缘向远离车头方向后仰',
    },
    yaw_left_toward_robot: {
      title: '请将标定板左侧边缘向车头方向偏转',
      visual_hint: 'tilt_yaw_left',
      step_action: '站在板侧，将标定板左侧边缘朝车头方向轻轻偏转',
      voice_action: '请将标定板左侧边缘向车头方向偏转',
    },
    yaw_right_toward_robot: {
      title: '请将标定板右侧边缘向车头方向偏转',
      visual_hint: 'tilt_yaw_right',
      step_action: '站在板侧，将标定板右侧边缘朝车头方向轻轻偏转',
      voice_action: '请将标定板右侧边缘向车头方向偏转',
    },
    roll_left: {
      title: '请将标定板左上角向下压低倾斜',
      visual_hint: 'tilt_roll_left',
      step_action: '从车头看向标定板方向，将板左上角向下压低倾斜',
      voice_action: '请将标定板左上角向下压低倾斜',
    },
    roll_right: {
      title: '请将标定板右上角向下压低倾斜',
      visual_hint: 'tilt_roll_right',
      step_action: '从车头看向标定板方向，将板右上角向下压低倾斜',
      voice_action: '请将标定板右上角向下压低倾斜',
    },
    bottom: {
      title: '请将标定板后仰并适度放低至画面底部',
      visual_hint: 'board_bottom',
      step_action: '将板上边缘向远离车头方向后仰，并适度降低板高让下排角码进入画面底部',
      voice_action: '请将标定板后仰并适度放低，让下排角码进入画面底部',
    },
    common: {
      title: '请将标定板正对车头放入相机与前雷达共同视野',
      visual_hint: 'board_common',
      step_action: '将标定板正对车头平举，确保整块板与四个圆孔后方留空且完整入镜',
      voice_action: '请将标定板正对车头放入共同视野并保持静止',
    },
    spread: {
      title: '请将标定板侧边缘向车头方向斜向偏转',
      visual_hint: 'tilt_yaw_left',
      step_action: '站在板侧，将标定板一侧边缘朝车头方向斜向偏转一个新角度',
      voice_action: '请将标定板向车头方向斜向偏转一个新角度',
    },
    holdout: {
      title: '请换一个未采集过的板面倾角用于独立验证',
      visual_hint: 'tilt_pitch_toward',
      step_action: '将标定板上边缘或侧边缘调整为一个与此前不同的新倾角',
      voice_action: '请换一个未采集过的板面倾角并保持静止',
    },
  };

  let serverPending = [];
  let serverResolved = [];
  let calibrationProjected = null;
  let taskProjected = null;
  let liveTask = null;
  let liveCalStatus = null;
  let canWrite = false;
  let replayActive = false;
  let drawerOpen = false;
  let barCollapsed = false;
  let selectedId = null;
  let submitting = false;
  let feedbackText = '';
  let feedbackLevel = 'info';
  let lastFetchKey = '';
  let lastFetchMs = 0;
  let fetchInFlight = false;
  let announcedIds = new Set();
  let lastTopKey = '';
  let lastBarRenderKey = '';
  let lastDrawerRenderKey = '';
  const draftTextById = new Map();
  const pausedTaskIds = new Set();
  const autoOpenedTaskIds = new Set();
  const dismissedLiveTaskIds = new Set();
  const LIVE_ACTIVE_STATES = new Set(['PLANNING', 'RUNNING', 'WAITING']);
  const CAL_TASK_TOOLS = new Set([
    'inspect_calibration_view',
    'plan_capture_views',
    'record_board_sample',
    'adjust_calibration_board',
    'fit_sensor_extrinsics',
    'verify_sensor_extrinsics',
    'inspect_camera_coverage',
    'record_camera_calibration_pose',
    'adjust_camera_calibration_board',
    'fit_camera_calibration',
    'verify_camera_intrinsics',
    'record_clock_motion',
    'verify_clock_offsets',
  ]);
  let voiceEnabled = readVoicePref();
  const baseTitle = typeof document !== 'undefined' ? (document.title || '机器人观测台 · Edge Agent ROS') : '';
  const dom = {};

  function isCalibrationTask(task) {
    if (!task || typeof task !== 'object') return false;
    const text = String(task.text || '').trim();
    const steps = Array.isArray(task.steps) ? task.steps : [];
    if (steps.some(s => s && typeof s === 'object' && CAL_TASK_TOOLS.has(s.tool))) return true;
    const readOnly = /是否(?:已经|已|完成了?)?(?:标定|校准)|(?:标定|校准)(?:完毕|完成|好)?了?[吗么没]|(?:标定|校准)(?:的)?(?:状态|结果|版本|历史|报告)|\bcalibration\s+(?:status|results?|version|history)\b/i;
    if (readOnly.test(text) && !/(?:重新|执行|启动|开始|进行|自动|自主)(?:标定|校准)/.test(text)) return false;
    if (typeof task.provider === 'string' && task.provider.startsWith('skill/sensor_calibration')) return true;
    if (steps.length && steps.every(s => s?.tool === 'sensor_calibration_status')) return false;
    return /(?:标定|校准)(?!板)|\bcalibrat/i.test(text);
  }

  function liveTaskBadgeLabel(state) {
    return ({
      PLANNING: '规划中',
      RUNNING: '运行中',
      WAITING: '等待确认',
      SUCCEEDED: '已完成',
      PAUSED: '已暂停',
      BLOCKED: '受阻',
      FAILED: '失败',
      REJECTED: '已拒绝',
      CANCELED: '已取消',
      RECOVERY_REQUIRED: '待复核',
    })[state] || state || '未知';
  }

  function formatProviderLabel(provider) {
    if (!provider) return '';
    if (provider.startsWith('skill/')) return `0-LLM Skill · ${provider.slice(6)}`;
    return `规划器 · ${provider}`;
  }

  function readVoicePref() {
    try {
      const saved = localStorage.getItem(VOICE_STORAGE_KEY);
      if (saved === '0') return false;
      if (saved === '1') return true;
    } catch { /* ignore storage errors */ }
    return true;
  }

  function saveVoicePref(val) {
    voiceEnabled = Boolean(val);
    try { localStorage.setItem(VOICE_STORAGE_KEY, voiceEnabled ? '1' : '0'); } catch { /* ignore */ }
  }

  function byId(id) {
    return typeof document !== 'undefined' ? document.getElementById(id) : null;
  }

  function make(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }

  function formatTime(sec) {
    if (!Number.isFinite(sec)) return '—';
    try {
      return new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false });
    } catch {
      return '—';
    }
  }

  function escapeText(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  function playChime(urgency) {
    if (!voiceEnabled || typeof window === 'undefined') return;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const now = ctx.currentTime;
      const freqs = urgency === 'safety' ? [740, 587, 740] : [523.25, 659.25];
      freqs.forEach((f, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(f, now + idx * 0.14);
        gain.gain.setValueAtTime(0.0001, now + idx * 0.14);
        gain.gain.exponentialRampToValueAtTime(0.075, now + idx * 0.14 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.13);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.14);
        osc.stop(now + idx * 0.14 + 0.14);
      });
      setTimeout(() => { try { ctx.close(); } catch { /* ignore */ } }, 800);
    } catch { /* Browser autoplay policy may block until first user gesture. */ }
  }

  function speakCue(text, force = false) {
    if ((!voiceEnabled && !force) || !text || typeof window === 'undefined') return;
    try {
      if (!window.speechSynthesis || typeof window.SpeechSynthesisUtterance !== 'function') return;
      window.speechSynthesis.cancel();
      const utter = new window.SpeechSynthesisUtterance(text);
      utter.lang = 'zh-CN';
      utter.rate = 1.02;
      window.speechSynthesis.speak(utter);
    } catch { /* Fail silently on unsupported or headless environments. */ }
  }

  function buildSvg(hint, meta = {}) {
    const deg = Number.isFinite(meta.target_tilt_deg) ? `${Math.round(meta.target_tilt_deg)}°` : '约15°';
    const caption = [];
    if (meta.reference_direction) caption.push(`方向基准：${meta.reference_direction}`);
    if (Number.isFinite(meta.target_tilt_deg)) caption.push(`目标角度：约 ${Math.round(meta.target_tilt_deg)}°`);
    if (Number.isFinite(meta.accepted_poses) && Number.isFinite(meta.required_poses)) {
      caption.push(`已采板姿：${meta.accepted_poses} / ${meta.required_poses}`);
    }

    const roverSide = `
      <g transform="translate(32,96)">
        <rect x="6" y="18" width="84" height="30" rx="7" fill="#18383c" stroke="#0f2528" stroke-width="2"/>
        <rect x="62" y="4" width="24" height="16" rx="4" fill="#2c7a6d"/>
        <circle cx="88" cy="12" r="4" fill="#d6fb80"/>
        <rect x="26" y="6" width="26" height="12" rx="3" fill="#3a6368"/>
        <circle cx="24" cy="52" r="11" fill="#26383a" stroke="#fff" stroke-width="2"/>
        <circle cx="72" cy="52" r="11" fill="#26383a" stroke="#fff" stroke-width="2"/>
        <text x="48" y="80" text-anchor="middle" font-size="11" font-weight="700" fill="#214245">小车（车头朝右）</text>
        <path d="M95 16 L152 2 M95 16 L152 44" stroke="#115b50" stroke-width="1.3" stroke-dasharray="4 3" opacity=".55"/>
      </g>`;

    let svg = '';
    if (hint === 'tilt_pitch_toward' || hint === 'tilt_pitch_away') {
      const toward = hint === 'tilt_pitch_toward';
      const angle = toward ? -22 : 22;
      const arrow = toward
        ? `<path d="M276 40 C252 38 236 52 228 70" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="222,74 238,69 227,57" fill="#d47314"/>`
        : `<path d="M276 40 C300 38 318 52 326 70" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="332,74 328,57 316,69" fill="#d47314"/>`;
      const lbl = toward ? `上边缘向车头前倾 ${escapeText(deg)}` : `上边缘远离车头后仰 ${escapeText(deg)}`;
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="${lbl}">
        <line x1="18" y1="160" x2="402" y2="160" stroke="#c3d0c5" stroke-width="2"/>
        ${roverSide}
        <line x1="276" y1="48" x2="276" y2="152" stroke="#8ea39c" stroke-width="2" stroke-dasharray="5 4"/>
        <g transform="rotate(${angle} 276 112)">
          <rect x="268" y="46" width="16" height="106" rx="4" fill="#115b50" stroke="#0d423a" stroke-width="2"/>
          <circle cx="276" cy="70" r="4" fill="#fff"/>
          <circle cx="276" cy="128" r="4" fill="#fff"/>
        </g>
        ${arrow}
        <rect x="206" y="10" width="194" height="24" rx="12" fill="#fff2d6" stroke="#e4a63a"/>
        <text x="303" y="26" text-anchor="middle" font-size="12" font-weight="700" fill="#824407">${lbl}</text>
        <text x="276" y="178" text-anchor="middle" font-size="11" fill="#46605e">侧视示意 · 虚线为竖直基准</text>
      </svg>`;
    } else if (hint === 'tilt_yaw_left' || hint === 'tilt_yaw_right') {
      const isLeft = hint === 'tilt_yaw_left';
      const angle = isLeft ? 24 : -24;
      const lbl = isLeft ? `板左侧边缘朝车头偏转 ${escapeText(deg)}` : `板右侧边缘朝车头偏转 ${escapeText(deg)}`;
      const arrow = isLeft
        ? `<path d="M232 52 C214 58 202 72 200 92" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="200,99 209,84 192,85" fill="#d47314"/>`
        : `<path d="M232 146 C214 140 202 126 200 106" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="200,99 192,113 209,112" fill="#d47314"/>`;
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="${lbl}">
        <text x="210" y="20" text-anchor="middle" font-size="11" font-weight="700" fill="#4a6462">俯视示意（从上方往下看）</text>
        <g transform="translate(42,66)">
          <rect x="0" y="8" width="76" height="52" rx="10" fill="#18383c"/>
          <polygon points="76,18 96,34 76,50" fill="#d6fb80" stroke="#18383c" stroke-width="2"/>
          <text x="38" y="38" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">车头 →</text>
          <path d="M96 34 L212 4 M96 34 L212 64" stroke="#115b50" stroke-width="1.3" stroke-dasharray="4 3" opacity=".5"/>
        </g>
        <line x1="276" y1="42" x2="276" y2="156" stroke="#8ea39c" stroke-width="2" stroke-dasharray="5 4"/>
        <g transform="rotate(${angle} 276 99)">
          <rect x="268" y="42" width="16" height="114" rx="4" fill="#115b50" stroke="#0d423a" stroke-width="2"/>
        </g>
        ${arrow}
        <text x="304" y="54" font-size="11" font-weight="650" fill="#214445">板左侧</text>
        <text x="304" y="152" font-size="11" font-weight="650" fill="#214445">板右侧</text>
        <rect x="192" y="160" width="212" height="24" rx="12" fill="#fff2d6" stroke="#e4a63a"/>
        <text x="298" y="176" text-anchor="middle" font-size="12" font-weight="700" fill="#824407">${lbl}</text>
      </svg>`;
    } else if (hint === 'tilt_roll_left' || hint === 'tilt_roll_right') {
      const isLeft = hint === 'tilt_roll_left';
      const angle = isLeft ? -18 : 18;
      const lbl = isLeft ? `左上角向下压低约 ${escapeText(deg)}` : `右上角向下压低约 ${escapeText(deg)}`;
      const arrow = isLeft
        ? `<path d="M138 42 C122 58 118 76 122 94" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="124,102 131,86 114,89" fill="#d47314"/>`
        : `<path d="M282 42 C298 58 302 76 298 94" fill="none" stroke="#d47314" stroke-width="4" stroke-linecap="round"/>
           <polygon points="296,102 306,89 289,86" fill="#d47314"/>`;
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="${lbl}">
        <text x="210" y="20" text-anchor="middle" font-size="11" font-weight="700" fill="#4a6462">从车头看标定板正面</text>
        <rect x="148" y="44" width="124" height="92" rx="6" fill="none" stroke="#99ada6" stroke-width="1.8" stroke-dasharray="5 4"/>
        <g transform="rotate(${angle} 210 90)">
          <rect x="148" y="44" width="124" height="92" rx="6" fill="#fcfdf9" stroke="#115b50" stroke-width="3"/>
          <rect x="157" y="53" width="16" height="16" fill="#18383c"/><rect x="247" y="53" width="16" height="16" fill="#18383c"/>
          <rect x="157" y="111" width="16" height="16" fill="#18383c"/><rect x="247" y="111" width="16" height="16" fill="#18383c"/>
          <circle cx="188" cy="74" r="10" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
          <circle cx="232" cy="74" r="10" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
          <circle cx="188" cy="106" r="10" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
          <circle cx="232" cy="106" r="10" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
        </g>
        ${arrow}
        <rect x="116" y="158" width="188" height="24" rx="12" fill="#fff2d6" stroke="#e4a63a"/>
        <text x="210" y="174" text-anchor="middle" font-size="12" font-weight="700" fill="#824407">${lbl}</text>
      </svg>`;
    } else if (hint === 'zone_clear') {
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="人员退出车辆运动安全区示意">
        <circle cx="145" cy="96" r="76" fill="#ffe9e5" stroke="#c93b2b" stroke-width="2.5" stroke-dasharray="7 5"/>
        <rect x="115" y="72" width="60" height="48" rx="10" fill="#18383c"/>
        <polygon points="175,84 190,96 175,108" fill="#d6fb80"/>
        <text x="145" y="100" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">小车</text>
        <text x="145" y="154" text-anchor="middle" font-size="11" font-weight="700" fill="#a22619">运动安全区（≥1.5m）</text>
        <path d="M228 96 L300 96" stroke="#116b5d" stroke-width="5" stroke-linecap="round"/>
        <polygon points="312,96 294,85 294,107" fill="#116b5d"/>
        <g transform="translate(344,62)">
          <circle cx="0" cy="12" r="11" fill="#115b50"/>
          <path d="M-14 48 C-14 28 14 28 14 48 L12 66 L-12 66 Z" fill="#115b50"/>
          <text x="0" y="88" text-anchor="middle" font-size="12" font-weight="700" fill="#115b50">人员退至区外</text>
        </g>
        <rect x="220" y="20" width="176" height="24" rx="12" fill="#e2f4ea" stroke="#8dc8a8"/>
        <text x="308" y="36" text-anchor="middle" font-size="11.5" font-weight="700" fill="#125842">清场确认后再恢复自动换位</text>
      </svg>`;
    } else if (hint === 'board_geometry') {
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="四孔标定板尺寸核对示意">
        <rect x="112" y="30" width="196" height="126" rx="8" fill="#fcfdf9" stroke="#115b50" stroke-width="3"/>
        <rect x="124" y="42" width="22" height="22" fill="#18383c"/><rect x="274" y="42" width="22" height="22" fill="#18383c"/>
        <rect x="124" y="122" width="22" height="22" fill="#18383c"/><rect x="274" y="122" width="22" height="22" fill="#18383c"/>
        <circle cx="176" cy="72" r="14" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
        <circle cx="244" cy="72" r="14" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
        <circle cx="176" cy="114" r="14" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
        <circle cx="244" cy="114" r="14" fill="#d9ebe3" stroke="#115b50" stroke-width="2"/>
        <line x1="135" y1="20" x2="285" y2="20" stroke="#d47314" stroke-width="2"/>
        <text x="210" y="15" text-anchor="middle" font-size="11" font-weight="700" fill="#8b4809">左右方码中心距 (mm)</text>
        <line x1="176" y1="93" x2="244" y2="93" stroke="#115b50" stroke-width="1.8" stroke-dasharray="3 2"/>
        <text x="210" y="176" text-anchor="middle" font-size="11.5" font-weight="700" fill="#214546">核对方码边长 · 四孔直径 · 横纵中心距（单位 mm）</text>
      </svg>`;
    } else if (hint === 'board_common' || hint === 'board_bottom') {
      const yOff = hint === 'board_bottom' ? 30 : 0;
      const lbl = hint === 'board_bottom' ? '后仰并放低至画面下沿 · 保持四码可见' : '正对车头放入相机与前雷达共同视野';
      svg = `<svg viewBox="0 0 420 192" role="img" aria-label="${lbl}">
        <path d="M98 92 L356 26 L356 164 Z" fill="#115b5018" stroke="#115b50" stroke-width="1.5" stroke-dasharray="5 4"/>
        <rect x="26" y="74" width="70" height="36" rx="7" fill="#18383c"/>
        <circle cx="96" cy="92" r="6" fill="#d6fb80"/>
        <text x="61" y="96" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">前向传感</text>
        <g transform="translate(242,${48 + yOff})">
          <rect x="0" y="0" width="84" height="68" rx="6" fill="#fff" stroke="#115b50" stroke-width="2.6"/>
          <rect x="7" y="7" width="11" height="11" fill="#18383c"/><rect x="66" y="7" width="11" height="11" fill="#18383c"/>
          <rect x="7" y="50" width="11" height="11" fill="#18383c"/><rect x="66" y="50" width="11" height="11" fill="#18383c"/>
          <circle cx="30" cy="24" r="7" fill="#d9ebe3" stroke="#115b50" stroke-width="1.6"/>
          <circle cx="54" cy="24" r="7" fill="#d9ebe3" stroke="#115b50" stroke-width="1.6"/>
          <circle cx="30" cy="44" r="7" fill="#d9ebe3" stroke="#115b50" stroke-width="1.6"/>
          <circle cx="54" cy="44" r="7" fill="#d9ebe3" stroke="#115b50" stroke-width="1.6"/>
        </g>
        <rect x="86" y="160" width="248" height="24" rx="12" fill="#e7f6ef" stroke="#93cbb6"/>
        <text x="210" y="176" text-anchor="middle" font-size="11.5" font-weight="700" fill="#115b50">${lbl}</text>
      </svg>`;
    } else if (hint === 'choice_branch') {
      svg = `<svg viewBox="0 0 420 156" role="img" aria-label="Agent 方案选择示意">
        <rect x="26" y="54" width="106" height="48" rx="10" fill="#18383c"/>
        <text x="79" y="82" text-anchor="middle" font-size="12" font-weight="700" fill="#d6fb80">Agent 等待决策</text>
        <path d="M132 78 C176 78 176 38 228 38" fill="none" stroke="#115b50" stroke-width="3"/>
        <path d="M132 78 C176 78 176 118 228 118" fill="none" stroke="#d47314" stroke-width="3"/>
        <rect x="232" y="18" width="156" height="40" rx="9" fill="#e8f6ef" stroke="#115b50" stroke-width="2"/>
        <text x="310" y="42" text-anchor="middle" font-size="12" font-weight="700" fill="#115b50">选择推荐方案</text>
        <rect x="232" y="98" width="156" height="40" rx="9" fill="#fff4df" stroke="#d47314" stroke-width="2"/>
        <text x="310" y="122" text-anchor="middle" font-size="12" font-weight="700" fill="#824407">备选 / 自定义方案</text>
      </svg>`;
    } else if (hint === 'safety_check') {
      svg = `<svg viewBox="0 0 420 156" role="img" aria-label="安全状态复核示意">
        <path d="M210 20 L264 42 L258 94 C254 118 232 134 210 142 C188 134 166 118 162 94 L156 42 Z" fill="#fff0ec" stroke="#c93b2b" stroke-width="3"/>
        <path d="M210 54 L210 88" stroke="#c93b2b" stroke-width="6" stroke-linecap="round"/>
        <circle cx="210" cy="108" r="4.5" fill="#c93b2b"/>
        <text x="210" y="154" text-anchor="middle" font-size="11.5" font-weight="700" fill="#8f2014">请先核对现场与安全状态后再继续</text>
      </svg>`;
    } else if (hint === 'question') {
      svg = `<svg viewBox="0 0 420 150" role="img" aria-label="Agent 请求人工回答或提供方案">
        <rect x="34" y="34" width="108" height="72" rx="14" fill="#18383c"/>
        <text x="88" y="66" text-anchor="middle" font-size="12" font-weight="700" fill="#d6fb80">Edge Agent</text>
        <text x="88" y="86" text-anchor="middle" font-size="10.5" fill="#cfe2dd">等待你的答复</text>
        <path d="M150 70 L204 70" stroke="#115b50" stroke-width="3" stroke-dasharray="5 4"/>
        <polygon points="214,70 200,62 200,78" fill="#115b50"/>
        <rect x="222" y="28" width="164" height="84" rx="14" fill="#fff7e5" stroke="#df9d32" stroke-width="2.5"/>
        <text x="304" y="62" text-anchor="middle" font-size="13" font-weight="700" fill="#7d4309">请你提供回答或方案</text>
        <text x="304" y="86" text-anchor="middle" font-size="11" fill="#6f532b">可直接点选选项或文字输入</text>
      </svg>`;
    }

    return { svg, caption: caption.join(' · ') };
  }

  function projectCalibration(status) {
    if (!status || typeof status !== 'object') return null;
    if (status.user_paused === true) return null;
    const state = status.state;
    const phase = status.phase;
    const method = status.method || {};
    const fb = status.capture_feedback || {};
    const board = status.board_geometry || {};
    const taskId = status.task_id || null;
    const context = {};
    if (taskId) context.task_id = taskId;
    if (status.active_operation) context.operation_id = status.active_operation;

    const fourHoles = method.geometry_type === 'four_holes' || method.target === 'four_hole_board';
    const paused = state === 'PAUSED_FOR_OPERATOR' || phase === 'PAUSED_FOR_OPERATOR';
    const rawDeficit = (fb.board_deficit && typeof fb.board_deficit === 'object')
      ? fb.board_deficit
      : ((fb.operator_deficit && typeof fb.operator_deficit === 'object') ? fb.operator_deficit : null);
    const hasBoardAssistPause = Boolean(rawDeficit) || [
      'board_missing_in_lidar', 'board_not_visible', 'target_absent', 'repeated_pose',
      'operator_angle_needed', 'waiting_for_board_tilt', 'front_four_holes_required',
      'front_markers_required', 'place_board_front_and_grounded',
    ].includes(fb.condition);
    const needZoneClear = Boolean(
      (status.operator_zone_clear_required || fb.operator_zone_clear_required) &&
      (fb.condition === 'operator_zone_clear_required' || (paused && !hasBoardAssistPause))
    );
    const chassisLocked = Boolean(status.chassis_locked || fb.chassis_locked);
    const faultKind = status.fault_kind || fb.fault_kind;

    if (needZoneClear) {
      return {
        schema_version: 1,
        request_id: `cal-zone-clear:${taskId || 'active'}`,
        source: 'calibration',
        source_label: '自主标定',
        route: 'calibration_zone_clear',
        kind: 'confirm',
        urgency: 'safety',
        title: '请退出车辆运动区域并确认安全',
        summary: fb.guidance || status.message || '标定需要机器人继续换位，请确认所有人员已退出车辆运动范围。',
        why: '机器人将在确认清场后自动低速换位采集下一视角，必须先确保周围无人且通道畅通。',
        robot_state_badge: chassisLocked ? '车辆已停稳 · 等待清场授权' : '底盘待命 · 需安全清场',
        hold_condition: '确认人员退至安全距离外后再点击授权按钮',
        visual_hint: 'zone_clear',
        visual_meta: {},
        voice_cue: '请注意，车辆准备继续换位标定。请现场人员退出车辆运动区域，确认安全后点击确认。',
        steps: [
          '请现场所有人员退至小车四周至少 1.5 米以外的安全区域。',
          '目视检查小车周围地面，确保无新增障碍物、线缆或工具遮挡。',
          '确认安全后点击下方“我已退出车辆运动区域”按钮，机器人将自动继续换位采集。',
        ],
        options: [{
          id: 'confirm_zone_clear',
          label: '我已退出车辆运动区域，允许继续换位',
          description: '向标定工位提交清场确认并自动续办原换位步骤',
          style: 'primary',
          route: 'calibration_zone_clear',
        }],
        allow_free_text: false,
        actionable: true,
        context,
        created_at: Date.now() / 1000,
      };
    }

    if (faultKind === 'standstill_unverified' && (paused || state === 'CALIBRATING' || state === 'RECOVERY_REQUIRED')) {
      return {
        schema_version: 1,
        request_id: `cal-safety:${taskId || 'active'}:standstill`,
        source: 'calibration',
        source_label: '自主标定',
        route: 'calibration_resume',
        kind: 'confirm',
        urgency: 'safety',
        title: '停车状态未证实 · 请暂勿靠近车辆',
        summary: fb.guidance || status.message || '未收到里程计停稳证据，已暂停人工近车配合。',
        why: '在未证实底盘完全静止并锁止前，禁止人员进入车辆近旁举板。',
        robot_state_badge: '停稳未证实 · 禁止靠近',
        hold_condition: '确认底盘物理静止且里程计恢复后再靠近',
        visual_hint: 'safety_check',
        visual_meta: {},
        voice_cue: '注意安全，停车状态尚未证实，请暂勿靠近车辆。',
        steps: [
          '保持在车辆运动范围外，不要伸手扶板或靠近底盘。',
          '检查轮式里程计与底盘驱动在线状态，确认车辆物理静止。',
          '故障解除后再复核并续办原标定任务。',
        ],
        options: paused && taskId ? [{
          id: 'resume_calibration',
          label: '已确认底盘停稳，续办原步骤',
          style: 'secondary',
          route: 'calibration_resume',
        }] : [],
        allow_free_text: false,
        actionable: Boolean(paused && taskId),
        context,
        created_at: Date.now() / 1000,
      };
    }

    const boardUnconfirmed = fourHoles && Boolean(board.profile_sha256) && board.confirmed !== true &&
      (paused || state === 'CALIBRATING' || fb.condition === 'board_geometry_required');
    if (boardUnconfirmed) {
      return {
        schema_version: 1,
        request_id: `cal-board-geometry:${String(board.profile_sha256).slice(0, 12) || 'active'}`,
        source: 'calibration',
        source_label: '自主标定',
        route: 'calibration_board_form',
        kind: 'form_input',
        urgency: 'blocking',
        title: '先核对并登记标定板实测尺寸',
        summary: '采集样本前必须登记这块四孔标定板的方码边长、圆孔直径与中心距，防止几何误差污染外参求解。',
        why: '外参求解器直接使用方码与圆孔物理间距作为尺度真值。',
        robot_state_badge: chassisLocked ? '车辆已停稳 · 等待尺寸登记' : '采集暂停 · 等待登记尺寸',
        hold_condition: '核对实物或加工图毫米尺寸并保存后，标定自动继续',
        visual_hint: 'board_geometry',
        visual_meta: {},
        voice_cue: '请先在界面核对并保存这块标定板的实测尺寸，然后再开始采集。',
        steps: [
          '核对标定板编号，用直尺实测或核对加工图中的毫米尺寸。',
          '在“实测标定板尺寸”面板点击“填入参考规格”（若有）并逐项复查。',
          '勾选核实确认框，点击“保存已核实尺寸”后即可继续标定。',
        ],
        options: [{
          id: 'open_board_form',
          label: '打开标定板尺寸表单',
          description: '在标定工位登记这块板的实测尺寸',
          style: 'primary',
          route: 'calibration_board_form',
        }],
        allow_free_text: false,
        actionable: true,
        context,
        created_at: Date.now() / 1000,
      };
    }

    if (fb.condition === 'new_sample_recorded' || (fb.condition === 'hold_still' && !paused)) return null;
    const observedFour = new Set(Array.isArray(fb.camera?.marker_ids) ? fb.camera.marker_ids : []).size === 4;
    const missingSensors = Object.entries(fb.lidars || {}).filter(([, row]) => row?.condition !== 'board_observed');
    const lidarName = missingSensors.length === 1 && missingSensors[0][0] === 'front' ? '前雷达' : '雷达';
    const count = missingSensors.length === 1 ? missingSensors[0][1]?.observed_hole_count : null;
    const measuredCount = Number.isInteger(count) && count >= 0 && count < 4 ? `该采样窗口识别到 ${count} 个孔心。` : '';
    const missingReason = `${observedFour ? '相机已识别四个角码，' : ''}${lidarName}尚未识别完整四孔。${measuredCount}`;
    const measurementSpecs = {
      board_missing_in_lidar: {
        title: `${lidarName}尚未识别完整四孔`,
        step_action: '请检查四孔后方是否留空，并确认整块板在相机与雷达的共同视野内',
        reason: missingReason,
      },
      board_moved: { title: '请保持板位静止', step_action: '请保持板位静止，等待两段点云采集完成', reason: '两段点云观测中的板位发生了变化。' },
      hold_still: { title: '请保持板位静止', step_action: '在原任务续办后保持板位静止', reason: '采样窗口尚未收全稳定观测。' },
      no_synchronized_observation: { title: '正在等待同步观测', step_action: '检查相机和雷达数据时间戳及在线状态', reason: '采样窗口未收到时间戳匹配的图像和点云。' },
      partial_markers: { title: '请让四个角码完整入镜', step_action: '检查角码是否出画、被遮挡或反光', reason: '相机只识别到部分角码。' },
      marker_geometry_mismatch: { title: '请核对标定板尺寸', step_action: '核对已登记的板件尺寸、相机内参与图像裁切', reason: '角码投影与登记的板件尺寸不符。' },
    };
    const measurement = measurementSpecs[fb.condition];
    const deficit = measurement ? {} : (rawDeficit || {});
    const deficitCode = measurement ? '' : (deficit.code || fb.aim || '');
    const frontBoardWait = (
      phase === 'WAITING_FOR_FRONT_BOARD' ||
      ['front_four_holes_required', 'front_markers_required', 'place_board_front_and_grounded'].includes(fb.condition)
    );
    const liveAssist = state === 'CALIBRATING' && (
      phase === 'WAITING_FOR_TILT' || phase === 'ADJUST_BOARD' || phase === 'WAITING_FOR_FRONT_BOARD' ||
      frontBoardWait || Boolean(deficitCode) || fb.condition === 'operator_angle_needed'
    );
    if (paused || liveAssist) {
      const spec = measurement ? { ...measurement, voice_action: measurement.step_action, visual_hint: 'board_common' } : (frontBoardWait && !deficitCode)
        ? {
            title: fb.condition === 'front_four_holes_required'
              ? '请调整标定板位置，使前雷达看全四个圆孔'
              : '请将四孔标定板竖直放入车头共同视野',
            visual_hint: 'board_common',
            step_action: fb.condition === 'front_four_holes_required'
              ? '将标定板沿车头正前方拉远至约 2.7–3.0 m（使上排两孔完整进入前雷达视场且四孔后方留空）'
              : '将标定板竖直放在车头正前方约 2.5–3.0 m 处，板底落地、四个角码正对相机',
            voice_action: fb.condition === 'front_four_holes_required'
              ? '相机已看到角码，但前雷达未看全四孔，请将标定板沿车头正前方移远至约二点八米，然后退到车侧'
              : '请将四孔标定板竖直放在车头正前方共同视野内，然后退到车侧',
          }
        : (DEFICIT_SPECS[deficitCode] || (
            (!(Number.isInteger(status.samples) && status.samples > 0) &&
             ['board_not_visible', 'target_absent', 'board_missing_in_lidar'].includes(fb.condition))
              ? DEFICIT_SPECS.common
              : {
                  title: '请按现场指引调整标定板姿态',
                  visual_hint: 'board_common',
                  step_action: '站在板侧按当前取景提示调整标定板位置与角度',
                  voice_action: '请按屏幕提示调整标定板姿态并保持静止',
                }
          ));
      const deg = Number.isFinite(deficit.target_tilt_deg) ? deficit.target_tilt_deg : null;
      const degText = deg != null ? `约 ${Math.round(deg)}°` : '';
      const title = degText && !spec.title.includes(degText) ? `${spec.title}${degText}` : spec.title;
      const stepAction = degText ? `${spec.step_action}${degText}` : spec.step_action;
      const accepted = Number.isInteger(status.samples) ? status.samples : deficit.accepted_poses;
      const required = Number.isInteger(deficit.required_poses)
        ? deficit.required_poses
        : (Number.isInteger(method.min_fit) && Number.isInteger(method.min_holdout) ? method.min_fit + method.min_holdout : null);
      const visualMeta = {};
      if (deg != null) visualMeta.target_tilt_deg = deg;
      if (Number.isInteger(accepted)) visualMeta.accepted_poses = accepted;
      if (Number.isInteger(required)) visualMeta.required_poses = required;
      if (deficit.reference_direction) visualMeta.reference_direction = deficit.reference_direction;
      if (deficitCode) visualMeta.deficit_code = deficitCode;

      return {
        schema_version: 1,
        request_id: `cal-assist:${taskId || 'active'}:${measurement ? fb.condition : (deficitCode || phase || 'pause')}`,
        source: 'calibration',
        source_label: '自主标定',
        route: 'calibration_resume',
        kind: 'physical_action',
        urgency: paused ? 'blocking' : 'action_needed',
        title,
        summary: measurement ? `${measurement.reason}${stepAction}。` : fb.guidance || deficit.instruction || status.message || `${stepAction}。`,
        why: measurement ? `本组尚未入选${Number.isInteger(accepted) ? `，已保存 ${accepted} 组` : ''}。` : `当前机器人自主可达视角已不足以补齐板面法向激励${Number.isInteger(accepted) && Number.isInteger(required) ? `（已保存 ${accepted} / 至少 ${required} 组）` : ''}，需要人工协助微调一次板姿。`,
        robot_state_badge: chassisLocked ? '车辆已停稳并锁止' : '标定等待现场配合',
        hold_condition: deficit.hold_condition || '四个角码与四个圆孔同时可见，保持静止直至系统提示本组采集完成',
        visual_hint: spec.visual_hint,
        visual_meta: visualMeta,
        voice_cue: `${chassisLocked ? '车辆已停稳并锁止。' : ''}${measurement ? measurement.reason : ''}${spec.voice_action}${degText}。`,
        steps: [
          '确认车辆已停稳并锁止后，站在标定板侧面（勿挡住相机与激光视野）。',
          `${stepAction}，确保四个角码完整入镜且四个圆孔后方留空。`,
          paused
            ? '板姿摆稳后点击下方“板已按图示就位，续办原步骤”，随后保持静止直至采样完成。'
            : '保持标定板静止不动，系统将自动完成本组稳态采集并播报下一步。',
        ],
        options: paused && taskId ? [{
          id: 'resume_calibration',
          label: '板已按图示就位，续办原步骤',
          description: '保留全部已保存样本，继续采集当前缺口视角',
          style: 'primary',
          route: 'calibration_resume',
        }] : [],
        allow_free_text: false,
        actionable: Boolean(paused && taskId),
        context,
        created_at: Date.now() / 1000,
      };
    }

    if (state === 'RECOVERY_REQUIRED') {
      return {
        schema_version: 1,
        request_id: `cal-recovery:${taskId || 'active'}`,
        source: 'calibration',
        source_label: '自主标定',
        route: 'calibration_resume',
        kind: 'confirm',
        urgency: 'blocking',
        title: '本次标定需要现场复核后决定是否续办',
        summary: status.message || fb.guidance || '标定流程遇到异常并已安全停机，请检查传感器与现场条件。',
        why: '在验证未通过或出现设备异常时，系统不会静默覆盖原有外参，需人工复核确认。',
        robot_state_badge: '已停机保护 · 等待复核',
        hold_condition: '排查环境或传感器异常后再决定是否续办',
        visual_hint: 'safety_check',
        visual_meta: {},
        voice_cue: '标定流程已安全暂停，请查看界面原因并复核现场环境。',
        steps: [
          '阅读上方异常说明，检查相机/雷达画面、光照反光或障碍物净空。',
          '如需继续使用已保存样本，排除问题后点击“现场已复核，续办原步骤”。',
        ],
        options: taskId ? [{
          id: 'resume_calibration',
          label: '现场已复核，续办原步骤',
          style: 'primary',
          route: 'calibration_resume',
        }] : [],
        allow_free_text: false,
        actionable: Boolean(taskId),
        context,
        created_at: Date.now() / 1000,
      };
    }
    return null;
  }

  function projectTask(task) {
    if (!task || typeof task !== 'object' || !task.id) return null;
    const steps = Array.isArray(task.steps) ? task.steps : [];
    let explicit = task.human_request || task.interaction_request || null;
    let opId = null;
    if (!explicit) {
      for (let i = steps.length - 1; i >= 0; i--) {
        const st = steps[i];
        if (st && typeof st === 'object' && (st.human_request || st.interaction_request)) {
          explicit = st.human_request || st.interaction_request;
          opId = st.operation_id || null;
          break;
        }
      }
    }
    if (explicit && typeof explicit === 'object' && !['SUCCEEDED', 'CANCELED', 'PAUSED'].includes(task.state)) {
      const ctx = { ...(explicit.context || {}), task_id: task.id };
      if (task.trace_id && !ctx.trace_id) ctx.trace_id = task.trace_id;
      if (opId && !ctx.operation_id) ctx.operation_id = opId;
      return {
        schema_version: 1,
        request_id: explicit.request_id || `agent-ask:${task.id}`,
        source: explicit.source || 'agent',
        source_label: explicit.source_label || 'Agent 任务',
        route: explicit.route || 'agent_followup',
        kind: explicit.kind || 'text_answer',
        urgency: explicit.urgency || 'blocking',
        title: explicit.title || 'Agent 需要你的答复或方案',
        summary: explicit.summary || task.detail || '',
        why: explicit.why || '',
        robot_state_badge: explicit.robot_state_badge || '任务挂起 · 等待答复',
        hold_condition: explicit.hold_condition || '',
        visual_hint: explicit.visual_hint || (explicit.kind === 'choice' ? 'choice_branch' : 'question'),
        visual_meta: explicit.visual_meta || {},
        voice_cue: explicit.voice_cue || explicit.title || '任务需要你的答复',
        steps: Array.isArray(explicit.steps) ? explicit.steps : [],
        options: Array.isArray(explicit.options) ? explicit.options : [],
        allow_free_text: explicit.allow_free_text !== undefined ? Boolean(explicit.allow_free_text) : (explicit.kind === 'text_answer' || !explicit.options?.length),
        text_placeholder: explicit.text_placeholder || '输入你的回答、判断或处理方案…',
        actionable: true,
        context: ctx,
        created_at: explicit.created_at || Date.now() / 1000,
      };
    }

    if (!['BLOCKED', 'RECOVERY_REQUIRED'].includes(task.state)) return null;
    const failedStep = [...steps].reverse().find(s => s && typeof s === 'object'
      && ['blocked', 'failed', 'recovery_required', 'verification_pending'].includes(String(s.status || '').toLowerCase())) || null;
    const rawDetail = String(task.detail || failedStep?.detail || failedStep?.feedback?.rationale || '').trim();
    const zoneClearBlocked = /operator has not confirmed exiting|operator_in_zone|退出.*运动区域/i.test(rawDetail);
    const ctx = { task_id: task.id };
    if (task.trace_id) ctx.trace_id = task.trace_id;
    if (failedStep?.operation_id) ctx.operation_id = failedStep.operation_id;
    if (zoneClearBlocked) {
      return {
        schema_version: 1,
        request_id: `cal-zone-clear:${task.id}`,
        source: 'calibration',
        source_label: '自主标定 · 安全门禁',
        route: 'calibration_zone_clear',
        kind: 'confirm',
        urgency: 'safety',
        title: '需要你确认已退出车辆运动区域',
        summary: '底盘安全锁仍处于锁止状态（operator has not confirmed exiting the vehicle motion zone），在现场人员确认撤离车辆运动区前，系统禁止自主换位。',
        why: '此前暂停或人工补姿已锁止底盘，为防人车碰撞，必须由操作员确认清场后才能解锁并自动续办原标定任务。',
        robot_state_badge: '底盘已锁止 · 禁止移动',
        hold_condition: '确认四周无人且急停开关可用后，点击下方红色按钮即可解锁并继续自主换位',
        visual_hint: 'zone_clear',
        visual_meta: {},
        voice_cue: '请确认现场人员已退出车辆运动区域，并点击红色确认按钮解锁底盘继续标定。',
        steps: [
          '确认所有人员与杂物已退出小车前后左右运动范围，急停开关触手可及。',
          '点击下方红色按钮“我已退出运动区域，允许继续换位”，系统将自动解锁底盘并续办当前标定任务。',
        ],
        options: [{
          id: 'confirm_zone_clear',
          label: '我已退出运动区域，允许继续换位',
          description: '向底层硬件安全控制器写入清场回执，并自动续办原标定步骤',
          style: 'primary',
          route: 'calibration_zone_clear',
        }],
        allow_free_text: false,
        actionable: true,
        context: ctx,
        created_at: Date.now() / 1000,
      };
    }
    const motionUnconfirmed = task.state === 'RECOVERY_REQUIRED'
      && /物理所有者尚未确认原操作的结果|target_tracking_lost|reconcile|对账/i.test(rawDetail);
    if (motionUnconfirmed) {
      const isCal = isCalibrationTask(task);
      const samplesDone = Number.isInteger(liveCalStatus?.samples) ? liveCalStatus.samples : null;
      const sampleHint = isCal && samplesDone != null ? `（已保存 ${samplesDone} 组姿态）` : '';
      return {
        schema_version: 1,
        request_id: `agent-motion-recovery:${task.id}`,
        source: isCal ? 'calibration' : 'agent',
        source_label: isCal ? '自主标定 · 安全停机' : 'Agent 任务 · 安全停机',
        route: 'agent_followup',
        kind: 'choice',
        urgency: 'blocking',
        title: '自主换位途中触发保护停机，需要确认下一步',
        summary: `车辆在换位途中因视野短暂丢板或移动结果未获完整确认，已自动刹停保护${sampleHint}。安全账本禁止直接盲目重放未确认的半途移动，建议核对车前视野后直接重新发起任务。`,
        why: `原任务「${String(task.text || task.id).slice(0, 72)}」处于 RECOVERY_REQUIRED 安全保护态（原始回执：${rawDetail}）。`,
        robot_state_badge: '车辆已停稳 · 安全保护挂起',
        hold_condition: '确认标定板位于车前共同视野且四周净空安全后，点击下方按钮即可重新开始',
        visual_hint: 'safety_check',
        visual_meta: {},
        voice_cue: '自主换位途中已自动刹停保护，请核对车前视野后在控制台点击重新发起任务。',
        steps: [
          '目视确认小车已完全停稳，且前方标定板仍在相机与雷达视野内。',
          '点击下方“重新发起自主标定”即可开启新一轮 0-LLM 自主标定（或在下方输入你的自定义指令）。',
        ],
        options: [{
          id: 'restart_task_fresh',
          label: isCal ? '重新发起自主标定' : '重新发起原任务',
          description: '基于当前车辆位置新建一轮安全任务，避免重放未确认的半途移动',
          style: 'primary',
          route: 'agent_followup',
          payload: { restart_text: String(task.text || '请完成传感器自主标定') },
        }],
        allow_free_text: true,
        text_placeholder: '也可以直接输入新的自然语言指令或处理方案…',
        actionable: true,
        context: ctx,
        created_at: Date.now() / 1000,
      };
    }
    const detail = rawDetail || '当前任务步骤受阻，需要人工确认现场情况或给出下一步方案。';
    const canRetry = task.can_retry !== undefined ? Boolean(task.can_retry) : true;
    // Definitively refused pre-dispatch tasks (e.g. missing capability plugin, out-of-scope chat,
    // negated motion, wrong frame) are presented gracefully by task-result-workbench without a
    // redundant mid-mission HIL suspension alarm banner.
    if (task.presentation?.kind === 'boundary' && task.presentation?.zero_motion === true && !canRetry && steps.length === 0) {
      return null;
    }
    const options = canRetry ? [{
      id: 'retry_task',
      label: '现场已处理，续办原步骤',
      description: '沿用原任务 ID 与已完成步骤继续执行',
      style: 'primary',
      route: 'agent_retry',
    }] : [];
    const guidanceSteps = [
      '核对上方受阻原因与现场实际环境。',
      ...(canRetry ? ['如果现场障碍已排除，可直接点击下方“现场已处理，续办原步骤”。'] : []),
      '如果需要改道、换策略或回答 Agent 的问题，请在下方输入框填写你的方案并提交。',
    ];
    return {
      schema_version: 1,
      request_id: `agent-task:${task.id}:${String(task.state).toLowerCase()}`,
      source: 'agent',
      source_label: 'Agent 任务',
      route: 'agent_followup',
      kind: 'text_answer',
      urgency: 'blocking',
      title: 'Agent 任务受阻，等待你的处理或补充方案',
      summary: detail,
      why: `原任务「${String(task.text || task.id).slice(0, 72)}」进入 ${task.state} 状态，Agent 在获得你的确认或新方案前不会盲目重试。`,
      robot_state_badge: '任务已挂起 · 等待人类指示',
      hold_condition: '',
      visual_hint: 'question',
      visual_meta: {},
      voice_cue: '任务执行遇到阻塞，请查看控制台说明，选择继续或输入你的处理方案。',
      steps: guidanceSteps,
      options,
      allow_free_text: true,
      text_placeholder: '输入你的回答、补充信息或替代方案（例如：绕过左侧箱子改去前门）…',
      actionable: true,
      context: ctx,
      created_at: Date.now() / 1000,
    };
  }

  function combinedPending() {
    if (replayActive) return [];
    const byIdMap = new Map();
    const isTaskPaused = item => Boolean(item?.context?.task_id && pausedTaskIds.has(item.context.task_id));
    if (calibrationProjected && !isTaskPaused(calibrationProjected)) {
      byIdMap.set(calibrationProjected.request_id, calibrationProjected);
    }
    if (taskProjected && !isTaskPaused(taskProjected)) {
      const calTaskId = calibrationProjected?.context?.task_id;
      const sameCalTask = calTaskId && taskProjected.context?.task_id === calTaskId && taskProjected.request_id.startsWith('agent-task:');
      if (!sameCalTask) byIdMap.set(taskProjected.request_id, taskProjected);
    }
    for (const item of serverPending) {
      if (item && item.request_id && !isTaskPaused(item)) byIdMap.set(item.request_id, item);
    }
    return [...byIdMap.values()].sort((a, b) => {
      const ra = URGENCY_RANK[a.urgency] ?? 99;
      const rb = URGENCY_RANK[b.urgency] ?? 99;
      if (ra !== rb) return ra - rb;
      const ta = Number(a.created_at) || 0;
      const tb = Number(b.created_at) || 0;
      if (ta !== tb) return ta - tb;
      return String(a.request_id).localeCompare(String(b.request_id));
    });
  }

  function activeRequest(list) {
    if (!list.length) return null;
    if (selectedId) {
      const found = list.find(item => item.request_id === selectedId);
      if (found) return found;
    }
    selectedId = list[0].request_id;
    return list[0];
  }

  function ensureDom() {
    if (dom.ready || typeof document === 'undefined') return;
    dom.topbarBtn = byId('hil-topbar-btn');
    dom.bar = byId('hil-attention-bar');
    dom.backdrop = byId('hil-drawer-backdrop');
    dom.drawer = byId('hil-drawer');
    if (!dom.topbarBtn || !dom.bar || !dom.backdrop || !dom.drawer) return;

    dom.topbarBtn.onclick = () => {
      if (drawerOpen) closeDrawer();
      else openDrawer();
    };
    dom.backdrop.onclick = () => closeDrawer();
    document.addEventListener('keydown', evt => {
      if (evt.key === 'Escape' && drawerOpen) closeDrawer();
    });
    dom.ready = true;
  }

  function updateTitle(pending) {
    if (typeof document === 'undefined' || !baseTitle) return;
    document.title = pending.length > 0 ? `【待介入 (${pending.length})】${baseTitle}` : baseTitle;
  }

  function maybeAnnounce(pending) {
    if (!pending.length) {
      lastTopKey = '';
      return;
    }
    const top = pending[0];
    const key = `${top.request_id}::${top.title}`;
    if (!announcedIds.has(top.request_id)) {
      announcedIds.add(top.request_id);
      barCollapsed = false;
      playChime(top.urgency);
      speakCue(top.voice_cue || top.title);
    } else if (key !== lastTopKey && top.source === 'calibration') {
      playChime(top.urgency);
      speakCue(top.voice_cue || top.title);
    }
    lastTopKey = key;
  }

  async function submitResponse(req, { option = null, text = '' } = {}) {
    if (submitting || !req) return;
    const route = option?.route || (text && req.route === 'agent_followup' ? 'agent_followup' : req.route) || 'interaction_hub';

    if (route === 'calibration_board_form') {
      closeDrawer();
      window.openCalibrationPage(req.context?.task_id || '', {boardForm:true});
      return;
    }

    if (!canWrite) {
      feedbackLevel = 'warn';
      feedbackText = '当前工作台处于只读观察模式，无法提交交互回复。';
      render();
      return;
    }

    submitting = true;
    feedbackLevel = 'info';
    feedbackText = '正在提交你的回复并交由对应模块处理…';
    render();

    const body = {
      request_id: req.request_id,
      route,
      source: req.source,
      source_label: req.source_label,
      title: req.title,
      context: req.context || {},
      payload: option?.payload || {},
    };
    if (option?.id) body.option_id = option.id;
    if (text) body.text = text;

    try {
      const result = await api('/api/interactions/respond', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      draftTextById.delete(req.request_id);
      serverPending = serverPending.filter(item => item.request_id !== req.request_id);
      if (result.resolution) {
        serverResolved = [result.resolution, ...serverResolved.filter(r => r.request_id !== req.request_id)].slice(0, 64);
      }
      if (route === 'agent_pause' && req.context?.task_id) {
        pausedTaskIds.add(req.context.task_id);
        drawerOpen = false;
      }
      if (req.source === 'calibration' && typeof refreshCalibration === 'function') {
        await refreshCalibration(true);
      }
      if (result.task && typeof renderTask === 'function') {
        renderTask(result.task);
        if (route === 'agent_followup' && result.task.id) {
          try { localStorage.setItem('edge-last-task', result.task.id); } catch { /* ignore */ }
        }
      }
      if (route === 'agent_pause' && typeof SessionView !== 'undefined' && typeof SessionView.refresh === 'function') {
        SessionView.refresh(true);
      }
      feedbackLevel = 'info';
      feedbackText = route === 'agent_pause'
        ? (req.source === 'calibration'
          ? '标定任务已暂停并保存进度，工位已联动锁车。需要继续时可点击“恢复任务”。'
          : '已停止派发新步骤并保存任务进度；底盘是否已停稳请核对同屏物理运动回执与速度读数。')
        : route === 'agent_followup'
          ? '已提交你的方案并交由 Agent 接续执行。'
          : '已提交确认，系统正在继续执行。';
      if (combinedPending().length === 0) {
        drawerOpen = false;
      }
      await refreshFromServer(true);
    } catch (err) {
      feedbackLevel = 'error';
      feedbackText = `提交未完成：${err?.message || '请稍后重试'}`;
    } finally {
      submitting = false;
      render();
    }
  }

  function renderTopbar(pending) {
    const btn = dom.topbarBtn;
    if (!btn) return;
    const hasLiveTask = Boolean(liveTask && liveTask.id);
    if (replayActive || (pending.length === 0 && serverResolved.length === 0 && !hasLiveTask)) {
      btn.hidden = true;
      return;
    }
    btn.hidden = false;
    const top = pending[0];
    if (pending.length > 0) {
      const isSafety = top.urgency === 'safety';
      btn.dataset.state = isSafety ? 'safety' : 'active';
      btn.replaceChildren(
        make('span', 'hil-topbar-dot'),
        make('span', '', isSafety ? `安全确认 · ${pending.length}` : `待你介入 · ${pending.length}`)
      );
      btn.title = `${top.title}（点击展开分步指引）`;
    } else if (hasLiveTask && LIVE_ACTIVE_STATES.has(liveTask.state)) {
      const stepCount = Array.isArray(liveTask.steps) ? liveTask.steps.length : 0;
      btn.dataset.state = 'running';
      btn.replaceChildren(
        make('span', 'hil-topbar-dot'),
        make('span', '', stepCount > 0 ? `任务运行中 · ${stepCount} 步` : '任务运行中')
      );
      btn.title = `${liveTask.text || liveTask.id}（点击展开实时状态侧边栏）`;
    } else if (hasLiveTask && serverResolved.length === 0) {
      btn.dataset.state = 'history';
      btn.replaceChildren(
        make('span', 'hil-topbar-dot'),
        make('span', '', `任务${liveTaskBadgeLabel(liveTask.state)}`)
      );
      btn.title = '查看最近任务实时状态侧边栏';
    } else {
      btn.dataset.state = 'history';
      btn.replaceChildren(
        make('span', 'hil-topbar-dot'),
        make('span', '', `协作记录 · ${serverResolved.length}`)
      );
      btn.title = '查看最近人机协同记录';
    }
    btn.setAttribute('aria-expanded', String(drawerOpen));
  }

  function renderAttentionBar(pending) {
    const bar = dom.bar;
    if (!bar) return;
    if (!pending.length || barCollapsed) {
      bar.hidden = true;
      lastBarRenderKey = '';
      return;
    }
    const req = activeRequest(pending);
    const idx = pending.findIndex(item => item.request_id === req.request_id);
    const renderKey = JSON.stringify([
      req.request_id, idx, pending.length, req.urgency, req.title, req.summary,
      req.robot_state_badge, req.source_label, drawerOpen, voiceEnabled, submitting, canWrite,
      (req.options || []).map(o => o.id + ':' + o.label),
    ]);
    if (renderKey === lastBarRenderKey && !bar.hidden) return;
    lastBarRenderKey = renderKey;
    bar.hidden = false;
    bar.dataset.urgency = req.urgency || 'blocking';

    const inner = make('div', 'hil-bar-inner');
    const main = make('div', 'hil-bar-main');
    const copy = make('div', 'hil-bar-copy');
    const tags = make('div', 'hil-bar-tags');

    const urgChip = make('span', 'hil-chip hil-chip-urgency', URGENCY_LABEL[req.urgency] || '等待介入');
    urgChip.dataset.urgency = req.urgency || 'blocking';
    tags.append(urgChip);

    if (req.source_label) tags.append(make('span', 'hil-chip hil-chip-source', req.source_label));
    if (req.robot_state_badge) {
      const rb = make('span', 'hil-chip hil-chip-robot', req.robot_state_badge);
      if (req.urgency === 'safety' && req.robot_state_badge.includes('禁止')) rb.dataset.warn = 'true';
      tags.append(rb);
    }
    if (pending.length > 1) {
      const nav = make('span', 'hil-queue-nav');
      const prevBtn = make('button', '', '‹');
      prevBtn.type = 'button';
      prevBtn.title = '上一条待处理';
      prevBtn.onclick = () => {
        selectedId = pending[(idx - 1 + pending.length) % pending.length].request_id;
        render();
      };
      const nextBtn = make('button', '', '›');
      nextBtn.type = 'button';
      nextBtn.title = '下一条待处理';
      nextBtn.onclick = () => {
        selectedId = pending[(idx + 1) % pending.length].request_id;
        render();
      };
      nav.append(prevBtn, make('span', '', `${idx + 1} / ${pending.length}`), nextBtn);
      tags.append(nav);
    }

    copy.append(tags, make('div', 'hil-bar-title', req.title));
    if (req.summary) copy.append(make('div', 'hil-bar-summary', req.summary));
    main.append(copy);

    const actions = make('div', 'hil-bar-actions');
    const primaryOpt = (req.options || []).find(o => o.style === 'primary') || (req.options || [])[0];
    if (primaryOpt && (req.kind === 'confirm' || req.kind === 'physical_action' || req.kind === 'form_input')) {
      const quickBtn = make('button', 'hil-btn hil-btn-primary', primaryOpt.label);
      quickBtn.type = 'button';
      quickBtn.disabled = submitting || (!canWrite && primaryOpt.route !== 'calibration_board_form');
      quickBtn.onclick = () => submitResponse(req, { option: primaryOpt });
      actions.append(quickBtn);
    } else if (req.kind === 'text_answer' || req.kind === 'choice') {
      const replyBtn = make('button', 'hil-btn hil-btn-primary', req.kind === 'choice' ? '查看并选择方案' : '去回答 / 提方案');
      replyBtn.type = 'button';
      replyBtn.onclick = () => openDrawer(req.request_id);
      actions.append(replyBtn);
    }

    const expandBtn = make('button', 'hil-btn', drawerOpen ? '收起指引抽屉' : '展开分步指引');
    expandBtn.type = 'button';
    expandBtn.id = 'hil-bar-expand';
    expandBtn.onclick = () => (drawerOpen ? closeDrawer() : openDrawer(req.request_id));
    actions.append(expandBtn);

    if (req.context?.task_id && canWrite) {
      const pauseBtn = make('button', 'hil-btn hil-btn-ghost', '暂停任务');
      pauseBtn.type = 'button';
      pauseBtn.id = 'hil-bar-pause';
      pauseBtn.disabled = submitting;
      pauseBtn.title = '暂停当前任务并保留已采进度，静默待介入提醒，稍后可随时恢复';
      pauseBtn.onclick = () => submitResponse(req, {
        option: { id: 'pause_task', label: '暂停任务', route: 'agent_pause' },
      });
      actions.append(pauseBtn);
    }

    const voiceBtn = make('button', 'hil-btn hil-btn-ghost hil-btn-voice', voiceEnabled ? '🔊 语音开' : '🔇 静音');
    voiceBtn.type = 'button';
    voiceBtn.setAttribute('aria-pressed', String(voiceEnabled));
    voiceBtn.title = '切换新提醒中文语音播报与提示音';
    voiceBtn.onclick = () => {
      saveVoicePref(!voiceEnabled);
      if (voiceEnabled) speakCue(req.voice_cue || req.title, true);
      render();
    };
    actions.append(voiceBtn);

    const collapseBtn = make('button', 'hil-btn hil-btn-ghost', '暂收');
    collapseBtn.type = 'button';
    collapseBtn.title = '暂时收起横幅，顶部仍保留待介入角标';
    collapseBtn.onclick = () => { barCollapsed = true; render(); };
    actions.append(collapseBtn);

    inner.append(main, actions);
    bar.replaceChildren(inner);
  }

  function buildLiveTaskCard(task) {
    const card = make('section', 'hil-live-task-card');
    card.setAttribute('aria-label', '实时任务状态');
    const head = make('div', 'hil-live-head');
    const stateTone = task.state === 'SUCCEEDED' ? 'ok'
      : LIVE_ACTIVE_STATES.has(task.state) ? 'running'
        : task.state === 'PAUSED' ? 'paused' : 'warn';
    const stateChip = make('span', 'hil-live-state', liveTaskBadgeLabel(task.state));
    stateChip.dataset.tone = stateTone;
    head.append(stateChip);
    if (task.provider) {
      head.append(make('span', 'hil-chip hil-chip-source', formatProviderLabel(task.provider)));
    }
    head.append(make('code', 'hil-live-id', String(task.id).slice(0, 12)));
    card.append(head);

    if (task.text) card.append(make('div', 'hil-live-goal', task.text));
    if (task.detail) card.append(make('div', 'hil-live-detail', task.detail));

    if (isCalibrationTask(task) && liveCalStatus && typeof liveCalStatus === 'object') {
      const samples = Number.isFinite(liveCalStatus.samples) ? liveCalStatus.samples : null;
      const reqSamples = (liveCalStatus.method && Number.isFinite(liveCalStatus.method.min_fit) && Number.isFinite(liveCalStatus.method.min_holdout))
        ? (liveCalStatus.method.min_fit + liveCalStatus.method.min_holdout)
        : null;
      const calMeta = make('div', 'hil-live-cal-summary');
      const parts = [];
      if (samples != null) parts.push(reqSamples != null ? `已采姿态 ${samples} / ${reqSamples}` : `已采姿态 ${samples}`);
      if (liveCalStatus.phase) parts.push(`阶段 ${liveCalStatus.phase}`);
      if (liveCalStatus.message) parts.push(liveCalStatus.message);
      if (parts.length) {
        calMeta.textContent = parts.join(' · ');
        card.append(calMeta);
      }
    }

    const actions = make('div', 'hil-live-actions');
    if (isCalibrationTask(task) && typeof window !== 'undefined' && typeof window.openCalibrationPage === 'function') {
      const openCalBtn = make('button', 'hil-btn hil-btn-primary', '打开传感器标定专页 ↗');
      openCalBtn.type = 'button';
      openCalBtn.id = 'hil-live-open-cal';
      openCalBtn.onclick = () => window.openCalibrationPage(task.id, { newWindow: true });
      actions.append(openCalBtn);
    }
    if (canWrite && LIVE_ACTIVE_STATES.has(task.state) && typeof window !== 'undefined' && typeof window.pauseTaskById === 'function') {
      const pauseBtn = make('button', 'hil-btn hil-btn-ghost', '暂停任务');
      pauseBtn.type = 'button';
      pauseBtn.onclick = () => window.pauseTaskById(task.id, '操作员在侧边栏暂停任务').catch(() => {});
      actions.append(pauseBtn);
    } else if (canWrite && task.state === 'PAUSED' && typeof window !== 'undefined' && typeof window.resumeTaskById === 'function') {
      const resumeBtn = make('button', 'hil-btn hil-btn-primary', '恢复任务');
      resumeBtn.type = 'button';
      resumeBtn.onclick = () => window.resumeTaskById(task.id).catch(() => {});
      actions.append(resumeBtn);
    }
    const sessLink = make('a', 'more', '完整会话 →');
    sessLink.href = '#sessions?' + new URLSearchParams({ task: task.id });
    sessLink.onclick = () => closeDrawer();
    actions.append(sessLink);
    card.append(actions);

    const steps = Array.isArray(task.steps) ? task.steps : [];
    if (steps.length > 0) {
      const list = make('div', 'hil-live-steps');
      const visible = steps.slice(-8);
      const startIdx = steps.length - visible.length;
      visible.forEach((step, offset) => {
        const row = make('div', 'hil-live-step-row');
        const st = step?.status || step?.state || 'PENDING';
        row.dataset.status = st;
        const top = make('div', 'hil-live-step-top');
        const toolName = typeof step === 'string' ? step : (step?.tool || step?.capability || 'step');
        const ruleName = step?.feedback?.skill?.rule ? ` · ${step.feedback.skill.rule}` : '';
        top.append(
          make('span', 'hil-live-step-idx', `#${startIdx + offset + 1}`),
          make('strong', 'hil-live-step-tool', toolName + ruleName),
          make('span', 'hil-live-step-badge', st)
        );
        row.append(top);
        const rationale = step?.feedback?.rationale || step?.detail || step?.evidence?.message || '';
        if (rationale) row.append(make('div', 'hil-live-step-note', String(rationale).slice(0, 140)));
        list.append(row);
      });
      card.append(list);
    }
    return card;
  }

  function renderDrawer(pending) {
    if (!dom.drawer || !dom.backdrop) return;
    dom.backdrop.hidden = !drawerOpen;
    dom.drawer.hidden = !drawerOpen;
    if (!drawerOpen) {
      lastDrawerRenderKey = '';
      return;
    }

    const req = activeRequest(pending);
    const liveSteps = Array.isArray(liveTask?.steps) ? liveTask.steps : [];
    const lastLiveStep = liveSteps.length ? liveSteps[liveSteps.length - 1] : null;
    const renderKey = JSON.stringify([
      req ? req.request_id : '',
      req ? req.title : '',
      req ? req.summary : '',
      req ? req.urgency : '',
      req ? req.visual_hint : '',
      req ? req.visual_meta : null,
      req ? req.robot_state_badge : '',
      req ? req.hold_condition : '',
      req ? req.steps : null,
      req ? (req.options || []).map(o => o.id + ':' + o.label) : null,
      pending.map(p => p.request_id),
      serverResolved.length,
      serverResolved[0]?.request_id || '',
      liveTask ? [liveTask.id, liveTask.state, liveTask.provider || '', liveTask.detail || '', liveSteps.length, lastLiveStep?.tool || '', lastLiveStep?.status || '', lastLiveStep?.feedback?.rationale || ''] : null,
      liveCalStatus ? [liveCalStatus.state || '', liveCalStatus.phase || '', liveCalStatus.samples ?? null, liveCalStatus.message || ''] : null,
      submitting,
      canWrite,
      feedbackText,
      feedbackLevel,
    ]);
    if (renderKey === lastDrawerRenderKey) return;
    lastDrawerRenderKey = renderKey;

    const prevTextarea = byId('hil-free-text-input');
    const wasFocused = typeof document !== 'undefined' && prevTextarea && document.activeElement === prevTextarea;
    const selStart = wasFocused ? prevTextarea.selectionStart : null;
    const selEnd = wasFocused ? prevTextarea.selectionEnd : null;
    if (prevTextarea && req && prevTextarea.dataset.reqId === req.request_id) {
      draftTextById.set(req.request_id, prevTextarea.value);
    }

    const frag = document.createDocumentFragment();

    const head = make('header', 'hil-drawer-head');
    if (req) head.dataset.urgency = req.urgency || 'blocking';

    const headTop = make('div', 'hil-drawer-head-top');
    const tagRow = make('div', 'hil-bar-tags');
    if (req) {
      const urg = make('span', 'hil-chip hil-chip-urgency', URGENCY_LABEL[req.urgency] || '等待介入');
      urg.dataset.urgency = req.urgency || 'blocking';
      tagRow.append(urg);
      if (req.source_label) tagRow.append(make('span', 'hil-chip hil-chip-source', req.source_label));
      if (req.robot_state_badge) {
        const rb = make('span', 'hil-chip hil-chip-robot', req.robot_state_badge);
        if (req.urgency === 'safety' && req.robot_state_badge.includes('禁止')) rb.dataset.warn = 'true';
        tagRow.append(rb);
      }
    } else if (liveTask) {
      tagRow.append(make('span', 'hil-chip hil-chip-robot', LIVE_ACTIVE_STATES.has(liveTask.state) ? '任务实时运行中' : '任务实时状态'));
      if (liveTask.provider) tagRow.append(make('span', 'hil-chip hil-chip-source', formatProviderLabel(liveTask.provider)));
    } else {
      tagRow.append(make('span', 'hil-chip hil-chip-source', '人机协同中心'));
    }
    const closeBtn = make('button', 'hil-drawer-close', '×');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', '关闭协同指引抽屉');
    closeBtn.onclick = () => closeDrawer();
    headTop.append(tagRow, closeBtn);
    head.append(headTop);

    head.append(make('h2', 'hil-drawer-title',
      req ? req.title : (liveTask ? `实时任务观测 · ${liveTaskBadgeLabel(liveTask.state)}` : '当前没有待处理的人机协同请求')));

    if (req) {
      const meta = make('div', 'hil-drawer-meta');
      const leftMeta = make('span', '', `发起时间 ${formatTime(req.created_at)} · 请求 ${req.request_id}`);
      const rightControls = make('div', 'hil-bar-tags');
      const speakBtn = make('button', 'hil-btn hil-btn-ghost', '🔊 朗读指引');
      speakBtn.type = 'button';
      speakBtn.onclick = () => speakCue(req.voice_cue || `${req.title}。${req.summary}`, true);
      rightControls.append(speakBtn);
      if (req.context?.task_id) {
        if (canWrite) {
          const drawerPauseBtn = make('button', 'hil-btn hil-btn-ghost', '暂停任务');
          drawerPauseBtn.type = 'button';
          drawerPauseBtn.id = 'hil-drawer-pause';
          drawerPauseBtn.disabled = submitting;
          drawerPauseBtn.title = '暂停当前任务并保存进度，稍后可随时恢复';
          drawerPauseBtn.onclick = () => submitResponse(req, {
            option: { id: 'pause_task', label: '暂停任务', route: 'agent_pause' },
          });
          rightControls.append(drawerPauseBtn);
        }
        const taskLink = make('a', 'more', '查看所属任务 →');
        taskLink.href = '#sessions?' + new URLSearchParams({ task: req.context.task_id });
        taskLink.onclick = () => closeDrawer();
        rightControls.append(taskLink);
      }
      meta.append(leftMeta, rightControls);
      head.append(meta);
    }
    frag.append(head);

    const body = make('div', 'hil-drawer-body');
    if (req) {
      if (req.visual_hint && req.visual_hint !== 'none') {
        const { svg, caption } = buildSvg(req.visual_hint, req.visual_meta || {});
        if (svg) {
          const card = make('div', 'hil-diagram-card');
          const stage = make('div', 'hil-diagram-stage');
          stage.innerHTML = svg;
          card.append(stage);
          if (caption) card.append(make('div', 'hil-diagram-caption', caption));
          body.append(card);
        }
      }

      if (req.summary) body.append(make('div', 'hil-summary-box', req.summary));

      if (req.why || req.hold_condition) {
        const facts = make('div', 'hil-facts');
        if (req.why) {
          const row = make('div', 'hil-fact-row');
          row.append(make('strong', '', '为什么需要你介入'), document.createTextNode(req.why));
          facts.append(row);
        }
        if (req.hold_condition) {
          const row = make('div', 'hil-fact-row hil-fact-hold');
          row.append(make('strong', '', '保持条件 / 完成判据'), document.createTextNode(req.hold_condition));
          facts.append(row);
        }
        body.append(facts);
      }

      if (Array.isArray(req.steps) && req.steps.length) {
        const wrap = make('div', 'hil-steps-wrap');
        wrap.append(make('div', 'hil-section-label', '请按以下步骤操作'));
        const ol = make('ol', 'hil-steps');
        req.steps.forEach((step, idx) => {
          const li = make('li');
          li.append(make('span', 'hil-step-num', String(idx + 1)), make('span', '', step));
          ol.append(li);
        });
        wrap.append(ol);
        body.append(wrap);
      }

      if (Array.isArray(req.options) && req.options.length) {
        const optWrap = make('div', 'hil-options');
        optWrap.append(make('div', 'hil-section-label', req.kind === 'choice' ? '请选择一个执行方案' : '完成操作后请确认'));
        for (const opt of req.options) {
          const btn = make('button', 'hil-option-btn');
          btn.type = 'button';
          btn.dataset.optionId = opt.id;
          btn.dataset.style = (req.urgency === 'safety' && opt.style === 'primary') ? 'danger' : (opt.style || 'secondary');
          btn.disabled = submitting || (!canWrite && opt.route !== 'calibration_board_form');
          btn.append(make('span', 'hil-option-label', opt.label));
          if (opt.description) btn.append(make('span', 'hil-option-desc', opt.description));
          btn.onclick = () => submitResponse(req, { option: opt });
          optWrap.append(btn);
        }
        body.append(optWrap);
      }

      if (req.allow_free_text) {
        const form = make('form', 'hil-text-form');
        const label = make('label', '', req.options?.length ? '或者直接输入你的回答 / 自定义方案' : '请输入你的回答或处理方案');
        label.htmlFor = 'hil-free-text-input';
        const textarea = make('textarea');
        textarea.id = 'hil-free-text-input';
        textarea.dataset.reqId = req.request_id;
        textarea.rows = 3;
        textarea.maxLength = 2048;
        textarea.value = draftTextById.get(req.request_id) || '';
        textarea.placeholder = req.text_placeholder || '输入你的回答、判断或处理方案…';
        textarea.disabled = submitting || !canWrite;
        textarea.oninput = () => draftTextById.set(req.request_id, textarea.value);
        textarea.onkeydown = evt => {
          if ((evt.ctrlKey || evt.metaKey) && evt.key === 'Enter') {
            evt.preventDefault();
            form.requestSubmit();
          }
        };
        const row = make('div', 'hil-text-actions');
        row.append(make('span', 'hil-text-hint', canWrite ? '按 Ctrl + Enter 快捷提交' : '当前为只读模式，不可提交'));
        const submitBtn = make('button', 'hil-btn hil-btn-primary', '提交回答 / 方案');
        submitBtn.type = 'submit';
        submitBtn.id = 'hil-free-text-submit';
        submitBtn.disabled = submitting || !canWrite;
        row.append(submitBtn);
        form.onsubmit = evt => {
          evt.preventDefault();
          const val = textarea.value.trim();
          if (!val) {
            feedbackLevel = 'warn';
            feedbackText = '请先输入你的回答或处理方案再提交。';
            render();
            return;
          }
          submitResponse(req, { text: val });
        };
        form.append(label, textarea, row);
        body.append(form);
      }

      if (!canWrite && req.route !== 'calibration_board_form') {
        const ro = make('div', 'hil-feedback', '当前工作台处于只读观察模式（observe_only），可查阅操作指引，写操作已被安全拦截。');
        ro.dataset.level = 'warn';
        body.append(ro);
      }

      if (feedbackText) {
        const fb = make('div', 'hil-feedback', feedbackText);
        fb.setAttribute('role', 'status');
        fb.dataset.level = feedbackLevel;
        body.append(fb);
      }

      if (pending.length > 1) {
        const qWrap = make('div', 'hil-queue-list');
        qWrap.append(make('div', 'hil-section-label', `全部待处理队列（${pending.length}）`));
        for (const item of pending) {
          const btn = make('button', 'hil-queue-item');
          btn.type = 'button';
          if (item.request_id === req.request_id) btn.setAttribute('aria-current', 'true');
          btn.append(make('span', '', item.title), make('span', 'hil-chip hil-chip-source', URGENCY_LABEL[item.urgency] || item.urgency));
          btn.onclick = () => { selectedId = item.request_id; feedbackText = ''; render(); };
          qWrap.append(btn);
        }
        body.append(qWrap);
      }
    } else if (liveTask) {
      body.append(buildLiveTaskCard(liveTask));
    } else {
      body.append(make('div', 'hil-empty-drawer', '目前系统运行自主稳定，没有需要人工介入的待办事项。'));
    }

    if (req && liveTask) {
      body.append(buildLiveTaskCard(liveTask));
    }

    if (serverResolved.length > 0) {
      const details = make('details', 'hil-history');
      details.open = !req;
      details.append(make('summary', '', `最近已完成的人机协同记录（${serverResolved.length}）`));
      const ul = make('ul', 'hil-history-list');
      for (const rec of serverResolved.slice(0, 12)) {
        const li = make('li');
        const top = make('div', 'hil-history-top');
        top.append(
          make('span', '', rec.request?.source_label || rec.request?.source || '协同'),
          make('span', '', formatTime(rec.resolved_at || rec.response?.responded_at))
        );
        const replyText = rec.status === 'expired'
          ? '已超时过期'
          : rec.status === 'canceled'
            ? '系统已自动撤销'
            : [rec.response?.option_label || rec.response?.option_id, rec.response?.text].filter(Boolean).join(' · ') || '已确认';
        li.append(
          top,
          make('div', 'hil-history-title', rec.request?.title || rec.request_id),
          make('div', 'hil-history-reply', `回复：${replyText}`)
        );
        ul.append(li);
      }
      details.append(ul);
      body.append(details);
    }

    frag.append(body);
    dom.drawer.replaceChildren(frag);
    if (wasFocused) {
      const nextTextarea = byId('hil-free-text-input');
      if (nextTextarea && typeof nextTextarea.focus === 'function') {
        nextTextarea.focus();
        if (selStart != null && selEnd != null && typeof nextTextarea.setSelectionRange === 'function') {
          nextTextarea.setSelectionRange(selStart, selEnd);
        }
      }
    }
  }

  function render() {
    ensureDom();
    const pending = combinedPending();
    updateTitle(pending);
    maybeAnnounce(pending);
    renderTopbar(pending);
    renderAttentionBar(pending);
    renderDrawer(pending);
  }

  async function refreshFromServer(force = false) {
    if (fetchInFlight || typeof api !== 'function') return;
    const now = Date.now();
    if (!force && now - lastFetchMs < 900) return;
    fetchInFlight = true;
    try {
      const data = await api('/api/interactions');
      serverPending = Array.isArray(data.pending) ? data.pending : [];
      serverResolved = Array.isArray(data.recent_resolved) ? data.recent_resolved : [];
      lastFetchMs = Date.now();
      render();
    } catch { /* Console may be temporarily offline; keep last known state. */ }
    finally { fetchInFlight = false; }
  }

  function syncFromState(state, writesEnabled = false, isReplay = false) {
    canWrite = Boolean(writesEnabled);
    replayActive = Boolean(isReplay);
    const summary = state?.interactions;
    if (!summary || typeof summary !== 'object') {
      render();
      return;
    }
    const key = `${summary.pending_count || 0}:${summary.resolved_count || 0}:${summary.top_id || ''}:${summary.top_title || ''}`;
    const needPeriodic = (summary.pending_count || 0) > 0 && (Date.now() - lastFetchMs > 2500);
    if (key !== lastFetchKey || needPeriodic) {
      lastFetchKey = key;
      refreshFromServer(true);
    } else {
      render();
    }
  }

  function observeCalibration(status, writesEnabled = false) {
    canWrite = Boolean(writesEnabled);
    liveCalStatus = (status && typeof status === 'object') ? status : null;
    calibrationProjected = projectCalibration(status);
    render();
  }

  function clearCalibration() {
    if (calibrationProjected !== null || liveCalStatus !== null) {
      calibrationProjected = null;
      liveCalStatus = null;
      render();
    }
  }

  function observeTask(task, writesEnabled = false) {
    canWrite = Boolean(writesEnabled);
    if (task && typeof task === 'object' && task.id) {
      liveTask = task;
      const calibrationTask=isCalibrationTask(task);
      if (!replayActive && LIVE_ACTIVE_STATES.has(task.state) && calibrationTask) {
        window.observeCalibrationTask?.(task.id);
      }
      if (task.state === 'PAUSED') pausedTaskIds.add(task.id);
      else pausedTaskIds.delete(task.id);
      const onMonitor = typeof location !== 'undefined' && /^#?monitor\b/i.test(String(location.hash || ''));
      if (
        !replayActive
        && LIVE_ACTIVE_STATES.has(task.state)
        && !calibrationTask
        && !onMonitor
        && !autoOpenedTaskIds.has(task.id)
        && !dismissedLiveTaskIds.has(task.id)
      ) {
        autoOpenedTaskIds.add(task.id);
        drawerOpen = true;
      }
    }
    taskProjected = projectTask(task);
    render();
  }

  function openDrawer(requestId = null) {
    if (requestId) selectedId = requestId;
    feedbackText = '';
    drawerOpen = true;
    render();
  }

  function closeDrawer() {
    if (liveTask && liveTask.id && LIVE_ACTIVE_STATES.has(liveTask.state)) {
      dismissedLiveTaskIds.add(liveTask.id);
    }
    drawerOpen = false;
    render();
  }

  function getState() {
    const pending = combinedPending();
    return {
      pending,
      resolved: [...serverResolved],
      drawerOpen,
      barCollapsed,
      selectedId,
      voiceEnabled,
      canWrite,
    };
  }

  return {
    isCalibrationTask,
    syncFromState,
    refreshFromServer,
    observeCalibration,
    clearCalibration,
    observeTask,
    openDrawer,
    closeDrawer,
    getState,
    _projectCalibration: projectCalibration,
    _projectTask: projectTask,
    _buildSvg: buildSvg,
  };
})();

if (typeof window !== 'undefined') window.InteractionCenter = InteractionCenter;
if (typeof window !== 'undefined') window.edgeModules?.register('ui.interaction-center', InteractionCenter);
