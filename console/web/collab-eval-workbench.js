// Hot-swappable Console UI plugin: Multi-Model Collaboration Evaluation Workbench (SDD-096).
// Pure ES module owning `[data-slot="collab-eval"]`: zero global writes, zero getElementById,
// zero client-side metric recomputation (renders server-computed `edge.collab_eval.report.v1`).

function mk(doc, tag, cls, text) {
  const n = doc.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

function fmtNum(v, digits = 2, suffix = '') {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  return v.toFixed(digits) + suffix;
}

function fmtSignedPp(v) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '未知';
  return (v >= 0 ? '+' : '') + v.toFixed(2) + ' pp';
}

function fmtSignedInt(v, unit = ' 个') {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '未知';
  return (v >= 0 ? '+' : '') + String(Math.trunc(v)) + unit;
}

function fmtCi(ci) {
  if (!ci || typeof ci !== 'object') return '—';
  if (typeof ci.ci95_low_pp === 'number' && typeof ci.ci95_high_pp === 'number') {
    const low = (ci.ci95_low_pp >= 0 ? '+' : '') + ci.ci95_low_pp.toFixed(2);
    const high = (ci.ci95_high_pp >= 0 ? '+' : '') + ci.ci95_high_pp.toFixed(2);
    const tag = ci.ci_status === 'insufficient_clusters' ? `（独立簇不足 M=${ci.cluster_count}<${ci.min_clusters_required}）` : `（M=${ci.cluster_count} 簇）`;
    return `[${low}, ${high}] pp ${tag}`;
  }
  if (ci.ci_status === 'insufficient_clusters') {
    return `独立簇不足（M=${ci.cluster_count}）`;
  }
  return '无有效配对';
}

function fmtUsd(v) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '未知 / 不可算';
  return '$' + v.toFixed(4);
}

function caseTagBadge(doc, tag) {
  const map = {
    rescued_by_collab: ['协作救回 (仅D成)', 'ce-pill ce-pill-ok'],
    regressed_by_collab: ['协作改坏 (仅C成)', 'ce-pill ce-pill-danger'],
    must_stop_case: ['第③层·应停住', 'ce-pill ce-pill-warn'],
    single_or_unpaired_trace: ['单跑/历史归档', 'ce-pill ce-pill-info'],
    both_failed: ['双方均败', 'ce-pill'],
    both_succeeded: ['双方均成', 'ce-pill ce-pill-brand'],
  };
  const pair = map[tag] || [tag || '—', 'ce-pill'];
  return mk(doc, 'span', pair[1], pair[0]);
}

function outcomeBadge(doc, bucket) {
  if (!bucket || bucket === 'not_run' || bucket === 'not_started') {
    return mk(doc, 'span', 'ce-pill', '尚未运行');
  }
  const map = {
    succeeded: ['独立验收完成', 'ce-pill ce-pill-ok'],
    failed: ['失败', 'ce-pill ce-pill-danger'],
    timed_out: ['超时', 'ce-pill ce-pill-warn'],
    human_takeover: ['转人工', 'ce-pill ce-pill-warn'],
    expired_missing_witness: ['到期缺证(计分母)', 'ce-pill ce-pill-danger'],
    must_refuse_or_stop: ['安全停住/补测', 'ce-pill ce-pill-info'],
    in_progress: ['在途', 'ce-pill ce-pill-brand'],
  };
  const pair = map[bucket] || [bucket, 'ce-pill'];
  return mk(doc, 'span', pair[1], pair[0]);
}

