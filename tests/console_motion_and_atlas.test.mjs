// SDD-090 AC-3 & AC-4: motion stop receipts, weak-network pending task reconciliation,
// ROAM overlay geometry/frame/freshness validation, and multi-instance entity binding.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import {bootAppSandbox} from './system/known_map_browser.mjs';
const hilSource = readFileSync(new URL('../console/web/interaction-center.js', import.meta.url), 'utf8');
const atlasSource = readFileSync(new URL('../console/web/monitor-roam-atlas.js', import.meta.url), 'utf8');

test('route and WGS84 answers are readable without opening the raw receipt', async () => {
  const {sandbox,getEl}=bootAppSandbox();
  await new Promise(resolve=>setImmediate(resolve));
  const render=step=>{
    sandbox.renderTask({id:'read-1',state:'SUCCEEDED',steps:[step]});
    function visible(el){
      if(!el || el.tagName==='DETAILS')return '';
      return [el.textContent,...(el.children||[]).map(visible)].join(' ');
    }
    return visible(getEl('task-status'));
  };
  const route=render({tool:'preview_survey_route',evidence:{motion_dispatched:false,
    destination:{name:'消防栓',entity_id:'hydrant-2'},map_ref:{frame:'map'},planned_length_m:2.3,
    planned_path:[[.1,0],[1,0],[2.4,0]],travel_time_reason:'no_verified_route_speed'}});
  for(const text of ['消防栓','hydrant-2','试算路程 2.30 m','3 个路径点','耗时未知'])assert.ok(route.includes(text),route);
  const gps=render({tool:'status',status_frame:'WGS84',evidence:{frame:'WGS84',source:'/rtk/fix',longitude:121.5,latitude:31.25}});
  assert.ok(gps.includes('经度 121.5000000° · 纬度 31.2500000°'));
});

test('a late refresh of the previous task cannot replace the newly accepted task',async()=>{
  let release;
  const old={id:'old',state:'WAITING',steps:[]},current={id:'new',state:'RUNNING',steps:[]};
  const {sandbox}=bootAppSandbox({fetchImpl:async path=>{
    if(String(path).startsWith('/agent/tasks?'))return new Promise(resolve=>{release=()=>resolve(Response.json(old));});
    return Response.json({task_proxy_mode:'agent',sources:{},events:[]});
  }});
  await new Promise(resolve=>setImmediate(resolve));
  sandbox.renderTask(old);
  const refreshing=sandbox.refreshTask(old.id);
  sandbox.renderTask(current);
  release();await refreshing;
  assert.equal(runInNewContext('taskRecord.id',sandbox),current.id);
});

test('a second operator sees the owner resume PAUSED, BLOCKED and RECOVERY_REQUIRED tasks',async()=>{
  let calls=0;
  const owner={id:'remote-task',state:'RUNNING',steps:[]};
  const {sandbox}=bootAppSandbox({fetchImpl:async path=>{
    if(String(path).startsWith('/agent/tasks?')){calls++;return Response.json(owner);}
    return Response.json({task_proxy_mode:'agent',sources:{},events:[]});
  }});
  await new Promise(resolve=>setImmediate(resolve));
  for(const state of ['PAUSED','BLOCKED','RECOVERY_REQUIRED']){
    sandbox.renderTask({...owner,state});
    await sandbox.refreshTrackedTask();
    assert.equal(runInNewContext('taskRecord.state',sandbox),'RUNNING');
  }
  sandbox.renderTask({...owner,state:'SUCCEEDED'});
  await sandbox.refreshTrackedTask();
  assert.equal(calls,3);
});

test('older same-task Survey responses cannot overwrite a newer leg or a new pause cycle',async()=>{
  const reads=[];
  const {sandbox}=bootAppSandbox({fetchImpl:async path=>{
    if(String(path).includes('exploration-mission?task_id='))return new Promise(resolve=>reads.push(resolve));
    return Response.json({task_proxy_mode:'agent',sources:{},events:[]});
  }});
  await new Promise(resolve=>setImmediate(resolve));
  const task={id:'race',state:'RUNNING',steps:[{tool:'navigate_survey_place',status:'RUNNING',operation_id:'race/1'}]};
  const body=leg=>Response.json({mission:{task_id:task.id,operation_id:'race/1',motion_operation_id:leg}});
  sandbox.renderTask(task);
  const old=sandbox.refreshMotionWitness(true),latest=sandbox.refreshMotionWitness(true);
  assert.equal(reads.length,2);
  reads[1](body('leg/2'));await latest;
  reads[0](body('leg/1'));await old;
  assert.equal(runInNewContext('motionMission.motion_operation_id',sandbox),'leg/2');
  const beforePause=sandbox.refreshMotionWitness(true);
  sandbox.renderTask({...task,state:'PAUSED'});
  reads[2](body('leg/before-pause'));await beforePause;
  assert.notEqual(runInNewContext('motionMission?.motion_operation_id',sandbox),'leg/before-pause');
});

