"""评测页专用样式。

整站是柔光糖果色玻璃卡；评测页要的是另一种语言——白底报告纸、细网格、
低饱和数据系列色、数字等宽。所有规则都锁在 ``#evaluationDashboardPanel``
里，不改变其它页面的观感。

配色取自参考图：砖红 #A8412F、赭黄 #A8762B、松绿 #2E8B6F、钢蓝 #3D7FC1。
"""

from __future__ import annotations

CSS = r"""
    /* ===== 评测页：报告纸式数据面板（作用域仅限本页） ===== */
    #evaluationDashboardPanel {
      --ev-ink:#202124; --ev-ink2:#5F6368; --ev-ink3:#8E9196; --ev-ink4:#B4B7BB;
      --ev-line:#E6E6E6; --ev-hair:#F2F2F2; --ev-fill:#F6F6F6;
      --ev-red:#A8412F; --ev-ochre:#A8762B; --ev-green:#2E8B6F; --ev-blue:#3D7FC1;
      font-family:"Inter","Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
      color:var(--ev-ink); font-size:13px; line-height:1.6;
      -webkit-font-smoothing:antialiased;
    }
    #evaluationDashboardPanel.active { display:block; }
    #evaluationDashboardPanel * { letter-spacing:0; }
    .ev-sheet { background:#FFFFFF; border:1px solid var(--ev-line); border-radius:12px;
      padding:24px 28px 26px; box-shadow:0 1px 2px rgba(32,33,36,.04); }
    .ev-section { padding:26px 0; border-top:1px solid var(--ev-hair); }
    .ev-section:first-child { padding-top:0; border-top:0; }
    .ev-section:last-child { padding-bottom:0; }

    /* ---- 顶部 ---- */
    .ev-head { display:flex; justify-content:space-between; gap:24px; align-items:flex-start; flex-wrap:wrap; }
    .ev-title { font-size:17px; font-weight:600; color:var(--ev-ink); }
    .ev-sub { margin:6px 0 0; max-width:660px; font-size:12px; color:var(--ev-ink3); line-height:1.65; }
    .ev-tools { display:flex; gap:10px; align-items:flex-end; flex-wrap:wrap; }
    .ev-tools label { display:grid; gap:5px; font-size:11px; color:var(--ev-ink3); font-weight:500; }
    .ev-tools select { height:34px; min-width:158px; padding:0 10px; font-size:12px;
      border:1px solid var(--ev-line); border-radius:8px; background:#FFFFFF; color:var(--ev-ink); }
    #evaluationDashboardPanel button { min-height:34px; padding:0 14px; border-radius:8px;
      border:1px solid var(--ev-line); background:#FFFFFF; color:var(--ev-ink2);
      font-size:12px; font-weight:500; box-shadow:none; transform:none; }
    #evaluationDashboardPanel button:hover { border-color:#CFCFCF; background:#FAFAFA;
      transform:none; box-shadow:none; filter:none; }
    #evaluationDashboardPanel button:active { transform:none; }
    #evaluationDashboardPanel button.ev-btn-primary { background:#202124; border-color:#202124; color:#FFFFFF; }
    #evaluationDashboardPanel button.ev-btn-primary:hover { background:#33363A; border-color:#33363A; }

    /* 状态条：一行说完运行态，不再是一块深色文本框。 */
    .ev-status { display:flex; flex-wrap:wrap; align-items:center; gap:6px 14px;
      margin-top:18px; padding:9px 14px; border:1px solid var(--ev-hair); border-radius:8px;
      background:#FAFAFA; font-size:12px; color:var(--ev-ink2); }
    .ev-status.paused { background:#FDF8EF; border-color:#F0E3C8; }
    .ev-status .ev-dot { width:6px; height:6px; border-radius:50%; background:var(--ev-green); flex:0 0 auto; }
    .ev-status.paused .ev-dot { background:var(--ev-ochre); }
    .ev-status b { color:var(--ev-ink); font-weight:600; }
    .ev-status .ev-sep { color:#DCDCDC; }

    /* ---- 指标卡 ---- */
    .ev-kpi { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:12px; margin-top:18px; }
    .ev-kpi-card { padding:15px 16px 14px; border-radius:10px; background:var(--ev-fill); }
    .ev-kpi-card span { display:block; font-size:12px; color:#6B6E73; }
    .ev-kpi-card strong { display:block; margin-top:7px; font-size:28px; line-height:1.15;
      font-weight:600; color:var(--ev-ink); font-variant-numeric:tabular-nums; }
    .ev-kpi-card strong .unit { display:inline; margin-left:2px; font-size:13px; font-weight:500; color:var(--ev-ink3); }
    .ev-kpi-card strong.is-bad { color:var(--ev-red); }
    .ev-kpi-card small { display:block; margin-top:7px; font-size:11px; color:#9A9DA2; line-height:1.45; }

    /* ---- 图表区 ---- */
    .ev-cols { display:grid; grid-template-columns:minmax(0,1.55fr) minmax(330px,1fr); gap:40px; align-items:start; }
    .ev-block-head { display:flex; justify-content:space-between; gap:16px; align-items:baseline; margin-bottom:10px; }
    .ev-block-title { margin:0; font-size:13px; font-weight:600; color:var(--ev-ink); }
    .ev-block-sub { margin:4px 0 0; font-size:11px; color:var(--ev-ink3); line-height:1.55; }
    .ev-legend { display:flex; flex-wrap:wrap; gap:16px; margin:8px 0 2px; font-size:11px; color:#3C4043; }
    .ev-legend span { display:inline-flex; align-items:center; }
    .ev-legend i { display:inline-block; width:16px; height:2px; margin-right:7px; background:currentColor; }
    .ev-legend span.line-quality { color:#3D7FC1; }
    .ev-legend span.line-band { color:#7C93AC; }
    .ev-legend span.line-base { color:#A8762B; }
    .ev-legend i.band { height:8px; border-radius:2px; background:rgba(61,127,193,.14); }
    .ev-legend i.dashed { background:repeating-linear-gradient(to right,#A8762B 0 4px,transparent 4px 7px); }
    .ev-chart-wrap { position:relative; padding-left:30px; }
    /* 轴标题按 matplotlib 的做法整串旋转 -90°，不是竖排字符；放在独立的窄列里居中，
       旋转后仍然只占这条 18px 的通道，不会压到刻度数字。 */
    .ev-axis-title { position:absolute; left:0; top:0; bottom:0; width:18px;
      display:grid; place-items:center; font-size:11px; color:var(--ev-ink3); }
    .ev-axis-title i { font-style:normal; white-space:nowrap; transform:rotate(-90deg); }
    .ev-legend em { font-style:normal; color:#5F6368; }
    #evaluationDashboardPanel .trend-chart { width:100%; height:auto; min-height:0;
      border:0; border-radius:0; background:transparent; overflow:visible; }
    .ev-chart text { font-family:inherit; }

    /* ---- 维度条形图：细网格 + 扁条 ---- */
    .ev-bars { position:relative; margin-top:4px; }
    .ev-bars::before { content:""; position:absolute; top:0; bottom:20px; left:114px; right:54px;
      background:repeating-linear-gradient(to right, var(--ev-hair) 0 1px, transparent 1px 20%);
      pointer-events:none; }
    .ev-bar { position:relative; display:grid; grid-template-columns:104px minmax(0,1fr) 44px;
      align-items:center; gap:10px; height:28px; }
    .ev-bar-name { font-size:12px; color:#3C4043; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .ev-bar-track { height:10px; background:rgba(0,0,0,.035); border-radius:2px; overflow:hidden; }
    .ev-bar-track i { display:block; height:100%; border-radius:2px; }
    .ev-bar-value { font-size:12px; color:#3C4043; text-align:right; font-variant-numeric:tabular-nums; }
    .ev-bar.is-missing .ev-bar-value { color:var(--ev-ink4); }
    .ev-bar-group { display:flex; align-items:center; gap:8px; margin:12px 0 4px;
      background:#FFFFFF; font-size:11px; color:var(--ev-ink3); }
    .ev-bar-group::after { content:""; flex:1; height:1px; background:var(--ev-hair); }
    .ev-bar-group:first-child { margin-top:0; }
    .ev-bar-group em { margin-left:6px; font-style:normal; color:#A2A5AA; font-variant-numeric:tabular-nums; }
    .ev-scale { display:grid; grid-template-columns:104px minmax(0,1fr) 44px; gap:10px; margin-top:6px;
      font-size:10px; color:var(--ev-ink4); font-variant-numeric:tabular-nums; }
    .ev-scale div { display:flex; justify-content:space-between; }
    #evaluationDashboardPanel .ev-details { margin-top:12px; padding:0; border:0; border-radius:0; background:transparent; }
    #evaluationDashboardPanel .ev-details > summary { padding:4px 0; font-size:11px; color:var(--ev-ink3); }
    #evaluationDashboardPanel .ev-details .ev-scroll { max-height:280px; margin-top:8px; }

    /* ---- 问题分布 ---- */
    .ev-issue-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px 36px; }
    .ev-issue-block h4 { display:flex; justify-content:space-between; gap:8px; margin:0 0 8px;
      font-size:11px; font-weight:600; color:var(--ev-ink3); }
    .ev-issue-block h4 b { font-weight:600; color:var(--ev-ink4); font-variant-numeric:tabular-nums; }
    .ev-issue-row { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:10px; align-items:baseline;
      padding:7px 0 6px; border-bottom:1px solid #F7F7F7; font-size:12px; color:#3C4043; }
    .ev-issue-row:last-child { border-bottom:0; }
    .ev-issue-row > span { color:#8E9196; font-variant-numeric:tabular-nums; }
    .ev-issue-row em { display:block; font-style:normal; margin-top:4px; font-size:11px; color:#A2A5AA; }
    .ev-issue-bar { display:block; height:2px; margin-top:6px; background:#EFEFEF; }
    .ev-issue-bar i { display:block; height:100%; }
    .ev-issue-empty { padding:10px 0; font-size:12px; color:var(--ev-ink4); }

    /* ---- 模型表 ---- */
    .ev-table { width:100%; border-collapse:collapse; font-size:13px; table-layout:fixed; }
    .ev-table thead { background:transparent; }
    .ev-table th { padding:0 12px 9px; border:0; border-bottom:1px solid var(--ev-line);
      font-size:11px; font-weight:500; color:var(--ev-ink3); text-align:left; white-space:nowrap; }
    .ev-table td { padding:13px 12px; border:0; border-bottom:1px solid var(--ev-hair); vertical-align:top; }
    .ev-table tbody tr:nth-child(even) { background:transparent; }
    #evaluationDashboardPanel .ev-table tbody tr:hover { background:#FBFBFB !important; }
    .ev-table th.num, .ev-table td.num { text-align:right; font-variant-numeric:tabular-nums; }
    .ev-table tbody tr:last-child td { border-bottom:0; }
    .ev-num-bad { color:var(--ev-red); }
    .ev-num-warn { color:var(--ev-ochre); }

    /* ---- 记录 ---- */
    .ev-filter { display:flex; flex-wrap:wrap; gap:10px 12px; align-items:flex-end; }
    .ev-filter label { display:grid; gap:5px; font-size:11px; color:var(--ev-ink3); font-weight:500; }
    .ev-filter select, .ev-filter input { height:34px; min-width:128px; padding:0 10px; font-size:12px;
      border:1px solid var(--ev-line); border-radius:8px; background:#FFFFFF; color:var(--ev-ink); }
    .ev-filter input[type="number"] { min-width:96px; width:96px; }
    .ev-filter input[type="search"] { min-width:240px; flex:1 1 240px; }
    .ev-filter .ev-filter-grow { flex:1 1 240px; display:grid; gap:5px; }
    #evaluationDashboardPanel .ev-scroll { max-height:620px; overflow:auto; border:0; border-radius:0;
      background:transparent; margin-top:14px; }
    #evaluationDashboardPanel .ev-scroll::-webkit-scrollbar { width:4px; height:4px; }
    #evaluationDashboardPanel .ev-scroll::-webkit-scrollbar-thumb { background:#DCDCDC; border-radius:2px; }
    #evaluationDashboardPanel .ev-scroll::-webkit-scrollbar-track { background:transparent; }
    .ev-table-record { table-layout:fixed; }
    .ev-time { font-size:11px; color:var(--ev-ink3); font-variant-numeric:tabular-nums; }
    .ev-state { display:flex; align-items:center; gap:6px; margin-top:6px; font-size:11px; color:var(--ev-ink2); }
    .ev-state::before { content:""; width:6px; height:6px; border-radius:50%; background:#C9CBCE; flex:0 0 auto; }
    .ev-state.completed::before { background:var(--ev-green); }
    .ev-state.failed::before, .ev-state.reply_failed::before { background:var(--ev-red); }
    .ev-state.queued::before, .ev-state.running::before { background:var(--ev-ochre); }
    .ev-q { font-size:13px; color:var(--ev-ink); overflow-wrap:anywhere; }
    .ev-a { margin-top:3px; font-size:12px; color:var(--ev-ink3); overflow-wrap:anywhere; }
    .ev-dims { display:flex; flex-wrap:wrap; gap:3px 10px; font-size:11px; color:#9A9DA2; }
    .ev-dims b { font-weight:600; color:#4A4D52; font-variant-numeric:tabular-nums; }
    .ev-dims .is-low b { color:var(--ev-red); }
    .ev-total { font-size:15px; font-weight:600; font-variant-numeric:tabular-nums; color:var(--ev-ink); }
    .ev-total.is-low { color:var(--ev-red); }
    .ev-total.is-mid { color:var(--ev-ochre); }
    .ev-row-actions { display:flex; gap:12px; }
    .ev-link { min-height:0 !important; padding:0 !important; border:0 !important; background:transparent !important; white-space:nowrap;
      border-radius:0 !important; font-size:12px !important; color:#3D7FC1 !important; }
    .ev-link:hover { text-decoration:underline; background:transparent !important; }
    .ev-link.danger { color:var(--ev-red) !important; }

    /* ---- 详情 ---- */
    .ev-detail { margin-top:20px; border:1px solid var(--ev-line); border-radius:10px; overflow:hidden; }
    .ev-detail.is-empty { border-style:dashed; padding:22px; font-size:12px; color:var(--ev-ink4); text-align:center; }
    .ev-detail-head { display:flex; flex-wrap:wrap; gap:6px 18px; align-items:center; padding:11px 16px;
      background:#F8F8F8; font-size:11px; color:var(--ev-ink3); }
    .ev-detail-head b { color:var(--ev-ink); font-weight:600; font-size:12px; }
    .ev-detail-body { display:grid; gap:18px; padding:16px; }
    .ev-detail-label { display:block; margin-bottom:6px; font-size:11px; color:var(--ev-ink3); }
    .ev-detail-text { font-size:13px; color:var(--ev-ink); line-height:1.75; white-space:pre-wrap; overflow-wrap:anywhere; }
    .ev-detail-text.muted { color:var(--ev-ink2); }
    .ev-dim-table { width:100%; border-collapse:collapse; font-size:12px; }
    .ev-dim-table th { padding:0 10px 7px; border-bottom:1px solid var(--ev-line); font-size:11px;
      font-weight:500; color:var(--ev-ink3); text-align:left; }
    .ev-dim-table th.num, .ev-dim-table td.num { text-align:right; font-variant-numeric:tabular-nums; }
    .ev-dim-table td { padding:8px 10px; border-bottom:1px solid #F6F6F6; vertical-align:top; color:#4A4D52; }
    .ev-dim-table tbody tr:nth-child(even), #evaluationDashboardPanel .ev-dim-table tbody tr:hover { background:transparent !important; }
    .ev-dim-table tr:last-child td { border-bottom:0; }
    .ev-detail-issues { margin:0; padding-left:16px; font-size:12px; color:#4A4D52; }
    .ev-detail-issues li { margin:2px 0; }
    .ev-empty { padding:30px; text-align:center; font-size:12px; color:var(--ev-ink4); }

    @media (max-width:1240px) {
      .ev-kpi { grid-template-columns:repeat(3,minmax(0,1fr)); }
      .ev-issue-grid { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 28px; }
    }
    @media (max-width:1080px) {
      .ev-cols { grid-template-columns:1fr; gap:28px; }
    }
    @media (max-width:980px) {
      .ev-sheet { padding:18px 16px 20px; }
      .ev-kpi { grid-template-columns:repeat(2,minmax(0,1fr)); }
      .ev-issue-grid { grid-template-columns:1fr; }
      .ev-head { flex-direction:column; }
      .ev-tools { width:100%; }
      .ev-tools label { flex:1 1 180px; }
      .ev-tools select { width:100%; }
      .ev-bars::before { left:96px; right:44px; }
      .ev-bar { grid-template-columns:88px minmax(0,1fr) 40px; }
      .ev-scale { grid-template-columns:88px minmax(0,1fr) 40px; }
    }
"""
