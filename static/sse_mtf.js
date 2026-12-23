/* 上证指数多周期·极简版前端
   表面仅展示：买卖建议 + 上证日K布林线（上）+ 30分钟/120分钟布林线（下）
   其余8周期MACD/背离/情绪/复盘逻辑全部保留在后台运行，零侵入其他板块 */
(() => {
  const s$ = sel => document.querySelector(sel);
  const sEsc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";

  let sseInited = false;
  let curSymbol = "000001.SH";
  let analysisData = null;
  let refereeCache = null;

  let chart1D = null;
  let chart30m = null;
  let chart120m = null;
  let klineCache = {"1D": null, "30m": null, "120m": null};

  function injectSimpleStyles() {
    if (s$("#sseSimpleStyle")) return;
    const st = document.createElement("style");
    st.id = "sseSimpleStyle";
    st.textContent = `
      .sse-simple-grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:12px; }
      @media (max-width: 980px) { .sse-simple-grid { grid-template-columns:1fr; } }
      .sse-boll-card { margin:0; }
      .sse-boll-head { display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:6px; }
      .sse-boll-vals { display:flex; gap:10px; font-size:12px; font-variant-numeric:tabular-nums; flex-wrap:wrap; }
      .sse-boll-up { color:#f59e0b; }
      .sse-boll-mid { color:#e2e8f0; }
      .sse-boll-lo { color:#38bdf8; }
      .sse-boll-canvas-lg { width:100%; height:340px; }
      .sse-boll-canvas-sm { width:100%; height:270px; }
    `;
    document.head.appendChild(st);
  }

  function renderScaffold() {
    const root = s$("#viewSse");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    injectSimpleStyles();
    root.innerHTML = `
      <!-- 顶部简洁指数与刷新栏 -->
      <div class="sse-card sse-top" style="padding:10px 14px">
        <div class="sse-brand" style="flex-wrap:wrap">
          <span style="font-size:15px;font-weight:700">📈 上证多周期</span>
          <select id="sseSymbolSel" style="width:auto;padding:4px 8px;font-size:12px">
            <option value="000001.SH">上证指数 (000001.SH)</option>
            <option value="399001.SZ">深证成指 (399001.SZ)</option>
            <option value="399006.SZ">创业板指 (399006.SZ)</option>
            <option value="000300.SH">沪深300 (000300.SH)</option>
            <option value="000852.SH">中证1000 (000852.SH)</option>
          </select>
          <span id="ssePrice" class="sse-price">-</span>
          <span id="ssePct" class="sse-pct">-</span>
          <span id="sseSourceMeta" class="muted" style="font-size:11px"></span>
        </div>
        <div class="sse-ctl">
          <button id="sseBtnRefresh">🔄 刷新</button>
        </div>
      </div>

      <!-- 一、核心买卖建议卡（能买 / 不能买） -->
      <div class="sse-card" id="sseDailyActionCard">
        <div class="muted">加载买卖建议中…</div>
      </div>

      <!-- 二、上方：上证日K + 布林线 -->
      <div class="sse-card sse-boll-card" style="margin-top:12px">
        <div class="sse-boll-head">
          <b style="font-size:14px">📊 日K + 布林线 (BOLL)</b>
          <div id="sseBollVal1D" class="sse-boll-vals muted">加载中…</div>
        </div>
        <div id="sseChart1D" class="sse-boll-canvas-lg"></div>
      </div>

      <!-- 三、下方：30分钟 & 120分钟布林线并排 -->
      <div class="sse-simple-grid">
        <div class="sse-card sse-boll-card">
          <div class="sse-boll-head">
            <b style="font-size:14px">⏱ 30分钟 · 布林线</b>
            <div id="sseBollVal30m" class="sse-boll-vals muted">加载中…</div>
          </div>
          <div id="sseChart30m" class="sse-boll-canvas-sm"></div>
        </div>
        <div class="sse-card sse-boll-card">
          <div class="sse-boll-head">
            <b style="font-size:14px">⏱ 120分钟 · 布林线</b>
            <div id="sseBollVal120m" class="sse-boll-vals muted">加载中…</div>
          </div>
          <div id="sseChart120m" class="sse-boll-canvas-sm"></div>
        </div>
      </div>
    `;

    s$("#sseSymbolSel").onchange = () => {
      curSymbol = s$("#sseSymbolSel").value;
      loadAnalyze(false);
    };
    s$("#sseBtnRefresh").onclick = () => loadAnalyze(true);
  }

  async function loadAnalyze(refresh = false) {
    const btn = s$("#sseBtnRefresh");
    if (btn) { btn.disabled = true; btn.textContent = "计算中…"; }
    try {
      const url = `/api/sse/analyze?symbol=${encodeURIComponent(curSymbol)}${refresh ? "&refresh=1" : ""}`;
      const d = await fetch(url).then(r => r.json());
      if (d.error) {
        if (s$("#sseDailyActionCard")) {
          s$("#sseDailyActionCard").innerHTML = `<div class="muted">加载失败：${sEsc(d.error)}</div>`;
        }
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
      renderTopBar(d.strategic);
      renderDailyActionCard(d.daily_action, d.referee);
      renderCrossTabLinkBars();
      await Promise.all([
        loadBollChart("1D", 140),
        loadBollChart("30m", 120),
        loadBollChart("120m", 120),
      ]);
    } catch (e) {
      if (s$("#sseDailyActionCard")) {
        s$("#sseDailyActionCard").innerHTML = `<div class="muted">请求异常：${sEsc(String(e))}</div>`;
      }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🔄 刷新"; }
    }
  }

  function renderTopBar(st) {
    if (!st) return;
    if (s$("#ssePrice")) {
      s$("#ssePrice").textContent = st.price ?? "-";
      s$("#ssePrice").className = `sse-price ${pctCls(st.pct)}`;
    }
    if (s$("#ssePct")) {
      s$("#ssePct").textContent = fmtPct(st.pct);
      s$("#ssePct").className = `sse-pct ${pctCls(st.pct)}`;
    }
    if (s$("#sseSourceMeta")) {
      s$("#sseSourceMeta").textContent = `${st.name} · 截至 ${st.trade_date} (${st.fetched_at})`;
    }
  }

  function renderDailyActionCard(da, ref) {
    const card = s$("#sseDailyActionCard");
    if (!card || !da) return;
    const buy = da.buy_signal || {};
    const sell = da.sell_signal || {};
    const capCls = da.final_pos_cap_pct <= 20 ? "red" : (da.final_pos_cap_pct >= 45 ? "green" : "yellow");
    const conclusion = ref?.conclusion ? `<div class="muted" style="font-size:12px;margin-top:8px">${sEsc(ref.conclusion)}</div>` : "";
    card.innerHTML = `
      <div class="sse-action-grid" style="margin-top:0">
        <div class="sse-action-item ${sEsc(buy.color || "yellow")}">
          <div class="sse-ref-k">① 今日能否买入</div>
          <div class="sse-action-val">${buy.color === "green" ? "🟢" : buy.color === "red" ? "🔴" : "🟡"} ${sEsc(buy.action || "-")}</div>
          <div style="font-size:12px;color:#cbd5e1">${sEsc(buy.trigger || "-")}</div>
        </div>
        <div class="sse-action-item ${sEsc(sell.color || "green")}">
          <div class="sse-ref-k">② 今日是否该卖</div>
          <div class="sse-action-val">${sell.color === "red" ? "🔴" : "🟢"} ${sEsc(sell.action || "-")}</div>
          <div style="font-size:12px;color:#cbd5e1">${sEsc(sell.key_level || "-")}</div>
        </div>
        <div class="sse-action-item ${capCls}">
          <div class="sse-ref-k">③ 建议仓位上限</div>
          <div class="sse-action-val">🚦 ${sEsc(da.final_pos_cap_label || "-")}</div>
          <div style="font-size:12px;color:#cbd5e1">${sEsc(ref?.title || da.mode_label || "")}</div>
        </div>
      </div>
      ${conclusion}
    `;
  }

  async function loadBollChart(tf, bars) {
    try {
      const d = await fetch(`/api/sse/kline/${encodeURIComponent(tf)}?symbol=${encodeURIComponent(curSymbol)}&bars=${bars}`).then(r => r.json());
      if (d.error || d.empty) return;
      klineCache[tf] = d;
      drawBollChart(tf, d);
    } catch (e) {}
  }

  function lastValid(arr) {
    if (!Array.isArray(arr)) return null;
    for (let i = arr.length - 1; i >= 0; i--) {
      if (arr[i] != null && !Number.isNaN(Number(arr[i]))) return Number(arr[i]).toFixed(2);
    }
    return null;
  }

  function drawBollChart(tf, d) {
    if (typeof echarts === "undefined") return;
    const domId = tf === "1D" ? "#sseChart1D" : (tf === "30m" ? "#sseChart30m" : "#sseChart120m");
    const valId = tf === "1D" ? "#sseBollVal1D" : (tf === "30m" ? "#sseBollVal30m" : "#sseBollVal120m");
    const dom = s$(domId);
    if (!dom) return;

    const b = d.boll || {};
    const upV = lastValid(b.upper);
    const midV = lastValid(b.mid);
    const loV = lastValid(b.lower);
    const valEl = s$(valId);
    if (valEl) {
      valEl.innerHTML = `
        <span class="sse-boll-up">上轨 <b>${upV ?? "-"}</b></span>
        <span class="sse-boll-mid">中轨 <b>${midV ?? "-"}</b></span>
        <span class="sse-boll-lo">下轨 <b>${loV ?? "-"}</b></span>
      `;
    }

    let inst = tf === "1D" ? chart1D : (tf === "30m" ? chart30m : chart120m);
    if (!inst) {
      inst = echarts.init(dom);
      if (tf === "1D") chart1D = inst;
      else if (tf === "30m") chart30m = inst;
      else chart120m = inst;
    }

    const dates = d.dates || [];
    const ohlc = d.ohlc || [];
    const bx = d.box || {};
    const showBars = tf === "1D" ? 80 : 60;
    const startPct = dates.length > showBars ? Math.round((1 - showBars / dates.length) * 100) : 0;

    // 保留原有的箱顶/箱底/共振支撑压力线 + 底分型/顶分型/放量站稳中轨标注（完全复用后端监测数据）
    const markLines = [];
    if (bx.box_high) markLines.push({yAxis: bx.box_high, name: "箱体上沿", lineStyle: {color: "#f97316", type: "dashed", width: 1}, label: {formatter: `箱顶 ${bx.box_high}`, color: "#fdba74", fontSize: 10}});
    if (bx.box_low) markLines.push({yAxis: bx.box_low, name: "箱体下沿", lineStyle: {color: "#22c55e", type: "dashed", width: 1}, label: {formatter: `箱底 ${bx.box_low}`, color: "#86efac", fontSize: 10}});
    (bx.resonances || []).forEach(r => {
      markLines.push({yAxis: r.ref_price, name: r.label, lineStyle: {color: "#eab308", type: "dotted", width: 1.4}, label: {formatter: `共振 ${r.ref_price}`, color: "#fde047", fontSize: 10}});
    });

    const markPoints = (d.markers || []).map(mk => ({
      name: mk.label,
      coord: [mk.x, mk.y],
      value: mk.label,
      itemStyle: {color: mk.color || "#22d3ee"},
      label: {show: true, formatter: mk.label, fontSize: 10, color: "#000", backgroundColor: mk.color || "#22d3ee", padding: [2, 4], borderRadius: 3},
    }));

    inst.setOption({
      backgroundColor: "transparent",
      animation: false,
      tooltip: {
        trigger: "axis",
        axisPointer: {type: "cross"},
        backgroundColor: "rgba(18,24,33,0.94)",
        borderColor: "#334155",
        textStyle: {color: "#e2e8f0", fontSize: 11},
      },
      grid: {left: 54, right: 16, top: 20, bottom: 30},
      xAxis: {
        type: "category",
        data: dates,
        boundaryGap: true,
        axisLine: {lineStyle: {color: "#334155"}},
        axisLabel: {color: "#8b96a5", fontSize: 10},
      },
      yAxis: {
        scale: true,
        splitArea: {show: false},
        splitLine: {lineStyle: {color: "#1e2633"}},
        axisLabel: {color: "#8b96a5", fontSize: 10},
      },
      dataZoom: [
        {type: "inside", start: startPct, end: 100},
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: ohlc,
          itemStyle: {color: "#ef4444", color0: "#22c55e", borderColor: "#ef4444", borderColor0: "#22c55e"},
          markLine: {symbol: ["none", "none"], silent: true, data: markLines},
          markPoint: {symbol: "pin", symbolSize: 30, data: markPoints},
        },
        {name: "BOLL上轨", type: "line", data: b.upper, showSymbol: false, lineStyle: {width: 1.2, type: "dashed", color: "#f59e0b"}},
        {name: "BOLL中轨", type: "line", data: b.mid, showSymbol: false, lineStyle: {width: 1.6, color: "#e2e8f0"}},
        {name: "BOLL下轨", type: "line", data: b.lower, showSymbol: false, lineStyle: {width: 1.2, type: "dashed", color: "#38bdf8"}},
      ],
    }, true);
  }

  function resizeAllCharts() {
    [chart1D, chart30m, chart120m].forEach(c => {
      try { c && c.resize(); } catch (e) {}
    });
  }

  /* 以下跨页签门禁条与 tab 挂载逻辑保持不变，确保选股雷达/买入决策零影响 */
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
      <span style="color:#60a5fa;font-weight:600">查看裁判详单 →</span>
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
      } else {
        setTimeout(() => {
          ["1D", "30m", "120m"].forEach(tf => { if (klineCache[tf]) drawBollChart(tf, klineCache[tf]); });
          resizeAllCharts();
        }, 40);
      }
    } else {
      if (tSse) tSse.classList.remove("active");
      if (vSse) vSse.style.display = "none";
      if (_origSwitchTab) _origSwitchTab(tab);
      ensureCrossTabReferee();
    }
  };

  window.addEventListener("resize", resizeAllCharts);
  window.addEventListener("DOMContentLoaded", () => {
    const tSse = s$("#tabSse");
    if (tSse) tSse.onclick = () => window.switchTab("sse");
    ensureCrossTabReferee();
  });
})();
