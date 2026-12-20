"""
股票热度"可验证"检查脚本
用法:
  .venv/bin/python check_heat.py 002261 --themes 华为昇腾 鸿蒙概念 信创 [--peers peers.txt] [--end 20261204]

思路（对应你的框架）：产业变化 -> 分歧 -> 分歧后板块是否共振 -> 资金是否跟上
每一项都输出原始数据和来源，结论只是对数据的规则化解读。

数据源（均经 akshare）：
  同花顺 概念指数 / 板块简介      -> 板块强弱、成交、涨跌家数
  新浪 个股/指数日线              -> 个股与同伴价格、市场成交量
  东方财富 主营构成/新闻/热门概念/龙虎榜/涨停池/资金流
  巨潮 互动易                     -> 公司自己怎么说
  深交所 融资融券                 -> 杠杆资金
"""
import argparse, os, sys, time, warnings, re, datetime as dt
warnings.filterwarnings("ignore")
# Windows GBK 控制台兜底：报告含 🟢/🔴/⚠️ 等字符，无法编码时替换输出而不是崩溃
for _s in (sys.stdout, sys.stderr):
    try: _s.reconfigure(errors="replace")
    except Exception: pass
import pandas as pd, numpy as np
import akshare as ak

pd.set_option("display.width", 200)
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")
os.makedirs(OUT, exist_ok=True)
LOG = []          # 数据获取日志（来源 / 成功失败）
MD = []           # 报告正文


def safe(name, fn, *a, **k):
    for i in range(2):
        try:
            r = fn(*a, **k)
            LOG.append(f"OK   {name}")
            return r
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(1)
    LOG.append(f"FAIL {name} -> {err}")
    return None


def h(t, lvl=2): MD.append("\n" + "#" * lvl + " " + t + "\n")
def p(t=""): MD.append(t)
def tbl(df, n=None):
    if df is None or len(df) == 0:
        p("_（无数据）_"); return
    d = df if n is None else df.head(n)
    p(d.to_markdown(index=False))


def sina_sym(code):
    if code.startswith(("6", "9")) and not code.startswith("92"): return "sh" + code
    if code.startswith(("8", "4", "92")): return "bj" + code
    return "sz" + code


