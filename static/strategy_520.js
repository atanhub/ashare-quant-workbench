/* 独立模块：🎯 520 / 二波战法前端（v2.0 · 零侵入包装 window.switchTab，不修改任何现有模块代码） */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "";

  let inited = false;
  let isActive = false;
  let includeCyb = true;
  let autoScanOn = true;
  let blackSwanOn = false;
  let buyFilter = "all";
  let showAllBuys = false;
  let prepLimit = 10; // 5 | 10 | 999
  let scanData = null;
  let latestGate = null;
  let syncTimer = null;
  let pollingJob = null;
  let miniCharts = [];

  function injectStyles() {
    if ($("#s520Style")) return;
    const st = document.createElement("style");
    st.id = "s520Style";
    st.textContent = `
      .s520-grid-3 { display:grid; grid-template-columns:repeat(auto-fill, minmax(310px, 1fr)); gap:12px; margin-top:10px; }
      .s520-card { background:rgba(15,23,42,.72); border:1px solid var(--line, #1f2937); border-radius:10px; padding:12px; display:flex; flex-direction:column; gap:8px; }
      .s520-card-head { display:flex; justify-content:space-between; align-items:flex-start; gap:8px; }
      .s520-chart { width:100%; height:175px; }
      .s520-reason { font-size:11px; color:var(--dim, #9ca3af); line-height:1.4; }
      .s520-card-foot { display:flex; justify-content:space-between; align-items:center; gap:6px; border-top:1px solid rgba(255,255,255,.06); padding-top:8px; margin-top:auto; }
      .s520-add-row { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:8px 0 10px 0; }
      .s520-add-row input, .s520-add-row select { font-size:12px; padding:5px 8px; width:auto; }
      .s520-cyb { font-size:10px; padding:1px 4px; border-radius:4px; background:rgba(245,158,11,.16); color:#fbbf24; margin-left:4px; }
      .s520-tag { display:inline-block; font-size:10px; padding:1px 5px; border-radius:4px; font-weight:600; margin-right:3px; }
      .s520-tag-a { background:rgba(249,115,22,.16); color:#fb923c; border:1px solid rgba(249,115,22,.28); }
      .s520-tag-b { background:rgba(59,130,246,.16); color:#60a5fa; border:1px solid rgba(59,130,246,.28); }
      .s520-tag-ct { background:rgba(16,185,129,.18); color:#34d399; border:1px solid rgba(16,185,129,.35); }
      .s520-tag-ice { background:rgba(6,182,212,.18); color:#22d3ee; border:1px solid rgba(6,182,212,.35); }
      .s520-badge-ice { background:rgba(6,182,212,.16) !important; color:#22d3ee !important; border-color:rgba(6,182,212,.4) !important; }
      .s520-gate-banner { margin-top:8px; padding:8px 10px; border-radius:8px; font-size:12px; line-height:1.45; border:1px solid transparent; display:none; }
      .s520-gate-banner.yellow { display:block; background:rgba(245,158,11,.08); border-color:rgba(245,158,11,.32); color:#fde68a; }
      .s520-gate-banner.ice { display:block; background:rgba(6,182,212,.09); border-color:rgba(6,182,212,.36); color:#a5f3fc; }
      .s520-gate-banner.red { display:block; background:rgba(239,68,68,.10); border-color:rgba(239,68,68,.40); color:#fecaca; }
      .s520-toast { position:fixed; top:16px; right:16px; z-index:9999; background:rgba(17,24,39,.96); border:1px solid #f59e0b; border-radius:10px; padding:12px 16px; max-width:340px; box-shadow:0 10px 30px rgba(0,0,0,.45); font-size:12px; }
      .s520-bs-on { background:rgba(239,68,68,.22) !important; color:#fca5a5 !important; border-color:rgba(239,68,68,.55) !important; }
    `;
    document.head.appendChild(st);
  }

  function showToast(title, body, jumpPos) {
    if (window._posToast) return window._posToast(title, body, jumpPos);
    const el = document.createElement("div");
    el.className = "s520-toast";
    el.innerHTML = `<div style="font-weight:700;color:#fbbf24;margin-bottom:4px">🔔 ${esc(title)}</div><div>${esc(body)}</div>`;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 6000);
  }

  function renderScaffold() {
    const root = $("#viewS520");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    injectStyles();
    root.innerHTML = `
      <!-- 板块 ①：战法扫描与前置过滤 -->
      <div class="radar-card">
        <div class="radar-head">
          <h2>① 战法扫描与前置过滤 <span class="muted" style="font-weight:400;font-size:12px">v2.0 · A/B 双池分工 · 收盘确认不做盘中猜量</span></h2>
          <div class="row" style="gap:6px;flex-wrap:wrap">
            <span id="s520GateBadge" class="r-badge gray" title="仅作参考提示，绝不隐藏扫描结果">大盘门禁读取中…</span>
            <button class="ghost" id="s520BtnScanA" style="padding:6px 10px;font-size:12px">🔥 仅扫 A 池（快速）</button>
            <button id="s520BtnScanAB">⚡ A+B 双池全扫</button>
          </div>
        </div>
        <div class="row" style="flex-wrap:wrap;gap:8px;align-items:center;margin-top:8px">
          <div class="r-pills" id="s520ScopePills">
            <button class="r-pill active" data-cyb="1">主板 + 创业板 (10/20cm)</button>
            <button class="r-pill" data-cyb="0">仅主板 (10cm)</button>
          </div>
          <button class="r-pill active" id="s520TogAuto" title="交易日 14:45 尾盘与 15:05 盘后各自动执行一次 A+B 双池扫描">⏰ 自动扫描 14:45/15:05: 开</button>
          <button class="r-pill" id="s520TogBS" title="突发重大事件时手动开启，顶部挂红灯提醒暂不开新仓（仍保留扫描结果）">🛡 黑天鹅防守: 关</button>
          <span id="s520NextSched" class="muted" style="font-size:11px"></span>
        </div>
        <div class="muted" style="font-size:11px;margin-top:6px">
          <span class="s520-tag s520-tag-a">A池·人气</span> 近15日涨停/龙虎榜/主线（专扫梅开二度、老520）
          <span style="margin:0 4px">·</span>
          <span class="s520-tag s520-tag-b">B池·趋势</span> 全市场成交≥3亿活跃股（专扫金叉、粘合发散、回踩20日线）
          <span style="margin:0 4px">·</span>
          公共砍弱：20日线向上 · 拒放量回调 · 拒长上影 · 5维排雷
        </div>
        <div id="s520GateBanner" class="s520-gate-banner"></div>
        <div id="s520PbarWrap" style="display:none;margin-top:8px">
          <div class="bar" style="height:4px;margin:0"><i id="s520Pbar"></i></div>
          <div id="s520Pmsg" class="muted" style="font-size:12px;margin-top:2px"></div>
        </div>
        <div id="s520Summary" class="muted" style="font-size:12px;margin-top:6px">尚未扫描，可点「⚡ A+B 双池全扫」或等待 14:45 / 15:05 自动扫描。</div>
      </div>

      <!-- 板块 ②：今日已触发买点 -->
      <div class="radar-card">
        <div class="radar-head">
          <h2>② 今日已触发买点 <span id="s520BuyCnt" class="muted" style="font-weight:400;font-size:12px">(14:45 尾盘 / 15:05 盘后确认，默认精选 Top 6)</span></h2>
          <div class="row" style="flex-wrap:wrap;gap:6px">
            <div class="r-pills" id="s520BuyPills">
              <button class="r-pill active" data-bf="all">全部</button>
              <button class="r-pill" data-bf="nwave">梅开二度</button>
              <button class="r-pill" data-bf="old520">老520</button>
              <button class="r-pill" data-bf="dip20">回踩20日</button>
              <button class="r-pill" data-bf="squeeze">粘合发散</button>
              <button class="r-pill" data-bf="gold">金叉试仓</button>
              <button class="r-pill" data-bf="deepv">💛 深V共振</button>
            </div>
            <button class="ghost" id="s520BtnAllBuys" style="padding:4px 10px;font-size:12px">展开全部</button>
          </div>
        </div>
        <div id="s520BuyGrid" class="muted" style="padding:10px 0">暂无已触发买点。</div>
      </div>

      <!-- 板块 ③：明日预备池 -->
      <div class="radar-card">
        <div class="radar-head">
          <h2>③ 明日预备池（差临门一脚） <span id="s520PrepCnt" class="muted" style="font-weight:400;font-size:12px">默认精选 Top 10 · 同板块最多 3 只防扎堆</span></h2>
          <div class="r-pills" id="s520PrepPills">
            <button class="r-pill" data-pl="5">Top 5</button>
            <button class="r-pill active" data-pl="10">Top 10</button>
            <button class="r-pill" data-pl="999">全部</button>
          </div>
        </div>
        <div id="s520PrepTbl" class="muted" style="padding:10px 0">暂无明日预备标的。</div>
      </div>
    `;
    bindEvents();
  }

  function applyConfigUI(cfg, nextSched) {
    if (!cfg) return;
    includeCyb = !!cfg.include_cyb;
    autoScanOn = !!cfg.auto_scan;
    blackSwanOn = !!cfg.black_swan;
    document.querySelectorAll("#s520ScopePills .r-pill").forEach(b => b.classList.toggle("active", (b.dataset.cyb === "1") === includeCyb));
    const ta = $("#s520TogAuto");
    if (ta) {
      ta.classList.toggle("active", autoScanOn);
      ta.textContent = autoScanOn ? "⏰ 自动扫描 14:45/15:05: 开" : "⏰ 自动扫描 14:45/15:05: 关";
    }
    const tb = $("#s520TogBS");
    if (tb) {
      tb.classList.toggle("s520-bs-on", blackSwanOn);
      tb.textContent = blackSwanOn ? "🔴 黑天鹅防守: 开" : "🛡 黑天鹅防守: 关";
    }
    const ns = $("#s520NextSched");
    if (ns && nextSched) ns.textContent = nextSched;
  }

  async function saveConfig(patch) {
    try {
      const d = await fetch("/api/s520/config", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(patch),
      }).then(r => r.json());
      if (d.config) applyConfigUI(d.config, d.next_schedule);
      if (d.gate) renderGate(d.gate);
    } catch (e) {}
  }

  function bindEvents() {
    $("#s520BtnScanAB").onclick = () => startScan("ab");
    $("#s520BtnScanA").onclick = () => startScan("a");
    document.querySelectorAll("#s520ScopePills .r-pill").forEach(btn => btn.onclick = () => {
      includeCyb = btn.dataset.cyb === "1";
      document.querySelectorAll("#s520ScopePills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
      saveConfig({include_cyb: includeCyb});
    });
    $("#s520TogAuto").onclick = () => saveConfig({auto_scan: !autoScanOn});
    $("#s520TogBS").onclick = () => saveConfig({black_swan: !blackSwanOn});
    document.querySelectorAll("#s520BuyPills .r-pill").forEach(btn => btn.onclick = () => {
      buyFilter = btn.dataset.bf || "all";
      document.querySelectorAll("#s520BuyPills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
      renderBuys();
    });
    $("#s520BtnAllBuys").onclick = () => {
      showAllBuys = !showAllBuys;
      $("#s520BtnAllBuys").textContent = showAllBuys ? "仅看精选 Top 6" : "展开全部";
      renderBuys();
    };
    document.querySelectorAll("#s520PrepPills .r-pill").forEach(btn => btn.onclick = () => {
      prepLimit = Number(btn.dataset.pl || 10);
      document.querySelectorAll("#s520PrepPills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
      renderPrep();
    });
  }

  function renderGate(g) {
    latestGate = g || latestGate;
    const el = $("#s520GateBadge");
    const banner = $("#s520GateBanner");
    if (!el || !latestGate) return;
    const tier = latestGate.tier || latestGate.color || "gray";
    const reasons = (latestGate.reasons || []).join(" · ");
    el.title = `【仅作参考提示，绝不隐藏扫描结果】\n${reasons || "暂无诊断依据"}\n${latestGate.advice || ""}`;
    if (tier === "ice") {
      el.className = "r-badge s520-badge-ice";
    } else if (tier === "green" || tier === "yellow" || tier === "red") {
      el.className = `r-badge ${tier}`;
    } else {
      el.className = "r-badge gray";
    }
    el.textContent = latestGate.label || "大盘门禁待刷新";

    if (banner) {
      if (tier === "yellow" || tier === "ice" || tier === "red") {
        banner.className = `s520-gate-banner ${tier}`;
        const rel = latestGate.release_hint ? ` <span style="opacity:.85">｜解除条件：${esc(latestGate.release_hint)}</span>` : "";
        const rtxt = reasons ? `<div style="font-size:11px;opacity:.82;margin-top:2px">依据：${esc(reasons)}</div>` : "";
        banner.innerHTML = `<b>${esc(latestGate.label)}</b>（仅作提示，不隐藏扫描结果）：${esc(latestGate.advice || "")}${rel}${rtxt}`;
      } else {
        banner.className = "s520-gate-banner";
        banner.innerHTML = "";
      }
    }
  }

  function setScanButtonsBusy(busy) {
    const b1 = $("#s520BtnScanAB");
    const b2 = $("#s520BtnScanA");
    if (b1) { b1.disabled = busy; b1.textContent = busy ? "扫描中…" : "⚡ A+B 双池全扫"; }
    if (b2) { b2.disabled = busy; }
  }

  function attachJobPoll(jid) {
    if (!jid || pollingJob === jid) return;
    pollingJob = jid;
    setScanButtonsBusy(true);
    $("#s520PbarWrap").style.display = "block";
    const poll = async () => {
      try {
        const j = await fetch("/api/s520/job/" + jid).then(r => r.json());
        $("#s520Pbar").style.width = (j.pct || 0) + "%";
        $("#s520Pmsg").textContent = j.msg || "";
        if (j.status === "running") return setTimeout(poll, 750);
        pollingJob = null;
        setScanButtonsBusy(false);
        if (j.status === "error") {
          $("#s520Pmsg").textContent = "扫描出错：" + (j.error || "未知错误");
          return;
        }
        setTimeout(() => { $("#s520PbarWrap").style.display = "none"; }, 1200);
        if (j.result) {
          scanData = j.result;
          if (scanData.gate) renderGate(scanData.gate);
          renderScanResult();
        }
      } catch (e) {
        pollingJob = null;
        setScanButtonsBusy(false);
        $("#s520Pmsg").textContent = "轮询扫描状态异常";
      }
    };
    poll();
  }

  async function loadLatest() {
    try {
      const d = await fetch("/api/s520/latest").then(r => r.json());
      if (d.config) applyConfigUI(d.config, d.next_schedule);
      if (d.gate) renderGate(d.gate);
      if (d.latest) {
        scanData = d.latest;
        renderScanResult();
      }
      if (d.active_job) attachJobPoll(d.active_job);
    } catch (e) {}
  }

  async function startScan(mode = "ab") {
    setScanButtonsBusy(true);
    $("#s520PbarWrap").style.display = "block";
    $("#s520Pbar").style.width = "5%";
    $("#s520Pmsg").textContent = mode === "ab" ? "正在启动 A+B 双池全扫…" : "正在启动 A 池快速扫描…";
    try {
      const resp = await fetch("/api/s520/scan", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({include_cyb: includeCyb, mode}),
      }).then(r => r.json());
      if (resp.job) attachJobPoll(resp.job);
    } catch (e) {
      setScanButtonsBusy(false);
      $("#s520Pmsg").textContent = "扫描请求异常";
    }
  }

  function renderScanResult() {
    if (!scanData) return;
    const supTxt = (scanData.top3_supers || []).length ? ` · 前3主线母题：${scanData.top3_supers.join(" / ")}` : "";
    const modeTxt = scanData.mode === "a" ? "仅A池" : "A+B双池";
    const trigTxt = scanData.trigger ? `[${scanData.trigger}] ` : "";
    const poolTxt = (scanData.count_a != null) ? `（A池 ${scanData.count_a} + B池 ${scanData.count_b || 0}）` : "";
    const noteTxt = scanData.note ? ` ${scanData.note}` : "";
    $("#s520Summary").textContent = `${trigTxt}更新 ${scanData.generated_at || "-"} · ${modeTxt} · ${scanData.include_cyb ? "主板+创业板" : "仅主板"} · 扫描 ${scanData.scanned || 0} 只${poolTxt} · 命中买点 ${(scanData.all_buys || []).length} 只（精选 ${(scanData.top_buys || []).length}）· 明日预备 ${(scanData.all_prep || []).length} 只（精选 ${(scanData.top_prep || []).length}）${supTxt}${noteTxt}`;
    renderBuys();
    renderPrep();
  }

  function renderSpecialTags(it) {
    let h = it.pool === "B" ? `<span class="s520-tag s520-tag-b">B池·趋势</span>` : `<span class="s520-tag s520-tag-a">A池·人气</span>`;
    if (it.is_counter_trend) h += `<span class="s520-tag s520-tag-ct">🛡逆势穿越</span>`;
    if (it.is_ice_resilient) h += `<span class="s520-tag s520-tag-ice">🧊冰点抗跌</span>`;
    return h;
  }

  function disposeMiniCharts() {
    miniCharts.forEach(c => { try { c.dispose(); } catch (e) {} });
    miniCharts = [];
  }

  function drawMiniKline(domId, item) {
    if (typeof echarts === "undefined") return;
    const el = document.getElementById(domId);
    if (!el || !item.kline) return;
    const kl = item.kline;
    const ch = echarts.init(el);
    miniCharts.push(ch);
    const markLines = [];
    if (kl.stop_price) markLines.push({yAxis: kl.stop_price, name: "止损", lineStyle: {color: "#ef4444", type: "dashed", width: 1}, label: {formatter: `止损 ${kl.stop_price}`, color: "#fca5a5", fontSize: 10, position: "insideEndTop"}});
    if (kl.target_price) markLines.push({yAxis: kl.target_price, name: "止盈", lineStyle: {color: "#22c55e", type: "dashed", width: 1}, label: {formatter: `止盈 ${kl.target_price}`, color: "#86efac", fontSize: 10, position: "insideEndTop"}});
    if (kl.half_price) markLines.push({yAxis: kl.half_price, name: "半分位", lineStyle: {color: "#94a3b8", type: "dotted", width: 1}, label: {formatter: `半分 ${kl.half_price}`, color: "#cbd5e1", fontSize: 9, position: "insideStartTop"}});
    ch.setOption({
      animation: false,
      grid: [{left: 38, right: 8, top: 14, height: "60%"}, {left: 38, right: 8, top: "80%", height: "16%"}],
      xAxis: [
        {type: "category", data: kl.dates, axisLine: {lineStyle: {color: "#334155"}}, axisLabel: {show: false}, axisTick: {show: false}},
        {type: "category", gridIndex: 1, data: kl.dates, axisLine: {show: false}, axisLabel: {color: "#64748b", fontSize: 9}, axisTick: {show: false}},
      ],
      yAxis: [
        {scale: true, splitLine: {lineStyle: {color: "rgba(255,255,255,.05)"}}, axisLabel: {color: "#64748b", fontSize: 9}},
        {scale: true, gridIndex: 1, splitLine: {show: false}, axisLabel: {show: false}},
      ],
      tooltip: {trigger: "axis", axisPointer: {type: "cross"}, backgroundColor: "rgba(15,23,42,.92)", borderColor: "#334155", textStyle: {fontSize: 11, color: "#e5e7eb"}},
      series: [
        {
          name: "K线", type: "candlestick", data: kl.ohlc,
          itemStyle: {color: "#ef4444", color0: "#22c55e", borderColor: "#ef4444", borderColor0: "#22c55e"},
          markLine: {symbol: "none", silent: true, data: markLines},
          markPoint: {
            symbol: "triangle", symbolSize: 10, itemStyle: {color: "#f59e0b"},
            data: [{coord: [kl.buy_idx, kl.ohlc[kl.buy_idx][2]], value: "买", label: {show: true, position: "bottom", color: "#fbbf24", fontSize: 10, formatter: "买点"}}],
          },
        },
        {name: "MA5", type: "line", data: kl.ma5, showSymbol: false, lineStyle: {color: "#fbbf24", width: 1.2}},
        {name: "MA20", type: "line", data: kl.ma20, showSymbol: false, lineStyle: {color: "#a855f7", width: 1.2}},
        {
          name: "量", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          data: kl.vols.map(v => ({value: v[1], itemStyle: {color: v[2] > 0 ? "rgba(239,68,68,.55)" : "rgba(34,197,94,.55)"}})),
        },
      ],
    });
  }

  function renderBuys() {
    disposeMiniCharts();
    const grid = $("#s520BuyGrid");
    if (!scanData) return;
    let list = showAllBuys ? (scanData.all_buys || []) : (scanData.top_buys || []);
    if (buyFilter !== "all") list = (scanData.all_buys || []).filter(x => x.type_key === buyFilter);
    $("#s520BuyCnt").textContent = `(显示 ${list.length} / 共 ${(scanData.all_buys || []).length} 只 · 14:45/15:05 确认)`;
    if (!list.length) {
      grid.className = "muted";
      grid.innerHTML = `<div style="padding:12px 0">当前过滤条件下无符合买点的标的。</div>`;
      return;
    }
    grid.className = "s520-grid-3";
    grid.innerHTML = list.map((it, idx) => {
      const cid = `s520_ck_${it.code}_${idx}`;
      const planTxt = it.stop_plan === "B" ? `方案B/5日线(-${it.stop_pct}%)` : `方案A/洗盘低点(-${it.stop_pct}%)`;
      const warnTag = it.has_supply ? ` <span class="r-badge red">💣供给雷</span>` : "";
      return `<div class="s520-card">
        <div class="s520-card-head">
          <div>
            <b>${esc(it.name)}</b> <span class="muted">${esc(it.code)}</span>${it.is_cyb ? `<span class="s520-cyb">20cm</span>` : ""}
            <div style="margin-top:3px">${renderSpecialTags(it)}</div>
            <div style="margin-top:3px">
              <span class="r-badge ${esc(it.type_color)}">${esc(it.type_label)}</span>
              <span class="r-badge gray">${esc(it.theme)}</span>
              <span class="r-badge green">${it.score}分</span>${warnTag}
            </div>
          </div>
          <div style="text-align:right">
            <div class="${pctCls(it.pct)}" style="font-weight:700;font-size:15px">${fmtPct(it.pct)}</div>
            <div class="muted" style="font-size:11px">现${it.price} · 量比${it.vol_ratio}x</div>
            <div class="muted" style="font-size:10px">额${it.amt_yi ?? "-"}亿</div>
          </div>
        </div>
        <div id="${cid}" class="s520-chart"></div>
        <div class="s520-reason">理由：${esc(it.reason)} · 筹码 ${esc(it.chip_label || "-")}</div>
        <div class="s520-card-foot">
          <span class="muted" style="font-size:11px">止损 ${it.stop_price} (${planTxt})</span>
          <div class="row" style="gap:4px">
            <button class="r-btn-xs go" onclick="window.jumpToDecision && window.jumpToDecision('${esc(it.code)}','${esc(it.theme)}')">去决策</button>
            <button class="r-btn-xs add" data-buy-idx="${idx}">+ 一键记录买入</button>
          </div>
        </div>
      </div>`;
    }).join("");
    list.forEach((it, idx) => drawMiniKline(`s520_ck_${it.code}_${idx}`, it));
    grid.querySelectorAll("[data-buy-idx]").forEach(btn => btn.onclick = () => {
      const it = list[Number(btn.dataset.buyIdx)];
      if (it) quickRecordBuy(it);
    });
  }

  function renderPrep() {
    const el = $("#s520PrepTbl");
    if (!scanData) return;
    const src = prepLimit === 10 ? (scanData.top_prep || []) : (scanData.all_prep || []).slice(0, prepLimit);
    $("#s520PrepCnt").textContent = `(显示 ${src.length} / 共 ${(scanData.all_prep || []).length} 只 · 100分4维精选 · 同板块最多3只)`;
    if (!src.length) {
      el.innerHTML = `<div class="muted" style="padding:10px 0">今日暂无符合条件的明日预备标的。</div>`;
      return;
    }
    el.innerHTML = `<div class="tbl" style="max-height:320px"><table>
      <thead><tr><th>分</th><th>股票 / 代码</th><th>来源 / 主线</th><th>预备形态</th><th>当前状态 / 触发条件</th><th>关键支撑位</th><th class="num">现价 / 涨幅</th><th>操作</th></tr></thead>
      <tbody>${src.map(x => `<tr>
        <td><b>${x.score}</b></td>
        <td><b>${esc(x.name)}</b> <span class="muted">${esc(x.code)}</span>${x.is_cyb ? `<span class="s520-cyb">20cm</span>` : ""}${x.is_ice_resilient ? ` <span class="s520-tag s520-tag-ice">🧊抗跌</span>` : ""}${x.is_counter_trend ? ` <span class="s520-tag s520-tag-ct">🛡逆势</span>` : ""}</td>
        <td><span class="s520-tag ${x.pool === "B" ? "s520-tag-b" : "s520-tag-a"}">${x.pool === "B" ? "B池" : "A池"}</span><span class="r-badge gray">${esc(x.theme)}</span></td>
        <td><span class="r-badge ${x.prep_type === "冰点抗跌" ? "s520-badge-ice" : "yellow"}">${esc(x.prep_type)}</span></td>
        <td style="font-size:12px">${esc(x.hint)}</td>
        <td class="muted" style="font-size:12px">${esc(x.support)}</td>
        <td class="num">${x.price} <span class="${pctCls(x.pct)}">${fmtPct(x.pct)}</span></td>
        <td>
          <button class="r-btn-xs add" onclick="window._rQuickWatch && window._rQuickWatch('${esc(x.code)}','${esc(x.theme)}')">+观察</button>
          <button class="r-btn-xs go" onclick="window.jumpToDecision && window.jumpToDecision('${esc(x.code)}','${esc(x.theme)}')">决策</button>
        </td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  async function quickRecordBuy(it) {
    try {
      const resp = await fetch("/api/s520/positions", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          code: it.code, name: it.name, buy_price: it.price, buy_type: it.type_label,
          theme: it.theme, stop_plan: it.stop_plan, stop_pct: it.stop_pct,
          wash_low: it.wash_low, target_price: it.target_price,
        }),
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok || res.error) return alert(res.error || `记录失败 HTTP ${resp.status}`);
      showToast("已加入「💼 我的持仓」", `${it.name}(${it.code}) 买入价 ${it.price}，已开启后台盯盘提醒。`, true);
      if (window._posRefresh) window._posRefresh();
    } catch (e) {
      alert("记录持仓异常，请稍后重试");
    }
  }

  function startSyncTimer() {
    if (syncTimer) return;
    syncTimer = setInterval(async () => {
      if (!isActive || document.hidden || pollingJob) return;
      try {
        const d = await fetch("/api/s520/latest").then(r => r.json());
        if (d.gate) renderGate(d.gate);
        if (d.active_job) attachJobPoll(d.active_job);
        else if (d.latest && (!scanData || d.latest.generated_at > scanData.generated_at)) {
          scanData = d.latest;
          renderScanResult();
        }
      } catch (e) {}
    }, 30000);
  }

  function hideS520() {
    isActive = false;
    const t = $("#tabS520"), v = $("#viewS520");
    if (t) t.classList.remove("active");
    if (v) v.style.display = "none";
  }

  // 零侵入包装 window.switchTab（不修改 radar.js / sse_mtf.js）
  const _origSwitch = typeof window.switchTab === "function" ? window.switchTab : null;
  window.switchTab = function switchTab(tab) {
    if (tab === "s520") {
      isActive = true;
      ["#tabSse", "#tabRadar", "#tabDecision", "#tabSseBt", "#tabPos"].forEach(id => { const e = $(id); if (e) e.classList.remove("active"); });
      ["#viewSse", "#viewSseBt", "#viewRadar", "#viewPos", "#wrap", "#btnHist"].forEach(id => { const e = $(id); if (e) e.style.display = "none"; });
      const t = $("#tabS520"), v = $("#viewS520");
      if (t) t.classList.add("active");
      if (v) v.style.display = "block";
      renderScaffold();
      if (!inited) {
        inited = true;
        loadLatest();
      }
      startSyncTimer();
      setTimeout(() => miniCharts.forEach(c => { try { c.resize(); } catch (e) {} }), 50);
    } else {
      hideS520();
      if (_origSwitch) _origSwitch(tab);
    }
  };

  window.addEventListener("resize", () => { if (isActive) miniCharts.forEach(c => { try { c.resize(); } catch (e) {} }); });
  window.addEventListener("DOMContentLoaded", () => {
    const t = $("#tabS520");
    if (t) t.onclick = () => window.switchTab("s520");
    ["#tabSse", "#tabRadar", "#tabDecision", "#tabSseBt", "#tabPos"].forEach(id => {
      const e = $(id);
      if (e) e.addEventListener("click", () => hideS520());
    });
  });
})();
