"""独立模块：🎯 520 / 二波战法（v2.0）
严格只读复用 engine / radar 的行情缓存、主线母题、宏观诊断与排雷函数，不修改任何现有板块逻辑。

v2.0 核心升级：
1. A / B 双池分工：
   - A 池（人气二波池）：近 15 日涨停/连板/龙虎榜/选股雷达活跃主线/观察池 → 专扫「梅开二度(234)」「老520强势二浪」「回踩20日线」
   - B 池（全市场活跃趋势池）：新浪全市场快照剔除 ST 与当日成交额 < 3 亿 → 专扫「金叉试仓」「粘合发散」「回踩20日线」
2. 大盘 4 档诊断参考灯（仅作提示与逆势/冰点打标，绝不隐藏扫描结果）：
   - 🟢 正常/偏暖 · 🟡 普通弱势/逆势豁免 · 🧊 极端冰点/盯反弹 · 🔴 高位/高杠杆下跌中继（+ 手动黑天鹅开关）
3. 严格收盘确认（不做盘中猜量折算）+ 交易日双定时自动扫描：14:45 尾盘 + 15:05 盘后（带 Mac 系统通知）。
"""
import os
import re
import glob
import json
import uuid
import time
import threading
import traceback
import subprocess
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests
from flask import Blueprint, request, jsonify

import engine
import radar

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
RADAR_CACHE_DIR = os.path.join(DATA_DIR, "radar_cache")
RADAR_HIST_DIR = os.path.join(DATA_DIR, "radar_hist")
POS_FILE = os.path.join(DATA_DIR, "positions_520.json")
LATEST_FILE = os.path.join(DATA_DIR, "s520_latest.json")
CONFIG_FILE = os.path.join(DATA_DIR, "s520_config.json")
os.makedirs(DATA_DIR, exist_ok=True)

_LOCK = threading.Lock()
_JOBS = {}
_ACTIVE_JOB_ID = None
_ALERT_SENT = {}  # key: f"{day}:{code}:{level}:{tag}" -> ts
_SCHED_FIRED = set()  # key: f"{day}:{slot}"
_SCHED_STARTED = False

DEFAULT_CONFIG = {
    "black_swan": False,
    "auto_scan": True,
    "include_cyb": True,
    "schedule_mode": "ab",  # "ab" | "a"
    "min_amt_yi": 3.0,
}

s520_bp = Blueprint("strategy_520", __name__, url_prefix="/api/s520")


def _safe_float(v, default=None):
    try:
        if v is None:
            return default
        fv = float(v)
        if np.isnan(fv) or np.isinf(fv):
            return default
        return fv
    except Exception:
        return default


def _direct_sess():
    """直连 Session（trust_env=False 避开本地代理 TLS 断连）"""
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://finance.sina.com.cn/",
    })
    return s


def _send_mac_notify(title: str, message: str):
    """发送 macOS 右上角原生系统通知（静默兜底，绝不阻塞主流程）"""
    try:
        t = str(title).replace('"', "'").replace("\\", "")
        m = str(message).replace('"', "'").replace("\\", "")
        script = f'display notification "{m}" with title "{t}" sound name "Glass"'
        subprocess.Popen(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _is_tail_confirm_window(now_dt=None) -> bool:
    """14:45 ~ 15:05 尾盘收盘确认窗口（避免盘中一秒假跌破扫损）"""
    now_dt = now_dt or dt.datetime.now()
    hm = now_dt.hour * 60 + now_dt.minute
    return (14 * 60 + 45) <= hm <= (15 * 60 + 5)


def _is_after_close(now_dt=None) -> bool:
    now_dt = now_dt or dt.datetime.now()
    hm = now_dt.hour * 60 + now_dt.minute
    return hm >= (15 * 60) or hm < (9 * 60 + 15) or now_dt.weekday() >= 5


_SSE_DB_LAST_CACHE = {"ts": 0.0, "ds": None}


def _last_sse_db_date_str():
    """只读 sse_mtf.db 内最后一个真实日线交易日（不受内存宏观补值影响，10分钟缓存）"""
    now_ts = time.time()
    if _SSE_DB_LAST_CACHE["ds"] and (now_ts - _SSE_DB_LAST_CACHE["ts"]) < 600:
        return _SSE_DB_LAST_CACHE["ds"]
    ds = None
    try:
        import sqlite3
        dbp = os.path.join(DATA_DIR, "sse_mtf.db")
        if os.path.exists(dbp):
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=3)
            row = conn.execute(
                "SELECT payload FROM kline_cache WHERE symbol='000001.SH' AND tf='1D' ORDER BY length(payload) DESC LIMIT 1"
            ).fetchone()
            conn.close()
            bars = json.loads(row[0]) if (row and row[0]) else []
            dts = sorted(str(b.get("dt") or "")[:10] for b in bars if b.get("dt"))
            ds = dts[-1] if dts else None
    except Exception:
        ds = None
    if ds:
        _SSE_DB_LAST_CACHE.update(ts=now_ts, ds=ds)
    return ds


def _current_session_date_str(now_dt=None) -> str:
    """当前实时行情归属的真实交易时段日期：09:15盘前与周末归属上一已收盘交易日，避免跨午夜伪造未来交易日K线"""
    now_dt = now_dt or dt.datetime.now()
    hm = now_dt.hour * 60 + now_dt.minute
    today_str = now_dt.date().strftime("%Y-%m-%d")
    if hm < (9 * 60 + 15) or now_dt.weekday() >= 5:
        return _last_sse_db_date_str() or today_str
    return today_str


def _load_config():
    with _LOCK:
        cfg = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_FILE):
            try:
                d = json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
                if isinstance(d, dict):
                    cfg.update(d)
            except Exception:
                pass
        cfg["black_swan"] = bool(cfg.get("black_swan", False))
        cfg["auto_scan"] = bool(cfg.get("auto_scan", True))
        cfg["include_cyb"] = bool(cfg.get("include_cyb", True))
        cfg["schedule_mode"] = "a" if cfg.get("schedule_mode") == "a" else "ab"
        cfg["min_amt_yi"] = max(0.5, float(_safe_float(cfg.get("min_amt_yi"), 3.0) or 3.0))
        return cfg


