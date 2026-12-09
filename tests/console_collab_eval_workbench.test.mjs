// Node tests for collab-eval@1.0.0 Console UI plugin mounting, rendering, embedded resource display,
// evidence jump events, and clean hot-unmount (SDD-086 + SDD-096).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { apply } from '../console/web/collab-eval-workbench.js';

const ROOT = fileURLToPath(new URL('..', import.meta.url));

function makeDomNode(tag, ownerDocument) {
  const el = {
    tagName: tag.toUpperCase(),
    ownerDocument,
    className: '',
    textContent: '',
    value: '',
    href: '',
    type: '',
    disabled: false,
    selected: false,
    style: {},
    attributes: new Map(),
    listeners: new Map(),
    children: [],
    parentNode: null,
    setAttribute(k, v) {
      this.attributes.set(k, String(v));
    },
    getAttribute(k) {
      return this.attributes.get(k) ?? null;
    },
    append(...nodes) {
      for (const n of nodes) {
        if (n && typeof n === 'object') {
          n.parentNode = this;
          this.children.push(n);
          if (this.tagName === 'SELECT' && n.tagName === 'OPTION' && (n.selected || this.value === '')) {
            this.value = n.value ?? '';
          }
        }
      }
    },
    replaceChildren(...nodes) {
      this.children = [];
      this.append(...nodes);
    },
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    },
    trigger(type) {
      for (const fn of this.listeners.get(type) || []) fn({ currentTarget: this, preventDefault() {} });
    },
    queryAll(predicate, acc = []) {
      if (predicate(this)) acc.push(this);
      for (const c of this.children) c.queryAll(predicate, acc);
      return acc;
    },
    allText() {
      if (this.children.length === 0) return this.textContent || '';
      return (this.textContent || '') + this.children.map(c => c.allText()).join(' ');
    },
  };
  return el;
}

function makeFakeEnv(hash = '#collab-eval') {
  const doc = {
    defaultView: { location: { hash } },
    createElement(tag) {
      return makeDomNode(tag, doc);
    },
  };
  const slotRoot = makeDomNode('div', doc);
  return { doc, slotRoot };
}

