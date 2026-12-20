"""历史数据加载器：近 5-10 年日线/周线/月线、最长历史分钟线、以及本地 CSV / 通达信文件导入"""
import io
import os
import re
import json
import uuid
import datetime as dt
from typing import Any, Dict, List, Optional

import akshare as ak
import numpy as np
import pandas as pd

from ..config import CSV_CACHE_DIR, resolve_symbol_info
from .. import data_feed, storage


def _safe_dt_df(df: pd.DataFrame) -> pd.DataFrame:
    d = data_feed._normalize_ohlcv(df)
    if len(d) == 0:
        return d
    has_time = (d["dt_ts"].dt.hour != 0) | (d["dt_ts"].dt.minute != 0)
    fmt = "%Y-%m-%d %H:%M" if has_time.any() else "%Y-%m-%d"
    d["dt_str"] = d["dt_ts"].dt.strftime(fmt)
    d["dt"] = d["dt_str"]
    return d.reset_index(drop=True)


def generate_long_demo_bars(symbol: str = "000001.SH", tf: str = "1D", years: int = 8) -> pd.DataFrame:
    """当离线且无本地缓存时，生成多年期含牛/熊/震荡轮回的仿真历史数据"""
    rng = np.random.default_rng(2026)
    base_px = 3100.0 if symbol == "000001.SH" else 100.0 if symbol.startswith("51") else 2200.0
    n_days = max(600, int(years * 242))
    bdays = pd.bdate_range(end=dt.date.today(), periods=n_days)

    rows = []
    px = base_px
    for i, ts in enumerate(bdays):
        # 构造周期性牛熊波浪（约1.5年一个大波段 + 中短震荡）
        cyc = 0.0008 * np.sin(2 * np.pi * i / 360.0) + 0.0012 * np.sin(2 * np.pi * i / 75.0)
        ret = cyc + float(rng.normal(0.0, 0.0085))
        op = px * (1.0 + float(rng.normal(0.0, 0.0025)))
        cl = max(10.0, px * (1.0 + ret))
        hi = max(op, cl) * (1.0 + abs(float(rng.normal(0.004, 0.0025))))
        lo = min(op, cl) * (1.0 - abs(float(rng.normal(0.004, 0.0025))))
        vol = 3.5e10 * (1.0 + 0.35 * abs(ret) * 100.0 + float(rng.uniform(-0.2, 0.3)))
        rows.append({
            "dt": ts.strftime("%Y-%m-%d"),
            "open": round(op, 2), "high": round(hi, 2),
            "low": round(lo, 2), "close": round(cl, 2),
            "volume": round(vol, 0), "amount": round(vol * 13.0, 0),
        })
        px = cl

    df_1d = _safe_dt_df(pd.DataFrame(rows))
    if tf == "1D":
        return df_1d
    if tf in ("1W", "1M"):
        return data_feed.resample_daily_to_higher(df_1d, tf)

    # 分钟级构造最近 120 个交易日的 5m -> 目标分钟周期
    m5_rows = []
    session_times = []
    for hm in list(range(575, 691, 5)) + list(range(785, 901, 5)):
        hh, mm = divmod(hm, 60)
        session_times.append(f"{hh:02d}:{mm:02d}:00")
    for _, dr in df_1d.tail(120).iterrows():
        day_s = dr["dt_str"]
        p0, p1 = float(dr["open"]), float(dr["close"])
        nb = len(session_times)
        path = np.linspace(p0, p1, nb + 1) + np.sin(np.linspace(0, 3 * np.pi, nb + 1)) * p0 * 0.0025
        path[0], path[-1] = p0, p1
        for j, tm in enumerate(session_times):
            op, cl = float(path[j]), float(path[j + 1])
            m5_rows.append({
                "dt": f"{day_s} {tm}",
                "open": op, "high": max(op, cl) * 1.001, "low": min(op, cl) * 0.999, "close": cl,
                "volume": float(dr["volume"]) / nb, "amount": float(dr["amount"]) / nb,
            })
    df_5m = _safe_dt_df(pd.DataFrame(m5_rows))
    return data_feed.resample_a_share_minutes(df_5m, tf)


