'use strict';

(function (root) {
  const BOARD_MARKERS_CW = [1, 2, 4, 3];
  const SIGNS = [[-1, -1], [1, -1], [1, 1], [-1, 1]];

  function decodeBase64Bytes(b64) {
    if (!b64 || typeof b64 !== 'string') return new Uint8Array(0);
    if (typeof atob === 'function') {
      const bin = atob(b64);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
      return out;
    }
    if (typeof Buffer !== 'undefined') {
      return new Uint8Array(Buffer.from(b64, 'base64'));
    }
    return new Uint8Array(0);
  }

  function decodeRawCloud(lidarPayload) {
    if (!lidarPayload || !lidarPayload.xyz_mm_b64) {
      return { count: 0, xyz: new Float32Array(0), intensity: new Uint8Array(0), tag: new Uint8Array(0) };
    }
    const raw = decodeBase64Bytes(lidarPayload.xyz_mm_b64);
    const count = Math.floor(raw.byteLength / 6);
    const dv = new DataView(raw.buffer, raw.byteOffset, count * 6);
    const xyz = new Float32Array(count * 3);
    for (let i = 0; i < count; i += 1) {
      const o = i * 6;
      xyz[i * 3] = dv.getInt16(o, true) * 0.001;
      xyz[i * 3 + 1] = dv.getInt16(o + 2, true) * 0.001;
      xyz[i * 3 + 2] = dv.getInt16(o + 4, true) * 0.001;
    }
    const intensity = decodeBase64Bytes(lidarPayload.intensity_u8_b64);
    const tag = decodeBase64Bytes(lidarPayload.tag_u8_b64);
    return { count, xyz, intensity, tag };
  }

  function transformTo3x4(t, q) {
    const x = q[0], y = q[1], z = q[2], w = q[3];
    const n = Math.hypot(x, y, z, w) || 1;
    const qx = x / n, qy = y / n, qz = z / n, qw = w / n;
    return [
      [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw), t[0]],
      [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw), t[1]],
      [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy), t[2]],
    ];
  }

  function transformPointByMatrix(pt, m) {
    return [
      m[0][0] * pt[0] + m[0][1] * pt[1] + m[0][2] * pt[2] + m[0][3],
      m[1][0] * pt[0] + m[1][1] * pt[1] + m[1][2] * pt[2] + m[1][3],
      m[2][0] * pt[0] + m[2][1] * pt[1] + m[2][2] * pt[2] + m[2][3],
    ];
  }

  function projectLidarPointToCamera(ptLidar, tfCamFromLidar, intrinsics) {
    if (!ptLidar || !tfCamFromLidar?.matrix_3x4 || !intrinsics) return null;
    const pCam = transformPointByMatrix(ptLidar, tfCamFromLidar.matrix_3x4);
    const zc = pCam[2];
    if (!Number.isFinite(zc) || zc <= 0.08) return null;
    let x = pCam[0] / zc;
    let y = pCam[1] / zc;
    const d = Array.isArray(intrinsics.d) ? intrinsics.d : [];
    if (d.length >= 4 && Math.abs(x) < 4.0 && Math.abs(y) < 4.0) {
      const k1 = Number(d[0] || 0), k2 = Number(d[1] || 0), p1 = Number(d[2] || 0), p2 = Number(d[3] || 0), k3 = Number(d[4] || 0);
      const r2 = x * x + y * y;
      const radial = 1 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
      const dx = 2 * p1 * x * y + p2 * (r2 + 2 * x * x);
      const dy = p1 * (r2 + 2 * y * y) + 2 * p2 * x * y;
      x = x * radial + dx;
      y = y * radial + dy;
    }
    const u = intrinsics.fx * x + intrinsics.cx;
    const v = intrinsics.fy * y + intrinsics.cy;
    const w = intrinsics.width || 640;
    const h = intrinsics.height || 480;
    return { u, v, zCam: zc, inBounds: u >= 0 && u < w && v >= 0 && v < h };
  }

  function matrixToRpyDeg(m) {
    if (!Array.isArray(m) || m.length < 3) return [0, 0, 0];
    const sy = Math.hypot(m[0][0], m[1][0]);
    let roll, pitch, yaw;
    if (sy > 1e-6) {
      roll = Math.atan2(m[2][1], m[2][2]);
      pitch = Math.atan2(-m[2][0], sy);
      yaw = Math.atan2(m[1][0], m[0][0]);
    } else {
      roll = Math.atan2(-m[1][2], m[1][1]);
      pitch = Math.atan2(-m[2][0], sy);
      yaw = 0;
    }
    const deg = 180 / Math.PI;
    return [roll * deg, pitch * deg, yaw * deg];
  }

  function formatExtrinsicReceipt(tf) {
    if (!tf || !Array.isArray(tf.translation_m) || !Array.isArray(tf.matrix_3x4)) return null;
    const [tx, ty, tz] = tf.translation_m;
    const [r, p, y] = matrixToRpyDeg(tf.matrix_3x4);
    return {
      txMm: Number((tx * 1000).toFixed(2)),
      tyMm: Number((ty * 1000).toFixed(2)),
      tzMm: Number((tz * 1000).toFixed(2)),
      rollDeg: Number(r.toFixed(3)),
      pitchDeg: Number(p.toFixed(3)),
      yawDeg: Number(y.toFixed(3)),
      qXyzw: (tf.rotation_xyzw || []).map(v => Number(Number(v).toFixed(6))),
      direction: tf.direction || `${tf.child_frame} -> ${tf.parent_frame}`,
    };
  }

  function measuredPartialHoleCount(lidar) {
    const board = lidar?.lidar_board;
    const count = board?.observed_hole_count;
    const partial = board?.partial_holes;
    if (lidar?.available !== true || board?.detected !== false ||
        (count !== 2 && count !== 3) || partial?.usage !== 'view_planning_only') return 0;
    const centers = partial.centers_m;
    return Array.isArray(centers) && centers.length === count &&
      centers.every(point => Array.isArray(point) && point.length === 3 && point.every(Number.isFinite)) ? count : 0;
  }

  function formatLidarHoleStatus(lidar) {
    const board = lidar?.lidar_board;
    if (lidar?.available && board?.detected && board.holes_m?.length === 4) {
      return Number.isFinite(board.plane_rms_m)
        ? `四孔已锁定 · 平面 RMS ${(board.plane_rms_m * 1000).toFixed(2)} mm` : '四孔已锁定';
    }
    const count = measuredPartialHoleCount(lidar);
    return count ? `实测 ${count}/4 个孔心 · 仅供取景` : '等待完整四孔观测';
  }

  function diagnoseDualSensorAlignment(live, extrinsicContext) {
    const cam = live?.camera || {};
    const lid = live?.lidar || {};
    const camReady = Boolean(cam.available && cam.board_plane && Array.isArray(cam.marker_ids) && cam.marker_ids.length === 4);
    const camPartial = !camReady && Array.isArray(cam.marker_ids) && cam.marker_ids.length > 0;
    const lidBoard = lid.lidar_board || {};
    const lidReady = Boolean(lid.available && lidBoard.detected && Array.isArray(lidBoard.holes_m) && lidBoard.holes_m.length === 4);

    if (!cam.available && !lid.available) {
      return {
        tone: 'err',
        badge: '等待传感器流',
        title: '尚未收到前向相机与前向雷达原始信号',
        detail: '请检查 RealSense D435 与 Livox MID-360（192.168.123.210）是否已上电发布原始话题。',
      };
    }

    if (camReady && lidReady) {
      const distCam = Math.hypot(...(cam.board_plane.center_m || [0, 0, 2.5]));
      const skewTxt = typeof live?.skew_ms === 'number' ? `，同步差 ${live.skew_ms.toFixed(1)} ms` : '';
      return {
        tone: 'ok',
        badge: '双传感器共视就绪',
        title: `D435（4 角码，重投影 ${Number(cam.board_plane.reprojection_rms_px || 0).toFixed(2)} px）与前 MID-360（4 圆孔，平面 RMS ${(Number(lidBoard.plane_rms_m || 0) * 1000).toFixed(2)} mm）同步观测`,
        detail: `板心距相机约 ${distCam.toFixed(2)} m${skewTxt}。可直接“启动自主标定”，或在当前任务中自动推进采样与换位。`,
      };
    }

    if (lidReady && !camReady) {
      const mount = extrinsicContext?.nominal_prior?.lidar_mount_base;
      let azDeg = null;
      let rangeM = Math.hypot(...(lidBoard.center_m || [2, 0, 1]));
      if (mount?.translation_m && mount?.rotation_xyzw) {
        const mBase = transformTo3x4(mount.translation_m, mount.rotation_xyzw);
        const pBase = transformPointByMatrix(lidBoard.center_m, mBase);
        azDeg = Math.atan2(pBase[1], Math.max(0.05, pBase[0])) * (180 / Math.PI);
        rangeM = Math.hypot(pBase[0], pBase[1]);
      } else if (extrinsicContext?.nominal_prior?.matrix_3x4) {
        const pCam = transformPointByMatrix(lidBoard.center_m, extrinsicContext.nominal_prior.matrix_3x4);
        azDeg = Math.atan2(-pCam[0], Math.max(0.05, pCam[2])) * (180 / Math.PI);
        rangeM = Math.hypot(pCam[0], pCam[2]);
      }
      const absAz = azDeg !== null ? Math.abs(azDeg).toFixed(1) : '?';
      let directionHint = '请微调车头朝向或检查室内照明避免逆光/过暗。';
      if (azDeg !== null && azDeg > 4.0) {
        directionHint = `靶板当前位于车头左前方约 +${absAz}°（水平距 ${rangeM.toFixed(2)} m），超出 D435 水平视场左边界；请将车头左转约 ${Math.round(azDeg)}° 或把板向车头正前方移动。`;
      } else if (azDeg !== null && azDeg < -4.0) {
        directionHint = `靶板当前位于车头右前方约 -${absAz}°（水平距 ${rangeM.toFixed(2)} m），超出 D435 水平视场右边界；请将车头右转约 ${Math.round(Math.abs(azDeg))}° 或把板向车头正前方移动。`;
      } else if (camPartial) {
        directionHint = `相机当前仅看到 ${cam.marker_ids.length}/4 个角码（ID ${cam.marker_ids.join(',')}），请微调板面/照明使四个角码全部入镜。`;
      }
      return {
        tone: 'warn',
        badge: '前雷达已检出四孔 · 等待相机共视',
        title: `前向原始雷达已在 ${rangeM.toFixed(2)} m 处检出四孔（RMS ${(Number(lidBoard.plane_rms_m || 0) * 1000).toFixed(2)} mm），D435 尚未集齐 4 角码`,
        detail: directionHint,
      };
    }

    const measuredCount = measuredPartialHoleCount(lid);
    if (measuredCount) {
      return {
        tone: 'warn',
        badge: `前雷达实测 ${measuredCount}/4 个孔心`,
        title: camReady ? 'D435 已识别四个角码，前雷达仍在累积孔缘' : '前雷达已观测到部分孔缘，相机仍在等待完整角码',
        detail: '这些孔心仅供取景。标定采样需在同一静止窗口独立测得全部四个孔心。',
      };
    }

    if (camReady && !lidReady) {
      const c = cam.board_plane.center_m || [0, 0, 2.5];
      const dist = Math.hypot(c[0], c[1], c[2]);
      return {
        tone: 'warn',
        badge: '相机已见 4 角码 · 雷达待检四孔',
        title: `D435 已识别 4 角码（距相机 ${dist.toFixed(2)} m），前向原始雷达暂未收敛出完整四孔`,
        detail: '请确认四孔背后至少留空 0.5 m 无墙面/杂物遮挡，靶板距前雷达 1.4–3.6 m，且保持静止 1 秒让非重复扫描填充孔缘。',
      };
    }

    return {
      tone: 'warn',
      badge: '等待四孔靶板进入双传感器正前方',
      title: '相机与前向原始雷达均未同时锁定完整 1400×1000 mm 四孔靶板',
      detail: '请将四孔标定板竖直摆放在车头正前方 1.6–3.0 m 处（四孔后方留空 ≥ 0.5 m，避免反光或逆光），使青色相机视锥与黄色雷达视场共同覆盖整块板。',
    };
  }

  const byId = id => (typeof document !== 'undefined' ? document.getElementById(id) : null);
  const DEFAULT_CAM3D = () => ({ az: Math.PI, el: 0.42, dist: 3.1, target: [1.5, 0.0, 0.35] });
  const state = {
    data: null,
    projMode: 'auto',
    cloudColor: 'board',
    cam3d: DEFAULT_CAM3D(),
    drag: null,
    timer: null,
    wired: false,
    inflight: false,
    verificationReceipt: null,
    copyTimer: null,
  };

  function buildCameraBasis(cam3d) {
    const { az, el, dist, target } = cam3d;
    const ca = Math.cos(az), sa = Math.sin(az), ce = Math.cos(el), se = Math.sin(el);
    const camPos = [target[0] + dist * ce * ca, target[1] + dist * ce * sa, target[2] + dist * se];
    const fwd = [target[0] - camPos[0], target[1] - camPos[1], target[2] - camPos[2]];
    const fn = Math.hypot(...fwd) || 1;
    const f = fwd.map(v => v / fn);
    // ROS FLU right-handed basis: screen right = f x worldUp(0,0,1) = (f.y, -f.x, 0)
    const rxRaw = [f[1], -f[0], 0];
    const rn = Math.hypot(...rxRaw) || 1;
    const right = rxRaw.map(v => v / rn);
    // screen up = right x f (points toward +Z)
    const up = [
      right[1] * f[2] - right[2] * f[1],
      right[2] * f[0] - right[0] * f[2],
      right[0] * f[1] - right[1] * f[0],
    ];
    return { camPos, f, right, up };
  }

  function setBadgeTone(el, tone) {
    if (!el) return;
    el.classList.remove('ok', 'warn', 'err');
    if (tone === 'ok' || tone === 'warn' || tone === 'err') {
      el.classList.add(tone);
    }
  }

  async function fetchJson(url, opts) {
    const res = await fetch(url, opts);
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || body.message || `HTTP ${res.status}`);
    return body;
  }

  function selectExtrinsicForProjection(extCtx) {
    if (!extCtx || state.projMode === 'off') return { label: '关闭', tf: null };
    if (state.projMode === 'nominal') return { label: '标称安装先验', tf: extCtx.nominal_prior || null };
    if (extCtx.verified) return { label: `已验证外参 (${extCtx.verified_revision || 'verified'})`, tf: extCtx.verified };
    if (extCtx.candidate) return { label: '当前候选拟合外参', tf: extCtx.candidate };
    if (extCtx.nominal_prior) return { label: '标称先验 (未标定)', tf: extCtx.nominal_prior };
    return { label: '无可用变换', tf: null };
  }

  function drawCircle3dProjected(ctx, centerLidar, normalLidar, radiusM, projectFn, color, lw) {
    const n = normalLidar || [0, 0, 1];
    const up = Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
    let u = [n[1] * up[2] - n[2] * up[1], n[2] * up[0] - n[0] * up[2], n[0] * up[1] - n[1] * up[0]];
    const un = Math.hypot(...u) || 1;
    u = u.map(v => v / un);
    const v = [n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0]];
    ctx.beginPath();
    let started = false;
    for (let i = 0; i <= 32; i += 1) {
      const a = (i / 32) * Math.PI * 2;
      const ca = Math.cos(a), sa = Math.sin(a);
      const pt = [
        centerLidar[0] + radiusM * (ca * u[0] + sa * v[0]),
        centerLidar[1] + radiusM * (ca * u[1] + sa * v[1]),
        centerLidar[2] + radiusM * (ca * u[2] + sa * v[2]),
      ];
      const sp = projectFn(pt);
      if (!sp) { started = false; continue; }
      if (!started) { ctx.moveTo(sp.x, sp.y); started = true; }
      else ctx.lineTo(sp.x, sp.y);
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    ctx.stroke();
  }

  const rgbImageEl = typeof Image !== 'undefined' ? new Image() : null;
  let rgbLastSrc = '';
  if (rgbImageEl) {
    rgbImageEl.onload = () => {
      if (state.data) renderRgbPane(state.data);
    };
  }

  function renderRgbPane(data) {
    const canvas = byId('studio-rgb-canvas');
    if (!canvas) return;
    const empty = byId('rgb-empty');
    const ctx = canvas.getContext('2d');
    const cam = data?.live?.camera || {};
    const extCtx = data?.extrinsic_context || {};
    const intr = cam.intrinsics;

    const rgbMeta = byId('rgb-meta');
    if (rgbMeta) {
      rgbMeta.textContent = cam.available
        ? `${cam.source_width}×${cam.source_height} raw · age ${cam.age_ms} ms · 角码 ${cam.marker_ids?.length || 0}/4`
        : `相机暂未就绪 (${cam.condition || 'waiting'})`;
    }

    if (!cam.available || !cam.jpeg || !rgbImageEl) {
      if (empty) empty.hidden = false;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      return;
    }
    if (empty) empty.hidden = true;
    const src = 'data:image/jpeg;base64,' + cam.jpeg;
    if (rgbLastSrc !== src) {
      rgbLastSrc = src;
      rgbImageEl.src = src;
    }
    if (!rgbImageEl.complete || !rgbImageEl.naturalWidth) return;

    const w = cam.source_width || canvas.width;
    const h = cam.source_height || canvas.height;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    ctx.drawImage(rgbImageEl, 0, 0, w, h);

    // 1. Draw ArUco markers and PnP holes
    const cornersMap = cam.marker_corners_px || {};
    for (const [mid, pts] of Object.entries(cornersMap)) {
      if (!Array.isArray(pts) || pts.length < 4) continue;
      ctx.beginPath();
      pts.forEach((p, idx) => idx === 0 ? ctx.moveTo(p[0], p[1]) : ctx.lineTo(p[0], p[1]));
      ctx.closePath();
      ctx.strokeStyle = '#4ade80';
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.fillStyle = '#bbf7d0';
      ctx.font = 'bold 13px monospace';
      ctx.fillText(`ID ${mid}`, Math.max(4, pts[0][0]), Math.max(14, pts[0][1] - 4));
    }

    const camPlane = cam.board_plane || cam.planning_plane;
    const camHoles = camPlane?.holes_m || camPlane?.projective_hole_centers_m;
    if (Array.isArray(camHoles) && intr) {
      const idTf = { matrix_3x4: [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]] };
      for (const h3 of camHoles) {
        const px = projectLidarPointToCamera(h3, idTf, intr);
        if (!px) continue;
        ctx.beginPath();
        ctx.arc(px.u, px.v, 5, 0, Math.PI * 2);
        ctx.strokeStyle = '#22c55e';
        ctx.lineWidth = 2;
        ctx.stroke();
      }
    }

    // 2. Project raw LiDAR points + LiDAR fitted 4-hole rings onto RGB using active/nominal transform
    const chosen = selectExtrinsicForProjection(extCtx);
    const lid = data?.live?.lidar || {};
    const lidBoard = lid.lidar_board || {};
    const summaryEl = byId('rgb-overlay-summary');
    if (chosen.tf && intr && lid.cloud) {
      const decoded = decodeRawCloud(lid.cloud);
      const bc = lidBoard.detected ? lidBoard.center_m : null;
      const step = Math.max(1, Math.floor(decoded.count / 1800));
      for (let i = 0; i < decoded.count; i += step) {
        const x = decoded.xyz[i * 3], y = decoded.xyz[i * 3 + 1], z = decoded.xyz[i * 3 + 2];
        const nearBoard = bc && Math.hypot(x - bc[0], y - bc[1], z - bc[2]) <= 0.85;
        const proj = projectLidarPointToCamera([x, y, z], chosen.tf, intr);
        if (!proj || !proj.inBounds) continue;
        ctx.fillStyle = nearBoard ? 'rgba(251, 146, 60, 0.92)' : 'rgba(56, 189, 248, 0.35)';
        ctx.fillRect(proj.u - (nearBoard ? 1.5 : 1), proj.v - (nearBoard ? 1.5 : 1), nearBoard ? 3 : 2, nearBoard ? 3 : 2);
      }
      if (lidBoard.detected && Array.isArray(lidBoard.holes_m)) {
        const proj3d = p => {
          const r = projectLidarPointToCamera(p, chosen.tf, intr);
          return r ? { x: r.u, y: r.v } : null;
        };
        for (const hole of lidBoard.holes_m) {
          drawCircle3dProjected(ctx, hole, lidBoard.normal, 0.12, proj3d, '#f97316', 2.4);
          const hp = proj3d(hole);
          if (hp) {
            ctx.beginPath();
            ctx.arc(hp.x, hp.y, 3.5, 0, Math.PI * 2);
            ctx.fillStyle = '#fb923c';
            ctx.fill();
          }
        }
      }
      if (summaryEl) {
        summaryEl.textContent = `重投影来源：${chosen.label} · 绿圈为相机 PnP 孔位，橙环/橙点为前向原始雷达四孔与靶板点云投影`;
      }
    } else if (summaryEl) {
      summaryEl.textContent = '仅显示 D435 原始角码与 PnP 孔位（重投影已关闭或外参/内参尚未就绪）';
    }
  }

  function renderLidarPane(data) {
    const canvas = byId('studio-lidar-canvas');
    if (!canvas) return;
    const empty = byId('lidar-empty');
    const ctx = canvas.getContext('2d');
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(480, Math.round(rect.width || canvas.width));
    const h = Math.max(360, Math.round(rect.height || canvas.height));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }

    ctx.fillStyle = '#11292d';
    ctx.fillRect(0, 0, w, h);

    const lid = data?.live?.lidar || {};
    const extCtx = data?.extrinsic_context || {};
    const nom = extCtx.nominal_prior || {};
    const lidarBase = nom.lidar_mount_base
      ? transformTo3x4(nom.lidar_mount_base.translation_m, nom.lidar_mount_base.rotation_xyzw)
      : transformTo3x4([0.215, 0, 0.2], [0, 0.3418, 0, 0.93986]);
    const camBase = nom.camera_mount_base
      ? transformTo3x4(nom.camera_mount_base.translation_m, nom.camera_mount_base.rotation_xyzw)
      : transformTo3x4([0.17, 0, 0.4], [-0.5, 0.5, -0.5, 0.5]);

    const lidarMeta = byId('lidar-meta');
    if (lidarMeta) {
      lidarMeta.textContent = lid.available
        ? `RAW 单帧 ${lid.raw_frame_points} pts · 窗内 ${lid.pooled_frames} 帧共 ${lid.pooled_raw_points} 原始点 · ${formatLidarHoleStatus(lid)}`
        : `前向雷达暂未就绪 (${lid.condition || 'waiting'})`;
    }

    if (!lid.available || !lid.cloud?.count) {
      if (empty) empty.hidden = false;
      return;
    }
    if (empty) empty.hidden = true;

    const { camPos, f, right, up } = buildCameraBasis(state.cam3d);
    const focal = Math.min(w, h) * 0.92;

    const proj = ptBase => {
      const d = [ptBase[0] - camPos[0], ptBase[1] - camPos[1], ptBase[2] - camPos[2]];
      const cz = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
      if (cz <= 0.12) return null;
      const cx = d[0] * right[0] + d[1] * right[1] + d[2] * right[2];
      const cy = d[0] * up[0] + d[1] * up[1] + d[2] * up[2];
      return { x: w / 2 + (cx / cz) * focal, y: h / 2 - (cy / cz) * focal, z: cz };
    };

    const drawSeg = (a, b, color, lw = 1) => {
      const pa = proj(a), pb = proj(b);
      if (!pa || !pb) return;
      ctx.beginPath();
      ctx.moveTo(pa.x, pa.y);
      ctx.lineTo(pb.x, pb.y);
      ctx.strokeStyle = color;
      ctx.lineWidth = lw;
      ctx.stroke();
    };

    // Ground grid (z = 0 in base_link)
    for (let g = -2; g <= 5; g += 1) {
      drawSeg([g, -2.5, 0], [g, 2.5, 0], 'rgba(196, 216, 210, 0.14)', 1);
    }
    for (let gy = -2; gy <= 2; gy += 1) {
      drawSeg([-1, gy, 0], [5, gy, 0], 'rgba(196, 216, 210, 0.14)', 1);
    }
    // Robot chassis footprint + forward nose chevron + FLU axes (+X forward, +Y left)
    const box = [[-0.23, -0.17, 0.02], [0.23, -0.17, 0.02], [0.23, 0.17, 0.02], [-0.23, 0.17, 0.02]];
    for (let i = 0; i < 4; i += 1) drawSeg(box[i], box[(i + 1) % 4], '#94b8b0', 2);
    drawSeg([0.23, -0.11, 0.03], [0.34, 0, 0.03], '#4ade80', 2.2);
    drawSeg([0.23, 0.11, 0.03], [0.34, 0, 0.03], '#4ade80', 2.2);
    drawSeg([0, 0, 0.04], [0.55, 0, 0.04], '#ef4444', 2.2);
    drawSeg([0, 0, 0.04], [0, 0.35, 0.04], '#22c55e', 2.2);

    // D435 RGB FOV pyramid in base_link
    const intr = data?.live?.camera?.intrinsics;
    const txHalf = intr ? (intr.width / (2 * intr.fx)) : 0.56;
    const tyHalf = intr ? (intr.height / (2 * intr.fy)) : 0.42;
    const fDepth = 3.2;
    const camOrigin = transformPointByMatrix([0, 0, 0], camBase);
    const fCorners = SIGNS.map(([sx, sy]) =>
      transformPointByMatrix([sx * txHalf * fDepth, sy * tyHalf * fDepth, fDepth], camBase)
    );
    fCorners.forEach(c => drawSeg(camOrigin, c, 'rgba(56, 189, 248, 0.6)', 1.4));
    for (let i = 0; i < 4; i += 1) drawSeg(fCorners[i], fCorners[(i + 1) % 4], 'rgba(56, 189, 248, 0.48)', 1.2);

    // Front Mid-360 elevation cone outlines (-7 deg / +52 deg vertical envelope at yaw +-45 deg)
    const lidOrigin = transformPointByMatrix([0, 0, 0], lidarBase);
    for (const elDeg of [-7, 52]) {
      const er = elDeg * Math.PI / 180;
      const rCone = 3.2;
      const pL = transformPointByMatrix([rCone * Math.cos(er) * Math.cos(0.75), rCone * Math.cos(er) * Math.sin(0.75), rCone * Math.sin(er)], lidarBase);
      const pR = transformPointByMatrix([rCone * Math.cos(er) * Math.cos(-0.75), rCone * Math.cos(er) * Math.sin(-0.75), rCone * Math.sin(er)], lidarBase);
      drawSeg(lidOrigin, pL, 'rgba(250, 204, 21, 0.42)', 1.1);
      drawSeg(lidOrigin, pR, 'rgba(250, 204, 21, 0.42)', 1.1);
    }

    // Raw points transformed into base_link
    const decoded = decodeRawCloud(lid.cloud);
    const lb = lid.lidar_board || {};
    const bc = lb.detected ? lb.center_m : null;
    for (let i = 0; i < decoded.count; i += 1) {
      const lx = decoded.xyz[i * 3], ly = decoded.xyz[i * 3 + 1], lz = decoded.xyz[i * 3 + 2];
      const pb = transformPointByMatrix([lx, ly, lz], lidarBase);
      const sp = proj(pb);
      if (!sp) continue;
      let fill = '#8aa8a2';
      let sz = 1.6;
      if (state.cloudColor === 'intensity') {
        const v = decoded.intensity[i] || 0;
        const c = Math.min(255, Math.max(55, v * 2));
        fill = `rgb(${c}, ${Math.min(255, c + 35)}, 255)`;
        sz = 1.9;
      } else if (state.cloudColor === 'tag') {
        const tg = decoded.tag[i] || 0;
        fill = (tg & 0x3f) !== 0 ? '#f59e0b' : '#38bdf8';
        sz = (tg & 0x3f) !== 0 ? 2.4 : 1.7;
      } else if (bc && Math.hypot(lx - bc[0], ly - bc[1], lz - bc[2]) <= 0.85) {
        fill = '#fb923c';
        sz = 2.5;
      }
      ctx.fillStyle = fill;
      ctx.fillRect(sp.x, sp.y, sz, sz);
    }

    // Highlight fitted 4 holes in 3D base_link
    if (lb.detected && Array.isArray(lb.holes_m)) {
      const nL = lb.normal || [1, 0, 0];
      const nB = [
        lidarBase[0][0] * nL[0] + lidarBase[0][1] * nL[1] + lidarBase[0][2] * nL[2],
        lidarBase[1][0] * nL[0] + lidarBase[1][1] * nL[1] + lidarBase[1][2] * nL[2],
        lidarBase[2][0] * nL[0] + lidarBase[2][1] * nL[1] + lidarBase[2][2] * nL[2],
      ];
      for (const hL of lb.holes_m) {
        const hB = transformPointByMatrix(hL, lidarBase);
        drawCircle3dProjected(ctx, hB, nB, 0.12, proj, '#4ade80', 2.4);
      }
    }

    // Planned joint-FOV candidate trajectory (from view_plan)
    const opts = data?.status?.capture_feedback?.view_plan?.view_options || [];
    const chosenGoal = opts[0]?.base_xy_yaw;
    if (Array.isArray(chosenGoal) && chosenGoal.length >= 2) {
      drawSeg([0, 0, 0.05], [chosenGoal[0], chosenGoal[1], 0.05], '#22d3ee', 2.5);
    }
  }

  const hasMetric = value => Number.isFinite(value) && value >= 0;

  async function frontValidation(data) {
    const ext = data?.extrinsic_context;
    if (!ext?.verified) return {};
    const summary = ext.verified_validation || {};
    if ([summary.rms_hole_error_m, summary.max_hole_error_m, summary.max_angle_deg].every(hasMetric)) return summary;
    const status = data.status;
    if (status?.state !== 'VERIFIED' || !status.task_id || !status.revision ||
        !status.calibration_revision || status.calibration_revision !== ext.verified_revision) return summary;

    const key = JSON.stringify([status.task_id, status.revision, ext.verified_revision]);
    let receipt = state.verificationReceipt;
    if (receipt?.key !== key) {
      receipt = {key, validation: null, retryAt: 0};
      state.verificationReceipt = receipt;
    }
    if (!receipt.validation && Date.now() >= receipt.retryAt) {
      receipt.retryAt = Date.now() + 15000;
      try {
        const task = await fetchJson('/agent/tasks?id=' + encodeURIComponent(status.task_id),
          {signal: root.AbortSignal?.timeout?.(5000)});
        if (task.id === status.task_id && task.state === 'SUCCEEDED' && Array.isArray(task.steps)) {
          const step = task.steps.find(s => s?.tool === 'verify_sensor_extrinsics' && s.status === 'SUCCEEDED' &&
            s.evidence?.verified === true && s.evidence.revision === status.revision &&
            s.evidence.calibration_revision === ext.verified_revision);
          receipt.validation = step?.evidence.transforms?.front?.validation;
        }
      } catch { /* The live workbench remains available while the task receipt is offline. */ }
    }
    return receipt.validation || summary;
  }

  function renderAuditAndCards(data, val) {
    const raw = data?.live?.raw_audit || {};
    const cam = data?.live?.camera || {};
    const lid = data?.live?.lidar || {};
    const extCtx = data?.extrinsic_context || {};
    const diag = diagnoseDualSensorAlignment(data?.live, extCtx);

    const isRawOk = raw.filtering_applied === false && raw.lidar_topic && !String(raw.lidar_topic).includes('filtered');
    const badge = byId('studio-raw-badge');
    if (badge) {
      badge.textContent = isRawOk ? 'RAW 未滤波点云已锁定' : '警告：非原始点云';
      setBadgeTone(badge, isRawOk ? 'ok' : 'err');
    }
    const alignBadge = byId('studio-align-badge');
    if (alignBadge) {
      alignBadge.textContent = diag.badge;
      setBadgeTone(alignBadge, diag.tone);
    }
    const alignDetail = byId('studio-align-detail');
    if (alignDetail) {
      const source = data?.live?.method_provenance;
      const guidance = lid.available === true && source?.scope === 'observer_preview_only'
        && source.formal_measurement === false && source.shared_method_identity_verified === false
        && typeof source.guidance === 'string' ? source.guidance.trim() : '';
      alignDetail.textContent = [`${diag.title} — ${diag.detail}`, guidance].filter(Boolean).join(' ');
    }
    const chip = byId('audit-chip');
    if (chip) {
      chip.textContent = isRawOk ? 'PASS · 无体素/Tag 删点' : 'CHECK';
      setBadgeTone(chip, isRawOk ? 'ok' : 'err');
    }

    const intr = cam.intrinsics;
    const nzRatio = typeof lid.tag_nonzero_ratio === 'number' ? `${(lid.tag_nonzero_ratio * 100).toFixed(1)}% (${lid.tag_nonzero_count})` : '—';
    const skewTxt = typeof data?.live?.skew_ms === 'number' ? `${data.live.skew_ms.toFixed(2)} ms (容限 ${data.live.max_skew_ms} ms)` : '—';
    const auditRows = [
      ['前向雷达话题', raw.lidar_topic || '—'],
      ['点云滤波状态', raw.filtering_applied === false ? 'FALSE（100% 原始驱动点云）' : String(raw.filtering_applied)],
      ['雷达线缆 / 语义坐标系', `${raw.wire_frame || raw.lidar_frame || '—'} → ${raw.lidar_frame || 'front_mid360'}`],
      ['多回波/边缘保留 (tag!=0)', nzRatio],
      ['前视相机话题 / 几何', `${raw.camera_topic || '—'} (${raw.image_geometry || 'raw'})`],
      ['相机内参 (fx, fy, cx, cy)', intr ? `${intr.fx.toFixed(1)}, ${intr.fy.toFixed(1)}, ${intr.cx.toFixed(1)}, ${intr.cy.toFixed(1)}` : '—'],
      ['硬件时间同步偏差', skewTxt],
    ];
    const auditDl = byId('audit-dl');
    if (auditDl) {
      auditDl.innerHTML = auditRows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');
    }

    // Extrinsic receipt
    const activeTf = extCtx.verified || extCtx.candidate || extCtx.nominal_prior;
    const fmt = formatExtrinsicReceipt(activeTf);
    const srcLabel = byId('extrinsic-source-label');
    if (srcLabel) {
      srcLabel.textContent = extCtx.verified
        ? `已发布并验证通过：${extCtx.verified_revision || 'verified'}`
        : extCtx.candidate
          ? '当前候选拟合结果（待留出集验证）'
          : '标称机械安装先验（待自主标定解算替换）';
    }
    const extRows = fmt ? [
      ['变换方向', fmt.direction],
      ['平移 [tx, ty, tz] (mm)', `[${fmt.txMm}, ${fmt.tyMm}, ${fmt.tzMm}]`],
      ['欧拉角 [R, P, Y] (°)', `[${fmt.rollDeg}, ${fmt.pitchDeg}, ${fmt.yawDeg}]`],
      ['四元数 [x, y, z, w]', `[${fmt.qXyzw.join(', ')}]`],
      ['孔心验证 RMS / Max', hasMetric(val.rms_hole_error_m) && hasMetric(val.max_hole_error_m) ? `${(val.rms_hole_error_m * 1000).toFixed(2)} mm / ${(val.max_hole_error_m * 1000).toFixed(2)} mm` : '待验'],
      ['靶板平面角误差', hasMetric(val.max_angle_deg) ? `${val.max_angle_deg.toFixed(3)} °` : '待验'],
    ] : [['外参状态', '等待安装档案']];
    const extDl = byId('extrinsic-dl');
    if (extDl) {
      extDl.innerHTML = extRows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');
    }
  }

  async function pollWorkbench() {
    if (state.inflight || !byId('cal-raw-workbench')) return;
    state.inflight = true;
    try {
      const data = await fetchJson('/api/calibration-workbench');
      state.data = data;
      renderRgbPane(data);
      renderLidarPane(data);
      renderAuditAndCards(data, await frontValidation(data));
    } catch (err) {
      const badge = byId('studio-raw-badge');
      if (badge) {
        badge.textContent = `原始视图离线：${err.message}`;
        setBadgeTone(badge, 'err');
      }
    } finally {
      state.inflight = false;
    }
  }

  function wireInteractions() {
    if (state.wired || !byId('cal-raw-workbench')) return;
    state.wired = true;

    document.querySelectorAll('[data-proj-mode]').forEach(btn => {
      btn.onclick = () => {
        state.projMode = btn.dataset.projMode;
        document.querySelectorAll('[data-proj-mode]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
        if (state.data) renderRgbPane(state.data);
      };
    });
    document.querySelectorAll('[data-cloud-color]').forEach(btn => {
      btn.onclick = () => {
        state.cloudColor = btn.dataset.cloudColor;
        document.querySelectorAll('[data-cloud-color]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
        if (state.data) renderLidarPane(state.data);
      };
    });

    const viewFront = byId('view-front');
    if (viewFront) viewFront.onclick = () => { state.cam3d = { az: Math.PI, el: 0.14, dist: 2.3, target: [1.8, 0, 0.45] }; if (state.data) renderLidarPane(state.data); };
    const viewTop = byId('view-top');
    if (viewTop) viewTop.onclick = () => { state.cam3d = { az: Math.PI, el: 1.48, dist: 4.4, target: [1.5, 0, 0.2] }; if (state.data) renderLidarPane(state.data); };
    const viewReset = byId('view-reset');
    if (viewReset) viewReset.onclick = () => { state.cam3d = DEFAULT_CAM3D(); if (state.data) renderLidarPane(state.data); };
    const viewTarget = byId('view-target');
    if (viewTarget) {
      viewTarget.onclick = () => {
        const extCtx = state.data?.extrinsic_context || {};
        const mount = extCtx.nominal_prior?.lidar_mount_base;
        const lb = state.data?.live?.lidar?.lidar_board;
        if (lb?.detected && mount) {
          const pB = transformPointByMatrix(lb.center_m, transformTo3x4(mount.translation_m, mount.rotation_xyzw));
          state.cam3d = { az: Math.PI, el: 0.30, dist: 2.8, target: pB };
        } else {
          state.cam3d = DEFAULT_CAM3D();
        }
        if (state.data) renderLidarPane(state.data);
      };
    }

    const lc = byId('studio-lidar-canvas');
    if (lc) {
      lc.oncontextmenu = e => e.preventDefault();
      lc.onpointerdown = e => {
        lc.setPointerCapture(e.pointerId);
        state.drag = { x: e.clientX, y: e.clientY, mode: e.button === 2 || e.shiftKey ? 'pan' : 'orbit' };
      };
      lc.onpointermove = e => {
        if (!state.drag) return;
        const dx = e.clientX - state.drag.x, dy = e.clientY - state.drag.y;
        state.drag.x = e.clientX; state.drag.y = e.clientY;
        if (state.drag.mode === 'orbit') {
          state.cam3d.az -= dx * 0.008;
          state.cam3d.el = Math.max(-1.4, Math.min(1.52, state.cam3d.el + dy * 0.008));
        } else {
          const s = state.cam3d.dist * 0.0025;
          const { right } = buildCameraBasis(state.cam3d);
          state.cam3d.target[0] -= right[0] * dx * s;
          state.cam3d.target[1] -= right[1] * dx * s;
          state.cam3d.target[2] += dy * s;
        }
        if (state.data) renderLidarPane(state.data);
      };
      lc.onpointerup = () => { state.drag = null; };
      lc.onwheel = e => {
        e.preventDefault();
        state.cam3d.dist = Math.max(0.8, Math.min(10.0, state.cam3d.dist * (e.deltaY > 0 ? 1.12 : 0.89)));
        if (state.data) renderLidarPane(state.data);
      };
    }

    const copyBtn = byId('btn-copy-extrinsic');
    if (copyBtn) {
      copyBtn.onclick = async () => {
        const ext = state.data?.extrinsic_context;
        if (!ext) return;
        const payload = ext.verified || ext.candidate || ext.nominal_prior;
        try {
          await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
          copyBtn.textContent = '已复制 ✓';
        } catch {
          copyBtn.textContent = '剪贴板未授权';
        }
        if (state.copyTimer) clearTimeout(state.copyTimer);
        state.copyTimer = setTimeout(() => { copyBtn.textContent = '复制 JSON'; }, 1800);
      };
    }
  }

  function start() {
    if (typeof document === 'undefined' || !byId('cal-raw-workbench')) return;
    wireInteractions();
    if (state.timer) return;
    pollWorkbench();
    state.timer = setInterval(pollWorkbench, 250);
  }

  function stop() {
    if (state.timer) {
      clearInterval(state.timer);
      state.timer = null;
    }
  }

  const exported = {
    decodeRawCloud,
    transformTo3x4,
    transformPointByMatrix,
    projectLidarPointToCamera,
    matrixToRpyDeg,
    formatExtrinsicReceipt,
    formatLidarHoleStatus,
    diagnoseDualSensorAlignment,
    buildCameraBasis,
    DEFAULT_CAM3D,
    start,
    stop,
  };
  root.EdgeCalibrationStudio = exported;
})(typeof globalThis !== 'undefined' ? globalThis : window);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.calibration-studio', window.EdgeCalibrationStudio);
