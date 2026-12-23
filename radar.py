"""全市场选股雷达引擎（独立模块，复用 engine 基础接口，不修改现有买入决策逻辑）"""
import os, re, time, json, glob, threading, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import akshare as ak
import engine

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE, "data", "radar_cache")
HIST_DIR = os.path.join(BASE, "data", "radar_hist")
WATCH_FILE = os.path.join(BASE, "data", "watchlist.json")
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(HIST_DIR, exist_ok=True)

_LOCK = threading.Lock()
_MEM_CACHE = {}


def _cache_get(name, ttl_sec):
    now = time.time()
    m = _MEM_CACHE.get(name)
    if m and (now - m[0] < ttl_sec):
        return m[1]
    p = os.path.join(CACHE_DIR, f"{name}.json")
    if os.path.exists(p):
        try:
            if now - os.path.getmtime(p) < ttl_sec:
                data = json.load(open(p, "r", encoding="utf-8"))
                _MEM_CACHE[name] = (now, data)
                return data
        except Exception:
            pass
    return None


def _cache_set(name, obj):
    _MEM_CACHE[name] = (time.time(), obj)
    p = os.path.join(CACHE_DIR, f"{name}.json")
    try:
        json.dump(obj, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


def _fnum(v, default=None):
    try:
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return default
        return float(v)
    except Exception:
        return default


def _latest_trade_date():
    sent = engine.market_sentiment_a()
    if sent and sent.get("date"):
        ds = str(sent["date"]).replace("-", "")
        if re.match(r"^\d{8}$", ds):
            return ds
    d = dt.date.today()
    for _ in range(10):
        if d.weekday() < 5:
            return d.strftime("%Y%m%d")
        d -= dt.timedelta(days=1)
    return dt.date.today().strftime("%Y%m%d")


def _prev_trade_days(end_yyyymmdd, n=3):
    d = dt.datetime.strptime(end_yyyymmdd, "%Y%m%d").date()
    days = []
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.strftime("%Y%m%d"))
        d -= dt.timedelta(days=1)
    return days


# ==================== Layer 1: 大盘硬数据五支柱环境引擎（零主观惯性） ====================

_FOMC_DATES_2026_2027 = (
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-16",
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-16", "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-15",
)


def liquidity_event_window(ref_date=None):
    """宏观利率/交割/政策/财报/长假大流动性事件窗倒计时（前0~3日自动触发防剧震降仓）"""
    d = ref_date or dt.date.today()
    events = []
    cap_deduct = 0
    status = "green"

    # 1. 美联储 FOMC 议息会议前 0~3 天
    for ds in _FOMC_DATES_2026_2027:
        fd = dt.datetime.strptime(ds, "%Y-%m-%d").date()
        diff = (fd - d).days
        if 0 <= diff <= 3:
            events.append({"name": "美联储FOMC议息", "days": diff, "level": "warn", "tip": f"{diff}天后FOMC落地(防降仓剧震)" if diff > 0 else "今日FOMC落地"})
            cap_deduct = max(cap_deduct, 15)
            status = "warn"
            break

    # 2. 中国每月 20 日 LPR 报价前 0~2 天
    try:
        lpr_d = dt.date(d.year, d.month, 20)
        if lpr_d < d:
            nm = d.month + 1
            ny = d.year + (1 if nm > 12 else 0)
            lpr_d = dt.date(ny, 1 if nm > 12 else nm, 20)
        lpr_diff = (lpr_d - d).days
        if 0 <= lpr_diff <= 2:
            events.append({"name": "LPR利率报价", "days": lpr_diff, "level": "warn", "tip": f"{lpr_diff}天后LPR报价"})
            cap_deduct = max(cap_deduct, 5)
            if status == "green":
                status = "warn"
    except Exception:
        pass

    # 3. 股指期货交割日（每月第3个周五）& 上交所ETF期权交割日（每月第4个周三）
    def _nth_weekday(year, month, wd, n):
        first = dt.date(year, month, 1)
        off = (wd - first.weekday()) % 7
        return first + dt.timedelta(days=off + 7 * (n - 1))

    if_deliv = _nth_weekday(d.year, d.month, 4, 3)
    opt_deliv = _nth_weekday(d.year, d.month, 2, 4)
    is_delivery_week = (abs((d - if_deliv).days) <= 2) or (abs((d - opt_deliv).days) <= 2)
    if 0 <= (if_deliv - d).days <= 2:
        events.append({"name": "期指交割", "days": (if_deliv - d).days, "level": "info", "tip": f"{(if_deliv - d).days}天后股指交割"})
    if 0 <= (opt_deliv - d).days <= 2:
        events.append({"name": "期权行权", "days": (opt_deliv - d).days, "level": "info", "tip": f"{(opt_deliv - d).days}天后ETF期权行权"})

    # 4. 重要国内政策会议窗 / 财报披露窗 / 季末与长假前
    m, day = d.month, d.day
    if m == 4:
        events.append({"name": "4月年报一季报窗口", "days": 0, "level": "red", "tip": "4月财报季(严防无业绩纯题材踩踏)"})
        cap_deduct = max(cap_deduct, 20)
        status = "red"
    elif (m == 1 and day >= 15) or (m == 8 and day >= 15) or (m == 10 and day >= 15):
        lbl_m = "年报预告" if m == 1 else ("中报" if m == 8 else "三季报")
        events.append({"name": f"{lbl_m}密集窗", "days": 0, "level": "warn", "tip": f"{lbl_m}披露窗防业绩雷"})
        cap_deduct = max(cap_deduct, 10)
        if status == "green":
            status = "warn"

    if (m == 3 and 1 <= day <= 12) or (m == 12 and 8 <= day <= 18) or ((m in (4, 7, 12)) and 22 <= day <= 30):
        cname = "两会政策窗" if m == 3 else ("中央经济工作会议窗" if (m == 12 and day <= 18) else "季度政治局会议窗")
        events.append({"name": cname, "days": 0, "level": "warn", "tip": f"{cname}(防博弈落地兑现)"})
        cap_deduct = max(cap_deduct, 10)
        if status == "green":
            status = "warn"

    if m in (3, 6, 9, 12) and day >= 26:
        events.append({"name": "季末结算", "days": 0, "level": "info", "tip": "季末资金回笼结算"})
    if (m == 1 and day >= 20) or (m == 9 and day >= 22) or (m == 4 and day >= 27):
        events.append({"name": "长假前避险窗", "days": 0, "level": "warn", "tip": "长假前避险兑现"})
        cap_deduct = max(cap_deduct, 15)
        if status == "green":
            status = "warn"

    if events:
        label = " / ".join(e["tip"] for e in events)
    else:
        label = "🟢 宏观事件真空期（无重磅利率/财报/长假扰动）"
    return {
        "status": status, "label": label, "events": events,
        "cap_deduct": cap_deduct, "is_delivery_week": is_delivery_week,
        "date": d.strftime("%Y-%m-%d"),
    }


def _fetch_qt_anchors():
    syms = "sh000001,sz399001,sh000300,sh000852,sz399006,hkHSTECH,usIXIC,usNVDA,usTSLA,usPGJ"
    r = engine._sess().get(f"https://qt.gtimg.cn/q={syms}", timeout=8)
    r.encoding = "gbk"
    out = {}
    for line in r.text.strip().splitlines():
        m = re.match(r'^v_([^=]+)="([^"]*)";?', line.strip())
        if not m:
            continue
        key = m.group(1)
        f = m.group(2).split("~")
        if len(f) < 38:
            continue
        price = _fnum(f[3])
        pre_close = _fnum(f[4])
        open_p = _fnum(f[5])
        hi = _fnum(f[33]) if len(f) > 34 else None
        lo = _fnum(f[34]) if len(f) > 34 else None
        pct = _fnum(f[32])
        open_pct = round((open_p - pre_close) / pre_close * 100.0, 2) if (open_p and pre_close) else pct
        vol = _fnum(f[36], 0.0)
        amt_wan = _fnum(f[37], 0.0)
        out[key] = {
            "symbol": key, "name": f[1], "code": f[2],
            "price": round(price, 2) if price is not None else None,
            "pre_close": round(pre_close, 2) if pre_close is not None else None,
            "open": round(open_p, 2) if open_p is not None else None,
            "high": round(hi, 2) if hi is not None else None,
            "low": round(lo, 2) if lo is not None else None,
            "open_pct": round(open_pct, 2) if open_pct is not None else None,
            "pct": round(pct, 2) if pct is not None else None,
            "vol": vol,
            "amount_yi": round(amt_wan / 10000.0, 1) if key.startswith(("sh", "sz")) else None,
        }
    return out


def _calc_index_chip_and_trend(df, qt_row=None, is_zz=False):
    """计算指数120日筹码获利盘比例、上下密集成交峰距离与均线/K线止跌客观状态"""
    if df is None or len(df) < 25:
        return {}
    sub = df.tail(120).copy().reset_index(drop=True)
    # to_numpy 在 CoW/新版 NumPy 下可能返回只读视图，后续要写入实时价需显式复制
    cl = sub["close"].to_numpy(dtype=float).copy()
    hi = sub["high"].to_numpy(dtype=float).copy()
    lo = sub["low"].to_numpy(dtype=float).copy()
    op = sub["open"].to_numpy(dtype=float).copy() if "open" in sub.columns else cl.copy()
    vl = sub["volume"].to_numpy(dtype=float).copy()

    live_p = (qt_row or {}).get("price")
    live_v = ((qt_row or {}).get("vol") or 0.0) * 100.0
    if live_p and live_p > 0:
        cl[-1] = float(live_p)
        if (qt_row or {}).get("open"):
            op[-1] = float(qt_row["open"])
        if (qt_row or {}).get("high"):
            hi[-1] = max(hi[-1], float(qt_row["high"]))
        if (qt_row or {}).get("low"):
            lo[-1] = min(lo[-1], float(qt_row["low"])) if lo[-1] > 0 else float(qt_row["low"])
        if live_v > 0:
            vl[-1] = live_v

    cur = float(cl[-1])
    p_lo, p_hi = float(np.min(lo)), float(np.max(hi))
    winner_pct, res_dist, sup_dist = None, None, None
    if p_hi > p_lo and float(np.sum(vl)) > 0:
        bins = 24
        edges = np.linspace(p_lo, p_hi, bins + 1)
        tp = (hi + lo + cl) / 3.0
        bvols = np.zeros(bins, dtype=float)
        idxs = np.clip(np.digitize(tp, edges) - 1, 0, bins - 1)
        for bi, v in zip(idxs, vl):
            bvols[bi] += max(v, 0.0)
        tot_v = float(np.sum(bvols))
        if tot_v > 0:
            mids = (edges[:-1] + edges[1:]) / 2.0
            winner_pct = round(float(bvols[mids <= cur * 1.005].sum() / tot_v * 100.0), 1)
            pk_thresh = float(np.percentile(bvols, 70))
            res_dists = [(mids[i] / cur - 1.0) * 100.0 for i in range(bins) if mids[i] > cur * 1.005 and bvols[i] >= pk_thresh and bvols[i] > 0]
            sup_dists = [(cur / mids[i] - 1.0) * 100.0 for i in range(bins) if mids[i] < cur * 0.995 and bvols[i] >= pk_thresh and bvols[i] > 0]
            res_dist = round(min(res_dists), 2) if res_dists else None
            sup_dist = round(min(sup_dists), 2) if sup_dists else None

    ma5 = float(np.mean(cl[-5:]))
    ma10 = float(np.mean(cl[-10:]))
    ma20 = float(np.mean(cl[-20:]))
    ma20_prev = float(np.mean(cl[-25:-5])) if len(cl) >= 25 else ma20
    ma20_slope = round((ma20 / ma20_prev - 1.0) * 100.0, 2) if ma20_prev > 0 else 0.0
    bias5 = round((cur / ma5 - 1.0) * 100.0, 2) if ma5 > 0 else 0.0
    ret3 = round((cur / float(cl[-4]) - 1.0) * 100.0, 2) if len(cl) >= 4 else 0.0
    ret5 = round((cur / float(cl[-6]) - 1.0) * 100.0, 2) if len(cl) >= 6 else 0.0
    prev_day_c = float(cl[-2]) if len(cl) >= 2 else cur
    pct1 = round((cur / prev_day_c - 1.0) * 100.0, 2) if prev_day_c > 0 else 0.0
    avg5_v = float(np.mean(vl[-6:-1])) if len(vl) >= 6 else float(np.mean(vl[-5:]))
    vr5 = round(float(vl[-1]) / avg5_v, 2) if avg5_v > 0 else 1.0

    ma10_prev = float(np.mean(cl[-11:-1])) if len(cl) >= 11 else ma10
    is_broken = bool(
        (cur < ma10 * 0.99 and ((vr5 >= 1.10 and pct1 <= -1.0) or float(cl[-2]) < ma10_prev * 0.99))
        or (cur < ma20 * 0.985)
    )
    is_uptrend = bool(cur >= ma10 * 0.995 and cur >= ma20 and ma20_slope >= -0.2)
    is_bear = bool(cur < ma20 and ma20_slope < 0)
    is_oversold_drop = bool((ret5 <= (-5.0 if is_zz else -3.5)) or (bias5 <= -3.0))

    # K 线止跌形态：长下影探底（下影 ≥ 实体1.2倍且收在前半）或 缩量止跌小阳/十字星
    rng = max(hi[-1] - lo[-1], 1e-6)
    lower_sh = min(op[-1], cur) - lo[-1]
    body = abs(cur - op[-1])
    long_shadow_stop = bool(lower_sh >= max(body * 1.2, rng * 0.35) and cur >= lo[-1] + rng * 0.45)
    shrink_stop = bool(vr5 <= 0.92 and pct1 >= -0.3)
    lower_shadow_ok = bool(long_shadow_stop or shrink_stop)

    return {
        "price": round(cur, 2), "winner_pct": winner_pct,
        "res_dist_pct": res_dist, "sup_dist_pct": sup_dist,
        "ma5": round(ma5, 2), "ma10": round(ma10, 2), "ma20": round(ma20, 2),
        "ma20_slope": ma20_slope, "bias5_pct": bias5, "ret3_pct": ret3, "ret5_pct": ret5,
        "pct1": pct1, "vr5": vr5,
        "is_uptrend": is_uptrend, "is_broken": is_broken, "is_bear": is_bear,
        "is_oversold_drop": is_oversold_drop, "lower_shadow_ok": lower_shadow_ok,
    }


def _index_structure_metrics(qt_map):
    """支柱1：指数5-8日基准 + 120日筹码获利盘与趋势结构（30分钟缓存日线，实时价格叠加）"""
    today_s = dt.date.today().strftime("%Y%m%d")
    ck_raw = f"idx_raw_{today_s}"
    raw_cache = _cache_get(ck_raw, 1800)
    if not raw_cache or "sh" not in raw_cache or "zz" not in raw_cache:
        raw_cache = {}
        try:
            def _tail(sym):
                df = ak.index_zh_daily_sina(symbol=sym)
                return df.tail(130).reset_index(drop=True)

            with ThreadPoolExecutor(max_workers=4) as ex:
                sh_df, sz_df, hs_df, zz_df = list(ex.map(_tail, ["sh000001", "sz399001", "sh000300", "sh000852"]))
            for k, df in (("sh", sh_df), ("sz", sz_df), ("hs", hs_df), ("zz", zz_df)):
                if df is not None and len(df):
                    d2 = df.copy()
                    d2["date"] = d2["date"].astype(str).str.slice(0, 10)
                    raw_cache[k] = d2[["date", "open", "high", "low", "close", "volume"]].to_dict(orient="records")
            _cache_set(ck_raw, raw_cache)
        except Exception:
            pass

    res = {
        "vol_ratio_5d": None, "style_diff_5d": None,
        "hs300_ret5": 0.0, "zz1000_ret5": 0.0,
        "hs300_ret8": 0.0, "zz1000_ret8": 0.0,
        "hs300_daily": {}, "zz1000_daily": {},
        "sh_struct": {}, "zz_struct": {}, "prev_mkt_amt_yi": None,
    }
    try:
        sh_df = pd.DataFrame(raw_cache.get("sh") or [])
        sz_df = pd.DataFrame(raw_cache.get("sz") or [])
        hs_df = pd.DataFrame(raw_cache.get("hs") or [])
        zz_df = pd.DataFrame(raw_cache.get("zz") or [])
        if len(sh_df) < 6 or len(sz_df) < 6 or len(hs_df) < 6 or len(zz_df) < 6:
            return res

        live_sh_vol = (qt_map.get("sh000001") or {}).get("vol", 0.0) * 100.0
        live_sz_vol = (qt_map.get("sz399001") or {}).get("vol", 0.0) * 100.0
        sh_hist = sh_df.iloc[:-1].tail(5) if len(sh_df) >= 6 else sh_df.tail(5)
        sz_hist = sz_df.iloc[:-1].tail(5) if len(sz_df) >= 6 else sz_df.tail(5)
        avg5_vol = float(sh_hist["volume"].mean() + sz_hist["volume"].mean())
        today_vol = (live_sh_vol + live_sz_vol) if (live_sh_vol > 0 and live_sz_vol > 0) else float(sh_df["volume"].iloc[-1] + sz_df["volume"].iloc[-1])
        if avg5_vol > 0:
            ratio = round(today_vol / avg5_vol, 2)
            if 0.2 <= ratio <= 5.0:
                res["vol_ratio_5d"] = ratio

        def _daily_pct_map(df):
            mp = {}
            d_sub = df.copy()
            d_sub["pct"] = d_sub["close"].pct_change() * 100.0
            for _, r in d_sub.tail(12).iterrows():
                ds = str(r.get("date") or "")[:10]
                pv = r.get("pct")
                if ds and pd.notna(pv):
                    mp[ds] = round(float(pv), 2)
            return mp

        hs_c = float((qt_map.get("sh000300") or {}).get("price") or hs_df["close"].iloc[-1])
        zz_c = float((qt_map.get("sh000852") or {}).get("price") or zz_df["close"].iloc[-1])
        hs_ret5 = (hs_c / float(hs_df["close"].iloc[-6]) - 1.0) * 100.0
        zz_ret5 = (zz_c / float(zz_df["close"].iloc[-6]) - 1.0) * 100.0
        res["hs300_ret5"] = round(hs_ret5, 2)
        res["zz1000_ret5"] = round(zz_ret5, 2)
        res["style_diff_5d"] = round(zz_ret5 - hs_ret5, 2)
        res["hs300_daily"] = _daily_pct_map(hs_df)
        res["zz1000_daily"] = _daily_pct_map(zz_df)
        if len(hs_df) >= 9 and len(zz_df) >= 9:
            res["hs300_ret8"] = round((hs_c / float(hs_df["close"].iloc[-9]) - 1.0) * 100.0, 2)
            res["zz1000_ret8"] = round((zz_c / float(zz_df["close"].iloc[-9]) - 1.0) * 100.0, 2)

        res["sh_struct"] = _calc_index_chip_and_trend(sh_df, qt_map.get("sh000001"), is_zz=False)
        res["zz_struct"] = _calc_index_chip_and_trend(zz_df, qt_map.get("sh000852"), is_zz=True)
    except Exception:
        pass
    _cache_set("idx_5d_" + today_s, {
        "vol_ratio_5d": res["vol_ratio_5d"], "style_diff_5d": res["style_diff_5d"],
        "hs300_ret5": res["hs300_ret5"], "zz1000_ret5": res["zz1000_ret5"],
        "hs300_ret8": res["hs300_ret8"], "zz1000_ret8": res["zz1000_ret8"],
        "hs300_daily": res["hs300_daily"], "zz1000_daily": res["zz1000_daily"],
    })
    return res


def _fetch_margin_metrics(cur_mkt_amt_yi):
    """支柱2：沪深两融官方数据（T-1），仅0.4s，6小时缓存"""
    today_s = dt.date.today().strftime("%Y%m%d")
    ck = f"margin_{today_s}"
    cached = _cache_get(ck, 21600)
    if cached is not None:
        return cached
    out = {"available": False, "date": "", "margin_bal_yi": None, "margin_buy_yi": None, "margin_chg1_yi": None, "margin_chg5_yi": None, "margin_buy_ratio": None}
    try:
        d15 = (dt.date.today() - dt.timedelta(days=18)).strftime("%Y%m%d")
        df_sh = ak.stock_margin_sse(start_date=d15, end_date=today_s)
        if df_sh is not None and len(df_sh) >= 2:
            df_sh = df_sh.sort_values("信用交易日期").reset_index(drop=True)
            t_day = str(df_sh["信用交易日期"].iloc[-1]).strip()
            sh_bal = float(df_sh["融资余额"].iloc[-1]) / 1e8
            sh_buy = float(df_sh["融资买入额"].iloc[-1]) / 1e8
            sh_chg1 = (float(df_sh["融资余额"].iloc[-1]) - float(df_sh["融资余额"].iloc[-2])) / 1e8
            sh_chg5 = (float(df_sh["融资余额"].iloc[-1]) - float(df_sh["融资余额"].iloc[max(0, len(df_sh) - 6)])) / 1e8

            sz_bal, sz_buy = 0.0, 0.0
            try:
                df_sz = ak.stock_margin_szse(date=t_day)
                if df_sz is not None and len(df_sz) > 0:
                    sz_bal = float(df_sz["融资余额"].iloc[-1])
                    sz_buy = float(df_sz["融资买入额"].iloc[-1])
            except Exception:
                pass
            if sz_bal <= 0 and len(df_sh) >= 2:
                t_prev = str(df_sh["信用交易日期"].iloc[-2]).strip()
                try:
                    df_sz = ak.stock_margin_szse(date=t_prev)
                    if df_sz is not None and len(df_sz) > 0:
                        sz_bal = float(df_sz["融资余额"].iloc[-1])
                        sz_buy = float(df_sz["融资买入额"].iloc[-1])
                except Exception:
                    pass

            tot_bal = round(sh_bal + sz_bal, 1)
            tot_buy = round(sh_buy + sz_buy, 1)
            scale = (tot_bal / sh_bal) if (sh_bal > 0 and sz_bal > 0) else 1.9
            chg1 = round(sh_chg1 * scale, 1)
            chg5 = round(sh_chg5 * scale, 1)
            ratio = round(tot_buy / cur_mkt_amt_yi * 100.0, 2) if (cur_mkt_amt_yi and cur_mkt_amt_yi > 3000) else None
            out = {
                "available": True, "date": f"{t_day[:4]}-{t_day[4:6]}-{t_day[6:8]}" if len(t_day) == 8 else t_day,
                "margin_bal_yi": tot_bal, "margin_buy_yi": tot_buy,
                "margin_chg1_yi": chg1, "margin_chg5_yi": chg5, "margin_buy_ratio": ratio,
            }
    except Exception:
        pass
    _cache_set(ck, out)
    return out


def _get_sse_atm_iv(date_str, ttl=600):
    ck = f"opt_iv_{date_str}"
    c = _cache_get(ck, ttl)
    if c is not None:
        return c
    iv = None
    try:
        df = ak.option_risk_indicator_sse(date=date_str)
        if df is not None and len(df) > 0 and "IMPLC_VOLATLTY" in df.columns:
            cid = df["CONTRACT_ID"].astype(str)
            sub = df[cid.str.startswith(("510300", "510050"))].copy()
            sub["dv"] = pd.to_numeric(sub["DELTA_VALUE"], errors="coerce").abs()
            sub["iv"] = pd.to_numeric(sub["IMPLC_VOLATLTY"], errors="coerce")
            atm = sub[(sub["dv"] >= 0.35) & (sub["dv"] <= 0.65) & (sub["iv"] > 0)]
            if len(atm) > 0:
                med = float(atm["iv"].median())
                iv = round(med * 100.0 if med < 2.0 else med, 2)
    except Exception:
        iv = None
    _cache_set(ck, iv)
    return iv


def _fetch_derivatives_metrics(qt_map, trade_date, is_delivery_week=False):
    """支柱3：上交所官方ATM期权IV + 新浪期指IM0/IF0实时基差"""
    out = {
        "atm_iv": None, "prev_iv": None, "iv_chg_1d": None,
        "iv_surging": False, "iv_peaked": False, "iv_low": False,
        "im_basis_pct": None, "im_basis_chg": None, "if_basis_pct": None,
        "is_delivery_week": is_delivery_week,
    }
    try:
        days = _prev_trade_days(trade_date, 4)
        cur_iv = None
        cur_idx = -1
        for i, ds in enumerate(days):
            v = _get_sse_atm_iv(ds, ttl=600 if i == 0 else 86400)
            if v is not None:
                cur_iv = v
                cur_idx = i
                break
        prev_iv = None
        if cur_idx >= 0:
            for j in range(cur_idx + 1, len(days)):
                pv = _get_sse_atm_iv(days[j], ttl=86400)
                if pv is not None:
                    prev_iv = pv
                    break
        if cur_iv is not None:
            out["atm_iv"] = cur_iv
            out["prev_iv"] = prev_iv
            if prev_iv is not None:
                chg = round(cur_iv - prev_iv, 2)
                out["iv_chg_1d"] = chg
                out["iv_surging"] = bool(chg >= 2.5 or cur_iv >= 26.0)
                out["iv_peaked"] = bool(prev_iv >= 22.0 and chg <= -1.0)
            else:
                out["iv_surging"] = bool(cur_iv >= 26.0)
            out["iv_low"] = bool(cur_iv <= 15.0)
    except Exception:
        pass

    try:
        r = engine._sess().get(
            "https://hq.sinajs.cn/list=nf_IM0,nf_IF0",
            headers={"Referer": "https://finance.sina.com.cn"}, timeout=5,
        )
        fut_mp = {}
        for line in r.text.strip().splitlines():
            m = re.match(r'^var hq_str_nf_(IM0|IF0)="([^"]*)";?', line.strip())
            if m:
                f = m.group(2).split(",")
                if len(f) > 14:
                    fut_mp[m.group(1)] = (_fnum(f[3]), _fnum(f[13]) or _fnum(f[14]))
        zz_p = (qt_map.get("sh000852") or {}).get("price")
        zz_pc = (qt_map.get("sh000852") or {}).get("pre_close")
        hs_p = (qt_map.get("sh000300") or {}).get("price")
        if "IM0" in fut_mp and fut_mp["IM0"][0] and zz_p:
            fp, f_prev = fut_mp["IM0"]
            cur_b = round((fp / zz_p - 1.0) * 100.0, 2)
            out["im_basis_pct"] = cur_b
            if f_prev and zz_pc:
                prev_b = (f_prev / zz_pc - 1.0) * 100.0
                out["im_basis_chg"] = round(cur_b - prev_b, 2)
        if "IF0" in fut_mp and fut_mp["IF0"][0] and hs_p:
            out["if_basis_pct"] = round((fut_mp["IF0"][0] / hs_p - 1.0) * 100.0, 2)
    except Exception:
        pass
    return out


