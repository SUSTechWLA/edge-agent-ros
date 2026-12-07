// Analytical and VM-isolated frontend contract tests for SDD-063 live semantic map workbenches.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const require = createRequire(import.meta.url);
const calibrationMotion = require('../console/web/calibration-motion.js');
const CalibrationCorridorMap = require('../console/web/calibration-map.js');

test('AC-51 lateral baseline displays the station threshold on both the scale and caption', () => {
  const elements = {'cal-live-workbench': {}, 'cal-baseline-meter': {}, 'cal-baseline-caption': {}};
  const sandbox = {document: {getElementById: id => elements[id]}};
  runInNewContext(readFileSync(new URL('../console/web/calibration-map.js', import.meta.url), 'utf8'), sandbox);
  const state = {visible: true, lateralLeftM: 0.18, lateralRightM: 0.15, minimumLateralEachM: 0.14};
  sandbox.CalibrationCorridorMap.render(state);
  assert.match(elements['cal-baseline-caption'].textContent, /门槛各 ≥ 0\.14 m/);
  assert.match(elements['cal-baseline-meter'].innerHTML, /left:36\.0%/);
  assert.match(elements['cal-baseline-meter'].innerHTML, /left:64\.0%/);
  sandbox.CalibrationCorridorMap.render({...state, minimumLateralEachM: null});
  assert.match(elements['cal-baseline-caption'].textContent, /等待工位门槛/);
  assert.doesNotMatch(elements['cal-baseline-meter'].innerHTML, /cal-base-target/);
});

test('local 3D map preserves measured XYZ and associates true color only with its registered sample', () => {
  const sandbox = {Buffer, Uint8Array, DataView};
  runInNewContext(readFileSync(new URL('../console/web/cockpit.js', import.meta.url), 'utf8'), sandbox);
  const api = sandbox.EdgeCockpit;
  const xyz = Buffer.alloc(12);
  [1000, 200, -120, 310, 120, 2480].forEach((value, i) => xyz.writeInt16LE(value, 2 * i));
  const cloud = {source_id: 'rgbd_registered', topic: '/camera/points', registration: 'tf_at_sample',
    source_frame: 'camera_optical', frame: 'base_link', stamp_ns: '2000000005', count: 2,
    xyz_mm_b64: xyz.toString('base64'), rgb8_b64: Buffer.from([12, 34, 56, 0, 0, 0]).toString('base64')};
  const ck = {body_frame: 'base_link', cloud_3d: [[2, 1, 2.6, 0], [-1, 0, -0.09, 1], [1.1, 0, 0.3, 2]], rgbd_cloud: cloud};
  const robot = {x: 10, y: 5, yaw: Math.PI / 2};
  const geometry = () => api.buildVoxelList({cockpit: ck}, robot, 'odom');
  const {worldCloud, rgbCount, counts} = geometry();
  assert.deepEqual(Array.from(counts), [1, 1, 0, 2]);
  assert.equal(rgbCount, 2);
  assert.equal(worldCloud[0].wz, 2.6);
  assert.equal(worldCloud[1].wz, -0.09);
  assert.deepEqual([worldCloud[2].wx, worldCloud[2].wy, worldCloud[2].wz], [9.8, 6, -0.12]);
  assert.equal(api.localPointColor(worldCloud[2], 'rgb'), 'rgb(12,34,56)');
  assert.equal(api.localPointColor(worldCloud[3], 'rgb'), 'rgb(0,0,0)');
  assert.notEqual(api.localPointColor(worldCloud[2], 'rgb'), api.localPointColor(worldCloud[2], 'height'));
  assert.equal(api.localPointColor(worldCloud[0], 'rgb'), api.localPointColor(worldCloud[0], 'source'));
  for (const patch of [{frame: 'map'}, {registration: 'latest'}, {stamp_ns: '0'}, {count: 1}, {registration: 'same_frame'}]) {
    ck.rgbd_cloud = {...cloud, ...patch};
    assert.deepEqual(Array.from(geometry().counts), [1, 1, 1, 0]);
  }
  ck.rgbd_cloud = {...cloud, rgb8_b64: 'bad'};
  assert.equal(geometry().rgbCount, 0);
  assert.equal(geometry().worldCloud.length, 4);
  // Identical measured returns collapse to one point. Dark RGB values are valid.
  ck.rgbd_cloud = null;
  ck.cloud_3d = [[1, .2, -.12, 0], [2, 1, .3, 1]];
  ck.colored_lidar_cloud = {...cloud, source_id: 'lidar_camera_rgb', topic: '/colored',
    image_topic: '/rgb', lidar_id_b64: Buffer.from([0, 1]).toString('base64'),
    pixel_uv_b64: Buffer.from([1,0,2,0,254,0,4,1]).toString('base64')};
  const colored = geometry();
  assert.equal(colored.worldCloud.length, 3);
  assert.equal(colored.lidarRgbCount, 2);
  const hits = colored.worldCloud.filter(p => p.lidarRgb);
  assert.deepEqual(Array.from(hits, p => [p.srcCode, ...p.pixel]), [[0,1,2], [1,254,260]]);
  assert.deepEqual(Array.from(hits, p => api.localPointColor(p, 'rgb')), ['rgb(12,34,56)', 'rgb(0,0,0)']);
  assert.equal(hits[0].imageTopic, '/rgb');
  ck.colored_lidar_cloud.rgb8_b64 = '';
  assert.equal(geometry().worldCloud.length, 2);
  assert.equal(geometry().lidarRgbCount, 0);
});

function loadExplorationLocal() {
  const noOp = () => {};
  const created = [];
  const sandbox = {
    module: {exports: {}},
    exports: {},
    window: {devicePixelRatio: 1},
    document: {
      getElementById: () => ({hidden: false, setAttribute: noOp, getAttribute: () => 'false'}),
      createElement: () => {
        let imgData = null;
        const ctx = {
          createImageData: (w, h) => ({data: new Uint8ClampedArray(w * h * 4)}),
          putImageData: data => { imgData = data; },
        };
        const canvas = {width: 0, height: 0, getContext: () => ctx, get imageData() { return imgData; }};
        created.push(canvas);
        return canvas;
      },
    },
    requestAnimationFrame: fn => fn(),
  };
  const src = readFileSync(new URL('../console/web/exploration-local.js', import.meta.url), 'utf8');
  runInNewContext(src, sandbox);
  return {...sandbox.module.exports, created};
}

