// Analytical and VM-isolated frontend contract tests for SDD-063 live semantic map workbenches.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const require = createRequire(import.meta.url);
const calibrationMotion = require('../console/web/calibration-motion.js');
const CalibrationCorridorMap = require('../console/web/calibration-map.js');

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
