from __future__ import annotations

PART = r"""        <div id="evaluationDashboardPanel" class="insight-subpanel active">
          <div class="ev-sheet">
            <div class="ev-section">
              <div class="ev-head">
                <div>
                  <div class="ev-title">回复质量评测</div>
                  <p class="ev-sub">系统回复完成后进入异步队列，由独立判官按人设口径打分。护栏维度只告警、不计入总分；回复没发出去单独统计，不算质量分。</p>
                </div>
                <div class="ev-tools">
                  <label>判官模型<select id="evaluationModelProfile" onchange="saveEvaluationModelProfile()"><option value="">跟随当前聊天模型</option></select></label>
                  <label>能力分类<select id="evaluationModelType" onchange="loadEvaluation(true)"><option value="">全部能力</option><option value="chat">聊天模型</option><option value="vision">视觉模型</option><option value="voice">语音模型</option></select></label>
                  <button onclick="loadEvaluation(true)">刷新</button>
                </div>
              </div>
              <div id="evaluationState" class="ev-status">正在读取评测状态…</div>
              <div id="evaluationStats" class="ev-kpi"></div>
            </div>

            <div class="ev-section">
              <div class="ev-cols">
                <div>
                  <div class="ev-block-head">
                    <div>
                      <h3 class="ev-block-title">质量走势</h3>
                      <p class="ev-block-sub">每日质量指数；阴影为 P25–P75，虚线为窗口平均。</p>
                    </div>
                  </div>
                  <div id="evaluationTrendLegend" class="ev-legend"></div>
                  <div class="ev-chart-wrap">
                    <span class="ev-axis-title"><i>质量指数（0–5）</i></span>
                    <svg id="evaluationTrend" class="trend-chart ev-chart" viewBox="0 0 920 300" role="img" aria-label="评测趋势图"></svg>
                  </div>
                  <details class="ev-details">
                    <summary class="note">按日明细</summary>
                    <div id="evaluationTrendDetails" class="ev-scroll"></div>
                  </details>
                </div>
                <div>
                  <div class="ev-block-head">
                    <div>
                      <h3 class="ev-block-title">维度均分</h3>
                      <p class="ev-block-sub">人设核心参与总分；护栏低于 4 分记一次告警。</p>
                    </div>
                  </div>
                  <div id="evaluationDimensions" class="ev-bars"></div>
                </div>
              </div>
            </div>

            <div class="ev-section">
              <div class="ev-block-head">
                <div>
                  <h3 class="ev-block-title">问题分布</h3>
                  <p class="ev-block-sub">内容缺陷与链路失败分开统计，避免「没发出去」被读成「回复差」。</p>
                </div>
              </div>
              <div id="evaluationIssues" class="ev-issue-grid"></div>
            </div>

            <div class="ev-section">
              <div class="ev-block-head">
                <div>
                  <h3 class="ev-block-title">模型与送达</h3>
                  <p id="evaluationDeliveryStats" class="ev-block-sub">正在读取发送记录…</p>
                </div>
              </div>
              <div id="evaluationModelStats"></div>
            </div>

            <div class="ev-section">
              <div class="ev-block-head">
                <div>
                  <h3 class="ev-block-title">评测记录</h3>
                  <p id="evaluationRecordCount" class="ev-block-sub">最近 30 天</p>
                </div>
              </div>
              <div class="ev-filter">
                <label>状态<select id="evaluationStatus" onchange="loadEvaluationRecords()"><option value="">全部</option><option value="completed">已完成</option><option value="queued">排队中</option><option value="running">评测中</option><option value="failed">评测失败</option><option value="reply_failed">回复失败</option></select></label>
                <label>维度<select id="evaluationDimension" onchange="loadEvaluationRecords()"><option value="">全部维度</option></select></label>
                <label>总分不高于<input id="evaluationMaxScore" type="number" min="0" max="5" step="0.5" onchange="loadEvaluationRecords()"></label>
                <label class="ev-filter-grow">搜索<input id="evaluationQuery" type="search" placeholder="问题 / 回答 / 会话" onkeydown="if(event.key==='Enter')loadEvaluationRecords()"></label>
                <button onclick="loadEvaluationRecords()">查询</button>
                <button onclick="retryFailedEvaluations()">批量重试失败</button>
              </div>
              <div class="ev-scroll">
                <table class="ev-table ev-table-record">
                  <colgroup><col style="width:150px"><col><col style="width:250px"><col style="width:64px"><col style="width:96px"></colgroup>
                  <thead><tr><th>时间 / 状态</th><th>问题与回答</th><th>各维度</th><th class="num">总分</th><th>操作</th></tr></thead>
                  <tbody id="evaluationRows"><tr><td colspan="5" class="ev-empty">读取中…</td></tr></tbody>
                </table>
              </div>
              <div id="evaluationDetail" class="ev-detail is-empty">点击记录里的「详情」查看评分理由。</div>
            </div>
          </div>
        </div>

      </div>

      <div id="advanced" class="panel">
"""