function loadConsoleEdgeMap() {
  const src = readFileSync(new URL('../console/web/map.js', import.meta.url), 'utf8');
  const sandbox = {module: {exports: {}}, exports: {}, window: undefined, document: undefined, Math, Number, Array, Object, Int32Array, Float32Array};
  runInNewContext(src, sandbox);
  return sandbox.module.exports;
}

function loadExplorationMissionHelpers() {
  const src = readFileSync(new URL('../console/web/exploration-mission.js', import.meta.url), 'utf8');
  const sandbox = {module: {exports: {}}, exports: {}, window: undefined, document: undefined, Math, Number, Array, Object, Date};
  runInNewContext(src, sandbox);
  return sandbox.module.exports;
}

test('calibration corridor state fuses live view_plan, historical steps, 6-stage progress and canvas hit-testing', () => {
  const station = {
    task_id: 'cal-live-1',
    state: 'CALIBRATING',
    phase: 'RECORDING',
    samples: 3,
    method: {id: 'four_hole_board', target: 'four_hole_board', min_fit: 3, min_holdout: 2},
    board_geometry: {confirmed: true},
    capture_feedback: {
      captured_lateral_left_m: 0.31,
      captured_lateral_right_m: 0.08,
      minimum_lateral_each_m: 0.28,
      captured_rgb_cells: 'top_left, middle_center',
      view_plan: {
        planner_version: '1.5.0',
        rejected: {outside_observed_clearance: 2},
        navigation_context: {
          robot: {x: 0, y: 0, yaw: 0},
          nearest_observed_m: {front: 1.8, front_left: 1.5, left: 1.2, rear: 1.4, right: 1.2, front_right: 1.5},
          target: {position_m: [1.6, 0.0, 0.45]},
        },
        scene_slice: {
          nodes: [
            {id: 'target', label: 'four_hole_board', position_m: [0, 0, 1.6]},
            {id: 'capture_zone', label: 'active_capture_corridor'},
          ],
          edges: [['target', 'guards', 'capture_zone']],
        },
        view_options: [
          {
            ref: 'view-right-low-risk',
            path: [[0, 0], [0.22, -0.38]],
            base_xy_yaw: [0.22, -0.38, 0.24],
            corridor_risk: 0.14,
            preferred_zone: 0.88,
            semantic_cost: 1.56,
            clearance_margin_m: 0.29,
            board_lateral_m: 0.34,
            new_rgb_cells: 3,
            fills_missing_side: true,
          },
        ],
      },
    },
  };
  const task = {
    id: 'cal-live-1',
    state: 'RUNNING',
    steps: [
      {tool: 'inspect_calibration_view', status: 'SUCCEEDED', operation_id: 'cal-live-1/step/1', evidence: {front_placement_confirmed: true}},
      {
        tool: 'move_to_pose',
        status: 'SUCCEEDED',
        operation_id: 'cal-live-1/step/2',
        args: {x: -0.15, y: 0.32, yaw: -0.2},
        physical_cap: {effect: 'actuation'},
        physical_pin: {class: 'physical', reservation_id: 'cal-live-1/step/2', verifier_id: 'pose_witness'},
        evidence: {outcome: 'arrived', verifier_id: 'pose_witness', verification: {operation_id: 'cal-live-1/step/2'}},
      },
    ],
  };

  const corridor = calibrationMotion.corridorState(task, station, {});
  assert.equal(corridor.visible, true);
  assert.equal(corridor.hasGuardsEdge, true);
  assert.equal(corridor.verifiedStops.length, 1);
  assert.equal(corridor.phases.length, 6);
  assert.equal(corridor.phases.find(p => p.key === 'place').status, 'done');
  assert.equal(corridor.phases.find(p => p.key === 'plan').status, 'done');
  assert.equal(corridor.phases.find(p => p.key === 'move').status, 'done');
  assert.equal(corridor.phases.find(p => p.key === 'record').status, 'active');

  const calls = [];
  const mockCtx = new Proxy({}, {get: (_, prop) => (...args) => calls.push([prop, args])});
  const mockCanvas = {clientWidth: 420, clientHeight: 240, width: 0, height: 0, getContext: () => mockCtx};
  const layout = CalibrationCorridorMap.paintCorridorCanvas(mockCanvas, corridor, 'semantic', 0);
  assert.equal(layout.mode, 'spatial');
  assert.equal(layout.candidates.length, 1);
  const summary = CalibrationCorridorMap.formatCandidateSummary(corridor.viewOptions[0], 0);
  assert.match(summary, /走廊风险 0\.14.*偏好度 0\.88.*条件代价 1\.56.*补缺侧基线/);

  // Historical fallback when station.capture_feedback is empty
  const archivedTask = {
    id: 'cal-archived',
    state: 'SUCCEEDED',
    steps: [
      {tool: 'plan_capture_views', status: 'SUCCEEDED', evidence: station.capture_feedback.view_plan},
      {tool: 'verify_sensor_extrinsics', status: 'SUCCEEDED', evidence: {verified: true, revision: 'rev-1'}},
    ],
  };
  const archivedCorridor = calibrationMotion.corridorState(
    archivedTask,
    {...station, task_id: 'cal-archived', state: 'VERIFIED', samples: 5, capture_feedback: null},
    {},
  );
  assert.equal(archivedCorridor.visible, true);
  assert.equal(archivedCorridor.viewOptions.length, 1);
  assert.ok(archivedCorridor.phases.every(p => p.status === 'done'));
});