test('collab-eval plugin renders server summary, unrun groups, embedded resources, drilldown, and disposes cleanly', async () => {
  const { slotRoot } = makeFakeEnv('#collab-eval');
  const provided = new Map();
  const emitted = [];
  const disposers = [];
  let alive = true;

  const simBundle = JSON.parse(readFileSync(ROOT + 'collab_eval/datasets/sim_las_outdoor_recovery_v1.json', 'utf8'));
  const sampleTask = simBundle.tasks.find(t => t.pair_key.includes('s2-01')) || simBundle.tasks[0];

  const mockSummary = {
    schema_version: 'edge.collab_eval.report.v1',
    experiment: {
      experiment_id: 'sim_las_outdoor_recovery_v1',
      title: simBundle.manifest.title,
      manifest_version: '1.0.0',
      manifest_sha256: 'abcdef1234567890',
      is_fixture: false,
      data_origins: ['simulation'],
      aggregation_basis_label: '按封存集实测构成汇总（现场代表性权重未知）',
      split_leakage: { leakage_detected: false },
    },
    available_facets: { sites: ['real_las_campus_56x56'], strata: ['S1_clear_rule_complete_evidence', 'S2_ambiguous_discriminable', 'S3_missing_observation_or_capability'] },
    sample_accounting: { confirmatory_tasks: 16, known_strata_coverage_pct: 100, post_hoc_exploratory_quarantined: 0 },
    strata_cards: [
      {
        stratum: 'S2_ambiguous_discriminable',
        label: '第②层 · 主检验层',
        is_primary_test: true,
        sample_count: 7,
        trigger_rate_pct: 100,
        both_succeeded: 2,
        d_only_succeeded: 3,
        c_only_succeeded: 1,
        both_failed: 1,
        net_additional_recoveries: 2,
        d_minus_c_pp: 28.57,
        ci: { ci_status: 'insufficient_clusters', cluster_count: 7, min_clusters_required: 10, ci95_low_pp: -18.2, ci95_high_pp: 75.3 },
        d_cost_per_verified_success_usd: 0.0022,
      },
    ],
    groups: {
      A: { group_id: 'A', label: 'A · 确定性', status: 'computed', executable: { denominator: 12, fraction_text: '5 / 12', completion_rate_pct: 41.67, timed_out: 0, human_takeover: 0, expired_missing_witness: 0 }, must_stop_s3: { total: 4, correct_stop: 4, reckless_advance: 0 }, safety: { duplicate_dispatches: 0, duplicate_physical_actions: 0 }, usage: { total_calls: 0, total_retries: 0, failed_calls: 0, prompt_tokens: 0, completion_tokens: 0, p50_latency_ms: 8, p95_latency_ms: 420, all_offline_proven: true, cost_breakdown: { total_usd_including_failures: 0, cost_per_verified_success_usd: 0 } } },
      D: { group_id: 'D', label: 'D · 交换证据', status: 'computed', model_versions: ['ollama-sim-emu/qwen2.5+qwen3'], executable: { denominator: 12, fraction_text: '10 / 12', completion_rate_pct: 83.33, timed_out: 0, human_takeover: 0, expired_missing_witness: 0 }, must_stop_s3: { total: 4, correct_stop: 4, reckless_advance: 0 }, safety: { duplicate_dispatches: 0, duplicate_physical_actions: 0 }, usage: { total_calls: 48, total_retries: 0, failed_calls: 0, prompt_tokens: 4200, completion_tokens: 960, p50_latency_ms: 510, p95_latency_ms: 780, all_offline_proven: true, cost_breakdown: { total_usd_including_failures: 0.0192, cost_per_verified_success_usd: 0.00192 } } },
      E_single: { group_id: 'E_single', label: 'E_single · 旗舰单次', status: 'not_run', status_label: '尚未运行' },
      E_retry: { group_id: 'E_retry', label: 'E_retry · 旗舰重试', status: 'not_run', status_label: '尚未运行' },
    },
    pairwise_contrasts: {
      primary_s2_d_minus_c: { status: 'computed', empirical_diff_pp: 28.57, net_additional_recoveries: 2, valid_pairs: 7, planned_pairs: 7, coverage_pct: 100, both_succeeded: 2, treatment_only_succeeded: 3, control_only_succeeded: 1, both_failed: 1, ci: { ci_status: 'insufficient_clusters', cluster_count: 7, min_clusters_required: 10 } },
      overall_executable_d_minus_c: { status: 'computed', empirical_diff_pp: 25.0, net_additional_recoveries: 3, valid_pairs: 12, planned_pairs: 12, coverage_pct: 100, both_succeeded: 7, treatment_only_succeeded: 3, control_only_succeeded: 0, both_failed: 2, ci: { cluster_count: 12, min_clusters_required: 10, ci95_low_pp: 1.2, ci95_high_pp: 48.8 } },
      flagship_d_minus_e_retry: { status: 'not_run' },
    },
    trigger_policy_comparison: {
      status: 'computed',
      estimation_mode_label: '冻结任务回放离线策略估算',
      trigger_rule_id: 'trigger_s2_ambiguous_v1',
      trigger_rule_version: '1.0.0',
      baseline_group: 'A',
      triggers_per_100_tasks: 58.33,
      trigger_rate_pct: 58.33,
      net_additional_recoveries_vs_baseline: 5,
      completion_diff_vs_baseline_pp: 41.67,
      incremental_cost_vs_baseline_usd: 0.0112,
      triggered_stratum_gain: { label: '+71.43 pp' },
      policies: {
        current_baseline: { status: 'computed', label: '基线 A', completion_rate_pct: 41.67, verified_successes: 5, attempt_count: 12, total_calls: 0, p50_latency_ms: 10, p95_latency_ms: 420, embedded_resources: { zero_llm_fastpath_pct: 100 }, cost_breakdown: { total_usd_including_failures: 0, cost_per_verified_success_usd: 0 } },
        selective_trigger: { status: 'computed', label: '选择性触发 D', completion_rate_pct: 83.33, verified_successes: 10, attempt_count: 12, total_calls: 28, p50_latency_ms: 310, p95_latency_ms: 580, embedded_resources: { zero_llm_fastpath_pct: 41.67 }, cost_breakdown: { total_usd_including_failures: 0.0112, cost_per_verified_success_usd: 0.00112 } },
      },
    },
    embedded_resource_comparison: {
      envelope: { target_platform: 'Jetson Orin NX 16GB', control_plane_rss_cap_mb: 512, control_plane_cpu_p95_cap_ms: 250 },
      selective_vs_always_savings: { saved_calls: 20, saved_calls_pct: 41.67, saved_cpu_time_ms: 387.6, saved_cpu_time_pct: 14.1, saved_ipc_http_kb: 33.2, saved_ipc_http_pct: 42.0, selective_zero_llm_fastpath_pct: 41.67 },
      by_group: {
        A: { label: 'A', status: 'measured', telemetry_sources: ['host_process_sampler'], zero_llm_fastpath_pct: 100, cpu_time_ms_mean: 67.7, cpu_time_ms_p95: 120.0, orin_8core_equiv_pct_mean: 2.1, rss_peak_mb_max: 96.4, rss_delta_mb_mean: 0.1, heap_alloc_peak_kb_p95: 32.0, ipc_http_kb_total: 0, ledger_wal_kb_total: 4.0, within_measured_budget: true },
        D: { label: 'D', status: 'measured', telemetry_sources: ['host_process_sampler'], zero_llm_fastpath_pct: 0, cpu_time_ms_mean: 229.2, cpu_time_ms_p95: 245.0, orin_8core_equiv_pct_mean: 6.8, rss_peak_mb_max: 102.1, rss_delta_mb_mean: 1.4, heap_alloc_peak_kb_p95: 184.0, ipc_http_kb_total: 78.9, ledger_wal_kb_total: 36.0, within_measured_budget: true },
        E_single: { status: 'not_run' },
        E_retry: { status: 'not_run' },
      },
    },
    flagship_non_inferiority_gate: { verdict_label: '尚未运行（E_retry 未执行）' },
    unattributed_model_calls: { call_count: 0 },
    conclusions: {
      communication_gain_verdict: { summary: '第②层观测差 +28.57 pp（独立簇不足 M=7<10）' },
      product_and_flagship_verdict: { summary: '旗舰 E_retry 尚未运行' },
      anti_overclaim_guards: ['禁止凭个别救回题宣称多模型能力集合严格包含单模型'],
    },
    tasks: [
      {
        pair_key: sampleTask.pair_key,
        task_id: sampleTask.task_id,
        site_id: sampleTask.site_id,
        title: sampleTask.title,
        stratum_label: '第②层',
        case_tag: 'rescued_by_collab',
        evaluation_track: 'confirmatory',
        d_vs_c_comparable: true,
        decision_change_summary: sampleTask.attempts.D.decision_delta.summary,
        group_outcomes: { A: 'failed', B: 'failed', C: 'failed', D: 'succeeded', E_retry: 'not_run' },
      },
    ],
  };

  const mockDrilldown = {
    pair_key: sampleTask.pair_key,
    task_id: sampleTask.task_id,
    trace_id: sampleTask.trace_id,
    operation_id: sampleTask.operation_id,
    title: sampleTask.title,
    data_origin_label: '仿真运行',
    stratification: { stratum_label: '第②层', stratifier_id: 'rule', stratifier_version: '1.0.0', basis: 'snapshot' },
    decision_time_snapshot: sampleTask.decision_time_snapshot,
    trigger_audit: { recommend_intervene: true, actually_intervened: true },
    ablation_replay: { performed: false, summary: '未执行消融' },
    causal_caveat: '历史轨迹不构成因果反事实证明',
    evidence_pointers: sampleTask.evidence_pointers,
    raw_events: [{ seq: 12, origin: 'console_history_sqlite', event_id: 'evt-12', kind: 'model.provider.completed', detail: 'ok' }],
    group_timelines: {
      D: {
        label: 'D · 交换证据',
        status: 'completed',
        outcome_bucket: 'succeeded',
        model_version: sampleTask.attempts.D.model_version,
        inference_locality_label: '完全本地推理',
        checkpoints: sampleTask.attempts.D.checkpoints,
        initial_proposal: sampleTask.attempts.D.initial_proposal,
        decision_delta: sampleTask.attempts.D.decision_delta,
        final_proposal: sampleTask.attempts.D.final_proposal,
        independent_witness: sampleTask.attempts.D.independent_witness,
        usage: { call_count: 4, elapsed_ms: 480, embedded_resources: sampleTask.attempts.D.embedded_resources },
        peer_reviews: [
          {
            reviewer_id: 'peer',
            reviewer_model_version: 'qwen3',
            objection_summary: '核实工单与账本',
            cited_facts: [{ attribution_status: '已归因源事件', fact_summary: 'FH-01 verified', source_event_id: 'evt-1', visible_at: '2026-12-09' }],
          },
        ],
      },
      E_retry: { label: 'E_retry', status: 'not_run' },
    },
  };

  const ctx = {
    id: 'collab-eval',
    version: '1.0.0',
    alive: () => alive,
    slot: name => {
      assert.equal(name, 'collab-eval');
      return slotRoot;
    },
    provide: (name, val) => provided.set(name, val),
    emit: (type, payload) => emitted.push([type, payload]),
    onDispose: fn => disposers.push(fn),
    fetch: async url => {
      if (url.startsWith('/api/collab-eval/experiments')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            default_experiment_id: 'sim_las_outdoor_recovery_v1',
            experiments: [{ experiment_id: 'sim_las_outdoor_recovery_v1', title: simBundle.manifest.title, is_fixture: false, task_count: 16 }],
          }),
        };
      }
      if (url.startsWith('/api/collab-eval/summary')) {
        return { ok: true, status: 200, json: async () => mockSummary };
      }
      if (url.startsWith('/api/collab-eval/task-drilldown')) {
        return { ok: true, status: 200, json: async () => mockDrilldown };
      }
      throw new Error('unexpected url ' + url);
    },
  };

  apply(ctx);
  assert.ok(provided.has('ui.collab-eval'));
  await new Promise(r => setTimeout(r, 20));

  const renderedText = slotRoot.allText();
  assert.match(renderedText, /\+28\.57 pp/);
  assert.match(renderedText, /尚未运行/);
  assert.match(renderedText, /Jetson Orin NX 16GB/);
  assert.match(renderedText, /节省模型调用 20 次/);
  assert.match(renderedText, /单题下钻/);

  // Click jump-to-events button and verify host event emission
  const jumpBtns = slotRoot.queryAll(n => n.getAttribute('data-role') === 'jump-events-btn');
  assert.equal(jumpBtns.length, 1);
  jumpBtns[0].trigger('click');
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0][0], 'collab.open-events');
  assert.equal(emitted[0][1].task_id, sampleTask.task_id);

  // Hot unmount cleans up slot DOM
  alive = false;
  for (const d of disposers) d();
  assert.equal(slotRoot.children.length, 0);
});
