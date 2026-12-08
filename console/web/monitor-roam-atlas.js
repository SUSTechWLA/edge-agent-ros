/* SDD-068 + SDD-071: Unified Six-Layer Interactive ROAM & Semantic-Topological Map Atlas for #monitor (3D & 2D). */
(function initEdgeMonitorAtlas(root) {
  'use strict';

  const ATLAS_MODES = ['occupancy', 'landmarks', 'safety_envelope', 'roam', 'orthophoto', 'topology'];
  const ROAM_SUBMODES = ['admitted', 'steppable', 'risk', 'preferred'];
  const LOCOMOTION_PROFILES = {
    lingao_wheeled: { id: 'lingao_wheeled', label: '灵遨轮式 (≥0.70)', min_steppable: 0.70, steppable_weight: 3.0 },
    quadruped_legged: { id: 'quadruped_legged', label: '四足 Go1 (≥0.35)', min_steppable: 0.35, steppable_weight: 0.8 },
  };
  const TERRAIN_COLORS = {
    paved: '#4fd1a5',
    indoor: '#6cb4f5',
    transition: '#f6d26c',
    gravel: '#f0b35a',
    stairs: '#c88cff',
    step: '#c88cff',
    default: '#8de0c6',
  };
  const TERRAIN_LABELS = {
    paved: '铺装',
    indoor: '室内通道',
    transition: '门洞过渡',
    gravel: '砾石',
    stairs: '台阶',
    step: '路缘台阶',
    default: '通行边',
  };
  const ZONE_STYLES = {
    indoor: { label: '室内', fill: 'rgba(108, 180, 245, 0.14)', stroke: 'rgba(134, 200, 255, 0.80)', subtleFill: 'rgba(108, 180, 245, 0.06)', subtleStroke: 'rgba(134, 200, 255, 0.36)', badge: '#a6d8ff' },
    outdoor: { label: '室外', fill: 'rgba(116, 214, 146, 0.13)', stroke: 'rgba(136, 228, 166, 0.80)', subtleFill: 'rgba(116, 214, 146, 0.05)', subtleStroke: 'rgba(136, 228, 166, 0.34)', badge: '#9bf0b4' },
    transition: { label: '门洞过渡', fill: 'rgba(246, 210, 108, 0.16)', stroke: 'rgba(250, 216, 122, 0.86)', subtleFill: 'rgba(246, 210, 108, 0.06)', subtleStroke: 'rgba(250, 216, 122, 0.38)', badge: '#ffe28a' },
    structure: { label: '建筑', fill: 'rgba(244, 186, 114, 0.14)', stroke: 'rgba(248, 196, 128, 0.82)', subtleFill: 'rgba(244, 186, 114, 0.05)', subtleStroke: 'rgba(248, 196, 128, 0.35)', badge: '#ffd596' },
  };
  const FEATURE_STYLES = {
    furniture: { label: '设施', fill: 'rgba(124, 194, 160, 0.22)', stroke: '#8fdcb8' },
    barrier: { label: '隔离', fill: 'rgba(232, 166, 98, 0.24)', stroke: '#f0b878' },
    landmark: { label: '地标', fill: 'rgba(118, 224, 242, 0.22)', stroke: '#7ae8fa' },
  };

  const state = {
    mode: 'occupancy',
    roamSubmode: 'admitted',
    locomotion: 'lingao_wheeled',
    envelopeRadiusM: 0.55,
    orthoOpacity: 0.65,
    selectedEntityKey: null,
    lastSnapshot: null,
    lastRobot: null,
    lastFrame: null,
    lastRibbonSig: '',
    obsHold: new Map(), // label -> { item, seenAt } for 12s anti-flicker stability
    onChangeCallbacks: [],
  };
  const OBS_HOLD_MS = 12000;
  const recentMission={data:null,checkedAt:0,sequence:0};
  const publishedMap={data:null,checkedAt:0,sequence:0};
  const activeSource=()=>['landmarks','topology'].includes(state.mode)?publishedMap:recentMission;

  let derivedCache = { grid: null, sem: null, field: null };

  function clamp01(v) {
    return Math.max(0, Math.min(1, Number(v) || 0));
  }

  function computeClearance(grid) {
    if (root?.EdgeMap?.computeClearanceMeters) {
      return root.EdgeMap.computeClearanceMeters(grid);
    }
    const { width, height, cells, resolution } = grid || {};
    if (!width || !height || !Number.isFinite(resolution) || resolution <= 0 || cells?.length !== width * height) {
      return null;
    }
    const stride = width + 2;
    const cap = Math.min(Math.max(width, height) + 1, Math.ceil(2.4 / resolution) + 2);
    const field = new Int32Array(stride * (height + 2)).fill(cap);
    let hasObs = false;
    for (let i = 0; i < cells.length; i++) {
      if (cells[i] > 49) {
        field[(Math.floor(i / width) + 1) * stride + (i % width) + 1] = 0;
        hasObs = true;
      }
    }
    if (!hasObs) return new Float32Array(cells.length).fill(cap * resolution);
    for (let y = 1; y <= height; y++) {
      for (let i = y * stride + 1; i < (y + 1) * stride - 1; i++) {
        const best = Math.min(field[i - 1], field[i - stride - 1], field[i - stride], field[i - stride + 1]);
        if (best + 1 < field[i]) field[i] = best + 1;
      }
    }
    for (let y = height; y >= 1; y--) {
      for (let i = (y + 1) * stride - 2; i > y * stride; i--) {
        const best = Math.min(field[i + 1], field[i + stride - 1], field[i + stride], field[i + stride + 1]);
        if (best + 1 < field[i]) field[i] = best + 1;
      }
    }
    const out = new Float32Array(cells.length);
    for (let i = 0; i < cells.length; i++) {
      out[i] = Math.max(0, field[(Math.floor(i / width) + 1) * stride + (i % width) + 1] - 1) * resolution;
    }
    return out;
  }

  function extractGridOrigin(g) {
    if (!g || typeof g !== 'object') return null;
    if (Array.isArray(g.origin) && g.origin.length >= 2 && Number.isFinite(g.origin[0]) && Number.isFinite(g.origin[1])) {
      return [Number(g.origin[0]), Number(g.origin[1]), Number.isFinite(g.origin[2]) ? Number(g.origin[2]) : 0];
    }
    if (Number.isFinite(g.origin_x) && Number.isFinite(g.origin_y)) {
      return [Number(g.origin_x), Number(g.origin_y), Number.isFinite(g.origin_yaw) ? Number(g.origin_yaw) : 0];
    }
    return null;
  }

  function isRoamOverlayCompatible(pub, grid, missionGrid = null) {
    if (!pub || !grid || !Array.isArray(grid.cells) || !grid.width || !grid.height) {
      return { ok: false, reason: 'missing_grid_or_layer' };
    }
    if (!Array.isArray(pub.risk) || pub.risk.length !== grid.cells.length ||
        ![pub.traversable,pub.preferred,pub.steppable].every(layer=>Array.isArray(layer) && layer.length===grid.cells.length)) {
      return { ok: false, reason: 'cell_count_mismatch' };
    }
    if (pub.stale === true || (Number.isFinite(pub.ttl_remaining_s) && pub.ttl_remaining_s<=0 && !pub.archived)) {
      return { ok: false, reason: 'stale_semantic_costmap' };
    }
    const revision=pub.revision || missionGrid?.revision;
    if(revision && grid.revision && revision!==grid.revision)return {ok:false,reason:'revision_mismatch'};
    const pubFrame = pub.frame || missionGrid?.frame || null;
    if (pubFrame && grid.frame && pubFrame !== grid.frame) {
      return { ok: false, reason: 'frame_mismatch' };
    }
    const pubW = Number.isInteger(pub.width) ? pub.width : (Number.isInteger(missionGrid?.width) ? missionGrid.width : null);
    const pubH = Number.isInteger(pub.height) ? pub.height : (Number.isInteger(missionGrid?.height) ? missionGrid.height : null);
    if ((pubW !== null && pubW !== grid.width) || (pubH !== null && pubH !== grid.height)) {
      return { ok: false, reason: 'dimension_mismatch' };
    }
    const pubRes = Number.isFinite(pub.resolution) ? pub.resolution : (Number.isFinite(missionGrid?.resolution) ? missionGrid.resolution : null);
    if (pubRes !== null && Number.isFinite(grid.resolution) && Math.abs(pubRes - grid.resolution) > 1e-5) {
      return { ok: false, reason: 'resolution_mismatch' };
    }
    const pubOrigin = extractGridOrigin(pub) || extractGridOrigin(missionGrid);
    const gridOrigin = extractGridOrigin(grid);
    if (pubOrigin && gridOrigin) {
      const dist = Math.hypot(pubOrigin[0] - gridOrigin[0], pubOrigin[1] - gridOrigin[1]);
      const dyaw = Math.abs(Math.atan2(Math.sin(pubOrigin[2] - gridOrigin[2]), Math.cos(pubOrigin[2] - gridOrigin[2])));
      if (dist > 1e-3 || dyaw > 1e-3) {
        return { ok: false, reason: 'origin_mismatch' };
      }
    }
    return { ok: true, reason: 'compatible' };
  }

  function resolveRoamField(grid, snapshot, missionOverride = undefined) {
    if (!grid || !Array.isArray(grid.cells) || !grid.width || !grid.height) return null;
    const mission = missionOverride !== undefined ? missionOverride : activeSource().data;
    const pub = mission?.semantic_costmap;
    const profile = LOCOMOTION_PROFILES[state.locomotion] || LOCOMOTION_PROFILES.lingao_wheeled;
    const compat = isRoamOverlayCompatible(pub, grid, mission?.grid || null);
    if (compat.ok) {
      return {
        ...pub,
        locomotion_profile: profile.id,
        min_steppable: profile.min_steppable,
        steppable_weight: profile.steppable_weight,
        source_kind: 'survey_session',
        source_label: `survey-session ROAM (${pub.source_ref || 'published'})`,
      };
    }

    const sem = snapshot?.sources?.semantics?.data || null;
    if (derivedCache.grid === grid && derivedCache.sem === sem && derivedCache.field) {
      return {
        ...derivedCache.field,
        locomotion_profile: profile.id,
        min_steppable: profile.min_steppable,
        steppable_weight: profile.steppable_weight,
      };
    }

    const n = grid.cells.length;
    const clearance = computeClearance(grid);
    const risk = new Float32Array(n);
    const traversable = new Float32Array(n);
    const preferred = new Float32Array(n);
    const steppable = new Float32Array(n);

    for (let i = 0; i < n; i++) {
      const occ = grid.cells[i];
      if (!Number.isFinite(occ) || occ < 0) {
        risk[i] = 0.25;
        traversable[i] = 0.50;
        preferred[i] = 0.40;
        steppable[i] = 0.65;
        continue;
      }
      if (occ > 49) {
        risk[i] = 1.0;
        traversable[i] = 0.0;
        preferred[i] = 0.0;
        steppable[i] = 0.0;
        continue;
      }
      const d = clearance ? clearance[i] : 1.0;
      const r = d < 0.25 ? 0.92 : d < 0.55 ? (0.82 - (d - 0.25) * 1.9) : Math.max(0.04, 0.25 - (d - 0.55) * 0.25);
      const t = d < 0.22 ? 0.20 : Math.min(1.0, 0.35 + d * 0.85);
      const p = d >= 0.70 ? Math.min(0.95, 0.68 + (d - 0.70) * 0.28) : Math.max(0.18, d * 0.85);
      const s = d < 0.24 ? 0.22 : d < 0.52 ? (0.42 + (d - 0.24) * 0.80) : Math.min(1.0, 0.72 + (d - 0.52) * 0.55);
      risk[i] = clamp01(r);
      traversable[i] = clamp01(t);
      preferred[i] = clamp01(p);
      steppable[i] = clamp01(s);
    }

    const baseField = {
      risk,
      traversable,
      preferred,
      steppable,
      clearance,
      risk_block: 0.80,
      min_traversable: 0.35,
      risk_weight: 4.0,
      pref_weight: 2.5,
      stale: false,
      source_kind: 'live_derived',
      source_label: '实时占据与净空派生 ROAM 四通道场',
    };
    derivedCache = { grid, sem, field: baseField };
    return {
      ...baseField,
      locomotion_profile: profile.id,
      min_steppable: profile.min_steppable,
      steppable_weight: profile.steppable_weight,
    };
  }

  function cellColorRgba(occ, index, field, opts = {}) {
    const mode = opts.mode || state.mode;
    const roamSubmode = opts.roamSubmode || state.roamSubmode;
    const envelopeRadiusM = Number.isFinite(opts.envelopeRadiusM) ? opts.envelopeRadiusM : state.envelopeRadiusM;
    const orthoOpacity = Number.isFinite(opts.orthoOpacity) ? opts.orthoOpacity : state.orthoOpacity;
    const unknown = !Number.isFinite(occ) || occ < 0;
    const occupied = Number.isFinite(occ) && occ > 49;

    if (mode === 'occupancy') {
      if (unknown) return [30, 50, 48, 0];
      if (occupied) return [168, 188, 178, 255];
      return [68, 196, 182, 30];
    }
    if (mode === 'landmarks' || mode === 'topology') {
      if (unknown) return [22, 38, 36, 0];
      if (occupied) return [150, 176, 168, 235];
      return [44, 82, 76, 62];
    }
    if (mode === 'orthophoto') {
      const a = Math.round(clamp01(orthoOpacity) * 210);
      if (unknown) return [24, 42, 40, Math.round(a * 0.2)];
      if (occupied) return [196, 214, 198, a];
      return [58, 126, 108, Math.round(a * 0.38)];
    }
    if (mode === 'safety_envelope') {
      if (occupied) return [206, 108, 92, 245];
      if (unknown) return [28, 44, 40, 0];
      const d = (field?.clearance && index < field.clearance.length) ? field.clearance[index] : (opts.clearanceM ?? 1.0);
      if (d < 0.30) return [214, 72, 66, 205];
      if (d < envelopeRadiusM) return [232, 158, 62, 175];
      const boost = Math.min(1, (d - envelopeRadiusM) / 0.85);
      return [Math.round(52 - boost * 12), Math.round(162 + boost * 42), Math.round(124 + boost * 24), 125];
    }
    if (mode === 'roam' && field) {
      if (occupied) return (roamSubmode === 'admitted' || roamSubmode === 'steppable') ? [204, 106, 92, 245] : [182, 198, 182, 235];
      if (unknown) return [32, 50, 48, 0];
      const r = clamp01(field.risk?.[index]);
      const t = Number.isFinite(field.traversable?.[index]) ? clamp01(field.traversable[index]) : 1.0;
      const p = Number.isFinite(field.preferred?.[index]) ? clamp01(field.preferred[index]) : 0.5;
      const s = Number.isFinite(field.steppable?.[index]) ? clamp01(field.steppable[index]) : 1.0;
      if (roamSubmode === 'risk') {
        const red = r < 0.5 ? 42 + r * 2 * 184 : 226;
        const green = r < 0.5 ? 148 + r * 2 * 24 : 172 - (r - 0.5) * 2 * 96;
        const blue = r < 0.5 ? 112 - r * 2 * 40 : 72 - (r - 0.5) * 2 * 16;
        return [Math.round(red), Math.round(green), Math.round(blue), 175];
      }
      if (roamSubmode === 'preferred') {
        return [Math.round(54 + p * 18), Math.round(88 + p * 126), Math.round(98 + p * 52), 165];
      }
      if (roamSubmode === 'steppable') {
        const minStep = Number.isFinite(field.min_steppable) ? field.min_steppable : 0.70;
        if (s < minStep) return [232, 126, 56, 195];
        if (s < 0.85) return [84, 178, 156, 165];
        return [68, 198, 134, 155];
      }
      const riskBlock = Number.isFinite(field.risk_block) ? field.risk_block : 0.80;
      const minTrav = Number.isFinite(field.min_traversable) ? field.min_traversable : 0.35;
      const minStep = Number.isFinite(field.min_steppable) ? field.min_steppable : 0.70;
      const semBlocked = r >= riskBlock || t < minTrav || s < minStep;
      if (!field.stale && semBlocked) return [228, 146, 62, 185];
      return p >= 0.65 ? [72, 196, 136, 165] : [86, 142, 126, 130];
    }
    return [68, 196, 182, 30];
  }

  function tileFillStyle3D(tile, grid, snapshot, flags) {
    const mode = state.mode;
    if (mode === 'occupancy') {
      return flags?.clearance
        ? (tile.dist < 0.65 ? 'rgba(246, 152, 86, 0.22)' : 'rgba(72, 224, 178, 0.14)')
        : 'rgba(68, 196, 182, 0.08)';
    }
    const field = resolveRoamField(grid, snapshot);
    const idx = Number.isInteger(tile.cellIdx) ? tile.cellIdx : -1;
    const occ = (idx >= 0 && grid?.cells) ? grid.cells[idx] : 0;
    const rgba = cellColorRgba(occ, idx, field, {
      mode,
      roamSubmode: state.roamSubmode,
      envelopeRadiusM: state.envelopeRadiusM,
      orthoOpacity: state.orthoOpacity,
      clearanceM: tile.clearanceM,
    });
    const alpha = Math.max(0.06, Math.min(0.76, rgba[3] / 255));
    return `rgba(${rgba[0]}, ${rgba[1]}, ${rgba[2]}, ${alpha.toFixed(3)})`;
  }

  function pointInBounds(xy, bounds) {
    if (!Array.isArray(xy) || xy.length < 2 || !Array.isArray(bounds) || bounds.length !== 4) return false;
    return xy[0] >= bounds[0] && xy[0] <= bounds[2] && xy[1] >= bounds[1] && xy[1] <= bounds[3];
  }

  function polygonCenter(poly) {
    if (!Array.isArray(poly) || !poly.length) return [0, 0];
    let sx = 0, sy = 0;
    for (const pt of poly) { sx += pt[0]; sy += pt[1]; }
    return [sx / poly.length, sy / poly.length];
  }

  function publicationBinding(entity) {
    const current=publishedMap.data;
    const mapRef=current?.map_ref;
    const id=entity?.entityId || entity?.id;
    if(!mapRef?.id || !mapRef.revision || !id)return null;
    if(!entity.published && (entity.mapRef?.id!==mapRef.id || entity.mapRef.revision!==mapRef.revision))return null;
    const landmarks=current.map_atlas?.landmarks || current.map_atlas?.landmarks_detail || [];
    if(!landmarks.some(lm=>lm.status==='confirmed' && lm.id===id && (lm.name || lm.label)===entity.label))return null;
    return {entityId:id,label:entity.label,mapRef};
  }
  function suggestNaturalLanguageTasks(entity, options = undefined) {
    if (!entity || !entity.label) return [];
    const name = entity.label;
    const targetBinding=publicationBinding(entity);
    const rawId = targetBinding?.entityId;
    const needDisambig = Boolean(
      rawId && (options?.disambiguate === true || /^(?:poi-|ent-)/i.test(String(rawId)))
    );
    const targetExpr = needDisambig ? `${name} [#${rawId}]` : name;
    if (entity.entityKind === 'structure' || entity.entityKind === 'zone') {
      if (entity.loop_traversable) {
        return [
          { label: `顺时针绕${name}转一圈`, prompt: `顺时针绕着${name}转一圈`, targetBinding },
          { label: `巡检${name}`, prompt: `遍历巡检${name}周边所有可达站点`, targetBinding },
        ];
      }
      return [
        { label: `前往${name}`, prompt: `前往${targetExpr}`, targetBinding },
        { label: `去${name}怎么走`, prompt: `去${targetExpr}怎么走`, targetBinding },
        { label: `巡检${name}`, prompt: `巡检${targetExpr}并报告区域状态与障碍`, targetBinding },
      ];
    }
    if (entity.entityKind === 'observation') {
      return [
        { label: `靠近查看${name}`, prompt: `靠近${targetExpr}并查看报告现场状态`, targetBinding },
      ];
    }
    // node or landmark
    return [
      { label: `前往${name}`, prompt: `前往${targetExpr}`, targetBinding },
      { label: `去${name}怎么走`, prompt: `去${targetExpr}怎么走`, targetBinding },
      { label: `去${name}并报告状态`, prompt: `前往${targetExpr}，到了以后报告状态`, targetBinding },
    ];
  }

  function collectAtlasEntities(snapshot, frame, robot = null) {
    const atlas = activeSource().data?.map_atlas || {};
    const sem = snapshot?.sources?.semantics?.data;
    const hasSem = Boolean(sem && (!frame || !sem.frame || sem.frame === frame));
    const profile = LOCOMOTION_PROFILES[state.locomotion] || LOCOMOTION_PROFILES.lingao_wheeled;

    // 1. Zones & Building Structures (with current-zone awareness)
    const structures = [];
    const zoneById = new Map();
    const rawZones = hasSem && Array.isArray(sem.zones) ? sem.zones : [];
    for (const z of rawZones) {
      if (!Array.isArray(z?.bounds) || z.bounds.length !== 4) continue;
      const poly = [
        [z.bounds[0], z.bounds[1]],
        [z.bounds[2], z.bounds[1]],
        [z.bounds[2], z.bounds[3]],
        [z.bounds[0], z.bounds[3]],
      ];
      const kind = ZONE_STYLES[z.kind] ? z.kind : 'indoor';
      const isCurrent = (sem.current_zone && z.id === sem.current_zone) ||
        (robot && Number.isFinite(robot.x) && pointInBounds([robot.x, robot.y], z.bounds));
      const item = {
        entityKey: `zone:${z.id || z.label}`,
        entityKind: 'zone',
        id: z.id || z.label,
        label: z.label || z.id || '语义区',
        kind,
        kindLabel: ZONE_STYLES[kind].label,
        bounds: z.bounds,
        polygon: poly,
        center: polygonCenter(poly),
        loop_traversable: false,
        isCurrent: Boolean(isCurrent),
        aliases: Array.isArray(z.aliases) ? z.aliases : [],
      };
      structures.push(item);
      if (z.id) zoneById.set(z.id, item);
    }

    const topo = atlas.topology || {};
    if (Array.isArray(topo.structures) && topo.structures.length) {
      for (const st of topo.structures) {
        if (!Array.isArray(st?.polygon) || st.polygon.length < 3) continue;
        const kind = st.kind && ZONE_STYLES[st.kind] ? st.kind : 'structure';
        structures.push({
          entityKey: `structure:${st.id || st.label}`,
          entityKind: 'structure',
          id: st.id || st.label,
          label: st.label || st.name || st.id || '建筑',
          kind,
          kindLabel: st.loop_traversable ? '可闭环建筑' : ZONE_STYLES[kind].label,
          polygon: st.polygon,
          center: Array.isArray(st.center) && st.center.length >= 2 ? st.center : polygonCenter(st.polygon),
          loop_traversable: Boolean(st.loop_traversable),
          isCurrent: false,
          aliases: Array.isArray(st.aliases) ? st.aliases : [],
        });
      }
    }

    const currentZone = structures.find(s => s.isCurrent) || null;
    const findZoneForXY = xy => {
      if (!Array.isArray(xy) || xy.length < 2) return null;
      return structures.find(s => s.bounds && pointInBounds(xy, s.bounds)) || null;
    };

    // 2. Semantic Features (furniture, barriers, landmarks from prior scene)
    const features = [];
    if (hasSem && Array.isArray(sem.features)) {
      for (const f of sem.features) {
        if (!Array.isArray(f?.xy) || f.xy.length < 2 || f.kind === 'wall' || f.kind === 'roof') continue;
        const size = Array.isArray(f.size) && f.size.length >= 2 ? f.size : [0.4, 0.4];
        features.push({
          entityKey: `feature:${f.id || f.label}`,
          entityKind: 'feature',
          id: f.id || f.label,
          label: f.label || f.id || '场景设施',
          kind: f.kind || 'furniture',
          kindLabel: (FEATURE_STYLES[f.kind] || FEATURE_STYLES.furniture).label,
          xy: f.xy,
          size,
        });
      }
    }

    // 3. Live Semantic Observations (spatial + entity_id cluster deduplication <= 0.45m, 12s hold, stable sorted)
    const nowMs = Date.now();
    const obsClusters = [];
    if (root?.EdgeCockpitSemantics?.markers && snapshot && frame) {
      for (const m of root.EdgeCockpitSemantics.markers(snapshot, frame,publishedMap.data)) {
        if (m.kind === 'observation' && Number.isFinite(m.x) && Number.isFinite(m.y) && m.label) {
          const explicitId = m.entity_id || '';
          let existing = null;
          if (explicitId) {
            existing = obsClusters.find(c => c.entityId === explicitId);
          } else {
            existing = obsClusters.find(c => c.label === m.label && !c.entityId && Math.hypot(c.xy[0] - m.x, c.xy[1] - m.y) <= 0.45);
          }
          const conf = Number(m.confidence) || 0;
          if (!existing) {
            const cellTag = `${Math.round(m.x / 0.5)}_${Math.round(m.y / 0.5)}`;
            const instanceId = explicitId || `obs-${m.label}-${cellTag}`;
            obsClusters.push({
              entityKey: explicitId ? `obs:${explicitId}` : `obs:${m.label}@${cellTag}`,
              entityKind: 'observation',
              id: instanceId,
              entityId: explicitId || null,
              mapRef:explicitId?{id:m.map_id,revision:m.map_revision}:null,
              label: m.label,
              xy: [m.x, m.y],
              confidence: m.confidence,
              source: m.source,
              kindLabel: '实时观测',
            });
          } else if (conf > (Number(existing.confidence) || 0)) {
            existing.xy = [m.x, m.y];
            existing.confidence = m.confidence;
            existing.source = m.source;
          }
        }
      }
    }
    const obsByKey = new Map(obsClusters.map(item => [item.entityKey, item]));
    for (const [k, item] of obsByKey.entries()) {
      state.obsHold.set(k, { item, seenAt: nowMs });
    }
    for (const [k, rec] of state.obsHold.entries()) {
      if (nowMs - rec.seenAt > OBS_HOLD_MS) {
        state.obsHold.delete(k);
      } else if (!obsByKey.has(k)) {
        const coveredByFreshCluster = [...obsByKey.values()].some(
          cur => cur.label === rec.item.label && Math.hypot(cur.xy[0] - rec.item.xy[0], cur.xy[1] - rec.item.xy[1]) <= 0.45
        );
        if (!coveredByFreshCluster) obsByKey.set(k, rec.item);
      }
    }
    const observations = [...obsByKey.values()].sort(
      (a, b) => a.label.localeCompare(b.label, 'zh-CN') || (a.xy[0] - b.xy[0]) || (a.xy[1] - b.xy[1])
    );

    // 4. Topological Nodes (enriched with semantic zone & accessibility)
    const rawTopoNodes = Array.isArray(topo.nodes) && topo.nodes.length
      ? topo.nodes
      : (hasSem && Array.isArray(sem.nodes) ? sem.nodes : []);
    const topoNodes = [];
    for (const n of rawTopoNodes) {
      if (!Array.isArray(n?.xy) || n.xy.length < 2) continue;
      const z = (n.zone && zoneById.get(n.zone)) || findZoneForXY(n.xy);
      topoNodes.push({
        ...n,
        entityKey: `node:${n.id || n.label}`,
        entityKind: 'node',
        id: n.id || n.label,
        entityId:n.entity_id || n.id,
        mapRef:rawTopoNodes===topo.nodes ? activeSource().data?.map_ref : {id:sem?.id,revision:sem?.revision},
        label: n.label || n.name || n.id || '节点',
        accessible: n.accessible !== false,
        zoneLabel: z?.label || (n.environment === 'outdoor' ? '室外' : n.environment === 'indoor' ? '室内' : ''),
        aliases: Array.isArray(n.aliases) ? n.aliases : [],
        kindLabel: n.accessible === false ? '参考点' : '拓扑路标',
      });
    }

    // 5. Topological Edges (enriched with surface label, width, steppable & locomotion passability)
    const rawTopoEdges = Array.isArray(topo.edges) && topo.edges.length
      ? topo.edges
      : (hasSem && Array.isArray(sem.edges)
        ? sem.edges.map(e => (Array.isArray(e) ? { from: e[0], to: e[1], terrain: 'indoor', steppable: 1.0 } : e))
        : []);
    const topoEdges = rawTopoEdges.map(e => {
      const from = e.from || e[0];
      const to = e.to || e[1];
      const terrain = e.terrain || e.surface || 'indoor';
      const steppable = Number.isFinite(e.steppable) ? e.steppable : (terrain === 'stairs' || terrain === 'step' ? 0.45 : 1.0);
      const passable = steppable >= profile.min_steppable;
      return {
        from,
        to,
        terrain,
        terrainLabel: TERRAIN_LABELS[terrain] || TERRAIN_LABELS.default,
        width_m: Number.isFinite(e.width_m) ? e.width_m : null,
        steppable,
        passable,
      };
    });

    // 6. Landmarks
    const landmarks = [];
    const publishedLandmarks=atlas.landmarks || atlas.landmarks_detail;
    if (Array.isArray(publishedLandmarks) && publishedLandmarks.length) {
      for (const lm of publishedLandmarks) {
        const xy=lm?.anchor || lm?.xy;
        if (!Array.isArray(xy) || xy.length < 2) continue;
        landmarks.push({
          ...lm,
          xy,
          entityKey: `landmark:${lm.id || lm.label}`,
          entityKind: 'landmark',
          id: lm.id || lm.label,
          label: lm.name || lm.label || lm.id || '地标',
          published:lm.status==='confirmed' && !!lm.id,
          kindLabel: lm.status === 'proposed' ? '候选地标' : '已核验地标',
          aliases: Array.isArray(lm.aliases) ? lm.aliases : [],
        });
      }
    } else if (topoNodes.length) {
      for (const n of topoNodes) {
        landmarks.push({
          entityKey: n.entityKey,
          entityKind: 'node',
          id: n.id,
          label: n.label,
          xy: n.xy,
          status: n.accessible ? 'confirmed' : 'proposed',
          kindLabel: n.zoneLabel ? `${n.zoneLabel} · 地标` : '先验地标',
          aliases: n.aliases,
          viewpoints: [],
          entrance_pose: null,
        });
      }
    }
    if (!landmarks.length && observations.length) {
      for (const obs of observations) {
        landmarks.push({
          entityKey: obs.entityKey,
          entityKind: 'observation',
          id: obs.id,
          label: obs.label,
          xy: obs.xy,
          status: 'proposed',
          kindLabel: '实时观测',
          viewpoints: [],
          entrance_pose: null,
        });
      }
    }

    const avoidRegions = Array.isArray(atlas.avoid_regions) ? atlas.avoid_regions : [];

    // 7. Actionable Semantic Entities for Natural-Language Task Ribbon (deduplicated & stably sorted)
    const seenKeys = new Set();
    const semanticItems = [];
    const pushItem = item => {
      if (!item || !item.label || seenKeys.has(item.entityKey)) return;
      seenKeys.add(item.entityKey);
      semanticItems.push(item);
    };
    for(const lm of landmarks.filter(l=>l.published))pushItem(lm);
    for (const n of [...topoNodes].sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'))) pushItem(n);
    for (const s of [...structures].sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'))) pushItem(s);
    for (const o of observations) pushItem(o);

    return {
      currentZone,
      landmarks,
      avoidRegions,
      topoNodes,
      topoEdges,
      structures,
      features,
      observations,
      semanticItems,
      semanticSource: hasSem ? (sem.source || sem.id || '场景先验') : (activeSource().data ? 'survey-session' : ''),
    };
  }

  function drawWorldRing3D(ctx, project, cx, cy, radius, z, stroke, fill, dash = []) {
    ctx.save();
    ctx.beginPath();
    let started = false;
    for (let i = 0; i <= 36; i++) {
      const a = (i / 36) * Math.PI * 2;
      const p = project(cx + radius * Math.cos(a), cy + radius * Math.sin(a), z);
      if (!p) { started = false; continue; }
      if (!started) { ctx.moveTo(p.sx, p.sy); started = true; }
      else ctx.lineTo(p.sx, p.sy);
    }
    ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) {
      ctx.setLineDash(dash);
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1.8;
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawPill3D(ctx, sx, sy, text, bg, border, fg, font = '600 10.5px system-ui, sans-serif') {
    if (!text) return;
    ctx.save();
    ctx.font = font;
    const tw = Math.ceil(ctx.measureText(text).width) + 12;
    const h = 18;
    const x = sx;
    const y = sy - h * 0.5;
    ctx.fillStyle = bg;
    ctx.strokeStyle = border;
    ctx.lineWidth = 1.1;
    if (typeof ctx.roundRect === 'function') {
      ctx.beginPath();
      ctx.roundRect(x, y, tw, h, 5);
      ctx.fill();
      ctx.stroke();
    } else {
      ctx.fillRect(x, y, tw, h);
      ctx.strokeRect(x, y, tw, h);
    }
    ctx.fillStyle = fg;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.fillText(text, x + 6, sy);
    ctx.restore();
  }

  function drawSemanticZones3D(ctx, project, structures, subtle, pickTargets) {
    for (const st of structures) {
      const poly = st?.polygon;
      if (!Array.isArray(poly) || poly.length < 3) continue;
      const style = ZONE_STYLES[st.kind] || ZONE_STYLES.structure;
      const isSelected = state.selectedEntityKey === st.entityKey;
      const basePts = poly.map(pt => project(pt[0], pt[1], 0.015));
      if (basePts.some(p => !p)) continue;

      ctx.save();
      // 3D Ground semantic zone fill
      ctx.fillStyle = isSelected ? 'rgba(56, 232, 255, 0.22)' : (subtle ? style.subtleFill : style.fill);
      ctx.strokeStyle = isSelected ? '#38e8ff' : (st.isCurrent ? '#d6fb80' : (subtle ? style.subtleStroke : style.stroke));
      ctx.lineWidth = isSelected ? 2.4 : (st.isCurrent ? 2.0 : (subtle ? 1.0 : 1.5));
      ctx.beginPath();
      basePts.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // In full topology mode, extrude vertical wireframe walls for structures/zones
      let labelAnchor = basePts[0];
      if (!subtle) {
        const roofZ = st.entityKind === 'structure' ? 0.65 : 0.42;
        const roofPts = poly.map(pt => project(pt[0], pt[1], roofZ));
        if (!roofPts.some(p => !p)) {
          ctx.strokeStyle = isSelected ? '#38e8ff' : (st.loop_traversable ? 'rgba(130, 224, 178, 0.72)' : style.stroke);
          ctx.lineWidth = isSelected ? 2.0 : 1.25;
          ctx.setLineDash(st.entityKind === 'zone' ? [5, 4] : []);
          ctx.beginPath();
          roofPts.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
          ctx.closePath();
          ctx.stroke();
          for (let i = 0; i < basePts.length; i++) {
            ctx.beginPath();
            ctx.moveTo(basePts[i].sx, basePts[i].sy);
            ctx.lineTo(roofPts[i].sx, roofPts[i].sy);
            ctx.stroke();
          }
          ctx.setLineDash([]);
          const cp = project(st.center[0], st.center[1], roofZ + 0.06);
          if (cp) labelAnchor = cp;
        }
      } else {
        const cp = project(st.center[0], st.center[1], 0.04);
        if (cp) labelAnchor = cp;
      }

      if (st.label && labelAnchor) {
        const prefix = st.isCurrent ? '当前 · ' : (st.kindLabel ? st.kindLabel + ' · ' : '');
        const tag = `${prefix}${st.label}${st.loop_traversable ? ' ↻可闭环' : ''}`;
        drawPill3D(
          ctx,
          labelAnchor.sx - 24,
          labelAnchor.sy - 8,
          tag,
          isSelected ? 'rgba(10, 48, 58, 0.94)' : 'rgba(12, 34, 38, 0.84)',
          isSelected ? '#38e8ff' : (st.isCurrent ? '#d6fb80' : style.stroke),
          isSelected ? '#d8fbff' : (st.isCurrent ? '#e6ffaa' : style.badge),
          subtle ? '600 10px system-ui, sans-serif' : '600 11px system-ui, sans-serif'
        );
        if (pickTargets && !subtle) {
          pickTargets.push({ kind: 'atlas_entity', entityKey: st.entityKey, entity: st, circle: [labelAnchor.sx, labelAnchor.sy - 8, 22] });
        }
      }
      ctx.restore();
    }
  }

  function draw3DOverlay(ctx, project, snapshot, robot, frame, opts = {}) {
    if (!ctx || !project) return;
    const entities = collectAtlasEntities(snapshot, frame, robot);
    const pickTargets = Array.isArray(opts.pickTargets) ? opts.pickTargets : null;

    // Subtle semantic zone footprints remain fused into ALL 3D modes when semantics layer is enabled
    if (state.mode !== 'topology' && opts.showSemanticZones !== false && entities.structures.length) {
      drawSemanticZones3D(ctx, project, entities.structures, true, null);
    }

    if (state.mode === 'occupancy' || state.mode === 'orthophoto') return;

    if (state.mode === 'safety_envelope') {
      if (robot && Number.isFinite(robot.x) && Number.isFinite(robot.y)) {
        drawWorldRing3D(ctx, project, robot.x, robot.y, 0.30, 0.024, 'rgba(244, 108, 92, 0.92)', 'rgba(244, 108, 92, 0.14)');
        drawWorldRing3D(ctx, project, robot.x, robot.y, state.envelopeRadiusM, 0.022, 'rgba(248, 186, 86, 0.88)', 'rgba(248, 186, 86, 0.09)', [6, 5]);
      }
      for (const av of entities.avoidRegions) {
        const xy = av?.center_xy || av?.xy;
        const r = Number(av?.radius_m) || 0.6;
        if (!Array.isArray(xy) || xy.length < 2) continue;
        drawWorldRing3D(ctx, project, xy[0], xy[1], r, 0.026, 'rgba(246, 106, 94, 0.95)', 'rgba(246, 106, 94, 0.22)', [5, 4]);
      }
      return;
    }

    if (state.mode === 'landmarks') {
      for (const lm of entities.landmarks) {
        const [lx, ly] = lm.xy;
        const base = project(lx, ly, 0.02);
        const top = project(lx, ly, 0.58);
        if (!base || !top) continue;
        const isSelected = state.selectedEntityKey === lm.entityKey;
        const confirmed = lm.status !== 'proposed';
        const color = isSelected ? '#38e8ff' : (confirmed ? '#64f0b8' : '#ffd07a');
        if (isSelected) {
          drawWorldRing3D(ctx, project, lx, ly, 0.32, 0.025, '#38e8ff', 'rgba(56, 232, 255, 0.18)');
        }
        for (const vp of (lm.viewpoints || []).slice(0, 12)) {
          if (!Array.isArray(vp) || vp.length < 2) continue;
          const pVp = project(vp[0], vp[1], 0.03);
          if (!pVp) continue;
          ctx.save();
          ctx.strokeStyle = 'rgba(100, 240, 184, 0.36)';
          ctx.lineWidth = 1.2;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(pVp.sx, pVp.sy);
          ctx.lineTo(base.sx, base.sy);
          ctx.stroke();
          ctx.restore();
        }
        if (lm.entrance_pose && Number.isFinite(lm.entrance_pose.x) && Number.isFinite(lm.entrance_pose.y)) {
          const ep = lm.entrance_pose;
          const yaw = Number(ep.yaw || 0);
          const p0 = project(ep.x, ep.y, 0.04);
          const p1 = project(ep.x + 0.45 * Math.cos(yaw), ep.y + 0.45 * Math.sin(yaw), 0.04);
          if (p0 && p1) {
            ctx.save();
            ctx.strokeStyle = '#58e6ff';
            ctx.lineWidth = 2.4;
            ctx.beginPath();
            ctx.moveTo(p0.sx, p0.sy);
            ctx.lineTo(p1.sx, p1.sy);
            ctx.stroke();
            ctx.restore();
          }
        }
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = isSelected ? 2.6 : 2;
        ctx.beginPath();
        ctx.moveTo(base.sx, base.sy);
        ctx.lineTo(top.sx, top.sy);
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(top.sx, top.sy, isSelected ? 6 : 4.6, 0, Math.PI * 2);
        ctx.fill();
        const tag = `${lm.label}${lm.aliases?.length ? ' (' + lm.aliases[0] + ')' : ''}`;
        drawPill3D(ctx, top.sx + 8, top.sy, tag, 'rgba(12, 34, 38, 0.88)', color, '#eef8f4');
        ctx.restore();
        if (pickTargets) {
          pickTargets.push({ kind: 'atlas_entity', entityKey: lm.entityKey, entity: lm, circle: [top.sx, top.sy, 16] });
        }
      }
      return;
    }

    if (state.mode === 'topology') {
      // 1. Full 3D semantic zone footprints & extruded building wireframes
      drawSemanticZones3D(ctx, project, entities.structures, false, pickTargets);

      // 2. 3D semantic prior features (furniture / barriers / landmarks)
      for (const f of entities.features) {
        const hw = (f.size[0] || 0.4) * 0.5, hh = (f.size[1] || 0.4) * 0.5;
        const poly = [
          [f.xy[0] - hw, f.xy[1] - hh],
          [f.xy[0] + hw, f.xy[1] - hh],
          [f.xy[0] + hw, f.xy[1] + hh],
          [f.xy[0] - hw, f.xy[1] + hh],
        ];
        const bPts = poly.map(pt => project(pt[0], pt[1], 0.02));
        const tPts = poly.map(pt => project(pt[0], pt[1], 0.34));
        if (bPts.some(p => !p) || tPts.some(p => !p)) continue;
        const st = FEATURE_STYLES[f.kind] || FEATURE_STYLES.furniture;
        ctx.save();
        ctx.fillStyle = st.fill;
        ctx.strokeStyle = st.stroke;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        bPts.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
        ctx.beginPath();
        tPts.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
        ctx.closePath();
        ctx.stroke();
        for (let i = 0; i < 4; i++) {
          ctx.beginPath();
          ctx.moveTo(bPts[i].sx, bPts[i].sy);
          ctx.lineTo(tPts[i].sx, tPts[i].sy);
          ctx.stroke();
        }
        ctx.restore();
      }

      const byIdMap = new Map();
      for (const n of entities.topoNodes) {
        if (n?.id && Array.isArray(n.xy) && n.xy.length >= 2) byIdMap.set(n.id, n);
      }

      // 3. Terrain- & locomotion-colored 3D topological road edges + midpoint semantic badges
      for (const e of entities.topoEdges) {
        const a = byIdMap.get(e.from);
        const b = byIdMap.get(e.to);
        if (!a || !b) continue;
        const pa = project(a.xy[0], a.xy[1], 0.05);
        const pb = project(b.xy[0], b.xy[1], 0.05);
        if (!pa || !pb) continue;
        const edgeColor = !e.passable ? '#ff8b5c' : (TERRAIN_COLORS[e.terrain] || TERRAIN_COLORS.default);
        ctx.save();
        ctx.strokeStyle = edgeColor;
        ctx.lineWidth = e.passable ? 3.0 : 2.4;
        if (!e.passable) ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(pa.sx, pa.sy);
        ctx.lineTo(pb.sx, pb.sy);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();

        if (Math.hypot(pb.sx - pa.sx, pb.sy - pa.sy) > 54) {
          const mid = project((a.xy[0] + b.xy[0]) * 0.5, (a.xy[1] + b.xy[1]) * 0.5, 0.08);
          if (mid) {
            const wTxt = e.width_m ? ` ${e.width_m.toFixed(1)}m` : '';
            const blockTxt = !e.passable ? ' · 禁入' : '';
            drawPill3D(
              ctx,
              mid.sx - 24,
              mid.sy,
              `${e.terrainLabel}${wTxt}${blockTxt}`,
              'rgba(10, 28, 32, 0.82)',
              edgeColor,
              !e.passable ? '#ffd1bd' : '#d8f6ec',
              '600 9.5px system-ui, sans-serif'
            );
          }
        }
      }

      // 4. Semantic Topological Nodes (3D pins + accessibility + zone tag + selection ring)
      for (const n of byIdMap.values()) {
        const base = project(n.xy[0], n.xy[1], 0.03);
        const top = project(n.xy[0], n.xy[1], 0.34);
        if (!base || !top) continue;
        const isSelected = state.selectedEntityKey === n.entityKey;
        const color = isSelected ? '#38e8ff' : (n.accessible ? '#d6fb80' : '#ffb870');
        if (isSelected) {
          drawWorldRing3D(ctx, project, n.xy[0], n.xy[1], 0.30, 0.03, '#38e8ff', 'rgba(56, 232, 255, 0.20)');
        }
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = isSelected ? 2.5 : 1.8;
        ctx.beginPath();
        ctx.moveTo(base.sx, base.sy);
        ctx.lineTo(top.sx, top.sy);
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.strokeStyle = '#11292d';
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(top.sx, top.sy, isSelected ? 6.0 : 4.8, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        const tag = `${n.label}${n.accessible ? '' : ' (不可达)'}`;
        drawPill3D(
          ctx,
          top.sx + 8,
          top.sy,
          tag,
          isSelected ? 'rgba(10, 50, 62, 0.95)' : 'rgba(12, 34, 38, 0.88)',
          color,
          isSelected ? '#d8fbff' : '#f1fbf7'
        );
        ctx.restore();
        if (pickTargets) {
          pickTargets.push({ kind: 'atlas_entity', entityKey: n.entityKey, entity: n, circle: [top.sx, top.sy, 16] });
        }
      }

      // 5. Fuse Live Semantic Observations into the Topological Graph
      for (const obs of entities.observations) {
        const base = project(obs.xy[0], obs.xy[1], 0.03);
        const top = project(obs.xy[0], obs.xy[1], 0.42);
        if (!base || !top) continue;
        const isSelected = state.selectedEntityKey === obs.entityKey;
        const color = isSelected ? '#38e8ff' : '#ffe596';
        // Connect to nearest topological node (or robot) with dashed semantic association line
        let anchor = robot && Number.isFinite(robot.x) ? project(robot.x, robot.y, 0.05) : null;
        let bestD = Infinity;
        for (const n of byIdMap.values()) {
          const d = Math.hypot(n.xy[0] - obs.xy[0], n.xy[1] - obs.xy[1]);
          if (d < bestD && d < 3.5) {
            bestD = d;
            anchor = project(n.xy[0], n.xy[1], 0.05);
          }
        }
        if (anchor) {
          ctx.save();
          ctx.strokeStyle = 'rgba(255, 229, 150, 0.45)';
          ctx.lineWidth = 1.2;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(anchor.sx, anchor.sy);
          ctx.lineTo(base.sx, base.sy);
          ctx.stroke();
          ctx.restore();
        }
        if (isSelected) {
          drawWorldRing3D(ctx, project, obs.xy[0], obs.xy[1], 0.28, 0.03, '#38e8ff', 'rgba(56, 232, 255, 0.20)');
        }
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(base.sx, base.sy);
        ctx.lineTo(top.sx, top.sy);
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(top.sx, top.sy, isSelected ? 5.8 : 4.2, 0, Math.PI * 2);
        ctx.fill();
        const conf = Number.isFinite(obs.confidence) ? ` ${Math.round(obs.confidence * 100)}%` : '';
        drawPill3D(ctx, top.sx + 7, top.sy, `观测 · ${obs.label}${conf}`, 'rgba(22, 34, 30, 0.88)', color, '#fff5d1');
        ctx.restore();
        if (pickTargets) {
          pickTargets.push({ kind: 'atlas_entity', entityKey: obs.entityKey, entity: obs, circle: [top.sx, top.sy, 16] });
        }
      }
    }
  }

  function build2DOverlayCanvas(grid, snapshot) {
    if (!grid || !Array.isArray(grid.cells) || state.mode === 'occupancy' || typeof document === 'undefined') return null;
    const field = resolveRoamField(grid, snapshot);
    const canvas = document.createElement('canvas');
    canvas.width = grid.width;
    canvas.height = grid.height;
    const ctx = canvas.getContext('2d');
    const img = ctx.createImageData(grid.width, grid.height);
    for (let i = 0; i < grid.cells.length; i++) {
      const rgba = cellColorRgba(grid.cells[i], i, field);
      img.data.set(rgba, i * 4);
    }
    ctx.putImageData(img, 0, 0);
    return canvas;
  }

  function openNaturalLanguageDraft(promptOrTask, bindingOverride = null) {
    const promptText = typeof promptOrTask === 'object' ? promptOrTask?.prompt : promptOrTask;
    const binding = bindingOverride || (typeof promptOrTask === 'object' ? promptOrTask?.targetBinding : null);
    if (typeof document === 'undefined' || !promptText) return false;
    const textarea = document.getElementById('task-text');
    const openBtn = document.getElementById('open-task');
    if (textarea) {
      textarea.value = promptText;
      textarea.dataset.boundText = promptText;
      if (binding?.entityId) textarea.dataset.entityId = String(binding.entityId);
      else if (textarea.dataset) delete textarea.dataset.entityId;
      if (binding?.label && textarea.dataset) textarea.dataset.entityLabel = String(binding.label);
      if (binding?.mapRef?.revision && textarea.dataset) textarea.dataset.mapRevision = String(binding.mapRef.revision);
      else if (textarea.dataset) delete textarea.dataset.mapRevision;
      if(binding?.mapRef?.id)textarea.dataset.mapId=String(binding.mapRef.id);
      else if(textarea.dataset)delete textarea.dataset.mapId;
    }
    if (openBtn && !openBtn.disabled) {
      openBtn.click();
      return true;
    }
    const modal = document.getElementById('task-modal');
    if (modal && typeof modal.showModal === 'function' && !modal.open) {
      modal.showModal();
      textarea?.focus();
      return true;
    }
    return false;
  }

  function selectEntity(entityKey) {
    state.selectedEntityKey = state.selectedEntityKey === entityKey ? null : (entityKey || null);
    state.lastRibbonSig = '';
    emitChange();
  }

  function renderSemanticRibbon() {
    if (typeof document === 'undefined') return;
    const ribbon = document.getElementById('monitor-semantic-ribbon');
    if (!ribbon) return;
    const entities = collectAtlasEntities(state.lastSnapshot, state.lastFrame, state.lastRobot);
    const items = entities.semanticItems || [];
    const showRibbon = items.length > 0 && (state.mode === 'topology' || state.mode === 'landmarks');
    const sig = JSON.stringify({
      show: showRibbon,
      mode: state.mode,
      sel: state.selectedEntityKey,
      map: publishedMap.data?.map_ref,
      cur: entities.currentZone?.label || '',
      items: items.map(it => [it.entityKey, it.label, it.kindLabel, it.isCurrent || false]),
    });
    if (sig === state.lastRibbonSig) return;
    state.lastRibbonSig = sig;
    ribbon.hidden = !showRibbon;
    if (!showRibbon) {
      ribbon.replaceChildren();
      return;
    }

    const frag = document.createDocumentFragment();

    // Current semantic zone pill
    const head = document.createElement('div');
    head.className = 'semantic-ribbon-head';
    const curBadge = document.createElement('span');
    curBadge.className = 'semantic-zone-pill';
    curBadge.textContent = entities.currentZone
      ? `当前所在：${entities.currentZone.kindLabel} · ${entities.currentZone.label}`
      : `语义来源：${entities.semanticSource || '实时拓扑'}`;
    head.appendChild(curBadge);

    const chipsWrap = document.createElement('div');
    chipsWrap.className = 'semantic-chip-list';
    chipsWrap.setAttribute('role', 'group');
    chipsWrap.setAttribute('aria-label', '点击语义地标或区域生成自然语言指令');

    for (const item of items.slice(0, 14)) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `semantic-entity-chip kind-${item.entityKind}`;
      btn.dataset.entityKey = item.entityKey;
      btn.setAttribute('aria-pressed', String(state.selectedEntityKey === item.entityKey));
      const tag = item.entityKind === 'observation' ? '观测' : (item.entityKind === 'zone' || item.entityKind === 'structure' ? item.kindLabel : '地标');
      btn.textContent = `${tag} · ${item.label}`;
      btn.addEventListener('click', () => selectEntity(item.entityKey));
      chipsWrap.appendChild(btn);
    }
    head.appendChild(chipsWrap);
    frag.appendChild(head);

    // Selected entity details & 1-click Natural-Language Task buttons
    const selected = items.find(it => it.entityKey === state.selectedEntityKey) || null;
    if (selected) {
      const actionsBar = document.createElement('div');
      actionsBar.className = 'semantic-nl-actions';
      const meta = document.createElement('span');
      meta.className = 'semantic-nl-meta';
      const coord = Array.isArray(selected.xy)
        ? `(${selected.xy[0].toFixed(2)}, ${selected.xy[1].toFixed(2)}) m`
        : (Array.isArray(selected.center) ? `中心 (${selected.center[0].toFixed(2)}, ${selected.center[1].toFixed(2)}) m` : '');
      const extra = selected.zoneLabel ? ` · 位于 ${selected.zoneLabel}` : (selected.aliases?.length ? ` · 别名 ${selected.aliases.join('/')}` : '');
      meta.textContent = `已选「${selected.label}」${coord ? ' ' + coord : ''}${extra}`;
      actionsBar.appendChild(meta);

      const sameLabelCount = items.filter(it => it.label === selected.label).length;
      const tasks = publicationBinding(selected) ? suggestNaturalLanguageTasks(selected,{disambiguate:sameLabelCount>1}) : [];
      if(!tasks.length)meta.textContent+=' · 等待已发布地图确认实体后可下发任务';
      for (const t of tasks) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'semantic-nl-btn';
        btn.dataset.nlPrompt = t.prompt;
        if (t.targetBinding?.entityId) btn.dataset.entityId = t.targetBinding.entityId;
        if (t.targetBinding?.mapRef?.revision) btn.dataset.mapRevision = t.targetBinding.mapRef.revision;
        btn.textContent = `＋ ${t.label}`;
        btn.title = `填入自然语言任务：${t.prompt}`;
        btn.addEventListener('click', () => openNaturalLanguageDraft(t));
        actionsBar.appendChild(btn);
      }
      frag.appendChild(actionsBar);
    }

    ribbon.replaceChildren(frag);
  }

  function syncSnapshot(snapshot, robot, frame) {
    state.lastSnapshot = snapshot || null;
    state.lastRobot = robot || null;
    state.lastFrame = frame || null;
    renderSemanticRibbon();
    syncSummaryText();
  }

  function emitChange() {
    syncControlsUI();
    renderSemanticRibbon();
    for (const fn of state.onChangeCallbacks) {
      try { fn(getState()); } catch {}
    }
  }

  function getState() {
    return {
      mode: state.mode,
      roamSubmode: state.roamSubmode,
      locomotion: state.locomotion,
      envelopeRadiusM: state.envelopeRadiusM,
      orthoOpacity: state.orthoOpacity,
      missionAvailable: Boolean(activeSource().data),
      selectedEntityKey: state.selectedEntityKey,
    };
  }

  function setMode(mode) {
    if (!ATLAS_MODES.includes(mode)) return;
    state.mode = mode;
    if (mode !== 'topology' && mode !== 'landmarks') {
      state.selectedEntityKey = null;
    }
    if (mode === 'orthophoto' && typeof document !== 'undefined') {
      const sel = document.getElementById('monitor-cloud-mode');
      if (sel && sel.value !== 'rgb') {
        sel.value = 'rgb';
        sel.dispatchEvent(new Event('change'));
      }
    }
    emitChange();
  }

  function setRoamSubmode(sub) {
    if (!ROAM_SUBMODES.includes(sub)) return;
    state.roamSubmode = sub;
    emitChange();
  }

  function setLocomotion(profileId) {
    if (!LOCOMOTION_PROFILES[profileId]) return;
    state.locomotion = profileId;
    emitChange();
  }

  function setEnvelopeRadius(m) {
    if (!Number.isFinite(m)) return;
    state.envelopeRadiusM = Math.max(0.32, Math.min(1.20, Number(m)));
    emitChange();
  }

  function setOrthoOpacity(alpha) {
    if (!Number.isFinite(alpha)) return;
    state.orthoOpacity = clamp01(alpha);
    emitChange();
  }

  function onChange(fn) {
    if (typeof fn === 'function') state.onChangeCallbacks.push(fn);
  }

  function syncSummaryText() {
    if (typeof document === 'undefined') return;
    const summary = document.getElementById('monitor-atlas-summary');
    if (!summary) return;
    const entities = collectAtlasEntities(state.lastSnapshot, state.lastFrame, state.lastRobot);
    const semStats = entities.semanticItems.length
      ? ` · ${entities.structures.length} 分区 / ${entities.topoNodes.length} 路标 / ${entities.topoEdges.length} 路边 / ${entities.observations.length} 实时目标（点选即生成自然语言任务）`
      : '';
    const hints = {
      occupancy: '默认三维/二维占据栅格与点云融合视图',
      landmarks: `三维语义地标立柱 · 多视角视线扇区 · 可停靠入口朝向${entities.landmarks.length ? '（共 ' + entities.landmarks.length + ' 个，点选生成指令）' : ''}`,
      safety_envelope: `三维安全净空热力场 · LingAo 硬半径 0.30 m + 走廊裕度 ${state.envelopeRadiusM.toFixed(2)} m`,
      roam: `ROAM 四通道语义代价（${LOCOMOTION_PROFILES[state.locomotion].label}）· ${recentMission.data?.semantic_costmap ? 'survey-session 实测语义图' : '实时占据净空派生场'}`,
      orthophoto: `三维相机真彩点云 + 底格叠透率 ${Math.round(state.orthoOpacity * 100)}%`,
      topology: `三维语义拓扑融合图（室内外分区 · 材质路边 · 实时语义目标）${semStats}`,
    };
    const nextText = hints[state.mode] || '';
    if (summary.textContent !== nextText) summary.textContent = nextText;
  }

  function syncControlsUI() {
    if (typeof document === 'undefined') return;
    document.querySelectorAll('#monitor-six-map-deck [data-monitor-atlas]').forEach(btn => {
      const active = btn.dataset.monitorAtlas === state.mode;
      btn.setAttribute('aria-selected', String(active));
    });
    const bar = document.getElementById('monitor-atlas-bar');
    if (!bar) return;
    const isOcc = state.mode === 'occupancy';
    bar.hidden = isOcc;
    const roamGrp = document.getElementById('monitor-atlas-roam-controls');
    const envGrp = document.getElementById('monitor-atlas-env-controls');
    const orthoGrp = document.getElementById('monitor-atlas-ortho-controls');
    if (roamGrp) roamGrp.hidden = state.mode !== 'roam';
    if (envGrp) envGrp.hidden = state.mode !== 'safety_envelope';
    if (orthoGrp) orthoGrp.hidden = state.mode !== 'orthophoto';

    document.querySelectorAll('[data-roam-sub]').forEach(b => {
      b.setAttribute('aria-pressed', String(b.dataset.roamSub === state.roamSubmode));
    });
    document.querySelectorAll('[data-roam-loco]').forEach(b => {
      b.setAttribute('aria-pressed', String(b.dataset.roamLoco === state.locomotion));
    });
    const envVal = document.getElementById('monitor-env-val');
    if (envVal) envVal.textContent = `${state.envelopeRadiusM.toFixed(2)} m`;
    const orthoVal = document.getElementById('monitor-ortho-val');
    if (orthoVal) orthoVal.textContent = `${Math.round(state.orthoOpacity * 100)}%`;

    syncSummaryText();
  }

  async function refreshExplorationAtlas(force = false, source = activeSource()) {
    if (typeof fetch !== 'function') return;
    const now = Date.now();
    if (!force && now - source.checkedAt < 5000) return;
    source.checkedAt=now;
    const sequence=++source.sequence;
    try {
      const res = await fetch(source===publishedMap?'/api/exploration-mission?view=published':'/api/exploration-mission', { cache: 'no-store', signal:root.AbortSignal?.timeout?.(4500) });
      if (!res.ok) throw new Error('atlas unavailable');
      const data = await res.json();
      if(sequence!==source.sequence)return;
      const mission=data && Object.hasOwn(data,'mission') ? data.mission : data?.map_atlas?data:null;
      source.data=source===publishedMap && (data?.projection?.stale || mission?.projection?.stale) ? null : mission;
      source.receivedAt=Date.now();
      if (activeSource()===source && state.mode !== 'occupancy') emitChange();
      return true;
    } catch {
      if(sequence!==source.sequence)return;
      source.data=null;
      state.lastRibbonSig='';
      if(activeSource()===source && state.mode!=='occupancy')emitChange();
      return true;
    }
  }

  function wireUI() {
    if (typeof document === 'undefined') return;
    const deck = document.getElementById('monitor-six-map-deck');
    if (!deck) return;
    deck.querySelectorAll('[data-monitor-atlas]').forEach(btn => {
      btn.addEventListener('click', () => {
        setMode(btn.dataset.monitorAtlas);
        refreshExplorationAtlas(true);
      });
    });
    document.querySelectorAll('[data-roam-sub]').forEach(btn => {
      btn.addEventListener('click', () => setRoamSubmode(btn.dataset.roamSub));
    });
    document.querySelectorAll('[data-roam-loco]').forEach(btn => {
      btn.addEventListener('click', () => setLocomotion(btn.dataset.roamLoco));
    });
    const envRange = document.getElementById('monitor-env-range');
    if (envRange) {
      envRange.addEventListener('input', () => setEnvelopeRadius(parseFloat(envRange.value)));
    }
    const orthoRange = document.getElementById('monitor-ortho-range');
    if (orthoRange) {
      orthoRange.addEventListener('input', () => setOrthoOpacity(parseFloat(orthoRange.value) / 100));
    }
    syncControlsUI();
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wireUI);
    else wireUI();
  }

  const exported = {
    ATLAS_MODES,
    ROAM_SUBMODES,
    LOCOMOTION_PROFILES,
    ZONE_STYLES,
    TERRAIN_LABELS,
    getState,
    setMode,
    setRoamSubmode,
    setLocomotion,
    setEnvelopeRadius,
    setOrthoOpacity,
    selectEntity,
    suggestNaturalLanguageTasks,
    openNaturalLanguageDraft,
    onChange,
    syncSnapshot,
    isRoamOverlayCompatible,
    resolveRoamField,
    cellColorRgba,
    tileFillStyle3D,
    collectAtlasEntities,
    draw3DOverlay,
    build2DOverlayCanvas,
    refreshExplorationAtlas,
    refreshPublishedMap: () => refreshExplorationAtlas(false, publishedMap),
    getPublishedMap: () => Date.now()-publishedMap.receivedAt < 6000 ? publishedMap.data : null,
  };
  root.EdgeMonitorAtlas = exported;
  if (typeof module !== 'undefined' && module.exports) module.exports = exported;
})(typeof globalThis !== 'undefined' ? globalThis : window);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.roam-atlas', window.EdgeMonitorAtlas);
