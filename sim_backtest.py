"""独立模块：🧪 动态量化回测与 50 万自动模拟仓（v2.0 · 月线大格局 + 分桶资金管理 + 利润回撤20%移动止盈）
严格隔离：仅只读复用 sse_mtf.db、engine.daily、选股雷达主线缓存、strategy_520 活跃池与腾讯实时行情，不修改原有板块代码。

定稿核心框架（供周一实盘模拟运行）：
1. 极简大盘总开关（不用上证多周期一票否决，只看 2 条客观尺子）：
   - 月线(1M)定当月武器（仅用上月底已完成月线，零前视）：
     * 📈 月线多头/高位 → 启 S01(粘合发散) + S05(深V) + S06(龙头二波)，禁 S03(防高位抄退潮)
     * 🔄 急跌后修复月(上月跌<=-4%且非连跌) → 启 S03(均值回归) + S05 + S06，禁 S01/S02
     * 📉 月线弱势/连跌 → 仅轻仓启 S05(深V) + S06(5万小仓试错)，禁 S01/S03
   - 日线防暴跌底线：上证收盘 < MA20 且 MA20 向下 → 当日暂停 S01/S02/S03/S06 新开仓（S05 仅在大盘真阳线 >=+0.9% 时放行）。
2. 50 万分桶资金分配（互不挤占）：
   - S03 均值回归：20 万（40%，单只10万×2）
   - S05 深V共振：15 万（30%，单只7.5万×2，大盘门槛 >=+0.9%）
   - S01 粘合发散：10 万（20%，单只5万×2，已淘汰金叉试仓）
   - S06 龙头二波：5 万（10%，单只5万×1，仅打板二波非一字板或缩量低吸，禁半路追高）
   - S02 趋势回踩：默认不勾选（保留供手动回测研究）
3. 止盈止损：
   - 盘中条件单移动止盈（零前视）：昨日最高浮盈 >= +8% 激活，今日盘中回撤超过最高利润 20% 即清仓；
   - S03 额外保留「回归 MA20 止盈」防坐电梯；S05 用「大阴线破趋势 + 收盘破深V底」离场；S06 短线破 5 日线/-6% 止损。
"""
import os
import re
import json
import math
import uuid
import time
import sqlite3
import threading
import traceback
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from flask import Blueprint, request, jsonify

import engine
import strategy_520 as s520

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
RADAR_CACHE_DIR = os.path.join(DATA_DIR, "radar_cache")
PAPER_FILE = os.path.join(DATA_DIR, "sim_paper_50w.json")
BT_LATEST_FILE = os.path.join(DATA_DIR, "sim_bt_latest.json")
os.makedirs(DATA_DIR, exist_ok=True)

_LOCK = threading.Lock()
_JOBS = {}
_REGIME_CACHE = {"ts": 0.0, "data": None}
_SCHED_STARTED = False
_SCHED_FIRED = set()

sim_bp = Blueprint("sim_backtest", __name__, url_prefix="/api/sim")

# A 股真实交易成本与滑点
INITIAL_CASH = 500000.0
COMM_RATE = 0.00025   # 双边万 2.5
MIN_COMM = 5.0        # 最低 5 元
STAMP_RATE = 0.0005   # 卖出印花税万 5
SLIPPAGE = 0.001      # 单边滑点 0.1%

# 50 万分桶配置（单策略总预算 + 最多同时持仓只数）
DEFAULT_BUDGETS = {
    "S03": {"budget": 200000.0, "max_slots": 2},  # 20万：均值回归（单只10万×2）
    "S05": {"budget": 150000.0, "max_slots": 2},  # 15万：深V共振（单只7.5万×2）
    "S01": {"budget": 100000.0, "max_slots": 2},  # 10万：粘合发散（单只5万×2）
    "S06": {"budget":  50000.0, "max_slots": 1},  #  5万：龙头二波小仓试错（单只5万×1）
    "S02": {"budget":  50000.0, "max_slots": 1},  # 备用（默认不勾选）
}

REGIME_META = {
    "bull":    {"label": "📈 月线多头/高位",   "color": "green",  "max_pos": 5, "allowed": ["S01", "S05", "S06"]},
    "rebound": {"label": "🔄 急跌后修复月",    "color": "yellow", "max_pos": 5, "allowed": ["S03", "S05", "S06"]},
    "bear":    {"label": "📉 月线弱势/连跌",   "color": "gray",   "max_pos": 3, "allowed": ["S05", "S06"]},
    "dn_stop": {"label": "🔴 单边震荡下跌·空仓", "color": "red",    "max_pos": 2, "allowed": ["S05"]},
}

STRATEGY_META = {
    "S03": {"name": "S03 均值回归", "budget": 200000, "desc": "20万仓 · 急跌修复月低吸偏离MA20超跌股，回MA20或利润回撤20%止盈", "fit": "急跌后修复月", "unfit": "高位多头/单边下跌"},
    "S05": {"name": "S05 深V共振",  "budget": 150000, "desc": "15万仓 · 大盘真阳(≥+0.9%)止跌+人气股砸破20日线反包，大阴破趋势/回撤20%卖", "fit": "急跌止跌共振日", "unfit": "假止跌(<+0.9%)"},
    "S01": {"name": "S01 粘合发散", "budget": 100000, "desc": "10万仓 · 5/20日线粘合10日+放量发散(已剔除金叉)，利润回撤20%锁利", "fit": "月线多头/高位", "unfit": "月线弱势/单边跌"},
    "S06": {"name": "S06 龙头二波", "budget":  50000, "desc": "5万试错 · 近15日≥2板真龙头，仅未封板放量二波或缩量低吸（已涨停一律跳过，现实买得进才成交）", "fit": "短线活跃期", "unfit": "单边砸盘日"},
    "S02": {"name": "S02 趋势回踩", "budget":  50000, "desc": "备用研究 · 老520/回踩20日线（默认不启用，供手动回测对照）", "fit": "强上涨趋势", "unfit": "震荡/下跌"},
}


def _sf(v, default=None):
    try:
        if v is None:
            return default
        fv = float(v)
        if math.isnan(fv) or math.isinf(fv):
            return default
        return fv
    except Exception:
        return default