test('exploration semantic map layers preserve default pixels, enforce monotonic obstacle veto, and flip on TTL expiry', () => {
  const {semanticCellColor, inspectSemanticCell, gridTiles} = loadExplorationLocal();
  const grid = {
    width: 4,
    height: 1,
    resolution: 0.5,
    origin_x: 0,
    origin_y: 0,
    origin_yaw: 0,
    frame: 'odom',
    cells: [-1, 0, 0, 100],
  };
  const sem = {
    source_ref: 'c'.repeat(64),
    stale: false,
    risk_block: 0.80,
    min_traversable: 0.35,
    risk_weight: 4.0,
    pref_weight: 2.5,
    // Cell 1: preferred low-risk corridor; Cell 2: semantically hazardous free space; Cell 3: geometric wall with fake 0 risk
    risk: [0.34, 0.05, 0.91, 0.0],
    traversable: [0.65, 0.96, 0.20, 1.0],
    preferred: [0.35, 0.90, 0.10, 1.0],
    summary: {robot_on_preferred: true},
  };

  // 1. Occupancy mode is pixel-identical to legacy 3-color palette
  assert.deepEqual(Array.from(semanticCellColor(-1, 0, sem, 'occupancy')), [34, 52, 46, 255]);
  assert.deepEqual(Array.from(semanticCellColor(0, 1, sem, 'occupancy')), [100, 127, 110, 255]);
  assert.deepEqual(Array.from(semanticCellColor(100, 3, sem, 'occupancy')), [191, 202, 182, 255]);

  // 2. Monotonic obstacle veto: cell 3 (occupied=100) never turns green even when semantic risk=0, preferred=1
  for (const mode of ['occupancy', 'risk', 'preferred', 'admitted']) {
    const wall = Array.from(semanticCellColor(100, 3, sem, mode));
    const freeSafe = Array.from(semanticCellColor(0, 1, sem, mode));
    assert.notDeepEqual(wall, freeSafe, `wall must remain distinct from safe corridor in ${mode}`);
    for (let i = 0; i < 4; i++) {
      const c = Array.from(semanticCellColor(grid.cells[i], i, sem, mode)).slice(0, 3);
      assert.notDeepEqual(c, [167, 232, 243], 'must not collide with local 3D vehicle landmark color');
      assert.notDeepEqual(c, [133, 217, 238], 'must not collide with planar vehicle landmark color');
    }
  }

  // 3. Fresh vs stale TTL transition on cell 2 (geometrically free, semantically high-risk)
  const freshTile = gridTiles(grid, sem, 'admitted').imageData.data;
  assert.deepEqual([...freshTile.slice(8, 12)], [222, 146, 62, 255]);
  const staleSem = {...sem, stale: true};
  const staleTile = gridTiles(grid, staleSem, 'admitted').imageData.data;
  assert.deepEqual([...staleTile.slice(8, 12)], [118, 148, 136, 255]);

  // 4. Interactive cell inspector reports ROAM channels, conditional multiplier, and TTL fallback
  const toGrid = ([x, y]) => [x / 0.5, y / 0.5];
  const freshPick = inspectSemanticCell([1.25, 0.25], {grid, semantic_costmap: sem}, {toGrid});
  assert.equal(freshPick.admitted, false);
  assert.equal(freshPick.verdict, '语义高危禁入');
  assert.ok(freshPick.multiplier > 5.5);

  const detourPick = inspectSemanticCell(
    [1.25, 0.25],
    {grid, semantic_costmap: {...sem, risk: [0.34, 0.05, 0.20, 0.0], traversable: [0.65, 0.96, 0.90, 1.0], summary: {robot_on_preferred: false}}},
    {toGrid},
  );
  const onTrailPick = inspectSemanticCell(
    [1.25, 0.25],
    {grid, semantic_costmap: {...sem, risk: [0.34, 0.05, 0.20, 0.0], traversable: [0.65, 0.96, 0.90, 1.0], summary: {robot_on_preferred: true}}},
    {toGrid},
  );
  assert.ok(onTrailPick.multiplier > detourPick.multiplier, 'off-trail penalty lifts when robot is already detouring');

  const stalePick = inspectSemanticCell([1.25, 0.25], {grid, semantic_costmap: staleSem}, {toGrid});
  assert.equal(stalePick.admitted, true);
  assert.equal(stalePick.multiplier, 1.0);
  assert.equal(stalePick.verdict, '先验过期降级放行');
});

test('main console EdgeMap computes obstacle clearance field and rotated world cursor inspection', () => {
  const EdgeMap = loadConsoleEdgeMap();
  const grid = {
    frame: 'map',
    width: 5,
    height: 5,
    resolution: 0.2,
    origin_x: 1.0,
    origin_y: 2.0,
    origin_yaw: 0,
    cells: Array(25).fill(0),
  };
  grid.cells[12] = 100; // Obstacle at center (u=2, v=2)
  const distances = EdgeMap.computeClearanceMeters(grid);
  assert.equal(distances[12], 0);
  assert.ok(Math.abs(distances[13] - 0.0) < 1e-6); // Immediate neighbor step=1 -> (1-1)*0.2 = 0m contact margin
  assert.ok(Math.abs(distances[14] - 0.2) < 1e-6); // Two cells away -> 0.20m clearance

  const state = {
    sources: {
      map: {data: grid, fresh: true},
      semantics: {
        data: {
          frame: 'map',
          zones: [{id: 'hall', label: '主走廊', bounds: [0.8, 1.8, 2.2, 3.2]}],
        },
        fresh: true,
      },
    },
  };
  const info = EdgeMap.inspectWorldPoint(1.9, 2.5, state);
  assert.equal(info.cell.u, 4);
  assert.equal(info.cell.v, 2);
  assert.match(info.text, /栅格 \(4, 2\).*自由通行 \(0\).*障碍净距 0\.20 m.*语义区 · 主走廊/);
});

test('long-horizon workbench enforces LingAo/quadruped steppable layer, zero-overlap label placement, and start-to-finish trail compaction', () => {
  const {semanticCellColor, inspectSemanticCell} = loadExplorationLocal();
  const {compactTrailPoints, createLabelPlacer} = loadExplorationMissionHelpers();

  const grid = {
    width: 3, height: 1, resolution: 0.5, origin_x: 0, origin_y: 0, origin_yaw: 0, frame: 'odom',
    cells: [0, 0, 100],
  };
  const baseSem = {
    source_ref: 'd'.repeat(64),
    stale: false,
    risk_block: 0.80,
    min_traversable: 0.35,
    risk_weight: 4.0,
    pref_weight: 2.5,
    steppable_weight: 3.0,
    risk: [0.06, 0.22, 0.0],
    traversable: [0.98, 0.86, 1.0],
    preferred: [0.90, 0.50, 1.0],
    steppable: [1.00, 0.48, 1.0],
    summary: {robot_on_preferred: true},
  };
  const toGrid = ([x, y]) => [x / 0.5, y / 0.5];

  // Cell 1 (curb_step=0.48) vetoed under LingAo wheeled (min_steppable=0.70), admitted under Go1 quadruped (min_steppable=0.35)
  const wheeledSem = {...baseSem, locomotion_profile: 'lingao_wheeled', min_steppable: 0.70};
  const quadSem = {...baseSem, locomotion_profile: 'quadruped_legged', min_steppable: 0.35, steppable_weight: 0.8};
  assert.deepEqual(Array.from(semanticCellColor(0, 1, wheeledSem, 'admitted')), [222, 146, 62, 255]);
  assert.deepEqual(Array.from(semanticCellColor(0, 1, quadSem, 'admitted')), [96, 132, 116, 255]);

  const wheeledPick = inspectSemanticCell([0.75, 0.25], {grid, semantic_costmap: wheeledSem}, {toGrid});
  assert.equal(wheeledPick.admitted, false);
  assert.equal(wheeledPick.verdict, '地形越障禁入');
  assert.match(wheeledPick.text, /Step 0\.48/);

  const quadPick = inspectSemanticCell([0.75, 0.25], {grid, semantic_costmap: quadSem}, {toGrid});
  assert.equal(quadPick.admitted, true);
  assert.equal(quadPick.verdict, '普通自由准入');

  // Label collision avoidance: 8 tightly clustered campus POIs never overlap each other
  const mockCtx = {font: '', measureText: text => ({width: text.length * 12})};
  const placer = createLabelPlacer(mockCtx, 640, 420);
  const placed = [];
  for (let i = 0; i < 8; i++) {
    const res = placer.place(200 + (i % 2) * 5, 180 + Math.floor(i / 2) * 4, 6, `校园地标测试点_${i + 1}`);
    if (res) placed.push(res.box);
  }
  assert.ok(placed.length >= 2 && placed.length < 8, 'overlapping low-priority labels are cleanly suppressed once space saturates');
  for (let i = 0; i < placed.length; i++) {
    for (let j = i + 1; j < placed.length; j++) {
      const a = placed[i], b = placed[j];
      const overlaps = a[0] < b[0] + b[2] && a[0] + a[2] > b[0] && a[1] < b[1] + b[3] && a[1] + a[3] > b[1];
      assert.equal(overlaps, false, `label boxes ${i} and ${j} must never overlap`);
    }
  }

  // Long-horizon trail compaction preserves exact start [0, 0] and final [400, 0] within <= 2400 points
  const trail = [];
  for (let i = 0; i <= 8000; i++) compactTrailPoints(trail, [i * 0.05, 0], 2400);
  assert.ok(trail.length <= 2400);
  assert.deepEqual(trail[0], [0, 0]);
  assert.deepEqual(trail.at(-1), [400, 0]);
});

