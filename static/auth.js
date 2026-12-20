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
    btn.setAttribute("style", "border:1px solid rgba(245,166,35,.40);background:rgba(18,16,12,.88);color:#ffe2ad;border-radius:999px;padding:7px 11px;cursor:pointer;box-shadow:0 4px 18px rgba(0,0,0,.28);backdrop-filter:blur(8px)");

    var panel = el("div");
    panel.setAttribute("style", "display:none;margin-top:6px;min-width:148px;background:rgba(16,14,10,.96);border:1px solid rgba(245,190,110,.22);border-radius:12px;padding:6px;box-shadow:0 10px 30px rgba(0,0,0,.35)");

    function item(text, onClick) {
      var b = el("button", { type: "button" }, text);
      b.setAttribute("style", "display:block;width:100%;text-align:left;border:0;background:transparent;color:#f0e4cf;padding:8px 9px;border-radius:8px;cursor:pointer");
      b.onmouseenter = function () { b.style.background = "rgba(245,166,35,.12)"; };
      b.onmouseleave = function () { b.style.background = "transparent"; };
      b.onclick = onClick;
      panel.appendChild(b);
    }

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

    btn.onclick = function () { panel.style.display = panel.style.display === "none" ? "block" : "none"; };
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