def _save_config(patch: dict):
    cfg = _load_config()
    if "black_swan" in patch:
        cfg["black_swan"] = bool(patch["black_swan"])
    if "auto_scan" in patch:
        cfg["auto_scan"] = bool(patch["auto_scan"])
    if "include_cyb" in patch:
        cfg["include_cyb"] = bool(patch["include_cyb"])
    if "schedule_mode" in patch and patch["schedule_mode"] in ("a", "ab"):
        cfg["schedule_mode"] = patch["schedule_mode"]
    if "min_amt_yi" in patch:
        v = _safe_float(patch["min_amt_yi"], 3.0)
        if v and v >= 0.5:
            cfg["min_amt_yi"] = round(v, 1)
    with _LOCK:
        try:
            json.dump(cfg, open(CONFIG_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass
    return cfg


def _next_schedule_info(cfg=None):
    cfg = cfg or _load_config()
    if not cfg.get("auto_scan"):
        return "自动扫描已关闭"
    now = dt.datetime.now()
    hm = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        return "下个交易日 14:45 / 15:05"
    if hm < 14 * 60 + 45:
        return "今日 14:45 尾盘 · 15:05 盘后"
    if hm < 15 * 60 + 5:
        return "今日 15:05 盘后"
    return "明日 14:45 尾盘 · 15:05 盘后"


def _get_macro_gate():
    """大盘 4 档诊断参考灯（仅作提示，绝不隐藏扫描结果）"""
    cfg = _load_config()
    sse = {}
    try:
        sse = engine.get_sse_gate_safe(refresh=False) or {}
    except Exception:
        sse = {}

    macro = {}
    mf = os.path.join(RADAR_CACHE_DIR, "macro_overview.json")
    if os.path.exists(mf):
        try:
            macro = json.load(open(mf, "r", encoding="utf-8")) or {}
        except Exception:
            macro = {}

    sent = macro.get("sentiment") or {}
    breadth = macro.get("breadth") or {}
    idx_struct = macro.get("index_structure") or {}
    sh_st = idx_struct.get("sh") or {}
    zz_st = idx_struct.get("zz1000") or {}
    margin = macro.get("margin") or {}
    deriv = macro.get("derivatives") or {}
    etf = macro.get("etf_support") or {}
    fx = macro.get("fx_bond") or {}

    dt_cnt = int(_safe_float(sent.get("dt"), 0) or 0)
    zt_cnt = int(_safe_float(sent.get("zt"), 0) or 0)
    dn_cnt = int(_safe_float(breadth.get("dn_cnt"), 0) or 0)
    up_cnt = int(_safe_float(breadth.get("up_cnt"), 0) or 0)

    sh_pct = _safe_float(sh_st.get("pct1"))
    zz_pct = _safe_float(zz_st.get("pct1"))
    for it in (macro.get("indices") or []):
        sym = str(it.get("symbol") or "")
        if sym == "sh000001" and it.get("pct") is not None:
            sh_pct = _safe_float(it.get("pct"), sh_pct)
        elif sym == "sh000852" and it.get("pct") is not None:
            zz_pct = _safe_float(it.get("pct"), zz_pct)
    sh_pct = sh_pct if sh_pct is not None else 0.0
    zz_pct = zz_pct if zz_pct is not None else 0.0

    w_sh = _safe_float(sh_st.get("winner_pct"))
    w_zz = _safe_float(zz_st.get("winner_pct"))
    w_vals = [x for x in (w_sh, w_zz) if x is not None]
    winner_avg = round(sum(w_vals) / len(w_vals), 1) if w_vals else None

    m_ratio = _safe_float(margin.get("margin_buy_ratio"))
    if m_ratio is None and _is_after_close():
        mb = _safe_float(margin.get("margin_buy_yi"))
        tot = _safe_float(macro.get("total_amt_yi"))
        if mb and tot and tot > 5000:
            m_ratio = round(mb / tot * 100.0, 2)

    usdcnh_pct = _safe_float(fx.get("usdcnh_pct"))
    us10y_chg5 = _safe_float(fx.get("us10y_chg5_bp"))
    iv_peaked = bool(deriv.get("iv_peaked"))
    iv_surging = bool(deriv.get("iv_surging"))
    etf_active = bool(etf.get("etf_support_active"))

    sse_title = str(sse.get("referee_title") or sse.get("label") or "")
    sse_light = str(sse.get("referee_light") or sse.get("color") or "").lower()
    sse_pos_cap = str(sse.get("final_pos_cap_label") or "-")
    sse_buy_action = str(sse.get("buy_action") or "")

    # 极端踩踏阈值
    is_panic = (dt_cnt >= 50) or (dn_cnt >= 4300) or (sh_pct <= -3.0) or (zz_pct <= -3.5)

    # 高位/高杠杆风险特征
    high_chip = (winner_avg is not None and winner_avg >= 70.0)
    high_margin = (m_ratio is not None and m_ratio >= 10.0)
    fx_pressure = (usdcnh_pct is not None and usdcnh_pct >= 0.45) or (us10y_chg5 is not None and us10y_chg5 >= 15.0)
    sse_bear = any(k in sse_title for k in ("M顶", "下跌中继", "空头破位", "极弱")) or (sse_light == "red")

    reasons = []
    if macro:
        reasons.append(f"涨{up_cnt}/跌{dn_cnt} · 涨停{zt_cnt}/跌停{dt_cnt}")
        reasons.append(f"上证 {sh_pct:+.2f}%")
        if winner_avg is not None:
            reasons.append(f"指数获利盘均值 {winner_avg:.1f}%")
        if m_ratio is not None:
            reasons.append(f"两融买占 {m_ratio:.2f}%")
        if etf_active:
            reasons.append("ETF 放量托底")
        if iv_peaked:
            reasons.append("期权 IV 见顶")
        elif iv_surging:
            reasons.append("期权 IV 飙升")
    if sse_title:
        reasons.append(f"上证多周期：{sse_title}")

    if cfg.get("black_swan"):
        tier = "red"
        label = "🔴 手动黑天鹅防守"
        advice = "已开启手动极端防守，建议暂不开新仓（仍保留扫描结果供复盘）。"
        release_hint = "事件消化后手动关闭右上角「黑天鹅防守」开关。"
    elif not macro and not sse.get("available"):
        tier = "gray"
        label = "大盘门禁待刷新"
        advice = "尚未读取到选股雷达宏观缓存，请先打开「选股雷达」刷新全市场数据。"
        release_hint = ""
    elif is_panic:
        risk_hits = sum([high_chip, high_margin, fx_pressure, sse_bear])
        if high_chip or high_margin or risk_hits >= 2:
            tier = "red"
            label = "🔴 高位/高杠杆下跌中继"
            advice = "防下跌中继，暂不开新仓；仍保留扫描结果供复盘，切勿盲目接飞刀。"
            release_hint = "不按天数解除：等上证多周期走出「下跌→盘整缩量→爆量反弹」自动切回。"
        else:
            tier = "ice"
            label = "🧊 极端冰点 · 盯反弹窗口"
            advice = "疑似一次性情绪错杀，当天不接飞刀；把 [🧊冰点抗跌] 强股放入明日预备池，次日见爆量反弹抢先手。"
            release_hint = "关注次日缩量盘整后爆量反弹 / 跌停收敛 / ETF 托底。"
    elif dt_cnt >= 20 or sse_bear or (
        sse_light == "yellow" and ("空仓" in sse_pos_cap or "禁止买入" in sse_buy_action or sh_pct <= -0.8)
    ):
        tier = "yellow"
        label = "🟡 普通弱势 · 逆势豁免"
        advice = "指数偏弱但未发生系统性踩踏，不禁止扫描；优先看 [🛡逆势穿越] 强股，建议降半仓试错。"
        release_hint = "指数转强或跌停回落后恢复 🟢。"
    else:
        tier = "green"
        label = "🟢 正常 / 偏暖"
        advice = "大盘环境正常，按 520/二波标准规则与常规仓位执行。"
        release_hint = ""

    return {
        "available": bool(macro or sse.get("available")),
        "tier": tier,  # green | yellow | ice | red | gray
        "color": tier,
        "label": label,
        "advice": advice,
        "release_hint": release_hint,
        "reasons": reasons,
        "pos_cap_label": sse_pos_cap,
        "buy_action": sse_buy_action,
        "sh_pct": round(sh_pct, 2),
        "zz1000_pct": round(zz_pct, 2),
        "dt_cnt": dt_cnt,
        "dn_cnt": dn_cnt,
        "winner_avg": winner_avg,
        "is_red": tier == "red",
        "is_ice": tier == "ice",
        "is_yellow": tier == "yellow",
        "black_swan": bool(cfg.get("black_swan")),
        "macro_updated_at": macro.get("updated_at") or "",
    }


def _fetch_tx_quotes_batch(codes):
    """腾讯行情高速批量拉取（每次最多 60 只，返回 volume 单位为股、amount_yi 为亿、含外/内盘）"""
    out = {}
    uniq = []
    seen = set()
    for c in codes:
        c6 = str(c or "").strip()[:6]
        if re.match(r"^(00|30|60|68)\d{4}$", c6) and c6 not in seen:
            seen.add(c6)
            uniq.append(c6)
    if not uniq:
        return out
    sess = _direct_sess()
    today_dash = dt.date.today().strftime("%Y-%m-%d")
    for i in range(0, len(uniq), 60):
        chunk = uniq[i : i + 60]
        syms = [("sh" if c.startswith("6") else "sz") + c for c in chunk]
        try:
            r = sess.get("https://qt.gtimg.cn/q=" + ",".join(syms), timeout=6)
            if r.status_code != 200:
                continue
            r.encoding = "gbk"
            for line in r.text.splitlines():
                m = re.match(r'v_(?:sh|sz)(\d{6})="([^"]*)";?', line.strip())
                if not m:
                    continue
                c = m.group(1)
                parts = m.group(2).split("~")
                if len(parts) < 38:
                    continue
                px = _safe_float(parts[3])
                if not px or px <= 0:
                    continue
                pre = _safe_float(parts[4]) or px
                op = _safe_float(parts[5]) or px
                vol_shou = _safe_float(parts[6], 0.0) or 0.0
                wp = _safe_float(parts[7], 0.0) or 0.0
                np_ = _safe_float(parts[8], 0.0) or 0.0
                ts = str(parts[30] or "")
                q_date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if len(ts) >= 8 and ts[:8].isdigit() else today_dash
                hi = _safe_float(parts[33]) or max(px, op)
                lo = _safe_float(parts[34]) or min(px, op)
                amt_wan = _safe_float(parts[37], 0.0) or 0.0
                amt_yi = round(amt_wan / 1e4, 4)
                vol_shares = vol_shou * 100.0
                if amt_yi > 0 and vol_shares <= 0:
                    vol_shares = amt_yi * 1e8 / max(px, 0.01)
                out[c] = {
                    "code": c,
                    "name": parts[1].strip() or c,
                    "price": px,
                    "pre_close": pre,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "volume": vol_shares,
                    "amount_yi": amt_yi,
                    "wp": wp,
                    "np": np_,
                    "date": q_date,
                }
        except Exception:
            continue
    return out


def _fetch_sina_active_snapshot(include_cyb: bool = True, min_amt_yi: float = 3.0, max_pages: int = 22):
    """拉取新浪全市场按成交额降序快照，剔除 ST 与成交额 < min_amt_yi 的冷门股（用于构建 B 池）"""
    pat = re.compile(r"^(00|30|60)\d{4}$") if include_cyb else re.compile(r"^(00|60)\d{4}$")
    rows = []
    quotes = {}
    today_dash = _current_session_date_str()
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    sess = _direct_sess()

    for page in range(1, max_pages + 1):
        data = None
        for attempt in range(2):
            try:
                cli = sess if attempt == 0 else engine._sess()
                r = cli.get(
                    url,
                    params={"page": str(page), "num": "80", "sort": "amount", "asc": "0", "node": "hs_a"},
                    timeout=7,
                )
                if r.status_code == 200 and r.text.strip().startswith("["):
                    data = r.json()
                    break
            except Exception:
                continue
        if not data:
            break
        hit_floor = False
        for it in data:
            amt_yuan = _safe_float(it.get("amount"), 0.0) or 0.0
            amt_yi = amt_yuan / 1e8
            if amt_yi < min_amt_yi:
                hit_floor = True
                break
            c = str(it.get("code") or "").strip()[:6]
            nm = str(it.get("name") or c).strip()
            if not pat.match(c) or ("ST" in nm.upper()) or ("退" in nm):
                continue
            px = _safe_float(it.get("trade"))
            if not px or px <= 0:
                continue
            pre = _safe_float(it.get("settlement")) or px
            op = _safe_float(it.get("open")) or px
            hi = _safe_float(it.get("high")) or max(px, op)
            lo = _safe_float(it.get("low")) or min(px, op)
            vol = _safe_float(it.get("volume"), 0.0) or 0.0  # 新浪接口为股
            if vol <= 0 and amt_yuan > 0:
                vol = amt_yuan / max(px, 0.01)
            rows.append({"code": c, "name": nm, "amt_yi": round(amt_yi, 2)})
            quotes[c] = {
                "code": c,
                "name": nm,
                "price": px,
                "pre_close": pre,
                "open": op,
                "high": hi,
                "low": lo,
                "volume": vol,
                "amount_yi": round(amt_yi, 4),
                "date": today_dash,
            }
        if hit_floor or len(data) < 60:
            break
    return rows, quotes


def _build_hot_pool(include_cyb: bool = True):
    """构建 A 池（人气二波池）：近 15 日涨停/连板/龙虎榜/选股雷达活跃主线/观察池"""
    pat = re.compile(r"^(00|30|60)\d{4}$") if include_cyb else re.compile(r"^(00|60)\d{4}$")
    pool = {}  # code -> meta
    top3_supers = set()
    active_themes = set()
    theme_pct_map = {}
    super_pct_map = {}

    def _add(code, name="", theme="", super_theme="", is_zt=False, lhb_wan=0.0):
        c = str(code or "").strip()[:6]
        if not pat.match(c):
            return
        if name and ("ST" in name.upper() or "退" in name):
            return
        cur = pool.get(c)
        if cur is None:
            pool[c] = {
                "code": c,
                "name": name or c,
                "theme": theme or "",
                "super_theme": super_theme or "",
                "in_top3_super": bool(super_theme and super_theme in top3_supers),
                "recent_zt": bool(is_zt),
                "lhb_net_wan": float(lhb_wan or 0.0),
                "pool": "A",
            }
        else:
            if name and cur["name"] == cur["code"]:
                cur["name"] = name
            if not cur["theme"] and theme:
                cur["theme"] = theme
            if not cur["super_theme"] and super_theme:
                cur["super_theme"] = super_theme
            if super_theme and super_theme in top3_supers:
                cur["in_top3_super"] = True
            if is_zt:
                cur["recent_zt"] = True
            if lhb_wan and abs(float(lhb_wan)) > abs(cur["lhb_net_wan"]):
                cur["lhb_net_wan"] = float(lhb_wan)

    # 1) 读取选股雷达最新 scan_themes.json（前排主线、连板梯队、龙虎榜）
    st_file = os.path.join(RADAR_CACHE_DIR, "scan_themes.json")
    if os.path.exists(st_file):
        try:
            td = json.load(open(st_file, "r", encoding="utf-8"))
            for s in (td.get("super_summary") or [])[:3]:
                if s.get("super_theme"):
                    top3_supers.add(s["super_theme"])
            for s in (td.get("super_summary") or []):
                stnm = s.get("super_theme")
                spct = _safe_float(s.get("avg_pct") or s.get("best_pct"))
                if stnm and spct is not None:
                    super_pct_map[stnm] = spct
            for t in (td.get("themes") or []):
                tnm = t.get("name") or ""
                stnm = t.get("super_theme") or ""
                tpct = _safe_float(t.get("pct"))
                if tnm and tpct is not None:
                    theme_pct_map[tnm] = tpct
                if stnm and tpct is not None and stnm not in super_pct_map:
                    super_pct_map[stnm] = tpct
            for t in (td.get("themes") or [])[:12]:
                if t.get("funnel_stage") == "falsified":
                    continue
                tnm = t.get("name") or ""
                stnm = t.get("super_theme") or ""
                if tnm:
                    active_themes.add(tnm)
                for zc in (t.get("zt_codes") or []):
                    _add(zc, theme=tnm, super_theme=stnm, is_zt=True)
                if t.get("leader_code"):
                    _add(t["leader_code"], name=t.get("leader_name", ""), theme=tnm, super_theme=stnm)
            for grp in (td.get("ladder") or []):
                for s in (grp.get("stocks") or []):
                    _add(s.get("code"), name=s.get("name", ""), theme=s.get("industry", ""), is_zt=True)
            for lkey in ("lhb_resonance", "lhb_hotmoney"):
                for x in (td.get(lkey) or []):
                    _add(x.get("code"), name=x.get("name", ""), lhb_wan=x.get("net_wan", 0.0))
        except Exception:
            pass

    # 2) 读取近 15 个交易日历史主题快照里的活跃涨停股与前排股
    hist_files = sorted(glob.glob(os.path.join(RADAR_HIST_DIR, "themes_*.json")), reverse=True)[:15]
    for hf in hist_files:
        try:
            rows = json.load(open(hf, "r", encoding="utf-8"))
            if isinstance(rows, list):
                for t in rows[:10]:
                    tnm = t.get("name") or ""
                    stnm = t.get("super_theme") or ""
                    for zc in (t.get("zt_codes") or []):
                        _add(zc, theme=tnm, super_theme=stnm, is_zt=True)
        except Exception:
            pass

    # 3) 读取 stock_concepts_map.json 里属于当前活跃主线的成分股（最多补足到 ~280 只）
    cm_file = os.path.join(RADAR_CACHE_DIR, "stock_concepts_map.json")
    cm_cache = {}
    if os.path.exists(cm_file):
        try:
            cm_cache = json.load(open(cm_file, "r", encoding="utf-8")) or {}
        except Exception:
            cm_cache = {}
    if cm_cache and active_themes:
        for c, ent in cm_cache.items():
            if len(pool) >= 280:
                break
            raws = ent.get("raw") if isinstance(ent, dict) else (ent if isinstance(ent, list) else [])
            for rnm in raws[:4]:
                if rnm in active_themes:
                    _add(c, theme=rnm, super_theme=radar._get_super_theme(rnm))
                    break

    # 4) 读取今日/近期新浪概念高成交成分缓存
    sina_files = sorted(glob.glob(os.path.join(RADAR_CACHE_DIR, "sina_nodes", "*.json")), reverse=True)[:10]
    if not sina_files:
        sina_files = sorted(glob.glob(os.path.join(RADAR_CACHE_DIR, "sina_top_amt_*.json")), reverse=True)[:10]
    for sf in sina_files:
        if len(pool) >= 320:
            break
        try:
            rows = json.load(open(sf, "r", encoding="utf-8"))
            for r in (rows or [])[:8]:
                _add(r.get("code"), name=r.get("name", ""))
        except Exception:
            pass

    # 5) 加入用户现有核心观察池
    try:
        for w in radar.watchlist_load():
            _add(w.get("code"), name=w.get("name", ""), theme=w.get("theme", ""))
    except Exception:
        pass

    return pool, sorted(top3_supers), theme_pct_map, super_pct_map, cm_cache


def _merge_live_quote(df: pd.DataFrame, q: dict) -> pd.DataFrame:
    """若实时行情日期晚于或等于日线最后一行，则追加/更新当日 K 线（不做任何成交量折算）"""
    if df is None or len(df) == 0 or not q or not q.get("price"):
        return df
    q_date = str(q.get("date") or "").strip()[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", q_date):
        return df
    last_ds = df.index[-1].strftime("%Y-%m-%d")
    px = _safe_float(q.get("price"))
    if not px or px <= 0:
        return df
    pre = _safe_float(q.get("pre_close")) or float(df["close"].iloc[-1])
    op = _safe_float(q.get("open")) or px
    hi = max(_safe_float(q.get("high")) or px, px, op)
    lo = min(_safe_float(q.get("low")) or px, px, op)
    amt = (_safe_float(q.get("amount_yi")) or 0.0) * 1e8
    vol = _safe_float(q.get("volume"))
    # 防止手/股单位不一致（统一按股）
    if amt > 0 and px > 0:
        est_vol = amt / px
        if vol is None or vol <= 0 or (vol < est_vol * 0.05) or (vol > est_vol * 20.0):
            vol = est_vol
    elif vol is None or vol < 0:
        vol = 0.0
    ret = (px / pre - 1.0) if pre and pre > 0 else 0.0
    out = df.copy()
    sess_dash = _current_session_date_str()
    if sess_dash and q_date > sess_dash:
        # 兜底防线：行情日期晚于当前真实交易时段（如跨午夜伪装的快照日期），只更新最后一根已有K线，不追加未来日期
        q_date = last_ds
    if q_date == last_ds:
        out.iloc[-1, out.columns.get_loc("close")] = px
        out.iloc[-1, out.columns.get_loc("high")] = max(float(out.iloc[-1]["high"]), hi)
        out.iloc[-1, out.columns.get_loc("low")] = min(float(out.iloc[-1]["low"]), lo)
        if amt > 0 and "amount" in out.columns:
            out.iloc[-1, out.columns.get_loc("amount")] = amt
        if vol > 0 and "volume" in out.columns:
            out.iloc[-1, out.columns.get_loc("volume")] = vol
        if "ret" in out.columns:
            out.iloc[-1, out.columns.get_loc("ret")] = ret
    elif q_date > last_ds:
        row = {c: np.nan for c in out.columns}
        row.update({"open": op, "high": hi, "low": lo, "close": px, "volume": vol, "amount": amt, "ret": ret})
        out.loc[pd.Timestamp(q_date)] = row
    return out


def _build_mini_kline(df: pd.DataFrame, stop_price, target_price, half_price=None):
    sub = df.tail(28).copy()
    ma5 = df["close"].rolling(5).mean().tail(len(sub))
    ma20 = df["close"].rolling(20).mean().tail(len(sub))
    dates = [idx.strftime("%m-%d") for idx in sub.index]
    ohlc = []
    vols = []
    for i in range(len(sub)):
        o = round(float(sub["open"].iloc[i]), 2)
        c = round(float(sub["close"].iloc[i]), 2)
        l = round(float(sub["low"].iloc[i]), 2)
        h = round(float(sub["high"].iloc[i]), 2)
        v = round(float(sub["volume"].iloc[i]), 0) if pd.notna(sub["volume"].iloc[i]) else 0
        ohlc.append([o, c, l, h])
        vols.append([i, v, 1 if c >= o else -1])
    return {
        "dates": dates,
        "ohlc": ohlc,
        "vols": vols,
        "ma5": [round(float(x), 2) if pd.notna(x) else None for x in ma5],
        "ma20": [round(float(x), 2) if pd.notna(x) else None for x in ma20],
        "buy_idx": len(dates) - 1,
        "stop_price": round(float(stop_price), 2) if stop_price else None,
        "target_price": round(float(target_price), 2) if target_price else None,
        "half_price": round(float(half_price), 2) if half_price else None,
    }


def _evaluate_stock(meta, df, q, supply_maps, gate, theme_pct_map, super_pct_map, sse_today=None):
    """按 v2.0 框架判定单只股票是否命中今日 5 类买点或明日预备池（先做轻量图形过滤再算筹码排雷以提速）"""
    if df is None or len(df) < 35:
        return None, None

    code = meta["code"]
    pool_tag = meta.get("pool", "A")  # "A" or "B"
    name = (q or {}).get("name") or meta["name"]
    if "ST" in name.upper() or "退" in name:
        return None, None

    is_cyb = code.startswith("30")
    zt_th = 0.195 if is_cyb else 0.095
    boom_th = 0.12 if is_cyb else 0.095
    big_yang_th = 0.07 if is_cyb else 0.04

    closes = df["close"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    vols = df["volume"].to_numpy(dtype=float)
    amts = df["amount"].to_numpy(dtype=float) if "amount" in df.columns else closes * vols

    if closes[-1] <= 0 or closes[-2] <= 0:
        return None, None

    ma5 = pd.Series(closes).rolling(5).mean().to_numpy(dtype=float)
    ma20 = pd.Series(closes).rolling(20).mean().to_numpy(dtype=float)
    vma5 = pd.Series(vols).rolling(5).mean().to_numpy(dtype=float)
    if np.isnan(ma20[-1]) or np.isnan(ma20[-6]) or ma20[-6] <= 0 or np.isnan(vma5[-2]) or vma5[-2] <= 0:
        return None, None

    price = float(closes[-1])
    pre_close = float(closes[-2])
    op = float(opens[-1])
    hi = float(highs[-1])
    pct = (price / pre_close - 1.0) * 100.0
    amt_yi = float(amts[-1]) / 1e8 if amts[-1] > 0 else ((q or {}).get("amount_yi") or 0.0)
    vr = float(vols[-1]) / float(vma5[-2])

    # 公共前置过滤 1：20 日线是否向上（520 顺势策略必须向上；A 池「深V共振」单独允许在 20 日线下方触发）
    ma20_slope = (ma20[-1] / ma20[-4] - 1.0) * 100.0
    ma20_up = bool(ma20[-1] > ma20[-4] and ma20[-1] > ma20[-6] * 0.998)
    sse_rebound_today = bool((sse_today or {}).get("is_rebound"))
    can_try_deepv = bool(pool_tag == "A" and sse_rebound_today and len(closes) >= 32)
    if (not ma20_up) and (not can_try_deepv):
        return None, None

    # 公共前置过滤 2：成交额与均线位置（B 池严格 >= 3 亿，A 池 >= 2 亿，买点触发均 >= 3 亿）
    min_req_amt = 3.0 if pool_tag == "B" else 2.0
    if amt_yi < min_req_amt:
        return None, None
    if ma20_up and price < ma20[-1] * 0.975:
        if not can_try_deepv:
            return None, None
        ma20_up = False

    wp, np_ = (q or {}).get("wp") or 0, (q or {}).get("np") or 0
    outer_ratio = round(wp / (wp + np_) * 100.0, 1) if (wp + np_) > 0 else None

    # K 线质量检查（上影线过长）
    body = max(abs(price - op), pre_close * 0.005)
    upper_shadow = hi - max(price, op)
    is_zt_now = (price / pre_close - 1.0) >= zt_th
    bad_upper = (not is_zt_now) and (upper_shadow > body * 1.15) and (upper_shadow / pre_close >= 0.03)

    # 大盘逆势 / 冰点抗跌标签
    gate_tier = (gate or {}).get("tier") or "green"
    sh_pct = float((gate or {}).get("sh_pct") or 0.0)
    t_pct = theme_pct_map.get(meta.get("theme") or "")
    s_pct = super_pct_map.get(meta.get("super_theme") or "")
    board_red = (t_pct is not None and t_pct > 0) or (s_pct is not None and s_pct > 0)
    is_counter_trend = bool(gate_tier in ("yellow", "red", "ice") and board_red and pct > 0 and pct >= max(sh_pct + 2.0, 1.0))
    is_ice_resilient = bool(gate_tier == "ice" and price >= ma20[-1] * 0.995 and pct >= sh_pct + 1.8)

    recent15_rets = (closes[-15:] / closes[-16:-1]) - 1.0 if len(closes) >= 16 else np.array([])
    has_recent_zt = bool(meta["recent_zt"] or (len(recent15_rets) and np.any(recent15_rets >= zt_th)))
    prev_run = ((np.max(highs[-15:-1]) / max(np.min(lows[-20:-5]), 0.01)) - 1.0) * 100.0 if len(closes) >= 21 else 0.0

    # --- 轻量级候选买点形态判定（按 A/B 池分工） ---
    raw_hits = []  # (prio, tkey, tlbl, tcol, extra_sc, sp, splan, spct, tp, wlo, hpx, rs_extra)

    if amt_yi >= 3.0 and (not bad_upper) and ma20_up and price >= ma20[-1] * 0.995:
        if pool_tag == "A":
            # 1) 梅开二度（N字二波 / 234 口诀，仅 A 池）
            boom_idx = None
            for k in range(len(closes) - 3, max(len(closes) - 10, 1), -1):
                if (closes[k] / closes[k - 1] - 1.0) >= boom_th:
                    boom_idx = k
                    break
            if boom_idx is not None:
                pb_len = (len(closes) - 1) - boom_idx - 1
                if 2 <= pb_len <= 6:
                    half_px = (opens[boom_idx] + closes[boom_idx]) / 2.0
                    pb_lows = lows[boom_idx + 1 : -1]
                    pb_vols = vols[boom_idx + 1 : -1]
                    pb_min_low = float(np.min(pb_lows))
                    pb_min_vol = float(np.min(pb_vols))
                    boom_vol = float(vols[boom_idx])
                    is_shrink = (boom_vol > 0 and pb_min_vol <= boom_vol * 0.55 and float(np.mean(pb_vols)) <= boom_vol * 0.78)
                    hold_half = pb_min_low >= half_px * 0.985
                    engulf = (price > opens[-2] and price > closes[-2] and price > op and vr >= 1.4 and pct >= (big_yang_th * 100.0))
                    if is_shrink and hold_half and engulf:
                        extra = 18.0
                        rse = []
                        ratio_v = pb_min_vol / max(boom_vol, 1.0)
                        if ratio_v <= 0.35:
                            extra += 8.0
                            rse.append(f"234极致缩量({ratio_v:.2f}x)")
                        else:
                            rse.append(f"缩量回调{pb_len}天")
                        rse.append(f"今放量{vr:.1f}x反包")
                        def_sp = 6.0 if is_cyb else 5.0
                        sp = max(pb_min_low * 0.99, price * (1.0 - def_sp / 100.0))
                        tp = price + (price - sp) * 2.0
                        raw_hits.append((5, "nwave", "梅开二度 N字二波", "red", extra, sp, "A", def_sp, tp, pb_min_low, half_px, rse))

            # 2) 老 520 强势二浪（仅 A 池）
            if ma5[-2] > ma20[-2] and ma5[-1] > ma20[-1] and ((ma5[-2] / ma20[-2] - 1.0) <= 0.022):
                if closes[-2] <= ma5[-2] * 1.01 and price >= ma5[-1] * 1.002 and price > op:
                    pb_min_v = float(np.min(vols[-4:-1])) / max(float(vma5[-2]), 1.0)
                    if pb_min_v <= 0.85 and vr >= 1.1:
                        extra = 14.0
                        rse = []
                        if pb_min_v <= 0.6:
                            extra += 6.0
                            rse.append(f"缩量{pb_min_v:.2f}x")
                        rse.append(f"5线不破20线·重站5日({vr:.1f}x)")
                        wash_lo = float(np.min(lows[-4:-1]))
                        def_sp = 6.0 if is_cyb else 5.0
                        sp = max(min(wash_lo, ma20[-1]) * 0.992, price * (1.0 - def_sp / 100.0))
                        tp = price + (price - sp) * 2.0
                        raw_hits.append((4, "old520", "老520强势二浪", "yellow", extra, sp, "A", def_sp, tp, wash_lo, None, rse))

        # 3) 回踩 20 日线低吸（A/B 池均可）
        touched_20 = any(abs(lows[-k] / ma20[-k] - 1.0) <= 0.022 or (lows[-k] <= ma20[-k] * 1.015 and closes[-k] >= ma20[-k] * 0.985) for k in (1, 2, 3))
        if touched_20 and price >= ma5[-1] * 1.002 and price > op and (closes[-2] <= ma5[-2] * 1.015 or lows[-1] <= ma5[-1]):
            pb_vr = float(np.min(vols[-4:-1])) / max(float(vma5[-2]), 1.0)
            heavy_break = any(closes[-k] < ma20[-k] * 0.985 and vols[-k] >= vma5[-k - 1] * 1.05 for k in (2, 3) if not np.isnan(vma5[-k - 1]))
            if (not heavy_break) and pb_vr <= 0.85 and vr >= 1.05:
                extra = 12.0
                rse = []
                if pb_vr <= 0.6:
                    extra += 8.0
                    rse.append(f"极致缩量{pb_vr:.2f}x")
                if prev_run >= 15.0:
                    extra += 5.0
                    rse.append("前波强势")
                if vr >= 1.3:
                    extra += 4.0
                    rse.append(f"今放量{vr:.1f}x")
                wash_lo = float(np.min(lows[-3:]))
                def_sp = 6.0 if is_cyb else 5.0
                sp = max(min(wash_lo, ma20[-1]) * 0.99, price * (1.0 - def_sp / 100.0))
                tp = price + (price - sp) * 2.0
                raw_hits.append((3, "dip20", "回踩20日线低吸", "green", extra, sp, "A", def_sp, tp, wash_lo, None, rse))

        if pool_tag == "B" or meta.get("also_b"):
            # 4) 粘合发散启动（B 池主扫；若开启双池，A 池中也在 B 池成交额 >=3 亿的票也可命中）
            if len(closes) >= 25:
                gaps = np.abs(ma5[-11:-1] / ma20[-11:-1] - 1.0)
                if np.all(~np.isnan(gaps)) and float(np.max(gaps)) <= 0.025 and float(np.mean(gaps)) <= 0.015:
                    if ma5[-1] > ma20[-1] and price >= ma5[-1] and vr >= 1.5 and (price / pre_close - 1.0) >= (0.045 if is_cyb else 0.025):
                        extra = 10.0
                        rse = ["粘合横盘10日+"]
                        if (price / pre_close - 1.0) >= big_yang_th:
                            extra += 8.0
                            rse.append(f"标志大阳+{pct:.1f}%")
                        if price >= float(np.max(highs[-21:-1])) * 0.995:
                            extra += 6.0
                            rse.append("破20日新高")
                        if vr >= 2.0:
                            extra += 4.0
                        def_sp = 5.5 if is_cyb else 4.0
                        sp = max(ma20[-1] * 0.99, price * (1.0 - def_sp / 100.0))
                        tp = price + (price - sp) * 2.0
                        raw_hits.append((2, "squeeze", "粘合发散启动", "yellow", extra, sp, "A", def_sp, tp, ma20[-1], None, rse))

            # 5) 金叉试仓（B 池主扫）
            crossed = (ma5[-1] > ma20[-1]) and (ma5[-2] <= ma20[-2] or (ma5[-3] <= ma20[-3] and ma5[-2] <= ma20[-2] * 1.005))
            if crossed and price >= ma20[-1] * 1.005 and price > op and vr >= 1.2:
                extra = 4.0
                rse = []
                if (price / pre_close - 1.0) >= big_yang_th:
                    extra += 10.0
                    rse.append(f"实体大阳+{pct:.1f}%")
                if ma20_slope >= 0.8:
                    extra += 6.0
                    rse.append("20线陡峭向上")
                if vr >= 1.8:
                    extra += 5.0
                    rse.append(f"放量{vr:.1f}x")
                if price >= float(np.max(highs[-21:-1])) * 0.995:
                    extra += 6.0
                    rse.append("突破20日平台")
                def_sp = 5.0 if is_cyb else 4.0
                sp = max(ma5[-1] * 0.99, price * (1.0 - def_sp / 100.0))
                tp = price + (price - sp) * 2.0
                raw_hits.append((1, "gold", "金叉试仓", "yellow", extra, sp, "B", def_sp, tp, ma5[-1], None, rse))

    # 6) 💛 深V共振（大盘急跌止跌 + A池人气股真正「先高后低」砸破20日线后放量反包，绝不在上升趋势乱标）
    if can_try_deepv and amt_yi >= 3.0 and (not bad_upper) and (not any(h[1] in ("nwave", "old520", "dip20", "squeeze", "gold") for h in raw_hits)):
        # 必须在低位坑里（昨日收盘不高于 MA20*1.02，且 MA5<MA20 或 MA20 尚未明显向上）
        in_pit = (pre_close <= ma20[-2] * 1.02) and ((ma5[-2] <= ma20[-2]) or (not ma20_up))
        lo_win_start = len(lows) - 6
        lo_rel = int(np.argmin(lows[lo_win_start:]))
        lo_idx = lo_win_start + lo_rel
        dd_lo = float(lows[lo_idx])
        dd_hi = float(np.max(highs[max(0, lo_idx - 12) : lo_idx])) if lo_idx > 0 else 0.0
        drawdown = (dd_lo / dd_hi - 1.0) if dd_hi > 0 else 0.0
        broke_ma20 = (not np.isnan(ma20[lo_idx])) and (dd_lo < ma20[lo_idx] * 0.98)
        sse_pct_today = float((sse_today or {}).get("pct") or 0.0)
        r30 = (closes[-30:] / closes[-31:-1]) - 1.0
        has_pop30 = bool(has_recent_zt or np.any(r30 >= (0.10 if is_cyb else 0.07)))
        engulf_v = (price > op and price > pre_close and price >= opens[-2] * 0.995 and price >= ma5[-1] * 0.995)
        if in_pit and broke_ma20 and drawdown <= -0.12 and has_pop30 and engulf_v and pct >= (big_yang_th * 100.0) and (pct - sse_pct_today) >= 3.0 and (vr >= 1.15 or is_zt_now):
            v_low = dd_lo
            def_sp = 7.0 if is_cyb else 6.0
            sp = max(v_low * 0.99, price * (1.0 - def_sp / 100.0))
            tp = price + (price - sp) * 2.0
            rse = [f"大盘止跌({sse_pct_today:+.1f}%)共振", f"急跌{drawdown*100:.0f}%后反包+{pct:.1f}%", f"量比{vr:.1f}x" if not is_zt_now else "涨停反包"]
            raw_hits.append((4, "deepv", "💛 深V共振", "yellow", 14.0, sp, "A", def_sp, tp, v_low, None, rse))

    # --- 轻量级明日预备池形态判定 ---
    prep_type, prep_hint, sup_label = None, None, None
    dist_ma20 = (price / ma20[-1] - 1.0) * 100.0
    dist_ma5 = (ma5[-1] / price - 1.0) * 100.0

    if not raw_hits and ma20_up:
        if vr < 0.95 and price >= ma20[-1] * 0.985:
            if pool_tag == "A":
                for k in range(len(closes) - 2, max(len(closes) - 7, 1), -1):
                    if (closes[k] / closes[k - 1] - 1.0) >= boom_th:
                        pb_days = (len(closes) - 1) - k
                        if 1 <= pb_days <= 4:
                            half_px = (opens[k] + closes[k]) / 2.0
                            if lows[-1] >= half_px * 0.985 and vols[-1] <= vols[k] * 0.55:
                                prep_type = "234缩量回调"
                                prep_hint = f"缩量第{pb_days}天(量缩至{vols[-1]/max(vols[k],1):.2f}x)，等倍量阳包阴"
                                sup_label = f"涨停半分位 {half_px:.2f}"
                                break
                if not prep_type and ma5[-1] > ma20[-1] and (ma5[-1] / ma20[-1] - 1.0) <= 0.018 and -1.0 <= dist_ma5 <= 3.5:
                    prep_type = "老520二浪"
                    prep_hint = f"5日线贴近20日线未下穿，距5日线差{max(0.0, dist_ma5):.1f}%"
                    sup_label = f"MA20 {ma20[-1]:.2f}"

            if not prep_type and -1.2 <= dist_ma20 <= 2.5 and 0.0 <= dist_ma5 <= 4.0:
                prep_type = "回踩20日线"
                prep_hint = f"已缩量({vr:.2f}x)靠近MA20，距5日线差{dist_ma5:.1f}%"
                sup_label = f"MA20 {ma20[-1]:.2f}"

        if not prep_type and is_ice_resilient and vr <= 1.4:
            prep_type = "冰点抗跌"
            prep_hint = f"普跌日守住MA20({dist_ma20:+.1f}%)且跑赢上证{pct - sh_pct:+.1f}%，盯次日爆量反弹"
            sup_label = f"MA20 {ma20[-1]:.2f}"

    if not raw_hits and not prep_type:
        return None, None

    # --- 仅对命中候选的股票执行筹码阻力与 5 维排雷（大幅提速） ---
    chip = radar._compute_chip_resistance(df, price)
    adim = radar._compute_a_dimensions(df, code)
    unlock_map = (supply_maps or {}).get("unlock") or {}
    reduce_map = (supply_maps or {}).get("reduce") or {}
    has_supply = (code in unlock_map) or (code in reduce_map)
    if adim["reg_risk"]["status"] == "red":
        return None, None
    quant_bad = (adim["quant_trap"]["count"] >= 6)
    chip_bad = (chip["status"] == "red")

    base_sc = 45.0
    base_rs = []
    if meta["in_top3_super"]:
        base_sc += 14.0
        base_rs.append(f"{meta['theme'] or meta['super_theme']}主线")
    elif meta["theme"]:
        base_sc += 6.0
        base_rs.append(meta["theme"])
    if meta["lhb_net_wan"] > 1000:
        base_sc += 6.0
        base_rs.append("龙虎榜净买")
    if has_recent_zt:
        base_sc += 6.0
        base_rs.append("近期有板")
    if is_counter_trend:
        base_sc += 5.0
    if chip["status"] == "green":
        base_sc += 6.0
    elif chip_bad:
        base_sc -= 14.0
    if quant_bad:
        base_sc -= 10.0
    if has_supply:
        base_sc -= 12.0
    if outer_ratio is not None and outer_ratio < 50.0:
        base_sc -= 8.0

    theme_display = meta["theme"] or ("热点股" if pool_tag == "A" else "趋势活跃")

    buy_item = None
    if raw_hits:
        raw_hits.sort(key=lambda x: (x[0] * 3 + x[4], x[0]), reverse=True)
        prio, tkey, tlbl, tcol, extra, sp, splan, spct, tp, wlo, hpx, rse = raw_hits[0]
        sc = min(99, round(base_sc + extra))
        if sc >= 52:
            rs = base_rs + rse
            buy_item = {
                "code": code,
                "name": name,
                "pool": pool_tag,
                "is_cyb": is_cyb,
                "is_counter_trend": is_counter_trend,
                "is_ice_resilient": is_ice_resilient,
                "theme": theme_display,
                "super_theme": meta["super_theme"],
                "type_key": tkey,
                "type_label": tlbl,
                "type_color": tcol,
                "priority": prio,
                "score": int(sc),
                "price": round(price, 2),
                "pct": round(pct, 2),
                "amt_yi": round(amt_yi, 2),
                "vol_ratio": round(vr, 2),
                "outer_ratio": outer_ratio,
                "ma5": round(float(ma5[-1]), 2),
                "ma20": round(float(ma20[-1]), 2),
                "stop_price": round(float(sp), 2),
                "stop_plan": splan,
                "stop_pct": spct,
                "target_price": round(float(tp), 2),
                "wash_low": round(float(wlo), 2) if wlo else None,
                "half_price": round(float(hpx), 2) if hpx else None,
                "reason": " · ".join(rs[:3]) if rs else f"量比{vr:.1f}x",
                "chip_label": chip["label"],
                "has_supply": has_supply,
                "kline": _build_mini_kline(df, sp, tp, hpx),
            }

    prep_item = None
    if buy_item is None and prep_type:
        s_theme = 30.0 if meta["in_top3_super"] else (18.0 if meta["theme"] else 10.0)
        s_tight = max(0.0, 14.0 - abs(dist_ma20) * 3.5) + (10.0 if vr <= 0.6 else 5.0) + max(0.0, 6.0 - max(0.0, dist_ma5) * 1.5)
        zt_1y = adim["temperament"]["zt_days"]
        s_pop = (10.0 if has_recent_zt else 0.0) + min(6.0, zt_1y * 1.2) + (4.0 if meta["lhb_net_wan"] > 0 else 0.0)
        if is_ice_resilient:
            s_pop = min(20.0, s_pop + 6.0)
        s_clean = 20.0
        if chip_bad:
            s_clean -= 10.0
        elif chip["status"] == "yellow":
            s_clean -= 4.0
        if quant_bad:
            s_clean -= 6.0
        if has_supply:
            s_clean -= 10.0
        p_score = round(max(0.0, min(100.0, s_theme + s_tight + s_pop + s_clean)), 1)
        if p_score >= 48 and not (has_supply and chip_bad):
            prep_item = {
                "code": code,
                "name": name,
                "pool": pool_tag,
                "is_cyb": is_cyb,
                "is_counter_trend": is_counter_trend,
                "is_ice_resilient": is_ice_resilient,
                "theme": theme_display,
                "super_theme": meta["super_theme"],
                "prep_type": prep_type,
                "hint": prep_hint,
                "support": sup_label,
                "price": round(price, 2),
                "pct": round(pct, 2),
                "vol_ratio": round(vr, 2),
                "dist_ma5": round(max(0.0, dist_ma5), 2),
                "score": int(round(p_score)),
            }

    return buy_item, prep_item


def _apply_diversified_top(items, limit, max_per_theme=3, max_per_type=None):
    """按分数精选 Top N，并防单一细分板块或买点类型扎堆"""
    out = []
    th_cnt = {}
    ty_cnt = {}
    for it in items:
        if len(out) >= limit:
            break
        th = it.get("theme") or "other"
        ty = it.get("type_key") or it.get("prep_type") or "other"
        if th not in ("趋势活跃", "热点股", "other") and th_cnt.get(th, 0) >= max_per_theme:
            continue
        if max_per_type is not None and ty_cnt.get(ty, 0) >= max_per_type:
            continue
        out.append(it)
        th_cnt[th] = th_cnt.get(th, 0) + 1
        ty_cnt[ty] = ty_cnt.get(ty, 0) + 1
    return out


def _run_scan_job(jid, include_cyb: bool, mode: str = "ab", trigger: str = "手动"):
    global _ACTIVE_JOB_ID
    job = _JOBS[jid]

    def prog(msg, pct):
        job.update(msg=msg, pct=pct)

    try:
        cfg = _load_config()
        min_amt_yi = cfg["min_amt_yi"]
        prog("构建 A 池（人气二波池）…", 6)
        pool, top3_supers, theme_pct_map, super_pct_map, cm_cache = _build_hot_pool(include_cyb=include_cyb)
        count_a = len(pool)
        count_b = 0
        quotes = {}
        b_note = ""

        if mode == "ab":
            prog(f"拉取全市场快照构建 B 池（成交 ≥ {min_amt_yi:.0f} 亿）…", 16)
            b_rows, b_quotes = _fetch_sina_active_snapshot(include_cyb=include_cyb, min_amt_yi=min_amt_yi)
            quotes.update(b_quotes)
            if not b_rows:
                b_note = "（B 池全市场快照暂不可用，本次仅扫描 A 池）"
            else:
                for r in b_rows:
                    c = r["code"]
                    if c in pool:
                        pool[c]["also_b"] = True
                        if r["name"] and pool[c]["name"] == c:
                            pool[c]["name"] = r["name"]
                    else:
                        thm = ""
                        sthm = ""
                        ent = cm_cache.get(c)
                        raws = ent.get("raw") if isinstance(ent, dict) else (ent if isinstance(ent, list) else [])
                        if raws:
                            thm = str(raws[0])
                            try:
                                sthm = radar._get_super_theme(thm) or ""
                            except Exception:
                                sthm = ""
                        pool[c] = {
                            "code": c,
                            "name": r["name"] or c,
                            "theme": thm,
                            "super_theme": sthm,
                            "in_top3_super": bool(sthm and sthm in top3_supers),
                            "recent_zt": False,
                            "lhb_net_wan": 0.0,
                            "pool": "B",
                        }
                        count_b += 1

        codes = list(pool.keys())
        gate = _get_macro_gate()
        if not codes:
            res = {
                "scanned": 0, "count_a": 0, "count_b": 0, "mode": mode, "trigger": trigger,
                "include_cyb": include_cyb, "min_amt_yi": min_amt_yi, "note": b_note,
                "top3_supers": top3_supers, "top_buys": [], "all_buys": [],
                "top_prep": [], "all_prep": [], "gate": gate,
                "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            job.update(status="done", pct=100, msg="完成（当前扫描池为空）", result=res)
            return

        # 补齐 A 池（含内外盘 wp/np）及缺失标的实时行情
        need_q = [c for c in codes if (c not in quotes) or (pool[c]["pool"] == "A")]
        prog(f"批量拉取 {len(need_q)} 只标的实时行情（含内外盘）…", 28)
        if need_q:
            quotes.update(_fetch_tx_quotes_batch(need_q))
            still_miss = [c for c in codes if c not in quotes]
            if still_miss:
                for i in range(0, len(still_miss), 60):
                    try:
                        quotes.update(engine.em_quotes_batch(still_miss[i : i + 60]) or {})
                    except Exception:
                        pass

        try:
            supply_maps = radar._get_supply_maps() or {}
        except Exception:
            supply_maps = {}

        total = len(codes)
        prog(f"并发分析 0/{total} 只标的（A池 {count_a} + B池 {count_b}）…", 38)
        ctx = engine.Ctx()
        start_d = (dt.date.today() - dt.timedelta(days=210)).strftime("%Y%m%d")
        end_d = dt.date.today().strftime("%Y%m%d")
        sse_map = _load_sse_daily_map()
        sse_today = sse_map.get(_current_session_date_str()) or (sse_map.get(sorted(sse_map.keys())[-1]) if sse_map else None)

        data_fail = []

        def _one(c):
            try:
                df = engine.daily(ctx, c, start_d, end_d)
                if df is None or len(df) < 35:
                    data_fail.append((c, f"日线不足({0 if df is None else len(df)})"))
                    return None, None
                df = _merge_live_quote(df, quotes.get(c))
                return _evaluate_stock(pool[c], df, quotes.get(c), supply_maps, gate, theme_pct_map, super_pct_map, sse_today=sse_today)
            except Exception as e:
                data_fail.append((c, f"{type(e).__name__}: {str(e)[:60]}"))
                return None, None

        all_buys = []
        all_prep = []
        done = 0
        workers = 10 if total > 400 else 8
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for b_it, p_it in ex.map(_one, codes):
                done += 1
                if done % 60 == 0 or done == total:
                    p = 38 + int(done / total * 52)
                    prog(f"并发分析 {done}/{total} 只标的…", min(90, p))
                if b_it is not None:
                    all_buys.append(b_it)
                if p_it is not None:
                    all_prep.append(p_it)

        prog("按强弱打分与防扎堆规则精选 Top 榜单…", 94)
        all_buys.sort(key=lambda x: (1 if x.get("is_counter_trend") else 0, x["score"] + x["priority"] * 2, x["vol_ratio"]), reverse=True)
        all_prep.sort(key=lambda x: (1 if x.get("is_ice_resilient") else 0, x["score"], -x["dist_ma5"]), reverse=True)

        top_buys = _apply_diversified_top(all_buys, limit=6, max_per_theme=2, max_per_type=3)
        top_prep = _apply_diversified_top(all_prep, limit=10, max_per_theme=3)

        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        res = {
            "scanned": total,
            "count_a": count_a,
            "count_b": count_b,
            "mode": mode,
            "trigger": trigger,
            "include_cyb": include_cyb,
            "min_amt_yi": min_amt_yi,
            "data_fail": len(data_fail),
            "data_fail_sample": [f"{c}({m})" for c, m in data_fail[:5]],
            "note": (b_note or "") + (f"（{len(data_fail)}只日线缺失/异常未评估，样例：{', '.join(str(c) for c, _ in data_fail[:5])}）" if data_fail else ""),
            "top3_supers": top3_supers,
            "top_buys": top_buys,
            "all_buys": all_buys[:50],
            "top_prep": top_prep,
            "all_prep": all_prep[:60],
            "gate": gate,
            "generated_at": now_str,
        }
        try:
            with _LOCK:
                json.dump(res, open(LATEST_FILE, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        job.update(status="done", pct=100, msg="扫描完成", result=res)
        if trigger.startswith("定时"):
            _send_mac_notify(
                f"520战法 · {trigger}扫描完成",
                f"共扫 {total} 只 · 命中买点 {len(all_buys)} 只 · 明日预备 {len(all_prep)} 只",
            )
    except Exception as e:
        job.update(status="error", error=str(e), trace=traceback.format_exc()[-1200:])
    finally:
        with _LOCK:
            if _ACTIVE_JOB_ID == jid:
                _ACTIVE_JOB_ID = None


def _start_scan_job(include_cyb: bool, mode: str = "ab", trigger: str = "手动"):
    global _ACTIVE_JOB_ID
    with _LOCK:
        if _ACTIVE_JOB_ID and _ACTIVE_JOB_ID in _JOBS and _JOBS[_ACTIVE_JOB_ID].get("status") == "running":
            return _ACTIVE_JOB_ID, True
        jid = uuid.uuid4().hex[:8]
        _ACTIVE_JOB_ID = jid
        _JOBS[jid] = {"status": "running", "pct": 3, "msg": f"准备启动扫描（{trigger}）…", "mode": mode, "trigger": trigger}
    threading.Thread(target=_run_scan_job, args=(jid, include_cyb, mode, trigger), daemon=True).start()
    return jid, False


def _scheduler_loop():
    """后台轻量化定时调度：交易日 14:45 尾盘 + 15:05 盘后自动扫描"""
    while True:
        try:
            time.sleep(20)
            now = dt.datetime.now()
            if now.weekday() >= 5:
                continue
            cfg = _load_config()
            if not cfg.get("auto_scan"):
                continue
            hm = now.hour * 60 + now.minute
            today_s = now.strftime("%Y%m%d")
            # 14:45 尾盘扫描（容忍 2 分钟窗口）
            if (14 * 60 + 45) <= hm <= (14 * 60 + 47):
                k = f"{today_s}:1445"
                if k not in _SCHED_FIRED:
                    _SCHED_FIRED.add(k)
                    _start_scan_job(cfg["include_cyb"], cfg["schedule_mode"], trigger="定时 14:45 尾盘")
            # 15:05 盘后扫描（容忍 2 分钟窗口）
            elif (15 * 60 + 5) <= hm <= (15 * 60 + 7):
                k = f"{today_s}:1505"
                if k not in _SCHED_FIRED:
                    _SCHED_FIRED.add(k)
                    _start_scan_job(cfg["include_cyb"], cfg["schedule_mode"], trigger="定时 15:05 盘后")
            # 清理跨日去重集合
            if len(_SCHED_FIRED) > 10:
                _SCHED_FIRED.intersection_update({f"{today_s}:1445", f"{today_s}:1505"})
        except Exception:
            pass


def _ensure_scheduler():
    global _SCHED_STARTED
    with _LOCK:
        if _SCHED_STARTED:
            return
        _SCHED_STARTED = True
    threading.Thread(target=_scheduler_loop, daemon=True, name="s520-scheduler").start()


_ensure_scheduler()


def _load_positions():
    with _LOCK:
        if not os.path.exists(POS_FILE):
            return []
        try:
            d = json.load(open(POS_FILE, "r", encoding="utf-8"))
            return d if isinstance(d, list) else []
        except Exception:
            return []


def _save_positions(items):
    with _LOCK:
        json.dump(items[:30], open(POS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


@s520_bp.route("/config", methods=["GET", "POST"])
def api_config():
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        cfg = _save_config(d)
        return jsonify({"ok": True, "config": cfg, "gate": _get_macro_gate(), "next_schedule": _next_schedule_info(cfg)})
    cfg = _load_config()
    return jsonify({"config": cfg, "next_schedule": _next_schedule_info(cfg)})


@s520_bp.post("/scan")
def api_scan():
    d = request.get_json(silent=True) or {}
    cfg = _load_config()
    include_cyb = bool(d.get("include_cyb", cfg["include_cyb"]))
    mode = "a" if d.get("mode") == "a" else "ab"
    jid, reused = _start_scan_job(include_cyb, mode=mode, trigger="手动")
    return jsonify({"job": jid, "reused": reused})


@s520_bp.get("/job/<jid>")
def api_job(jid):
    j = _JOBS.get(jid)
    return jsonify(j) if j else (jsonify({"error": "no job"}), 404)


@s520_bp.get("/latest")
def api_latest():
    latest = None
    if os.path.exists(LATEST_FILE):
        try:
            latest = json.load(open(LATEST_FILE, "r", encoding="utf-8"))
        except Exception:
            latest = None
    cfg = _load_config()
    active_job = None
    with _LOCK:
        if _ACTIVE_JOB_ID and _ACTIVE_JOB_ID in _JOBS and _JOBS[_ACTIVE_JOB_ID].get("status") == "running":
            active_job = _ACTIVE_JOB_ID
    return jsonify({
        "latest": latest,
        "gate": _get_macro_gate(),
        "config": cfg,
        "next_schedule": _next_schedule_info(cfg),
        "active_job": active_job,
    })


@s520_bp.route("/positions", methods=["GET", "POST"])
def api_positions():
    if request.method == "POST":
        d = request.get_json(force=True) or {}
        raw = str(d.get("code") or "").strip()
        code, mkt, rname = engine.resolve_stock(raw)
        if not code or mkt != "A":
            return jsonify({"error": "请输入有效的 A 股 6 位代码或名称"}), 400
        q_live = None
        buy_price = _safe_float(d.get("buy_price"))
        disp_name = str(d.get("name") or rname or "").strip()
        if (not buy_price or buy_price <= 0) or (not disp_name or disp_name == code):
            q_live = _fetch_tx_quotes_batch([code]).get(code) or engine.em_quote(code)
        if not buy_price or buy_price <= 0:
            buy_price = _safe_float((q_live or {}).get("price"))
        if not buy_price or buy_price <= 0:
            return jsonify({"error": "请填写有效的买入价"}), 400
        if not disp_name or disp_name == code:
            disp_name = str((q_live or {}).get("name") or code).strip()

        is_cyb = code.startswith("30")
        stop_plan = str(d.get("stop_plan") or "A").upper()
        if stop_plan not in ("A", "B", "C"):
            stop_plan = "A"
        def_pct = (5.0 if stop_plan == "B" else 6.0) if is_cyb else (4.0 if stop_plan == "B" else 5.0)
        stop_pct = abs(_safe_float(d.get("stop_pct"), def_pct))
        wash_low = _safe_float(d.get("wash_low"))
        target_price = _safe_float(d.get("target_price")) or round(buy_price * (1.0 + stop_pct * 2.0 / 100.0), 2)

        item = {
            "code": code,
            "name": disp_name,
            "is_cyb": is_cyb,
            "buy_price": round(buy_price, 2),
            "buy_type": str(d.get("buy_type") or "手动买入"),
            "theme": str(d.get("theme") or ""),
            "stop_plan": stop_plan,
            "stop_pct": round(stop_pct, 1),
            "wash_low": round(wash_low, 2) if wash_low else None,
            "target_price": round(target_price, 2),
            "added_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        items = [x for x in _load_positions() if x["code"] != code]
        items.insert(0, item)
        _save_positions(items)
        return jsonify({"ok": True, "item": item, "list": items})
    return jsonify(_load_positions())


@s520_bp.delete("/positions/<code>")
def api_positions_del(code):
    c = str(code or "").strip()[:6]
    items = [x for x in _load_positions() if x["code"] != c]
    _save_positions(items)
    return jsonify({"ok": True, "list": items})


@s520_bp.get("/monitor")
def api_monitor():
    """实时监控持仓，输出三级卖出提醒（固定止损实时触发，均线破位在 14:45 尾盘确认窗正式触发）"""
    mac_notify = request.args.get("mac_notify", "0") == "1"
    items = _load_positions()
    gate = _get_macro_gate()
    latest_ts = None
    if os.path.exists(LATEST_FILE):
        try:
            latest_ts = (json.load(open(LATEST_FILE, "r", encoding="utf-8")) or {}).get("generated_at")
        except Exception:
            latest_ts = None
    if not items:
        return jsonify({"items": [], "gate": gate, "is_tail": _is_tail_confirm_window(), "latest_ts": latest_ts, "fetched_at": dt.datetime.now().strftime("%H:%M:%S")})

    codes = [x["code"] for x in items]
    quotes = _fetch_tx_quotes_batch(codes)
    miss = [c for c in codes if c not in quotes]
    if miss:
        try:
            quotes.update(engine.em_quotes_batch(miss) or {})
        except Exception:
            pass
    ctx = engine.Ctx()
    start_d = (dt.date.today() - dt.timedelta(days=60)).strftime("%Y%m%d")
    end_d = dt.date.today().strftime("%Y%m%d")
    is_tail = _is_tail_confirm_window() or _is_after_close()
    today_s = dt.date.today().strftime("%Y%m%d")

    out = []
    for p in items:
        c = p["code"]
        q = quotes.get(c) or {}
        px = _safe_float(q.get("price"))
        bp = float(p["buy_price"])
        pnl = round((px / bp - 1.0) * 100.0, 2) if (px and bp > 0) else None
        fixed_stop_px = round(bp * (1.0 - float(p["stop_pct"]) / 100.0), 2)

        ma5_v, ma20_v, prev_ma5, prev_ma20, vr, prev_below20, upper_stall = None, None, None, None, None, False, False
        try:
            df = engine.daily(ctx, c, start_d, end_d)
            df = _merge_live_quote(df, q)
            if df is not None and len(df) >= 22:
                cs = df["close"].to_numpy(dtype=float)
                os_ = df["open"].to_numpy(dtype=float)
                hs = df["high"].to_numpy(dtype=float)
                vs = df["volume"].to_numpy(dtype=float)
                m5s = pd.Series(cs).rolling(5).mean().to_numpy(dtype=float)
                m20s = pd.Series(cs).rolling(20).mean().to_numpy(dtype=float)
                ma5_v, prev_ma5 = round(float(m5s[-1]), 2), round(float(m5s[-2]), 2)
                ma20_v, prev_ma20 = round(float(m20s[-1]), 2), round(float(m20s[-2]), 2)
                prev_below20 = bool(cs[-2] < m20s[-2])
                vm5 = float(np.mean(vs[-6:-1]))
                vr = round(float(vs[-1]) / vm5, 2) if vm5 > 0 else 1.0
                if (cs[-1] / max(m5s[-1], 0.01) - 1.0) >= 0.06 and vr >= 1.5 and (hs[-1] - max(cs[-1], os_[-1])) / max(cs[-2], 0.01) >= 0.03:
                    upper_stall = True
        except Exception:
            pass

        level, color, label, reason = "ok", "green", "🟢 均线上持有", "未触发离场条件，按计划守好止损"
        plan = p.get("stop_plan", "A")
        wash_low = _safe_float(p.get("wash_low"))
        target_px = _safe_float(p.get("target_price"))

        if px is not None:
            if px <= fixed_stop_px:
                level, color, label = "stop", "red", "🔴 触发固定止损·离场"
                reason = f"现价 {px} ≤ 固定止损 {fixed_stop_px} (-{p['stop_pct']}%)"
            elif wash_low and px < wash_low * 0.995:
                level, color, label = "stop", "red", "🔴 跌破洗盘低点·离场" if is_tail else "🟠 盘中破洗盘低点(盯)"
                reason = f"现价 {px} 低于洗盘低点 {wash_low}"
            elif plan == "B" and ma5_v and px < ma5_v * 0.996:
                if is_tail:
                    level, color, label, reason = "stop", "red", "🔴 破5日线(方案B)·离场", f"尾盘跌破 MA5 ({ma5_v})"
                else:
                    level, color, label, reason = "warn", "yellow", "🟡 盘中破MA5(等14:45)", f"现价 {px} < MA5({ma5_v})，尾盘确认防扫损"
            elif plan == "A" and ma20_v and px < ma20_v * 0.996:
                heavy = (vr is not None and vr >= 1.3)
                if is_tail and (prev_below20 or heavy):
                    level, color, label = "stop", "red", "🔴 有效破20日线·离场"
                    reason = "连续2日破MA20" if prev_below20 else f"放量({vr}x)砸破MA20({ma20_v})"
                else:
                    level, color, label = "warn", "yellow", "🟡 触及MA20下方(盯)", f"现价 {px} < MA20({ma20_v})，待14:45确认"
            elif target_px and px >= target_px:
                level, color, label = "profit", "yellow", "🟠 到达目标·建议减半"
                reason = f"现价 {px} ≥ 第一止盈目标 {target_px}"
            elif upper_stall and pnl is not None and pnl >= 4.0:
                level, color, label = "profit", "yellow", "🟠 高位放量滞涨·减半"
                reason = f"远离MA5且放量({vr}x)长上影，建议先兑现一半"
            elif ma5_v and ma20_v and prev_ma5 and prev_ma20 and ma5_v < ma20_v and prev_ma5 >= prev_ma20:
                level, color, label = "warn", "yellow", "🟡 5/20死叉·减仓防守"
                reason = f"MA5({ma5_v}) 下穿 MA20({ma20_v})"
            elif gate.get("is_red"):
                level, color, label = "warn", "yellow", "🟡 大盘红灯·警惕防守"
                reason = "大盘进入高位/高杠杆下跌中继，注意提前减仓"

        if mac_notify and level in ("stop", "profit"):
            akey = f"{today_s}:{c}:{level}:{label}"
            if akey not in _ALERT_SENT:
                _ALERT_SENT[akey] = time.time()
                _send_mac_notify(f"热度验证工作台 · {label}", f"{p['name']}({c}) {reason}")

        out.append({
            **p,
            "price": round(px, 2) if px is not None else None,
            "pnl_pct": pnl,
            "fixed_stop_px": fixed_stop_px,
            "ma5": ma5_v,
            "ma20": ma20_v,
            "vol_ratio": vr,
            "alert_level": level,
            "alert_color": color,
            "alert_label": label,
            "alert_reason": reason,
        })

    return jsonify({"items": out, "gate": gate, "is_tail": is_tail, "latest_ts": latest_ts, "fetched_at": dt.datetime.now().strftime("%H:%M:%S")})


# ---------------- 独立只读叠加接口：供「买入决策」K线图叠加 520 买卖点 ----------------
_OVERLAY_CACHE = {}  # code -> (ts, payload)
_SSE_DAILY_CACHE = {"ts": 0.0, "map": {}}


def _load_sse_daily_map():
    """只读读取本地 sse_mtf.db 中的上证指数日线，标记「急跌后止跌翻红」共振日（10分钟缓存）"""
    now_ts = time.time()
    if _SSE_DAILY_CACHE["map"] and (now_ts - _SSE_DAILY_CACHE["ts"]) < 600:
        return _SSE_DAILY_CACHE["map"]
    out = {}
    try:
        import sqlite3
        dbp = os.path.join(DATA_DIR, "sse_mtf.db")
        if os.path.exists(dbp):
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=3)
            row = conn.execute(
                "SELECT payload FROM kline_cache WHERE symbol='000001.SH' AND tf IN ('1D','1d','D','BT_1d') ORDER BY length(payload) DESC LIMIT 1"
            ).fetchone()
            conn.close()
            bars = json.loads(row[0]) if (row and row[0]) else []
            # 过滤有效日线并按日期排序
            clean = []
            for b in bars:
                ds = str(b.get("dt") or "")[:10]
                cl = _safe_float(b.get("close"))
                if re.match(r"^\d{4}-\d{2}-\d{2}$", ds) and cl and cl > 0:
                    clean.append((ds, cl, _safe_float(b.get("volume"), 0.0) or 0.0))
            clean.sort(key=lambda x: x[0])
            for j in range(1, len(clean)):
                ds, cl, vol = clean[j]
                pre = clean[j - 1][1]
                pct = (cl / pre - 1.0) * 100.0 if pre > 0 else 0.0
                win = clean[max(0, j - 8) : j]
                w_closes = [x[1] for x in win]
                cum_dd = (min(w_closes) / max(w_closes) - 1.0) if (w_closes and max(w_closes) > 0) else 0.0
                recent3_drop = any(
                    clean[m - 1][1] > 0 and (clean[m][1] / clean[m - 1][1] - 1.0) <= -0.012
                    for m in range(max(1, j - 3), j)
                )
                is_rebound = bool((cum_dd <= -0.02 or recent3_drop) and pct >= 0.3)
                out[ds] = {"close": cl, "pct": round(pct, 2), "vol": vol, "is_rebound": is_rebound}
    except Exception:
        pass
    # 若宏观缓存中有今日最新上证涨幅，补充更新今日条目
    try:
        mf = os.path.join(RADAR_CACHE_DIR, "macro_overview.json")
        if os.path.exists(mf) and out:
            macro = json.load(open(mf, "r", encoding="utf-8")) or {}
            today_ds = _current_session_date_str()
            sh_it = next((x for x in (macro.get("indices") or []) if x.get("symbol") == "sh000001"), None)
            if sh_it and sh_it.get("pct") is not None and today_ds not in out:
                spct = float(_safe_float(sh_it.get("pct"), 0.0) or 0.0)
                last_keys = sorted(out.keys())[-8:]
                w_closes = [out[k]["close"] for k in last_keys]
                cum_dd = (min(w_closes) / max(w_closes) - 1.0) if w_closes else 0.0
                recent3_drop = any(out[k]["pct"] <= -1.2 for k in last_keys[-3:])
                out[today_ds] = {
                    "close": _safe_float(sh_it.get("price"), w_closes[-1]) or w_closes[-1],
                    "pct": round(spct, 2), "vol": 0.0,
                    "is_rebound": bool((cum_dd <= -0.02 or recent3_drop) and spct >= 0.3),
                }
    except Exception:
        pass
    if out:
        _SSE_DAILY_CACHE["ts"] = now_ts
        _SSE_DAILY_CACHE["map"] = out
    return out


def _compute_overlay_signals(df: pd.DataFrame, is_cyb: bool, sse_map=None):
    """在最近 90 根日线上计算 520 历史/当日 B(买) / S(卖) 信号点（轻量无排雷，带冷却防重叠）"""
    if df is None or len(df) < 28:
        return [], {}
    cs = df["close"].to_numpy(dtype=float)
    os_ = df["open"].to_numpy(dtype=float)
    hs = df["high"].to_numpy(dtype=float)
    ls = df["low"].to_numpy(dtype=float)
    vs = df["volume"].to_numpy(dtype=float)
    dates = [idx.strftime("%Y-%m-%d") for idx in df.index]

    ma5 = pd.Series(cs).rolling(5).mean().to_numpy(dtype=float)
    ma20 = pd.Series(cs).rolling(20).mean().to_numpy(dtype=float)
    vma5 = pd.Series(vs).rolling(5).mean().to_numpy(dtype=float)

    n = len(cs)
    start_i = max(25, n - 92)
    ma20_map = {}
    for i in range(max(0, n - 95), n):
        if not np.isnan(ma20[i]):
            ma20_map[dates[i]] = round(float(ma20[i]), 2)

    zt_th = 0.195 if is_cyb else 0.095
    boom_th = 0.12 if is_cyb else 0.095
    big_yang_th = 0.07 if is_cyb else 0.04

    signals = []
    last_side_idx = {"B": -99, "S": -99}
    in_exit = False  # 跌破20日线/死叉后进入离场态，未重新站稳20日线或出现新买点前不再重复标卖点/滞涨
    full_name_map = {
        "二波": "梅开二度 N字二波",
        "老520": "老520强势二浪",
        "回踩20": "回踩20日线低吸",
        "粘合": "粘合发散启动",
        "金叉": "金叉试仓",
    }

    for i in range(start_i, n):
        if np.isnan(ma20[i]) or np.isnan(ma20[i - 5]) or np.isnan(vma5[i - 1]) or vma5[i - 1] <= 0 or cs[i - 1] <= 0:
            continue
        px, pre, op, hi, lo = float(cs[i]), float(cs[i - 1]), float(os_[i]), float(hs[i]), float(ls[i])
        vr = float(vs[i]) / float(vma5[i - 1])
        pct = (px / pre - 1.0) * 100.0
        ma20_up = (ma20[i] > ma20[i - 3] and ma20[i] > ma20[i - 5] * 0.998)
        body = max(abs(px - op), pre * 0.005)
        upper_sh = hi - max(px, op)
        is_zt = (px / pre - 1.0) >= zt_th
        bad_upper = (not is_zt) and (upper_sh > body * 1.15) and (upper_sh / pre >= 0.03)

        # 破20日线/死叉后进入离场态，严格等到下一次出现新的红心买点(B)才解除

        # 智能检测全部 5 个 520 买入框架（不互斥，全部记录）
        matched_b = []
        if ma20_up and (not bad_upper) and px >= ma20[i] * 0.995:
            # 1) 梅开二度 234
            boom_idx = None
            for k in range(i - 2, max(i - 9, 0), -1):
                if (cs[k] / cs[k - 1] - 1.0) >= boom_th:
                    boom_idx = k
                    break
            if boom_idx is not None and 2 <= (i - boom_idx - 1) <= 6:
                half_px = (os_[boom_idx] + cs[boom_idx]) / 2.0
                pb_lows = ls[boom_idx + 1 : i]
                pb_vols = vs[boom_idx + 1 : i]
                bv = float(vs[boom_idx])
                if bv > 0 and float(np.min(pb_vols)) <= bv * 0.55 and float(np.min(pb_lows)) >= half_px * 0.985:
                    if px > os_[i - 1] and px > cs[i - 1] and px > op and vr >= 1.4 and pct >= big_yang_th * 100.0:
                        matched_b.append("二波")
            # 2) 老520强势二浪
            if ma5[i - 1] > ma20[i - 1] and ma5[i] > ma20[i] and (ma5[i - 1] / ma20[i - 1] - 1.0) <= 0.022:
                if cs[i - 1] <= ma5[i - 1] * 1.01 and px >= ma5[i] * 1.002 and px > op:
                    if float(np.min(vs[i - 3 : i])) / float(vma5[i - 1]) <= 0.85 and vr >= 1.1:
                        matched_b.append("老520")
            # 3) 回踩20日线低吸
            touched = any(abs(ls[i - k] / ma20[i - k] - 1.0) <= 0.022 or (ls[i - k] <= ma20[i - k] * 1.015 and cs[i - k] >= ma20[i - k] * 0.985) for k in (0, 1, 2))
            if touched and px >= ma5[i] * 1.002 and px > op and (cs[i - 1] <= ma5[i - 1] * 1.015 or lo <= ma5[i]):
                if float(np.min(vs[i - 3 : i])) / float(vma5[i - 1]) <= 0.85 and vr >= 1.05:
                    matched_b.append("回踩20")
            # 4) 粘合发散启动
            if i >= 24:
                gaps = np.abs(ma5[i - 10 : i] / ma20[i - 10 : i] - 1.0)
                if np.all(~np.isnan(gaps)) and float(np.max(gaps)) <= 0.025 and float(np.mean(gaps)) <= 0.015:
                    if ma5[i] > ma20[i] and px >= ma5[i] and vr >= 1.5 and (px / pre - 1.0) >= (0.045 if is_cyb else 0.025):
                        matched_b.append("粘合")
            # 5) 金叉试仓（对齐 2 日上穿窗口）
            crossed = (ma5[i] > ma20[i]) and (
                ma5[i - 1] <= ma20[i - 1] or (ma5[i - 2] <= ma20[i - 2] and ma5[i - 1] <= ma20[i - 1] * 1.005)
            )
            if crossed and px >= ma20[i] * 1.005 and px > op and vr >= 1.2:
                matched_b.append("金叉")

        # 6) 💛 深V共振（大盘急跌止跌 + 人气股真正「先高后低」砸破20日线后放量反包，绝不在上升趋势乱标）
        is_deepv = False
        sse_info = (sse_map or {}).get(dates[i]) if sse_map else None
        if (not matched_b) and sse_info and sse_info.get("is_rebound") and (not bad_upper) and i >= 31:
            in_pit = (pre <= ma20[i - 1] * 1.02) and ((ma5[i - 1] <= ma20[i - 1]) or (not ma20_up))
            lo_win_start = max(0, i - 5)
            lo_idx = lo_win_start + int(np.argmin(ls[lo_win_start : i + 1]))
            dd_lo = float(ls[lo_idx])
            dd_hi = float(np.max(hs[max(0, lo_idx - 12) : lo_idx])) if lo_idx > 0 else 0.0
            drawdown = (dd_lo / dd_hi - 1.0) if dd_hi > 0 else 0.0
            broke_ma20 = (not np.isnan(ma20[lo_idx])) and (dd_lo < ma20[lo_idx] * 0.98)
            r30 = (cs[i - 29 : i + 1] / cs[i - 30 : i]) - 1.0
            has_pop30 = bool(np.any(r30 >= (0.10 if is_cyb else 0.07)))
            engulf_v = (px > op and px > pre and px >= os_[i - 1] * 0.995 and px >= ma5[i] * 0.995)
            sse_pct = float(sse_info.get("pct") or 0.0)
            if in_pit and broke_ma20 and drawdown <= -0.12 and has_pop30 and engulf_v and pct >= (big_yang_th * 100.0) and (pct - sse_pct) >= 3.0 and (vr >= 1.15 or is_zt):
                is_deepv = True

        s_label = None
        if (not matched_b) and (not is_deepv) and (not in_exit):
            was_above = bool(np.any(cs[max(0, i - 10) : i] >= ma20[max(0, i - 10) : i]))
            if ma5[i] < ma20[i] and ma5[i - 1] >= ma20[i - 1]:
                s_label = "死叉"
            elif was_above and px < ma20[i] * 0.996 and ((cs[i - 1] < ma20[i - 1] * 0.996) or vr >= 1.3):
                s_label = "破20"
            elif px > ma20[i] and (px / max(ma5[i], 0.01) - 1.0) >= 0.06 and vr >= 1.5 and (upper_sh / pre) >= 0.03:
                # 滞涨仅在 20 日线上方的上涨段提示，破 20 日线后不再提示
                s_label = "滞涨"

        if matched_b and (i - last_side_idx["B"]) >= 3:
            last_side_idx["B"] = i
            in_exit = False
            short_lbl = matched_b[0] if len(matched_b) == 1 else f"{matched_b[0]}+{matched_b[1]}"
            full_list = " / ".join(full_name_map.get(x, x) for x in matched_b)
            signals.append({
                "date": dates[i], "side": "B", "color": "red", "label": short_lbl,
                "full_label": full_list, "matched": matched_b,
                "price": round(lo, 2), "close": round(px, 2),
                "tip": f"推荐买点 · {full_list}（收{px:.2f}，{pct:+.1f}%，量比{vr:.1f}x）",
            })
        elif is_deepv and (i - last_side_idx["B"]) >= 3:
            last_side_idx["B"] = i
            in_exit = False
            sse_pct = float((sse_info or {}).get("pct") or 0.0)
            signals.append({
                "date": dates[i], "side": "B", "color": "yellow", "label": "深V",
                "full_label": "深V共振", "matched": ["深V"],
                "price": round(lo, 2), "close": round(px, 2),
                "tip": f"深V共振 · 大盘止跌({sse_pct:+.1f}%) + 人气反包（收{px:.2f}，{pct:+.1f}%，量比{vr:.1f}x）",
            })
        elif s_label and (i - last_side_idx["S"]) >= 3:
            last_side_idx["S"] = i
            if s_label in ("破20", "死叉"):
                in_exit = True
            signals.append({
                "date": dates[i], "side": "S", "label": s_label,
                "full_label": s_label,
                "price": round(hi, 2), "close": round(px, 2),
                "tip": f"推荐卖点 · {s_label}（收{px:.2f}，{pct:+.1f}%，量比{vr:.1f}x）",
            })

    return signals, ma20_map


@s520_bp.get("/overlay/<code>")
def api_overlay(code):
    """只读返回单只 A 股的 520 K线叠加数据（MA20、B/S 信号、分时参考线、1行诊断条）"""
    c = str(code or "").strip()[:6]
    if not re.match(r"^(00|30|60|68)\d{4}$", c):
        return jsonify({"available": False})

    now_ts = time.time()
    cached = _OVERLAY_CACHE.get(c)
    # 持仓状态始终实时读取（不因缓存延迟）
    pos_item = next((x for x in _load_positions() if x["code"] == c), None)
    if cached and (now_ts - cached[0]) < 18 and bool(cached[1].get("has_pos")) == bool(pos_item):
        return jsonify(cached[1])

    try:
        q = _fetch_tx_quotes_batch([c]).get(c) or engine.em_quote(c) or {}
        ctx = engine.Ctx()
        start_d = (dt.date.today() - dt.timedelta(days=200)).strftime("%Y%m%d")
        end_d = dt.date.today().strftime("%Y%m%d")
        df = engine.daily(ctx, c, start_d, end_d)
        df = _merge_live_quote(df, q)
        if df is None or len(df) < 25:
            return jsonify({"available": False})

        is_cyb = c.startswith("30")
        name = str(q.get("name") or (pos_item or {}).get("name") or c).strip()
        signals, ma20_map = _compute_overlay_signals(df, is_cyb, sse_map=_load_sse_daily_map())

        cs = df["close"].to_numpy(dtype=float)
        ma5_v = round(float(pd.Series(cs).rolling(5).mean().iloc[-1]), 2)
        ma20_v = round(float(pd.Series(cs).rolling(20).mean().iloc[-1]), 2)
        px = round(float(cs[-1]), 2)

        # 查找是否在最新扫描结果中命中买点/预备池
        latest_buy, latest_prep = None, None
        if os.path.exists(LATEST_FILE):
            try:
                ld = json.load(open(LATEST_FILE, "r", encoding="utf-8")) or {}
                latest_buy = next((x for x in (ld.get("all_buys") or []) if x["code"] == c), None)
                latest_prep = next((x for x in (ld.get("all_prep") or []) if x["code"] == c), None)
            except Exception:
                pass

        today_ds = df.index[-1].strftime("%Y-%m-%d")
        # 若今日在 520 扫描榜单中命中买点，但因前 1~2 日冷却未生成今日 B 点，则强制补上今日红心
        if latest_buy and not any(s["date"] == today_ds and s["side"] == "B" for s in signals):
            short_lbl = {
                "nwave": "二波", "old520": "老520", "dip20": "回踩20", "squeeze": "粘合", "gold": "金叉", "deepv": "深V",
            }.get(latest_buy.get("type_key"), latest_buy.get("type_label") or "买点")
            signals.append({
                "date": today_ds, "side": "B",
                "color": "yellow" if latest_buy.get("type_key") == "deepv" else "red",
                "label": short_lbl,
                "price": round(float(df["low"].iloc[-1]), 2), "close": px,
                "tip": f"推荐买点·{latest_buy.get('type_label')}（{latest_buy.get('score')}分，收{px:.2f}）",
            })
        today_sig = next((s for s in reversed(signals) if s["date"] == today_ds), None)

        def_sp = 6.0 if is_cyb else 5.0
        refs = {
            "price": px,
            "ma5": ma5_v,
            "ma20": ma20_v,
            "stop_price": None,
            "target_price": None,
            "buy_price": None,
        }
        qb_payload = {
            "code": c, "name": name, "buy_price": px,
            "buy_type": "520/二波战法",
            "theme": (latest_buy or latest_prep or pos_item or {}).get("theme") or "",
            "stop_plan": "A", "stop_pct": def_sp,
            "wash_low": None, "target_price": round(px * (1.0 + def_sp * 2.0 / 100.0), 2),
        }

        if pos_item:
            bp = float(pos_item["buy_price"])
            pnl = round((px / bp - 1.0) * 100.0, 2) if bp > 0 else 0.0
            fsp = round(bp * (1.0 - float(pos_item["stop_pct"]) / 100.0), 2)
            tp = _safe_float(pos_item.get("target_price")) or round(bp * 1.1, 2)
            refs.update({"buy_price": bp, "stop_price": fsp, "target_price": tp})
            if px <= fsp:
                v_color, v_head = "red", f"💼 已持仓 · 🔴 触发固定止损({fsp}) · 浮盈 {pnl:+.2f}%"
            elif tp and px >= tp:
                v_color, v_head = "yellow", f"💼 已持仓 · 🟠 达第一止盈({tp})建议减半 · 浮盈 {pnl:+.2f}%"
            elif today_sig and today_sig["side"] == "S":
                v_color, v_head = "yellow", f"💼 已持仓 · 🟡 520提示「{today_sig['label']}」· 浮盈 {pnl:+.2f}%"
            else:
                v_color, v_head = "green", f"💼 已持仓 · 🟢 正常持有 · 浮盈 {pnl:+.2f}%"
            verdict = {
                "color": v_color,
                "headline": v_head,
                "detail": f"成本 {bp} · 止损 {fsp} · 目标 {tp} · MA5 {ma5_v} / MA20 {ma20_v}",
                "has_pos": True,
            }
        elif latest_buy or (today_sig and today_sig["side"] == "B"):
            blbl = (latest_buy or {}).get("type_label") or (today_sig.get("full_label") or f"520·{today_sig['label']}")
            bsc = f" ({latest_buy['score']}分)" if latest_buy else ""
            sp = (latest_buy or {}).get("stop_price") or round(max(ma20_v * 0.99, px * (1.0 - def_sp / 100.0)), 2)
            tp = (latest_buy or {}).get("target_price") or round(px + (px - sp) * 2.0, 2)
            refs.update({"stop_price": sp, "target_price": tp})
            qb_payload.update({
                "buy_type": blbl,
                "stop_plan": (latest_buy or {}).get("stop_plan") or "A",
                "stop_pct": (latest_buy or {}).get("stop_pct") or def_sp,
                "wash_low": (latest_buy or {}).get("wash_low"),
                "target_price": tp,
            })
            is_dv_today = bool((latest_buy and latest_buy.get("type_key") == "deepv") or (today_sig and today_sig.get("color") == "yellow"))
            verdict = {
                "color": "yellow" if is_dv_today else "green",
                "headline": (f"💛 深V共振{bsc}（大盘急跌止跌 + 人气反包）" if is_dv_today else f"🎯 520买点：{blbl}{bsc}"),
                "detail": f"止损参考 {sp} · 第一目标 {tp} · MA5 {ma5_v} / MA20 {ma20_v}",
                "has_pos": False,
            }
        elif today_sig and today_sig["side"] == "S":
            refs["stop_price"] = round(ma20_v * 0.99, 2)
            verdict = {
                "color": "red",
                "headline": f"🎯 520卖点提示：{today_sig['label']}（防守/规避）",
                "detail": f"MA5 {ma5_v} / MA20 {ma20_v} · 现价 {px}",
                "has_pos": False,
            }
        elif latest_prep:
            refs["stop_price"] = round(ma20_v * 0.99, 2)
            verdict = {
                "color": "yellow",
                "headline": f"👀 520明日预备：{latest_prep['prep_type']} ({latest_prep['score']}分)",
                "detail": f"{latest_prep.get('hint') or ''} · MA5 {ma5_v} / MA20 {ma20_v}",
                "has_pos": False,
            }
        else:
            refs["stop_price"] = round(ma20_v * 0.99, 2)
            if px >= ma5_v and px >= ma20_v:
                v_color, v_head = "green", "🟢 K线在 5/20 线上方 · 趋势强势（持有或等回踩）"
            elif px >= ma20_v or px >= ma5_v:
                v_color, v_head = "yellow", "⚪ K线在 5/20 线之间 · 短线弱、观望为主"
            else:
                v_color, v_head = "gray", "⚪ K线在 5/20 线下方 · 双弱不轻易抄底"
            verdict = {
                "color": v_color,
                "headline": v_head,
                "detail": f"MA5 {ma5_v} / MA20 {ma20_v} · 现价 {px}",
                "has_pos": False,
            }

        payload = {
            "available": True,
            "code": c,
            "name": name,
            "has_pos": bool(pos_item),
            "ma20_map": ma20_map,
            "signals": signals,
            "refs": refs,
            "verdict": verdict,
            "quick_buy": qb_payload,
        }
        _OVERLAY_CACHE[c] = (now_ts, payload)
        if len(_OVERLAY_CACHE) > 80:
            _OVERLAY_CACHE.pop(next(iter(_OVERLAY_CACHE)))
        return jsonify(payload)
    except Exception:
        return jsonify({"available": False})