test('six-map interactive atlas supports steppable & safety_envelope colormaps, live wheeled/quadruped preview, and entity hit-testing', () => {
  const {
    semanticCellColor,
    inspectSemanticCell,
    gridTiles,
    computeGridClearanceMeters,
    applyPreviewLocomotionProfile,
  } = loadExplorationLocal();
  const {hitTestMapAtlasEntity} = loadExplorationMissionHelpers();

  const grid = {
    width: 5, height: 5, resolution: 0.2, origin_x: 0, origin_y: 0, origin_yaw: 0, frame: 'odom',
    cells: Array(25).fill(0),
  };
  grid.cells[0] = 100; // Wall at (0, 0)
  const clearance = computeGridClearanceMeters(grid);
  assert.equal(clearance.meters[0], 0);
  assert.ok(clearance.meters[1] < 0.30, 'adjacent cell is inside 0.30m hard collision radius');
  assert.ok(clearance.meters[24] > 0.65, 'far corner is outside 0.55m preferred safety envelope');

  // Mode 3: Safety envelope colormap transitions red -> amber -> emerald as envelope slider changes
  const nearWallColor = Array.from(semanticCellColor(0, 1, null, 'safety_envelope', clearance.meters, 0.55));
  const midGapColor = Array.from(semanticCellColor(0, 2, null, 'safety_envelope', clearance.meters, 0.55));
  const clearColor = Array.from(semanticCellColor(0, 24, null, 'safety_envelope', clearance.meters, 0.55));
  assert.deepEqual(nearWallColor, [186, 68, 62, 255]);
  assert.deepEqual(midGapColor, [214, 150, 62, 255]);
  assert.ok(clearColor[1] > clearColor[0], 'high-clearance cells render emerald green');

  // Mode 4: Steppable colormap & live wheeled <-> quadruped preview switcher
  const sem = {
    source_ref: 'e'.repeat(64),
    stale: false,
    locomotion_profile: 'lingao_wheeled',
    min_steppable: 0.70,
    steppable_weight: 3.0,
    risk: Array(25).fill(0.08),
    traversable: Array(25).fill(0.95),
    preferred: Array(25).fill(0.80),
    steppable: Array(25).fill(1.0).map((v, i) => (i === 12 ? 0.45 : v)),
  };
  const wheeledStepTile = gridTiles(grid, sem, 'steppable', {previewLocomotion: 'lingao_wheeled'}).imageData.data;
  const quadStepTile = gridTiles(grid, sem, 'steppable', {previewLocomotion: 'quadruped_legged'}).imageData.data;
  assert.deepEqual([...wheeledStepTile.slice(12 * 4, 12 * 4 + 4)], [226, 124, 54, 255], 'curb vetoed in wheeled preview');
  assert.deepEqual([...quadStepTile.slice(12 * 4, 12 * 4 + 4)], [88, 164, 148, 255], 'curb admitted in Go1 quadruped preview');

  const previewed = applyPreviewLocomotionProfile(sem, 'quadruped_legged');
  assert.equal(previewed.min_steppable, 0.35);
  const pickQuad = inspectSemanticCell([0.5, 0.5], {grid, semantic_costmap: sem}, {toGrid: ([x, y]) => [x / 0.2, y / 0.2]}, {previewLocomotion: 'quadruped_legged'});
  assert.equal(pickQuad.admitted, true);
  assert.match(pickQuad.text, /\[四足Go1预览\].*净距/);

  // Mode 2 & Mode 6: Interactive hit-testing on landmarks, avoid zones, and topological structures
  const mission = {
    map_atlas: {
      landmarks: [
        {id: 'poi-lobby', name: '教学楼门厅', status: 'confirmed', environment: 'indoor', anchor: [-1.65, 0.0], entrance_pose: [-0.95, -0.05, 3.07], view_count: 6, baseline_m: 1.85},
      ],
      safety_envelope: {
        avoid_regions: [{center: [1.65, 1.25], radius: 0.33}],
      },
      topology: {
        nodes: [{id: 'n-plaza', label: '校园前广场', xy: [11.45, 0.0], is_landmark: true}],
        structures: [{id: 'bldg-teaching', name: '教学楼', center: [-5.0, 0.0], bounds: [-12.0, -8.0, 2.0, 8.0], loopable: true}],
      },
    },
  };
  const hitLm = hitTestMapAtlasEntity([-0.98, -0.02], mission, 0.8);
  assert.equal(hitLm.kind, 'landmark');
  assert.deepEqual(Array.from(hitLm.commands), ['前往教学楼门厅']);

  const hitAvoid = hitTestMapAtlasEntity([1.62, 1.22], mission, 0.8);
  assert.equal(hitAvoid.kind, 'avoid');

  const hitBldg = hitTestMapAtlasEntity([-6.0, 2.0], mission, 0.8);
  assert.equal(hitBldg.kind, 'structure');
  assert.ok(hitBldg.commands.includes('顺时针绕着教学楼转一圈'));
});