test('SDD-090 AC-3: motion stop readout distinguishes dispatch pause, decelerating motion, observed stop, and unknown state', async () => {
  assert.doesNotMatch(hilSource, /\?\s*'任务已安全暂停，进度已保存/,
    'generic non-calibration pause must not claim physical vehicle stop without witness');
  assert.match(hilSource, /已停止派发新步骤并保存任务进度；底盘是否已停稳请核对同屏物理运动回执与速度读数/);

  const { sandbox } = bootAppSandbox();
  await new Promise(r => setImmediate(r));

  const pausedTask = {
    id: 'task-nav-pause-1',
    state: 'PAUSED',
    text: '前往东侧消防栓',
    steps: [
      { tool: 'navigate_survey_place', status: 'RUNNING', operation_id: 'task-nav-pause-1/step/1' },
    ],
  };

  // 1) Stale or missing odom -> unknown physical motion state
  const unknown = sandbox.describeTaskMotionState(pausedTask, { sources: { odom: { fresh: false, data: { speed: 0 } } } });
  assert.equal(unknown.dispatchStatus, 'paused');
  assert.equal(unknown.dispatchText, '已停止派发新步骤');
  assert.equal(unknown.motionStatus, 'unknown');
  assert.equal(unknown.liveOdometryStatus,'unknown');
  assert.equal(unknown.operationWitnessStatus,'unknown');
  assert.match(unknown.motionText, /物理运动状态未知.*task-nav-pause-1\/step\/1/);

  // 2) Fresh odom with non-zero velocity -> still decelerating / moving
  const stopping = sandbox.describeTaskMotionState(pausedTask, {
    now: '2026-12-07T04:01:02Z',
    sources: { odom: { fresh: true, stamp_s: 123.4, data: { v: 0.19, w: 0.01 } } },
  });
  assert.equal(stopping.motionStatus, 'moving');
  assert.equal(stopping.liveOdometryStatus,'moving');
  assert.match(stopping.motionText, /底盘正在移动.*0\.190 m\/s.*原操作 task-nav-pause-1\/step\/1/);

  // 3) Fresh odom with zero linear & angular velocity -> observed stopped with op ID, speed, and timestamp
  const quiet={sources:{odom:{fresh:true,stamp_s:127.4,data:{v:0.004,w:0.008}},operation:{fresh:true,data:{id:''}}}};
  const toolOp=pausedTask.steps[0].operation_id,leg='nav-leg/5';
  const witness={source:'edge.gateway',verified:true,task_id:pausedTask.id,tool_operation_id:toolOp,
    operation_id:leg,gateway_operation_id:leg+'/waypoint/1',stamp_ns:'1234500000',quiet_samples:5};
  const mission={task_id:pausedTask.id,operation_id:toolOp,motion_operation_id:leg,stop_witness:witness};
  const low=sandbox.describeTaskMotionState(pausedTask,quiet);
  assert.equal(low.motionStatus,'unknown');
  assert.equal(low.liveOdometryStatus,'low');
  assert.equal(low.operationWitnessStatus,'unknown');
  assert.match(low.liveOdometryText,/低速阈值.*0\.02 m\/s.*0\.05 rad\/s/);
  assert.equal(sandbox.describeTaskMotionState(pausedTask,quiet,{...mission,motion_operation_id:'leg/6'}).motionStatus,'unknown');
  const stale=sandbox.describeTaskMotionState(pausedTask,quiet,{...mission,projection:{stale:true}});
  assert.equal(stale.motionStatus,'unknown');
  assert.equal(stale.operationWitnessStatus,'unknown');
  assert.equal(stale.stopWitness,null);
  assert.equal(sandbox.describeTaskMotionState(pausedTask,{sources:{odom:{fresh:true,stamp_s:127,data:{v:0}}}},mission).motionStatus,'unknown');
  const stopped=sandbox.describeTaskMotionState(pausedTask,quiet,mission);
  assert.equal(stopped.motionStatus, 'stopped');
  assert.equal(stopped.operationWitnessStatus,'verified');
  const occupied={...quiet,sources:{...quiet.sources,operation:{fresh:true,data:{id:leg+'/waypoint/1'}}}};
  assert.equal(sandbox.describeTaskMotionState(pausedTask,occupied,mission).motionStatus,'unknown');
  for(const control of [{fresh:false,data:{id:'other-op'}},{fresh:false,data:{id:''}},null,{fresh:true,data:{}}]){
    const state={...quiet,active_operation:'other-op',sources:{...quiet.sources,operation:control}};
    assert.equal(sandbox.describeTaskMotionState(pausedTask,state,mission).motionStatus,'unknown');
    assert.equal(sandbox.describeTaskMotionState(pausedTask,{...state,active_operation:null},mission).motionStatus,'unknown');
  }
  assert.equal(sandbox.describeTaskMotionState(pausedTask,{...quiet,active_operation:'different-op'},mission).motionStatus,'unknown');
  assert.equal(stopped.liveOdometryStatus,'low');
  assert.match(stopped.motionText, /0\.004 m\/s.*采样 127.4.*停稳见证已核实.*原操作 task-nav-pause-1\/step\/1/);
  const legacy={now:124,sources:{odom:{fresh:true,received_at:123.8,data:{speed:0,yaw_rate:0.2}}}};
  const rotating=sandbox.describeTaskMotionState(pausedTask,legacy,mission);
  assert.equal(rotating.motionStatus,'moving');
  assert.equal(rotating.operationWitnessStatus,'verified');
  assert.equal(rotating.stampBasis,'控制台接收');
  assert.equal(rotating.stamp,'123.8');
  assert.equal(sandbox.describeTaskMotionState(pausedTask,{...legacy,now:126},mission).liveOdometryStatus,'unknown');
  assert.equal(sandbox.describeTaskMotionState(pausedTask,{now:124,sources:{odom:{fresh:true,data:{speed:0,yaw_rate:0}}}}).stampBasis,'状态快照');
  assert.equal(sandbox.describeTaskMotionState({...pausedTask,state:'RECOVERY_REQUIRED'},quiet).dispatchStatus,'blocked');
});

