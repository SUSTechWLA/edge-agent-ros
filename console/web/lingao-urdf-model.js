/* LingAo 4WD + Orin NX + Dual Livox Mid-360 + RealSense D435 + RTK URDF/CAD 3D & 2D Model
 * Geometry & joint origins derived from:
 *   - artifacts/visualizations/lingao-sensor-layout/model/lingao_mid360.urdf.xacro
 *   - artifacts/visualizations/lingao-sensor-layout/model/mid-360-asm-z.dae (65 mm base -> 42 mm optical cone -> 31 mm cap)
 *   - artifacts/visualizations/lingao-sensor-layout/model/RealSens_D435.dae (90 x 25 x 25 mm stereo capsule)
 */
(function initLingAoUrdfModel(global) {
  'use strict';

  const URDF_SPEC = Object.freeze({
    name: 'lingao_mid360',
    baseFrame: 'base_foot',
    chassis: { length: 0.467, width: 0.329, zMin: 0.062, zMax: 0.248, noseSlopeDeg: 40 },
    payload: { length: 0.300, width: 0.250, zMin: 0.248, zMax: 0.352 },
    wheels: {
      radius: 0.075,
      width: 0.050,
      wheelbase: 0.240,
      track: 0.281,
      joints: [
        ['front_left_wheel', 0.120, 0.148, 0.075],
        ['front_right_wheel', 0.120, -0.148, 0.075],
        ['rear_left_wheel', -0.120, 0.148, 0.075],
        ['rear_right_wheel', -0.120, -0.148, 0.075],
      ],
    },
    sensors: {
      d435: { xyz: [0.225, 0.0, 0.165], rpy: [0, 0, 0] },
      front_mid360: { xyz: [0.215, 0.0, 0.205], rpy: [0, 0.6977, 0] },
      rear_mid360: { xyz: [-0.170, 0.110, 0.268], rpy: [0, 0, Math.PI] },
      imu: { xyz: [-0.015, 0.0, 0.352], rpy: [0, 0, 0] },
      rtk: { xyz: [-0.150, -0.100, 0.382], rpy: [0, 0, 0] },
    },
  });

  const MATERIALS = {
    hullSilver: { rgb: [214, 224, 230], ambient: 0.50, diffuse: 0.46, spec: 0.18, stroke: 'rgba(255,255,255,0.22)' },
    hullDeck: { rgb: [230, 237, 241], ambient: 0.54, diffuse: 0.42, spec: 0.20, stroke: 'rgba(255,255,255,0.28)' },
    skidDark: { rgb: [34, 46, 54], ambient: 0.44, diffuse: 0.44, spec: 0.10, stroke: 'rgba(116,162,172,0.22)' },
    trimSlate: { rgb: [52, 72, 82], ambient: 0.46, diffuse: 0.44, spec: 0.14, stroke: 'rgba(148,196,204,0.22)' },
    payloadBody: { rgb: [202, 213, 220], ambient: 0.50, diffuse: 0.45, spec: 0.16, stroke: 'rgba(255,255,255,0.22)' },
    heatsink: { rgb: [56, 76, 88], ambient: 0.44, diffuse: 0.46, spec: 0.24, stroke: 'rgba(154,216,255,0.28)' },
    tireRubber: { rgb: [28, 35, 40], ambient: 0.40, diffuse: 0.48, spec: 0.06, stroke: 'rgba(90,112,120,0.20)' },
    tireRib: { rgb: [40, 50, 57], ambient: 0.42, diffuse: 0.48, spec: 0.08, stroke: null },
    wheelRim: { rgb: [168, 184, 194], ambient: 0.52, diffuse: 0.42, spec: 0.28, stroke: 'rgba(255,255,255,0.26)' },
    wheelHub: { rgb: [72, 92, 102], ambient: 0.48, diffuse: 0.42, spec: 0.22, stroke: null },
    lidarMetal: { rgb: [192, 205, 214], ambient: 0.50, diffuse: 0.44, spec: 0.30, stroke: 'rgba(255,255,255,0.28)' },
    lidarBase: { rgb: [62, 76, 86], ambient: 0.45, diffuse: 0.45, spec: 0.20, stroke: 'rgba(170,200,212,0.24)' },
    lidarWindow: { rgb: [18, 44, 56], ambient: 0.38, diffuse: 0.42, spec: 0.42, stroke: 'rgba(104,232,220,0.34)' },
    d435Silver: { rgb: [198, 210, 218], ambient: 0.52, diffuse: 0.42, spec: 0.30, stroke: 'rgba(255,255,255,0.32)' },
    d435Glass: { rgb: [16, 30, 38], ambient: 0.36, diffuse: 0.38, spec: 0.45, stroke: 'rgba(88,230,217,0.45)' },
    rtkDome: { rgb: [242, 245, 247], ambient: 0.58, diffuse: 0.38, spec: 0.18, stroke: 'rgba(255,216,122,0.42)' },
    estopRed: { rgb: [224, 58, 48], ambient: 0.52, diffuse: 0.44, spec: 0.22, stroke: 'rgba(255,210,200,0.35)' },
    estopCollar: { rgb: [238, 196, 62], ambient: 0.56, diffuse: 0.40, spec: 0.14, stroke: null },
    ledFront: { rgb: [110, 247, 228], emissive: '#7cf7e8', stroke: '#ffffff' },
    ledFrontRing: { rgb: [214, 251, 128], emissive: '#d6fb80', stroke: null },
    ledRear: { rgb: [255, 122, 82], emissive: '#ff855e', stroke: 'rgba(255,224,206,0.5)' },
    lensCyan: { rgb: [88, 230, 217], emissive: '#66dfd1', stroke: null },
  };

  function rotRpy(px, py, pz, roll, pitch, yaw) {
    const cr = Math.cos(roll), sr = Math.sin(roll);
    const cp = Math.cos(pitch), sp = Math.sin(pitch);
    const cy = Math.cos(yaw), sy = Math.sin(yaw);
    const x1 = px, y1 = cr * py - sr * pz, z1 = sr * py + cr * pz;
    const x2 = cp * x1 + sp * z1, y2 = y1, z2 = -sp * x1 + cp * z1;
    return [cy * x2 - sy * y2, sy * x2 + cy * y2, z2];
  }

  function xform(verts, origin, rpy) {
    const [ox, oy, oz] = origin;
    const [r, p, y] = rpy || [0, 0, 0];
    return verts.map(([vx, vy, vz]) => {
      const [rx, ry, rz] = rotRpy(vx, vy, vz, r, p, y);
      return [ox + rx, oy + ry, oz + rz];
    });
  }

  function addPrism(out, vertsBot, vertsTop, matSide, matTop, matBot) {
    const n = vertsBot.length;
    for (let i = 0; i < n; i++) {
      const ni = (i + 1) % n;
      out.push({ pts: [vertsBot[i], vertsBot[ni], vertsTop[ni], vertsTop[i]], mat: typeof matSide === 'function' ? matSide(i) : matSide });
    }
    if (matTop) out.push({ pts: vertsTop.slice(), mat: matTop, outline: true });
    if (matBot) out.push({ pts: vertsBot.slice().reverse(), mat: matBot });
  }

  function addBoxPart(out, lx, ly, lz, origin, rpy, matSide, matTop = matSide, matBot = null) {
    const hx = lx * 0.5, hy = ly * 0.5, hz = lz * 0.5;
    const bot = xform([[-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz]], origin, rpy);
    const top = xform([[-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz]], origin, rpy);
    addPrism(out, bot, top, matSide, matTop, matBot);
  }

  function buildLatheZ(out, rings, segs, origin, rpy, capBotMat, capTopMat) {
    // rings: [[z, r, matForBandAbove], ...]
    const circles = rings.map(([z, r]) => {
      const pts = [];
      for (let i = 0; i < segs; i++) {
        const a = (i / segs) * Math.PI * 2;
        pts.push([r * Math.cos(a), r * Math.sin(a), z]);
      }
      return xform(pts, origin, rpy);
    });
    for (let b = 0; b < rings.length - 1; b++) {
      const mat = rings[b][2];
      const c0 = circles[b], c1 = circles[b + 1];
      for (let i = 0; i < segs; i++) {
        const ni = (i + 1) % segs;
        out.push({ pts: [c0[i], c0[ni], c1[ni], c1[i]], mat: typeof mat === 'function' ? mat(i) : mat });
      }
    }
    if (capBotMat) out.push({ pts: circles[0].slice().reverse(), mat: capBotMat });
    if (capTopMat) out.push({ pts: circles[circles.length - 1].slice(), mat: capTopMat, outline: true });
  }

  function buildWheel(out, wx, wy, wz, isLeft) {
    const r = URDF_SPEC.wheels.radius;
    const w = URDF_SPEC.wheels.width;
    const segs = 14;
    const yOut = isLeft ? w * 0.5 : -w * 0.5;
    const yIn = -yOut;
    const rimR = r * 0.60;
    const hubR = r * 0.25;
    const outerRing = [], innerRing = [], rimOuter = [], hubOuter = [];
    for (let i = 0; i < segs; i++) {
      const a = (i / segs) * Math.PI * 2;
      const cx = Math.cos(a), cz = Math.sin(a);
      outerRing.push([wx + r * cx, wy + yOut, wz + r * cz]);
      innerRing.push([wx + r * cx, wy + yIn, wz + r * cz]);
      rimOuter.push([wx + rimR * cx, wy + yOut + (isLeft ? 0.002 : -0.002), wz + rimR * cz]);
      hubOuter.push([wx + hubR * cx, wy + yOut + (isLeft ? 0.005 : -0.005), wz + hubR * cz]);
    }
    for (let i = 0; i < segs; i++) {
      const ni = (i + 1) % segs;
      const treadMat = i % 2 === 0 ? 'tireRubber' : 'tireRib';
      if (isLeft) {
        out.push({ pts: [innerRing[i], innerRing[ni], outerRing[ni], outerRing[i]], mat: treadMat });
      } else {
        out.push({ pts: [outerRing[i], outerRing[ni], innerRing[ni], innerRing[i]], mat: treadMat });
      }
    }
    // Outer tire sidewall + silver alloy wheel rim + center axle cap
    out.push({ pts: isLeft ? outerRing : outerRing.slice().reverse(), mat: 'tireRubber', outline: true });
    out.push({ pts: isLeft ? innerRing.slice().reverse() : innerRing, mat: 'tireRubber' });
    out.push({ pts: isLeft ? rimOuter : rimOuter.slice().reverse(), mat: 'wheelRim', outline: true });
    out.push({ pts: isLeft ? hubOuter : hubOuter.slice().reverse(), mat: 'wheelHub' });
  }

  function buildMid360(out, origin, rpy, ringAccentMat) {
    // Exact CAD radial profile from mid-360-asm-z.dae (r=32.5mm base -> optical cone -> 15.5mm top dome)
    const segs = 12;
    buildLatheZ(
      out,
      [
        [-0.026, 0.0325, 'lidarBase'],
        [0.003, 0.0325, 'lidarWindow'],
        [0.023, 0.0218, 'lidarMetal'],
        [0.033, 0.0158, 'lidarMetal'],
      ],
      segs,
      origin,
      rpy,
      'lidarBase',
      'lidarMetal'
    );
    // Glowing scan-plane indicator collar at z = +0.004 m
    buildLatheZ(
      out,
      [
        [0.002, 0.0338, ringAccentMat],
        [0.006, 0.0338, ringAccentMat],
      ],
      segs,
      origin,
      rpy,
      null,
      null
    );
  }

  function buildD435(out, origin, rpy) {
    // RealSens_D435.dae: 90 mm wide x 25 mm deep x 25 mm tall rounded stereo capsule
    const segs = 10;
    const halfSpanY = 0.0325, rad = 0.0125, depthX = 0.025;
    const backLoop = [], frontLoop = [], glassLoop = [];
    for (let s = 0; s < 2; s++) {
      const cy = s === 0 ? -halfSpanY : halfSpanY;
      const aStart = s === 0 ? -Math.PI * 0.5 : Math.PI * 0.5;
      for (let i = 0; i <= segs / 2; i++) {
        const a = aStart - (i / (segs / 2)) * Math.PI;
        const py = cy + rad * Math.sin(a);
        const pz = rad * Math.cos(a);
        backLoop.push([-depthX * 0.5, py, pz]);
        frontLoop.push([depthX * 0.5, py, pz]);
        glassLoop.push([depthX * 0.5 + 0.0015, py * 0.90, pz * 0.82]);
      }
    }
    const bT = xform(backLoop, origin, rpy);
    const fT = xform(frontLoop, origin, rpy);
    const gT = xform(glassLoop, origin, rpy);
    addPrism(out, bT, fT, 'd435Silver', 'd435Glass', 'd435Silver');
    out.push({ pts: gT, mat: 'd435Glass', outline: true });
    // 3 stereo/RGB optical lenses across the front bezel
    for (const ly of [-0.026, 0.0, 0.024]) {
      const lens = [];
      for (let i = 0; i < 8; i++) {
        const a = (i / 8) * Math.PI * 2;
        lens.push([depthX * 0.5 + 0.0026, ly + 0.0042 * Math.cos(a), 0.0042 * Math.sin(a)]);
      }
      out.push({ pts: xform(lens, origin, rpy), mat: 'lensCyan' });
    }
  }

  function buildChassisHull(out) {
    // 1. Dark under-chassis skid frame & side bumper rails
    const botSkid = [
      [-0.215, -0.132, 0.056], [0.215, -0.132, 0.056], [0.232, -0.105, 0.056], [0.232, 0.105, 0.056],
      [0.215, 0.132, 0.056], [-0.215, 0.132, 0.056], [-0.232, 0.105, 0.056], [-0.232, -0.105, 0.056],
    ];
    const topSkid = botSkid.map(([x, y]) => [x, y, 0.088]);
    addPrism(out, botSkid, topSkid, 'skidDark', null, 'skidDark');

    // 2. Sculpted LingAo 4WD upper body with 8-gon chamfered planform & 40-deg sloped front sensor nose
    // Lower waist (z = 0.088 m) -> upper deck (z = 0.248 m for rear/mid, sloping to z = 0.145 m at x = +0.234 m)
    const plan = [
      [-0.212, -0.162], [0.150, -0.162], [0.233, -0.118], [0.233, 0.118],
      [0.150, 0.162], [-0.212, 0.162], [-0.233, 0.122], [-0.233, -0.122],
    ];
    const waist = plan.map(([x, y]) => [x, y, 0.088]);
    const deck = plan.map(([x, y]) => [x, y, x > 0.16 ? 0.152 : 0.248]);
    addPrism(out, waist, deck, 'hullSilver', 'hullDeck', null);

    // Side fender trim strips over wheel arches
    for (const sy of [-1, 1]) {
      addBoxPart(out, 0.41, 0.014, 0.024, [0.0, sy * 0.164, 0.156], [0, 0, 0], 'trimSlate', 'trimSlate');
    }

    // Dark recessed front wedge mount for +40 deg Mid-360
    addBoxPart(out, 0.095, 0.105, 0.014, [0.196, 0.0, 0.194], [0, 0.6977, 0], 'trimSlate', 'trimSlate');

    // Front glowing cyan LED light bar & rear safety tail bar
    addBoxPart(out, 0.014, 0.195, 0.020, [0.235, 0.0, 0.114], [0, 0, 0], 'ledFront', 'ledFront');
    addBoxPart(out, 0.014, 0.185, 0.018, [-0.235, 0.0, 0.118], [0, 0, 0], 'ledRear', 'ledRear');

    // 3. Top Payload Riser Enclosure (300 x 250 mm, z = 0.248 .. 0.344 m)
    const pPlan = [
      [-0.158, -0.122], [0.118, -0.122], [0.138, -0.098], [0.138, 0.098],
      [0.118, 0.122], [-0.158, 0.122], [-0.175, 0.098], [-0.175, -0.098],
    ];
    addPrism(
      out,
      pPlan.map(([x, y]) => [x, y, 0.248]),
      pPlan.map(([x, y]) => [x, y, 0.344]),
      'payloadBody',
      'hullDeck',
      null
    );
    // Dark accent collar at base of payload tower
    addBoxPart(out, 0.296, 0.248, 0.014, [-0.018, 0.0, 0.255], [0, 0, 0], 'trimSlate', null);

    // 4. Jetson Orin NX finned heatsink module on top deck
    addBoxPart(out, 0.136, 0.112, 0.026, [-0.015, 0.010, 0.357], [0, 0, 0], 'heatsink', 'heatsink');
    for (let f = -2; f <= 2; f++) {
      addBoxPart(out, 0.126, 0.008, 0.009, [-0.015, 0.010 + f * 0.020, 0.374], [0, 0, 0], 'heatsink', 'lidarMetal');
    }

    // 5. Rear-right Red E-Stop Mushroom Button
    buildLatheZ(out, [[0.344, 0.020, 'estopCollar'], [0.352, 0.020, 'estopCollar']], 10, [-0.122, -0.082, 0], [0, 0, 0], null, 'estopCollar');
    buildLatheZ(out, [[0.352, 0.012, 'estopRed'], [0.362, 0.017, 'estopRed'], [0.372, 0.015, 'estopRed']], 10, [-0.122, -0.082, 0], [0, 0, 0], null, 'estopRed');

    // 6. Rear Mid-360 Riser Bracket & RTK Survey Mast + Saucer Dome
    addBoxPart(out, 0.068, 0.068, 0.024, [-0.170, 0.110, 0.236], [0, 0, 0], 'trimSlate', 'trimSlate');
    buildLatheZ(out, [[0.248, 0.008, 'trimSlate'], [0.368, 0.007, 'trimSlate']], 8, [-0.150, -0.100, 0], [0, 0, 0], null, null);
    buildLatheZ(
      out,
      [
        [0.368, 0.028, 'trimSlate'],
        [0.376, 0.036, 'rtkDome'],
        [0.388, 0.030, 'rtkDome'],
        [0.396, 0.016, 'rtkDome'],
      ],
      12,
      [-0.150, -0.100, 0],
      [0, 0, 0],
      'trimSlate',
      'rtkDome'
    );
  }

  let cachedLocalFaces = null;
  function getLocalModelFaces() {
    if (cachedLocalFaces) return cachedLocalFaces;
    const faces = [];
    for (const [, wx, wy, wz] of URDF_SPEC.wheels.joints) {
      buildWheel(faces, wx, wy, wz, wy > 0);
    }
    buildChassisHull(faces);
    buildD435(faces, URDF_SPEC.sensors.d435.xyz, URDF_SPEC.sensors.d435.rpy);
    buildMid360(faces, URDF_SPEC.sensors.front_mid360.xyz, URDF_SPEC.sensors.front_mid360.rpy, 'ledFrontRing');
    buildMid360(faces, URDF_SPEC.sensors.rear_mid360.xyz, URDF_SPEC.sensors.rear_mid360.rpy, 'ledRear');

    // Precompute local centroid & outward normal for fast world transform + lighting
    for (const f of faces) {
      const pts = f.pts;
      let cx = 0, cy = 0, cz = 0;
      for (const p of pts) { cx += p[0]; cy += p[1]; cz += p[2]; }
      const inv = 1 / pts.length;
      f.center = [cx * inv, cy * inv, cz * inv];
      const ux = pts[1][0] - pts[0][0], uy = pts[1][1] - pts[0][1], uz = pts[1][2] - pts[0][2];
      const vx = pts[2][0] - pts[0][0], vy = pts[2][1] - pts[0][1], vz = pts[2][2] - pts[0][2];
      const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const nLen = Math.hypot(nx, ny, nz) || 1;
      f.normal = [nx / nLen, ny / nLen, nz / nLen];
    }
    cachedLocalFaces = faces;
    return faces;
  }

  //Normalized sun vector in world frame
  const SUN = (() => {
    const x = 0.44, y = -0.36, z = 0.82;
    const l = Math.hypot(x, y, z);
    return [x / l, y / l, z / l];
  })();

  function shadeMaterial(matKey, wnx, wny, wnz, vdx, vdy, vdz) {
    const m = MATERIALS[matKey] || MATERIALS.hullSilver;
    if (m.emissive) return m.emissive;
    const ndl = Math.max(0, wnx * SUN[0] + wny * SUN[1] + wnz * SUN[2]);
    const sky = 0.5 + 0.5 * wnz;
    let hx = SUN[0] + vdx, hy = SUN[1] + vdy, hz = SUN[2] + vdz;
    const hLen = Math.hypot(hx, hy, hz) || 1;
    hx /= hLen; hy /= hLen; hz /= hLen;
    const spec = Math.pow(Math.max(0, wnx * hx + wny * hy + wnz * hz), 18) * (m.spec || 0);
    const k = m.ambient * (0.78 + 0.34 * sky) + m.diffuse * ndl;
    const r = Math.min(255, Math.round(m.rgb[0] * k + 255 * spec));
    const g = Math.min(255, Math.round(m.rgb[1] * k + 255 * spec));
    const b = Math.min(255, Math.round(m.rgb[2] * k + 255 * spec));
    return `rgb(${r},${g},${b})`;
  }

  function pushRobot3D(drawQueue, robot, project, basisEye) {
    const faces = getLocalModelFaces();
    const cy = Math.cos(robot.yaw || 0), sy = Math.sin(robot.yaw || 0);
    const rx = robot.x || 0, ry = robot.y || 0;
    const ex = basisEye ? basisEye[0] : rx - 3 * cy;
    const ey = basisEye ? basisEye[1] : ry - 3 * sy;
    const ez = basisEye ? basisEye[2] : 2.0;

    // Soft elliptical ground contact shadow under base_foot
    const shadowPts = [];
    for (let i = 0; i < 16; i++) {
      const a = (i / 16) * Math.PI * 2;
      const lx = 0.275 * Math.cos(a), ly = 0.205 * Math.sin(a);
      const p = project(rx + cy * lx - sy * ly, ry + sy * lx + cy * ly, 0.003);
      if (p) shadowPts.push(p);
    }
    if (shadowPts.length === 16) {
      const sc = project(rx, ry, 0.002);
      if (sc) {
        drawQueue.push({
          cz: sc.cz + 0.18,
          kind: 'box',
          faces: [{ pts: shadowPts, fill: 'rgba(4, 14, 17, 0.46)', isTop: false }],
          stroke: 'transparent',
          opacity: 1,
          topPts: shadowPts,
          botPts: shadowPts,
        });
      }
    }

    let pushed = 0;
    for (const f of faces) {
      const [lcx, lcy, lcz] = f.center;
      const wcx = rx + cy * lcx - sy * lcy;
      const wcy = ry + sy * lcx + cy * lcy;
      const wcz = lcz;

      const [lnx, lny, lnz] = f.normal;
      const wnx = cy * lnx - sy * lny;
      const wny = sy * lnx + cy * lny;
      const wnz = lnz;

      const vx = ex - wcx, vy = ey - wcy, vz = ez - wcz;
      if (wnx * vx + wny * vy + wnz * vz <= -0.002) continue; // Backface cull

      const projPts = [];
      let czSum = 0;
      let clipped = false;
      for (const [px, py, pz] of f.pts) {
        const p = project(rx + cy * px - sy * py, ry + sy * px + cy * py, pz);
        if (!p) { clipped = true; break; }
        projPts.push(p);
        czSum += p.cz;
      }
      if (clipped) continue;

      const vLen = Math.hypot(vx, vy, vz) || 1;
      const fill = shadeMaterial(f.mat, wnx, wny, wnz, vx / vLen, vy / vLen, vz / vLen);
      const stroke = f.outline ? (MATERIALS[f.mat]?.stroke || null) : null;
      drawQueue.push({
        cz: czSum / projPts.length,
        kind: 'box',
        faces: [{ pts: projPts, fill, isTop: Boolean(stroke) }],
        stroke: stroke || 'transparent',
        opacity: 0.99,
        topPts: projPts,
        botPts: projPts,
      });
      pushed++;
    }
    return pushed;
  }

  // Sleek translucent 3D URDF wireframe/hull inside raw point-cloud viewers (#raw-cloud3d & sensor popovers)
  function drawBodyReference3D(ctx, project) {
    const hullBot = [
      [-0.215, -0.155, 0.065], [0.155, -0.155, 0.065], [0.233, -0.112, 0.065], [0.233, 0.112, 0.065],
      [0.155, 0.155, 0.065], [-0.215, 0.155, 0.065], [-0.233, 0.112, 0.065], [-0.233, -0.112, 0.065],
    ];
    const hullTop = hullBot.map(([x, y]) => [x, y, x > 0.16 ? 0.150 : 0.245]);
    const pb = hullBot.map(p => project(...p));
    const pt = hullTop.map(p => project(...p));
    if (pb.every(Boolean) && pt.every(Boolean)) {
      ctx.save();
      ctx.fillStyle = 'rgba(130, 212, 206, 0.12)';
      ctx.strokeStyle = 'rgba(148, 232, 222, 0.52)';
      ctx.lineWidth = 1.15;
      ctx.beginPath();
      pt.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      ctx.strokeStyle = 'rgba(148, 232, 222, 0.30)';
      ctx.beginPath();
      pb.forEach((p, i) => (i ? ctx.lineTo(p.sx, p.sy) : ctx.moveTo(p.sx, p.sy)));
      ctx.closePath();
      ctx.stroke();
      for (let i = 0; i < pb.length; i += 2) {
        ctx.beginPath();
        ctx.moveTo(pb[i].sx, pb[i].sy);
        ctx.lineTo(pt[i].sx, pt[i].sy);
        ctx.stroke();
      }
      // Front nose direction chevron on top deck
      const n0 = project(0.235, 0, 0.152), nL = project(0.145, 0.085, 0.246), nR = project(0.145, -0.085, 0.246);
      if (n0 && nL && nR) {
        ctx.fillStyle = 'rgba(214, 251, 128, 0.55)';
        ctx.beginPath();
        ctx.moveTo(n0.sx, n0.sy);
        ctx.lineTo(nL.sx, nL.sy);
        ctx.lineTo(nR.sx, nR.sy);
        ctx.closePath();
        ctx.fill();
      }
      ctx.restore();
    }
  }

  // Scaled top-down LingAo 4WD URDF silhouette + high-contrast name badge for 2D planar map (map.js)
  function drawTopDown2D(ctx, sx, sy, yaw, pp, labelText) {
    ctx.save();
    ctx.translate(sx, sy);
    ctx.rotate(-(yaw || 0));

    const haloR = Math.max(15, 0.30 * pp);
    ctx.beginPath();
    ctx.arc(0, 0, haloR, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(201, 239, 140, 0.11)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(214, 251, 128, 0.36)';
    ctx.lineWidth = 1;
    ctx.stroke();

    // Scale URDF metric dimensions cleanly with minimum pixel readability
    const s = Math.max(pp, 46);
    const hl = 0.2335 * s, hw = 0.1645 * s;
    const wl = 0.075 * s, ww = 0.026 * s;
    const wx = 0.120 * s, wy = 0.148 * s;

    // Subtle forward camera FOV wedge
    ctx.beginPath();
    ctx.moveTo(0.18 * s, 0);
    ctx.lineTo(0.52 * s, -0.24 * s);
    ctx.lineTo(0.52 * s, 0.24 * s);
    ctx.closePath();
    ctx.fillStyle = 'rgba(100, 237, 219, 0.12)';
    ctx.fill();

    // 4 rubber tires
    ctx.fillStyle = '#142226';
    ctx.strokeStyle = '#6da6a0';
    ctx.lineWidth = 1;
    for (const [tx, ty] of [[wx, -wy - ww], [wx, wy - ww], [-wx, -wy - ww], [-wx, wy - ww]]) {
      ctx.beginPath();
      ctx.rect(tx - wl * 0.5, ty, wl, ww * 2);
      ctx.fill();
      ctx.stroke();
    }

    // Chamfered LingAo chassis hull
    const ch = 0.045 * s;
    ctx.beginPath();
    ctx.moveTo(hl, -hw + ch);
    ctx.lineTo(hl, hw - ch);
    ctx.lineTo(hl - ch, hw);
    ctx.lineTo(-hl + ch * 0.7, hw);
    ctx.lineTo(-hl, hw - ch * 0.7);
    ctx.lineTo(-hl, -hw + ch * 0.7);
    ctx.lineTo(-hl + ch * 0.7, -hw);
    ctx.lineTo(hl - ch, -hw);
    ctx.closePath();
    ctx.fillStyle = '#d7e3e8';
    ctx.fill();
    ctx.strokeStyle = '#183c40';
    ctx.lineWidth = 1.5;
    ctx.stroke();

    // Top payload deck & heading arrow
    ctx.fillStyle = '#486872';
    ctx.fillRect(-0.14 * s, -0.105 * s, 0.25 * s, 0.21 * s);
    ctx.beginPath();
    ctx.moveTo(hl * 0.88, 0);
    ctx.lineTo(0.04 * s, -0.068 * s);
    ctx.lineTo(0.08 * s, 0);
    ctx.lineTo(0.04 * s, 0.068 * s);
    ctx.closePath();
    ctx.fillStyle = '#d6fb80';
    ctx.fill();
    ctx.strokeStyle = '#123136';
    ctx.lineWidth = 1.1;
    ctx.stroke();

    // Front cyan LED strip & front/rear Mid-360 sensor dots
    ctx.fillStyle = '#64f5e8';
    ctx.fillRect(hl - 2, -hw * 0.55, 2.5, hw * 1.1);
    ctx.fillStyle = '#d6fb80';
    ctx.beginPath();
    ctx.arc(0.20 * s, 0, Math.max(2.2, 0.028 * s), 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#ffb088';
    ctx.beginPath();
    ctx.arc(-0.16 * s, -0.10 * s, Math.max(2.0, 0.026 * s), 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    if (labelText) {
      ctx.save();
      ctx.font = '600 11px "IBM Plex Mono", Consolas, system-ui, sans-serif';
      const padX = 6, pillH = 17;
      const tw = Math.ceil(ctx.measureText(labelText).width) + padX * 2;
      const lx = Math.round(sx - tw * 0.5);
      const ly = Math.round(sy + haloR + 5);
      ctx.fillStyle = 'rgba(10, 29, 34, 0.90)';
      ctx.strokeStyle = 'rgba(214, 251, 128, 0.55)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(lx, ly, tw, pillH, 5);
      else ctx.rect(lx, ly, tw, pillH);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#eff8f2';
      ctx.textBaseline = 'middle';
      ctx.fillText(labelText, lx + padX, ly + pillH * 0.5 + 0.5);
      ctx.restore();
    }
  }

  const api = { URDF_SPEC, getLocalModelFaces, pushRobot3D, drawBodyReference3D, drawTopDown2D };
  global.LingAoUrdfModel = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : window);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.urdf-model', window.LingAoUrdfModel);
