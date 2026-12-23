"""本地热度验证工作台  运行: .venv/bin/python app.py  然后打开 http://127.0.0.1:8765"""
import os, re, json, glob, uuid, time, threading, traceback, shutil, datetime as dt
import sys
from urllib.parse import quote
from flask import Flask, request, jsonify, send_from_directory, g, redirect
import engine
import radar
from sse_mtf.blueprint import sse_bp
from sse_mtf.scheduler import start_sse_scheduler
from strategy_520 import s520_bp
from sim_backtest import sim_bp

# Windows GBK 控制台兜底：遇到无法编码的字符（如 ✓）替换输出，不让 print 崩溃
for _s in (sys.stdout, sys.stderr):
    try: _s.reconfigure(errors="replace")
    except Exception: pass

BASE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(BASE, "data", "runs"); NOTES = os.path.join(BASE, "data", "notes")
os.makedirs(RUNS, exist_ok=True); os.makedirs(NOTES, exist_ok=True)
app = Flask(__name__, static_folder="static", static_url_path="/static")
JOBS = {}

# ---------------- 登录鉴权（账号库 + 会话 Cookie + CSRF + 失败锁定 + 图形验证码） ----------------
import wb_auth

os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
AUTH_DB_PATH = os.environ.get("WB_AUTH_DB", "").strip() or os.path.join(BASE, "data", "auth.db")
wb_auth.init_db(AUTH_DB_PATH)
AUTH_ADMIN_USER = os.environ.get("WB_ADMIN_USER", "atan").strip() or "atan"
AUTH_ADMIN_PASSWORD = os.environ.get("WB_ADMIN_PASSWORD", "").strip()
AUTH_COOKIE_SECURE = os.environ.get("WB_COOKIE_SECURE", "0").strip().lower() not in ("", "0", "false", "no", "off")
AUTH_CAPTCHA_MODE = os.environ.get("WB_CAPTCHA_MODE", "fail").strip().lower()
if AUTH_CAPTCHA_MODE not in ("always", "fail", "off"): AUTH_CAPTCHA_MODE = "fail"
if AUTH_ADMIN_PASSWORD and wb_auth.ensure_admin(AUTH_ADMIN_USER, AUTH_ADMIN_PASSWORD):
    print(f"[auth] 已初始化管理员: {AUTH_ADMIN_USER}")

# ---------------- 按用户隔离的个人数据（历史验证 runs / 笔记 notes / 观察池 watchlist） ----------------
# 登录启用（库里有账号）时：每个用户在 data/users/<uid>/ 下各存一份，互不可见；
# 本地未启用登录时：仍落回 data/runs、data/notes、data/watchlist.json，保持原有本地数据可用。
USERS_DIR = os.environ.get("WB_USERS_DIR", "").strip() or os.path.join(BASE, "data", "users")


def _current_user():
    return getattr(g, "auth_user", None)


def _current_uid():
    u = _current_user()
    return int(u.get("id") or 0) if u else 0


def _user_runs_dir():
    uid = _current_uid()
    if uid:
        d = os.path.join(USERS_DIR, str(uid), "runs")
        os.makedirs(d, exist_ok=True)
        return d
    return RUNS


def _user_notes_dir():
    uid = _current_uid()
    if uid:
        d = os.path.join(USERS_DIR, str(uid), "notes")
        os.makedirs(d, exist_ok=True)
        return d
    return NOTES


def _user_watchlist_file():
    u = _current_user()
    if u and u.get("id"):
        d = os.path.join(USERS_DIR, str(u["id"]))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "watchlist.json")
        # 管理员首次进入：继承启用登录前留在 data/ 根下的旧观察池（仅一次；删除后不会再次继承）
        if (u.get("role") == "admin" and not os.environ.get("WB_USERS_DIR", "").strip()
                and not os.path.exists(p) and os.path.exists(radar.WATCH_FILE)):
            try:
                shutil.copyfile(radar.WATCH_FILE, p)
            except Exception:
                pass
        return p
    return radar.WATCH_FILE


