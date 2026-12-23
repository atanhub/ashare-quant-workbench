/* 全市场选股雷达前端（独立模块，通过 jumpToDecision 单向联动买入决策页） */
(() => {
  const r$ = s => document.querySelector(s);
  const rEsc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";

  let activeTab = "radar";
  try { activeTab = localStorage.getItem("heat_active_tab") || "radar"; } catch (e) {}

  let radarInited = false;
  let watchMode = "intraday";
  let watchEco = "auto";
  let watchIntervalMs = 10000;
  let watchTimer = null;
  let watchBusy = false;
  let showCheat = false;
  let firstSnap = {};
  let overviewData = null;
  let rightPanelTab = "lhb"; // "lhb" | "ladder"
  let lhbSubTab = "res";     // "res" | "hot" | "warn"
  let selectedThemes = new Map(); // name -> themeObj
  let screenResult = null;
  let candRoleFilter = "all"; // "all" | "leader" | "anchor" | "core_both" | "20cm"
  let handoffStore = {}; // `${src}:${code}` -> metadata
  let activeLoop = null; // 当前闭环安检上下文
  let loopCollapsed = false; // 闭环安检卡是否处于“收起”状态（收起后仍保留入口，可再次展开）
  const LOOP_STORE_KEY = "heat_loop_ctx_v1";
  function saveLoopCtx() {
    try {
      if (activeLoop) localStorage.setItem(LOOP_STORE_KEY, JSON.stringify({L: activeLoop, c: loopCollapsed ? 1 : 0}));
      else localStorage.removeItem(LOOP_STORE_KEY);
    } catch (e) {}
  }
  function loadLoopCtx() {
    try {
      const raw = localStorage.getItem(LOOP_STORE_KEY);
      if (!raw) return;
      const d = JSON.parse(raw);
      if (d && d.L && d.L.code) { activeLoop = d.L; loopCollapsed = !!d.c; }
    } catch (e) { activeLoop = null; loopCollapsed = false; }
  }
  loadLoopCtx();
  function syncLoopToggle() {
    const b = r$("#btnLoopToggle");
    if (!b) return;
    if (!activeLoop) { b.style.display = "none"; return; }
    b.style.display = "";
    b.textContent = loopCollapsed ? "🔗 闭环安检 ▸" : "🔗 闭环安检 ▾";
  }

  function renderScaffold() {
    const root = r$("#viewRadar");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    root.innerHTML = `
      <!-- ⑤ 置顶：核心观察池（早盘竞价 & 盘中异动雷达） -->
      <div class="radar-card top-watch">
        <div class="radar-head">
          <h2>⚡ 核心观察池 · 早盘竞价 / 盘中异动雷达 <span id="rWatchCnt" class="muted" style="font-weight:400;font-size:12px"></span></h2>
          <div class="row" style="flex-wrap:wrap">
            <div class="r-pills">
              <button class="r-pill" id="rModeAuction" data-m="auction">🌅 09:25 竞价模式</button>
              <button class="r-pill active" id="rModeIntraday" data-m="intraday">⚡ 盘中异动模式</button>
            </div>
            <select id="rWatchFreq" style="width:auto;padding:4px 8px;font-size:12px">
              <option value="0">自动刷新：关</option>
              <option value="5000">每 5 秒</option>
              <option value="10000" selected>每 10 秒</option>
              <option value="30000">每 30 秒</option>
            </select>
            <button class="ghost" id="rBtnWatchNow" style="padding:4px 10px;font-size:12px">刷新</button>
            <button class="ghost" id="rBtnCheat" style="padding:4px 10px;font-size:12px">? 竞价怎么看</button>
          </div>
        </div>
        <div id="rCheatBox" class="cheat-box" style="display:none">
          <b>🌅 四层正交竞价模型（09:15–09:25 实战口诀）：</b><br>
          1. <b>第1层（物理底座与双轨隔离）</b>：按流通市值分「小盘&lt;60亿 / 中盘60-250亿 / 中军≥250亿」，昨换手≥25%自动打折收紧；昨一字/地量走<b>独立换手轨（看竞价换手1.5%-5%）</b>，屏蔽失真的竞昨比。<br>
          2. <b>第2层（09:25 全市场生态状态机）</b>：由两市竞价占昨比×宽基开盘均值自动裁定「🟢增量普涨 / 🟡抱团取暖 / 🟠普涨转分歧 / 🔴恐慌踩踏」，动态缩放黄金区与透支红线；抱团/恐慌期<b>拦截非核心跟风</b>。<br>
          3. <b>第3层（风险优先 8 级树）</b>：先排雷（核按钮 / 高位5日≥25%+爆量滞涨透支 / 普涨日老抱团抽血），再定买点（🔥弱转强爆量 / 🟢黄金放量 / ⚡强转强卡位）；20cm按10cm同比例放大涨幅阈值。<br>
          4. <b>第4层（09:20撤单防砸 + 共振确认）</b>：09:20之后价格回落 ≤ -1% 自动降级预警；同题材高开 ≥ 2 家追加「·共振」确认。
        </div>
        <div id="rAucMacroBar" class="cal-banner" style="display:none;margin-bottom:10px;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap"></div>
        <div class="watch-add">
          <div class="code-wrap">
            <input id="rWatchQ" placeholder="加入观察池：代码或名称（支持A股/港股）" autocomplete="off">
            <div id="rWatchSuggest" class="suggest-box" style="display:none"></div>
          </div>
          <input id="rWatchTheme" placeholder="归属主线标签（可选，用于算同题材共振）" style="flex:0 0 230px">
          <button id="rBtnAddWatch">+ 加入观察池</button>
          <span id="rWatchMsg" class="muted"></span>
        </div>
        <div id="rWatchTbl" class="muted">加载观察池中…</div>
      </div>

      <!-- ① 大盘环境、情绪周期、跨市场映射与A股日历 -->
      <div class="radar-card" id="rMacroBox">
        <div class="radar-head">
          <h2>① 大盘环境、情绪周期与跨市场锚</h2>
          <div class="row">
            <span id="rMacroTime" class="muted"></span>
            <button class="ghost" id="rBtnRefreshAll" style="padding:4px 10px;font-size:12px">🔄 刷新全市场数据</button>
          </div>
        </div>
        <div id="rMacroBody" class="muted">正在扫描全市场宏观与情绪数据…</div>
      </div>

      <!-- ② 主线板块筛选 + 资金监控 & 右侧三榜龙虎榜 / 连板梯队 -->
      <div class="layer2-grid">
        <div class="radar-card">
          <div class="radar-head">
            <h2>② 主线板块筛选与资金共识 <span class="muted" style="font-weight:400;font-size:12px">勾选 1–3 个主线后筛选核心标的</span></h2>
          </div>
          <div class="theme-bar">
            <div id="rSelThemes" class="row" style="flex-wrap:wrap;gap:5px"><span class="muted">未选板块</span></div>
            <div class="row" style="margin-left:auto;gap:5px">
              <input id="rManualTheme" list="rThsList" placeholder="手动输同花顺概念" style="width:170px">
              <datalist id="rThsList"></datalist>
              <button class="ghost" id="rBtnAddTheme">+自选</button>
              <button id="rBtnScreen">⚡ 筛选所选主线核心标的</button>
            </div>
          </div>
          <div id="rSuperStrip" class="anchor-list" style="margin:0 0 8px 0"></div>
          <div id="rThemesTbl" class="muted">加载主线板块榜中…</div>
        </div>

        <div class="radar-card">
          <div class="radar-head" style="margin-bottom:8px">
            <div class="r-pills">
              <button class="r-pill active" id="rRightLhb" data-rt="lhb">🏛 龙虎榜资金三榜</button>
              <button class="r-pill" id="rRightLadder" data-rt="ladder">🪜 连板梯队</button>
            </div>
            <div id="rLhbSubPills" class="r-pills">
              <button class="r-pill active" data-lt="res">🔥机构+游资</button>
              <button class="r-pill" data-lt="hot">⚡游资合力</button>
              <button class="r-pill" data-lt="warn">⚠砸盘预警</button>
            </div>
          </div>
          <div id="rRightBody" class="muted">加载龙虎榜与梯队中…</div>
        </div>
      </div>

      <!-- ③ + ④ 主线核心候选池（筹码阻力 + 资金共识 + A股7维排雷） -->
      <div class="radar-card" id="rCandCard">
        <div class="radar-head">
          <h2>③ ④ 主线核心候选池 · 角色分层 / 筹码阻力 / 资金共识 / A股排雷</h2>
          <span id="rCandMeta" class="muted">请在上方「主线板块榜」勾选 1–3 个板块并点击「筛选所选主线核心标的」</span>
        </div>
        <div id="rPbarWrap" style="display:none;margin-bottom:8px">
          <div class="bar" style="margin-top:0;height:4px"><i id="rPbar"></i></div>
          <div id="rPmsg" class="muted" style="margin-top:2px"></div>
        </div>
        <div class="filter-bar" id="rFilterBar" style="display:none">
          <div id="rRolePills" class="r-pills" style="margin-right:6px">
            <button class="r-pill active" data-rf="all">全部</button>
            <button class="r-pill" data-rf="leader">🔥只看领涨</button>
            <button class="r-pill" data-rf="anchor">🛡只看中军</button>
            <button class="r-pill" data-rf="core_both">⚡领涨/中军</button>
          </div>
          <label><input type="checkbox" id="fHideTail"> 隐藏后排跟风</label>
          <label><input type="checkbox" id="fChipOk"> 只看筹码🟢/🟡</label>
          <label><input type="checkbox" id="fNoQuant"> 排除高频回落(≥6次)</label>
          <label><input type="checkbox" id="fNoSupply"> 排除近期解禁/减持💣</label>
          <label><input type="checkbox" id="fConsensus"> 只看有资金共识</label>
          <span style="margin-left:auto" class="row">
            <span class="muted">排序：</span>
            <select id="fSort">
              <option value="score">综合评分降序</option>
              <option value="pct">涨幅降序</option>
              <option value="amt_yi">成交额降序</option>
              <option value="overhang">上方筹码阻力升序</option>
              <option value="vr">5日量比降序</option>
            </select>
          </span>
        </div>
        <div id="rCandTbl" class="muted">尚未筛选标的。</div>
      </div>
    `;

    bindEvents();
  }

  function bindEvents() {
    // 模式切换
    r$("#rModeAuction").onclick = () => setWatchMode("auction");
    r$("#rModeIntraday").onclick = () => setWatchMode("intraday");
    r$("#rBtnWatchNow").onclick = () => refreshMonitor();
    r$("#rWatchFreq").onchange = e => {
      watchIntervalMs = Number(e.target.value);
      restartWatchTimer();
    };
    r$("#rBtnCheat").onclick = () => {
      showCheat = !showCheat;
      r$("#rCheatBox").style.display = showCheat ? "block" : "none";
    };

    // 观察池输入联想
    let wTimer = null;
    r$("#rWatchQ").addEventListener("input", () => {
      clearTimeout(wTimer);
      const q = r$("#rWatchQ").value.trim();
      if (!q) { r$("#rWatchSuggest").style.display = "none"; return; }
      wTimer = setTimeout(async () => {
        try {
          const list = await fetch("/api/search?q=" + encodeURIComponent(q)).then(r => r.json());
          if (!Array.isArray(list) || !list.length) { r$("#rWatchSuggest").style.display = "none"; return; }
          r$("#rWatchSuggest").innerHTML = list.map(it =>
            `<div class="suggest-item r-ws-it" data-code="${rEsc(it.code)}">
              <span class="mkt-tag ${it.market === 'HK' ? 'hk' : ''}">${rEsc(it.market_label)}</span>
              <b>${rEsc(it.name)}</b><span class="muted" style="margin-left:auto">${rEsc(it.code)}</span>
            </div>`).join("");
          r$("#rWatchSuggest").style.display = "block";
          document.querySelectorAll(".r-ws-it").forEach(el => el.onclick = () => {
            r$("#rWatchQ").value = el.dataset.code;
            r$("#rWatchSuggest").style.display = "none";
          });
        } catch (e) { r$("#rWatchSuggest").style.display = "none"; }
      }, 200);
    });
    document.addEventListener("click", e => {
      if (!e.target.closest("#viewRadar .code-wrap")) {
        const sb = r$("#rWatchSuggest");
        if (sb) sb.style.display = "none";
      }
    });
    r$("#rBtnAddWatch").onclick = () => addWatchStock(r$("#rWatchQ").value.trim(), r$("#rWatchTheme").value.trim());
    r$("#rWatchQ").addEventListener("keydown", e => {
      if (e.key === "Enter") addWatchStock(r$("#rWatchQ").value.trim(), r$("#rWatchTheme").value.trim());
    });

    // 全市场刷新
    r$("#rBtnRefreshAll").onclick = () => loadOverview(true);

    // 手动增加同花顺板块并筛选
    r$("#rBtnAddTheme").onclick = () => {
      const nm = r$("#rManualTheme").value.trim();
      if (!nm) return;
      if (selectedThemes.size >= 3 && !selectedThemes.has(nm)) return alert("一次最多勾选 3 个主线板块");
      selectedThemes.set(nm, {name: nm, ths_name: nm});
      r$("#rManualTheme").value = "";
      renderSelectedThemes();
      renderThemesTable();
    };
    r$("#rBtnScreen").onclick = () => runScreen();

    // 右侧栏切换
    r$("#rRightLhb").onclick = () => {
      rightPanelTab = "lhb";
      r$("#rRightLhb").classList.add("active");
      r$("#rRightLadder").classList.remove("active");
      r$("#rLhbSubPills").style.display = "inline-flex";
      renderRightPanel();
    };
    r$("#rRightLadder").onclick = () => {
      rightPanelTab = "ladder";
      r$("#rRightLadder").classList.add("active");
      r$("#rRightLhb").classList.remove("active");
      r$("#rLhbSubPills").style.display = "none";
      renderRightPanel();
    };
    document.querySelectorAll("#rLhbSubPills .r-pill").forEach(btn => btn.onclick = () => {
      lhbSubTab = btn.dataset.lt;
      document.querySelectorAll("#rLhbSubPills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
      renderRightPanel();
    });

    // 候选池过滤器与角色筛选胶囊
    document.querySelectorAll("#rRolePills .r-pill").forEach(btn => btn.onclick = () => {
      candRoleFilter = btn.dataset.rf || "all";
      document.querySelectorAll("#rRolePills .r-pill").forEach(b => b.classList.toggle("active", b === btn));
      renderCandidates();
    });
    ["#fHideTail", "#fChipOk", "#fNoQuant", "#fNoSupply", "#fConsensus", "#fSort"].forEach(sel => {
      r$(sel).onchange = () => renderCandidates();
    });
  }

  function setWatchMode(m) {
    watchMode = m;
    r$("#rModeAuction").classList.toggle("active", m === "auction");
    r$("#rModeIntraday").classList.toggle("active", m === "intraday");
    const amb = r$("#rAucMacroBar");
    if (amb) amb.style.display = m === "auction" ? "flex" : "none";
    refreshMonitor();
  }

  function restartWatchTimer() {
    if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
    if (watchIntervalMs > 0 && activeTab === "radar") {
      watchTimer = setInterval(() => {
        if (!document.hidden && !watchBusy && activeTab === "radar") refreshMonitor();
      }, watchIntervalMs);
    }
  }

  /* ---------- 观察池操作 ---------- */
  async function addWatchStock(codeOrName, theme = "", msgEl = null, role = "") {
    if (!codeOrName) return;
    const statusEl = msgEl || r$("#rWatchMsg");
    if (statusEl) statusEl.textContent = "添加中…";
    try {
      const res = await fetch("/api/radar/watchlist", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({code: codeOrName, theme, role}),
      }).then(r => r.json());
      if (res.error) {
        if (statusEl) statusEl.textContent = "失败：" + res.error;
        else alert(res.error);
        return;
      }
      if (!msgEl) r$("#rWatchQ").value = "";
      if (statusEl) {
        statusEl.textContent = `已加入 ${res.item.name}(${res.item.code})`;
        setTimeout(() => { if (statusEl) statusEl.textContent = ""; }, 2500);
      }
      refreshMonitor();
    } catch (e) {
      if (statusEl) statusEl.textContent = "添加失败";
    }
  }

  async function removeWatchStock(code) {
    await fetch("/api/radar/watchlist/" + encodeURIComponent(code), {method: "DELETE"});
    delete firstSnap[code];
    refreshMonitor();
  }

  async function refreshMonitor() {
    if (watchBusy) return;
    watchBusy = true;
    try {
      const d = await fetch(`/api/radar/monitor?mode=${watchMode}${watchMode === "auction" && watchEco !== "auto" ? `&eco=${watchEco}` : ""}`).then(r => r.json());
      if (d.error) {
        r$("#rWatchTbl").innerHTML = `<span class="muted">观察池加载失败：${rEsc(d.error)}</span>`;
        return;
      }
      const amb = r$("#rAucMacroBar");
      if (amb) {
        if (watchMode === "auction" && d.auction_macro) {
          const mv = d.auction_macro;
          amb.style.display = "flex";
          amb.className = `cal-banner ${mv.eco_color === "red" ? "red" : mv.eco_color === "green" ? "green" : "warn"}`;
          amb.innerHTML = `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span><b>第2层 · 市场生态：</b><span class="r-badge ${rEsc(mv.eco_color)}">${rEsc(mv.eco_label)}</span></span>
            <span class="muted">水量系数 <b>${mv.liq_factor}x</b> · 阈值缩放 <b>${mv.scale}x</b> · 宽基开盘 <b>${mv.idx_open_pct >= 0 ? "+" : ""}${mv.idx_open_pct}%</b>${mv.mkt_auc_ratio != null ? ` · 竞价占昨 <b>${mv.mkt_auc_ratio}%</b>` : ""}</span>
            <span class="muted">${rEsc(mv.reason)}</span>
          </div>
          <div class="row" style="gap:6px">
            <select id="rEcoSel" style="width:auto;padding:3px 8px;font-size:12px">
              <option value="auto" ${watchEco === "auto" ? "selected" : ""}>生态：自动识别</option>
              <option value="broad_bull" ${watchEco === "broad_bull" ? "selected" : ""}>模拟/强制：🟢增量普涨</option>
              <option value="cluster" ${watchEco === "cluster" ? "selected" : ""}>模拟/强制：🟡抱团取暖</option>
              <option value="diverge" ${watchEco === "diverge" ? "selected" : ""}>模拟/强制：🟠普涨转分歧</option>
              <option value="panic" ${watchEco === "panic" ? "selected" : ""}>模拟/强制：🔴恐慌踩踏</option>
            </select>
          </div>`;
          const es = r$("#rEcoSel");
          if (es) es.onchange = () => { watchEco = es.value; refreshMonitor(); };
        } else {
          amb.style.display = "none";
        }
      }
      const list = d.items || [];
      r$("#rWatchCnt").textContent = `(${list.length}/15 · 更新 ${d.fetched_at}${watchMode === "auction" ? (d.is_auction_window ? " · 竞价时段中" : " · 非09:15-09:30竞价时段，显示开盘快照") : ""})`;
      if (!list.length) {
        r$("#rWatchTbl").innerHTML = `<div class="muted" style="padding:10px 0">核心观察池暂无标的。可在上方搜索加入，或在下方龙虎榜 / 主线候选池点「+观察」一键放入。</div>`;
        return;
      }
      // 记录本轮会话首次观测价/量，便于09:20->09:25或盘中比对变化
      list.forEach(it => {
        if (!firstSnap[it.code]) {
          firstSnap[it.code] = {pct: it.pct ?? it.open_pct, amt: it.amount_yi, t: d.fetched_at};
        }
      });

      const isAuc = watchMode === "auction";
      const rowsHtml = list.map(it => {
        const fs = firstSnap[it.code];
        const refPct = isAuc ? it.open_pct : it.pct;
        const deltaSinceFirst = (fs && fs.pct != null && refPct != null) ? (refPct - fs.pct) : null;
        const deltaTxt = deltaSinceFirst == null ? "-" : `${deltaSinceFirst >= 0 ? "+" : ""}${deltaSinceFirst.toFixed(2)}%`;
        const ops = `<button class="r-btn-xs go" onclick="window.jumpToDecision('${rEsc(it.code)}','${rEsc(it.theme)}','watch:${rEsc(it.code)}')">🔍去决策</button>
          <button class="r-btn-xs del" onclick="window._rDelWatch('${rEsc(it.code)}')" title="移除">✕</button>`;
        handoffStore[`watch:${it.code}`] = {
          code: it.code, name: it.name, theme: it.theme || "",
          source: isAuc ? "观察池 · 09:25竞价" : "观察池 · 盘中异动",
          signal: it.signal || "", sig_color: it.sig_color || "gray",
          sig_reason: it.sig_reason || "",
          role: it.is_core_role ? "核心身位/中军" : (it.cap_label || ""),
          cap_label: it.cap_label || "", float_cap_yi: it.float_cap_yi,
          threshold_hint: it.threshold_hint || "",
        };

        if (isAuc) {
          const baseMeta = [];
          if (it.track === "yizi") baseMeta.push("一字轨");
          else if (it.cap_label) baseMeta.push(it.cap_label + (it.float_cap_yi ? ` ${it.float_cap_yi}亿` : ""));
          if (it.prev_turnover != null) baseMeta.push(`昨换${it.prev_turnover}%`);
          if (it.prev_div) baseMeta.push("昨分歧");
          if (it.is_20cm) baseMeta.push("20cm");

          const volCell = it.track === "yizi"
            ? `<b>换${it.auc_turnover != null ? it.auc_turnover + "%" : "-"}</b><br><span class="muted" style="font-size:11px">${rEsc(it.threshold_hint || "")}</span>`
            : `<b>${it.burst_ratio != null ? it.burst_ratio + "%" : "-"}</b>${it.auc_turnover != null ? ` <span class="muted">(换${it.auc_turnover}%)</span>` : ""}<br><span class="muted" style="font-size:11px">${rEsc(it.threshold_hint || "")}</span>`;

          // 第4层客户端动态修正：09:20之后价格回落 <= -1% 降级预警
          let sigTxt = it.signal, sigCol = it.sig_color, sigTip = it.sig_reason || "";
          if (deltaSinceFirst != null && deltaSinceFirst <= -1.0 && sigCol === "green") {
            sigTxt = "⚠09:20后回落";
            sigCol = "yellow";
            sigTip = `较首次观测回落 ${deltaSinceFirst.toFixed(2)}%，原信号(${it.signal})已降级；` + sigTip;
          }

          return `<tr>
            <td><span class="mkt-tag ${it.market === 'HK' ? 'hk' : ''}" style="margin-right:4px">${it.market === 'HK' ? '港' : 'A'}</span><b>${rEsc(it.name)}</b> <span class="muted">${rEsc(it.code)}</span>${it.theme ? ` <span class="r-badge gray">${rEsc(it.theme)}</span>` : ""}<br><span class="muted" style="font-size:11px">${rEsc(baseMeta.join(" · "))}</span></td>
            <td class="num">${it.pre_close ?? "-"}<br><span class="muted" style="font-size:11px">5日${it.run5_pct != null ? `${it.run5_pct >= 0 ? "+" : ""}${it.run5_pct}%` : "-"}</span></td>
            <td class="num ${pctCls(it.open_pct)}"><b>${fmtPct(it.open_pct)}</b></td>
            <td class="num">${it.auction_amt_wan != null ? it.auction_amt_wan.toLocaleString() : "-"}</td>
            <td class="num">${volCell}</td>
            <td class="num ${pctCls(deltaSinceFirst)}">${deltaTxt}</td>
            <td class="num">${it.theme ? `${it.same_theme_high_open} 家` : "-"}</td>
            <td title="${rEsc(sigTip)}"><span class="r-badge ${sigCol}">${rEsc(sigTxt)}</span>${sigTip ? `<br><span class="muted" style="font-size:10px">${rEsc(sigTip.slice(0, 26))}${sigTip.length > 26 ? "…" : ""}</span>` : ""}</td>
            <td>${ops}</td>
          </tr>`;
        }
        return `<tr>
          <td><span class="mkt-tag ${it.market === 'HK' ? 'hk' : ''}" style="margin-right:4px">${it.market === 'HK' ? '港' : 'A'}</span><b>${rEsc(it.name)}</b> <span class="muted">${rEsc(it.code)}</span>${it.theme ? `<br><span class="r-badge gray" style="margin-top:2px">${rEsc(it.theme)}</span>` : ""}</td>
          <td class="num"><b>${it.price ?? "-"}</b></td>
          <td class="num ${pctCls(it.pct)}"><b>${fmtPct(it.pct)}</b></td>
          <td class="num ${pctCls(it.intraday_delta)}">${fmtPct(it.intraday_delta)}</td>
          <td class="num">${it.amount_yi}</td>
          <td class="num">${it.prorated_vr != null ? `<b>${it.prorated_vr}x</b>` : "-"}</td>
          <td class="num">${it.outer_ratio != null ? `${it.outer_ratio}%` : "-"}</td>
          <td>${it.price ? (it.above_vwap ? '<span class="pos">均线上</span>' : '<span class="neg">均线下</span>') : "-"}</td>
          <td class="num">${it.theme ? `${it.same_theme_up} 家` : "-"}</td>
          <td><span class="r-badge ${it.sig_color}">${rEsc(it.signal)}</span></td>
          <td>${ops}</td>
        </tr>`;
      }).join("");

      const thead = isAuc
        ? `<tr><th>股票 / 底座轨道</th><th class="num">昨收 / 5日</th><th class="num">竞价/开盘%</th><th class="num">竞价额(万)</th><th class="num">竞昨比 / 换手与区间</th><th class="num">09:20变化</th><th class="num">同题材高开</th><th>竞价信号 (悬停看依据)</th><th>操作</th></tr>`
        : `<tr><th>股票 / 主线</th><th class="num">现价</th><th class="num">涨幅%</th><th class="num">较开盘%</th><th class="num">成交额(亿)</th><th class="num">折算量比</th><th class="num">外盘%</th><th>分时均线</th><th class="num">同题材共振</th><th>异动信号</th><th>操作</th></tr>`;

      r$("#rWatchTbl").innerHTML = `<div class="tbl" style="max-height:320px"><table><thead>${thead}</thead><tbody>${rowsHtml}</tbody></table></div>`;
    } finally {
      watchBusy = false;
    }
  }
  window._rDelWatch = removeWatchStock;
  window._rQuickWatch = (code, theme, role) => addWatchStock(code, theme || "", null, role || "");

  /* ---------- ① + ② 全市场总览与主线 ---------- */
  async function loadOverview(force = false) {
    if (force) {
      r$("#rBtnRefreshAll").disabled = true;
      r$("#rBtnRefreshAll").textContent = "刷新中…";
    }
    try {
      const ov = await fetch(`/api/radar/overview${force ? "?refresh=1" : ""}`).then(r => r.json());
      if (ov.error) {
        r$("#rMacroBody").innerHTML = `<span class="muted">获取全市场数据失败：${rEsc(ov.error)}</span>`;
        return;
      }
      overviewData = ov;
      renderMacro(ov.macro);
      renderThemesSection(ov.themes);
      renderRightPanel();
    } catch (e) {
      r$("#rMacroBody").innerHTML = `<span class="muted">网络异常：${rEsc(String(e))}</span>`;
    } finally {
      if (r$("#rBtnRefreshAll")) {
        r$("#rBtnRefreshAll").disabled = false;
        r$("#rBtnRefreshAll").textContent = "🔄 刷新全市场数据";
      }
    }
  }

  function renderMacro(m) {
    if (!m) return;
    r$("#rMacroTime").textContent = `情绪日期 ${m.sentiment?.date || "-"} · 更新 ${m.updated_at || "-"}`;
    const s = m.sentiment || {};
    const ist = m.index_structure || {};
    const shS = ist.sh || {};
    const zzS = ist.zz1000 || {};
    const mar = m.margin || {};
    const drv = m.derivatives || {};
    const etf = m.etf_support || {};
    const br = m.breadth || {};
    const fxb = m.fx_bond || {};

    const idxHtml = (m.indices || []).map(x =>
      `<span class="anchor-pill">${rEsc(x.name)} <b class="${pctCls(x.pct)}">${fmtPct(x.pct)}</b>${x.amount_yi ? ` <span class="muted">${x.amount_yi}亿</span>` : ""}</span>`
    ).join("");
    const ovHtml = (m.overseas || []).map(x =>
      `<span class="anchor-pill">${rEsc(x.name.replace(/-Invesco$/, ""))} <b class="${pctCls(x.pct)}">${fmtPct(x.pct)}</b></span>`
    ).join("");

    // 1) 综合判断
    const vrList = (m.verdict_reasons || []).map(x => `<span>• ${rEsc(x)}</span>`).join(" ");

    // 2) 指数筹码与位置
    const zzWin = zzS.winner_pct;
    const shWin = shS.winner_pct;
    const winColor = (zzWin ?? shWin ?? 50) >= 82 ? "neg" : (zzWin ?? shWin ?? 50) <= 22 ? "pos" : "";
    const posStr = zzS.is_broken ? "⚠破MA10/20" : zzS.is_bear ? "空头压制" : zzS.is_uptrend ? "🟢均线多头" : "➖震荡整固";
    const resSupTxt = `${zzS.res_dist_pct != null ? `压+${zzS.res_dist_pct}%` : "压-"}/${zzS.sup_dist_pct != null ? `撑-${zzS.sup_dist_pct}%` : "撑-"}`;

    // 3) 衍生品恐慌温度
    const ivStr = drv.atm_iv != null ? `${drv.atm_iv}%${drv.iv_chg_1d != null ? ` (${drv.iv_chg_1d >= 0 ? "+" : ""}${drv.iv_chg_1d}%)` : ""}` : "-";
    const ivCls = drv.iv_surging ? "neg" : drv.iv_peaked ? "pos" : "";
    const imStr = drv.im_basis_pct != null ? `IM贴水 ${drv.im_basis_pct >= 0 ? "+" : ""}${drv.im_basis_pct}%${drv.im_basis_chg != null ? `(${drv.im_basis_chg >= 0 ? "+" : ""}${drv.im_basis_chg}%)` : ""}` : "IM基差 -";
    const delivTxt = drv.is_delivery_week ? " · ⚠交割周" : "";

    // 4) 两融与水量托底
    const marRatioTxt = mar.margin_buy_ratio != null ? `买占<b>${mar.margin_buy_ratio}%</b>` : "买占-";
    const marBalTxt = mar.margin_bal_yi != null ? `余${(mar.margin_bal_yi / 10000).toFixed(2)}万亿` : "两融-";
    const etfTxt = `300ETF ${etf.etf300_vr ?? "-"}x · 1000ETF ${etf.etf1000_vr ?? "-"}x${etf.etf_support_active ? " 🟢托底" : ""}`;

    // 5) 微观广度与风格
    const upTxt = br.up_cnt != null ? `上涨 <b>${br.up_cnt}</b> / 跌 ${br.dn_cnt ?? "-"}` : "全市场家数 -";
    const scVal = m.style_diff_1d;
    const scTxt = scVal != null ? `剪刀差 <b class="${pctCls(scVal)}">${scVal >= 0 ? "+" : ""}${scVal}%</b>` : "";

    // 6) 利率汇率与外围风险
    const cnhVal = fxb.usdcnh != null ? `${fxb.usdcnh}${fxb.usdcnh_pct != null ? ` (${fxb.usdcnh_pct >= 0 ? "+" : ""}${fxb.usdcnh_pct}%)` : ""}` : "-";
    const cnhCls = (fxb.usdcnh_pct ?? 0) >= 0.45 ? "neg" : "";
    const bondTxt = `CN10Y ${fxb.cn10y ?? "-"}% · US10Y ${fxb.us10y ?? "-"}%${fxb.us10y_chg5_bp != null ? `(${fxb.us10y_chg5_bp >= 0 ? "+" : ""}${fxb.us10y_chg5_bp}bp)` : ""}`;

    // 7) 短线接力与电风扇体检条
    const rf = m.relay_feedback || {};
    const promoTxt = rf.promo_rate != null ? `<b>${rf.promo_rate}%</b> <span class="muted">(${rf.promo_cnt ?? 0}/${rf.prev_lb2_cnt ?? 0})</span>` : "-";
    const retainTxt = rf.retain_total ? `<b>${rf.retain_cnt ?? 0}/${rf.retain_total}</b> <span class="muted">(${rf.retain_rate ?? "-"}%)</span>` : `<span class="muted">-</span>`;
    const siphonTxt = rf.top3_amt_share_pct != null
      ? `<b>${rf.top3_amt_share_pct}%</b> <span class="muted">(${rEsc(rf.siphon_label || "-")}${rf.siphon_delta != null ? ` ${rf.siphon_delta >= 0 ? "+" : ""}${rf.siphon_delta}%` : ""})</span>`
      : "-";
    const rfCls = m.regime_key === "quant_fan" || rf.broken_color === "red" ? "red" : (rf.broken_color === "green" && !rf.is_dispersed ? "green" : "warn");
    const rfTip = [
      rf.akill_samples && rf.akill_samples.length ? "断板大面：" + rf.akill_samples.join("、") : "",
      rf.prev_top3_items && rf.prev_top3_items.length ? "昨强留存：" + rf.prev_top3_items.map(x => `${x.name}(${x.today_pct != null ? (x.today_pct >= 0 ? "+" : "") + x.today_pct + "%" : "-"})`).join("、") : "",
      rf.top3_names && rf.top3_names.length ? "今日Top3虹吸：" + rf.top3_names.join("、") : "",
    ].filter(Boolean).join(" | ");

    r$("#rMacroBody").innerHTML = `
      <div class="macro-grid">
        <div>
          <div class="macro-kpis">
            <div class="mkpi">
              <div class="k">① 综合判断与硬仓位</div>
              <div class="v"><span class="r-badge ${rEsc(m.cycle_color)}" style="font-size:13px">${rEsc(m.cycle_stage)}</span></div>
              <div class="s"><b>${rEsc(m.position_advice)}</b><br><span style="font-size:10px">${vrList}</span></div>
            </div>
            <div class="mkpi">
              <div class="k">② 指数筹码与位置 (1000/上证)</div>
              <div class="v"><span class="${winColor}">获利 ${zzWin ?? "-"}%</span> <span class="muted" style="font-size:12px">/ ${shWin ?? "-"}%</span></div>
              <div class="s">${rEsc(posStr)} · ${rEsc(resSupTxt)} · 乖离${zzS.bias5_pct != null ? `${zzS.bias5_pct >= 0 ? "+" : ""}${zzS.bias5_pct}%` : "-"}</div>
            </div>
            <div class="mkpi">
              <div class="k">③ 衍生品恐慌温度 (IV/期指)</div>
              <div class="v ${ivCls}">IV ${rEsc(ivStr)}</div>
              <div class="s">${rEsc(imStr)}${delivTxt}</div>
            </div>
            <div class="mkpi">
              <div class="k">④ 两融杠杆与水量托底</div>
              <div class="v">${m.total_amt_yi} 亿 <span class="muted" style="font-size:12px">(${m.vol_ratio_5d ?? "-"}x)</span></div>
              <div class="s">${marBalTxt}(${marRatioTxt})<br>${rEsc(etfTxt)}</div>
            </div>
            <div class="mkpi">
              <div class="k">⑤ 微观广度与大小盘风格</div>
              <div class="v" style="font-size:13px">涨停 ${s.zt ?? "-"} · 跌停 <span class="${(s.dt || 0) >= 15 ? 'neg' : ''}">${s.dt ?? "-"}</span> · 炸${s.zb_rate ?? "-"}%</div>
              <div class="s">${upTxt} · 昨涨停${(s.prev_avg_pct ?? s.prev_avg) != null ? `${(s.prev_avg_pct ?? s.prev_avg) >= 0 ? "+" : ""}${s.prev_avg_pct ?? s.prev_avg}%` : "-"} · ${scTxt}</div>
            </div>
            <div class="mkpi">
              <div class="k">⑥ 汇率与中美利率锚</div>
              <div class="v ${cnhCls}" style="font-size:14px">CNH ${rEsc(cnhVal)}</div>
              <div class="s">${rEsc(bondTxt)}<br><span class="r-badge ${rEsc(m.style_color)}">${rEsc(m.style_label)}</span></div>
            </div>
          </div>
          <div class="anchor-list">${idxHtml}</div>
        </div>
        <div style="display:flex;flex-direction:column;justify-content:space-between">
          <div>
            <div class="muted" style="margin-bottom:4px">🌏 跨市场映射锚（港股科技 · 隔夜美股 AI / 新能源 / 中概）</div>
            <div class="anchor-list" style="margin-top:0">${ovHtml || '<span class="muted">暂无</span>'}</div>
          </div>
          <div class="cal-banner ${m.calendar?.status || 'green'}">
            <b>📅 宏观与流动性事件窗：</b>${rEsc(m.calendar?.label || "-")}
          </div>
        </div>
      </div>
      <div class="relay-banner ${rfCls}" title="${rEsc(rfTip)}">
        <b>⚡ 短线接力与电风扇体检：</b>
        <span>连板晋级 ${promoTxt}</span>
        <span class="relay-sep">|</span>
        <span>断板反馈 <span class="r-badge ${rEsc(rf.broken_color || 'gray')}">${rEsc(rf.broken_label || '-')}</span> <span class="muted">(A杀${rf.akill_cnt ?? 0}/${rf.broken_cnt ?? 0}·稳${rf.steady_cnt ?? 0})</span></span>
        <span class="relay-sep">|</span>
        <span>昨强留存 ${retainTxt}</span>
        <span class="relay-sep">|</span>
        <span>Top3成交虹吸 ${siphonTxt}</span>
      </div>`;
  }

  function renderThemesSection(td) {
    if (!td) return;
    r$("#rThsList").innerHTML = (td.ths_all || []).map(n => `<option value="${rEsc(n)}">`).join("");
    if (!selectedThemes.size && td.themes && td.themes.length) {
      const pick = td.themes.find(x => x.funnel_stage === "confirmed")
        || td.themes.find(x => x.funnel_stage !== "falsified")
        || td.themes[0];
      selectedThemes.set(pick.name, pick);
    }
    renderSelectedThemes();
    renderThemesTable();
  }

  function renderSelectedThemes() {
    const arr = [...selectedThemes.values()];
    r$("#rSelThemes").innerHTML = arr.length
      ? arr.map(t => `<span class="chip on" data-rm="${rEsc(t.name)}">${rEsc(t.name)} ✕</span>`).join("")
      : `<span class="muted">未选板块</span>`;
    document.querySelectorAll("#rSelThemes .chip").forEach(el => el.onclick = () => {
      selectedThemes.delete(el.dataset.rm);
      renderSelectedThemes();
      renderThemesTable();
    });
  }

  function renderThemesTable() {
    const td = overviewData && overviewData.themes;
    const list = (td && td.themes) || [];
    const strip = r$("#rSuperStrip");
    if (strip && td) {
      const mb = td.market_bench || {};
      const sup = td.super_summary || [];
      const slots = mb.early30_slots || [];
      const slotTxt = slots.filter(k => k !== "latest").map(k => k.replace("snap_", "").replace(/^(\d{2})(\d{2})$/, "$1:$2")).join("/");
      const e30Badge = slotTxt ? ` · 早盘快照 <b>${rEsc(slotTxt)}</b>` : ` · <span class="muted">09:30自动采早盘</span>`;
      const spVal = mb.style_spread;
      const spTxt = spVal != null ? ` · 剪刀差 <b class="${pctCls(spVal)}">${spVal >= 0 ? "+" : ""}${spVal}%</b>` : "";
      const linkTxt = mb.macro_link_tip ? ` · <b>大盘联动：${rEsc(mb.macro_link_tip)}</b>` : "";
      const benchPill = `<span class="anchor-pill"><b>水量标尺</b> · 沪深300 <b class="${pctCls(mb.hs300_pct)}">${fmtPct(mb.hs300_pct)}</b> · 中证1000 <b class="${pctCls(mb.zz1000_pct)}">${fmtPct(mb.zz1000_pct)}</b>${spTxt} · 涨停 <b>${mb.total_zt ?? "-"}</b>(门槛≥${mb.zt_req ?? "-"})${e30Badge}${linkTxt}${mb.lhb_is_today === false ? ` · <span class="muted">今日榜未出</span>` : ""}</span>`;
      const supPills = sup.map((s, idx) => {
        const lhbStr = s.total_lhb_wan ? ` · 榜<b class="${pctCls(s.total_lhb_wan)}">${s.total_lhb_wan > 0 ? "+" : ""}${(s.total_lhb_wan / 10000).toFixed(2)}亿</b>` : "";
        const amtStr = s.total_amt_yi ? ` · ${s.total_amt_yi}亿` : "";
        return `<span class="anchor-pill" title="分支：${rEsc((s.branches || []).join('、'))} | 增量资金母题分：${s.super_capital_score ?? '-'}"><b>No.${idx + 1}【${rEsc(s.super_theme)}】</b> ${s.total_zt}板${amtStr}${lhbStr} · 最强分支 <b>${rEsc(s.best_branch)}</b>${s.top_excess_pct != null ? ` (<span class="${pctCls(s.top_excess_pct)}">${s.top_excess_pct >= 0 ? "+" : ""}${s.top_excess_pct}%</span>)` : ""}</span>`;
      }).join("");
      const noiseList = td.excluded_noise || [];
      const noisePill = noiseList.length
        ? `<span class="anchor-pill" style="opacity:.85" title="已自动硬剔除的非产业事件/属性/地域伪概念">🚫已剔除伪概念：${rEsc(noiseList.slice(0, 6).join("、"))}${noiseList.length > 6 ? "…" : ""}</span>`
        : "";
      strip.innerHTML = benchPill + supPills + noisePill;
    }
    if (!list.length) {
      r$("#rThemesTbl").innerHTML = `<span class="muted">暂无主线板块数据</span>`;
      return;
    }
    const renderRow = t => {
      const checked = selectedThemes.has(t.name);
      const bPct = t.breadth_pct;
      const bCls = bPct == null ? "gray" : bPct >= 60 ? "green" : bPct < 45 ? "red" : "yellow";
      const e30 = t.early30_zt || 0;
      const ztDtTxt = `<b>${t.zt_count || 0}</b>板${e30 ? `<span class="pos">(${e30}早)</span>` : ""}${t.max_lb >= 2 ? `·${t.max_lb}连` : ""}<br><span class="muted" style="font-size:11px">炸${t.zb_count || 0}${t.dt_count ? ` / <span class="neg">跌${t.dt_count}</span>` : ""}</span>`;
      const tip = [
        t.d2_verdict ? `漏斗判定：${t.d2_verdict}` : "",
        t.anchor_tip ? t.anchor_tip : "",
        (t.board_ret5 != null || t.board_ret8 != null) ? `板块5日${t.board_ret5 != null ? (t.board_ret5 >= 0 ? "+" : "") + t.board_ret5 + "%" : "-"}/8日${t.board_ret8 != null ? (t.board_ret8 >= 0 ? "+" : "") + t.board_ret8 + "%" : "-"}${t.kline_persist_days != null ? `·近8日跑赢${t.kline_persist_days}天` : ""}${t.amt_ratio_3d != null ? `·3日量比${t.amt_ratio_3d}x` : ""}` : "",
        t.cluster_rep ? `与[${t.cluster_rep}]同票重合${t.cluster_overlap || 100}%` : "",
        t.leaders_top && t.leaders_top.length ? "前排：" + t.leaders_top.join("、") : "",
        t.bad_leaders && t.bad_leaders.length ? "大面/跌停：" + t.bad_leaders.join("、") : "",
      ].filter(Boolean).join(" | ");
      if (t.leader_code) {
        handoffStore[`theme:${t.leader_code}`] = {
          code: t.leader_code, name: t.leader_name, theme: t.name,
          source: `主线榜 · ${t.name}`, signal: `${t.tier_tag || t.status_tag || ""} · ${t.rhythm_tag || ""}`,
          sig_color: t.tier_color || t.status_color || "gray",
          sig_reason: [t.d2_verdict, ...(t.leaders_top || [])].filter(Boolean).join(" / "), role: "主线领涨核心",
        };
      }
      const bLbl = (t.bench_name || "中证1000").replace("中证", "").replace("沪深", "HS");
      const exTxt = t.excess_pct != null ? `<br><span class="${pctCls(t.excess_pct)}" style="font-size:11px">超${rEsc(bLbl)}${t.excess_pct >= 0 ? "+" : ""}${t.excess_pct}%</span>` : "";
      const e30Ex = t.early30_excess_pct != null ? `<br><span class="${pctCls(t.early30_excess_pct)}" style="font-size:10px">早${t.early30_excess_pct >= 0 ? "+" : ""}${t.early30_excess_pct}%</span>` : "";
      const dupTxt = t.is_cluster_dup && t.cluster_rep ? ` <span class="muted" style="font-size:10px">同${rEsc(t.cluster_rep)}${t.cluster_overlap ? `(${t.cluster_overlap}%)` : ""}</span>` : "";
      const subTxt = (t.sub_branches && t.sub_branches.length) ? `<br><span class="muted" style="font-size:10px">分支：${rEsc(t.sub_branches.join(" / "))}</span>` : "";
      const cycleWarn = t.cycle_pos_tag === "高位老周期" ? ` <span class="r-badge yellow" style="margin-top:2px" title="板块8日/中军5日涨幅高或已强多日，警惕高位兑现">⚠高位周期</span>` : "";
      const fadeWarn = (t.today_fade && t.funnel_stage !== "falsified") ? ` <span class="r-badge red" style="margin-top:2px" title="板块当日高开低走或显著收阴，防日内兑现">⚠高开兑现</span>` : "";
      const attCls = t.attack_pass ? "pos" : "muted";
      const capCls = t.capacity_pass ? "pos" : "muted";
      const zjScore = t.score_capital != null ? Math.round(t.score_capital) : Math.round(t.score_capacity || 0);
      const zjCls = zjScore >= 68 ? "pos" : zjScore < 40 ? "muted" : "";
      const lhbMini = t.lhb_net_wan ? ` <span class="${pctCls(t.lhb_net_wan)}" style="font-size:10px">榜${t.lhb_net_wan > 0 ? "+" : ""}${(t.lhb_net_wan / 10000).toFixed(1)}亿</span>` : "";
      const orthHtml = `<span style="font-size:11px"><b class="${zjCls}">资${zjScore}</b> · <b class="${attCls}">攻${Math.round(t.score_attack || 0)}</b> · <b class="${capCls}">容${Math.round(t.score_capacity || 0)}</b></span><br><span class="r-badge ${bCls}">宽${bPct != null ? bPct + "%" : "-"}</span>${lhbMini}`;
      const ancHtml = t.anchor_label ? `<span style="font-size:11px">${rEsc(t.anchor_label)}</span><br><span class="muted" style="font-size:10px">占${t.amt_share_pct != null ? t.amt_share_pct + "%" : "-"} (${t.amt_yi}亿)</span>` : `<span class="muted" style="font-size:11px">${t.amt_yi}亿(占${t.amt_share_pct != null ? t.amt_share_pct + "%" : "-"})</span>`;
      const objDays = t.obj_persist_days != null ? t.obj_persist_days : (t.persist_days || 1);
      const amtRatioTxt = t.amt_ratio_3d != null ? ` <span class="muted" style="font-size:10px">量${t.amt_ratio_3d}x</span>` : "";
      const persistHtml = t.kline_persist_days != null
        ? `近8日强<b>${t.kline_persist_days}</b>天${t.board_ret5 != null ? ` <span class="${pctCls(t.board_ret5)}" style="font-size:10px">5日${t.board_ret5 >= 0 ? "+" : ""}${t.board_ret5}%</span>` : ""}${amtRatioTxt}`
        : `${objDays}天<span class="muted" style="font-size:10px">(母${t.super_persist_days || objDays}天)</span>${amtRatioTxt}`;
      return `<tr class="clickable" data-tn="${rEsc(t.name)}" title="${rEsc(tip)}">
        <td><input type="checkbox" class="r-th-chk" data-tn="${rEsc(t.name)}" ${checked ? "checked" : ""} style="width:auto"></td>
        <td><b>${rEsc(t.name)}</b> <span class="muted" style="font-size:10px">[${rEsc(t.super_theme || "")}]</span><br><span class="r-badge ${rEsc(t.tier_color || t.status_color || 'gray')}" style="margin-top:2px">${rEsc(t.tier_tag || t.status_tag || t.source)}</span>${cycleWarn}${fadeWarn}${dupTxt}${subTxt}</td>
        <td><span class="r-badge ${rEsc(t.rhythm_color || 'gray')}">${rEsc(t.rhythm_tag || "-")}</span></td>
        <td class="num ${pctCls(t.pct)}"><b>${fmtPct(t.pct)}</b>${exTxt}${e30Ex}</td>
        <td class="num">${orthHtml}</td>
        <td>${ztDtTxt}</td>
        <td>${ancHtml}</td>
        <td>${persistHtml}<br><span class="r-badge ${t.seesaw_tag.includes('吸金') ? 'green' : t.seesaw_tag.includes('流出') ? 'red' : 'gray'}" style="margin-top:2px">${rEsc(t.seesaw_tag)}</span></td>
        <td>${t.leader_code ? `<a href="javascript:void(0)" onclick="event.stopPropagation();window.jumpToDecision('${rEsc(t.leader_code)}','${rEsc(t.name)}','theme:${rEsc(t.leader_code)}')">${rEsc(t.leader_name)}</a>` : "-"}${t.bad_leaders && t.bad_leaders.length ? `<br><span class="neg" style="font-size:10px">⚠${rEsc(t.bad_leaders[0])}</span>` : ""}</td>
      </tr>`;
    };

    const gConfirmed = list.filter(x => x.funnel_stage === "confirmed");
    const gD1 = list.filter(x => x.funnel_stage === "d1_watch");
    const gFalsified = list.filter(x => x.funnel_stage === "falsified" || (x.was_prev_injected && (x.zt_count || 0) === 0 && (x.pct ?? 0) <= 0));
    const falsifiedSet = new Set(gFalsified.map(x => x.name));
    const gOther = list.filter(x => x.funnel_stage !== "confirmed" && x.funnel_stage !== "d1_watch" && !falsifiedSet.has(x.name));

    const theadHtml = `<thead><tr><th>选</th><th>主线板块 / 级别与母题</th><th>当日节奏</th><th class="num">涨幅 / 超额</th><th class="num">资金 / 攻 / 容</th><th>涨停(10点前)/炸/跌</th><th>真实中军(5日)</th><th>客观持续 / 跷跷板</th><th>领涨核心</th></tr></thead>`;

    const todaySectionsHtml = [
      ...(gConfirmed.length ? [
        `<tr class="funnel-sep green"><td colspan="9">👑 已确认增量资金主线（过 D2/D3 承接考试 · 可做鱼身：<b>${gConfirmed.length}</b> 个）</td></tr>`,
        gConfirmed.map(renderRow).join(""),
      ] : []),
      ...(gD1.length ? [
        `<tr class="funnel-sep yellow"><td colspan="9">👀 D1 首日增量观察池（今日真资金进场 · 仅看戏，等明日分歧承接验真：<b>${gD1.length}</b> 个）</td></tr>`,
        gD1.map(renderRow).join(""),
      ] : []),
      ...(gOther.length ? [
        `<tr class="funnel-sep gray"><td colspan="9">⚖ 今日活跃支线 / 同源细分分支（<b>${gOther.length}</b> 个）</td></tr>`,
        gOther.map(renderRow).join(""),
      ] : []),
    ].join("") || `<tr><td colspan="9" class="muted" style="text-align:center;padding:8px">今日暂无活跃产业资金主线</td></tr>`;

    const prevBlockHtml = gFalsified.length
      ? `<div style="margin-top:10px;border-top:1px dashed var(--line-strong);padding-top:8px">
          <div class="muted" style="font-size:12px;margin-bottom:5px">📉 <b>昨日主线追踪 & 一日游证伪区</b>（已与今日增量资金主线物理隔离 · 共 <b>${gFalsified.length}</b> 个）</div>
          <div class="tbl" style="max-height:190px"><table>${theadHtml}<tbody>${gFalsified.map(renderRow).join("")}</tbody></table></div>
        </div>`
      : "";

    r$("#rThemesTbl").innerHTML = `<div class="tbl" style="max-height:380px"><table>
      ${theadHtml}
      <tbody>${todaySectionsHtml}</tbody>
    </table></div>${prevBlockHtml}`;

    const byName = new Map(list.map(x => [x.name, x]));
    document.querySelectorAll(".r-th-chk").forEach(chk => {
      chk.onclick = e => e.stopPropagation();
      chk.onchange = () => {
        const nm = chk.dataset.tn;
        if (chk.checked) {
          if (selectedThemes.size >= 3) {
            chk.checked = false;
            return alert("一次最多选择 3 个主线板块");
          }
          selectedThemes.set(nm, byName.get(nm));
        } else {
          selectedThemes.delete(nm);
        }
        renderSelectedThemes();
      };
    });
  }

  /* ---------- 右侧：龙虎榜资金三榜 + 连板梯队 ---------- */
  function renderRightPanel() {
    const td = overviewData && overviewData.themes;
    if (!td) return;
    if (rightPanelTab === "lhb") {
      const mp = {
        res: {list: td.lhb_resonance || [], empty: "最近交易日暂无机构+游资共振净买入上榜"},
        hot: {list: td.lhb_hotmoney || [], empty: "暂无多路游资合力净买入上榜"},
        warn: {list: td.lhb_warning || [], empty: "暂无大幅净卖出 / 机构砸盘预警"},
      }[lhbSubTab];
      if (!mp.list.length) {
        r$("#rRightBody").innerHTML = `<div class="muted" style="padding:16px 0">${mp.empty}</div>`;
        return;
      }
      const rowsHtml = mp.list.map(x => {
        handoffStore[`lhb:${x.code}`] = {
          code: x.code, name: x.name, theme: "",
          source: "龙虎榜资金三榜",
          signal: `${x.net_wan >= 0 ? "净买" : "净卖"}${Math.abs(x.net_wan).toFixed(0)}万`,
          sig_color: x.net_wan > 0 ? "green" : "red",
          sig_reason: x.desc || "", role: "龙虎榜异动",
        };
        return `<tr>
        <td><b>${rEsc(x.name)}</b> <span class="muted">${rEsc(x.code)}</span><br><span class="muted" style="font-size:11px">${rEsc(x.desc)}</span></td>
        <td class="num ${pctCls(x.pct)}">${fmtPct(x.pct)}</td>
        <td class="num ${pctCls(x.net_wan)}"><b>${x.net_wan > 0 ? "+" : ""}${x.net_wan.toLocaleString()}</b></td>
        <td class="num">${x.buy_ratio != null ? x.buy_ratio + "%" : "-"}</td>
        <td>
          <button class="r-btn-xs add" onclick="window._rQuickWatch('${rEsc(x.code)}','龙虎榜')">+观察</button>
          <button class="r-btn-xs go" onclick="window.jumpToDecision('${rEsc(x.code)}','','lhb:${rEsc(x.code)}')">决策</button>
        </td>
      </tr>`;
      }).join("");
      r$("#rRightBody").innerHTML = `<div class="muted" style="font-size:11px;margin-bottom:5px">龙虎榜日期：${rEsc(td.lhb_date || "-")}</div>
        <div class="tbl" style="max-height:365px"><table>
          <thead><tr><th>股票 / 席位解读</th><th class="num">涨幅%</th><th class="num">净买(万)</th><th class="num">买占</th><th>操作</th></tr></thead>
          <tbody>${rowsHtml}</tbody>
        </table></div>`;
    } else {
      const lad = td.ladder || [];
      if (!lad.length) {
        r$("#rRightBody").innerHTML = `<div class="muted" style="padding:16px 0">暂无连板/涨停梯队数据</div>`;
        return;
      }
      const html = lad.map(g => {
        const showStks = g.boards === 1 ? g.stocks.slice(0, 12) : g.stocks;
        const more = g.boards === 1 && g.stocks.length > 12 ? `<span class="muted"> 等共${g.count}只</span>` : "";
        return `<div class="ladder-row">
          <div class="ladder-lv">${g.boards}板 (${g.count})</div>
          <div class="ladder-stks">${showStks.map(s =>
            `<span class="ladder-tag" title="${rEsc(s.industry)} · 首封${rEsc(s.first_time)} · 封单${s.seal_yi}亿 · 炸板${s.zha}次" onclick="window._rQuickWatch('${rEsc(s.code)}','${rEsc(s.industry)}')">
              <b>${rEsc(s.name)}</b><span class="muted">${rEsc(s.industry)}</span>${s.seal_yi >= 1 ? `<span class="pos">${s.seal_yi}亿</span>` : ""}
            </span>`
          ).join("")}${more}</div>
        </div>`;
      }).join("");
      r$("#rRightBody").innerHTML = `<div class="muted" style="font-size:11px;margin-bottom:5px">点击任意涨停标的直接加入核心观察池（日期 ${rEsc(td.trade_date || "-")}）</div>
        <div class="tbl" style="max-height:365px">${html}</div>`;
    }
  }

  /* ---------- ③ + ④ 核心候选池筛选与排雷 ---------- */
  async function runScreen() {
    if (!selectedThemes.size) return alert("请先在左侧主线板块榜勾选至少 1 个板块");
    const themes = [...selectedThemes.values()];
    r$("#rBtnScreen").disabled = true;
    r$("#rPbarWrap").style.display = "block";
    r$("#rPbar").style.width = "10%";
    r$("#rPmsg").textContent = "启动筛选任务…";
    try {
      const resp = await fetch("/api/radar/screen", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({themes}),
      }).then(r => r.json());
      if (resp.error) { alert(resp.error); r$("#rBtnScreen").disabled = false; return; }
      const poll = async () => {
        const j = await fetch("/api/radar/job/" + resp.job).then(r => r.json());
        r$("#rPbar").style.width = (j.pct || 0) + "%";
        r$("#rPmsg").textContent = j.msg || "";
        if (j.status === "running") return setTimeout(poll, 700);
        r$("#rBtnScreen").disabled = false;
        if (j.status === "error") {
          r$("#rPmsg").textContent = "筛选出错：" + j.error;
          return;
        }
        r$("#rPmsg").textContent = "筛选完成";
        setTimeout(() => { if (!r$("#rBtnScreen").disabled) r$("#rPbarWrap").style.display = "none"; }, 2000);
        screenResult = j.result;
        r$("#rFilterBar").style.display = "flex";
        renderCandidates();
      };
      poll();
    } catch (e) {
      r$("#rBtnScreen").disabled = false;
      r$("#rPmsg").textContent = "筛选请求异常";
    }
  }

  function renderCandidates() {
    if (!screenResult) return;
    let list = [...(screenResult.candidates || [])];
    if (candRoleFilter === "leader") list = list.filter(x => x.is_leader);
    else if (candRoleFilter === "anchor") list = list.filter(x => x.is_anchor);
    else if (candRoleFilter === "core_both") list = list.filter(x => x.is_leader || x.is_anchor);
    if (r$("#fHideTail")?.checked) list = list.filter(x => x.is_leader || x.is_anchor || x.role_key !== "tail");
    if (r$("#fChipOk")?.checked) list = list.filter(x => x.chip?.status !== "red");
    if (r$("#fNoQuant")?.checked) list = list.filter(x => (x.quant_trap?.count ?? 0) < 6);
    if (r$("#fNoSupply")?.checked) list = list.filter(x => !x.has_supply_risk);
    if (r$("#fConsensus")?.checked) list = list.filter(x => x.has_consensus);

    const sortBy = r$("#fSort")?.value || "score";
    list.sort((a, b) => {
      if (sortBy === "pct") return (b.pct ?? -999) - (a.pct ?? -999);
      if (sortBy === "amt_yi") return (b.amt_yi ?? 0) - (a.amt_yi ?? 0);
      if (sortBy === "overhang") return (a.chip?.overhang_pct ?? 999) - (b.chip?.overhang_pct ?? 999);
      if (sortBy === "vr") return (b.vol_ratio_5d ?? 0) - (a.vol_ratio_5d ?? 0);
      return (b.score ?? 0) - (a.score ?? 0);
    });

    r$("#rCandMeta").textContent = `主线：${(screenResult.themes || []).join(" / ")} · 显示 ${list.length}/${screenResult.total} 只 · ${screenResult.generated_at}`;
    if (!list.length) {
      r$("#rCandTbl").innerHTML = `<div class="muted" style="padding:14px 0">当前过滤条件下无匹配标的，可放宽上方过滤条件。</div>`;
      return;
    }
    const rowsHtml = list.map(x => {
      const capParts = [];
      if (x.outer_ratio != null) capParts.push(`外盘 ${x.outer_ratio}%`);
      if (x.seal_yi > 0) capParts.push(`封单 ${x.seal_yi}亿`);
      if (x.lhb_tag) capParts.push(x.lhb_tag);
      if (x.benign_div && x.benign_div_label) capParts.push(x.benign_div_label);
      const supHtml = (x.supply_tags && x.supply_tags.length)
        ? x.supply_tags.map(t => `<span class="r-badge ${t.includes('💣') ? 'red' : 'yellow'}" style="margin:1px">${rEsc(t)}</span>`).join(" ")
        : `<span class="r-badge green">🟢干净</span>`;

      handoffStore[`cand:${x.code}`] = {
        code: x.code, name: x.name, theme: x.theme || "",
        source: "主线核心候选池",
        signal: `${x.role} · ${x.score}分`,
        sig_color: x.score >= 75 ? "green" : x.score >= 55 ? "yellow" : "gray",
        sig_reason: `筹码:${x.chip?.label || "-"} | 异动:${x.reg_risk?.label || "-"}`,
        role: x.role || "",
        audit: {
          code: x.code, name: x.name, market: "A",
          chip: x.chip, reg_risk: x.reg_risk, quant_trap: x.quant_trap,
          temperament: x.temperament, ret5: x.ret5, vol_ratio_5d: x.vol_ratio_5d,
          supply_tags: x.supply_tags || [], has_supply_risk: !!x.has_supply_risk,
          lhb_tag: x.lhb_tag || "",
        },
      };
      const roleHtml = (x.role_badges && x.role_badges.length)
        ? x.role_badges.map(b => `<span class="r-badge ${rEsc(b.color || 'gray')}" style="margin:1px">${rEsc(b.text)}</span>`).join(" ")
        : `<span class="r-badge ${x.role_key === 'dragon' ? 'red' : x.role_key === 'core' || x.role_key === 'vanguard' ? 'yellow' : 'gray'}">${rEsc(x.role)}</span>`;
      const capTxt = x.fcap_yi != null ? ` · ${Math.round(x.fcap_yi)}亿` : "";
      const ftTxt = x.first_time ? ` · 首封${x.first_time}` : "";
      return `<tr>
        <td><b>${x.score}</b></td>
        <td><b>${rEsc(x.name)}</b> <span class="muted">${rEsc(x.code)}</span><br><span class="muted" style="font-size:11px">${rEsc(x.theme)}${capTxt}${ftTxt} · 5日${x.ret5 >= 0 ? "+" : ""}${x.ret5}%</span></td>
        <td class="wrap-col">${roleHtml}</td>
        <td class="num">${x.price ?? "-"}<br><span class="${pctCls(x.pct)}"><b>${fmtPct(x.pct)}</b></span></td>
        <td class="num">${x.amt_yi}亿<br><span class="muted">量比 ${x.vol_ratio_5d}x</span></td>
        <td><span class="r-badge ${x.chip.status}">${rEsc(x.chip.label)}</span></td>
        <td class="wrap-col">${capParts.length ? capParts.map(p => `<div style="font-size:11px">${rEsc(p)}</div>`).join("") : `<span class="muted">普通换手</span>`}</td>
        <td><span class="r-badge ${x.reg_risk.status}">${rEsc(x.reg_risk.label)}</span></td>
        <td><span class="r-badge ${x.quant_trap.status}">${rEsc(x.quant_trap.label)}</span></td>
        <td><span class="r-badge ${x.temperament.status}">${rEsc(x.temperament.label)}</span></td>
        <td class="wrap-col">${supHtml}</td>
        <td>
          <button class="r-btn-xs add" onclick="window._rQuickWatch('${rEsc(x.code)}','${rEsc(x.theme)}','${rEsc(x.role_key)}')">+观察池</button>
          <button class="r-btn-xs go" onclick="window.jumpToDecision('${rEsc(x.code)}','${rEsc(x.theme)}','cand:${rEsc(x.code)}')">🔍去买入决策</button>
        </td>
      </tr>`;
    }).join("");

    r$("#rCandTbl").innerHTML = `<div class="tbl" style="max-height:480px"><table>
      <thead><tr><th>分</th><th>股票 / 主线</th><th>核心角色</th><th class="num">现价 / 涨幅</th><th class="num">成交 / 量比</th><th>筹码阻力(120日)</th><th>资金强度与共识</th><th>监管异动线</th><th>量化收割率(30日)</th><th>股性(1年)</th><th>供给暗雷</th><th>操作</th></tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table></div>`;
  }

  /* ---------- 顶栏视图切换与跨页跳转 ---------- */
  window.switchTab = function switchTab(tab) {
    activeTab = tab === "decision" ? "decision" : "radar";
    try { localStorage.setItem("heat_active_tab", activeTab); } catch (e) {}
    const vr = r$("#viewRadar"), wd = r$("#wrap"), bh = r$("#btnHist");
    const tr = r$("#tabRadar"), td = r$("#tabDecision");
    if (tr) tr.classList.toggle("active", activeTab === "radar");
    if (td) td.classList.toggle("active", activeTab === "decision");

    if (activeTab === "radar") {
      if (vr) vr.style.display = "block";
      if (wd) wd.style.display = "none";
      if (bh) bh.style.display = "none";
      renderScaffold();
      if (!radarInited) {
        radarInited = true;
        refreshMonitor();
        loadOverview(false);
      } else {
        refreshMonitor();
      }
      restartWatchTimer();
    } else {
      if (vr) vr.style.display = "none";
      if (wd) wd.style.display = "";
      if (bh) bh.style.display = "";
      if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
      setTimeout(() => {
        window.dispatchEvent(new Event("resize"));
        if (typeof drawMiniCharts === "function" && typeof rtData !== "undefined" && rtData) {
          drawMiniCharts(rtData);
        }
      }, 40);
    }
  };

  /* ---------- 选股雷达 -> 买入决策：5 步闭环联动安检 ---------- */
  let microcapState = { data: null, ts: 0, loading: false, failed: false };
  function loadMicrocap(force = false) {
    const now = Date.now();
    if (microcapState.loading) return;
    if (!force && microcapState.data && (now - microcapState.ts) < 30000) return;
    microcapState.loading = true;
    fetch("/api/radar/microcap")
      .then(r => r.json())
      .then(d => {
        microcapState.loading = false;
        if (d && d.ok && d.pct != null) {
          microcapState.data = d;
          microcapState.ts = Date.now();
          microcapState.failed = false;
        } else {
          microcapState.failed = true;
        }
        if (activeLoop) renderLoopBox();
      })
      .catch(() => {
        microcapState.loading = false;
        microcapState.failed = true;
        if (activeLoop) renderLoopBox();
      });
  }

  function renderLoopBox() {
    const box = r$("#radarLoopBox");
    if (!box) return;
    syncLoopToggle();
    if (!activeLoop) { box.innerHTML = ""; return; }

    const L = activeLoop;
    const rtOk = (typeof rtData !== "undefined" && rtData && rtData.stock && rtData.stock.code === L.code) ? rtData : null;
    const curRun = (typeof current !== "undefined" && current && current.meta && current.meta.code === L.code) ? current : null;
    const aud = L.audit;

    // 收起状态：保留一条精简条 + 展开入口，避免“收起后找不到入口”永远丢失闭环安检卡
    if (loopCollapsed) {
      const nm = (rtOk && rtOk.stock && rtOk.stock.name) || L.name || (aud && aud.name) || L.code;
      box.innerHTML = `<div class="loop-card loop-slim">
        <div class="loop-head" style="margin-bottom:0">
          <div class="loop-title">
            <span>🔗 雷达闭环安检：${rEsc(nm)}(${rEsc(L.code)})</span>
            <span class="r-badge gray">已收起</span>
            ${L.theme ? `<span class="r-badge gray">主线：${rEsc(L.theme)}</span>` : ""}
          </div>
          <div class="loop-ops">
            <button id="btnLoopExpand">展开安检 ▾</button>
            <button class="ghost" id="btnLoopBack">← 回选股雷达</button>
            <button class="ghost" id="btnLoopRemove" title="移除本只股票的闭环安检上下文">✕ 移除</button>
          </div>
        </div>
      </div>`;
      const bExp = r$("#btnLoopExpand");
      if (bExp) bExp.onclick = () => { loopCollapsed = false; saveLoopCtx(); renderLoopBox(); };
      const bBackC = r$("#btnLoopBack");
      if (bBackC) bBackC.onclick = () => window.switchTab("radar");
      const bRm = r$("#btnLoopRemove");
      if (bRm) bRm.onclick = () => { activeLoop = null; loopCollapsed = false; saveLoopCtx(); renderLoopBox(); };
      return;
    }

    // 1) 大盘情绪门禁
    let s1 = {st: "gray", val: "⏳ 读取中", det: "等待实时行情返回大盘情绪…"};
    if (rtOk && rtOk.sentiment) {
      const se = rtOk.sentiment;
      if (se.market === "HK") {
        const ht = se.hstech_pct ?? 0;
        s1 = ht <= -2 ? {st: "red", val: `🔴恒科 ${ht}%`, det: "港股科技偏弱，防守为主"}
          : ht >= 0.8 ? {st: "green", val: `🟢恒科 +${ht}%`, det: "港股大盘环境配合"}
          : {st: "yellow", val: `🟡恒科 ${ht >= 0 ? "+" : ""}${ht}%`, det: "港股震荡，看个股承接"};
      } else {
        const dt = se.dt ?? 0, zb = se.zb_rate ?? 0, zt = se.zt ?? 0;
        if (dt >= 25) s1 = {st: "red", val: `🔴红灯否决(跌停${dt}家)`, det: `涨停${zt} · 炸板率${zb}% · 大盘退潮严禁追买`};
        else if (zb >= 40) s1 = {st: "yellow", val: `🟡炸板偏高(${zb}%)`, det: `涨停${zt} · 跌停${dt} · 分歧剧烈慎追高`};
        else s1 = {st: "green", val: `🟢环境允许(跌停${dt}家)`, det: `涨停${zt} · 炸板率${zb}% · 最高${se.max_lb ?? "-"}板`};
      }
    }

    // 2) 板块共振与身位
    let s2 = {st: "gray", val: L.role || "⏳ 待同步", det: L.theme ? `主线「${L.theme}」等待板块/同伴快照` : "点右上方运行完整验证可锁定同伴篮子"};
    if (rtOk) {
      const ps = rtOk.peers_summary;
      const bl = rtOk.board_live;
      if (ps) {
        const upR = ps.up_ratio ?? 0, gap = ps.gap;
        const gapTxt = gap != null ? ` · 偏离${gap >= 0 ? "+" : ""}${gap}%` : "";
        if (upR >= 60 && (gap == null || gap >= 0)) {
          s2 = {st: "green", val: `🟢共振领涨(占比${upR}%)`, det: `同伴${ps.up}/${ps.total}涨 · 涨停${ps.zt}家${gapTxt}`};
        } else if (upR < 45) {
          s2 = {st: "red", val: `🔴板块弱(占比${upR}%)`, det: `同伴${ps.up}/${ps.total}涨${gapTxt} · 无板块共振支撑`};
        } else {
          s2 = {st: "yellow", val: `🟡弱修复(占比${upR}%)`, det: `同伴${ps.up}/${ps.total}涨${gapTxt}${L.role ? " · " + L.role : ""}`};
        }
      } else if (bl) {
        s2 = {st: "yellow", val: `🟡主板块 ${bl["板块涨幅"] || "-"}`, det: `涨跌${bl["涨跌家数"] || "-"}${L.role ? " · " + L.role : ""}（点「完整验证」核验同伴占比）`};
      }
    }

    // 3) 分时 VWAP 承接质量
    let s3 = {st: "gray", val: "⏳ 读取分时中", det: "拉取 1 分钟均价线与内外盘…"};
    if (rtOk) {
      const stk = rtOk.stock || {}, intra = rtOk.intraday;
      const wp = stk.wp || 0, np = stk.np || 0;
      const outR = (wp + np) > 0 ? Math.round(wp / (wp + np) * 1000) / 10 : null;
      const outTxt = outR != null ? ` · 外盘${outR}%` : "";
      if (intra && intra.above_vwap_now != null) {
        if (intra.above_vwap_now && (outR == null || outR >= 52)) {
          s3 = {st: "green", val: `🟢真承接(站稳均线)`, det: `全天均线上${intra.above_vwap_pct ?? "-"}%${outTxt} · 现${stk.price}`};
        } else if (intra.above_vwap_now) {
          s3 = {st: "yellow", val: `🟡站上均线(分歧)`, det: `均线上${intra.above_vwap_pct ?? "-"}%${outTxt} · 需防冲高回落`};
        } else {
          s3 = {st: "red", val: `🔴均线下承压`, det: `现价${stk.price}低于均价${intra.latest_vwap ?? "-"}${outTxt} · 防反抽诱多`};
        }
      } else if (stk.price && stk.avg) {
        s3 = stk.price >= stk.avg
          ? {st: "green", val: `🟢日内均线上`, det: `现价${stk.price} ≥ 均价${stk.avg}${outTxt}`}
          : {st: "red", val: `🔴日内均线下`, det: `现价${stk.price} < 均价${stk.avg}${outTxt}`};
      }
    }

    // 4) 止损盈亏比与筹码阻力
    let s4 = {st: "gray", val: "⏳ 计算筹码中", det: "检查 120 日套牢阻力与止损位…"};
    if (aud || (curRun && curRun.decision)) {
      const chip = aud && aud.chip ? aud.chip : null;
      let stopInfo = null;
      if (curRun && curRun.decision && curRun.decision.modes) {
        const ms = curRun.decision.modes.filter(m => m.stop_pct != null);
        if (ms.length) {
          const trig = ms.find(m => m.status === "triggered") || ms[0];
          stopInfo = trig;
        }
      }
      const chipBad = chip && chip.status === "red";
      const stopBad = stopInfo && !stopInfo.stop_ok;
      const st = (chipBad || stopBad) ? "red" : (chip && chip.status === "green" && (!stopInfo || stopInfo.stop_ok)) ? "green" : "yellow";
      const chipTxt = chip ? chip.label : "待验证";
      const stopTxt = stopInfo ? `止损${stopInfo.stop_price}(${stopInfo.stop_pct}%)` : "未跑完整验证(缺失效位)";
      s4 = {st, val: chipTxt, det: `${stopTxt}${aud && aud.lhb_tag ? " · " + aud.lhb_tag : ""}`};
    }

    // 5) 逻辑真伪与 A 股排雷
    let s5 = {st: "gray", val: "⏳ 扫描暗雷中", det: "检查监管异动/量化骗炮/解禁减持…"};
    if (aud) {
      const rr = aud.reg_risk || {}, qt = aud.quant_trap || {}, tp = aud.temperament || {};
      const sups = aud.supply_tags || [];
      const badLogic = (curRun && curRun.conclusion && curRun.conclusion.red > 0) ? `逻辑红灯${curRun.conclusion.red}项` : "产业逻辑请在下方①②步核验";
      if (rr.status === "red" || aud.has_supply_risk) {
        const hit = [rr.status === "red" ? rr.label : "", sups.filter(x => x.includes("💣")).join(" ")].filter(Boolean).join(" · ");
        s5 = {st: "red", val: `🔴命中排雷红线`, det: `${hit} | ${qt.label || ""} · ${tp.label || ""}`};
      } else if (rr.status === "yellow" || qt.status === "yellow" || sups.length) {
        s5 = {st: "yellow", val: `🟡有轻度预警`, det: `${rr.label || ""} · ${qt.label || ""} ${sups.join(" ")} | ${badLogic}`};
      } else {
        s5 = {st: "green", val: `🟢A股雷区干净`, det: `${rr.label || ""} · ${qt.label || ""} · ${tp.label || ""} | ${badLogic}`};
      }
    }

    // 6) 微盘股风偏锚（纯展示参考，严禁计入顶部硬拦截或通过数）
    let s6 = {st: "gray", val: "⏳ 读取中", det: "拉取微盘股指数与较沪深300剪刀差…"};
    const mc = microcapState.data;
    if (mc && mc.ok && mc.pct != null) {
      const mp = mc.pct, sp = mc.spread_hs300, r5 = mc.ret5;
      const udTxt = (mc.up != null && mc.dn != null) ? ` (${mc.up}/${mc.dn})` : "";
      const spTxt = sp != null ? fmtPct(sp) : "-";
      const r5Txt = r5 != null ? fmtPct(r5) : "-";
      const det6 = `${mc.name || "微盘"} ${fmtPct(mp)}${udTxt} · 较300 ${spTxt} · 5日${r5Txt}`;
      if (mp <= -1.5 || (sp != null && sp <= -1.5)) {
        s6 = {st: "red", val: "🔴小盘踩踏预警", det: det6};
      } else if (mp >= 0.5 && (sp == null || sp >= 0)) {
        s6 = {st: "green", val: "🟢风偏做多", det: det6};
      } else {
        s6 = {st: "yellow", val: "🟡震荡分化", det: det6};
      }
    } else if (microcapState.failed && !microcapState.loading) {
      s6 = {st: "gray", val: "⏳ 暂不可用", det: "微盘股行情暂未返回（不影响 ①～⑤ 项判定）"};
    }
    if (!microcapState.loading && (!mc || (Date.now() - microcapState.ts) >= 30000)) {
      loadMicrocap(false);
    }

    const steps = [s1, s2, s3, s4, s5];
    const redCnt = steps.filter(x => x.st === "red").length;
    const greenCnt = steps.filter(x => x.st === "green").length;
    let overallCls = "yellow", overallTxt = `🟡 谨慎观察（🟢${greenCnt}/5 · 请核对止损与逻辑）`;
    if (redCnt > 0) { overallCls = "red"; overallTxt = `🔴 命中 ${redCnt} 项硬拦截 · 禁止盲目追买`; }
    else if (greenCnt >= 4 && s1.st === "green" && s3.st === "green") { overallCls = "green"; overallTxt = `🟢 ${greenCnt}/5 项通过 · 符合联动纪律`; }

    const dispName = (rtOk && rtOk.stock?.name) || L.name || aud?.name || L.code;
    box.innerHTML = `<div class="loop-card ${overallCls}">
      <div class="loop-head">
        <div class="loop-title">
          <span>🔗 雷达闭环安检：${rEsc(dispName)}(${rEsc(L.code)})</span>
          <span class="r-badge gray">${rEsc(L.source || "雷达跳转")}</span>
          ${L.signal ? `<span class="r-badge ${rEsc(L.sig_color || 'gray')}" title="${rEsc(L.sig_reason || '')}">${rEsc(L.signal)}</span>` : ""}
          ${L.theme ? `<span class="r-badge gray">主线：${rEsc(L.theme)}</span>` : ""}
          <span class="r-badge ${overallCls}" style="font-size:12px">${overallTxt}</span>
        </div>
        <div class="loop-ops">
          ${!curRun ? `<button id="btnLoopRun">⚡ 跑完整6步验证</button>` : `<button class="ghost" id="btnLoopRun">🔄 重新验证</button>`}
          <button class="ghost" id="btnLoopBack">← 回选股雷达</button>
          <button class="ghost" id="btnLoopClose">✕ 收起</button>
        </div>
      </div>
      <div class="loop-grid">
        <div class="loop-step ${s1.st}"><div class="lk">① 大盘情绪门禁</div><div class="lv">${rEsc(s1.val)}</div><div class="ld">${rEsc(s1.det)}</div></div>
        <div class="loop-step ${s2.st}"><div class="lk">② 板块共振与身位</div><div class="lv">${rEsc(s2.val)}</div><div class="ld">${rEsc(s2.det)}</div></div>
        <div class="loop-step ${s3.st}"><div class="lk">③ 分时VWAP承接</div><div class="lv">${rEsc(s3.val)}</div><div class="ld">${rEsc(s3.det)}</div></div>
        <div class="loop-step ${s4.st}"><div class="lk">④ 筹码与止损空间</div><div class="lv">${rEsc(s4.val)}</div><div class="ld">${rEsc(s4.det)}</div></div>
        <div class="loop-step ${s5.st}"><div class="lk">⑤ 逻辑与A股排雷</div><div class="lv">${rEsc(s5.val)}</div><div class="ld">${rEsc(s5.det)}</div></div>
        <div class="loop-step ${s6.st}"><div class="lk">⑥ 微盘股风偏锚 <span class="muted" style="font-weight:400">(纯展示)</span></div><div class="lv">${rEsc(s6.val)}</div><div class="ld">${rEsc(s6.det)}</div></div>
      </div>
    </div>`;

    const bRun = r$("#btnLoopRun");
    if (bRun) bRun.onclick = () => { const br = r$("#btnRun"); if (br && !br.disabled) br.click(); };
    const bBack = r$("#btnLoopBack");
    if (bBack) bBack.onclick = () => window.switchTab("radar");
    const bClose = r$("#btnLoopClose");
    if (bClose) bClose.onclick = () => { loopCollapsed = true; saveLoopCtx(); renderLoopBox(); };
  }

  function applyThemeSelection(theme) {
    if (!theme) return;
    const chips = [...document.querySelectorAll("#chips .chip[data-t]")];
    const hit = chips.find(el => el.dataset.t === theme);
    if (hit) {
      if (!hit.classList.contains("on")) hit.click();
      return;
    }
    const opts = [...document.querySelectorAll("#thsList option")];
    if (opts.some(o => o.value === theme)) {
      const addInp = r$("#addT"), addBtn = r$("#btnAdd");
      if (addInp && addBtn) { addInp.value = theme; addBtn.click(); }
    }
  }

  let loopObsInited = false;
  function ensureLoopObserver() {
    if (loopObsInited) return;
    loopObsInited = true;
    const obs = new MutationObserver(() => {
      if (!activeLoop) return;
      renderLoopBox(); // 每次实时行情/决策重绘时刷新闭环安检卡的 6 项状态
    });
    const rtEl = r$("#rtBox"), decEl = r$("#decisionBox");
    if (rtEl) obs.observe(rtEl, {childList: true});
    if (decEl) obs.observe(decEl, {childList: true});
    const btnC = r$("#btnC");
    if (btnC) btnC.addEventListener("click", () => {
      // 主动切换到别的股票查概念时：只自动“收起”闭环安检卡（保留入口可再展开），不再清空上下文
      const cur = (r$("#code")?.value || "").trim();
      if (activeLoop && cur && cur !== activeLoop.code) {
        loopCollapsed = true; saveLoopCtx(); renderLoopBox();
      }
    });
    // 选中/渲染了别的股票的验证结果（历史记录、开始验证等）时，同样自动收起，避免显示成“当前股票”的安检结论
    const origRender = window.render;
    if (typeof origRender === "function" && !origRender.__loopWrapped) {
      const wrapped = function (R) {
        try {
          if (activeLoop && R && R.meta && R.meta.code && R.meta.code !== activeLoop.code && !loopCollapsed) {
            loopCollapsed = true; saveLoopCtx();
          }
        } catch (e) {}
        const ret = origRender.apply(this, arguments);
        renderLoopBox();
        return ret;
      };
      wrapped.__loopWrapped = true;
      window.render = wrapped;
    }
  }

  window.jumpToDecision = async function jumpToDecision(code, theme, storeKey) {
    const meta = (storeKey && handoffStore[storeKey]) ? handoffStore[storeKey] : {};
    activeLoop = {
      code,
      name: meta.name || "",
      theme: theme || meta.theme || "",
      source: meta.source || "选股雷达",
      signal: meta.signal || "",
      sig_color: meta.sig_color || "gray",
      sig_reason: meta.sig_reason || "",
      role: meta.role || "",
      audit: meta.audit || null,
    };
    loopCollapsed = false;
    saveLoopCtx();
    const codeInput = r$("#code");
    if (codeInput && code) codeInput.value = code;
    ensureLoopObserver();
    window.switchTab("decision");
    loadMicrocap(false);
    renderLoopBox();

    if (!activeLoop.audit) {
      fetch("/api/radar/stock_audit/" + encodeURIComponent(code))
        .then(r => r.json())
        .then(d => {
          if (activeLoop && activeLoop.code === code && !d.error) {
            activeLoop.audit = d;
            if (!activeLoop.name && d.name) activeLoop.name = d.name;
            saveLoopCtx();
            renderLoopBox();
          }
        }).catch(() => {});
    }

    if (codeInput && code && typeof loadConcepts === "function") {
      await loadConcepts();
      applyThemeSelection(activeLoop.theme);
      renderLoopBox();
    }
  };

  // 非雷达顶部标签激活时暂停雷达后台轮询，避免切走后仍在后台拉数据刷新隐藏 DOM
  window.addEventListener("heat-tab-changed", e => {
    const t = e && e.detail ? e.detail.tab : "";
    if (t && t !== "radar") {
      activeTab = t === "decision" ? "decision" : "other";
      if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
    } else if (t === "radar" && activeTab !== "radar") {
      activeTab = "radar";
      restartWatchTimer();
    }
  });

  window.addEventListener("DOMContentLoaded", () => {
    const tr = r$("#tabRadar"), td = r$("#tabDecision");
    if (tr) tr.onclick = () => window.switchTab("radar");
    if (td) td.onclick = () => window.switchTab("decision");
    const bt = r$("#btnLoopToggle");
    if (bt) bt.onclick = () => {
      if (!activeLoop) return;
      loopCollapsed = !loopCollapsed;
      saveLoopCtx();
      renderLoopBox();
      if (!loopCollapsed) { const box = r$("#radarLoopBox"); if (box && box.scrollIntoView) box.scrollIntoView({block: "nearest"}); }
    };
    ensureLoopObserver();
    renderLoopBox(); // 恢复上次的闭环安检卡（含“已收起”状态）
    window.switchTab(activeTab);
  });
})();
