/* SDD-071: Interactive 3D Local Fused Map, 3D Robot Digital-Twin & Draggable Multi-Entity HUD Popovers */
(function initEdgeCockpit(global) {
  'use strict';

  const SENSORS = [
    { id: 'd435', short: 'D435 相机', title: 'RealSense D435', sub: 'RGB 与深度', mount: [0.225, 0, 0.165], nudge: [54, 6], color: '#58e6d9' },
    { id: 'front_mid360', short: '前 Mid-360', title: '前向 Mid-360', sub: '前向下倾 40°', mount: [0.215, 0, 0.205], pitch: 40, yaw: 0, nudge: [58, 28], color: '#d6fb80' },
    { id: 'imu', short: 'Orin · IMU', title: 'Orin NX · IMU', sub: '姿态惯导 & 边缘算力', mount: [-0.015, 0.0, 0.352], nudge: [-64, -28], color: '#9ad8ff' },
    { id: 'rtk', short: 'GPS-RTK', title: 'GPS-RTK 天线', sub: '单天线 GNGGA 消漂', mount: [-0.15, -0.10, 0.382], nudge: [-72, -2], color: '#ffd37a' },
    { id: 'rear_mid360', short: '后 Mid-360', title: '后向 Mid-360', sub: '水平后装 · 偏航 180°', mount: [-0.170, 0.110, 0.268], pitch: 0, yaw: 180, nudge: [-64, 24], color: '#ffb088' },
    { id: 'chassis', short: '四驱底盘', title: 'LingAo 四驱底盘', sub: '轮速里程计 & 安全护盾', mount: [0.02, -0.15, 0.09], nudge: [4, 42], color: '#b4f0a7' },
  ];

  const SECTOR_LABELS = { front: '前方扇区', left: '左侧扇区', right: '右侧走廊', rear: '后方扇区' };

  const openPopovers = new Map();
  let topZ = 70;
  let lastSnapshot = null;
  let pollTimer = 0;
  let replayMode = false;
  let writeState = { enabled: true, reason: '' };
  let cloudModeManual = false;

  function evaluateGroundPointTask(gp, snapshot, opts = {}) {
    const isReplay = Boolean(opts.replay ?? replayMode);
    if (isReplay) {
      return {
        allowed: false,
        code: 'replay',
        reason: opts.reason || '历史回放模式下不能下发任务，请先点击「返回实时」。',
        controlFrame: '',
        text: '',
      };
    }
    const observeOnly = snapshot?.task_proxy_mode === 'observe';
    if (opts.enabled === false || observeOnly) {
      return {
        allowed: false,
        code: observeOnly ? 'observe_only' : 'write_blocked',
        reason: opts.reason || (observeOnly
          ? '当前工作台是只读观测台，未连接任务代理，不能下发任务。'
          : '当前连接不可写，暂时不能下发任务。'),
        controlFrame: '',
        text: '',
      };
    }
    const odomSrc = snapshot?.sources?.odom;
    const controlFrame = typeof odomSrc?.data?.frame === 'string' ? odomSrc.data.frame.trim() : '';
    const pointFrame = typeof gp?.frame === 'string' ? gp.frame.trim() : '';
    if (odomSrc?.fresh !== true || !controlFrame) {
      return {
        allowed: false,
        code: 'odom_unavailable',
        reason: '缺少新鲜里程计坐标系，无法确认落点与底盘控制坐标系一致。',
        controlFrame,
        text: '',
      };
    }
    const norm = v => v.toLowerCase().replace(/^\/+/, '');
    if (!pointFrame || norm(pointFrame) !== norm(controlFrame)) {
      return {
        allowed: false,
        code: 'frame_mismatch',
        reason: `落点坐标系 (${pointFrame || '未知'}) 与底盘控制坐标系 (${controlFrame}) 不一致，请先对齐坐标系或在已发布地图选择目标。`,
        controlFrame,
        text: '',
      };
    }
    if (norm(controlFrame) !== 'odom') {
      return {
        allowed: false,
        code: 'unsupported_control_frame',
        reason: `局部坐标巡检仅支持 odom 控制坐标系，当前里程计坐标系为 ${controlFrame}。`,
        controlFrame,
        text: '',
      };
    }
    return {
      allowed: true,
      code: 'ok',
      reason: '',
      controlFrame,
      text: `前往 ${controlFrame} 坐标系下的 (${fmt(gp.wx)}, ${fmt(gp.wy)}) 米，巡检周边环境并汇报传感器状态`,
    };
  }

  const chaseView = {az: -2.62, el: 0.51, dist: 4.05};
  const cam = {
    mode: '3d',
    preset: 'chase',
    dragMode: 'orbit',
    ...chaseView,
    panX: 0,
    panY: 0,
    panZ: 0,
    minEl: 0.14,
    maxEl: 1.47,
    minDist: 1.25,
    maxDist: 26.0,
  };

  function createCamera3D(opts = {}) {
    const defaults = {
      az: opts.az ?? -0.68,
      el: opts.el ?? 0.58,
      dist: opts.dist ?? 3.9,
      minEl: opts.minEl ?? -0.26,
      maxEl: opts.maxEl ?? 1.46,
      minDist: opts.minDist ?? 0.80,
      maxDist: opts.maxDist ?? 16.0,
    };
    return {
      ...defaults,
      panX: 0,
      panY: 0,
      panZ: 0,
      dragMode: opts.dragMode || 'orbit',
      hoverPoint: null,
      defaults,
    };
  }

  function resetCamera3D(c) {
    if (!c) return c;
    const d = c.defaults || {};
    c.az = d.az ?? -0.68;
    c.el = d.el ?? 0.58;
    c.dist = d.dist ?? 3.9;
    c.panX = 0;
    c.panY = 0;
    c.panZ = 0;
    c.hoverPoint = null;
    return c;
  }

  function computeCamera3DBasis(c, baseTarget = [0, 0, 0.18], yawOffset = 0) {
    const azWorld = yawOffset + (c.az || 0);
    const el = c.el ?? 0.58;
    const dist = Math.max(0.2, c.dist ?? 3.85);
    const target = [
      (baseTarget[0] || 0) + (c.panX || 0),
      (baseTarget[1] || 0) + (c.panY || 0),
      (baseTarget[2] || 0) + (c.panZ || 0),
    ];
    const eye = [
      target[0] + dist * Math.cos(el) * Math.cos(azWorld),
      target[1] + dist * Math.cos(el) * Math.sin(azWorld),
      target[2] + dist * Math.sin(el),
    ];
    const dx = target[0] - eye[0], dy = target[1] - eye[1], dz = target[2] - eye[2];
    const fLen = Math.hypot(dx, dy, dz) || 1;
    const fwd = [dx / fLen, dy / fLen, dz / fLen];
    const rx = fwd[1], ry = -fwd[0];
    const rLen = Math.hypot(rx, ry) || 1;
    const right = [rx / rLen, ry / rLen, 0];
    const up = [
      right[1] * fwd[2] - right[2] * fwd[1],
      right[2] * fwd[0] - right[0] * fwd[2],
      right[0] * fwd[1] - right[1] * fwd[0],
    ];
    return { target, eye, fwd, right, up, azWorld };
  }

  function orbitCamera3D(c, dx, dy) {
    c.az = (c.az || 0) - dx * 0.0082;
    c.el = clamp((c.el ?? 0.58) + dy * 0.0072, c.minEl ?? -0.26, c.maxEl ?? 1.46);
    return c;
  }

  function mapCameraBasis(robot) {
    const chase = cam.preset === 'chase';
    const ahead = chase ? 0.86 : 0;
    const target = [robot.x + ahead * Math.cos(robot.yaw), robot.y + ahead * Math.sin(robot.yaw), chase ? 0.40 : 0.18];
    return computeCamera3DBasis(cam, target, chase || cam.preset === 'fpv' ? robot.yaw : 0);
  }

  function panCamera3D(c, dx, dy, basis, focalPx = 280) {
    const b = basis || computeCamera3DBasis(c);
    const mPerPx = Math.max(0.2, c.dist || 3.85) / Math.max(80, focalPx);
    c.panX = clamp((c.panX || 0) + (-dx * b.right[0] + dy * b.up[0]) * mPerPx, -14, 14);
    c.panY = clamp((c.panY || 0) + (-dx * b.right[1] + dy * b.up[1]) * mPerPx, -14, 14);
    c.panZ = clamp((c.panZ || 0) + (-dx * b.right[2] + dy * b.up[2]) * mPerPx, -4, 6);
    return c;
  }

  function zoomCamera3D(c, factor) {
    if (!Number.isFinite(factor) || factor <= 0) return c;
    c.dist = clamp((c.dist || 3.85) * factor, c.minDist ?? 0.80, c.maxDist ?? 16.0);
    return c;
  }

  function projectPoint3D(wx, wy, wz, basis, cxScreen, cyScreen, focal, near = 0.10) {
    const dx = wx - basis.eye[0], dy = wy - basis.eye[1], dz = wz - basis.eye[2];
    const cz = dx * basis.fwd[0] + dy * basis.fwd[1] + dz * basis.fwd[2];
    if (cz < near) return null;
    const cx = dx * basis.right[0] + dy * basis.right[1] + dz * basis.right[2];
    const cy = dx * basis.up[0] + dy * basis.up[1] + dz * basis.up[2];
    return { sx: cxScreen + (cx / cz) * focal, sy: cyScreen - (cy / cz) * focal, cz };
  }

  const sceneState = {
    ready: false,
    hoverPick: null,
    selectedObstacle: null,
    selectedGround: null,
    selectedSector: null,
    pickTargets: [],
    lastProjFn: null,
    lastRayFn: null,
    lastRobot: { x: 0, y: 0, yaw: 0 },
    voxelCount: 0,
    cloudCount: 0,
    rgbCount: 0,
    visiblePinCount: 0,
  };

  function fmt(v, d = 2) {
    return Number.isFinite(v) ? Number(v).toFixed(d) : '—';
  }

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function levelForClearance(m) {
    if (!Number.isFinite(m)) return 'idle';
    if (m < 0.45) return 'danger';
    if (m < 0.85) return 'warn';
    return 'safe';
  }

  function strokeForClearance(m) {
    const lv = levelForClearance(m);
    if (lv === 'danger') return '#ff6b57';
    if (lv === 'warn') return '#f6be56';
    if (lv === 'safe') return '#4de6b8';
    return 'rgba(155, 195, 190, 0.36)';
  }

  // Reference geometry in the body frame; the 1.15 m drawing radius is a display scale.
  function drawNominalEnvelopes(ctx, project, ids) {
    const radius = 1.15, rad = Math.PI / 180;
    ctx.save();
    ctx.lineWidth = 1.1;
    ctx.setLineDash([4, 4]);
    ctx.globalAlpha = 0.70;
    const trace = points => {
      ctx.beginPath();
      let started = false;
      for (const [x, y, z] of points) {
        const p = project(x, y, z);
        if (!p) { started = false; continue; }
        if (started) ctx.lineTo(p.sx, p.sy);
        else ctx.moveTo(p.sx, p.sy);
        started = true;
      }
      ctx.stroke();
    };
    for (const sensor of SENSORS.filter(s => ids.includes(s.id))) {
      const [mx, my, mz] = sensor.mount;
      ctx.strokeStyle = sensor.color;
      if (sensor.id === 'd435') {
        const halfW = radius * Math.tan(43 * rad), halfH = radius * Math.tan(28.5 * rad);
        const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(
          ([a, b]) => [mx + radius, my + a * halfW, mz + b * halfH]);
        trace([...corners, corners[0]]);
        for (const corner of corners) trace([sensor.mount, corner]);
        continue;
      }
      const cp = Math.cos(sensor.pitch * rad), sp = Math.sin(sensor.pitch * rad);
      const cy = Math.cos(sensor.yaw * rad), sy = Math.sin(sensor.yaw * rad);
      function point(az, el) {
        const x = radius * Math.cos(el * rad) * Math.cos(az * rad);
        const y = radius * Math.cos(el * rad) * Math.sin(az * rad);
        const z = radius * Math.sin(el * rad);
        const px = cp * x + sp * z;
        return [mx + cy * px - sy * y, my + sy * px + cy * y, mz - sp * x + cp * z];
      }
      for (const el of [-7, 52]) {
        trace(Array.from({length: 73}, (_, i) => point(i * 5, el)));
      }
      for (const az of [0, 90, 180, 270]) trace([point(az, -7), point(az, 52)]);
    }
    ctx.restore();
  }

  function verdictForClearance(m) {
    if (!Number.isFinite(m)) return '未知 · 缺少有效观测';
    if (m < 0.45) return '近距回波（低于 0.45 m）';
    if (m < 0.85) return '回波位于 0.45–0.85 m';
    return '回波位于 0.85 m 以外';
  }

  function ensurePopoverLayer() {
    let layer = document.getElementById('sensor-popover-layer');
    if (!layer) {
      layer = document.createElement('div');
      layer.id = 'sensor-popover-layer';
      document.body.appendChild(layer);
    }
    return layer;
  }

  function getLayerFlags() {
    const flags = { grid: true, clearance: false, scan: true, trail: true, plan: true, semantics: true, truth: false };
    document.querySelectorAll('#layer-list input[data-layer]').forEach(inp => {
      flags[inp.dataset.layer] = inp.checked;
    });
    return flags;
  }

  let activeCalibrationCorridor = null;
  let activePreviewRoute = null;
  const calFrameAnchorCache = { key: null, dx: 0, dy: 0, dyaw: 0, cos: 1, sin: 0 };

  function setCalibrationCorridor(corridor) {
    activeCalibrationCorridor = corridor && corridor.visible ? corridor : null;
    if (!activeCalibrationCorridor) calFrameAnchorCache.key = null;
    if (cam.mode === '3d' && lastSnapshot) draw3DScene();
  }

  function setPreviewRoute(route) {
    const pts = Array.isArray(route?.points)
      ? route.points
        .map(p => (Array.isArray(p) && p.length >= 2
          ? { x: Number(p[0]), y: Number(p[1]) }
          : (p && Number.isFinite(p.x) && Number.isFinite(p.y) ? { x: Number(p.x), y: Number(p.y) } : null)))
        .filter(p => p && Number.isFinite(p.x) && Number.isFinite(p.y))
      : [];
    activePreviewRoute = pts.length >= 2 ? {
      points: pts,
      frame: route?.frame || null,
      mapRef: route?.map_ref,
      label: route?.label || '试算路线（未派发）',
      destinationName: route?.destinationName || '',
      lengthM: Number.isFinite(route?.lengthM) ? Number(route.lengthM) : null,
    } : null;
    if (cam.mode === '3d' && lastSnapshot) draw3DScene();
  }

  function resolvePlannedPaths(snapshot, corridor, frame, robot, anchorCache = calFrameAnchorCache) {
    const fin = Number.isFinite;
    const out = { primary: null, alternatives: [], targetBoard: null, stops: [], sourceLabel: '' };
    const rPose = robot && fin(robot.x) && fin(robot.y)
      ? { x: Number(robot.x), y: Number(robot.y), yaw: fin(robot.yaw) ? Number(robot.yaw) : 0 }
      : { x: 0, y: 0, yaw: 0 };

    // 1. Fresh ROS 2 nav_msgs/Path (/edge/planned_path or /plan)
    const rosPlan = snapshot?.planned_path;
    if (rosPlan && rosPlan.fresh && Array.isArray(rosPlan.points) && rosPlan.points.length >= 2 &&
        (!frame || !rosPlan.frame || rosPlan.frame === frame)) {
      const pts = rosPlan.points
        .filter(p => p && fin(p.x) && fin(p.y))
        .map(p => ({ x: Number(p.x), y: Number(p.y), yaw: fin(p.yaw) ? Number(p.yaw) : null }));
      if (pts.length >= 2) {
        const last = pts[pts.length - 1];
        out.primary = {
          kind: 'ros_path',
          label: '规划路径',
          risk: 0.15,
          points: pts,
          goal: { x: last.x, y: last.y, yaw: last.yaw },
        };
        out.sourceLabel = rosPlan.source || '/plan';
      }
    }

    // 2. Autonomous calibration planned relocation paths & ROAM corridor
    const nav = corridor?.navigationContext;
    const options = Array.isArray(corridor?.viewOptions) ? corridor.viewOptions : [];
    if (corridor && (options.length > 0 || nav?.target?.position_m || corridor.activeTargetXY)) {
      let mapPt = (bx, by) => ({ x: bx, y: by });
      let mapYaw = byaw => byaw;
      if (nav?.robot && fin(nav.robot.x) && fin(nav.robot.y)) {
        const rx = Number(nav.robot.x), ry = Number(nav.robot.y), ryaw = fin(nav.robot.yaw) ? Number(nav.robot.yaw) : 0;
        const anchorKey = `${nav.stamp_ns || ''}|${rx.toFixed(3)}|${ry.toFixed(3)}|${ryaw.toFixed(3)}`;
        if (!anchorCache || anchorCache.key !== anchorKey) {
          const dyaw = rPose.yaw - ryaw;
          const c = Math.cos(dyaw), s = Math.sin(dyaw);
          const dx = rPose.x - (c * rx - s * ry);
          const dy = rPose.y - (s * rx + c * ry);
          if (anchorCache) Object.assign(anchorCache, { key: anchorKey, dx, dy, dyaw, cos: c, sin: s });
          mapPt = (bx, by) => ({ x: dx + c * bx - s * by, y: dy + s * bx + c * by });
          mapYaw = byaw => byaw + dyaw;
        } else {
          const { dx, dy, dyaw, cos: c, sin: s } = anchorCache;
          mapPt = (bx, by) => ({ x: dx + c * bx - s * by, y: dy + s * bx + c * by });
          mapYaw = byaw => byaw + dyaw;
        }
      }
      const robotOrigin = nav?.robot && fin(nav.robot.x) && fin(nav.robot.y)
        ? mapPt(Number(nav.robot.x), Number(nav.robot.y))
        : { x: rPose.x, y: rPose.y };
      const activeXY = Array.isArray(corridor.activeTargetXY) && corridor.activeTargetXY.length >= 2 &&
        corridor.activeTargetXY.every(fin) ? corridor.activeTargetXY : null;

      let primaryIdx = 0;
      if (activeXY && options.length) {
        let bestD = Infinity;
        options.forEach((opt, idx) => {
          const end = Array.isArray(opt?.base_xy_yaw) ? opt.base_xy_yaw : opt?.end_xyz_m;
          if (Array.isArray(end) && end.length >= 2 && fin(end[0]) && fin(end[1])) {
            const d = Math.hypot(end[0] - activeXY[0], end[1] - activeXY[1]);
            if (d < bestD) { bestD = d; primaryIdx = idx; }
          }
        });
      }

      options.slice(0, 6).forEach((opt, idx) => {
        const rawPts = [];
        if (Array.isArray(opt?.path) && opt.path.length) {
          for (const wp of opt.path) {
            if (Array.isArray(wp) && wp.length >= 2 && fin(wp[0]) && fin(wp[1])) {
              rawPts.push(mapPt(Number(wp[0]), Number(wp[1])));
            }
          }
        }
        const endArr = Array.isArray(opt?.base_xy_yaw) && opt.base_xy_yaw.length >= 2 ? opt.base_xy_yaw
          : (Array.isArray(opt?.end_xyz_m) && opt.end_xyz_m.length >= 2 ? opt.end_xyz_m : null);
        const endPt = endArr && fin(endArr[0]) && fin(endArr[1]) ? mapPt(Number(endArr[0]), Number(endArr[1])) : null;
        if (rawPts.length === 0 && endPt) rawPts.push(robotOrigin, endPt);
        else if (rawPts.length === 1 && endPt) rawPts.push(endPt);
        else if (rawPts.length >= 1) {
          const d0 = Math.hypot(rawPts[0].x - robotOrigin.x, rawPts[0].y - robotOrigin.y);
          if (d0 > 0.08) rawPts.unshift(robotOrigin);
        }
        if (rawPts.length < 2) return;
        const rawYaw = Array.isArray(opt?.base_xy_yaw) && fin(opt.base_xy_yaw[2]) ? mapYaw(Number(opt.base_xy_yaw[2]))
          : (fin(opt?.end_heading_deg) ? mapYaw((Number(opt.end_heading_deg) * Math.PI) / 180) : null);
        const last = rawPts[rawPts.length - 1];
        const entry = {
          kind: 'calibration',
          index: idx + 1,
          ref: opt.ref || ('#' + (idx + 1)),
          label: idx === primaryIdx ? (activeXY ? '执行中换位路径' : '首选规划路径 #' + (idx + 1)) : '候选 #' + (idx + 1),
          risk: fin(opt.corridor_risk) ? Number(opt.corridor_risk) : 0.2,
          clearanceM: fin(opt.clearance_margin_m) ? Number(opt.clearance_margin_m) : null,
          points: rawPts,
          goal: { x: (endPt || last).x, y: (endPt || last).y, yaw: rawYaw },
        };
        if (idx === primaryIdx && !out.primary) {
          out.primary = entry;
          out.sourceLabel = '自主标定走廊规划';
        } else {
          out.alternatives.push(entry);
        }
      });

      if (!out.primary && activeXY) {
        const tgt = mapPt(Number(activeXY[0]), Number(activeXY[1]));
        out.primary = {
          kind: 'calibration',
          label: '执行中换位路径',
          risk: 0.2,
          points: [{ x: rPose.x, y: rPose.y }, tgt],
          goal: { x: tgt.x, y: tgt.y, yaw: null },
        };
        out.sourceLabel = '自主标定换位';
      }

      if (nav?.target?.position_m && Array.isArray(nav.target.position_m) && nav.target.position_m.length >= 2 &&
          fin(nav.target.position_m[0]) && fin(nav.target.position_m[1])) {
        const tp = mapPt(Number(nav.target.position_m[0]), Number(nav.target.position_m[1]));
        const tz = fin(nav.target.position_m[2]) ? Number(nav.target.position_m[2]) : 0.55;
        let nx = -Math.cos(rPose.yaw), ny = -Math.sin(rPose.yaw);
        if (Array.isArray(nav.target.normal) && nav.target.normal.length >= 2 && fin(nav.target.normal[0]) && fin(nav.target.normal[1])) {
          const dyaw = anchorCache?.key ? anchorCache.dyaw : 0;
          const c = Math.cos(dyaw), s = Math.sin(dyaw);
          nx = c * Number(nav.target.normal[0]) - s * Number(nav.target.normal[1]);
          ny = s * Number(nav.target.normal[0]) + c * Number(nav.target.normal[1]);
        }
        out.targetBoard = { x: tp.x, y: tp.y, z: tz, nx, ny };
      }

      for (const stop of corridor.verifiedStops || []) {
        if (Array.isArray(stop?.xy) && stop.xy.length >= 2 && fin(stop.xy[0]) && fin(stop.xy[1])) {
          out.stops.push(mapPt(Number(stop.xy[0]), Number(stop.xy[1])));
        }
      }
    }

    // 3. Fallback to active navigation / survey mission waypoints if no ROS Path or calibration plan
    if (!out.primary && Array.isArray(snapshot?.missions)) {
      const activeMission = snapshot.missions.find(m =>
        ['RUNNING', 'ACCEPTED', 'EXECUTING', 'PLANNING', 'PENDING'].includes(String(m?.state || '').toUpperCase())
      );
      if (activeMission && Array.isArray(activeMission.steps)) {
        const pts = [{ x: rPose.x, y: rPose.y }];
        for (const step of activeMission.steps) {
          if (['SUCCEEDED', 'VERIFIED', 'DONE'].includes(String(step?.state || '').toUpperCase())) continue;
          const sx = step?.x ?? step?.goal_x ?? step?.target_x;
          const sy = step?.y ?? step?.goal_y ?? step?.target_y;
          if (fin(sx) && fin(sy)) pts.push({ x: Number(sx), y: Number(sy), yaw: fin(step?.yaw) ? Number(step.yaw) : null });
        }
        if (pts.length >= 2) {
          const last = pts[pts.length - 1];
          out.primary = {
            kind: 'mission',
            label: '导航规划路径',
            risk: 0.18,
            points: pts,
            goal: { x: last.x, y: last.y, yaw: last.yaw ?? null },
          };
          out.sourceLabel = '任务航点规划';
        }
      }
    }
    // 4. Read-only route preview overlay (SDD-092, amber-gold, lowest priority so live motion always wins)
    const published = snapshot?.publication?.map_ref || global.EdgeMonitorAtlas?.getPublishedMap?.()?.map_ref;
    const previewRef = activePreviewRoute?.mapRef;
    if (!out.primary && previewRef?.id && previewRef.revision && previewRef.id === published?.id &&
        previewRef.revision === published.revision && previewRef.frame === published.frame &&
        activePreviewRoute.frame === frame && previewRef.frame === frame) {
      const pts = activePreviewRoute.points.map(p => ({ x: p.x, y: p.y, yaw: null }));
      const last = pts[pts.length - 1];
      out.primary = {
        kind: 'route_preview',
        label: activePreviewRoute.label || '试算路线（未派发）',
        risk: 0.12,
        points: pts,
        goal: { x: last.x, y: last.y, yaw: null },
      };
      out.sourceLabel = '只读路线试算';
    }
    return out;
  }

  function buildCorridorRibbonWorld(points, halfWidthM = 0.24) {
    if (!Array.isArray(points) || points.length < 2) return null;
    const left = [], right = [];
    for (let i = 0; i < points.length; i++) {
      const prev = points[Math.max(0, i - 1)];
      const next = points[Math.min(points.length - 1, i + 1)];
      const dx = next.x - prev.x, dy = next.y - prev.y;
      const len = Math.hypot(dx, dy) || 1;
      const nx = -dy / len, ny = dx / len;
      left.push({ x: points[i].x + nx * halfWidthM, y: points[i].y + ny * halfWidthM });
      right.unshift({ x: points[i].x - nx * halfWidthM, y: points[i].y - ny * halfWidthM });
    }
    return [...left, ...right];
  }

  const CLOUD_SOURCES = ['前 Mid-360', '后 Mid-360', 'D435 深度估投', 'D435 配准点云', '注册激光云'];

  function registeredPoints(ck, lidar = false) {
    const cloud = lidar ? ck?.colored_lidar_cloud : ck?.rgbd_cloud;
    if (!cloud || cloud.source_id !== (lidar ? 'lidar_camera_rgb' : 'rgbd_registered') || !cloud.source_frame || !cloud.topic ||
        !ck.body_frame || cloud.frame !== ck.body_frame || typeof cloud.stamp_ns !== 'string' || !/^[1-9]\d*$/.test(cloud.stamp_ns) ||
        !['same_frame', 'tf_at_sample', 'calibrated_extrinsic'].includes(cloud.registration) ||
        (cloud.registration === 'same_frame' && cloud.source_frame !== cloud.frame) ||
        !Number.isInteger(cloud.count) || cloud.count < 1 || cloud.count > (lidar ? 3072 : 768) ||
        typeof cloud.xyz_mm_b64 !== 'string' || cloud.xyz_mm_b64.length !== cloud.count * 8) return [];
    let points;
    try { points = decodePoints3DBase64(cloud.xyz_mm_b64, 3, lidar ? 4 : 3); } catch { return []; }
    if (points.length !== cloud.count) return [];
    if (typeof cloud.rgb8_b64 === 'string' && cloud.rgb8_b64.length === cloud.count * 4) {
      let bytes;
      try { bytes = decodeBase64Bytes(cloud.rgb8_b64); } catch { return lidar ? [] : points; }
      if (bytes.length === cloud.count * 3) {
        for (let i = 0; i < points.length; i++) {
          const offset = 3 * i;
          points[i].rgb = [bytes[offset], bytes[offset + 1], bytes[offset + 2]];
        }
      }
    }
    if (lidar) {
      if (!points[0].rgb) return [];
      const ids = optionalCloudBytes(cloud.lidar_id_b64, cloud.count);
      const uv = optionalCloudBytes(cloud.pixel_uv_b64, cloud.count * 4);
      const pixels = uv && new DataView(uv.buffer, uv.byteOffset, uv.byteLength);
      points.forEach((p, i) => {
        if (ids && ids[i] <= 1) p.src = ids[i];
        if (pixels) p.pixel = [pixels.getUint16(4*i, true), pixels.getUint16(4*i+2, true)];
        p.lidarRgb = true;
        p.topic = cloud.topic;
        p.imageTopic = cloud.image_topic;
        p.stamp = cloud.stamp_ns;
      });
    }
    return points;
  }

  function optionalCloudBytes(encoded, size) {
    if (typeof encoded !== 'string' || encoded.length !== 4 * Math.ceil(size / 3)) return null;
    try {
      const bytes = decodeBase64Bytes(encoded);
      return bytes.length === size ? bytes : null;
    } catch { return null; }
  }

  function localPointColor(point, mode) {
    if (mode === 'rgb' && point.rgb) return 'rgb(' + point.rgb.join(',') + ')';
    if (mode === 'height') {
      const t = clamp((point.wz + 0.08) / 1.75, 0, 1);
      return ELEVATION_LUT[Math.round(t * (ELEVATION_LUT.length - 1))];
    }
    return colorBucketForPoint3D({src: point.srcCode}, 'source');
  }

  function ensure3DStage() {
    const stage = document.getElementById('map-stage');
    if (!stage || stage.dataset.cockpit3d === '1') return stage;
    stage.dataset.cockpit3d = '1';
    stage.dataset.viewMode = cam.mode;

    // 1. 3D Canvas
    const canvas3d = document.createElement('canvas');
    canvas3d.id = 'map3d-canvas';
    canvas3d.className = 'map3d-canvas';
    canvas3d.tabIndex = 0;
    canvas3d.setAttribute('role', 'img');
    canvas3d.setAttribute('aria-label', '三维实时局部融合地图与可交互机器人本体，支持旋转缩放及点击传感器、障碍物、地面弹出详情');
    stage.insertBefore(canvas3d, stage.firstChild);

    // 2. 3D Projected Sensor Hotspot Pin Layer
    const pinLayer = document.createElement('div');
    pinLayer.id = 'map3d-pin-layer';
    pinLayer.className = 'map3d-pin-layer';
    pinLayer.innerHTML = SENSORS.map(s => `
      <button type="button" class="map3d-sensor-pin" data-hotspot="${s.id}" style="--pin-color:${s.color}" aria-expanded="false" aria-label="打开 ${s.title} 实时感知浮窗">
        <i class="pin-dot"></i><span>${s.short}</span>
      </button>
    `).join('');
    stage.appendChild(pinLayer);

    // 3. Clickable Calibration & Multi-Sensor Fusion Badge
    let badge = document.getElementById('map-fusion-badge');
    if (!badge) {
      badge = document.createElement('button');
      badge.type = 'button';
      badge.id = 'map-fusion-badge';
      badge.className = 'map-fusion-badge';
      badge.title = '点击查看多传感器标称外参及 3D 局部融合拓扑';
      badge.innerHTML = '<i class="dot"></i><span id="map-fusion-text">等待标定状态</span>';
      document.getElementById('monitor-calibration').appendChild(badge);
    }
    badge.addEventListener('click', () => openInfoPopover('fusion_info'));
    const calBannerBtn = document.getElementById('monitor-cal-banner-action');
    if (calBannerBtn && !calBannerBtn.dataset.bound) {
      calBannerBtn.dataset.bound = '1';
      calBannerBtn.addEventListener('click', () => openInfoPopover('fusion_info'));
    }

    // 4. Camera Presets, 3D Rotate/Pan Mode & 3D/2D Mode Switcher
    const camBar = document.createElement('div');
    camBar.className = 'map3d-camera-bar';
    camBar.setAttribute('role', 'group');
    camBar.setAttribute('aria-label', '三维地图视角与平移模式切换');
    camBar.innerHTML = `
      <button type="button" data-cam-preset="chase" aria-pressed="true">3D 跟随</button>
      <button type="button" data-cam-preset="fpv" aria-pressed="false">第一视角</button>
      <button type="button" data-cam-preset="top3d" aria-pressed="false">3D 俯视</button>
      <button type="button" data-cam-preset="2d" aria-pressed="false">2D 栅格</button>
      <span class="map3d-cam-sep" aria-hidden="true"></span>
      <button type="button" data-map-drag="orbit" aria-pressed="true" title="左键拖拽三维旋转视角">↻ 旋转</button>
      <button type="button" data-map-drag="pan" aria-pressed="false" title="左键拖拽三维平移移动（或按住 Shift / 右键拖拽）">✥ 移动</button>
    `;
    document.getElementById('monitor-view-tools').appendChild(camBar);
    const envelope = document.getElementById('monitor-envelope');
    envelope.addEventListener('change', () => {
      document.getElementById('monitor-envelope-key').hidden = !envelope.checked || cam.mode !== '3d';
      draw3DScene();
    });
    if (global.EdgeMonitorAtlas?.onChange) {
      global.EdgeMonitorAtlas.onChange(() => {
        geometrySnapshot = null;
        if (cam.mode === '3d' && lastSnapshot) draw3DScene();
        else if (global.EdgeMap && lastSnapshot) global.EdgeMap.update(lastSnapshot);
      });
    }
    const gridKey = document.createElement('span');
    gridKey.className = 'map-grid-key';
    gridKey.textContent = '地面参考格 · 0.5 m';
    stage.appendChild(gridKey);

    // 5. Floating Hover Tooltip
    const hoverTip = document.createElement('div');
    hoverTip.id = 'map3d-hover-tip';
    hoverTip.className = 'map3d-hover-tip';
    hoverTip.hidden = true;
    stage.appendChild(hoverTip);

    // 6. Bottom Interactive Sensor & Perimeter Dock
    const dock = document.createElement('div');
    dock.className = 'map3d-dock';
    dock.innerHTML = `
      <div class="instrument-heading"><h3>传感器</h3><span id="monitor-stream-count"></span></div>
      <div class="map3d-dock-sensors" id="cockpit-chip-grid" aria-label="传感器实时浮窗快捷栏">
        ${SENSORS.map(s => `
          <button type="button" class="dock-chip" data-open-sensor="${s.id}" aria-expanded="false">
            <i class="chip-pip" id="chip-pip-${s.id}" aria-hidden="true"></i>
            <span class="chip-name">${s.short}</span><small class="chip-status">待数据</small>
          </button>
        `).join('')}
      </div>
      <button type="button" class="dock-chip accent" id="cockpit-open-key2">相机与前雷达对照</button>
      <div class="instrument-heading"><h3>方向回波</h3><small>米</small></div>
      <div class="map3d-dock-perim" aria-label="扫描四向回波距离">
        <button type="button" class="perim-mini" id="perim-front" data-sector-btn="front">前 <b>—</b></button>
        <button type="button" class="perim-mini" id="perim-left" data-sector-btn="left">左 <b>—</b></button>
        <button type="button" class="perim-mini" id="perim-right" data-sector-btn="right">右 <b>—</b></button>
        <button type="button" class="perim-mini" id="perim-rear" data-sector-btn="rear">后 <b>—</b></button>
      </div>
    `;
    document.getElementById('monitor-instruments').prepend(dock);

    // Bind Sensor Pins & Dock Chips
    pinLayer.querySelectorAll('[data-hotspot]').forEach(pin => {
      const id = pin.dataset.hotspot;
      pin.addEventListener('mouseenter', () => {
        sceneState.hoverSensor = id;
        draw3DScene();
      });
      pin.addEventListener('mouseleave', () => {
        sceneState.hoverSensor = null;
        draw3DScene();
      });
      pin.addEventListener('click', e => {
        e.stopPropagation();
        openSensorPopover(id);
      });
    });

    dock.querySelectorAll('[data-open-sensor]').forEach(btn => {
      btn.addEventListener('click', () => toggleSensorPopover(btn.dataset.openSensor));
    });

    dock.querySelectorAll('[data-sector-btn]').forEach(btn => {
      btn.addEventListener('click', () => {
        sceneState.selectedSector = btn.dataset.sectorBtn;
        openInfoPopover('sector_probe');
        draw3DScene();
      });
    });

    const quick2 = dock.querySelector('#cockpit-open-key2');
    if (quick2) {
      const narrow = window.matchMedia('(max-width: 860px)');
      const syncLayout = () => {
        quick2.hidden = narrow.matches;
        const entries = [...openPopovers.values()].sort((a, b) => Number(b.el.style.zIndex) - Number(a.el.style.zIndex));
        for (const [i, entry] of entries.entries()) {
          if (narrow.matches && i > 0) closeSensorPopover(entry.id, false);
          else clampPopoverPosition(entry.el, entry.el.offsetLeft, entry.el.offsetTop);
        }
      };
      syncLayout();
      window.addEventListener('resize', syncLayout);
      quick2.addEventListener('click', () => {
        if (narrow.matches || replayMode) return;
        const camera = openSensorPopover('d435');
        const lidar = openSensorPopover('front_mid360');
        const right = document.documentElement.clientWidth - lidar.offsetWidth - 12;
        clampPopoverPosition(lidar, right, 82);
        clampPopoverPosition(camera, right - camera.offsetWidth - 12, 82);
        openPopovers.get('front_mid360').opener = quick2;
        openPopovers.get('d435').opener = quick2;
      });
    }

    camBar.querySelectorAll('[data-cam-preset]').forEach(btn => {
      btn.addEventListener('click', () => setCameraPreset(btn.dataset.camPreset));
    });
    camBar.querySelectorAll('[data-map-drag]').forEach(btn => {
      btn.addEventListener('click', () => setMapDragMode(btn.dataset.mapDrag));
    });

    // Hook Zoom / Reset & Layer Checkboxes so 3D view updates immediately
    const zIn = document.getElementById('zoom-in');
    const zOut = document.getElementById('zoom-out');
    const zFit = document.getElementById('fit');
    if (zIn) zIn.addEventListener('click', () => { if (cam.mode === '3d') { zoomCamera3D(cam, 1 / 1.24); draw3DScene(); } });
    if (zOut) zOut.addEventListener('click', () => { if (cam.mode === '3d') { zoomCamera3D(cam, 1.24); draw3DScene(); } });
    if (zFit) zFit.addEventListener('click', () => { if (cam.mode === '3d') setCameraPreset(cam.preset === '2d' ? 'chase' : cam.preset); });
    document.querySelectorAll('#layer-list input[data-layer]').forEach(inp => {
      inp.addEventListener('change', () => { if (cam.mode === '3d') draw3DScene(); });
    });
    document.getElementById('monitor-cloud-mode').addEventListener('change', () => {
      cloudModeManual = true;
      draw3DScene();
    });
    document.getElementById('monitor-semantic-markers').addEventListener('change', draw3DScene);

    bind3DPointerInteractions(canvas3d, hoverTip);
    window.addEventListener('resize', () => { if (cam.mode === '3d') draw3DScene(); });
    sceneState.ready = true;
    return stage;
  }

  function setViewMode(mode) {
    cam.mode = mode === '2d' ? '2d' : '3d';
    const stage = document.getElementById('map-stage');
    if (stage) stage.dataset.viewMode = cam.mode;
    syncCameraButtons();
    if (cam.mode === '3d') draw3DScene();
    else if (typeof EdgeMap !== 'undefined' && lastSnapshot) EdgeMap.update(lastSnapshot);
  }

  function setMapDragMode(dragMode) {
    cam.dragMode = dragMode === 'pan' ? 'pan' : 'orbit';
    if (cam.mode !== '3d') setViewMode('3d');
    const stage = document.getElementById('map-stage');
    if (stage) stage.dataset.dragMode = cam.dragMode;
    syncCameraButtons();
  }

  function setCameraPreset(preset) {
    if (preset !== '2d') global.EdgeScanMap?.selectLocal();
    if (preset === '2d') {
      cam.preset = '2d';
      setViewMode('2d');
      return;
    }
    cam.mode = '3d';
    cam.preset = preset;
    cam.panX = 0;
    cam.panY = 0;
    cam.panZ = 0;
    if (preset === 'fpv') {
      cam.az = Math.PI;
      cam.el = 0.36;
      cam.dist = 1.75;
    } else if (preset === 'top3d') {
      cam.az = -Math.PI / 2;
      cam.el = 1.33;
      cam.dist = 5.2;
    } else {
      cam.preset = 'chase';
      Object.assign(cam, chaseView);
    }
    const stage = document.getElementById('map-stage');
    if (stage) {
      stage.dataset.viewMode = '3d';
      stage.dataset.dragMode = cam.dragMode;
    }
    syncCameraButtons();
    draw3DScene();
  }

  function syncCameraButtons() {
    const is3D = cam.mode === '3d';
    document.getElementById('monitor-cloud-tools').hidden = !is3D;
    document.getElementById('monitor-returns-label').textContent = is3D ? '原始点云与深度点' : '实测激光点';
    const envelope = document.getElementById('monitor-envelope');
    envelope.disabled = !is3D;
    document.getElementById('monitor-envelope-key').hidden = !is3D || !envelope.checked;
    document.getElementById('map-inspect').textContent = is3D
      ? '拖动旋转，点选回波或传感器查看详情'
      : '拖动平移，点选栅格查看坐标与占据状态';
    document.querySelectorAll('[data-cam-preset]').forEach(btn => {
      const active = cam.mode === '2d' ? btn.dataset.camPreset === '2d' : btn.dataset.camPreset === cam.preset;
      btn.setAttribute('aria-pressed', String(active));
    });
    document.querySelectorAll('[data-map-drag]').forEach(btn => {
      btn.hidden = cam.mode === '2d';
      btn.setAttribute('aria-pressed', String(cam.mode === '3d' && btn.dataset.mapDrag === cam.dragMode));
    });
    const sep = document.querySelector('.map3d-cam-sep');
    if (sep) sep.hidden = cam.mode === '2d';
  }

  function pointInPolygon(px, py, poly) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const xi = poly[i][0], yi = poly[i][1];
      const xj = poly[j][0], yj = poly[j][1];
      const intersect = ((yi > py) !== (yj > py)) && (px < ((xj - xi) * (py - yi)) / ((yj - yi) || 1e-9) + xi);
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function findHitAt(sx, sy) {
    // Targets are pushed back-to-front; iterate reverse (front-to-back) so closest 3D object wins!
    for (let i = sceneState.pickTargets.length - 1; i >= 0; i--) {
      const t = sceneState.pickTargets[i];
      if (t.poly && pointInPolygon(sx, sy, t.poly)) return t;
      if (t.circle) {
        const dx = sx - t.circle[0], dy = sy - t.circle[1];
        if (dx * dx + dy * dy <= t.circle[2] * t.circle[2]) return t;
      }
    }
    if (sceneState.lastRayFn) {
      const g = sceneState.lastRayFn(sx, sy);
      if (g && Math.hypot(g.wx - sceneState.lastRobot.x, g.wy - sceneState.lastRobot.y) <= 8.5) {
        return { kind: 'ground', wx: g.wx, wy: g.wy, wz: 0, frame: sceneState.frame };
      }
    }
    return null;
  }

  function pickSummaryText(hit) {
    if (!hit) return '';
    if (hit.kind === 'atlas_entity') return `语义拓扑 · ${hit.entity?.label || ''} · 点击选择并生成自然语言任务`;
    if (hit.kind === 'semantic') return hit.row.label + ' · ' + hit.row.source + ' · 点击查看依据';
    if (hit.kind === 'obstacle') {
      return `占据位置 (${fmt(hit.wx)}, ${fmt(hit.wy)}) · ${hit.heightMeasured ? '最高回波 ' + fmt(hit.wz) + 'm' : '高度未知'} · 距车 ${fmt(hit.dist)}m`;
    }
    if (hit.kind === 'cloud_pt') {
      const srcName = CLOUD_SOURCES[hit.srcCode] || '三维点';
      return `${srcName} (${fmt(hit.wx)}, ${fmt(hit.wy)}, Z=${fmt(hit.wz)}m) · 距车 ${fmt(hit.dist)}m${hit.rgb ? ' · RGB ' + hit.rgb.join('/') : ''} · 点击探查`;
    }
    if (hit.kind === 'sector') {
      return `${SECTOR_LABELS[hit.sector]} · ${Number.isFinite(hit.clearance) ? '扫描回波 P5 ' + fmt(hit.clearance) + ' m' : '未知'}`;
    }
    if (hit.kind === 'ground') {
      const d = Math.hypot(hit.wx - sceneState.lastRobot.x, hit.wy - sceneState.lastRobot.y);
      return `地面落点 (${fmt(hit.wx)}, ${fmt(hit.wy)}) m · 距车 ${fmt(d)}m · 点击评估通行并预填巡检点`;
    }
    return '';
  }

  function pickScreenPoint(sx, sy) {
    const hit = findHitAt(sx, sy);
    if (!hit) return null;
    handle3DPick(hit, { clientX: Math.min(window.innerWidth - 390, sx + 80), clientY: Math.max(88, sy + 40) });
    return hit;
  }

  function handle3DPick(hit, ev) {
    if (hit.kind === 'atlas_entity' && hit.entityKey && global.EdgeMonitorAtlas?.selectEntity) {
      global.EdgeMonitorAtlas.selectEntity(hit.entityKey);
      return;
    }
    if (hit.kind === 'semantic') {
      const details = document.getElementById('monitor-semantic-evidence');
      details.open = true;
      details.querySelectorAll('li')[hit.index]?.focus();
      return;
    }
    const popPos = {
      x: clamp((ev?.clientX ?? 420) + 18, 14, Math.max(16, window.innerWidth - 392)),
      y: clamp((ev?.clientY ?? 140) - 24, 74, Math.max(80, window.innerHeight - 360)),
    };
    if (hit.kind === 'obstacle' || hit.kind === 'cloud_pt') {
      sceneState.selectedObstacle = hit;
      openInfoPopover('spatial_probe', popPos);
      draw3DScene();
      return;
    }
    if (hit.kind === 'sector') {
      sceneState.selectedSector = hit.sector;
      openInfoPopover('sector_probe', popPos);
      draw3DScene();
      return;
    }
    if (hit.kind === 'ground') {
      sceneState.selectedGround = hit;
      openInfoPopover('ground_probe', popPos);
      draw3DScene();
    }
  }

  function bind3DPointerInteractions(canvas, hoverTip) {
    const pointers = new Map();
    canvas.addEventListener('contextmenu', e => e.preventDefault());

    const pairCenter = ([a, b]) => [(a.x + b.x) * 0.5, (a.y + b.y) * 0.5];
    const pairGap = ([a, b]) => Math.hypot(a.x - b.x, a.y - b.y);
    const currentBasisAndFocal = () => {
      const cw = canvas.clientWidth || 640, ch = canvas.clientHeight || 460;
      const robot = sceneState.lastRobot || { x: 0, y: 0, yaw: 0 };
      const basis = mapCameraBasis(robot);
      return { basis, focal: Math.min(cw, ch) * 1.12 };
    };

    canvas.addEventListener('pointerdown', e => {
      if (cam.mode !== '3d' || (e.button !== 0 && e.button !== 1 && e.button !== 2)) return;
      const rect = canvas.getBoundingClientRect();
      canvas.focus({ preventScroll: true });
      pointers.set(e.pointerId, {
        id: e.pointerId,
        button: e.button,
        x: e.clientX,
        y: e.clientY,
        startX: e.clientX,
        startY: e.clientY,
        localX: e.clientX - rect.left,
        localY: e.clientY - rect.top,
        moved: e.button !== 0,
      });
      if (pointers.size > 1) {
        for (const p of pointers.values()) p.moved = true;
      }
      if (canvas.setPointerCapture) {
        try { canvas.setPointerCapture(e.pointerId); } catch {}
      }
    });

    canvas.addEventListener('pointermove', e => {
      if (cam.mode !== '3d') return;
      const rect = canvas.getBoundingClientRect();
      const lx = e.clientX - rect.left;
      const ly = e.clientY - rect.top;

      if (pointers.has(e.pointerId)) {
        const p = pointers.get(e.pointerId);
        const pair = [...pointers.values()];
        const prevCenter = pair.length === 2 ? pairCenter(pair) : null;
        const prevGap = prevCenter ? pairGap(pair) : 0;
        const stepDx = e.clientX - p.x;
        const stepDy = e.clientY - p.y;
        p.x = e.clientX;
        p.y = e.clientY;

        if (prevCenter && pair.length === 2) {
          hoverTip.hidden = true;
          const nextCenter = pairCenter(pair);
          const nextGap = pairGap(pair);
          const { basis, focal } = currentBasisAndFocal();
          if (prevGap > 2 && nextGap > 2) zoomCamera3D(cam, prevGap / nextGap);
          panCamera3D(cam, nextCenter[0] - prevCenter[0], nextCenter[1] - prevCenter[1], basis, focal);
          draw3DScene();
          return;
        }

        if (!p.moved && Math.hypot(p.x - p.startX, p.y - p.startY) > 5) p.moved = true;
        if (p.moved) {
          hoverTip.hidden = true;
          const isPan = p.button === 2 || p.button === 1 || e.shiftKey || cam.dragMode === 'pan';
          if (isPan) {
            const { basis, focal } = currentBasisAndFocal();
            panCamera3D(cam, stepDx, stepDy, basis, focal);
          } else {
            orbitCamera3D(cam, stepDx, stepDy);
          }
          draw3DScene();
        }
        return;
      }

      const hit = findHitAt(lx, ly);
      sceneState.hoverPick = hit;
      canvas.dataset.hoverHit = hit && hit.kind !== 'ground' ? '1' : '0';
      const summary = pickSummaryText(hit);
      const inspectBar = document.getElementById('map-inspect');
      if (summary) {
        if (inspectBar) inspectBar.textContent = summary;
        if (hit.kind !== 'ground') {
          hoverTip.textContent = summary;
          hoverTip.style.left = clamp(lx + 14, 8, Math.max(12, rect.width - 330)) + 'px';
          hoverTip.style.top = clamp(ly - 34, 48, Math.max(52, rect.height - 68)) + 'px';
          hoverTip.hidden = false;
        } else {
          hoverTip.hidden = true;
        }
      } else {
        hoverTip.hidden = true;
      }
      draw3DScene();
    });

    const finishGesture = e => {
      const p = pointers.get(e.pointerId);
      if (!p) return;
      pointers.delete(e.pointerId);
      if (canvas.releasePointerCapture) {
        try { canvas.releasePointerCapture(e.pointerId); } catch {}
      }
      if (e.type === 'pointerup' && !p.moved && p.button === 0 && cam.dragMode !== 'pan') {
        const hit = findHitAt(p.localX, p.localY);
        if (hit) handle3DPick(hit, e);
      }
    };

    canvas.addEventListener('pointerup', finishGesture);
    canvas.addEventListener('pointercancel', finishGesture);
    canvas.addEventListener('lostpointercapture', finishGesture);
    canvas.addEventListener('pointerleave', () => {
      hoverTip.hidden = true;
      sceneState.hoverPick = null;
    });

    canvas.addEventListener('wheel', e => {
      if (cam.mode !== '3d') return;
      e.preventDefault();
      const factor = Math.exp(clamp(e.deltaY, -180, 180) * 0.0016);
      zoomCamera3D(cam, factor);
      draw3DScene();
    }, { passive: false });

    canvas.addEventListener('keydown', e => {
      if (cam.mode !== '3d') return;
      const { basis, focal } = currentBasisAndFocal();
      const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
      if (arrows[e.key]) {
        const [kx, ky] = arrows[e.key];
        if (e.shiftKey || cam.dragMode === 'pan') panCamera3D(cam, kx * 22, -ky * 22, basis, focal);
        else orbitCamera3D(cam, kx * 16, ky * 14);
      } else if (/^[wasdqe]$/i.test(e.key)) {
        const k = e.key.toLowerCase();
        if (k === 'w') panCamera3D(cam, 0, 22, basis, focal);
        else if (k === 's') panCamera3D(cam, 0, -22, basis, focal);
        else if (k === 'a') panCamera3D(cam, 22, 0, basis, focal);
        else if (k === 'd') panCamera3D(cam, -22, 0, basis, focal);
        else if (k === 'q') cam.panZ = clamp((cam.panZ || 0) - 0.16, -4, 6);
        else if (k === 'e') cam.panZ = clamp((cam.panZ || 0) + 0.16, -4, 6);
      } else if (e.key === '+' || e.key === '=') {
        zoomCamera3D(cam, 1 / 1.18);
      } else if (e.key === '-') {
        zoomCamera3D(cam, 1.18);
      } else if (e.key === 'Home' || e.key === '0') {
        setCameraPreset(cam.preset === '2d' ? 'chase' : cam.preset);
      } else {
        return;
      }
      e.preventDefault();
      draw3DScene();
    });
  }

  function buildVoxelList(snapshot, robot, frame) {
    const src = snapshot?.sources || {};
    const grid = frame && src.map?.data?.frame === frame ? src.map.data : null;
    const scan = src.scan?.fresh ? src.scan.data : null;
    const ck = snapshot?.cockpit || {};
    const cloud3d = Array.isArray(ck.cloud_3d) ? ck.cloud_3d : [];
    const cy = Math.cos(robot.yaw || 0), sy = Math.sin(robot.yaw || 0);

    // Map world 0.25m buckets -> max measured 3D height & source flags
    const heightBuckets = new Map();
    const worldCloud = [];
    const decodedShared = ck.cloud_3d_b64 ? decodePoints3DBase64(ck.cloud_3d_b64, 4, 0) : [];
    const cloudInput = decodedShared.length
      ? decodedShared
      : cloud3d.filter(p => Array.isArray(p) && p.length >= 3).map(p => ({ x: p[0], y: p[1], z: p[2], src: p[3] ?? 0 }));
    const registered = registeredPoints(ck);
    const laser = registeredPoints(ck, true);
    const key = p => [p.src, Math.round(p.x * 1000), Math.round(p.y * 1000), Math.round(p.z * 1000)].join(',');
    const coloredLocations = new Set(laser.map(key));
    const points = cloudInput.filter(p => !(p.src === 2 && registered.length) &&
      !(laser.length && p.src < 2 && coloredLocations.has(key(p)))).concat(registered, laser);
    const counts = [0, 0, 0, 0];
    let rgbCount = 0;
    for (const pt of points) {
      const bx = pt.x, by = pt.y, bz = pt.z, srcCode = pt.src ?? 0;
      if (![bx, by, bz].every(Number.isFinite) || !Number.isInteger(srcCode) || !CLOUD_SOURCES[srcCode]) continue;
      const wx = robot.x + cy * bx - sy * by;
      const wy = robot.y + sy * bx + cy * by;
      const wz = bz;
      const dist = Math.hypot(bx, by);
      worldCloud.push({ wx, wy, wz, srcCode, dist, rgb: pt.rgb, lidarRgb: pt.lidarRgb, pixel: pt.pixel,
        topic: pt.topic, imageTopic: pt.imageTopic, stamp: pt.stamp });
      counts[srcCode] = (counts[srcCode] || 0) + 1;
      if (pt.rgb) rgbCount++;
      if (wz >= 0.08) {
        const key = `${Math.round(wx / 0.22)},${Math.round(wy / 0.22)}`;
        const cur = heightBuckets.get(key) || { maxZ: 0, sources: new Set() };
        if (wz > cur.maxZ) cur.maxZ = wz;
        cur.sources.add(srcCode);
        heightBuckets.set(key, cur);
      }
    }

    const voxels = [];
    const freeTiles = [];

    if (grid && grid.width > 0 && grid.height > 0 && !grid.cells && Array.isArray(grid.cells_rle)) {
      const total = grid.width * grid.height;
      if (total > 0 && total <= 2097152) {
        const out = new Int8Array(total);
        out.fill(-1);
        let idx = 0;
        for (let k = 0; k + 1 < grid.cells_rle.length && idx < total; k += 2) {
          const end = Math.min(total, idx + (grid.cells_rle[k + 1] | 0));
          out.fill(grid.cells_rle[k] | 0, idx, end);
          idx = end;
        }
        grid.cells = out;
      }
    }
    if (grid && grid.width > 0 && grid.height > 0 && grid.resolution > 0 && grid.cells && grid.cells.length === grid.width * grid.height) {
      const atlasMode = global.EdgeMonitorAtlas?.getState?.().mode || 'occupancy';
      const denseFloor = atlasMode !== 'occupancy';
      const clearanceField = denseFloor && global.EdgeMap?.computeClearanceMeters
        ? global.EdgeMap.computeClearanceMeters(grid)
        : null;
      const gCos = Math.cos(grid.origin_yaw || 0), gSin = Math.sin(grid.origin_yaw || 0);
      const stride = Math.max(1, Math.ceil(Math.max(grid.width, grid.height) / (denseFloor ? 64 : 56)));
      const cellSize = grid.resolution * stride;
      for (let v = 0; v < grid.height; v += stride) {
        for (let u = 0; u < grid.width; u += stride) {
          let maxOcc = -1;
          for (let dv = 0; dv < stride && v + dv < grid.height; dv++) {
            for (let du = 0; du < stride && u + du < grid.width; du++) {
              const val = grid.cells[(v + dv) * grid.width + (u + du)];
              if (val > maxOcc) maxOcc = val;
            }
          }
          if (maxOcc < 0) continue;
          const lx = (u + stride * 0.5) * grid.resolution;
          const ly = (v + stride * 0.5) * grid.resolution;
          const wx = grid.origin_x + gCos * lx - gSin * ly;
          const wy = grid.origin_y + gSin * lx + gCos * ly;
          const dist = Math.hypot(wx - robot.x, wy - robot.y);
          const gridCullR = Math.max(5.8, Math.min(22.0, (cam.dist || 4.05) * 2.1));
          if (dist > gridCullR) continue;
          const cu = Math.min(grid.width - 1, u + Math.floor(stride * 0.5));
          const cv = Math.min(grid.height - 1, v + Math.floor(stride * 0.5));
          const cellIdx = cv * grid.width + cu;

          if (maxOcc >= 50) {
            const hb = heightBuckets.get(`${Math.round(wx / 0.22)},${Math.round(wy / 0.22)}`);
            const zTop = hb ? hb.maxZ : 0.025;
            voxels.push({
              wx,
              wy,
              size: Math.min(0.24, Math.max(0.10, cellSize * 0.92)),
              zTop,
              occ: maxOcc,
              dist,
              sources: hb ? [...hb.sources] : [], heightMeasured: Boolean(hb),
            });
          } else if (denseFloor) {
            if (freeTiles.length < 1100) {
              freeTiles.push({
                wx,
                wy,
                size: cellSize * 1.06,
                dist,
                cellIdx,
                clearanceM: clearanceField ? clearanceField[cellIdx] : dist,
              });
            }
          } else if (voxels.length + freeTiles.length < 480 && ((u + v) % (stride * 2) === 0)) {
            freeTiles.push({ wx, wy, size: cellSize * 1.85, dist, cellIdx });
          }
        }
      }
    }

    // Only registered echoes can be drawn in the map frame. A planar observation has no height.
    const scanPose = scan && frame && global.EdgeMap?.registeredScanPose?.(snapshot, frame);
    if (!voxels.length && scanPose && Array.isArray(scan.ranges)) {
      const seen = new Set();
      scan.ranges.forEach((r, idx) => {
        if (!Number.isFinite(r) || r < (scan.range_min || 0.1) || r >= Math.min(scan.range_max || 12, 5.5)) return;
        const ang = scanPose.yaw + scan.angle_min + scan.angle_increment * idx;
        const wx = scanPose.x + r * Math.cos(ang);
        const wy = scanPose.y + r * Math.sin(ang);
        const key = `${Math.round(wx / 0.18)},${Math.round(wy / 0.18)}`;
        if (seen.has(key)) return;
        seen.add(key);
        const hb = heightBuckets.get(`${Math.round(wx / 0.22)},${Math.round(wy / 0.22)}`);
        const dist = Math.hypot(wx - robot.x, wy - robot.y);
        voxels.push({
          wx,
          wy,
          size: 0.16,
          zTop: hb ? hb.maxZ : 0.025,
          occ: null,
          dist,
          sources: hb ? [...hb.sources] : [], heightMeasured: Boolean(hb),
        });
      });
    }

    return { voxels, freeTiles, worldCloud, counts, rgbCount, lidarRgbCount: laser.length };
  }

  let geometrySnapshot, geometryFrame, geometry;

  function draw3DScene() {
    const canvas = document.getElementById('map3d-canvas');
    if (!canvas || cam.mode !== '3d') return;
    const cw = canvas.clientWidth, ch = canvas.clientHeight;
    if (!cw || !ch) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
      canvas.width = Math.round(cw * dpr);
      canvas.height = Math.round(ch * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Rich Spatial Background Gradient
    const bg = ctx.createLinearGradient(0, 0, 0, ch);
    bg.addColorStop(0, '#07161a');
    bg.addColorStop(0.45, '#0d252b');
    bg.addColorStop(1, '#102d33');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, cw, ch);

    const src = lastSnapshot?.sources || {};
    const bodyFrame = lastSnapshot?.cockpit?.body_frame || 'base_link';
    const pose = [src.pose, src.odom].find(row => row?.fresh && row.data?.frame &&
      (!row.data.child_frame || row.data.child_frame === bodyFrame) &&
      [row.data.x, row.data.y, row.data.yaw].every(Number.isFinite))?.data || {};
    const frame = pose.frame || bodyFrame;
    sceneState.frame = frame;
    document.getElementById('map-frame').textContent = frame + ' · m';
    const robot = {
      x: Number.isFinite(pose.x) ? pose.x : 0,
      y: Number.isFinite(pose.y) ? pose.y : 0,
      yaw: Number.isFinite(pose.yaw) ? pose.yaw : 0,
    };
    sceneState.lastRobot = robot;

    const basis = mapCameraBasis(robot);
    const { eye, fwd, right, up } = basis;
    const focal = Math.min(cw, ch) * 1.12;
    const cxScreen = cw * 0.5, cyScreen = ch * 0.53;

    function project(wx, wy, wz) {
      return projectPoint3D(wx, wy, wz, basis, cxScreen, cyScreen, focal, 0.12);
    }

    function raycastGround(sx, sy) {
      const u = (sx - cxScreen) / focal;
      const v = (cyScreen - sy) / focal;
      const rdx = fwd[0] + u * right[0] + v * up[0];
      const rdy = fwd[1] + u * right[1] + v * up[1];
      const rdz = fwd[2] + u * right[2] + v * up[2];
      if (rdz >= -1e-4) return null;
      const t = -eye[2] / rdz;
      if (t <= 0 || t > 35) return null;
      return { wx: eye[0] + t * rdx, wy: eye[1] + t * rdy };
    }

    sceneState.lastProjFn = project;
    sceneState.lastRayFn = raycastGround;
    sceneState.pickTargets = [];

    const flags = getLayerFlags();
    const ck = lastSnapshot?.cockpit || {};
    const perim = ck.perimeter_m || {};

    // 1. Draw Perspective Ground Metric Grid
    const gridRadius = 4;
    const gx0 = Math.floor(robot.x) - gridRadius, gx1 = Math.floor(robot.x) + gridRadius;
    const gy0 = Math.floor(robot.y) - gridRadius, gy1 = Math.floor(robot.y) + gridRadius;
    ctx.lineWidth = 1;
    for (let x = gx0; x <= gx1; x += 0.5) {
      const major = Math.abs(x - Math.round(x)) < 1e-3;
      ctx.strokeStyle = x === 0 ? 'rgba(255, 148, 112, 0.36)' : major ? 'rgba(102, 223, 209, 0.16)' : 'rgba(102, 223, 209, 0.06)';
      ctx.beginPath();
      let started = false;
      for (let y = gy0; y <= gy1; y += 0.5) {
        const p = project(x, y, 0);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.sx, p.sy); started = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
    }
    for (let y = gy0; y <= gy1; y += 0.5) {
      const major = Math.abs(y - Math.round(y)) < 1e-3;
      ctx.strokeStyle = y === 0 ? 'rgba(124, 240, 154, 0.34)' : major ? 'rgba(102, 223, 209, 0.16)' : 'rgba(102, 223, 209, 0.06)';
      ctx.beginPath();
      let started = false;
      for (let x = gx0; x <= gx1; x += 0.5) {
        const p = project(x, y, 0);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.sx, p.sy); started = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
    }

    // 2. Concentric Safety Rings on Ground Around Robot (0.45m Stop, 0.85m Caution, 1.80m Range)
    for (const [rad, stroke, dash] of [
      [0.45, 'rgba(255, 107, 87, 0.45)', [5, 5]],
      [0.85, 'rgba(246, 190, 86, 0.34)', [6, 6]],
      [1.85, 'rgba(88, 230, 217, 0.18)', []],
    ]) {
      ctx.save();
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1.3;
      ctx.setLineDash(dash);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i <= 48; i++) {
        const a = (i / 48) * Math.PI * 2;
        const p = project(robot.x + rad * Math.cos(a), robot.y + rad * Math.sin(a), 0.008);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.sx, p.sy); started = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
      ctx.restore();
    }

    // Build 3D Voxels, Free Tiles & 3D Point Cloud
    if (geometrySnapshot !== lastSnapshot || geometryFrame !== frame || !geometry) {
      geometry = buildVoxelList(lastSnapshot, robot, frame);
      geometrySnapshot = lastSnapshot;
      geometryFrame = frame;
    }
    const { voxels, freeTiles, worldCloud, counts, rgbCount, lidarRgbCount } = geometry;
    sceneState.voxelCount = voxels.length;
    sceneState.cloudCount = worldCloud.length;
    sceneState.rgbCount = rgbCount;
    sceneState.lidarRgbCount = lidarRgbCount;
    const colorMode = document.getElementById('monitor-cloud-mode').value;
    const colorSummary = document.getElementById('monitor-cloud-summary');
    const emptyText = flags.grid && (voxels.length || freeTiles.length) ? '当前显示平面地图 · 等待三维点云' : '等待三维点云';
    const status = !flags.scan ? '点云图层已隐藏' : !worldCloud.length ? emptyText : '';
    const key = [status, colorMode, ...counts, rgbCount, lidarRgbCount].join('|');
    if (colorSummary.dataset.key !== key) {
      colorSummary.dataset.key = key;
      colorSummary.textContent = status;
      colorSummary.title = lidarRgbCount
        ? '同一批激光点切换几何与真彩。灰色回波缺少对应相机像素。'
        : '当前帧各来源的采样点数。无相机颜色的点使用来源色。';
      if (!status) {
        counts.forEach((count, i) => {
          if (!count) return;
          const label = document.createElement('span');
          label.className = 'cloud-source-key';
          if (colorMode === 'source' || (colorMode === 'rgb' && !lidarRgbCount && !(i === 3 && rgbCount))) {
            const dot = document.createElement('i');
            dot.setAttribute('aria-hidden', 'true');
            dot.style.backgroundColor = localPointColor({srcCode: i}, 'source');
            label.append(dot);
          }
          label.append(CLOUD_SOURCES[i] + ' ' + count);
          colorSummary.append(label);
        });
        if (colorMode === 'rgb') {
          if (lidarRgbCount) colorSummary.append('激光真彩 ' + lidarRgbCount + ' 点');
          if (rgbCount > lidarRgbCount) colorSummary.append('RGB-D 真彩 ' + (rgbCount - lidarRgbCount) + ' 点');
          if (!rgbCount) {
            const calMeta = lastSnapshot?.cockpit?.calibration;
            colorSummary.append(calMeta?.state === 'uncalibrated_nominal' ? '未标定 · 暂未融合 RGB' : '暂无真彩');
          }
        }
      }
    }

    // 3. Draw Free-Space / Clearance / ROAM Six-Layer Floor Tiles
    const atlasMode = global.EdgeMonitorAtlas?.getState?.().mode || 'occupancy';
    const mapGrid = frame && lastSnapshot?.sources?.map?.data?.frame === frame ? lastSnapshot.sources.map.data : null;
    if (flags.grid || flags.clearance || atlasMode !== 'occupancy') {
      for (const tile of freeTiles) {
        const hs = tile.size * 0.48;
        const corners = [
          project(tile.wx - hs, tile.wy - hs, 0.004),
          project(tile.wx + hs, tile.wy - hs, 0.004),
          project(tile.wx + hs, tile.wy + hs, 0.004),
          project(tile.wx - hs, tile.wy + hs, 0.004),
        ];
        if (corners.some(c => !c)) continue;
        ctx.fillStyle = global.EdgeMonitorAtlas?.tileFillStyle3D
          ? global.EdgeMonitorAtlas.tileFillStyle3D(tile, mapGrid, lastSnapshot, flags)
          : (flags.clearance
            ? (tile.dist < 0.65 ? 'rgba(246, 152, 86, 0.18)' : 'rgba(72, 224, 178, 0.13)')
            : 'rgba(68, 196, 182, 0.08)');
        ctx.beginPath();
        ctx.moveTo(corners[0].sx, corners[0].sy);
        ctx.lineTo(corners[1].sx, corners[1].sy);
        ctx.lineTo(corners[2].sx, corners[2].sy);
        ctx.lineTo(corners[3].sx, corners[3].sy);
        ctx.closePath();
        ctx.fill();
      }
    }

    // 4. Draw 3D Trajectory Ribbon
    if (flags.trail && pose.frame && Array.isArray(lastSnapshot?.trail) && lastSnapshot.trail.length > 1) {
      ctx.save();
      ctx.strokeStyle = '#d6fb80';
      ctx.lineWidth = 2.6;
      ctx.beginPath();
      let started = false;
      for (const row of lastSnapshot.trail) {
        if (row.frame && row.frame !== frame) { started = false; continue; }
        const p = project(row.x, row.y, 0.02);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.sx, p.sy); started = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
      ctx.restore();
    }

    // 4b. Draw Unified Robot Planned Path & Swept Corridor (SDD-071 AC-17)
    const planned = flags.plan ? resolvePlannedPaths(lastSnapshot, activeCalibrationCorridor, frame, robot) : null;
    if (planned && (planned.primary || planned.alternatives.length || planned.targetBoard)) {
      ctx.save();
      // Alternative candidate paths (subtle dashed preview)
      for (const alt of planned.alternatives) {
        const riskColor = alt.risk < 0.28 ? 'rgba(46, 196, 149, 0.50)'
          : alt.risk < 0.55 ? 'rgba(237, 180, 88, 0.52)' : 'rgba(232, 111, 88, 0.52)';
        ctx.strokeStyle = riskColor;
        ctx.lineWidth = 1.4;
        ctx.setLineDash([4, 5]);
        ctx.beginPath();
        let st = false;
        for (const pt of alt.points) {
          const p = project(pt.x, pt.y, 0.032);
          if (!p) { st = false; continue; }
          if (!st) { ctx.moveTo(p.sx, p.sy); st = true; } else ctx.lineTo(p.sx, p.sy);
        }
        ctx.stroke();
        ctx.setLineDash([]);
        if (alt.goal) {
          const gp = project(alt.goal.x, alt.goal.y, 0.036);
          if (gp) {
            ctx.fillStyle = riskColor;
            ctx.beginPath();
            ctx.arc(gp.sx, gp.sy, 4.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.font = '600 10px Consolas, monospace';
            ctx.fillStyle = '#d7f4f8';
            ctx.fillText('#' + alt.index, gp.sx + 6, gp.sy + 3);
          }
        }
      }

      // Primary planned swept corridor + dashed path + directional chevrons + goal beacon
      if (planned.primary && planned.primary.points.length >= 2) {
        const prim = planned.primary;
        const isPreview = prim.kind === 'route_preview';
        const ribbon = buildCorridorRibbonWorld(prim.points, isPreview ? 0.28 : 0.24);
        if (ribbon) {
          const rProj = ribbon.map(pt => project(pt.x, pt.y, 0.018)).filter(Boolean);
          if (rProj.length >= 4) {
            const fillColor = isPreview ? 'rgba(246, 190, 86, 0.16)'
              : prim.risk < 0.28 ? 'rgba(56, 232, 255, 0.13)'
              : prim.risk < 0.55 ? 'rgba(237, 180, 88, 0.16)' : 'rgba(232, 111, 88, 0.18)';
            ctx.fillStyle = fillColor;
            ctx.beginPath();
            rProj.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
            ctx.closePath();
            ctx.fill();
          }
        }
        // Glowing outer stroke + crisp dashed planned path (amber-gold for read-only preview, cyan for active motion)
        ctx.strokeStyle = isPreview ? 'rgba(246, 190, 86, 0.30)' : 'rgba(56, 232, 255, 0.28)';
        ctx.lineWidth = isPreview ? 7.2 : 6.5;
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.beginPath();
        let st = false;
        for (const pt of prim.points) {
          const p = project(pt.x, pt.y, 0.042);
          if (!p) { st = false; continue; }
          if (!st) { ctx.moveTo(p.sx, p.sy); st = true; } else ctx.lineTo(p.sx, p.sy);
        }
        ctx.stroke();

        ctx.strokeStyle = isPreview ? '#f6be56' : '#38e8ff';
        ctx.lineWidth = isPreview ? 3.0 : 2.8;
        ctx.setLineDash(isPreview ? [10, 6] : [9, 6]);
        ctx.beginPath();
        st = false;
        for (const pt of prim.points) {
          const p = project(pt.x, pt.y, 0.045);
          if (!p) { st = false; continue; }
          if (!st) { ctx.moveTo(p.sx, p.sy); st = true; } else ctx.lineTo(p.sx, p.sy);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        // Directional chevron arrows along planned segments
        let totalLen = 0;
        for (let i = 1; i < prim.points.length; i++) {
          totalLen += Math.hypot(prim.points[i].x - prim.points[i - 1].x, prim.points[i].y - prim.points[i - 1].y);
        }
        const chevronStep = Math.max(0.30, totalLen / 18);
        let accumDist = 0;
        for (let i = 1; i < prim.points.length; i++) {
          const a = prim.points[i - 1], b = prim.points[i];
          const segLen = Math.hypot(b.x - a.x, b.y - a.y);
          accumDist += segLen;
          if (accumDist >= chevronStep || i === prim.points.length - 1) {
            accumDist = 0;
            const mx = (a.x + b.x) * 0.5, my = (a.y + b.y) * 0.5;
            const pa = project(a.x, a.y, 0.048), pb = project(b.x, b.y, 0.048), pm = project(mx, my, 0.048);
            if (pa && pb && pm && Math.hypot(pb.sx - pa.sx, pb.sy - pa.sy) > 10) {
              const ang = Math.atan2(pb.sy - pa.sy, pb.sx - pa.sx);
              ctx.save();
              ctx.translate(pm.sx, pm.sy);
              ctx.rotate(ang);
              ctx.fillStyle = isPreview ? '#ffe08c' : '#9cf5ff';
              ctx.beginPath();
              ctx.moveTo(6, 0);
              ctx.lineTo(-4, -4.2);
              ctx.lineTo(-2, 0);
              ctx.lineTo(-4, 4.2);
              ctx.closePath();
              ctx.fill();
              ctx.restore();
            }
          }
        }

        // Goal target ring + heading arrow + tag
        if (prim.goal) {
          const gp = project(prim.goal.x, prim.goal.y, 0.05);
          if (gp) {
            ctx.strokeStyle = isPreview ? '#f6be56' : '#38e8ff';
            ctx.fillStyle = isPreview ? 'rgba(246, 190, 86, 0.24)' : 'rgba(56, 232, 255, 0.22)';
            ctx.lineWidth = 2.2;
            ctx.beginPath();
            ctx.arc(gp.sx, gp.sy, isPreview ? 9.5 : 8.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            if (Number.isFinite(prim.goal.yaw)) {
              const hp = project(prim.goal.x + 0.34 * Math.cos(prim.goal.yaw), prim.goal.y + 0.34 * Math.sin(prim.goal.yaw), 0.05);
              if (hp) {
                ctx.strokeStyle = isPreview ? '#ffe8a8' : '#aef7ff';
                ctx.lineWidth = 2.2;
                ctx.beginPath();
                ctx.moveTo(gp.sx, gp.sy);
                ctx.lineTo(hp.sx, hp.sy);
                ctx.stroke();
              }
            }
            ctx.font = '600 11px "Segoe UI", "Microsoft YaHei", sans-serif';
            const tag = prim.label || '规划路径';
            const tw = ctx.measureText(tag).width + 12;
            ctx.fillStyle = isPreview ? 'rgba(42, 28, 7, 0.90)' : 'rgba(8, 34, 42, 0.88)';
            ctx.strokeStyle = isPreview ? 'rgba(246, 190, 86, 0.82)' : 'rgba(56, 232, 255, 0.72)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.roundRect(gp.sx + 10, gp.sy - 18, tw, 20, 5);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = isPreview ? '#ffe8a8' : '#a8f6ff';
            ctx.fillText(tag, gp.sx + 16, gp.sy - 4);
          }
        }
      }

      // Verified calibration stops
      for (const stp of planned.stops || []) {
        const sp = project(stp.x, stp.y, 0.035);
        if (sp) {
          ctx.fillStyle = '#8ff0b0';
          ctx.strokeStyle = '#0e2d24';
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.arc(sp.sx, sp.sy, 4.2, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
      }

      // Target calibration board 3D wireframe (1.4m x 1.0m) ONLY while a calibration capture is actively running
      const calActive = Boolean(activeCalibrationCorridor?.active) &&
        !['completed', 'verified', 'published', 'succeeded', 'idle'].includes(
          String(activeCalibrationCorridor?.status || activeCalibrationCorridor?.state || '').toLowerCase()
        );
      if (planned.targetBoard && calActive) {
        const tb = planned.targetBoard;
        const nl = Math.hypot(tb.nx, tb.ny) || 1;
        const tx = -tb.ny / nl, ty = tb.nx / nl; // tangent along board width
        const hw = 0.70, z0 = 0.02, z1 = 1.02;
        const corners = [
          project(tb.x - tx * hw, tb.y - ty * hw, z0),
          project(tb.x + tx * hw, tb.y + ty * hw, z0),
          project(tb.x + tx * hw, tb.y + ty * hw, z1),
          project(tb.x - tx * hw, tb.y - ty * hw, z1),
        ];
        if (corners.every(Boolean)) {
          ctx.fillStyle = 'rgba(255, 203, 107, 0.14)';
          ctx.strokeStyle = '#ffcb6b';
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(corners[0].sx, corners[0].sy);
          ctx.lineTo(corners[1].sx, corners[1].sy);
          ctx.lineTo(corners[2].sx, corners[2].sy);
          ctx.lineTo(corners[3].sx, corners[3].sy);
          ctx.closePath();
          ctx.fill();
          ctx.stroke();
        }
      }
      ctx.restore();
    }

    // 4c. Draw Six-Layer ROAM & Semantic-Topological 3D Overlays (Zones, Landmarks, Safety Rings, Topology)
    if (global.EdgeMonitorAtlas?.syncSnapshot) {
      global.EdgeMonitorAtlas.syncSnapshot(lastSnapshot, robot, frame);
    }
    if (global.EdgeMonitorAtlas?.draw3DOverlay) {
      global.EdgeMonitorAtlas.draw3DOverlay(ctx, project, lastSnapshot, robot, frame, {
        showSemanticZones: flags.semantics,
        pickTargets: sceneState.pickTargets,
      });
    }

    // 5. Draw 4 Clickable 3D Perimeter Safety Arcs Around Robot (+ Directional Distance Micro-Labels)
    const arcSpecs = [
      ['front', '前', -Math.PI * 0.22, Math.PI * 0.22],
      ['left', '左', Math.PI * 0.28, Math.PI * 0.72],
      ['right', '右', -Math.PI * 0.72, -Math.PI * 0.28],
      ['rear', '后', Math.PI * 0.78, Math.PI * 1.22],
    ];
    for (const [secKey, shortDir, a0, a1] of arcSpecs) {
      const clr = perim[secKey];
      const stroke = strokeForClearance(clr);
      const isActive = sceneState.hoverPick?.sector === secKey || sceneState.selectedSector === secKey;
      const rIn = 0.46, rOut = isActive ? 0.62 : 0.56;
      const outerPts = [], innerPts = [];
      for (let i = 0; i <= 12; i++) {
        const ang = robot.yaw + a0 + ((a1 - a0) * i) / 12;
        const po = project(robot.x + rOut * Math.cos(ang), robot.y + rOut * Math.sin(ang), 0.025);
        const pi = project(robot.x + rIn * Math.cos(ang), robot.y + rIn * Math.sin(ang), 0.025);
        if (po && pi) {
          outerPts.push([po.sx, po.sy]);
          innerPts.unshift([pi.sx, pi.sy]);
        }
      }
      if (outerPts.length >= 4) {
        const poly = [...outerPts, ...innerPts];
        ctx.save();
        ctx.fillStyle = stroke;
        ctx.globalAlpha = isActive ? 0.55 : 0.30;
        ctx.beginPath();
        poly.forEach(([x, y], idx) => (idx ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
        ctx.closePath();
        ctx.fill();
        ctx.globalAlpha = 0.95;
        ctx.strokeStyle = stroke;
        ctx.lineWidth = isActive ? 2.4 : 1.5;
        ctx.stroke();
        if (cam.preset !== 'fpv' && cam.dist <= 6.8 && cw >= 520 && Number.isFinite(clr)) {
          const midAng = robot.yaw + (a0 + a1) * 0.5;
          const pm = project(robot.x + 0.68 * Math.cos(midAng), robot.y + 0.68 * Math.sin(midAng), 0.03);
          if (pm && pm.sx > 28 && pm.sx < cw - 28 && pm.sy > 22 && pm.sy < ch - 22) {
            const tag = `${shortDir} ${fmt(clr, 2)}m`;
            ctx.font = '600 10px "IBM Plex Mono", Consolas, system-ui, sans-serif';
            const tw = Math.ceil(ctx.measureText(tag).width) + 8;
            ctx.fillStyle = 'rgba(8, 24, 28, 0.80)';
            ctx.fillRect(pm.sx - tw * 0.5, pm.sy - 7, tw, 14);
            ctx.fillStyle = stroke;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, pm.sx, pm.sy);
          }
        }
        ctx.restore();
        sceneState.pickTargets.push({ kind: 'sector', sector: secKey, clearance: clr, poly });
      }
    }

    // 6. Collect Depth-Sorted 3D Solids (Obstacle Voxels + Robot Oriented 3D Boxes + 3D Cloud Points)
    const drawQueue = [];

    function pushBox3D(cx, cy, z0, z1, lx, ly, yaw, palette, meta = null) {
      const c = Math.cos(yaw), s = Math.sin(yaw);
      const hx = lx * 0.5, hy = ly * 0.5;
      const localCorners = [
        [-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy],
      ];
      const bot = [], top = [];
      for (const [dx, dy] of localCorners) {
        const wx = cx + c * dx - s * dy;
        const wy = cy + s * dx + c * dy;
        const pb = project(wx, wy, z0);
        const pt = project(wx, wy, z1);
        if (!pb || !pt) return;
        bot.push(pb);
        top.push(pt);
      }
      const centerProj = project(cx, cy, (z0 + z1) * 0.5);
      if (!centerProj) return;

      const faces = [
        // 4 side faces: [i, next, shadeColor]
        { pts: [bot[0], bot[1], top[1], top[0]], fill: palette[1], cz: (bot[0].cz + bot[1].cz + top[1].cz + top[0].cz) * 0.25 },
        { pts: [bot[1], bot[2], top[2], top[1]], fill: palette[2], cz: (bot[1].cz + bot[2].cz + top[2].cz + top[1].cz) * 0.25 },
        { pts: [bot[2], bot[3], top[3], top[2]], fill: palette[1], cz: (bot[2].cz + bot[3].cz + top[3].cz + top[2].cz) * 0.25 },
        { pts: [bot[3], bot[0], top[0], top[3]], fill: palette[2], cz: (bot[3].cz + bot[0].cz + top[0].cz + top[3].cz) * 0.25 },
      ];
      // Sort the 4 side faces back-to-front and keep the 2 closest + top face
      faces.sort((a, b) => b.cz - a.cz);
      drawQueue.push({
        cz: centerProj.cz,
        kind: 'box',
        faces: [faces[2], faces[3], { pts: top, fill: palette[0], isTop: true }],
        stroke: palette[3] || 'rgba(255,255,255,0.18)',
        opacity: palette[4] ?? 0.92,
        topPts: top,
        botPts: bot,
        meta,
      });
    }

    if (flags.grid) {
      for (const v of voxels) {
        const lv = levelForClearance(v.dist);
        const isHighlighted =
          (sceneState.hoverPick?.kind === 'obstacle' && Math.hypot(sceneState.hoverPick.wx - v.wx, sceneState.hoverPick.wy - v.wy) < 0.09) ||
          (sceneState.selectedObstacle && Math.hypot(sceneState.selectedObstacle.wx - v.wx, sceneState.selectedObstacle.wy - v.wy) < 0.09);
        const pal = isHighlighted
          ? ['#e8ff9e', '#b9ea68', '#8ac240', '#ffffff', 0.98]
          : lv === 'danger'
            ? ['#ff8573', '#de503d', '#ab3526', 'rgba(255,190,175,0.45)', 0.90]
            : lv === 'warn'
              ? ['#ffd275', '#d69b36', '#a4701c', 'rgba(255,232,175,0.38)', 0.88]
              : ['#52d8c5', '#2f9d90', '#1e6e65', 'rgba(138,242,226,0.3)', 0.84];
        if (worldCloud.length && flags.scan) pal[4] *= 0.35;
        pushBox3D(v.wx, v.wy, 0, 0.025, v.size, v.size, 0, pal, {
          kind: 'obstacle',
          wx: v.wx,
          wy: v.wy,
          wz: v.zTop,
          dist: v.dist,
          occ: v.occ,
          sources: v.sources,
          heightMeasured: v.heightMeasured,
        });
      }
    }

    if (flags.scan) {
      for (const pt of worldCloud) {
        const p = project(pt.wx, pt.wy, pt.wz);
        if (!p || p.sx < -3 || p.sy < -3 || p.sx > cw + 3 || p.sy > ch + 3) continue;
        const hasTrueRgb = Boolean(pt.rgb && colorMode === 'rgb');
        const floorSoft = !hasTrueRgb && pt.wz < 0.06;
        drawQueue.push({
          cz: p.cz,
          kind: 'point',
          sx: p.sx,
          sy: p.sy,
          r: pt.lidarRgb ? clamp(4.4 / Math.sqrt(Math.max(0.4, p.cz)), 1.5, 3.6)
            : floorSoft ? clamp(2.1 / Math.sqrt(Math.max(0.4, p.cz)), 1.05, 2.2)
            : clamp(2.9 / Math.sqrt(Math.max(0.35, p.cz)), 1.3, 2.95),
          alpha: hasTrueRgb ? 1.0 : floorSoft ? 0.58 : 0.96,
          color: colorMode === 'rgb' && lidarRgbCount && !pt.rgb ? 'rgba(164,195,191,.50)' : localPointColor(pt, colorMode),
          meta: { kind: 'cloud_pt', ...pt },
        });
      }
    }

    // 7. Push 3D Robot URDF + CAD Mesh Model (LingAo 4WD + Orin NX + Dual Mid-360 + D435 + RTK)
    const rc = Math.cos(robot.yaw), rs = Math.sin(robot.yaw);
    const rWorld = (lx, ly) => [robot.x + rc * lx - rs * ly, robot.y + rs * lx + rc * ly];
    if (global.LingAoUrdfModel?.pushRobot3D) {
      global.LingAoUrdfModel.pushRobot3D(drawQueue, robot, project, eye);
    } else {
      pushBox3D(robot.x, robot.y, 0.06, 0.245, 0.467, 0.329, robot.yaw, ['#d6e0e6', '#9fb0ba', '#6f828d', '#ffffff', 0.98]);
    }

    // Sort Back-to-Front (Painter's Algorithm)
    drawQueue.sort((a, b) => b.cz - a.cz);

    for (const item of drawQueue) {
      if (item.kind === 'point') {
        const prevAlpha = ctx.globalAlpha;
        if (item.alpha != null && item.alpha < 1.0) ctx.globalAlpha = item.alpha;
        ctx.fillStyle = item.color;
        ctx.beginPath();
        ctx.arc(item.sx, item.sy, item.r, 0, Math.PI * 2);
        ctx.fill();
        if (ctx.globalAlpha !== prevAlpha) ctx.globalAlpha = prevAlpha;
        if (item.meta) {
          sceneState.pickTargets.push({ ...item.meta, circle: [item.sx, item.sy, Math.max(6, item.r + 3)] });
        }
        continue;
      }

      ctx.save();
      ctx.globalAlpha = item.opacity;
      for (const f of item.faces) {
        ctx.fillStyle = f.fill;
        ctx.beginPath();
        ctx.moveTo(f.pts[0].sx, f.pts[0].sy);
        for (let k = 1; k < f.pts.length; k++) ctx.lineTo(f.pts[k].sx, f.pts[k].sy);
        ctx.closePath();
        ctx.fill();
        if (f.isTop) {
          ctx.strokeStyle = item.stroke;
          ctx.lineWidth = 0.9;
          ctx.stroke();
        }
      }
      ctx.restore();

      if (item.meta?.kind === 'obstacle') {
        // Compute convex bounding hull of projected top+bottom for crisp click picking
        const xs = [...item.topPts, ...item.botPts].map(p => p.sx);
        const ys = [...item.topPts, ...item.botPts].map(p => p.sy);
        const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
        sceneState.pickTargets.push({
          ...item.meta,
          poly: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
        });
      }
    }

    if (document.getElementById('monitor-envelope')?.checked) {
      drawNominalEnvelopes(ctx, (x, y, z) => {
        const [wx, wy] = rWorld(x, y);
        return project(wx, wy, z);
      }, ['front_mid360', 'rear_mid360', 'd435']);
    }
    // 9. Draw Active 3D Laser Ruler to Selected Obstacle
    if (sceneState.selectedObstacle) {
      const ob = sceneState.selectedObstacle;
      const pRobot = project(robot.x, robot.y, 0.18);
      const pObs = project(ob.wx, ob.wy, ob.wz * 0.65);
      if (pRobot && pObs) {
        ctx.save();
        ctx.strokeStyle = '#d6fb80';
        ctx.lineWidth = 2.2;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(pRobot.sx, pRobot.sy);
        ctx.lineTo(pObs.sx, pObs.sy);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.arc(pObs.sx, pObs.sy, 7, 0, Math.PI * 2);
        ctx.strokeStyle = '#ffffff';
        ctx.stroke();
        const mx = (pRobot.sx + pObs.sx) * 0.5, my = (pRobot.sy + pObs.sy) * 0.5 - 10;
        const label = `距车中心 ${fmt(ob.dist)} m`;
        ctx.font = '600 11.5px "IBM Plex Mono", Consolas, monospace';
        const tw = ctx.measureText(label).width + 12;
        ctx.fillStyle = 'rgba(10, 28, 32, 0.9)';
        ctx.fillRect(mx - tw * 0.5, my - 11, tw, 18);
        ctx.fillStyle = '#d6fb80';
        ctx.textAlign = 'center';
        ctx.fillText(label, mx, my + 2);
        ctx.restore();
      }
    }

    // 10. Draw Selected 3D Ground Waypoint Pin & Dashed Preview Curve
    if (sceneState.selectedGround) {
      const gp = sceneState.selectedGround;
      const pStart = project(robot.x, robot.y, 0.05);
      const pBase = project(gp.wx, gp.wy, 0.02);
      const pPinTop = project(gp.wx, gp.wy, 0.36);
      if (pStart && pBase && pPinTop) {
        ctx.save();
        ctx.strokeStyle = '#58e6d9';
        ctx.lineWidth = 2.2;
        ctx.setLineDash([5, 5]);
        ctx.beginPath();
        ctx.moveTo(pStart.sx, pStart.sy);
        ctx.lineTo(pBase.sx, pBase.sy);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.strokeStyle = '#d6fb80';
        ctx.lineWidth = 2.4;
        ctx.beginPath();
        ctx.moveTo(pBase.sx, pBase.sy);
        ctx.lineTo(pPinTop.sx, pPinTop.sy);
        ctx.stroke();
        ctx.fillStyle = '#d6fb80';
        ctx.beginPath();
        ctx.arc(pPinTop.sx, pPinTop.sy, 5.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }

    const markers = pose.frame ? (global.EdgeCockpitSemantics?.markers(lastSnapshot, frame) || []) : [];
    const visibleMarkers = [];
    const semanticBoxes = [];
    const atlasHandlesSemantics = atlasMode === 'topology' || atlasMode === 'landmarks';
    if (document.getElementById('monitor-semantic-markers').checked && markers.length && !atlasHandlesSemantics) {
      global.EdgeCockpitSemantics.draw(ctx, markers, project, cw, ch, (row, {x, y, w, h}) => {
        sceneState.pickTargets.push({kind: 'semantic', row, index: visibleMarkers.length,
          poly: [[x,y], [x+w,y], [x+w,y+h], [x,y+h]]});
        visibleMarkers.push(row);
        semanticBoxes.push({x, y, w, h});
      });
    } else if (atlasHandlesSemantics) {
      visibleMarkers.push(...markers);
    }
    const semCountEl = document.getElementById('monitor-semantic-count');
    semCountEl.textContent = String(visibleMarkers.length);
    semCountEl.title = markers.length > visibleMarkers.length
      ? `当前视野显示 ${visibleMarkers.length} / 共 ${markers.length} 个空间语义标签`
      : `当前视野共 ${visibleMarkers.length} 个空间语义标签`;
    const details = document.getElementById('monitor-semantic-evidence');
    details.hidden = !visibleMarkers.length;
    const list = details.querySelector('ul');
    const descriptions = visibleMarkers.map(row => {
      const provenance = row.kind === 'prior' ? '站点先验 · ' + row.mapRevision :
        '观测候选 · 置信度 ' + Math.round(row.confidence * 100) + '%';
      const time = row.timeBasis === 'ros' ? 'ROS 采样 ' + fmt(row.stamp, 3) + ' s' :
        '接收 ' + new Date(row.stamp * 1000).toLocaleTimeString();
      return [row.label, provenance, row.frame + ' (' + fmt(row.x) + ', ' + fmt(row.y) + ') m',
        row.source, row.topic, time, '证据 ' + row.evidenceRef].join(' · ');
    });
    // Keep focused rows mounted as fresh samples arrive.
    descriptions.forEach((description, i) => {
      let item = list.children[i];
      if (!item) { item = document.createElement('li'); item.tabIndex = -1; list.append(item); }
      if (item.textContent !== description) item.textContent = description;
    });
    while (list.children.length > descriptions.length) list.lastElementChild.remove();

    // 11. Update 3D-Projected Robot Sensor Hotspot Callout Pins (collision-free & hidden in FPV)
    const pinLayer = document.getElementById('map3d-pin-layer');
    let visPins = 0;
    if (pinLayer) {
      const compactPins = cw < 620 || cam.dist > 7.8;
      const placedPins = [...semanticBoxes];
      for (const s of SENSORS) {
        const pin = pinLayer.querySelector(`[data-hotspot="${s.id}"]`);
        if (!pin) continue;
        if (cam.preset === 'fpv') {
          pin.hidden = true;
          continue;
        }
        const [wx, wy] = rWorld(s.mount[0], s.mount[1]);
        const p = project(wx, wy, s.mount[2]);
        if (!p || p.sx < 16 || p.sx > cw - 16 || p.sy < 30 || p.sy > ch - 36) {
          pin.hidden = true;
          continue;
        }
        pin.dataset.compact = compactPins ? '1' : '0';
        const halfW = compactPins ? 10 : 44;
        const halfH = compactPins ? 10 : 11;
        let px = clamp(p.sx + s.nudge[0], halfW + 8, cw - halfW - 8);
        let py = clamp(p.sy + s.nudge[1], halfH + 26, ch - halfH - 28);
        for (const dyOff of [0, 22, -22, 42, -42]) {
          const cyTry = clamp(py + dyOff, halfH + 26, ch - halfH - 28);
          const box = { x: px - halfW, y: cyTry - halfH, w: halfW * 2, h: halfH * 2 };
          if (!placedPins.some(r => box.x < r.x + r.w + 3 && box.x + box.w + 3 > r.x &&
              box.y < r.y + r.h + 2 && box.y + box.h + 2 > r.y)) {
            py = cyTry;
            placedPins.push(box);
            break;
          }
        }
        ctx.save();
        ctx.strokeStyle = s.color;
        ctx.globalAlpha = 0.62;
        ctx.lineWidth = 1.15;
        ctx.beginPath();
        ctx.moveTo(p.sx, p.sy);
        ctx.lineTo(px, py);
        ctx.stroke();
        ctx.fillStyle = s.color;
        ctx.globalAlpha = 0.96;
        ctx.beginPath();
        ctx.arc(p.sx, p.sy, 2.8, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        pin.hidden = false;
        pin.style.left = Math.round(px) + 'px';
        pin.style.top = Math.round(py) + 'px';
        visPins++;
      }
    }
    sceneState.visiblePinCount = visPins;

    const mapEmpty = document.getElementById('map-empty');
    if (mapEmpty) mapEmpty.hidden = true;
  }

  function syncChipStates() {
    document.querySelectorAll('[data-open-sensor]').forEach(btn => {
      btn.setAttribute('aria-expanded', String(openPopovers.has(btn.dataset.openSensor)));
    });
    document.querySelectorAll('[data-hotspot]').forEach(pin => {
      pin.setAttribute('aria-expanded', String(openPopovers.has(pin.dataset.hotspot)));
    });
  }

  function clampPopoverPosition(el, x, y) {
    const maxW = Math.max(10, document.documentElement.clientWidth - el.offsetWidth - 10);
    const maxH = Math.max(10, window.innerHeight - el.offsetHeight - 10);
    el.style.left = Math.round(clamp(x, 10, maxW)) + 'px';
    el.style.top = Math.round(clamp(y, 10, maxH)) + 'px';
  }

  function makeDraggable(popEl, headEl) {
    let dragging = false, startX = 0, startY = 0, origX = 0, origY = 0;
    popEl.addEventListener('pointerdown', () => {
      popEl.style.zIndex = String(++topZ);
    });
    headEl.addEventListener('pointerdown', e => {
      if (e.target.closest('button')) return;
      dragging = true;
      startX = e.clientX;
      startY = e.clientY;
      origX = popEl.offsetLeft;
      origY = popEl.offsetTop;
      popEl.style.zIndex = String(++topZ);
      if (headEl.setPointerCapture) headEl.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    headEl.addEventListener('pointermove', e => {
      if (!dragging) return;
      clampPopoverPosition(popEl, origX + (e.clientX - startX), origY + (e.clientY - startY));
    });
    const endDrag = e => {
      if (!dragging) return;
      dragging = false;
      if (headEl.releasePointerCapture && e.pointerId != null) {
        try { headEl.releasePointerCapture(e.pointerId); } catch {}
      }
    };
    headEl.addEventListener('pointerup', endDrag);
    headEl.addEventListener('pointercancel', endDrag);
  }

  function toggleSensorPopover(sensorId) {
    if (openPopovers.has(sensorId)) closeSensorPopover(sensorId);
    else openSensorPopover(sensorId);
  }

  function closeSensorPopover(id, restoreFocus = true) {
    const entry = openPopovers.get(id);
    if (!entry) return;
    entry.pending?.abort();
    entry.el.remove();
    openPopovers.delete(id);
    if (id === 'spatial_probe') sceneState.selectedObstacle = null;
    if (id === 'ground_probe') sceneState.selectedGround = null;
    if (id === 'sector_probe') sceneState.selectedSector = null;
    syncChipStates();
    draw3DScene();
    const hasLiveSensor = [...openPopovers.values()].some(x => x.livePoll);
    if (!hasLiveSensor && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = 0;
    }
    if (restoreFocus && entry.opener?.isConnected && entry.opener.getClientRects().length) {
      entry.opener.focus({ preventScroll: true });
    }
  }

  function closeAllPopovers() {
    for (const id of openPopovers.keys()) closeSensorPopover(id, false);
  }

  function createPopoverShell(id, title, pos, extraHtml = '', livePoll = false) {
    if (openPopovers.has(id)) {
      const existing = openPopovers.get(id);
      if (!existing.el.contains(document.activeElement)) existing.opener = document.activeElement;
      existing.el.style.zIndex = String(++topZ);
      if (pos) clampPopoverPosition(existing.el, pos.x, pos.y);
      existing.el.querySelector('.pop-close').focus({ preventScroll: true });
      return existing;
    }
    const opener = document.activeElement;
    if (window.matchMedia('(max-width: 860px)').matches) closeAllPopovers();
    const layer = ensurePopoverLayer();
    const pop = document.createElement('section');
    pop.className = 'sensor-popover';
    pop.dataset.sensorPopover = id;
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', title);
    pop.style.zIndex = String(++topZ);
    pop.innerHTML = `
      <header class="popover-head">
        <div class="popover-title"><span class="drag-grip" aria-hidden="true">⠿</span><span class="pop-head-text">${title}</span></div>
        <div class="popover-actions">
          <button type="button" class="pop-close" aria-label="关闭 ${title} 浮窗">✕</button>
        </div>
      </header>
      <div class="popover-subbar">
        <code class="pop-topic">—</code>
        <span class="pop-age">等待采样</span>
      </div>
      ${extraHtml}
      <div class="popover-stage">
        <div class="popover-canvas-wrap">
          <img class="pop-img" alt="${title} 实时画面" hidden>
          <canvas class="pop-canvas" width="324" height="194"></canvas>
        </div>
        <div class="popover-kv"></div>
        <div class="popover-cta-row" hidden></div>
      </div>
    `;
    layer.appendChild(pop);
    const idx = openPopovers.size;
    const defaultX = pos?.x ?? clamp(window.innerWidth - 405 - (idx % 3) * 36, 14, Math.max(16, window.innerWidth - 390));
    const defaultY = pos?.y ?? clamp(86 + (idx % 4) * 34, 72, Math.max(76, window.innerHeight - 360));
    clampPopoverPosition(pop, defaultX, defaultY);

    const entry = { id, el: pop, opener, d435Mode: 'rgb', data: null, livePoll };
    openPopovers.set(id, entry);
    makeDraggable(pop, pop.querySelector('.popover-head'));
    const close = pop.querySelector('.pop-close');
    close.addEventListener('click', () => closeSensorPopover(id));
    pop.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        closeSensorPopover(id);
      }
    });
    close.focus({ preventScroll: true });
    syncChipStates();
    return entry;
  }

  function openSensorPopover(sensorId, pos) {
    if (replayMode || document.getElementById('monitor')?.hidden) return null;
    const spec = SENSORS.find(s => s.id === sensorId);
    if (!spec) return null;
    const isLidar = sensorId === 'front_mid360' || sensorId === 'rear_mid360';
    const tabsHtml = sensorId === 'd435' ? `
      <div class="popover-tabs" role="group" aria-label="D435 视图模式">
        <button type="button" data-d435-mode="rgb" aria-pressed="true">RGB 实景</button>
        <button type="button" data-d435-mode="depth" aria-pressed="false">对齐深度热力</button>
      </div>
    ` : isLidar ? `
      <div class="popover-tabs" role="group" aria-label="Mid-360 点云视图模式">
        <button type="button" data-lidar-mode="3d" aria-pressed="true">3D 点云</button>
        <button type="button" data-lidar-mode="dual3d" aria-pressed="false">双雷达联合 3D</button>
        <button type="button" data-lidar-mode="2d" aria-pressed="false">2D 极坐标</button>
      </div>
    ` : '';
    const entry = createPopoverShell(sensorId, spec.title, pos, tabsHtml, true);
    if (isLidar && !entry.pcCam) {
      entry.lidarMode = '3d';
      entry.pcCam = createCamera3D({
        az: sensorId === 'rear_mid360' ? 2.42 : -0.66,
        el: 0.56,
        dist: 3.95,
        minEl: -0.25,
        maxEl: 1.46,
        minDist: 0.80,
        maxDist: 16.0,
      });
    }
    entry.el.querySelectorAll('[data-d435-mode]').forEach(b => {
      b.onclick = () => {
        entry.d435Mode = b.dataset.d435Mode;
        entry.el.querySelectorAll('[data-d435-mode]').forEach(x => x.setAttribute('aria-pressed', String(x === b)));
        renderPopoverBody(entry);
      };
    });
    entry.el.querySelectorAll('[data-lidar-mode]').forEach(b => {
      b.onclick = () => {
        entry.lidarMode = b.dataset.lidarMode;
        entry.el.querySelectorAll('[data-lidar-mode]').forEach(x => x.setAttribute('aria-pressed', String(x === b)));
        renderPopoverBody(entry);
      };
    });
    refreshPopover(sensorId);
    if (!pollTimer) {
      pollTimer = setInterval(() => {
        for (const [id, ent] of openPopovers.entries()) {
          if (ent.livePoll) refreshPopover(id);
        }
      }, 650);
    }
    return entry.el;
  }

  function openInfoPopover(infoKind, pos) {
    const titles = {
      spatial_probe: '三维障碍物与融合体素探针',
      ground_probe: '三维地面落点与通行评估',
      sector_probe: '四向扫描距离',
      fusion_info: '多传感器 3D 融合链路与标称外参',
    };
    const entry = createPopoverShell(infoKind, titles[infoKind] || '三维空间信息', pos, '', false);
    renderInfoPopoverBody(entry);
    return entry.el;
  }

  function renderInfoPopoverBody(entry) {
    const { id, el } = entry;
    const topicEl = el.querySelector('.pop-topic');
    const ageEl = el.querySelector('.pop-age');
    const canvasWrap = el.querySelector('.popover-canvas-wrap');
    const canvas = el.querySelector('.pop-canvas');
    const imgEl = el.querySelector('.pop-img');
    const kvEl = el.querySelector('.popover-kv');
    const ctaEl = el.querySelector('.popover-cta-row');
    imgEl.hidden = true;
    canvas.hidden = false;
    canvasWrap.hidden = false;
    ctaEl.hidden = true;
    ctaEl.innerHTML = '';

    const ctx = canvas.getContext('2d');
    const w = canvas.width, h = canvas.height;
    ctx.fillStyle = '#0d2226';
    ctx.fillRect(0, 0, w, h);

    const ck = lastSnapshot?.cockpit || {};
    const perim = ck.perimeter_m || {};
    const robot = sceneState.lastRobot;
    const calLabel = ck.calibration_state === 'calibrated' ? '融合源报告已标定' : '标称外参 · 未精标定';

    if (id === 'spatial_probe' && sceneState.selectedObstacle) {
      const ob = sceneState.selectedObstacle;
      const dx = ob.wx - robot.x, dy = ob.wy - robot.y;
      const relYaw = (((Math.atan2(dy, dx) - robot.yaw) * 180) / Math.PI + 540) % 360 - 180;
      const srcNames = (ob.sources || [ob.srcCode]).map(c => CLOUD_SOURCES[c]).filter(Boolean);
      const hasHeight = ob.kind === 'cloud_pt' || ob.heightMeasured;
      const height = hasHeight ? fmt(ob.wz) + ' m' : '未知';
      topicEl.textContent = ob.kind !== 'cloud_pt' ? '平面占据 / 扫描' :
        ob.lidarRgb ? ob.topic : ob.srcCode === 3 ? (ck.rgbd_cloud?.topic || 'RGB-D') : (srcNames[0] || '三维点云');
      ageEl.textContent = `距车 ${fmt(ob.dist)} m`;

      // Draw crisp cross-section elevation diagram in canvas
      ctx.strokeStyle = 'rgba(102,223,209,0.22)';
      ctx.beginPath(); ctx.moveTo(24, h - 32); ctx.lineTo(w - 24, h - 32); ctx.stroke();
      // Robot profile on left
      ctx.fillStyle = '#2d6870';
      ctx.fillRect(36, h - 62, 54, 30);
      ctx.fillStyle = '#d6fb80';
      ctx.font = '600 11px Consolas, monospace';
      ctx.fillText('LingAo', 41, h - 68);
      // Obstacle column on right
      const barX = clamp(120 + ob.dist * 58, 122, w - 66);
      const barH = clamp(ob.wz * 82, 28, h - 56);
      ctx.fillStyle = strokeForClearance(ob.dist);
      ctx.fillRect(barX, h - 32 - barH, 36, barH);
      // Laser measurement arrow
      ctx.strokeStyle = '#d6fb80';
      ctx.setLineDash([5, 4]);
      ctx.beginPath(); ctx.moveTo(92, h - 48); ctx.lineTo(barX - 4, h - 32 - barH * 0.5); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#eefbf6';
      ctx.fillText(`距车中心 ${fmt(ob.dist)} m · 回波高度 ${height}`, 84, 28);

      kvEl.innerHTML = `
        <div><span>地图坐标 XY / 回波高度</span><b>(${fmt(ob.wx)}, ${fmt(ob.wy)}) m · ${height}</b></div>
        <div><span>相对方位 / 栅格占据值</span><b>${relYaw >= 0 ? '左偏 +' : '右偏 '}${fmt(relYaw, 1)}° · ${Number.isFinite(ob.occ) ? ob.occ + '%' : '未知'}</b></div>
        <div><span>观测来源</span><b>${srcNames.join(' + ') || (Number.isFinite(ob.occ) ? '二维占据栅格' : '二维扫描')}</b></div>
        ${ob.rgb ? '<div><span>相机 RGB</span><b>' + ob.rgb.join(' / ') + '</b></div>' : ''}
        ${ob.pixel ? '<div><span>源图像素 (u, v)</span><b>' + ob.pixel.join(', ') + '</b></div>' : ''}
        <div><span>标定状态</span><b>${calLabel}</b></div>
      `;
      if (ob.lidarRgb) {
        const source = document.createElement('div');
        source.className = 'full-span';
        source.textContent = (ob.imageTopic || '彩色点云') + ' · 采样 ' + ob.stamp + ' ns';
        kvEl.append(source);
      }
      return;
    }

    if (id === 'ground_probe' && sceneState.selectedGround) {
      const gp = sceneState.selectedGround;
      const dist = Math.hypot(gp.wx - robot.x, gp.wy - robot.y);
      const relDeg = (((Math.atan2(gp.wy - robot.y, gp.wx - robot.x) - robot.yaw) * 180) / Math.PI + 540) % 360 - 180;
      const inspected = lastSnapshot?.sources?.map?.fresh && lastSnapshot.sources.map.data?.frame === gp.frame
        ? global.EdgeMap?.inspectWorldPoint?.(gp.wx, gp.wy, lastSnapshot) : null;
      const localClr = inspected?.cell?.clearanceM;
      const occ = inspected?.cell?.occ;
      const blocked = (occ != null && occ > 49) || (Number.isFinite(localClr) && localClr < 0.35);
      const guard = evaluateGroundPointTask(gp, lastSnapshot, {
        replay: replayMode,
        enabled: writeState.enabled,
        reason: writeState.reason,
      });

      topicEl.textContent = `目标落点 (${fmt(gp.wx)}, ${fmt(gp.wy)}) m`;
      ageEl.textContent = blocked ? '邻近障碍' : (occ >= 0 && occ != null ? '已观测栅格' : '未知区域');
      canvasWrap.hidden = true;

      kvEl.innerHTML = `
        <div><span>目标三维坐标</span><b>(${fmt(gp.wx)}, ${fmt(gp.wy)}, 0.00) m</b></div>
        <div><span>直线距离 / 航向角差</span><b>${fmt(dist)} m · ${fmt(relDeg, 1)}°</b></div>
        <div><span>栅格障碍距离</span><b>${Number.isFinite(localClr) ? fmt(localClr) + ' m' : '未知'}</b></div>
        <div><span>落点 / 控制坐标系</span><b>${gp.frame || '未知'} / ${guard.controlFrame || (lastSnapshot?.sources?.odom?.data?.frame || '未知')}</b></div>
      `;
      ctaEl.hidden = false;
      const prefillBtn = document.createElement('button');
      prefillBtn.type = 'button';
      prefillBtn.className = 'primary';
      prefillBtn.disabled = !guard.allowed;
      prefillBtn.textContent = guard.allowed
        ? '＋ 填入自然语言巡检任务 →'
        : (guard.code === 'observe_only' ? '只读观测台，不可下发任务'
          : guard.code === 'frame_mismatch' || guard.code === 'unsupported_control_frame' ? '坐标系未对齐，不可下发'
          : '当前不可下发任务');
      prefillBtn.onclick = () => {
        if (!guard.allowed) return;
        if (typeof global.openPrefilledTaskDialog === 'function') {
          global.openPrefilledTaskDialog(guard.text);
          return;
        }
        const modal = document.getElementById('task-modal');
        const input = document.getElementById('task-text');
        if (input) input.value = guard.text;
        if (modal && modal.showModal && !modal.open) modal.showModal();
        if (typeof global.syncTaskDialog === 'function') global.syncTaskDialog();
      };
      ctaEl.appendChild(prefillBtn);
      if (!guard.allowed && guard.reason) {
        const note = document.createElement('p');
        note.className = 'popover-cta-note';
        note.textContent = guard.reason;
        ctaEl.appendChild(note);
      }
      return;
    }

    if (id === 'sector_probe') {
      const focusSec = sceneState.selectedSector || 'front';
      topicEl.textContent = '融合扫描 · 有效回波距离第 5 百分位';
      ageEl.textContent = SECTOR_LABELS[focusSec];
      canvasWrap.hidden = true;
      kvEl.innerHTML = Object.entries(SECTOR_LABELS).map(([direction, label]) => {
        const meters = perim[direction];
        const shown = Number.isFinite(meters) ? fmt(meters) + ' m' : '未知';
        return '<div><span>' + label + '</span><b>' + shown + '</b></div>';
      }).join('') + '<div class="full-span"><span>所选扇区</span><b>' + verdictForClearance(perim[focusSec]) + '</b></div>';
      return;
    }

    // fusion_info
    const calMeta = ck.calibration || null;
    const slamMap = ck.slam_map || null;
    const calRev = calMeta?.revision || null;
    const calCount = calMeta?.history_count || 0;
    const calInterval = calMeta?.recalibration_interval_days || 30;
    const calStatePop = calMeta?.state || ck.calibration_state || 'uncalibrated_nominal';
    const calSummary = calStatePop === 'calibrated'
      ? `已精标定 · ${calRev || '已验证'}（第 ${calCount || 1} 次）`
      : calStatePop === 'recalibration_recommended'
        ? `建议定期复标定 · ${calRev || '已超期'}（已用 ${calMeta?.age_days ?? '—'} 天）`
        : '未完成标定 · 标称外参（点云与 RGB 尚未真彩融合）';
    const slamLabel = slamMap?.fast_livo2_active
      ? `FAST-LIVO2 紧耦合 + GPS-RTK（${slamMap.mode || 'LOCAL'}）`
      : `内置轮式里程计+双雷达滚动栅格（${slamMap?.mode || 'UNALIGNED'}）· 已预留 FAST-LIVO2 + RTK 接入`;
    const mapHzText = Number.isFinite(slamMap?.map_hz) ? `${fmt(slamMap.map_hz, 1)} Hz` : '—';
    const scanHzText = Number.isFinite(slamMap?.scan_hz) ? `${fmt(slamMap.scan_hz, 1)} Hz` : '—';
    const engineRaw = slamMap?.engine || 'python';
    const engineParts = [engineRaw === 'cpp_O3' ? 'C++20 (-O3)' : engineRaw];
    if (Number.isFinite(slamMap?.lidar_proc_ms)) engineParts.push(`滤噪 ${fmt(slamMap.lidar_proc_ms, 2)} ms`);
    if (Number.isFinite(slamMap?.map_proc_us)) engineParts.push(`栅格 ${Math.round(slamMap.map_proc_us)} µs`);
    const engineLabel = engineParts.join(' · ');
    topicEl.textContent = '/livox/* + /camera/color + /camera/depth -> /scan -> /edge/perception/map';
    ageEl.textContent = calStatePop === 'calibrated' ? '已精标定 · 真彩已热生效'
      : calStatePop === 'recalibration_recommended' ? '建议定期复标定' : '未标定 · 标称外参';
    canvasWrap.hidden = true;
    const active = (ck.active_scan_sources || []).join(' + ') || '等待传感器接入';
    kvEl.innerHTML = `
      <div class="full-span"><span>标定与 RGB-点云融合状态</span><b class="fusion-cal-status"></b></div>
      <div class="full-span"><span>周期性复标定与热刷新机制</span><b>机械磨损或搬运后可随时重新标定（建议周期 ${calInterval} 天）；通过留出验收后自动热刷新内外参并驱动点云与 RGB 真彩融合，无需重启观测台。</b></div>
      <div><span>当前在线融合源</span><b class="fusion-source-list"></b></div>
      <div><span>感知计算引擎</span><b class="fusion-engine-info"></b></div>
      <div><span>当前建图后端 / 频率</span><b>${slamLabel} · 地图 ${mapHzText} / 扫描 ${scanHzText}</b></div>
      <div><span>双 Mid-360 标称视场</span><b>水平 360° · 垂直 −7° 至 +52°</b></div>
      <div><span>安装方向</span><b>前雷达向前下倾 40°；后雷达水平，偏航 180°</b></div>
      <div><span>D435 深度标称视场</span><b>向前 · 86° × 57°</b></div>
      <div><span>内外参来源</span><b class="fusion-param-src"></b></div>
    `;
    kvEl.querySelector('.fusion-cal-status').textContent = calSummary + (calMeta?.holdout_rms_mm != null ? ` · 留出误差 ${calMeta.holdout_rms_mm} mm` : '');
    kvEl.querySelector('.fusion-source-list').textContent = active;
    kvEl.querySelector('.fusion-engine-info').textContent = engineLabel;
    kvEl.querySelector('.fusion-param-src').textContent =
      `内参: ${calMeta?.intrinsics_source || 'camera_info'} · 外参: ${calMeta?.extrinsics_source || 'nominal_urdf'}`;
    ctaEl.hidden = false;
    const calBtn = document.createElement('button');
    calBtn.type = 'button';
    calBtn.className = 'popover-cta';
    calBtn.textContent = calRev ? '发起定期重新标定任务' : '发起传感器自主标定任务';
    calBtn.disabled = !writeState.enabled || replayMode;
    calBtn.onclick = () => {
      if (!writeState.enabled || replayMode) return;
      if (typeof global.openPrefilledTaskDialog === 'function') {
        global.openPrefilledTaskDialog('帮我标定当前传感器');
        return;
      }
      const modal = document.getElementById('task-modal');
      const input = document.getElementById('task-text');
      if (input) input.value = '帮我标定当前传感器';
      if (modal && modal.showModal && !modal.open) modal.showModal();
      if (typeof global.syncTaskDialog === 'function') global.syncTaskDialog();
    };
    ctaEl.appendChild(calBtn);
  }

  async function refreshPopover(sensorId) {
    const entry = openPopovers.get(sensorId);
    if (!entry || !entry.livePoll || entry.pending) return;
    const controller = new AbortController();
    entry.pending = controller;
    const timeout = setTimeout(() => controller.abort(), 3000);
    try {
      const res = await fetch('/api/live-sensor-frame?sensor=' + encodeURIComponent(sensorId), {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!res.ok) throw new Error('frame unavailable');
      const frame = await res.json();
      if (openPopovers.get(sensorId) !== entry) return;
      if (frame?.sensor !== sensorId) throw new Error('frame source mismatch');
      entry.data = frame;
      entry.el.querySelector('.popover-canvas-wrap').hidden = false;
      renderPopoverBody(entry);
      clampPopoverPosition(entry.el, entry.el.offsetLeft, entry.el.offsetTop);
    } catch {
      if (openPopovers.get(sensorId) !== entry) return;
      entry.data = null;
      entry.el.querySelector('.pop-age').textContent = '连接中断 · 等待重新采样';
      entry.el.querySelector('.popover-canvas-wrap').hidden = true;
      entry.el.querySelector('.popover-kv').replaceChildren();
    } finally {
      clearTimeout(timeout);
      entry.pending = null;
    }
  }

  function depthColor(mm) {
    if (!mm || mm <= 0) return [13, 30, 34];
    const t = clamp((mm - 250) / 3250, 0, 1);
    const r = Math.round(255 * Math.max(0, 1 - 1.7 * t) + 35 * t);
    const g = Math.round(95 + 145 * Math.sin(Math.PI * t));
    const b = Math.round(70 + 180 * t);
    return [r, g, b];
  }

  const rawLidarCam = createCamera3D({
    az: -0.68,
    el: 0.58,
    dist: 4.15,
    minEl: -0.25,
    maxEl: 1.46,
    minDist: 0.80,
    maxDist: 16.0,
  });

  // 20-band Livox/RViz Z-Elevation Colormap (sapphire floor -> cyan -> emerald -> chartreuse -> amber -> coral)
  const ELEVATION_LUT = [
    '#2878b8', '#2f92c4', '#36acc9', '#3ec6cc', '#46dec8',
    '#52edb8', '#6bf49f', '#89f887', '#a9fb78', '#c8fc72',
    '#e2fa6e', '#f6ec66', '#ffd95c', '#ffc254', '#ffaa4f',
    '#ff914d', '#ff7950', '#ff6457', '#f95364', '#ee4874',
  ];

  function decodeBase64Bytes(b64) {
    let bytes;
    if (typeof atob === 'function') {
      const bin = atob(b64);
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    } else if (typeof Buffer !== 'undefined') {
      const buf = Buffer.from(b64, 'base64');
      bytes = new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength);
    } else {
      return new Uint8Array();
    }
    return bytes;
  }

  function decodePoints3DBase64(b64, strideInts = 3, defaultSrc = 0) {
    if (!b64 || typeof b64 !== 'string') return [];
    const bytes = decodeBase64Bytes(b64);
    const stepBytes = strideInts * 2;
    const count = Math.floor(bytes.byteLength / stepBytes);
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const out = new Array(count);
    for (let i = 0; i < count; i++) {
      const off = i * stepBytes;
      const x = dv.getInt16(off, true) * 0.001;
      const y = dv.getInt16(off + 2, true) * 0.001;
      const z = dv.getInt16(off + 4, true) * 0.001;
      const src = strideInts >= 4 ? dv.getInt16(off + 6, true) : defaultSrc;
      out[i] = { x, y, z, src };
    }
    return out;
  }

  function buildMid360CloudSpec({ sensorId = 'front_mid360', mode = '3d', frameData = null, snapshot = null } = {}) {
    const points = [];
    const seen = new Set();
    let zMin = Infinity, zMax = -Infinity, nearestM = Infinity;
    const isFront = sensorId === 'front_mid360';
    const isRear = sensorId === 'rear_mid360';

    const pushPt = (x, y, z, src) => {
      if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return;
      // 3.3 cm fine 3D voxel dedup for crisp high-resolution 3D surfaces & ground rings
      const key = `${Math.round(x * 30)},${Math.round(y * 30)},${Math.round(z * 30)}`;
      if (seen.has(key)) return;
      seen.add(key);
      const dist = Math.hypot(x, y, z);
      if (dist < 0.10 || dist > 16.5) return;
      if (z < zMin) zMin = z;
      if (z > zMax) zMax = z;
      const horiz = Math.hypot(x, y);
      if (z >= 0.08 && horiz < nearestM) nearestM = horiz;
      points.push({ x, y, z, src, dist: horiz });
    };

    const ownHi = frameData?.polar?.points_3d_b64
      ? decodePoints3DBase64(frameData.polar.points_3d_b64, 3, isFront ? 0 : 1)
      : (Array.isArray(frameData?.polar?.points_3d)
          ? frameData.polar.points_3d.map(p => ({ x: p[0], y: p[1], z: p[2], src: isFront ? 0 : 1 }))
          : []);

    const peerHi = frameData?.peer_points_3d_b64
      ? decodePoints3DBase64(frameData.peer_points_3d_b64, 3, isFront ? 1 : 0)
      : (Array.isArray(frameData?.peer_points_3d)
          ? frameData.peer_points_3d.map(p => ({ x: p[0], y: p[1], z: p[2], src: isFront ? 1 : 0 }))
          : []);

    const sharedB64 = frameData?.cloud_3d_b64 || snapshot?.cockpit?.cloud_3d_b64 || '';
    const sharedHi = sharedB64
      ? decodePoints3DBase64(sharedB64, 4, 0)
      : (Array.isArray(frameData?.cloud_3d || snapshot?.cockpit?.cloud_3d)
          ? (frameData?.cloud_3d || snapshot?.cockpit?.cloud_3d)
              .filter(p => Array.isArray(p) && p.length >= 3)
              .map(p => ({ x: p[0], y: p[1], z: p[2], src: p[3] ?? 0 }))
          : []);

    const dual = mode === 'dual3d' || sensorId === 'raw_lidar';
    const wanted = isRear ? 1 : 0;
    for (const p of [...ownHi, ...(dual ? peerHi : []), ...sharedHi]) {
      if ((p.src === 0 || p.src === 1) && (dual || p.src === wanted)) {
        pushPt(p.x, p.y, p.z, p.src);
      }
    }
    const used = [...new Set(points.map(p => p.src))];
    const labels = used.map(code => code === 0 ? '前 Mid-360' : '后 Mid-360');
    const scanAvailable = Boolean(frameData?.fused_scan || snapshot?.sources?.scan?.fresh);
    const sourceNote = labels.length ? labels.join(' + ') + ' · 原始三维回波'
      : (scanAvailable ? '无该源三维点云 · 可查看二维融合扫描' : '无三维点云');
    return {
      points,
      sourceNote,
      hasRawCloud: used.length > 0,
      nearestM: Number.isFinite(nearestM) ? nearestM : null,
      zMin: Number.isFinite(zMin) ? zMin : null,
      zMax: Number.isFinite(zMax) ? zMax : null,
    };
  }

  function colorBucketForPoint3D(pt, colorScheme, zMin, zMax) {
    if (colorScheme === 'source') {
      if (pt.src === 0) return '#d6fb80';
      if (pt.src === 1) return '#ffb088';
      if (pt.src === 2) return '#58e6d9';
      return '#7ce6ba';
    }
    if (pt.z >= 0.08 && pt.dist < 0.44) return '#ff5c54';
    const lo = Math.min(0.0, zMin);
    const hi = Math.max(lo + 0.55, Math.min(2.15, zMax));
    const t = clamp((pt.z - lo) / (hi - lo), 0, 1);
    const idx = Math.min(ELEVATION_LUT.length - 1, Math.floor(t * (ELEVATION_LUT.length - 0.001)));
    return ELEVATION_LUT[idx];
  }

  function mountPointCloud3DController(wrapEl, canvasEl, pcCam, onRedraw) {
    if (!wrapEl || !canvasEl) return;
    wrapEl.dataset.pc3dActive = '1';
    wrapEl.dataset.dragMode = pcCam.dragMode || 'orbit';

    let toolbar = wrapEl.querySelector('.pc3d-toolbar');
    let hud = wrapEl.querySelector('.pc3d-hud');
    let legend = wrapEl.querySelector('.pc3d-z-legend');
    if (!toolbar) {
      toolbar = document.createElement('div');
      toolbar.className = 'pc3d-toolbar';
      toolbar.setAttribute('role', 'group');
      toolbar.setAttribute('aria-label', '三维点云旋转与移动控制');
      toolbar.innerHTML = `
        <button type="button" data-pc-mode="orbit" aria-pressed="true" title="左键拖拽三维旋转点云">↻ 旋转</button>
        <button type="button" data-pc-mode="pan" aria-pressed="false" title="左键拖拽三维平移移动点云">✥ 移动</button>
        <button type="button" data-pc-color-toggle="1" title="切换 Z 轴高度色谱 / 传感器源着色">Z色</button>
        <button type="button" data-pc-zoom="in" title="放大三维点云">+</button>
        <button type="button" data-pc-zoom="out" title="缩小三维点云">−</button>
        <button type="button" data-pc-reset="1" title="复位三维点云视角与平移中心">⌖</button>
      `;
      wrapEl.appendChild(toolbar);
    }
    if (!legend) {
      legend = document.createElement('div');
      legend.className = 'pc3d-z-legend';
      legend.innerHTML = '<span>地面</span><i class="pc3d-z-bar"></i><span>高处</span>';
      wrapEl.appendChild(legend);
    }
    if (!hud) {
      hud = document.createElement('div');
      hud.className = 'pc3d-hud';
      hud.innerHTML = '<span class="pc3d-meta"></span><span class="pc3d-pick"></span>';
      wrapEl.appendChild(hud);
    }
    toolbar.hidden = false;
    legend.hidden = (pcCam.colorScheme || 'elevation') === 'source';
    hud.hidden = false;

    const syncButtons = () => {
      const activeCam = wrapEl._pcCam || pcCam;
      wrapEl.dataset.dragMode = activeCam.dragMode || 'orbit';
      toolbar.querySelectorAll('[data-pc-mode]').forEach(btn => {
        btn.setAttribute('aria-pressed', String(btn.dataset.pcMode === (activeCam.dragMode || 'orbit')));
      });
      const cBtn = toolbar.querySelector('[data-pc-color-toggle]');
      if (cBtn) {
        const isSrc = activeCam.colorScheme === 'source';
        cBtn.textContent = isSrc ? '源色' : 'Z色';
        cBtn.setAttribute('aria-pressed', String(isSrc));
      }
      if (legend) legend.hidden = activeCam.colorScheme === 'source';
    };

    wrapEl._pcCam = pcCam;
    wrapEl._pcRedraw = onRedraw;
    syncButtons();

    if (wrapEl.dataset.pc3dBound === '1') return;
    wrapEl.dataset.pc3dBound = '1';

    toolbar.addEventListener('pointerdown', e => e.stopPropagation());
    const colorToggleBtn = toolbar.querySelector('[data-pc-color-toggle]');
    if (colorToggleBtn) {
      colorToggleBtn.addEventListener('click', e => {
        e.stopPropagation();
        const c = wrapEl._pcCam;
        if (!c) return;
        c.colorScheme = c.colorScheme === 'source' ? 'elevation' : 'source';
        syncButtons();
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      });
    }
    toolbar.querySelectorAll('[data-pc-mode]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const c = wrapEl._pcCam;
        if (!c) return;
        c.dragMode = btn.dataset.pcMode === 'pan' ? 'pan' : 'orbit';
        syncButtons();
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      });
    });
    toolbar.querySelectorAll('[data-pc-zoom]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const c = wrapEl._pcCam;
        if (!c) return;
        zoomCamera3D(c, btn.dataset.pcZoom === 'in' ? (1 / 1.24) : 1.24);
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      });
    });
    const resetBtn = toolbar.querySelector('[data-pc-reset]');
    if (resetBtn) {
      resetBtn.addEventListener('click', e => {
        e.stopPropagation();
        const c = wrapEl._pcCam;
        if (!c) return;
        resetCamera3D(c);
        syncButtons();
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      });
    }

    const pointers = new Map();
    const pairCenter = ([a, b]) => [(a.x + b.x) * 0.5, (a.y + b.y) * 0.5];
    const pairGap = ([a, b]) => Math.hypot(a.x - b.x, a.y - b.y);
    const getBasisFocal = () => {
      const c = wrapEl._pcCam;
      const cw = canvasEl.clientWidth || 324, ch = canvasEl.clientHeight || 224;
      return { c, basis: computeCamera3DBasis(c, [0, 0, 0.22], 0), focal: Math.min(cw, ch) * 1.12 };
    };

    canvasEl.addEventListener('contextmenu', e => e.preventDefault());
    canvasEl.addEventListener('dblclick', e => {
      if (wrapEl.dataset.pc3dActive !== '1') return;
      e.stopPropagation();
      resetCamera3D(wrapEl._pcCam);
      if (wrapEl._pcRedraw) wrapEl._pcRedraw();
    });

    canvasEl.addEventListener('pointerdown', e => {
      if (wrapEl.dataset.pc3dActive !== '1' || (e.button !== 0 && e.button !== 1 && e.button !== 2)) return;
      e.stopPropagation();
      if (canvasEl.focus) canvasEl.focus({ preventScroll: true });
      pointers.set(e.pointerId, { id: e.pointerId, button: e.button, x: e.clientX, y: e.clientY });
      if (canvasEl.setPointerCapture) {
        try { canvasEl.setPointerCapture(e.pointerId); } catch {}
      }
    });

    canvasEl.addEventListener('pointermove', e => {
      if (wrapEl.dataset.pc3dActive !== '1') return;
      const { c, basis, focal } = getBasisFocal();
      if (!c) return;

      if (pointers.has(e.pointerId)) {
        e.stopPropagation();
        const p = pointers.get(e.pointerId);
        const pair = [...pointers.values()];
        const prevCenter = pair.length === 2 ? pairCenter(pair) : null;
        const prevGap = prevCenter ? pairGap(pair) : 0;
        const dx = e.clientX - p.x;
        const dy = e.clientY - p.y;
        p.x = e.clientX;
        p.y = e.clientY;

        if (prevCenter && pair.length === 2) {
          const nextCenter = pairCenter(pair);
          const nextGap = pairGap(pair);
          if (prevGap > 2 && nextGap > 2) zoomCamera3D(c, prevGap / nextGap);
          panCamera3D(c, nextCenter[0] - prevCenter[0], nextCenter[1] - prevCenter[1], basis, focal);
        } else {
          const isPan = p.button === 2 || p.button === 1 || e.shiftKey || c.dragMode === 'pan';
          if (isPan) panCamera3D(c, dx, dy, basis, focal);
          else orbitCamera3D(c, dx, dy);
        }
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
        return;
      }

      // Hover 3D point inspection
      const rect = canvasEl.getBoundingClientRect();
      const lx = e.clientX - rect.left, ly = e.clientY - rect.top;
      const projPts = canvasEl._projectedPts || [];
      let best = null, bestD2 = 100;
      for (let i = projPts.length - 1; i >= 0; i--) {
        const q = projPts[i];
        const d2 = (q.sx - lx) * (q.sx - lx) + (q.sy - ly) * (q.sy - ly);
        if (d2 < bestD2) {
          bestD2 = d2;
          best = q;
        }
      }
      if (c.hoverPoint !== best) {
        c.hoverPoint = best;
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      }
    });

    const releasePointer = e => {
      if (!pointers.has(e.pointerId)) return;
      pointers.delete(e.pointerId);
      if (canvasEl.releasePointerCapture) {
        try { canvasEl.releasePointerCapture(e.pointerId); } catch {}
      }
    };
    canvasEl.addEventListener('pointerup', releasePointer);
    canvasEl.addEventListener('pointercancel', releasePointer);
    canvasEl.addEventListener('lostpointercapture', releasePointer);
    canvasEl.addEventListener('pointerleave', () => {
      const c = wrapEl._pcCam;
      if (c && c.hoverPoint) {
        c.hoverPoint = null;
        if (wrapEl._pcRedraw) wrapEl._pcRedraw();
      }
    });

    canvasEl.addEventListener('wheel', e => {
      if (wrapEl.dataset.pc3dActive !== '1') return;
      e.preventDefault();
      e.stopPropagation();
      const c = wrapEl._pcCam;
      if (!c) return;
      zoomCamera3D(c, Math.exp(clamp(e.deltaY, -180, 180) * 0.0016));
      if (wrapEl._pcRedraw) wrapEl._pcRedraw();
    }, { passive: false });

    canvasEl.addEventListener('keydown', e => {
      if (wrapEl.dataset.pc3dActive !== '1') return;
      const { c, basis, focal } = getBasisFocal();
      if (!c) return;
      const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
      if (arrows[e.key]) {
        const [kx, ky] = arrows[e.key];
        if (e.shiftKey || c.dragMode === 'pan') panCamera3D(c, kx * 18, -ky * 18, basis, focal);
        else orbitCamera3D(c, kx * 15, ky * 13);
      } else if (/^[wasdqe]$/i.test(e.key)) {
        const k = e.key.toLowerCase();
        if (k === 'w') panCamera3D(c, 0, 18, basis, focal);
        else if (k === 's') panCamera3D(c, 0, -18, basis, focal);
        else if (k === 'a') panCamera3D(c, 18, 0, basis, focal);
        else if (k === 'd') panCamera3D(c, -18, 0, basis, focal);
        else if (k === 'q') c.panZ = clamp((c.panZ || 0) - 0.14, -4, 6);
        else if (k === 'e') c.panZ = clamp((c.panZ || 0) + 0.14, -4, 6);
      } else if (e.key === 'Home' || e.key === '0') {
        resetCamera3D(c);
      } else {
        return;
      }
      e.preventDefault();
      if (wrapEl._pcRedraw) wrapEl._pcRedraw();
    });
  }

  function disablePointCloud3DController(wrapEl) {
    if (!wrapEl) return;
    wrapEl.dataset.pc3dActive = '0';
    const tb = wrapEl.querySelector('.pc3d-toolbar');
    const hd = wrapEl.querySelector('.pc3d-hud');
    const lg = wrapEl.querySelector('.pc3d-z-legend');
    if (tb) tb.hidden = true;
    if (hd) hd.hidden = true;
    if (lg) lg.hidden = true;
  }

  function renderPointCloud3DScene(canvasEl, wrapEl, pcCam, cloudSpec, opts = {}) {
    if (!canvasEl || !pcCam) return;
    const cw = canvasEl.clientWidth || 324, ch = canvasEl.clientHeight || 224;
    const dpr = Math.min((typeof window !== 'undefined' && window.devicePixelRatio) || 1, 2);
    if (canvasEl.width !== Math.round(cw * dpr) || canvasEl.height !== Math.round(ch * dpr)) {
      canvasEl.width = Math.round(cw * dpr);
      canvasEl.height = Math.round(ch * dpr);
    }
    const ctx = canvasEl.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const bg = ctx.createLinearGradient(0, 0, 0, ch);
    bg.addColorStop(0, '#07171b');
    bg.addColorStop(0.55, '#0c242a');
    bg.addColorStop(1, '#102e35');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, cw, ch);

    const basis = computeCamera3DBasis(pcCam, [0, 0, 0.22], 0);
    const focal = Math.min(cw, ch) * 1.12;
    const cxScreen = cw * 0.5, cyScreen = ch * 0.55;
    const proj = (x, y, z) => projectPoint3D(x, y, z, basis, cxScreen, cyScreen, focal, 0.08);

    // 1. Perspective Metric Floor Grid (Z = 0) & Distance Rings
    ctx.lineWidth = 1;
    for (let g = -4; g <= 4; g += 1) {
      ctx.strokeStyle = g === 0 ? 'rgba(102, 223, 209, 0.26)' : 'rgba(102, 223, 209, 0.10)';
      ctx.beginPath();
      let s1 = false;
      for (let t = -4; t <= 4; t += 0.5) {
        const p = proj(g, t, 0);
        if (!p) { s1 = false; continue; }
        if (!s1) { ctx.moveTo(p.sx, p.sy); s1 = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();

      ctx.beginPath();
      let s2 = false;
      for (let t = -4; t <= 4; t += 0.5) {
        const p = proj(t, g, 0);
        if (!p) { s2 = false; continue; }
        if (!s2) { ctx.moveTo(p.sx, p.sy); s2 = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
    }

    for (const [rad, col] of [[1.0, 'rgba(255, 132, 108, 0.26)'], [2.5, 'rgba(102, 223, 209, 0.18)'], [4.5, 'rgba(102, 223, 209, 0.11)']]) {
      ctx.strokeStyle = col;
      ctx.beginPath();
      let started = false;
      for (let i = 0; i <= 40; i++) {
        const a = (i / 40) * Math.PI * 2;
        const p = proj(rad * Math.cos(a), rad * Math.sin(a), 0.005);
        if (!p) { started = false; continue; }
        if (!started) { ctx.moveTo(p.sx, p.sy); started = true; } else ctx.lineTo(p.sx, p.sy);
      }
      ctx.stroke();
    }

    // 2. 3D LingAo URDF Body Reference Silhouette
    if (global.LingAoUrdfModel?.drawBodyReference3D) {
      global.LingAoUrdfModel.drawBodyReference3D(ctx, proj);
    } else {
      const hull = [[-0.24, -0.145], [0.24, -0.145], [0.24, 0.145], [-0.24, 0.145]];
      const hBot = hull.map(([x, y]) => proj(x, y, 0.04));
      const hTop = hull.map(([x, y]) => proj(x, y, 0.19));
      if (hBot.every(Boolean) && hTop.every(Boolean)) {
        ctx.save();
        ctx.strokeStyle = 'rgba(124, 229, 215, 0.62)';
        ctx.fillStyle = 'rgba(43, 94, 102, 0.38)';
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        hTop.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }
    }

    if (document.getElementById('monitor-envelope')?.checked) {
      const focus = opts.sensorId || 'front_mid360';
      const ids = opts.mode === 'dual3d' || focus === 'raw_lidar' ? ['front_mid360', 'rear_mid360'] : [focus];
      drawNominalEnvelopes(ctx, proj, ids);
    }
    // 3. True 3D XYZ Coordinate Axes (+X Forward, +Y Left, +Z Up)
    const pOrig = proj(0, 0, 0.02);
    for (const [ax, ay, az, col, label] of [
      [0.72, 0, 0.02, '#ff7b6b', '+X'],
      [0, 0.72, 0.02, '#6ef0a3', '+Y'],
      [0, 0, 0.72, '#64d8ff', '+Z'],
    ]) {
      const pEnd = proj(ax, ay, az);
      if (!pOrig || !pEnd) continue;
      ctx.save();
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.9;
      ctx.beginPath(); ctx.moveTo(pOrig.sx, pOrig.sy); ctx.lineTo(pEnd.sx, pEnd.sy); ctx.stroke();
      ctx.fillStyle = col;
      ctx.font = '700 10.5px "IBM Plex Mono", Consolas, monospace';
      ctx.fillText(label, pEnd.sx + 3, pEnd.sy - 2);
      ctx.restore();
    }

    // 4. High-Density Batched 3D Point Cloud Rendering (3,000 - 6,400 pts @ 60+ FPS)
    const pts = cloudSpec?.points || [];
    const colorScheme = pcCam.colorScheme || 'elevation';
    // 3 coarse depth tiers (far -> mid -> near) * color buckets so near points cleanly occlude far points without O(N log N) sort lag
    const tiers = [new Map(), new Map(), new Map()];
    const projected = [];
    for (let i = 0; i < pts.length; i++) {
      const pt = pts[i];
      const p = proj(pt.x, pt.y, pt.z);
      if (!p) continue;
      if (p.sx < -4 || p.sx > cw + 4 || p.sy < -4 || p.sy > ch + 4) continue;
      const col = colorBucketForPoint3D(pt, colorScheme, cloudSpec.zMin, cloudSpec.zMax);
      const size = p.cz < 2.2 ? 2.35 : (p.cz < 4.5 ? 1.85 : 1.45);
      const tierIdx = p.cz > 4.6 ? 0 : (p.cz > 2.3 ? 1 : 2);
      const bucket = tiers[tierIdx].get(col);
      if (bucket) bucket.push(p.sx, p.sy, size);
      else tiers[tierIdx].set(col, [p.sx, p.sy, size]);
      if (i % 2 === 0 || pts.length <= 1800) {
        projected.push({ x: pt.x, y: pt.y, z: pt.z, dist: pt.dist, sx: p.sx, sy: p.sy, cz: p.cz });
      }
    }
    canvasEl._projectedPts = projected;
    canvasEl._totalPts = pts.length;

    for (let t = 0; t < 3; t++) {
      for (const [col, coords] of tiers[t].entries()) {
        ctx.fillStyle = col;
        ctx.beginPath();
        for (let j = 0; j < coords.length; j += 3) {
          const s = coords[j + 2];
          ctx.rect(coords[j] - s * 0.5, coords[j + 1] - s * 0.5, s, s);
        }
        ctx.fill();
      }
    }

    // Hovered 3D Point Highlight Ring
    if (pcCam.hoverPoint) {
      const hp = pcCam.hoverPoint;
      const pH = proj(hp.x, hp.y, hp.z);
      if (pH) {
        ctx.save();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.arc(pH.sx, pH.sy, 6.2, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }
    }

    if (!pts.length) {
      ctx.fillStyle = '#9ec3bc';
      ctx.font = '12.5px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('等待 Mid-360 / 激光三维采样点…', cw * 0.5, ch * 0.5);
    }

    if (wrapEl) {
      const metaEl = wrapEl.querySelector('.pc3d-meta');
      const pickEl = wrapEl.querySelector('.pc3d-pick');
      if (metaEl) {
        const panMag = Math.hypot(pcCam.panX || 0, pcCam.panY || 0, pcCam.panZ || 0);
        const panTag = panMag > 0.03 ? ` · 平移(${fmt(pcCam.panX, 1)},${fmt(pcCam.panY, 1)})m` : '';
        metaEl.textContent = `${cloudSpec.sourceNote} · ${pts.length} 点${panTag}`;
      }
      if (pickEl) {
        const hp = pcCam.hoverPoint;
        pickEl.textContent = hp
          ? `XYZ(${fmt(hp.x)}, ${fmt(hp.y)}, ${fmt(hp.z)})m`
          : (pcCam.dragMode === 'pan' ? '当前：拖拽平移' : '左键旋转 · 右键/Shift平移');
      }
    }
  }

  function renderRawLidar3D(snapshot) {
    const wrap = typeof document !== 'undefined' ? document.getElementById('raw-cloud3d-wrap') : null;
    const canvas = typeof document !== 'undefined' ? document.getElementById('raw-cloud3d') : null;
    if (!wrap || !canvas || wrap.hidden) return;
    mountPointCloud3DController(wrap, canvas, rawLidarCam, () => renderRawLidar3D(lastSnapshot || snapshot));
    const spec = buildMid360CloudSpec({ sensorId: 'raw_lidar', mode: 'dual3d', snapshot: snapshot || lastSnapshot });
    renderPointCloud3DScene(canvas, wrap, rawLidarCam, spec, { sensorId: 'raw_lidar', mode: 'dual3d' });
  }

  function sampleLabel(age, fresh) {
    if (!Number.isFinite(age)) return '等待采样';
    return (fresh ? '采样于 ' : '采样过期 · ') + fmt(age, 1) + ' 秒前';
  }

  function renderPopoverBody(entry) {
    const { id, el, data } = entry;
    if (!data) return;
    const topicEl = el.querySelector('.pop-topic');
    const ageEl = el.querySelector('.pop-age');
    const canvasWrap = el.querySelector('.popover-canvas-wrap');
    const imgEl = el.querySelector('.pop-img');
    const canvas = el.querySelector('.pop-canvas');
    const kvEl = el.querySelector('.popover-kv');
    const ctx = canvas.getContext('2d');
    const w = canvas.width, h = canvas.height;

    const setKV = pairs => {
      kvEl.replaceChildren(...pairs.map(([label, value]) => {
        const row = document.createElement('div');
        const key = document.createElement('span');
        const item = document.createElement('b');
        key.textContent = label;
        item.textContent = value;
        row.append(key, item);
        return row;
      }));
    };

    if (id !== 'front_mid360' && id !== 'rear_mid360') {
      disablePointCloud3DController(canvasWrap);
    }

    if (id === 'd435') {
      const showDepth = entry.d435Mode === 'depth';
      const frame = showDepth ? data.depth : data.rgb;
      topicEl.textContent = showDepth ? data.depth_topic : data.rgb_topic;
      const age = showDepth ? data.depth_age_s : data.rgb_age_s;
      const fresh = !!frame && Number.isFinite(age) && age <= 3;
      const cloudFresh = data.cloud_fresh ?? lastSnapshot?.cockpit?.hotspots?.d435?.cloud_fresh;
      ageEl.textContent = !fresh && cloudFresh ? ('点云有新帧 · ' + (showDepth ? '深度' : 'RGB') + '预览待帧') : sampleLabel(age, fresh);

      if (fresh && !showDepth && data.rgb?.bmp_base64) {
        imgEl.src = 'data:image/bmp;base64,' + data.rgb.bmp_base64;
        imgEl.hidden = false;
        canvas.hidden = true;
      } else {
        imgEl.hidden = true;
        canvas.hidden = false;
        ctx.fillStyle = '#0d2226';
        ctx.fillRect(0, 0, w, h);
        const dep = fresh && showDepth ? data.depth : null;
        if (dep && Array.isArray(dep.cells_mm)) {
          const cw = w / dep.grid_w, ch = h / dep.grid_h;
          for (let gy = 0; gy < dep.grid_h; gy++) {
            for (let gx = 0; gx < dep.grid_w; gx++) {
              const mm = dep.cells_mm[gy * dep.grid_w + gx];
              const [r, g, b] = depthColor(mm);
              ctx.fillStyle = `rgb(${r},${g},${b})`;
              ctx.fillRect(gx * cw, gy * ch, Math.ceil(cw), Math.ceil(ch));
            }
          }
          ctx.strokeStyle = 'rgba(255,255,255,0.22)';
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(w / 3, 0); ctx.lineTo(w / 3, h);
          ctx.moveTo((2 * w) / 3, 0); ctx.lineTo((2 * w) / 3, h);
          ctx.moveTo(0, h / 3); ctx.lineTo(w, h / 3);
          ctx.moveTo(0, (2 * h) / 3); ctx.lineTo(w, (2 * h) / 3);
          ctx.stroke();
          ctx.font = '600 12px Consolas, monospace';
          ctx.textAlign = 'center';
          for (let r = 0; r < 3; r++) {
            for (let c = 0; c < 3; c++) {
              const val = dep.matrix_3x3_m?.[r]?.[c];
              if (val != null) {
                const tx = ((c + 0.5) * w) / 3, ty = ((r + 0.55) * h) / 3;
                ctx.fillStyle = 'rgba(10,25,28,0.68)';
                ctx.fillRect(tx - 26, ty - 11, 52, 16);
                ctx.fillStyle = val < 0.45 ? '#ff8b7b' : '#eafff6';
                ctx.fillText(val.toFixed(2) + 'm', tx, ty + 1);
              }
            }
          }
        } else {
          ctx.fillStyle = '#9ec3bc';
          ctx.font = '13px system-ui';
          ctx.textAlign = 'center';
          ctx.fillText(showDepth ? '等待对齐深度帧' : '等待 RGB 帧', w / 2, h / 2);
        }
      }
      const sec = Number.isFinite(data.depth_age_s) && data.depth_age_s <= 3 ? (data.depth?.sectors_m || {}) : {};
      setKV([
        ['画面左 / 中 / 右深度（P10）', `${fmt(sec.left)} / ${fmt(sec.center)} / ${fmt(sec.right)} m`],
        ['源分辨率', fresh && frame.source_width && frame.source_height ? `${frame.source_width}×${frame.source_height}` : '—'],
      ]);
      return;
    }

    imgEl.hidden = true;
    canvas.hidden = false;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = '#0d2226';
    ctx.fillRect(0, 0, w, h);

    if (id === 'front_mid360' || id === 'rear_mid360') {
      const mode = entry.lidarMode || '3d';
      topicEl.textContent = mode === 'dual3d' ? '前、后雷达独立点云' : (data.topic || '等待本机话题');
      const ownAge = data.fresh !== undefined || data.polar ? data.age_s : null;
      ageEl.textContent = sampleLabel(ownAge, data.fresh ?? (data.polar && ownAge <= 2.5));

      if (mode !== '2d') {
        if (!entry.pcCam) {
          entry.pcCam = createCamera3D({ az: id === 'rear_mid360' ? 2.42 : -0.66, el: 0.56, dist: 3.95 });
        }
        mountPointCloud3DController(canvasWrap, canvas, entry.pcCam, () => renderPopoverBody(entry));
        const spec = buildMid360CloudSpec({ sensorId: id, mode, frameData: data, snapshot: lastSnapshot });
        renderPointCloud3DScene(canvas, canvasWrap, entry.pcCam, spec, { sensorId: id, mode });
        setKV([
          ['雷达 IP / 外参姿态', `${data.ip} · ${id === 'front_mid360' ? '+40°前倾 XYZ(0.215,0,0.20)m' : '180°后向 XYZ(-0.17,0.11,0.25)m'}`],
          ['回波来源', spec.sourceNote],
          ['显示点 / 最近水平距离', `${spec.points.length} 点 · ${spec.nearestM != null ? fmt(spec.nearestM) + ' m（车体原点）' : '未知'}`],
        ]);
        return;
      }

      disablePointCloud3DController(canvasWrap);
      if (canvas.width !== 324 || canvas.height !== 224) {
        canvas.width = 324;
        canvas.height = 224;
      }
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      const pw = canvas.width, ph = canvas.height;
      ctx.fillStyle = '#0d2226';
      ctx.fillRect(0, 0, pw, ph);
      const cx = pw / 2, cy = ph / 2, maxR = Math.min(pw, ph) * 0.43;
      ctx.strokeStyle = 'rgba(102,223,209,0.18)';
      ctx.lineWidth = 1;
      for (const frac of [0.33, 0.66, 1]) {
        ctx.beginPath(); ctx.arc(cx, cy, maxR * frac, 0, Math.PI * 2); ctx.stroke();
      }
      ctx.beginPath(); ctx.moveTo(cx - maxR, cy); ctx.lineTo(cx + maxR, cy);
      ctx.moveTo(cx, cy - maxR); ctx.lineTo(cx, cy + maxR); ctx.stroke();

      const bins = data.polar?.bins_m || data.fused_scan?.ranges || [];
      const fused = !data.polar?.bins_m && data.fused_scan;
      if (fused) topicEl.textContent = '二维融合扫描 · /scan';
      const n = bins.length;
      let hits = 0, nearest = Infinity;
      const limit = fused ? fused.range_max : data.polar?.range_max_m || 12;
      ctx.fillStyle = fused ? '#63c8cb' : (id === 'front_mid360' ? '#d6fb80' : '#ffb088');
      for (let i = 0; i < n; i++) {
        const d = bins[i];
        if (!Number.isFinite(d) || d < (fused ? fused.range_min : 0.14) ||
            !Number.isFinite(limit) || (fused ? d >= limit : d > limit)) continue;
        hits++;
        if (d < nearest) nearest = d;
        const ang = fused ? fused.angle_min + i * fused.angle_increment : -Math.PI + (i / n) * Math.PI * 2;
        const r = (d / limit) * maxR;
        const px = cx - Math.sin(ang) * r;
        const py = cy - Math.cos(ang) * r;
        ctx.beginPath(); ctx.arc(px, py, 2.2, 0, Math.PI * 2); ctx.fill();
      }
      setKV([
        ['雷达 IP / 安装角', `${data.ip} · ${id === 'front_mid360' ? '+40°前倾' : '180°后向'}`],
        ['投影来源', fused ? '二维融合扫描（来源未区分）' : data.polar ? '本雷达原始点云' : '等待观测'],
        ['外圈距离', n && Number.isFinite(limit) ? fmt(limit, 1) + ' m' : '未知'],
        ['有效方向 / 最近回波', `${hits} 个 · ${Number.isFinite(nearest) ? fmt(nearest) + ' m' : '未知'}`],
      ]);
      return;
    }

    if (id === 'rtk') {
      topicEl.textContent = data.topic || '/rtk/gngga';
      const fresh = data.fresh ?? (Number.isFinite(data.age_s) && data.age_s <= 5);
      const rtk = (fresh && data.rtk) || {};
      const align = ('fresh' in data || fresh ? data.alignment : null) || {};
      ageEl.textContent = sampleLabel(data.age_s, fresh);
      ctx.fillStyle = '#133339';
      ctx.beginPath(); ctx.arc(w / 2, h / 2, 68, 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = '#58e6d9'; ctx.lineWidth = 2; ctx.stroke();
      ctx.fillStyle = '#d6fb80'; ctx.font = '600 16px Consolas, monospace'; ctx.textAlign = 'center';
      ctx.fillText(rtk.quality_label || '等待定位观测', w / 2, h / 2 - 4);
      ctx.fillStyle = '#b9ddd6'; ctx.font = '12px Consolas, monospace';
      ctx.fillText(`卫星 ${rtk.satellites ?? '—'}  HDOP ${fmt(rtk.hdop, 2)}`, w / 2, h / 2 + 20);
      setKV([
        ['双帧融合模式', align.mode || '等待定位状态'],
        ['累计消漂修正', `${fmt(align.drift_correction_m, 3)} m · ${fmt(align.drift_yaw_deg, 1)}°`],
      ]);
      return;
    }

    if (id === 'imu') {
      topicEl.textContent = data.topic || '/imu';
      const fresh = data.fresh ?? (Number.isFinite(data.age_s) && data.age_s <= 1);
      ageEl.textContent = sampleLabel(data.age_s, fresh);
      const imu = (fresh && data.imu) || {};
      const yaw = imu.yaw;
      const cx = w / 2, cy = h / 2;
      ctx.strokeStyle = '#66dfd1'; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(cx, cy, 62, 0, Math.PI * 2); ctx.stroke();
      if (Number.isFinite(yaw)) {
        ctx.save(); ctx.translate(cx, cy); ctx.rotate(-yaw);
        ctx.fillStyle = '#d6fb80';
        ctx.beginPath(); ctx.moveTo(0, -52); ctx.lineTo(-9, -30); ctx.lineTo(9, -30); ctx.closePath(); ctx.fill();
        ctx.restore();
      }
      ctx.fillStyle = '#e7f7f2'; ctx.font = '600 15px Consolas, monospace'; ctx.textAlign = 'center';
      ctx.fillText(Number.isFinite(yaw) ? `YAW ${fmt((yaw * 180) / Math.PI, 1)}°` : '等待 IMU 姿态', cx, cy + 8);
      setKV([
        ['Z 轴角速度', `${fmt(imu.angular_z, 3)} rad/s`],
        ['水平加速度 XY', `${fmt(imu.linear_x)} / ${fmt(imu.linear_y)} m/s²`],
      ]);
      return;
    }

    topicEl.textContent = data.topic || '/lingao/odom';
    const fresh = data.fresh ?? (Number.isFinite(data.age_s) && data.age_s <= 1);
    ageEl.textContent = sampleLabel(data.age_s, fresh);
    const odom = (fresh && data.odom) || {};
    const bat = (Number.isFinite(data.battery_age_s) && data.battery_age_s <= 10 && data.battery) || {};
    ctx.fillStyle = '#e8f8f2'; ctx.font = '600 18px Consolas, monospace'; ctx.textAlign = 'center';
    ctx.fillText(`v = ${fmt(odom.v, 3)} m/s   ω = ${fmt(odom.w, 3)} rad/s`, w / 2, h / 2 - 8);
    ctx.fillStyle = '#8adbc9'; ctx.font = '12.5px system-ui';
    ctx.fillText(fresh && Number.isFinite(data.rate_hz) ? `里程计更新 ${fmt(data.rate_hz, 1)} Hz` : '等待里程计采样', w / 2, h / 2 + 22);
    setKV([
      ['里程计位置 XY', `${fmt(odom.x)} , ${fmt(odom.y)} m`],
      ['电池状态', Number.isFinite(bat.voltage_v) ? `${fmt(bat.voltage_v, 1)} V · ${fmt(bat.percentage, 0)}%` : sampleLabel(data.battery_age_s, false)],
    ]);
  }

  function update(snapshot, {replay = false, writesEnabled, writeBlockReason = ''} = {}) {
    lastSnapshot = snapshot;
    const inferredEnabled = !replay && snapshot?.task_proxy_mode !== 'observe';
    writeState = {
      enabled: typeof writesEnabled === 'boolean' ? writesEnabled : inferredEnabled,
      reason: writeBlockReason || (snapshot?.task_proxy_mode === 'observe'
        ? '当前工作台是只读观测台，未连接任务代理，不能下发任务。'
        : ''),
    };
    const stage = ensure3DStage();
    if (!stage) return;
    if (global.EdgeMonitorAtlas?.refreshExplorationAtlas) {
      global.EdgeMonitorAtlas.refreshExplorationAtlas();
    }
    if (replay !== replayMode) {
      replayMode = replay;
      closeAllPopovers();
      for (const button of document.querySelectorAll('[data-open-sensor], [data-hotspot], #cockpit-open-key2')) {
        button.disabled = replay;
        if (replay) button.setAttribute('aria-describedby', 'history-msg');
        else button.removeAttribute('aria-describedby');
      }
    }

    const ck = snapshot?.cockpit || {};
    const perim = ck.perimeter_m || {};
    const figure = document.getElementById('monitor-color-image');
    const pairedOrig = ck.lidar_color_image;
    const colored = ck.colored_lidar_cloud;
    const hasPaired = Boolean(pairedOrig?.bmp_base64 && colored && pairedOrig.stamp_ns === colored.stamp_ns && pairedOrig.topic === colored.image_topic);
    const liveRgb = ck.rgb_preview?.bmp_base64 ? ck.rgb_preview : null;
    const original = hasPaired ? pairedOrig : liveRgb;
    figure.hidden = !original;
    const image = figure.querySelector('img');
    if (figure.hidden) {
      image.removeAttribute('src');
      delete image.dataset.stamp;
    } else if (image.dataset.stamp !== String(original.stamp_ns || 'live')) {
      image.src = 'data:image/bmp;base64,' + original.bmp_base64;
      image.dataset.stamp = String(original.stamp_ns || 'live');
      image.title = (original.topic || '/camera/camera/color/image_raw') + (original.stamp_ns ? ' · ' + original.stamp_ns + ' ns' : '');
      document.getElementById('monitor-color-image-size').textContent = (original.source_width || original.width) + ' × ' + (original.source_height || original.height);
    }
    const calState = ck.calibration_state;
    const calMeta = ck.calibration || null;
    const sources = ck.active_scan_sources || [];

    const cloudModeEl = document.getElementById('monitor-cloud-mode');
    if (cloudModeEl && !cloudModeManual) {
      const hasTrueColor = Boolean(ck.colored_lidar_cloud?.count > 0 || ck.rgbd_cloud?.count > 0);
      const effCal = calMeta?.state || calState;
      if (hasTrueColor && cloudModeEl.value !== 'rgb') {
        cloudModeEl.value = 'rgb';
      } else if (!hasTrueColor && effCal === 'uncalibrated_nominal' && cloudModeEl.value === 'rgb') {
        cloudModeEl.value = 'height';
      }
    }

    const badge = document.getElementById('map-fusion-badge');
    const badgeText = document.getElementById('map-fusion-text');
    if (badge && badgeText) {
      const effState = calMeta?.state || calState;
      badge.dataset.cal = effState === 'calibrated' ? 'calibrated'
        : effState === 'recalibration_recommended' ? 'recalibration_due' : 'uncalibrated';
      badgeText.textContent = effState === 'calibrated'
        ? (calMeta?.revision ? `已标定 · ${calMeta.revision}` : '融合源报告已标定')
        : effState === 'recalibration_recommended'
          ? `建议复标定 · ${calMeta?.revision || ''}`.trim()
          : effState === 'uncalibrated_nominal' ? '未标定 · 标称外参' : '标定状态待确认';
      badge.title = (calMeta?.notice || '查看融合来源与标定信息') + (sources.length ? ' · ' + sources.join(' + ') : '');
    }

    const calBanner = document.getElementById('monitor-cal-banner');
    const calBannerText = document.getElementById('monitor-cal-banner-text');
    const calBannerBtn = document.getElementById('monitor-cal-banner-action');
    if (calBanner && calBannerText) {
      const hasExternalColor = Boolean(ck.colored_lidar_cloud && !calMeta?.revision && calState === 'uncalibrated_nominal');
      if (!calMeta || hasExternalColor) {
        calBanner.hidden = true;
      } else {
        calBanner.hidden = false;
        const st = calMeta.state === 'recalibration_recommended' ? 'recalibration_due'
          : calMeta.state === 'calibrated' ? (calMeta.rgb_lidar_fused ? 'calibrated' : 'waiting')
          : 'uncalibrated';
        calBanner.dataset.state = st;
        calBannerText.textContent = calMeta.notice || calMeta.short_status || '';
        if (calBannerBtn) {
          calBannerBtn.textContent = st === 'uncalibrated' ? '去标定 / 说明'
            : st === 'recalibration_due' ? '重新标定' : '内外参与复标';
        }
      }
    }

    for (const dir of ['front', 'left', 'right', 'rear']) {
      const cell = document.getElementById('perim-' + dir);
      if (cell) {
        cell.dataset.level = levelForClearance(perim[dir]);
        const b = cell.querySelector('b');
        if (b) b.textContent = Number.isFinite(perim[dir]) ? fmt(perim[dir], 2) + 'm' : '—';
      }
    }

    const hotspots = ck.hotspots || {};
    let freshCount = 0;
    for (const s of SENSORS) {
      const pip = document.getElementById('chip-pip-' + s.id);
      if (!pip) continue;
      const stream = hotspots[s.id] || {};
      const cloudFresh = s.id === 'd435' && (stream.cloud_fresh === true || ck.rgbd_cloud?.count > 0);
      const fresh = stream.fresh === true || cloudFresh;
      if (fresh) freshCount++;
      pip.className = 'chip-pip' + (fresh ? ' live' : '');
      pip.parentElement.querySelector('.chip-status').textContent =
        cloudFresh && !stream.rgb_fresh && !stream.depth_fresh ? '点云有新帧' : fresh ? '新鲜' : '无新帧';
    }
    document.getElementById('monitor-stream-count').textContent = freshCount + ' / ' + SENSORS.length + ' 有新帧';

    for (const ent of openPopovers.values()) {
      if (!ent.livePoll) renderInfoPopoverBody(ent);
    }

    if (cam.mode === '3d') {
      draw3DScene();
    }
  }

  function getSceneStats() {
    return {
      mode: cam.mode,
      preset: cam.preset,
      dragMode: cam.dragMode,
      az: Number(cam.az.toFixed(3)),
      el: Number(cam.el.toFixed(3)),
      dist: Number(cam.dist.toFixed(2)),
      pan: [Number(cam.panX.toFixed(2)), Number(cam.panY.toFixed(2)), Number((cam.panZ || 0).toFixed(2))],
      rawLidarCam: {
        dragMode: rawLidarCam.dragMode,
        az: Number(rawLidarCam.az.toFixed(3)),
        el: Number(rawLidarCam.el.toFixed(3)),
        dist: Number(rawLidarCam.dist.toFixed(2)),
        pan: [Number(rawLidarCam.panX.toFixed(2)), Number(rawLidarCam.panY.toFixed(2)), Number((rawLidarCam.panZ || 0).toFixed(2))],
      },
      voxelCount: sceneState.voxelCount,
      cloudCount: sceneState.cloudCount,
      rgbCount: sceneState.rgbCount,
      lidarRgbCount: sceneState.lidarRgbCount || 0,
      visiblePinCount: sceneState.visiblePinCount,
      pickTargetCount: sceneState.pickTargets.length,
      openPopovers: [...openPopovers.keys()],
    };
  }

  global.EdgeCockpit = {
    update,
    setCalibrationCorridor,
    setPreviewRoute,
    resolvePlannedPaths,
    openSensorPopover,
    openInfoPopover,
    closeSensorPopover,
    closeAllPopovers,
    setViewMode,
    setCameraPreset,
    setMapDragMode,
    pickScreenPoint,
    getSceneStats,
    renderRawLidar3D,
    createCamera3D,
    resetCamera3D,
    computeCamera3DBasis,
    orbitCamera3D,
    panCamera3D,
    zoomCamera3D,
    projectPoint3D,
    decodePoints3DBase64,
    buildMid360CloudSpec,
    registeredRgbdPoints: registeredPoints,
    buildVoxelList,
    localPointColor,
    evaluateGroundPointTask,
  };
})(typeof globalThis !== 'undefined' ? globalThis : window);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.cockpit', window.EdgeCockpit);