def _migrate_legacy_to_admin():
    """启用登录后首次启动：把 data/ 根下原有的历史验证、笔记、观察池归到首个管理员目录。"""
    marker = os.path.join(BASE, "data", ".users_migrated")
    if os.environ.get("WB_USERS_DIR", "").strip():
        return
    if os.path.exists(marker) or not wb_auth.has_users():
        return
    admins = [x for x in wb_auth.list_users() if x.get("role") == "admin"]
    if admins:
        dest = os.path.join(USERS_DIR, str(admins[0]["id"]))
        os.makedirs(dest, exist_ok=True)
        for sub, legacy in (("runs", RUNS), ("notes", NOTES)):
            dst = os.path.join(dest, sub)
            os.makedirs(dst, exist_ok=True)
            for src in glob.glob(os.path.join(legacy, "*.json")):
                target = os.path.join(dst, os.path.basename(src))
                if not os.path.exists(target):
                    try:
                        shutil.move(src, target)
                    except Exception:
                        pass
        dst_w = os.path.join(dest, "watchlist.json")
        if os.path.exists(radar.WATCH_FILE) and not os.path.exists(dst_w):
            try:
                shutil.move(radar.WATCH_FILE, dst_w)
            except Exception:
                pass
    try:
        open(marker, "w", encoding="utf-8").write("1")
    except Exception:
        pass


_migrate_legacy_to_admin()

_PUBLIC_GET = {"/login.html", "/auth.js", "/favicon.ico", "/api/auth/config", "/api/auth/captcha"}


def _auth_ip():
    # 服务默认只绑回环，外层 Nginx 用真实 TCP 对端覆盖 X-Real-IP；不能取 XFF 第一段（可伪造）
    peer = request.remote_addr or ""
    if wb_auth.is_loopback(peer):
        rip = (request.headers.get("X-Real-IP") or "").strip()
        if rip: return rip[:64]
        xff = request.headers.get("X-Forwarded-For", "")
        if xff: return xff.split(",")[-1].strip()[:64]
    return peer[:64]


def _auth_ua():
    return (request.headers.get("User-Agent") or "")[:300]


@app.before_request
def _auth_guard():
    # 库里没有任何账号（本地未配置 WB_ADMIN_PASSWORD）→ 不启用鉴权，保持本地开箱可用
    if not wb_auth.has_users():
        g.auth_user = None
        return None
    path = request.path
    if request.method == "GET" and path in _PUBLIC_GET:
        return None
    if request.method == "POST" and path == "/api/auth/login":
        return None
    token = request.cookies.get("wb_session", "")
    user = wb_auth.get_session(token, _auth_ip(), _auth_ua()) if token else None
    if not user:
        if path.startswith("/api/") or request.method != "GET":
            return jsonify({"ok": False, "error": "未登录或会话已过期", "code": "unauthorized"}), 401
        target = (request.path + ("?" + request.query_string.decode("utf-8", "replace") if request.query_string else ""))
        if not target.startswith("/") or target.startswith("//"): target = "/"
        resp = redirect("/login.html?next=" + quote(target, safe="/?=&%"), code=302)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        csrf = request.headers.get("X-CSRF-Token", "")
        expected = user.get("csrf") or ""
        if not expected or not csrf or not wb_auth.hmac.compare_digest(csrf, expected):
            return jsonify({"ok": False, "error": "CSRF 校验失败，请刷新页面后重试", "code": "csrf_failed"}), 403
    g.auth_user = user
    g.session_token = token
    return None


def _auth_no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/login.html")
def login_page():
    return _auth_no_store(send_from_directory(os.path.join(BASE, "static"), "login.html"))


@app.get("/auth.js")
def auth_js():
    return _auth_no_store(send_from_directory(os.path.join(BASE, "static"), "auth.js",
                                              mimetype="application/javascript"))


@app.get("/api/auth/config")
def auth_config():
    return jsonify({"ok": True, "authEnabled": wb_auth.has_users(), "captchaMode": AUTH_CAPTCHA_MODE})


@app.get("/api/auth/captcha")
def auth_captcha():
    if not wb_auth.has_users():
        return jsonify({"ok": False, "error": "未启用登录"}), 400
    cap = wb_auth.issue_captcha(_auth_ip())
    return _auth_no_store(jsonify({
        "ok": True, "captchaId": cap["captchaId"],
        "captchaImage": cap["image"], "captchaTtl": cap["ttl"],
    }))


