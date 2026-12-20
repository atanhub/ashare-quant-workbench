"""A股指数/ETF多周期行情拉取、严格交易时段合成、SQLite/CSV缓存与离线兜底"""
import os
import re
import time
import math
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple, Any

import numpy as np
import pandas as pd
import requests
import akshare as ak

from .config import CSV_CACHE_DIR, TIMEFRAMES, resolve_symbol_info
from . import storage

_MEM_CACHE: Dict[str, Tuple[float, Any]] = {}


def _now_bj() -> dt.datetime:
    return dt.datetime.utcnow() + dt.timedelta(hours=8)


def _normalize_ohlcv(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    cols = ["dt", "open", "high", "low", "close", "volume", "amount"]
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=cols)
    d = df.copy()
    rename_mp = {
        "day": "dt",
        "date": "dt",
        "日期": "dt",
        "时间": "dt",
        "开盘": "open",
        "最高": "high",
        "最低": "low",
        "收盘": "close",
        "成交量": "volume",
        "成交额": "amount",
    }
    d = d.rename(columns={k: v for k, v in rename_mp.items() if k in d.columns})
    if "dt" not in d.columns or "close" not in d.columns:
        return pd.DataFrame(columns=cols)
    if "amount" not in d.columns:
        d["amount"] = 0.0
    if "volume" not in d.columns:
        d["volume"] = 0.0
    for c in ("open", "high", "low", "close", "volume", "amount"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d["dt_str"] = d["dt"].astype(str).str.strip()
    d["dt_ts"] = pd.to_datetime(d["dt_str"], errors="coerce")
    d = d.dropna(subset=["dt_ts", "close", "open", "high", "low"]).sort_values("dt_ts")
    d = d.drop_duplicates(subset=["dt_ts"], keep="last").reset_index(drop=True)
    return d


def _session_bucket_ts(ts: pd.Timestamp, step_min: int) -> Optional[pd.Timestamp]:
    """严格按 A 股 09:30-11:30 / 13:00-15:00 交易时段映射所属 K 线收盘时刻"""
    m = ts.hour * 60 + ts.minute
    day = ts.strftime("%Y-%m-%d")
    if 570 <= m <= 692:  # 早盘 09:30-11:30（含2分钟误差容忍）
        off = max(1, min(m, 690) - 570)
        b_idx = (off - 1) // step_min
        close_m = min(690, 570 + (b_idx + 1) * step_min)
        hh, mm = divmod(close_m, 60)
        return pd.Timestamp(f"{day} {hh:02d}:{mm:02d}:00")
    if 778 <= m <= 905:  # 午盘 13:00-15:00
        off = max(1, min(m, 900) - 780)
        b_idx = (off - 1) // step_min
        close_m = min(900, 780 + (b_idx + 1) * step_min)
        hh, mm = divmod(close_m, 60)
        return pd.Timestamp(f"{day} {hh:02d}:{mm:02d}:00")
    return None


def resample_a_share_minutes(df: pd.DataFrame, target_tf: str) -> pd.DataFrame:
    """将高频分钟线严格合成为 30m(8根/日) / 60m(4根/日) / 120m(2根/日)"""
    step_map = {"5m": 5, "15m": 15, "30m": 30, "60m": 60, "120m": 120}
    step = step_map.get(target_tf)
    if step is None or df is None or len(df) == 0:
        return pd.DataFrame(columns=["dt", "dt_ts", "dt_str", "open", "high", "low", "close", "volume", "amount"])
    d = _normalize_ohlcv(df)
    if len(d) == 0:
        return d
    buckets = [_session_bucket_ts(ts, step) for ts in d["dt_ts"]]
    d["bucket"] = buckets
    d = d.dropna(subset=["bucket"])
    if len(d) == 0:
        return d
    agg = (
        d.groupby("bucket", sort=True, as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            amount=("amount", "sum"),
        )
    )
    agg = agg.rename(columns={"bucket": "dt_ts"})
    agg["dt_str"] = agg["dt_ts"].dt.strftime("%Y-%m-%d %H:%M")
    agg["dt"] = agg["dt_str"]
    return agg.sort_values("dt_ts").reset_index(drop=True)


def resample_daily_to_higher(df_1d: pd.DataFrame, target_tf: str) -> pd.DataFrame:
    """将日线严格合成为周线(1W)与月线(1M)"""
    d = _normalize_ohlcv(df_1d)
    if len(d) == 0:
        return d
    if target_tf == "1W":
        iso = d["dt_ts"].dt.isocalendar()
        d["grp"] = iso.year.astype(str) + "-W" + iso.week.astype(str).str.zfill(2)
    elif target_tf == "1M":
        d["grp"] = d["dt_ts"].dt.strftime("%Y-%m")
    else:
        return d
    agg = (
        d.groupby("grp", sort=False, as_index=False)
        .agg(
            dt_ts=("dt_ts", "last"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            amount=("amount", "sum"),
        )
    )
    agg = agg.sort_values("dt_ts").reset_index(drop=True)
    agg["dt_str"] = agg["dt_ts"].dt.strftime("%Y-%m-%d")
    agg["dt"] = agg["dt_str"]
    return agg


def _df_to_records(df: pd.DataFrame) -> List[Dict[str, Any]]:
    if df is None or len(df) == 0:
        return []
    out = []
    for _, r in df.iterrows():
        out.append({
            "dt": str(r["dt_str"]),
            "open": round(float(r["open"]), 3),
            "high": round(float(r["high"]), 3),
            "low": round(float(r["low"]), 3),
            "close": round(float(r["close"]), 3),
            "volume": float(r["volume"] or 0.0),
            "amount": float(r["amount"] or 0.0),
        })
    return out


def _records_to_df(records: List[Dict[str, Any]]) -> pd.DataFrame:
    if not records:
        return _normalize_ohlcv(None)
    return _normalize_ohlcv(pd.DataFrame(records))


def _save_csv(symbol: str, tf: str, df: pd.DataFrame) -> None:
    try:
        recs = _df_to_records(df)
        if not recs:
            return
        safe_s = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
        p = os.path.join(CSV_CACHE_DIR, f"{safe_s}_{tf}.csv")
        pd.DataFrame(recs).to_csv(p, index=False)
    except Exception:
        pass


def _load_csv(symbol: str, tf: str) -> Optional[pd.DataFrame]:
    try:
        safe_s = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
        p = os.path.join(CSV_CACHE_DIR, f"{safe_s}_{tf}.csv")
        if os.path.exists(p):
            df = pd.read_csv(p)
            return _normalize_ohlcv(df)
    except Exception:
        pass
    return None


def _fetch_qt_spot(qt_sym: str) -> Optional[Dict[str, Any]]:
    try:
        r = requests.get(f"https://qt.gtimg.cn/q={qt_sym}", timeout=4)
        r.encoding = "gbk"
        m = re.search(r'="([^"]+)"', r.text)
        if not m:
            return None
        f = m.group(1).split("~")
        if len(f) < 38:
            return None
        price = float(f[3]) if f[3] else None
        pre_close = float(f[4]) if f[4] else None
        open_p = float(f[5]) if f[5] else price
        high_p = float(f[33]) if f[33] else price
        low_p = float(f[34]) if f[34] else price
        vol = float(f[6]) * 100.0 if f[6] else 0.0
        amt = float(f[37]) * 10000.0 if f[37] else 0.0
        t_raw = str(f[30] or "")
        d_str = f"{t_raw[:4]}-{t_raw[4:6]}-{t_raw[6:8]}" if len(t_raw) >= 8 else _now_bj().strftime("%Y-%m-%d")
        return {
            "name": f[1],
            "price": price,
            "pre_close": pre_close,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "pct": float(f[32]) if f[32] else (round((price / pre_close - 1) * 100, 2) if price and pre_close else 0.0),
            "vol": vol,
            "amount": amt,
            "date": d_str,
            "time": f"{t_raw[8:10]}:{t_raw[10:12]}" if len(t_raw) >= 12 else "",
        }
    except Exception:
        return None


def is_trading_day(date_str: Optional[str] = None) -> bool:
    """判定是否为 A 股交易日（优先 AkShare 日历 + SQLite 缓存，离线按工作日兜底）"""
    ds = (date_str or _now_bj().strftime("%Y-%m-%d"))[:10]
    hit = storage.has_trade_date(ds)
    if hit is not None:
        return hit
    try:
        df = ak.calendar_trade_date_hist_sina()
        if df is not None and len(df) > 0 and "trade_date" in df.columns:
            dates = [str(x)[:10] for x in df["trade_date"]]
            storage.save_trade_calendar(dates)
            return ds in set(dates)
    except Exception:
        pass
    try:
        return dt.datetime.strptime(ds, "%Y-%m-%d").weekday() < 5
    except Exception:
        return False


def generate_offline_demo_data(symbol: str = "000001.SH") -> Dict[str, pd.DataFrame]:
    """当完全无网络且本地无任何缓存时，生成确定性、严格满足 A 股时段的高仿真演示 K 线"""
    rng = np.random.default_rng(42)
    base_px = 3600.0 if symbol == "000001.SH" else 100.0 if symbol.startswith("51") else 2200.0
    end_d = _now_bj().date()
    bdays = pd.bdate_range(end=end_d, periods=320)

    # 构造带温和周期波动与均值回归的日线序列
    d_rows = []
    px = base_px * 0.92
    for i, ts in enumerate(bdays):
        drift = 0.00025 + 0.004 * math.sin(i / 18.0) - 0.002 * math.cos(i / 41.0)
        ret = drift + float(rng.normal(0.0, 0.0065))
        op = px * (1.0 + float(rng.normal(0.0, 0.002)))
        cl = px * (1.0 + ret)
        hi = max(op, cl) * (1.0 + abs(float(rng.normal(0.003, 0.002))))
        lo = min(op, cl) * (1.0 - abs(float(rng.normal(0.003, 0.002))))
        vol = 4.2e10 * (1.0 + 0.4 * abs(ret) * 100.0 + float(rng.uniform(-0.15, 0.25)))
        amt = vol * 14.5
        d_rows.append({"dt": ts.strftime("%Y-%m-%d"), "open": op, "high": hi, "low": lo, "close": cl, "volume": vol, "amount": amt})
        px = cl
    df_1d = _normalize_ohlcv(pd.DataFrame(d_rows))
    df_1d["dt_str"] = df_1d["dt_ts"].dt.strftime("%Y-%m-%d")

    # 用最近 36 个交易日构造严格 5m K 线再向上合成 15m/30m/60m/120m
    m5_rows = []
    recent_d = df_1d.tail(36).reset_index(drop=True)
    session_times = []
    for hm in list(range(575, 691, 5)) + list(range(785, 901, 5)):
        hh, mm = divmod(hm, 60)
        session_times.append(f"{hh:02d}:{mm:02d}:00")
    for _, dr in recent_d.iterrows():
        day_s = dr["dt_str"]
        start_p = float(dr["open"])
        end_p = float(dr["close"])
        n_b = len(session_times)
        path = np.linspace(start_p, end_p, n_b + 1) + np.sin(np.linspace(0, 2.5 * math.pi, n_b + 1)) * (end_p * 0.002)
        path[0] = start_p
        path[-1] = end_p
        for j, tm in enumerate(session_times):
            op = float(path[j])
            cl = float(path[j + 1])
            hi = max(op, cl) * 1.0012
            lo = min(op, cl) * 0.9988
            w = 1.15 if j < 24 else 0.85  # 早盘放量、午后略缩量
            m5_rows.append({
                "dt": f"{day_s} {tm}",
                "open": op, "high": hi, "low": lo, "close": cl,
                "volume": float(dr["volume"]) / n_b * w,
                "amount": float(dr["amount"]) / n_b * w,
            })
    df_5m = _normalize_ohlcv(pd.DataFrame(m5_rows))
    df_5m["dt_str"] = df_5m["dt_ts"].dt.strftime("%Y-%m-%d %H:%M")

    res = {
        "5m": df_5m,
        "15m": resample_a_share_minutes(df_5m, "15m"),
        "30m": resample_a_share_minutes(df_5m, "30m"),
        "60m": resample_a_share_minutes(df_5m, "60m"),
        "120m": resample_a_share_minutes(df_5m, "120m"),
        "1D": df_1d,
        "1W": resample_daily_to_higher(df_1d, "1W"),
        "1M": resample_daily_to_higher(df_1d, "1M"),
    }
    return res


def fetch_all_timeframes(symbol: str = "000001.SH", refresh: bool = False) -> Dict[str, Any]:
    """获取并严格对齐 8 个周期 OHLCV 数据（优先实时，支持 SQLite/CSV 缓存与离线兜底）"""
    info = resolve_symbol_info(symbol)
    canon = info["symbol"]
    mem_key = f"feed|{canon}"
    if not refresh and mem_key in _MEM_CACHE:
        ts_m, val_m = _MEM_CACHE[mem_key]
        if time.time() - ts_m < 45:
            return val_m

    sina_sym = info["sina"]
    is_etf = info["kind"] == "etf"

    def _get_daily():
        try:
            if is_etf:
                df = ak.fund_etf_hist_sina(symbol=sina_sym)
            else:
                df = ak.index_zh_daily_sina(symbol=sina_sym)
            return _normalize_ohlcv(df.tail(1500) if df is not None and len(df) > 1500 else df)
        except Exception:
            return _normalize_ohlcv(None)

    def _get_min(period: str):
        try:
            df = ak.stock_zh_a_hist_min_sina(symbol=sina_sym, period=period)
            return _normalize_ohlcv(df)
        except Exception:
            return _normalize_ohlcv(None)

    with ThreadPoolExecutor(max_workers=6) as ex:
        f_1d = ex.submit(_get_daily)
        f_5m = ex.submit(_get_min, "5")
        f_15m = ex.submit(_get_min, "15")
        f_30m = ex.submit(_get_min, "30")
        f_60m = ex.submit(_get_min, "60")
        f_spot = ex.submit(_fetch_qt_spot, info["qt"])
        df_1d = f_1d.result()
        df_5m = f_5m.result()
        df_15m = f_15m.result()
        df_30m = f_30m.result()
        df_60m = f_60m.result()
        spot = f_spot.result()

    # 检查网络获取是否完整；不足时用 SQLite / CSV 缓存补全
    source_tag = "akshare_live"
    loaded_from_cache = False
    raw_map = {"1D": df_1d, "5m": df_5m, "15m": df_15m, "30m": df_30m, "60m": df_60m}
    for tf_k in list(raw_map.keys()):
        if len(raw_map[tf_k]) == 0:
            c_rec = storage.load_kline_cache(canon, tf_k)
            if c_rec and c_rec.get("records"):
                raw_map[tf_k] = _records_to_df(c_rec["records"])
                loaded_from_cache = True
            else:
                csv_df = _load_csv(canon, tf_k)
                if csv_df is not None and len(csv_df) > 0:
                    raw_map[tf_k] = csv_df
                    loaded_from_cache = True

    df_1d = raw_map["1D"]
    df_5m = raw_map["5m"]
    df_15m = raw_map["15m"]
    df_30m = raw_map["30m"]
    df_60m = raw_map["60m"]

    if len(df_1d) == 0:
        # 仍无日线，尝试直接读取离线缓存的 120m/1W/1M 或走离线演示数据
        demo = generate_offline_demo_data(canon)
        out = {
            "symbol": canon,
            "name": info["name"],
            "spot": spot,
            "frames": demo,
            "data_source": "offline_demo",
            "fetched_at": _now_bj().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _MEM_CACHE[mem_key] = (time.time(), out)
        return out

    if loaded_from_cache:
        source_tag = "sqlite_cache"

    # 若日线尚缺当日盘中收盘，利用 5m/60m/spot 融合当日最新进度到 1D
    if len(df_5m) > 0:
        last_m_date = df_5m["dt_ts"].iloc[-1].strftime("%Y-%m-%d")
        last_d_date = df_1d["dt_ts"].iloc[-1].strftime("%Y-%m-%d")
        day_m = df_5m[df_5m["dt_ts"].dt.strftime("%Y-%m-%d") == last_m_date]
        if len(day_m) > 0 and last_m_date >= last_d_date:
            fused_row = {
                "dt": last_m_date,
                "dt_ts": pd.Timestamp(last_m_date),
                "dt_str": last_m_date,
                "open": float(day_m["open"].iloc[0]),
                "high": max(float(day_m["high"].max()), float((spot or {}).get("high") or 0.0)),
                "low": min(float(day_m["low"].min()), float((spot or {}).get("low") or 1e12)),
                "close": float((spot or {}).get("price") or day_m["close"].iloc[-1]) if (spot and spot.get("date") == last_m_date and spot.get("price")) else float(day_m["close"].iloc[-1]),
                "volume": max(float(day_m["volume"].sum()), float((spot or {}).get("vol") or 0.0)),
                "amount": max(float(day_m["amount"].sum()), float((spot or {}).get("amount") or 0.0)),
            }
            if last_m_date > last_d_date:
                df_1d = pd.concat([df_1d, pd.DataFrame([fused_row])], ignore_index=True)
            else:
                for k_col, v_col in fused_row.items():
                    if k_col in df_1d.columns:
                        df_1d.at[df_1d.index[-1], k_col] = v_col
            df_1d = df_1d.sort_values("dt_ts").reset_index(drop=True)
    elif spot and spot.get("price") and spot.get("date"):
        s_date = spot["date"]
        last_d_date = df_1d["dt_ts"].iloc[-1].strftime("%Y-%m-%d")
        if s_date > last_d_date and float(spot.get("vol") or 0) > 0:
            fused_row = {
                "dt": s_date, "dt_ts": pd.Timestamp(s_date), "dt_str": s_date,
                "open": float(spot["open"] or spot["price"]),
                "high": float(spot["high"] or spot["price"]),
                "low": float(spot["low"] or spot["price"]),
                "close": float(spot["price"]),
                "volume": float(spot["vol"]),
                "amount": float(spot["amount"] or 0.0),
            }
            df_1d = pd.concat([df_1d, pd.DataFrame([fused_row])], ignore_index=True)

    df_1d["dt_str"] = df_1d["dt_ts"].dt.strftime("%Y-%m-%d")
    df_1d["dt"] = df_1d["dt_str"]

    # 严格合成 30m(8/日)、60m(4/日)、120m(2/日，优先用60m/30m合线覆盖历史并拼接5m最新)
    df_5m_n = resample_a_share_minutes(df_5m, "5m")
    df_15m_n = resample_a_share_minutes(df_15m, "15m") if len(df_15m) > 0 else resample_a_share_minutes(df_5m_n, "15m")
    df_30m_n = resample_a_share_minutes(df_30m, "30m") if len(df_30m) > 0 else resample_a_share_minutes(df_5m_n, "30m")
    df_60m_n = resample_a_share_minutes(df_60m, "60m") if len(df_60m) > 0 else resample_a_share_minutes(df_30m_n, "60m")
    # 120m 严格由 60m（可回溯约 490 交易日）合成，保证每日仅早盘(11:30)与午盘(15:00)两根 K 线
    base_for_120 = df_60m_n if len(df_60m_n) >= len(df_30m_n) * 0.4 else (df_30m_n if len(df_30m_n) > 0 else df_5m_n)
    df_120m_n = resample_a_share_minutes(base_for_120, "120m")

    # 补全日内分钟最新日线成交额：若 1D 缺少 amount，从分钟线或 spot 反补当日
    if float(df_1d["amount"].iloc[-1] or 0.0) == 0.0 and len(df_120m_n) > 0:
        last_d_s = df_1d["dt_str"].iloc[-1]
        same_d = df_120m_n[df_120m_n["dt_str"].str.startswith(last_d_s)]
        if len(same_d) > 0:
            df_1d.at[df_1d.index[-1], "amount"] = float(same_d["amount"].sum())

    df_1w = resample_daily_to_higher(df_1d, "1W")
    df_1m = resample_daily_to_higher(df_1d, "1M")

    frames = {
        "1M": df_1m.tail(240).reset_index(drop=True),
        "1W": df_1w.tail(360).reset_index(drop=True),
        "1D": df_1d.tail(450).reset_index(drop=True),
        "120m": df_120m_n.tail(420).reset_index(drop=True),
        "60m": df_60m_n.tail(480).reset_index(drop=True),
        "30m": df_30m_n.tail(480).reset_index(drop=True),
        "15m": df_15m_n.tail(480).reset_index(drop=True),
        "5m": df_5m_n.tail(480).reset_index(drop=True),
    }

    if source_tag == "akshare_live":
        for tf_k in TIMEFRAMES:
            recs = _df_to_records(frames[tf_k])
            if recs:
                storage.save_kline_cache(canon, tf_k, recs)
                _save_csv(canon, tf_k, frames[tf_k])

    out = {
        "symbol": canon,
        "name": (spot or {}).get("name") or info["name"],
        "spot": spot,
        "frames": frames,
        "data_source": source_tag,
        "fetched_at": _now_bj().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _MEM_CACHE[mem_key] = (time.time(), out)
    return out
