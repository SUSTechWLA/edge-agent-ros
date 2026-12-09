// SDD-095 P1-6 & P2-5: Console independent telemetry polling, client-side elapsed TTL expiry, and late pause/resume receipt guard.
import assert from 'node:assert/strict';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import { bootAppSandbox } from './system/known_map_browser.mjs';

test('SDD-095 P1-6: hung Survey witness query does not block /api/state polling, and elapsed browser time expires stopped state & disables task writes', async () => {
  let monoMs = 10_000;
  let stateCalls = 0;
  const surveyResolvers = [];
  const pausedTask = {
    id: 'nav-task-1',
    text: '前往东门',
    state: 'PAUSED',
    steps: [{ tool: 'navigate_survey_place', status: 'PAUSED', operation_id: 'nav-task-1/step/1' }],
  };
  const verifiedMission = {
    task_id: 'nav-task-1',
    operation_id: 'nav-task-1/step/1',
    motion_operation_id: 'leg-1',
    stop_witness: {
      verified: true,
      source: 'edge.gateway',
      task_id: 'nav-task-1',
      tool_operation_id: 'nav-task-1/step/1',
      operation_id: 'leg-1',
      gateway_operation_id: 'leg-1/waypoint/1',
      stamp_ns: '1700000000123456789',
      quiet_samples: 4,
    },
  };
  const makeState = () => ({
    mode: 'live',
    now: 200 + monoMs / 1000,
    cursor: 12,
    environment: 'hardware',
    task_proxy_mode: 'agent',
    exploration_mission_available: true,
    active_operation: null,
    missions: [],
    trail: [],
    sources: {
      odom: {
        fresh: true,
        ttl_s: 1.0,
        receive_age_s: 0.05,
        received_at: 200 + monoMs / 1000 - 0.05,
        stamp_s: 200 + monoMs / 1000 - 0.05,
        data: { v: 0.0, w: 0.0 },
      },
      operation: {
        fresh: true,
        ttl_s: 1.5,
        receive_age_s: 0.05,
        received_at: 200 + monoMs / 1000 - 0.05,
        data: { id: 'idle' },
      },
      scan: { fresh: true, ttl_s: 1.5, data: { ranges: [2.0] } },
      pose: { fresh: true, ttl_s: 1.5, data: { x: 0, y: 0, yaw: 0, frame: 'odom' } },
      perception: { fresh: true, ttl_s: 5.0, data: { mode: 'wheel_imu' } },
    },
  });

  let hangSurvey = false;
  const fetchImpl = async (path) => {
    const u = String(path);
    if (u === '/api/state') {
      stateCalls += 1;
      return Response.json(makeState());
    }
    if (u.startsWith('/api/exploration-mission')) {
      if (hangSurvey) {
        return new Promise((resolve) => {
          surveyResolvers.push(() => resolve(Response.json({ mission: verifiedMission, projection: { stale: false } })));
        });
      }
      return Response.json({ mission: verifiedMission, projection: { stale: false } });
    }
    if (u.startsWith('/api/events')) {
      return Response.json({ events: [] });
    }
    return Response.json({});
  };

  const { sandbox, getEl } = bootAppSandbox({ fetchImpl, initialHash: '#monitor' });
  sandbox.performance = { now: () => monoMs };
  await new Promise((r) => setImmediate(r));

  sandbox.renderTask(pausedTask);
  await runInNewContext('poll()', sandbox);

  const freshMotion = runInNewContext('describeTaskMotionState(taskRecord, live, motionMission)', sandbox);
  assert.equal(freshMotion.motionStatus, 'stopped');
  assert.equal(runInNewContext('liveTelemetryFresh(live)', sandbox), true);
  assert.equal(getEl('open-task').disabled, false);

  // 1. Hang Survey witness query (simulating 1.79s delay) and verify /api/state continues polling independently
  hangSurvey = true;
  runInNewContext('motionReadAt = 0', sandbox);
  const hungPoll = runInNewContext('poll()', sandbox);
  await new Promise((r) => setImmediate(r));
  const beforeTicks = stateCalls;

  monoMs += 360;
  await runInNewContext('poll()', sandbox);
  monoMs += 360;
  await runInNewContext('poll()', sandbox);
  assert.ok(stateCalls >= beforeTicks + 2, `expected /api/state to keep issuing requests while Survey hung, got ${stateCalls}`);

  while (surveyResolvers.length) surveyResolvers.shift()();
  await hungPoll;

  // 2. Stop /api/state updates and advance browser monotonic time by 1.79s (> odom 1.0s & operation 1.5s TTL)
  monoMs += 1790;
  getEl('task-modal').open = true;
  runInNewContext('expireStaleLiveReadouts()', sandbox);

  const expiredMotion = runInNewContext('describeTaskMotionState(taskRecord, live, motionMission)', sandbox);
  assert.equal(expiredMotion.motionStatus, 'unknown', 'expired telemetry must downgrade stopped -> unknown');
  assert.equal(expiredMotion.liveOdometryStatus, 'unknown');
  assert.equal(runInNewContext('liveTelemetryFresh(live)', sandbox), false);
  assert.equal(getEl('open-task').disabled, true, 'open-task must disable when telemetry expires');
  assert.equal(getEl('task-submit').disabled, true, 'task-submit must disable when telemetry expires');
  assert.match(getEl('task-feedback').textContent, /过期/);
});

test('SDD-095 P2-5: late pause and resume receipts for task A cannot hijack workbench after operator switches to task B', async () => {
  let releasePauseA = null;
  let releaseResumeA = null;
  const taskA = { id: 'task-A', text: '前往A点', state: 'RUNNING', steps: [] };
  const taskB = { id: 'task-B', text: '前往B点', state: 'RUNNING', steps: [] };

  const fetchImpl = async (path, opts = {}) => {
    const u = String(path);
    if (u === '/agent/pause') {
      const body = JSON.parse(opts.body);
      if (body.id === 'task-A') {
        return new Promise((resolve) => {
          releasePauseA = () => resolve(Response.json({ ...taskA, state: 'PAUSED' }));
        });
      }
    }
    if (u === '/agent/resume') {
      const body = JSON.parse(opts.body);
      if (body.id === 'task-A') {
        return new Promise((resolve) => {
          releaseResumeA = () => resolve(Response.json({ ...taskA, state: 'RUNNING' }));
        });
      }
    }
    return Response.json({ task_proxy_mode: 'agent', sources: {}, events: [] });
  };

  const { sandbox } = bootAppSandbox({ fetchImpl, initialHash: '#monitor' });
  await new Promise((r) => setImmediate(r));

  sandbox.renderTask(taskA);
  const pauseInflight = sandbox.pauseTaskById('task-A', '暂停A');
  await new Promise((r) => setImmediate(r));

  sandbox.renderTask(taskB);
  assert.equal(runInNewContext('taskRecord.id', sandbox), 'task-B');

  releasePauseA();
  const pausedA = await pauseInflight;
  assert.equal(pausedA.id, 'task-A');
  assert.equal(pausedA.state, 'PAUSED');
  assert.equal(runInNewContext('taskRecord.id', sandbox), 'task-B', 'late pause receipt for A must not overwrite B');

  const resumeInflight = sandbox.resumeTaskById('task-A');
  await new Promise((r) => setImmediate(r));
  releaseResumeA();
  await resumeInflight;
  assert.equal(runInNewContext('taskRecord.id', sandbox), 'task-B', 'late resume receipt for A must not overwrite B');
});