def _compute_sse_regimes(force=False):
    """读取 sse_mtf.db 的月线(1M) + 日线(1D_10Y + 1D)，构建严格无前视的「月线大格局 + 日线空仓底线」"""
    now_ts = time.time()
    if (not force) and _REGIME_CACHE["data"] and (now_ts - _REGIME_CACHE["ts"]) < 300:
        return _REGIME_CACHE["data"]

    bar_map = {}
    month_bars = []
    try:
        dbp = os.path.join(DATA_DIR, "sse_mtf.db")
        if os.path.exists(dbp):
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=3)
            for tf in ("1D_10Y", "1D"):
                row = conn.execute(
                    "SELECT payload FROM kline_cache WHERE symbol='000001.SH' AND tf=? LIMIT 1", (tf,)
                ).fetchone()
                if row and row[0]:
                    for b in json.loads(row[0]):
                        ds = str(b.get("dt") or "")[:10]
                        cl = _sf(b.get("close"))
                        if re.match(r"^\d{4}-\d{2}-\d{2}$", ds) and cl and cl > 0:
                            bar_map[ds] = {
                                "date": ds,
                                "open": _sf(b.get("open"), cl) or cl,
                                "high": _sf(b.get("high"), cl) or cl,
                                "low": _sf(b.get("low"), cl) or cl,
                                "close": cl,
                                "volume": _sf(b.get("volume"), 0.0) or 0.0,
                            }
            mrow = conn.execute(
                "SELECT payload FROM kline_cache WHERE symbol='000001.SH' AND tf='1M' LIMIT 1"
            ).fetchone()
            if mrow and mrow[0]:
                for b in json.loads(mrow[0]):
                    ym = str(b.get("dt") or "")[:7]
                    cl = _sf(b.get("close"))
                    if re.match(r"^\d{4}-\d{2}$", ym) and cl and cl > 0:
                        month_bars.append((ym, cl))
            conn.close()
    except Exception:
        pass

    # 若宏观缓存有今日更新的上证指数，补充合并
    try:
        mf = os.path.join(RADAR_CACHE_DIR, "macro_overview.json")
        if os.path.exists(mf):
            macro = json.load(open(mf, "r", encoding="utf-8")) or {}
            sh_it = next((x for x in (macro.get("indices") or []) if x.get("symbol") == "sh000001"), None)
            today_ds = dt.date.today().strftime("%Y-%m-%d")
            if sh_it and _sf(sh_it.get("price")) and today_ds not in bar_map:
                px = float(_sf(sh_it.get("price")))
                bar_map[today_ds] = {
                    "date": today_ds,
                    "open": float(_sf(sh_it.get("open"), px) or px),
                    "high": float(_sf(sh_it.get("high"), px) or px),
                    "low": float(_sf(sh_it.get("low"), px) or px),
                    "close": px,
                    "volume": float(_sf(sh_it.get("vol"), 0.0) or 0.0),
                }
    except Exception:
        pass

    dates = sorted(bar_map.keys())
    if len(dates) < 65:
        return {"by_date": {}, "dates": [], "latest": None}

    # 若 1M 表不足，由日线聚合出每月最后一个交易日收盘（严格因果）
    m_close_map = {ym: cl for ym, cl in month_bars}
    for d in dates:
        ym = d[:7]
        m_close_map[ym] = bar_map[d]["close"]
    yms = sorted(m_close_map.keys())
    m_cs = np.array([m_close_map[ym] for ym in yms], dtype=float)
    m_ma5 = pd.Series(m_cs).rolling(5).mean().to_numpy(dtype=float)
    m_ma10 = pd.Series(m_cs).rolling(10).mean().to_numpy(dtype=float)

    # 计算每个月“当月适用格局”——严格只用「上个月底」已完成月线，零前视偏差
    month_regime_for = {}
    for k in range(10, len(yms)):
        cur_ym = yms[k]
        prev_cl = float(m_cs[k - 1])
        prev2_cl = float(m_cs[k - 2])
        prev3_cl = float(m_cs[k - 3])
        prev_ret = (prev_cl / prev2_cl - 1.0) * 100.0 if prev2_cl > 0 else 0.0
        prev2_ret = (prev2_cl / prev3_cl - 1.0) * 100.0 if prev3_cl > 0 else 0.0
        pm5, pm10 = float(m_ma5[k - 1]), float(m_ma10[k - 1])

        if prev_ret <= -4.0 and prev2_ret > -2.0:
            # 上月刚单月急砸 <= -4%，且之前并非连跌（如 7月-6.4% 后的 8月）→ 急跌后修复月
            mr = "rebound"
            m_desc = f"上月({yms[k-1]})急跌{prev_ret:.1f}%，进入超跌修复月"
        elif (prev_ret < -1.0 and prev2_ret < -1.0) or (prev_cl < pm5 and prev_cl < pm10):
            # 连跌2月或压在月5/10线下（如 11月、12月）→ 月线弱势/连跌
            mr = "bear"
            m_desc = f"上月({yms[k-1]}){prev_ret:+.1f}%，收在月5/10线下"
        else:
            # 月线多头/高位（如 5月）
            mr = "bull"
            m_desc = f"上月({yms[k-1]}){prev_ret:+.1f}%，月线多头/高位"
        month_regime_for[cur_ym] = (mr, m_desc, round(prev_ret, 2))

    # 日线计算（保留近 800 个交易日）
    dates = dates[-800:]
    closes = np.array([bar_map[d]["close"] for d in dates], dtype=float)
    ma20 = pd.Series(closes).rolling(20).mean().to_numpy(dtype=float)

    by_date = {}
    for i in range(25, len(dates)):
        ds = dates[i]
        ym = ds[:7]
        cl = float(closes[i])
        pre = float(closes[i - 1])
        ret1 = (cl / pre - 1.0) if pre > 0 else 0.0
        m20 = float(ma20[i])
        m20_5 = float(ma20[i - 5])

        # 日线防暴跌底线：收盘 < MA20 且 MA20 向下（单边震荡下跌 → 暂停新开仓）
        is_dn_stop = bool(cl < m20 and m20 < m20_5)

        # S05 深V共振大盘前提：近 8 日急跌 + 今日真阳线 >= +0.9%（已按 5/8/11 月实测提高门槛）
        w8 = closes[max(0, i - 8) : i]
        cum_dd = (float(np.min(w8)) / float(np.max(w8)) - 1.0) if len(w8) else 0.0
        recent3_drop = any(closes[m - 1] > 0 and (closes[m] / closes[m - 1] - 1.0) <= -0.012 for m in range(max(1, i - 3), i))
        is_rebound = bool((cum_dd <= -0.02 or recent3_drop) and ret1 >= 0.009)

        m_reg, m_desc, prev_m_ret = month_regime_for.get(ym, ("bear", "月线数据预热", 0.0))
        eff_regime = "dn_stop" if is_dn_stop else m_reg
        meta = REGIME_META[eff_regime]

        by_date[ds] = {
            "date": ds,
            "close": round(cl, 2),
            "pct": round(ret1 * 100.0, 2),
            "ma20": round(m20, 2),
            "month_regime": m_reg,
            "month_label": REGIME_META[m_reg]["label"],
            "month_desc": m_desc,
            "prev_month_ret": prev_m_ret,
            "is_dn_stop": is_dn_stop,
            "regime": eff_regime,
            "regime_label": meta["label"],
            "regime_color": meta["color"],
            "allowed": list(meta["allowed"]),
            "max_pos": meta["max_pos"],
            "is_rebound": is_rebound,
        }

    valid_dates = sorted(by_date.keys())
    latest = by_date[valid_dates[-1]] if valid_dates else None
    # 附带只读上证多周期参考（仅展示，不拦截买入）
    if latest:
        try:
            g = engine.get_sse_gate_safe(refresh=False) or {}
            latest = {
                **latest,
                "sse_ref_title": g.get("referee_title") or "",
                "sse_ref_cap": g.get("final_pos_cap_label") or "-",
            }
        except Exception:
            pass
    out = {"by_date": by_date, "dates": valid_dates, "latest": latest}
    _REGIME_CACHE["ts"] = now_ts
    _REGIME_CACHE["data"] = out
    return out


def _build_rep_universe(max_stocks=260, include_cyb=True):
    """构建活跃代表股池，并标记哪些属于选股雷达当日活跃主线/龙虎榜（用于 50 万模拟仓优先加权）"""
    pool, _, _, _, cm_cache = s520._build_hot_pool(include_cyb=include_cyb)
    pat = re.compile(r"^(00|30|60)\d{4}$") if include_cyb else re.compile(r"^(00|60)\d{4}$")
    codes = list(pool.keys())
    names = {c: pool[c].get("name") or c for c in codes}
    radar_bonus = {}
    for c, m in pool.items():
        b = 0.0
        if m.get("in_top3_super"):
            b += 10.0
        elif m.get("theme"):
            b += 5.0
        if (m.get("lhb_net_wan") or 0) > 1000:
            b += 5.0
        radar_bonus[c] = b
    if len(codes) < max_stocks and cm_cache:
        for c in cm_cache.keys():
            if len(codes) >= max_stocks:
                break
            c6 = str(c).strip()[:6]
            if pat.match(c6) and c6 not in names:
                codes.append(c6)
                names[c6] = c6
                radar_bonus[c6] = 0.0
    return codes[:max_stocks], names, radar_bonus