@app.get("/api/auth/me")
def auth_me():
    if not wb_auth.has_users():
        return jsonify({"ok": True, "user": None, "authEnabled": False})
    u = getattr(g, "auth_user", None)
    if not u:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "code": "unauthorized"}), 401
    return jsonify({"ok": True, "user": {
        "id": u.get("id"), "username": u.get("username"),
        "displayName": u.get("displayName"), "role": u.get("role"),
    }})


@app.post("/api/auth/login")
def auth_login():
    if not wb_auth.has_users():
        return jsonify({"ok": False, "error": "未启用登录"}), 400
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    remember = bool(data.get("remember", True))
    ip = _auth_ip(); ua = _auth_ua()

    ip_retry = wb_auth.ip_lock_remaining(ip)
    if ip_retry > 0:
        wb_auth.audit(None, username, "login_locked", ip, ua, "ip locked before captcha")
        return jsonify({
            "ok": False, "code": "locked", "scope": "ip",
            "error": "当前网络登录失败次数过多，请稍后再试", "retryAfter": ip_retry,
        }), 423

    if wb_auth.captcha_required(username, ip, AUTH_CAPTCHA_MODE):
        captcha_ok = wb_auth.consume_captcha(
            str(data.get("captchaId") or ""), str(data.get("captchaCode") or ""))
        if not captcha_ok:
            cap = wb_auth.issue_captcha(ip)
            wb_auth.audit(None, username, "captcha_failed", ip, ua)
            return jsonify({
                "ok": False, "code": "captcha_required", "error": "请输入正确的图形验证码",
                "captchaRequired": True, "captchaId": cap["captchaId"],
                "captchaImage": cap["image"], "captchaTtl": cap["ttl"],
            }), 400

    res = wb_auth.login(username, password, ip, ua, remember)
    if not res.get("ok"):
        if res.get("code") != "locked" and AUTH_CAPTCHA_MODE != "off" and wb_auth.captcha_required(
                username, ip, AUTH_CAPTCHA_MODE):
            cap = wb_auth.issue_captcha(ip)
            res.update({
                "captchaRequired": True, "captchaId": cap["captchaId"],
                "captchaImage": cap["image"], "captchaTtl": cap["ttl"],
            })
        code = 423 if res.get("code") == "locked" else (403 if res.get("code") == "disabled" else 401)
        return jsonify(res), code

    resp = jsonify({"ok": True, "user": res["user"]})
    resp.headers.add("Set-Cookie", wb_auth.cookie_header(
        "wb_session", res["token"], res["ttl"], secure=AUTH_COOKIE_SECURE, http_only=True))
    resp.headers.add("Set-Cookie", wb_auth.cookie_header(
        "wb_csrf", res["csrf"], res["ttl"], secure=AUTH_COOKIE_SECURE, http_only=False))
    return _auth_no_store(resp)


@app.post("/api/auth/logout")
def auth_logout():
    wb_auth.logout(getattr(g, "session_token", "") or request.cookies.get("wb_session", ""))
    resp = jsonify({"ok": True})
    resp.headers.add("Set-Cookie", wb_auth.clear_cookie_header("wb_session", AUTH_COOKIE_SECURE, True))
    resp.headers.add("Set-Cookie", wb_auth.clear_cookie_header("wb_csrf", AUTH_COOKIE_SECURE, False))
    return _auth_no_store(resp)


@app.post("/api/auth/change-password")
def auth_change_password():
    if not wb_auth.has_users():
        return jsonify({"ok": False, "error": "未启用登录"}), 400
    u = getattr(g, "auth_user", None)
    if not u:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "code": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    res = wb_auth.change_password(
        u["id"], str(data.get("oldPassword") or ""), str(data.get("newPassword") or ""),
        _auth_ip(), _auth_ua(), except_token=getattr(g, "session_token", ""),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


def _admin_required():
    u = getattr(g, "auth_user", None)
    if not u:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "code": "unauthorized"}), 401
    if u.get("role") != "admin":
        return jsonify({"ok": False, "error": "需要管理员权限"}), 403
    return None