test('SDD-071 console deduplicates monitor/field views and supports Mid-360 3D point cloud orbit + 3D pan + reset', () => {
  const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
  const fieldHtml = readFileSync(new URL('../console/web/field-review.html', import.meta.url), 'utf8');
  const appJs = readFileSync(new URL('../console/web/app.js', import.meta.url), 'utf8');

  // 1. No duplicate #field / 现场感知 nav tab in index.html, and field-review.html does not duplicate #map-stage
  assert.match(indexHtml, /id="nav-live"\s+href="#monitor">实时监控<\/a>/);
  assert.doesNotMatch(indexHtml, /id="nav-field"|href="#field"/);
  assert.match(indexHtml, /id="raw-cloud3d"/);
  assert.doesNotMatch(fieldHtml, /id="map-stage"|cockpit\.js/);
  assert.match(fieldHtml, /id="open-live-monitor"\s+class="live-cta"\s+href="\.\/index\.html#monitor"/);
  assert.match(appJs, /\['field','live'\]\.includes\(rawHash\(\)\)/);

  // 2. Load cockpit.js in an isolated VM and verify 3D Mid-360 orbit rotation, 1:1 3D pan, zoom & reset
  const cockpitSrc = readFileSync(new URL('../console/web/cockpit.js', import.meta.url), 'utf8');
  const sandbox = { globalThis: null, Math, Number, Array, Object, Map, Set, Buffer, Uint8Array, DataView };
  sandbox.globalThis = sandbox;
  runInNewContext(cockpitSrc, sandbox);
  const ck = sandbox.EdgeCockpit;
  assert.ok(ck && typeof ck.createCamera3D === 'function');

  const cam = ck.createCamera3D({ az: -0.66, el: 0.56, dist: 4.0 });
  const focal = 260, cx = 162, cy = 112;
  const basis0 = ck.computeCamera3DBasis(cam, [0, 0, 0.22], 0);
  const p0 = ck.projectPoint3D(0, 0, 0.22, basis0, cx, cy, focal);
  assert.ok(Math.abs(p0.sx - cx) < 1e-6 && Math.abs(p0.sy - cy) < 1e-6, 'origin projects to screen center before pan');

  // Panning right (+40 px) and down (+25 px) translates the 3D target so the origin shifts (+40, +25) px on screen
  ck.panCamera3D(cam, 40, 25, basis0, focal);
  assert.ok(Math.hypot(cam.panX, cam.panY, cam.panZ) > 0.1, '3D pan updates XYZ target offset');
  const basisPan = ck.computeCamera3DBasis(cam, [0, 0, 0.22], 0);
  const pPan = ck.projectPoint3D(0, 0, 0.22, basisPan, cx, cy, focal);
  assert.ok(Math.abs((pPan.sx - p0.sx) - 40) < 0.8, `expected +40px horizontal pan, got ${pPan.sx - p0.sx}`);
  assert.ok(Math.abs((pPan.sy - p0.sy) - 25) < 0.8, `expected +25px vertical pan, got ${pPan.sy - p0.sy}`);

  // Orbit rotation changes 3D point screen projection
  const samplePt = [1.4, -0.5, 0.75];
  const beforeOrbit = ck.projectPoint3D(...samplePt, basisPan, cx, cy, focal);
  ck.orbitCamera3D(cam, 55, -30);
  const basisOrbit = ck.computeCamera3DBasis(cam, [0, 0, 0.22], 0);
  const afterOrbit = ck.projectPoint3D(...samplePt, basisOrbit, cx, cy, focal);
  assert.ok(Math.hypot(afterOrbit.sx - beforeOrbit.sx, afterOrbit.sy - beforeOrbit.sy) > 12, 'orbit rotates 3D Mid-360 points');

  // Zoom & Reset restore clean initial camera and zero 3D pan
  ck.zoomCamera3D(cam, 0.75);
  assert.ok(cam.dist < 4.0);
  ck.resetCamera3D(cam);
  assert.deepEqual([cam.panX, cam.panY, cam.panZ], [0, 0, 0]);
  assert.equal(cam.dist, 4.0);

  // 3. Verify Mid-360 3D point cloud spec builder for single radar, dual radar, and scan fallback
  const specDual = ck.buildMid360CloudSpec({
    sensorId: 'front_mid360',
    mode: 'dual3d',
    frameData: {
      polar: { points_3d: [[0.9, 0.2, 0.55], [1.2, -0.3, 0.92]] },
      peer_points_3d: [[-1.1, 0.1, 0.48]],
    },
  });
  assert.equal(specDual.hasRawCloud, true);
  assert.equal(specDual.points.length, 3);
  assert.ok(specDual.zMax > 0.9);

  const specFallback = ck.buildMid360CloudSpec({
    sensorId: 'front_mid360',
    mode: '3d',
    frameData: {
      polar: null,
      fused_scan: {
        range_min: 0.12,
        range_max: 12.0,
        angle_min: -Math.PI,
        angle_increment: (Math.PI * 2) / 360,
        ranges: Array.from({ length: 360 }, (_, i) => (Math.abs(i - 180) < 40 ? 1.72 : 1.55)),
      },
    },
  });
  assert.equal(specFallback.points.length, 0, 'a planar scan supplies no measured height');
  assert.equal(specFallback.zMax, null);
  assert.match(specFallback.sourceNote, /二维融合扫描/);
  const rearAndDepthOnly = { cockpit: { cloud_3d: [[0.1, 1, 0.2, 1], [1, 0, 0.4, 2]] } };
  const missingFront = ck.buildMid360CloudSpec({sensorId: 'front_mid360', snapshot: rearAndDepthOnly});
  assert.equal(missingFront.points.length, 0);
  assert.equal(missingFront.nearestM, null);
  const available = ck.buildMid360CloudSpec({sensorId: 'raw_lidar', snapshot: rearAndDepthOnly});
  assert.deepEqual(Array.from(available.points, p => p.src), [1]);
  assert.match(available.sourceNote, /后 Mid-360/);
  assert.doesNotMatch(available.sourceNote, /前 Mid-360/);
});