def _detect_bar_signal(cs, os_, hs, ls, vs, ma5, ma10, ma20, std20, vma5, i, is_cyb, sse_info, enabled_set, extra_bonus=0.0):
    """严格因果（仅看 <= i）检测 S01/S02/S03/S05/S06 买点"""
    if i < 32 or np.isnan(ma20[i]) or np.isnan(ma20[i - 5]) or np.isnan(vma5[i - 1]) or vma5[i - 1] <= 0 or cs[i - 1] <= 0:
        return None

    px, pre, op, hi, lo = float(cs[i]), float(cs[i - 1]), float(os_[i]), float(hs[i]), float(ls[i])
    ret = px / pre - 1.0
    pct = ret * 100.0
    vr = float(vs[i]) / float(vma5[i - 1])
    zt_th = 0.195 if is_cyb else 0.095
    big_yang_th = 0.07 if is_cyb else 0.04

    is_zt = ret >= zt_th
    is_oneword = (op == hi == lo) and is_zt
    body = max(abs(px - op), pre * 0.005)
    upper_sh = hi - max(px, op)
    bad_upper = (not is_zt) and (upper_sh > body * 1.15) and (upper_sh / pre >= 0.03)
    if bad_upper:
        return None

    ma20_up = bool(ma20[i] > ma20[i - 3] and ma20[i] > ma20[i - 5] * 0.998)
    hits = []  # (score, strat_code, stop_px, target_px, reason, allow_zt_buy)

    # 1) S06 龙头二波（5万小仓试错：近15日≥2板真龙头，仅打板二波[非一字]或缩量低吸，禁半路追高！）
    if "S06" in enabled_set and not np.isnan(ma10[i]):
        w_rets = (cs[max(1, i - 15) : i - 1] / cs[max(0, i - 16) : i - 2]) - 1.0
        zt_cnt15 = int(np.sum(w_rets >= zt_th))
        if zt_cnt15 >= 2:
            boom_idx = None
            for k in range(i - 2, max(i - 9, 0), -1):
                if (cs[k] / cs[k - 1] - 1.0) >= zt_th:
                    boom_idx = k
                    break
            if boom_idx is not None and 1 <= (i - boom_idx - 1) <= 6:
                pb_days = i - boom_idx - 1
                half_px = (os_[boom_idx] + cs[boom_idx]) / 2.0
                pb_lows = ls[boom_idx + 1 : i] if i > boom_idx + 1 else np.array([lo])
                hold_sup = float(np.min(pb_lows)) >= min(half_px, ma10[i]) * 0.97
                sp = px * (0.93 if is_cyb else 0.94)
                tp = px + (px - sp) * 2.5
                rush_th = 0.12 if is_cyb else 0.065
                if (not is_zt) and hold_sup and px > op and ret >= rush_th and vr >= 1.2:
                    hits.append((86 + extra_bonus + zt_cnt15 * 2, "S06", sp, tp, f"龙头未封板二波(前{zt_cnt15}板·回调{pb_days}天·+{pct:.1f}%)", False))
                elif (not is_zt) and hold_sup and px > op and 0.005 <= ret <= 0.04 and vr <= 0.78 and lo <= ma10[i] * 1.03:
                    hits.append((80 + extra_bonus + zt_cnt15, "S06", sp, tp, f"龙头缩量低吸(前{zt_cnt15}板·缩量{vr:.2f}x)", False))

    if ma20_up and px >= ma20[i] * 0.995:
        # 2) S01 粘合发散启动（已淘汰低胜率金叉试仓）
        if "S01" in enabled_set:
            gaps = np.abs(ma5[i - 10 : i] / ma20[i - 10 : i] - 1.0)
            if np.all(~np.isnan(gaps)) and float(np.max(gaps)) <= 0.025 and float(np.mean(gaps)) <= 0.015:
                if ma5[i] > ma20[i] and px >= ma5[i] and vr >= 1.5 and ret >= (0.045 if is_cyb else 0.025):
                    sp = max(ma20[i] * 0.99, px * (0.945 if is_cyb else 0.96))
                    tp = px + (px - sp) * 2.5
                    hits.append((82 + extra_bonus + min(8, vr * 2), "S01", sp, tp, f"粘合发散+{pct:.1f}% 量比{vr:.1f}x", False))

        # 3) S02 趋势回踩（备用研究，默认不勾选）
        if "S02" in enabled_set:
            touched = any(abs(ls[i - k] / ma20[i - k] - 1.0) <= 0.022 or (ls[i - k] <= ma20[i - k] * 1.015 and cs[i - k] >= ma20[i - k] * 0.985) for k in (0, 1, 2))
            if touched and px >= ma5[i] * 1.002 and px > op and (pre <= ma5[i - 1] * 1.015 or lo <= ma5[i]):
                pb_v = float(np.min(vs[i - 3 : i])) / float(vma5[i - 1])
                heavy_brk = any(cs[i - k] < ma20[i - k] * 0.985 and vs[i - k] >= vma5[i - k - 1] * 1.05 for k in (1, 2) if not np.isnan(vma5[i - k - 1]))
                if (not heavy_brk) and pb_v <= 0.85 and vr >= 1.05:
                    wlo = float(np.min(ls[i - 2 : i + 1]))
                    sp = max(min(wlo, ma20[i]) * 0.99, px * (0.94 if is_cyb else 0.95))
                    tp = px + (px - sp) * 2.0
                    hits.append((74 + extra_bonus, "S02", sp, tp, f"回踩20日线+{pct:.1f}% 缩量{pb_v:.2f}x", False))

    # 4) S05 深V共振（大盘真阳线 >= +0.9% 止跌 + 先高后低砸破20日线后放量反包）
    if "S05" in enabled_set and sse_info and sse_info.get("is_rebound") and (not hits):
        in_pit = (pre <= ma20[i - 1] * 1.02) and ((ma5[i - 1] <= ma20[i - 1]) or (not ma20_up))
        lo_s = max(0, i - 5)
        lo_idx = lo_s + int(np.argmin(ls[lo_s : i + 1]))
        dd_lo = float(ls[lo_idx])
        dd_hi = float(np.max(hs[max(0, lo_idx - 12) : lo_idx])) if lo_idx > 0 else 0.0
        drawdown = (dd_lo / dd_hi - 1.0) if dd_hi > 0 else 0.0
        broke20 = (not np.isnan(ma20[lo_idx])) and (dd_lo < ma20[lo_idx] * 0.98)
        r30 = (cs[i - 29 : i + 1] / cs[i - 30 : i]) - 1.0
        has_pop30 = bool(np.any(r30 >= (0.10 if is_cyb else 0.07)))
        engulf_v = (px > op and px > pre and px >= os_[i - 1] * 0.995 and px >= ma5[i] * 0.995)
        sse_pct = float(sse_info.get("pct") or 0.0)
        if in_pit and broke20 and drawdown <= -0.12 and has_pop30 and engulf_v and ret >= big_yang_th and (pct - sse_pct) >= 3.0 and (vr >= 1.15 or is_zt):
            sp = max(dd_lo * 0.99, px * (0.93 if is_cyb else 0.94))
            tp = px + (px - sp) * 2.5
            hits.append((84 + extra_bonus + min(8, pct / 2), "S05", sp, tp, f"深V共振(大盘{sse_pct:+.1f}%) 反包+{pct:.1f}%", False))

    # 5) S03 均值回归（20万主力，仅急跌修复月启：偏离 MA20 向下超跌 + 缩量止跌收阳）
    if "S03" in enabled_set and (not hits) and (not np.isnan(std20[i])) and std20[i] > 0:
        z20 = (pre - ma20[i - 1]) / std20[i - 1] if (not np.isnan(std20[i - 1]) and std20[i - 1] > 0) else 0.0
        bias20 = (pre / ma20[i - 1] - 1.0)
        pb_v = float(np.min(vs[i - 3 : i])) / float(vma5[i - 1])
        ma20_not_crash = (ma20[i] / ma20[i - 5] - 1.0) >= -0.03
        if ma20_not_crash and (z20 <= -1.6 or bias20 <= -0.065) and bias20 >= -0.22 and pb_v <= 0.88:
            if px > op and px > pre and 0.008 <= ret <= (0.11 if is_cyb else 0.07) and px < ma20[i] * 0.98:
                wlo = float(np.min(ls[i - 4 : i + 1]))
                sp = max(wlo * 0.985, px * (0.94 if is_cyb else 0.95))
                tp = float(ma20[i]) * 0.995
                if tp > px * 1.03:
                    hits.append((78 + extra_bonus + min(10, abs(z20) * 3), "S03", sp, tp, f"均值回归 Z={z20:.1f} 偏离{bias20*100:.1f}%", False))

    if not hits:
        return None
    hits.sort(key=lambda x: x[0], reverse=True)
    sc, strat, sp, tp, reason, allow_zt = hits[0]
    return {
        "score": round(sc, 1),
        "strategy": strat,
        "stop_px": round(float(sp), 2),
        "target_px": round(float(tp), 2),
        "reason": reason,
        "is_zt": bool(is_zt),
        "allow_zt": False,  # 现实硬约束：任何策略只要已触及涨停板一律跳过，不模拟买不进的成交
    }