def load_historical_bars(
    symbol: str = "000001.SH",
    tf: str = "1D",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    dataset_id: Optional[str] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """加载用于回测的历史 K 线：支持 5-10 年日/周/月线、最长可用分钟线、以及用户导入 CSV/通达信"""
    if dataset_id:
        c = storage.load_kline_cache(f"USER_CSV:{dataset_id}", "RAW")
        if not c or not c.get("records"):
            raise ValueError(f"未找到用户导入数据集：{dataset_id}")
        df = data_feed._records_to_df(c["records"])
        meta = storage.load_kline_cache("USER_CSV_META", dataset_id) or {}
        ds_tf = (meta.get("records") or [{}])[0].get("tf") or tf
        if tf in ("15m", "30m", "60m", "120m") and ds_tf != tf and ds_tf in ("1m", "5m", "15m", "30m", "60m", "auto"):
            res = data_feed.resample_a_share_minutes(df, tf)
            if len(res) > 0:
                df = res
        elif tf in ("1W", "1M") and ds_tf in ("1D", "auto"):
            df = data_feed.resample_daily_to_higher(df, tf)
        df = _safe_dt_df(df)
        src = f"user_csv:{dataset_id}"
        name = (meta.get("records") or [{}])[0].get("name") or dataset_id
        canon = dataset_id
    else:
        info = resolve_symbol_info(symbol)
        canon = info["symbol"]
        name = info["name"]
        sina = info["sina"]
        is_etf = info["kind"] == "etf"
        src = "akshare_live"

        if tf in ("1D", "1W", "1M"):
            cache_k = "1D_10Y"
            df_1d = None
            if not refresh:
                c_rec = storage.load_kline_cache(canon, cache_k)
                if c_rec and c_rec.get("records") and len(c_rec["records"]) >= 500:
                    df_1d = data_feed._records_to_df(c_rec["records"])
                    src = "sqlite_cache"
            if df_1d is None or len(df_1d) == 0:
                try:
                    raw = ak.fund_etf_hist_sina(symbol=sina) if is_etf else ak.index_zh_daily_sina(symbol=sina)
                    df_1d = _safe_dt_df(raw.tail(2600) if raw is not None and len(raw) > 2600 else raw)
                    if len(df_1d) > 0:
                        storage.save_kline_cache(canon, cache_k, data_feed._df_to_records(df_1d))
                        src = "akshare_live"
                except Exception:
                    df_1d = _safe_dt_df(pd.DataFrame())

            if len(df_1d) == 0:
                df_1d = generate_long_demo_bars(canon, "1D", years=8)
                src = "offline_demo"
            df = df_1d if tf == "1D" else data_feed.resample_daily_to_higher(df_1d, tf)
        else:
            # 分钟级回测（15m/30m/60m/120m）
            period = "60" if tf == "120m" else tf.replace("m", "")
            df_m = None
            if not refresh:
                c_rec = storage.load_kline_cache(canon, f"BT_{tf}")
                if c_rec and c_rec.get("records"):
                    df_m = data_feed._records_to_df(c_rec["records"])
                    src = "sqlite_cache"
            if df_m is None or len(df_m) == 0:
                try:
                    raw = ak.stock_zh_a_hist_min_sina(symbol=sina, period=period)
                    df_m = data_feed.resample_a_share_minutes(raw, tf)
                    if len(df_m) > 0:
                        storage.save_kline_cache(canon, f"BT_{tf}", data_feed._df_to_records(df_m))
                        src = "akshare_live"
                except Exception:
                    df_m = _safe_dt_df(pd.DataFrame())
            if len(df_m) == 0:
                df_m = generate_long_demo_bars(canon, tf, years=1)
                src = "offline_demo"
            df = _safe_dt_df(df_m)

    if len(df) > 0 and start_date:
        s_ts = pd.Timestamp(str(start_date)[:10])
        df = df[df["dt_ts"] >= s_ts]
    if len(df) > 0 and end_date:
        e_ts = pd.Timestamp(str(end_date)[:10]) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        df = df[df["dt_ts"] <= e_ts]
    df = df.reset_index(drop=True)
    return {
        "symbol": canon,
        "name": name,
        "tf": tf,
        "data_source": src,
        "bar_count": len(df),
        "start_date": str(df["dt_str"].iloc[0]) if len(df) else "",
        "end_date": str(df["dt_str"].iloc[-1]) if len(df) else "",
        "df": df,
    }


def _decode_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw_bytes.decode(enc)
        except Exception:
            continue
    return raw_bytes.decode("utf-8", errors="ignore")


def import_user_csv(raw_bytes: bytes, filename: str, target_tf: str = "auto") -> Dict[str, Any]:
    """解析并导入标准 CSV 或通达信导出的历史日线/分钟线文件"""
    text = _decode_bytes(raw_bytes)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 5:
        raise ValueError("导入文件有效行过少（至少需要 5 根 K 线）")

    # 跳过通达信首行标题（如 "000001 上证指数 5分钟线 前复权"）和末行 "数据来源:通达信"
    if lines and ("通达信" in lines[-1] or "数据来源" in lines[-1]):
        lines = lines[:-1]
    header_idx = 0
    for idx in range(min(4, len(lines))):
        low_ln = lines[idx].lower()
        if any(k in low_ln for k in ("日期", "date", "time", "时间", "open", "开盘")):
            header_idx = idx
            break
    data_lines = lines[header_idx:]
    first_row = data_lines[0]
    sep = "\t" if "\t" in first_row else ("," if "," in first_row else r"\s+")

    # 若无明显表头（纯通达信无表头导出：YYYY/MM/DD HHMM O H L C V A），构造列解析
    has_header = any(k in first_row.lower() for k in ("日期", "date", "time", "时间", "open", "开盘"))
    if has_header:
        df_raw = pd.read_csv(io.StringIO("\n".join(data_lines)), sep=sep, engine="python")
    else:
        df_raw = pd.read_csv(io.StringIO("\n".join(data_lines)), sep=sep, header=None, engine="python")
        if df_raw.shape[1] >= 7:
            df_raw.columns = ["日期", "时间", "open", "high", "low", "close", "volume"] + (
                ["amount"] if df_raw.shape[1] >= 8 else []
            ) + [f"c{i}" for i in range(8, df_raw.shape[1])]
        elif df_raw.shape[1] >= 6:
            df_raw.columns = ["日期", "open", "high", "low", "close", "volume"] + [f"c{i}" for i in range(6, df_raw.shape[1])]
        else:
            raise ValueError("无法识别 CSV/通达信列结构，请包含 日期,(时间),开盘,最高,最低,收盘,成交量")

    df_raw.columns = [str(c).strip() for c in df_raw.columns]
    cols_lower = {c.lower(): c for c in df_raw.columns}
    date_col = next((cols_lower[k] for k in ("日期", "date", "dt", "datetime", "day") if k in cols_lower), None)
    time_col = next((cols_lower[k] for k in ("时间", "time") if k in cols_lower), None)

    if date_col and time_col and date_col != time_col:
        # 合并通达信分开的 日期(2025/01/02) + 时间(0935 或 09:35)
        t_clean = df_raw[time_col].astype(str).str.strip().str.zfill(4).map(
            lambda x: f"{x[:2]}:{x[2:4]}:00" if re.match(r"^\d{4}$", x) else x
        )
        dt_vals = df_raw[date_col].astype(str).str.strip().str.replace("/", "-", regex=False) + " " + t_clean
    elif date_col:
        dt_vals = df_raw[date_col].astype(str).str.strip().str.replace("/", "-", regex=False)
    elif time_col:
        dt_vals = df_raw[time_col].astype(str).str.strip().str.replace("/", "-", regex=False)
    else:
        raise ValueError("缺少日期或时间列")

    # 清除原有日期/时间别名列，防止 _normalize_ohlcv 重命名后产生重复 dt 列
    drop_dt = [c for c in df_raw.columns if c.lower() in ("日期", "时间", "date", "time", "dt", "datetime", "day")]
    if drop_dt:
        df_raw = df_raw.drop(columns=drop_dt)
    df_raw["dt"] = dt_vals

    df = _safe_dt_df(df_raw)
    if len(df) < 10:
        raise ValueError("解析后有效 K 线不足 10 根，请检查文件格式")

    if target_tf in ("15m", "30m", "60m", "120m"):
        df_out = data_feed.resample_a_share_minutes(df, target_tf)
        if len(df_out) > 0:
            df = _safe_dt_df(df_out)
    elif target_tf in ("1W", "1M"):
        df = _safe_dt_df(data_feed.resample_daily_to_higher(df, target_tf))

    dataset_id = f"csv_{uuid.uuid4().hex[:8]}"
    base_name = os.path.basename(filename or dataset_id)
    meta = {
        "dataset_id": dataset_id,
        "name": base_name,
        "tf": target_tf,
        "bar_count": len(df),
        "start_date": str(df["dt_str"].iloc[0]),
        "end_date": str(df["dt_str"].iloc[-1]),
    }
    storage.save_kline_cache(f"USER_CSV:{dataset_id}", "RAW", data_feed._df_to_records(df))
    storage.save_kline_cache("USER_CSV_META", dataset_id, [meta])

    # 同步登记索引
    idx_rec = storage.load_kline_cache("USER_CSV_INDEX", "LIST")
    idx_list = (idx_rec or {}).get("records") or []
    idx_list = [x for x in idx_list if x.get("dataset_id") != dataset_id]
    idx_list.insert(0, meta)
    storage.save_kline_cache("USER_CSV_INDEX", "LIST", idx_list[:30])
    return meta


def list_imported_datasets() -> List[Dict[str, Any]]:
    idx_rec = storage.load_kline_cache("USER_CSV_INDEX", "LIST")
    return (idx_rec or {}).get("records") or []