test('SDD-090 AC-3 & AC-4: pending task ID persists before POST, reconciles on reconnect, and #monitor submit keeps map view', async () => {
  let postCount = 0;
  let submittedIds = [];
  let backendTask = null;
  let dropResponse = true;
  let lookupUnavailable = false;

  const jsonResp = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  });

  const fetchImpl = async (url, init = {}) => {
    const u = String(url);
    if (u === '/api/state') {
      return jsonResp(200, {
        environment: 'hardware',
        robot_id: 'lingao-orin-nx',
        now: '2026-12-07T04:02:00Z',
        task_proxy_mode: 'proxy',
        sources: { odom: { fresh: true, data: { speed: 0, yaw_rate: 0 } } },
      });
    }
    if (u === '/agent/tasks' && init.method === 'POST') {
      postCount += 1;
      const parsed = JSON.parse(init.body);
      submittedIds.push(parsed.id);
      if (dropResponse) {
        // Backend accepted the task, then the HTTP response dropped!
        backendTask = { ...parsed, state: 'RUNNING', steps: [] };
        throw new Error('network timeout after backend commit');
      }
      backendTask = { ...parsed, state: 'RUNNING', steps: [] };
      return jsonResp(202, backendTask);
    }
    if (u.startsWith('/api/task-context?') || u.startsWith('/agent/tasks?')) {
      if(lookupUnavailable)return jsonResp(503,{error:'unavailable'});
      if (backendTask && u.includes(encodeURIComponent(backendTask.id))) {
        return jsonResp(200, u.startsWith('/api/task-context') ? { task: backendTask } : backendTask);
      }
      return jsonResp(404, { error: 'task not found' });
    }
    return jsonResp(200, { events: [] });
  };

  const env1 = bootAppSandbox({ fetchImpl, initialHash: '#monitor' });
  for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r));

  // Operator submits from #monitor; response is lost mid-flight
  const textEl = env1.getEl('task-text');
  textEl.value = '前往走廊东侧的消防栓';
  textEl.dataset.entityId = 'poi-east-01';
  textEl.dataset.entityLabel = '消防栓';
  textEl.dataset.mapId = 'building';
  textEl.dataset.mapRevision = 'a'.repeat(64);
  await env1.getEl('task-form').onsubmit({ preventDefault() {} });

  assert.equal(postCount, 1);
  const pendingRaw = env1.storage.get('edge-pending-task');
  assert.ok(pendingRaw, 'edge-pending-task must be saved BEFORE awaiting POST response');
  const pendingObj = JSON.parse(pendingRaw);
  assert.equal(pendingObj.id, 'task-fixed-uuid-001');

  // Operator refreshes page: reconcilePendingOrLastTask queries original ID first, recovers accepted task, does NOT mint a new ID!
  lookupUnavailable=true;
  const env2 = bootAppSandbox({
    fetchImpl,
    initialHash: '#monitor',
    preStorage: { 'edge-pending-task': pendingRaw },
  });
  for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r));
  assert.equal(env2.storage.has('edge-pending-task'),true);
  await env2.getEl('task-form').onsubmit({preventDefault(){}});
  assert.equal(postCount,1);
  lookupUnavailable=false;
  await runInNewContext('poll()',env2.sandbox);
  assert.equal(env2.storage.get('edge-last-task'), 'task-fixed-uuid-001');
  assert.equal(env2.storage.has('edge-pending-task'), false);
  assert.equal(postCount, 1, 'must not re-POST an already-accepted task');

  // Branch B: if backend never received the task (404), reconnect preserves pending ID for idempotent retry
  backendTask = null;
  dropResponse = false;
  let secondUuidCalls = 0;
  const env3 = bootAppSandbox({
    fetchImpl,
    initialHash: '#monitor',
    preStorage: { 'edge-pending-task': JSON.stringify({ id: 'task-preserved-id-99', text: '去门厅',
      entity_binding: pendingObj.entity_binding }) },
  });
  env3.sandbox.crypto.randomUUID = () => {
    secondUuidCalls += 1;
    return 'task-wrong-new-uuid-' + secondUuidCalls;
  };
  for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r));

  assert.equal(env3.getEl('task-text').value, '去门厅');
  env3.getEl('task-text').dataset.entityId='another-known-entity';
  await env3.getEl('task-form').onsubmit({ preventDefault() {} });
  assert.equal(postCount,1,'selecting another entity cannot replace the pending order');
  // Trusted text input clears the transient map selection. The retry still owns the
  // original binding saved before the first POST.
  runInNewContext('clearSelectedEntity()',env3.sandbox);
  await env3.getEl('task-form').onsubmit({ preventDefault() {} });
  assert.equal(submittedIds.at(-1), 'task-preserved-id-99', 'retry after 404 must reuse preserved pending ID');
  assert.deepEqual(backendTask.entity_binding,pendingObj.entity_binding);
  assert.equal(secondUuidCalls,0);
  assert.equal(env3.location.hash, '#monitor', 'submitting navigation from #monitor must preserve map view instead of jumping to #sessions');
});

