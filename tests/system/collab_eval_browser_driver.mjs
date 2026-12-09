import assert from 'node:assert/strict';
import { openChromium, waitFor } from './chromium_cdp.mjs';

const baseUrl = process.argv[2];
if (!baseUrl) {
  throw new Error('Usage: node collab_eval_browser_driver.mjs <console_url>');
}

const cdp = await openChromium();
try {
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  // 1. Open normal Console root URL (default #sessions entry)
  await cdp.send('Page.navigate', { url: baseUrl + '/' });

  await waitFor(
    () => cdp.evaluate(`Boolean(document.getElementById('nav-collab-eval') && window.edgePlugins)`),
    'Console topbar and plugin host startup'
  );
  await cdp.evaluate(`window.edgePlugins.started`);

  // 2. Click normal topbar "协作评测" entry (#nav-collab-eval)
  await cdp.evaluate(`document.getElementById('nav-collab-eval').click()`);

  await waitFor(
    () => cdp.evaluate(`(() => {
      const sec = document.getElementById('collab-eval');
      const banner = sec?.querySelector('[data-role="provenance-banner"]');
      const drill = sec?.querySelector('[data-role="task-drilldown"]');
      return Boolean(sec && !sec.hidden && banner && drill && banner.textContent.length > 10);
    })()`),
    'collab-eval outdoor LAS simulation default load'
  );

  // Verify default outdoor LAS 3-tier x 36-task (108 pairs) simulation experiment rendered in browser
  const simCheck = await cdp.evaluate(`(() => {
    const sec = document.getElementById('collab-eval');
    const text = sec.innerText || sec.textContent;
    const eRow = sec.querySelector('[data-group-row="E_retry"]')?.textContent || '';
    const embText = sec.querySelector('[data-role="embedded-resources-panel"]')?.textContent || '';
    return {
      hash: location.hash,
      hasSimTitle: text.includes('外场 3.32 亿点 LAS 园区多模型×多任务仿真实验'),
      hasAll108Tasks: text.includes('108 确认题'),
      hasUnrunE: eRow.includes('尚未运行'),
      hasEmbeddedCpu: embText.includes('Jetson Orin NX 16GB') && embText.includes('节省模型调用 156 次'),
    };
  })()`);
  assert.equal(simCheck.hash, '#collab-eval');
  assert.equal(simCheck.hasSimTitle, true);
  assert.equal(simCheck.hasAll108Tasks, true);
  assert.equal(simCheck.hasUnrunE, true);
  assert.equal(simCheck.hasEmbeddedCpu, true);

  // Filter to Tier-2 (`tier2_edge_3b_4b_hetero`) and verify +33.33 pp S2 exchange gain & Orin NX budget pass
  await cdp.evaluate(`(() => {
    const sel = document.querySelector('[data-plugin="collab-eval"] select[data-filter="budget_tier"]');
    sel.value = 'tier2_edge_3b_4b_hetero';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await waitFor(
    () => cdp.evaluate(`(document.getElementById('collab-eval')?.innerText || '').includes('36 确认题')`),
    'Tier-2 budget_tier filter render'
  );
  const tier2Check = await cdp.evaluate(`(() => {
    const sec = document.getElementById('collab-eval');
    const s2Card = sec.querySelector('[data-stratum-card="S2_ambiguous_discriminable"]')?.textContent || '';
    const embText = sec.querySelector('[data-role="embedded-resources-panel"]')?.textContent || '';
    return {
      hasPlus33: s2Card.includes('+33.33 pp'),
      budgetPass: embText.includes('预算内通过'),
    };
  })()`);
  assert.equal(tier2Check.hasPlus33, true);
  assert.equal(tier2Check.budgetPass, true);

  // 3. Select authentic repository historical trace (`real_repo_historical_traces_v1`)
  await cdp.evaluate(`(() => {
    const sel = document.querySelector('[data-plugin="collab-eval"] [data-role="experiment-select"]');
    sel.value = 'real_repo_historical_traces_v1';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);

  await waitFor(
    () => cdp.evaluate(`(() => {
      const drill = document.querySelector('[data-plugin="collab-eval"] [data-role="task-drilldown"]');
      return Boolean(drill && drill.textContent.includes('37929cf6-66eb-4a91-b983-92fc6e277cd1'));
    })()`),
    'real_repo_historical_traces_v1 drilldown render'
  );

  const realTraceCheck = await cdp.evaluate(`(() => {
    const sec = document.getElementById('collab-eval');
    const drillText = sec.querySelector('[data-role="task-drilldown"]').textContent;
    const cRow = sec.querySelector('[data-group-row="C"]')?.textContent || '';
    const dRow = sec.querySelector('[data-group-row="D"]')?.textContent || '';
    return {
      hasGatewayWitness: drillText.includes('gateway-b2b4cf17-655bd047-4b400f57-54dff00b-36'),
      hasEvidencePath: drillText.includes('artifacts/verification/sdd090-review-20261208/known-map.json'),
      unrunCD: cRow.includes('尚未运行') && dRow.includes('尚未运行'),
    };
  })()`);
  assert.equal(realTraceCheck.hasGatewayWitness, true);
  assert.equal(realTraceCheck.hasEvidencePath, true);
  assert.equal(realTraceCheck.unrunCD, true);

  // Click jump-to-events button and verify `#events` loads the archived raw event for 37929cf6-...
  await cdp.evaluate(`document.querySelector('[data-plugin="collab-eval"] [data-role="jump-events-btn"]').click()`);
  await waitFor(
    () => cdp.evaluate(`(() => {
      const evSec = document.getElementById('events');
      const rows = document.getElementById('event-rows')?.textContent || '';
      return Boolean(location.hash === '#events' && evSec && !evSec.hidden && rows.includes('gateway.stop_and_arrival_witness'));
    })()`),
    'jump from collab-eval to Console #events raw event row'
  );
  const eventsFilterVal = await cdp.evaluate(`document.getElementById('task-filter').value`);
  assert.equal(eventsFilterVal, '37929cf6-66eb-4a91-b983-92fc6e277cd1');

  // 4. Return to `#collab-eval` and select the hand-calculated stratified 100-pair fixture
  await cdp.evaluate(`document.getElementById('nav-collab-eval').click()`);
  await waitFor(
    () => cdp.evaluate(`!document.getElementById('collab-eval').hidden`),
    'return to #collab-eval'
  );
  await cdp.evaluate(`(() => {
    const sel = document.querySelector('[data-plugin="collab-eval"] [data-role="experiment-select"]');
    sel.value = 'fixture_stratified_recovery_100_v1';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);

  await waitFor(
    () => cdp.evaluate(`(() => {
      const banner = document.querySelector('[data-plugin="collab-eval"] [data-role="provenance-banner"]');
      return Boolean(banner && banner.textContent.includes('测试夹具'));
    })()`),
    'fixture_stratified_recovery_100_v1 render'
  );

  const fixtureCheck = await cdp.evaluate(`(() => {
    const sec = document.getElementById('collab-eval');
    const s2Card = sec.querySelector('[data-stratum-card="S2_ambiguous_discriminable"]')?.textContent || '';
    const s3Card = sec.querySelector('[data-stratum-card="S3_missing_observation_or_capability"]')?.textContent || '';
    const trigText = sec.querySelector('[data-role="trigger-policy-summary"]')?.textContent || '';
    const exportHref = sec.querySelector('[data-role="export-link"]')?.getAttribute('href') || '';
    return {
      s2HasPlus15: s2Card.includes('+15.00 pp') && s2Card.includes('+3 题'),
      s3Isolated: s3Card.includes('10 题') && s3Card.includes('不混入可执行任务完成率分母'),
      overallMinus1: (sec.innerText || sec.textContent).includes('-1.00 pp'),
      selectiveTrigger20PctPlus3: trigText.includes('20.0%') && trigText.includes('+3 题'),
      exportHref,
    };
  })()`);
  assert.equal(fixtureCheck.s2HasPlus15, true);
  assert.equal(fixtureCheck.s3Isolated, true);
  assert.equal(fixtureCheck.overallMinus1, true);
  assert.equal(fixtureCheck.selectiveTrigger20PctPlus3, true);
  assert.match(fixtureCheck.exportHref, /experiment_id=fixture_stratified_recovery_100_v1/);

  // Fetch export directly inside browser context to confirm downloadable sanitized bundle
  const exportedMeta = await cdp.evaluate(`(async () => {
    const res = await fetch('/api/collab-eval/export?experiment_id=fixture_stratified_recovery_100_v1');
    const doc = await res.json();
    return { status: res.status, schema: doc.schema_version, tasks: doc.tasks.length };
  })()`);
  assert.equal(exportedMeta.status, 200);
  assert.equal(exportedMeta.schema, 'edge.collab_eval.bundle.v1');
  assert.equal(exportedMeta.tasks, 110);

  console.log(JSON.stringify({
    passed: true,
    simCheck,
    realTraceCheck,
    eventsFilterVal,
    fixtureCheck,
    exportedMeta,
  }));
} finally {
  await cdp.close();
}