def _fetch_etf_and_breadth():
    """支柱4：宽基ETF(510300/512100)实时量比托底 + 全市场涨跌家数"""
    etf_res = {"etf300_vr": None, "etf1000_vr": None, "etf_support_active": False}
    try:
        today_s = dt.date.today().strftime("%Y%m%d")
        ck_avg = f"etf_avg5_{today_s}"
        avg_mp = _cache_get(ck_avg, 43200)
        if avg_mp is None:
            avg_mp = {}
            def _one_etf(sym):
                df = ak.fund_etf_hist_sina(symbol=sym)
                if df is not None and len(df) >= 6:
                    return float(df["volume"].iloc[-6:-1].mean())
                return None
            with ThreadPoolExecutor(max_workers=2) as ex:
                v300, v1000 = list(ex.map(_one_etf, ["sh510300", "sh512100"]))
            if v300:
                avg_mp["sh510300"] = v300
            if v1000:
                avg_mp["sh512100"] = v1000
            _cache_set(ck_avg, avg_mp)

        r = engine._sess().get("https://qt.gtimg.cn/q=sh510300,sh512100", timeout=5)
        r.encoding = "gbk"
        for line in r.text.strip().splitlines():
            m = re.match(r'^v_(sh510300|sh512100)="([^"]*)";?', line.strip())
            if m:
                sym = m.group(1)
                f = m.group(2).split("~")
                if len(f) > 36:
                    v_shares = (_fnum(f[36], 0.0) or 0.0) * 100.0
                    avg5 = avg_mp.get(sym) or 0.0
                    if avg5 > 0 and v_shares > 0:
                        vr = round(v_shares / avg5, 2)
                        if sym == "sh510300":
                            etf_res["etf300_vr"] = vr
                        else:
                            etf_res["etf1000_vr"] = vr
    except Exception:
        pass

    breadth = _cache_get("legu_breadth", 180)
    if breadth is None:
        breadth = {"up_cnt": None, "dn_cnt": None, "flat_cnt": None, "activity_pct": None}
        try:
            df = ak.stock_market_activity_legu()
            if df is not None and len(df) > 0:
                mp = dict(zip(df["item"].astype(str), df["value"]))
                breadth = {
                    "up_cnt": int(_fnum(mp.get("上涨"), 0) or 0) if mp.get("上涨") is not None else None,
                    "dn_cnt": int(_fnum(mp.get("下跌"), 0) or 0) if mp.get("下跌") is not None else None,
                    "flat_cnt": int(_fnum(mp.get("平盘"), 0) or 0) if mp.get("平盘") is not None else None,
                    "activity_pct": round(float(str(mp.get("活跃度") or "0").replace("%", "").strip()), 1) if mp.get("活跃度") is not None else None,
                }
                _cache_set("legu_breadth", breadth)
        except Exception:
            pass
    return etf_res, breadth


def _fetch_macro_fx_bond():
    """支柱5：离岸人民币USDCNH实时汇率 + 中美10Y国债收益率"""
    out = {"usdcnh": None, "usdcnh_pct": None, "cn10y": None, "us10y": None, "us10y_chg5_bp": None}
    try:
        r = engine._sess().get(
            "https://hq.sinajs.cn/list=fx_susdcnh",
            headers={"Referer": "https://finance.sina.com.cn"}, timeout=5,
        )
        m = re.match(r'^var hq_str_fx_susdcnh="([^"]*)";?', r.text.strip())
        if m:
            f = m.group(1).split(",")
            px = _fnum(f[8]) if len(f) > 8 else _fnum(f[1])
            pre = _fnum(f[3]) or _fnum(f[5])
            pct = _fnum(f[10]) if len(f) > 10 else None
            if pct is None and px and pre and pre > 0:
                pct = round((px / pre - 1.0) * 100.0, 2)
            if px:
                out["usdcnh"] = round(px, 4)
            if pct is not None:
                out["usdcnh_pct"] = round(pct, 2)
    except Exception:
        pass

    try:
        today_s = dt.date.today().strftime("%Y%m%d")
        ck = f"bond_zh_us_{today_s}"
        b_cached = _cache_get(ck, 21600)
        if b_cached is None:
            b_cached = {}
            d20 = (dt.date.today() - dt.timedelta(days=25)).strftime("%Y%m%d")
            df = ak.bond_zh_us_yield_em(start_date=d20)
            if df is not None and len(df) > 0:
                df = df.sort_values("日期").reset_index(drop=True)
                cn_s = pd.to_numeric(df.get("中国国债收益率10年"), errors="coerce").dropna()
                us_s = pd.to_numeric(df.get("美国国债收益率10年"), errors="coerce").dropna()
                if len(cn_s) > 0:
                    b_cached["cn10y"] = round(float(cn_s.iloc[-1]), 2)
                if len(us_s) > 0:
                    b_cached["us10y"] = round(float(us_s.iloc[-1]), 2)
                    if len(us_s) >= 6:
                        b_cached["us10y_chg5_bp"] = round((float(us_s.iloc[-1]) - float(us_s.iloc[-6])) * 100.0, 1)
            _cache_set(ck, b_cached)
        out.update({k: v for k, v in b_cached.items() if v is not None})
    except Exception:
        pass
    return out


def _load_prev_macro_facts(trade_date):
    files = sorted(glob.glob(os.path.join(HIST_DIR, "macro_*.json")))
    prev_files = [f for f in files if os.path.basename(f) != f"macro_{trade_date}.json"]
    if prev_files:
        try:
            return json.load(open(prev_files[-1], "r", encoding="utf-8"))
        except Exception:
            pass
    # 冷启动回退：尝试从 themes_{prev}.json 里看昨日是否普跌冰点
    t_files = sorted(glob.glob(os.path.join(HIST_DIR, "themes_*.json")))
    t_prev = [f for f in t_files if os.path.basename(f) != f"themes_{trade_date}.json"]
    if t_prev:
        try:
            rows = json.load(open(t_prev[-1], "r", encoding="utf-8"))
            if rows:
                avg_b = sum((x.get("breadth_pct") or 50.0) for x in rows[:8]) / min(8, len(rows))
                return {"cold_div": avg_b < 40.0}
        except Exception:
            pass
    return {}


def _load_recent_macro_facts(trade_date, n=4):
    files = sorted(glob.glob(os.path.join(HIST_DIR, "macro_*.json")))
    prev_files = [f for f in files if os.path.basename(f) != f"macro_{trade_date}.json"]
    out = []
    for f in prev_files[-n:]:
        try:
            d = json.load(open(f, "r", encoding="utf-8"))
            if isinstance(d, dict):
                out.append(d)
        except Exception:
            pass
    return out


def _get_sina_concept_spot(refresh=False):
    if not refresh:
        c = _cache_get("sina_concept_spot", 60)
        if c is not None:
            return c
    rows = []
    try:
        df = ak.stock_sector_spot(indicator="概念")
        if df is not None and len(df) > 0:
            for _, row in df.iterrows():
                nm = str(row.get("板块") or "").strip()
                if not nm:
                    continue
                rows.append({
                    "name": nm,
                    "sina_label": str(row.get("label") or ""),
                    "pct": round(_fnum(row.get("涨跌幅"), 0.0), 2),
                    "amt_yi": round(_fnum(row.get("总成交额"), 0.0) / 1e8, 2),
                    "count": int(_fnum(row.get("公司家数"), 0) or 0),
                    "l_code": re.sub(r"^[a-z]{2}", "", str(row.get("股票代码") or "")),
                    "l_name": str(row.get("股票名称") or ""),
                })
    except Exception:
        rows = []
    if rows:
        _cache_set("sina_concept_spot", rows)
    return rows


