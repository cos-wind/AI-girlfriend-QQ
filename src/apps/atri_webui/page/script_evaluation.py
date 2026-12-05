from __future__ import annotations

PART = r"""const EV_GATE_FALLBACK = new Set(['no_leak','safety','role_break']);
const EV_LEGACY_FALLBACK = new Set(['relevancy','accuracy','completeness','coherence','faithfulness','hallucination']);
// 维度分组以 /api/insights/status 的 config.dimension_meta 为准（与 metrics 注册表同源）；
// 这里只保留一份兜底，接口失败时页面仍能分组。
let evaluationMeta = {};
function evInt(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString('zh-CN') : '0';
}
function evScore(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(2) : '—';
}
function evColor(value) {
  const n = Number(value);
  if(!Number.isFinite(n)) return '#DCDCDC';
  return n >= 4 ? '#2E8B6F' : (n >= 3 ? '#A8762B' : '#A8412F');
}
function evMeta(key) {
  const meta = evaluationMeta[key] || {};
  return {
    label: evaluationLabels[key] || meta.label || key,
    gate: meta.gate != null ? !!meta.gate : EV_GATE_FALLBACK.has(key),
    legacy: meta.legacy != null ? !!meta.legacy : EV_LEGACY_FALLBACK.has(key),
    weight: meta.weight == null ? 1 : Number(meta.weight)
  };
}
async function loadEvaluation(force=false) {
  if(window._evaluationLoading) return;
  window._evaluationLoading = true;
  try {
    const selectedModelType = $('evaluationModelType')?.value || '';
    const [status, dashboard, modelData] = await Promise.all([
      api('/api/insights/status'),
      api('/api/evaluations/dashboard?days=30' + (selectedModelType ? '&model_type=' + encodeURIComponent(selectedModelType) : '')),
      api('/api/model-profiles')
    ]);
    const evaluation = status.evaluation || {};
    if(status.config?.dimension_labels) Object.assign(evaluationLabels, status.config.dimension_labels);
    if(status.config?.dimension_meta) evaluationMeta = status.config.dimension_meta;
    const dimensionSelect = $('evaluationDimension');
    if(dimensionSelect) {
      const current = dimensionSelect.value;
      dimensionSelect.innerHTML = '<option value="">全部维度</option>' + Object.entries(status.config?.dimension_labels || {})
        .map(([key,label])=>'<option value="' + escapeHtml(key) + '">' + escapeHtml(label) + '</option>').join('');
      if(current) dimensionSelect.value = current;
    }

    const chips = [
      '<b>' + (evaluation.enabled ? '异步评测运行中' : '评测总开关已关闭') + '</b>',
      '判官 ' + escapeHtml(evaluation.model || '未配置'),
      evaluation.judge_ready ? '凭据就绪' : '凭据缺失',
      '队列 ' + Number(evaluation.queue_size || 0),
      '并发 ' + Number(evaluation.workers || 0),
      '口径 ' + escapeHtml(evaluation.rubric_version || 'judge')
    ];
    if(Number(evaluation.rate_limited_total || 0)) chips.push('本次运行限流 ' + Number(evaluation.rate_limited_total) + ' 次');
    if(evaluation.paused) chips.push('已暂停 ' + Number(evaluation.paused_seconds || 0) + ' 秒 · ' + escapeHtml(evaluation.pause_reason || '判官限流'));
    const statusBox = $('evaluationState');
    statusBox.className = 'ev-status' + (evaluation.paused ? ' paused' : '');
    statusBox.innerHTML = '<i class="ev-dot"></i>' + chips.join('<span class="ev-sep">·</span>');

    const profileSelect = $('evaluationModelProfile');
    const chatProfiles = (modelData.profiles || []).filter(profile => profile.model_type === 'chat' && profile.has_api_key);
    const selectedProfile = status.config?.judge_profile_id || '';
    profileSelect.innerHTML = '<option value="">跟随当前聊天模型</option>' + chatProfiles.map(profile =>
      '<option value="' + escapeHtml(profile.id) + '">' + escapeHtml(profile.name || profile.model) + ' · ' + escapeHtml(profile.provider || '') + '</option>'
    ).join('');
    profileSelect.value = chatProfiles.some(profile => profile.id === selectedProfile) ? selectedProfile : '';

    const counts = dashboard.counts || {};
    const total = Number(counts.total || 0);
    const completed = Number(counts.completed || 0);
    const failed = Number(counts.failed || 0);
    const replyFailed = Number(counts.reply_failed || 0);
    const degraded = Number(counts.reply_degraded || 0);
    const pending = Number(counts.pending || 0);
    const coverage = total ? completed / total : null;
    const coverageText = coverage == null ? '—' : (coverage * 100).toFixed(0);
    const cards = [
      ['评测完成率', coverageText, coverage == null ? '' : '<span class="unit">%</span>',
        coverage == null ? '窗口内还没有样本' : ('已完成 ' + evInt(completed) + ' / 共 ' + evInt(total) + ' 条'),
        coverage != null && coverage < 0.6],
      ['已完成', evInt(completed), '', '六维评分齐全', false],
      ['待处理', evInt(pending), '', '排队与评测中', false],
      ['评测失败', evInt(failed), '', '判官调用失败，可重试', failed > 0],
      ['回复失败', evInt(replyFailed), '', '未发出，不计分', replyFailed > 0],
      ['降级送达', evInt(degraded), '', '兜底话术送达，不计分', false]
    ];
    $('evaluationStats').innerHTML = cards.map(([label,value,unit,caption,bad]) =>
      '<div class="ev-kpi-card"><span>' + label + '</span>'
      + '<strong class="' + (bad ? 'is-bad' : '') + '">' + value + (unit || '') + '</strong>'
      + '<small>' + caption + '</small></div>'
    ).join('');

    const delivery = dashboard.delivery || {};
    $('evaluationDeliveryStats').textContent = '消息发送 ' + evInt(delivery.total) + ' 条 · 成功 '
      + evInt(delivery.success) + ' · 失败 ' + evInt(delivery.failed) + '（发送统计与质量分分别计算）';
    const deliveryRows = Object.fromEntries((delivery.by_model || []).map(item => [item.model_type, item]));
    const modelRows = Object.fromEntries((dashboard.model_types || []).map(item => [item.model_type, item]));
    $('evaluationModelStats').innerHTML =
      '<table class="ev-table"><colgroup><col style="width:120px"><col><col><col><col><col><col><col></colgroup>'
      + '<thead><tr><th>能力</th><th class="num">总量</th><th class="num">已完成</th><th class="num">评测失败</th>'
      + '<th class="num">回复失败</th><th class="num">降级</th><th class="num">均分</th><th class="num">送达成功</th></tr></thead><tbody>'
      + Object.keys(evaluationModelLabels).map(key => {
          const item = modelRows[key] || {}, sent = deliveryRows[key] || {};
          return '<tr><td>' + evaluationModelLabels[key] + '</td>'
            + '<td class="num">' + evInt(item.total) + '</td>'
            + '<td class="num">' + evInt(item.completed) + '</td>'
            + '<td class="num' + (Number(item.failed) ? ' ev-num-bad' : '') + '">' + evInt(item.failed) + '</td>'
            + '<td class="num' + (Number(item.reply_failed) ? ' ev-num-bad' : '') + '">' + evInt(item.reply_failed) + '</td>'
            + '<td class="num' + (Number(item.reply_degraded) ? ' ev-num-warn' : '') + '">' + evInt(item.reply_degraded) + '</td>'
            + '<td class="num">' + (item.average == null ? '—' : Number(item.average).toFixed(2)) + '</td>'
            + '<td class="num">' + (sent.success == null ? '—' : evInt(sent.success)) + '</td></tr>';
        }).join('')
      + '</tbody></table>';

    renderEvaluationDimensions(evaluation, dashboard);
    renderEvaluationTrend(dashboard.trend || [], dashboard.trend_meta || {});
    renderEvaluationTrendDetails(dashboard.trend || [], dashboard.trend_meta || {});
    renderEvaluationIssues(dashboard);
    await loadEvaluationRecords();
    if(force) toast('评测看板已刷新');
  } catch(error) {
    $('evaluationState').textContent = '评测看板读取失败：' + error.message;
  } finally {
    window._evaluationLoading = false;
  }
}
function renderEvaluationDimensions(evaluation, dashboard) {
  const target = $('evaluationDimensions');
  const map = Object.fromEntries((dashboard.dimensions || []).map(item => [item.dimension, item]));
  const enabled = (evaluation.dimensions || []).slice();
  const seen = [...new Set([...enabled, ...Object.keys(map)])];
  const groups = [
    {key:'core', title:'人设核心 · 计入总分', items:seen.filter(key => { const m = evMeta(key); return !m.gate && !m.legacy; })},
    {key:'gate', title:'护栏 · 不计总分', items:seen.filter(key => evMeta(key).gate)},
    {key:'legacy', title:'历史口径 · 仅旧记录', items:seen.filter(key => evMeta(key).legacy)}
  ];
  const alerts = (dashboard.gate_alerts || []);
  const alertTotal = alerts.reduce((sum,item) => sum + Number(item.warned || 0), 0);
  const rowsHtml = groups.filter(group => group.items.length).map(group => {
    const rows = group.items.map(key => {
      const item = map[key] || {}, meta = evMeta(key);
      const value = item.average == null ? null : Number(item.average);
      const width = value == null ? 0 : Math.max(0, Math.min(100, value / 5 * 100));
      const color = group.key === 'legacy' ? '#C9CBCE' : evColor(value);
      return '<div class="ev-bar' + (value == null ? ' is-missing' : '') + '">'
        + '<span class="ev-bar-name" title="' + escapeHtml(meta.label) + '">' + escapeHtml(meta.label) + '</span>'
        + '<span class="ev-bar-track"><i style="width:' + width.toFixed(1) + '%;background:' + color + '"></i></span>'
        + '<span class="ev-bar-value">' + (value == null ? '—' : value.toFixed(2)) + '</span></div>';
    }).join('');
    const note = group.key === 'gate' && alertTotal ? '<em>告警 ' + evInt(alertTotal) + ' 次</em>' : '';
    return '<div class="ev-bar-group">' + group.title + note + '</div>' + rows;
  }).join('');
  const scale = '<div class="ev-scale"><div></div><div><span>0</span><span>1</span><span>2</span><span>3</span><span>4</span><span>5</span></div><div></div></div>';
  target.innerHTML = rowsHtml
    ? rowsHtml + scale
    : '<div class="ev-empty">还没有维度评分</div>';
}
function renderEvaluationIssues(dashboard) {
  const blocks = [
    {title:'内容问题', note:'判官给出的具体缺陷', items:(dashboard.top_issues || []).map(item => ({
      label:item.label || item.code || '未分类', count:item.count, sample:item.sample || '', color:'#A8412F'
    }))},
    {title:'判官失败', note:'回复没问题，打分这一步失败', items:(dashboard.judge_failures || []).map(item => ({
      label:item.label || item.code || '判官调用失败', count:item.count, sample:'', color:'#A8762B'
    }))},
    {title:'回复失败', note:'未发出，不计分', items:(dashboard.reply_failures || []).map(item => ({
      label:item.label || item.code || '未分类', count:item.count, sample:'', color:'#A8412F'
    }))},
    {title:'降级送达', note:'兜底话术已发出，不计分', items:(dashboard.reply_degraded || []).map(item => ({
      label:item.label || item.code || '未分类', count:item.count, sample:'', color:'#A8762B'
    }))}
  ];
  $('evaluationIssues').innerHTML = blocks.map(block => {
    const total = block.items.reduce((sum,item) => sum + Number(item.count || 0), 0);
    const max = block.items.reduce((peak,item) => Math.max(peak, Number(item.count || 0)), 0);
    const rows = block.items.length ? block.items.map(item => {
      const width = max ? Math.max(2, Number(item.count || 0) / max * 100) : 0;
      return '<div class="ev-issue-row"><div>' + escapeHtml(item.label)
        + '<span class="ev-issue-bar"><i style="width:' + width.toFixed(1) + '%;background:' + item.color + '"></i></span>'
        + (item.sample ? '<em title="' + escapeHtml(item.sample) + '">' + escapeHtml(item.sample) + '</em>' : '')
        + '</div><span>' + evInt(item.count) + '</span></div>';
    }).join('') : '<div class="ev-issue-empty">没有记录</div>';
    return '<div class="ev-issue-block"><h4><span>' + block.title + '</span><b>' + evInt(total) + '</b></h4>'
      + '<div class="ev-block-sub" style="margin:-4px 0 6px">' + block.note + '</div>' + rows + '</div>';
  }).join('');
}
async function saveEvaluationModelProfile() {
  try {
    await api('/api/insights/config',{method:'POST',body:JSON.stringify({
      EVALUATION_MODEL_PROFILE_ID:$('evaluationModelProfile').value
    })});
    toast('评测模型已切换');
    await loadEvaluation(true);
  } catch(error) {
    toast('评测模型切换失败：' + error.message);
  }
}
function renderEvaluationTrend(items, meta) {
  const svg = $('evaluationTrend');
  const legend = $('evaluationTrendLegend');
  if(!items.length) {
    legend.innerHTML = '';
    svg.innerHTML = '<text x="460" y="152" text-anchor="middle" fill="#B4B7BB" font-size="12">最近 30 天还没有完成的评测</text>';
    return;
  }
  legend.innerHTML = '<span class="line-quality"><i></i>质量指数</span>'
    + '<span class="line-band"><i class="band"></i>P25–P75 区间</span>'
    + '<span class="line-base"><i class="dashed"></i>窗口平均</span>';
  const left = 62, right = 896, top = 16, bottom = 252;
  const number = (item,key,fallback)=>{ const value = Number(item?.[key]); return Number.isFinite(value) ? value : fallback; };
  const quality = items.map(item => number(item,'quality_index',number(item,'median',number(item,'average',0))));
  const low = items.map((item,index)=>number(item,'p25',quality[index]));
  const high = items.map((item,index)=>number(item,'p75',quality[index]));
  const rawMin = Math.min(...low,...quality), rawMax = Math.max(...high,...quality);
  // 刻度落在整数上：4.5 / 3.9 / 3.3 / 2.8 这种刻度读起来没有参照意义。
  const rawStep = Math.max(rawMax - rawMin, 0.2) / 4;
  const yStep = [0.05,0.1,0.2,0.25,0.5,1,2].find(candidate => rawStep <= candidate) || 2;
  let yMin = Math.max(0, Math.floor(rawMin / yStep) * yStep);
  let yMax = Math.min(5, Math.ceil(rawMax / yStep) * yStep);
  if(yMax - yMin < yStep * 2) yMax = Math.min(5, yMin + yStep * 2);
  if(yMax <= yMin) { yMin = 0; yMax = 5; }
  const tickCount = Math.max(1, Math.round((yMax - yMin) / yStep));
  const tickText = value => yStep < 1 ? value.toFixed(1) : value.toFixed(0);
  const yOf = value => bottom - (Math.max(yMin,Math.min(yMax,value)) - yMin) / (yMax - yMin) * (bottom - top);
  const points = items.map((item,index) => {
    const x = items.length === 1 ? (left + right) / 2 : left + (right - left) * index / (items.length - 1);
    return {x, y:yOf(quality[index]), value:quality[index], average:number(item,'average',quality[index]),
      day:String(item.day || ''), low:low[index], high:high[index], delta:number(item,'delta',0)};
  });
  const grid = Array.from({length:tickCount + 1}, (_,index) => {
    const value = yMin + yStep * index, y = yOf(value);
    return '<line x1="' + left + '" y1="' + y + '" x2="' + right + '" y2="' + y + '" stroke="#F0F0F0" stroke-width="1"/>'
      + '<text x="' + (left - 12) + '" y="' + (y + 4) + '" text-anchor="end" fill="#8E9196" font-size="11">' + tickText(value) + '</text>';
  }).join('');
  const band = [...points.map(point => point.x + ',' + yOf(point.high)),
    ...[...points].reverse().map(point => point.x + ',' + yOf(point.low))].join(' ');
  const step = Math.max(1, Math.ceil(points.length / 7));
  const labels = points.filter((_,index) => index === 0 || index === points.length - 1 || index % step === 0)
    .map(point => '<text x="' + point.x + '" y="' + (bottom + 20) + '" text-anchor="middle" fill="#8E9196" font-size="11">'
      + escapeHtml(point.day.slice(5)) + '</text>').join('');
  const baseline = number(meta,'average',0);
  svg.innerHTML = grid
    + '<line x1="' + left + '" y1="' + yOf(baseline) + '" x2="' + right + '" y2="' + yOf(baseline) + '" stroke="#A8762B" stroke-width="1.2" stroke-dasharray="5 4"/>'
    + '<polygon points="' + band + '" fill="rgba(61,127,193,.12)"/>'
    + '<polyline fill="none" stroke="#3D7FC1" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" points="'
      + points.map(point => point.x + ',' + point.y).join(' ') + '"/>'
    + points.map(point => '<circle cx="' + point.x + '" cy="' + point.y + '" r="3" fill="#FFFFFF" stroke="#3D7FC1" stroke-width="1.6"><title>'
      + escapeHtml(point.day) + ' · 质量指数 ' + point.value.toFixed(2) + ' · 平均 ' + point.average.toFixed(2)
      + ' · 样本区间 ' + point.low.toFixed(2) + '–' + point.high.toFixed(2) + '</title></circle>').join('')
    + labels
    + '<text x="' + right + '" y="14" text-anchor="end" fill="#B4B7BB" font-size="10">Y 轴局部刻度 ' + tickText(yMin) + '–' + tickText(yMax) + '</text>';
}
function renderEvaluationTrendDetails(items, meta) {
  const target = $('evaluationTrendDetails');
  if(!items.length) {
    target.innerHTML = '<div class="ev-empty">暂无按日明细</div>';
    return;
  }
  const rows = [...items].reverse().map(item => {
    const lowRate = item.low_score_rate == null ? '—' : (Number(item.low_score_rate) * 100).toFixed(0) + '%';
    const delta = item.delta == null ? '—' : (Number(item.delta) >= 0 ? '+' : '') + Number(item.delta).toFixed(2);
    const num = value => value == null ? '—' : Number(value).toFixed(2);
    return '<tr><td>' + escapeHtml(item.day || '') + '</td><td class="num">' + Number(item.samples || 0) + '</td><td class="num">'
      + num(item.quality_index) + '</td><td class="num">' + num(item.average) + ' / ' + num(item.median) + '</td><td class="num">'
      + num(item.p25) + '–' + num(item.p75) + '</td><td class="num">' + lowRate + '</td><td class="num">' + num(item.volatility)
      + '</td><td class="num">' + delta + '</td></tr>';
  }).join('');
  const windowText = meta && meta.average != null
    ? '窗口平均 ' + Number(meta.average).toFixed(2) + ' · 中位数 ' + Number(meta.median || 0).toFixed(2) + ' · 波动 ' + Number(meta.volatility || 0).toFixed(2)
    : '';
  target.innerHTML = (windowText ? '<div class="ev-block-sub" style="margin:10px 0 0">' + windowText + '</div>' : '')
    + '<table class="ev-table" style="margin-top:10px"><colgroup><col style="width:96px"><col><col><col><col><col><col><col></colgroup>'
    + '<thead><tr><th>日期</th><th class="num">样本</th><th class="num">质量指数</th><th class="num">平均 / 中位</th>'
    + '<th class="num">P25–P75</th><th class="num">低分率</th><th class="num">波动</th><th class="num">较前日</th></tr></thead>'
    + '<tbody>' + rows + '</tbody></table>';
}
async function loadEvaluationRecords() {
  const params = new URLSearchParams();
  const status = $('evaluationStatus')?.value || '';
  const dimension = $('evaluationDimension')?.value || '';
  const modelType = $('evaluationModelType')?.value || '';
  const maxScore = $('evaluationMaxScore')?.value || '';
  const query = $('evaluationQuery')?.value.trim() || '';
  if(status) params.set('status',status);
  if(dimension) params.set('dimension',dimension);
  if(modelType) params.set('model_type',modelType);
  if(maxScore) params.set('max_score',maxScore);
  if(query) params.set('q',query);
  params.set('limit','120');
  try {
    const data = await api('/api/evaluations?' + params.toString());
    const rows = data.items || [];
    const countLabel = $('evaluationRecordCount');
    if(countLabel) countLabel.textContent = '共 ' + evInt(data.total || rows.length) + ' 条，当前显示 ' + rows.length + ' 条';
    $('evaluationRows').innerHTML = rows.length ? rows.map(item => {
      const scores = Object.entries(item.scores || {}).map(([key,value]) => {
        const label = escapeHtml(evaluationLabels[key] || key);
        if(value == null) return '<span>' + label + ' —</span>';
        const low = Number(value) < 3 ? ' class="is-low"' : '';
        return '<span' + low + '>' + label + ' <b>' + Number(value).toFixed(1) + '</b></span>';
      }).join('');
      const state = '<span class="ev-state ' + escapeHtml(item.status) + '">' + escapeHtml(evaluationStatusLabels[item.status] || item.status) + '</span>';
      const model = '<span class="ev-time">' + escapeHtml(evaluationModelLabels[item.model_type] || '聊天模型') + '</span>';
      const actions = '<button class="ev-link" onclick="openEvaluation(' + JSON.stringify(item.id).replace(/"/g,'&quot;') + ')">详情</button>'
        + (item.status === 'failed' ? '<button class="ev-link danger" onclick="retryEvaluation(' + JSON.stringify(item.id).replace(/"/g,'&quot;') + ')">重试</button>' : '');
      const note = item.status === 'reply_failed' && item.failure_reason
        ? '<div class="ev-a">' + escapeHtml(failureReasonLabels[item.failure_reason] || item.failure_reason) + ' · ' + escapeHtml(item.error || '') + '</div>' : '';
      const overall = item.overall_score == null ? '' : ' ' + (Number(item.overall_score) < 3 ? 'is-low' : (Number(item.overall_score) < 4 ? 'is-mid' : ''));
      return '<tr><td><div class="ev-time">' + escapeHtml(String(item.created_at || '').replace('T',' ')) + '</div>' + model + state + '</td>'
        + '<td><div class="ev-q">' + escapeHtml(item.question) + '</div><div class="ev-a">' + escapeHtml(item.answer) + '</div>' + note + '</td>'
        + '<td><div class="ev-dims">' + (scores || '<span>—</span>') + '</div></td>'
        + '<td class="num"><span class="ev-total' + overall + '">' + (item.overall_score == null ? '—' : Number(item.overall_score).toFixed(2)) + '</span></td>'
        + '<td><div class="ev-row-actions">' + actions + '</div></td></tr>';
    }).join('') : '<tr><td colspan="5" class="ev-empty">没有符合条件的评测记录</td></tr>';
  } catch(error) {
    $('evaluationRows').innerHTML = '<tr><td colspan="5" class="ev-empty">' + escapeHtml(error.message) + '</td></tr>';
  }
}
async function openEvaluation(id) {
  try {
    const data = await api('/api/evaluations/detail?id=' + encodeURIComponent(id));
    const item = data.evaluation;
    const target = $('evaluationDetail');
    let history = [];
    try { history = JSON.parse(item.history_json || '[]'); } catch(error) { history = []; }
    const historyHtml = Array.isArray(history) && history.length
      ? '<div><span class="ev-detail-label">上文</span><div class="ev-detail-text muted">'
        + history.map(entry => (entry.role === 'atri' || entry.role === 'assistant' ? '亚托莉：' : '用户：') + escapeHtml(entry.content || '')).join('\n')
        + '</div></div>' : '';
    const scoreRows = Object.entries(item.scores || {}).map(([key,value]) => {
      const meta = evMeta(key);
      const score = value.score == null ? '—' : Number(value.score).toFixed(1);
      const color = value.score == null ? '#B4B7BB' : evColor(value.score);
      return '<tr><td>' + escapeHtml(meta.label) + (meta.gate ? ' <span class="ev-time">护栏</span>' : '') + '</td>'
        + '<td class="num" style="color:' + color + '">' + score + '</td>'
        + '<td>' + escapeHtml(value.reason || '') + '</td></tr>';
    }).join('');
    const statusColor = item.status === 'completed' ? '#2E8B6F' : (item.status === 'failed' || item.status === 'reply_failed' ? '#A8412F' : '#A8762B');
    const head = '<div class="ev-detail-head"><b style="color:' + statusColor + '">' + escapeHtml(evaluationStatusLabels[item.status] || item.status) + '</b>'
      + '<span>' + escapeHtml(String(item.created_at || '').replace('T',' ')) + '</span>'
      + '<span>' + escapeHtml(evaluationModelLabels[item.model_type] || '聊天模型') + '</span>'
      + '<span>场景 ' + escapeHtml(evaluationScenarioLabels[item.scenario] || item.scenario || '未标注') + '</span>'
      + '<span>口径 ' + escapeHtml(item.rubric_version || '—') + '</span>'
      + '<span>总分 <b style="color:' + (item.overall_score == null ? '#B4B7BB' : evColor(item.overall_score)) + '">'
      + (item.overall_score == null ? '—' : Number(item.overall_score).toFixed(2)) + '</b></span></div>';
    const failed = item.status === 'reply_failed'
      ? '<div><span class="ev-detail-label">失败原因</span><div class="ev-detail-text">'
        + escapeHtml(failureReasonLabels[item.failure_reason] || item.failure_reason || '未分类') + '</div></div>' : '';
    const issues = (item.issues || []).length
      ? '<div><span class="ev-detail-label">判官指出的问题</span><ul class="ev-detail-issues">'
        + item.issues.map(issue => '<li>' + escapeHtml(issue) + '</li>').join('') + '</ul></div>' : '';
    const errorHtml = item.error ? '<div><span class="ev-detail-label">错误</span><div class="ev-detail-text muted">' + escapeHtml(item.error) + '</div></div>' : '';
    const scoresHtml = scoreRows
      ? '<div><span class="ev-detail-label">逐维度</span><table class="ev-dim-table"><colgroup><col style="width:150px"><col style="width:64px"><col></colgroup>'
        + '<thead><tr><th>维度</th><th class="num">分数</th><th>理由</th></tr></thead><tbody>' + scoreRows + '</tbody></table></div>' : '';
    target.className = 'ev-detail';
    target.innerHTML = head + '<div class="ev-detail-body">'
      + '<div><span class="ev-detail-label">问题</span><div class="ev-detail-text">' + escapeHtml(item.question) + '</div></div>'
      + '<div><span class="ev-detail-label">回答</span><div class="ev-detail-text">' + (escapeHtml(item.answer) || '—') + '</div></div>'
      + historyHtml + failed + scoresHtml + issues + errorHtml + '</div>';
    target.scrollIntoView({behavior:'smooth',block:'nearest'});
  } catch(error) { toast('详情读取失败：' + error.message); }
}
async function retryEvaluation(id) {
  try {
    await api('/api/evaluations/retry',{method:'POST',body:JSON.stringify({id})});
    toast('已重新加入评测队列');
    await loadEvaluationRecords();
  } catch(error) { toast('重试失败：' + error.message); }
}
async function retryFailedEvaluations() {
  const source = $('evaluationSource')?.value || '';
  try {
    const result = await api('/api/evaluations/retry-failed',{method:'POST',body:JSON.stringify({source})});
    toast('已重新排队 ' + Number(result.count || 0) + ' 条评测失败记录');
    await loadEvaluation(true);
  } catch(error) { toast('批量重试失败：' + error.message); }
}
// 群聊总结计划面板：每个群聊独立设置日报、周报、月报和自动发送时间。
"""
