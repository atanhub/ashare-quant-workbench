/* 独立外挂模块：在「买入决策」K线图上零侵入叠加 520 战法 MA20、B/S 买卖点、分时参考线与 1 行诊断条
 * 严格遵循协作边界：
 * - 不修改 index.html / radar.js / engine.py 的原有逻辑；
 * - 520 战法为主裁（定买卖），原有雷达安检与分时资金仅作仓位与排雷参考，不做串联否决。
 */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  let enabled = localStorage.getItem("s520_ov_on") !== "0";
  const cache = new Map(); // code -> {ts, data}
  let lastFlow = null;
  let lastLive = null;
  let activeReqId = 0;
  let wantAuto1DCode = null;
  const HEART_PATH = "path://M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z";

  function injectStyles() {
    if ($("#s520OvStyle")) return;
    const st = document.createElement("style");
    st.id = "s520OvStyle";
    st.textContent = `
      .s520ov-bar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; padding:6px 10px; margin:6px 0 6px 0; border-radius:7px; font-size:12px; line-height:1.35; border:1px solid var(--line); background:var(--panel2); color:var(--txt); }
      .s520ov-bar.green { border-color:var(--ok-bd); background:var(--ok-bg); }
      .s520ov-bar.yellow { border-color:var(--warn-bd); background:var(--warn-bg); }
      .s520ov-bar.red { border-color:var(--bad-bd); background:var(--bad-bg); }
      .s520ov-left { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
      .s520ov-head { font-weight:700; color:var(--txt); }
      .s520ov-detail { font-size:11px; color:var(--dim); }
      .s520ov-note { font-size:10px; color:var(--dim); opacity:.9; }
      .s520ov-right { display:flex; align-items:center; gap:6px; }
      .s520ov-pill-on { background:var(--info-bg) !important; color:var(--info-fg) !important; border-color:var(--info-bd) !important; }
    `;
    document.head.appendChild(st);
  }

  function ensureControls() {
    injectStyles();
    const left = $(".rt-pro-left");
    const chDom = $("#chRtMain");
    if (!left || !chDom) return null;

    // 1) 在日K/分时/主力资金按钮栏追加 1 个开关按钮
    const pills = left.querySelector(".rt-pro-head .rt-pills");
    if (pills && !pills.querySelector("#btnS520OvTog")) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.id = "btnS520OvTog";
      btn.className = "rt-pill" + (enabled ? " s520ov-pill-on" : "");
      btn.title = "开关 520 战法 MA20、推荐买卖点与分时参考线叠加（不影响原图）";
      btn.textContent = enabled ? "🎯 520叠加:开" : "🎯 520叠加:关";
      btn.onclick = () => {
        enabled = !enabled;
        localStorage.setItem("s520_ov_on", enabled ? "1" : "0");
        btn.classList.toggle("s520ov-pill-on", enabled);
        btn.textContent = enabled ? "🎯 520叠加:开" : "🎯 520叠加:关";
        const bar = $("#s520OvBar");
        if (bar) bar.style.display = enabled ? "flex" : "none";
        if (lastFlow && typeof _origRender === "function") {
          _origRender(lastFlow, lastLive);
          if (enabled) applyForCurrent(lastFlow, lastLive);
        }
      };
      pills.appendChild(btn);
    }

    // 2) 在 K 线图正上方插入 1 行 520 诊断条
    let bar = left.querySelector("#s520OvBar");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "s520OvBar";
      bar.className = "s520ov-bar";
      bar.style.display = enabled ? "flex" : "none";
      chDom.parentNode.insertBefore(bar, chDom);
    } else {
      bar.style.display = enabled ? "flex" : "none";
    }
    return bar;
  }

  function renderBar(data) {
    const bar = $("#s520OvBar");
    if (!bar) return;
    if (!enabled || !data || !data.available) {
      bar.style.display = "none";
      return;
    }
    const v = data.verdict || {};
    const cls = ["green", "yellow", "red"].includes(v.color) ? v.color : "";
    bar.className = `s520ov-bar ${cls}`;
    bar.style.display = "flex";
    const curPeriod = (lastFlow && lastFlow.kline && lastFlow.kline.period) || "";
    const to1DBtn = (curPeriod && curPeriod !== "1D")
      ? `<button type="button" class="r-btn-xs go" id="s520OvTo1D" title="切换到日K即可看到红心/黄心/绿心标注">切到日K看❤/💛/💚</button>`
      : "";
    const actBtn = v.has_pos
      ? `<button type="button" class="r-btn-xs go" id="s520OvGoPos">去持仓查看</button>`
      : `<button type="button" class="r-btn-xs add" id="s520OvQuickBuy">+ 记录买入</button>`;
    bar.innerHTML = `
      <div class="s520ov-left">
        <span class="s520ov-head">${esc(v.headline || "🎯 520 诊断")}</span>
        <span class="s520ov-detail">${esc(v.detail || "")}</span>
        <span class="s520ov-note">｜❤520买点 💛深V共振 💚卖点 · 以520为准</span>
      </div>
      <div class="s520ov-right">${to1DBtn}${actBtn}</div>
    `;
    const b1d = bar.querySelector("#s520OvTo1D");
    if (b1d) b1d.onclick = () => {
      const p1d = document.querySelector('.rt-pro-left .rt-pill[data-rtp="1D"]');
      if (p1d) p1d.click();
    };
    const goBtn = bar.querySelector("#s520OvGoPos");
    if (goBtn) goBtn.onclick = () => window.switchTab && window.switchTab("pos");
    const buyBtn = bar.querySelector("#s520OvQuickBuy");
    if (buyBtn && data.quick_buy) {
      buyBtn.onclick = async () => {
        buyBtn.disabled = true;
        buyBtn.textContent = "保存中…";
        try {
          const resp = await fetch("/api/s520/positions", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify(data.quick_buy),
          });
          const res = await resp.json().catch(() => ({}));
          if (!resp.ok || res.error) {
            alert(res.error || `记录失败 HTTP ${resp.status}`);
            buyBtn.disabled = false;
            buyBtn.textContent = "+ 记录买入";
            return;
          }
          cache.delete(data.code);
          if (window._posRefresh) window._posRefresh();
          if (window._posToast) {
            window._posToast("已加入「💼 我的持仓」", `${data.quick_buy.name}(${data.quick_buy.code}) 买入价 ${data.quick_buy.buy_price}`, true);
          }
          if (lastFlow) applyForCurrent(lastFlow, lastLive);
        } catch (e) {
          alert("记录持仓异常");
          buyBtn.disabled = false;
          buyBtn.textContent = "+ 记录买入";
        }
      };
    }
  }

  function applyChartOverlay(flowRes, data) {
    if (!enabled || !data || !data.available || typeof echarts === "undefined") return;
    const dom = $("#chRtMain");
    if (!dom) return;
    const ch = echarts.getInstanceByDom(dom);
    if (!ch) return;
    const T = window.TC();
    const isLight = document.documentElement.dataset.theme === "light";

    const k = (flowRes && flowRes.kline) || {};
    const period = k.period;
    const dates = k.dates || [];
    if (!dates.length) return;

    const opt = ch.getOption();
    if (!opt || !Array.isArray(opt.series)) return;

    // 清除此前由本外挂添加的图层，保留原图所有 series 完好无损
    const kept = opt.series.filter(s => !String(s.id || "").startsWith("s520ov_"));
    const refs = data.refs || {};
    const curPx = Number(refs.price || 0);
    const lines = [];

    const addLine = (val, text, color, type = "dashed", pos = "insideStartTop") => {
      if (val == null || isNaN(Number(val))) return;
      const v = Number(val);
      // 分时/5分图过滤掉偏离现价 >15% 的线，防止把分时曲线压扁
      if (period !== "1D" && curPx > 0 && Math.abs(v / curPx - 1) > 0.15) return;
      lines.push({
        yAxis: v,
        lineStyle: {color, type, width: 1.1},
        label: {formatter: `${text} ${v}`, color, fontSize: 10, position: pos},
      });
    };

    if (period === "1D") {
      // 1) 补画 MA20 线（青色，区分原有黄 MA5 / 紫 MA10）
      const m20Map = data.ma20_map || {};
      const m20Arr = dates.map(d => (m20Map[d] != null ? m20Map[d] : null));
      kept.push({
        id: "s520ov_ma20",
        name: "MA20(520)",
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: m20Arr,
        showSymbol: false,
        lineStyle: {width: 1.35, color: T.cyan},
      });

      // 2) 画 520 历史/当日 红心(520买入) / 黄心(深V共振) / 绿心(卖出) 信号点
      const dateSet = new Map();
      dates.forEach((d, i) => dateSet.set(d, i));
      const bPts = [];
      const vPts = [];
      const sPts = [];
      (data.signals || []).forEach(sig => {
        if (!dateSet.has(sig.date)) return;
        const idx = dateSet.get(sig.date);
        const pt = {
          name: sig.label,
          value: [idx, sig.price],
          tip: sig.tip,
        };
        if (sig.side === "B") {
          if (sig.color === "yellow" || sig.label === "深V") vPts.push(pt);
          else bPts.push(pt);
        } else {
          sPts.push(pt);
        }
      });
      if (bPts.length) {
        kept.push({
          id: "s520ov_sig_b",
          name: "520买入(红心)",
          type: "scatter",
          xAxisIndex: 0,
          yAxisIndex: 0,
          symbol: HEART_PATH,
          symbolSize: 16,
          symbolOffset: [0, 12],
          itemStyle: {color: T.up, borderColor: isLight ? "#ffffff" : "#fecaca", borderWidth: 0.8},
          label: {show: true, position: "bottom", distance: 2, formatter: p => p.data.name, color: T.badFg, fontSize: 10, fontWeight: 700},
          tooltip: {formatter: p => `❤️ ${p.data.tip || "推荐买点"}`},
          data: bPts,
          z: 15,
        });
      }
      if (vPts.length) {
        kept.push({
          id: "s520ov_sig_v",
          name: "深V共振(黄心)",
          type: "scatter",
          xAxisIndex: 0,
          yAxisIndex: 0,
          symbol: HEART_PATH,
          symbolSize: 16,
          symbolOffset: [0, 12],
          itemStyle: {color: isLight ? "#eab308" : "#facc15", borderColor: isLight ? "#a16207" : "#fef9c3", borderWidth: 0.8},
          label: {show: true, position: "bottom", distance: 2, formatter: p => p.data.name, color: T.warnFg, fontSize: 10, fontWeight: 700},
          tooltip: {formatter: p => `💛 ${p.data.tip || "深V共振"}`},
          data: vPts,
          z: 16,
        });
      }
      if (sPts.length) {
        kept.push({
          id: "s520ov_sig_s",
          name: "520卖出(绿心)",
          type: "scatter",
          xAxisIndex: 0,
          yAxisIndex: 0,
          symbol: HEART_PATH,
          symbolSize: 16,
          symbolOffset: [0, -12],
          itemStyle: {color: T.down, borderColor: isLight ? "#ffffff" : "#bbf7d0", borderWidth: 0.8},
          label: {show: true, position: "top", distance: 2, formatter: p => p.data.name, color: T.okFg, fontSize: 10, fontWeight: 700},
          tooltip: {formatter: p => `💚 ${p.data.tip || "推荐卖点"}`},
          data: sPts,
          z: 15,
        });
      }

      // 3) 日K 水平线（持仓线或今日买点止损/目标线）
      if (refs.buy_price) addLine(refs.buy_price, "成本", isLight ? "#475569" : "#f8fafc", "dotted");
      if (refs.stop_price && (data.has_pos || refs.target_price)) addLine(refs.stop_price, "止损", T.up, "dashed");
      if (refs.target_price) addLine(refs.target_price, "止盈", T.down, "dashed");
    } else if (period === "1m" || period === "5m") {
      // 分时/5分：仅画关键价格参考虚线
      addLine(refs.ma5, "MA5", T.yellow, "dotted");
      addLine(refs.ma20, "MA20", T.cyan, "dashed");
      if (refs.buy_price) addLine(refs.buy_price, "成本", isLight ? "#475569" : "#f8fafc", "dotted");
      if (refs.stop_price) addLine(refs.stop_price, "止损", T.up, "dashed");
      if (refs.target_price) addLine(refs.target_price, "止盈", T.down, "dashed");
    }

    if (lines.length) {
      kept.push({
        id: "s520ov_refs",
        name: "520参考线",
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: [],
        silent: true,
        tooltip: {show: false},
        markLine: {symbol: "none", silent: true, data: lines},
        z: 5,
      });
    }

    ch.setOption({series: kept}, {replaceMerge: ["series"]});
  }

  async function applyForCurrent(flowRes, liveData) {
    const code = String((liveData && liveData.code) || (flowRes && flowRes.code) || "").trim().slice(0, 6);
    const bar = ensureControls();
    if (!/^(00|30|60|68)\d{4}$/.test(code)) {
      if (bar) bar.style.display = "none";
      const btn = $("#btnS520OvTog");
      if (btn) btn.style.display = "none";
      return;
    }
    const btn = $("#btnS520OvTog");
    if (btn) btn.style.display = "";
    if (!enabled) return;

    const reqId = ++activeReqId;
    const hit = cache.get(code);
    if (hit && (Date.now() - hit.ts) < 20000) {
      renderBar(hit.data);
      applyChartOverlay(flowRes, hit.data);
      return;
    }
    try {
      const data = await fetch(`/api/s520/overlay/${encodeURIComponent(code)}`).then(r => r.json());
      if (reqId !== activeReqId) return;
      cache.set(code, {ts: Date.now(), data});
      renderBar(data);
      applyChartOverlay(flowRes, data);
    } catch (e) {}
  }

  const _origRender = typeof window.renderRtFlowView === "function" ? window.renderRtFlowView : null;
  if (_origRender) {
    window.renderRtFlowView = function renderRtFlowView(flowRes, liveData) {
      lastFlow = flowRes;
      lastLive = liveData;
      const ret = _origRender.apply(this, arguments);
      try {
        const curCode = String((liveData && liveData.code) || (flowRes && flowRes.code) || "").trim().slice(0, 6);
        const curPeriod = (flowRes && flowRes.kline && flowRes.kline.period) || "";
        if (wantAuto1DCode && curCode === wantAuto1DCode) {
          wantAuto1DCode = null;
          if (curPeriod !== "1D") {
            const p1d = document.querySelector('.rt-pro-left .rt-pill[data-rtp="1D"]');
            if (p1d) setTimeout(() => p1d.click(), 60);
          }
        }
        applyForCurrent(flowRes, liveData);
      } catch (e) {}
      return ret;
    };
  }

  // 从「520/二波战法」或「我的持仓」点「去决策」时，自动切到日K展示红心/绿心标注
  window.addEventListener("DOMContentLoaded", () => {
    const _origJump = typeof window.jumpToDecision === "function" ? window.jumpToDecision : null;
    if (_origJump) {
      window.jumpToDecision = function jumpToDecision(code, theme) {
        if (document.querySelector("#tabS520.active, #tabPos.active")) {
          wantAuto1DCode = String(code || "").trim().slice(0, 6);
        }
        return _origJump.apply(this, arguments);
      };
    }
  });
})();