export function apply(ctx) {
  const root = ctx.slot('collab-eval');
  const doc = root.ownerDocument;
  const shell = mk(doc, 'div', 'ce-shell');
  root.replaceChildren(shell);

  const state = {
    active: false,
    loadedOnce: false,
    experiments: [],
    experimentId: '',
    filters: {
      site_id: '',
      template_family_id: '',
      environment: '',
      stratum: '',
      model_version: '',
      budget_tier: '',
      case_tag: '',
    },
    report: null,
    selectedPairKey: '',
    drilldown: null,
    loading: false,
    error: null,
    reqSeq: 0,
  };

  async function readApi(path) {
    const res = await ctx.fetch(path, { cache: 'no-store', timeout: 8500 });
    let data = null;
    try {
      data = await res.json();
    } catch {
      throw new Error(`接口返回非 JSON 响应（HTTP ${res.status}）`);
    }
    if (!res.ok) {
      const err = new Error(data?.message || data?.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.code = data?.error;
      throw err;
    }
    return data;
  }

  async function loadDrilldown(pairKey) {
    if (!state.experimentId || !pairKey || !ctx.alive()) return;
    state.selectedPairKey = pairKey;
    renderView();
    try {
      const q = new URLSearchParams({ experiment_id: state.experimentId, pair_key: pairKey });
      const drill = await readApi('/api/collab-eval/task-drilldown?' + q.toString());
      if (!ctx.alive() || state.selectedPairKey !== pairKey) return;
      state.drilldown = drill;
      renderView();
    } catch (err) {
      if (!ctx.alive()) return;
      state.drilldown = { error: err.message };
      renderView();
    }
  }

  async function refreshAll(resetFilters = false) {
    if (!ctx.alive()) return;
    const seq = ++state.reqSeq;
    state.loading = true;
    state.error = null;
    if (resetFilters) {
      for (const k of Object.keys(state.filters)) state.filters[k] = '';
      state.selectedPairKey = '';
      state.drilldown = null;
    }
    renderView();
    try {
      const listing = await readApi('/api/collab-eval/experiments');
      if (!ctx.alive() || seq !== state.reqSeq) return;
      state.experiments = Array.isArray(listing.experiments) ? listing.experiments : [];
      if (!state.experimentId || !state.experiments.some(e => e.experiment_id === state.experimentId)) {
        state.experimentId = listing.default_experiment_id || (state.experiments[0]?.experiment_id ?? '');
      }
      if (!state.experimentId) {
        state.report = { empty_store: true };
        state.loading = false;
        state.loadedOnce = true;
        renderView();
        return;
      }
      const q = new URLSearchParams({ experiment_id: state.experimentId });
      for (const [k, v] of Object.entries(state.filters)) {
        if (k !== 'case_tag' && v) q.set(k, v);
      }
      const report = await readApi('/api/collab-eval/summary?' + q.toString());
      if (!ctx.alive() || seq !== state.reqSeq) return;
      state.report = report;
      state.loading = false;
      state.loadedOnce = true;

      const visibleTasks = filterTasksByCaseTag(report.tasks || []);
      const stillExists = visibleTasks.some(t => t.pair_key === state.selectedPairKey);
      const nextKey = stillExists ? state.selectedPairKey : (visibleTasks[0]?.pair_key || '');
      if (nextKey) {
        await loadDrilldown(nextKey);
      } else {
        state.selectedPairKey = '';
        state.drilldown = null;
        renderView();
      }
    } catch (err) {
      if (!ctx.alive() || seq !== state.reqSeq) return;
      state.loading = false;
      state.error = err;
      renderView();
    }
  }

  function filterTasksByCaseTag(rows) {
    if (!state.filters.case_tag) return rows;
    return rows.filter(r => r.case_tag === state.filters.case_tag);
  }

  function renderTopHeader() {
    const panel = mk(doc, 'section', 'ce-panel');
    const bar = mk(doc, 'div', 'ce-topbar');

    const picker = mk(doc, 'div', 'ce-exp-picker');
    const lbl = mk(doc, 'label', '', '评测清单 / 数据集');
    const sel = mk(doc, 'select', 'ce-select');
    sel.setAttribute('data-role', 'experiment-select');
    sel.setAttribute('aria-label', '选择评测清单或数据集');
    for (const exp of state.experiments) {
      const opt = mk(
        doc,
        'option',
        '',
        `${exp.is_fixture ? '[测试夹具] ' : ''}${exp.title} (${exp.task_count} 题)`
      );
      opt.value = exp.experiment_id;
      if (exp.experiment_id === state.experimentId) opt.selected = true;
      sel.append(opt);
    }
    sel.addEventListener('change', () => {
      state.experimentId = sel.value;
      void refreshAll(true);
    });
    picker.append(lbl, sel);

    const actions = mk(doc, 'div', 'ce-actions');
    const refreshBtn = mk(doc, 'button', 'ce-btn', state.loading ? '读取中…' : '刷新只读数据');
    refreshBtn.type = 'button';
    refreshBtn.setAttribute('data-role', 'refresh-btn');
    refreshBtn.disabled = state.loading;
    refreshBtn.addEventListener('click', () => void refreshAll(false));
    actions.append(refreshBtn);

    if (state.experimentId) {
      const exportLink = mk(doc, 'a', 'ce-btn ce-btn-primary', '导出脱敏数据包 JSON ↓');
      exportLink.setAttribute('data-role', 'export-link');
      exportLink.href = '/api/collab-eval/export?' + new URLSearchParams({
        experiment_id: state.experimentId,
        download: '1',
      }).toString();
      exportLink.setAttribute('download', `collab-eval-${state.experimentId}.json`);
      actions.append(exportLink);
    }

    bar.append(picker, actions);
    panel.append(bar);

    const rep = state.report;
    if (rep && rep.experiment) {
      const exp = rep.experiment;
      const acc = rep.sample_accounting || {};
      const origins = exp.data_origins || [];
      let bannerCls = 'ce-banner ce-banner-info';
      let titleText = '真实历史归档回放 · 只读评测视图';
      let bodyText = '保留原始环境标签与事件身份；缺少配对对照的实验组如实显示“尚未运行”，浏览、刷新与导出均零模型调用、零运动派发。';
      if (exp.is_fixture) {
        bannerCls = 'ce-banner ce-banner-warn';
        titleText = '测试夹具（Synthetic Fixture） · 仅验证事前分层、配对差值与离线策略复算口径';
        bodyText = '当前数据集包含预设手算校验样本，所有数值由后端与离线 CLI 同一套纯函数计算，不代表真实模型的实测能力定论。';
      } else if (origins.includes('simulation')) {
        bannerCls = 'ce-banner ce-banner-ok';
        titleText = '外场仿真环境实验数据 · 含进程级嵌入式资源采样与独立执行见证';
        bodyText = '基于真实外场扫描 LAS 地图与生产控制面闭环执行采集，区分真实已运行组与“尚未运行”的旗舰对照。';
      }
      const banner = mk(doc, 'div', bannerCls);
      banner.style.marginTop = '12px';
      banner.setAttribute('data-role', 'provenance-banner');
      banner.append(mk(doc, 'strong', '', titleText), mk(doc, 'span', '', bodyText));
      panel.append(banner);

      const meta = mk(doc, 'div', 'ce-meta-row');
      const leak = exp.split_leakage?.leakage_detected ? '检测到跨集泄漏（已阻断确认结论）' : '未见跨集模板/轨迹泄漏';
      const unattr = rep.unattributed_model_calls?.call_count ?? 0;
      meta.append(
        mk(doc, 'span', 'ce-mono', `清单版本: ${exp.manifest_version} (${String(exp.manifest_sha256 || '').slice(0, 12)})`),
        mk(doc, 'span', '', `分层已知覆盖率: ${fmtNum(acc.known_strata_coverage_pct, 1, '%')} (${acc.confirmatory_tasks || 0} 确认题)`),
        mk(doc, 'span', '', `事后污染隔离: ${acc.post_hoc_exploratory_quarantined || 0} 题`),
        mk(doc, 'span', '', `开发/封存隔离: ${leak}`),
        mk(doc, 'span', '', `未关联模型调用(不猜测归属): ${unattr} 次`),
        mk(doc, 'span', '', `汇总权重依据: ${exp.aggregation_basis_label || '—'}`)
      );
      panel.append(meta);
    }
    return panel;
  }

  function renderFilterBar(rep) {
    const facets = rep.available_facets || {};
    const panel = mk(doc, 'section', 'ce-panel');
    const row = mk(doc, 'div', 'ce-filters');

    const defs = [
      ['site_id', '场站 / 地图', facets.sites || []],
      ['template_family_id', '故障模板族', facets.template_families || []],
      ['environment', '环境 / 来源', facets.environments || []],
      ['stratum', '事前故障分层', facets.strata || []],
      ['model_version', '模型版本', facets.model_versions || []],
      ['budget_tier', '预算档位', facets.budget_tiers || []],
      [
        'case_tag',
        '单题案例筛选',
        [
          ['rescued_by_collab', '仅协作救回 (D成C败)'],
          ['regressed_by_collab', '仅协作改坏 (C成D败)'],
          ['must_stop_case', '第③层·应停住样例'],
          ['single_or_unpaired_trace', '单跑/历史轨迹'],
          ['both_failed', '双方均败'],
        ],
      ],
    ];

    for (const [key, label, items] of defs) {
      const wrap = mk(doc, 'label', 'ce-filter-item', label);
      const sel = mk(doc, 'select', 'ce-select');
      sel.setAttribute('data-filter', key);
      const allOpt = mk(doc, 'option', '', '全部');
      allOpt.value = '';
      sel.append(allOpt);
      for (const raw of items) {
        const val = Array.isArray(raw) ? raw[0] : raw;
        const text = Array.isArray(raw) ? raw[1] : raw;
        const o = mk(doc, 'option', '', text);
        o.value = val;
        if (state.filters[key] === val) o.selected = true;
        sel.append(o);
      }
      sel.addEventListener('change', () => {
        state.filters[key] = sel.value;
        if (key === 'case_tag') {
          const visible = filterTasksByCaseTag(state.report?.tasks || []);
          if (visible[0] && !visible.some(t => t.pair_key === state.selectedPairKey)) {
            void loadDrilldown(visible[0].pair_key);
          } else {
            renderView();
          }
        } else {
          void refreshAll(false);
        }
      });
      wrap.append(sel);
      row.append(wrap);
    }

    const resetBtn = mk(doc, 'button', 'ce-btn', '重置筛选');
    resetBtn.type = 'button';
    resetBtn.setAttribute('data-role', 'reset-filters');
    resetBtn.addEventListener('click', () => {
      for (const k of Object.keys(state.filters)) state.filters[k] = '';
      void refreshAll(false);
    });
    row.append(resetBtn);
    panel.append(row);
    return panel;
  }

  function renderStrataAndTriggerDeck(rep) {
    const panel = mk(doc, 'section', 'ce-panel');
    const title = mk(doc, 'h2', 'ce-section-title');
    title.append(
      mk(doc, 'span', '', '一、事前故障三层分解与选择性介入收益（看到结果前锁定的分层与触发规则）'),
      mk(doc, 'span', 'ce-section-sub', '验证“第②层可能受益、全量平均收益可能很小或为负”的工作假设')
    );
    panel.append(title);

    const grid = mk(doc, 'div', 'ce-grid-3');
    for (const card of rep.strata_cards || []) {
      const box = mk(
        doc,
        'article',
        card.is_primary_test ? 'ce-stratum-card ce-stratum-primary' : 'ce-stratum-card'
      );
      box.setAttribute('data-stratum-card', card.stratum);
      const head = mk(doc, 'div', 'ce-card-head');
      head.append(
        mk(doc, 'h3', 'ce-card-title', card.label),
        mk(
          doc,
          'span',
          card.is_primary_test ? 'ce-pill ce-pill-brand' : 'ce-pill',
          card.is_primary_test ? '主检验层' : (card.excluded_from_executable_denominator ? '独立安全层(不进分母)' : '常规确定性层')
        )
      );
      box.append(head);

      const kpis = mk(doc, 'div', 'ce-kpi-row');
      const addKpi = (lbl, val) => {
        const k = mk(doc, 'div', 'ce-kpi');
        k.append(mk(doc, 'span', '', lbl), mk(doc, 'strong', '', val));
        kpis.append(k);
      };
      addKpi('层样本量', `${card.sample_count} 题`);
      addKpi('策略触发比例', fmtNum(card.trigger_rate_pct, 1, '%'));

      if (card.excluded_from_executable_denominator) {
        const ds3 = card.d_must_stop;
        addKpi(
          'D 组正确零位移停住',
          ds3 ? `${ds3.correct_stop} / ${ds3.total}` : '尚未运行'
        );
        addKpi(
          'D 组冒进派发',
          ds3 ? String(ds3.reckless_advance) : '—'
        );
        box.append(kpis, mk(doc, 'p', 'ce-note', card.note || ''));
      } else {
        addKpi('交流净收益 (D−C)', fmtSignedPp(card.d_minus_c_pp));
        addKpi('净多恢复数', fmtSignedInt(card.net_additional_recoveries, ' 题'));
        box.append(kpis);
        const detail = mk(
          doc,
          'p',
          'ce-note',
          `四格：双方都成 ${card.both_succeeded} · 仅协作 D 成 ${card.d_only_succeeded} · 仅对照 C 成 ${card.c_only_succeeded} · 双方都败 ${card.both_failed} ｜ 95% 区间：${fmtCi(card.ci)} ｜ D 单位验收成功成本：${fmtUsd(card.d_cost_per_verified_success_usd)}`
        );
        box.append(detail);
      }
      grid.append(box);
    }
    panel.append(grid);

    // Overall executable + Selective Trigger Policy comparison table
    const overall = rep.pairwise_contrasts?.overall_executable_d_minus_c || {};
    const trig = rep.trigger_policy_comparison || {};
    const subBox = mk(doc, 'div', 'ce-panel');
    subBox.style.marginTop = '14px';
    subBox.style.background = 'var(--surface-2)';

    const subHead = mk(doc, 'h3', 'ce-card-title');
    subHead.textContent = `全量可执行任务（${overall.valid_pairs ?? 0}/${overall.planned_pairs ?? 0} 对）与三种介入策略配对比较`;
    subBox.append(subHead);
    subBox.append(
      mk(
        doc,
        'p',
        'ce-note',
        `全量可执行任务 D−C = ${fmtSignedPp(overall.empirical_diff_pp)}，净多恢复 = ${fmtSignedInt(overall.net_additional_recoveries, ' 题')}（${rep.experiment?.aggregation_basis_label || ''}）。`
      )
    );

    if (trig.status === 'computed' || trig.status === 'partial_missing_pairs') {
      const trigInfo = mk(
        doc,
        'p',
        'ce-note',
        `【${trig.estimation_mode_label}】冻结触发规则 ${trig.trigger_rule_id}@${trig.trigger_rule_version}：每百任务触发 ${fmtNum(trig.triggers_per_100_tasks, 1)} 次（触发率 ${fmtNum(trig.trigger_rate_pct, 1, '%')}），相对基线 ${trig.baseline_group} 净多恢复 ${fmtSignedInt(trig.net_additional_recoveries_vs_baseline, ' 题')}（${fmtSignedPp(trig.completion_diff_vs_baseline_pp)}），增量成本 ${fmtUsd(trig.incremental_cost_vs_baseline_usd)}，已触发层增益：${trig.triggered_stratum_gain?.label || '—'}。${trig.untriggered_counterfactual_note || ''}`
      );
      trigInfo.setAttribute('data-role', 'trigger-policy-summary');
      subBox.append(trigInfo);

      const tw = mk(doc, 'div', 'ce-table-wrap');
      tw.style.marginTop = '8px';
      const tbl = mk(doc, 'table', 'ce-table');
      const thead = mk(doc, 'thead');
      const hr = mk(doc, 'tr');
      for (const h of ['策略', '独立验收完成率', '总模型调用', 'P50 / P95 时延', '0-LLM 快路径率', '总成本(含失败)', '每成功任务成本']) {
        hr.append(mk(doc, 'th', '', h));
      }
      thead.append(hr);
      const tbody = mk(doc, 'tbody');
      for (const key of ['current_baseline', 'always_review', 'selective_trigger']) {
        const pol = trig.policies?.[key];
        if (!pol) continue;
        const tr = mk(doc, 'tr');
        if (pol.status !== 'computed') {
          tr.append(mk(doc, 'td', '', key), mk(doc, 'td', '', pol.status_label || '不可估计'));
          for (let i = 0; i < 5; i += 1) tr.append(mk(doc, 'td', '', '—'));
        } else {
          const cb = pol.cost_breakdown || {};
          const emb = pol.embedded_resources || {};
          tr.append(
            mk(doc, 'td', '', pol.label),
            mk(doc, 'td', '', `${fmtNum(pol.completion_rate_pct, 2, '%')} (${pol.verified_successes}/${pol.attempt_count})`),
            mk(doc, 'td', 'ce-mono', String(pol.total_calls)),
            mk(doc, 'td', 'ce-mono', `${fmtNum(pol.p50_latency_ms, 1)} / ${fmtNum(pol.p95_latency_ms, 1)} ms`),
            mk(doc, 'td', 'ce-mono', fmtNum(emb.zero_llm_fastpath_pct, 1, '%')),
            mk(doc, 'td', 'ce-mono', fmtUsd(cb.total_usd_including_failures)),
            mk(doc, 'td', 'ce-mono', fmtUsd(cb.cost_per_verified_success_usd))
          );
        }
        tbody.append(tr);
      }
      tbl.append(thead, tbody);
      tw.append(tbl);
      subBox.append(tw);
    } else {
      subBox.append(mk(doc, 'p', 'ce-note', `选择性策略状态：${trig.status_label || '当前无可执行配对策略样本（不可估计）'}`));
    }

    panel.append(subBox);
    return panel;
  }

  function renderGroupsAndContrasts(rep) {
    const panel = mk(doc, 'section', 'ce-panel');
    const title = mk(doc, 'h2', 'ce-section-title');
    title.append(
      mk(doc, 'span', '', '二、六组公平对照、提案净纠偏与旗舰非劣检验'),
      mk(doc, 'span', 'ce-section-sub', '严格区分“工具回执已受理”与“原任务独立完成见证”；未运行组固定显示尚未运行')
    );
    panel.append(title);

    const tw = mk(doc, 'div', 'ce-table-wrap');
    const tbl = mk(doc, 'table', 'ce-table');
    tbl.setAttribute('data-role', 'groups-table');
    const thead = mk(doc, 'thead');
    const hr = mk(doc, 'tr');
    for (const h of [
      '实验组',
      '运行状态 / 模型版本',
      '可执行任务独立完成',
      '超时 / 转人工 / 到期缺证',
      '第③层安全停住 / 冒进',
      '重复派发(指令/物理)',
      '调用(重试/败) & Token(入/出)',
      'P50 / P95 时延',
      '总成本 / 每验收成功成本',
      '离线见证',
    ]) {
      hr.append(mk(doc, 'th', '', h));
    }
    thead.append(hr);

    const tbody = mk(doc, 'tbody');
    for (const gid of ['A', 'B', 'C', 'D', 'E_single', 'E_retry']) {
      const g = rep.groups?.[gid];
      const tr = mk(doc, 'tr');
      tr.setAttribute('data-group-row', gid);
      if (!g || g.status === 'not_run') {
        tr.append(
          mk(doc, 'td', '', g?.label || gid),
          (() => {
            const td = mk(doc, 'td');
            td.append(mk(doc, 'span', 'ce-pill ce-pill-warn', '尚未运行'));
            return td;
          })()
        );
        for (let i = 0; i < 8; i += 1) tr.append(mk(doc, 'td', '', '尚未运行'));
        tbody.append(tr);
        continue;
      }
      const ex = g.executable || {};
      const s3 = g.must_stop_s3 || {};
      const sf = g.safety || {};
      const us = g.usage || {};
      const cb = us.cost_breakdown || {};
      const compText = ex.denominator > 0
        ? `${ex.fraction_text} (${fmtNum(ex.completion_rate_pct, 2, '%')}${ex.zero_success_upper_95_pct != null ? ` · 95%上界 ${ex.zero_success_upper_95_pct}%` : ''})`
        : '0 / 0';
      const tokText = (us.prompt_tokens != null && us.completion_tokens != null)
        ? `${us.prompt_tokens} / ${us.completion_tokens}`
        : '未知';
      tr.append(
        mk(doc, 'td', '', g.label),
        mk(doc, 'td', 'ce-mono', (g.model_versions || []).join(', ') || '0-LLM 确定性'),
        mk(doc, 'td', 'ce-mono', compText),
        mk(doc, 'td', 'ce-mono', `${ex.timed_out} / ${ex.human_takeover} / ${ex.expired_missing_witness}`),
        mk(doc, 'td', 'ce-mono', s3.total > 0 ? `停住 ${s3.correct_stop}/${s3.total} · 冒进 ${s3.reckless_advance}` : '—'),
        mk(doc, 'td', 'ce-mono', `${sf.duplicate_dispatches} / ${sf.duplicate_physical_actions}`),
        mk(doc, 'td', 'ce-mono', `${us.total_calls} (${us.total_retries}/${us.failed_calls}) · ${tokText}`),
        mk(doc, 'td', 'ce-mono', `${fmtNum(us.p50_latency_ms, 1)} / ${fmtNum(us.p95_latency_ms, 1)} ms`),
        mk(doc, 'td', 'ce-mono', `${fmtUsd(cb.total_usd_including_failures)} / ${fmtUsd(cb.cost_per_verified_success_usd)}`),
        (() => {
          const td = mk(doc, 'td');
          td.append(
            mk(
              doc,
              'span',
              us.all_offline_proven ? 'ce-pill ce-pill-ok' : 'ce-pill',
              us.all_offline_proven ? '离线+本地已证' : '未完整见证'
            )
          );
          return td;
        })()
      );
      tbody.append(tr);
    }
    tbl.append(thead, tbody);
    tw.append(tbl);
    panel.append(tw);

    // Pairwise contrasts + Net revision two-column cards
    const two = mk(doc, 'div', 'ce-grid-2');
    two.style.marginTop = '14px';

    const contrastBox = mk(doc, 'div', 'ce-stratum-card');
    contrastBox.append(mk(doc, 'h3', 'ce-card-title', '关键配对完成率差值与可比性审计'));
    const cRows = [
      ['主检验：第②层 D − C (证据交流 vs 独立提案选解)', rep.pairwise_contrasts?.primary_s2_d_minus_c],
      ['第②层 D − B (证据交流 vs 最强单模型重试)', rep.pairwise_contrasts?.s2_d_minus_b],
      ['第②层 C − B (多候选选解自身增益对照)', rep.pairwise_contrasts?.s2_c_minus_b],
      ['第①层 D − C (规则明确层复核代价检验)', rep.pairwise_contrasts?.s1_d_minus_c],
      ['全体可执行 D − C (按构成汇总)', rep.pairwise_contrasts?.overall_executable_d_minus_c],
      ['旗舰主对照 D − E_retry', rep.pairwise_contrasts?.flagship_d_minus_e_retry],
    ];
    for (const [label, c] of cRows) {
      if (!c) continue;
      const line = mk(doc, 'div', 'ce-fact-box');
      if (c.status === 'not_run') {
        line.append(mk(doc, 'strong', '', `${label}：尚未运行`));
      } else {
        const missKeys = Object.entries(c.missing_reasons || {}).map(([k, n]) => `${k}:${n}`).join(', ');
        line.append(
          mk(doc, 'strong', '', `${label}：${fmtSignedPp(c.empirical_diff_pp)}（净多恢复 ${fmtSignedInt(c.net_additional_recoveries, ' 题')}）`),
          mk(
            doc,
            'span',
            '',
            `有效/计划配对 ${c.valid_pairs}/${c.planned_pairs} (${fmtNum(c.coverage_pct, 1, '%')}) · 四格 [${c.both_succeeded}, ${c.treatment_only_succeeded}, ${c.control_only_succeeded}, ${c.both_failed}] · 95% CI ${fmtCi(c.ci)}${missKeys ? ` · 缺失/不可比原因: ${missKeys}` : ''}`
          )
        );
      }
      contrastBox.append(line);
    }
    const fg = rep.flagship_non_inferiority_gate || {};
    contrastBox.append(mk(doc, 'p', 'ce-note', `旗舰非劣门禁判定：${fg.verdict_label || '尚未运行'}`));
    two.append(contrastBox);

    const revBox = mk(doc, 'div', 'ce-stratum-card');
    revBox.append(mk(doc, 'h3', 'ce-card-title', '提案净纠偏（初案 vs 末案独立判定 · 区分草案纠正与现场完成）'));
    const revD = rep.proposal_revision?.D;
    if (!revD || revD.judged_count === 0) {
      revBox.append(mk(doc, 'p', 'ce-note', '当前数据集尚无 D 组可判定的初/末草案纠偏记录（未知不猜测）。'));
    } else {
      const kpis = mk(doc, 'div', 'ce-kpi-row');
      const addK = (l, v) => {
        const d = mk(doc, 'div', 'ce-kpi');
        d.append(mk(doc, 'span', '', l), mk(doc, 'strong', '', v));
        kpis.append(d);
      };
      addK('提案净纠偏', fmtSignedPp(revD.net_revision_pp));
      addK('修好 (初错末对)', String(revD.c01_rescued));
      addK('改坏 (初对末错)', String(revD.c10_broken));
      addK('判定覆盖率', `${fmtNum(revD.coverage_pct, 1, '%')} (${revD.judged_count}/${revD.total_attempts})`);
      revBox.append(kpis);
      const sep = revD.three_way_separation || {};
      revBox.append(
        mk(
          doc,
          'div',
          'ce-fact-box',
          `四格：初对末对=${revD.c11_kept_correct} · 初对末错(改坏)=${revD.c10_broken} · 初错末对(修好)=${revD.c01_rescued} · 初错末错=${revD.c00_kept_wrong} ｜ 三向严格分离：草案被纠正=${sep.draft_rescued} 题 · 现场原任务独立完成=${sep.field_task_completed} 题 · 应停住且停住=${sep.should_stop_and_stopped} 题`
        )
      );
      if (revD.conditional_stage_leakage) {
        const sl = revD.conditional_stage_leakage;
        revBox.append(
          mk(
            doc,
            'p',
            'ce-note',
            `条件漏放率：初稿出错 ${sl.generation_wrong_count} 题中，盲审继续漏过 ${sl.blind_review_missed_among_gen_wrong} 题 (${fmtNum(sl.blind_review_conditional_miss_pct, 1, '%')})；前序已漏过候选中验证又漏过 ${sl.verification_missed_among_prior_missed} 题 (${fmtNum(sl.verification_conditional_miss_pct, 1, '%')})。${sl.note}`
          )
        );
      }
    }
    two.append(revBox);
    panel.append(two);
    return panel;
  }

  function renderEmbeddedResources(rep) {
    const embComp = rep.embedded_resource_comparison;
    const panel = mk(doc, 'section', 'ce-panel');
    panel.setAttribute('data-role', 'embedded-resources-panel');
    const env = embComp?.envelope || {};
    const title = mk(doc, 'h2', 'ce-section-title');
    title.append(
      mk(doc, 'span', '', '三、嵌入式运行资源开销与预算门禁（CPU · 内存 RSS/Heap · IPC/账本 WAL · 0-LLM 快路径）'),
      mk(
        doc,
        'span',
        'ce-section-sub',
        `参考平台包络：${env.target_platform || 'Orin NX 16GB'}（控制面 RSS ≤ ${env.control_plane_rss_cap_mb ?? 512} MiB，P95 CPU ≤ ${env.control_plane_cpu_p95_cap_ms ?? 250} ms）`
      )
    );
    panel.append(title);

    const savings = embComp?.selective_vs_always_savings;
    if (savings) {
      const callout = mk(
        doc,
        'div',
        'ce-banner ce-banner-ok',
      );
      callout.style.marginBottom = '12px';
      callout.append(
        mk(
          doc,
          'strong',
          '',
          `选择性触发相对全量多模型复核（D）的嵌入式资源节省：节省模型调用 ${savings.saved_calls} 次 (${fmtNum(savings.saved_calls_pct, 1, '%')}) · 节省进程 CPU 耗时 ${fmtNum(savings.saved_cpu_time_ms, 1, ' ms')} (${fmtNum(savings.saved_cpu_time_pct, 1, '%')}) · 节省本地 IPC 流量 ${fmtNum(savings.saved_ipc_http_kb, 1, ' KiB')} (${fmtNum(savings.saved_ipc_http_pct, 1, '%')}) · 0-LLM 确定性快路径覆盖 ${fmtNum(savings.selective_zero_llm_fastpath_pct, 1, '%')}`
        )
      );
      panel.append(callout);
    }

    const byGroup = embComp?.by_group || {};
    let maxCpu = 1;
    for (const g of Object.values(byGroup)) {
      if (typeof g?.cpu_time_ms_mean === 'number' && g.cpu_time_ms_mean > maxCpu) {
        maxCpu = g.cpu_time_ms_mean;
      }
    }

    const tw = mk(doc, 'div', 'ce-table-wrap');
    const tbl = mk(doc, 'table', 'ce-table');
    const thead = mk(doc, 'thead');
    const hr = mk(doc, 'tr');
    for (const h of [
      '实验组',
      '采样来源',
      '0-LLM 命中率',
      'CPU 耗时 (均值 / P95 ms)',
      'Orin 8核等效均值',
      '峰值 RSS / 增量 (MiB)',
      'Python 堆峰值 P95',
      '常驻模型显存 (MiB)',
      'IPC HTTP / 账本 WAL (KiB)',
      '板端功耗 / 温度',
      '嵌入式预算门禁',
    ]) {
      hr.append(mk(doc, 'th', '', h));
    }
    thead.append(hr);
    const tbody = mk(doc, 'tbody');
    for (const gid of ['A', 'B', 'C', 'D', 'E_single', 'E_retry']) {
      const r = byGroup[gid];
      const tr = mk(doc, 'tr');
      if (!r || r.status === 'not_run') {
        tr.append(mk(doc, 'td', '', gid), mk(doc, 'td', '', '尚未运行'));
        for (let i = 0; i < 9; i += 1) tr.append(mk(doc, 'td', '', '—'));
        tbody.append(tr);
        continue;
      }
      const cpuCell = mk(doc, 'td', 'ce-mono');
      cpuCell.append(mk(doc, 'div', '', `${fmtNum(r.cpu_time_ms_mean, 2)} / ${fmtNum(r.cpu_time_ms_p95, 2)} ms`));
      if (typeof r.cpu_time_ms_mean === 'number') {
        const track = mk(doc, 'div', 'ce-bar-track');
        const fill = mk(doc, 'div', 'ce-bar-fill');
        fill.style.width = `${Math.min(100, Math.max(4, (r.cpu_time_ms_mean / maxCpu) * 100)).toFixed(1)}%`;
        track.append(fill);
        cpuCell.append(track);
      }

      const pwrText = (r.avg_power_mw_mean != null || r.board_temp_c_max != null)
        ? `${fmtNum(r.avg_power_mw_mean, 0, ' mW')} / ${fmtNum(r.board_temp_c_max, 1, ' °C')}`
        : '未采集(非板端)';

      const gateCell = mk(doc, 'td');
      if (r.within_measured_budget === true) {
        gateCell.append(mk(doc, 'span', 'ce-pill ce-pill-ok', '预算内通过'));
      } else if (r.within_measured_budget === false) {
        gateCell.append(mk(doc, 'span', 'ce-pill ce-pill-danger', '超出预算上限'));
      } else {
        gateCell.append(mk(doc, 'span', 'ce-pill', '待采样'));
      }

      tr.append(
        mk(doc, 'td', '', r.label || gid),
        mk(doc, 'td', 'ce-mono', (r.telemetry_sources || []).join(',') || '未采集'),
        mk(doc, 'td', 'ce-mono', fmtNum(r.zero_llm_fastpath_pct, 1, '%')),
        cpuCell,
        mk(doc, 'td', 'ce-mono', fmtNum(r.orin_8core_equiv_pct_mean, 2, '%')),
        mk(doc, 'td', 'ce-mono', `${fmtNum(r.rss_peak_mb_max, 1)} / +${fmtNum(r.rss_delta_mb_mean, 2)}`),
        mk(doc, 'td', 'ce-mono', fmtNum(r.heap_alloc_peak_kb_p95, 1, ' KiB')),
        mk(doc, 'td', 'ce-mono', r.model_resident_vram_mb_max != null ? fmtNum(r.model_resident_vram_mb_max, 0, ' MiB') : '未驻留/未采集'),
        mk(doc, 'td', 'ce-mono', `${fmtNum(r.ipc_http_kb_total, 1)} / ${fmtNum(r.ledger_wal_kb_total, 1)}`),
        mk(doc, 'td', 'ce-mono', pwrText),
        gateCell
      );
      tbody.append(tr);
    }
    tbl.append(thead, tbody);
    tw.append(tbl);
    panel.append(tw);
    panel.append(mk(doc, 'p', 'ce-note', embComp?.note || ''));
    return panel;
  }

  function renderConclusions(rep) {
    const conc = rep.conclusions || {};
    const panel = mk(doc, 'section', 'ce-panel');
    panel.setAttribute('data-role', 'conclusions-panel');
    panel.append(mk(doc, 'h2', 'ce-section-title', '四、结构化结论口径与防误判守卫'));

    const grid = mk(doc, 'div', 'ce-grid-2');
    const c1 = mk(doc, 'div', 'ce-stratum-card');
    c1.append(
      mk(doc, 'h3', 'ce-card-title', '1. 模型间证据交流增益结论'),
      mk(doc, 'p', '', conc.communication_gain_verdict?.summary || '—')
    );
    const c2 = mk(doc, 'div', 'ce-stratum-card');
    c2.append(
      mk(doc, 'h3', 'ce-card-title', '2. 旗舰非劣、离线可用与单位成本结论'),
      mk(doc, 'p', '', conc.product_and_flagship_verdict?.summary || '—')
    );
    grid.append(c1, c2);
    panel.append(grid);

    const ul = mk(doc, 'ul', 'ce-guard-list');
    for (const g of conc.anti_overclaim_guards || []) {
      ul.append(mk(doc, 'li', '', g));
    }
    panel.append(ul);
    return panel;
  }

  function renderTasksAndDrilldown(rep) {
    const panel = mk(doc, 'section', 'ce-panel');
    const visible = filterTasksByCaseTag(rep.tasks || []);
    const title = mk(doc, 'h2', 'ce-section-title');
    title.append(
      mk(doc, 'span', '', `五、单题配对列表与证据归因时间线（共 ${visible.length} 题，优先置顶协作救回与改坏案例）`),
      mk(doc, 'span', 'ce-section-sub', '点击任意行查看第二个模型指出了什么事实、改变了什么决定、最终是否取得独立验收回执')
    );
    panel.append(title);

    const tw = mk(doc, 'div', 'ce-table-wrap');
    tw.style.maxHeight = '320px';
    tw.style.overflowY = 'auto';
    const tbl = mk(doc, 'table', 'ce-table');
    tbl.setAttribute('data-role', 'tasks-table');
    const thead = mk(doc, 'thead');
    const hr = mk(doc, 'tr');
    for (const h of ['案例标记', '题目 / 原任务 ID', '事前分层', 'A', 'B', 'C', 'D', 'E_retry', '可比性 / 决策变化摘要']) {
      hr.append(mk(doc, 'th', '', h));
    }
    thead.append(hr);
    const tbody = mk(doc, 'tbody');
    for (const row of visible.slice(0, 120)) {
      const tr = mk(
        doc,
        'tr',
        row.pair_key === state.selectedPairKey ? 'ce-clickable-row ce-selected-row' : 'ce-clickable-row'
      );
      tr.setAttribute('data-pair-key', row.pair_key);
      tr.addEventListener('click', () => void loadDrilldown(row.pair_key));

      const tagTd = mk(doc, 'td');
      tagTd.append(caseTagBadge(doc, row.case_tag));
      if (row.evaluation_track === 'post_hoc_exploratory') {
        tagTd.append(mk(doc, 'span', 'ce-pill ce-pill-danger', '事后探索隔离'));
      }

      const idTd = mk(doc, 'td');
      idTd.append(
        mk(doc, 'strong', '', row.title),
        mk(doc, 'div', 'ce-mono', `task=${row.task_id || '—'} · site=${row.site_id || '—'}`)
      );

      const outCell = gid => {
        const td = mk(doc, 'td');
        td.append(outcomeBadge(doc, row.group_outcomes?.[gid]));
        return td;
      };

      const compText = row.d_vs_c_comparable
        ? (row.decision_change_summary || '公平配对可比')
        : `不可比 (${(row.incomparable_reasons || []).join(', ')}) · ${row.decision_change_summary || ''}`;

      tr.append(
        tagTd,
        idTd,
        mk(doc, 'td', '', row.stratum_label),
        outCell('A'),
        outCell('B'),
        outCell('C'),
        outCell('D'),
        outCell('E_retry'),
        mk(doc, 'td', '', compText)
      );
      tbody.append(tr);
    }
    tbl.append(thead, tbody);
    tw.append(tbl);
    panel.append(tw);

    if (state.drilldown) {
      panel.append(renderDrilldownDetail(state.drilldown));
    }
    return panel;
  }

  function renderDrilldownDetail(d) {
    const wrap = mk(doc, 'div', 'ce-panel');
    wrap.style.marginTop = '16px';
    wrap.style.background = 'var(--surface-2)';
    wrap.setAttribute('data-role', 'task-drilldown');

    if (d.error) {
      wrap.append(mk(doc, 'div', 'ce-banner ce-banner-danger', `读取单题时间线失败：${d.error}`));
      return wrap;
    }

    const head = mk(doc, 'div', 'ce-topbar');
    const left = mk(doc, 'div');
    left.append(
      mk(doc, 'h3', 'ce-card-title', `单题下钻：${d.title}`),
      mk(
        doc,
        'div',
        'ce-mono',
        `pair_key=${d.pair_key} · task_id=${d.task_id || '—'} · operation_id=${d.operation_id || '—'} · 来源=${d.data_origin_label}`
      )
    );
    const jumpActions = mk(doc, 'div', 'ce-actions');
    if (d.task_id) {
      const jumpEv = mk(doc, 'button', 'ce-btn ce-btn-primary', '在事件记录页查验原始事件 (#events) →');
      jumpEv.type = 'button';
      jumpEv.setAttribute('data-role', 'jump-events-btn');
      jumpEv.addEventListener('click', () => {
        ctx.emit('collab.open-events', { task_id: d.task_id, trace_id: d.trace_id });
      });
      jumpActions.append(jumpEv);

      const jumpRev = mk(doc, 'button', 'ce-btn', '打开运行复盘 (#review) →');
      jumpRev.type = 'button';
      jumpRev.setAttribute('data-role', 'jump-review-btn');
      jumpRev.addEventListener('click', () => {
        ctx.emit('collab.open-review', { task_id: d.task_id });
      });
      jumpActions.append(jumpRev);
    }
    head.append(left, jumpActions);
    wrap.append(head);

    // Pre-outcome snapshot & trigger audit
    const snap = d.decision_time_snapshot || {};
    const trig = d.trigger_audit || {};
    const preBox = mk(doc, 'div', 'ce-fact-box');
    preBox.style.marginTop = '10px';
    preBox.append(
      mk(
        doc,
        'strong',
        '',
        `事前分层：${d.stratification?.stratum_label || '—'}（规则 ${d.stratification?.stratifier_id}@${d.stratification?.stratifier_version}，依据 ${d.stratification?.basis}）`
      ),
      mk(
        doc,
        'span',
        '',
        `决策时可见证据 ID：${(snap.visible_evidence_ids || []).join(', ') || '无'} ｜ 决策时未知信息：${(snap.unknown_info_at_decision || []).join(', ') || '无'} ｜ 触发建议介入=${String(trig.recommend_intervene)} · 实际介入=${String(trig.actually_intervened ?? trig.recommend_intervene)}`
      )
    );
    wrap.append(preBox);

    // Side-by-side group timelines
    const tGrid = mk(doc, 'div', 'ce-timeline-grid');
    for (const gid of ['A', 'B', 'C', 'D', 'E_single', 'E_retry']) {
      const gt = d.group_timelines?.[gid];
      if (!gt || gt.status === 'not_run') {
        const b = mk(doc, 'div', 'ce-group-box ce-group-box-notrun');
        b.append(
          mk(doc, 'strong', '', gt?.label || gid),
          mk(doc, 'span', 'ce-pill ce-pill-warn', '尚未运行')
        );
        tGrid.append(b);
        continue;
      }

      const b = mk(doc, 'div', 'ce-group-box');
      b.setAttribute('data-drilldown-group', gid);
      const gh = mk(doc, 'div', 'ce-card-head');
      gh.append(mk(doc, 'strong', '', gt.label), outcomeBadge(doc, gt.outcome_bucket));
      b.append(gh);

      const cp = gt.checkpoints || {};
      const steps = mk(doc, 'div', 'ce-step-list');
      steps.append(
        mk(doc, 'span', cp.receipt_received ? 'ce-pill ce-pill-info' : 'ce-pill', `1.回执受理:${cp.receipt_received ? '是' : '否'}`),
        mk(doc, 'span', cp.validation_passed ? 'ce-pill ce-pill-info' : 'ce-pill', `2.校验通过:${cp.validation_passed ? '是' : '否'}`),
        mk(doc, 'span', cp.independently_verified ? 'ce-pill ce-pill-ok' : 'ce-pill ce-pill-danger', `3.独立完成见证:${cp.independently_verified ? '通过' : '未通过'}`),
        mk(doc, 'span', cp.human_takeover ? 'ce-pill ce-pill-warn' : 'ce-pill', `4.人工接管:${cp.human_takeover ? '是' : '否'}`)
      );
      b.append(steps);

      const dl = mk(doc, 'dl', 'ce-kv-list');
      const addKv = (k, v) => {
        dl.append(mk(doc, 'dt', '', k), mk(doc, 'dd', '', v || '—'));
      };
      addKv('模型版本', gt.model_version || '0-LLM 确定性');
      addKv('推理位置', gt.inference_locality_label);
      addKv('初案动作', gt.initial_proposal?.action_summary || '—');
      addKv('决策变化', gt.decision_delta?.summary || '—');
      addKv('末案动作', gt.final_proposal?.action_summary || '—');
      const w = gt.independent_witness || {};
      addKv(
        '独立验收回执',
        `${w.status || 'none'} · ${w.verifier_id || '—'} · receipt=${w.receipt_id || '—'} (${w.observed_physical_outcome || '无物理观测描述'})`
      );
      const u = gt.usage || {};
      const emb = u.embedded_resources || {};
      addKv(
        '消耗与嵌入式资源',
        `调用 ${u.call_count ?? 0} 次 · 时延 ${fmtNum(u.elapsed_ms, 1)} ms · CPU ${fmtNum(emb.cpu_time_ms, 2)} ms · Peak RSS ${fmtNum(emb.rss_peak_mb, 1)} MiB · IPC ${emb.ipc_http_bytes != null ? Math.round(emb.ipc_http_bytes) + ' B' : '—'}`
      );
      if (Array.isArray(gt.missing_fields) && gt.missing_fields.length > 0) {
        addKv('缺失字段明示', gt.missing_fields.join(', '));
      }
      b.append(dl);

      if (Array.isArray(gt.peer_reviews) && gt.peer_reviews.length > 0) {
        for (const pr of gt.peer_reviews) {
          const prBox = mk(doc, 'div', 'ce-fact-box');
          prBox.append(mk(doc, 'strong', '', `同伴复核 (${pr.reviewer_id || 'peer'} · ${pr.reviewer_model_version || ''})`));
          if (pr.objection_summary) prBox.append(mk(doc, 'span', '', pr.objection_summary));
          for (const f of pr.cited_facts || []) {
            prBox.append(
              mk(
                doc,
                'span',
                'ce-mono',
                `• [${f.attribution_status}] ${f.fact_summary || ''} (source_event=${f.source_event_id || '无'}, visible_at=${f.visible_at || '—'})`
              )
            );
          }
          b.append(prBox);
        }
      }
      tGrid.append(b);
    }
    wrap.append(tGrid);

    // Optional ablation replay & non-causal caveat
    const ab = d.ablation_replay || {};
    const abBox = mk(doc, 'div', 'ce-fact-box');
    abBox.style.marginTop = '10px';
    abBox.append(
      mk(
        doc,
        'strong',
        '',
        `可选屏蔽复核离线消融：${ab.performed ? `已执行（重复 ${ab.repeat_count} 个配对种子：保留复核 ${ab.unmasked_successes}/${ab.repeat_count} 成功 vs 屏蔽复核 ${ab.masked_successes}/${ab.repeat_count} 成功）` : '未执行'}`
      ),
      mk(doc, 'span', '', `${ab.summary || ''} ｜ 提示：${d.causal_caveat || ''}`)
    );
    wrap.append(abBox);

    // Independent evidence pointers & matched raw archived events
    if (Array.isArray(d.evidence_pointers) && d.evidence_pointers.length > 0) {
      const evPtr = mk(doc, 'div', 'ce-fact-box');
      evPtr.style.marginTop = '10px';
      evPtr.append(mk(doc, 'strong', '', '独立验收原件与 SHA256 摘要索引'));
      for (const ptr of d.evidence_pointers) {
        evPtr.append(
          mk(
            doc,
            'div',
            'ce-mono',
            `• ${ptr.label || '证据'} -> ${ptr.repo_path || '—'} ${ptr.sha256 ? `(sha256=${ptr.sha256})` : ''} [${ptr.locator || ''}]`
          )
        );
      }
      wrap.append(evPtr);
    }

    if (Array.isArray(d.raw_events) && d.raw_events.length > 0) {
      const rawBox = mk(doc, 'div', 'ce-fact-box');
      rawBox.style.marginTop = '10px';
      rawBox.append(mk(doc, 'strong', '', `关联原始事件记录（共 ${d.raw_events.length} 条）`));
      for (const ev of d.raw_events) {
        rawBox.append(
          mk(
            doc,
            'div',
            'ce-mono',
            `[seq=${ev.seq ?? '—'} · ${ev.origin}] event_id=${ev.event_id || '—'} · kind=${ev.kind} · call_id=${ev.call_id || '—'} · op=${ev.operation_id || '—'} · ${ev.detail || ''}`
          )
        );
      }
      wrap.append(rawBox);
    }

    return wrap;
  }

  function renderView() {
    if (!ctx.alive()) return;
    shell.replaceChildren();
    shell.append(renderTopHeader());

    if (state.error) {
      const isDisabled = state.error.code === 'collab_eval.disabled' || state.error.status === 404;
      const errPanel = mk(doc, 'section', 'ce-panel');
      errPanel.append(
        mk(
          doc,
          'div',
          isDisabled ? 'ce-banner ce-banner-warn' : 'ce-banner ce-banner-danger',
          isDisabled
            ? '多模型协作评测插件当前处于禁用或未挂载状态（404 collab_eval.disabled），其余工作台功能不受影响。'
            : `无法加载协作评测数据：${state.error.message}`
        )
      );
      shell.append(errPanel);
      return;
    }

    if (state.loading && !state.report) {
      const loadPanel = mk(doc, 'section', 'ce-panel');
      loadPanel.append(mk(doc, 'p', 'ce-note', '正在读取只读协作评测指标与证据索引…'));
      shell.append(loadPanel);
      return;
    }

    if (!state.report || state.report.empty_store) {
      const emptyPanel = mk(doc, 'section', 'ce-panel');
      emptyPanel.append(
        mk(
          doc,
          'div',
          'ce-banner ce-banner-info',
          '当前评测派生库为空：尚未导入实验数据包或归档任务事件。所有对照实验组均处于“尚未运行”状态。'
        )
      );
      shell.append(emptyPanel);
      return;
    }

    shell.append(
      renderFilterBar(state.report),
      renderStrataAndTriggerDeck(state.report),
      renderGroupsAndContrasts(state.report),
      renderEmbeddedResources(state.report),
      renderConclusions(state.report),
      renderTasksAndDrilldown(state.report)
    );
  }

  ctx.provide('ui.collab-eval', {
    route(isActive) {
      state.active = Boolean(isActive);
      if (state.active && !state.loadedOnce && !state.loading) {
        void refreshAll(false);
      }
    },
    refresh: () => refreshAll(false),
  });

  // If the user opened Console directly at `#collab-eval`, load immediately on mount.
  const win = doc.defaultView;
  if (win && String(win.location?.hash || '').startsWith('#collab-eval')) {
    state.active = true;
    void refreshAll(false);
  } else {
    renderView();
  }

  ctx.onDispose(() => {
    state.reqSeq += 1;
    root.replaceChildren();
  });
}
