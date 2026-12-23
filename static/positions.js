/* 独立模块：💼 我的持仓（独立第 6 个顶部 Tab · 上方搜索股票 · 实时实盘现价 · 盈亏与盈亏比）
 * 严格隔离：仅修改本文件，复用现有 /api/search、/api/s520/positions、/api/s520/monitor、/api/s520/overlay 接口，不动其他板块。
 */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const fmtPct = v => v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const pctCls = v => Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "";

  let isActive = false;
  let hasPositions = false;
  let soundOn = true;
  let macNotifyOn = true;
  let refreshSec = 5; // 5 | 10 | 20 | 0(暂停)
  let monTimer = null;
  let monBusy = false;
  let searchTimer = null;
  let selectedStock = null; // {code, name, price}
  let lastItems = [];
  const soundedKeys = new Set();

  function injectStyles() {
    if ($("#posStyle")) return;
    const st = document.createElement("style");
    st.id = "posStyle";
    st.textContent = `
      .pos-search-wrap { position:relative; display:inline-block; width:210px; }
      .pos-search-wrap input { width:100% !important; }
      .pos-suggest { position:absolute; left:0; right:0; top:100%; margin-top:2px; z-index:200; background:var(--panel); color:var(--txt); border:1px solid var(--line-strong); border-radius:8px; max-height:220px; overflow-y:auto; box-shadow:0 12px 28px var(--shadow); display:none; }
      .pos-suggest-item { padding:7px 10px; font-size:12px; color:var(--txt); cursor:pointer; display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid var(--line); }
      .pos-suggest-item:last-child { border-bottom:0; }
      .pos-suggest-item:hover { background:var(--hover); }
      .pos-add-box { margin:10px 0 8px 0; padding:10px 12px; border-radius:8px; background:var(--panel2); border:1px solid var(--line); }
      .pos-add-row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
      .pos-add-row input, .pos-add-row select { font-size:12px; padding:6px 9px; width:auto; }
      .pos-preview { font-size:11px; color:var(--dim); margin-top:7px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; min-height:18px; }
      .pos-msg { font-size:12px; margin-top:4px; min-height:16px; }
      .pos-msg.err { color:var(--bad-fg); }
      .pos-msg.ok { color:var(--ok-fg); }
      .pos-cyb { font-size:10px; padding:1px 4px; border-radius:4px; background:var(--warn-bg); color:var(--warn-fg); border:1px solid var(--warn-bd); margin-left:4px; }
      .pos-rr { font-size:11px; font-weight:700; padding:1px 5px; border-radius:4px; background:var(--cyan-bg); color:var(--cyan-fg); display:inline-block; }
      .pos-rr-pos { background:var(--bad-bg); color:var(--bad-fg); }
      .pos-rr-neg { background:var(--ok-bg); color:var(--ok-fg); }
      .pos-dot { display:inline-block; min-width:16px; height:16px; line-height:16px; text-align:center; font-size:10px; font-weight:700; border-radius:99px; background:var(--red); color:#fff; margin-left:4px; padding:0 4px; }
      .pos-toast { position:fixed; top:16px; right:16px; z-index:9999; background:var(--panel); color:var(--txt); border:1px solid var(--warn-bd); border-radius:10px; padding:12px 16px; max-width:340px; box-shadow:0 10px 30px var(--shadow); font-size:12px; }
      .pos-stat { display:inline-flex; align-items:center; gap:5px; font-size:12px; padding:3px 9px; border-radius:6px; background:var(--panel2); border:1px solid var(--line); }
      .pos-live-dot { width:7px; height:7px; border-radius:50%; background:#22c55e; display:inline-block; }
      .pos-live-dot.off { background:#64748b; }
    `;
    document.head.appendChild(st);
  }

  function playBeep() {
    if (!soundOn) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      const ctx = new AC();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = 880;
      gain.gain.value = 0.08;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      setTimeout(() => { osc.stop(); ctx.close(); }, 180);
    } catch (e) {}
  }

  function showToast(title, body, jumpBtn) {
    injectStyles();
    const el = document.createElement("div");
    el.className = "pos-toast";
    el.innerHTML = `<div style="font-weight:700;color:var(--warn-fg);margin-bottom:4px">🔔 ${esc(title)}</div><div>${esc(body)}</div>${jumpBtn ? `<div style="margin-top:6px"><button class="r-btn-xs go" id="posToastJump">去查看持仓</button></div>` : ""}`;
    document.body.appendChild(el);
    if (jumpBtn) {
      const b = el.querySelector("#posToastJump");
      if (b) b.onclick = () => { el.remove(); window.switchTab && window.switchTab("pos"); };
    }
    setTimeout(() => el.remove(), 6000);
  }
  window._posToast = showToast;

  function updateTabBadge(alertCount) {
    const tab = $("#tabPos");
    if (!tab) return;
    let dot = tab.querySelector(".pos-dot");
    if (alertCount > 0) {
      if (!dot) {
        dot = document.createElement("span");
        dot.className = "pos-dot";
        tab.appendChild(dot);
      }
      dot.textContent = String(alertCount);
    } else if (dot) {
      dot.remove();
    }
  }

  function calcRR(buyPx, stopPx, targetPx, curPx) {
    const risk = buyPx - stopPx;
    if (!(risk > 0)) return {plan: null, curR: null};
    const plan = targetPx > buyPx ? ((targetPx - buyPx) / risk) : null;
    const curR = (curPx != null && !isNaN(curPx)) ? ((curPx - buyPx) / risk) : null;
    return {plan, curR};
  }

  function renderScaffold() {
    const root = $("#viewPos");
    if (!root || root.dataset.built) return;
    root.dataset.built = "1";
    injectStyles();
    root.innerHTML = `
      <div class="radar-card">
        <div class="radar-head">
          <h2>💼 我的持仓 <span id="posMonMeta" class="muted" style="font-weight:400;font-size:12px"></span></h2>
          <div class="row" style="flex-wrap:wrap;gap:6px">
            <span id="posGateBadge" class="r-badge gray" title="来自大盘 4 档诊断参考灯">大盘门禁读取中…</span>
            <select id="posRefreshSel" style="width:auto;font-size:12px;padding:4px 8px" title="持仓页实时刷新实盘现价频率">
              <option value="5" selected>实时: 每5秒</option>
              <option value="10">实时: 每10秒</option>
              <option value="20">实时: 每20秒</option>
              <option value="0">实时: 暂停</option>
            </select>
            <button class="r-pill active" id="posTogSound">🔊 声音报警: 开</button>
            <button class="r-pill active" id="posTogMac">🖥 Mac弹窗: 开</button>
            <button class="ghost" id="posBtnMonNow" style="padding:4px 10px;font-size:12px">立即刷新</button>
          </div>
        </div>

        <div class="row" style="flex-wrap:wrap;gap:8px;margin-top:8px" id="posSummaryBar">
          <span class="pos-stat"><span id="posLiveDot" class="pos-live-dot"></span><span id="posLiveTxt">连接实盘中…</span></span>
          <span class="pos-stat">持仓 <b id="posCntNum">0</b> 只</span>
          <span class="pos-stat">盈利 <b id="posWinNum" class="pos">0</b> / 亏损 <b id="posLossNum" class="neg">0</b></span>
          <span class="pos-stat">平均盈亏 <b id="posAvgPnl">-</b></span>
          <span class="muted" style="font-size:11px">固定止损盘中实时预警 · MA5/MA20 破位在 14:45 尾盘确认 · 盈亏比 = (目标-买入)/(买入-止损)，R = 当前盈亏/止损空间</span>
        </div>

        <div class="pos-add-box">
          <div class="pos-add-row">
            <div class="pos-search-wrap">
              <input id="posCode" placeholder="🔍 搜索代码 / 名称 / 拼音" autocomplete="off">
              <div id="posSuggest" class="pos-suggest"></div>
            </div>
            <input id="posPrice" placeholder="买入价(留空取现价)" type="number" step="0.01" style="width:140px">
            <select id="posPlan">
              <option value="A">方案A: 20日线防守</option>
              <option value="B">方案B: 5日线防守</option>
              <option value="C">方案C: 仅固定止损</option>
            </select>
            <input id="posPct" placeholder="止损%(默认5)" type="number" step="0.5" style="width:105px">
            <input id="posTarget" placeholder="目标止盈价(默认2:1)" type="number" step="0.01" style="width:140px">
            <input id="posWash" placeholder="洗盘低点(可选)" type="number" step="0.01" style="width:115px">
            <select id="posSource">
              <option value="手动买入">来源: 手动</option>
              <option value="520/二波战法">来源: 520战法</option>
              <option value="选股雷达">来源: 选股雷达</option>
              <option value="买入决策">来源: 买入决策</option>
            </select>
            <button id="posBtnAdd">+ 添加 / 更新持仓</button>
          </div>
          <div id="posPreview" class="pos-preview"></div>
          <div id="posMsg" class="pos-msg muted"></div>
        </div>

        <div id="posTbl" class="muted" style="padding:10px 0">暂无持仓记录。可在上方搜索股票输入买入价添加，或在「520/二波战法」「买入决策」点「+ 记录买入」。</div>
      </div>
    `;
    bindEvents();
  }

  function setMsg(text, cls = "muted") {
    const el = $("#posMsg");
    if (!el) return;
    el.className = `pos-msg ${cls}`;
    el.textContent = text || "";
  }

  function updatePreview() {
    const el = $("#posPreview");
    if (!el) return;
    const rawCode = ($("#posCode")?.value || "").trim();
    const isCyb = rawCode.startsWith("30");
    const plan = $("#posPlan")?.value || "A";
    const defPct = (plan === "B" ? (isCyb ? 5 : 4) : (isCyb ? 6 : 5));
    const bp = parseFloat($("#posPrice")?.value || "");
    const livePx = selectedStock ? selectedStock.price : null;
    const useBp = (!isNaN(bp) && bp > 0) ? bp : livePx;
    const spPctRaw = parseFloat($("#posPct")?.value || "");
    const spPct = (!isNaN(spPctRaw) && spPctRaw > 0) ? spPctRaw : defPct;
    const tpRaw = parseFloat($("#posTarget")?.value || "");

    const parts = [];
    if (selectedStock) {
      parts.push(`<span>已选 <b>${esc(selectedStock.name)}(${esc(selectedStock.code)})</b></span>`);
      if (livePx != null) {
        parts.push(`<span>实时现价 <b>${livePx.toFixed(2)}</b> <button type="button" class="r-btn-xs go" id="posFillLive">填入买入价</button></span>`);
      }
    }
    if (useBp && useBp > 0) {
      const spPx = useBp * (1 - spPct / 100);
      const tpPx = (!isNaN(tpRaw) && tpRaw > 0) ? tpRaw : (useBp + (useBp - spPx) * 2);
      const {plan: rrPlan, curR} = calcRR(useBp, spPx, tpPx, (!isNaN(bp) && bp > 0 && livePx != null) ? livePx : null);
      parts.push(`<span>预计止损 <b>${spPx.toFixed(2)}</b> (-${spPct}%)</span>`);
      parts.push(`<span>第一止盈 <b>${tpPx.toFixed(2)}</b> (+${((tpPx / useBp - 1) * 100).toFixed(1)}%)</span>`);
      if (rrPlan != null) {
        parts.push(`<span>计划盈亏比 <span class="pos-rr">${rrPlan.toFixed(2)} : 1</span></span>`);
      }
      if (!isNaN(bp) && bp > 0 && livePx != null) {
        const diffPct = (livePx / bp - 1) * 100;
        const rTxt = curR != null ? ` (${curR >= 0 ? "+" : ""}${curR.toFixed(2)}R)` : "";
        parts.push(`<span>当前较买入价 <b class="${pctCls(diffPct)}">${fmtPct(diffPct)}${rTxt}</b></span>`);
      }
    }
    el.innerHTML = parts.join("");
    const fb = el.querySelector("#posFillLive");
    if (fb && livePx != null) {
      fb.onclick = () => {
        if ($("#posPrice")) $("#posPrice").value = livePx.toFixed(2);
        updatePreview();
      };
    }
  }

  async function fetchSelectedLive(code, name) {
    selectedStock = {code, name: name || code, price: null};
    updatePreview();
    try {
      const d = await fetch(`/api/s520/overlay/${encodeURIComponent(code)}`).then(r => r.json());
      if (selectedStock && selectedStock.code === code && d && d.available && d.refs && d.refs.price) {
        selectedStock.name = d.name || selectedStock.name;
        selectedStock.price = Number(d.refs.price);
        updatePreview();
        return;
      }
    } catch (e) {}
    try {
      const d = await fetch(`/api/realtime/${encodeURIComponent(code)}`).then(r => r.json());
      const px = d && d.stock && d.stock.price != null ? Number(d.stock.price) : null;
      if (selectedStock && selectedStock.code === code && px) {
        selectedStock.price = px;
        updatePreview();
      }
    } catch (e) {}
  }

  async function doSearch(q) {
    const box = $("#posSuggest");
    if (!box) return;
    if (!q || q.length < 1) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    try {
      const rows = await fetch(`/api/search?q=${encodeURIComponent(q)}`).then(r => r.json());
      const aRows = (Array.isArray(rows) ? rows : []).filter(x => x.market === "A").slice(0, 8);
      if (!aRows.length) {
        box.innerHTML = `<div class="muted" style="padding:8px 10px;font-size:11px">未找到匹配的 A 股</div>`;
        box.style.display = "block";
        return;
      }
      box.innerHTML = aRows.map(x => `<div class="pos-suggest-item" data-sc="${esc(x.code)}" data-sn="${esc(x.name)}">
        <span><b>${esc(x.name)}</b> <span class="muted">${esc(x.code)}</span></span>
        <span class="r-badge gray" style="font-size:10px">${esc(x.market_label || "A股")}</span>
      </div>`).join("");
      box.style.display = "block";
      box.querySelectorAll(".pos-suggest-item").forEach(item => {
        item.onmousedown = e => {
          e.preventDefault();
          const c = item.dataset.sc;
          const n = item.dataset.sn;
          if ($("#posCode")) $("#posCode").value = c;
          box.style.display = "none";
          fetchSelectedLive(c, n);
          if ($("#posPrice")) $("#posPrice").focus();
        };
      });
    } catch (e) {
      box.style.display = "none";
    }
  }

  function bindEvents() {
    $("#posRefreshSel").onchange = e => {
      refreshSec = Number(e.target.value || 0);
      restartMonTimer();
      if (refreshSec > 0) refreshPositions();
      else {
        const dot = $("#posLiveDot"), txt = $("#posLiveTxt");
        if (dot) dot.classList.add("off");
        if (txt) txt.textContent = "已暂停自动刷新";
      }
    };
    $("#posTogSound").onclick = () => {
      soundOn = !soundOn;
      $("#posTogSound").classList.toggle("active", soundOn);
      $("#posTogSound").textContent = soundOn ? "🔊 声音报警: 开" : "🔇 声音报警: 关";
    };
    $("#posTogMac").onclick = () => {
      macNotifyOn = !macNotifyOn;
      $("#posTogMac").classList.toggle("active", macNotifyOn);
      $("#posTogMac").textContent = macNotifyOn ? "🖥 Mac弹窗: 开" : "🖥 Mac弹窗: 关";
    };
    $("#posBtnMonNow").onclick = () => refreshPositions();
    $("#posBtnAdd").onclick = () => addPosition();

    const codeEl = $("#posCode");
    if (codeEl) {
      codeEl.addEventListener("input", () => {
        const v = codeEl.value.trim();
        if (selectedStock && selectedStock.code !== v) selectedStock = null;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => doSearch(v), 180);
        if (/^(00|30|60|68)\d{4}$/.test(v)) fetchSelectedLive(v, "");
        updatePreview();
      });
      codeEl.addEventListener("blur", () => {
        setTimeout(() => { const b = $("#posSuggest"); if (b) b.style.display = "none"; }, 160);
      });
      codeEl.addEventListener("focus", () => {
        const v = codeEl.value.trim();
        if (v && !selectedStock) doSearch(v);
      });
    }
    ["#posPrice", "#posPct", "#posTarget", "#posPlan"].forEach(sel => {
      const el = $(sel);
      if (el) el.addEventListener("input", updatePreview);
    });
    ["#posCode", "#posPrice", "#posPct", "#posTarget", "#posWash"].forEach(sel => {
      const el = $(sel);
      if (el) el.addEventListener("keydown", e => {
        if (e.key === "Enter") { e.preventDefault(); addPosition(); }
      });
    });
  }

  async function addPosition() {
    const codeEl = $("#posCode");
    const btn = $("#posBtnAdd");
    const code = (codeEl ? codeEl.value : "").trim();
    if (!code) {
      setMsg("请先在上方搜索并选择股票（或输入 6 位代码）", "err");
      if (codeEl) codeEl.focus();
      return;
    }
    if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
    setMsg("正在保存并拉取实盘现价…");
    try {
      const resp = await fetch("/api/s520/positions", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          code,
          name: selectedStock ? selectedStock.name : undefined,
          buy_price: ($("#posPrice")?.value || "").trim() || null,
          stop_plan: $("#posPlan")?.value || "A",
          stop_pct: ($("#posPct")?.value || "").trim() || null,
          target_price: ($("#posTarget")?.value || "").trim() || null,
          wash_low: ($("#posWash")?.value || "").trim() || null,
          buy_type: $("#posSource")?.value || "手动买入",
        }),
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok || res.error) {
        setMsg("添加失败：" + (res.error || `HTTP ${resp.status}`), "err");
        return;
      }
      if (codeEl) codeEl.value = "";
      if ($("#posPrice")) $("#posPrice").value = "";
      if ($("#posPct")) $("#posPct").value = "";
      if ($("#posTarget")) $("#posTarget").value = "";
      if ($("#posWash")) $("#posWash").value = "";
      selectedStock = null;
      updatePreview();
      setMsg(`已保存 ${res.item.name}(${res.item.code})，买入价 ${res.item.buy_price}，开始实时盯盘。`, "ok");
      hasPositions = true;
      restartMonTimer();
      await refreshPositions();
      setTimeout(() => setMsg(""), 4000);
    } catch (e) {
      setMsg("保存异常，请检查后端是否运行", "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "+ 添加 / 更新持仓"; }
    }
  }

  function editPosition(code) {
    const it = lastItems.find(x => x.code === code);
    if (!it) return;
    if ($("#posCode")) $("#posCode").value = it.code;
    if ($("#posPrice")) $("#posPrice").value = it.buy_price;
    if ($("#posPlan")) $("#posPlan").value = it.stop_plan || "A";
    if ($("#posPct")) $("#posPct").value = it.stop_pct || "";
    if ($("#posTarget")) $("#posTarget").value = it.target_price || "";
    if ($("#posWash")) $("#posWash").value = it.wash_low || "";
    selectedStock = {code: it.code, name: it.name, price: it.price};
    updatePreview();
    setMsg(`正在编辑 ${it.name}(${it.code})，修改后点「+ 添加 / 更新持仓」保存`, "muted");
    if ($("#posPrice")) { $("#posPrice").focus(); $("#posPrice").select(); }
  }
  window._posEdit = editPosition;

  async function delPosition(code) {
    try {
      await fetch("/api/s520/positions/" + encodeURIComponent(code), {method: "DELETE"});
      setMsg(`已移除 ${code}`, "muted");
      await refreshPositions();
      setTimeout(() => setMsg(""), 2500);
    } catch (e) {
      setMsg("删除失败", "err");
    }
  }
  window._posDel = delPosition;

  function renderGateBadge(g) {
    const el = $("#posGateBadge");
    if (!el || !g) return;
    const tier = g.tier || g.color || "gray";
    el.className = tier === "ice" ? "r-badge s520-badge-ice" : (["green","yellow","red"].includes(tier) ? `r-badge ${tier}` : "r-badge gray");
    el.textContent = g.label || "大盘门禁待刷新";
    el.title = ((g.reasons || []).join(" · ")) + (g.advice ? "\n" + g.advice : "");
  }

  async function refreshPositions() {
    if (monBusy) return;
    monBusy = true;
    try {
      const resp = await fetch(`/api/s520/monitor?mac_notify=${macNotifyOn ? "1" : "0"}`);
      const d = await resp.json().catch(() => ({}));
      const list = d.items || [];
      lastItems = list;
      hasPositions = list.length > 0;
      if (d.gate && isActive) renderGateBadge(d.gate);

      let alertCnt = 0;
      let winCnt = 0;
      let lossCnt = 0;
      let pnlSum = 0;
      let pnlCnt = 0;
      list.forEach(x => {
        if (x.pnl_pct != null) {
          pnlSum += Number(x.pnl_pct);
          pnlCnt++;
          if (x.pnl_pct > 0) winCnt++;
          else if (x.pnl_pct < 0) lossCnt++;
        }
        if (x.alert_level === "stop" || x.alert_level === "profit") {
          alertCnt++;
          const k = `${x.code}:${x.alert_level}:${x.alert_label}`;
          if (!soundedKeys.has(k)) {
            soundedKeys.add(k);
            playBeep();
            showToast(x.alert_label, `${x.name}(${x.code}) ${x.alert_reason}`, !isActive);
          }
        }
      });
      updateTabBadge(alertCnt);

      if (!isActive) return;
      const dot = $("#posLiveDot"), txt = $("#posLiveTxt");
      if (dot) dot.classList.toggle("off", refreshSec === 0);
      if (txt) txt.textContent = refreshSec === 0 ? `已暂停 (${d.fetched_at || "-"})` : `实盘已连接 · ${d.fetched_at || "-"}`;
      if ($("#posCntNum")) $("#posCntNum").textContent = String(list.length);
      if ($("#posWinNum")) $("#posWinNum").textContent = String(winCnt);
      if ($("#posLossNum")) $("#posLossNum").textContent = String(lossCnt);
      const avgEl = $("#posAvgPnl");
      if (avgEl) {
        if (pnlCnt > 0) {
          const avg = pnlSum / pnlCnt;
          avgEl.className = pctCls(avg);
          avgEl.textContent = fmtPct(avg);
        } else {
          avgEl.className = "";
          avgEl.textContent = "-";
        }
      }
      if ($("#posMonMeta")) {
        $("#posMonMeta").textContent = d.is_tail ? " · 尾盘/收盘确认已生效" : "";
      }
      const tbl = $("#posTbl");
      if (!tbl) return;
      if (!list.length) {
        tbl.innerHTML = `<div class="muted" style="padding:10px 0">暂无持仓记录。可在上方搜索股票输入买入价添加，或在「520/二波战法」「买入决策」点「+ 记录买入」。</div>`;
        return;
      }
      tbl.innerHTML = `<div class="tbl" style="max-height:540px"><table>
        <thead><tr>
          <th>股票 / 来源</th>
          <th class="num">买入价 / 实盘现价</th>
          <th class="num">当前盈亏</th>
          <th class="num">盈亏比 (计划 / 实时)</th>
          <th>止损方案</th>
          <th class="num">MA5 / MA20</th>
          <th class="num">第一止盈</th>
          <th>实时提醒状态</th>
          <th>操作</th>
        </tr></thead>
        <tbody>${list.map(x => {
          const bp = Number(x.buy_price);
          const sp = Number(x.fixed_stop_px);
          const tp = Number(x.target_price);
          const px = x.price != null ? Number(x.price) : null;
          const diff = (px != null && bp > 0) ? (px - bp) : null;
          const {plan: rrPlan, curR} = calcRR(bp, sp, tp, px);
          const planTxt = rrPlan != null ? `${rrPlan.toFixed(2)}:1` : "-";
          const curRCls = curR == null ? "" : (curR > 0 ? "pos-rr-pos" : curR < 0 ? "pos-rr-neg" : "");
          const curRTxt = curR != null ? `${curR >= 0 ? "+" : ""}${curR.toFixed(2)}R` : "-";
          return `<tr>
            <td><b>${esc(x.name)}</b> <span class="muted">${esc(x.code)}</span>${x.is_cyb ? `<span class="pos-cyb">20cm</span>` : ""}<br><span class="muted" style="font-size:11px">${esc(x.buy_type || "手动")}${x.theme ? " · " + esc(x.theme) : ""}</span></td>
            <td class="num">${bp.toFixed(2)} / <b style="font-size:13px">${px != null ? px.toFixed(2) : "-"}</b>${diff != null ? `<br><span class="muted" style="font-size:10px">${diff >= 0 ? "+" : ""}${diff.toFixed(2)}</span>` : ""}</td>
            <td class="num ${pctCls(x.pnl_pct)}"><b>${fmtPct(x.pnl_pct)}</b></td>
            <td class="num"><span class="pos-rr" title="计划盈亏比 = (目标止盈 - 买入价) / (买入价 - 止损价)">${planTxt}</span><br><span class="pos-rr ${curRCls}" style="margin-top:2px" title="当前实时盈亏倍数 R = (现价 - 买入价) / (买入价 - 止损价)">${curRTxt}</span></td>
            <td style="font-size:11px">方案${esc(x.stop_plan)} · 固定${x.fixed_stop_px}(-${x.stop_pct}%)${x.wash_low ? `<br>洗盘低点 ${x.wash_low}` : ""}</td>
            <td class="num muted" style="font-size:11px">${x.ma5 ?? "-"} / ${x.ma20 ?? "-"}</td>
            <td class="num">${x.target_price ?? "-"}</td>
            <td title="${esc(x.alert_reason || "")}"><span class="r-badge ${esc(x.alert_color)}">${esc(x.alert_label)}</span><br><span class="muted" style="font-size:10px">${esc(x.alert_reason || "")}</span></td>
            <td>
              <button class="r-btn-xs go" onclick="window._posEdit('${esc(x.code)}')" title="修改买入价/止损">改</button>
              <button class="r-btn-xs go" onclick="window.jumpToDecision && window.jumpToDecision('${esc(x.code)}','${esc(x.theme || "")}')">决策</button>
              <button class="r-btn-xs del" onclick="window._posDel('${esc(x.code)}')" title="清仓/删除">✕</button>
            </td>
          </tr>`;
        }).join("")}</tbody>
      </table></div>`;
    } catch (e) {
      if (isActive) {
        const dot = $("#posLiveDot"), txt = $("#posLiveTxt");
        if (dot) dot.classList.add("off");
        if (txt) txt.textContent = "实盘连接异常";
      }
    } finally {
      monBusy = false;
    }
  }
  window._posRefresh = () => { hasPositions = true; restartMonTimer(); refreshPositions(); };

  function restartMonTimer() {
    if (monTimer) { clearInterval(monTimer); monTimer = null; }
    if (refreshSec === 0 && isActive) return;
    // 在持仓页按用户所选频率(默认5秒)实时刷新；切去其他页降为20秒后台省流量盯盘
    const intervalMs = isActive ? Math.max(3, refreshSec || 5) * 1000 : 20000;
    monTimer = setInterval(() => {
      if (!document.hidden && (isActive || hasPositions)) refreshPositions();
    }, intervalMs);
  }

  function hidePos() {
    isActive = false;
    const t = $("#tabPos"), v = $("#viewPos");
    if (t) t.classList.remove("active");
    if (v) v.style.display = "none";
    restartMonTimer();
  }

  const _origSwitch = typeof window.switchTab === "function" ? window.switchTab : null;
  window.switchTab = function switchTab(tab) {
    if (tab === "pos") {
      isActive = true;
      ["#tabSse", "#tabRadar", "#tabDecision", "#tabSseBt", "#tabS520"].forEach(id => { const e = $(id); if (e) e.classList.remove("active"); });
      ["#viewSse", "#viewSseBt", "#viewRadar", "#viewS520", "#wrap", "#btnHist"].forEach(id => { const e = $(id); if (e) e.style.display = "none"; });
      const t = $("#tabPos"), v = $("#viewPos");
      if (t) t.classList.add("active");
      if (v) v.style.display = "block";
      renderScaffold();
      refreshPositions();
      restartMonTimer();
    } else {
      hidePos();
      if (_origSwitch) _origSwitch(tab);
    }
  };

  window.addEventListener("DOMContentLoaded", () => {
    const t = $("#tabPos");
    if (t) t.onclick = () => window.switchTab("pos");
    ["#tabSse", "#tabRadar", "#tabDecision", "#tabSseBt", "#tabS520"].forEach(id => {
      const e = $(id);
      if (e) e.addEventListener("click", () => hidePos());
    });
    fetch("/api/s520/positions").then(r => r.json()).then(list => {
      if (Array.isArray(list) && list.length > 0) {
        hasPositions = true;
        refreshPositions();
        restartMonTimer();
      }
    }).catch(() => {});
  });
})();
