/* Workbench 登录态：自动带 CSRF、401 跳登录、右下角账号菜单。 */
(function () {
  "use strict";

  function cookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name.replace(/[.$?*|{}()[\]\\/+^]/g, "\\$&") + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  function safeNext() {
    var p = location.pathname + location.search;
    if (!p || p === "/login.html") return "/";
    return p;
  }

  function loginRedirect() {
    if (location.pathname === "/login.html") return;
    location.replace("/login.html?next=" + encodeURIComponent(safeNext()));
  }

  var originalFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : ((input && input.url) || "");
    var method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
    var sameOrigin = url.startsWith("/") || url.startsWith(location.origin);
    if (sameOrigin && ["POST", "PUT", "PATCH", "DELETE"].indexOf(method) >= 0) {
      init = init || {};
      var headers = new Headers(init.headers || (typeof Request !== "undefined" && input instanceof Request ? input.headers : undefined));
      var token = cookie("wb_csrf");
      if (token && !headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", token);
      init.headers = headers;
      if (!init.credentials) init.credentials = "same-origin";
    }
    return originalFetch(input, init).then(function (resp) {
      if (resp.status === 401 && sameOrigin) {
        var ct = resp.headers.get("content-type") || "";
        if (ct.indexOf("application/json") >= 0) {
          return resp.clone().json().catch(function () { return {}; }).then(function (data) {
            if (!data || data.code !== "bad_credentials") loginRedirect();
            return resp;
          });
        }
        loginRedirect();
      }
      return resp;
    });
  };

  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "class") n.className = attrs[k];
      else if (k === "style") n.setAttribute("style", attrs[k]);
      else n[k] = attrs[k];
    });
    if (text != null) n.textContent = text;
    return n;
  }

  function mountMenu(user) {
    if (!user || document.getElementById("wb-auth-chip")) return;
    var box = el("div", { id: "wb-auth-chip" });
    box.setAttribute("style", [
      "position:fixed", "right:10px", "bottom:10px", "z-index:999999",
      "font:12px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif"
    ].join(";"));

    var btn = el("button", { type: "button" }, "账号 · " + (user.displayName || user.username));
    btn.setAttribute("style", "border:1px solid var(--line,#2a3340);background:var(--panel,#161b22);color:var(--txt,#d7dde5);border-radius:999px;padding:7px 11px;cursor:pointer;box-shadow:0 4px 18px var(--shadow,rgba(0,0,0,.28));opacity:.92");

    var panel = el("div");
    panel.setAttribute("style", "display:none;margin-bottom:6px;min-width:148px;background:var(--panel,#161b22);border:1px solid var(--line,#2a3340);border-radius:12px;padding:6px;box-shadow:0 10px 30px var(--shadow-lg,rgba(0,0,0,.35))");

    function item(text, onClick) {
      var b = el("button", { type: "button" }, text);
      b.setAttribute("style", "display:block;width:100%;text-align:left;border:0;background:transparent;color:var(--txt,#d7dde5);padding:8px 9px;border-radius:8px;cursor:pointer;font-weight:400");
      b.onmouseenter = function () { b.style.background = "var(--hover,#1f2733)"; };
      b.onmouseleave = function () { b.style.background = "transparent"; };
      b.onclick = function (e) { panel.style.display = "none"; if (onClick) onClick(e); };
      panel.appendChild(b);
    }

    if (user.role === "admin") item("用户管理", function () { openUserManager(); });
    item("修改密码", function () { changePassword(); });
    item("退出登录", function () {
      var headers = { "Content-Type": "application/json" };
      var csrf = cookie("wb_csrf");
      if (csrf) headers["X-CSRF-Token"] = csrf;
      window.fetch("/api/auth/logout", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: headers
      })
        .then(function (r) {
          if (!r.ok) throw new Error("退出失败（" + r.status + "），请刷新页面后重试");
          location.replace("/login.html?logged_out=1");
        })
        .catch(function (e) { alert(e.message || "退出失败"); });
    });

    btn.onclick = function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      panel.style.display = panel.style.display === "none" ? "block" : "none";
    };
    document.addEventListener("click", function (e) {
      if (panel.style.display !== "none" && !box.contains(e.target)) panel.style.display = "none";
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") panel.style.display = "none";
    });
    box.appendChild(panel);
    box.appendChild(btn);
    document.body.appendChild(box);
  }

  function changePassword() {
    var oldPwd = window.prompt("请输入原密码");
    if (oldPwd == null) return;
    var newPwd = window.prompt("请输入新密码（至少 8 位）");
    if (newPwd == null) return;
    if (newPwd.length < 8) { alert("新密码至少 8 位"); return; }
    window.fetch("/api/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ oldPassword: oldPwd, newPassword: newPwd })
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (x) {
        alert(x.d.ok ? "密码已修改，其他登录会话已退出。" : (x.d.error || "修改失败"));
      })
      .catch(function () { alert("网络错误，修改失败"); });
  }

  function fmtTs(ts) {
    if (!ts) return "—";
    var d = new Date(ts * 1000);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function apiJson(url, opts) {
    var base = { credentials: "same-origin", cache: "no-store", headers: { "Content-Type": "application/json" } };
    var o = {};
    Object.keys(base).forEach(function (k) { o[k] = base[k]; });
    Object.keys(opts || {}).forEach(function (k) { o[k] = opts[k]; });
    return window.fetch(url, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, data: d || {} }; });
    });
  }

  function openUserManager() {
    if (document.getElementById("wb-user-modal")) return;
    // 作用域样式：覆盖 index.html 的全局 input/table/th 规则，并压掉浏览器自动填充的浅色底
    if (!document.getElementById("wb-user-modal-style")) {
      var st = document.createElement("style");
      st.id = "wb-user-modal-style";
      st.textContent = [
        "#wb-user-modal{color:var(--txt,#d7dde5);font:13px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif}",
        "#wb-user-modal *{box-sizing:border-box}",
        "#wb-user-modal .wb-ubox{width:min(720px,96vw);max-height:86vh;overflow:auto;background:var(--panel,#161b22);color:var(--txt,#d7dde5);border:1px solid var(--line,#2a3340);border-radius:16px;padding:18px 20px;box-shadow:0 24px 70px var(--shadow-lg,rgba(0,0,0,.55))}",
        "#wb-user-modal input,#wb-user-modal select{width:auto;height:34px;border-radius:8px;border:1px solid var(--line,#2a3340);background:var(--panel2,#1c232d);color:var(--txt,#d7dde5);padding:0 9px;outline:none;font-size:13px;line-height:1.4;font-family:inherit}",
        "#wb-user-modal input::placeholder{color:var(--dim,#8b96a5)}",
        "#wb-user-modal input:focus,#wb-user-modal select:focus{border-color:var(--acc,#f5a524);box-shadow:0 0 0 3px rgba(245,165,36,.15)}",
        "#wb-user-modal input:-webkit-autofill,#wb-user-modal input:-webkit-autofill:hover,#wb-user-modal input:-webkit-autofill:focus{-webkit-box-shadow:0 0 0 1000px var(--panel2,#1c232d) inset!important;-webkit-text-fill-color:var(--txt,#d7dde5)!important;caret-color:var(--txt,#d7dde5);transition:background-color 99999s ease-out 0s}",
        "#wb-user-modal table{width:100%;background:transparent!important;border-collapse:collapse;font-size:12px}",
        "#wb-user-modal th,#wb-user-modal td{position:static;background:transparent!important;padding:7px 6px;text-align:left;vertical-align:middle;border-bottom:1px solid var(--line,#2a3340);color:var(--txt,#d7dde5);font-weight:400;white-space:nowrap}",
        "#wb-user-modal th{color:var(--dim,#8b96a5);font-weight:500}",
        "#wb-user-modal .wb-ugrid{display:grid;grid-template-columns:1fr 1fr 104px;gap:8px;margin-bottom:8px}",
        "#wb-user-modal .wb-ugrid2{display:grid;grid-template-columns:1fr auto;gap:8px;align-items:center}",
        "#wb-user-modal .wb-ugrid input,#wb-user-modal .wb-ugrid select,#wb-user-modal .wb-ugrid2 input{width:100%;min-width:0}",
        "#wb-user-modal .wb-btn{height:30px;padding:0 10px;border-radius:8px;border:1px solid var(--line,#2a3340);background:var(--panel2,#1c232d);color:var(--txt,#d7dde5);cursor:pointer;font-size:12px;font-family:inherit}",
        "#wb-user-modal .wb-btn:hover{background:var(--hover,#1f2733)}",
        "#wb-user-modal .wb-btn.primary{border-color:var(--acc,#f5a524);background:var(--acc,#f5a524);color:#000;font-weight:600}",
        "#wb-user-modal .wb-btn.danger{border-color:var(--bad-bd,#7f1d1d);background:var(--bad-bg,#3b161b);color:var(--bad-fg,#fca5a5)}",
        "#wb-user-modal .wb-msg{display:none;margin:0 0 10px;padding:8px 10px;border-radius:9px;font-size:12px}",
        "@media (max-width:520px){#wb-user-modal .wb-ugrid{grid-template-columns:1fr 1fr}#wb-user-modal .wb-ugrid select{grid-column:1 / -1}}"
      ].join("");
      document.head.appendChild(st);
    }

    var overlay = el("div", { id: "wb-user-modal" });
    overlay.setAttribute("style", "position:fixed;inset:0;z-index:1000000;background:var(--mask,rgba(0,0,0,.55));display:flex;align-items:center;justify-content:center;padding:16px");
    overlay.addEventListener("click", function (e) { if (e.target === overlay) overlay.remove(); });

    var box = el("div", { class: "wb-ubox" });

    var head = el("div");
    head.setAttribute("style", "display:flex;align-items:center;justify-content:space-between;margin-bottom:12px");
    head.appendChild(el("div", { style: "font-size:16px;font-weight:700" }, "用户管理"));
    var closeBtn = el("button", { type: "button", class: "wb-btn" }, "关闭");
    closeBtn.onclick = function () { overlay.remove(); };
    head.appendChild(closeBtn);
    box.appendChild(head);

    // 新增用户（两行布局；显式关闭自动填充，免得浏览器把管理员账号密码填进来）
    var form = el("div");
    form.setAttribute("autocomplete", "off");
    form.setAttribute("style", "padding:12px;border:1px solid var(--line,#2a3340);border-radius:12px;background:var(--panel2,#1c232d);margin-bottom:14px");
    var grid1 = el("div", { class: "wb-ugrid" });
    var fUser = el("input", { type: "text", placeholder: "用户名（2-32位）", autocomplete: "off", autocapitalize: "none", spellcheck: false });
    fUser.setAttribute("name", "wb-new-user-name");
    var fName = el("input", { type: "text", placeholder: "显示名（可选）", autocomplete: "off" });
    fName.setAttribute("name", "wb-new-user-display");
    var fRole = document.createElement("select");
    fRole.setAttribute("name", "wb-new-user-role");
    fRole.setAttribute("autocomplete", "off");
    [["user", "普通用户"], ["admin", "管理员"]].forEach(function (o) {
      var op = document.createElement("option"); op.value = o[0]; op.textContent = o[1]; fRole.appendChild(op);
    });
    [fUser, fName, fRole].forEach(function (n) { grid1.appendChild(n); });
    var grid2 = el("div", { class: "wb-ugrid2" });
    var fPwd = el("input", { type: "password", placeholder: "初始密码（≥8位）", autocomplete: "new-password" });
    fPwd.setAttribute("name", "wb-new-user-pass");
    var addBtn = el("button", { type: "button", class: "wb-btn primary" }, "新增用户");
    [fPwd, addBtn].forEach(function (n) { grid2.appendChild(n); });
    form.appendChild(grid1);
    form.appendChild(grid2);
    box.appendChild(form);

    var msg = el("div", { class: "wb-msg" });
    box.appendChild(msg);

    var listBox = el("div");
    box.appendChild(listBox);

    function tip(text, ok) {
      if (!text) { msg.style.display = "none"; return; }
      msg.textContent = text;
      msg.style.display = "block";
      msg.style.color = ok ? "var(--ok-fg,#86efac)" : "var(--orange-fg,#fdba74)";
      msg.style.background = ok ? "var(--ok-bg,#10291c)" : "var(--orange-bg,#331c0d)";
      msg.style.border = ok ? "1px solid var(--ok-bd,#166534)" : "1px solid var(--orange-bd,#9a3412)";
    }

    function render(users) {
      listBox.innerHTML = "";
      var tbl = el("table");
      var thead = el("tr");
      ["用户名", "显示名", "角色", "状态", "最近登录", "操作"].forEach(function (t) {
        thead.appendChild(el("th", null, t));
      });
      tbl.appendChild(thead);
      users.forEach(function (u) {
        var tr = el("tr");
        function td(text, style) {
          var c = el("td", style ? { style: style } : null, text);
          tr.appendChild(c);
          return c;
        }
        td(u.username, "font-weight:600");
        td(u.displayName || u.username);
        td(u.role === "admin" ? "管理员" : "普通用户");
        var locked = u.status === "active" && u.lockedUntil && u.lockedUntil * 1000 > Date.now();
        var stColor = locked ? "var(--warn-fg,#fde047)" : (u.status === "active" ? "var(--ok-fg,#86efac)" : "var(--bad-fg,#fca5a5)");
        var st = td(locked ? "锁定中" : (u.status === "active" ? "正常" : "已停用"), "color:" + stColor);
        td(fmtTs(u.lastLoginAt));
        var ops = td("", "white-space:nowrap");
        function mkBtn(text, cls, fn) {
          var b = el("button", { type: "button", class: "wb-btn" + (cls ? " " + cls : "") }, text);
          b.style.marginRight = "5px";
          b.onclick = fn;
          ops.appendChild(b);
        }
        mkBtn("重置密码", "", function () {
          var np = window.prompt("为 " + u.username + " 设置新密码（至少 8 位）");
          if (np == null) return;
          if (np.length < 8) { tip("新密码至少 8 位", false); return; }
          apiJson("/api/auth/users/" + u.id + "/reset-password", { method: "POST", body: JSON.stringify({ newPassword: np }) })
            .then(function (x) { if (!x.ok) { tip(x.data.error || "重置失败", false); return; } tip("已重置 " + u.username + " 的密码，其所有会话已退出", true); load(); });
        });
        if (u.status === "active") {
          mkBtn("停用", "", function () {
            if (!confirm("停用 " + u.username + "？其会话会立即失效。")) return;
            apiJson("/api/auth/users/" + u.id + "/status", { method: "POST", body: JSON.stringify({ status: "disabled" }) })
              .then(function (x) { if (!x.ok) { tip(x.data.error || "操作失败", false); return; } tip("已停用 " + u.username, true); load(); });
          });
        } else {
          mkBtn("启用", "", function () {
            apiJson("/api/auth/users/" + u.id + "/status", { method: "POST", body: JSON.stringify({ status: "active" }) })
              .then(function (x) { if (!x.ok) { tip(x.data.error || "操作失败", false); return; } tip("已启用 " + u.username, true); load(); });
          });
        }
        mkBtn("删除", "danger", function () {
          if (!confirm("删除 " + u.username + "？此操作不可恢复。")) return;
          apiJson("/api/auth/users/" + u.id, { method: "DELETE" })
            .then(function (x) { if (!x.ok) { tip(x.data.error || "删除失败", false); return; } tip("已删除 " + u.username, true); load(); });
        });
        tbl.appendChild(tr);
      });
      listBox.appendChild(tbl);
    }

    function load() {
      apiJson("/api/auth/users").then(function (x) {
        if (!x.ok) { tip(x.data.error || "加载用户列表失败", false); return; }
        render(x.data.users || []);
      }).catch(function () { tip("网络错误，加载用户列表失败", false); });
    }

    addBtn.onclick = function () {
      var payload = { username: fUser.value.trim(), displayName: fName.value.trim(), password: fPwd.value, role: fRole.value };
      if (!payload.username) { tip("请输入用户名", false); return; }
      if (payload.password.length < 8) { tip("初始密码至少 8 位", false); return; }
      addBtn.disabled = true;
      apiJson("/api/auth/users", { method: "POST", body: JSON.stringify(payload) }).then(function (x) {
        addBtn.disabled = false;
        if (!x.ok) { tip(x.data.error || "新增失败", false); return; }
        fUser.value = ""; fName.value = ""; fPwd.value = ""; fRole.value = "user";
        tip("已新增用户 " + payload.username + "，可直接用该账号登录", true);
        load();
      }).catch(function () { addBtn.disabled = false; tip("网络错误，新增失败", false); });
    };

    overlay.appendChild(box);
    document.body.appendChild(overlay);
    load();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  function boot() {
    if (location.pathname === "/login.html") return;
    originalFetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) {
        if (r.status === 401) { loginRedirect(); return null; }
        return r.json();
      })
      .then(function (d) { if (d && d.ok && d.user) mountMenu(d.user); })
      .catch(function () {});
  }
})();