test('LingAo URDF 3D and 2D model preserves measured URDF dimensions, CAD sensor poses, and backface culling', () => {
  const model = require('../console/web/lingao-urdf-model.js');
  assert.equal(model.URDF_SPEC.name, 'lingao_mid360');
  assert.equal(model.URDF_SPEC.chassis.length, 0.467);
  assert.equal(model.URDF_SPEC.wheels.joints.length, 4);
  assert.ok(Math.abs(model.URDF_SPEC.sensors.front_mid360.rpy[1] - 0.6977) < 1e-4);

  const localFaces = model.getLocalModelFaces();
  assert.ok(localFaces.length >= 150, 'cylindrical wheels + Mid-360 cones + D435 capsule + chassis hull');

  const drawQueue = [];
  const pushed = model.pushRobot3D(
    drawQueue,
    { x: 0, y: 0, yaw: 0.25 },
    (wx, wy, wz) => ({ sx: 320 + wx * 120, sy: 240 - wy * 120 - wz * 120, cz: 3.5 - wx * 0.5 }),
    [-2.5, -1.2, 1.8]
  );
  assert.ok(pushed > 60 && pushed < localFaces.length, 'backface culling removes hidden rear/bottom faces');
  assert.ok(drawQueue.length === pushed + 1, 'includes ground contact shadow');
});

test('SDD-071 AC-17 resolvePlannedPaths unifies ROS Path, calibration corridor with rigid boot->odom anchoring, and mission waypoints', () => {
  const sandbox = {Buffer, Uint8Array, DataView};
  runInNewContext(readFileSync(new URL('../console/web/cockpit.js', import.meta.url), 'utf8'), sandbox);
  const api = sandbox.EdgeCockpit;

  // 1. Calibration corridor anchored rigidly from boot_odom into odom
  const cache = {key: null, dx: 0, dy: 0, dyaw: 0, cos: 1, sin: 0};
  const corridor = {
    visible: true,
    navigationContext: {
      stamp_ns: '1796095515000000000',
      robot: {x: 0.0, y: 0.0, yaw: 0.0},
      target: {position_m: [2.2, 0.0, 0.5], normal: [-1, 0, 0]},
    },
    viewOptions: [
      {ref: 'view-1', path: [[0, 0], [-0.4, 0.3]], base_xy_yaw: [-0.4, 0.3, -0.15], corridor_risk: 0.18, clearance_margin_m: 0.42},
      {ref: 'view-2', path: [[0, 0], [-0.5, -0.35]], base_xy_yaw: [-0.5, -0.35, 0.18], corridor_risk: 0.35, clearance_margin_m: 0.31},
    ],
    activeTargetXY: [-0.5, -0.35],
    verifiedStops: [{xy: [0, 0]}],
  };
  const r0 = {x: 1.0, y: 2.0, yaw: Math.PI / 2};
  const p0 = api.resolvePlannedPaths({}, corridor, 'odom', r0, cache);
  assert.equal(p0.primary.kind, 'calibration');
  assert.equal(p0.primary.ref, 'view-2');
  assert.equal(p0.alternatives.length, 1);
  // Under +90 deg yaw rotation: (-0.5, -0.35) -> (+0.35, -0.5) shifted by (1, 2) => (1.35, 1.5)
  assert.ok(Math.abs(p0.primary.goal.x - 1.35) < 1e-6);
  assert.ok(Math.abs(p0.primary.goal.y - 1.50) < 1e-6);
  assert.ok(Math.abs(p0.targetBoard.x - 1.0) < 1e-6);
  assert.ok(Math.abs(p0.targetBoard.y - 4.2) < 1e-6);

  // Moving robot along path keeps the anchored plan locked to the floor
  const p1 = api.resolvePlannedPaths({}, corridor, 'odom', {x: 1.2, y: 1.7, yaw: Math.PI / 2 + 0.1}, cache);
  assert.ok(Math.abs(p1.primary.goal.x - 1.35) < 1e-6);
  assert.ok(Math.abs(p1.primary.goal.y - 1.50) < 1e-6);

  // 2. Fresh ROS nav_msgs/Path takes priority when present in same frame
  const pRos = api.resolvePlannedPaths({
    planned_path: {
      source: '/edge/planned_path',
      frame: 'odom',
      fresh: true,
      points: [{x: 0, y: 0}, {x: 1.2, y: 0.4, yaw: 0.3}],
    },
  }, null, 'odom', {x: 0, y: 0, yaw: 0});
  assert.equal(pRos.primary.kind, 'ros_path');
  assert.equal(pRos.primary.points.length, 2);
  assert.equal(pRos.primary.goal.x, 1.2);

  // 3. Active mission waypoint fallback
  const pMission = api.resolvePlannedPaths({
    missions: [{state: 'RUNNING', steps: [{state: 'SUCCEEDED', x: 0.5, y: 0}, {state: 'RUNNING', x: 1.5, y: 0.8}]}],
  }, null, 'odom', {x: 0.5, y: 0.0, yaw: 0});
  assert.equal(pMission.primary.kind, 'mission');
  assert.equal(pMission.primary.points.length, 2);
  assert.equal(pMission.primary.goal.x, 1.5);
  assert.equal(pMission.primary.goal.y, 0.8);
});