def _check_position_exit(pos, op, hi, lo, cl, pre, ma5_v, ma20_v, prev_ma5, prev_ma20, prev_cl, prev_op, vr, is_cyb, hold_days):
    """统一离场引擎（回测与 50 万模拟仓共用）：
    - 严格无前视盘中条件单移动止盈：昨日最高浮盈 >= +8% 激活，今日盘中回撤超最高利润 20% 立即清仓；
    - S03 额外保留回归 MA20 止盈；S05 用大阴线破趋势 + 收盘破深V底；S06 用破 5 日线 + 固定止损。
    """
    dt_th = -0.195 if is_cyb else -0.095
    if op == hi == lo and pre > 0 and (cl / pre - 1.0) <= dt_th:
        return None, None  # 一字跌停卖不出

    strat = pos["strategy"]
    buy_px = float(pos["buy_px"])
    peak_px = float(pos.get("peak_px") or buy_px)
    prev_prof = peak_px - buy_px
    prev_prof_pct = (prev_prof / buy_px * 100.0) if buy_px > 0 else 0.0
    trail_px = (buy_px + prev_prof * 0.80) if prev_prof_pct >= 8.0 else None

    # 1) 盘中条件单：利润回撤超过 20% 清仓锁利
    if trail_px is not None and lo <= trail_px:
        return min(op, trail_px), f"回撤20%止盈(前高+{prev_prof_pct:.0f}%)"

    # 2) S03 均值回归保留「回归 MA20 止盈」防坐电梯
    if strat == "S03" and ma20_v is not None and (not math.isnan(ma20_v)) and hi >= ma20_v * 0.995:
        spx = max(op, ma20_v * 0.995) if op >= ma20_v * 0.995 else min(hi, ma20_v * 0.995)
        return spx, "回归MA20止盈"

    # 3) S05 深V共振专属离场：大阴线破趋势 + 收盘破深V底
    if strat == "S05":
        big_dn = -0.075 if is_cyb else -0.045
        ret_d = (cl / pre - 1.0) if pre > 0 else 0.0
        body_d = (cl / op - 1.0) if op > 0 else 0.0
        big_bear = (cl < op) and (ret_d <= big_dn or body_d <= big_dn)
        broke_tr = (ma5_v is not None and not math.isnan(ma5_v) and cl < ma5_v) or (vr >= 1.2 and prev_op and cl < prev_op)
        if cl < pos["stop_px"]:
            return cl, "收盘破深V底止损"
        if big_bear and broke_tr:
            return cl, "大阴线破趋势离场"
        if hold_days >= 35:
            return cl, "波段超时平仓"
        return None, None

    # 4) S06 龙头二波短线离场：固定止损 + 破 5 日线 + 短线 7 天到期
    if strat == "S06":
        if lo <= pos["stop_px"]:
            return min(op, pos["stop_px"]), "触及固定止损"
        if ma5_v is not None and not math.isnan(ma5_v) and cl < ma5_v * 0.995:
            return cl, "破5日线离场"
        if hold_days >= 7:
            return cl, "短线到期平仓"
        return None, None

    # 5) S01 / S02 / S03 通用止损与均线破位
    if lo <= pos["stop_px"]:
        return min(op, pos["stop_px"]), "触及固定止损"
    if strat != "S03" and ma20_v is not None and not math.isnan(ma20_v) and cl < ma20_v * 0.996:
        if (prev_ma20 is not None and not math.isnan(prev_ma20) and prev_cl < prev_ma20 * 0.996) or vr >= 1.3:
            return cl, "有效破20日线"
    if strat != "S03" and ma5_v is not None and ma20_v is not None and prev_ma5 is not None and prev_ma20 is not None:
        if (not math.isnan(ma5_v)) and (not math.isnan(ma20_v)) and ma5_v < ma20_v and prev_ma5 >= prev_ma20:
            return cl, "5/20死叉离场"
    if strat == "S03" and hold_days >= 15:
        return cl, "震荡超时平仓"
    if hold_days >= 35:
        return cl, "波段超时平仓"
    return None, None


def _summarize_trades(trades, eq_series, init_cash=INITIAL_CASH):
    n = len(trades)
    if eq_series:
        eqs = np.array([x["equity"] for x in eq_series], dtype=float)
        peak = np.maximum.accumulate(eqs)
        dd = (eqs / np.where(peak > 0, peak, 1.0)) - 1.0
        max_dd = round(float(np.min(dd)) * 100.0, 2)
        tot_ret = round((float(eqs[-1]) / float(eqs[0]) - 1.0) * 100.0, 2) if eqs[0] > 0 else 0.0
        days = max(1, len(eqs) - 1)
        ann_ret = round(((float(eqs[-1]) / float(eqs[0])) ** (242.0 / days) - 1.0) * 100.0, 2) if eqs[0] > 0 and eqs[-1] > 0 else 0.0
        daily_rets = np.diff(eqs) / np.where(eqs[:-1] > 0, eqs[:-1], 1.0) if len(eqs) >= 2 else np.array([])
        std_r = float(np.std(daily_rets, ddof=1)) if len(daily_rets) >= 5 else 0.0
        sharpe = round(float(np.mean(daily_rets)) / std_r * math.sqrt(242.0), 2) if std_r > 1e-9 else 0.0
        final_eq = round(float(eqs[-1]), 2)
    else:
        max_dd, tot_ret, ann_ret, sharpe, final_eq = 0.0, 0.0, 0.0, 0.0, init_cash

    wins = [t["pnl_pct"] for t in trades if t["pnl_pct"] > 0]
    losses = [t["pnl_pct"] for t in trades if t["pnl_pct"] <= 0]
    win_rate = round(len(wins) / n * 100.0, 1) if n else 0.0
    avg_win = round(float(np.mean(wins)), 2) if wins else 0.0
    avg_loss = round(float(np.mean(losses)), 2) if losses else 0.0
    pl_ratio = round(avg_win / abs(avg_loss), 2) if (wins and losses and abs(avg_loss) > 1e-6) else (9.99 if wins and not losses else 0.0)
    avg_ret = round(float(np.mean([t["pnl_pct"] for t in trades])), 2) if n else 0.0
    total_fee = round(sum(float(t.get("fee", 0.0)) for t in trades), 2)

    return {
        "final_equity": final_eq, "total_ret_pct": tot_ret, "ann_ret_pct": ann_ret,
        "max_dd_pct": max_dd, "sharpe": sharpe, "trades": n, "win_rate": win_rate,
        "avg_win_pct": avg_win, "avg_loss_pct": avg_loss, "pl_ratio": pl_ratio,
        "avg_ret_pct": avg_ret, "total_fee": total_fee,
    }


def _build_regime_strategy_matrix(trades, split_date=None):
    rows = []
    for sk in ("S03", "S05", "S01", "S06", "S02"):
        st_trades = [t for t in trades if t["strategy"] == sk]
        cells = {}
        for rk in ("bull", "rebound", "bear", "dn_stop"):
            sub = [t for t in st_trades if t["entry_regime"] == rk]
            cnt = len(sub)
            if cnt:
                ws = [t["pnl_pct"] for t in sub if t["pnl_pct"] > 0]
                ls = [t["pnl_pct"] for t in sub if t["pnl_pct"] <= 0]
                wr = round(len(ws) / cnt * 100.0, 1)
                avg_r = round(float(np.mean([t["pnl_pct"] for t in sub])), 2)
                plr = round((float(np.mean(ws)) / abs(float(np.mean(ls)))), 2) if (ws and ls and abs(np.mean(ls)) > 1e-6) else (9.9 if ws else 0.0)
                cells[rk] = {"cnt": cnt, "win_rate": wr, "avg_ret": avg_r, "pl_ratio": plr}
            else:
                cells[rk] = {"cnt": 0, "win_rate": None, "avg_ret": None, "pl_ratio": None}

        tot_cnt = len(st_trades)
        tot_avg = round(float(np.mean([t["pnl_pct"] for t in st_trades])), 2) if tot_cnt else None
        tot_wr = round(sum(1 for t in st_trades if t["pnl_pct"] > 0) / tot_cnt * 100.0, 1) if tot_cnt else None
        recent20 = st_trades[-20:]
        rec_avg = round(float(np.mean([t["pnl_pct"] for t in recent20])), 2) if recent20 else None
        oos_sub = [t for t in st_trades if split_date and t["entry_date"] >= split_date]
        oos_avg = round(float(np.mean([t["pnl_pct"] for t in oos_sub])), 2) if oos_sub else None

        if tot_cnt < 5:
            health, h_color = "样本不足", "gray"
        elif (rec_avg is not None and rec_avg < -0.5) or (oos_sub and len(oos_sub) >= 5 and oos_avg is not None and oos_avg < -0.5):
            health, h_color = "⚠️ 疑似衰减/负期望", "red"
        elif tot_avg is not None and tot_avg > 0.3 and (oos_avg is None or oos_avg >= 0):
            health, h_color = "✅ 统计正期望", "green"
        else:
            health, h_color = "🟡 边际/待观察", "yellow"

        rows.append({
            "strategy": sk, "name": STRATEGY_META[sk]["name"], "desc": STRATEGY_META[sk]["desc"],
            "fit": STRATEGY_META[sk]["fit"], "budget": STRATEGY_META[sk]["budget"],
            "tot_cnt": tot_cnt, "tot_wr": tot_wr, "tot_avg": tot_avg,
            "oos_cnt": len(oos_sub), "oos_avg": oos_avg,
            "health": health, "health_color": h_color, "cells": cells,
        })
    return rows