test('SDD-090 AC-4: EdgeMonitorAtlas validates overlay geometry/frame/freshness, keeps multi-instance doors, and binds entity_id', async () => {
  const elements = new Map();
  const makeNode = tag => ({
    tagName: tag,
    className: '',
    textContent: '',
    hidden: false,
    dataset: {},
    attributes: {},
    children: [],
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren(...cs) { this.children = [...cs]; },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(type, fn) { this['_on_' + type] = fn; },
    click() { if (this._on_click) this._on_click(); },
    focus() {},
  });
  const doc = {
    readyState: 'complete',
    getElementById: id => {
      if (!elements.has(id)) elements.set(id, makeNode('div'));
      return elements.get(id);
    },
    createElement: tag => makeNode(tag),
    createDocumentFragment: () => makeNode('frag'),
    querySelector: () => makeEl('div'),
    querySelectorAll: () => [],
  };
  const sandbox = { Math, Number, String, Boolean, Array, Object, Set, Map, Float32Array, Int32Array, Date, JSON, document: doc };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  runInNewContext(atlasSource, sandbox);
  const atlas = sandbox.EdgeMonitorAtlas;
  const ref={id:'building',revision:'a'.repeat(64)};
  const reads=[];
  sandbox.fetch=async url=>{reads.push(url);return {ok:true,json:async()=>({mission:url.endsWith('?view=published')?{map_ref:ref,map_atlas:{landmarks:[
    {id:'poi-door-north',name:'玻璃门',anchor:[1,2],status:'confirmed'},
    {id:'poi-door-south',name:'玻璃门',anchor:[1,-2],status:'confirmed'}]}}:{status:'BLOCKED'}})};};
  await atlas.refreshExplorationAtlas();
  atlas.setMode('landmarks');
  await atlas.refreshExplorationAtlas();
  assert.deepEqual(reads,['/api/exploration-mission','/api/exploration-mission?view=published']);

  // 1) Reject 4x1 `map` semantic_costmap onto 2x2 `odom` grid even though both have 4 cells!
  const odomGrid2x2 = {
    frame: 'odom',
    width: 2,
    height: 2,
    resolution: 0.25,
    origin: [0, 0, 0],
    cells: [0, 0, 0, 0],
  };
  const mapLayer4x1 = {
    semantic_costmap: {
      frame: 'map',
      width: 4,
      height: 1,
      resolution: 0.25,
      origin: [0, 0, 0],
      stale: false,
      risk: [0.95, 0.95, 0.95, 0.95],
      traversable: [0.05, 0.05, 0.05, 0.05],
      preferred: [0.1, 0.1, 0.1, 0.1],
      steppable: [0.1, 0.1, 0.1, 0.1],
    },
  };
  assert.equal(atlas.isRoamOverlayCompatible(mapLayer4x1.semantic_costmap, odomGrid2x2).reason, 'frame_mismatch');
  assert.equal(atlas.resolveRoamField(odomGrid2x2, {}, mapLayer4x1).source_kind, 'live_derived');

  const sameFrameWrongDim = {
    semantic_costmap: { ...mapLayer4x1.semantic_costmap, frame: 'odom' },
  };
  assert.equal(atlas.isRoamOverlayCompatible(sameFrameWrongDim.semantic_costmap, odomGrid2x2).reason, 'dimension_mismatch');

  const shiftedOrigin = {
    semantic_costmap: { ...mapLayer4x1.semantic_costmap, frame: 'odom', width: 2, height: 2, origin: [1.5, 0, 0] },
  };
  assert.equal(atlas.isRoamOverlayCompatible(shiftedOrigin.semantic_costmap, odomGrid2x2).reason, 'origin_mismatch');

  const staleOverlay = {
    semantic_costmap: { ...mapLayer4x1.semantic_costmap, frame: 'odom', width: 2, height: 2, stale: true },
  };
  assert.equal(atlas.isRoamOverlayCompatible(staleOverlay.semantic_costmap, odomGrid2x2).reason, 'stale_semantic_costmap');

  // 2) Two same-named live doors ("玻璃门") at distinct coordinates BOTH survive deduplication
  sandbox.EdgeCockpitSemantics = {
    markers: snap => snap._obs || [],
  };
  const twoDoorsSnap = {
    _obs: [
      { kind: 'observation', label: '玻璃门', x: 1.0, y: 2.0, confidence: 0.82 },
      { kind: 'observation', label: '玻璃门', x: 1.03, y: 1.98, confidence: 0.93 }, // same door jitter -> merges
      { kind: 'observation', label: '玻璃门', x: 1.0, y: -2.0, confidence: 0.88 }, // second door 4m away -> preserved!
    ],
  };
  const collected = atlas.collectAtlasEntities(twoDoorsSnap, 'odom', { x: 0, y: 0, yaw: 0 });
  const doors = collected.observations.filter(o => o.label === '玻璃门');
  assert.equal(doors.length, 2, 'both spatially distinct same-named doors must be visible');
  assert.notEqual(doors[0].entityKey, doors[1].entityKey);
  assert.equal(atlas.suggestNaturalLanguageTasks(doors[0])[0].targetBinding,null);

  // 3) Selecting one of two same-named landmarks binds entity_id & map_revision into #task-text
  const mapSnap = {
    sources: {
      semantics: {
        data: {
          frame: 'odom',
          nodes: [
            { id: 'poi-door-north', label: '玻璃门', xy: [1.0, 2.0], accessible: true },
            { id: 'poi-door-south', label: '玻璃门', xy: [1.0, -2.0], accessible: true },
          ],
        },
      },
    },
  };
  atlas.setMode('topology');
  elements.get('open-task');
  const openBtn = doc.getElementById('open-task');
  let opened = false;
  openBtn.click = () => { opened = true; };

  atlas.syncSnapshot(mapSnap, { x: 0, y: 0, yaw: 0 }, 'odom');
  atlas.selectEntity('landmark:poi-door-south');
  const ribbon = doc.getElementById('monitor-semantic-ribbon');
  const actionsBar = ribbon.children[0].children[1];
  const goBtn = actionsBar.children.find(ch => ch.dataset?.nlPrompt?.startsWith('前往玻璃门'));
  assert.ok(goBtn, 'must render action button for selected door');
  assert.equal(goBtn.dataset.nlPrompt, '前往玻璃门 [#poi-door-south]');
  goBtn.click();
  assert.equal(opened, true);
  assert.equal(doc.getElementById('task-text').value, '前往玻璃门 [#poi-door-south]');
  assert.equal(doc.getElementById('task-text').dataset.entityId, 'poi-door-south');
  assert.equal(doc.getElementById('task-text').dataset.mapId,ref.id);
  assert.equal(doc.getElementById('task-text').dataset.mapRevision,ref.revision);
});