test('SDD-071 AC-18: calibration workbench is isolated into dedicated #calibration tab without leaking across other tabs', () => {
  const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
  const appJs = readFileSync(new URL('../console/web/app.js', import.meta.url), 'utf8');
  const calJs = readFileSync(new URL('../console/web/calibration.js', import.meta.url), 'utf8');
  const hilJs = readFileSync(new URL('../console/web/interaction-center.js', import.meta.url), 'utf8');

  // 1. Dedicated top-level nav tab #nav-calibration and <section id="calibration"> wrapping #calibration-panel
  assert.match(indexHtml, /id="nav-calibration"\s+href="#calibration"\s+hidden>传感器标定/);
  assert.match(indexHtml, /<section id="calibration"[^>]*hidden>[\s\S]*?<aside id="calibration-panel"[\s\S]*?<\/aside>\s*<\/section>\s*<section id="sessions"/);
  assert.match(indexHtml, /id="monitor-cal-open-tab"[^>]*href="#calibration"/);

  // 2. app.js routes #calibration exclusively and hides #calibration-panel on non-calibration tabs while keeping background refresh
  assert.match(appJs, /if\(name==='calibration'\)return 'calibration';/);
  assert.match(appJs, /calibration:'nav-calibration'/);
  assert.match(appJs, /el\('calibration-panel'\)\.hidden=!onCalTab \|\| !!replay \|\| !calAvailable \|\| otherTask;/);
  assert.match(appJs, /if \(calAvailable && !replay && liveOk\) refreshCalibration\(\);/);
  assert.match(appJs, /svc\('ui\.calibration-guide'\)\?\.setPanelVisible\?\.\(!el\('calibration-panel'\)\.hidden\);/);

  // 3. calibration.js stops live JPEG camera/preflight polling off-tab and syncs #nav-calibration-dot
  assert.match(calJs, /if \(panelVisible\) CalibrationCamera\.connect\(station\);\s*else CalibrationCamera\.stop\(\);/);
  assert.match(calJs, /function setPanelVisible\(visible\)/);
  assert.match(calJs, /syncNavDot\(/);

  // 4. The board-form interaction targets the dedicated task page.
  assert.match(hilJs, /openCalibrationPage\(req\.context\?\.task_id/);
});

test('SDD-068: #monitor integrates six-layer ROAM atlas into 3D and 2D maps with monotonic veto and locomotion flip', () => {
  const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
  const atlasSource = readFileSync(new URL('../console/web/monitor-roam-atlas.js', import.meta.url), 'utf8');

  // 1. index.html embeds #monitor-six-map-deck inside <section id="monitor"> with all 6 modes
  const atlasManifest = JSON.parse(readFileSync(new URL('../console/web/plugins/manifest.json', import.meta.url), 'utf8'));
  assert.ok(atlasManifest.plugins.some(item => item.id === 'roam-atlas' && item.kind === 'legacy' && item.script.startsWith('/monitor-roam-atlas.js')), 'the atlas must be loaded by the plugin host');
  assert.doesNotMatch(indexHtml, /<script src="\/monitor-roam-atlas\.js/, 'index.html must not load the atlas directly');
  const monitorBlock = indexHtml.slice(indexHtml.indexOf('<section id="monitor"'));
  assert.match(monitorBlock, /id="monitor-six-map-deck"/);
  for (const mode of ['occupancy', 'landmarks', 'safety_envelope', 'roam', 'orthophoto', 'topology']) {
    assert.match(monitorBlock, new RegExp(`data-monitor-atlas="${mode}"`));
  }

  // 2. Load EdgeMonitorAtlas in clean VM sandbox
  const sandbox = {Math, Number, Array, Object, Set, Map, Float32Array, Int32Array, Date};
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  runInNewContext(atlasSource, sandbox);
  const atlas = sandbox.EdgeMonitorAtlas;
  assert.ok(atlas);

  const grid = {
    width: 6,
    height: 1,
    resolution: 0.25,
    origin_x: 0,
    origin_y: 0,
    origin_yaw: 0,
    frame: 'odom',
    cells: [-1, 0, 0, 0, 0, 100],
  };
  const pubMission = {
    semantic_costmap: {
      source_ref: 'd'.repeat(64),
      stale: false,
      risk_block: 0.80,
      min_traversable: 0.35,
      risk: [0.2, 0.08, 0.20, 0.90, 0.12, 0.0],
      traversable: [0.6, 0.95, 0.85, 0.20, 0.90, 1.0],
      preferred: [0.4, 0.90, 0.70, 0.10, 0.50, 1.0],
      // cell 2 is a 0.50 steppable curb/step: blocked for lingao_wheeled (>=0.70), admitted for quadruped_legged (>=0.35)
      steppable: [0.6, 0.95, 0.50, 0.20, 0.92, 1.0],
    },
  };

  // Monotonic obstacle veto: occupied cell 5 stays obstacle color even when semantic risk=0, steppable=1
  atlas.setMode('roam');
  atlas.setRoamSubmode('steppable');
  atlas.setLocomotion('lingao_wheeled');
  const wheelField = atlas.resolveRoamField(grid, {}, pubMission);
  const wallWheel = atlas.cellColorRgba(100, 5, wheelField);
  const freeSafeWheel = atlas.cellColorRgba(0, 1, wheelField);
  const curbWheel = atlas.cellColorRgba(0, 2, wheelField);
  assert.notDeepEqual(Array.from(wallWheel), Array.from(freeSafeWheel));
  assert.deepEqual(Array.from(curbWheel.slice(0, 3)), [232, 126, 56], 'lingao_wheeled warns on 0.50 steppable curb');

  // Locomotion switch flips 0.50 steppable curb from orange-blocked to teal-admitted
  atlas.setLocomotion('quadruped_legged');
  const legField = atlas.resolveRoamField(grid, {}, pubMission);
  const curbLeg = atlas.cellColorRgba(0, 2, legField);
  assert.deepEqual(Array.from(curbLeg.slice(0, 3)), [84, 178, 156], 'quadruped_legged admits 0.50 steppable curb');

  // Live fallback derivation (no survey-session mission) produces valid 3D floor RGBA fill styles
  const liveStyle = atlas.tileFillStyle3D({cellIdx: 1, dist: 1.2, clearanceM: 0.9}, grid, {}, {grid: true});
  assert.match(liveStyle, /^rgba\(\d+, \d+, \d+, 0\.\d+\)$/);

  // 3D vector overlay draws safely across all 6 modes and fuses semantic topology + NL task suggestions
  assert.match(monitorBlock, /id="monitor-semantic-ribbon"/);
  const snapshot = {
    sources: {
      semantics: {
        data: {
          frame: 'odom',
          current_zone: 'z1',
          nodes: [
            {id: 'n1', label: 'A门', xy: [0.5, 0.2], accessible: true},
            {id: 'n2', label: '走廊口', xy: [1.5, 0.2], accessible: true},
          ],
          edges: [
            {from: 'n1', to: 'n2', terrain: 'stairs', steppable: 0.48, width_m: 1.6},
          ],
          zones: [{id: 'z1', label: '实验室', kind: 'indoor', bounds: [0, -0.5, 2, 0.8]}],
          features: [{id: 'f1', label: '实验台', kind: 'furniture', xy: [0.8, 0.4], size: [0.6, 0.4]}],
        },
      },
    },
  };
  atlas.setLocomotion('lingao_wheeled');
  const entitiesWheel = atlas.collectAtlasEntities(snapshot, 'odom', {x: 0.4, y: 0.1, yaw: 0});
  assert.equal(entitiesWheel.currentZone?.label, '实验室');
  assert.equal(entitiesWheel.topoEdges[0].passable, false, 'stairs edge blocked for lingao_wheeled');
  assert.equal(entitiesWheel.features.length, 1);
  assert.ok(entitiesWheel.semanticItems.length >= 3);

  atlas.setLocomotion('quadruped_legged');
  const entitiesLeg = atlas.collectAtlasEntities(snapshot, 'odom', {x: 0.4, y: 0.1, yaw: 0});
  assert.equal(entitiesLeg.topoEdges[0].passable, true, 'stairs edge passable for quadruped_legged');

  const nodePrompts = atlas.suggestNaturalLanguageTasks({entityKind: 'node', label: 'A门'});
  assert.ok(nodePrompts.some(p => p.prompt === '前往A门'));
  const loopPrompts = atlas.suggestNaturalLanguageTasks({entityKind: 'structure', label: '教学楼', loop_traversable: true});
  assert.ok(loopPrompts.some(p => p.prompt.includes('顺时针绕着教学楼转一圈')));
  const obsPrompts = atlas.suggestNaturalLanguageTasks({entityKind: 'observation', label: '橙色器材箱'});
  assert.ok(obsPrompts.some(p => p.prompt.includes('橙色器材箱')));

  // Duplicate live observations with different evidenceRefs deduplicate by label & stay stable during brief frame drop
  sandbox.EdgeCockpitSemantics = {
    markers: snap => snap._obs || [],
  };
  const dupObsSnap = {
    _obs: [
      {kind: 'observation', label: '橙色器材箱', x: 1.0, y: 0.2, confidence: 0.85, evidenceRef: 'ref-a'},
      {kind: 'observation', label: '橙色器材箱', x: 1.01, y: 0.21, confidence: 0.96, evidenceRef: 'ref-b'},
      {kind: 'observation', label: '左侧实验台', x: -0.8, y: 0.5, confidence: 0.91, evidenceRef: 'ref-c'},
    ],
  };
  const deduped = atlas.collectAtlasEntities(dupObsSnap, 'odom', {x: 0, y: 0, yaw: 0});
  assert.equal(deduped.observations.length, 2, 'duplicate observations with same label must collapse to 1');
  assert.equal(deduped.observations.find(o => o.label === '橙色器材箱')?.confidence, 0.96);
  const heldAfterDrop = atlas.collectAtlasEntities({_obs: []}, 'odom', {x: 0, y: 0, yaw: 0});
  assert.equal(heldAfterDrop.observations.length, 2, 'observations stay held during brief frame drops to prevent UI flicker');
  delete sandbox.EdgeCockpitSemantics;

  const project = (x, y, z) => ({sx: 200 + x * 40, sy: 150 - y * 40 - z * 30, cz: 3});
  for (const mode of atlas.ATLAS_MODES) {
    atlas.setMode(mode);
    const drawn = [];
    const pickTargets = [];
    const ctx = new Proxy({}, {
      get: (_, prop) => {
        if (prop === 'measureText') return txt => ({width: String(txt).length * 7});
        return (...args) => drawn.push(prop);
      },
      set: () => true,
    });
    atlas.draw3DOverlay(ctx, project, snapshot, {x: 0.2, y: 0.1, yaw: 0}, 'odom', {pickTargets});
    if (mode === 'landmarks' || mode === 'safety_envelope' || mode === 'topology') {
      assert.ok(drawn.includes('stroke'), `${mode} must draw 3D vector overlay`);
    }
    if (mode === 'topology') {
      assert.ok(pickTargets.length >= 2, 'topology mode must register pickable 3D semantic entities');
    }
  }
});

test('SDD-080: EdgeMap decodes compact C++20 cells_rle occupancy grids for clearance and world cursor inspection', () => {
  const sandbox = {console, Math, Number, Int32Array, Int8Array, Float32Array, Array, Set, Map, JSON};
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  runInNewContext(readFileSync(new URL('../console/web/map.js', import.meta.url), 'utf8'), sandbox);
  const grid = {
    frame: 'odom',
    width: 10,
    height: 10,
    resolution: 0.1,
    origin_x: 0.0,
    origin_y: 0.0,
    origin_yaw: 0.0,
    cells_rle: [100, 10, 0, 80, -1, 10],
  };
  const clearance = sandbox.EdgeMap.computeClearanceMeters(grid);
  assert.ok(clearance && clearance.length === 100);
  assert.equal(grid.cells.length, 100);
  assert.equal(grid.cells[0], 100);
  assert.equal(grid.cells[55], 0);
  assert.equal(grid.cells[95], -1);
  const hit = sandbox.EdgeMap.inspectWorldPoint(0.55, 0.55, {sources: {map: {data: grid}}});
  assert.equal(hit.cell.occ, 0);
  assert.ok(hit.cell.clearanceM > 0.3);
});

test('SDD-088 instrument readouts, source age bars, module status dialog and shortcuts', () => {
  const indexHtml = readFileSync(new URL('../console/web/index.html', import.meta.url), 'utf8');
  const appJs = readFileSync(new URL('../console/web/app.js', import.meta.url), 'utf8');

  for (const id of ['metric-pos', 'metric-pos-y', 'metric-yaw', 'metric-speed', 'metric-action',
                    'metric-spark-pos', 'metric-spark-yaw', 'metric-spark-speed']) {
    assert.ok(indexHtml.includes('id="' + id + '"'), 'index.html must declare ' + id);
  }
  assert.ok(!indexHtml.includes('id="metric-spark-action"'), 'the action metric has no trend');
  assert.match(indexHtml, /<span class="axis"><i>X<\/i><b id="metric-pos">/);
  assert.match(appJs, /function renderMetrics\(/);
  assert.match(appJs, /pushMetricHistory\(s\)/);
  assert.match(appJs, /svg\.dataset\.empty='replay'/, 'replay must not draw a live trend');
  for (const id of ['metric-note-pos', 'metric-note-yaw', 'metric-note-speed']) {
    assert.ok(indexHtml.includes('id="' + id + '"'), 'index.html must declare ' + id);
  }
  assert.match(appJs, /function setTrendNote\(/, 'replay needs a visible placeholder');
  assert.match(appJs, /setTrendNote\(svg,'回放'\)/);

  assert.match(appJs, /node\('i','fresh-bar'\)/);
  assert.match(appJs, /item\.age_s\/ttl/);
  assert.match(appJs, /pills\.sort\(/);

  for (const id of ['module-status-btn', 'module-dialog', 'module-dialog-plugins',
                    'module-dialog-services', 'module-dialog-errors']) {
    assert.ok(indexHtml.includes('id="' + id + '"'), 'index.html must declare ' + id);
  }
  assert.doesNotMatch(indexHtml, /<form[^>]*id="module-dialog"/, 'the module dialog stays read-only');
  assert.match(appJs, /'模块 '\+info\.mounted\+'\/'\+info\.declared/);

  assert.match(appJs, /const tabs=\{'1':'sessions','2':'monitor','3':'review','4':'events'\};/);
  assert.match(appJs, /target\.tagName==='INPUT'/, 'shortcuts must not fire inside a field');
  assert.match(appJs, /event\.key==='m'/);
  assert.match(appJs, /event\.key==='t'/);
});