def _pick_monthly_hot_codes(stock_data, prev_ym, limit=150):
    """每月初严格只用上个月(prev_ym)真实数据动态筛出当月热门池（零前视偏差）"""
    scored = []
    for c, sd in stock_data.items():
        idxs = [idx for idx, d in enumerate(sd["dts"]) if d[:7] == prev_ym]
        if len(idxs) < 8:
            continue
        cs = sd["cs"][idxs]
        amts = sd["amts"][idxs]
        avg_amt = float(np.mean(amts)) / 1e8
        if avg_amt < 2.0:
            continue
        ret_m = (cs[-1] / cs[0] - 1.0) * 100.0 if cs[0] > 0 else 0.0
        rets = np.diff(cs) / np.where(cs[:-1] > 0, cs[:-1], 1.0)
        zt_cnt = int(np.sum(rets >= (0.195 if sd["is_cyb"] else 0.095)))
        heat = min(40.0, avg_amt * 2.5) + zt_cnt * 15.0 + max(-15.0, min(30.0, ret_m))
        scored.append((heat, c))
    if not scored:
        return set(list(stock_data.keys())[:limit])
    scored.sort(key=lambda x: x[0], reverse=True)
    return {x[1] for x in scored[:limit]}


def _run_backtest_job(jid, params):
    job = _JOBS[jid]

    def prog(msg, pct):
        job.update(msg=msg, pct=pct)

    try:
        max_stocks = max(60, min(300, int(params.get("max_stocks", 240))))
        days_back = max(120, min(540, int(params.get("days", 365))))
        regime_routing = bool(params.get("regime_routing", True))
        enabled_list = params.get("strategies") or ["S03", "S05", "S01", "S06"]
        enabled_set = set(s for s in enabled_list if s in STRATEGY_META) or {"S03", "S05", "S01", "S06"}

        prog("计算月线大格局 + 日线空仓底线（无前视偏差）…", 6)
        reg = _compute_sse_regimes()
        if not reg["dates"]:
            job.update(status="error", error="本地 sse_mtf.db 缺少上证日线数据，请先刷新「上证多周期」")
            return

        prog(f"构建 {max_stocks} 只活跃代表底池…", 12)
        codes, names, _ = _build_rep_universe(max_stocks=max_stocks, include_cyb=True)
        if not codes:
            job.update(status="error", error="代表股池为空，请先刷新「选股雷达」")
            return

        ctx = engine.Ctx()
        start_d = (dt.date.today() - dt.timedelta(days=days_back + 65)).strftime("%Y%m%d")
        end_d = dt.date.today().strftime("%Y%m%d")
        bt_start_ds = (dt.date.today() - dt.timedelta(days=days_back)).strftime("%Y-%m-%d")

        stock_data = {}
        done, total = 0, len(codes)
        prog(f"加载 {total} 只代表股历史日线…", 18)

        def _load_one(c):
            try:
                df = engine.daily(ctx, c, start_d, end_d)
                if df is None or len(df) < 45:
                    return c, None
                cs = df["close"].to_numpy(dtype=float)
                os_ = df["open"].to_numpy(dtype=float)
                hs = df["high"].to_numpy(dtype=float)
                ls = df["low"].to_numpy(dtype=float)
                vs = df["volume"].to_numpy(dtype=float)
                amts = df["amount"].to_numpy(dtype=float) if "amount" in df.columns else cs * vs
                dts = [idx.strftime("%Y-%m-%d") for idx in df.index]
                return c, {
                    "code": c, "name": names.get(c, c), "is_cyb": c.startswith("30"),
                    "cs": cs, "os": os_, "hs": hs, "ls": ls, "vs": vs, "amts": amts,
                    "ma5": pd.Series(cs).rolling(5).mean().to_numpy(dtype=float),
                    "ma10": pd.Series(cs).rolling(10).mean().to_numpy(dtype=float),
                    "ma20": pd.Series(cs).rolling(20).mean().to_numpy(dtype=float),
                    "std20": pd.Series(cs).rolling(20).std().to_numpy(dtype=float),
                    "vma5": pd.Series(vs).rolling(5).mean().to_numpy(dtype=float),
                    "dts": dts, "dt_idx": {d: idx for idx, d in enumerate(dts)},
                }
            except Exception:
                return c, None

        with ThreadPoolExecutor(max_workers=10) as ex:
            for c, sd in ex.map(_load_one, codes):
                done += 1
                if done % 30 == 0 or done == total:
                    prog(f"加载历史日线 {done}/{total} 只…", 18 + int(done / total * 42))
                if sd is not None:
                    stock_data[c] = sd

        sim_dates = [d for d in reg["dates"] if d >= bt_start_ds]
        if len(stock_data) < 10 or len(sim_dates) < 30:
            job.update(status="error", error="有效股票或交易日不足")
            return

        split_date = sim_dates[int(len(sim_dates) * 0.70)]
        prog(f"按月动态换池 + 分桶资金无前视撮合（{len(sim_dates)} 日）…", 64)

        cash = INITIAL_CASH
        positions = {}
        trades = []
        eq_curve = []
        skipped_zt = 0
        no_signal_days = 0
        regime_days = {"bull": 0, "rebound": 0, "bear": 0, "dn_stop": 0}
        sse_base = reg["by_date"][sim_dates[0]]["close"]
        cur_ym = None
        month_hot_set = set(stock_data.keys())

        for di, ds in enumerate(sim_dates):
            ym = ds[:7]
            if ym != cur_ym:
                cur_ym = ym
                # 计算上个月 YYYY-MM
                y_i, m_i = int(ym[:4]), int(ym[5:7])
                prev_ym = f"{y_i - 1}-12" if m_i == 1 else f"{y_i}-{m_i - 1:02d}"
                month_hot_set = _pick_monthly_hot_codes(stock_data, prev_ym, limit=min(150, len(stock_data)))

            rinfo = reg["by_date"][ds]
            rkey = rinfo["regime"]
            regime_days[rkey] = regime_days.get(rkey, 0) + 1

            # 1) 卖出检查（严格 T+1）
            to_sell = []
            for c, pos in list(positions.items()):
                sd = stock_data.get(c)
                if not sd or ds not in sd["dt_idx"]:
                    continue
                idx = sd["dt_idx"][ds]
                pos["hold_days"] += 1
                if pos["hold_days"] < 1:
                    continue
                op, hi, lo, cl = float(sd["os"][idx]), float(sd["hs"][idx]), float(sd["ls"][idx]), float(sd["cs"][idx])
                pre = float(sd["cs"][idx - 1]) if idx > 0 else cl
                prev_op = float(sd["os"][idx - 1]) if idx > 0 else op
                ma5_v, ma20_v = sd["ma5"][idx], sd["ma20"][idx]
                prev_ma5 = sd["ma5"][idx - 1] if idx > 0 else ma5_v
                prev_ma20 = sd["ma20"][idx - 1] if idx > 0 else ma20_v
                vr = float(sd["vs"][idx]) / float(sd["vma5"][idx - 1]) if (idx > 0 and not np.isnan(sd["vma5"][idx - 1]) and sd["vma5"][idx - 1] > 0) else 1.0

                sell_px, reason = _check_position_exit(
                    pos, op, hi, lo, cl, pre, ma5_v, ma20_v, prev_ma5, prev_ma20, pre, prev_op, vr, sd["is_cyb"], pos["hold_days"]
                )
                if sell_px is not None:
                    to_sell.append((c, sell_px, reason))
                elif hi > pos["peak_px"]:
                    pos["peak_px"] = hi

            for c, raw_spx, reason in to_sell:
                pos = positions.pop(c)
                exec_spx = raw_spx * (1.0 - SLIPPAGE)
                gross = exec_spx * pos["shares"]
                fee_s = max(MIN_COMM, gross * COMM_RATE) + gross * STAMP_RATE
                net_in = gross - fee_s
                cash += net_in
                net_pnl = net_in - pos["cost_total"]
                pnl_pct = round(net_pnl / pos["cost_total"] * 100.0, 2) if pos["cost_total"] > 0 else 0.0
                trades.append({
                    "code": c, "name": pos["name"], "strategy": pos["strategy"],
                    "entry_date": pos["entry_date"], "exit_date": ds,
                    "entry_regime": pos["entry_regime"], "entry_regime_label": REGIME_META[pos["entry_regime"]]["label"],
                    "buy_px": round(pos["buy_px"], 2), "sell_px": round(exec_spx, 2),
                    "shares": pos["shares"], "hold_days": pos["hold_days"],
                    "pnl_yuan": round(net_pnl, 2), "pnl_pct": pnl_pct,
                    "fee": round(pos["fee_buy"] + fee_s, 2),
                    "reason": pos["reason"], "exit_reason": reason,
                    "is_oos": pos["entry_date"] >= split_date,
                })

            # 2) 按月线格局 + 日线空仓底线路由今日允许的策略
            day_allowed = enabled_set.intersection(set(rinfo["allowed"])) if regime_routing else enabled_set
            if not day_allowed:
                no_signal_days += 1
            elif cash >= 15000:
                # 统计各策略桶当前已占用席位与资金
                used_slots = {k: 0 for k in DEFAULT_BUDGETS}
                used_cost = {k: 0.0 for k in DEFAULT_BUDGETS}
                for p in positions.values():
                    sk = p["strategy"]
                    used_slots[sk] = used_slots.get(sk, 0) + 1
                    used_cost[sk] = used_cost.get(sk, 0.0) + p["cost_total"]

                avail_strats = {
                    sk for sk in day_allowed
                    if used_slots.get(sk, 0) < DEFAULT_BUDGETS[sk]["max_slots"]
                    and (DEFAULT_BUDGETS[sk]["budget"] - used_cost.get(sk, 0.0)) >= 15000
                }
                if avail_strats:
                    cands = []
                    for c in month_hot_set:
                        if c in positions or ds not in stock_data[c]["dt_idx"]:
                            continue
                        sd = stock_data[c]
                        idx = sd["dt_idx"][ds]
                        if float(sd["amts"][idx]) < 2e8:
                            continue
                        sig = _detect_bar_signal(
                            sd["cs"], sd["os"], sd["hs"], sd["ls"], sd["vs"],
                            sd["ma5"], sd["ma10"], sd["ma20"], sd["std20"], sd["vma5"],
                            idx, sd["is_cyb"], rinfo, avail_strats,
                        )
                        if sig is not None:
                            if sig["is_zt"] and (not sig["allow_zt"]):
                                skipped_zt += 1
                                continue
                            cands.append((sig["score"], c, float(sd["cs"][idx]), sig))
                    cands.sort(key=lambda x: x[0], reverse=True)
                    for _, c, raw_bpx, sig in cands:
                        sk = sig["strategy"]
                        bcfg = DEFAULT_BUDGETS[sk]
                        if used_slots[sk] >= bcfg["max_slots"]:
                            continue
                        rem_bucket = bcfg["budget"] - used_cost[sk]
                        slot_budget = min(cash * 0.98, rem_bucket, bcfg["budget"] / bcfg["max_slots"])
                        if slot_budget < 12000:
                            continue
                        exec_bpx = raw_bpx * (1.0 + SLIPPAGE)
                        shares = int(slot_budget / (exec_bpx * 100.0)) * 100
                        if shares < 100:
                            continue
                        gross_b = exec_bpx * shares
                        fee_b = max(MIN_COMM, gross_b * COMM_RATE)
                        if gross_b + fee_b > cash:
                            shares -= 100
                            if shares < 100:
                                continue
                            gross_b = exec_bpx * shares
                            fee_b = max(MIN_COMM, gross_b * COMM_RATE)
                        cash -= (gross_b + fee_b)
                        used_slots[sk] += 1
                        used_cost[sk] += (gross_b + fee_b)
                        positions[c] = {
                            "code": c, "name": stock_data[c]["name"], "strategy": sk,
                            "entry_date": ds, "entry_regime": rkey,
                            "buy_px": exec_bpx, "peak_px": exec_bpx, "last_px": raw_bpx, "shares": shares,
                            "cost_total": gross_b + fee_b, "fee_buy": fee_b,
                            "stop_px": sig["stop_px"], "target_px": sig["target_px"],
                            "reason": sig["reason"], "hold_days": 0,
                        }

            # 3) 日终净值
            pos_val = 0.0
            for pc, p in positions.items():
                sd = stock_data[pc]
                if ds in sd["dt_idx"]:
                    p["last_px"] = float(sd["cs"][sd["dt_idx"][ds]])
                pos_val += p["shares"] * p["last_px"]
            eq_curve.append({
                "date": ds, "equity": round(cash + pos_val, 2),
                "bench": round(INITIAL_CASH * rinfo["close"] / sse_base, 2),
                "regime": rkey, "pos_cnt": len(positions),
            })
            if di % 40 == 0:
                prog(f"逐日模拟 {di}/{len(sim_dates)} 日…", 64 + int(di / len(sim_dates) * 28))

        prog("汇总样本内/样本外统计与策略矩阵…", 95)
        is_eq = [x for x in eq_curve if x["date"] < split_date]
        oos_eq = [x for x in eq_curve if x["date"] >= split_date]
        res = {
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "params": {
                "max_stocks": len(stock_data), "days": days_back,
                "regime_routing": regime_routing, "strategies": sorted(enabled_set),
                "initial_cash": INITIAL_CASH,
            },
            "date_range": {"start": sim_dates[0], "split": split_date, "end": sim_dates[-1], "trade_days": len(sim_dates)},
            "regime_days": regime_days,
            "skipped_zt": skipped_zt,
            "no_signal_days": no_signal_days,
            "summary_all": _summarize_trades(trades, eq_curve, INITIAL_CASH),
            "summary_is": _summarize_trades([t for t in trades if not t["is_oos"]], is_eq, INITIAL_CASH),
            "summary_oos": _summarize_trades([t for t in trades if t["is_oos"]], oos_eq, oos_eq[0]["equity"] if oos_eq else INITIAL_CASH),
            "matrix": _build_regime_strategy_matrix(trades, split_date=split_date),
            "eq_curve": eq_curve,
            "trades": list(reversed(trades))[:200],
        }
        try:
            with _LOCK:
                json.dump(res, open(BT_LATEST_FILE, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        job.update(status="done", pct=100, msg="回测完成", result=res)
    except Exception as e:
        job.update(status="error", error=str(e), trace=traceback.format_exc()[-1000:])


# ===================== 50 万实时自动模拟仓（周一开跑实盘版） =====================

def _default_paper():
    today_ds = dt.date.today().strftime("%Y-%m-%d")
    return {
        "initial_cash": INITIAL_CASH,
        "cash": INITIAL_CASH,
        "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "last_run_date": None,
        "last_run_at": None,
        "last_note": "已按定稿框架初始化 50 万分桶模拟仓（均值20万 / 深V15万 / 粘合10万 / 龙头二波5万），将于下个交易日 15:08 自动开跑，也可手动点击立即执行。",
        "config": {
            "regime_routing": True,
            "strategies": ["S03", "S05", "S01", "S06"],  # 默认关闭 S02
            "budgets": {k: v["budget"] for k, v in DEFAULT_BUDGETS.items()},
            "auto_trade": True,
        },
        "positions": [],
        "closed_trades": [],
        "equity_history": [{"date": today_ds, "equity": INITIAL_CASH, "cash": INITIAL_CASH, "pos_val": 0.0, "regime": "bear"}],
    }


def _load_paper():
    with _LOCK:
        if not os.path.exists(PAPER_FILE):
            return _default_paper()
        try:
            d = json.load(open(PAPER_FILE, "r", encoding="utf-8"))
            if isinstance(d, dict) and "cash" in d:
                return d
        except Exception:
            pass
        return _default_paper()


def _save_paper(state):
    with _LOCK:
        json.dump(state, open(PAPER_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _execute_paper_step(trigger="手动"):
    """执行一次 50 万实时模拟仓：优先联动选股雷达主线池 + 分桶仓位 + 盘中利润回撤20%移动止盈"""
    state = _load_paper()
    cfg = state.get("config") or {}
    regime_routing = bool(cfg.get("regime_routing", True))
    enabled_set = set(cfg.get("strategies") or ["S03", "S05", "S01", "S06"])

    reg = _compute_sse_regimes(force=True)
    rinfo = reg.get("latest")
    if not rinfo:
        return {"ok": False, "error": "无法获取上证月线/日线状态，请先刷新上证多周期"}

    today_ds = rinfo["date"]
    rkey = rinfo["regime"]
    codes, names, radar_bonus = _build_rep_universe(max_stocks=260, include_cyb=True)
    pos_codes = [p["code"] for p in state["positions"]]
    all_codes = list(dict.fromkeys(pos_codes + codes))
    quotes = s520._fetch_tx_quotes_batch(all_codes)

    ctx = engine.Ctx()
    start_d = (dt.date.today() - dt.timedelta(days=120)).strftime("%Y%m%d")
    end_d = dt.date.today().strftime("%Y%m%d")

    sold_msgs = []
    bought_msgs = []
    skipped_zt = 0

    # 1) 检查现有模拟持仓（严格 T+1）
    kept_positions = []
    for p in state["positions"]:
        c = p["code"]
        q = quotes.get(c) or {}
        px = _sf(q.get("price"), p.get("last_px") or p["buy_px"])
        op = _sf(q.get("open"), px) or px
        hi = _sf(q.get("high"), px) or px
        lo = _sf(q.get("low"), px) or px
        pre_cl = _sf(q.get("pre_close"), px) or px
        p["last_px"] = round(float(px), 2)
        if "peak_px" not in p:
            p["peak_px"] = p["buy_px"]

        if p["entry_date"] >= today_ds:
            kept_positions.append(p)
            continue

        p["hold_days"] = int(p.get("hold_days") or 0) + 1
        df = None
        try:
            df = s520._merge_live_quote(engine.daily(ctx, c, start_d, end_d), q)
        except Exception:
            df = None

        ma5_v, ma20_v, prev_ma5, prev_ma20, prev_op, vr = None, None, None, None, op, 1.0
        if df is not None and len(df) >= 22:
            cs = df["close"].to_numpy(dtype=float)
            os_ = df["open"].to_numpy(dtype=float)
            vs = df["volume"].to_numpy(dtype=float)
            m5s = pd.Series(cs).rolling(5).mean().to_numpy(dtype=float)
            m20s = pd.Series(cs).rolling(20).mean().to_numpy(dtype=float)
            ma5_v, prev_ma5 = float(m5s[-1]), float(m5s[-2])
            ma20_v, prev_ma20 = float(m20s[-1]), float(m20s[-2])
            prev_op = float(os_[-2])
            vm5 = float(np.mean(vs[-6:-1]))
            vr = float(vs[-1]) / vm5 if vm5 > 0 else 1.0

        sell_px, exit_reason = _check_position_exit(
            p, op, hi, lo, px, pre_cl, ma5_v, ma20_v, prev_ma5, prev_ma20, pre_cl, prev_op, vr, bool(p.get("is_cyb")), p["hold_days"]
        )
        if sell_px is not None:
            exec_spx = sell_px * (1.0 - SLIPPAGE)
            gross = exec_spx * p["shares"]
            fee_sell = max(MIN_COMM, gross * COMM_RATE) + gross * STAMP_RATE
            net_in = gross - fee_sell
            state["cash"] = round(state["cash"] + net_in, 2)
            net_pnl = net_in - p["cost_total"]
            pnl_pct = round(net_pnl / p["cost_total"] * 100.0, 2) if p["cost_total"] > 0 else 0.0
            state["closed_trades"].insert(0, {
                "code": c, "name": p["name"], "strategy": p["strategy"],
                "entry_date": p["entry_date"], "exit_date": today_ds,
                "entry_regime": p["entry_regime"], "entry_regime_label": REGIME_META.get(p["entry_regime"], {}).get("label", p["entry_regime"]),
                "buy_px": round(p["buy_px"], 2), "sell_px": round(exec_spx, 2),
                "shares": p["shares"], "hold_days": p["hold_days"],
                "pnl_yuan": round(net_pnl, 2), "pnl_pct": pnl_pct,
                "fee": round(p["fee_buy"] + fee_sell, 2), "reason": p["reason"], "exit_reason": exit_reason,
            })
            sold_msgs.append(f"卖出 {p['name']}({pnl_pct:+.1f}% · {exit_reason})")
        else:
            if hi > float(p["peak_px"]):
                p["peak_px"] = round(float(hi), 2)
            kept_positions.append(p)
    state["positions"] = kept_positions

    # 2) 按月线格局 + 日线空仓底线路由今日允许策略，并按分桶额度自动买入
    day_allowed = enabled_set.intersection(set(rinfo["allowed"])) if regime_routing else enabled_set
    used_slots = {k: 0 for k in DEFAULT_BUDGETS}
    used_cost = {k: 0.0 for k in DEFAULT_BUDGETS}
    for p in state["positions"]:
        sk = p["strategy"]
        used_slots[sk] = used_slots.get(sk, 0) + 1
        used_cost[sk] = used_cost.get(sk, 0.0) + p["cost_total"]

    avail_strats = {
        sk for sk in day_allowed
        if used_slots.get(sk, 0) < DEFAULT_BUDGETS[sk]["max_slots"]
        and (DEFAULT_BUDGETS[sk]["budget"] - used_cost.get(sk, 0.0)) >= 12000
    }

    held_set = {p["code"] for p in state["positions"]}
    if not day_allowed:
        note = f"[{trigger}] 当前「{rinfo['regime_label']}」（{rinfo['month_desc']}），按风控规则暂停新开仓（无有效交易信号）。"
    elif not avail_strats:
        note = f"[{trigger}] 今日允许策略({','.join(sorted(day_allowed))})对应分桶额度已满，无新开仓。"
    else:
        def _eval_live(c):
            if c in held_set:
                return None
            q = quotes.get(c)
            if not q or not q.get("price") or (q.get("amount_yi") or 0) < 2.0:
                return None
            try:
                df = s520._merge_live_quote(engine.daily(ctx, c, start_d, end_d), q)
                if df is None or len(df) < 35:
                    return None
                cs = df["close"].to_numpy(dtype=float)
                os_ = df["open"].to_numpy(dtype=float)
                hs = df["high"].to_numpy(dtype=float)
                ls = df["low"].to_numpy(dtype=float)
                vs = df["volume"].to_numpy(dtype=float)
                ma5 = pd.Series(cs).rolling(5).mean().to_numpy(dtype=float)
                ma10 = pd.Series(cs).rolling(10).mean().to_numpy(dtype=float)
                ma20 = pd.Series(cs).rolling(20).mean().to_numpy(dtype=float)
                std20 = pd.Series(cs).rolling(20).std().to_numpy(dtype=float)
                vma5 = pd.Series(vs).rolling(5).mean().to_numpy(dtype=float)
                sig = _detect_bar_signal(
                    cs, os_, hs, ls, vs, ma5, ma10, ma20, std20, vma5,
                    len(cs) - 1, c.startswith("30"), rinfo, avail_strats, extra_bonus=radar_bonus.get(c, 0.0)
                )
                if sig is None:
                    return None
                return (sig["score"], c, q.get("name") or names.get(c, c), float(cs[-1]), sig)
            except Exception:
                return None

        cands = []
        with ThreadPoolExecutor(max_workers=10) as ex:
            for it in ex.map(_eval_live, codes):
                if it is None:
                    continue
                if it[4]["is_zt"]:
                    skipped_zt += 1
                    continue
                cands.append(it)
        cands.sort(key=lambda x: x[0], reverse=True)

        for _, c, nm, raw_px, sig in cands:
            sk = sig["strategy"]
            bcfg = DEFAULT_BUDGETS[sk]
            if used_slots[sk] >= bcfg["max_slots"]:
                continue
            rem_bucket = bcfg["budget"] - used_cost[sk]
            slot_budget = min(state["cash"] * 0.98, rem_bucket, bcfg["budget"] / bcfg["max_slots"])
            if slot_budget < 12000:
                continue
            exec_bpx = raw_px * (1.0 + SLIPPAGE)
            shares = int(slot_budget / (exec_bpx * 100.0)) * 100
            if shares < 100:
                continue
            gross = exec_bpx * shares
            fee_b = max(MIN_COMM, gross * COMM_RATE)
            if gross + fee_b > state["cash"]:
                shares -= 100
                if shares < 100:
                    continue
                gross = exec_bpx * shares
                fee_b = max(MIN_COMM, gross * COMM_RATE)
            state["cash"] = round(state["cash"] - gross - fee_b, 2)
            used_slots[sk] += 1
            used_cost[sk] += (gross + fee_b)
            state["positions"].insert(0, {
                "code": c, "name": nm, "is_cyb": c.startswith("30"),
                "strategy": sk, "entry_date": today_ds, "entry_regime": rkey,
                "buy_px": round(exec_bpx, 2), "peak_px": round(exec_bpx, 2), "last_px": round(raw_px, 2), "shares": shares,
                "cost_total": round(gross + fee_b, 2), "fee_buy": round(fee_b, 2),
                "stop_px": sig["stop_px"], "target_px": sig["target_px"], "reason": sig["reason"], "hold_days": 0,
            })
            bought_msgs.append(f"买入 {nm}({sk} · {shares}股@{exec_bpx:.2f})")

        parts = sold_msgs + bought_msgs
        if parts:
            note = f"[{trigger}] 「{rinfo['regime_label']}」· " + "；".join(parts) + (f"（跳过涨停 {skipped_zt} 只）" if skipped_zt else "")
        else:
            note = f"[{trigger}] 「{rinfo['regime_label']}」（允许：{','.join(sorted(day_allowed))}）· 扫描 {len(codes)} 只，今日无符合规则标的" + (f"（跳过涨停 {skipped_zt} 只）" if skipped_zt else "") + "。"

    pos_val = round(sum(p["shares"] * p["last_px"] for p in state["positions"]), 2)
    eq = round(state["cash"] + pos_val, 2)
    hist = [h for h in state.get("equity_history", []) if h.get("date") != today_ds]
    hist.append({"date": today_ds, "equity": eq, "cash": state["cash"], "pos_val": pos_val, "regime": rkey})
    state["equity_history"] = hist[-260:]
    state["last_run_date"] = today_ds
    state["last_run_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state["last_note"] = note
    _save_paper(state)
    return {"ok": True, "note": note, "sold": sold_msgs, "bought": bought_msgs, "regime": rinfo}


def _paper_scheduler_loop():
    """交易日 15:08 自动执行 50 万分桶模拟仓买卖"""
    while True:
        try:
            time.sleep(25)
            now = dt.datetime.now()
            if now.weekday() >= 5:
                continue
            hm = now.hour * 60 + now.minute
            today_s = now.strftime("%Y%m%d")
            if (15 * 60 + 8) <= hm <= (15 * 60 + 10) and today_s not in _SCHED_FIRED:
                st = _load_paper()
                if (st.get("config") or {}).get("auto_trade", True):
                    _SCHED_FIRED.add(today_s)
                    res = _execute_paper_step(trigger="定时 15:08 自动")
                    if res.get("ok"):
                        s520._send_mac_notify("50万模拟仓 · 每日自动执行完成", res.get("note", "")[:120])
            if len(_SCHED_FIRED) > 6:
                _SCHED_FIRED.intersection_update({today_s})
        except Exception:
            pass


def _ensure_paper_sched():
    global _SCHED_STARTED
    with _LOCK:
        if _SCHED_STARTED:
            return
        _SCHED_STARTED = True
    threading.Thread(target=_paper_scheduler_loop, daemon=True, name="sim-paper-sched").start()


_ensure_paper_sched()


# ===================== API 路由 =====================

@sim_bp.get("/regime")
def api_regime():
    reg = _compute_sse_regimes()
    return jsonify({"latest": reg.get("latest"), "strategies": STRATEGY_META, "regimes": REGIME_META})


@sim_bp.post("/backtest/run")
def api_bt_run():
    d = request.get_json(silent=True) or {}
    jid = uuid.uuid4().hex[:8]
    _JOBS[jid] = {"status": "running", "pct": 3, "msg": "启动回测任务…"}
    threading.Thread(target=_run_backtest_job, args=(jid, d), daemon=True).start()
    return jsonify({"job": jid})


@sim_bp.get("/backtest/job/<jid>")
def api_bt_job(jid):
    j = _JOBS.get(jid)
    return jsonify(j) if j else (jsonify({"error": "no job"}), 404)


@sim_bp.get("/backtest/latest")
def api_bt_latest():
    latest = None
    if os.path.exists(BT_LATEST_FILE):
        try:
            latest = json.load(open(BT_LATEST_FILE, "r", encoding="utf-8"))
        except Exception:
            latest = None
    return jsonify({"latest": latest, "regime": _compute_sse_regimes().get("latest"), "strategies": STRATEGY_META})


@sim_bp.get("/paper/state")
def api_paper_state():
    state = _load_paper()
    reg = _compute_sse_regimes().get("latest")
    pos_list = state.get("positions") or []
    if pos_list:
        qs = s520._fetch_tx_quotes_batch([p["code"] for p in pos_list])
        for p in pos_list:
            q = qs.get(p["code"])
            if q and _sf(q.get("price")):
                p["last_px"] = round(float(q["price"]), 2)
    enriched_pos = []
    pos_val = 0.0
    bucket_used = {k: 0.0 for k in DEFAULT_BUDGETS}
    for p in pos_list:
        px = float(p.get("last_px") or p["buy_px"])
        bp = float(p["buy_px"])
        peak = max(float(p.get("peak_px") or bp), px)
        mv = px * p["shares"]
        pos_val += mv
        bucket_used[p["strategy"]] = round(bucket_used.get(p["strategy"], 0.0) + mv, 2)
        pnl_yuan = round(mv - p["cost_total"], 2)
        pnl_pct = round(pnl_yuan / p["cost_total"] * 100.0, 2) if p["cost_total"] > 0 else 0.0
        risk = bp - float(p["stop_px"])
        cur_r = round((px - bp) / risk, 2) if risk > 0 else None
        max_prof = peak - bp
        trail_px = round(bp + max_prof * 0.80, 2) if (bp > 0 and max_prof / bp >= 0.08) else None
        enriched_pos.append({
            **p, "price": round(px, 2), "market_val": round(mv, 2),
            "pnl_yuan": pnl_yuan, "pnl_pct": pnl_pct, "cur_r": cur_r,
            "trail_px": trail_px,
            "entry_regime_label": REGIME_META.get(p["entry_regime"], {}).get("label", p["entry_regime"]),
        })

    equity = round(float(state["cash"]) + pos_val, 2)
    tot_ret = round((equity / INITIAL_CASH - 1.0) * 100.0, 2)
    closed = state.get("closed_trades") or []
    eq_hist = list(state.get("equity_history") or [])
    if eq_hist and eq_hist[-1]["date"] == dt.date.today().strftime("%Y-%m-%d"):
        eq_hist[-1] = {**eq_hist[-1], "equity": equity, "pos_val": round(pos_val, 2)}
    summary = _summarize_trades(closed, eq_hist, INITIAL_CASH)
    summary["final_equity"] = equity
    summary["total_ret_pct"] = tot_ret

    return jsonify({
        "initial_cash": INITIAL_CASH,
        "cash": round(float(state["cash"]), 2),
        "pos_val": round(pos_val, 2),
        "equity": equity,
        "tot_ret_pct": tot_ret,
        "created_at": state.get("created_at"),
        "last_run_at": state.get("last_run_at"),
        "last_note": state.get("last_note"),
        "config": state.get("config"),
        "buckets": {k: {"budget": v["budget"], "used": bucket_used.get(k, 0.0), "max_slots": v["max_slots"]} for k, v in DEFAULT_BUDGETS.items()},
        "regime": reg,
        "positions": enriched_pos,
        "closed_trades": closed[:100],
        "equity_history": eq_hist,
        "summary": summary,
        "matrix": _build_regime_strategy_matrix(closed),
        "strategies": STRATEGY_META,
        "fetched_at": dt.datetime.now().strftime("%H:%M:%S"),
    })


@sim_bp.post("/paper/run")
def api_paper_run():
    res = _execute_paper_step(trigger="手动执行")
    return jsonify(res) if res.get("ok") else (jsonify(res), 400)


@sim_bp.post("/paper/config")
def api_paper_config():
    d = request.get_json(silent=True) or {}
    state = _load_paper()
    cfg = state.get("config") or {}
    if "regime_routing" in d:
        cfg["regime_routing"] = bool(d["regime_routing"])
    if "auto_trade" in d:
        cfg["auto_trade"] = bool(d["auto_trade"])
    if "strategies" in d and isinstance(d["strategies"], list):
        valid = [s for s in d["strategies"] if s in STRATEGY_META]
        if valid:
            cfg["strategies"] = valid
    state["config"] = cfg
    _save_paper(state)
    return jsonify({"ok": True, "config": cfg})


@sim_bp.post("/paper/reset")
def api_paper_reset():
    st = _default_paper()
    _save_paper(st)
    return jsonify({"ok": True})
