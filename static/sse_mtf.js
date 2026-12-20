/* 上证指数多周期技术分析系统 (SSE Multi-Timeframe Analyzer) 前端单页应用
   通过包装 window.switchTab 零侵入挂载为第 1 个顶栏页面，绝不改动原选股雷达/买入决策代码 */
(() => {
  const s$ = sel => document.querySelector(sel);
  const sEsc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";

  let sseInited = false;
  let curSymbol = "000001.SH";
  let curTf = "1D";
  let isExpertOpen = false;
  let analysisData = null;
  let klineData = null;
  let sseChart = null;
  let reportsList = [];
  let currentReport = null;
  let refereeCache = null;

  function renderScaffold() {
    const root = s$("#viewSse");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    root.innerHTML = `
      <!-- 顶部简洁指数与操作栏 -->
      <div class="sse-card sse-top">
        <div>
          <div class="sse-brand">
            <span style="font-size:15px;font-weight:700">📈 上证指数多周期·大盘裁判台</span>
            <select id="sseSymbolSel" style="width:auto;padding:4px 8px;font-size:12px">
              <option value="000001.SH">上证指数 (000001.SH)</option>
              <option value="399001.SZ">深证成指 (399001.SZ)</option>
              <option value="399006.SZ">创业板指 (399006.SZ)</option>
              <option value="000300.SH">沪深300 (000300.SH)</option>
              <option value="000852.SH">中证1000 (000852.SH)</option>
              <option value="510300.SH">沪深300ETF (510300.SH)</option>
              <option value="510050.SH">上证50ETF (510050.SH)</option>
            </select>
            <input id="sseCustomCode" placeholder="自定义代码如 sh000688" style="width:140px;padding:4px 8px;font-size:12px">
            <button class="ghost" id="sseBtnSwitchCode" style="padding:4px 9px;font-size:12px">切换</button>
            <span id="ssePrice" class="sse-price">-</span>
            <span id="ssePct" class="sse-pct">-</span>
            <span id="sseSourceMeta" class="muted" style="font-size:11px"></span>
          </div>
          <div id="sseStrategicBadges" class="sse-badges">
            <span class="sse-pill gray">加载大盘节奏判断中…</span>
          </div>
        </div>
        <div class="sse-ctl">
          <button class="ghost" id="sseBtnSettings">⚙ 参数与 API 设置</button>
          <button id="sseBtnRefresh">🔄 刷新重算</button>
        </div>
      </div>

      <!-- 顶部高危情绪过热 / 退潮 / 顶部反转红灯横幅 -->
      <div id="sseRedBanner" class="sse-red-banner"></div>

      <!-- 一、反转预警标注（小反弹 vs 大反转）+ 全市场情绪温度计 -->
      <div id="sseAlertsRow" class="sse-alerts-row">
        <div class="sse-card" style="margin:0"><div class="muted">加载反转预警中…</div></div>
        <div class="sse-card" style="margin:0"><div class="muted">加载全市场情绪温度计中…</div></div>
      </div>

      <!-- 二、震荡市每日买卖建议卡（箱体位置 × 120m生命线 × 情绪温度） -->
      <div class="sse-card" id="sseDailyActionCard">
        <div class="muted">加载每日买卖与仓位决策中…</div>
      </div>

      <!-- 三、核心：大盘裁判·一句话决策卡（4张大白话卡片） -->
      <div id="sseRefereePanel" class="sse-ref-grid">
        <div class="sse-ref-card"><div class="sse-ref-k">🚦 综合信号灯</div><div class="muted">正在综合 8 周期数据…</div></div>
        <div class="sse-ref-card"><div class="sse-ref-k">💬 今日大白话结论</div><div class="muted">请稍候…</div></div>
        <div class="sse-ref-card"><div class="sse-ref-k">🎯 核心行动价位（只看2组）</div><div class="muted">请稍候…</div></div>
        <div class="sse-ref-card"><div class="sse-ref-k">✅ 今天该干嘛 / 🚫 别干嘛</div><div class="muted">请稍候…</div></div>
      </div>

      <!-- 二、3 级核心体温条（只看周线大方向 / 生命线 / 短线节奏） -->
      <div id="sseThermoPanel" class="sse-thermo-grid"></div>

      <!-- 三、默认展开：每日 16:00 复盘报告 -->
      <div class="sse-card" id="sseDailyCard">
        <div class="sse-daily-head">
          <div>
            <h2 style="font-size:14px;margin:0">📝 每日 16:00 盘后技术解构报告 <span class="muted" style="font-weight:400;font-size:12px">自动存档 · 也可盘中一键生成</span></h2>
            <div id="sseDailySchedHint" class="muted" style="font-size:11px;margin-top:2px">16:00 调度状态加载中…</div>
          </div>
          <div class="row" style="gap:6px">
            <select id="sseDailyRepSel" style="width:auto;min-width:210px;padding:4px 8px;font-size:12px"><option value="">加载历史报告…</option></select>
            <button id="sseDailyBtnGen" style="padding:5px 10px;font-size:12px">⚡ 立即生成当前盘面分析</button>
          </div>
        </div>
        <div id="sseDailyRepBody" class="muted">加载最新复盘报告中…</div>
      </div>

      <!-- 四、可折叠：专业指标明细（8周期矩阵 + 交互K线双MACD图 + 技术摘要） -->
      <button type="button" id="sseExpertToggle" class="sse-expert-toggle">
        <span>🔍 查看专业指标明细（8 周期全景状态矩阵 + 交互 K 线 & 双参数 MACD）</span>
        <span id="sseExpertChevron">展开专业视图 ▼</span>
      </button>

      <div id="sseExpertBox" class="sse-expert-box">
        <div class="sse-card">
          <div class="row" style="justify-content:space-between;margin-bottom:8px;flex-wrap:wrap">
            <h2 style="font-size:14px;margin:0">🧭 8 周期全景状态矩阵 <span class="muted" style="font-weight:400;font-size:12px">每周期仅保留 1 条最高优先级主标签（悬停查看其余细节），点击行切换下方图表</span></h2>
            <span id="sseMatrixHint" class="muted" style="font-size:12px">当前视图：日线 (1D)</span>
          </div>
          <div id="sseMatrixWrap" class="sse-matrix-tbl"><div class="muted" style="padding:20px;text-align:center">正在同步 8 周期数据与规则引擎…</div></div>
        </div>

        <div class="sse-bottom">
          <div class="sse-card sse-chart-box">
            <div class="sse-chart-head">
              <div class="row" style="gap:8px;flex-wrap:wrap">
                <b id="sseChartTitle">日线 (1D) K线 + BOLL(20,2) + 双参数MACD</b>
                <span id="sseChartSub" class="muted" style="font-size:11px"></span>
              </div>
              <div class="row" style="gap:5px">
                <span class="sse-tag gray">主图: BOLL/MA5/箱体/共振</span>
                <span class="sse-tag cyan">副图1: 稳定MACD</span>
                <span class="sse-tag yellow">副图2: 灵敏MACD</span>
              </div>
            </div>
            <div id="sseProjStrip" class="sse-proj-strip">动态轨位推演加载中…</div>
            <div id="sseEcharts" class="sse-echarts"></div>
          </div>

          <div class="sse-card sse-right">
            <div class="row" style="justify-content:space-between;margin-bottom:8px">
              <b style="font-size:13px">📊 选中周期技术明细与轨位</b>
              <button id="sseBtnExportJson" style="padding:4px 9px;font-size:11px">📦 导出 JSON</button>
            </div>
            <div id="sseRightBody" class="sse-rbody muted">等待数据…</div>
          </div>
        </div>
      </div>
    `;

    // 确保设置弹窗挂在 body
    if (!s$("#sseModalMask")) {
      const modal = document.createElement("div");
      modal.id = "sseModalMask";
      modal.className = "sse-modal-mask";
      modal.innerHTML = `
        <div class="sse-modal">
          <div class="row" style="justify-content:space-between;margin-bottom:10px">
            <h3>⚙ 指标参数、AI 大模型与 16:00 推送设置</h3>
            <button class="ghost" id="sseBtnCloseModal" style="padding:3px 9px;font-size:12px">关闭 ✕</button>
          </div>
          <div class="muted" style="margin-bottom:6px">1. 指标与规则参数（修改保存后立即按新参数重算全部 8 个周期）</div>
          <div class="sse-form-grid">
            <div><label>稳定MACD 快线</label><input id="sp_ms_f" type="number"></div>
            <div><label>稳定MACD 慢线</label><input id="sp_ms_s" type="number"></div>
            <div><label>稳定MACD 信号</label><input id="sp_ms_sig" type="number"></div>
            <div><label>灵敏MACD 快线</label><input id="sp_mf_f" type="number"></div>
            <div><label>灵敏MACD 慢线</label><input id="sp_mf_s" type="number"></div>
            <div><label>灵敏MACD 信号</label><input id="sp_mf_sig" type="number"></div>
            <div><label>BOLL 周期</label><input id="sp_bp" type="number"></div>
            <div><label>BOLL 标准差倍数</label><input id="sp_bstd" type="number" step="0.1"></div>
            <div><label>ATR 归一化周期</label><input id="sp_atr" type="number"></div>
            <div><label>水上高位阈值(ATR倍)</label><input id="sp_zh" type="number" step="0.05"></div>
            <div><label>贴近零轴阈值(ATR倍)</label><input id="sp_zn" type="number" step="0.02"></div>
            <div><label>布林缩口分位(%)</label><input id="sp_sq" type="number" step="1"></div>
            <div><label>箱体识别K线数</label><input id="sp_box" type="number" step="5"></div>
            <div><label>多维共振容差(%)</label><input id="sp_tol" type="number" step="0.05"></div>
            <div><label>跳空保护阈值(%)</label><input id="sp_gap" type="number" step="0.1"></div>
          </div>
          <div class="muted" style="margin-bottom:6px">2. AI 大模型配置（OpenAI 兼容格式；留空 API Key 时自动启用本地规则引擎生成 5 板块报告）</div>
          <div class="sse-form-grid">
            <div><label>API Base URL</label><input id="sp_api_base" placeholder="如 https://api.deepseek.com/v1"></div>
            <div><label>API Key</label><input id="sp_api_key" type="password" placeholder="sk-..."></div>
            <div><label>Model Name</label><input id="sp_model" placeholder="deepseek-chat / gpt-4o-mini"></div>
          </div>
          <div class="muted" style="margin-bottom:6px">3. 每日 16:00 Webhook 自动推送（可选）</div>
          <div class="sse-form-grid">
            <div><label>推送平台</label><select id="sp_wh_type"><option value="feishu">飞书</option><option value="wecom">企业微信</option><option value="dingtalk">钉钉</option><option value="custom">通用 JSON</option></select></div>
            <div><label>Webhook URL</label><input id="sp_wh_url" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."></div>
            <div style="display:flex;align-items:flex-end"><label class="chk" style="margin:0"><input id="sp_wh_en" type="checkbox"><span>启用 16:00 自动推送</span></label></div>
          </div>
          <div class="row" style="justify-content:flex-end;margin-top:10px">
            <button class="ghost" id="sseBtnResetDef" style="font-size:12px">恢复默认参数</button>
            <button id="sseBtnSaveSettings" style="font-size:12px">💾 保存设置并立即重算</button>
          </div>
        </div>`;
      document.body.appendChild(modal);
      s$("#sseBtnCloseModal").onclick = () => modal.classList.remove("open");
      modal.onclick = e => { if (e.target === modal) modal.classList.remove("open"); };
      s$("#sseBtnResetDef").onclick = async () => {
        const d = await fetch("/api/sse/settings").then(r => r.json());
        if (d.defaults) fillSettingsForm(d.defaults);
      };
      s$("#sseBtnSaveSettings").onclick = saveSettingsAndRecalc;
    }

    s$("#sseSymbolSel").onchange = () => {
      curSymbol = s$("#sseSymbolSel").value;
      loadAnalyze(false);
      loadReportsList();
    };
    s$("#sseBtnSwitchCode").onclick = () => {
      const val = (s$("#sseCustomCode").value || "").trim().toUpperCase();
      if (!val) return;
      curSymbol = val;
      loadAnalyze(false);
      loadReportsList();
    };
    s$("#sseBtnRefresh").onclick = () => loadAnalyze(true);
    s$("#sseBtnSettings").onclick = openSettingsModal;
    s$("#sseDailyBtnGen").onclick = triggerManualReport;
    s$("#sseBtnExportJson").onclick = exportSnapshotJson;
    s$("#sseExpertToggle").onclick = () => {
      isExpertOpen = !isExpertOpen;
      s$("#sseExpertBox")?.classList.toggle("open", isExpertOpen);
      const chev = s$("#sseExpertChevron");
      if (chev) chev.textContent = isExpertOpen ? "收起专业视图 ▲" : "展开专业视图 ▼";
      if (isExpertOpen) {
        setTimeout(() => {
          if (klineData) drawSseChart(klineData);
          if (sseChart) sseChart.resize();
        }, 25);
      }
    };
  }

  function fillSettingsForm(cfg) {
    const map = {
      sp_ms_f: "macd_stable_fast", sp_ms_s: "macd_stable_slow", sp_ms_sig: "macd_stable_signal",
      sp_mf_f: "macd_fast_fast", sp_mf_s: "macd_fast_slow", sp_mf_sig: "macd_fast_signal",
      sp_bp: "boll_period", sp_bstd: "boll_std", sp_atr: "atr_period",
      sp_zh: "zero_high_atr", sp_zn: "zero_near_atr", sp_sq: "bbw_squeeze_pct",
      sp_box: "box_lookback", sp_tol: "resonance_tol_pct", sp_gap: "gap_shock_pct",
      sp_api_base: "api_base", sp_api_key: "api_key", sp_model: "model_name",
      sp_wh_type: "webhook_type", sp_wh_url: "webhook_url",
    };
    Object.entries(map).forEach(([elId, key]) => {
      const el = s$("#" + elId);
      if (el && cfg[key] !== undefined) el.value = cfg[key];
    });
    const whEn = s$("#sp_wh_en");
    if (whEn) whEn.checked = !!cfg.webhook_enabled;
  }

  async function openSettingsModal() {
    const d = await fetch("/api/sse/settings").then(r => r.json());
    if (d.settings) fillSettingsForm(d.settings);
    s$("#sseModalMask").classList.add("open");
  }

  async function saveSettingsAndRecalc() {
    const btn = s$("#sseBtnSaveSettings");
    btn.disabled = true;
    btn.textContent = "保存中…";
    try {
      const payload = {
        macd_stable_fast: parseInt(s$("#sp_ms_f").value, 10) || 12,
        macd_stable_slow: parseInt(s$("#sp_ms_s").value, 10) || 26,
        macd_stable_signal: parseInt(s$("#sp_ms_sig").value, 10) || 9,
        macd_fast_fast: parseInt(s$("#sp_mf_f").value, 10) || 6,
        macd_fast_slow: parseInt(s$("#sp_mf_s").value, 10) || 13,
        macd_fast_signal: parseInt(s$("#sp_mf_sig").value, 10) || 5,
        boll_period: parseInt(s$("#sp_bp").value, 10) || 20,
        boll_std: parseFloat(s$("#sp_bstd").value) || 2.0,
        atr_period: parseInt(s$("#sp_atr").value, 10) || 14,
        zero_high_atr: parseFloat(s$("#sp_zh").value) || 0.60,
        zero_near_atr: parseFloat(s$("#sp_zn").value) || 0.18,
        bbw_squeeze_pct: parseFloat(s$("#sp_sq").value) || 25.0,
        box_lookback: parseInt(s$("#sp_box").value, 10) || 50,
        resonance_tol_pct: parseFloat(s$("#sp_tol").value) || 0.30,
        gap_shock_pct: parseFloat(s$("#sp_gap").value) || 1.50,
        api_base: s$("#sp_api_base").value.trim(),
        api_key: s$("#sp_api_key").value.trim(),
        model_name: s$("#sp_model").value.trim() || "deepseek-chat",
        webhook_type: s$("#sp_wh_type").value,
        webhook_url: s$("#sp_wh_url").value.trim(),
        webhook_enabled: s$("#sp_wh_en").checked,
      };
      await fetch("/api/sse/settings", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      }).then(r => r.json());
      s$("#sseModalMask").classList.remove("open");
      await loadAnalyze(false);
    } finally {
      btn.disabled = false;
      btn.textContent = "💾 保存设置并立即重算";
    }
  }

  async function loadAnalyze(refresh = false) {
    const btn = s$("#sseBtnRefresh");
    if (btn) { btn.disabled = true; btn.textContent = "计算中…"; }
    try {
      const url = `/api/sse/analyze?symbol=${encodeURIComponent(curSymbol)}${refresh ? "&refresh=1" : ""}`;
      const d = await fetch(url).then(r => r.json());
      if (d.error) {
        s$("#sseMatrixWrap").innerHTML = `<div class="muted" style="padding:16px">加载失败：${sEsc(d.error)}</div>`;
        return;
      }
      analysisData = d;
      refereeCache = {
        symbol: d.strategic?.symbol,
        name: d.strategic?.name,
        price: d.strategic?.price,
        pct: d.strategic?.pct,
        trade_date: d.strategic?.trade_date,
        referee: d.referee,
        thermometer: d.thermometer,
        reversal: d.reversal,
        sentiment_meter: d.sentiment_meter,
        daily_action: d.daily_action,
      };
      renderStrategicBar(d.strategic);
      renderRedAlertBanner(d.reversal, d.sentiment_meter);
      renderAlertsRow(d.reversal, d.sentiment_meter);
      renderDailyActionCard(d.daily_action);
      renderRefereePanel(d.referee);
      renderThermoPanel(d.thermometer);
      renderMatrix(d.matrix);
      renderDailyReportCard();
      renderRightPanel();
      renderCrossTabLinkBars();
      await loadKline(curTf);
    } catch (e) {
      s$("#sseMatrixWrap").innerHTML = `<div class="muted" style="padding:16px">请求异常：${sEsc(String(e))}</div>`;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🔄 刷新重算"; }
    }
  }

  function renderStrategicBar(st) {
    if (!st) return;
    s$("#ssePrice").textContent = st.price ?? "-";
    s$("#ssePrice").className = `sse-price ${pctCls(st.pct)}`;
    s$("#ssePct").textContent = fmtPct(st.pct);
    s$("#ssePct").className = `sse-pct ${pctCls(st.pct)}`;
    const srcMap = {akshare_live: "实时行情+本地合成", sqlite_cache: "SQLite缓存", offline_demo: "离线演示数据"};
    s$("#sseSourceMeta").textContent = `${st.name} · 数据截至 ${st.trade_date} (${srcMap[st.data_source] || st.data_source} · ${st.fetched_at})`;

    const w = st.weekly_switch || {};
    const v1d = st.volume_1d || {};
    const ampm = v1d.ampm || {};
    const badges = [
      `<span class="sse-pill ${w.status === 'red' ? 'red' : 'green'}">🚦 周线开关：<b>${sEsc(w.label || '-')}</b></span>`,
      `<span class="sse-pill ${st.highest_bull_tf && !st.highest_bull_tf.startsWith('无') ? 'cyan' : 'gray'}">🛡 多头最高防线：<b>${sEsc(st.highest_bull_tf || '-')}</b></span>`,
      `<span class="sse-pill ${(v1d.vol_ratio || 1) >= 1.5 ? 'cyan' : 'gray'}">📊 日线量能：<b>${v1d.vol_ratio ?? '-'}x</b>${ampm.available ? ` · ${sEsc(ampm.label)}` : ''}</span>`,
    ];
    if (st.gap_shock) {
      badges.push(`<span class="sse-pill red">⚡ ${sEsc(st.gap_label)}</span>`);
    }
    s$("#sseStrategicBadges").innerHTML = badges.join("");
  }

  function renderRedAlertBanner(rev, sent) {
    const el = s$("#sseRedBanner");
    if (!el) return;
    const msgs = [];
    if (sent && sent.red_alert) {
      msgs.push(`🚨 情绪温度警报：${sent.emoji || "🔴"} ${sent.label}（${sent.summary}）→ 建议仓位压至 ${sent.pos_cap_label}`);
    }
    if (rev && rev.top && rev.top.level === "red") {
      msgs.push(`⚠️ ${rev.top.label}：${(rev.top.reasons || []).join("；")}`);
    }
    if (!msgs.length) {
      el.classList.remove("show");
      el.innerHTML = "";
      return;
    }
    el.classList.add("show");
    el.innerHTML = `<div>${msgs.map(m => sEsc(m)).join("<br>")}</div><span class="sse-pill red">红灯防守模式</span>`;
  }

  function renderAlertsRow(rev, sent) {
    const row = s$("#sseAlertsRow");
    if (!row) return;
    const bot = rev?.bottom || {};
    const top = rev?.top || {};
    const stepsHtml = (bot.steps || []).map(st => `
      <div class="sse-rev-step ${st.met ? "met" : ""}">
        <div><b>${st.met ? "✅" : "⬜"} ${sEsc(st.name)}</b></div>
        <div class="muted" style="font-size:11px;margin-top:2px">${sEsc(st.detail)}</div>
      </div>
    `).join("");
    const topBoxCls = top.level === "red" ? "red" : (top.level === "orange" ? "orange" : "");
    const topReasons = (top.reasons || []).length ? `：${top.reasons.join("；")}` : "（60m/120m暂未触发M顶/顶背离）";

    const m = sent?.metrics || {};
    const deltaStr = m.amt_delta_yi == null ? "" : ` (${m.amt_delta_yi >= 0 ? "+" : ""}${m.amt_delta_yi}亿)`;
    const sentCls = sent?.light === "red" ? "red" : (sent?.light === "green" ? "green" : (sent?.light === "cyan" ? "cyan" : "yellow"));

    row.innerHTML = `
      <div class="sse-card" style="margin:0">
        <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:6px">
          <b style="font-size:14px">🔄 反转预警标注（小反弹 vs 大反转）</b>
          <span class="sse-tag ${sEsc(bot.color || "gray")}">${sEsc(bot.label || "-")}</span>
        </div>
        <div class="sse-rev-bar">${stepsHtml}</div>
        <div class="sse-rev-top-box ${topBoxCls}">
          <b>顶部 / 反弹结束预警：</b>${sEsc(top.label || "-")}${sEsc(topReasons)}
        </div>
      </div>
      <div class="sse-card" style="margin:0">
        <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:6px">
          <b style="font-size:14px">🌡 全市场情绪温度计</b>
          <span class="sse-pill ${sentCls}">${sEsc(sent?.emoji || "🌤")} <b>${sEsc(sent?.label || "-")}</b> · 仓位上限 ${sEsc(sent?.pos_cap_label || "-")}</span>
        </div>
        <div class="sse-sent-kpis">
          <div class="sse-sent-kpi"><div class="k">两市成交额</div><div class="v">${m.total_amt_yi != null ? Math.round(m.total_amt_yi) + "亿" : "-"}</div><div class="muted" style="font-size:10px">${sEsc(deltaStr || (m.vol_ratio_5d ? m.vol_ratio_5d + "x均量" : "-"))}</div></div>
          <div class="sse-sent-kpi"><div class="k">涨停 / 跌停</div><div class="v"><span class="pos">${m.zt ?? "-"}</span> / <span class="neg">${m.dt ?? "-"}</span></div><div class="muted" style="font-size:10px">家数对比</div></div>
          <div class="sse-sent-kpi"><div class="k">炸板率</div><div class="v">${m.zb_rate != null ? m.zb_rate + "%" : "-"}</div><div class="muted" style="font-size:10px">高炸板防退潮</div></div>
          <div class="sse-sent-kpi"><div class="k">昨涨停溢价</div><div class="v ${pctCls(m.prev_avg_pct)}">${m.prev_avg_pct != null ? (m.prev_avg_pct > 0 ? "+" : "") + m.prev_avg_pct + "%" : "-"}</div><div class="muted" style="font-size:10px">接力赚钱效应</div></div>
          <div class="sse-sent-kpi"><div class="k">最高连板</div><div class="v">${m.max_lb != null ? m.max_lb + "板" : "-"}</div><div class="muted" style="font-size:10px">高度风向标</div></div>
        </div>
        <div class="muted" style="font-size:12px">${sEsc(sent?.summary || "")}</div>
      </div>
    `;
  }

  function renderDailyActionCard(da) {
    const card = s$("#sseDailyActionCard");
    if (!card || !da) return;
    const buy = da.buy_signal || {};
    const sell = da.sell_signal || {};
    const capCls = da.final_pos_cap_pct <= 20 ? "red" : (da.final_pos_cap_pct >= 45 ? "green" : "yellow");
    card.innerHTML = `
      <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:6px">
        <b style="font-size:14px">⚖ 每日买卖与仓位决策卡 <span class="sse-tag cyan">${sEsc(da.mode_label || "-")}</span></b>
        <span class="muted" style="font-size:12px">箱体位置：<b>${sEsc(da.box_zone || "-")}</b> · 120m生命线：<b>${sEsc(da.m120_status || "-")}</b></span>
      </div>
      <div class="sse-action-grid">
        <div class="sse-action-item ${sEsc(buy.color || "yellow")}">
          <div class="sse-ref-k">① 今日能否买入</div>
          <div class="sse-action-val">${buy.color === "green" ? "🟢" : buy.color === "red" ? "🔴" : "🟡"} ${sEsc(buy.action || "-")}</div>
          <div style="font-size:12px;color:${TC().txt}">${sEsc(buy.trigger || "-")}</div>
        </div>
        <div class="sse-action-item ${sEsc(sell.color || "green")}">
          <div class="sse-ref-k">② 今日是否该卖</div>
          <div class="sse-action-val">${sell.color === "red" ? "🔴" : "🟢"} ${sEsc(sell.action || "-")}</div>
          <div style="font-size:12px;color:${TC().txt}">${sEsc(sell.key_level || "-")}</div>
        </div>
        <div class="sse-action-item ${capCls}">
          <div class="sse-ref-k">③ 今日最终建议仓位上限（已同步雷达/决策）</div>
          <div class="sse-action-val">🚦 ${sEsc(da.final_pos_cap_label || "-")}</div>
          <div style="font-size:12px;color:${TC().txt}">技术面上限 ${da.tech_cap_pct ?? "-"}% ${da.sent_cap_pct != null ? `vs 情绪上限 ${da.sent_cap_pct}%` : ""} · <b>${sEsc(da.cap_limiter || "")}</b></div>
        </div>
      </div>
    `;
  }

  function renderRefereePanel(ref) {
    const panel = s$("#sseRefereePanel");
    if (!panel || !ref) return;
    const lightCls = `light-${sEsc(ref.light || "yellow")}`;
    const sup = ref.support_level || {};
    const prs = ref.pressure_level || {};
    const dosHtml = (ref.dos || []).map(x => `<div>• ${sEsc(x)}</div>`).join("");
    const dontsHtml = (ref.donts || []).map(x => `<div>• ${sEsc(x)}</div>`).join("");
    panel.innerHTML = `
      <div class="sse-ref-card ${lightCls}">
        <div class="sse-ref-k">🚦 综合信号灯 · 建议仓位上限</div>
        <div class="sse-ref-badge">${sEsc(ref.emoji || "🟡")} ${sEsc(ref.title || "-")}</div>
        <div class="sse-ref-cap">建议仓位上限：<b>${sEsc(ref.pos_cap_label || "-")}</b></div>
      </div>
      <div class="sse-ref-card">
        <div class="sse-ref-k">💬 今日大白话结论</div>
        <div class="sse-ref-text">${sEsc(ref.conclusion || "-")}</div>
      </div>
      <div class="sse-ref-card">
        <div class="sse-ref-k">🎯 核心行动价位（只看这 2 组）</div>
        <div class="sse-lvls-2">
          <div class="sse-lvl-row sup">
            <b>🟢 ${sEsc(sup.label || "下方支撑")}：${sup.price ?? "-"}</b>
            <div class="muted" style="font-size:11px">${sEsc(sup.note || "")}</div>
          </div>
          <div class="sse-lvl-row prs">
            <b>🔴 ${sEsc(prs.label || "上方压力")}：${prs.price ?? "-"}</b>
            <div class="muted" style="font-size:11px">${sEsc(prs.note || "")}</div>
          </div>
        </div>
      </div>
      <div class="sse-ref-card">
        <div class="sse-ref-k">🧭 今日行动清单</div>
        <div class="sse-act-box do"><b>✅ 今天该干嘛：</b>${dosHtml}</div>
        <div class="sse-act-box dont"><b>🚫 绝对别干嘛：</b>${dontsHtml}</div>
      </div>
    `;
  }

  function renderThermoPanel(items) {
    const panel = s$("#sseThermoPanel");
    if (!panel) return;
    panel.innerHTML = (items || []).map(it => `
      <div class="sse-thermo-card">
        <div class="sse-thermo-top">
          <span class="sse-thermo-role">${sEsc(it.role)}</span>
          <span class="sse-tag ${sEsc(it.color || "gray")}">${sEsc(it.state)}</span>
        </div>
        <div style="font-size:12px;color:${TC().txt}">${sEsc(it.detail)}</div>
      </div>
    `).join("");
  }

  function renderMatrix(matrix) {
    const rows = (matrix || []).map(r => {
      if (r.empty) {
        return `<tr><td><b>${sEsc(r.label)}</b></td><td colspan="7" class="muted">数据不足</td></tr>`;
      }
      const ms = r.macd_stable || {};
      const mf = r.macd_fast || {};
      const b = r.boll || {};
      const actCls = r.tf === curTf ? "active" : "";
      const p1 = (b.projections && b.projections[0]) ? b.projections[0].mid : null;

      // Bug 3 修复：每行只显示 1 条最高风险优先级主导标签，其余折叠进 Tooltip
      const pt = r.primary_tag || ((r.tags || [])[0] || null);
      const secList = r.secondary_tags || [];
      const tipTxt = secList.length
        ? `次要信号：\n${secList.map(t => "• " + t.text).join("\n")}`
        : "";
      const tagsHtml = pt
        ? `<span class="sse-tag ${sEsc(pt.color || "gray")}" title="${sEsc(tipTxt || pt.text)}">${sEsc(pt.text)}</span>${secList.length ? `<span class="sse-tag-more" title="${sEsc(tipTxt)}">+${secList.length}项</span>` : ""}`
        : `<span class="muted" style="font-size:11px">常态无异常</span>`;

      const cdStr = String(r.zero_countdown || "-");
      const cdUrgent = cdStr.includes("防变盘") || cdStr.includes("临近") || cdStr.includes("已贴");
      const cdHtml = cdUrgent
        ? `<span class="sse-tag orange">${sEsc(cdStr)}</span>`
        : `<span style="font-size:11px">${sEsc(cdStr)}</span>`;

      const decayBadge = (r.box && r.box.support_tests >= 2)
        ? `<br><span class="sse-tag orange">${sEsc(r.box.support_decay)}</span>`
        : "";

      return `<tr class="tf-row ${actCls}" data-tf="${sEsc(r.tf)}">
        <td><b>${sEsc(r.label)}</b><br><span class="muted" style="font-size:10px">${sEsc(r.bar_dt)}</span></td>
        <td class="num"><b>${r.close}</b><br><span class="${pctCls(r.pct)}" style="font-size:11px">${fmtPct(r.pct)}</span></td>
        <td>
          <span class="sse-tag ${sEsc(ms.zero_color || 'gray')}">${sEsc(ms.zero_state)}</span><br>
          <span class="muted" style="font-size:10px">DIF ${ms.dif} · DEA ${ms.dea} · ${ms.norm_dif_atr}ATR</span>
        </td>
        <td>
          <span class="sse-tag ${sEsc(mf.zero_color || 'gray')}">${sEsc(mf.zero_state)}</span><br>
          <span class="muted" style="font-size:10px">DIF ${mf.dif} · DEA ${mf.dea}</span>
        </td>
        <td>
          <span class="sse-tag ${sEsc(b.open_color || 'gray')}">${sEsc(b.open_qual)}</span><br>
          <span class="muted" style="font-size:10px">BBW ${b.bbw_pct}% (分位${b.bbw_pct_rank}%)</span>
        </td>
        <td class="num">
          <span style="font-size:11px">中 <b>${b.mid}</b> (${b.mid_slope >= 0 ? "+" : ""}${b.mid_slope}${p1 != null ? `→${p1}` : ""})</span><br>
          <span class="muted" style="font-size:10px">下 ${b.lower} · 上 ${b.upper}</span>
        </td>
        <td>${cdHtml}<br><span class="muted" style="font-size:10px">量比 ${r.volume?.vol_ratio ?? "-"}x</span></td>
        <td class="sse-tags-cell" title="${sEsc(tipTxt)}">${tagsHtml}${decayBadge}</td>
      </tr>`;
    }).join("");

    s$("#sseMatrixWrap").innerHTML = `<table>
      <thead>
        <tr>
          <th>周期 / 时刻</th>
          <th class="num">收盘 / 涨跌</th>
          <th>稳定版 MACD (主裁判)</th>
          <th>灵敏版 MACD (前哨)</th>
          <th>布林带状态与开口资格</th>
          <th class="num">动态轨位 (中→下1 / 上下)</th>
          <th>零轴倒计时 / 量比</th>
          <th>当前形态与反常信号</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;

    document.querySelectorAll("#sseMatrixWrap tr.tf-row").forEach(tr => {
      tr.onclick = () => {
        curTf = tr.dataset.tf;
        document.querySelectorAll("#sseMatrixWrap tr.tf-row").forEach(x => x.classList.toggle("active", x.dataset.tf === curTf));
        loadKline(curTf);
        renderRightPanel();
      };
    });
  }

  async function loadKline(tf) {
    const rowMeta = (analysisData?.matrix || []).find(x => x.tf === tf) || {};
    s$("#sseMatrixHint").textContent = `当前视图：${rowMeta.label || tf}`;
    s$("#sseChartTitle").textContent = `${rowMeta.label || tf} K线 · BOLL · MA5 · 双参数MACD`;
    const b = rowMeta.boll || {};
    const bx = rowMeta.box || {};
    const projs = (b.projections || []).map(p => `+${p.step}根: 中${p.mid}(下${p.lower}/上${p.upper})`).join(" | ");
    const resStr = (bx.resonances || []).map(r => r.label).join("；");
    s$("#sseProjStrip").innerHTML = `
      <span><b>轨位斜率推演：</b>${sEsc(projs || "-")}</span>
      <span style="margin-left:auto"><b>箱体区间：</b>${bx.box_low ?? "-"} ~ ${bx.box_high ?? "-"} (${bx.box_pos_pct ?? "-"}%)${resStr ? ` · <span style="color:${TC().yellow}">共振: ${sEsc(resStr)}</span>` : ""}</span>
    `;

    try {
      const d = await fetch(`/api/sse/kline/${encodeURIComponent(tf)}?symbol=${encodeURIComponent(curSymbol)}&bars=160`).then(r => r.json());
      if (d.error || d.empty) return;
      klineData = d;
      if (isExpertOpen) {
        drawSseChart(d);
      }
    } catch (e) {}
  }

  function drawSseChart(d) {
    const dom = s$("#sseEcharts");
    if (!dom || typeof echarts === "undefined") return;
    if (!sseChart) sseChart = echarts.init(dom);

    const dates = d.dates || [];
    const ohlc = d.ohlc || [];
    const b = d.boll || {};
    const ms = d.macd_stable || {};
    const mf = d.macd_fast || {};
    const bx = d.box || {};

    const markLines = [];
    if (bx.box_high) markLines.push({yAxis: bx.box_high, name: "箱体上沿", lineStyle: {color: TC().orange, type: "dashed", width: 1}, label: {formatter: `箱顶 ${bx.box_high}`, color: TC().orange, fontSize: 10}});
    if (bx.box_low) markLines.push({yAxis: bx.box_low, name: "箱体下沿", lineStyle: {color: TC().down, type: "dashed", width: 1}, label: {formatter: `箱底 ${bx.box_low}`, color: TC().down, fontSize: 10}});
    (bx.resonances || []).forEach(r => {
      markLines.push({yAxis: r.ref_price, name: r.label, lineStyle: {color: TC().yellow, type: "dotted", width: 1.4}, label: {formatter: `共振 ${r.ref_price}`, color: TC().yellow, fontSize: 10}});
    });

    const markPoints = (d.markers || []).map(mk => ({
      name: mk.label,
      coord: [mk.x, mk.y],
      value: mk.label,
      itemStyle: {color: mk.color || TC().cyan},
      label: {show: true, formatter: mk.label, fontSize: 10, color: "#000", backgroundColor: mk.color || TC().cyan, padding: [2, 4], borderRadius: 3},
    }));

    const startPct = dates.length > 90 ? Math.round((1 - 90 / dates.length) * 100) : 0;

    sseChart.setOption({
      backgroundColor: "transparent",
      animation: false,
      tooltip: {
        trigger: "axis",
        axisPointer: {type: "cross"},
        backgroundColor: TC().tipBg,
        borderColor: TC().axis,
        textStyle: {color: TC().txt, fontSize: 11},
      },
      axisPointer: {link: [{xAxisIndex: "all"}]},
      grid: [
        {left: 56, right: 20, top: 20, height: "49%"},
        {left: 56, right: 20, top: "56%", height: "16%"},
        {left: 56, right: 20, top: "77%", height: "16%"},
      ],
      xAxis: [
        {type: "category", data: dates, boundaryGap: true, axisLine: {lineStyle: {color: TC().axis}}, axisLabel: {show: false}},
        {type: "category", gridIndex: 1, data: dates, boundaryGap: true, axisLine: {lineStyle: {color: TC().axis}}, axisLabel: {show: false}},
        {type: "category", gridIndex: 2, data: dates, boundaryGap: true, axisLine: {lineStyle: {color: TC().axis}}, axisLabel: {color: TC().dim, fontSize: 10}},
      ],
      yAxis: [
        {scale: true, splitArea: {show: false}, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, fontSize: 10}},
        {gridIndex: 1, scale: true, splitNumber: 2, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, fontSize: 10}},
        {gridIndex: 2, scale: true, splitNumber: 2, splitLine: {lineStyle: {color: TC().grid}}, axisLabel: {color: TC().dim, fontSize: 10}},
      ],
      dataZoom: [
        {type: "inside", xAxisIndex: [0, 1, 2], start: startPct, end: 100},
        {type: "slider", xAxisIndex: [0, 1, 2], top: "95%", height: 18, start: startPct, end: 100, borderColor: TC().grid, fillerColor: "rgba(59,130,246,0.18)"},
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: ohlc,
          itemStyle: {color: TC().up, color0: TC().down, borderColor: TC().up, borderColor0: TC().down},
          markLine: {symbol: ["none", "none"], silent: true, data: markLines},
          markPoint: {symbol: "pin", symbolSize: 32, data: markPoints},
        },
        {name: "BOLL上轨", type: "line", data: b.upper, showSymbol: false, lineStyle: {width: 1, type: "dashed", color: TC().yellow}},
        {name: "BOLL中轨", type: "line", data: b.mid, showSymbol: false, lineStyle: {width: 1.4, color: TC().txt}},
        {name: "BOLL下轨", type: "line", data: b.lower, showSymbol: false, lineStyle: {width: 1, type: "dashed", color: TC().cyan}},
        {name: "MA5", type: "line", data: d.ma5, showSymbol: false, lineStyle: {width: 1, color: TC().purple}},
        {
          name: "稳定HIST", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          data: (ms.hist || []).map(v => ({value: v, itemStyle: {color: (v || 0) >= 0 ? TC().up : TC().down}})),
        },
        {name: "稳定DIF", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: ms.dif, showSymbol: false, lineStyle: {width: 1.2, color: TC().yellow}},
        {name: "稳定DEA", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: ms.dea, showSymbol: false, lineStyle: {width: 1.2, color: TC().cyan}},
        {
          name: "灵敏HIST", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
          data: (mf.hist || []).map(v => ({value: v, itemStyle: {color: (v || 0) >= 0 ? TC().up : TC().down}})),
        },
        {name: "灵敏DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: mf.dif, showSymbol: false, lineStyle: {width: 1.2, color: TC().yellow}},
        {name: "灵敏DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: mf.dea, showSymbol: false, lineStyle: {width: 1.2, color: TC().cyan}},
      ],
    }, true);
  }

  function renderRightPanel() {
    const body = s$("#sseRightBody");
    if (!body) return;
    if (!analysisData) {
      body.innerHTML = `<div class="muted">等待状态计算…</div>`;
      return;
    }
    const st = analysisData.strategic || {};
    const rowCur = (analysisData.matrix || []).find(x => x.tf === curTf) || {};
    const sups = (st.supports || []).slice(0, 3);
    const prss = (st.pressures || []).slice(0, 3);
    const bx = rowCur.box || {};
    const sd = rowCur.single_div || {};
    const dd = rowCur.double_div || {};

    body.innerHTML = `
      <div class="sse-kv-grid">
        <div class="sse-kv"><div class="k">多头最高防线</div><div class="v">${sEsc(st.highest_bull_tf || "-")}</div></div>
        <div class="sse-kv"><div class="k">选中周期 (${sEsc(curTf)})</div><div class="v">${sEsc(rowCur.macd_stable?.zero_state || "-")}</div></div>
        <div class="sse-kv"><div class="k">单底背离(绿柱堆)</div><div class="v">${sEsc(sd.status || "无")}${sd.ratio != null ? ` (${sd.ratio})` : ""}</div></div>
        <div class="sse-kv"><div class="k">双底背离(快慢线)</div><div class="v">${dd["成立"] ? "✅ 成立" : "无"}</div></div>
      </div>
      <div class="sse-lvl">
        <b>📦 当前周期结构 (${sEsc(curTf)})：</b>MA5 ${rowCur.ma5 ?? "-"} (${sEsc(rowCur.ma5_state || "-")}) ·
        箱体 ${bx.box_low ?? "-"}~${bx.box_high ?? "-"} · ${bx.in_safety_cushion ? '<span class="pos">处于低吸安全垫区</span>' : (bx.near_box_top ? '<span style="color:${TC().yellow}">逼近箱体上沿分歧区</span>' : '箱体中轴震荡')} ·
        ${sEsc(bx.support_decay || "-")}
      </div>
      <div class="muted" style="margin:8px 0 4px">🟢 动态支撑锚（按距离近→远）</div>
      ${sups.map(x => `<div class="sse-lvl"><b>${sEsc(x.name)}</b>：${x.price} <span class="muted">(斜率 ${x.slope >= 0 ? "+" : ""}${x.slope}${x.resonant ? " · 共振" : ""}${x.decay ? ` · ${sEsc(x.decay)}` : ""})</span></div>`).join("") || '<div class="muted">暂无</div>'}
      <div class="muted" style="margin:8px 0 4px">🔴 动态压力锚（按距离近→远）</div>
      ${prss.map(x => `<div class="sse-lvl"><b>${sEsc(x.name)}</b>：${x.price} <span class="muted">(斜率 ${x.slope >= 0 ? "+" : ""}${x.slope}${x.resonant ? " · 共振" : ""})</span></div>`).join("") || '<div class="muted">暂无</div>'}
    `;
  }

  function renderDailyReportCard() {
    const sel = s$("#sseDailyRepSel");
    const schedEl = s$("#sseDailySchedHint");
    const body = s$("#sseDailyRepBody");
    if (!body) return;

    const sched = analysisData?.scheduler || {};
    if (schedEl) {
      schedEl.textContent = `16:00 调度：${sched.backend || "Asia/Shanghai 16:00"} · 今日(${(sched.now_beijing || "").slice(0, 10)})${sched.today_is_trading_day ? "交易日" : "非交易日"} · ${sched.today_daily_report_saved ? "✅ 今日16:00已存档" : "⏳ 待收盘/手动生成"}`;
    }
    if (sel) {
      const opts = (reportsList || []).map(r =>
        `<option value="${r.id}" ${currentReport && currentReport.id === r.id ? "selected" : ""}>${sEsc(r.trade_date)} · ${r.report_type === "daily_1600" ? "16:00自动" : "手动"} (${sEsc(r.source)})</option>`
      ).join("");
      sel.innerHTML = opts || '<option value="">暂无历史存档</option>';
      sel.onchange = async () => {
        if (!sel.value) return;
        const r = await fetch(`/api/sse/reports/${sel.value}`).then(x => x.json());
        if (!r.error) { currentReport = r; body.innerHTML = renderFormattedReport(r.report_md); }
      };
    }
    body.innerHTML = currentReport
      ? renderFormattedReport(currentReport.report_md)
      : `<div class="muted" style="padding:10px 0">暂无存档复盘报告。点击右上角「⚡ 立即生成当前盘面分析」即可生成今日 5 板块解构，或等待交易日 16:00 自动触发。</div>`;
  }

  function renderFormattedReport(md) {
    if (!md) return "";
    const metaBar = currentReport
      ? `<div class="muted" style="font-size:11px;margin-bottom:6px">📅 ${sEsc(currentReport.trade_date)} · 来源 ${sEsc(currentReport.source)} · 生成于 ${sEsc(currentReport.created_at)}</div>`
      : "";
    return `${metaBar}<div class="sse-report-md">${sEsc(md)}</div>`;
  }

  async function loadReportsList() {
    try {
      const d = await fetch(`/api/sse/reports?symbol=${encodeURIComponent(curSymbol)}`).then(r => r.json());
      reportsList = d.items || [];
      currentReport = d.latest || null;
      renderDailyReportCard();
    } catch (e) {}
  }

  async function triggerManualReport() {
    const btn = s$("#sseDailyBtnGen");
    if (btn) { btn.disabled = true; btn.textContent = "生成中…"; }
    try {
      const d = await fetch("/api/sse/reports/generate", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({symbol: curSymbol, refresh: false}),
      }).then(r => r.json());
      if (d.error) {
        alert("生成失败：" + d.error);
        return;
      }
      reportsList = d.items || reportsList;
      currentReport = d.report || currentReport;
      renderDailyReportCard();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "⚡ 立即生成当前盘面分析"; }
    }
  }

  function exportSnapshotJson() {
    if (!analysisData || !analysisData.snapshot) return;
    const txt = JSON.stringify(analysisData.snapshot, null, 2);
    const blob = new Blob([txt], {type: "application/json"});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `sse_mtf_${curSymbol}_${analysisData.strategic?.trade_date || "snap"}.json`;
    a.click();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).catch(() => {});
    }
  }

  function buildLinkBarHtml(data) {
    const ref = data?.referee || {};
    const da = data?.daily_action || {};
    const sent = data?.sentiment_meter || {};
    const sup = ref.support_level || {};
    const prs = ref.pressure_level || {};
    const buyAct = (da.buy_signal || {}).action || "-";
    const sellAct = (da.sell_signal || {}).action || "-";
    const sentStr = sent.available ? ` + 情绪${sent.emoji || ""}${sent.label}` : "";
    return `
      <div>
        <b>📈 上证多周期双门禁：</b>
        <span style="font-weight:700">${sEsc(ref.emoji || "🟡")} ${sEsc(ref.title || "-")} (${sEsc(ref.pos_cap_label || "-")})</span>
        <span style="margin-left:6px">${sEsc(sentStr)} · <b>买:${sEsc(buyAct)} / 卖:${sEsc(sellAct)}</b></span>
        <span class="muted" style="margin-left:8px">(${sEsc(String(data?.price ?? "-"))} · 支撑 <b>${sup.price ?? "-"}</b> / 压力 <b>${prs.price ?? "-"}</b>)</span>
      </div>
      <span style="color:${TC().blue};font-weight:600">查看裁判详单 →</span>
    `;
  }

  function renderCrossTabLinkBars() {
    if (!refereeCache || !refereeCache.referee) return;
    const lightCls = `light-${sEsc(refereeCache.referee.light || "yellow")}`;
    const html = buildLinkBarHtml(refereeCache);

    const macroBox = s$("#rMacroBox");
    if (macroBox && macroBox.parentElement) {
      let el = s$("#sseLinkRadar");
      if (!el) {
        el = document.createElement("div");
        el.id = "sseLinkRadar";
        el.onclick = () => window.switchTab("sse");
        macroBox.parentElement.insertBefore(el, macroBox.nextSibling);
      }
      el.className = `sse-link-bar ${lightCls}`;
      el.innerHTML = html;
    }

    const ctlCard = s$("#main .ctl-card");
    if (ctlCard && ctlCard.parentElement) {
      let el2 = s$("#sseLinkDecision");
      if (!el2) {
        el2 = document.createElement("div");
        el2.id = "sseLinkDecision";
        el2.onclick = () => window.switchTab("sse");
        ctlCard.parentElement.insertBefore(el2, ctlCard.nextSibling);
      }
      el2.className = `sse-link-bar ${lightCls}`;
      el2.innerHTML = html;
    }
  }

  async function ensureCrossTabReferee() {
    if (refereeCache) {
      renderCrossTabLinkBars();
      return;
    }
    try {
      const d = await fetch("/api/sse/referee?symbol=000001.SH").then(r => r.json());
      if (d && d.referee) {
        refereeCache = d;
        renderCrossTabLinkBars();
      }
    } catch (e) {}
  }

  // 零侵入包装 window.switchTab：在不修改 radar.js 的前提下挂载第 1 个顶栏页面，并在雷达/决策页同步注入技术门禁条
  const _origSwitchTab = typeof window.switchTab === "function" ? window.switchTab : null;
  window.switchTab = function switchTab(tab) {
    const tSse = s$("#tabSse"), tRad = s$("#tabRadar"), tDec = s$("#tabDecision");
    const vSse = s$("#viewSse"), vRad = s$("#viewRadar"), wDec = s$("#wrap"), bHist = s$("#btnHist");
    if (tab === "sse") {
      try { localStorage.setItem("heat_active_tab", "sse"); } catch (e) {}
      if (tSse) tSse.classList.add("active");
      if (tRad) tRad.classList.remove("active");
      if (tDec) tDec.classList.remove("active");
      if (vSse) vSse.style.display = "block";
      if (vRad) vRad.style.display = "none";
      if (wDec) wDec.style.display = "none";
      if (bHist) bHist.style.display = "none";
      renderScaffold();
      if (!sseInited) {
        sseInited = true;
        loadAnalyze(false);
        loadReportsList();
      }
      if (isExpertOpen) {
        setTimeout(() => { if (sseChart) sseChart.resize(); }, 50);
      }
    } else {
      if (tSse) tSse.classList.remove("active");
      if (vSse) vSse.style.display = "none";
      if (_origSwitchTab) _origSwitchTab(tab);
      ensureCrossTabReferee();
    }
  };

  window.addEventListener("resize", () => { if (sseChart && isExpertOpen) sseChart.resize(); });
  window.addEventListener("DOMContentLoaded", () => {
    const tSse = s$("#tabSse");
    if (tSse) tSse.onclick = () => window.switchTab("sse");
    ensureCrossTabReferee();
  });
})();
