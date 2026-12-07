import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

test('AC-40 calibration-studio links and pure projection / alignment helpers', () => {
  const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
  const studioHtml = readFileSync(new URL('../console/web/calibration-studio.html', import.meta.url), 'utf8');
  const studioJs = readFileSync(new URL('../console/web/calibration-studio.js', import.meta.url), 'utf8');

  assert.match(indexHtml, /id="cal-raw-workbench"/);
  assert.match(indexHtml, /id="studio-rgb-canvas"/);
  assert.match(indexHtml, /id="studio-lidar-canvas"/);
  assert.doesNotMatch(indexHtml, /id="nav-cal-studio"/);
  assert.doesNotMatch(indexHtml, /打开原始信号标定专台/);
  assert.match(studioHtml, /url=\.\/index\.html#calibration/);

  const sandbox = {
    globalThis: null,
    Math, Number, Array, Object, Uint8Array, Float32Array, Int16Array, DataView, Buffer, JSON,
  };
  sandbox.globalThis = sandbox;
  runInNewContext(studioJs, sandbox);
  const st = sandbox.EdgeCalibrationStudio;
  assert.ok(st);

  // 1. Decode packed int16-mm raw cloud
  const buf = Buffer.alloc(12);
  buf.writeInt16LE(2500, 0); buf.writeInt16LE(-150, 2); buf.writeInt16LE(320, 4);
  buf.writeInt16LE(1800, 6); buf.writeInt16LE(400, 8); buf.writeInt16LE(120, 10);
  const decoded = st.decodeRawCloud({
    xyz_mm_b64: buf.toString('base64'),
    intensity_u8_b64: Buffer.from([120, 240]).toString('base64'),
    tag_u8_b64: Buffer.from([0, 1]).toString('base64'),
  });
  assert.equal(decoded.count, 2);
  assert.ok(Math.abs(decoded.xyz[0] - 2.5) < 1e-4);
  assert.equal(decoded.tag[1], 1);

  // 2. Project 3D LiDAR point through identity extrinsic into 640x480 pinhole
  const intr = { fx: 600, fy: 600, cx: 320, cy: 240, width: 640, height: 480, d: [] };
  const idTf = { matrix_3x4: [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], translation_m: [0, 0, 0], rotation_xyzw: [0, 0, 0, 1], parent_frame: 'camera', child_frame: 'front_mid360' };
  const px = st.projectLidarPointToCamera([0.3, -0.15, 1.5], idTf, intr);
  assert.ok(px && px.inBounds);
  assert.ok(Math.abs(px.u - 440) < 1e-3 && Math.abs(px.v - 180) < 1e-3);

  // 3. Directional FOV diagnosis: LiDAR detects board at +38.6 deg left while D435 misses it
  const extCtx = {
    nominal_prior: {
      ...idTf,
      lidar_mount_base: { translation_m: [0.215, 0, 0.2], rotation_xyzw: [0, 0.3418, 0, 0.93986] },
    },
  };
  const diagLeft = st.diagnoseDualSensorAlignment({
    available: true,
    camera: { available: true, marker_ids: [], board_plane: null },
    lidar: { available: true, lidar_board: { detected: true, center_m: [1.202, 1.589, 1.337], holes_m: [[0,0,0],[0,0,0],[0,0,0],[0,0,0]], plane_rms_m: 0.008 } },
  }, extCtx);
  assert.equal(diagLeft.tone, 'warn');
  assert.match(diagLeft.detail, /左转约 3\d°/);

  // 4. Dual-sensor ready diagnosis
  const diagOk = st.diagnoseDualSensorAlignment({
    available: true,
    skew_ms: 4.2,
    camera: { available: true, marker_ids: [1, 2, 4, 3], board_plane: { center_m: [0, 0, 2.5], reprojection_rms_px: 0.42 } },
    lidar: { available: true, lidar_board: { detected: true, center_m: [2.3, 0, 0.2], holes_m: [[0,0,0],[0,0,0],[0,0,0],[0,0,0]], plane_rms_m: 0.005 } },
  }, extCtx);
  assert.equal(diagOk.tone, 'ok');

  for (const count of [2, 3]) {
    const camera = { available: true, marker_ids: [1, 2, 4, 3], board_plane: { center_m: [0, 0, 2.5] } };
    const lidar = { available: true, lidar_board: { detected: false, observed_hole_count: count,
      partial_holes: { usage: 'view_planning_only', centers_m: [[2, 0.3, 0.2], [2, -0.2, 0.2], [2, 0.3, 0.6]].slice(0, count) } } };
    const diag = st.diagnoseDualSensorAlignment({camera, lidar}, extCtx);
    assert.equal(diag.tone, 'warn');
    assert.ok(diag.badge.includes(`${count}/4`));
    assert.match(diag.detail, /仅供取景/);
    assert.match(diag.detail, /同一静止窗口独立测得全部四个孔心/);
    assert.equal(st.formatLidarHoleStatus(lidar), `实测 ${count}/4 个孔心 · 仅供取景`);
    assert.match(st.diagnoseDualSensorAlignment({camera: {available: false}, lidar}, extCtx).title, /相机仍在等待/);
    for (const invalid of [
      {...lidar, available: false},
      {available: true, lidar_board: {detected: false}},
      {available: true, lidar_board: {...lidar.lidar_board, partial_holes: null}},
      {available: true, lidar_board: {...lidar.lidar_board, observed_hole_count: 4}},
      {available: true, lidar_board: {...lidar.lidar_board, partial_holes: {usage: 'view_planning_only', centers_m: [[NaN, 0, 0]]}}},
    ]) {
      assert.equal(st.formatLidarHoleStatus(invalid), '等待完整四孔观测');
      assert.doesNotMatch(st.diagnoseDualSensorAlignment({camera, lidar: invalid}, extCtx).badge, /实测|共视就绪/);
    }
  }

  // 5. Default 3D LiDAR camera matches robot forward heading (+X forward, +Y left, +Z up)
  const basis = st.buildCameraBasis(st.DEFAULT_CAM3D());
  assert.ok(basis.f[0] > 0.8, `expected camera forward along +X, got ${basis.f}`);
  assert.ok(basis.right[1] < -0.9, `expected screen right along -Y (robot right), got ${basis.right}`);
  assert.ok(basis.up[2] > 0.8, `expected screen up along +Z, got ${basis.up}`);
});

test('SDD-076 AC-7 live hole diagnosis identifies a separate preview until the next matching receipt', async () => {
  const js = readFileSync(new URL('../console/web/calibration-studio.js', import.meta.url), 'utf8');
  const detail = { textContent: '' };
  const elements = { 'cal-raw-workbench': {}, 'studio-align-detail': detail };
  const guidance = '正式孔数请看当前测量阶段的采样回执。';
  const source = {
    scope: 'observer_preview_only', formal_measurement: false, shared_method_identity_verified: false,
    station_method_sha256: 'opaque-release-identity', guidance,
  };
  const live = {
    camera: { available: true, marker_ids: [1, 2, 4, 3], board_plane: { center_m: [0, 0, 2] } },
    lidar: { available: true, lidar_board: { detected: false, observed_hole_count: 2,
      partial_holes: { usage: 'view_planning_only', centers_m: [[2, .2, .3], [2, -.2, .3]] } } },
    method_provenance: source,
  };
  let poll;
  const sandbox = {
    document: { getElementById: id => elements[id], querySelectorAll: () => [] },
    fetch: async () => ({ ok: true, json: async () => ({ live }) }),
    setInterval: callback => { poll = callback; return 1; }, clearInterval: () => {},
  };
  runInNewContext(js, sandbox);
  sandbox.EdgeCalibrationStudio.start();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(detail.textContent, /仅供取景/);
  assert.ok(detail.textContent.endsWith(guidance));
  assert.doesNotMatch(detail.textContent, /opaque-release-identity/);

  for (const provenance of [
    { ...source, shared_method_identity_verified: true },
    { ...source, formal_measurement: true },
    { guidance }, undefined,
  ]) {
    live.method_provenance = provenance;
    await poll();
    assert.match(detail.textContent, /仅供取景/);
    assert.ok(!detail.textContent.includes(guidance));
  }
  live.method_provenance = source;
  live.lidar.available = false;
  await poll();
  assert.ok(!detail.textContent.includes(guidance));
  sandbox.EdgeCalibrationStudio.stop();
});

test('AC-51 displays independent front holdout metrics only for the verified task and revision', async () => {
  const js = readFileSync(new URL('../console/web/calibration-studio.js', import.meta.url), 'utf8');
  const elements = {'cal-raw-workbench': {}, 'extrinsic-dl': {}};
  const transform = {translation_m: [0, 0, 0], matrix_3x4: [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]};
  const metrics = {rms_hole_error_m: 0.013108, max_hole_error_m: 0.024503, max_angle_deg: 1.3082};
  const status = {state: 'VERIFIED', task_id: 'task-1', revision: 'full-revision', calibration_revision: 'cal.rev.short'};
  const ext = {verified: transform, verified_revision: status.calibration_revision, verified_validation: {},
    candidate: transform, candidate_fit: {rms_hole_error_m: 1, max_hole_error_m: 2, max_angle_deg: 3}};
  const evidence = {verified: true, revision: status.revision, calibration_revision: status.calibration_revision,
    transforms: {front: {validation: metrics}}};
  const step = {tool: 'verify_sensor_extrinsics', status: 'SUCCEEDED', evidence};
  const receipt = {id: status.task_id, state: 'SUCCEEDED', steps: [step]};
  let poll, reads = 0, now = 0, task = receipt;
  const sandbox = {
    document: {getElementById: id => elements[id], querySelectorAll: () => []},
    fetch: async url => {
      if (url === '/api/calibration-workbench') return {ok: true, json: async () => ({status, extrinsic_context: ext})};
      assert.equal(url, '/agent/tasks?id=' + status.task_id);
      reads++;
      return {ok: true, json: async () => task};
    },
    setInterval: callback => {poll = callback; return 1;}, clearInterval: () => {},
    Date: {now: () => now},
  };
  runInNewContext(js, sandbox);
  sandbox.EdgeCalibrationStudio.start();
  await new Promise(resolve => setImmediate(resolve));
  const html = () => elements['extrinsic-dl'].innerHTML;
  assert.match(html(), /13\.11 mm \/ 24\.50 mm/);
  assert.match(html(), /1\.308 °/);
  await poll();
  assert.equal(reads, 1);

  status.task_id = 'task-2';
  const invalidSteps = [
    {...step, tool: 'fit_sensor_extrinsics'}, {...step, status: 'FAILED'},
    {...step, evidence: {...evidence, verified: false}},
    {...step, evidence: {...evidence, revision: 'other-full-revision'}},
    {...step, evidence: {...evidence, calibration_revision: 'other-calibration'}},
    {...step, evidence: {...evidence, transforms: {rear: {validation: metrics}}}},
  ];
  for (const wrong of [receipt, {...receipt, id: status.task_id, state: 'RUNNING'},
      ...invalidSteps.map(s => ({...receipt, id: status.task_id, steps: [s]}))]) {
    now += 16000;
    task = wrong;
    await poll();
    assert.equal((html().match(/待验/g) || []).length, 2);
  }
  await poll();
  assert.equal(reads, 1 + 2 + invalidSteps.length);
  ext.verified_validation = {rms_hole_error_m: 0, max_hole_error_m: null, max_angle_deg: 0};
  await poll();
  assert.match(html(), /孔心验证 RMS \/ Max<\/dt><dd>待验/);
  assert.match(html(), /0\.000 °/);
  ext.verified_validation = metrics;
  await poll();
  assert.match(html(), /13\.11 mm \/ 24\.50 mm/);
  delete ext.verified;
  await poll();
  assert.equal((html().match(/待验/g) || []).length, 2);
  sandbox.EdgeCalibrationStudio.stop();
});