@app.get("/api/auth/users")
def auth_users_list():
    err = _admin_required()
    if err: return err
    return jsonify({"ok": True, "users": wb_auth.list_users()})


@app.post("/api/auth/users")
def auth_users_create():
    err = _admin_required()
    if err: return err
    data = request.get_json(silent=True) or {}
    res = wb_auth.create_user(
        str(data.get("username") or ""), str(data.get("password") or ""),
        str(data.get("displayName") or ""), str(data.get("role") or "user"),
        actor=(g.auth_user or {}).get("username", ""),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/auth/users/<int:user_id>/reset-password")
def auth_users_reset_password(user_id):
    err = _admin_required()
    if err: return err
    data = request.get_json(silent=True) or {}
    res = wb_auth.reset_user_password(
        user_id, str(data.get("newPassword") or ""), actor=(g.auth_user or {}).get("username", ""))
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/auth/users/<int:user_id>/status")
def auth_users_set_status(user_id):
    err = _admin_required()
    if err: return err
    if g.auth_user["id"] == user_id:
        return jsonify({"ok": False, "error": "不能修改当前登录账号的状态"}), 400
    data = request.get_json(silent=True) or {}
    res = wb_auth.set_user_status(
        user_id, str(data.get("status") or ""), actor=(g.auth_user or {}).get("username", ""))
    return jsonify(res), (200 if res.get("ok") else 400)


@app.delete("/api/auth/users/<int:user_id>")
def auth_users_delete(user_id):
    err = _admin_required()
    if err: return err
    if g.auth_user["id"] == user_id:
        return jsonify({"ok": False, "error": "不能删除当前登录账号"}), 400
    res = wb_auth.delete_user(user_id, actor=(g.auth_user or {}).get("username", ""))
    return jsonify(res), (200 if res.get("ok") else 400)


@app.get("/")
def index(): return send_from_directory(os.path.join(BASE, "static"), "index.html")


@app.get("/api/search")
def search():
    q = request.args.get("q", "").strip()
    return jsonify(engine.search_stocks(q, limit=10) if q else [])


@app.get("/api/concepts")
def concepts():
    q = request.args.get("code", "").strip()
    try:
        res = engine.suggest_concepts(q)
        return (jsonify(res), 404) if res.get("error") else jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _run(jid, code, themes, peers, end, refresh, runs_dir):
    job = JOBS[jid]
    def prog(msg, pct): job.update(msg=msg, pct=pct)
    try:
        r = engine.analyze(code, themes, peers or None, end or None, prog, refresh)
        fn = f"{r['meta']['code']}_{r['meta']['last_date']}_{dt.datetime.now().strftime('%H%M%S')}.json"
        json.dump(r, open(os.path.join(runs_dir, fn), "w", encoding="utf-8"), ensure_ascii=False)
        r["meta"]["file"] = fn
        job.update(status="done", result=r, pct=100)
    except Exception as e:
        job.update(status="error", error=f"{e}", trace=traceback.format_exc()[-1500:])


@app.post("/api/run")
def run():
    d = request.get_json(force=True)
    raw = str(d.get("code", "")).strip()
    code, mkt, _ = engine.resolve_stock(raw)
    themes = [t for t in d.get("themes", []) if t]
    if not code or not themes: return jsonify({"error": "需要有效股票代码/名称和至少一个产业概念"}), 400
    peers = [p.strip() for p in str(d.get("peers", "")).replace(",", "\n").split() if p.strip()]
    jid = uuid.uuid4().hex[:8]
    JOBS[jid] = {"status": "running", "msg": "开始", "pct": 0, "uid": _current_uid()}
    threading.Thread(target=_run, args=(jid, code, themes, peers, d.get("end"), bool(d.get("refresh")), _user_runs_dir()), daemon=True).start()
    return jsonify({"job": jid})


@app.get("/api/job/<jid>")
def job(jid):
    j = JOBS.get(jid)
    if not j or j.get("uid") != _current_uid():
        return jsonify({"error": "no job"}), 404
    return jsonify(j)


@app.get("/api/history")
def history():
    out = []
    for f in sorted(glob.glob(os.path.join(_user_runs_dir(), "*.json")), reverse=True)[:50]:
        try:
            r = json.load(open(f, encoding="utf-8")); m = r["meta"]; c = r["conclusion"]
            out.append({"file": os.path.basename(f), "code": m["code"], "name": m.get("name"), "market": m.get("market", "A"),
                        "date": m["last_date"], "themes": m["themes"], "stage": c["stage"], "green": c["green"],
                        "red": c["red"], "at": m["generated_at"]})
        except Exception: pass
    return jsonify(out)


@app.get("/api/history/<fn>")
def history_one(fn):
    p = os.path.join(_user_runs_dir(), os.path.basename(fn))
    if not os.path.exists(p): return jsonify({"error": "not found"}), 404
    r = json.load(open(p, encoding="utf-8")); r["meta"]["file"] = fn
    return jsonify(r)


@app.get("/api/realtime/<q>")
def realtime(q):
    code, market, _ = engine.resolve_stock(q)
    if not code:
        return jsonify({"error": f"无效股票代码或名称：{q}"}), 400
    raw_peers = request.args.get("peers", "")
    peer_pat = r"^\d{5}$" if market == "HK" else r"^\d{6}$"
    peer_len = 5 if market == "HK" else 6
    peer_list, seen = [], {code}
    for p in raw_peers.split(","):
        px = p.strip()[:peer_len]
        if re.match(peer_pat, px) and px not in seen:
            seen.add(px)
            peer_list.append(px)
            if len(peer_list) >= 60:
                break
    board = request.args.get("board", "").strip()

    if market == "HK":
        quotes = engine.hk_quotes_batch([code] + peer_list + ["HSI", "HSTECH"])
        if code not in quotes:
            return jsonify({"error": "新浪港股实时行情获取失败"}), 502
        src_label = "新浪港股实时行情"
    else:
        quotes = engine.em_quotes_batch([code] + peer_list)
        if code not in quotes:
            return jsonify({"error": "东方财富实时行情获取失败"}), 502
        src_label = "东方财富实时行情 (hsmarketwg)"

    stock_q = quotes[code]
    peers_list = []
    for c in peer_list:
        qp = quotes.get(c)
        if not qp or qp.get("price") is None:
            continue
        peers_list.append({
            "code": c, "name": qp["name"], "price": qp["price"], "pct": qp["pct"],
            "turnover": qp.get("turnover"), "amount_yi": qp["amount_yi"],
            "is_zt": qp["is_zt"], "is_dt": qp["is_dt"], "time": qp["time"],
        })
    peers_list.sort(key=lambda x: x["pct"] if x["pct"] is not None else -999, reverse=True)
    peers_summary = None
    if peers_list:
        pcts = [x["pct"] for x in peers_list if x["pct"] is not None]
        tot = len(pcts)
        up = sum(p > 0 for p in pcts)
        dn = sum(p < 0 for p in pcts)
        avg_pct = round(sum(pcts) / tot, 2) if tot else None
        peers_summary = {
            "total": tot,
            "up": up,
            "down": dn,
            "flat": tot - up - dn,
            "up_ratio": round(up / tot * 100, 1) if tot else 0.0,
            "zt": sum(x["is_zt"] for x in peers_list),
            "dt": sum(x["is_dt"] for x in peers_list),
            "gt5": sum(p >= 5 for p in pcts),
            "lt5": sum(p <= -5 for p in pcts),
            "gt10": sum(p >= 10 for p in pcts),
            "lt10": sum(p <= -10 for p in pcts),
            "avg_pct": avg_pct,
            "amount_yi": round(sum(x["amount_yi"] or 0 for x in peers_list), 2),
            "gap": round((stock_q["pct"] or 0) - avg_pct, 2) if avg_pct is not None and stock_q["pct"] is not None else None,
        }

    board_live = None
    intraday = None
    sentiment = None
    if market == "A":
        board_live = engine.ths_board_live(board) if board else None
        prev_amt = request.args.get("prev_amt")
        intraday = engine.intraday_a_metrics(code, stock_q.get("pre_close"), prev_amt, stock_q.get("date"))
        sentiment = engine.market_sentiment_a()
    else:
        hsi, ht = quotes.get("HSI"), quotes.get("HSTECH")
        sentiment = {
            "market": "HK",
            "hsi_pct": hsi["pct"] if hsi else None,
            "hstech_pct": ht["pct"] if ht else None,
        }
        if board == "恒生指数" and hsi:
            board_live = {"板块涨幅": f"{hsi['pct']:+.2f}%", "昨收": str(hsi["pre_close"]),
                          "涨跌家数": f"{peers_summary['up']}/{peers_summary['down']}" if peers_summary else "-",
                          "成交额(亿)": str(hsi["amount_yi"])}
        elif board == "恒生科技" and ht:
            board_live = {"板块涨幅": f"{ht['pct']:+.2f}%", "昨收": str(ht["pre_close"]),
                          "涨跌家数": f"{peers_summary['up']}/{peers_summary['down']}" if peers_summary else "-",
                          "成交额(亿)": str(ht["amount_yi"])}
        elif board.startswith("港股同业") and peers_summary:
            board_live = {"板块涨幅": f"{peers_summary['avg_pct']:+.2f}%",
                          "涨跌家数": f"{peers_summary['up']}/{peers_summary['down']}",
                          "涨幅排名": f"恒科 {ht['pct']:+.2f}%" if ht and ht.get("pct") is not None else "-",
                          "成交额(亿)": str(peers_summary["amount_yi"])}

    return jsonify({
        "market": market,
        "currency": "HKD" if market == "HK" else "CNY",
        "stock": stock_q,
        "peers_summary": peers_summary,
        "peers_list": peers_list,
        "board_live": board_live,
        "intraday": intraday,
        "sentiment": sentiment,
        "source": src_label,
        "fetched_at": dt.datetime.now().strftime("%H:%M:%S"),
    })


@app.get("/api/rt_kline_flow/<code>")
def rt_kline_flow(code):
    period = request.args.get("period", "5m")
    if period not in ("1m", "5m", "1D"):
        period = "5m"
    mkt = engine.detect_market(code)
    if not mkt:
        return jsonify({"error": "代码格式应为 6位A股 或 5位港股"}), 400
    q = engine.hk_quote(code) if mkt == "HK" else engine.em_quote(code)
    return jsonify(engine.rt_kline_and_flow(code, period=period, live_quote=q))


@app.post("/api/decision")
def decision():
    d = request.get_json(force=True)
    sig_ctx = d.get("signal_ctx")
    frames = d.get("replay_frames")
    if (not sig_ctx or frames is None) and d.get("file"):
        p = os.path.join(_user_runs_dir(), os.path.basename(str(d["file"])))
        if os.path.exists(p):
            saved = json.load(open(p, encoding="utf-8"))
            if not sig_ctx: sig_ctx = saved.get("signal_ctx")
            if frames is None: frames = saved.get("replay_frames")
    if not sig_ctx:
        return jsonify({"error": "缺少 signal_ctx（请重新运行一次完整验证以生成买点上下文）"}), 400
    params = d.get("params")
    sse_gate = engine.get_sse_gate_safe(refresh=False)
    dec = engine.compute_buy_signals(sig_ctx, d.get("live"), params, sse_gate=sse_gate)
    if frames:
        dec["replay"] = engine.evaluate_replay(frames, params)
    return jsonify(dec)


@app.route("/api/notes/<code>", methods=["GET", "POST"])
def notes(code):
    p = os.path.join(_user_notes_dir(), f"{os.path.basename(code)[:6]}.json")
    if request.method == "POST":
        d = request.get_json(force=True); d["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return jsonify({"ok": True, "updated": d["updated"]})
    return jsonify(json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {})


# ==================== 全市场选股雷达接口（独立于买入决策） ====================
RADAR_JOBS = {}


@app.get("/api/radar/overview")
def radar_overview():
    refresh = request.args.get("refresh") == "1"
    try:
        macro = radar.macro_overview(refresh=refresh)
        themes = radar.scan_themes(refresh=refresh)
        return jsonify({"macro": macro, "themes": themes})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _run_radar_screen(jid, themes):
    job = RADAR_JOBS[jid]
    def prog(msg, pct): job.update(msg=msg, pct=pct)
    try:
        res = radar.screen_candidates(themes, progress_cb=prog)
        job.update(status="done", result=res, pct=100)
    except Exception as e:
        job.update(status="error", error=f"{e}", trace=traceback.format_exc()[-1500:])


@app.post("/api/radar/screen")
def radar_screen():
    d = request.get_json(force=True)
    themes = d.get("themes") or []
    if not themes:
        return jsonify({"error": "请至少选择或输入 1 个主线板块"}), 400
    jid = uuid.uuid4().hex[:8]
    RADAR_JOBS[jid] = {"status": "running", "msg": "准备筛选…", "pct": 0, "uid": _current_uid()}
    threading.Thread(target=_run_radar_screen, args=(jid, themes), daemon=True).start()
    return jsonify({"job": jid})


@app.get("/api/radar/job/<jid>")
def radar_job(jid):
    j = RADAR_JOBS.get(jid)
    if not j or j.get("uid") != _current_uid():
        return jsonify({"error": "no radar job"}), 404
    return jsonify(j)


@app.route("/api/radar/watchlist", methods=["GET", "POST"])
def radar_watchlist():
    wf = _user_watchlist_file()
    if request.method == "POST":
        d = request.get_json(force=True)
        q = str(d.get("code") or "").strip()
        if not q:
            return jsonify({"error": "请输入股票代码或名称"}), 400
        item, err = radar.watchlist_add(q, theme=d.get("theme", ""), note=d.get("note", ""), role=d.get("role", ""), watch_file=wf)
        if err:
            return jsonify({"error": err}), 400
        return jsonify({"ok": True, "item": item, "list": radar.watchlist_load(wf)})
    return jsonify(radar.watchlist_load(wf))


@app.delete("/api/radar/watchlist/<code>")
def radar_watchlist_del(code):
    return jsonify({"ok": True, "list": radar.watchlist_remove(code, watch_file=_user_watchlist_file())})


@app.get("/api/radar/monitor")
def radar_monitor():
    mode = request.args.get("mode", "intraday")
    if mode not in ("intraday", "auction"):
        mode = "intraday"
    eco = request.args.get("eco", "").strip()
    if eco in ("", "auto"):
        eco = None
    try:
        return jsonify(radar.monitor_watchlist(mode=mode, eco=eco, watch_file=_user_watchlist_file()))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/radar/stock_audit/<code>")
def radar_stock_audit(code):
    try:
        res = radar.stock_audit(code)
        return (jsonify(res), 404) if res.get("error") else jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


_MICROCAP_CACHE = {"ts": 0.0, "data": None}


@app.get("/api/radar/microcap")
def radar_microcap():
    """纯展示只读接口：获取东财微盘股(BK1158)实时涨幅、较沪深300剪刀差与近5日涨幅（30秒缓存，零联动）"""
    now = time.time()
    if _MICROCAP_CACHE["data"] is not None and (now - _MICROCAP_CACHE["ts"]) < 30.0:
        return jsonify(_MICROCAP_CACHE["data"])
    try:
        import requests as _req
        sess = _req.Session()
        sess.trust_env = False
        sess.headers.update({"User-Agent": "Mozilla/5.0", "Connection": "close"})

        d_em = {}
        for _ in range(2):
            try:
                r_em = sess.get(
                    "https://push2.eastmoney.com/api/qt/stock/get",
                    params={"secid": "90.BK1158", "fields": "f43,f58,f60,f104,f105,f170"},
                    timeout=3.5,
                ).json()
                d_em = (r_em or {}).get("data") or {}
                if d_em:
                    break
            except Exception:
                continue
        raw_pct = d_em.get("f170")
        pct = round(float(raw_pct) / 100.0, 2) if isinstance(raw_pct, (int, float)) else None
        if pct is None:
            px, pre = d_em.get("f43"), d_em.get("f60")
            if isinstance(px, (int, float)) and isinstance(pre, (int, float)) and pre > 0:
                pct = round((float(px) / float(pre) - 1.0) * 100.0, 2)
        up_v = int(d_em["f104"]) if isinstance(d_em.get("f104"), (int, float)) and d_em["f104"] > 0 else None
        dn_v = int(d_em["f105"]) if isinstance(d_em.get("f105"), (int, float)) and d_em["f105"] > 0 else None
        src_name = str(d_em.get("f58") or "微盘股")

        hs300_pct = None
        gz2000_pct = None
        try:
            r_qt = sess.get("https://qt.gtimg.cn/q=sh000300,sz399303", timeout=4).text
            for line in r_qt.splitlines():
                if '"' not in line:
                    continue
                parts = line.split('"')[1].split("~")
                if len(parts) > 4:
                    cur_p, pre_p = float(parts[3]), float(parts[4])
                    if pre_p > 0:
                        p_val = round((cur_p / pre_p - 1.0) * 100.0, 2)
                        if "v_sh000300=" in line:
                            hs300_pct = p_val
                        elif "v_sz399303=" in line:
                            gz2000_pct = p_val
        except Exception:
            pass

        ret5 = None
        if pct is not None:
            try:
                r_kl = sess.get(
                    "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                    params={
                        "secid": "90.BK1158", "klt": "101", "fqt": "1",
                        "lmt": "7", "end": "20500101", "fields1": "f1,f2,f3", "fields2": "f51,f53",
                    },
                    timeout=3.5,
                ).json()
                kl = ((r_kl or {}).get("data") or {}).get("klines") or []
                closes = [float(x.split(",")[1]) for x in kl if "," in x]
                if len(closes) >= 6 and closes[-6] > 0:
                    ret5 = round((closes[-1] / closes[-6] - 1.0) * 100.0, 2)
            except Exception:
                ret5 = None
        elif gz2000_pct is not None:
            # 东财 push2 偶发断连时，平滑降级到腾讯国证2000(小微盘代表)
            pct = gz2000_pct
            src_name = "国证2000(小微盘)"
            try:
                r_kl2 = sess.get(
                    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                    params={"param": "sz399303,day,,,7,qfq"},
                    timeout=4,
                ).json()
                days = ((r_kl2 or {}).get("data") or {}).get("sz399303", {}).get("day") or []
                closes = [float(x[2]) for x in days if len(x) >= 3]
                if len(closes) >= 6 and closes[-6] > 0:
                    ret5 = round((closes[-1] / closes[-6] - 1.0) * 100.0, 2)
            except Exception:
                ret5 = None

        spread_hs300 = round(pct - hs300_pct, 2) if (pct is not None and hs300_pct is not None) else None
        res = {
            "ok": pct is not None,
            "name": src_name,
            "pct": pct,
            "hs300_pct": hs300_pct,
            "spread_hs300": spread_hs300,
            "ret5": ret5,
            "up": up_v,
            "dn": dn_v,
            "fetched_at": dt.datetime.now().strftime("%H:%M:%S"),
        }
        if res["ok"]:
            _MICROCAP_CACHE["ts"] = now
            _MICROCAP_CACHE["data"] = res
        return jsonify(res)
    except Exception:
        return jsonify({"ok": False})


def _start_early30_scheduler():
    """交易日早盘 09:45 与 10:00 自动无感采集全市场及同花顺板块早盘半小时快照"""
    def _loop():
        done_keys = set()
        while True:
            try:
                now = dt.datetime.now()
                if now.weekday() < 5:
                    hm = now.hour * 60 + now.minute
                    day_s = now.strftime("%Y%m%d")
                    if (9 * 60 + 45) <= hm <= (9 * 60 + 52) and f"{day_s}:0945" not in done_keys:
                        done_keys.add(f"{day_s}:0945")
                        radar.capture_early30_snapshot("snap_0945")
                    elif (10 * 60) <= hm <= (10 * 60 + 8) and f"{day_s}:1000" not in done_keys:
                        done_keys.add(f"{day_s}:1000")
                        radar.capture_early30_snapshot("snap_1000")
            except Exception as e:
                print(f"[early30] snapshot skip: {e}")
            time.sleep(45)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


app.register_blueprint(sse_bp)
app.register_blueprint(s520_bp)
app.register_blueprint(sim_bp)


if __name__ == "__main__":
    start_sse_scheduler()
    _start_early30_scheduler()
    _host = os.environ.get("WORKBENCH_HOST", "127.0.0.1")
    _port = int(os.environ.get("WORKBENCH_PORT", "8765"))
    print(f"工作台已启动: http://{_host}:{_port}")
    app.run(host=_host, port=_port, debug=False, threaded=True)
