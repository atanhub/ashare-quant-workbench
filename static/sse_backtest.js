/* 上证指数多周期技术分析系统 - 第二阶段：历史回测与参数校准前端单页 */
(() => {
  const b$ = s => document.querySelector(s);
  const bEsc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";

  let btInited = false;
  let btResult = null;
  let heatMetric = "oos_sharpe"; // "oos_sharpe" | "is_sharpe" | "plateau_score"
  let chFactor = null;
  let chHeat = null;
  let chEquity = null;

  function renderScaffold() {
    const root = b$("#viewSseBt");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    root.innerHTML = `
      <div class="bt-card bt-ctrl">
        <div class="bt-row" style="justify-content:space-between">
          <div class="bt-row">
            <span style="font-size:15px;font-weight:700">🔬 历史量化回测与参数校准</span>
            <select id="btSourceSel">
              <option value="sym:000001.SH">上证指数 (000001.SH · 最长10年)</option>
            </select>
            <select id="btTfSel">
              <option value="1D" selected>日线 (1D)</option>
              <option value="1W">周线 (1W)</option>
              <option value="120m">120分钟 (120m)</option>
              <option value="60m">60分钟 (60m)</option>
              <option value="30m">30分钟 (30m)</option>
              <option value="15m">15分钟 (15m)</option>
            </select>
            <input id="btStart" placeholder="起始 YYYY-MM-DD(留空全量)" style="width:165px">
            <input id="btEnd" placeholder="截至 YYYY-MM-DD" style="width:135px">
            <span class="muted">单边成本(bps)</span>
            <input id="btCost" type="number" step="0.5" value="2.0" style="width:65px">
          </div>
          <div class="bt-row">
            <input id="btFileInput" type="file" accept=".csv,.txt,.tsv" style="display:none">
            <button class="ghost" id="btBtnUpload">📂 导入CSV/通达信</button>
            <button class="ghost" id="btBtnExportMd" disabled>📄 导出 Markdown 报告</button>
            <button id="btBtnRun">🚀 运行回测与校准</button>
          </div>
        </div>
        <div class="bt-preset-bar">
          <span class="muted" style="font-size:12px"><b>策略模式：</b></span>
          <button type="button" class="bt-preset-btn active" id="btPresetDef" data-preset="defensive">🛡 稳健避险低吸模式（推荐：仅安全垫/背离区做，破位与超涨空仓）</button>
          <button type="button" class="bt-preset-btn" id="btPresetFull" data-preset="full_trend">⚔ 全规则对比模式（开启中轨趋势追涨）</button>
          <span id="btMetaHint" class="muted" style="margin-left:auto;font-size:12px">点击「运行回测与校准」启动统计检验</span>
        </div>
        <div class="bt-toggles">
          <span><b>因子细项：</b></span>
          <label><input type="checkbox" id="btUseA" checked>因子A(水上回踩)</label>
          <label><input type="checkbox" id="btUseC" checked>因子C(底背离)</label>
          <label><input type="checkbox" id="btUseTrend">趋势跟随(站稳中轨·震荡易磨损)</label>
          <label><input type="checkbox" id="btUseDecay" checked>因子E(过滤二次衰减)</label>
          <label><input type="checkbox" id="btUseF" checked>因子F(水下超涨离场)</label>
          <label><input type="checkbox" id="btUseMidT" checked>背离摸中轨兑现</label>
          <label><input type="checkbox" id="btRunGrid" checked>同步3×4参数高原网格</label>
        </div>
      </div>

      <div id="btPlainVerdict" class="bt-verdict">
        <div class="bt-verdict-head">白话体检结论：加载历史数据检验中…（默认已关闭易亏损的「震荡市追涨中轨」开关）</div>
      </div>

      <!-- 1. 6 个独立子假设统计检验 -->
      <div class="bt-card">
        <div class="bt-row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="font-size:14px;margin:0">📊 一、6 项核心技术因子的历史独立统计检验</h2>
          <span class="muted" style="font-size:12px">胜率 / 平均收益 / 盈亏比 / 触发次数 / 最大不利偏移(MAE)</span>
        </div>
        <div class="bt-grid2">
          <div><div id="btChartFactor" class="bt-chart-sm"></div></div>
          <div id="btFactorTbl" class="bt-tbl-wrap muted" style="padding:14px">等待运行回测…</div>
        </div>
      </div>

      <!-- 2. 双 MACD 参数敏感性热力图 & 样本内外高原校准 -->
      <div class="bt-card">
        <div class="bt-row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="font-size:14px;margin:0">🧭 二、双 MACD 参数稳定性网格（样本内70% vs 样本外30% · 高原防过拟合）</h2>
          <div class="r-pills">
            <button class="r-pill active" data-hm="oos_sharpe">样本外夏普</button>
            <button class="r-pill" data-hm="is_sharpe">样本内夏普</button>
            <button class="r-pill" data-hm="plateau_score">高原稳健分</button>
          </div>
        </div>
        <div id="btPlateauBanner" class="bt-banner" style="display:none"></div>
        <div class="bt-grid2">
          <div><div id="btChartHeat" class="bt-chart-sm"></div></div>
          <div id="btGridTbl" class="bt-tbl-wrap muted" style="padding:14px">等待运行参数网格…</div>
        </div>
      </div>

      <!-- 3. 策略净值 vs 上证基准 + 回撤曲线 + 分工况绩效 -->
      <div class="bt-card">
        <div class="bt-row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="font-size:14px;margin:0">📈 三、波段策略 vs 上证指数基准 & 分行情工况绩效拆解</h2>
          <span id="btEvalWindow" class="muted" style="font-size:12px"></span>
        </div>
        <div id="btPerfKpis" class="bt-kpis"></div>
        <div id="btChartEquity" class="bt-chart-lg"></div>
        <div class="bt-grid2" style="margin-top:12px">
          <div>
            <div class="muted" style="margin-bottom:5px">🌓 分行情工况绩效拆解（单边牛市 / 单边熊市 / 宽幅震荡市）</div>
            <div id="btRegimeTbl" class="bt-tbl-wrap"></div>
          </div>
          <div>
            <div class="muted" style="margin-bottom:5px">🧾 最近平仓交易样本（含买卖理由与净收益）</div>
            <div id="btTradesTbl" class="bt-tbl-wrap"></div>
          </div>
        </div>
      </div>
    `;

    b$("#btBtnRun").onclick = () => runBacktest(false);
    b$("#btBtnExportMd").onclick = exportMarkdownReport;
    b$("#btBtnUpload").onclick = () => b$("#btFileInput").click();
    b$("#btFileInput").onchange = handleCsvUpload;
    b$("#btPresetDef").onclick = () => applyPreset("defensive");
    b$("#btPresetFull").onclick = () => applyPreset("full_trend");
    ["#btUseA", "#btUseC", "#btUseTrend", "#btUseDecay", "#btUseF", "#btUseMidT"].forEach(sel => {
      const el = b$(sel);
      if (el) el.onchange = syncPresetHighlight;
    });
    document.querySelectorAll("#viewSseBt [data-hm]").forEach(btn => {
      btn.onclick = () => {
        heatMetric = btn.dataset.hm;
        document.querySelectorAll("#viewSseBt [data-hm]").forEach(x => x.classList.toggle("active", x === btn));
        if (btResult && btResult.grid_result) drawHeatChart(btResult.grid_result);
      };
    });
  }

  function syncPresetHighlight() {
    const isTrend = !!b$("#btUseTrend")?.checked;
    b$("#btPresetDef")?.classList.toggle("active", !isTrend);
    b$("#btPresetFull")?.classList.toggle("active", isTrend);
  }

  function applyPreset(mode) {
    const isFull = mode === "full_trend";
    if (b$("#btUseA")) b$("#btUseA").checked = true;
    if (b$("#btUseC")) b$("#btUseC").checked = true;
    if (b$("#btUseDecay")) b$("#btUseDecay").checked = true;
    if (b$("#btUseF")) b$("#btUseF").checked = true;
    if (b$("#btUseMidT")) b$("#btUseMidT").checked = true;
    if (b$("#btUseTrend")) b$("#btUseTrend").checked = isFull;
    syncPresetHighlight();
    runBacktest(false);
  }

  function renderPlainVerdict(diag) {
    const box = b$("#btPlainVerdict");
    if (!box || !diag) return;
    const bullets = (diag.bullets || []).map(x => `<span>${bEsc(x)}</span>`).join("");
    box.innerHTML = `
      <div class="bt-verdict-head">${bEsc(diag.headline || "")}</div>
      <div class="bt-verdict-list">${bullets}</div>
    `;
  }

  async function loadDatasets() {
    try {
      const d = await fetch("/api/sse/backtest/datasets").then(r => r.json());
      const sel = b$("#btSourceSel");
      if (!sel) return;
      const syms = (d.symbols || []).map(x => `<option value="sym:${bEsc(x.symbol)}">${bEsc(x.name)} (${bEsc(x.symbol)} · 系统历史)</option>`);
      const ups = (d.uploaded || []).map(u => `<option value="csv:${bEsc(u.dataset_id)}">📁 ${bEsc(u.name)} (${bEsc(u.tf)} · ${u.bar_count}根)</option>`);
      sel.innerHTML = syms.concat(ups).join("");
    } catch (e) {}
  }

  async function handleCsvUpload() {
    const inp = b$("#btFileInput");
    if (!inp || !inp.files || !inp.files.length) return;
    const fd = new FormData();
    fd.append("file", inp.files[0]);
    fd.append("target_tf", b$("#btTfSel").value || "auto");
    b$("#btBtnUpload").disabled = true;
    b$("#btBtnUpload").textContent = "导入中…";
    try {
      const res = await fetch("/api/sse/backtest/upload-csv", {method: "POST", body: fd}).then(r => r.json());
      if (res.error) {
        alert("导入失败：" + res.error);
        return;
      }
      await loadDatasets();
      b$("#btSourceSel").value = `csv:${res.dataset.dataset_id}`;
      b$("#btMetaHint").textContent = `已导入 ${res.dataset.name} (${res.dataset.bar_count} 根 · ${res.dataset.start_date}~${res.dataset.end_date})`;
    } finally {
      b$("#btBtnUpload").disabled = false;
      b$("#btBtnUpload").textContent = "📂 导入CSV/通达信";
      inp.value = "";
    }
  }

  async function runBacktest(refresh = false) {
    const btn = b$("#btBtnRun");
    if (btn) { btn.disabled = true; btn.textContent = "回测计算中…"; }
    b$("#btMetaHint").textContent = "正在计算 6 项统计因子、波段策略与 3×4 样本内外网格…";
    try {
      const srcVal = b$("#btSourceSel").value || "sym:000001.SH";
      const isCsv = srcVal.startsWith("csv:");
      const body = {
        symbol: isCsv ? "000001.SH" : srcVal.slice(4),
        dataset_id: isCsv ? srcVal.slice(4) : null,
        tf: b$("#btTfSel").value || "1D",
        start_date: (b$("#btStart").value || "").trim() || null,
        end_date: (b$("#btEnd").value || "").trim() || null,
        cost_bps: parseFloat(b$("#btCost").value) || 2.0,
        run_grid: b$("#btRunGrid").checked,
        refresh,
        strategy_cfg: {
          use_factor_a: b$("#btUseA").checked,
          use_factor_c: b$("#btUseC").checked,
          use_trend_entry: b$("#btUseTrend").checked,
          use_decay_filter: b$("#btUseDecay").checked,
          use_factor_f_exit: b$("#btUseF").checked,
          use_mid_target: b$("#btUseMidT").checked,
        },
      };
      const d = await fetch("/api/sse/backtest/run", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      }).then(r => r.json());
      if (d.error) {
        alert("回测失败：" + d.error);
        b$("#btMetaHint").textContent = "失败：" + d.error;
        return;
      }
      btResult = d;
      b$("#btBtnExportMd").disabled = false;
      b$("#btMetaHint").textContent = `${d.meta.name} (${d.meta.tf}) · ${d.meta.start_date} ~ ${d.meta.end_date} · 共 ${d.meta.bar_count} 根 (${d.meta.data_source})`;
      renderPlainVerdict(d.strategy_result?.plain_diagnosis);
      renderFactorsSection(d.factors_result);
      renderGridSection(d.grid_result);
      renderStrategySection(d.strategy_result);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🚀 运行回测与校准"; }
    }
  }

  function renderFactorsSection(fr) {
    if (!fr) return;
    const rowsHtml = [];
    (fr.factors || []).forEach(f => {
      (f.rows || []).forEach((r, idx) => {
        const wr = r.touch_mid_prob ?? r.break_new_low_prob ?? r.fall_back_prob ?? r.win_rate;
        const trig = r.triggers ?? 0;
        const isSmall = r.small_sample || trig < 15;
        const smallTip = isSmall ? ` <span class="sse-tag gray">⚠小样本(&lt;15次·仅供参考)</span>` : "";
        const verdCls = f.verdict.includes("样本偏少") ? "gray" : (f.verdict.includes("✅") ? "green" : "yellow");
        rowsHtml.push(`<tr>
          <td>${idx === 0 ? `<b>${bEsc(f.name)}</b>` : '<span class="muted">↳</span>'}</td>
          <td>${bEsc(r.group)}</td>
          <td class="num">${trig}${smallTip}</td>
          <td class="num"><b>${wr != null ? wr + "%" : "-"}</b></td>
          <td class="num ${pctCls(r.avg_ret)}">${fmtPct(r.avg_ret)}</td>
          <td class="num">${r.payoff_ratio ?? "-"}</td>
          <td class="num neg">${r.avg_mae != null ? r.avg_mae + "%" : "-"}</td>
          <td>${idx === 0 ? `<span class="sse-tag ${verdCls}">${bEsc(f.verdict)}</span>` : ""}</td>
        </tr>`);
      });
    });
    b$("#btFactorTbl").innerHTML = `<table>
      <thead><tr><th>因子</th><th>检验分组</th><th class="num">触发次</th><th class="num">胜率/命中</th><th class="num">均收益</th><th class="num">盈亏比</th><th class="num">均MAE</th><th>结论</th></tr></thead>
      <tbody>${rowsHtml.join("")}</tbody>
    </table>`;

    const dom = b$("#btChartFactor");
    if (!dom || typeof echarts === "undefined") return;
    if (!chFactor) chFactor = echarts.init(dom);
    const ch = fr.chart || [];
    chFactor.setOption({
      backgroundColor: "transparent",
      tooltip: {trigger: "axis", backgroundColor: TC().tipBg, borderColor: TC().tipBd, textStyle: {color: TC().txt, fontSize: 11}},
      legend: {data: ["规则组胜率/命中率%", "对照/基准%"], textStyle: {color: TC().dim, fontSize: 11}, top: 0},
      grid: {left: 44, right: 16, top: 32, bottom: 48},
      xAxis: {type: "category", data: ch.map(x => x.label), axisLabel: {color: TC().txt, fontSize: 10, rotate: 16}},
      yAxis: {type: "value", max: 100, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, formatter: "{value}%"}},
      series: [
        {name: "规则组胜率/命中率%", type: "bar", data: ch.map(x => x.win_rate), itemStyle: {color: TC().cyan, borderRadius: [4, 4, 0, 0]}},
        {name: "对照/基准%", type: "bar", data: ch.map(x => x.baseline_rate), itemStyle: {color: TC().dim, borderRadius: [4, 4, 0, 0]}},
      ],
    }, true);
  }

  function renderGridSection(gr) {
    const banner = b$("#btPlateauBanner");
    if (!gr || !gr.cells || !gr.cells.length) {
      banner.style.display = "none";
      b$("#btGridTbl").innerHTML = `<div class="muted" style="padding:14px">未运行参数网格（需勾选同步校验且至少 120 根 K 线）</div>`;
      if (chHeat) chHeat.clear();
      return;
    }
    const rec = gr.recommended || {};
    banner.style.display = "flex";
    banner.innerHTML = `
      <div>
        <b>⭐ 推荐参数高原：</b>稳定版 <code>${bEsc(rec.stable_label)}</code> + 灵敏版 <code>${bEsc(rec.fast_label)}</code>
        <span class="muted">（样本内夏普 ${rec.is_sharpe} · 样本外夏普 ${rec.oos_sharpe} · 邻域均夏普 ${rec.neighbor_oos_sharpe} · 样本外超额 ${fmtPct(rec.oos_excess_pct)}）</span>
      </div>
      <button id="btBtnApplyParams" style="padding:4px 10px;font-size:12px">✨ 写入系统默认配置</button>
    `;
    b$("#btBtnApplyParams").onclick = async () => {
      if (!rec || !rec.params) return;
      const r = await fetch("/api/sse/backtest/apply-params", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({params: rec.params}),
      }).then(x => x.json());
      if (r.ok) {
        alert(`已将参数高原 稳定版${rec.stable_label} + 灵敏版${rec.fast_label} 写入系统默认配置！`);
      }
    };

    const sorted = [...gr.cells].sort((a, b) => b.plateau_score - a.plateau_score);
    b$("#btGridTbl").innerHTML = `<table>
      <thead><tr><th>稳定MACD</th><th>灵敏MACD</th><th class="num">IS夏普</th><th class="num">OOS夏普</th><th class="num">邻域夏普</th><th class="num">OOS收益</th><th class="num">高原分</th><th>状态</th></tr></thead>
      <tbody>${sorted.map(c => `<tr>
        <td><b>${bEsc(c.stable_label)}</b></td>
        <td>${bEsc(c.fast_label)}</td>
        <td class="num">${c.is_sharpe}</td>
        <td class="num ${pctCls(c.oos_sharpe)}"><b>${c.oos_sharpe}</b></td>
        <td class="num">${c.neighbor_oos_sharpe}</td>
        <td class="num ${pctCls(c.oos_ret_pct)}">${fmtPct(c.oos_ret_pct)}</td>
        <td class="num"><b>${c.plateau_score}</b></td>
        <td>${c.is_recommended ? '<span class="sse-tag green">⭐高原优选</span>' : (c.is_spike ? '<span class="sse-tag red">⚠尖峰</span>' : '<span class="sse-tag gray">备选</span>')}</td>
      </tr>`).join("")}</tbody>
    </table>`;
    drawHeatChart(gr);
  }

  function drawHeatChart(gr) {
    const dom = b$("#btChartHeat");
    if (!dom || typeof echarts === "undefined") return;
    if (!chHeat) chHeat = echarts.init(dom);
    const data = gr.cells.map(c => [c.fi, c.si, Number(c[heatMetric] ?? 0)]);
    const vals = data.map(x => x[2]);
    const vmin = Math.min(...vals), vmax = Math.max(...vals, vmin + 0.1);
    chHeat.setOption({
      backgroundColor: "transparent",
      tooltip: {
        backgroundColor: TC().tipBg,
        borderColor: TC().tipBd,
        textStyle: {color: TC().txt, fontSize: 11},
        position: "top",
        formatter: p => {
          const cell = gr.cells.find(x => x.fi === p.data[0] && x.si === p.data[1]);
          return cell ? `稳定${cell.stable_label} × 灵敏${cell.fast_label}<br>OOS夏普: ${cell.oos_sharpe} | IS夏普: ${cell.is_sharpe}<br>高原分: ${cell.plateau_score}` : "";
        },
      },
      grid: {left: 72, right: 20, top: 20, bottom: 52},
      xAxis: {type: "category", data: gr.fast_labels, name: "灵敏MACD", nameLocation: "middle", nameGap: 26, axisLabel: {color: TC().txt, fontSize: 11}, nameTextStyle: {color: TC().dim, fontSize: 11}},
      yAxis: {type: "category", data: gr.stable_labels, axisLabel: {color: TC().txt, fontSize: 11}},
      visualMap: {min: vmin, max: vmax, calculable: false, orient: "horizontal", left: "center", bottom: 0, itemWidth: 12, itemHeight: 110, textStyle: {color: TC().dim, fontSize: 10}, inRange: {color: [TC().hmNeg || "#7f1d1d", TC().hmMid || TC().yellow, TC().hmPos || "#16a34a"]}},
      series: [{
        type: "heatmap",
        data,
        label: {show: true, color: TC().labelInk, fontWeight: 700, fontSize: 11},
      }],
    }, true);
  }

  function renderStrategySection(sr) {
    if (!sr) return;
    const sp = sr.strategy_perf || {}, bp = sr.benchmark_perf || {};
    b$("#btEvalWindow").textContent = `波段区间 ${sr.eval_start} ~ ${sr.eval_end}`;
    b$("#btPerfKpis").innerHTML = `
      <div class="bt-kpi"><div class="k">策略年化 / 累计</div><div class="v ${pctCls(sp.ann_ret_pct)}">${fmtPct(sp.ann_ret_pct)}</div><div class="s">累计 ${fmtPct(sp.total_ret_pct)} · 基准 ${fmtPct(bp.total_ret_pct)}</div></div>
      <div class="bt-kpi"><div class="k">超额收益 (vs B&H)</div><div class="v ${pctCls(sp.excess_ret_pct)}">${fmtPct(sp.excess_ret_pct)}</div><div class="s">基准年化 ${fmtPct(bp.ann_ret_pct)}</div></div>
      <div class="bt-kpi"><div class="k">夏普比率 (Sharpe)</div><div class="v">${sp.sharpe}</div><div class="s">基准夏普 ${bp.sharpe}</div></div>
      <div class="bt-kpi"><div class="k">卡玛比率 (Calmar)</div><div class="v">${sp.calmar}</div><div class="s">基准卡玛 ${bp.calmar}</div></div>
      <div class="bt-kpi"><div class="k">最大回撤对比</div><div class="v neg">${sp.max_dd_pct}%</div><div class="s">基准回撤 ${bp.max_dd_pct}%</div></div>
      <div class="bt-kpi"><div class="k">胜率 / 盈亏比</div><div class="v">${sp.win_rate}%</div><div class="s">盈亏比 ${sp.payoff_ratio} · ${sp.trade_count} 笔</div></div>
    `;

    const dom = b$("#btChartEquity");
    if (dom && typeof echarts !== "undefined") {
      if (!chEquity) chEquity = echarts.init(dom);
      const cv = sr.curves || {};
      chEquity.setOption({
        backgroundColor: "transparent",
        tooltip: {trigger: "axis", axisPointer: {type: "cross"}, backgroundColor: TC().tipBg, borderColor: TC().tipBd, textStyle: {color: TC().txt, fontSize: 11}},
        legend: {data: ["波段策略净值", "上证基准净值", "策略回撤%", "基准回撤%"], textStyle: {color: TC().dim, fontSize: 11}, top: 0},
        axisPointer: {link: [{xAxisIndex: "all"}]},
        grid: [
          {left: 52, right: 20, top: 34, height: "50%"},
          {left: 52, right: 20, top: "65%", height: "25%"},
        ],
        xAxis: [
          {type: "category", data: cv.dates, axisLabel: {show: false}, axisLine: {lineStyle: {color: TC().axis}}},
          {type: "category", gridIndex: 1, data: cv.dates, axisLabel: {color: TC().dim, fontSize: 10}, axisLine: {lineStyle: {color: TC().axis}}},
        ],
        yAxis: [
          {scale: true, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, fontSize: 10}},
          {gridIndex: 1, splitNumber: 2, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, fontSize: 10, formatter: "{value}%"}},
        ],
        series: [
          {name: "波段策略净值", type: "line", data: cv.strategy_nav, showSymbol: false, lineStyle: {width: 2, color: TC().cyan}},
          {name: "上证基准净值", type: "line", data: cv.benchmark_nav, showSymbol: false, lineStyle: {width: 1.5, type: "dashed", color: TC().dim}},
          {name: "策略回撤%", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: cv.strategy_dd, showSymbol: false, areaStyle: {color: "rgba(239,68,68,0.18)"}, lineStyle: {width: 1.2, color: TC().up}},
          {name: "基准回撤%", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: cv.benchmark_dd, showSymbol: false, lineStyle: {width: 1, type: "dashed", color: TC().dim}},
        ],
      }, true);
    }

    b$("#btRegimeTbl").innerHTML = `<table>
      <thead><tr><th>行情工况</th><th class="num">占比</th><th class="num">策略%</th><th class="num">基准%</th><th class="num">超额%</th><th class="num">策略回撤</th><th class="num">基准回撤</th><th class="num">胜率/笔</th></tr></thead>
      <tbody>${(sr.regime_breakdown || []).map(x => `<tr>
        <td><b>${bEsc(x.label)}</b></td>
        <td class="num">${x.bar_share_pct}%</td>
        <td class="num ${pctCls(x.strat_ret_pct)}">${fmtPct(x.strat_ret_pct)}</td>
        <td class="num ${pctCls(x.bh_ret_pct)}">${fmtPct(x.bh_ret_pct)}</td>
        <td class="num ${pctCls(x.excess_pct)}"><b>${fmtPct(x.excess_pct)}</b></td>
        <td class="num neg">${x.strat_max_dd_pct}%</td>
        <td class="num">${x.bh_max_dd_pct}%</td>
        <td class="num">${x.win_rate}% (${x.trade_count})</td>
      </tr>`).join("")}</tbody>
    </table>`;

    b$("#btTradesTbl").innerHTML = `<table>
      <thead><tr><th>开仓日</th><th>平仓日</th><th class="num">买/卖价</th><th class="num">净收益</th><th>进出信号</th></tr></thead>
      <tbody>${(sr.trades_tail || []).map(t => `<tr>
        <td>${bEsc(t.entry_dt)}</td>
        <td>${bEsc(t.exit_dt)}</td>
        <td class="num">${t.entry_px}→${t.exit_px}</td>
        <td class="num ${pctCls(t.pnl_pct)}"><b>${fmtPct(t.pnl_pct)}</b></td>
        <td style="font-size:11px">${bEsc(t.entry_reason)} → ${bEsc(t.exit_reason)}</td>
      </tr>`).join("") || '<tr><td colspan="5" class="muted">暂无已平仓样本</td></tr>'}</tbody>
    </table>`;
  }

  function exportMarkdownReport() {
    if (!btResult || !btResult.report_md) return;
    const blob = new Blob([btResult.report_md], {type: "text/markdown;charset=utf-8"});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `上证多周期历史验证报告_${btResult.meta?.symbol || "000001.SH"}_${btResult.meta?.tf || "1D"}.md`;
    a.click();
  }

  // 零侵入包装 window.switchTab，挂载新标签页「🔬 历史回测」
  const _prevSwitch = typeof window.switchTab === "function" ? window.switchTab : null;
  window.switchTab = function switchTab(tab) {
    const tBt = b$("#tabSseBt"), vBt = b$("#viewSseBt");
    const tSse = b$("#tabSse"), tRad = b$("#tabRadar"), tDec = b$("#tabDecision");
    const vSse = b$("#viewSse"), vRad = b$("#viewRadar"), wDec = b$("#wrap"), bHist = b$("#btnHist");
    if (tab === "sse_bt") {
      try { localStorage.setItem("heat_active_tab", "sse_bt"); } catch (e) {}
      if (tBt) tBt.classList.add("active");
      if (tSse) tSse.classList.remove("active");
      if (tRad) tRad.classList.remove("active");
      if (tDec) tDec.classList.remove("active");
      if (vBt) vBt.style.display = "block";
      if (vSse) vSse.style.display = "none";
      if (vRad) vRad.style.display = "none";
      if (wDec) wDec.style.display = "none";
      if (bHist) bHist.style.display = "none";
      renderScaffold();
      if (!btInited) {
        btInited = true;
        loadDatasets().then(() => runBacktest(false));
      }
      setTimeout(() => {
        if (chFactor) chFactor.resize();
        if (chHeat) chHeat.resize();
        if (chEquity) chEquity.resize();
      }, 50);
    } else {
      if (tBt) tBt.classList.remove("active");
      if (vBt) vBt.style.display = "none";
      if (_prevSwitch) _prevSwitch(tab);
    }
  };

  window.addEventListener("resize", () => {
    if (chFactor) chFactor.resize();
    if (chHeat) chHeat.resize();
    if (chEquity) chEquity.resize();
  });
  window.addEventListener("DOMContentLoaded", () => {
    const tBt = b$("#tabSseBt");
    if (tBt) tBt.onclick = () => window.switchTab("sse_bt");
  });
})();