def daily(code, start, end):
    df = safe(f"新浪日线 {code}", ak.stock_zh_a_hist_sina, symbol=sina_sym(code), start_date=start, end_date=end)
    if df is None or df.empty:
        df = safe(f"东财日线 {code}", ak.stock_zh_a_hist_em, symbol=code, start_date=start, end_date=end, adjust="")
        if df is None or df.empty: return None
        df = df.rename(columns={"日期": "date", "收盘": "close", "成交额": "amount", "换手率": "turnover"})
        df["turnover"] = df["turnover"] / 100
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    df["ret"] = df["close"].pct_change()
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--themes", nargs="+", required=True, help="同花顺概念名称，你认为的产业逻辑")
    ap.add_argument("--peers", help="同伴股票代码文件（一行一个），建议从券商软件导出板块成分股")
    ap.add_argument("--end", default=dt.date.today().strftime("%Y%m%d"))
    ap.add_argument("--days", type=int, default=60)
    a = ap.parse_args()
    code, end = a.code, a.end
    start = (pd.Timestamp(end) - pd.Timedelta(days=int(a.days * 1.6))).strftime("%Y%m%d")
    start_1y = (pd.Timestamp(end) - pd.Timedelta(days=380)).strftime("%Y%m%d")
    keywords = set(re.sub("概念|股", "", t) for t in a.themes) | {"华为"} if any("华为" in t or "鸿蒙" in t for t in a.themes) else set(a.themes)

    # ---------------- 个股基础 ----------------
    stk1y = daily(code, start_1y, end)
    if stk1y is None: sys.exit("个股日线获取失败")
    stk = stk1y[stk1y.index >= pd.Timestamp(start)]
    dates = stk.index
    last = dates[-1]
    name = code
    MD.insert(0, "")
    h(f"{code} 热度可验证检查（数据截至 {last.date()}）", 1)
    p(f"你指定的产业逻辑：**{' / '.join(a.themes)}**")

    # ============ 一、所属概念对不对 ============
    h("一、所属概念：是真业务还是蹭概念")
    zy = safe("东财 主营构成", ak.stock_zygc_em, symbol=sina_sym(code).upper())
    if zy is not None and len(zy):
        rp = zy["报告日期"].max()
        z = zy[(zy["报告日期"] == rp)].copy()
        z["收入占比%"] = (z["收入比例"] * 100).round(1)
        z["毛利率%"] = (z["毛利率"] * 100).round(1)
        p(f"**主营构成（{rp}）**——看与产业逻辑相关的业务占多少营收：")
        tbl(z[["分类类型", "主营构成", "收入占比%", "毛利率%"]])
    kw = safe("东财 个股热门概念", ak.stock_hot_keyword_em, symbol=sina_sym(code).upper())
    if kw is not None and len(kw):
        p("\n**东方财富：市场把它和哪些概念关联在一起（按讨论热度）**")
        tbl(kw[["概念名称", "热度"]])
        hit = kw[kw["概念名称"].isin(a.themes)]
        p(f"\n→ 你指定的概念中，东财热门关联命中：{list(hit['概念名称']) or '无'}")
    irm = safe("巨潮 互动易", ak.stock_irm_cninfo, symbol=code)
    if irm is not None and len(irm):
        rel = irm[irm["问题"].str.contains("|".join(keywords) + "|算力|订单", na=False)]
        p("\n**互动易：投资者就相关业务的提问（公司回答需人工核对）**")
        rel = rel.assign(回答=rel["回答内容"].fillna("（未回答/接口未返回）").str.slice(0, 120),
                         问题=rel["问题"].str.slice(0, 90))
        tbl(rel[["提问时间", "问题", "回答"]])

    # ============ 二、产业逻辑 / 事件时间线 ============
    h("二、本次上涨的产业逻辑：事件时间是否对得上")
    news = safe("东财 个股新闻", ak.stock_news_em, symbol=code)
    if news is not None and len(news):
        n = news[["发布时间", "新闻标题", "文章来源"]].sort_values("发布时间")
        tbl(n)
        p("\n→ 核对方法：事件发布时间应**早于**板块异动；若新闻都在大涨之后，多为事后解释。")

    # ============ 三、板块与分歧识别 ============
    h("三、板块强弱与分歧日识别（同花顺概念指数）")
    mkt = None
    sh = safe("新浪 上证指数", ak.index_zh_daily_sina, symbol="sh000001")
    sz = safe("新浪 深证成指", ak.index_zh_daily_sina, symbol="sz399001")
    if sh is not None and sz is not None:
        for d in (sh, sz): d["date"] = pd.to_datetime(d["date"])
        mkt = (sh.set_index("date")["volume"] + sz.set_index("date")["volume"]).rename("mkt_vol")
        mkt_ret = sz.set_index("date")["close"].pct_change().rename("mkt_ret")

    boards = {}
    for t in a.themes:
        b = safe(f"同花顺 概念指数 {t}", ak.stock_board_concept_index_ths, symbol=t, start_date=start, end_date=end)
        if b is None or b.empty: continue
        b = b.rename(columns={"日期": "date", "收盘价": "close", "成交量": "vol", "成交额": "amt"})
        b["date"] = pd.to_datetime(b["date"]); b = b.set_index("date").sort_index()
        b["ret"] = b["close"].pct_change()
        boards[t] = b
        time.sleep(0.5)

    main_t = None
    rows = []
    for t, b in boards.items():
        info = safe(f"同花顺 板块简介 {t}", ak.stock_board_concept_info_ths, symbol=t)
        iv = dict(zip(info["项目"], info["值"])) if info is not None else {}
        r20 = b["close"].iloc[-1] / b["close"].iloc[-21] - 1 if len(b) > 21 else np.nan
        share = (b["vol"] / mkt).dropna() if mkt is not None else pd.Series(dtype=float)
        rows.append({"概念": t, "最新涨幅%": round(b["ret"].iloc[-1] * 100, 2), "20日涨幅%": round(r20 * 100, 1),
                     "当日排名": iv.get("涨幅排名"), "涨跌家数": iv.get("涨跌家数"), "成交额(亿)": iv.get("成交额(亿)"),
                     "成交量占两市%(最新)": round(share.iloc[-1] * 100, 2) if len(share) else None,
                     "成交量占比5日前%": round(share.iloc[-6] * 100, 2) if len(share) > 6 else None,
                     "个股20日相关系数": round(stk["ret"].tail(20).corr(b["ret"].reindex(stk.index).tail(20)), 2)})
    bt = pd.DataFrame(rows)
    tbl(bt)
    if len(bt):
        main_t = bt.sort_values("个股20日相关系数", ascending=False)["概念"].iloc[0]
        p(f"\n→ 与个股走势最贴合的概念（20日相关性最高）：**{main_t}**。后续联动与分歧分析以它为主板块。")

    div_day = None
    if main_t:
        b = boards[main_t].copy()
        b["vol_ma5"] = b["vol"].rolling(5).mean().shift(1)
        b["run10"] = b["close"] / b["close"].shift(10) - 1
        b["share%"] = (b["vol"] / mkt * 100) if mkt is not None else np.nan
        cand = b[(b["ret"] <= -0.02) & (b["vol"] > 1.2 * b["vol_ma5"]) & (b["run10"].shift(1) > 0.05)]
        # 也把"冲高回落、长上影"视为分歧
        b["upper"] = (b["最高价"] - b["close"]) / b["close"].shift(1)
        cand2 = b[(b["upper"] >= 0.03) & (b["vol"] > 1.2 * b["vol_ma5"]) & (b["run10"].shift(1) > 0.05)]
        allc = pd.concat([cand, cand2]).sort_index()
        allc = allc[~allc.index.duplicated()]
        if len(allc): div_day = allc.index[-1]
        view = b.tail(15).copy()
        view["个股涨幅%"] = (stk["ret"].reindex(view.index) * 100).round(2)
        view["个股换手%"] = (stk["turnover"].reindex(view.index) * 100).round(1)
        view = view.reset_index()[["date", "close", "ret", "vol", "share%", "个股涨幅%", "个股换手%"]]
        view["date"] = view["date"].dt.date
        view["ret"] = (view["ret"] * 100).round(2)
        view["vol"] = (view["vol"] / 1e8).round(1)
        view["share%"] = view["share%"].round(2)
        view.columns = ["日期", f"{main_t}指数", "板块涨幅%", "板块成交量(亿股)", "占两市成交量%", "个股涨幅%", "个股换手%"]
        p(f"\n**{main_t} 最近15日（板块 vs 个股）**")
        tbl(view)
        if div_day is not None:
            post = b[b.index > div_day]
            p(f"\n→ 识别到的最近分歧日：**{div_day.date()}**（规则：前10日涨超5%后，放量下跌≥2% 或 放量长上影≥3%）。"
              f"分歧后已有 **{len(post)}** 个交易日数据。")
        else:
            p("\n→ 近期未识别到符合规则的分歧日。")

    # ============ 四、联动性（同伴篮子） ============
    h("四、联动性：同伴是否真的一起动")
    peers = []
    src = ""
    if a.peers and os.path.exists(a.peers):
        peers = [l.strip()[:6] for l in open(a.peers, encoding="utf-8", errors="ignore") if l.strip()]
        src = f"用户提供文件 {a.peers}"
    else:
        tds = [d.strftime("%Y%m%d") for d in dates[-10:]]
        own_ind = None; pool = []
        for d in tds:
            for fn, nm in ((ak.stock_zt_pool_em, "涨停池"), (ak.stock_zt_pool_zbgc_em, "炸板池")):
                z = safe(f"东财 {nm} {d}", fn, date=d)
                if z is not None and len(z):
                    z = z.assign(日=d); pool.append(z[["代码", "名称", "所属行业", "日"]])
        pool = pd.concat(pool) if pool else pd.DataFrame(columns=["代码", "名称", "所属行业", "日"])
        mine = pool[pool["代码"] == code]
        own_ind = mine["所属行业"].mode().iloc[0] if len(mine) else None
        inds = {"IT服务Ⅱ", "软件开发", "计算机设备", "通信设备"} | ({own_ind} if own_ind else set())
        cand = pool[pool["所属行业"].isin(inds) & (pool["代码"] != code)]
        cnt = cand.groupby(["代码", "名称", "所属行业"]).size().sort_values(ascending=False).reset_index(name="近10日涨停/炸板次数")
        rel = safe("东财 相关股票", ak.stock_hot_rank_relate_em, symbol=sina_sym(code).upper())
        relc = [s[2:] for s in rel["相关股票代码"]] if rel is not None else []
        peers = list(dict.fromkeys(list(cnt["代码"].head(40)) + relc))
        src = (f"**代理篮子**（东财接口无法获取板块成分股）：近10日涨停/炸板池中行业属于 {sorted(inds)} 的股票 "
               f"+ 东财'相关股票'，共 {len(peers)} 只。⚠️ 这不是严格的板块成分股，建议从券商软件导出 {main_t} 成分股，用 --peers 传入。")
        p(src); p(""); tbl(cnt, 20)

    rets, amts = {}, {}
    for c in peers:
        d = daily(c, start, end)
        if d is not None and len(d) > 5:
            rets[c] = d["ret"]; amts[c] = d["amount"]
        time.sleep(0.15)
    R = pd.DataFrame(rets).reindex(dates)
    A = pd.DataFrame(amts).reindex(dates)
    if R.shape[1]:
        ew = R.mean(axis=1)
        brd = pd.DataFrame({
            "日期": dates.date,
            "个股涨幅%": (stk["ret"] * 100).round(2).values,
            "同伴等权涨幅%": (ew * 100).round(2).values,
            "同伴上涨占比%": ((R > 0).sum(axis=1) / R.notna().sum(axis=1) * 100).round(0).values,
            "同伴涨超5%家数": (R > 0.05).sum(axis=1).values,
            "同伴涨停家数(≥9.8%)": (R > 0.098).sum(axis=1).values,
            "同伴大跌≤-5%家数": (R < -0.05).sum(axis=1).values,
            "同伴成交额(亿)": (A.sum(axis=1) / 1e8).round(0).values,
        })
        p(f"\n**同伴篮子（{R.shape[1]} 只）逐日共振情况（近15日）**")
        tbl(brd.tail(15))
        x = stk["ret"]
        c20 = x.tail(20).corr(ew.tail(20))
        up = x > 0.03; dn = x < -0.03
        follow_up = (ew[up] > 0).mean() if up.sum() else np.nan
        follow_dn = (ew[dn] < 0).mean() if dn.sum() else np.nan
        p(f"\n- 个股 vs 同伴等权：20日收益相关系数 **{c20:.2f}**（>0.5 才算联动明显）")
        p(f"- 个股大涨(>3%)日，同伴同步上涨比例：**{follow_up:.0%}**（{int(up.sum())} 天）")
        if dn.sum():
            p(f"- 个股大跌(<-3%)日，同伴同步下跌比例：**{follow_dn:.0%}**（{int(dn.sum())} 天）——跟涨不跟跌=假联动")

    # ============ 五、资金：多路 & 持续 ============
    h("五、资金：是否多路资金、是否持续")
    lhbd = safe("东财 龙虎榜上榜日", ak.stock_lhb_stock_detail_date_em, symbol=code)
    seats_by_day = {}
    if lhbd is not None and len(lhbd):
        lhbd["交易日"] = pd.to_datetime(lhbd["交易日"])
        recent = lhbd[lhbd["交易日"] >= dates[-15]].sort_values("交易日")
        recent = recent.drop_duplicates("交易日")
        rows = []
        for d in recent["交易日"]:
            ds = d.strftime("%Y%m%d")
            buy = safe(f"龙虎榜买入 {ds}", ak.stock_lhb_stock_detail_em, symbol=code, date=ds, flag="买入")
            sell = safe(f"龙虎榜卖出 {ds}", ak.stock_lhb_stock_detail_em, symbol=code, date=ds, flag="卖出")
            if buy is None: continue
            buy = buy.drop_duplicates("交易营业部名称").head(5)
            sell = sell.drop_duplicates("交易营业部名称").head(5) if sell is not None else pd.DataFrame(columns=buy.columns)
            seats_by_day[d] = (buy, sell)
            def kind(s):
                if "机构专用" in s: return "机构"
                if "股通" in s: return "外资通道"
                return "游资/营业部"
            rows.append({"日期": d.date(),
                         "买一~五净额合计(亿)": round(buy["净额"].sum() / 1e8, 2),
                         "买方构成": "、".join(f"{k}{v}" for k, v in buy["交易营业部名称"].map(kind).value_counts().items()),
                         "买方席位": " | ".join(s[-12:] for s in buy["交易营业部名称"]),
                         "卖方净额合计(亿)": round(sell["净额"].sum() / 1e8, 2)})
            time.sleep(0.3)
        p("**近15日龙虎榜（每个上榜日的前5买方/卖方）**")
        tbl(pd.DataFrame(rows))
        # 接力 / 一日游
        ds_sorted = sorted(seats_by_day)
        rel_rows = []
        for i in range(1, len(ds_sorted)):
            d0, d1 = ds_sorted[i - 1], ds_sorted[i]
            b0 = set(seats_by_day[d0][0]["交易营业部名称"]) - {"机构专用", "深股通专用", "沪股通专用"}
            b1 = set(seats_by_day[d1][0]["交易营业部名称"]) - {"机构专用", "深股通专用", "沪股通专用"}
            s1 = set(seats_by_day[d1][1]["交易营业部名称"])
            rel_rows.append({"前一上榜日": d0.date(), "后一上榜日": d1.date(),
                             "买方新面孔数": len(b1 - b0), "买方重复数": len(b1 & b0),
                             "前日买方→今日卖出(一日游)": len(b0 & s1)})
        if rel_rows:
            p("\n**接力 vs 一日游（剔除机构/股通，看营业部席位）**")
            tbl(pd.DataFrame(rel_rows))
            p("→ 买方新面孔多、一日游少 = 多路资金接力；反之 = 同一批资金自买自卖或快进快出。")

    # 融资余额
    mrows = []
    for d in dates[-10:]:
        ds = d.strftime("%Y%m%d")
        m = safe(f"深交所两融 {ds}", ak.stock_margin_detail_szse, date=ds) if not code.startswith("6") else \
            safe(f"上交所两融 {ds}", ak.stock_margin_detail_sse, date=ds)
        if m is not None and len(m):
            col = "证券代码" if "证券代码" in m.columns else m.columns[0]
            r = m[m[col].astype(str).str.zfill(6) == code]
            if len(r):
                mrows.append({"日期": d.date(), "融资余额(亿)": round(float(r["融资余额"].iloc[0]) / 1e8, 2),
                              "融资买入额(亿)": round(float(r["融资买入额"].iloc[0]) / 1e8, 2)})
        time.sleep(0.2)
    if mrows:
        mdf = pd.DataFrame(mrows)
        mdf["余额变化(亿)"] = mdf["融资余额(亿)"].diff().round(2)
        p("\n**融资余额（杠杆资金，T+1 披露）**"); tbl(mdf)

    # 换手分位 + 主力资金
    tv = stk1y["turnover"].dropna()
    pct = (tv < tv.iloc[-1]).mean()
    p(f"\n- 个股最新换手 **{tv.iloc[-1]*100:.1f}%**，处于近一年 **{pct:.0%}** 分位；"
      f"最新成交额 {stk1y['amount'].iloc[-1]/1e8:.1f} 亿，为20日均额的 "
      f"**{stk1y['amount'].iloc[-1]/stk1y['amount'].iloc[-21:-1].mean():.1f} 倍**")
    ff = safe("东财 个股资金流", ak.stock_fund_flow_individual_hist_em, symbol=code, market="sh" if code.startswith("6") else "sz")
    if ff is not None and len(ff):
        f = ff.tail(10)[["日期", "涨跌幅", "主力净流入-净额", "主力净流入-净占比", "超大单净流入-净额"]].copy()
        f["主力净流入-净额"] = (f["主力净流入-净额"] / 1e8).round(2)
        f["超大单净流入-净额"] = (f["超大单净流入-净额"] / 1e8).round(2)
        p("\n**东财主力资金流（按单笔金额估算，仅作参考，不代表真实资金身份）**"); tbl(f)

    # ============ 六、自动结论 ============
    h("六、规则化结论（每条都可回溯到上面的数据）")
    concl = []
    if main_t and div_day is not None:
        b = boards[main_t]
        post = b[b.index > div_day]
        if len(post) == 0:
            concl.append(f"🟡 **分歧日 {div_day.date()} 就是最新交易日**，'分歧之后'还没有数据。下一交易日起观察：板块是否收复分歧日跌幅、同伴上涨占比是否回到60%以上、成交占比是否维持。")
        else:
            rec = post["close"].iloc[-1] >= b.loc[div_day, "开盘价"]
            concl.append(f"{'🟢' if rec else '🔴'} 分歧后 {len(post)} 日，板块{'已' if rec else '未'}收复分歧日开盘价。")
    if main_t and len(bt):
        r = bt[bt["概念"] == main_t].iloc[0]
        if r["成交量占两市%(最新)"] and r["成交量占比5日前%"]:
            up_ = r["成交量占两市%(最新)"] > r["成交量占比5日前%"]
            concl.append(f"{'🟢' if up_ else '🔴'} 资金热度：{main_t} 成交量占两市比例 {r['成交量占比5日前%']}% → {r['成交量占两市%(最新)']}%（5日），资金{'仍在流入' if up_ else '在撤离'}。")
        if r["涨跌家数"]:
            try:
                u, d_ = map(int, str(r["涨跌家数"]).split("/"))
                ok = u / (u + d_) >= 0.6
                concl.append(f"{'🟢' if ok else '🔴'} 板块共振（最新日）：涨跌家数 {u}/{d_}，上涨占比 {u/(u+d_):.0%}（≥60% 才算共振）。")
            except Exception: pass
    if R.shape[1]:
        concl.append(f"{'🟢' if c20 > 0.5 else '🟡' if c20 > 0.3 else '🔴'} 联动性：与同伴20日相关系数 {c20:.2f}。")
        today_gap = stk["ret"].iloc[-1] - ew.iloc[-1]
        if abs(today_gap) > 0.04:
            concl.append(f"🟡 最新日个股 {stk['ret'].iloc[-1]:+.1%} vs 同伴 {ew.iloc[-1]:+.1%}，**明显背离**——个股独立走强/走弱，需区分'龙头抗跌'还是'资金抱团最后一棒'。")
    for c in concl: p("- " + c)

    h("附：数据获取日志", 3)
    p("```\n" + "\n".join(LOG) + "\n```")
    fn = os.path.join(OUT, f"{code}_{last.strftime('%Y%m%d')}.md")
    open(fn, "w", encoding="utf-8").write("\n".join(MD))
    print("\n".join(MD))
    print("\nREPORT:", fn)


if __name__ == "__main__":
    main()
