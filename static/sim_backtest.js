/* 独立模块：🧪 50万自动模拟仓 & 策略历史回测（挂载在「💼 我的持仓」内，零侵入保留原有手动持仓） */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const fmtMoney = v => v == null ? "-" : Number(v).toLocaleString("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const pctCls = v => Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "";

  let mounted = false;
  let activeSub = "paper"; // "paper" | "bt" | "manual"
  let btData = null;
  let btTradeFilter = "all"; // "all" | "loss" | "oos"
  let paperChart = null;
  let btChart = null;
  let paperState = null;

  function injectStyles() {
    if ($("#simBtStyle")) return;
    const st = document.createElement("style");
    st.id = "simBtStyle";
    st.textContent = `
      .sim-subtabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px; align-items:center; }
      .sim-subtab { padding:7px 14px; border-radius:8px; font-size:13px; font-weight:600; cursor:pointer; background:rgba(15,23,42,.75); color:var(--dim,#9ca3af); border:1px solid var(--line,#1f2937); }
      .sim-subtab.active { background:var(--acc,#f59e0b); color:#000; border-color:var(--acc,#f59e0b); }
      .sim-kpi-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(155px, 1fr)); gap:8px; margin:10px 0; }
      .sim-kpi { background:rgba(15,23,42,.72); border:1px solid var(--line,#1f2937); border-radius:8px; padding:9px 11px; }
      .sim-kpi-lbl { font-size:11px; color:var(--dim,#9ca3af); }
      .sim-kpi-val { font-size:17px; font-weight:700; margin-top:2px; }
      .sim-kpi-sub { font-size:11px; color:var(--dim,#9ca3af); margin-top:2px; }
      .sim-split-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(250px, 1fr)); gap:10px; margin:10px 0; }
      .sim-split-card { background:rgba(15,23,42,.65); border:1px solid var(--line,#1f2937); border-radius:8px; padding:10px 12px; font-size:12px; }
      .sim-chart { width:100%; height:240px; margin-top:8px; }
      .sim-ctl { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:8px 0; }
      .sim-ctl select, .sim-ctl input { width:auto; font-size:12px; padding:5px 8px; }
      .sim-chk { display:inline-flex; align-items:center; gap:4px; font-size:12px; padding:3px 8px; border-radius:6px; background:rgba(255,255,255,.04); border:1px solid var(--line,#1f2937); cursor:pointer; user-select:none; }
      .sim-chk input { width:auto; margin:0; }
      .sim-note { padding:8px 10px; border-radius:7px; font-size:12px; background:rgba(56,189,248,.08); border:1px solid rgba(56,189,248,.26); color:#bae6fd; margin:8px 0; line-height:1.5; }
      .sim-buckets { display:grid; grid-template-columns:repeat(auto-fit, minmax(175px, 1fr)); gap:8px; margin:8px 0; }
      .sim-bucket { background:rgba(15,23,42,.58); border:1px solid var(--line,#1f2937); border-radius:8px; padding:7px 10px; font-size:11px; }
      .sim-bucket.on { border-color:rgba(245,158,11,.45); }
      .sim-bucket-bar { height:4px; border-radius:3px; background:rgba(255,255,255,.08); margin-top:5px; overflow:hidden; }
      .sim-bucket-bar i { display:block; height:100%; background:#f59e0b; }
      .sim-cell-pos { color:#fca5a5; font-weight:600; }
      .sim-cell-neg { color:#86efac; font-weight:600; }
    `;
    document.head.appendChild(st);
  }

  function ensureMounted() {
    const root = $("#viewPos");
    if (!root || mounted) return;
    mounted = true;
    injectStyles();

    // 把原有手动持仓卡片包进 #posSubManual，不改动其内部 DOM
    const manualWrap = document.createElement("div");
    manualWrap.id = "posSubManual";
    manualWrap.style.display = "none";
    while (root.firstChild) manualWrap.appendChild(root.firstChild);

    const nav = document.createElement("div");
    nav.className = "sim-subtabs";
    nav.innerHTML = `
      <button type="button" class="sim-subtab active" data-sub="paper">💰 50万自动模拟仓</button>
      <button type="button" class="sim-subtab" data-sub="bt">📊 策略历史回测 (200-300股)</button>
      <button type="button" class="sim-subtab" data-sub="manual">📝 手动持仓盯盘</button>
      <span class="muted" style="font-size:11px;margin-left:auto">Regime-Based · 无前视偏差 · 含T+1/涨跌停/佣金印花税滑点</span>
    `;

    const paperWrap = document.createElement("div");
    paperWrap.id = "posSubPaper";
    paperWrap.innerHTML = buildPaperHTML();

    const btWrap = document.createElement("div");
    btWrap.id = "posSubBt";
    btWrap.style.display = "none";
    btWrap.innerHTML = buildBtHTML();

    root.appendChild(nav);
    root.appendChild(paperWrap);
    root.appendChild(btWrap);
    root.appendChild(manualWrap);

    nav.querySelectorAll(".sim-subtab").forEach(btn => {
      btn.onclick = () => switchSub(btn.dataset.sub);
    });
    bindPaperEvents();
    bindBtEvents();
  }

  function switchSub(sub) {
    activeSub = sub;
    document.querySelectorAll(".sim-subtab").forEach(b => b.classList.toggle("active", b.dataset.sub === sub));
    if ($("#posSubPaper")) $("#posSubPaper").style.display = sub === "paper" ? "block" : "none";
    if ($("#posSubBt")) $("#posSubBt").style.display = sub === "bt" ? "block" : "none";
    if ($("#posSubManual")) $("#posSubManual").style.display = sub === "manual" ? "block" : "none";
    if (sub === "paper") loadPaperState();
    if (sub === "bt") loadBtLatest();
    setTimeout(() => {
      try { paperChart && paperChart.resize(); } catch (e) {}
      try { btChart && btChart.resize(); } catch (e) {}
    }, 60);
  }

  function buildPaperHTML() {
    return `
      <div class="radar-card">
        <div class="radar-head">
          <h2>💰 50万自动模拟仓 <span id="simPaperMeta" class="muted" style="font-weight:400;font-size:12px">实时实盘价格 · 严格按规则自动买卖</span></h2>
          <div class="row" style="gap:6px;flex-wrap:wrap">
            <span id="simPaperRegime" class="r-badge gray">市场状态读取中…</span>
            <button id="simBtnPaperRun">⚡ 立即按规则执行今日模拟买卖</button>
            <button class="ghost" id="simBtnPaperRefresh" style="padding:5px 10px;font-size:12px">刷新现价</button>
            <button class="ghost" id="simBtnPaperReset" style="padding:5px 10px;font-size:12px">🔄 重置50万</button>
          </div>
        </div>

        <div class="sim-ctl">
          <button class="r-pill active" id="simTogRouting" title="开启后按「月线大格局 + 日线空仓底线」自动匹配允许的策略；上证多周期仅作仓位参考不拦截">🧭 月线+日线路由: 开</button>
          <button class="r-pill active" id="simTogAuto" title="每个交易日 15:08 收盘后自动执行模拟卖出与买入">⏰ 15:08自动买卖: 开</button>
          <span class="muted" style="font-size:12px">启用策略：</span>
          <label class="sim-chk"><input type="checkbox" class="sim-p-st" value="S03" checked> S03均值回归(20万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-p-st" value="S05" checked> S05深V共振(15万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-p-st" value="S01" checked> S01粘合发散(10万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-p-st" value="S06" checked> S06龙头二波(5万试错)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-p-st" value="S02"> S02回踩(备用)</label>
        </div>

        <div id="simPaperNote" class="sim-note">加载模拟仓状态中…</div>
        <div id="simPaperBuckets" class="sim-buckets"></div>

        <div class="sim-kpi-grid" id="simPaperKpis"></div>
        <div id="simPaperChart" class="sim-chart" style="height:190px"></div>
      </div>

      <div class="radar-card">
        <div class="radar-head">
          <h2>📌 模拟仓当前持仓 <span id="simPaperPosCnt" class="muted" style="font-weight:400;font-size:12px"></span></h2>
          <span class="muted" style="font-size:11px">佣金万2.5+印花税万5+滑点0.1% · 浮盈≥+8%激活利润回撤20%盘中条件单 · 仅S06允许非一字打板</span>
        </div>
        <div id="simPaperPosTbl" class="muted" style="padding:8px 0">当前空仓。</div>
      </div>

      <div class="radar-card">
        <div class="radar-head">
          <h2>📜 模拟仓已平仓反馈（含全部失败样本） <span id="simPaperClosedCnt" class="muted" style="font-weight:400;font-size:12px"></span></h2>
        </div>
        <div id="simPaperMatrix" style="margin-bottom:10px"></div>
        <div id="simPaperClosedTbl" class="muted" style="padding:8px 0">暂无已平仓记录。</div>
      </div>
    `;
  }

  function buildBtHTML() {
    return `
      <div class="radar-card">
        <div class="radar-head">
          <h2>📊 50万策略历史回测 & 样本外验证 <span class="muted" style="font-weight:400;font-size:12px">前70%样本内 · 后30%样本外 · 按市场4态分拆统计</span></h2>
          <div class="row" style="gap:6px;flex-wrap:wrap">
            <span id="simBtRegime" class="r-badge gray"></span>
            <button id="simBtnBtRun">▶ 运行 50万历史回测</button>
          </div>
        </div>
        <div class="sim-ctl">
          <span class="muted" style="font-size:12px">代表股数:</span>
          <select id="simBtStocks">
            <option value="150">150 只(较快)</option>
            <option value="240" selected>240 只(推荐)</option>
            <option value="300">300 只</option>
          </select>
          <span class="muted" style="font-size:12px">回测区间:</span>
          <select id="simBtDays">
            <option value="180">近半年 (180天)</option>
            <option value="365" selected>近 1 年 (365天)</option>
            <option value="540">近 1.5 年 (540天)</option>
          </select>
          <span class="muted" style="font-size:12px">市场路由:</span>
          <select id="simBtRouting">
            <option value="1" selected>月线大格局 + 日线空仓底线（推荐）</option>
            <option value="0">全天候对比（关闭路由看原始胜率）</option>
          </select>
          <label class="sim-chk"><input type="checkbox" class="sim-bt-st" value="S03" checked> S03均值回归(20万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-bt-st" value="S05" checked> S05深V(15万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-bt-st" value="S01" checked> S01粘合发散(10万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-bt-st" value="S06" checked> S06龙头二波(5万)</label>
          <label class="sim-chk"><input type="checkbox" class="sim-bt-st" value="S02"> S02回踩(备用)</label>
        </div>
        <div id="simBtPbarWrap" style="display:none;margin-top:8px">
          <div class="bar" style="height:4px;margin:0"><i id="simBtPbar"></i></div>
          <div id="simBtPmsg" class="muted" style="font-size:12px;margin-top:3px"></div>
        </div>
        <div id="simBtMeta" class="muted" style="font-size:12px;margin-top:6px">尚未运行历史回测，点击右上角「▶ 运行 50万历史回测」开始验证。</div>
        <div id="simBtSplits" class="sim-split-grid"></div>
        <div id="simBtChart" class="sim-chart"></div>
      </div>

      <div class="radar-card">
        <div class="radar-head">
          <h2>🧩 策略 × 市场 4 态胜率矩阵 & 失效监控</h2>
          <span class="muted" style="font-size:11px">格式：胜率% / 扣费均收益% (触发次数) · 样本外或近20笔负期望自动标红预警</span>
        </div>
        <div id="simBtMatrix" class="muted" style="padding:8px 0">运行回测后展示。</div>
      </div>

      <div class="radar-card">
        <div class="radar-head">
          <h2>📋 历史交易样本明细（强制包含失败样本） <span id="simBtTrCnt" class="muted" style="font-weight:400;font-size:12px"></span></h2>
          <div class="r-pills" id="simBtTrPills">
            <button class="r-pill active" data-tf="all">全部样本</button>
            <button class="r-pill" data-tf="loss">仅失败样本</button>
            <button class="r-pill" data-tf="oos">仅样本外(后30%)</button>
          </div>
        </div>
        <div id="simBtTrades" class="muted" style="padding:8px 0">运行回测后展示。</div>
      </div>
    `;
  }

  function bindPaperEvents() {
    $("#simBtnPaperRefresh").onclick = () => loadPaperState();
    $("#simBtnPaperRun").onclick = async () => {
      const btn = $("#simBtnPaperRun");
      btn.disabled = true;
      btn.textContent = "规则扫描执行中…";
      try {
        const res = await fetch("/api/sim/paper/run", {method: "POST"}).then(r => r.json());
        if (res.error) alert("执行失败：" + res.error);
        else if (window._posToast) window._posToast("50万模拟仓执行完成", res.note || "");
        await loadPaperState();
      } catch (e) {
        alert("执行模拟买卖异常");
      } finally {
        btn.disabled = false;
        btn.textContent = "⚡ 立即按规则执行今日模拟买卖";
      }
    };
    $("#simBtnPaperReset").onclick = async () => {
      if (!confirm("确认重置 50 万模拟仓？这会清空当前模拟持仓与历史模拟记录。")) return;
      await fetch("/api/sim/paper/reset", {method: "POST"});
      loadPaperState();
    };
    $("#simTogRouting").onclick = async () => {
      const cur = paperState && paperState.config ? !!paperState.config.regime_routing : true;
      await savePaperConfig({regime_routing: !cur});
    };
    $("#simTogAuto").onclick = async () => {
      const cur = paperState && paperState.config ? !!paperState.config.auto_trade : true;
      await savePaperConfig({auto_trade: !cur});
    };
    document.querySelectorAll(".sim-p-st").forEach(cb => {
      cb.onchange = () => {
        const list = Array.from(document.querySelectorAll(".sim-p-st:checked")).map(x => x.value);
        if (!list.length) { cb.checked = true; return; }
        savePaperConfig({strategies: list});
      };
    });
  }

  async function savePaperConfig(patch) {
    try {
      await fetch("/api/sim/paper/config", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(patch),
      });
      await loadPaperState();
    } catch (e) {}
  }

  function renderMatrixTable(matrix) {
    if (!matrix || !matrix.length) return `<div class="muted">暂无交易样本。</div>`;
    const fmtCell = c => {
      if (!c || !c.cnt) return `<span class="muted">-</span>`;
      const cls = c.avg_ret > 0 ? "sim-cell-pos" : (c.avg_ret < 0 ? "sim-cell-neg" : "");
      return `<span class="${cls}">${c.win_rate}% / ${c.avg_ret >= 0 ? "+" : ""}${c.avg_ret}%</span><br><span class="muted" style="font-size:10px">${c.cnt}笔 · 盈亏比${c.pl_ratio}</span>`;
    };
    return `<div class="tbl"><table>
      <thead><tr>
        <th>策略</th><th>适用环境</th>
        <th class="num">📈 月线多头/高位</th><th class="num">🔄 急跌后修复月</th>
        <th class="num">📉 月线弱势/连跌</th><th class="num">🔴 单边跌空仓</th>
        <th class="num">总计 / 样本外</th><th>状态监控</th>
      </tr></thead>
      <tbody>${matrix.map(r => `<tr>
        <td><b>${esc(r.name)}</b><br><span class="muted" style="font-size:10px">${esc(r.desc)}</span></td>
        <td class="muted" style="font-size:11px">${esc(r.fit)}</td>
        <td class="num">${fmtCell(r.cells.bull)}</td>
        <td class="num">${fmtCell(r.cells.rebound)}</td>
        <td class="num">${fmtCell(r.cells.bear)}</td>
        <td class="num">${fmtCell(r.cells.dn_stop)}</td>
        <td class="num">${r.tot_cnt ? `<b>${r.tot_wr}%</b> / ${r.tot_avg >= 0 ? "+" : ""}${r.tot_avg}% (${r.tot_cnt}笔)` : "-"}${r.oos_cnt ? `<br><span class="muted" style="font-size:10px">样本外 ${r.oos_avg >= 0 ? "+" : ""}${r.oos_avg}% (${r.oos_cnt}笔)</span>` : ""}</td>
        <td><span class="r-badge ${esc(r.health_color)}">${esc(r.health)}</span></td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  async function loadPaperState() {
    try {
      const d = await fetch("/api/sim/paper/state").then(r => r.json());
      paperState = d;
      const reg = d.regime || {};
      const rBadge = $("#simPaperRegime");
      if (rBadge && reg.regime_label) {
        rBadge.className = `r-badge ${reg.regime_color || "gray"}`;
        const allowTxt = (reg.allowed || []).join("/") || "空仓防守";
        rBadge.textContent = `${reg.regime_label} · 允许 ${allowTxt}`;
        rBadge.title = `${reg.month_desc || ""} | 上证 ${reg.close || "-"} (MA20 ${reg.ma20 || "-"}) | 上证多周期参考(不拦截)：${reg.sse_ref_title || "-"} (${reg.sse_ref_cap || "-"})`;
      }
      const cfg = d.config || {};
      if ($("#simTogRouting")) {
        $("#simTogRouting").classList.toggle("active", !!cfg.regime_routing);
        $("#simTogRouting").textContent = cfg.regime_routing ? "🧭 月线+日线路由: 开" : "🧭 月线+日线路由: 关(全策略)";
      }
      if ($("#simTogAuto")) {
        $("#simTogAuto").classList.toggle("active", !!cfg.auto_trade);
        $("#simTogAuto").textContent = cfg.auto_trade ? "⏰ 15:08自动买卖: 开" : "⏰ 15:08自动买卖: 关";
      }
      const stSet = new Set(cfg.strategies || []);
      document.querySelectorAll(".sim-p-st").forEach(cb => { cb.checked = stSet.has(cb.value); });

      const refLine = reg.sse_ref_title ? ` ｜ 上证多周期参考(仅展示不拦截)：${reg.sse_ref_title}（建议仓位 ${reg.sse_ref_cap || "-"}）` : "";
      $("#simPaperNote").innerHTML = `<div>${esc(d.last_note || "")}${d.last_run_at ? `（上次执行：${esc(d.last_run_at)}）` : ""}</div><div class="muted" style="font-size:11px;margin-top:3px">月线格局：${esc(reg.month_desc || "-")} ｜ 上证 ${esc(reg.close || "-")} / MA20 ${esc(reg.ma20 || "-")}${esc(refLine)}</div>`;
      $("#simPaperMeta").textContent = `实盘现价更新 ${d.fetched_at || "-"} · 建仓于 ${d.created_at || "-"}`;

      // 50万分桶额度条
      const buckets = d.buckets || {};
      const allowedSet = new Set(cfg.regime_routing ? (reg.allowed || []) : Array.from(stSet));
      const bOrder = [
        ["S03", "S03 均值回归", "20万"],
        ["S05", "S05 深V共振", "15万"],
        ["S01", "S01 粘合发散", "10万"],
        ["S06", "S06 龙头二波", "5万试错"],
      ];
      if ($("#simPaperBuckets")) {
        $("#simPaperBuckets").innerHTML = bOrder.map(([k, lbl, tag]) => {
          const b = buckets[k] || {budget: 0, used: 0, max_slots: 1};
          const pct = b.budget > 0 ? Math.min(100, Math.round(b.used / b.budget * 100)) : 0;
          const active = stSet.has(k) && allowedSet.has(k);
          const statusTxt = !stSet.has(k) ? "已关闭" : (active ? "🟢 当期启用" : "⏸ 当期休眠");
          return `<div class="sim-bucket ${active ? "on" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:center"><b>${lbl}</b><span class="muted">${statusTxt}</span></div>
            <div class="muted" style="margin-top:2px">已用 ¥${fmtMoney(b.used)} / 额度 ${tag} (限${b.max_slots}只)</div>
            <div class="sim-bucket-bar"><i style="width:${pct}%"></i></div>
          </div>`;
        }).join("");
      }

      const s = d.summary || {};
      $("#simPaperKpis").innerHTML = `
        <div class="sim-kpi"><div class="sim-kpi-lbl">总资产 (初始 50万)</div><div class="sim-kpi-val ${pctCls(d.tot_ret_pct)}">¥${fmtMoney(d.equity)}</div><div class="sim-kpi-sub ${pctCls(d.tot_ret_pct)}">总收益 ${fmtPct(d.tot_ret_pct)}</div></div>
        <div class="sim-kpi"><div class="sim-kpi-lbl">可用现金 / 持仓市值</div><div class="sim-kpi-val" style="font-size:14px">¥${fmtMoney(d.cash)}</div><div class="sim-kpi-sub">持仓 ¥${fmtMoney(d.pos_val)} (${(d.positions || []).length}只)</div></div>
        <div class="sim-kpi"><div class="sim-kpi-lbl">已平仓胜率 / 盈亏比</div><div class="sim-kpi-val">${s.trades ? `${s.win_rate}%` : "-"}</div><div class="sim-kpi-sub">${s.trades || 0} 笔 · 盈亏比 ${s.pl_ratio || 0}</div></div>
        <div class="sim-kpi"><div class="sim-kpi-lbl">最大回撤 / 累计费用</div><div class="sim-kpi-val neg">${s.max_dd_pct || 0}%</div><div class="sim-kpi-sub">佣金+印花税 ¥${fmtMoney(s.total_fee || 0)}</div></div>
      `;

      // 净值曲线
      if (typeof echarts !== "undefined" && $("#simPaperChart")) {
        if (!paperChart) paperChart = echarts.init($("#simPaperChart"));
        const hist = d.equity_history || [];
        paperChart.setOption({
          animation: false,
          grid: {left: 62, right: 16, top: 18, bottom: 24},
          tooltip: {trigger: "axis", backgroundColor: "rgba(15,23,42,.95)", borderColor: "#334155", textStyle: {color: "#e2e8f0", fontSize: 11}},
          xAxis: {type: "category", data: hist.map(h => h.date), axisLabel: {color: "#64748b", fontSize: 10}},
          yAxis: {type: "value", scale: true, splitLine: {lineStyle: {color: "rgba(255,255,255,.05)"}}, axisLabel: {color: "#64748b", fontSize: 10}},
          series: [{
            name: "50万模拟净值", type: "line", data: hist.map(h => h.equity), smooth: false,
            lineStyle: {color: "#f59e0b", width: 2}, areaStyle: {color: "rgba(245,158,11,.12)"},
            markLine: {symbol: "none", silent: true, data: [{yAxis: 500000, lineStyle: {color: "#64748b", type: "dashed"}, label: {formatter: "50万本金", color: "#94a3b8", fontSize: 10}}]},
          }],
        }, true);
      }

      // 当前持仓表
      const pos = d.positions || [];
      $("#simPaperPosCnt").textContent = `(${pos.length} 只)`;
      if (!pos.length) {
        $("#simPaperPosTbl").innerHTML = `<div class="muted" style="padding:8px 0">当前空仓。可点右上角「⚡ 立即按规则执行今日模拟买卖」测试当下规则。</div>`;
      } else {
        $("#simPaperPosTbl").innerHTML = `<div class="tbl"><table>
          <thead><tr><th>股票 / 策略</th><th>入场日期 / 状态</th><th class="num">股数 / 市值</th><th class="num">买入 / 实盘现价</th><th class="num">浮盈亏</th><th class="num">实时R倍数</th><th class="num">止损 / 移动止盈</th><th>买入理由</th></tr></thead>
          <tbody>${pos.map(p => `<tr>
            <td><b>${esc(p.name)}</b> <span class="muted">${esc(p.code)}</span><br><span class="r-badge yellow">${esc(p.strategy)}</span></td>
            <td class="muted" style="font-size:11px">${esc(p.entry_date)}<br>${esc(p.entry_regime_label)}</td>
            <td class="num">${p.shares}股<br><span class="muted" style="font-size:11px">¥${fmtMoney(p.market_val)}</span></td>
            <td class="num">${Number(p.buy_px).toFixed(2)} / <b>${Number(p.price).toFixed(2)}</b></td>
            <td class="num ${pctCls(p.pnl_pct)}"><b>${fmtPct(p.pnl_pct)}</b><br><span style="font-size:11px">${p.pnl_yuan >= 0 ? "+" : ""}¥${fmtMoney(p.pnl_yuan)}</span></td>
            <td class="num">${p.cur_r != null ? `${p.cur_r >= 0 ? "+" : ""}${p.cur_r}R` : "-"}<br><span class="muted" style="font-size:10px">峰值 ${p.peak_px || p.buy_px}</span></td>
            <td class="num" style="font-size:11px">损 ${p.stop_px}<br>${p.trail_px ? `<span style="color:#fcd34d">移盈 ${p.trail_px}</span>` : `<span class="muted">目标 ${p.target_px}</span>`}</td>
            <td class="muted" style="font-size:11px">${esc(p.reason || "-")}</td>
          </tr>`).join("")}</tbody>
        </table></div>`;
      }

      // 已平仓矩阵 & 列表
      const closed = d.closed_trades || [];
      $("#simPaperClosedCnt").textContent = `(共 ${closed.length} 笔)`;
      $("#simPaperMatrix").innerHTML = closed.length ? renderMatrixTable(d.matrix) : "";
      if (!closed.length) {
        $("#simPaperClosedTbl").innerHTML = `<div class="muted" style="padding:8px 0">暂无已平仓记录（持仓触发止损、止盈或破位后将自动归档统计）。</div>`;
      } else {
        $("#simPaperClosedTbl").innerHTML = renderTradesTable(closed);
      }
    } catch (e) {}
  }

  function renderTradesTable(list) {
    if (!list || !list.length) return `<div class="muted" style="padding:8px 0">当前筛选下无交易记录。</div>`;
    return `<div class="tbl" style="max-height:360px"><table>
      <thead><tr><th>股票 / 策略</th><th>入场 → 出场</th><th>入场市场状态</th><th class="num">买价 / 卖价</th><th class="num">净盈亏% / 元</th><th>离场原因</th></tr></thead>
      <tbody>${list.map(t => `<tr>
        <td><b>${esc(t.name)}</b> <span class="muted">${esc(t.code)}</span> <span class="r-badge yellow">${esc(t.strategy)}</span>${t.is_oos ? ` <span class="r-badge green">样本外</span>` : ""}</td>
        <td class="muted" style="font-size:11px">${esc(t.entry_date)} → ${esc(t.exit_date)}${t.hold_days != null ? ` (${t.hold_days}天)` : ""}</td>
        <td style="font-size:11px">${esc(t.entry_regime_label || t.entry_regime)}</td>
        <td class="num">${Number(t.buy_px).toFixed(2)} / ${Number(t.sell_px).toFixed(2)}</td>
        <td class="num ${pctCls(t.pnl_pct)}"><b>${fmtPct(t.pnl_pct)}</b><br><span style="font-size:10px">${t.pnl_yuan >= 0 ? "+" : ""}¥${fmtMoney(t.pnl_yuan)}</span></td>
        <td style="font-size:11px">${esc(t.exit_reason)}<br><span class="muted" style="font-size:10px">${esc(t.reason || "")}</span></td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  function bindBtEvents() {
    $("#simBtnBtRun").onclick = () => runBacktest();
    document.querySelectorAll("#simBtTrPills .r-pill").forEach(btn => {
      btn.onclick = () => {
        btTradeFilter = btn.dataset.tf || "all";
        document.querySelectorAll("#simBtTrPills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
        renderBtTrades();
      };
    });
  }

  async function loadBtLatest() {
    try {
      const d = await fetch("/api/sim/backtest/latest").then(r => r.json());
      if (d.regime && $("#simBtRegime")) {
        $("#simBtRegime").className = `r-badge ${d.regime.regime_color || "gray"}`;
        $("#simBtRegime").textContent = `当前：${d.regime.regime_label}`;
      }
      if (d.latest) {
        btData = d.latest;
        renderBtResult();
      }
    } catch (e) {}
  }

  async function runBacktest() {
    const btn = $("#simBtnBtRun");
    const strategies = Array.from(document.querySelectorAll(".sim-bt-st:checked")).map(x => x.value);
    if (!strategies.length) return alert("请至少勾选 1 个策略");
    btn.disabled = true;
    btn.textContent = "回测计算中…";
    $("#simBtPbarWrap").style.display = "block";
    $("#simBtPbar").style.width = "5%";
    $("#simBtPmsg").textContent = "正在启动历史回测…";
    try {
      const resp = await fetch("/api/sim/backtest/run", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          max_stocks: Number($("#simBtStocks").value || 240),
          days: Number($("#simBtDays").value || 365),
          regime_routing: $("#simBtRouting").value === "1",
          strategies,
        }),
      }).then(r => r.json());
      const poll = async () => {
        const j = await fetch("/api/sim/backtest/job/" + resp.job).then(r => r.json());
        $("#simBtPbar").style.width = (j.pct || 0) + "%";
        $("#simBtPmsg").textContent = j.msg || "";
        if (j.status === "running") return setTimeout(poll, 700);
        btn.disabled = false;
        btn.textContent = "▶ 运行 50万历史回测";
        if (j.status === "error") {
          $("#simBtPmsg").textContent = "回测出错：" + (j.error || "未知错误");
          return;
        }
        setTimeout(() => { $("#simBtPbarWrap").style.display = "none"; }, 1200);
        btData = j.result;
        renderBtResult();
      };
      poll();
    } catch (e) {
      btn.disabled = false;
      btn.textContent = "▶ 运行 50万历史回测";
      $("#simBtPmsg").textContent = "回测请求异常";
    }
  }

  function renderBtResult() {
    if (!btData) return;
    const dr = btData.date_range || {};
    const rd = btData.regime_days || {};
    const p = btData.params || {};
    $("#simBtMeta").textContent = `回测区间 ${dr.start} ~ ${dr.end}（${dr.trade_days} 交易日 · 样本外切分日 ${dr.split}）· 月度动态热门池 ${p.max_stocks} 只 · ${p.regime_routing ? "月线+日线路由" : "全天候无路由"} · 市场分布：月线多头${rd.bull || 0}天 / 急跌修复${rd.rebound || 0}天 / 月线弱势${rd.bear || 0}天 / 单边跌空仓${rd.dn_stop || 0}天 · 跳过封板买不进 ${btData.skipped_zt || 0} 次 · 空仓无信号 ${btData.no_signal_days || 0} 天`;

    const card = (title, s, highlight) => `
      <div class="sim-split-card" style="${highlight ? "border-color:rgba(245,158,11,.5)" : ""}">
        <div style="font-weight:700;margin-bottom:6px">${title}</div>
        <div>总收益：<b class="${pctCls(s.total_ret_pct)}">${fmtPct(s.total_ret_pct)}</b>（年化 ${fmtPct(s.ann_ret_pct)}）</div>
        <div>期末净值：<b>¥${fmtMoney(s.final_equity)}</b> · 最大回撤：<b class="neg">${s.max_dd_pct}%</b></div>
        <div>夏普比率：<b>${s.sharpe}</b> · 交易 <b>${s.trades}</b> 笔 · 胜率 <b>${s.win_rate}%</b></div>
        <div>均盈 <span class="pos">+${s.avg_win_pct}%</span> / 均亏 <span class="neg">${s.avg_loss_pct}%</span> · 盈亏比 <b>${s.pl_ratio}</b> · 扣费 ¥${fmtMoney(s.total_fee)}</div>
      </div>
    `;
    $("#simBtSplits").innerHTML =
      card("📌 全周期表现 (50万本金)", btData.summary_all, false) +
      card("🧪 样本内 (前70% · 发现规律)", btData.summary_is, false) +
      card("🎯 样本外 (后30% · 独立验真)", btData.summary_oos, true);

    if (typeof echarts !== "undefined" && $("#simBtChart")) {
      if (!btChart) btChart = echarts.init($("#simBtChart"));
      const eq = btData.eq_curve || [];
      btChart.setOption({
        animation: false,
        grid: {left: 65, right: 16, top: 24, bottom: 26},
        legend: {top: 0, textStyle: {color: "#94a3b8", fontSize: 11}},
        tooltip: {trigger: "axis", backgroundColor: "rgba(15,23,42,.95)", borderColor: "#334155", textStyle: {color: "#e2e8f0", fontSize: 11}},
        xAxis: {type: "category", data: eq.map(x => x.date), axisLabel: {color: "#64748b", fontSize: 10}},
        yAxis: {type: "value", scale: true, splitLine: {lineStyle: {color: "rgba(255,255,255,.05)"}}, axisLabel: {color: "#64748b", fontSize: 10}},
        series: [
          {
            name: "50万策略净值(扣费)", type: "line", data: eq.map(x => x.equity), showSymbol: false,
            lineStyle: {color: "#f59e0b", width: 2}, areaStyle: {color: "rgba(245,158,11,.10)"},
            markLine: {symbol: "none", silent: true, data: [{xAxis: dr.split, lineStyle: {color: "#38bdf8", type: "dashed"}, label: {formatter: "样本外起点", color: "#7dd3fc", fontSize: 10}}]},
          },
          {name: "上证基准(等50万)", type: "line", data: eq.map(x => x.bench), showSymbol: false, lineStyle: {color: "#64748b", width: 1.3, type: "dashed"}},
        ],
      }, true);
    }

    $("#simBtMatrix").innerHTML = renderMatrixTable(btData.matrix);
    renderBtTrades();
  }

  function renderBtTrades() {
    if (!btData) return;
    let list = btData.trades || [];
    if (btTradeFilter === "loss") list = list.filter(t => t.pnl_pct <= 0);
    else if (btTradeFilter === "oos") list = list.filter(t => t.is_oos);
    $("#simBtTrCnt").textContent = `(显示 ${list.length} / 共 ${(btData.trades || []).length} 笔)`;
    $("#simBtTrades").innerHTML = renderTradesTable(list);
  }

  // 零侵入包装 window.switchTab，在进入「💼 我的持仓」时自动挂载 3 个子页签
  const _origSwitch = typeof window.switchTab === "function" ? window.switchTab : null;
  window.switchTab = function switchTab(tab) {
    const ret = _origSwitch ? _origSwitch.apply(this, arguments) : undefined;
    if (tab === "pos") {
      ensureMounted();
      switchSub(activeSub);
    }
    return ret;
  };
  window.addEventListener("resize", () => {
    try { paperChart && paperChart.resize(); } catch (e) {}
    try { btChart && btChart.resize(); } catch (e) {}
  });
})();