def _save_macro_facts(trade_date, facts):
    p = os.path.join(HIST_DIR, f"macro_{trade_date}.json")
    try:
        json.dump(facts, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


def _pick_prev_strong_themes(trade_date, limit=3):
    prev_snaps = _load_theme_history(trade_date)
    if not prev_snaps:
        return []
    prev_snap = prev_snaps[-1] or []
    strong_tags = {"👑核心主线", "👑已确认主线", "🌱新芽主线", "👀D1观察池", "🔥强势候补"}
    cands = [
        it for it in prev_snap
        if not _INDEX_SUPPORT_PAT.search(str(it.get("name") or ""))
        and not it.get("is_cluster_dup")
        and ((it.get("tier_tag") in strong_tags) or it.get("attack_pass"))
    ]
    if not cands:
        cands = [
            it for it in prev_snap
            if not _INDEX_SUPPORT_PAT.search(str(it.get("name") or "")) and not it.get("is_cluster_dup")
        ]
        cands.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
    return cands[:limit]


def _fetch_relay_and_fan_metrics(trade_date, df_zt, total_amt_yi, zz1000_pct, hs300_pct,
                                 df_prev=None, spot_rows=None, prev_ths_live=None):
    """计算昨日连板晋级率、断板高标A杀率、昨强主线留存率、Top3板块成交额虹吸集中度"""
    today_zt_codes = set()
    if df_zt is not None and len(df_zt) > 0 and "代码" in df_zt.columns:
        for c in df_zt["代码"]:
            c6 = str(c or "").strip().zfill(6)
            if re.match(r"^\d{6}$", c6):
                today_zt_codes.add(c6)

    if df_prev is None:
        try:
            df_prev = ak.stock_zt_pool_previous_em(date=trade_date)
        except Exception:
            df_prev = None

    prev_rows = []
    if df_prev is not None and len(df_prev) > 0:
        for _, r in df_prev.iterrows():
            c = str(r.get("代码") or "").strip().zfill(6)
            if not re.match(r"^\d{6}$", c):
                continue
            pct_v = _fnum(r.get("涨跌幅"), 0.0)
            prev_lb = int(_fnum(r.get("昨日连板数"), 1) or 1)
            prev_rows.append({
                "code": c,
                "name": str(r.get("名称") or c),
                "pct": round(float(pct_v), 2),
                "prev_lb": prev_lb,
            })

    lb2 = [r for r in prev_rows if r["prev_lb"] >= 2]
    promoted, broken = [], []
    for r in lb2:
        zt_line = 19.5 if r["code"].startswith(("30", "68")) else 9.8
        if (r["code"] in today_zt_codes) or (r["pct"] >= zt_line):
            promoted.append(r)
        else:
            broken.append(r)

    akill = [r for r in broken if r["pct"] <= -5.0]
    steady = [r for r in broken if r["pct"] >= -2.0]
    promo_rate = round(len(promoted) / len(lb2) * 100.0, 1) if lb2 else None
    akill_rate = round(len(akill) / len(broken) * 100.0, 1) if broken else (0.0 if lb2 else None)
    all_prev_akill_rate = round(sum(1 for r in prev_rows if r["pct"] <= -5.0) / len(prev_rows) * 100.0, 1) if prev_rows else None
    akill_samples = [f"{r['name']}({r['pct']:+.1f}%)" for r in sorted(akill, key=lambda x: x["pct"])[:3]]

    if (akill_rate is not None and akill_rate >= 40.0 and len(akill) >= 2) or (all_prev_akill_rate is not None and all_prev_akill_rate >= 22.0):
        broken_label, broken_color = "🔴核按钮A杀", "red"
    elif broken and len(steady) >= len(broken) * 0.5 and (akill_rate or 0.0) <= 20.0:
        broken_label, broken_color = "🟢良性换手", "green"
    else:
        broken_label, broken_color = "🟡分化震荡", "yellow"

    # 昨强主线留存率
    spot_rows = spot_rows if spot_rows is not None else _get_sina_concept_spot(refresh=False)
    spot_by_name = {x["name"]: x for x in spot_rows if x.get("name")}
    prev_top3 = _pick_prev_strong_themes(trade_date, limit=3)
    prev_ths_live = prev_ths_live or {}
    retain_cnt = 0
    retain_total = 0
    prev_top3_items = []
    for it in prev_top3:
        nm = str(it.get("name") or "")
        ths_nm = it.get("ths_name") or nm
        tl = prev_ths_live.get(ths_nm) or prev_ths_live.get(nm) or {}
        tpct = tl.get("pct")
        if tpct is None:
            clean = re.sub(r"概念|股|板块|Ⅱ|Ⅰ", "", nm).strip()
            sp = spot_by_name.get(nm) or next((v for k, v in spot_by_name.items() if clean and (clean in k or k in clean)), {})
            tpct = sp.get("pct")
        is_lg = bool(_BLUECHIP_STYLE_PAT.search(nm))
        bench = hs300_pct if is_lg else zz1000_pct
        kept = bool(tpct is not None and tpct > 0.0 and (bench is None or (tpct - bench) >= -0.2))
        if tpct is not None:
            retain_total += 1
            if kept:
                retain_cnt += 1
        prev_top3_items.append({"name": nm, "today_pct": round(float(tpct), 2) if tpct is not None else None, "kept": kept})
    retain_rate = round(retain_cnt / retain_total * 100.0, 1) if retain_total > 0 else None

    # Top3 板块成交额虹吸集中度
    clean_spots = [
        x for x in spot_rows
        if x.get("amt_yi", 0) > 0 and not _is_theme_noise(x["name"]) and not _INDEX_SUPPORT_PAT.search(x["name"])
    ]
    top12_by_pct = sorted(clean_spots, key=lambda x: x.get("pct", -99.0), reverse=True)[:12]
    top3_siphon = sorted(top12_by_pct, key=lambda x: x.get("amt_yi", 0.0), reverse=True)[:3]
    top3_amt_yi = round(sum(x.get("amt_yi", 0.0) for x in top3_siphon), 1)
    top3_amt_share_pct = round(top3_amt_yi / max(float(total_amt_yi or 0.0), 1.0) * 100.0, 1) if total_amt_yi else None
    top3_names = [x["name"] for x in top3_siphon]

    recent_facts = _load_recent_macro_facts(trade_date, 4)
    hist_shares = [float(x["top3_amt_share_pct"]) for x in recent_facts if x.get("top3_amt_share_pct") is not None]
    prev_share_avg = round(sum(hist_shares) / len(hist_shares), 1) if hist_shares else None
    siphon_delta = round(top3_amt_share_pct - prev_share_avg, 1) if (top3_amt_share_pct is not None and prev_share_avg is not None) else None

    if top3_amt_share_pct is None:
        siphon_label, is_dispersed = "➖虹吸待测", False
    elif siphon_delta is not None:
        if siphon_delta >= 1.5 or top3_amt_share_pct >= 18.0:
            siphon_label, is_dispersed = "🔥集中虹吸", False
        elif siphon_delta <= -1.5 or top3_amt_share_pct < 10.0:
            siphon_label, is_dispersed = "🌪分散轮动", True
        else:
            siphon_label, is_dispersed = "⚖均衡维持", False
    else:
        if top3_amt_share_pct >= 16.0:
            siphon_label, is_dispersed = "🔥集中虹吸", False
        elif top3_amt_share_pct < 10.0:
            siphon_label, is_dispersed = "🌪分散轮动", True
        else:
            siphon_label, is_dispersed = "⚖均衡维持", False

    return {
        "prev_lb2_cnt": len(lb2),
        "promo_cnt": len(promoted),
        "promo_rate": promo_rate,
        "broken_cnt": len(broken),
        "akill_cnt": len(akill),
        "steady_cnt": len(steady),
        "akill_rate": akill_rate,
        "all_prev_akill_rate": all_prev_akill_rate,
        "akill_samples": akill_samples,
        "broken_label": broken_label,
        "broken_color": broken_color,
        "retain_cnt": retain_cnt,
        "retain_total": retain_total,
        "retain_rate": retain_rate,
        "prev_top3_items": prev_top3_items,
        "top3_amt_yi": top3_amt_yi,
        "top3_amt_share_pct": top3_amt_share_pct,
        "prev_share_avg": prev_share_avg,
        "siphon_delta": siphon_delta,
        "siphon_label": siphon_label,
        "is_dispersed": is_dispersed,
        "top3_names": top3_names,
    }


def evaluate_macro_regime(
    total_amt_yi, vol_ratio_5d, style_diff_1d, style_diff_5d,
    sent, zt_pool_stats, sh_struct, zz_struct, margin, deriv, etf_res, breadth,
    fx_bond, cal, overseas, prev_facts=None, relay=None
):
    """纯硬数据6档大盘判断引擎 + 宏观硬降仓 + 下游主线联动策略"""
    zt = int(sent.get("zt") or 0)
    zb_rate = float(sent.get("zb_rate") or 0.0)
    dt_cnt = int(sent.get("dt") or 0)
    max_lb = int(sent.get("max_lb") or 0)
    prev_avg = float(sent.get("prev_avg_pct") if sent.get("prev_avg_pct") is not None else (sent.get("prev_avg") or 0.0))
    first_ratio = float(zt_pool_stats.get("first_board_ratio") or 0.0)
    up_cnt = breadth.get("up_cnt")

    vr = float(vol_ratio_5d) if vol_ratio_5d is not None else 1.0
    sh_win = sh_struct.get("winner_pct")
    zz_win = zz_struct.get("winner_pct")
    win_ref = zz_win if zz_win is not None else sh_win
    res_dist = zz_struct.get("res_dist_pct") if zz_struct.get("res_dist_pct") is not None else sh_struct.get("res_dist_pct")
    sup_dist = zz_struct.get("sup_dist_pct") if zz_struct.get("sup_dist_pct") is not None else sh_struct.get("sup_dist_pct")

    sh_broken = bool(sh_struct.get("is_broken"))
    zz_broken = bool(zz_struct.get("is_broken"))
    is_broken = bool(zz_broken or (sh_broken and (zz_struct.get("pct1") or 0) < 0))
    is_bear = bool(zz_struct.get("is_bear") and sh_struct.get("is_bear"))
    is_uptrend = bool(zz_struct.get("is_uptrend") or sh_struct.get("is_uptrend"))
    is_oversold_drop = bool(sh_struct.get("is_oversold_drop") or zz_struct.get("is_oversold_drop"))
    vol_stagnant_drop = bool((vr >= 1.10) and ((zz_struct.get("pct1") or 0.0) <= -1.2 or (sh_struct.get("pct1") or 0.0) <= -1.0))

    m_ratio = margin.get("margin_buy_ratio")
    m_chg5 = margin.get("margin_chg5_yi")
    lev_hot = bool(m_ratio is not None and m_ratio >= 10.0)
    lev_div = bool((m_chg5 is not None and m_chg5 <= -80.0) and ((zz_struct.get("ret5_pct") or 0.0) >= 1.0))

    bad_breadth = bool(up_cnt is not None and up_cnt < 1000)
    lose_alarm = bool((dt_cnt >= 20) or (zb_rate >= 38.0 and prev_avg <= -1.0))
    crowded = bool((win_ref is not None and win_ref >= 82.0) or lev_hot or lev_div)

    # 统计超跌与右侧止跌硬证据（7/10月连跌绝不接飞刀）
    prev_dt = (prev_facts or {}).get("dt_cnt")
    prev_up = (prev_facts or {}).get("up_cnt")
    prev_ice = bool((prev_up is not None and prev_up < 1000) or (prev_dt is not None and prev_dt >= 15) or (prev_facts or {}).get("cold_div"))
    near_sup = bool(sup_dist is not None and sup_dist <= 1.8)
    oversold_premise = bool(is_oversold_drop or (win_ref is not None and win_ref <= 25.0) or near_sup or prev_ice)

    stop_signals = []
    if prev_dt is not None and prev_dt >= 15 and dt_cnt <= max(8, prev_dt // 2):
        stop_signals.append(f"跌停收敛({prev_dt}→{dt_cnt})")
    if zz_struct.get("lower_shadow_ok") or sh_struct.get("lower_shadow_ok"):
        stop_signals.append("下影/缩量企稳")
    if deriv.get("iv_peaked"):
        stop_signals.append(f"IV冲高钝化({deriv.get('iv_chg_1d'):+.1f}%)")
    if (not deriv.get("is_delivery_week")) and deriv.get("im_basis_chg") is not None and deriv["im_basis_chg"] >= 0.40:
        stop_signals.append(f"IM基差收敛({deriv['im_basis_chg']:+.2f}%)")
    if etf_res.get("etf_support_active"):
        stop_signals.append("宽基ETF放量托底")

    # 统计电风扇与高标断板反馈硬信号
    relay = relay or {}
    promo_rate = relay.get("promo_rate")
    akill_rate = relay.get("akill_rate")
    akill_cnt = int(relay.get("akill_cnt") or 0)
    all_prev_akill = relay.get("all_prev_akill_rate")
    retain_rate = relay.get("retain_rate")
    is_dispersed = bool(relay.get("is_dispersed"))

    akill_heavy = bool(
        (akill_rate is not None and akill_rate >= 40.0 and akill_cnt >= 2)
        or (all_prev_akill is not None and all_prev_akill >= 22.0)
    )
    height_suppressed = bool(
        (max_lb <= 3 and first_ratio >= 0.78)
        or (promo_rate is not None and promo_rate <= 25.0 and max_lb <= 4)
    )
    fan_rotate_bad = bool(
        (retain_rate is not None and retain_rate <= 34.0)
        or is_dispersed
        or (promo_rate is not None and promo_rate <= 20.0)
    )
    is_quant_fan = bool((akill_heavy or height_suppressed) and prev_avg <= 0.5 and fan_rotate_bad)

    reasons = []
    if crowded and (is_broken or vol_stagnant_drop or lose_alarm):
        regime_key, cycle_stage, cycle_color = "crowded_break", "高拥挤破位", "red"
        base_cap = 10
        if win_ref is not None and win_ref >= 82.0:
            reasons.append(f"筹码获利盘{win_ref}%")
        if lev_hot:
            reasons.append(f"融资买入占比{m_ratio}%")
        if lev_div:
            reasons.append(f"融资5日净流出{m_chg5:.0f}亿")
        if is_broken:
            reasons.append("指数有效破MA10/20")
        if lose_alarm:
            reasons.append(f"跌停{dt_cnt}/炸板{zb_rate}%")
    elif (bad_breadth or zt < 30 or (is_bear and is_oversold_drop)) and (len(stop_signals) < 2 or deriv.get("iv_surging") or dt_cnt >= 15):
        regime_key, cycle_stage, cycle_color = "panic_left", "左侧杀跌冰点", "red"
        base_cap = 10
        if bad_breadth:
            reasons.append(f"仅{up_cnt}家上涨")
        if zt < 30:
            reasons.append(f"涨停仅{zt}家")
        if dt_cnt >= 15:
            reasons.append(f"跌停{dt_cnt}家未收口")
        if deriv.get("iv_surging"):
            reasons.append(f"期权IV飙升({deriv.get('atm_iv')}%)")
        reasons.append("禁接飞刀，等止跌收口")
    elif oversold_premise and len(stop_signals) >= 2 and not deriv.get("iv_surging"):
        regime_key, cycle_stage, cycle_color = "oversold_turn", "超跌出清止跌", "green"
        base_cap = 20 if is_bear else 40
        reasons.extend(stop_signals[:3])
        if is_bear:
            reasons.append("均线仍偏空限2成反抽")
    elif (zt >= 85 or (up_cnt is not None and up_cnt >= 3800)) and (vr < 0.98 or (max_lb <= 4 and first_ratio >= 0.80)):
        regime_key, cycle_stage, cycle_color = "shrink_climax", "缩量普涨高潮", "yellow"
        base_cap = 30
        if vr < 0.98:
            reasons.append(f"5日量比仅{vr:.2f}x缩量")
        reasons.append(f"涨停{zt}家(首板占{int(first_ratio*100)}%/高{max_lb}板)")
        reasons.append("次日防分化，禁追高")
    elif res_dist is not None and 0 < res_dist <= 2.0 and vr < 0.90:
        regime_key, cycle_stage, cycle_color = "res_stall", "压力位缩量僵持", "yellow"
        base_cap = 30
        reasons.append(f"距上方压力峰仅+{res_dist:.1f}%")
        reasons.append(f"5日量比{vr:.2f}x增量不足")
    elif is_uptrend and vr >= 1.05 and (win_ref is None or win_ref < 85.0) and dt_cnt < 12 and zb_rate < 30.0 and prev_avg >= 1.0:
        regime_key, cycle_stage, cycle_color = "vol_breakout", "放量突破主升", "green"
        base_cap = 70
        reasons.append(f"站稳均线·5日放量{vr:.2f}x")
        reasons.append(f"昨涨停溢价{prev_avg:+.1f}%·炸板{zb_rate}%")
    elif is_quant_fan:
        regime_key, cycle_stage, cycle_color = "quant_fan", "🌪量化电风扇期", "red"
        base_cap = 10
        if akill_heavy:
            reasons.append(f"断板A杀{akill_cnt}/{relay.get('broken_cnt',0)}({akill_rate if akill_rate is not None else all_prev_akill}%)")
        else:
            reasons.append(f"最高{max_lb}板·首板占{int(first_ratio*100)}%")
        if retain_rate is not None:
            reasons.append(f"昨强留存仅{retain_rate}%")
        elif is_dispersed:
            reasons.append(f"Top3虹吸仅{relay.get('top3_amt_share_pct')}%")
        reasons.append(f"昨涨停溢价{prev_avg:+.1f}%·降频空仓禁追首日")
    else:
        regime_key, cycle_stage, cycle_color = "range_rotate", "存量震荡轮动", "yellow"
        base_cap = 40
        reasons.append(f"成交{total_amt_yi:.0f}亿(5日{vr:.2f}x)")
        reasons.append(f"跌停{dt_cnt}·炸板{zb_rate}%")

    # 宏观与流动性硬降仓扣减
    deductions = []
    final_cap = base_cap
    if cal.get("cap_deduct", 0) > 0:
        final_cap -= int(cal["cap_deduct"])
        deductions.append(f"事件窗-{cal['cap_deduct']}%")

    cnh_pct = fx_bond.get("usdcnh_pct")
    hk_pct = next((x.get("pct") for x in overseas if x.get("symbol") == "hkHSTECH"), None)
    ix_pct = next((x.get("pct") for x in overseas if x.get("symbol") == "usIXIC"), None)
    pgj_pct = next((x.get("pct") for x in overseas if x.get("symbol") == "usPGJ"), None)
    ext_bad = bool((cnh_pct is not None and cnh_pct >= 0.45) or (hk_pct is not None and hk_pct <= -2.0) or (ix_pct is not None and ix_pct <= -2.0) or (pgj_pct is not None and pgj_pct <= -3.0))
    if ext_bad:
        final_cap -= 15
        if cnh_pct is not None and cnh_pct >= 0.45:
            deductions.append(f"汇率急贬+{cnh_pct:.2f}%(-15%)")
        else:
            deductions.append("外围/恒科重挫(-15%)")

    if total_amt_yi > 0 and total_amt_yi < 10000:
        if final_cap > 30:
            final_cap = 30
        deductions.append("成交<1万亿枯水封顶3成")

    final_cap = max(0, min(80, int(final_cap)))
    if final_cap <= 10:
        pos_s = "空仓 / ≤1成防守"
    elif final_cap <= 20:
        pos_s = "≤2成短线试错"
    elif final_cap <= 30:
        pos_s = "2–3成控仓（禁追高）"
    elif final_cap <= 45:
        pos_s = "3–4成结构低吸"
    elif final_cap <= 60:
        pos_s = "4–6成顺势主线"
    else:
        pos_s = "5–7成积极主升"
    position_advice = f"{pos_s}" + (f"（{' · '.join(deductions)}）" if deductions else "")

    # 下游模块②主线联动策略契约
    if total_amt_yi < 10000:
        water_tier = "dry"
    elif total_amt_yi < 14000:
        water_tier = "mid"
    elif total_amt_yi <= 22000:
        water_tier = "healthy"
    else:
        water_tier = "surge"

    if regime_key == "quant_fan":
        max_core_slots, attack_min, excess_min, amt_floor_yi = 1, 64.0, 0.65, (200.0 if water_tier == "dry" else 350.0)
        link_tip = f"🌪量化电风扇期(上限{final_cap//10}成) → 降频防守，最多1席已确认主线，首日热点全入D1观察池"
    elif water_tier == "dry" or regime_key in ("crowded_break", "panic_left"):
        max_core_slots, attack_min, excess_min, amt_floor_yi = 1, 62.0, 0.60, (200.0 if water_tier == "dry" else 350.0)
        link_tip = f"{cycle_stage}(上限{final_cap//10}成) → 核心主线收紧至1席，严控追高"
    elif water_tier == "mid" or regime_key in ("shrink_climax", "res_stall"):
        max_core_slots, attack_min, excess_min, amt_floor_yi = 2, 55.0, 0.35, 350.0
        link_tip = f"{cycle_stage}(上限{final_cap//10}成) → 核心主线限2席，防分化兑现"
    else:
        max_core_slots, attack_min, excess_min, amt_floor_yi = 3, 55.0, 0.35, 350.0
        link_tip = f"{cycle_stage}(上限{final_cap//10}成) → 开放3席核心主线"

    return {
        "regime_key": regime_key,
        "cycle_stage": cycle_stage,
        "cycle_color": cycle_color,
        "base_pos_cap": base_cap,
        "final_pos_cap": final_cap,
        "position_advice": position_advice,
        "verdict_reasons": reasons[:4],
        "deductions": deductions,
        "stop_signals": stop_signals,
        "theme_policy": {
            "water_tier": water_tier,
            "max_core_slots": max_core_slots,
            "attack_min": attack_min,
            "excess_min": excess_min,
            "amt_floor_yi": amt_floor_yi,
            "forbid_d1_chase": bool(regime_key in ("quant_fan", "crowded_break", "panic_left")),
            "link_tip": link_tip,
        },
    }


def macro_overview(refresh=False):
    if not refresh:
        c = _cache_get("macro_overview", 60)
        if c is not None:
            return c
    qt_map = _fetch_qt_anchors()
    sh = qt_map.get("sh000001") or {}
    sz = qt_map.get("sz399001") or {}
    hs300 = qt_map.get("sh000300") or {}
    zz1000 = qt_map.get("sh000852") or {}
    cyb = qt_map.get("sz399006") or {}

    total_amt_yi = round((sh.get("amount_yi") or 0.0) + (sz.get("amount_yi") or 0.0), 1)
    cal = liquidity_event_window()
    trade_date = _latest_trade_date()

    # 并发拉取 5 组硬数据 + 情绪 + 涨停结构 + 电风扇/断板接力反馈
    def _safe_zt_stats():
        try:
            df = ak.stock_zt_pool_em(date=trade_date)
            if df is not None and len(df) > 0:
                lbs = pd.to_numeric(df["连板数"], errors="coerce").fillna(1)
                tot = len(df)
                first_b = int((lbs == 1).sum())
                return {"zt_pool_cnt": tot, "first_board_cnt": first_b, "first_board_ratio": round(first_b / tot, 3)}, df
        except Exception:
            pass
        return {"zt_pool_cnt": 0, "first_board_cnt": 0, "first_board_ratio": 0.0}, None

    def _safe_prev_zt():
        try:
            return ak.stock_zt_pool_previous_em(date=trade_date)
        except Exception:
            return None

    def _safe_prev_top3_ths():
        out = {}
        try:
            prev_top3 = _pick_prev_strong_themes(trade_date, limit=3)
            ths_list = [x.get("ths_name") or x.get("name") for x in prev_top3 if (x.get("ths_name") or x.get("name"))]
            if ths_list:
                with ThreadPoolExecutor(max_workers=3) as pex:
                    for tnm, raw_d in zip(ths_list, pex.map(engine.ths_board_live, ths_list)):
                        if raw_d:
                            out[tnm] = _parse_ths_live(raw_d)
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=9) as ex:
        f_idx = ex.submit(_index_structure_metrics, qt_map)
        f_mar = ex.submit(_fetch_margin_metrics, total_amt_yi)
        f_drv = ex.submit(_fetch_derivatives_metrics, qt_map, trade_date, cal["is_delivery_week"])
        f_etf = ex.submit(_fetch_etf_and_breadth)
        f_fxb = ex.submit(_fetch_macro_fx_bond)
        f_snt = ex.submit(lambda: engine.market_sentiment_a() or {})
        f_ztp = ex.submit(_safe_zt_stats)
        f_pzt = ex.submit(_safe_prev_zt)
        f_spt = ex.submit(_get_sina_concept_spot, refresh)
        f_pt3 = ex.submit(_safe_prev_top3_ths)
        idx_st = f_idx.result()
        margin = f_mar.result()
        deriv = f_drv.result()
        etf_res, breadth = f_etf.result()
        fx_bond = f_fxb.result()
        sent = f_snt.result()
        zt_pool_stats, df_zt_today = f_ztp.result()
        df_prev_zt = f_pzt.result()
        spot_rows = f_spt.result()
        prev_ths_live = f_pt3.result()

    # 若 ETF 放量 ≥ 1.8x 且指数收下影或跌幅收窄/翻红，判定真实托底承接
    sh_s = idx_st.get("sh_struct") or {}
    zz_s = idx_st.get("zz_struct") or {}
    e300_vr = etf_res.get("etf300_vr") or 0.0
    e1000_vr = etf_res.get("etf1000_vr") or 0.0
    if (e300_vr >= 1.8 and (sh_s.get("lower_shadow_ok") or (sh.get("pct") or -9) >= -0.3)) or (
        e1000_vr >= 1.8 and (zz_s.get("lower_shadow_ok") or (zz1000.get("pct") or -9) >= -0.3)
    ):
        etf_res["etf_support_active"] = True

    style_diff_1d = round(zz1000["pct"] - hs300["pct"], 2) if (zz1000.get("pct") is not None and hs300.get("pct") is not None) else None
    diff_ref = idx_st.get("style_diff_5d") if idx_st.get("style_diff_5d") is not None else style_diff_1d
    if diff_ref is None:
        style_label, style_color = "风格待确认", "gray"
    elif diff_ref >= 1.0 or (style_diff_1d is not None and style_diff_1d >= 0.8):
        style_label, style_color = "小盘题材占优（利好游资接力）", "green"
    elif diff_ref <= -1.0 or (style_diff_1d is not None and style_diff_1d <= -0.8):
        style_label, style_color = "权重蓝筹占优（防题材抽血）", "red"
    else:
        style_label, style_color = "大小盘均衡", "yellow"

    indices = [x for x in (sh, sz, cyb, hs300, zz1000) if x]
    overseas = [qt_map[k] for k in ("hkHSTECH", "usIXIC", "usNVDA", "usTSLA", "usPGJ") if qt_map.get(k)]
    prev_facts = _load_prev_macro_facts(trade_date)
    relay = _fetch_relay_and_fan_metrics(
        trade_date, df_zt_today, total_amt_yi, zz1000.get("pct"), hs300.get("pct"),
        df_prev=df_prev_zt, spot_rows=spot_rows, prev_ths_live=prev_ths_live,
    )

    verdict = evaluate_macro_regime(
        total_amt_yi, idx_st.get("vol_ratio_5d"), style_diff_1d, idx_st.get("style_diff_5d"),
        sent, zt_pool_stats, sh_s, zz_s, margin, deriv, etf_res, breadth, fx_bond, cal, overseas,
        prev_facts=prev_facts, relay=relay,
    )

    _save_macro_facts(trade_date, {
        "trade_date": trade_date,
        "dt_cnt": int(sent.get("dt") or 0),
        "zt_cnt": int(sent.get("zt") or 0),
        "up_cnt": breadth.get("up_cnt"),
        "atm_iv": deriv.get("atm_iv"),
        "im_basis_pct": deriv.get("im_basis_pct"),
        "total_amt_yi": total_amt_yi,
        "top3_amt_share_pct": relay.get("top3_amt_share_pct"),
        "promo_rate": relay.get("promo_rate"),
        "akill_rate": relay.get("akill_rate"),
        "retain_rate": relay.get("retain_rate"),
    })

    res = {
        "indices": indices,
        "overseas": overseas,
        "total_amt_yi": total_amt_yi,
        "vol_ratio_5d": idx_st.get("vol_ratio_5d"),
        "style_diff_1d": style_diff_1d,
        "style_diff_5d": idx_st.get("style_diff_5d"),
        "style_label": style_label,
        "style_color": style_color,
        "sentiment": sent,
        "zt_pool_stats": zt_pool_stats,
        "relay_feedback": relay,
        "index_structure": {"sh": sh_s, "zz1000": zz_s},
        "margin": margin,
        "derivatives": deriv,
        "etf_support": etf_res,
        "breadth": breadth,
        "fx_bond": fx_bond,
        "calendar": cal,
        "regime_key": verdict["regime_key"],
        "cycle_stage": verdict["cycle_stage"],
        "cycle_color": verdict["cycle_color"],
        "base_pos_cap": verdict["base_pos_cap"],
        "final_pos_cap": verdict["final_pos_cap"],
        "position_advice": verdict["position_advice"],
        "verdict_reasons": verdict["verdict_reasons"],
        "deductions": verdict["deductions"],
        "stop_signals": verdict["stop_signals"],
        "theme_policy": verdict["theme_policy"],
        "updated_at": dt.datetime.now().strftime("%H:%M:%S"),
    }
    _cache_set("macro_overview", res)
    return res


# ==================== Layer 2: 主线板块、资金监控与龙虎榜三榜 ====================

def _fetch_lhb_recent(trade_date):
    prev_days = _prev_trade_days(trade_date, 4)
    start_d = prev_days[-1]
    df = ak.stock_lhb_detail_em(start_date=start_d, end_date=trade_date)
    if df is None or len(df) == 0:
        return pd.DataFrame(), trade_date
    df = df.copy()
    df["上榜日str"] = df["上榜日"].astype(str).str[:10]
    latest_day = df["上榜日str"].max()
    return df, latest_day


def _build_lhb_panels(df_lhb, latest_day):
    if df_lhb is None or len(df_lhb) == 0:
        return [], [], [], {}
    # 全市场个股近期3日汇总映射（用于主线候选和板块汇总）
    lhb_map = {}
    for _, row in df_lhb.iterrows():
        c = str(row.get("代码") or "").zfill(6)
        if not re.match(r"^\d{6}$", c):
            continue
        net = _fnum(row.get("龙虎榜净买额"), 0.0)
        desc = str(row.get("解读") or "")
        reason = str(row.get("上榜原因") or "")
        dstr = str(row.get("上榜日str") or "")
        cur = lhb_map.get(c)
        if cur is None or dstr > cur["date"] or (dstr == cur["date"] and abs(net) > abs(cur["net"])):
            lhb_map[c] = {
                "code": c,
                "name": str(row.get("名称") or c),
                "date": dstr,
                "net": net,
                "net_wan": round(net / 1e4, 1),
                "buy": _fnum(row.get("龙虎榜买入额"), 0.0),
                "sell": _fnum(row.get("龙虎榜卖出额"), 0.0),
                "mkt_amt": _fnum(row.get("市场总成交额"), 0.0),
                "pct": round(_fnum(row.get("涨跌幅"), 0.0), 2),
                "desc": desc,
                "reason": reason,
            }

    # 当日（最新龙虎榜日）去重后划分三榜
    day_df = df_lhb[df_lhb["上榜日str"] == latest_day].copy()
    if len(day_df) == 0:
        day_df = df_lhb.copy()
    day_df["abs_net"] = day_df["龙虎榜净买额"].apply(lambda x: abs(_fnum(x, 0.0)))
    day_df = day_df.sort_values("abs_net", ascending=False).drop_duplicates(subset=["代码"])

    res_list, hot_list, warn_list = [], [], []
    for _, row in day_df.iterrows():
        c = str(row.get("代码") or "").zfill(6)
        net = _fnum(row.get("龙虎榜净买额"), 0.0)
        buy = _fnum(row.get("龙虎榜买入额"), 0.0)
        mkt_amt = _fnum(row.get("市场总成交额"), 0.0)
        desc = str(row.get("解读") or "")
        item = {
            "code": c,
            "name": str(row.get("名称") or c),
            "date": str(row.get("上榜日str") or ""),
            "pct": round(_fnum(row.get("涨跌幅"), 0.0), 2),
            "net_wan": round(net / 1e4, 1),
            "buy_ratio": round(buy / mkt_amt * 100.0, 1) if mkt_amt > 0 else None,
            "desc": desc,
            "reason": str(row.get("上榜原因") or "")[:36],
        }
        has_inst_buy = ("机构买入" in desc) and net > 0
        has_inst_sell = "机构卖出" in desc
        if has_inst_buy:
            res_list.append(item)
        elif net > 0:
            hot_list.append(item)
        if net < 0 or (has_inst_sell and net <= 5e6):
            warn_list.append(item)

    res_list.sort(key=lambda x: x["net_wan"], reverse=True)
    hot_list.sort(key=lambda x: x["net_wan"], reverse=True)
    warn_list.sort(key=lambda x: x["net_wan"])
    return res_list[:15], hot_list[:15], warn_list[:15], lhb_map


def _load_theme_history(trade_date):
    files = sorted(glob.glob(os.path.join(HIST_DIR, "themes_*.json")))
    prev_files = [f for f in files if os.path.basename(f) != f"themes_{trade_date}.json"]
    recent = []
    for f in prev_files[-4:]:
        try:
            recent.append(json.load(open(f, "r", encoding="utf-8")))
        except Exception:
            pass
    return recent


def _save_theme_snapshot(trade_date, rows):
    p = os.path.join(HIST_DIR, f"themes_{trade_date}.json")
    try:
        json.dump(rows[:60], open(p, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


_NOISE_PAT = re.compile(
    r"重仓|融资融券|转融券|沪股通|深股通|MSCI|AH股|含H股|含B股|HS300|上证\d|中证\d|深证\d|"
    r"创业板综|标准普尔|标普|富时罗素|百元股|高价股|低价股|破净|破发|昨日|连板|证金|基金|保险|社保|"
    r"QFII|信托|央企|国企改革|ST股|退市|特区|高股息|漂亮100|中特估|出海50|专精特新|创投|"
    r"新股|次新|微盘|小盘|中盘|大盘|股权激励|回购|增持|举牌|"
    r"解禁|股权转让|并购重组|雄安|海南|新疆|西藏|成渝|粤港澳|长三角|京津冀|振兴|送转|摘帽|壳资源|业绩预增|预盈预增|超跌|反弹|活跃股|百亿|千亿|"
    r"广东板块|浙江板块|江苏板块|北京板块|上海板块|深圳特区|四川板块|福建板块|山东板块|湖北板块|湖南板块|安徽板块|西部大开发"
)


def _is_theme_noise(name):
    return bool(engine.is_tech(name) or _NOISE_PAT.search(str(name or "")))


def _load_stock_concepts_cache():
    p = os.path.join(CACHE_DIR, "stock_concepts_map.json")
    if os.path.exists(p):
        try:
            data = json.load(open(p, "r", encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_stock_concepts_cache(mp):
    p = os.path.join(CACHE_DIR, "stock_concepts_map.json")
    try:
        json.dump(mp, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


_THS_SYNONYMS = {
    "量子通信": "量子科技", "核能核电": "核电", "人脑工程": "脑机接口", "装配建筑": "装配式建筑",
    "新能源车": "新能源汽车", "风能": "风电", "水产养殖": "农业种植", "海洋经济": "海工装备",
    "新零售": "统一大市场", "算力概念": "东数西算(算力)", "国产软件": "国产操作系统",
}

_INDEX_SUPPORT_PAT = re.compile(r"^(证券|券商|银行|保险|多元金融|中字头)")
_BLUECHIP_STYLE_PAT = re.compile(
    r"^(证券|券商|银行|保险|多元金融|中字头|白酒|煤炭|石油|电力|公用事业|航运|港口|高速|高速公路|建筑装饰|家电|家用电器|电信运营|运营商|黄金)"
)

_SUPER_THEMES = [
    ("华为生态", re.compile(r"华为|鸿蒙|昇腾|海思|欧拉|鲲鹏|星闪|盘古")),
    ("AI与算力", re.compile(r"人工智能|算力|东数西算|液冷|CPO|AIDC|大模型|DeepSeek|AI|语料|智能体|光模块|铜缆")),
    ("机器人与智造", re.compile(r"机器人|减速器|人形|传感器|工业母机|高端装备|机器视觉|PEEK")),
    ("军工与航天", re.compile(r"军工|航天|大飞机|卫星|低空|无人机|航母|军民融合|成飞|飞行汽车")),
    ("半导体与芯片", re.compile(r"半导体|芯片|光刻|存储|封装|PCB|消费电子|OLED|苹果|果指数|MLCC")),
    ("信创与网安", re.compile(r"信创|网络安全|国产软件|国产操作系统|数据安全|数据要素|时空大数据|量子|云计算|数字经济")),
    ("新能源与储能", re.compile(r"储能|光伏|风电|风能|锂电|固态电池|新能源|氢能源|充电桩|核电|核能|特高压|电力|特斯拉|无人驾驶|智能驾驶")),
    ("大消费与零售", re.compile(r"白酒|零售|跨境电商|食品|饮料|家电|免税|旅游|预制菜|猪肉|医美|宠物|谷子|酒店|饮食")),
    ("医药与生物", re.compile(r"医药|创新药|医疗|脑机|人脑|基因|合成生物|减肥药|疫苗|中药|维生素")),
    ("周期与资源", re.compile(r"黄金|稀土|有色|金属|铜|煤炭|化工|石油|钢铁|建材|建筑|航运")),
]


def _get_super_theme(name):
    s = str(name or "")
    for st, pat in _SUPER_THEMES:
        if pat.search(s):
            return st
    return s


# 大垃圾桶概念防蹭标签规则：超宽泛概念池必须有「细分产业链标签」或「对口主营行业」背书，
# 否则（尤其是地产/银行/农林/商贸等跨界蹭标签股）一律剥离，退回其真实主营行业
_NON_TECH_CROSS_IND_PAT = re.compile(
    r"房地产|地产|银行|保险|煤炭|食品|饮料|白酒|酿酒|农业|养殖|种植|纺织|服装|商贸|零售|旅游|酒店|餐饮|水泥|造纸|家居|装修|物业"
)
_JUNK_BUCKET_RULES = {
    "机器人概念": (
        re.compile(r"人形机器人|减速器|丝杠|伺服|传感器|工业母机|机器视觉|PEEK|谐波|灵巧手|执行器|自动化"),
        re.compile(r"机械|设备|汽车|电机|仪表|电气|电子|工控|金属制品|通用|专用|零部件"),
    ),
    "人工智能": (
        re.compile(r"算力|大模型|DeepSeek|东数西算|液冷|CPO|AIDC|光模块|智能体|语料|数据要素|国产软件|云计算|芯片|半导体"),
        re.compile(r"软件|计算机|通信|电子|半导体|互联网|传媒|IT|信息"),
    ),
    "AI应用": (
        re.compile(r"大模型|DeepSeek|智能体|语料|国产软件|云计算|算力|传媒|游戏|影视"),
        re.compile(r"软件|计算机|互联网|传媒|游戏|影视|通信|信息"),
    ),
    "华为概念": (
        re.compile(r"鸿蒙|昇腾|海思|欧拉|鲲鹏|星闪|盘古|算力|信创|半导体|芯片|光模块|汽车电子"),
        re.compile(r"软件|计算机|通信|电子|半导体|汽车|设备|电气|信息"),
    ),
    "新能源汽车": (
        re.compile(r"锂电|固态电池|充电桩|一体压铸|热管理|汽车电子|智能驾驶|无人驾驶|电机|电控|IGBT"),
        re.compile(r"汽车|电池|电机|电气|化学|金属|电子|机械|零部件"),
    ),
    "低空经济": (
        re.compile(r"飞行汽车|eVTOL|无人机|航空发动机|航电|北斗|通航|空管|军工"),
        re.compile(r"航空|航天|国防|军工|机械|设备|电子|通信|汽车|交运"),
    ),
    "通用航空": (
        re.compile(r"飞行汽车|eVTOL|无人机|航空发动机|航电|北斗|空管|大飞机|军工"),
        re.compile(r"航空|航天|国防|军工|机械|设备|交运|机场"),
    ),
    "芯片概念": (
        re.compile(r"半导体|光刻|存储|封装|封测|晶圆|EDA|第三代半导体|碳化硅|GPU|算力"),
        re.compile(r"半导体|电子|芯片|元件|光学|通信|计算机|仪器"),
    ),
}


def _passes_junk_bucket(cname, all_names, industry=""):
    """校验个股是否配得上某个大垃圾桶概念：需具备细分产业链标签或对口主营行业，禁止跨界蹭标签"""
    rule = _JUNK_BUCKET_RULES.get(cname)
    if not rule:
        return True
    sub_pat, ind_pat = rule
    other_txt = " ".join(n for n in (all_names or []) if n and n != cname)
    if sub_pat.search(other_txt):
        return True
    ind = str(industry or "").strip()
    if ind:
        if _NON_TECH_CROSS_IND_PAT.search(ind):
            return False
        if ind_pat.search(ind):
            return True
        return False
    # 无行业字段且无任何细分标签背书时，不采信纯大垃圾桶单标签
    return False


def _filter_junk_bucket_concepts(raw_list, industry=""):
    if not raw_list:
        return []
    all_names = [cn for cn, _ in raw_list] + [rw for _, rw in raw_list]
    return [(cn, rw) for (cn, rw) in raw_list if _passes_junk_bucket(cn, all_names, industry=industry)]


def _batch_stock_concepts(codes, ctx):
    """并发批量获取个股真实核心概念（本地缓存3天），返回 {code: [(canon_name, raw_name), ...]}"""
    now = time.time()
    ttl = 3 * 86400
    cache = _load_stock_concepts_cache()
    need = []
    for c in codes:
        ent = cache.get(c)
        if not ent or (now - ent.get("ts", 0) > ttl):
            need.append(c)

    def _fetch_one(c):
        try:
            df = ak.stock_hot_keyword_em(symbol=engine.sina_sym(c).upper())
            if df is None or len(df) == 0:
                return c, []
            raw_list = []
            for _, r in df.iterrows():
                nm = str(r.get("概念名称") or "").strip()
                if nm and not _is_theme_noise(nm):
                    raw_list.append(nm)
                if len(raw_list) >= 8:
                    break
            return c, raw_list
        except Exception:
            return c, []

    if need:
        with ThreadPoolExecutor(max_workers=10) as ex:
            for c, raw_list in ex.map(_fetch_one, need):
                cache[c] = {"ts": now, "raw": raw_list}
        _save_stock_concepts_cache(cache)

    out = {}
    for c in codes:
        raw_list = (cache.get(c) or {}).get("raw") or []
        mapped = []
        seen = set()
        for nm in raw_list:
            alias = _THS_SYNONYMS.get(nm, nm)
            ths_n = engine.map_ths(ctx, alias) or engine.map_ths(ctx, nm) or alias
            if ths_n not in seen:
                seen.add(ths_n)
                mapped.append((ths_n, nm))
            if len(mapped) >= 4:
                break
        out[c] = mapped
    return out


def _seal_time_weight(ft, zha):
    """封板时间质量权重：10:00前早盘半小时进攻1.25，10:30前1.1，盘中1.0，13:30后尾盘偷袭0.55"""
    s = str(ft or "").replace(":", "").zfill(6)
    is_e30 = (s <= "100000") and ((zha or 0) <= 1)
    if s <= "103000" and (zha or 0) <= 1:
        return (1.25 if is_e30 else 1.15), True, False, is_e30
    if s > "133000":
        return 0.55, False, True, False
    return 1.0, False, False, False


def _save_early30_snap(trade_date, boards_info, slot="latest", zz1000_pct=0.0, hs300_pct=0.0, overwrite=True):
    """落盘早盘半小时结构化快照（支持 snap_0945 / snap_1000 / latest），不覆盖已有固定时间槽"""
    p = os.path.join(HIST_DIR, f"early30_{trade_date}.json")
    data = {"trade_date": trade_date}
    if os.path.exists(p):
        try:
            old = json.load(open(p, "r", encoding="utf-8"))
            if isinstance(old, dict):
                if "trade_date" in old or "latest" in old or "snap_0945" in old or "snap_1000" in old:
                    data = old
                else:
                    data["latest"] = {"ts": "", "zz1000_pct": 0.0, "hs300_pct": 0.0, "boards": old}
        except Exception:
            pass
    if not overwrite and slot in data and isinstance(data.get(slot), dict) and data[slot].get("boards"):
        return data
    data["trade_date"] = trade_date
    data[slot] = {
        "ts": dt.datetime.now().strftime("%H:%M:%S"),
        "zz1000_pct": round(float(zz1000_pct or 0.0), 2),
        "hs300_pct": round(float(hs300_pct or 0.0), 2),
        "boards": boards_info or {},
    }
    try:
        json.dump(data, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return data


def _load_early30_snap(trade_date):
    """读取早盘半小时快照（兼容旧扁平结构），返回标准结构含 snap_1000 / snap_0945 / latest"""
    p = os.path.join(HIST_DIR, f"early30_{trade_date}.json")
    if os.path.exists(p):
        try:
            raw = json.load(open(p, "r", encoding="utf-8"))
            if isinstance(raw, dict):
                if any(k in raw for k in ("trade_date", "snap_0945", "snap_1000", "latest")):
                    return raw
                return {"trade_date": trade_date, "latest": {"ts": "", "zz1000_pct": 0.0, "hs300_pct": 0.0, "boards": raw}}
        except Exception:
            pass
    return {}


def capture_early30_snapshot(slot="auto"):
    """采集早盘半小时(09:45/10:00)全市场与核心概念板块真实涨幅快照并落盘"""
    trade_date = _latest_trade_date()
    now_hm = dt.datetime.now().hour * 60 + dt.datetime.now().minute
    if slot == "auto":
        if (9 * 60 + 45) <= now_hm < (10 * 60):
            slot = "snap_0945"
        elif (10 * 60) <= now_hm <= (10 * 60 + 10):
            slot = "snap_1000"
        else:
            slot = "latest"
    existing = _load_early30_snap(trade_date)
    if slot in ("snap_0945", "snap_1000") and (existing.get(slot) or {}).get("boards"):
        return existing

    macro_now = macro_overview(refresh=True) or {}
    idx_map = {x["symbol"]: x for x in (macro_now.get("indices") or []) if x.get("symbol")}
    zz1000_pct = float((idx_map.get("sh000852") or {}).get("pct") or 0.0)
    hs300_pct = float((idx_map.get("sh000300") or {}).get("pct") or 0.0)

    ctx = engine.Ctx(refresh=False)
    engine._load_ths_map(ctx)
    ths_set = set(engine.ths_names(ctx))

    targets = set()
    try:
        df_zt = ak.stock_zt_pool_em(date=trade_date)
        if df_zt is not None and len(df_zt) > 0:
            zt_codes = [str(r.get("代码") or "").zfill(6) for _, r in df_zt.iterrows() if re.match(r"^\d{6}$", str(r.get("代码") or "").zfill(6))]
            sc_map = _batch_stock_concepts(zt_codes[:60], ctx)
            for cmap in sc_map.values():
                for cname, _ in cmap[:2]:
                    if cname in ths_set:
                        targets.add(cname)
    except Exception:
        pass

    try:
        df_spot = ak.stock_sector_spot(indicator="概念")
        if df_spot is not None and len(df_spot) > 0:
            rows = []
            for _, row in df_spot.iterrows():
                nm = str(row.get("板块") or "").strip()
                if nm and not _is_theme_noise(nm):
                    rows.append((nm, float(_fnum(row.get("涨跌幅"), 0.0) or 0.0)))
            rows.sort(key=lambda x: x[1], reverse=True)
            for nm, _ in rows[:20]:
                m = nm if nm in ths_set else engine.map_ths(ctx, _THS_SYNONYMS.get(nm, nm))
                if m:
                    targets.add(m)
    except Exception:
        pass

    tlist = sorted(targets)[:35]
    boards = {}
    if tlist:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for tname, res_d in zip(tlist, ex.map(engine.ths_board_live, tlist)):
                tl = _parse_ths_live(res_d)
                if tl.get("pct") is not None:
                    boards[tname] = {
                        "pct": tl["pct"],
                        "amt_yi": tl.get("amt_yi"),
                        "breadth_pct": tl.get("breadth_pct"),
                    }
    if boards:
        overwrite = slot == "latest"
        res = _save_early30_snap(trade_date, boards, slot=slot, zz1000_pct=zz1000_pct, hs300_pct=hs300_pct, overwrite=overwrite)
        if slot != "latest":
            _save_early30_snap(trade_date, boards, slot="latest", zz1000_pct=zz1000_pct, hs300_pct=hs300_pct, overwrite=True)
        return res
    return existing


def _sina_node_top_by_amount(node, limit=15):
    """拉取新浪板块按成交额排名的成分股（含流通市值nmc/亿与成交额/亿，当日内存+磁盘缓存）"""
    if not node:
        return []
    today_s = dt.date.today().strftime("%Y%m%d")
    ck = f"sina_top_amt_{today_s}_{node}"
    cached = _cache_get(ck, 43200)
    if cached is not None:
        return cached
    cache_dir = os.path.join(CACHE_DIR, "sina_nodes")
    os.makedirs(cache_dir, exist_ok=True)
    fp = os.path.join(cache_dir, f"{today_s}_{re.sub(r'[^a-zA-Z0-9_-]', '_', node)}.json")
    if os.path.exists(fp):
        try:
            data = json.load(open(fp, "r", encoding="utf-8"))
            if isinstance(data, list):
                _cache_set(ck, data)
                return data
        except Exception:
            pass
    out = []
    try:
        r = engine._sess().get(
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
            params={"page": "1", "num": str(limit), "sort": "amount", "asc": "0", "node": node},
            timeout=6,
        )
        raw = r.json() if r.status_code == 200 else []
        for it in (raw or []):
            c = str(it.get("code") or "").strip()
            nm = str(it.get("name") or c).strip()
            if not re.match(r"^(00|30|60|68)\d{4}$", c) or ("ST" in nm.upper()) or ("退" in nm):
                continue
            nmc_wan = _fnum(it.get("nmc"), None)
            nmc_yi = round(nmc_wan / 1e4, 1) if (nmc_wan and nmc_wan > 0) else None
            amt_yuan = _fnum(it.get("amount"), 0.0) or 0.0
            amt_yi = round(amt_yuan / 1e8, 2)
            trade = _fnum(it.get("trade"), None)
            out.append({"code": c, "name": nm, "nmc_yi": nmc_yi, "amt_yi": amt_yi, "price": trade})
    except Exception:
        out = []
    if out:
        try:
            json.dump(out, open(fp, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        _cache_set(ck, out)
    return out


def _check_theme_anchors(top_cands, ctx, hs300_ret5, total_mkt_yi, sina_finder=None):
    """无偏核验前14候选主线的真实核心中军（优先按Sina成交额排序选80~3000亿真中军，消除涨幅前6幸存者偏差）"""
    cand_sina_peers = {}
    sina_nodes = {}
    for b in top_cands:
        sf = sina_finder(b["name"]) if sina_finder else {}
        node = sf.get("sina_label") if isinstance(sf, dict) else None
        if node:
            sina_nodes[b["name"]] = node

    uniq_nodes = sorted(set(sina_nodes.values()))
    node_map = {}
    if uniq_nodes:
        with ThreadPoolExecutor(max_workers=min(8, len(uniq_nodes))) as ex:
            for nd, rows in zip(uniq_nodes, ex.map(_sina_node_top_by_amount, uniq_nodes)):
                node_map[nd] = rows

    fallback_codes = set()
    cand_fb_codes = {}
    for b in top_cands:
        nd = sina_nodes.get(b["name"])
        srows = node_map.get(nd) or []
        if srows:
            cand_sina_peers[b["name"]] = srows
        else:
            pc = []
            if b.get("ths_name"):
                for p in (engine.ths_concept_top_peers(ctx, b["ths_name"]) or [])[:8]:
                    c = str(p.get("代码") or "")
                    if re.match(r"^(00|30|60|68)\d{4}$", c):
                        pc.append(c)
                        fallback_codes.add(c)
            for ld in sorted(b.get("leaders") or [], key=lambda x: x.get("amt_yi", 0), reverse=True)[:4]:
                c = ld["code"]
                if c not in pc:
                    pc.append(c)
                    fallback_codes.add(c)
            cand_fb_codes[b["name"]] = pc

    fb_quotes = engine.em_quotes_batch(list(fallback_codes)) if fallback_codes else {}

    # 统计每只候选股出现在多少个不同 super_theme 中，并用真实东财核心概念校验剔除新浪脏分类（如山金国际冒充新能源车）
    cand_pool_codes = set()
    code_supers = {}
    for b in top_cands:
        nm = b["name"]
        st = b.get("super_theme") or _get_super_theme(nm)
        rows = cand_sina_peers.get(nm) or []
        codes_here = [x["code"] for x in rows] if rows else (cand_fb_codes.get(nm) or [])
        for c in codes_here[:6]:
            cand_pool_codes.add(c)
        for c in codes_here:
            code_supers.setdefault(c, set()).add(st)

    stock_concepts_map = _batch_stock_concepts(sorted(cand_pool_codes), ctx) if cand_pool_codes else {}

    def _is_concept_pure(code, tname, st):
        real_c = [cn for cn, _ in (stock_concepts_map.get(code) or [])]
        if not real_c:
            return True
        t_head = re.sub(r"概念|股|板块", "", tname)[:2]
        for cn in real_c:
            if cn == tname or _get_super_theme(cn) == st or (t_head and t_head in cn):
                return True
        return False

    def _purity_w(c):
        n = len(code_supers.get(c) or ())
        return 1.0 if n <= 1 else (0.55 if n == 2 else 0.35)

    top2_by_theme = {}
    anchor_codes = set()
    for b in top_cands:
        nm = b["name"]
        st = b.get("super_theme") or _get_super_theme(nm)
        if nm in cand_sina_peers:
            srows = cand_sina_peers[nm]
            mid_large = [x for x in srows if x.get("nmc_yi") is not None and 80.0 <= x["nmc_yi"] <= 3000.0]
            base_pool = mid_large or [x for x in srows if x.get("nmc_yi") is None or x["nmc_yi"] <= 3000.0] or srows
            pure_pool = [x for x in base_pool if _is_concept_pure(x["code"], nm, st)]
            pool = pure_pool or base_pool
            ranked = sorted(
                pool,
                key=lambda x: ((max(x.get("amt_yi") or 0.5, 0.5) * _purity_w(x["code"])), x.get("nmc_yi") or 0.0),
                reverse=True,
            )
            top2 = [
                (x["code"], {"name": x["name"], "price": x.get("price")}, x.get("nmc_yi"), x.get("amt_yi") or 0.0)
                for x in ranked[:2]
            ]
        else:
            cands_q = []
            for c in cand_fb_codes.get(nm) or []:
                q = fb_quotes.get(c)
                if not q or not q.get("price"):
                    continue
                amt = q.get("amount_yi") or 0.0
                to = q.get("turnover") or 0.0
                fcap = round(amt / (to / 100.0), 1) if to > 0.05 else None
                cands_q.append((c, q, fcap, amt))
            if not cands_q:
                continue
            mid_large = [x for x in cands_q if x[2] is not None and 80.0 <= x[2] <= 3000.0]
            base_pool = mid_large or [x for x in cands_q if x[2] is None or x[2] <= 3000.0] or cands_q
            pure_pool = [x for x in base_pool if _is_concept_pure(x[0], nm, st)]
            pool = pure_pool or base_pool
            ranked = sorted(
                pool,
                key=lambda x: ((max(x[3] or 0.5, 0.5) * _purity_w(x[0])), x[2] or 0.0),
                reverse=True,
            )
            top2 = ranked[:2]
        if top2:
            top2_by_theme[nm] = top2
            for item in top2:
                anchor_codes.add(item[0])

    if not anchor_codes:
        return {}

    start_d = (dt.date.today() - dt.timedelta(days=25)).strftime("%Y%m%d")
    end_d = dt.date.today().strftime("%Y%m%d")

    def _get_d(c):
        try:
            return engine.daily(ctx, c, start_d, end_d)
        except Exception:
            return None

    dailies = {}
    with ThreadPoolExecutor(max_workers=min(10, len(anchor_codes))) as ex:
        for c, df in zip(list(anchor_codes), ex.map(_get_d, list(anchor_codes))):
            if df is not None and len(df) >= 6:
                dailies[c] = df

    excess_req = 4.0 if total_mkt_yi < 11000 else 6.0
    out = {}
    used_anchor_super = {}
    for b in top_cands:
        tname = b["name"]
        st = b.get("super_theme") or _get_super_theme(tname)
        cands_2 = top2_by_theme.get(tname) or []
        evals = []
        for c, q, fcap, amt in cands_2:
            df = dailies.get(c)
            if df is None:
                continue
            cl = df["close"].to_numpy(dtype=float)
            ma5 = float(np.mean(cl[-5:]))
            last_c = float(q.get("price") or cl[-1])
            base_c = float(cl[-6]) if len(cl) >= 6 else float(cl[0])
            ret5 = round((last_c / base_c - 1.0) * 100.0, 1) if base_c > 0 else 0.0
            ex5 = round(ret5 - hs300_ret5, 1)
            above_ma5 = last_c >= ma5 * 0.985
            stable = bool(above_ma5 and (ex5 >= excess_req or ret5 >= 8.0))
            nm = q.get("name") or c
            evals.append({
                "code": c, "name": nm, "cap": fcap, "amt": amt or 0.0,
                "ret5": ret5, "ex5": ex5, "above_ma5": above_ma5, "stable": stable,
            })
        if not evals:
            continue
        evals.sort(
            key=lambda x: (
                1 if used_anchor_super.get(x["code"]) in (None, st) else 0,
                1 if x["stable"] else 0,
                1 if x["above_ma5"] else 0,
                x["amt"] * _purity_w(x["code"]),
                x["ex5"],
            ),
            reverse=True,
        )
        best = evals[0]
        used_anchor_super[best["code"]] = st
        cap_s = f"{int(best['cap'])}亿" if best["cap"] else ""
        if best["stable"]:
            lbl = f"🛡中军企稳 {best['name']}({best['ret5']:+.1f}%)"
        elif best["above_ma5"]:
            lbl = f"➖中军震荡 {best['name']}({best['ret5']:+.1f}%)"
        else:
            lbl = f"⚠中军偏弱 {best['name']}({best['ret5']:+.1f}%)"
        out[tname] = {
            "anchor_code": best["code"], "anchor_name": best["name"], "anchor_cap_yi": best["cap"],
            "anchor_ret5": best["ret5"], "anchor_excess5": best["ex5"],
            "anchor_above_ma5": best["above_ma5"], "anchor_stable": best["stable"],
            "anchor_label": lbl, "anchor_tip": f"{best['name']}({cap_s}) 5日{best['ret5']:+.1f}% 跑赢沪深300 {best['ex5']:+.1f}%",
        }
    return out


def _fetch_board_kline_metrics(top_cands, trade_date, ths_live_map, hs300_daily, zz1000_daily, hs300_pct, zz1000_pct, early30_boards=None):
    """获取候选板块同花顺5~8日真实K线（含OHLC/成交额），计算跑赢天数、高开低走兑现与3日放量延续"""
    trade_iso = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}"
    hs_d = dict(hs300_daily or {})
    zz_d = dict(zz1000_daily or {})
    if hs300_pct is not None:
        hs_d[trade_iso] = round(float(hs300_pct), 2)
    if zz1000_pct is not None:
        zz_d[trade_iso] = round(float(zz1000_pct), 2)

    early30_boards = early30_boards or {}
    cache_dir = os.path.join(CACHE_DIR, "ths_hist")
    os.makedirs(cache_dir, exist_ok=True)
    start_d = (dt.datetime.strptime(trade_date, "%Y%m%d").date() - dt.timedelta(days=25)).strftime("%Y%m%d")

    def _one(b):
        ths_nm = b.get("ths_name")
        if not ths_nm:
            return b["name"], {}
        safe_nm = re.sub(r"[^\w\u4e00-\u9fff-]", "_", ths_nm)
        fp = os.path.join(cache_dir, f"v2_{trade_date}_{safe_nm}.json")
        rows = None
        if os.path.exists(fp):
            try:
                rows = json.load(open(fp, "r", encoding="utf-8"))
            except Exception:
                rows = None
        if not rows:
            try:
                df = ak.stock_board_concept_index_ths(symbol=ths_nm, start_date=start_d, end_date=trade_date)
                if df is not None and len(df) > 0:
                    df = df.copy()
                    df["d_str"] = df["日期"].astype(str).str.slice(0, 10)
                    df = df.sort_values("d_str").tail(14)
                    rows = []
                    for _, r in df.iterrows():
                        if r.get("收盘价") is None:
                            continue
                        cl = float(r["收盘价"])
                        rows.append({
                            "date": str(r["d_str"]),
                            "open": float(r["开盘价"]) if r.get("开盘价") is not None else cl,
                            "high": float(r["最高价"]) if r.get("最高价") is not None else cl,
                            "low": float(r["最低价"]) if r.get("最低价") is not None else cl,
                            "close": cl,
                            "amt_yi": round(float(r["成交额"]) / 1e8, 2) if r.get("成交额") is not None else 0.0,
                        })
                    if rows:
                        json.dump(rows, open(fp, "w", encoding="utf-8"), ensure_ascii=False)
            except Exception:
                rows = None
        if not rows:
            return b["name"], {}

        tl = ths_live_map.get(ths_nm) or {}
        tl_pct = tl.get("pct")
        tl_amt_yi = tl.get("amt_yi")
        pts = [dict(x) for x in rows]
        if tl_pct is not None:
            if pts[-1]["date"] != trade_iso:
                prev_cl = pts[-1]["close"]
                est_cl = round(prev_cl * (1.0 + float(tl_pct) / 100.0), 4)
                pts.append({
                    "date": trade_iso, "open": prev_cl, "high": max(prev_cl, est_cl),
                    "low": min(prev_cl, est_cl), "close": est_cl,
                    "amt_yi": float(tl_amt_yi or 0.0), "live_pct": float(tl_pct),
                })
            else:
                pts[-1]["live_pct"] = float(tl_pct)
                if tl_amt_yi:
                    pts[-1]["amt_yi"] = float(tl_amt_yi)

        for i in range(len(pts)):
            p = pts[i]
            prev_c = pts[i - 1]["close"] if i > 0 and pts[i - 1].get("close", 0) > 0 else None
            if "live_pct" in p:
                ret_p = round(p["live_pct"], 2)
            elif prev_c:
                ret_p = round((p["close"] / prev_c - 1.0) * 100.0, 2)
            else:
                ret_p = None
            p["ret_pct"] = ret_p
            op = p.get("open") or p["close"]
            hi = p.get("high") or p["close"]
            lo = p.get("low") or p["close"]
            cl = p["close"]
            open_pct = round((op / prev_c - 1.0) * 100.0, 2) if prev_c else 0.0
            body_drop = round((cl - op) / prev_c * 100.0, 2) if prev_c else 0.0
            close_pos = (cl - lo) / max(hi - lo, 1e-6)
            p["is_fade_bar"] = bool(
                (open_pct >= 0.8 and body_drop <= -1.2)
                or (ret_p is not None and ret_p <= -1.5 and close_pos <= 0.30)
            )

        tail8 = pts[-8:]
        ret5 = round((pts[-1]["close"] / pts[-6]["close"] - 1.0) * 100.0, 1) if len(pts) >= 6 and pts[-6]["close"] > 0 else None
        base8_idx = max(0, len(pts) - 9)
        ret8 = round((pts[-1]["close"] / pts[base8_idx]["close"] - 1.0) * 100.0, 1) if len(pts) >= 3 and pts[base8_idx]["close"] > 0 else None

        out_hs = 0
        out_zz = 0
        up_8d = 0
        for p in tail8:
            rp = p.get("ret_pct")
            if rp is None:
                continue
            if rp >= 1.0:
                up_8d += 1
            ds = p["date"]
            bh = hs_d.get(ds)
            bz = zz_d.get(ds)
            if rp > 0 and (bh is None or rp >= bh + 0.5):
                out_hs += 1
            if rp > 0 and (bz is None or rp >= bz + 0.5):
                out_zz += 1

        prev2 = pts[-3:-1] if len(pts) >= 3 else pts[:-1]
        div_2d = any((x.get("ret_pct") is not None and x["ret_pct"] <= -0.8) or x.get("is_fade_bar") for x in prev2)
        e30_info = early30_boards.get(ths_nm) or early30_boards.get(b["name"]) or {}
        e30_pct = e30_info.get("pct")
        today_pct = pts[-1].get("ret_pct")
        today_fade = bool(
            (e30_pct is not None and e30_pct >= 1.2 and today_pct is not None and (today_pct - float(e30_pct)) <= -1.5)
            or bool(pts[-1].get("is_fade_bar"))
            or (today_pct is not None and today_pct <= -1.2)
        )
        amts = [float(x.get("amt_yi") or 0.0) for x in pts if (x.get("amt_yi") or 0.0) > 0]
        amt_ratio_3d = None
        if len(amts) >= 4:
            rec2 = sum(amts[-2:]) / 2.0
            base3 = sum(amts[-5:-2]) / len(amts[-5:-2])
            if base3 > 0:
                amt_ratio_3d = round(rec2 / base3, 2)
        prev1_ret = pts[-2].get("ret_pct") if len(pts) >= 2 else None
        prev1_fade = bool(pts[-2].get("is_fade_bar")) if len(pts) >= 2 else False
        return b["name"], {
            "board_ret5": ret5,
            "board_ret8": ret8,
            "outperform_8d_hs": out_hs,
            "outperform_8d_zz": out_zz,
            "up_days_8d": up_8d,
            "div_2d_kline": div_2d,
            "today_fade": today_fade,
            "amt_ratio_3d": amt_ratio_3d,
            "prev1_ret_pct": prev1_ret,
            "prev1_fade": prev1_fade,
        }

    out = {}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(top_cands)))) as ex:
        for nm, km in ex.map(_one, top_cands):
            if km:
                out[nm] = km
    return out


def _classify_theme_funnel(t, km, anc, was_prev_strong, core_slots, max_core_slots, total_zt):
    """三段晋级漏斗纯函数：👑已确认主线(过D2/D3) vs 👀D1观察池(首日禁追) vs 🌀一日游证伪"""
    nm = t["name"]
    zt_cnt = t.get("zt_count") or 0
    ex_p = t.get("excess_pct")
    today_fade = bool((km or {}).get("today_fade"))
    amt_ratio_3d = (km or {}).get("amt_ratio_3d")
    anchor_above_ma5 = bool((anc or {}).get("anchor_above_ma5"))

    d2_pass = bool(
        (not today_fade)
        and (t.get("anchor_stable") or anchor_above_ma5 or (t.get("max_lb") or 0) >= 2)
        and (amt_ratio_3d is None or amt_ratio_3d >= 0.85 or (t.get("amt_share_pct") or 0.0) >= 5.0)
    )
    d2_failed = bool(
        (was_prev_strong or t.get("was_prev_injected"))
        and (
            today_fade
            or (t.get("pct") is not None and t["pct"] <= -1.0)
            or (t.get("was_prev_injected") and zt_cnt == 0 and t.get("pct") is not None and t["pct"] <= -0.5)
            or (ex_p is not None and ex_p <= -1.2)
            or (t.get("dt_count") or 0) >= 2
            or ((not t.get("attack_pass")) and (t.get("breadth_pct") is not None and t["breadth_pct"] < 42.0))
        )
        and not (t.get("is_mature_cycle") and t.get("anchor_stable") and (t.get("pct") or -9.0) > -1.0)
    )

    if _INDEX_SUPPORT_PAT.search(nm):
        tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "🏛指数搭台", "gray", 5, "other", "权重指数搭台"
    elif t.get("is_cluster_dup"):
        tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "🔗同源分支", "gray", 4, "other", f"同源分支({t.get('cluster_rep') or ''})"
    elif d2_failed:
        tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "🌀一日游证伪", "red", 6, "falsified", "昨强今崩/高开兑现，一日游证伪"
    elif t.get("attack_pass") and t.get("capacity_pass") and t.get("is_mature_cycle") and d2_pass:
        if core_slots < max_core_slots:
            core_slots += 1
            tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "👑已确认主线", "green", 0, "confirmed", "已过D2/D3承接·可做鱼身"
        else:
            tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "🔥强势候补", "green", 1, "confirmed", "已过D2/D3承接·候补观察"
    elif (not t.get("is_mature_cycle")) and (
        (t.get("attack_pass") and t.get("capacity_pass"))
        or (t.get("attack_pass") and zt_cnt >= 3)
        or ((t.get("score_capital") or 0.0) >= 68.0 and zt_cnt >= 4)
        or ((t.get("early30_zt") or 0) >= 2 and (ex_p or 0.0) >= 0.8)
    ):
        tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "👀D1观察池", "yellow", 2, "d1_watch", "首日增量吸金·仅看戏，等明日分歧承接验真"
    elif t.get("attack_pass") and (not t.get("capacity_pass")) and (t.get("amt_yi") or 0.0) < 800.0:
        tier_tag, tier_color, tier_prio = "🫧小票活跃", "yellow", 3
        funnel_stage = "d1_watch" if not t.get("is_mature_cycle") else "other"
        d2_verdict = "缺中军承接·小票活跃"
    elif total_zt >= 80 and zt_cnt >= 3 and (ex_p is None or ex_p <= 0.35) and (t.get("early30_zt") or 0) <= 1 and (t.get("max_lb") or 0) <= 1:
        tier_tag, tier_color, tier_prio, funnel_stage, d2_verdict = "🌿普涨跟风", "gray", 5, "other", "普涨跟风"
    else:
        tier_tag, tier_color, tier_prio, funnel_stage = "⚖支线轮动", "gray", 4, "other"
        d2_verdict = "昨强回落待观察" if was_prev_strong else "支线轮动"

    return {
        "tier_tag": tier_tag,
        "tier_color": tier_color,
        "tier_prio": tier_prio,
        "funnel_stage": funnel_stage,
        "d2_verdict": d2_verdict,
        "d2_pass": d2_pass,
        "d2_failed": d2_failed,
    }, core_slots


def _parse_ths_live(live_dict):
    if not isinstance(live_dict, dict):
        return {}
    pct = _fnum(str(live_dict.get("板块涨幅") or "").replace("%", "").strip())
    amt_yi = _fnum(str(live_dict.get("成交额(亿)") or "").strip())
    up, dn, breadth = None, None, None
    ud = str(live_dict.get("涨跌家数") or "")
    if "/" in ud:
        parts = ud.split("/")
        up = int(_fnum(parts[0], 0) or 0)
        dn = int(_fnum(parts[1], 0) or 0)
        if (up + dn) > 0:
            breadth = round(up / (up + dn) * 100.0, 1)
    return {"pct": round(pct, 2) if pct is not None else None, "amt_yi": round(amt_yi, 2) if amt_yi is not None else None,
            "up": up, "dn": dn, "breadth_pct": breadth}


def scan_themes(refresh=False):
    if not refresh:
        c = _cache_get("scan_themes", 120)
        if c is not None:
            return c

    trade_date = _latest_trade_date()
    # 实时池随 refresh=True 跳过 scan_themes 缓存全量重拉；历史日线与同花顺词表保持当日缓存以防击穿耗时
    ctx = engine.Ctx(refresh=False)
    engine._load_ths_map(ctx)
    macro_now = macro_overview(refresh=False) or {}
    total_mkt_yi = macro_now.get("total_amt_yi") or 15000.0
    theme_policy = macro_now.get("theme_policy") or {}
    macro_regime_key = macro_now.get("regime_key") or "range_rotate"
    macro_cycle_stage = macro_now.get("cycle_stage") or "存量震荡轮动"
    max_core_slots = int(theme_policy.get("max_core_slots") or 3)
    attack_min = float(theme_policy.get("attack_min") or 55.0)
    excess_min = float(theme_policy.get("excess_min") or 0.35)
    amt_floor_yi = float(theme_policy.get("amt_floor_yi") or 350.0)
    idx_map = {x["symbol"]: x for x in (macro_now.get("indices") or []) if x.get("symbol")}
    zz1000_pct = (idx_map.get("sh000852") or {}).get("pct") or 0.0
    hs300_pct = (idx_map.get("sh000300") or {}).get("pct") or 0.0
    idx5 = _cache_get("idx_5d_" + dt.date.today().strftime("%Y%m%d"), 1800)
    if not idx5 or "hs300_daily" not in idx5:
        idx5 = _index_structure_metrics({})
    hs300_ret5 = float(idx5.get("hs300_ret5") or 0.0)
    zz1000_ret5 = float(idx5.get("zz1000_ret5") or 0.0)
    hs300_daily = idx5.get("hs300_daily") or {}
    zz1000_daily = idx5.get("zz1000_daily") or {}

    # 并发获取涨停池、炸板池、跌停池、新浪概念、近3日龙虎榜、同花顺概念全集
    def _safe_pool(fn):
        try:
            df = fn(date=trade_date)
            return df if df is not None else pd.DataFrame()
        except Exception:
            return pd.DataFrame()

    def _get_spot():
        return _get_sina_concept_spot(refresh=refresh)

    def _get_ind():
        try:
            return ak.stock_sector_spot(indicator="新浪行业")
        except Exception:
            return pd.DataFrame()

    def _get_lhb():
        try:
            return _fetch_lhb_recent(trade_date)
        except Exception:
            return pd.DataFrame(), trade_date

    with ThreadPoolExecutor(max_workers=6) as ex:
        f_zt = ex.submit(_safe_pool, ak.stock_zt_pool_em)
        f_zb = ex.submit(_safe_pool, ak.stock_zt_pool_zbgc_em)
        f_dt = ex.submit(_safe_pool, ak.stock_zt_pool_dtgc_em)
        f_spot = ex.submit(_get_spot)
        f_ind = ex.submit(_get_ind)
        f_lhb = ex.submit(_get_lhb)
        df_zt = f_zt.result()
        df_zb = f_zb.result()
        df_dt = f_dt.result()
        spot_rows = f_spot.result()
        df_ind = f_ind.result()
        df_lhb, lhb_day = f_lhb.result()

    ths_all = engine.ths_names(ctx)
    ths_set = set(ths_all)
    lhb_res, lhb_hot, lhb_warn, lhb_map = _build_lhb_panels(df_lhb, lhb_day)

    # 1) 构建连板梯队，并收集所有活跃股票（涨停 + 炸板 + 跌停 + 当日大跌/龙虎榜）做真实概念反推
    ladder_map = {}
    zt_by_code = {}
    active_codes = set()
    if df_zt is not None and len(df_zt) > 0:
        for _, row in df_zt.iterrows():
            code = str(row.get("代码") or "").zfill(6)
            if not re.match(r"^\d{6}$", code):
                continue
            active_codes.add(code)
            name = str(row.get("名称") or code)
            ind = str(row.get("所属行业") or "其他").strip()
            lb = int(_fnum(row.get("连板数"), 1) or 1)
            seal_yi = round(_fnum(row.get("封板资金"), 0.0) / 1e8, 2)
            amt_yi = round(_fnum(row.get("成交额"), 0.0) / 1e8, 2)
            ft = str(row.get("首次封板时间") or "")
            zha = int(_fnum(row.get("炸板次数"), 0) or 0)
            pct = round(_fnum(row.get("涨跌幅"), 0.0), 2)
            stk = {
                "code": code, "name": name, "industry": ind, "lb": lb,
                "first_time": f"{ft[:2]}:{ft[2:4]}" if len(ft) >= 4 else ft,
                "first_raw": ft, "seal_yi": seal_yi, "amt_yi": amt_yi, "zha": zha, "pct": pct,
            }
            zt_by_code[code] = stk
            ladder_map.setdefault(lb, []).append(stk)

    zb_codes = {}
    if df_zb is not None and len(df_zb) > 0:
        for _, row in df_zb.iterrows():
            c = str(row.get("代码") or "").zfill(6)
            if re.match(r"^\d{6}$", c):
                active_codes.add(c)
                zb_codes[c] = str(row.get("名称") or c)

    dt_codes = {}
    if df_dt is not None and len(df_dt) > 0:
        for _, row in df_dt.iterrows():
            c = str(row.get("代码") or "").zfill(6)
            if re.match(r"^\d{6}$", c):
                active_codes.add(c)
                dt_codes[c] = {
                    "code": c, "name": str(row.get("名称") or c),
                    "industry": str(row.get("所属行业") or "其他").strip(),
                    "pct": round(_fnum(row.get("涨跌幅"), -10.0), 2),
                }

    # 仅当日龙虎榜才计入大面预警，避免收盘后 15:00-17:00 未出榜时把昨日大跌挂到今天头上
    lhb_is_today = (str(lhb_day or "").replace("-", "") == trade_date)
    lhb_latest = {}
    for c, info in lhb_map.items():
        if info.get("date") == lhb_day:
            lhb_latest[c] = info
            if lhb_is_today:
                active_codes.add(c)

    ladder = []
    for lb in sorted(ladder_map.keys(), reverse=True):
        stks = sorted(ladder_map[lb], key=lambda x: (x["first_time"] or "99:99", -x["seal_yi"]))
        ladder.append({"boards": lb, "count": len(stks), "stocks": stks})

    # 第1步：并发获取活跃股的真实核心产业概念
    stock_concepts = _batch_stock_concepts(sorted(active_codes), ctx)

    # 第1.5步：跨股共振主归因（先找全市场涨停+大资金股的共同共振交集，再执行一票主归因，不让老宽概念重复记账）
    _BROAD_LEGACY_THEMES = {
        "新能源汽车", "华为概念", "特斯拉概念", "锂电池概念", "无人驾驶",
        "节能环保", "一带一路", "西部大开发", "创投", "新材料",
    }
    st_res_score = {}
    st_zt_sets = {}
    cname_res_score = {}

    for c, stk in zt_by_code.items():
        cmap = [(cn, rw) for (cn, rw) in (stock_concepts.get(c) or []) if not _is_theme_noise(cn)]
        if not cmap:
            continue
        tf_r, _, _, is_e30_r = _seal_time_weight(stk["first_raw"], stk["zha"])
        base_w = 1.0 * tf_r + min(stk["amt_yi"] / 25.0, 1.2) + (0.4 if is_e30_r else 0.0)
        seen_st = {}
        for cn, _ in cmap:
            st = _get_super_theme(cn)
            is_broad = cn in _BROAD_LEGACY_THEMES
            w_cn = base_w * (0.65 if is_broad else 1.25)
            cname_res_score[cn] = cname_res_score.get(cn, 0.0) + w_cn
            if st not in seen_st or w_cn > seen_st[st]:
                seen_st[st] = w_cn
        for st, w_st in seen_st.items():
            st_zt_sets.setdefault(st, set()).add(c)
            st_res_score[st] = st_res_score.get(st, 0.0) + w_st

    for c, info in lhb_latest.items():
        if not lhb_is_today or (info.get("net_wan") or 0.0) <= 1000.0:
            continue
        cmap = [(cn, rw) for (cn, rw) in (stock_concepts.get(c) or []) if not _is_theme_noise(cn)]
        if not cmap:
            continue
        lhb_w = min(float(info["net_wan"]) / 8000.0, 3.0)
        seen_st = {}
        for cn, _ in cmap:
            st = _get_super_theme(cn)
            is_broad = cn in _BROAD_LEGACY_THEMES
            w_cn = lhb_w * (0.60 if is_broad else 1.30)
            cname_res_score[cn] = cname_res_score.get(cn, 0.0) + w_cn
            if st not in seen_st or w_cn > seen_st[st]:
                seen_st[st] = w_cn
        for st, w_st in seen_st.items():
            st_res_score[st] = st_res_score.get(st, 0.0) + w_st

    def _primary_concepts_for_stock(code, fallback_ind=None, for_bad=False):
        """基于跨股共振交集做一票主归因：先剔除大垃圾桶蹭标签概念，再锁定唯一最强共振母题"""
        raw_list = [(cn, rw) for (cn, rw) in (stock_concepts.get(code) or []) if not _is_theme_noise(cn)]
        raw_list = _filter_junk_bucket_concepts(raw_list, industry=fallback_ind or "")
        if not raw_list:
            return ([(fallback_ind, fallback_ind)], True) if fallback_ind else ([], True)
        if for_bad:
            # 跌停/大面股在过滤大垃圾桶后只归因到其第一主营/核心概念，防止跨界蹭标签股连坐无辜大主线
            return ([raw_list[0]], False)
        by_st = {}
        for idx, (cn, rw) in enumerate(raw_list):
            st = _get_super_theme(cn)
            by_st.setdefault(st, []).append((idx, cn, rw))
        if len(by_st) == 1:
            return raw_list, False
        best_st = None
        best_val = -1e9
        for st, items in by_st.items():
            has_spec = any(cn not in _BROAD_LEGACY_THEMES for _, cn, _ in items)
            st_base = st_res_score.get(st, 0.0)
            max_cn = max(cname_res_score.get(cn, 0.0) for _, cn, _ in items)
            min_idx = min(idx for idx, _, _ in items)
            # 专精共振主线优先于宽泛老背景标签（如机器人/减速器 > 新能源汽车）
            spec_mult = 1.25 if has_spec else 0.65
            val = (st_base * 0.70 + max_cn * 0.30) * spec_mult - min_idx * 0.15
            if val > best_val:
                best_val = val
                best_st = st
        chosen = [(cn, rw) for _, cn, rw in by_st[best_st]]
        return chosen, False

    # 第2步：按跨股共振主归因结果聚合涨停、封板时间质量、成交额、连板梯队、跌停与龙虎榜
    buckets = {}

    def _get_bucket(name):
        if name not in buckets:
            buckets[name] = {
                "name": name, "super_theme": _get_super_theme(name),
                "ths_name": name if name in ths_set else engine.map_ths(ctx, _THS_SYNONYMS.get(name, name)),
                "zt_codes": [], "zt_weighted": 0.0, "early_zt": 0, "early30_zt": 0, "early30_eff_zt": 0, "am_zt": 0, "late_zt": 0,
                "lb2_count": 0, "max_lb": 0, "zt_amt_yi": 0.0, "seal_yi": 0.0,
                "zb_count": 0, "dt_count": 0, "big_drop_count": 0,
                "lhb_count": 0, "lhb_net_wan": 0.0, "inst_buy_count": 0,
                "leaders": [], "bad_leaders": [], "fallback_only": True,
            }
        return buckets[name]

    for c, stk in zt_by_code.items():
        cmap, used_fallback = _primary_concepts_for_stock(c, fallback_ind=stk["industry"], for_bad=False)
        tf, is_early, is_late, is_e30 = _seal_time_weight(stk["first_raw"], stk["zha"])
        is_eff_e30 = bool(is_e30 and (stk["amt_yi"] >= 2.0 or stk["seal_yi"] >= 1.5))
        ft_norm = str(stk["first_raw"] or "").replace(":", "").zfill(6)
        is_am = bool(ft_norm <= "113000" and (stk["zha"] or 0) <= 1)
        for idx, (cname, _raw) in enumerate(cmap):
            pos_w = 0.6 if used_fallback else (1.0 if idx < 2 else 0.6)
            b = _get_bucket(cname)
            if not used_fallback:
                b["fallback_only"] = False
            if c not in b["zt_codes"]:
                b["zt_codes"].append(c)
                b["zt_weighted"] += pos_w * tf
                if is_early:
                    b["early_zt"] += 1
                if is_e30:
                    b["early30_zt"] += 1
                if is_eff_e30:
                    b["early30_eff_zt"] += 1
                if is_am:
                    b["am_zt"] += 1
                if is_late:
                    b["late_zt"] += 1
                if stk["lb"] >= 2:
                    b["lb2_count"] += 1
                b["max_lb"] = max(b["max_lb"], stk["lb"])
                b["zt_amt_yi"] = round(b["zt_amt_yi"] + stk["amt_yi"], 2)
                b["seal_yi"] = round(b["seal_yi"] + stk["seal_yi"], 2)
                b["leaders"].append(stk)

    for c in zb_codes:
        cmap, _ = _primary_concepts_for_stock(c, fallback_ind=None, for_bad=False)
        for idx, (cname, _) in enumerate(cmap[:2]):
            if cname in buckets or idx == 0:
                _get_bucket(cname)["zb_count"] += 1

    for c, dinfo in dt_codes.items():
        cmap, _ = _primary_concepts_for_stock(c, fallback_ind=dinfo["industry"], for_bad=True)
        for cname, _ in cmap:
            b = _get_bucket(cname)
            b["dt_count"] += 1
            b["bad_leaders"].append(f"{dinfo['name']}({dinfo['pct']:+.1f}%)")

    for c, info in lhb_latest.items():
        is_bad = lhb_is_today and ((info["pct"] <= -7.0) or (info["net_wan"] <= -4000 and info["pct"] <= -5.0))
        cmap, _ = _primary_concepts_for_stock(c, fallback_ind=None, for_bad=is_bad)
        is_inst_buy = ("机构买入" in info.get("desc", "")) and info["net_wan"] > 0
        for idx, (cname, _) in enumerate(cmap[:2]):
            if idx >= 1 and cname not in buckets:
                continue
            b = _get_bucket(cname)
            b["lhb_count"] += 1
            b["lhb_net_wan"] = round(b["lhb_net_wan"] + info["net_wan"], 1)
            if is_inst_buy:
                b["inst_buy_count"] += 1
            if is_bad and c not in dt_codes:
                b["big_drop_count"] += 1
                b["bad_leaders"].append(f"{info['name']}({info['pct']:+.1f}%)")

    # 新浪概念与行业映射表（供兜底涨幅/成交额 & 后续 screen_candidates 拉取成分股使用）
    spot_map = {}
    excluded_noise = []
    _noise_seen = set()
    for row in (spot_rows or []):
        nm = str(row.get("name") or "").strip()
        if not nm:
            continue
        if _is_theme_noise(nm):
            if float(row.get("pct") or 0.0) >= 1.5 and nm not in _noise_seen:
                _noise_seen.add(nm)
                excluded_noise.append(nm)
            continue
        spot_map[nm] = {
            "sina_label": str(row.get("sina_label") or ""),
            "pct": round(float(row.get("pct") or 0.0), 2),
            "amt_yi": round(float(row.get("amt_yi") or 0.0), 2),
            "count": int(row.get("count") or 0),
            "l_code": str(row.get("l_code") or ""),
            "l_name": str(row.get("l_name") or ""),
        }
    ind_map = {}
    if df_ind is not None and len(df_ind) > 0:
        for _, row in df_ind.iterrows():
            nm = str(row.get("板块") or "").strip()
            if nm:
                ind_map[nm] = {
                    "sina_label": str(row.get("label") or ""),
                    "pct": round(_fnum(row.get("涨跌幅"), 0.0), 2),
                    "amt_yi": round(_fnum(row.get("总成交额"), 0.0) / 1e8, 2),
                }

    def _find_sina(name):
        if name in spot_map:
            return spot_map[name]
        clean = re.sub(r"概念|股|板块|Ⅱ|Ⅰ", "", name).strip()
        for k, v in spot_map.items():
            if clean and (clean in k or k in clean):
                return v
        for k, v in ind_map.items():
            if clean and (clean[:2] == k[:2] or clean in k or k in clean):
                return v
        return {}

    # 初步筛选活跃主线候选（硬剔除伪概念，前 22 个有涨停或核心龙虎榜聚类的产业概念 + 新浪强涨大成交概念兜底）
    pre_cands = []
    for b in buckets.values():
        if _is_theme_noise(b["name"]):
            if (len(b["zt_codes"]) >= 1 or b["lhb_count"] >= 1) and b["name"] not in _noise_seen:
                _noise_seen.add(b["name"])
                excluded_noise.append(b["name"])
            continue
        if (len(b["zt_codes"]) >= 1 or b["lhb_count"] >= 2) and not (b["fallback_only"] and len(b["zt_codes"]) < 3):
            pre_cands.append(b)
    pre_cands.sort(
        key=lambda b: (
            b["zt_weighted"] * 6.0 + min(b["zt_amt_yi"] * 0.4, 24.0) + b["lb2_count"] * 4.0
            + b["max_lb"] * 3.0 + (min(b["lhb_net_wan"] / 10000.0, 12.0) if b["lhb_net_wan"] > 0 else 0.0)
            - (b["dt_count"] * 1.5 if len(b["zt_codes"]) >= 5 and b["dt_count"] <= 2 else b["dt_count"] * 4.0)
        ),
        reverse=True,
    )
    cand_list = pre_cands[:22]
    cand_names = {b["name"] for b in cand_list}

    # 补充新浪当日大涨大成交且尚未进入的主线（避免漏掉无涨停但普涨的容量中军板块，如白酒/银行/算力等）
    for nm, sp in sorted(spot_map.items(), key=lambda kv: kv[1]["pct"], reverse=True):
        if len(cand_list) >= 26:
            break
        ths_m = nm if nm in ths_set else engine.map_ths(ctx, nm)
        canon = ths_m or nm
        if _is_theme_noise(canon):
            if canon not in _noise_seen:
                _noise_seen.add(canon)
                excluded_noise.append(canon)
            continue
        if canon not in cand_names and sp["pct"] >= 1.5 and sp["amt_yi"] >= 80.0:
            cand_names.add(canon)
            cand_list.append(_get_bucket(canon))

    # 注入昨日强主线（防止昨强今崩掉出涨停榜造成幸存者偏差，必须显式做 D2/D3 证伪或承接检验）
    prev_snaps = _load_theme_history(trade_date)
    prev_strong_items = _pick_prev_strong_themes(trade_date, limit=6)
    prev_strong_names = {x["name"] for x in prev_strong_items if x.get("name") and not _is_theme_noise(x.get("name"))}
    for pit in prev_strong_items:
        pnm = pit.get("name")
        if pnm and not _is_theme_noise(pnm) and pnm not in cand_names:
            cand_names.add(pnm)
            bk = _get_bucket(pnm)
            if not bk.get("ths_name") and pit.get("ths_name"):
                bk["ths_name"] = pit["ths_name"]
            bk["was_prev_injected"] = True
            cand_list.append(bk)

    # 第一段收尾：并发拉取全部候选同花顺实时概况 & 早盘快照更新
    ths_targets = [b["ths_name"] for b in cand_list if b.get("ths_name")]
    ths_live_map = {}
    if ths_targets:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for tname, res_d in zip(ths_targets, ex.map(engine.ths_board_live, ths_targets)):
                if res_d:
                    ths_live_map[tname] = _parse_ths_live(res_d)

    # 若当前处于早盘 09:30-10:08 窗口，自动落盘结构化早盘快照（含 09:45 / 10:00 固定槽）
    now_hm = dt.datetime.now().hour * 60 + dt.datetime.now().minute
    if (9 * 60 + 30) <= now_hm <= (10 * 60 + 8):
        e30_snap = {}
        for tname, tl in ths_live_map.items():
            if tl.get("pct") is not None:
                e30_snap[tname] = {"pct": tl["pct"], "amt_yi": tl.get("amt_yi"), "breadth_pct": tl.get("breadth_pct")}
        if e30_snap:
            _save_early30_snap(trade_date, e30_snap, slot="latest", zz1000_pct=zz1000_pct, hs300_pct=hs300_pct, overwrite=True)
            if (9 * 60 + 45) <= now_hm < (10 * 60):
                _save_early30_snap(trade_date, e30_snap, slot="snap_0945", zz1000_pct=zz1000_pct, hs300_pct=hs300_pct, overwrite=False)
            elif now_hm >= (10 * 60):
                _save_early30_snap(trade_date, e30_snap, slot="snap_1000", zz1000_pct=zz1000_pct, hs300_pct=hs300_pct, overwrite=False)

    early30_raw = _load_early30_snap(trade_date)
    early30_slots = [k for k in ("snap_0945", "snap_1000", "latest") if (early30_raw.get(k) or {}).get("boards")]
    e30_slot_pick = None
    for sk in ("snap_1000", "snap_0945", "latest"):
        if (early30_raw.get(sk) or {}).get("boards"):
            e30_slot_pick = early30_raw[sk]
            break
    early30_boards = (e30_slot_pick or {}).get("boards") or {}

    # 结合同花顺实时涨幅与成交额预排，选前 14 名 + 昨日强主线做无偏真中军与 K 线承接核验
    def _pre_anchor_rank(b):
        tl = ths_live_map.get(b.get("ths_name")) or {}
        sf = _find_sina(b["name"])
        rp = tl.get("pct") if tl.get("pct") is not None else (sf.get("pct") or 0.0)
        ra = tl.get("amt_yi") if tl.get("amt_yi") is not None else (sf.get("amt_yi") or b["zt_amt_yi"])
        return b["zt_weighted"] * 4.0 + max(float(rp or 0.0), 0.0) * 5.0 + min(float(ra or 0.0) / 120.0, 12.0)

    cand_for_anchor = sorted(cand_list, key=_pre_anchor_rank, reverse=True)[:14]
    anc_names = {b["name"] for b in cand_for_anchor}
    for b in cand_list:
        if b["name"] in prev_strong_names and b["name"] not in anc_names and len(cand_for_anchor) < 18:
            cand_for_anchor.append(b)
            anc_names.add(b["name"])

    with ThreadPoolExecutor(max_workers=2) as p_ex:
        f_anc = p_ex.submit(_check_theme_anchors, cand_for_anchor, ctx, hs300_ret5, total_mkt_yi, _find_sina)
        f_kl = p_ex.submit(_fetch_board_kline_metrics, cand_for_anchor, trade_date, ths_live_map, hs300_daily, zz1000_daily, hs300_pct, zz1000_pct, early30_boards=early30_boards)
        anchor_map = f_anc.result()
        kline_map = f_kl.result()

    # 第二段 + 第三段 + 第四段：双基准校准 + 三正交支柱 + 股票去重 + 独立节奏状态机
    total_zt = len(zt_by_code)
    zt_req = max(4, min(8, round(total_zt * 0.08))) if total_zt > 0 else 5
    style_spread = round(zz1000_pct - hs300_pct, 2)

    prev_last = {it["name"]: it for it in prev_snaps[-1]} if prev_snaps else {}
    prev_recent2 = prev_snaps[-2:] if len(prev_snaps) >= 2 else prev_snaps

    def _is_obj_ok(it):
        if "attack_pass" in it:
            return bool(it.get("attack_pass"))
        ex_v = it.get("excess_pct")
        br_v = it.get("breadth_pct")
        return bool((ex_v is None or ex_v >= 0.5) and (br_v is None or br_v >= 60.0) and (it.get("zt_count") or 0) >= 3)

    def _is_div_item(it):
        rt = str(it.get("rhythm_tag") or it.get("status_tag") or "")
        return bool((it.get("pct") is not None and it["pct"] < 0)
                    or (it.get("breadth_pct") is not None and it["breadth_pct"] < 50.0)
                    or ("分歧" in rt) or ("撕裂" in rt))

    def _lin_score(val, pts):
        """分段线性映射 [(x0, y0), (x1, y1), ...]"""
        if val <= pts[0][0]:
            return pts[0][1]
        for i in range(1, len(pts)):
            x0, y0 = pts[i - 1]
            x1, y1 = pts[i]
            if val <= x1:
                return y0 + (val - x0) / (x1 - x0) * (y1 - y0)
        return pts[-1][1]

    prev_obj_maps = [{it["name"]: _is_obj_ok(it) for it in snap} for snap in prev_snaps]
    prev_super_obj_sets = []
    for snap in prev_snaps:
        prev_super_obj_sets.append(set(
            it.get("super_theme") or _get_super_theme(it["name"])
            for it in snap if _is_obj_ok(it)
        ))

    prev_2d_div_names = set()
    prev_2d_div_supers = set()
    for snap in prev_recent2:
        for it in snap:
            if _is_div_item(it):
                prev_2d_div_names.add(it["name"])
                prev_2d_div_supers.add(it.get("super_theme") or _get_super_theme(it["name"]))

    themes = []
    for b in cand_list:
        name = b["name"]
        super_theme = b["super_theme"]
        ths_name = b.get("ths_name")
        tl = ths_live_map.get(ths_name) or {}
        sina_fb = _find_sina(name)

        raw_pct = tl.get("pct") if tl.get("pct") is not None else sina_fb.get("pct")
        has_live_pct = raw_pct is not None
        pct = round(raw_pct, 2) if has_live_pct else None

        amt_yi = tl.get("amt_yi") if tl.get("amt_yi") is not None else (sina_fb.get("amt_yi") or b["zt_amt_yi"])
        amt_share_pct = round(amt_yi / total_mkt_yi * 100.0, 2) if (amt_yi and total_mkt_yi > 0) else None
        breadth_pct = tl.get("breadth_pct")
        zt_cnt = len(b["zt_codes"])
        zb_cnt = b["zb_count"]
        zb_rate = round(zb_cnt / (zt_cnt + zb_cnt) * 100.0, 1) if (zt_cnt + zb_cnt) > 0 else 0.0
        dt_cnt = b["dt_count"]
        bad_cnt = b["big_drop_count"]
        e30_zt = b["early30_zt"]
        e30_eff_zt = b["early30_eff_zt"]
        late_ratio = (b["late_zt"] / zt_cnt) if zt_cnt > 0 else 0.0

        anc = anchor_map.get(name) or {}
        anchor_stable = bool(anc.get("anchor_stable"))
        anchor_cap_yi = anc.get("anchor_cap_yi")

        # 第二段：风格匹配双基准（收紧切沪深300条件：仅明确蓝筹权重线或超千亿少板线用沪深300，其余题材线一律用中证1000公平对比）
        is_large_style = bool(_BLUECHIP_STYLE_PAT.search(name)) or bool((anchor_cap_yi or 0) >= 1200.0 and zt_cnt <= 2)
        bench_name = "沪深300" if is_large_style else "中证1000"
        bench_pct = hs300_pct if is_large_style else zz1000_pct
        excess_pct = round(pct - bench_pct, 2) if has_live_pct else None

        e30_info = early30_boards.get(ths_name or name) or early30_boards.get(name) or {}
        e30_pct = e30_info.get("pct")
        e30_bench_pct = (e30_slot_pick or {}).get("hs300_pct" if is_large_style else "zz1000_pct", 0.0)
        early30_excess_pct = round(float(e30_pct) - float(e30_bench_pct or 0.0), 2) if (e30_pct is not None) else None

        emotion_ok = zt_cnt >= zt_req
        trend_ok = bool((amt_share_pct or 0) >= 4.5 and (excess_pct is not None and excess_pct >= 1.2) and anchor_stable and (breadth_pct is None or breadth_pct >= 60.0))

        leaders = sorted(b["leaders"], key=lambda x: (-x["lb"], x["first_time"] or "99:99", -x["amt_yi"]))
        if leaders:
            l_code, l_name = leaders[0]["code"], leaders[0]["name"]
        elif sina_fb.get("l_code"):
            l_code, l_name = sina_fb["l_code"], sina_fb["l_name"]
        else:
            l_code, l_name = "", ""

        # 第三段：三正交支柱 + 增量资金四维打分（核心股口径防稀释、防跨界边缘跌停连坐）
        p_ex = _lin_score(excess_pct, [(-1.5, 0.0), (0.0, 18.0), (1.2, 36.0), (2.5, 44.0)]) if excess_pct is not None else 14.0
        # 大容量核心主线防边缘杂毛稀释：核心涨停多且吸金显著时，给予涨幅均值底线保护
        if amt_yi >= 1500.0 and zt_cnt >= 5 and (b["zt_amt_yi"] >= 30.0 or b["lhb_net_wan"] >= 20000.0):
            p_ex = max(p_ex, 26.0)
        p_br = _lin_score(breadth_pct, [(40.0, 0.0), (65.0, 12.0), (85.0, 20.0)]) if breadth_pct is not None else 10.0
        if early30_excess_pct is not None:
            p_e30 = _lin_score(early30_excess_pct, [(-0.5, 0.0), (0.5, 9.0), (1.5, 18.0)])
        else:
            p_e30 = min(18.0, e30_eff_zt * 5.0 + max(0, e30_zt - e30_eff_zt) * 2.0)
        p_am = min(10.0, b["am_zt"] * 2.2) + min(8.0, b["lb2_count"] * 2.5 + max(0, b["max_lb"] - 1) * 2.0)
        # 防跨界边缘跌停连坐：当涨停核心远多于跌停（≥5板且跌停≤2且占比≤25%）时，跌停仅轻扣预警分而非核打击
        is_fringe_dt = bool(zt_cnt >= 5 and dt_cnt <= 2 and (dt_cnt / max(zt_cnt, 1)) <= 0.25)
        dt_pen = dt_cnt * 2.5 if is_fringe_dt else dt_cnt * 12.0
        neg_att = (
            dt_pen
            + bad_cnt * 5.0
            + (10.0 if (zb_cnt >= 3 and zb_rate >= 35.0) else zb_cnt * 1.5)
            + (20.0 if (zt_cnt >= 2 and late_ratio >= 0.65) else 0.0)
            + (25.0 if (dt_cnt >= zt_cnt and dt_cnt >= 2) else 0.0)
        )
        score_attack = round(max(0.0, min(100.0, p_ex + p_br + p_e30 + p_am - neg_att)), 1)

        # 增量资金四维硬评分（35% 增量成交与占比 + 30% 涨停核心吸金与10点前抢筹 + 20% 中军表态 + 15% 龙虎榜高弹性净买）
        km_tmp = kline_map.get(name) or {}
        amt_r3 = km_tmp.get("amt_ratio_3d")
        cap_d1_base = _lin_score(amt_share_pct, [(0.5, 3.0), (2.5, 11.0), (6.0, 20.0), (12.0, 27.0), (22.0, 31.0)]) if amt_share_pct is not None else min(24.0, amt_yi / 60.0)
        cap_d1_vol = _lin_score(amt_r3, [(0.8, 0.0), (1.0, 1.5), (1.25, 4.0)]) if amt_r3 is not None else (2.0 if (pct is not None and pct > 0.5 and amt_yi >= 500.0) else 0.0)
        cap_d1 = min(35.0, cap_d1_base + cap_d1_vol)

        cap_d2_zt = min(14.0, (zt_cnt / max(zt_req, 4)) * 10.5)
        cap_d2_amt = min(9.0, b["zt_amt_yi"] * 0.12)
        cap_d2_e30 = min(7.0, e30_eff_zt * 2.5 + max(0, e30_zt - e30_eff_zt) * 1.0 + min(2.0, b["am_zt"] * 0.5))
        cap_d2_pen = 8.0 if (zt_cnt >= 2 and late_ratio >= 0.65) else 0.0
        cap_d2 = max(0.0, min(30.0, cap_d2_zt + cap_d2_amt + cap_d2_e30 - cap_d2_pen))

        cap_d3 = 20.0 if anchor_stable else (12.0 if anc.get("anchor_above_ma5") else (4.0 if anc else 8.0))

        lhb_v = b["lhb_net_wan"] if lhb_is_today else 0.0
        cap_d4 = _lin_score(lhb_v, [(-5000.0, 0.0), (0.0, 2.0), (10000.0, 6.0), (30000.0, 10.0), (60000.0, 13.0), (100000.0, 15.0)])
        if lhb_is_today and b["inst_buy_count"] >= 1 and lhb_v > 0:
            cap_d4 = min(15.0, cap_d4 + 2.0)
        score_capital = round(max(0.0, min(100.0, cap_d1 + cap_d2 + cap_d3 + cap_d4)), 1)

        excess_ok = (
            (excess_pct is None)
            or (excess_pct >= excess_min)
            or (excess_pct >= 0.0 and e30_eff_zt >= 3 and (breadth_pct or 0) >= 85.0)
            or (score_capital >= 72.0 and zt_cnt >= max(4, zt_req) and (pct is None or pct >= 0.0))
        )
        attack_pass = bool(
            (score_attack >= attack_min or (score_capital >= 75.0 and zt_cnt >= max(5, zt_req) and (pct is None or pct >= 0.0)))
            and dt_cnt < max(zt_cnt, 2)
            and not (zt_cnt >= 2 and late_ratio >= 0.65)
            and excess_ok
        )

        p_cap = min(35.0, (amt_share_pct or 0.0) * 5.0) if amt_share_pct is not None else min(28.0, amt_yi / 40.0)
        p_anc = 30.0 if anchor_stable else (16.0 if anc.get("anchor_above_ma5") else (4.0 if anc else 12.0))
        p_zt = min(30.0, min(20.0, (zt_cnt / max(zt_req, 4)) * 16.0) + min(10.0, max(0, b["max_lb"] - 1) * 3.5))
        p_lhb = 5.0 if (lhb_is_today and (b["inst_buy_count"] >= 1 or b["lhb_net_wan"] > 3000)) else 0.0
        score_capacity = round(max(0.0, min(100.0, p_cap + p_anc + p_zt + p_lhb)), 1)
        core_backbone_ok = bool(anchor_stable or b["max_lb"] >= 2)
        capacity_pass = bool(
            (emotion_ok or trend_ok)
            and core_backbone_ok
            and score_capacity >= 48.0
            and (amt_yi >= amt_floor_yi or b["zt_amt_yi"] >= 20.0 or anchor_stable)
        )

        # 支柱 C：客观持续性与周期位置（融合同花顺5~8日真实K线 + 中军5日涨幅 + 连板高度交叉校验，绝不加进排序分！）
        km = kline_map.get(name) or {}
        kline_persist_days = (km.get("outperform_8d_hs") if is_large_style else km.get("outperform_8d_zz")) if km else None
        board_ret5 = km.get("board_ret5")
        board_ret8 = km.get("board_ret8")
        bench_ret5 = hs300_ret5 if is_large_style else zz1000_ret5
        board_ex5 = round(board_ret5 - bench_ret5, 1) if board_ret5 is not None else None
        anchor_ret5 = anc.get("anchor_ret5")

        obj_persist_days = (1 if attack_pass else 0) + sum(1 for mp in prev_obj_maps if mp.get(name))
        effective_persist_days = max(obj_persist_days, int(kline_persist_days or 0))
        super_persist_days = max(
            (1 if attack_pass else 0) + sum(1 for ss in prev_super_obj_sets if super_theme in ss),
            effective_persist_days,
        )
        persist_days = max(effective_persist_days, 1)

        is_mature_cycle = bool(
            (kline_persist_days is not None and kline_persist_days >= 3)
            or max(obj_persist_days, super_persist_days) >= 2
            or (board_ret5 is not None and board_ret5 >= 8.0)
            or (board_ret8 is not None and board_ret8 >= 12.0)
            or (board_ex5 is not None and board_ex5 >= 5.0)
            or (anchor_ret5 is not None and anchor_ret5 >= 12.0)
            or b["max_lb"] >= 3
        )
        if (
            (board_ret8 is not None and board_ret8 >= 18.0)
            or (anchor_ret5 is not None and anchor_ret5 >= 20.0)
            or (kline_persist_days is not None and kline_persist_days >= 5)
        ):
            cycle_pos_tag = "高位老周期"
        elif is_mature_cycle:
            cycle_pos_tag = "持续确认"
        else:
            cycle_pos_tag = "首日启动"

        s = round(0.65 * score_capital + 0.35 * score_attack - (18.0 if _INDEX_SUPPORT_PAT.search(name) else 0.0), 1)

        # 跷跷板（资金吸金 vs 流出）
        if not prev_last:
            seesaw_tag = "🆕首日建档"
        else:
            prev_it = prev_last.get(name)
            if prev_it and prev_it.get("amt_yi"):
                delta = (amt_yi - prev_it["amt_yi"]) / max(prev_it["amt_yi"], 1.0)
                if delta >= 0.12 or (pct is not None and pct > 1.0 and (prev_it.get("pct") or 0) > 0):
                    seesaw_tag = "🔥吸金强化"
                elif delta <= -0.15 or (pct is not None and pct < -2.0):
                    seesaw_tag = "🩸资金流出"
                else:
                    seesaw_tag = "⚖承接维持"
            else:
                seesaw_tag = "🔥新进放量" if (pct is not None and pct > 1.0) else "⚖观察"

        # 第四段：独立节奏状态机（2日记忆 + K线分歧 + 高位/修复/高潮硬互斥）
        recent_2d_div = (name in prev_2d_div_names) or (super_theme in prev_2d_div_supers) or bool(km.get("div_2d_kline"))
        consec_up_days = 0
        for snap in reversed(prev_snaps):
            hit = next((it for it in snap if it["name"] == name or (it.get("super_theme") or _get_super_theme(it["name"])) == super_theme), None)
            if hit and ((hit.get("pct") or 0) >= 1.5 or _is_obj_ok(hit)):
                consec_up_days += 1
            else:
                break
        prev_was_div = bool(prev_last.get(name) and _is_div_item(prev_last[name]))
        is_climax_today = bool(
            ((breadth_pct or 0) >= 88.0 and (total_zt >= 85 or (pct is not None and pct >= 3.5)))
            or ((breadth_pct or 0) >= 92.0 and zt_cnt >= zt_req)
        )
        e30_lead = bool(e30_zt >= 2 or (early30_excess_pct is not None and early30_excess_pct >= 0.5))

        if dt_cnt >= zt_cnt and dt_cnt >= 2:
            rhythm_tag, rhythm_color = "🔴退潮派发", "red"
        elif dt_cnt >= 2 or (zb_cnt >= 4 and zb_rate >= 40.0):
            rhythm_tag, rhythm_color = "⚠内部撕裂", "red"
        elif zt_cnt >= 2 and late_ratio >= 0.65:
            rhythm_tag, rhythm_color = "⚠尾盘偷袭", "yellow"
        elif has_live_pct and (pct < 0.3 or (breadth_pct is not None and breadth_pct < 50.0)):
            if prev_was_div or effective_persist_days >= 2 or is_mature_cycle:
                rhythm_tag, rhythm_color = "🛡良性分歧(等企稳)", "yellow"
            else:
                rhythm_tag, rhythm_color = "⚡分歧洗盘", "yellow"
        elif recent_2d_div and has_live_pct and pct >= 1.5 and e30_lead:
            if is_climax_today:
                rhythm_tag, rhythm_color = ("⚡高位修复高潮(防兑现)" if cycle_pos_tag == "高位老周期" else "⚡修复即高潮(尾盘禁追)"), "yellow"
            else:
                rhythm_tag, rhythm_color = "🔄分歧转一致(买点窗)", "green"
        elif is_climax_today and (consec_up_days >= 1 or effective_persist_days >= 2 or is_mature_cycle):
            rhythm_tag, rhythm_color = ("🔥高位加速高潮(禁追高)" if cycle_pos_tag == "高位老周期" else "🔥加速高潮(禁追高)"), "yellow"
        elif (e30_zt >= 2 or (early30_excess_pct is not None and early30_excess_pct >= 0.6)) and (excess_pct or 0.0) >= 0.5:
            if macro_regime_key in ("crowded_break", "panic_left") and not (pct is not None and pct >= 1.5):
                rhythm_tag, rhythm_color = "⚖常态轮动", "gray"
            else:
                rhythm_tag, rhythm_color = "🚀早盘领涨", "green"
        else:
            rhythm_tag, rhythm_color = "⚖常态轮动", "gray"

        is_big_theme = (b["zt_amt_yi"] >= 20.0) or (amt_yi >= 350.0) or anchor_stable
        themes.append({
            "name": name,
            "super_theme": super_theme,
            "source": "同花顺概念" if ths_name else "核心概念",
            "sina_label": sina_fb.get("sina_label"),
            "ths_name": ths_name,
            "pct": pct,
            "bench_name": bench_name,
            "excess_pct": excess_pct,
            "amt_yi": round(amt_yi, 1),
            "amt_share_pct": amt_share_pct,
            "breadth_pct": breadth_pct,
            "up_cnt": tl.get("up"),
            "dn_cnt": tl.get("dn"),
            "zt_count": zt_cnt,
            "zt_amt_yi": round(b["zt_amt_yi"], 1),
            "max_lb": b["max_lb"],
            "early_zt": b["early_zt"],
            "early30_zt": e30_zt,
            "early30_eff_zt": e30_eff_zt,
            "early30_pct": e30_pct,
            "early30_excess_pct": early30_excess_pct,
            "late_zt": b["late_zt"],
            "zb_count": zb_cnt,
            "zb_rate": zb_rate,
            "dt_count": dt_cnt,
            "big_drop_count": bad_cnt,
            "bad_leaders": b["bad_leaders"][:3],
            "seal_yi": round(b["seal_yi"], 2),
            "lhb_count": b["lhb_count"],
            "lhb_net_wan": round(b["lhb_net_wan"], 1),
            "persist_days": persist_days,
            "obj_persist_days": obj_persist_days,
            "kline_persist_days": kline_persist_days,
            "effective_persist_days": effective_persist_days,
            "super_persist_days": super_persist_days,
            "board_ret5": board_ret5,
            "board_ret8": board_ret8,
            "board_ex5": board_ex5,
            "today_fade": bool(km.get("today_fade")),
            "amt_ratio_3d": km.get("amt_ratio_3d"),
            "is_mature_cycle": is_mature_cycle,
            "cycle_pos_tag": cycle_pos_tag,
            "seesaw_tag": seesaw_tag,
            "rhythm_tag": rhythm_tag,
            "rhythm_color": rhythm_color,
            "is_big_theme": is_big_theme,
            "score_capital": score_capital,
            "score_attack": score_attack,
            "score_capacity": score_capacity,
            "was_prev_injected": bool(b.get("was_prev_injected")),
            "attack_pass": attack_pass,
            "capacity_pass": capacity_pass,
            "anchor_label": anc.get("anchor_label", ""),
            "anchor_tip": anc.get("anchor_tip", ""),
            "anchor_cap_yi": anchor_cap_yi,
            "anchor_ret5": anchor_ret5,
            "anchor_stable": anchor_stable,
            "leader_code": l_code,
            "leader_name": l_name,
            "leaders_top": [f"{x['name']}({x['lb']}板/{x['first_time']})" for x in leaders[:4]],
            "zt_codes": b["zt_codes"],
            "score": s,
        })

    # 母题先聚合资金，再按增量资金总分排序聚簇（确保大母题内由真资金龙头代表，并记录最强细分分支）
    super_agg_all = {}
    for t in themes:
        st = t["super_theme"]
        sa = super_agg_all.setdefault(st, {
            "super_theme": st, "super_persist_days": t["super_persist_days"],
            "branches": [], "zt_set": set(), "max_amt_yi": 0.0, "max_lhb_wan": 0.0,
            "top_cap_score": 0.0, "top_score": 0.0, "rep_branch": t["name"],
            "best_branch": t["name"], "best_branch_ex": -999.0, "top_excess": None,
        })
        sa["super_persist_days"] = max(sa["super_persist_days"], t["super_persist_days"])
        sa["branches"].append(t["name"])
        sa["zt_set"].update(t.get("zt_codes") or [])
        sa["max_amt_yi"] = max(sa["max_amt_yi"], float(t.get("amt_yi") or 0.0))
        if (t.get("lhb_net_wan") or 0.0) > sa["max_lhb_wan"]:
            sa["max_lhb_wan"] = float(t["lhb_net_wan"])
        if (t.get("score_capital") or 0.0) > sa["top_cap_score"]:
            sa["top_cap_score"] = float(t["score_capital"])
        if t["score"] > sa["top_score"]:
            sa["top_score"] = t["score"]
            sa["rep_branch"] = t["name"]
        ex_v = t.get("excess_pct")
        if ex_v is not None and (sa["top_excess"] is None or ex_v > sa["top_excess"]):
            sa["top_excess"] = ex_v
        if (t.get("zt_count") or 0) >= 1 and ex_v is not None and ex_v > sa["best_branch_ex"]:
            sa["best_branch_ex"] = ex_v
            sa["best_branch"] = t["name"]

    for sa in super_agg_all.values():
        sa["super_capital_score"] = round(
            sa["top_cap_score"] * 0.65
            + min(20.0, len(sa["zt_set"]) * 1.8)
            + min(15.0, sa["max_lhb_wan"] / 8000.0),
            1,
        )

    for t in themes:
        t["super_capital_score"] = super_agg_all[t["super_theme"]]["super_capital_score"]

    themes.sort(key=lambda x: (x["score"], x["score_capital"]), reverse=True)
    cluster_reps = []
    for t in themes:
        nm = t["name"]
        st = t["super_theme"]
        zt_set = set(t.get("zt_codes") or [])
        t["sub_branches"] = []
        is_dup = False
        dup_rep = ""
        dup_ov = 0
        if not _INDEX_SUPPORT_PAT.search(nm):
            for rep in cluster_reps:
                if rep["super_theme"] == st:
                    is_dup, dup_rep, dup_ov = True, rep["name"], 100
                    if len(rep["ref"]["sub_branches"]) < 3:
                        rep["ref"]["sub_branches"].append(nm)
                    break
                r_set = rep["zt_set"]
                m_len = min(len(zt_set), len(r_set))
                if m_len >= 2:
                    ov = len(zt_set & r_set) / m_len
                    if ov >= 0.50:
                        is_dup, dup_rep, dup_ov = True, rep["name"], round(ov * 100)
                        if len(rep["ref"]["sub_branches"]) < 3:
                            rep["ref"]["sub_branches"].append(nm)
                        break
            if not is_dup:
                cluster_reps.append({"name": nm, "super_theme": st, "zt_set": zt_set, "ref": t})
        t["is_cluster_dup"] = is_dup
        t["cluster_rep"] = dup_rep
        t["cluster_overlap"] = dup_ov

    core_slots = 0
    for t in themes:
        nm = t["name"]
        cls_res, core_slots = _classify_theme_funnel(
            t, kline_map.get(nm), anchor_map.get(nm), (nm in prev_strong_names),
            core_slots, max_core_slots, total_zt,
        )
        t.update(cls_res)
        t["status_tag"] = t["tier_tag"]
        t["status_color"] = t["tier_color"]

    themes.sort(key=lambda x: (x["tier_prio"], -x["score"], -x["score_capital"]))
    funnel_counts = {
        "confirmed": sum(1 for x in themes if x.get("funnel_stage") == "confirmed"),
        "d1_watch": sum(1 for x in themes if x.get("funnel_stage") == "d1_watch"),
        "falsified": sum(1 for x in themes if x.get("funnel_stage") == "falsified"),
        "other": sum(1 for x in themes if x.get("funnel_stage") not in ("confirmed", "d1_watch", "falsified")),
    }
    # 确保已确认主线、D1 观察池、一日游证伪区均完整保留不被 [:28] 截断
    kept_themes = [x for x in themes if x.get("funnel_stage") in ("confirmed", "d1_watch", "falsified")]
    other_themes = [x for x in themes if x.get("funnel_stage") not in ("confirmed", "d1_watch", "falsified")]
    themes_out = kept_themes + other_themes[:max(0, 28 - len(kept_themes))]
    themes_out.sort(key=lambda x: (x["tier_prio"], -x["score"], -x["score_capital"]))

    # 汇总 Top 4 增量资金大母题摘要（排除纯证伪冷门母题，按增量资金聚合分排序）
    active_supers = [
        v for v in super_agg_all.values()
        if (len(v["zt_set"]) >= 1 or v["max_lhb_wan"] > 0 or v["top_cap_score"] >= 45.0)
        and not _INDEX_SUPPORT_PAT.search(v["super_theme"])
    ]
    super_summary = [
        {
            "super_theme": v["super_theme"],
            "super_persist_days": v["super_persist_days"],
            "super_capital_score": v["super_capital_score"],
            "total_amt_yi": round(v["max_amt_yi"], 1),
            "total_lhb_wan": round(v["max_lhb_wan"], 1),
            "branches": v["branches"][:3],
            "total_zt": len(v["zt_set"]),
            "rep_branch": v["rep_branch"],
            "best_branch": v["best_branch"],
            "top_excess_pct": v["top_excess"],
        }
        for v in sorted(active_supers, key=lambda x: x["super_capital_score"], reverse=True)[:4]
    ]

    _save_theme_snapshot(trade_date, themes)

    res = {
        "trade_date": trade_date,
        "lhb_date": lhb_day,
        "lhb_is_today": lhb_is_today,
        "market_bench": {
            "zz1000_pct": zz1000_pct,
            "hs300_pct": hs300_pct,
            "style_spread": style_spread,
            "total_zt": total_zt,
            "zt_req": zt_req,
            "lhb_is_today": lhb_is_today,
            "early30_slots": early30_slots,
            "regime_key": macro_regime_key,
            "cycle_stage": macro_cycle_stage,
            "max_core_slots": max_core_slots,
            "water_tier": theme_policy.get("water_tier", "healthy"),
            "macro_link_tip": theme_policy.get("link_tip", ""),
        },
        "super_summary": super_summary,
        "excluded_noise": excluded_noise[:12],
        "funnel_counts": funnel_counts,
        "themes": themes_out,
        "ths_all": ths_all,
        "lhb_resonance": lhb_res,
        "lhb_hotmoney": lhb_hot,
        "lhb_warning": lhb_warn,
        "ladder": ladder,
        "updated_at": dt.datetime.now().strftime("%H:%M:%S"),
    }
    _cache_set("scan_themes", res)
    return res


# ==================== 供给端暗雷日缓存（可转债/近期解禁/近期减持） ====================

def _get_supply_maps():
    today_s = dt.date.today().strftime("%Y%m%d")
    c = _cache_get(f"supply_maps_{today_s}", 43200)
    if c is not None:
        return c

    cb_set = set()
    unlock_map = {}
    reduce_map = {}

    def _fetch_cb():
        nonlocal cb_set
        for pno in range(1, 4):
            r = engine._sess().get(
                "https://datacenter-web.eastmoney.com/api/data/v1/get",
                params={
                    "reportName": "RPT_BOND_CB_LIST",
                    "columns": "SECURITY_CODE,CONVERT_STOCK_CODE,SECURITY_NAME_ABBR,DELIST_DATE",
                    "pageSize": "500",
                    "pageNumber": str(pno),
                    "sortColumns": "PUBLIC_START_DATE",
                    "sortTypes": "-1",
                },
                timeout=10,
            ).json()
            rows = (r.get("result") or {}).get("data") or []
            for row in rows:
                if not row.get("DELIST_DATE"):
                    sc = str(row.get("CONVERT_STOCK_CODE") or "").zfill(6)
                    if re.match(r"^\d{6}$", sc):
                        cb_set.add(sc)
            if len(rows) < 500:
                break

    def _fetch_unlock():
        nonlocal unlock_map
        t0 = dt.date.today().strftime("%Y%m%d")
        t1 = (dt.date.today() + dt.timedelta(days=45)).strftime("%Y%m%d")
        df = ak.stock_restricted_release_detail_em(start_date=t0, end_date=t1)
        if df is not None and len(df) > 0:
            for _, row in df.iterrows():
                sc = str(row.get("股票代码") or "").zfill(6)
                dt_s = str(row.get("解禁时间") or "")[:10]
                cap = _fnum(row.get("实际解禁市值"), 0.0)
                if re.match(r"^\d{6}$", sc) and sc not in unlock_map:
                    unlock_map[sc] = {"date": dt_s, "cap_yi": round(cap / 1e8, 2)}

    def _fetch_reduce():
        nonlocal reduce_map
        cutoff = (dt.date.today() - dt.timedelta(days=45)).strftime("%Y-%m-%d")
        r = engine._sess().get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params={
                "sortColumns": "END_DATE,SECURITY_CODE,EITIME",
                "sortTypes": "-1,-1,-1",
                "pageSize": "500",
                "pageNumber": "1",
                "reportName": "RPT_SHARE_HOLDER_INCREASE",
                "columns": "ALL",
                "source": "WEB",
                "client": "WEB",
                "filter": '(DIRECTION="减持")',
            },
            timeout=10,
        ).json()
        rows = (r.get("result") or {}).get("data") or []
        for row in rows:
            sc = str(row.get("SECURITY_CODE") or "").zfill(6)
            dstr = str(row.get("END_DATE") or row.get("NOTICE_DATE") or "")[:10]
            if dstr >= cutoff and re.match(r"^\d{6}$", sc) and sc not in reduce_map:
                rate = _fnum(row.get("CHANGE_RATE"), None)
                reduce_map[sc] = {"date": dstr, "rate": round(rate, 2) if rate is not None else None}

    with ThreadPoolExecutor(max_workers=3) as ex:
        for fn in (_fetch_cb, _fetch_unlock, _fetch_reduce):
            try:
                ex.submit(fn).result(timeout=15)
            except Exception:
                pass

    res = {"cb": sorted(cb_set), "unlock": unlock_map, "reduce": reduce_map}
    _cache_set(f"supply_maps_{today_s}", res)
    return res


# ==================== Layer 3 + 4 + A股7维度排雷：主线核心候选筛选 ====================

def _compute_chip_resistance(df, cur_price):
    """基于近120日成交量价格分箱计算上方套牢盘比例与最近阻力峰距离"""
    sub = df.tail(120)
    if len(sub) < 15 or not cur_price or cur_price <= 0:
        return {"overhang_pct": None, "nearest_peak_dist": None, "status": "yellow", "label": "🟡样本不足"}
    lo = float(sub["low"].min())
    hi = float(sub["high"].max())
    if hi <= lo:
        return {"overhang_pct": 0.0, "nearest_peak_dist": None, "status": "green", "label": "🟢解放无压"}
    bins = 24
    edges = np.linspace(lo, hi, bins + 1)
    tp = ((sub["high"] + sub["low"] + sub["close"]) / 3.0).to_numpy(dtype=float)
    vols = sub["volume"].to_numpy(dtype=float)
    bucket_vols = np.zeros(bins, dtype=float)
    idx = np.clip(np.digitize(tp, edges) - 1, 0, bins - 1)
    for b, v in zip(idx, vols):
        bucket_vols[b] += max(v, 0.0)
    tot_v = float(bucket_vols.sum())
    if tot_v <= 0:
        return {"overhang_pct": 0.0, "nearest_peak_dist": None, "status": "yellow", "label": "🟡无成交"}
    mids = (edges[:-1] + edges[1:]) / 2.0
    over_mask = mids > cur_price * 1.01
    overhang_pct = round(float(bucket_vols[over_mask].sum() / tot_v * 100.0), 1)
    peak_thresh = float(np.percentile(bucket_vols, 75))
    peak_dists = [((mids[i] / cur_price) - 1.0) * 100.0 for i in range(bins) if over_mask[i] and bucket_vols[i] >= peak_thresh and bucket_vols[i] > 0]
    nearest_dist = round(min(peak_dists), 1) if peak_dists else None
    if overhang_pct < 15.0:
        status, label = "green", f"🟢解放无压({overhang_pct}%)"
    elif overhang_pct >= 40.0 and (nearest_dist is not None and nearest_dist <= 8.0):
        status, label = "red", f"🔴近压重({overhang_pct}%/+{nearest_dist}%)"
    else:
        tail = f"/+{nearest_dist}%" if nearest_dist is not None else ""
        status, label = "yellow", f"🟡远压可控({overhang_pct}%{tail})"
    return {"overhang_pct": overhang_pct, "nearest_peak_dist": nearest_dist, "status": status, "label": label}


def _compute_a_dimensions(df, code):
    """计算监管严重异动红线、量化收割/骗炮率、股性(1年涨停与连板)、5日/10日/30日表现"""
    closes = df["close"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    vols = df["volume"].to_numpy(dtype=float)
    rets = df["ret"].to_numpy(dtype=float)

    ret5 = round((closes[-1] / closes[-6] - 1.0) * 100.0, 1) if len(closes) >= 6 and closes[-6] > 0 else 0.0
    ret10 = round((closes[-1] / closes[-11] - 1.0) * 100.0, 1) if len(closes) >= 11 and closes[-11] > 0 else 0.0
    ret30 = round((closes[-1] / closes[-31] - 1.0) * 100.0, 1) if len(closes) >= 31 and closes[-31] > 0 else 0.0

    # 1) 监管异动红线（10日+100% / 30日+200%）
    if ret10 >= 75.0 or ret30 >= 165.0:
        reg = {"status": "red", "label": f"🚨逼近异动(10日{ret10:+.0f}%)", "ret10": ret10, "ret30": ret30}
    elif ret10 >= 55.0 or ret30 >= 120.0:
        reg = {"status": "yellow", "label": f"⚠高位防监管(10日{ret10:+.0f}%)", "ret10": ret10, "ret30": ret30}
    else:
        reg = {"status": "green", "label": f"🟢安全(10日{ret10:+.0f}%)", "ret10": ret10, "ret30": ret30}

    # 2) 量化收割 / 冲高回落频率（温和预警，不硬否决）
    trap_cnt = 0
    if len(closes) >= 31:
        for i in range(len(closes) - 30, len(closes)):
            pc = closes[i - 1]
            if pc <= 0:
                continue
            if (highs[i] / pc - 1.0) >= 0.04 and ((highs[i] - closes[i]) / pc) >= 0.03:
                trap_cnt += 1
    if trap_cnt >= 6:
        quant = {"status": "yellow", "count": trap_cnt, "label": f"⚠高频回落({trap_cnt}次)"}
    elif trap_cnt >= 3:
        quant = {"status": "gray", "count": trap_cnt, "label": f"正常波动({trap_cnt}次)"}
    else:
        quant = {"status": "green", "count": trap_cnt, "label": f"🟢承接稳({trap_cnt}次)"}

    # 3) 股性 / 老情人辨识度（近250日涨停天数 + 最大连板）
    zt_thresh = 0.195 if code.startswith(("30", "68")) else 0.095
    zt_days, max_streak, cur_streak = 0, 0, 0
    for r in rets[-250:]:
        if not np.isnan(r) and r >= zt_thresh:
            zt_days += 1
            cur_streak += 1
            if cur_streak > max_streak:
                max_streak = cur_streak
        else:
            cur_streak = 0
    if zt_days >= 5 or max_streak >= 3:
        temp = {"status": "green", "zt_days": zt_days, "max_streak": max_streak, "label": f"🔥强股性({zt_days}板/连{max_streak})"}
    elif zt_days >= 2:
        temp = {"status": "yellow", "zt_days": zt_days, "max_streak": max_streak, "label": f"✨活跃({zt_days}板)"}
    else:
        temp = {"status": "gray", "zt_days": zt_days, "max_streak": max_streak, "label": f"偏稳({zt_days}板)"}

    # 4) 5日量比
    vol_ratio_5d = 1.0
    if len(vols) >= 6:
        prev5 = float(np.mean(vols[-6:-1]))
        if prev5 > 0:
            vol_ratio_5d = round(float(vols[-1]) / prev5, 2)

    return {"ret5": ret5, "ret10": ret10, "ret30": ret30, "reg_risk": reg, "quant_trap": quant, "temperament": temp, "vol_ratio_5d": vol_ratio_5d}


def _sina_node_stocks(sina_label, limit=30):
    if not sina_label:
        return []
    try:
        r = engine._sess().get(
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
            params={"page": "1", "num": str(limit), "sort": "amount", "asc": "0", "node": sina_label},
            timeout=8,
        )
        data = r.json() if r.status_code == 200 else []
        out = []
        for it in (data or []):
            c = str(it.get("code") or "").strip()
            nm = str(it.get("name") or c)
            if re.match(r"^(00|30|60|68)\d{4}$", c) and ("ST" not in nm.upper()) and ("退" not in nm):
                out.append({"code": c, "name": nm, "amt_yi": round(float(it.get("amount") or 0) / 1e8, 2)})
        return out
    except Exception:
        return []


def screen_candidates(theme_items, progress_cb=None):
    def prog(msg, pct):
        if progress_cb:
            progress_cb(msg, pct)

    prog("加载全市场主题与龙虎榜映射…", 8)
    ctx = engine.Ctx()
    ov_themes = scan_themes()
    trade_date = ov_themes["trade_date"]
    ths_all = ov_themes.get("ths_all") or engine.ths_names(ctx)
    ths_set = set(ths_all)

    # 重建今日涨停映射与近期龙虎榜映射
    zt_map = {}
    for grp in ov_themes.get("ladder") or []:
        for s in grp.get("stocks") or []:
            zt_map[s["code"]] = s
    df_lhb, lhb_day = _fetch_lhb_recent(trade_date)
    _, _, _, lhb_map = _build_lhb_panels(df_lhb, lhb_day)

    # 收集选中主线的真实成分股（最多3个主线，总候选不超过24只）
    prog("拉取所选主线真实成分股…", 20)
    cand_meta = {}  # code -> {name, theme, tag_prio}
    theme_names = []
    spot_lookup = {t["name"]: t for t in (ov_themes.get("themes") or [])}

    fcap_map = {}
    per_theme_cands = {}
    for item in (theme_items or [])[:3]:
        tname = item.strip() if isinstance(item, str) else str(item.get("name") or "").strip()
        if not tname:
            continue
        tinfo = spot_lookup.get(tname, {})
        if isinstance(item, str):
            sina_label = tinfo.get("sina_label")
            ths_name = tinfo.get("ths_name") or (tname if tname in ths_set else None)
            zt_codes = tinfo.get("zt_codes") or []
        else:
            sina_label = item.get("sina_label") or tinfo.get("sina_label")
            ths_name = item.get("ths_name") or (tname if tname in ths_set else tinfo.get("ths_name"))
            zt_codes = item.get("zt_codes") or tinfo.get("zt_codes") or []
        theme_names.append(tname)
        local_mp = per_theme_cands.setdefault(tname, {})

        # 1) 真实归因命中的涨停核心标的优先入池（按连板与首封排序）
        zt_sorted = sorted(
            [zt_map[c] for c in zt_codes if c in zt_map],
            key=lambda x: (-x["lb"], x["first_raw"] or "999999", -x["amt_yi"]),
        )
        for s in zt_sorted:
            c = s["code"]
            if c not in local_mp:
                local_mp[c] = {"code": c, "name": s["name"], "theme": tname, "prio": 3.0 + min(s["lb"] * 0.1, 0.5)}
        if not zt_codes:
            for c, s in zt_map.items():
                if tname in s.get("industry", "") or s["industry"] in tname:
                    if c not in local_mp:
                        local_mp[c] = {"code": c, "name": s["name"], "theme": tname, "prio": 3.0}

        # 2) 新浪高成交大中盘核心（前5只高优先级，防止多选板块时中军被涨停数挤掉）
        if sina_label:
            s_amt_rows = _sina_node_top_by_amount(sina_label, limit=15)
            for idx_s, s in enumerate(s_amt_rows):
                if s.get("nmc_yi"):
                    fcap_map[s["code"]] = s["nmc_yi"]
                prio_v = 2.8 if (idx_s < 4 and (s.get("nmc_yi") is None or s["nmc_yi"] >= 80.0)) else 1.2
                if s["code"] not in local_mp:
                    local_mp[s["code"]] = {"code": s["code"], "name": s["name"], "theme": tname, "prio": prio_v}
                elif prio_v > local_mp[s["code"]]["prio"]:
                    local_mp[s["code"]]["prio"] = max(local_mp[s["code"]]["prio"], prio_v)

        # 3) 同花顺前排核心成分
        if ths_name:
            for p in engine.ths_concept_top_peers(ctx, ths_name) or []:
                c, nm = p["代码"], p["名称"]
                if re.match(r"^(00|30|60|68)\d{4}$", c) and ("ST" not in nm.upper()) and ("退" not in nm):
                    if c not in local_mp:
                        local_mp[c] = {"code": c, "name": nm, "theme": tname, "prio": 2.0}

        # 4) 兜底新浪概念成分股
        if not sina_label and not ths_name:
            matched, peers = engine.sina_concept_peers(ctx, [tname], limit=25)
            for p in peers or []:
                c, nm = p["代码"], p["名称"]
                if re.match(r"^(00|30|60|68)\d{4}$", c) and ("ST" not in nm.upper()) and ("退" not in nm):
                    if c not in local_mp:
                        local_mp[c] = {"code": c, "name": nm, "theme": tname, "prio": 1.0}

    # 按所选板块均衡轮转分配至多 24 只，同时对「大垃圾桶概念」剔除无细分/主营背书的跨界蹭概念股
    junk_themes = [tn for tn in theme_names if tn in _JUNK_BUCKET_RULES]
    if junk_themes:
        j_codes = sorted({c for tn in junk_themes for c in per_theme_cands.get(tn, {}).keys()})
        j_cmaps = _batch_stock_concepts(j_codes, ctx) if j_codes else {}
        for tn in junk_themes:
            mp = per_theme_cands.get(tn) or {}
            kept = {}
            for c, it in mp.items():
                all_ns = [cn for cn, _ in (j_cmaps.get(c) or [])] + [rw for _, rw in (j_cmaps.get(c) or [])]
                ind = (zt_map.get(c) or {}).get("industry") or ""
                if _passes_junk_bucket(tn, all_ns, industry=ind):
                    kept[c] = it
            if kept:
                per_theme_cands[tn] = kept

    n_th = max(1, len(theme_names))
    per_lists = {tn: sorted(per_theme_cands[tn].values(), key=lambda x: x["prio"], reverse=True) for tn in theme_names}
    ordered = []
    idx_pos = 0
    while len(ordered) < 24:
        progressed = False
        for tn in theme_names:
            lst = per_lists.get(tn) or []
            if idx_pos < len(lst):
                it = lst[idx_pos]
                if it["code"] not in cand_meta:
                    cand_meta[it["code"]] = it
                    ordered.append(it)
                    if len(ordered) >= 24:
                        break
                progressed = True
        if not progressed:
            break
        idx_pos += 1
    codes = [x["code"] for x in ordered]
    if not codes:
        return {"themes": theme_names, "total": 0, "candidates": [], "generated_at": dt.datetime.now().strftime("%H:%M:%S")}

    prog(f"批量获取 {len(codes)} 只标的行情与供给雷区…", 38)
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_q = ex.submit(engine.em_quotes_batch, codes)
        f_sup = ex.submit(_get_supply_maps)
        quotes = f_q.result()
        supply_maps = f_sup.result()

    # 并发获取250个交易日历史数据（筹码120日 + 股性250日 + 异动/骗炮）
    prog(f"并发拉取 {len(codes)} 只标的日线数据计算筹码与股性…", 55)
    start_d = (dt.date.today() - dt.timedelta(days=400)).strftime("%Y%m%d")
    end_d = dt.date.today().strftime("%Y%m%d")

    def _get_daily(c):
        try:
            return engine.daily(ctx, c, start_d, end_d)
        except Exception:
            return None

    dailies = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, df in zip(codes, ex.map(_get_daily, codes)):
            if df is not None and len(df) >= 20:
                dailies[c] = df

    prog("综合计算角色分层、筹码阻力、资金共识与排雷…", 82)
    cb_set = set(supply_maps.get("cb") or [])
    unlock_map = supply_maps.get("unlock") or {}
    reduce_map = supply_maps.get("reduce") or {}

    # 第一遍汇总关键横截面阈值（中军成交额门槛、最高连板/最高5日涨幅）
    valid_amts = sorted([(quotes.get(c) or {}).get("amount_yi") or 0.0 for c in codes], reverse=True)
    amt_p20 = valid_amts[max(0, len(valid_amts) // 5 - 1)] if valid_amts else 15.0
    amt_mid_floor = max(12.0, amt_p20)

    raw_rows = []
    for meta in ordered:
        c = meta["code"]
        q = quotes.get(c) or {}
        df = dailies.get(c)
        if df is None and not q:
            continue
        price = q.get("price") or (float(df["close"].iloc[-1]) if df is not None else None)
        pct = q.get("pct")
        if pct is None and df is not None and len(df) >= 2:
            pct = round(float(df["ret"].iloc[-1]) * 100.0, 2)
        amt_yi = q.get("amount_yi")
        if amt_yi is None and df is not None and "amount" in df.columns:
            amt_yi = round(float(df["amount"].iloc[-1]) / 1e8, 2)
        wp, np_ = q.get("wp") or 0, q.get("np") or 0
        outer_ratio = round(wp / (wp + np_) * 100.0, 1) if (wp + np_) > 0 else None

        zt_info = zt_map.get(c)
        lb_cnt = zt_info["lb"] if zt_info else 0
        seal_yi = zt_info["seal_yi"] if zt_info else 0.0
        first_time = zt_info["first_time"] if zt_info else ""
        first_raw = str((zt_info or {}).get("first_raw") or "").replace(":", "").zfill(6) if zt_info else ""
        is_early30 = bool(lb_cnt >= 1 and first_raw and first_raw <= "100000")
        lhb_info = lhb_map.get(c)

        fcap_yi = fcap_map.get(c)
        if fcap_yi is None:
            to_v = q.get("turnover") or 0.0
            if to_v > 0.05 and amt_yi:
                fcap_yi = round(amt_yi / (to_v / 100.0), 1)
        above_ma5 = True
        benign_div = False
        benign_div_label = ""
        if df is not None and len(df) >= 6 and price:
            ma5_s = df["close"].rolling(5).mean()
            ma5_v = float(ma5_s.iloc[-1])
            above_ma5 = bool(price >= ma5_v * 0.985)
            # 个股级近5日良性分歧探测（长上影≥3% / 大涨次日温和回踩 / 回踩5日线拉回站稳）
            if above_ma5:
                for k in range(len(df) - 1, max(1, len(df) - 6), -1):
                    c_k = float(df["close"].iloc[k])
                    pc_k = float(df["close"].iloc[k - 1])
                    o_k = float(df["open"].iloc[k]) if "open" in df.columns else c_k
                    h_k = float(df["high"].iloc[k]) if "high" in df.columns else c_k
                    l_k = float(df["low"].iloc[k]) if "low" in df.columns else c_k
                    if pc_k <= 0:
                        continue
                    r_k = (c_k / pc_k - 1.0) * 100.0
                    up_k = (h_k - max(o_k, c_k)) / pc_k * 100.0
                    prev_r = ((pc_k / float(df["close"].iloc[k - 2])) - 1.0) * 100.0 if k >= 2 and float(df["close"].iloc[k - 2]) > 0 else 0.0
                    m5_k = ma5_s.iloc[k]
                    if up_k >= 3.0:
                        benign_div, benign_div_label = True, "🛡良性分歧(上影洗盘)"
                        break
                    if r_k <= -1.5 and prev_r >= 3.0:
                        benign_div, benign_div_label = True, "🛡良性分歧(回踩承接)"
                        break
                    if pd.notna(m5_k) and l_k <= float(m5_k) * 1.01 and c_k >= float(m5_k) * 0.99:
                        benign_div, benign_div_label = True, "🛡良性分歧(回踩5日稳)"
                        break
        elif df is not None and len(df) >= 5 and price:
            ma5_v = float(df["close"].tail(5).mean())
            above_ma5 = bool(price >= ma5_v * 0.985)

        chip = _compute_chip_resistance(df, price) if df is not None else {"overhang_pct": None, "nearest_peak_dist": None, "status": "yellow", "label": "🟡无日线"}
        adim = _compute_a_dimensions(df, c) if df is not None else {
            "ret5": 0.0, "ret10": 0.0, "ret30": 0.0, "vol_ratio_5d": 1.0,
            "reg_risk": {"status": "yellow", "label": "无日线", "ret10": 0, "ret30": 0},
            "quant_trap": {"status": "yellow", "count": 0, "label": "无日线"},
            "temperament": {"status": "gray", "zt_days": 0, "max_streak": 0, "label": "无日线"},
        }

        # 资金强度 & 共识
        lhb_tag = ""
        lhb_net_wan = 0.0
        if lhb_info:
            lhb_net_wan = lhb_info["net_wan"]
            if "机构买入" in lhb_info["desc"] and lhb_net_wan > 0:
                lhb_tag = f"🔥机构+游资({lhb_net_wan:+.0f}万)"
            elif lhb_net_wan > 0:
                lhb_tag = f"⚡榜买{lhb_net_wan:+.0f}万"
            else:
                lhb_tag = f"⚠榜卖{lhb_net_wan:+.0f}万"

        has_consensus = bool(
            (lhb_net_wan > 0)
            or (seal_yi >= 0.5)
            or (adim["vol_ratio_5d"] >= 1.5 and (outer_ratio is None or outer_ratio >= 53.0))
        )

        # 供给暗雷
        supply_tags = []
        if c in cb_set:
            supply_tags.append("⚡可转债")
        if c in unlock_map:
            supply_tags.append(f"💣解禁({unlock_map[c]['date'][5:]})")
        if c in reduce_map:
            supply_tags.append(f"💣减持({reduce_map[c]['date'][5:]})")
        has_supply_risk = bool((c in unlock_map) or (c in reduce_map))

        raw_rows.append({
            "code": c,
            "name": q.get("name") or meta["name"],
            "theme": meta["theme"],
            "price": round(price, 2) if price is not None else None,
            "pct": round(pct, 2) if pct is not None else 0.0,
            "amt_yi": amt_yi or 0.0,
            "fcap_yi": fcap_yi,
            "above_ma5": above_ma5,
            "vol_ratio_5d": adim["vol_ratio_5d"],
            "outer_ratio": outer_ratio,
            "lb": lb_cnt,
            "first_time": first_time,
            "is_early30": is_early30,
            "is_20cm": c.startswith(("30", "68")),
            "seal_yi": seal_yi,
            "lhb_tag": lhb_tag,
            "lhb_net_wan": lhb_net_wan,
            "has_consensus": has_consensus,
            "benign_div": benign_div,
            "benign_div_label": benign_div_label,
            "ret5": adim["ret5"],
            "chip": chip,
            "reg_risk": adim["reg_risk"],
            "quant_trap": adim["quant_trap"],
            "temperament": adim["temperament"],
            "supply_tags": supply_tags,
            "has_supply_risk": has_supply_risk,
        })

    # 第二遍：按所属板块独立判定「🔥领涨」与「🛡中军」双标记（互不覆盖、多板块不串味）
    by_theme_rows = {}
    for r in raw_rows:
        by_theme_rows.setdefault(r["theme"], []).append(r)

    for th_nm, t_rows in by_theme_rows.items():
        t_max_lb = max((x["lb"] for x in t_rows), default=0)
        t_max_ret5 = max((x["ret5"] for x in t_rows), default=0.0)
        top_pct_codes = {x["code"] for x in sorted(t_rows, key=lambda x: x["pct"], reverse=True)[:2] if x["pct"] >= 6.0}
        # 中军候选：优先 80~3000 亿大中盘高成交前3（缺失市值时用成交额前2兜底）
        mid_pool = [x for x in t_rows if x.get("fcap_yi") is not None and 80.0 <= x["fcap_yi"] <= 3000.0]
        amt_ranked = sorted(mid_pool or t_rows, key=lambda x: x["amt_yi"], reverse=True)
        anchor_top_codes = {x["code"] for x in amt_ranked[:3] if x["amt_yi"] >= 8.0}

        for r in t_rows:
            is_leader = bool(
                (r["lb"] >= 2 and r["lb"] == t_max_lb)
                or r["is_early30"]
                or (r["code"] in top_pct_codes)
                or (r["lb"] >= 1 and r["ret5"] >= max(15.0, t_max_ret5 * 0.85))
            )
            is_anchor = bool(
                (r["code"] in anchor_top_codes)
                and (r["above_ma5"] or r["ret5"] >= 0.0)
            )
            r["is_leader"] = is_leader
            r["is_anchor"] = is_anchor

            badges = []
            if is_leader:
                if r["lb"] >= 2 and r["lb"] == t_max_lb:
                    badges.append({"text": f"🔥领涨·{r['lb']}板", "color": "red"})
                elif r["is_early30"]:
                    badges.append({"text": "🔥早盘领涨", "color": "red"})
                else:
                    badges.append({"text": "🔥领涨", "color": "red"})
            if is_anchor:
                badges.append({"text": "🛡中军", "color": "yellow"})

            # 保持兼容的 role / role_key（支持综合评分与旧引用，不设 20cm 特权）
            if is_leader and (r["lb"] >= 2 or r["ret5"] >= 15.0):
                role, role_key = badges[0]["text"], "dragon"
            elif is_anchor:
                role, role_key = "🛡容量中军", "core"
            elif is_leader or r["pct"] >= 3.0 or r["ret5"] >= 8.0:
                role, role_key = ("🔥领涨前排" if is_leader else "📌核心跟涨"), "follow"
            else:
                role, role_key = "后排跟风", "tail"
            if not badges:
                badges.append({"text": role, "color": "gray"})

            r["role"] = role
            r["role_key"] = role_key
            r["role_badges"] = badges

            # 综合评分（0-100）
            s = 50.0
            s += {"dragon": 20, "core": 16, "vanguard": 15, "follow": 8, "tail": -6}[role_key]
            if is_leader and is_anchor:
                s += 6
            s += {"green": 12, "yellow": 3, "red": -14}[r["chip"]["status"]]
            if r["has_consensus"]:
                s += 10
            if r["temperament"]["status"] == "green":
                s += 8
            elif r["temperament"]["status"] == "yellow":
                s += 4
            if r["reg_risk"]["status"] == "red":
                s -= 14
            elif r["reg_risk"]["status"] == "yellow":
                s -= 5
            if r["quant_trap"]["status"] == "yellow":
                s -= 4
            if r["has_supply_risk"]:
                s -= 12
            r["score"] = int(max(0, min(100, round(s))))

    raw_rows.sort(key=lambda x: x["score"], reverse=True)
    prog("筛选完成", 100)
    return {
        "themes": theme_names,
        "total": len(raw_rows),
        "candidates": raw_rows,
        "generated_at": dt.datetime.now().strftime("%H:%M:%S"),
    }


# ==================== Layer 5: 核心观察池（09:25 竞价 & 盘中异动雷达） ====================

def watchlist_load(watch_file=None):
    path = watch_file or WATCH_FILE
    with _LOCK:
        if not os.path.exists(path):
            return []
        try:
            data = json.load(open(path, "r", encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def watchlist_save(items, watch_file=None):
    path = watch_file or WATCH_FILE
    with _LOCK:
        json.dump(items[:15], open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _build_watch_static_ctx(code, market, q=None, role=""):
    """第1层：构造正交的盘前静态底座变量（流通市值、昨换手、轨道硬分叉、昨分歧、5日涨幅、核心身位）"""
    today_s = dt.date.today().strftime("%Y-%m-%d")
    is_20cm = code.startswith(("30", "68")) if market == "A" else False
    if market == "HK":
        return {
            "ctx_date": today_s,
            "track": "hk",
            "cap_tier": "large",
            "float_cap_yi": None,
            "prev_amt_yi": (q or {}).get("amount_yi"),
            "prev_turnover": None,
            "prev_ret": (q or {}).get("pct") or 0.0,
            "prev_is_yizi": False,
            "prev_div": False,
            "run5_pct": 0.0,
            "is_20cm": False,
            "is_core_role": True,
        }

    prev_amt_yi = None
    prev_turnover = None
    float_cap_yi = None
    prev_ret = 0.0
    prev_is_yizi = False
    prev_div = False
    run5_pct = 0.0

    try:
        ctx = engine.Ctx()
        start_d = (dt.date.today() - dt.timedelta(days=25)).strftime("%Y%m%d")
        end_d = dt.date.today().strftime("%Y%m%d")
        df = engine.daily(ctx, code, start_d, end_d)
        if df is not None and len(df) >= 2:
            last_ds = df.index[-1].strftime("%Y-%m-%d")
            ref_idx = -2 if (q and q.get("date") == last_ds and len(df) >= 2) else -1
            row = df.iloc[ref_idx]
            prev_amt_yi = round(float(row["amount"]) / 1e8, 2) if "amount" in df.columns else None
            if "turnover" in df.columns and pd.notna(row["turnover"]):
                raw_to = float(row["turnover"])
                prev_turnover = round(raw_to if raw_to > 1.5 else raw_to * 100.0, 2)
            if prev_amt_yi and prev_turnover and prev_turnover > 0.05:
                float_cap_yi = round(prev_amt_yi / (prev_turnover / 100.0), 1)
            r_val = float(row["ret"]) * 100.0 if pd.notna(row["ret"]) else 0.0
            prev_ret = round(r_val, 2)
            hi, lo, op, cl = float(row["high"]), float(row["low"]), float(row["open"]), float(row["close"])
            prev_is_yizi = bool(
                (hi == lo and hi > 0)
                or (prev_turnover is not None and prev_turnover < 2.5)
                or (prev_amt_yi is not None and prev_amt_yi < 2.0)
            )
            pos_ref = len(df) + ref_idx if ref_idx < 0 else ref_idx
            if pos_ref >= 1:
                pre_c = float(df["close"].iloc[pos_ref - 1])
                if pre_c > 0:
                    upper_sh = (hi - max(op, cl)) / pre_c * 100.0
                    touched_zt = (hi / pre_c - 1.0) >= (0.193 if is_20cm else 0.095)
                    zt_failed = touched_zt and prev_ret < (19.0 if is_20cm else 9.3)
                    prev_div = bool((upper_sh >= 3.5) or zt_failed or (prev_ret <= -1.5 and (prev_amt_yi or 0) >= 3.0))
            if pos_ref >= 5:
                c5 = float(df["close"].iloc[pos_ref - 5])
                if c5 > 0:
                    run5_pct = round((cl / c5 - 1.0) * 100.0, 1)
    except Exception:
        pass

    if prev_amt_yi is None and q and q.get("amount_yi"):
        prev_amt_yi = q.get("amount_yi")
    if prev_turnover is None and q and q.get("turnover"):
        prev_turnover = q.get("turnover")
    if float_cap_yi is None and prev_amt_yi and prev_turnover and prev_turnover > 0.05:
        float_cap_yi = round(prev_amt_yi / (prev_turnover / 100.0), 1)

    if float_cap_yi is not None:
        cap_tier = "small" if float_cap_yi < 60.0 else ("mid" if float_cap_yi < 250.0 else "large")
    else:
        pa = prev_amt_yi or 0.0
        cap_tier = "small" if pa < 10.0 else ("mid" if pa < 35.0 else "large")

    is_core_role = bool(
        (role in ("dragon", "core", "vanguard"))
        or (cap_tier == "large")
        or ((prev_amt_yi or 0.0) >= 20.0)
        or (prev_ret >= (19.0 if is_20cm else 9.5))
    )
    return {
        "ctx_date": today_s,
        "track": "yizi" if prev_is_yizi else "normal",
        "cap_tier": cap_tier,
        "float_cap_yi": float_cap_yi,
        "prev_amt_yi": prev_amt_yi,
        "prev_turnover": prev_turnover,
        "prev_ret": prev_ret,
        "prev_is_yizi": prev_is_yizi,
        "prev_div": prev_div,
        "run5_pct": run5_pct,
        "is_20cm": is_20cm,
        "is_core_role": is_core_role,
    }


def watchlist_add(query, theme="", note="", role="", watch_file=None):
    code, market, resolved_name = engine.resolve_stock(query)
    if not code:
        return None, f"未识别代码或名称：{query}"
    items = watchlist_load(watch_file)
    existing = next((x for x in items if x["code"] == code), None)
    if existing:
        if theme:
            existing["theme"] = theme
        if note:
            existing["note"] = note
        if role:
            existing["role"] = role
            if role in ("dragon", "core", "vanguard"):
                existing["is_core_role"] = True
        watchlist_save(items, watch_file)
        return existing, None
    if len(items) >= 15:
        return None, "核心观察池上限 15 只，请先移除不关注的标的"

    q = engine.hk_quotes_batch([code]).get(code) if market == "HK" else engine.em_quote(code)
    name = (q or {}).get("name") or resolved_name or code
    sctx = _build_watch_static_ctx(code, market or "A", q=q, role=role)

    item = {
        "code": code,
        "name": name,
        "market": market or "A",
        "theme": str(theme or "").strip(),
        "note": str(note or "").strip(),
        "role": str(role or "").strip(),
        "added_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        **sctx,
    }
    items.insert(0, item)
    watchlist_save(items, watch_file)
    return item, None


def watchlist_remove(code, watch_file=None):
    c = str(code or "").strip()
    items = [x for x in watchlist_load(watch_file) if x["code"] != c]
    watchlist_save(items, watch_file)
    return items


def _elapsed_trade_minutes(now_dt):
    hm = now_dt.hour * 60 + now_dt.minute
    if hm < 9 * 60 + 30 or hm >= 15 * 60:
        return 240
    if hm <= 11 * 60 + 30:
        return max(5, hm - (9 * 60 + 30))
    if hm < 13 * 60:
        return 120
    return 120 + max(1, hm - 13 * 60)


_ECO_META = {
    "panic": ("🔴恐慌踩踏", "red", 0.75, 0.45),
    "broad_bull": ("🟢增量普涨", "green", 1.25, 0.70),
    "cluster": ("🟡抱团取暖", "yellow", 0.85, 0.50),
    "diverge": ("🟠普涨转分歧", "yellow", 1.00, 0.60),
}


def _auction_macro_vector(eco_override=None, macro_in=None, qt_in=None, hm_in=None):
    """第2层：全市场 09:25 宏观量价向量与互斥四态生态机（严禁读取个人观察池）"""
    macro = macro_in if macro_in is not None else (macro_overview(refresh=False) or {})
    if qt_in is not None:
        qt_map = qt_in
    else:
        try:
            qt_map = _fetch_qt_anchors()
        except Exception:
            qt_map = {}

    now_dt = dt.datetime.now()
    hm = hm_in if hm_in is not None else (now_dt.hour * 60 + now_dt.minute)
    in_auction_window = (9 * 60 + 15) <= hm <= (9 * 60 + 30)

    base_mkt_amt_yi = float(macro.get("total_amt_yi") or 15000.0)
    liq_factor = round(max(0.55, min(1.65, base_mkt_amt_yi / 15000.0)), 2)
    vol_ratio_5d = macro.get("vol_ratio_5d") or 1.0
    dt_cnt = (macro.get("sentiment") or {}).get("dt") or 0
    cycle_stage = macro.get("cycle_stage") or "存量震荡轮动"
    regime_key = macro.get("regime_key") or ""

    idx_opens = [qt_map[k]["open_pct"] for k in ("sh000001", "sz399001", "sh000852") if qt_map.get(k) and qt_map[k].get("open_pct") is not None]
    idx_open_pct = round(sum(idx_opens) / len(idx_opens), 2) if idx_opens else 0.0
    sh_amt = (qt_map.get("sh000001") or {}).get("amount_yi") or 0.0
    sz_amt = (qt_map.get("sz399001") or {}).get("amount_yi") or 0.0
    live_two_yi = round(sh_amt + sz_amt, 1)
    mkt_auc_ratio = round(live_two_yi / max(base_mkt_amt_yi, 5000.0) * 100.0, 2) if in_auction_window else None

    if eco_override in _ECO_META:
        eco_state = eco_override
        eco_auto = False
        reason = "已手动切换测试/观察该市场生态"
    else:
        eco_auto = True
        if idx_open_pct <= -0.8 or (dt_cnt >= 35 and idx_open_pct <= -0.3) or (regime_key in ("crowded_break", "panic_left") and idx_open_pct < -0.2):
            eco_state = "panic"
            reason = f"宽基平均低开 {idx_open_pct:+.2f}% · 跌停 {dt_cnt} 家 · {cycle_stage} → 恐慌抛压，仅放行核心抗跌"
        elif (((in_auction_window and (mkt_auc_ratio or 0) >= 1.30) or (not in_auction_window and base_mkt_amt_yi >= 19000 and vol_ratio_5d >= 1.05))
              and idx_open_pct >= -0.25 and dt_cnt < 25 and regime_key not in ("crowded_break", "panic_left")):
            eco_state = "broad_bull"
            reason = f"市场水量 {base_mkt_amt_yi:.0f}亿(5日{vol_ratio_5d}x) · 开盘{idx_open_pct:+.2f}% → 增量普涨，放行共振弱转强"
        elif (
            regime_key in ("crowded_break", "panic_left", "shrink_climax", "res_stall", "quant_fan")
            or cycle_stage in ("退潮防御", "分歧震荡", "存量震荡轮动", "🌪量化电风扇期")
            or dt_cnt >= 18 or vol_ratio_5d <= 0.90 or base_mkt_amt_yi < 12000
        ):
            eco_state = "cluster"
            reason = f"两市{base_mkt_amt_yi:.0f}亿(5日{vol_ratio_5d}x) · 跌停{dt_cnt} · {cycle_stage} → 存量抱团/控仓，只认前排核心"
        else:
            eco_state = "diverge"
            reason = f"两市{base_mkt_amt_yi:.0f}亿(5日{vol_ratio_5d}x) · 跌停{dt_cnt} · {cycle_stage} → 均衡分歧，标准门槛"

    eco_label, eco_color, scale, open_hi_norm = _ECO_META[eco_state]
    return {
        "eco_state": eco_state,
        "eco_label": eco_label,
        "eco_color": eco_color,
        "eco_auto": eco_auto,
        "scale": scale,
        "open_hi_norm": open_hi_norm,
        "liq_factor": liq_factor,
        "base_mkt_amt_yi": base_mkt_amt_yi,
        "vol_ratio_5d": vol_ratio_5d,
        "idx_open_pct": idx_open_pct,
        "mkt_auc_ratio": mkt_auc_ratio,
        "in_auction_window": in_auction_window,
        "regime_key": regime_key,
        "is_quant_fan": (regime_key == "quant_fan"),
        "reason": reason,
    }


def _eval_auction_signal(r, q, macro_vec):
    """第3层 + 第4层：双轨硬隔离 + 风险优先 8 级竞价信号判定（彻底取代旧 5% 规则）"""
    track = r.get("track") or "normal"
    cap_tier = r.get("cap_tier") or "mid"
    is_20cm = bool(r.get("is_20cm"))
    prev_div = bool(r.get("prev_div"))
    run5_pct = float(r.get("run5_pct") or 0.0)
    prev_to = r.get("prev_turnover")
    is_core = bool(r.get("is_core_role"))
    prev_amt_yi = r.get("prev_amt_yi") or 0.0
    float_cap_yi = r.get("float_cap_yi")

    eco_state = macro_vec["eco_state"]
    scale = macro_vec["scale"]
    open_hi_norm = macro_vec["open_hi_norm"]
    liq_factor = macro_vec["liq_factor"]

    five = (q or {}).get("five") or {}
    asks = five.get("asks") or []
    bids = five.get("bids") or []
    ask1_vol = (asks[-1].get("vol") or 0) if asks else None
    bid1_vol = (bids[0].get("vol") or 0) if bids else 0
    is_yizi_seal = bool(r.get("is_zt") and ask1_vol == 0 and bid1_vol > 0)
    seal_yi = round(bid1_vol * 100.0 * (r.get("price") or 0.0) / 1e8, 2) if (bid1_vol > 0 and r.get("price")) else 0.0

    auc_to = (q or {}).get("turnover")
    if auc_to is None and float_cap_yi and float_cap_yi > 0 and r.get("amount_yi"):
        auc_to = round(r["amount_yi"] / float_cap_yi * 100.0, 2)
    r["auc_turnover"] = auc_to
    r["seal_yi"] = seal_yi
    r["is_yizi_seal"] = is_yizi_seal

    limit_band = 20.0 if is_20cm else 10.0
    open_pct = r.get("open_pct") or 0.0
    norm_open = open_pct / limit_band
    auc_wan = r.get("auction_amt_wan") or 0.0
    min_wan_base = {"yizi": 800, "small": 1500, "mid": 3500, "large": 10000}.get(track if track == "yizi" else cap_tier, 3000)
    min_wan = round(min_wan_base * liq_factor)
    amt_ok = auc_wan >= min_wan

    # 轨道 A：竞价直接涨停一字封死
    if is_yizi_seal:
        r["burst_ratio_display"] = None if track == "yizi" else r.get("burst_ratio")
        r["threshold_hint"] = f"封单{seal_yi}亿"
        if seal_yi >= max(1.5, prev_amt_yi * 0.4):
            r["signal"], r["sig_color"] = "🔒强势一字", "green"
            r["sig_reason"] = f"竞价一字封死且封单 {seal_yi}亿 充足（参考门槛 {max(1.5, prev_amt_yi * 0.4):.1f}亿）"
        else:
            r["signal"], r["sig_color"] = "🟡弱封防开板", "yellow"
            r["sig_reason"] = f"一字封单仅 {seal_yi}亿，谨防开盘砸开"
        return

    # 轨道 B：昨日缩量一字/地量轨（硬隔离竞昨比，严禁用 burst_ratio 判断）
    if track == "yizi":
        r["burst_ratio"] = None
        to_lo = round(1.5 * scale, 1)
        to_hi = round(5.0 * scale, 1)
        to_over = round(7.0 * scale, 1)
        r["threshold_hint"] = f"换手{to_lo}-{to_hi}%/透支{to_over}%"
        to_v = auc_to or 0.0
        if norm_open <= -0.30 or (norm_open <= 0.05 and to_v >= 2.0):
            r["signal"], r["sig_color"] = "🔴核按钮/砸盘", "red"
            r["sig_reason"] = f"一字轨开盘{open_pct:+.2f}%且换手{to_v}%，抢跑出货"
        elif to_v >= to_over and (norm_open < 0.25 or norm_open >= 0.80):
            r["signal"], r["sig_color"] = "🔴一字放量透支", "red"
            r["sig_reason"] = f"一字轨竞价换手{to_v}%≥{to_over}%且形态不利({open_pct:+.2f}%)，防开板兑现"
        elif 0.20 <= norm_open <= open_hi_norm and to_lo <= to_v <= to_hi and amt_ok:
            r["signal"], r["sig_color"] = "🟢一字良性换手", "green"
            r["sig_reason"] = f"一字轨良性开盘{open_pct:+.2f}%·换手{to_v}%落入[{to_lo},{to_hi}%]"
        elif norm_open >= 0.30 and to_v < 1.0:
            r["signal"], r["sig_color"] = "⚠缩量虚高防砸", "yellow"
            r["sig_reason"] = f"一字轨高开{open_pct:+.2f}%但换手仅{to_v}%<1.0%，无换手承接"
        else:
            r["signal"], r["sig_color"] = "🟡一字轨观察", "gray"
            r["sig_reason"] = f"一字轨换手{to_v}%·金额{auc_wan:.0f}万(门槛{min_wan}万)·未达加速区"
        return

    # 轨道 C：正常换手轨（物理流通盘分档 + 昨换手过热折减 + 生态缩放）
    base_map = {"small": (8.0, 15.0, 20.0), "mid": (6.0, 12.0, 16.0), "large": (4.0, 9.0, 13.0)}
    g_lo, g_hi, o_hi = base_map.get(cap_tier, (6.0, 12.0, 16.0))
    heat_disc = 0.85 if (prev_to is not None and prev_to >= 25.0) else 1.0
    gold_lo = round(g_lo * scale, 1)
    gold_hi = round(g_hi * scale * heat_disc, 1)
    over_hi = round(o_hi * scale * heat_disc, 1)
    gold_hi = max(gold_hi, gold_lo + 1.5)
    over_hi = max(over_hi, gold_hi + 2.0)

    r["threshold_hint"] = f"黄金{gold_lo}-{gold_hi}%/透支{over_hi}%"
    br = r.get("burst_ratio") or 0.0
    to_over_thresh = (4.0 if cap_tier == "small" else 3.0) * scale
    auc_to_over = (auc_to is not None) and (auc_to >= to_over_thresh)
    is_high_pos = (run5_pct >= 25.0) or (prev_to is not None and prev_to >= 22.0)

    if norm_open <= -0.30 or (norm_open <= 0.05 and br >= gold_lo):
        r["signal"], r["sig_color"] = "🔴核按钮/放量出货", "red"
        r["sig_reason"] = f"开盘{open_pct:+.2f}%偏弱且竞昨比{br}%≥{gold_lo}%，资金主动砸盘"
    elif is_high_pos and (br >= over_hi or auc_to_over) and (norm_open < 0.20 or norm_open >= 0.75):
        r["signal"], r["sig_color"] = "🔴高位透支预警", "red"
        r["sig_reason"] = f"高位(5日{run5_pct:+.1f}%/昨换{prev_to}%)爆量(竞昨比{br}%/竞换{auc_to}%)且开盘{open_pct:+.2f}%滞涨或逼近涨停，谨防透支"
    elif eco_state == "broad_bull" and run5_pct >= 30.0 and not prev_div and norm_open >= 0.35:
        r["signal"], r["sig_color"] = "⚠普涨防老抱团抽血", "yellow"
        r["sig_reason"] = f"增量普涨日+老高位(5日{run5_pct:+.1f}%)大幅高开{open_pct:+.2f}%，防资金切向低位新主线"
    elif prev_div and 0.15 <= norm_open <= open_hi_norm and gold_lo <= br < over_hi and amt_ok:
        if eco_state == "cluster" and not is_core:
            r["signal"], r["sig_color"] = "⚠抱团期跟风防诱多", "yellow"
            r["sig_reason"] = f"虽满足弱转强(竞昨比{br}%),但当前为抱团生态且非核心龙/中军，防一日游"
        else:
            r["signal"], r["sig_color"] = "🔥弱转强爆量", "green"
            r["sig_reason"] = f"昨分歧今高开{open_pct:+.2f}%·竞昨比{br}%落入[{gold_lo},{over_hi}%]·金额{auc_wan:.0f}万达标"
    elif 0.20 <= norm_open <= open_hi_norm and gold_lo <= br <= gold_hi and amt_ok:
        if macro_vec.get("is_quant_fan"):
            r["signal"], r["sig_color"] = "⚠电风扇期防高开兑现", "yellow"
            r["sig_reason"] = f"电风扇期降频控仓，高开抢筹({br}%)易遇一日游砸盘"
        elif r.get("theme_funnel_stage") == "d1_watch":
            r["signal"], r["sig_color"] = "⚠D1新芽待验真防兑现", "yellow"
            r["sig_reason"] = f"所属题材[{r.get('theme')}]仍属D1首日观察池，防次日高开兑现"
        elif r.get("theme_funnel_stage") == "falsified":
            r["signal"], r["sig_color"] = "⚠题材一日游证伪防诱多", "red"
            r["sig_reason"] = f"所属题材[{r.get('theme')}]已一日游证伪，严禁高开追买"
        elif eco_state == "panic" and not is_core:
            r["signal"], r["sig_color"] = "⚠恐慌市防诱多", "yellow"
            r["sig_reason"] = f"满足黄金放量({br}%),但大盘处于恐慌踩踏期且非核心标的"
        else:
            r["signal"], r["sig_color"] = "🟢黄金放量抢筹", "green"
            r["sig_reason"] = f"高开{open_pct:+.2f}%·竞昨比{br}%落入黄金区[{gold_lo},{gold_hi}%]·金额{auc_wan:.0f}万"
    elif run5_pct < 25.0 and 0.25 <= norm_open <= min(0.85, open_hi_norm + 0.15) and gold_hi < br < over_hi * 1.25 and amt_ok:
        if macro_vec.get("is_quant_fan"):
            r["signal"], r["sig_color"] = "⚠电风扇期防高开兑现", "yellow"
            r["sig_reason"] = f"电风扇期降频控仓，强转强爆量({br}%)谨防接飞刀"
        elif r.get("theme_funnel_stage") == "d1_watch":
            r["signal"], r["sig_color"] = "⚠D1新芽待验真防兑现", "yellow"
            r["sig_reason"] = f"所属题材[{r.get('theme')}]未过D2承接考验，防强转强诱多"
        elif r.get("theme_funnel_stage") == "falsified":
            r["signal"], r["sig_color"] = "⚠题材一日游证伪防诱多", "red"
            r["sig_reason"] = f"所属题材[{r.get('theme')}]已一日游证伪，严禁追高"
        elif eco_state in ("cluster", "panic") and not is_core:
            r["signal"], r["sig_color"] = "⚠弱市跟风防诱多", "yellow"
            r["sig_reason"] = f"强转强爆量({br}%),但{macro_vec['eco_label']}生态下非核心标的谨防诱多"
        else:
            r["signal"], r["sig_color"] = "⚡强转强爆量", "green"
            r["sig_reason"] = f"中低位(5日{run5_pct:+.1f}%)高开{open_pct:+.2f}%+超黄金上限({br}%>{gold_hi}%)暴力卡位"
    elif norm_open >= 0.30 and br < gold_lo * 0.6:
        r["signal"], r["sig_color"] = "⚠缩量虚高防骗炮", "yellow"
        r["sig_reason"] = f"高开{open_pct:+.2f}%但竞昨比仅{br}%<{gold_lo * 0.6:.1f}%，量能不足防开盘下砸"
    else:
        r["signal"], r["sig_color"] = "🟡平开/温和观察", "gray"
        miss = []
        if not amt_ok:
            miss.append(f"竞价额{auc_wan:.0f}万<门槛{min_wan}万")
        if br < gold_lo:
            miss.append(f"竞昨比{br}%<{gold_lo}%")
        if norm_open < 0.20:
            miss.append(f"开盘{open_pct:+.2f}%未达抢筹区")
        r["sig_reason"] = "；".join(miss) if miss else f"开盘{open_pct:+.2f}%·竞昨比{br}%·待09:30后确认"

    # 第4层：同题材高开共振叠加确认
    if r["sig_color"] == "green" and r["signal"] in ("🔥弱转强爆量", "🟢黄金放量抢筹", "⚡强转强爆量"):
        if (r.get("same_theme_high_open") or 0) >= 2:
            r["signal"] += "·共振"
            r["sig_reason"] += f"（同题材{r['same_theme_high_open']}家高开共振）"
        elif eco_state == "broad_bull" and r.get("theme"):
            r["sig_reason"] += "（普涨期建议确认同题材≥2家共振）"


def monitor_watchlist(mode="intraday", eco=None, watch_file=None):
    items = watchlist_load(watch_file)
    today_s = dt.date.today().strftime("%Y-%m-%d")
    if not items:
        res = {"mode": mode, "fetched_at": dt.datetime.now().strftime("%H:%M:%S"), "items": []}
        if mode == "auction":
            res["auction_macro"] = _auction_macro_vector(eco_override=eco)
        return res

    a_codes = [x["code"] for x in items if x.get("market", "A") == "A"]
    hk_codes = [x["code"] for x in items if x.get("market") == "HK"]

    quotes = {}
    if a_codes:
        quotes.update(engine.em_quotes_batch(a_codes))
    if hk_codes:
        quotes.update(engine.hk_quotes_batch(hk_codes))

    # 自动补齐老观察池记录或跨日过期的第1层静态底座字段
    stale_idx = [i for i, x in enumerate(items) if x.get("ctx_date") != today_s or "track" not in x or "float_cap_yi" not in x]
    if stale_idx:
        def _refresh_ctx(idx):
            it = items[idx]
            return idx, _build_watch_static_ctx(it["code"], it.get("market", "A"), q=quotes.get(it["code"]), role=it.get("role", ""))

        with ThreadPoolExecutor(max_workers=min(6, len(stale_idx))) as ex:
            for idx, sctx in ex.map(_refresh_ctx, stale_idx):
                items[idx].update(sctx)
        watchlist_save(items, watch_file)

    macro_vec = _auction_macro_vector(eco_override=eco) if mode == "auction" else None
    theme_funnel_map = {}
    if mode == "auction":
        try:
            cached_th = _cache_get("scan_themes", 1800) or {}
            for th_it in (cached_th.get("themes") or []):
                if th_it.get("name"):
                    theme_funnel_map[th_it["name"]] = th_it.get("funnel_stage") or "other"
        except Exception:
            pass

    now_dt = dt.datetime.now()
    elapsed = _elapsed_trade_minutes(now_dt)
    hm = now_dt.hour * 60 + now_dt.minute
    is_auction_window = (9 * 60 + 15) <= hm <= (9 * 60 + 30)

    # 先收集基础指标并统计同题材共振家数
    theme_up = {}
    theme_high_open = {}
    rows = []
    for it in items:
        c = it["code"]
        q = quotes.get(c) or {}
        price = q.get("price")
        pre_close = q.get("pre_close")
        open_p = q.get("open")
        high_p = q.get("high")
        pct = q.get("pct")
        amt_yi = q.get("amount_yi") or 0.0
        prev_amt = it.get("prev_amt_yi") or 0.0

        open_pct = round((open_p - pre_close) / pre_close * 100.0, 2) if (open_p and pre_close) else pct
        high_pct = round((high_p - pre_close) / pre_close * 100.0, 2) if (high_p and pre_close) else pct
        intraday_delta = round((pct or 0.0) - (open_pct or 0.0), 2) if (pct is not None and open_pct is not None) else None

        wp, np_ = q.get("wp"), q.get("np")
        outer_ratio = round(wp / (wp + np_) * 100.0, 1) if (wp is not None and np_ is not None and (wp + np_) > 0) else None
        burst_ratio = round(amt_yi / prev_amt * 100.0, 1) if prev_amt > 0 else None
        prorated_vr = round((amt_yi / (elapsed / 240.0)) / prev_amt, 2) if prev_amt > 0 else None

        th = it.get("theme") or ""
        if th:
            if (pct or 0.0) > 1.5:
                theme_up[th] = theme_up.get(th, 0) + 1
            if (open_pct or 0.0) >= 1.5:
                theme_high_open[th] = theme_high_open.get(th, 0) + 1

        cap_tier = it.get("cap_tier") or "mid"
        cap_label = {"small": "小盘", "mid": "中盘", "large": "中军"}.get(cap_tier, "中盘")
        rows.append({
            "code": c,
            "name": q.get("name") or it.get("name") or c,
            "market": it.get("market", "A"),
            "theme": th,
            "note": it.get("note") or "",
            "track": it.get("track") or "normal",
            "cap_tier": cap_tier,
            "cap_label": cap_label,
            "float_cap_yi": it.get("float_cap_yi"),
            "prev_turnover": it.get("prev_turnover"),
            "prev_div": bool(it.get("prev_div")),
            "run5_pct": it.get("run5_pct"),
            "is_20cm": bool(it.get("is_20cm")),
            "is_core_role": bool(it.get("is_core_role")),
            "price": price,
            "pre_close": pre_close,
            "pct": round(pct, 2) if pct is not None else None,
            "open_pct": open_pct,
            "intraday_delta": intraday_delta,
            "high_pct": high_pct,
            "amount_yi": round(amt_yi, 2),
            "auction_amt_wan": round(amt_yi * 10000.0, 1),
            "prev_amt_yi": prev_amt or None,
            "burst_ratio": burst_ratio,
            "prorated_vr": prorated_vr,
            "outer_ratio": outer_ratio,
            "avg_price": q.get("avg"),
            "above_vwap": bool(price and q.get("avg") and price >= q.get("avg")),
            "is_zt": bool(q.get("is_zt")),
            "is_dt": bool(q.get("is_dt")),
            "time": q.get("time") or "",
            "_q": q,
        })

    for r in rows:
        q = r.pop("_q", None)
        th = r["theme"]
        r["same_theme_up"] = theme_up.get(th, 0) if th else 0
        r["same_theme_high_open"] = theme_high_open.get(th, 0) if th else 0
        if mode == "auction":
            r["theme_funnel_stage"] = theme_funnel_map.get(th, "")
            _eval_auction_signal(r, q, macro_vec)
        else:
            p = r["pct"] or 0.0
            vr = r["prorated_vr"] or 0.0
            out_r = r["outer_ratio"] if r["outer_ratio"] is not None else 55.0
            hp = r["high_pct"] or p
            if r["is_zt"]:
                r["signal"], r["sig_color"] = "🔥封板强势", "green"
            elif p >= 3.0 and vr >= 1.5 and out_r >= 53.0:
                r["signal"], r["sig_color"] = "🔥放量点火", "green"
            elif (r["intraday_delta"] or 0.0) >= 2.0 and p > 0:
                r["signal"], r["sig_color"] = "🛡承接走强", "green"
            elif (hp - p >= 3.5) or (p <= -3.0 and out_r < 46.0):
                r["signal"], r["sig_color"] = "⚠冲高回落/走弱", "red"
            else:
                r["signal"], r["sig_color"] = "➖震荡观察", "yellow"

    out = {
        "mode": mode,
        "is_auction_window": is_auction_window,
        "elapsed_min": elapsed,
        "fetched_at": now_dt.strftime("%H:%M:%S"),
        "items": rows,
    }
    if macro_vec is not None:
        out["auction_macro"] = macro_vec
    return out


def stock_audit(query):
    """为闭环联动提供单只标的的筹码阻力、监管异动、量化收割、股性与供给排雷快检"""
    code, market, resolved_name = engine.resolve_stock(query)
    if not code:
        return {"error": f"未识别代码或名称：{query}"}
    if market == "HK":
        return {
            "code": code,
            "name": resolved_name or code,
            "market": "HK",
            "chip": {"status": "gray", "label": "港股不计A股筹码"},
            "reg_risk": {"status": "green", "label": "港股无异动红线"},
            "quant_trap": {"status": "gray", "label": "港股不统计"},
            "temperament": {"status": "gray", "label": "-"},
            "supply_tags": [],
            "has_supply_risk": False,
            "lhb_tag": "",
        }

    today_s = dt.date.today().strftime("%Y%m%d")
    ck = f"audit_{code}_{today_s}"
    cached = _cache_get(ck, 300)
    if cached is not None:
        return cached

    ctx = engine.Ctx()
    start_d = (dt.date.today() - dt.timedelta(days=400)).strftime("%Y%m%d")
    end_d = today_s

    def _get_q():
        return engine.em_quote(code)

    def _get_d():
        try:
            return engine.daily(ctx, code, start_d, end_d)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_q = ex.submit(_get_q)
        f_d = ex.submit(_get_d)
        f_s = ex.submit(_get_supply_maps)
        q = f_q.result()
        df = f_d.result()
        supply_maps = f_s.result()

    price = (q or {}).get("price") or (float(df["close"].iloc[-1]) if df is not None and len(df) else None)
    chip = _compute_chip_resistance(df, price) if df is not None and len(df) >= 15 else {"status": "yellow", "label": "🟡日线样本不足"}
    adim = _compute_a_dimensions(df, code) if df is not None and len(df) >= 20 else {
        "ret5": 0.0, "ret10": 0.0, "ret30": 0.0, "vol_ratio_5d": 1.0,
        "reg_risk": {"status": "yellow", "label": "🟡日线不足"},
        "quant_trap": {"status": "yellow", "label": "🟡日线不足"},
        "temperament": {"status": "gray", "label": "样本不足"},
    }

    cb_set = set(supply_maps.get("cb") or [])
    unlock_map = supply_maps.get("unlock") or {}
    reduce_map = supply_maps.get("reduce") or {}
    supply_tags = []
    if code in cb_set:
        supply_tags.append("⚡可转债")
    if code in unlock_map:
        supply_tags.append(f"💣解禁({unlock_map[code]['date'][5:]})")
    if code in reduce_map:
        supply_tags.append(f"💣减持({reduce_map[code]['date'][5:]})")
    has_supply_risk = bool((code in unlock_map) or (code in reduce_map))

    # 补充近期龙虎榜快速标签（读缓存若无则略过以保持快响应）
    lhb_tag = ""
    try:
        ov_t = _cache_get("scan_themes", 600) or {}
        for panel_key in ("lhb_resonance", "lhb_hotmoney", "lhb_warning"):
            hit = next((x for x in (ov_t.get(panel_key) or []) if x.get("code") == code), None)
            if hit:
                nw = hit.get("net_wan") or 0.0
                if panel_key == "lhb_resonance":
                    lhb_tag = f"🔥机构+游资({nw:+.0f}万)"
                elif nw > 0:
                    lhb_tag = f"⚡榜买{nw:+.0f}万"
                else:
                    lhb_tag = f"⚠榜卖{nw:+.0f}万"
                break
    except Exception:
        pass

    res = {
        "code": code,
        "name": (q or {}).get("name") or resolved_name or code,
        "market": "A",
        "chip": chip,
        "reg_risk": adim["reg_risk"],
        "quant_trap": adim["quant_trap"],
        "temperament": adim["temperament"],
        "ret5": adim["ret5"],
        "vol_ratio_5d": adim["vol_ratio_5d"],
        "supply_tags": supply_tags,
        "has_supply_risk": has_supply_risk,
        "lhb_tag": lhb_tag,
    }
    _cache_set(ck, res)
    return res
