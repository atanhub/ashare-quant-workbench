"""
热度验证引擎：产业变化 -> 分歧 -> 分歧后板块是否共振 -> 资金是否跟上
所有函数返回可 JSON 序列化的 dict，供 app.py / 前端使用。
"""
import os, re, time, json, pickle, hashlib, threading, warnings, datetime as dt
warnings.filterwarnings("ignore")
from concurrent.futures import ThreadPoolExecutor
import requests
from bs4 import BeautifulSoup
import numpy as np, pandas as pd
import akshare as ak


def _patch_mini_racer_safe():
    """mini-racer 0.14+ (V8 PartitionAlloc) 多线程并发实例化/执行会导致进程级 FATAL 崩溃。
    在 engine 被各模块导入时统一加全局 RLock 串行化，不改 site-packages，不影响 HTTP 并发。"""
    try:
        import sys as _sys
        import py_mini_racer as _pmr
    except Exception:
        return
    if getattr(_pmr, "_wb_serialized", False):
        return
    _OrigMR = _pmr.MiniRacer
    _LOCK = threading.RLock()

    class _SafeMiniRacer:
        def __init__(self, *a, **kw):
            with _LOCK:
                self._mr = _OrigMR(*a, **kw)

        @classmethod
        def _wrap_existing(cls, inst):
            obj = cls.__new__(cls)
            obj._mr = inst
            return obj

        def __getattr__(self, name):
            inst = object.__getattribute__(self, "_mr")
            attr = getattr(inst, name)
            if not callable(attr):
                return attr

            def _locked(*a, **kw):
                with _LOCK:
                    return attr(*a, **kw)
            return _locked

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            try:
                with _LOCK:
                    if hasattr(self._mr, "close"):
                        self._mr.close()
            except Exception:
                pass
            return False

        def __del__(self):
            try:
                with _LOCK:
                    if getattr(self, "_mr", None) is not None:
                        self._mr = None
            except Exception:
                pass

    _pmr.MiniRacer = _SafeMiniRacer
    _pmr._wb_serialized = True

    # 覆盖使用 from py_mini_racer import MiniRacer 或模块级预创建全局实例的已加载模块
    for mod in list(_sys.modules.values()):
        try:
            items = list(vars(mod).items())
        except Exception:
            continue
        for k, v in items:
            if k == "_SafeMiniRacer":
                continue
            try:
                if v is _OrigMR:
                    setattr(mod, k, _SafeMiniRacer)
                elif isinstance(v, _OrigMR) and not isinstance(v, _SafeMiniRacer):
                    setattr(mod, k, _SafeMiniRacer._wrap_existing(v))
            except Exception:
                continue


_patch_mini_racer_safe()

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "data", "cache")
os.makedirs(CACHE, exist_ok=True)
_MEM_CACHE = {}
_MEM_LOCK = threading.Lock()


def _mem_get(key, ttl):
    with _MEM_LOCK:
        it = _MEM_CACHE.get(key)
        if it and (time.time() - it[0]) < ttl:
            return it[1]
    return None


def _mem_set(key, val):
    with _MEM_LOCK:
        _MEM_CACHE[key] = (time.time(), val)
    return val

# 按走势/交易属性划分的"伪概念"，不能代表产业逻辑
TECH_PAT = re.compile(r"近期新高|新低|趋势|换手|融资融券|股通|富时|MSCI|标普|罗素|昨日|涨停|连板|破净|低价|高价|"
                      r"送转|预盈|预增|扭亏|QFII|社保|基金重仓|机构重仓|证金|汇金|次新|ST|股权激励|转债|AH股|"
                      r"深成500|上证|中证|创业板综|HS300|央视50|茅指数|宁组合|专精特新|百元股|微盘|小盘|大盘|"
                      r"举牌|回购|养老金|保险重仓|券商重仓|信托重仓|密集调研|龙虎榜|热门|人气")


def is_tech(name): return bool(TECH_PAT.search(str(name)))


# ---------------------------------------------------------------- 工具
class Ctx:
    def __init__(self, progress=None, refresh=False):
        self.log, self.progress, self.refresh = [], progress or (lambda m, p: None), refresh

    def call(self, name, fn, cache_key=None, **kw):
        path = None
        if cache_key:
            path = os.path.join(CACHE, hashlib.md5(cache_key.encode()).hexdigest() + ".pkl")
            if not self.refresh and os.path.exists(path):
                try:
                    r = pickle.load(open(path, "rb")); self.log.append(f"CACHE {name}"); return r
                except Exception: pass
        err = ""
        for _ in range(2):
            try:
                r = fn(**kw)
                self.log.append(f"OK    {name}")
                if path is not None and r is not None:
                    pickle.dump(r, open(path, "wb"))
                return r
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:100]}"; time.sleep(0.8)
        self.log.append(f"FAIL  {name} -> {err}")
        return None


def sina_sym(code):
    if code.startswith("92") or code.startswith(("8", "4")): return "bj" + code
    if code.startswith(("6", "9")): return "sh" + code
    return "sz" + code


def rows(df, n=None):
    if df is None: return []
    d = df if n is None else df.head(n)
    d = d.replace([np.inf, -np.inf], np.nan)
    d = d.astype(object).where(pd.notna(d), None)
    out = d.to_dict(orient="records")
    for r in out:
        for k, v in r.items():
            if isinstance(v, (pd.Timestamp, dt.date)): r[k] = str(v)[:10]
            elif isinstance(v, (np.integer,)): r[k] = int(v)
            elif isinstance(v, (np.floating,)): r[k] = float(v)
    return out


def V(status, title, detail=""):
    return {"status": status, "title": title, "detail": detail}


def f2(x, n=2):
    try:
        return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), n)
    except Exception:
        return None


def daily(ctx, code, start, end):
    df = ctx.call(f"新浪日线 {code}", ak.stock_zh_a_hist_sina, cache_key=f"sina|{code}|{start}|{end}",
                  symbol=sina_sym(code), start_date=start, end_date=end)
    if df is None or len(df) == 0:
        df = ctx.call(f"东财日线 {code}", ak.stock_zh_a_hist_em, cache_key=f"em|{code}|{start}|{end}",
                      symbol=code, start_date=start, end_date=end, adjust="")
        if df is None or len(df) == 0: return None
        df = df.rename(columns={"日期": "date", "开盘": "open", "最高": "high", "最低": "low", "收盘": "close",
                                "成交量": "volume", "成交额": "amount", "换手率": "turnover"})
        if "volume" in df.columns:
            # 东财成交量单位为「手」，统一换算成与新浪一致的「股」
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce") * 100.0
        df["turnover"] = pd.to_numeric(df["turnover"], errors="coerce") / 100
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    df["ret"] = df["close"].pct_change()
    return df


_ths_map = None
_tl = threading.local()


def _sess():
    s = getattr(_tl, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"})
        _tl.s = s
    return s


def _fnum(v):
    if v is None: return None
    s = str(v).strip().replace("%", "").replace(",", "")
    if not s or s in ("-", "--", "null", "None"): return None
    try: return float(s)
    except Exception: return None


def em_quote(code):
    """获取东方财富个股/五档实时行情（hsmarketwg 接口）"""
    code = str(code).strip()[:6]
    if not re.match(r"^\d{6}$", code): return None
    try:
        r = _sess().get("https://hsmarketwg.eastmoney.com/api/SHSZQuoteSnapshot", params={"id": code}, timeout=5)
        if r.status_code != 200: return None
        d = r.json()
        rq = d.get("realtimequote")
        fq = d.get("fivequote") or {}
        if not isinstance(rq, dict) or not rq.get("date"): return None
        ds = str(rq["date"])
        date_fmt = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}" if len(ds) == 8 else ds
        price = _fnum(rq.get("currentPrice"))
        pre_close = _fnum(fq.get("yesClosePrice"))
        top_p = _fnum(d.get("topprice"))
        bot_p = _fnum(d.get("bottomprice"))
        vol = int(_fnum(rq.get("volume")) or 0)
        amt = float(_fnum(rq.get("amount")) or 0.0)
        asks = []
        for i in range(5, 0, -1):
            asks.append({"price": _fnum(fq.get(f"sale{i}")), "vol": int(_fnum(fq.get(f"sale{i}_count")) or 0)})
        bids = []
        for i in range(1, 6):
            bids.append({"price": _fnum(fq.get(f"buy{i}")), "vol": int(_fnum(fq.get(f"buy{i}_count")) or 0)})
        return {
            "code": code,
            "name": d.get("name") or code,
            "date": date_fmt,
            "time": rq.get("time") or "",
            "tradeperiod": d.get("tradeperiod"),
            "price": price,
            "pre_close": pre_close,
            "open": _fnum(rq.get("open")),
            "high": _fnum(rq.get("high")),
            "low": _fnum(rq.get("low")),
            "avg": _fnum(rq.get("avg")),
            "chg": _fnum(rq.get("zd")),
            "pct": _fnum(rq.get("zdf")),
            "turnover": _fnum(rq.get("turnover")),
            "vol": vol,
            "amount": amt,
            "amount_yi": round(amt / 1e8, 2),
            "wp": int(_fnum(rq.get("wp")) or 0),
            "np": int(_fnum(rq.get("np")) or 0),
            "top_price": top_p,
            "bottom_price": bot_p,
            "is_zt": bool(price and top_p and price >= top_p - 0.005),
            "is_dt": bool(price and bot_p and price <= bot_p + 0.005),
            "market": "A",
            "currency": "CNY",
            "five": {"asks": asks, "bids": bids},
        }
    except Exception:
        return None


def detect_market(code):
    c = str(code or "").strip()
    if re.match(r"^\d{6}$", c): return "A"
    if re.match(r"^\d{5}$", c): return "HK"
    return None


def _a_board_label(code, st=""):
    c = str(code or "").strip()
    if c.startswith(("688", "689")): return "科创板"
    if c.startswith(("300", "301")): return "创业板"
    if c.startswith(("92", "8", "4")) or st == "京A": return "北交所"
    if c.startswith("6"): return "沪A"
    if c.startswith(("0", "3")): return "深A"
    return st or "A股"


_SEARCH_CACHE = {}      # q -> (ts, results)  搜索结果内存缓存，减少打字过程中的重复请求
_SEARCH_TTL = 600
_A_ST = {"沪A", "深A", "京A", "科创板", "创业板"}


def _search_em_raw(q):
    """东财搜索原始条目（统一字段：code/name/pinyin/st）。
    主源：https://search-codetable.eastmoney.com/codetable/search/web —— HTTPS、返回干净 JSON，
          中文名 / 代码 / 拼音首字母（如 hwj→寒武纪）都支持。
    备用：http://searchapi.eastmoney.com/api/suggest/get —— 注意 HTTPS 版会返回 JSONP 包装且内容是
          passportWeb 用户结果，不是证券码表；HTTP 版才是 QuotationCodeTable。
    """
    try:
        r = _sess().get(
            "https://search-codetable.eastmoney.com/codetable/search/web",
            params={"keyword": q, "pageIndex": 1, "pageSize": 30},
            headers={"Referer": "https://quote.eastmoney.com/"},
            timeout=5,
        )
        if r.status_code == 200:
            res = (r.json() or {}).get("result") or []
            items = [{
                "code": str(x.get("code") or "").strip(),
                "name": str(x.get("shortName") or ""),
                "pinyin": str(x.get("pinyin") or ""),
                "st": str(x.get("securityTypeName") or ""),
            } for x in res if isinstance(x, dict)]
            if items: return items
    except Exception:
        pass
    try:
        r = _sess().get(
            "http://searchapi.eastmoney.com/api/suggest/get",
            params={"input": q, "type": "14", "token": "D43BF722C8E33BDC906FB84D85E326E8", "count": "30"},
            timeout=5,
        )
        txt = (r.text or "").strip()
        if txt and not txt.startswith("{"):
            i, j = txt.find("{"), txt.rfind("}")
            txt = txt[i:j + 1] if i >= 0 and j > i else ""
        data = (((json.loads(txt) if txt else {}) or {}).get("QuotationCodeTable") or {}).get("Data") or []
        return [{
            "code": str(it.get("Code") or "").strip(),
            "name": str(it.get("Name") or ""),
            "pinyin": str(it.get("PinYin") or ""),
            "st": str(it.get("SecurityTypeName") or ""),
        } for it in data if isinstance(it, dict)]
    except Exception:
        return []


def search_stocks(query, limit=10):
    """统一搜索 A股(含主板/创业板/科创板/北交所) 与 港股（支持代码、中文名称、拼音首字母）"""
    q = str(query or "").strip()
    if not q: return []
    hit = _SEARCH_CACHE.get(q)
    if hit and (time.time() - hit[0]) < _SEARCH_TTL:
        return hit[1][:limit]
    items = _search_em_raw(q)
    out, seen = [], set()
    for it in items:
        code, st = it["code"], it["st"]
        if re.match(r"^\d{6}$", code) and st in _A_ST:
            mkt = "A"
        elif re.match(r"^\d{5}$", code) and st == "港股":
            mkt = "HK"
            if code.startswith("8") and not q.startswith("8"):
                continue  # 跳过港股人民币双柜台 8xxxx，除非明确以 8 开头查询
        else:
            continue
        key = (mkt, code)
        if key in seen: continue
        seen.add(key)
        out.append({
            "code": code,
            "name": it["name"] or code,
            "market": mkt,
            "market_label": _a_board_label(code, st) if mkt == "A" else "港股",
            "pinyin": it["pinyin"],
        })
        if len(out) >= limit: break
    if out:
        _SEARCH_CACHE[q] = (time.time(), out)
    return out


def resolve_stock(query):
    """将输入的代码或名称解析为 (code, market, name)"""
    q = str(query or "").strip()
    if not q: return None, None, None
    m = detect_market(q)
    if m: return q, m, None
    res = search_stocks(q, limit=10)
    if not res: return None, None, None
    ql = q.lower()
    for it in res:
        if it["name"] == q or it["code"] == q.zfill(5) or (it.get("pinyin") or "").lower() == ql:
            return it["code"], it["market"], it["name"]
    for it in res:
        if it["name"].lower().startswith(ql):
            return it["code"], it["market"], it["name"]
    return res[0]["code"], res[0]["market"], res[0]["name"]


def hk_quotes_batch(codes):
    """批量获取港股（及恒指/恒生科技）新浪实时行情"""
    uniq, seen = [], set()
    for c in codes:
        c = str(c or "").strip().upper()
        if (re.match(r"^\d{5}$", c) or c in ("HSI", "HSTECH")) and c not in seen:
            seen.add(c); uniq.append(c)
    if not uniq: return {}
    out = {}
    for i in range(0, len(uniq), 50):
        batch = uniq[i:i + 50]
        try:
            r = _sess().get(
                "https://hq.sinajs.cn/list=" + ",".join(f"rt_hk{c}" for c in batch),
                headers={"Referer": "https://finance.sina.com.cn/"},
                timeout=6,
            )
            r.encoding = "gbk"
            for line in r.text.splitlines():
                m = re.match(r'var hq_str_rt_hk([^=]+)="([^"]*)";', line.strip())
                if not m or not m.group(2): continue
                c = m.group(1)
                f = m.group(2).split(",")
                if len(f) < 19: continue
                is_idx = c in ("HSI", "HSTECH")
                price = _fnum(f[6])
                pre_close = _fnum(f[3])
                vol = int(_fnum(f[12]) or 0)
                raw_amt = float(_fnum(f[11]) or 0.0)
                amount = raw_amt * 1000.0 if is_idx else raw_amt
                amount_yi = round(raw_amt / 1e5, 2) if is_idx else round(raw_amt / 1e8, 2)
                out[c] = {
                    "code": c,
                    "name": f[1] or c,
                    "date": f[17].replace("/", "-"),
                    "time": f[18],
                    "tradeperiod": None,
                    "price": price,
                    "pre_close": pre_close,
                    "open": _fnum(f[2]),
                    "high": _fnum(f[4]),
                    "low": _fnum(f[5]),
                    "avg": round(amount / vol, 3) if vol and not is_idx else None,
                    "chg": _fnum(f[7]),
                    "pct": _fnum(f[8]),
                    "buy1": _fnum(f[9]),
                    "sell1": _fnum(f[10]),
                    "pe": _fnum(f[13]),
                    "high52": _fnum(f[15]),
                    "low52": _fnum(f[16]),
                    "turnover": None,
                    "vol": vol,
                    "amount": amount,
                    "amount_yi": amount_yi,
                    "wp": None, "np": None,
                    "top_price": None, "bottom_price": None,
                    "is_zt": False, "is_dt": False,
                    "market": "HK",
                    "currency": "HKD",
                    "five": None,
                }
        except Exception:
            pass
    return out


def hk_quote(code):
    return hk_quotes_batch([code]).get(str(code).strip().upper())


def em_quotes_batch(codes):
    """并发批量获取东方财富实时行情"""
    uniq = []
    seen = set()
    for c in codes:
        c6 = str(c).strip()[:6]
        if re.match(r"^\d{6}$", c6) and c6 not in seen:
            seen.add(c6)
            uniq.append(c6)
    if not uniq: return {}
    out = {}
    with ThreadPoolExecutor(max_workers=min(10, len(uniq))) as ex:
        for c, q in zip(uniq, ex.map(em_quote, uniq)):
            if q is not None:
                out[c] = q
    return out


def _load_ths_map(ctx=None):
    global _ths_map
    if _ths_map: return _ths_map
    cp = os.path.join(CACHE, f"ths_code_map_{dt.date.today().strftime('%Y%m%d')}.json")
    if os.path.exists(cp):
        try:
            _ths_map = json.load(open(cp, encoding="utf-8"))
            if _ths_map: return _ths_map
        except Exception:
            pass
    if ctx is not None:
        df = ctx.call("同花顺 概念列表", ak.stock_board_concept_name_ths, cache_key=f"thsnames|{dt.date.today()}")
    else:
        try: df = ak.stock_board_concept_name_ths()
        except Exception: df = None
    if df is not None and len(df):
        _ths_map = {str(r["name"]): str(r["code"]) for _, r in df.iterrows()}
        try: json.dump(_ths_map, open(cp, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception: pass
    return _ths_map or {}


def ths_names(ctx):
    return list(_load_ths_map(ctx).keys())


def ths_board_live(board_name):
    """快速获取同花顺概念板块当日实时概况"""
    mp = _load_ths_map()
    code = mp.get(board_name)
    if not code: return None
    try:
        r = _sess().get(f"https://q.10jqka.com.cn/gn/detail/code/{code}/", timeout=6)
        if r.status_code != 200: return None
        soup = BeautifulSoup(r.text, "lxml")
        box = soup.find("div", class_="board-infos")
        if not box: return None
        dts = [x.text.strip() for x in box.find_all("dt")]
        dds = [x.text.strip().replace("\n", "/") for x in box.find_all("dd")]
        return dict(zip(dts, dds)) if dts else None
    except Exception:
        return None


def map_ths(ctx, name):
    names = ths_names(ctx)
    if name in names: return name
    base = re.sub(r"概念|股|板块", "", name)
    for n in names:
        if base and (base in n or re.sub(r"概念|股|\(.*\)", "", n) == base): return n
    return None


def hk_core_info(ctx, code):
    def _fetch():
        r = _sess().get("https://emweb.securities.eastmoney.com/PC_HKF10/CoreReading/PageAjax", params={"code": code}, timeout=6)
        return r.json() if r.status_code == 200 else None
    return ctx.call(f"东财港股F10 {code}", _fetch, cache_key=f"hkcore|{code}|{dt.date.today()}")


def hk_company_profile(ctx, code):
    def _fetch():
        r = _sess().get("https://emweb.securities.eastmoney.com/PC_HKF10/CompanyProfile/PageAjax", params={"code": code}, timeout=6)
        return r.json() if r.status_code == 200 else None
    return ctx.call(f"东财港股资料 {code}", _fetch, cache_key=f"hkprof|{code}|{dt.date.today()}")


def hk_industry_peers(ctx, code, limit=25):
    def _fetch():
        r = _sess().get(
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            params={
                "reportName": "RPT_PCF10_INDUSTRY_SCALE",
                "columns": "CORRE_SECURITY_CODE,CORRE_SECURITY_NAME,TYPE_NAME,HKTOTAL_MARKET_CAP,OPERATE_INCOME,HKTOTAL_CAP_RANK",
                "filter": f'(SECUCODE="{code}.HK")',
                "sortColumns": "HKTOTAL_CAP_RANK",
                "sortTypes": "1",
                "pageSize": "40",
            },
            timeout=8,
        )
        return (r.json().get("result") or {}).get("data") or []
    raw = ctx.call(f"东财港股同业 {code}", _fetch, cache_key=f"hkpeers|{code}|{dt.date.today()}") or []
    ind = str(raw[0]["TYPE_NAME"]) if raw and raw[0].get("TYPE_NAME") else "港股同业"
    peers = []
    for x in raw:
        c = str(x.get("CORRE_SECURITY_CODE") or "").strip()
        if not re.match(r"^\d{5}$", c) or c == code or c.startswith("8"):
            continue
        mc = x.get("HKTOTAL_MARKET_CAP")
        peers.append({
            "代码": c,
            "名称": str(x.get("CORRE_SECURITY_NAME") or c),
            "所属行业": str(x.get("TYPE_NAME") or ind),
            "总市值(亿港元)": f2(float(mc) / 1e8, 1) if mc else None,
            "行业排名": x.get("HKTOTAL_CAP_RANK"),
        })
        if len(peers) >= limit:
            break
    return ind, peers


def daily_hk(ctx, code, start, end):
    df = ctx.call(f"港股日线 {code}", ak.stock_hk_hist_sina, cache_key=f"hkdaily|{code}|{dt.date.today()}",
                  symbol=code, period="daily", adjust="")
    if df is None or len(df) == 0: return None
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    df["ret"] = df["close"].pct_change()
    df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
    return df if len(df) else None


def _build_divergences(B, dates, stk_ret, upr_s):
    b = B.copy()
    b["vol_ma5"] = b["vol"].rolling(5).mean().shift(1)
    b["run10"] = b["close"].shift(1) / b["close"].shift(11) - 1
    b["upper"] = (b["high"] - b["close"]) / b["close"].shift(1)
    cond_drop = (b["ret"] <= -0.02) & (b["vol"] > 1.2 * b["vol_ma5"])
    cond_shadow = (b["upper"] >= 0.03) & (b["vol"] > 1.2 * b["vol_ma5"])
    cond_breadth = (upr_s < 45) & (upr_s.shift(1) >= 80)
    divmask = (cond_drop | cond_shadow | cond_breadth) & (b["run10"] > 0.05)
    divs, idx = [], list(b.index)
    for d in b.index[divmask]:
        if d < dates[0]: continue
        i = idx.index(d)
        typ = "放量下跌" if cond_drop[d] else "放量长上影" if cond_shadow[d] else "同伴普跌"
        prev_close = b["close"].iloc[i - 1]
        post = b.iloc[i + 1:i + 4]
        ev = {"日期": str(d.date()), "类型": typ, "板块涨幅%": f2(b.loc[d, "ret"] * 100),
              "同伴上涨占比%": f2(upr_s.get(d), 0), "成交占大盘%": f2(b.loc[d, "share"]),
              "个股涨幅%": f2(stk_ret.get(d, np.nan) * 100), "收复线": f2(prev_close)}
        if len(post) == 0:
            ev.update({"分歧后天数": 0, "结果": "待观察"})
        else:
            d1 = post.index[0]
            rec = bool((post["close"] >= prev_close).any())
            up1 = upr_s.get(d1)
            sh_keep = bool(post["share"].mean() >= 0.8 * b.loc[d, "share"]) if pd.notna(b.loc[d, "share"]) else None
            ok = rec and (up1 is not None and up1 >= 60)
            ev.update({"分歧后天数": int(len(post)), "次日板块%": f2(post["ret"].iloc[0] * 100),
                       "次日同伴上涨占比%": f2(up1, 0), "3日内收复": "是" if rec else "否",
                       "成交维持": "是" if sh_keep else "否" if sh_keep is not None else None,
                       "结果": "分歧转一致✅" if ok and sh_keep is not False else ("弱修复" if rec else "未修复❌")})
        divs.append(ev)
    return divs


# ---------------------------------------------------------------- 概念建议
def suggest_concepts(query):
    ctx = Ctx()
    code, market, resolved_name = resolve_stock(query)
    if not code:
        return {"error": f"未找到匹配的 A股/港股：{query}"}
    if market == "HK":
        core = hk_core_info(ctx, code) or {}
        ind, peers = hk_industry_peers(ctx, code)
        name = resolved_name or ((core.get("zqzl") or {}).get("zqjc")) or code
        q = hk_quote(code)
        if q and q.get("name"): name = q["name"]
        concepts = []
        if ind:
            concepts.append({"name": f"港股同业：{ind}", "heat": len(peers), "tech": False, "ths": f"港股同业：{ind}"})
        concepts.append({"name": "恒生科技", "heat": 30, "tech": False, "ths": "恒生科技"})
        concepts.append({"name": "恒生指数", "heat": 80, "tech": False, "ths": "恒生指数"})
        return {"code": code, "name": name, "market": "HK", "market_label": "港股",
                "concepts": concepts, "ths_all": [c["ths"] for c in concepts], "log": ctx.log}

    kw = ctx.call("东财 个股热门概念", ak.stock_hot_keyword_em, symbol=sina_sym(code).upper())
    irm = ctx.call("巨潮 互动易", ak.stock_irm_cninfo, cache_key=f"irm|{code}|{dt.date.today()}", symbol=code)
    name = str(irm["公司简称"].iloc[0]) if irm is not None and len(irm) else (resolved_name or code)
    if name == code:
        q = em_quote(code)
        if q and q.get("name"): name = q["name"]
    out = []
    if kw is not None:
        for _, r in kw.iterrows():
            n = r["概念名称"]
            out.append({"name": n, "heat": int(r["热度"]), "tech": is_tech(n), "ths": map_ths(ctx, n)})
    return {"code": code, "name": name, "market": "A", "market_label": _a_board_label(code),
            "concepts": out, "ths_all": ths_names(ctx), "log": ctx.log}


# ---------------------------------------------------------------- 情绪 / 分时 / 买点决策
DEFAULT_DECISION_PARAMS = {
    "max_stop_pct": 10.0,
    "high_run_pct": 45.0,
    "res_pct": 50.0,
    "dt_red": 20,
    "allow_high_div": True,
}


def _is_20cm_target(code=None, market="A"):
    if str(market or "A").upper() == "HK":
        return True
    c = str(code or "").strip()
    return c.startswith(("30", "68", "8", "4", "92"))


def get_sse_gate_safe(refresh=False):
    """获取「上证多周期」红绿灯与情绪门禁（60秒内存缓存，异常安全兜底）"""
    if not refresh:
        c = _mem_get("sse_gate_v1", 60)
        if c is not None:
            return c
    try:
        from sse_mtf import blueprint as sse_bp, rules_engine as sse_re
        macro = sse_bp._get_market_macro_safe(refresh=refresh)
        res = sse_re.run_full_analysis("000001.SH", refresh=False, market_macro=macro)
        ref = res.get("referee") or {}
        sent = res.get("sentiment_meter") or {}
        da = res.get("daily_action") or {}
        out = {
            "available": True,
            "referee_tier": ref.get("tier"),
            "referee_light": ref.get("light"),
            "referee_title": ref.get("title"),
            "sent_stage": sent.get("stage"),
            "sent_label": sent.get("label"),
            "sent_emoji": sent.get("emoji"),
            "sent_red_alert": bool(sent.get("red_alert")),
            "buy_action": (da.get("buy_signal") or {}).get("action"),
            "sell_action": (da.get("sell_signal") or {}).get("action"),
            "final_pos_cap_pct": da.get("final_pos_cap_pct"),
            "final_pos_cap_label": da.get("final_pos_cap_label"),
        }
        return _mem_set("sse_gate_v1", out)
    except Exception:
        return {"available": False}


def _compute_prev_zt_effect(Rt, market="A", live_peers_list=None, prev_zt_codes=None):
    """计算同板块昨日涨停(或前排大涨)今日赚钱效应"""
    codes = list(prev_zt_codes or [])
    is_fallback = False
    if not codes and Rt is not None and Rt.shape[1] and len(Rt) >= 2:
        prev_row = Rt.iloc[-2].dropna()
        zt_list, strong_list = [], []
        for c, r in prev_row.items():
            cs = str(c)
            thr = (0.08 if market == "HK" else (0.19 if cs.startswith(("30", "68")) else 0.095))
            if float(r) >= thr:
                zt_list.append((cs, float(r)))
            elif float(r) >= (0.06 if market == "HK" else 0.068):
                strong_list.append((cs, float(r)))
        if zt_list:
            zt_list.sort(key=lambda x: -x[1])
            codes = [x[0] for x in zt_list[:8]]
        elif strong_list:
            strong_list.sort(key=lambda x: -x[1])
            codes = [x[0] for x in strong_list[:6]]
            is_fallback = True

    if not codes:
        return {"cnt": 0, "codes": [], "is_fallback": False, "avg_pct": None, "red_ratio": None, "kill_ratio": 0.0, "leader_pct": None, "leader_ok": False}

    today_rets = []
    if live_peers_list:
        pmap = {str(p.get("code") or p.get("代码") or ""): _fnum(p.get("pct") if p.get("pct") is not None else p.get("涨幅%")) for p in live_peers_list}
        for c in codes:
            if c in pmap and pmap[c] is not None:
                today_rets.append(float(pmap[c]))
    if not today_rets and Rt is not None and len(Rt) >= 1:
        last_row = Rt.iloc[-1]
        for c in codes:
            if c in last_row.index and pd.notna(last_row[c]):
                today_rets.append(round(float(last_row[c]) * 100.0, 2))

    if not today_rets:
        return {"cnt": 0, "codes": codes, "is_fallback": is_fallback, "avg_pct": None, "red_ratio": None, "kill_ratio": 0.0, "leader_pct": None, "leader_ok": False}

    cnt = len(today_rets)
    avg_pct = round(sum(today_rets) / cnt, 2)
    red_ratio = round(sum(x > 0 for x in today_rets) / cnt * 100.0, 1)
    kill_ratio = round(sum(x <= -5.0 for x in today_rets) / cnt * 100.0, 1)
    leader_pct = round(today_rets[0], 2)
    return {
        "cnt": cnt,
        "codes": codes,
        "is_fallback": is_fallback,
        "avg_pct": avg_pct,
        "red_ratio": red_ratio,
        "kill_ratio": kill_ratio,
        "leader_pct": leader_pct,
        "leader_ok": bool(leader_pct > 0),
    }


def market_sentiment_a(date_str=None):
    """A股全市场短线情绪门禁（涨停/炸板/跌停/昨日涨停溢价）"""
    ds = (date_str or dt.date.today().strftime("%Y%m%d")).replace("-", "")
    is_today = ds >= dt.date.today().strftime("%Y%m%d")
    if is_today:
        cached = _mem_get(f"sent|{ds}", 60)
        if cached is not None: return cached
    else:
        cp = os.path.join(CACHE, f"sent_{ds}.json")
        if os.path.exists(cp):
            try: return json.load(open(cp, encoding="utf-8"))
            except Exception: pass

    def _safe_pool(fn):
        try:
            df = fn(date=ds)
            return df if df is not None else pd.DataFrame()
        except Exception:
            return pd.DataFrame()

    zt = _safe_pool(ak.stock_zt_pool_em)
    zb = _safe_pool(ak.stock_zt_pool_zbgc_em)
    dt_df = _safe_pool(ak.stock_zt_pool_dtgc_em)
    prev = _safe_pool(ak.stock_zt_pool_previous_em)
    n_zt, n_zb, n_dt = len(zt), len(zb), len(dt_df)
    zb_rate = round(n_zb / (n_zt + n_zb) * 100, 1) if (n_zt + n_zb) else 0.0
    max_lb = int(pd.to_numeric(zt["连板数"], errors="coerce").max()) if n_zt and "连板数" in zt.columns else 0
    prev_pcts = pd.to_numeric(prev["涨跌幅"], errors="coerce").dropna() if len(prev) and "涨跌幅" in prev.columns else pd.Series(dtype=float)
    res = {
        "market": "A",
        "date": f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}" if len(ds) == 8 else ds,
        "zt": n_zt,
        "zb": n_zb,
        "dt": n_dt,
        "zb_rate": zb_rate,
        "max_lb": max_lb,
        "prev_cnt": len(prev),
        "prev_avg_pct": f2(prev_pcts.mean(), 2) if len(prev_pcts) else None,
        "prev_red_pct": f2((prev_pcts > 0).mean() * 100, 1) if len(prev_pcts) else None,
    }
    if is_today:
        _mem_set(f"sent|{ds}", res)
    elif (n_zt + n_zb + n_dt) > 0:
        try: json.dump(res, open(os.path.join(CACHE, f"sent_{ds}.json"), "w", encoding="utf-8"), ensure_ascii=False)
        except Exception: pass
    return res


def intraday_a_metrics(code, pre_close=None, prev_day_amt=None, target_date=None):
    """A股1分钟分时与VWAP均价线承接指标"""
    code = str(code).strip()[:6]
    if not re.match(r"^\d{6}$", code): return None
    ck = f"m1|{code}|{target_date or 'latest'}"
    cached = _mem_get(ck, 30)
    if cached is not None:
        # 若调用方补充了 pre_close / prev_day_amt，按最新参数更新衍生指标
        res = dict(cached)
    else:
        try:
            df = ak.stock_zh_a_hist_min_sina(symbol=sina_sym(code), period="1")
        except Exception:
            return None
        if df is None or len(df) == 0: return None
        df = df.copy()
        df["dstr"] = df["day"].astype(str).str.slice(0, 10)
        td = target_date if (target_date and (df["dstr"] == target_date).any()) else df["dstr"].iloc[-1]
        day_df = df[df["dstr"] == td].copy()
        if len(day_df) == 0: return None
        for col in ("open", "high", "low", "close", "volume", "amount"):
            day_df[col] = pd.to_numeric(day_df[col], errors="coerce")
        day_df = day_df.dropna(subset=["close", "volume"])
        if len(day_df) == 0: return None
        cvol = day_df["volume"].cumsum().replace(0, np.nan)
        camt = day_df["amount"].cumsum()
        day_df["vwap"] = (camt / cvol).fillna(day_df["close"])
        res = {
            "date": td,
            "times": [str(x)[11:16] for x in day_df["day"]],
            "prices": [round(float(x), 2) for x in day_df["close"]],
            "vwap": [round(float(x), 2) for x in day_df["vwap"]],
            "open_price": round(float(day_df["open"].iloc[0]), 2),
            "intraday_low": round(float(day_df["low"].min()), 2),
            "intraday_high": round(float(day_df["high"].max()), 2),
            "latest_price": round(float(day_df["close"].iloc[-1]), 2),
            "latest_vwap": round(float(day_df["vwap"].iloc[-1]), 2),
            "above_vwap_now": bool(day_df["close"].iloc[-1] >= day_df["vwap"].iloc[-1]),
            "above_vwap_pct": round(float((day_df["close"] >= day_df["vwap"]).mean() * 100), 1),
            "first15_high": round(float(day_df.iloc[:15]["high"].max()), 2),
            "first30_amt": float(day_df.iloc[:30]["amount"].sum()),
        }
        _mem_set(ck, res)
        res = dict(res)

    pc = _fnum(pre_close)
    res["pre_close"] = pc
    res["open_pct"] = f2((res["open_price"] / pc - 1) * 100, 2) if pc and pc > 0 else None
    res["first15_red"] = bool(res["first15_high"] >= pc) if pc and pc > 0 else None
    pa = _fnum(prev_day_amt)
    res["first30_amt_ratio"] = f2(res["first30_amt"] / pa * 100, 1) if pa and pa > 0 else None
    return res


def _compute_role_and_pos(stk, stk1y, dates, Rt, At, ignition_date=None, code=None, market="A"):
    """计算位置指标、换手定性、个股强庄分歧与板块角色/卡位警告"""
    price = float(stk1y["close"].iloc[-1])
    ma5 = float(stk1y["close"].tail(5).mean()) if len(stk1y) >= 5 else None
    ma10 = float(stk1y["close"].tail(10).mean()) if len(stk1y) >= 10 else None
    pre_close = float(stk1y["close"].iloc[-2]) if len(stk1y) >= 2 else None
    prev_high = float(stk1y["high"].iloc[-2]) if len(stk1y) >= 2 and "high" in stk1y.columns else None
    prev_day_amt = float(stk1y["amount"].iloc[-2]) if len(stk1y) >= 2 and "amount" in stk1y.columns else None
    amt_ma5 = float(stk1y["amount"].tail(6).iloc[:-1].mean()) if len(stk1y) >= 6 and "amount" in stk1y.columns else None
    latest_amt = float(stk1y["amount"].iloc[-1]) if "amount" in stk1y.columns else None
    vol_ratio = f2(latest_amt / amt_ma5, 2) if amt_ma5 and amt_ma5 > 0 and latest_amt is not None else None

    open_latest = float(stk1y["open"].iloc[-1]) if "open" in stk1y.columns else price
    high_latest = float(stk1y["high"].iloc[-1]) if "high" in stk1y.columns else price
    day_ret_pct = f2((price / pre_close - 1) * 100, 2) if pre_close and pre_close > 0 else None
    upper_shadow_pct = f2((high_latest - max(open_latest, price)) / pre_close * 100, 2) if pre_close and pre_close > 0 else None

    turnover_pct, prev_turnover_pct, turnover_ratio = None, None, None
    if "turnover" in stk1y.columns and stk1y["turnover"].dropna().shape[0]:
        tv_s = stk1y["turnover"].dropna()
        turnover_pct = f2(float(tv_s.iloc[-1]) * 100.0, 2)
        if len(tv_s) >= 2 and float(tv_s.iloc[-2]) > 0:
            prev_turnover_pct = f2(float(tv_s.iloc[-2]) * 100.0, 2)
            turnover_ratio = f2(float(tv_s.iloc[-1]) / float(tv_s.iloc[-2]), 2)

    # 个股/强庄级近5日良性分歧探测（不死等全板块暴跌-2%）
    stock_div_age, stock_div_low, stock_div_recover_px = None, None, None
    if len(stk1y) >= 6:
        ma5_s = stk1y["close"].rolling(5).mean()
        tail_idx = list(range(max(1, len(stk1y) - 5), len(stk1y)))
        for k in reversed(tail_idx):
            c_k = float(stk1y["close"].iloc[k])
            pc_k = float(stk1y["close"].iloc[k - 1])
            o_k = float(stk1y["open"].iloc[k]) if "open" in stk1y.columns else c_k
            h_k = float(stk1y["high"].iloc[k]) if "high" in stk1y.columns else c_k
            l_k = float(stk1y["low"].iloc[k]) if "low" in stk1y.columns else c_k
            r_k = (c_k / pc_k - 1.0) * 100.0 if pc_k > 0 else 0.0
            up_k = (h_k - max(o_k, c_k)) / pc_k * 100.0 if pc_k > 0 else 0.0
            m5_k = ma5_s.iloc[k]
            prev_r = ((pc_k / float(stk1y["close"].iloc[k - 2])) - 1.0) * 100.0 if k >= 2 and float(stk1y["close"].iloc[k - 2]) > 0 else 0.0
            is_stk_div = (
                up_k >= 3.0
                or (r_k <= -1.5 and prev_r >= 3.0)
                or (prev_r >= 7.0 and r_k < 5.0)
                or (pd.notna(m5_k) and l_k <= float(m5_k) * 1.01 and c_k >= float(m5_k) * 0.99)
            )
            if is_stk_div:
                stock_div_age = (len(stk1y) - 1) - k
                stock_div_low = f2(l_k)
                stock_div_recover_px = f2(max(o_k, pc_k))
                break

    run_pct = None
    if ignition_date:
        ig = pd.Timestamp(ignition_date)
        before_ig = stk1y[stk1y.index < ig]
        base_px = float(before_ig["close"].iloc[-1]) if len(before_ig) else float(stk1y.loc[ig, "open"]) if ig in stk1y.index else None
        if base_px and base_px > 0:
            run_pct = f2((price / base_px - 1) * 100, 1)
    if run_pct is None and len(stk1y) >= 11:
        run_pct = f2((price / float(stk1y["close"].iloc[-11]) - 1) * 100, 1)

    role_type, role_label = "follow", "后排跟风"
    run_rank, amt_rank, peer_n = None, None, int(Rt.shape[1]) if Rt is not None else 0
    cut_in_warn, cut_in_names = False, []
    if Rt is not None and Rt.shape[1]:
        w = min(10, len(dates))
        peer_cum = (1.0 + Rt.tail(w).fillna(0.0)).prod() - 1.0
        stk_cum = float((1.0 + stk["ret"].tail(w).fillna(0.0)).prod() - 1.0)
        run_rank = int((peer_cum > stk_cum).sum() + 1)
        peer_amt5 = At.tail(5).mean()
        stk_amt5 = float(stk["amount"].tail(5).mean()) if "amount" in stk.columns else 0.0
        amt_rank = int((peer_amt5 > stk_amt5).sum() + 1)
        if run_rank <= max(2, int(round(peer_n * 0.15))) and stk_cum > 0.05:
            role_type, role_label = "leader", "核心龙头"
        elif amt_rank <= 3 and stk_cum > 0 and (ma10 is None or price >= ma10 * 0.98):
            role_type, role_label = "midcap", "容量中军"
        elif run_rank <= max(5, int(round(peer_n * 0.35))) and stk_cum > 0:
            role_type, role_label = "front", "前排助攻"
        # 卡位警告：同伴最新日大涨≥8%且近5日累计涨幅反超本股，同时本股当日跑输同伴中位数
        peer_5d = (1.0 + Rt.tail(5).fillna(0.0)).prod() - 1.0
        stk_5d = float((1.0 + stk["ret"].tail(5).fillna(0.0)).prod() - 1.0)
        last_r = Rt.iloc[-1]
        med_r = float(last_r.median()) if last_r.notna().any() else 0.0
        stk_last = float(stk["ret"].iloc[-1]) if pd.notna(stk["ret"].iloc[-1]) else 0.0
        cut_cands = last_r[(last_r >= 0.08) & (peer_5d > stk_5d)].index.tolist()
        if cut_cands and stk_last < med_r:
            cut_in_warn = True
            cut_in_names = [str(c) for c in cut_cands[:3]]

    return {
        "code": str(code or ""),
        "is_20cm": _is_20cm_target(code, market),
        "price": f2(price),
        "pre_close": f2(pre_close),
        "prev_high": f2(prev_high),
        "latest_low": f2(float(stk1y["low"].iloc[-1])) if "low" in stk1y.columns else None,
        "latest_high": f2(high_latest),
        "day_ret_pct": day_ret_pct,
        "upper_shadow_pct": upper_shadow_pct,
        "turnover_pct": turnover_pct,
        "prev_turnover_pct": prev_turnover_pct,
        "turnover_ratio": turnover_ratio,
        "stock_div_age": stock_div_age,
        "stock_div_low": stock_div_low,
        "stock_div_recover_px": stock_div_recover_px,
        "prev_day_amt": prev_day_amt,
        "amt_ma5": amt_ma5,
        "vol_ratio": vol_ratio,
        "ma5": f2(ma5),
        "ma10": f2(ma10),
        "run_pct": run_pct,
        "role_type": role_type,
        "role_label": role_label,
        "run_rank": run_rank,
        "amt_rank": amt_rank,
        "peer_n": peer_n,
        "cut_in_warn": cut_in_warn,
        "cut_in_names": cut_in_names,
    }


def _norm_params(params, is_20cm=False):
    p = dict(DEFAULT_DECISION_PARAMS)
    if is_20cm:
        p["max_stop_pct"] = 15.0
        p["high_run_pct"] = 70.0
    if isinstance(params, dict):
        for k, fn in (("max_stop_pct", float), ("high_run_pct", float), ("res_pct", float), ("dt_red", int)):
            if params.get(k) is not None:
                try:
                    val = fn(params[k])
                    if is_20cm and k == "max_stop_pct" and val == 10.0:
                        val = 15.0
                    elif is_20cm and k == "high_run_pct" and val == 45.0:
                        val = 70.0
                    p[k] = val
                except Exception:
                    pass
        if "allow_high_div" in params:
            p["allow_high_div"] = bool(params["allow_high_div"])
    return p


def compute_buy_signals(signal_ctx, live=None, params=None, sse_gate=None):
    """基于昨涨停赚钱效应、上证多周期联动、换手/强庄分歧、10%/15%弹性止损计算决策信号"""
    ctx = dict(signal_ctx or {})
    live = live or {}
    market = ctx.get("market", "A")
    code_str = ctx.get("code") or (live.get("stock") or {}).get("code") or ""
    is_20cm = bool(ctx.get("is_20cm") or _is_20cm_target(code_str, market))
    cfg = _norm_params(params, is_20cm=is_20cm)
    gate = sse_gate if sse_gate is not None else (ctx.get("sse_gate") or {"available": False})

    stock_l = live.get("stock") or {}
    ps = live.get("peers_summary") or {}
    bl = live.get("board_live") or {}
    intra = live.get("intraday") or ctx.get("intraday") or {}
    sent = live.get("sentiment") or ctx.get("sentiment") or {}

    price = _fnum(stock_l.get("price")) or _fnum(ctx.get("price"))
    pre_close = _fnum(stock_l.get("pre_close")) or _fnum(ctx.get("pre_close"))
    intraday_low = _fnum(intra.get("intraday_low")) or _fnum(stock_l.get("low")) or _fnum(ctx.get("latest_low"))
    intraday_high = _fnum(intra.get("intraday_high")) or _fnum(stock_l.get("high")) or _fnum(ctx.get("latest_high"))
    latest_vwap = _fnum(intra.get("latest_vwap")) or _fnum(stock_l.get("avg"))
    open_px = _fnum(intra.get("open_price")) or _fnum(stock_l.get("open"))
    open_pct = _fnum(intra.get("open_pct"))
    if open_pct is None and open_px and pre_close and pre_close > 0:
        open_pct = f2((open_px / pre_close - 1) * 100, 2)

    cur_ret = _fnum(stock_l.get("pct"))
    if cur_ret is None and price and pre_close and pre_close > 0:
        cur_ret = f2((price / pre_close - 1) * 100, 2)
    if cur_ret is None:
        cur_ret = _fnum(ctx.get("day_ret_pct")) or _fnum(ctx.get("last_stk_ret"))

    upper_shadow = _fnum(ctx.get("upper_shadow_pct"))
    if intraday_high and open_px and price and pre_close and pre_close > 0:
        upper_shadow = f2((intraday_high - max(open_px, price)) / pre_close * 100, 2)

    above_vwap_now = intra.get("above_vwap_now")
    if above_vwap_now is None and price is not None and latest_vwap is not None:
        above_vwap_now = bool(price >= latest_vwap)
    above_vwap_pct = _fnum(intra.get("above_vwap_pct"))
    first15_red = intra.get("first15_red")
    if first15_red is None and open_pct is not None and open_pct >= 0:
        first15_red = True
    first30_amt_ratio = _fnum(intra.get("first30_amt_ratio"))
    res_trend = live.get("res_trend") or "flat"

    base_price = _fnum(ctx.get("price"))
    ma5 = _fnum(ctx.get("ma5"))
    ma10 = _fnum(ctx.get("ma10"))
    run_pct = _fnum(ctx.get("run_pct"))
    prev_high = _fnum(ctx.get("prev_high"))
    live_date = stock_l.get("date")
    last_date = ctx.get("last_date")
    is_new_live_day = bool(live_date and last_date and live_date > last_date and price and base_price and base_price > 0)
    if is_new_live_day and run_pct is not None:
        run_pct = f2(((1 + run_pct / 100.0) * (price / base_price) - 1) * 100, 1)
    ma5_bias = f2((price / ma5 - 1) * 100, 1) if price and ma5 and ma5 > 0 else None

    div_count = int(ctx.get("div_count") or 0)
    last_div_date = ctx.get("last_div_date")
    last_div_age = ctx.get("last_div_age")
    if last_div_date and live_date:
        if live_date > last_div_date and (last_div_age is None or last_div_age == 0):
            last_div_age = 1
        elif live_date == last_div_date:
            last_div_age = 0
    stk_div_age = ctx.get("stock_div_age")
    if is_new_live_day and stk_div_age is not None:
        stk_div_age = int(stk_div_age) + 1

    age_cands = [a for a in (last_div_age, stk_div_age) if a is not None]
    eff_div_age = min(age_cands) if age_cands else None
    div_low = _fnum(ctx.get("div_low"))
    stk_div_low = _fnum(ctx.get("stock_div_low"))
    eff_div_low = div_low or stk_div_low
    div_recover_px = _fnum(ctx.get("div_recover_px"))
    stk_recover_px = _fnum(ctx.get("stock_div_recover_px")) or prev_high

    board_est_px = None
    if bl.get("昨收") and bl.get("板块涨幅"):
        _pre = _fnum(bl.get("昨收")); _bp = _fnum(bl.get("板块涨幅"))
        if _pre and _bp is not None:
            board_est_px = round(_pre * (1 + _bp / 100.0), 2)
    board_last_px = board_est_px or _fnum(ctx.get("board_last_px"))

    peer_up_ratio = _fnum(ps.get("up_ratio")) if ps else _fnum(ctx.get("peer_up_ratio"))
    peer_tot = int(ps.get("total") or ctx.get("peer_n") or 0)
    lt5_cnt = int(ps.get("lt5") if ps else (ctx.get("peer_lt5") or 0))
    lt5_ratio = round(lt5_cnt / peer_tot * 100, 1) if peer_tot else 0.0
    gt_strong = int((ps.get("zt") or 0) + (ps.get("gt5") or 0) if market == "A" and ps else
                    (ps.get("gt10") or 0) if ps else (ctx.get("peer_zt") or 0))
    gap = _fnum(ps.get("gap")) if ps else _fnum(ctx.get("gap"))
    vol_ratio = _fnum(ctx.get("vol_ratio"))
    if stock_l.get("amount") and ctx.get("amt_ma5") and ctx["amt_ma5"] > 0:
        vol_ratio = f2(float(stock_l["amount"]) / float(ctx["amt_ma5"]), 2)

    # 1. 板块昨日涨停赚钱效应 + 上证多周期双门禁
    pzt = ctx.get("prev_zt_effect") or {}
    if live.get("peers_list") and ctx.get("prev_zt_codes"):
        pzt = _compute_prev_zt_effect(None, market=market, live_peers_list=live.get("peers_list"), prev_zt_codes=ctx.get("prev_zt_codes"))
    pzt_cnt = int(pzt.get("cnt") or 0)
    pzt_avg = _fnum(pzt.get("avg_pct"))
    pzt_kill = _fnum(pzt.get("kill_ratio")) or 0.0
    pzt_red = _fnum(pzt.get("red_ratio")) or 0.0
    pzt_leader_ok = bool(pzt.get("leader_ok"))

    sec_money_good = bool(pzt_cnt >= 1 and pzt_avg is not None and pzt_avg >= 1.0 and pzt_kill <= 33.4 and (pzt_leader_ok or pzt_red >= 50.0))
    sec_money_bad = bool(pzt_cnt >= 1 and ((pzt_avg is not None and pzt_avg <= -1.5) or pzt_kill >= 50.0))
    mkt_prev_avg = _fnum(sent.get("prev_avg_pct"))
    money_effect_ok = sec_money_good or (pzt_cnt >= 1 and pzt_avg is not None and pzt_avg >= 0.0 and pzt_kill < 50.0) or (
        pzt_cnt == 0 and (mkt_prev_avg is None or mkt_prev_avg >= 0.0)
    )

    sse_avail = bool(gate.get("available"))
    sse_hard_red = bool(sse_avail and (gate.get("sent_stage") == "nuclear_ebb" or gate.get("referee_tier") == "red_bear"))
    sse_caution = bool(sse_avail and (not sse_hard_red) and (gate.get("sent_stage") == "overheat" or gate.get("buy_action") == "禁止买入"))

    if market == "A":
        n_zt = int(sent.get("zt") or 0); n_dt = int(sent.get("dt") or 0)
        zb_rate = _fnum(sent.get("zb_rate")) or 0.0
        if sec_money_bad or sse_hard_red or n_dt >= cfg["dt_red"] or zb_rate >= 42.0 or (mkt_prev_avg is not None and mkt_prev_avg < -1.5):
            s_st = "red"
            s_lbl = "板块昨涨停核按钮" if sec_money_bad else ("上证多周期红灯" if sse_hard_red else "大盘亏钱效应重")
        elif (sec_money_good or (mkt_prev_avg is not None and mkt_prev_avg >= 1.0)) and not sse_caution and n_dt <= 15:
            s_st, s_lbl = "green", "昨涨停赚钱效应佳"
        else:
            s_st, s_lbl = "yellow", "大盘谨慎·结构分化" if sse_caution else "赚钱效应一般"
        pzt_txt = f"昨板{pzt_cnt}只今均{pzt_avg:+.2f}%(核{pzt_kill:.0f}%)" if pzt_cnt else "板块昨无涨停(看全市场)"
        sse_txt = f" · 上证:{gate.get('sent_emoji') or ''}{gate.get('buy_action') or gate.get('referee_title')}({gate.get('final_pos_cap_label')})" if sse_avail else ""
        s_det = f"{pzt_txt} · 市场涨停{n_zt}/跌停{n_dt} 昨溢价{f'{mkt_prev_avg:+.2f}%' if mkt_prev_avg is not None else '-'}{sse_txt}"
    else:
        hsi_pct = _fnum(sent.get("hsi_pct")); ht_pct = _fnum(sent.get("hstech_pct"))
        if sec_money_bad or sse_hard_red or (hsi_pct is not None and hsi_pct <= -2.0) or (ht_pct is not None and ht_pct <= -3.0) or lt5_ratio >= 25:
            s_st, s_lbl = "red", "板块/恒指情绪弱"
        elif (sec_money_good or (ht_pct is not None and ht_pct > 0)) and lt5_ratio < 12 and not sse_caution:
            s_st, s_lbl = "green", "同业赚钱效应偏暖"
        else:
            s_st, s_lbl = "yellow", "震荡分化"
        s_det = f"昨前排今均{f'{pzt_avg:+.2f}%' if pzt_avg is not None else '-'} · 恒科 {f'{ht_pct:+.2f}%' if ht_pct is not None else '-'} · 大跌 {lt5_ratio}%"

    # 2. 位置、换手定性与强庄分歧
    tv_pct = _fnum(ctx.get("turnover_pct"))
    tv_ratio = _fnum(ctx.get("turnover_ratio"))
    is_high = bool(run_pct is not None and run_pct >= cfg["high_run_pct"])
    is_low = bool((div_count <= 2) and (run_pct is None or run_pct < cfg["high_run_pct"] * 0.5))

    is_death_turnover = bool(
        is_high
        and ((tv_pct is not None and tv_pct >= 25.0) or (tv_ratio is not None and tv_ratio >= 2.0))
        and ((cur_ret is not None and cur_ret <= -2.0) or (upper_shadow is not None and upper_shadow >= 4.0 and not above_vwap_now))
    )
    is_strong_zhuang = bool(
        (run_pct is not None and run_pct >= 5.0)
        and (ma5 is None or (price is not None and price >= ma5 * 0.98))
        and ((tv_pct is not None and tv_pct <= 9.0) or (vol_ratio is not None and vol_ratio <= 0.95))
        and (cur_ret is None or cur_ret >= -1.5)
    )
    healthy_turnover = bool(
        (not is_death_turnover)
        and (
            is_strong_zhuang
            or (tv_pct is not None and 4.0 <= tv_pct <= 24.0 and above_vwap_now is not False)
            or (vol_ratio is not None and 0.9 <= vol_ratio <= 2.5 and (cur_ret is None or cur_ret >= 0))
        )
    )
    tv_tag = "死亡天量派发" if is_death_turnover else ("强庄缩量锁筹" if is_strong_zhuang else ("良性换手" if healthy_turnover else "常规换手"))
    pos_st = "red" if is_death_turnover else ("green" if (is_low or is_strong_zhuang or (not is_high and healthy_turnover)) else "yellow")
    pos_lbl = f"{'高位' if is_high else '低位' if is_low else '中位'}·{tv_tag}"
    pos_det = f"启动{f'{run_pct:+.1f}%' if run_pct is not None else '-'} · 换手{f'{tv_pct:.1f}%' if tv_pct is not None else '-'} · MA5乖离{f'{ma5_bias:+.1f}%' if ma5_bias is not None else '-'}"

    # 3. 板块角色
    role_type = ctx.get("role_type") or "follow"
    role_label = ctx.get("role_label") or "后排跟风"
    cut_warn = bool(ctx.get("cut_in_warn"))
    role_st = "green" if role_type in ("leader", "midcap") and not cut_warn else ("yellow" if role_type == "front" or cut_warn else "red")
    rk = f"涨幅第{ctx.get('run_rank')}/{peer_tot or ctx.get('peer_n') or '-'} · 成交第{ctx.get('amt_rank') or '-'}"
    role_det = rk + (f" · ⚠疑似卡位:{','.join(ctx.get('cut_in_names') or [])}" if cut_warn else " · 暂无卡位")

    # 4. 盘中承接
    in_st = "green" if (above_vwap_now and (above_vwap_pct is None or above_vwap_pct >= 50)) else (
        "red" if (above_vwap_now is False and open_pct is not None and open_pct < -2.5) else "yellow")
    in_lbl = "均线上方强承接" if in_st == "green" else ("弱势承接差" if in_st == "red" else "均线附近博弈")
    vol_lbl = f"早盘量比 {first30_amt_ratio:.0f}%" if first30_amt_ratio is not None else (f"日量比 {vol_ratio}x" if vol_ratio is not None else "日量比 -")
    in_det = f"开盘 {f'{open_pct:+.1f}%' if open_pct is not None else '-'} · 均线上时长 {f'{above_vwap_pct:.0f}%' if above_vwap_pct is not None else '-'} · {vol_lbl}"

    # 真正致命的一票否决红线
    vetoes = []
    if sse_hard_red:
        vetoes.append(f"上证多周期红灯联动否决：大盘处于【{gate.get('sent_label') or gate.get('referee_title')}】（仓位上限 {gate.get('final_pos_cap_label')}）")
    if sec_money_bad:
        vetoes.append(f"板块昨日涨停亏钱效应：昨涨停/前排({pzt_cnt}只)今均溢价 {pzt_avg:+.2f}%、大跌占比 {pzt_kill:.0f}%")
    if div_count >= 1 and peer_up_ratio is not None and peer_up_ratio < 30 and lt5_ratio >= 25:
        vetoes.append(f"板块全面退潮：同伴上涨仅 {peer_up_ratio}% 且大跌≤-5%占比 {lt5_ratio}%")
    if eff_div_low and price and price < eff_div_low * 0.97:
        vetoes.append(f"跌破分歧防守位：现价 {price} < {round(eff_div_low * 0.97, 2)}")
    elif ma10 and price and price < ma10 * 0.96:
        vetoes.append(f"有效跌破10日线：现价 {price} < MA10×0.96（{round(ma10 * 0.96, 2)}）")
    if is_death_turnover:
        vetoes.append(f"高位天量派发：启动后暴涨({run_pct:+.1f}%)且换手{tv_pct or '-'}%放出长上影/长阴失守均线")
    elif is_high and ctx.get("lhb_one_day_dom"):
        vetoes.append("高位派发风险：处高位极端区且龙虎榜买方重复/一日游主导")
    if (not cfg["allow_high_div"]) and div_count >= 3:
        vetoes.append(f"第 {div_count} 次高位分歧（已手动关闭高位分歧参与）")

    def _stop_info(sp):
        if sp is None or not price or price <= 0:
            return None, None, False, False
        sp = round(float(sp), 2)
        spct = round((sp / price - 1) * 100, 2)
        sok = (sp <= price) and (abs(spct) <= cfg["max_stop_pct"])
        wide_line = 7.0 if not is_20cm else 9.0
        stop_wide = bool(sok and abs(spct) > wide_line)
        return sp, spct, sok, stop_wide

    def _mk_mode(mid, name, core_checks, bonus_checks, sp):
        sp, spct, sok, stop_wide = _stop_info(sp)
        stop_txt = f"止损空间 ≤ {cfg['max_stop_pct']:.0f}%（失效位 {sp if sp is not None else '-'}，{f'{spct:+.1f}%' if spct is not None else '-'}）"
        core_all = list(core_checks) + [{"ok": sok, "text": stop_txt, "core": True}]
        bonus_all = [dict(c, core=False) for c in bonus_checks]
        checks = core_all + bonus_all

        core_ok = all(c["ok"] for c in core_all)
        bonus_pass = sum(1 for c in bonus_all if c["ok"])
        pos_hint = "盈亏比佳·正常仓位" if (sok and not stop_wide) else ("止损偏宽·建议半仓/轻仓" if sok else "止损超限·忌追高")
        trial_notes = []
        if sse_caution:
            trial_notes.append(f"上证【{gate.get('buy_action') or gate.get('sent_label')}】限仓{gate.get('final_pos_cap_label')}")
        if stop_wide:
            trial_notes.append("止损偏宽·仅轻仓试错")
        if core_ok and bonus_pass < max(1, len(bonus_all) - 1):
            trial_notes.append("加分共振偏少")

        if vetoes:
            st = "blocked"
        elif core_ok:
            if (not sse_caution) and (not stop_wide) and bonus_pass >= max(1, len(bonus_all) - 1):
                st = "triggered"
            else:
                st = "trial"
        else:
            st = "wait"
        return {
            "id": mid,
            "name": name,
            "status": st,
            "stop_price": sp,
            "stop_pct": spct,
            "stop_ok": sok,
            "pos_hint": pos_hint,
            "trial_note": "；".join(trial_notes),
            "checks": checks,
        }

    # 模式 1：赚钱效应接力 / 弱转强
    sp1_cands = [x for x in (intraday_low, round(ma5 * 0.98, 2) if ma5 else None, round(pre_close * 0.96, 2) if pre_close else None) if x is not None and (not price or x <= price)]
    sp1 = min(sp1_cands) if sp1_cands else (round(pre_close * 0.93, 2) if pre_close else None)
    m1 = _mk_mode("weak_to_strong", "模式 1：赚钱效应接力 / 弱转强", [
        {"ok": role_type != "follow", "text": f"[核心] 龙头/中军/前排（当前：{role_label}）"},
        {"ok": money_effect_ok, "text": f"[核心] 昨涨停赚钱效应未转负（板块今均 {f'{pzt_avg:+.2f}%' if pzt_avg is not None else '看大盘' + (f'{mkt_prev_avg:+.2f}%' if mkt_prev_avg is not None else '-')}）"},
        {"ok": bool((open_pct is not None and open_pct >= -1.5) or first15_red or above_vwap_now),
         "text": f"[核心] 开盘/分时承接稳住（开盘 {f'{open_pct:+.1f}%' if open_pct is not None else '-'}，均线上 {'是' if above_vwap_now else '否'}）"},
    ], [
        {"ok": eff_div_age in (0, 1, 2, 3), "text": f"[加分] 近1~3日存在板块或强庄分歧（距今 {eff_div_age if eff_div_age is not None else '无'} 日）"},
        {"ok": healthy_turnover, "text": f"[加分] {tv_tag}（换手 {f'{tv_pct:.1f}%' if tv_pct is not None else '-'} · {vol_lbl}）"},
        {"ok": bool((peer_up_ratio is None or peer_up_ratio >= max(45.0, cfg["res_pct"] - 10.0)) and res_trend != "down"),
         "text": f"[加分] 同伴上涨≥{int(max(45.0, cfg['res_pct'] - 10.0))}%（当前 {peer_up_ratio if peer_up_ratio is not None else '-'}%）"},
    ], sp1)

    # 模式 2：强庄 / 核心趋势低吸
    sup_refs = [x for x in (eff_div_low, ma5, ma10) if x is not None]
    near_supp, chosen_sup = False, None
    for sr in sup_refs:
        if price and sr > 0 and (sr * 0.98 <= price <= sr * 1.045):
            near_supp, chosen_sup = True, round(float(sr), 2)
            break
    if chosen_sup is None and sup_refs:
        chosen_sup = round(float(sup_refs[0]), 2)
    sp2_cands = [x for x in (eff_div_low, round(ma10 * 0.97, 2) if ma10 else None, round(ma5 * 0.95, 2) if ma5 else None) if x is not None and (not price or x <= price)]
    sp2 = max(sp2_cands) if sp2_cands else (round(price * 0.93, 2) if price else None)
    stabilized = bool(above_vwap_now or (price and intraday_low and intraday_low > 0 and (price / intraday_low - 1) * 100 >= 0.5) or (cur_ret is not None and cur_ret >= -2.5))
    corr20 = _fnum(ctx.get("corr20"))
    m2 = _mk_mode("core_dip", "模式 2：强庄 / 核心趋势低吸", [
        {"ok": (role_type in ("leader", "midcap")) or (role_type == "front" and is_strong_zhuang),
         "text": f"[核心] 龙头/容量中军或强庄前排（当前：{role_label} · {tv_tag}）"},
        {"ok": bool((not is_death_turnover) and (peer_up_ratio is None or peer_up_ratio >= 35 or sec_money_good)),
         "text": f"[核心] 非高位派发且板块承接在（同伴上涨 {peer_up_ratio if peer_up_ratio is not None else '-'}%）"},
        {"ok": near_supp and stabilized,
         "text": f"[核心] 回踩支撑({chosen_sup or '-'})一带并企稳（现价 {price or '-'}，均线上 {'是' if above_vwap_now else '否'}）"},
    ], [
        {"ok": healthy_turnover or is_strong_zhuang, "text": f"[加分] 良性换手或强庄缩量锁筹（{tv_tag}）"},
        {"ok": bool(sec_money_good or corr20 is None or corr20 >= 0.4),
         "text": f"[加分] 板块赚钱效应达标或相关性≥0.4（相关 {corr20 or '-'}）"},
    ], sp2)

    # 模式 3：核心独立反包 / 确认
    sp3_cands = [x for x in (eff_div_low, round(ma5 * 0.96, 2) if ma5 else None, round(latest_vwap * 0.96, 2) if latest_vwap else None) if x is not None and (not price or x <= price)]
    sp3 = max(sp3_cands) if sp3_cands else sp1
    stk_rec_ok = bool(
        (eff_div_age in (0, 1, 2, 3) and stk_recover_px and price and price >= stk_recover_px * 0.995)
        or (cur_ret is not None and cur_ret >= 3.0 and prev_high and price and price >= prev_high * 0.995)
    )
    brd_rec_ok = bool(last_div_age in (0, 1, 2, 3) and div_recover_px and board_last_px and board_last_px >= div_recover_px)
    m3 = _mk_mode("rebound_confirm", "模式 3：核心独立反包 / 确认", [
        {"ok": role_type != "follow", "text": f"[核心] 龙头/中军/前排（当前：{role_label}）"},
        {"ok": stk_rec_ok or brd_rec_ok,
         "text": f"[核心] 个股或板块率先收复分歧/前高（参考 {stk_recover_px or prev_high or div_recover_px or '-'}，现价 {price or '-'}）"},
        {"ok": bool((not sec_money_bad) and ((peer_up_ratio is not None and peer_up_ratio >= cfg["res_pct"]) or (gap is not None and gap >= 2.0))),
         "text": f"[核心] 板块共振达标或强庄领涨（上涨占比 {peer_up_ratio if peer_up_ratio is not None else '-'}%，超额 {f'{gap:+.1f}%' if gap is not None else '-'}）"},
    ], [
        {"ok": healthy_turnover or (vol_ratio is not None and vol_ratio >= 1.0), "text": f"[加分] 换手/量能配合（{tv_tag} · 量比 {vol_ratio or '-'}x）"},
        {"ok": bool(brd_rec_ok or gt_strong >= 2), "text": f"[加分] 板块同步收复或强势助攻≥2只（当前 {gt_strong} 只）"},
    ], sp3)

    modes = [m1, m2, m3]
    trig = [m["name"].split("：")[1] for m in modes if m["status"] == "triggered"]
    trials = [m["name"].split("：")[1] for m in modes if m["status"] == "trial"]
    if vetoes:
        overall, overall_label = "red", "禁止买入（触发一票否决）"
    elif trig:
        overall, overall_label = "green", "可关注强买点（" + " / ".join(trig) + "）"
    elif trials:
        cap_tip = f" · 上证建议上限 {gate.get('final_pos_cap_label')}" if sse_caution else ""
        overall, overall_label = "blue", "可轻仓试错（" + " / ".join(trials) + cap_tip + "）"
    else:
        overall, overall_label = "yellow", "观望（买入条件未齐）"

    return {
        "overall": overall,
        "overall_label": overall_label,
        "params": cfg,
        "is_20cm": is_20cm,
        "vetoes": vetoes,
        "sse_gate": gate,
        "prev_zt_effect": pzt,
        "turnover_diag": {"turnover_pct": tv_pct, "tv_ratio": tv_ratio, "tag": tv_tag, "is_strong_zhuang": is_strong_zhuang, "is_death_turnover": is_death_turnover},
        "dims": {
            "sentiment": {"status": s_st, "title": "昨涨停赚钱效应 & 上证", "label": s_lbl, "detail": s_det},
            "position": {"status": pos_st, "title": "位置与换手/强庄定性", "label": pos_lbl, "detail": pos_det},
            "role": {"status": role_st, "title": "板块角色", "label": role_label, "detail": role_det},
            "intraday": {"status": in_st, "title": "盘中承接", "label": in_lbl, "detail": in_det},
        },
        "modes": modes,
        "updated_at": dt.datetime.now().strftime("%H:%M:%S"),
    }


def ths_concept_top_peers(ctx, board_name):
    """获取同花顺概念页前排成分股（单页HTML直取，无需翻页403接口）"""
    mp = _load_ths_map(ctx)
    bcode = mp.get(board_name)
    if not bcode: return []
    def _fetch():
        r = _sess().get(f"https://q.10jqka.com.cn/gn/detail/code/{bcode}/", timeout=8)
        if r.status_code != 200: return []
        soup = BeautifulSoup(r.text, "lxml")
        out = []
        for tr in soup.select("table.m-table tbody tr"):
            tds = [td.text.strip() for td in tr.find_all("td")]
            if len(tds) >= 3 and re.match(r"^\d{6}$", tds[1]):
                out.append({"代码": tds[1], "名称": tds[2], "来源": f"同花顺·{board_name}"})
        return out
    return ctx.call(f"同花顺 成分前排 {board_name}", _fetch, cache_key=f"thspeers|{bcode}|{dt.date.today()}") or []


def sina_concept_peers(ctx, themes, limit=35):
    """通过新浪概念板块匹配并按成交额拉取真实概念成分股"""
    df = ctx.call("新浪 概念列表", ak.stock_sector_spot, cache_key=f"sinaclist|{dt.date.today()}", indicator="概念")
    if df is None or len(df) == 0: return None, []
    names = list(df["板块"].astype(str))
    labels = dict(zip(df["板块"].astype(str), df["label"].astype(str)))
    matched = None
    for t in themes:
        if t in labels:
            matched = t; break
    if not matched:
        for t in themes:
            base = re.sub(r"概念|股|板块|\(.*\)", "", t).strip()
            hits = [n for n in names if base and (base in n or n.replace("概念", "") in base)]
            if hits:
                matched = hits[0]; break
    if not matched:
        for t in themes:
            keys = [t[:2]] if len(t) >= 2 else []
            if "信创" in t or "软件" in t: keys += ["国产软件", "软件"]
            if "鸿蒙" in t or "昇腾" in t or "欧拉" in t: keys += ["华为"]
            for k in keys:
                hits = [n for n in names if k in n]
                if hits:
                    matched = hits[0]; break
            if matched: break
    if not matched: return None, []
    node = labels[matched]
    def _fetch():
        r = _sess().get(
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
            params={"page": "1", "num": str(limit + 5), "sort": "amount", "asc": "0", "node": node},
            timeout=8,
        )
        data = r.json() if r.status_code == 200 else []
        out = []
        for it in (data or []):
            c = str(it.get("code") or "").strip()
            if re.match(r"^\d{6}$", c):
                out.append({"代码": c, "名称": str(it.get("name") or c), "来源": f"新浪·{matched}",
                            "成交额(亿)": f2(float(it.get("amount") or 0) / 1e8, 2)})
        return out[:limit]
    res = ctx.call(f"新浪 成分股 {matched}", _fetch, cache_key=f"sinapeers|{node}|{dt.date.today()}") or []
    return matched, res


def _build_replay_frames(market, stk, stk1y, dates, B, Rt, At, divs, ignition_date, lhb_bad=False):
    """构建历史分歧日及T+1..T+3的无未来函数回放样本帧"""
    idx_set = set()
    date_to_pos = {d: i for i, d in enumerate(dates)}
    for ev in divs:
        dt_ev = pd.Timestamp(ev["日期"])
        if dt_ev in date_to_pos:
            p = date_to_pos[dt_ev]
            for off in (0, 1, 2, 3):
                if p + off < len(dates) - 1:
                    idx_set.add(p + off)
    if not idx_set and len(dates) >= 7:
        for p in range(max(5, len(dates) - 6), len(dates) - 1):
            idx_set.add(p)

    frames = []
    for i in sorted(idx_set):
        dt_i = dates[i]
        dstr = str(dt_i.date())
        stk_i = stk.iloc[:i + 1]
        stk1y_i = stk1y[stk1y.index <= dt_i]
        Rt_i = Rt.iloc[:i + 1]
        At_i = At.iloc[:i + 1]
        B_i = B[B.index <= dt_i]
        if len(stk_i) < 6 or len(B_i) < 2: continue

        pos_i = _compute_role_and_pos(stk_i, stk1y_i, stk_i.index, Rt_i, At_i, ignition_date, market=market)
        pzt_i = _compute_prev_zt_effect(Rt_i, market=market)
        past_divs = [ev for ev in divs if ev["日期"] <= dstr]
        run_divs = [ev for ev in past_divs if not ignition_date or ev["日期"] >= str((pd.Timestamp(ignition_date) - pd.Timedelta(days=3)).date())]
        last_ev = past_divs[-1] if past_divs else None
        div_dt = pd.Timestamp(last_ev["日期"]) if last_ev else None
        div_age = int((stk_i.index > div_dt).sum()) if div_dt is not None else None
        div_low = f2(float(stk_i.loc[div_dt, "low"])) if (div_dt is not None and div_dt in stk_i.index and "low" in stk_i.columns) else None

        ew_i = Rt_i.mean(axis=1) if Rt_i.shape[1] else pd.Series(dtype=float)
        upr_i = ((Rt_i > 0).sum(axis=1) / Rt_i.notna().sum(axis=1) * 100) if Rt_i.shape[1] else pd.Series(dtype=float)
        peer_up = f2(float(upr_i.iloc[-1]), 1) if len(upr_i) and pd.notna(upr_i.iloc[-1]) else None
        corr20 = f2(stk_i["ret"].tail(20).corr(ew_i.tail(20))) if len(ew_i) else None

        if market == "A" and "turnover" in stk1y_i.columns and stk1y_i["turnover"].dropna().shape[0]:
            tv_i = stk1y_i["turnover"].dropna()
            tv_pct = f2(float((tv_i < tv_i.iloc[-1]).mean()))
        else:
            am_i = stk1y_i["amount"].dropna()
            tv_pct = f2(float((am_i < am_i.iloc[-1]).mean())) if len(am_i) else None

        sent_i = {}
        if market == "A":
            cp = os.path.join(CACHE, f"sent_{dstr.replace('-', '')}.json")
            if os.path.exists(cp):
                try: sent_i = json.load(open(cp, encoding="utf-8"))
                except Exception: pass

        op = float(stk_i["open"].iloc[-1]) if "open" in stk_i.columns else float(stk_i["close"].iloc[-1])
        hi = float(stk_i["high"].iloc[-1]) if "high" in stk_i.columns else op
        lo = float(stk_i["low"].iloc[-1]) if "low" in stk_i.columns else op
        cl = float(stk_i["close"].iloc[-1])
        pc = pos_i.get("pre_close")
        intra_i = {
            "open_price": f2(op),
            "open_pct": f2((op / pc - 1) * 100, 2) if pc and pc > 0 else None,
            "intraday_low": f2(lo),
            "above_vwap_now": bool(cl >= (op + hi + lo + cl) / 4.0),
            "above_vwap_pct": None,
            "first15_red": bool(hi >= pc) if pc and pc > 0 else None,
            "first30_amt_ratio": None,
        }
        ctx_i = {
            **pos_i,
            "market": market,
            "last_date": dstr,
            "last_stk_ret": f2(float(stk_i["ret"].iloc[-1]) * 100, 2) if pd.notna(stk_i["ret"].iloc[-1]) else None,
            "turnover_pct1y": tv_pct,
            "corr20": corr20,
            "prev_zt_codes": pzt_i.get("codes") or [],
            "prev_zt_effect": pzt_i,
            "peer_up_ratio": peer_up,
            "peer_lt5": int((Rt_i.iloc[-1] < -0.05).sum()) if Rt_i.shape[1] else 0,
            "peer_zt": int((Rt_i.iloc[-1] > (0.08 if market == "HK" else 0.05)).sum()) if Rt_i.shape[1] else 0,
            "gap": f2((float(stk_i["ret"].iloc[-1]) - float(ew_i.iloc[-1])) * 100, 2) if len(ew_i) and pd.notna(ew_i.iloc[-1]) else None,
            "div_count": len(run_divs),
            "last_div_date": last_ev["日期"] if last_ev else None,
            "last_div_age": div_age,
            "div_low": div_low,
            "div_recover_px": last_ev["收复线"] if last_ev else None,
            "board_last_px": f2(float(B_i["close"].iloc[-1]), 2),
            "lhb_one_day_dom": lhb_bad,
            "sentiment": sent_i,
            "intraday": intra_i,
        }
        fwd = stk.iloc[i + 1:i + 4]
        next1 = f2((float(fwd["close"].iloc[0]) / cl - 1) * 100, 2) if len(fwd) else None
        max3 = f2((float(fwd["high"].max() if "high" in fwd.columns else fwd["close"].max()) / cl - 1) * 100, 2) if len(fwd) else None
        min3 = f2((float(fwd["low"].min() if "low" in fwd.columns else fwd["close"].min()) / cl - 1) * 100, 2) if len(fwd) else None
        rel_tag = "分歧日" if div_age == 0 else (f"分歧T+{div_age}" if div_age is not None and div_age <= 3 else "近期样本")
        frames.append({
            "date": dstr, "rel_tag": rel_tag, "day_pct": ctx_i["last_stk_ret"],
            "peer_up_ratio": peer_up, "ctx": ctx_i,
            "forward": {"next1_pct": next1, "max3_pct": max3, "min3_pct": min3},
        })
    return frames


def evaluate_replay(frames, params=None):
    """按给定参数对历史分歧回放帧进行无未来函数评估"""
    if not frames:
        return {"rows": [], "summary": {"total": 0, "triggered": 0, "vetoed": 0, "wait": 0}}
    out_rows = []
    trig_n1, trig_m3, veto_n1, veto_mn3 = [], [], [], []
    cnt = {"triggered": 0, "vetoed": 0, "wait": 0}
    for fr in frames:
        dec = compute_buy_signals(fr["ctx"], params=params, sse_gate={"available": False})
        ov = dec["overall"]
        fwd = fr.get("forward") or {}
        n1, m3, mn3 = fwd.get("next1_pct"), fwd.get("max3_pct"), fwd.get("min3_pct")
        trig_modes = [m["name"].split("：")[1] for m in dec["modes"] if m["status"] in ("triggered", "trial")]
        best_stop = next((m["stop_price"] for m in dec["modes"] if m["status"] in ("triggered", "trial")), dec["modes"][0].get("stop_price"))
        if ov in ("green", "blue"):
            cnt["triggered"] += 1
            lbl = "🟢 强买点" if ov == "green" else "🔵 轻仓试错"
            if n1 is not None: trig_n1.append(n1)
            if m3 is not None: trig_m3.append(m3)
        elif ov == "red":
            cnt["vetoed"] += 1
            lbl = "🔴 否决"
            if n1 is not None: veto_n1.append(n1)
            if mn3 is not None: veto_mn3.append(mn3)
        else:
            cnt["wait"] += 1
            lbl = "🟡 观望"
        out_rows.append({
            "日期": fr["date"],
            "节点": fr["rel_tag"],
            "当日%": fr["day_pct"],
            "同伴上涨%": fr["peer_up_ratio"],
            "结论": lbl,
            "命中模式": " / ".join(trig_modes) if trig_modes else (dec["vetoes"][0][:14] if dec["vetoes"] else "-"),
            "失效位": best_stop,
            "次日%": n1,
            "3日最高%": m3,
            "3日最低%": mn3,
        })
    summary = {
        "total": len(out_rows),
        "triggered": cnt["triggered"],
        "vetoed": cnt["vetoed"],
        "wait": cnt["wait"],
        "trig_avg_next1": f2(sum(trig_n1) / len(trig_n1), 2) if trig_n1 else None,
        "trig_avg_max3": f2(sum(trig_m3) / len(trig_m3), 2) if trig_m3 else None,
        "trig_win_rate": f2(sum(x > 0 for x in trig_m3) / len(trig_m3) * 100, 1) if trig_m3 else None,
        "veto_avg_next1": f2(sum(veto_n1) / len(veto_n1), 2) if veto_n1 else None,
        "veto_avg_min3": f2(sum(veto_mn3) / len(veto_mn3), 2) if veto_mn3 else None,
    }
    return {"rows": out_rows, "summary": summary}


# ---------------------------------------------------------------- 主分析
def analyze(code, themes, peers=None, end=None, progress=None, refresh=False):
    resolved_code, market, resolved_name = resolve_stock(code)
    if not resolved_code:
        raise RuntimeError(f"未找到股票：{code}")
    if market == "HK":
        return analyze_hk(resolved_code, themes, peers, end, progress, refresh, resolved_name)
    code = resolved_code
    ctx = Ctx(progress, refresh)
    P = ctx.progress
    end = end or dt.date.today().strftime("%Y%m%d")
    start = (pd.Timestamp(end) - pd.Timedelta(days=100)).strftime("%Y%m%d")
    start_1y = (pd.Timestamp(end) - pd.Timedelta(days=380)).strftime("%Y%m%d")
    R = {"meta": {"code": code, "market": "A", "currency": "CNY", "themes": themes, "end": end,
                  "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}}

    P("个股日线", 3)
    stk1y = daily(ctx, code, start_1y, end)
    if stk1y is None: raise RuntimeError("个股日线获取失败，检查代码或网络")
    q_main = None
    if end >= dt.date.today().strftime("%Y%m%d"):
        q_main = em_quote(code)
        if q_main and q_main.get("date") and q_main.get("price") and q_main["price"] > 0 and q_main.get("vol") and q_main["vol"] > 0:
            q_dt = pd.Timestamp(q_main["date"])
            if q_dt > stk1y.index[-1]:
                row = {"open": q_main["open"] or q_main["price"], "high": q_main["high"] or q_main["price"],
                       "low": q_main["low"] or q_main["price"], "close": q_main["price"],
                       "volume": q_main["vol"] * 100.0, "amount": q_main["amount"],
                       "turnover": (q_main["turnover"] or 0.0) / 100.0,
                       "ret": (q_main["pct"] or 0.0) / 100.0}
                for col in stk1y.columns:
                    if col not in row: row[col] = np.nan
                stk1y.loc[q_dt] = {col: row[col] for col in stk1y.columns}
                stk1y = stk1y.sort_index()
                R["meta"]["live_intraday"] = True
                R["meta"]["live_time"] = f"{q_main['date']} {q_main['time']}"
                ctx.log.append(f"OK    东财实时融合 {code} {q_main['date']} {q_main['time']}")
    stk = stk1y[stk1y.index >= pd.Timestamp(start)]
    dates = stk.index
    R["meta"]["last_date"] = str(dates[-1].date())

    # ============ 1 概念 ============
    P("核验概念：主营构成 / 互动易", 8)
    s1 = {"verdicts": []}
    zy = ctx.call("东财 主营构成", ak.stock_zygc_em, cache_key=f"zygc|{code}|{end[:6]}", symbol=sina_sym(code).upper())
    if zy is not None and len(zy):
        rp = zy["报告日期"].max()
        z = zy[zy["报告日期"] == rp].copy()
        z["收入占比%"] = (z["收入比例"] * 100).round(1); z["毛利率%"] = (z["毛利率"] * 100).round(1)
        s1["zygc_date"] = str(rp)[:10]
        s1["zygc"] = rows(z[z["分类类型"] != "按地区分类"][["分类类型", "主营构成", "收入占比%", "毛利率%"]])
    kw = ctx.call("东财 个股热门概念", ak.stock_hot_keyword_em, symbol=sina_sym(code).upper())
    if kw is not None:
        k = kw[["概念名称", "热度"]].copy()
        k["类型"] = k["概念名称"].map(lambda n: "走势/交易属性(剔除)" if is_tech(n) else "产业概念")
        k["你选中"] = k["概念名称"].map(lambda n: "✓" if n in themes or map_ths(ctx, n) in themes else "")
        s1["hot"] = rows(k)
        hit = [t for t in themes if t in set(k["概念名称"]) or any(map_ths(ctx, n) == t for n in k["概念名称"])]
        s1["verdicts"].append(V("green" if hit else "red", "市场认知：所选概念是否被市场关联",
                                f"东财热门关联中命中 {hit or '无'}"))
    irm = ctx.call("巨潮 互动易", ak.stock_irm_cninfo, cache_key=f"irm|{code}|{end}", symbol=code)
    name = resolved_name or (q_main.get("name") if q_main else None) or code
    if irm is not None and len(irm):
        name = str(irm["公司简称"].iloc[0])
        keys = set()
        for t in themes: keys |= {re.sub(r"概念|股|\(.*\)", "", t)}
        if any("华为" in t or "鸿蒙" in t or "昇腾" in t for t in themes): keys |= {"华为", "鸿蒙", "昇腾", "鲲鹏"}
        pat = "|".join(re.escape(x) for x in keys if x) + "|订单|业务|收入"
        ir = irm[irm["问题"].str.contains(pat, na=False)].copy()
        ir["回答内容"] = ir["回答内容"].fillna("（未回答）")
        s1["irm"] = rows(ir[["提问时间", "问题", "回答内容"]])
    if name == code:
        q_fallback = q_main or em_quote(code)
        if q_fallback and q_fallback.get("name"):
            name = q_fallback["name"]
    R["meta"]["name"] = name
    s1["verdicts"].append(V("gray", "需你人工确认：相关业务营收占比 & 公司表态",
                            "看主营构成里与产业逻辑对应的产品占比；看互动易/公告中公司是否承认或否认"))
    R["s1"] = s1

    # ============ 2 产业逻辑 ============
    P("事件时间线", 14)
    s2 = {"verdicts": []}
    news = ctx.call("东财 个股新闻", ak.stock_news_em, symbol=code)
    if news is not None and len(news):
        n = news[["发布时间", "新闻标题", "文章来源", "新闻链接"]].sort_values("发布时间")
        s2["news"] = rows(n)
    # 本轮启动日：最近一次 (前期弱势后) 涨幅≥5% 且量能放大
    st = stk.copy()
    st["amt_ma5"] = st["amount"].rolling(5).mean().shift(1)
    ign = st[(st["ret"] >= 0.05) & (st["amount"] > 1.5 * st["amt_ma5"])]
    first = None
    if len(ign):
        # 取最近一段连续上涨的起点
        idx = list(st.index)
        first = ign.index[-1]
        i = idx.index(first)
        while i > 0 and idx[i - 1] in ign.index: i -= 1
        # 向前回溯：若前面5日内还有启动日，取更早的
        for d in reversed(ign.index[:-1]):
            if (first - d).days <= 7: first = d
            else: break
        s2["ignition"] = str(first.date())
        if news is not None and len(news):
            nt = pd.to_datetime(news["发布时间"])
            before = (nt < first + pd.Timedelta(hours=9, minutes=30)).sum()
            s2["verdicts"].append(V("yellow" if before == 0 else "green", "事件时间 vs 启动时间",
                f"个股本轮启动日 {first.date()}；接口返回的新闻中有 {before} 条早于启动日开盘。"
                "（接口只给最近若干条新闻，若全部在启动之后，需自行查启动前是否有产业事件）"))
    s2["verdicts"].append(V("gray", "需你人工确认：这次的'产业变化'是什么",
                            "写在右侧笔记里：哪条政策/订单/技术/供需变化，发生在哪天"))
    R["s2"] = s2

    # ============ 3 板块与分歧 ============
    P("板块指数（同花顺）", 20)
    s3 = {"verdicts": []}
    sh = ctx.call("新浪 上证指数", ak.index_zh_daily_sina, cache_key=f"idx|sh|{end}", symbol="sh000001")
    sz = ctx.call("新浪 深证成指", ak.index_zh_daily_sina, cache_key=f"idx|sz|{end}", symbol="sz399001")
    mkt = None
    if sh is not None and sz is not None:
        a_ = sh.assign(date=pd.to_datetime(sh["date"])).set_index("date")["volume"]
        b_ = sz.assign(date=pd.to_datetime(sz["date"])).set_index("date")["volume"]
        mkt = (a_ + b_).rename("mkt")
    boards, btab = {}, []
    for t in themes:
        b = ctx.call(f"同花顺 概念指数 {t}", ak.stock_board_concept_index_ths, cache_key=f"thsidx|{t}|{start}|{end}",
                     symbol=t, start_date=start, end_date=end)
        if b is None or len(b) == 0: continue
        b = b.rename(columns={"日期": "date", "开盘价": "open", "最高价": "high", "最低价": "low", "收盘价": "close",
                              "成交量": "vol", "成交额": "amt"})
        b["date"] = pd.to_datetime(b["date"]); b = b.set_index("date").sort_index()
        b = b[b.index <= pd.Timestamp(end)]
        b["ret"] = b["close"].pct_change()
        b["share"] = b["vol"] / mkt.reindex(b.index) * 100 if mkt is not None else np.nan
        boards[t] = b
        iv = {}
        if end >= dates[-1].strftime("%Y%m%d"):
            iv = ths_board_live(t) or {}
            if iv:
                ctx.log.append(f"OK    同花顺 板块实时 {t}")
            else:
                info = ctx.call(f"同花顺 板块简介 {t}", ak.stock_board_concept_info_ths, symbol=t)
                iv = dict(zip(info["项目"], info["值"])) if info is not None else {}
        sh_ = b["share"].dropna()
        btab.append({"概念": t, "最新涨幅%": f2(b["ret"].iloc[-1] * 100), "20日涨幅%": f2((b["close"].iloc[-1] / b["close"].iloc[-21] - 1) * 100, 1) if len(b) > 21 else None,
                     "当日排名": iv.get("涨幅排名"), "涨跌家数": iv.get("涨跌家数"), "成交额(亿)": iv.get("成交额(亿)"),
                     "成交占两市%": f2(sh_.iloc[-1]) if len(sh_) else None,
                     "5日前占比%": f2(sh_.iloc[-6]) if len(sh_) > 6 else None,
                     "与个股20日相关": f2(stk["ret"].tail(20).corr(b["ret"].reindex(stk.index).tail(20)))})
    s3["boards"] = btab
    if not boards: raise RuntimeError("所选概念在同花顺均取不到指数，请换用同花顺概念名称")
    main_t = max(btab, key=lambda r: r["与个股20日相关"] or -1)["概念"]
    s3["main"] = main_t
    B = boards[main_t]

    # ============ 4 同伴篮子（用于分歧判定和共振） ============
    P("构建同伴篮子", 28)
    s4 = {"verdicts": []}
    tds = [d.strftime("%Y%m%d") for d in dates[-10:]]
    if peers:
        plist = [p[:6] for p in peers if re.match(r"^\d{6}", p) and p[:6] != code]
        s4["source"] = f"你提供的 {len(plist)} 只成分股"
        s4["proxy"] = False
    else:
        ths_p = ths_concept_top_peers(ctx, main_t)
        sina_name, sina_p = sina_concept_peers(ctx, [main_t] + [t for t in themes if t != main_t], limit=35)
        merged, seen_p = [], {code}
        for it in ths_p + sina_p:
            c = it["代码"]
            if c not in seen_p:
                seen_p.add(c); merged.append(it)
            if len(merged) >= 45: break
        if len(merged) >= 15:
            plist = [it["代码"] for it in merged]
            s4["peer_table"] = merged
            s4["source"] = (f"真实概念成分股：同花顺「{main_t}」前{len(ths_p)} + "
                            f"新浪「{sina_name or '-'}」成交额前{len(sina_p)}（去重共 {len(plist)} 只）")
            s4["proxy"] = False
        else:
            pool = []
            for d in tds:
                for fn, nm in ((ak.stock_zt_pool_em, "涨停池"), (ak.stock_zt_pool_zbgc_em, "炸板池")):
                    z = ctx.call(f"东财 {nm} {d}", fn, cache_key=f"{nm}|{d}", date=d)
                    if z is not None and len(z):
                        pool.append(z[["代码", "名称", "所属行业"]].assign(日=d))
            pool = pd.concat(pool) if pool else pd.DataFrame(columns=["代码", "名称", "所属行业", "日"])
            mine = pool[pool["代码"] == code]
            own = set(mine["所属行业"]) if len(mine) else set()
            inds = {"IT服务Ⅱ", "软件开发", "计算机设备", "通信设备"} if not own else own | (
                {"IT服务Ⅱ", "软件开发", "计算机设备", "通信设备"} if own & {"IT服务Ⅱ", "软件开发", "计算机设备", "通信设备"} else set())
            cand = pool[pool["所属行业"].isin(inds) & (pool["代码"] != code)]
            cnt = cand.groupby(["代码", "名称", "所属行业"]).size().sort_values(ascending=False).reset_index(name="近10日涨停/炸板次数")
            rel = ctx.call("东财 相关股票", ak.stock_hot_rank_relate_em, symbol=sina_sym(code).upper())
            relc = [s[2:] for s in rel["相关股票代码"]] if rel is not None else []
            plist = list(dict.fromkeys([it["代码"] for it in merged] + list(cnt["代码"].head(40)) + relc))[:45]
            s4["peer_table"] = rows(cnt, 30)
            s4["source"] = (f"补充代理篮子（真实成分仅 {len(merged)} 只）：行业 {sorted(inds)} 涨停/炸板池 + 相关股票，共 {len(plist)} 只。"
                            f"建议从券商导出「{main_t}」成分股粘贴到左侧。")
            s4["proxy"] = True
    rets, amts = {}, {}
    R["meta"]["peers"] = plist
    def _fetch_a_peer(c):
        return c, daily(ctx, c, start, end)
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, (c, d) in enumerate(ex.map(_fetch_a_peer, plist)):
            P(f"同伴日线 {i+1}/{len(plist)}", 30 + int(40 * i / max(len(plist), 1)))
            if d is not None and len(d) > 5:
                rets[c] = d["ret"]; amts[c] = d["amount"]
    Rt = pd.DataFrame(rets).reindex(dates); At = pd.DataFrame(amts).reindex(dates)
    if R["meta"].get("live_intraday") and q_main and plist:
        P("东财实时行情融合同伴", 70)
        q_dt = pd.Timestamp(q_main["date"])
        q_peers = em_quotes_batch(plist)
        fused = 0
        for c, qp in q_peers.items():
            if qp.get("date") == q_main["date"] and qp.get("price") and qp["price"] > 0:
                if c not in Rt.columns:
                    Rt[c] = np.nan; At[c] = np.nan
                Rt.loc[q_dt, c] = (qp["pct"] or 0.0) / 100.0
                At.loc[q_dt, c] = qp["amount"]
                fused += 1
        ctx.log.append(f"OK    东财实时融合 同伴 {fused}/{len(plist)}")
        s4["source"] += f"（今日盘中已融合东财实时行情 {fused} 只）"
    breadth = None
    if Rt.shape[1]:
        ew = Rt.mean(axis=1)
        upr = (Rt > 0).sum(axis=1) / Rt.notna().sum(axis=1) * 100
        breadth = pd.DataFrame({
            "日期": dates.date, "个股涨幅%": (stk["ret"] * 100).round(2).values,
            "同伴等权%": (ew * 100).round(2).values, "同伴上涨占比%": upr.round(0).values,
            "涨超5%": (Rt > 0.05).sum(axis=1).values, "涨停": (Rt > 0.098).sum(axis=1).values,
            "跌超5%": (Rt < -0.05).sum(axis=1).values, "同伴成交额(亿)": (At.sum(axis=1) / 1e8).round(0).values})
        s4["breadth"] = rows(breadth.tail(20))
        x = stk["ret"]
        c20 = x.tail(20).corr(ew.tail(20))
        up = x > 0.03; dn = x < -0.03
        fu = (ew[up] > 0).mean() if up.sum() else np.nan
        fd = (ew[dn] < 0).mean() if dn.sum() else np.nan
        s4["stats"] = {"n": int(Rt.shape[1]), "corr20": f2(c20), "follow_up": f2(fu), "follow_dn": f2(fd),
                       "up_days": int(up.sum()), "dn_days": int(dn.sum())}
        s4["verdicts"].append(V("green" if c20 > 0.5 else "yellow" if c20 > 0.3 else "red",
                                "个股与同伴的联动强度", f"20日收益相关系数 {c20:.2f}（>0.5 明显联动）"))
        if dn.sum():
            s4["verdicts"].append(V("green" if fd >= 0.6 else "red", "跟涨也跟跌（排除假联动）",
                                    f"个股大涨日同伴同涨 {fu:.0%}，大跌日同伴同跌 {fd:.0%}"))
        gap = x.iloc[-1] - ew.iloc[-1]
        if abs(gap) > 0.04:
            s4["verdicts"].append(V("yellow", "最新日个股与同伴明显背离",
                                    f"个股 {x.iloc[-1]:+.1%} vs 同伴 {ew.iloc[-1]:+.1%}：区分'龙头抗跌/资金向龙头集中'还是'抱团最后一棒'"))
    R["s4"] = s4

    # ---------- 分歧识别 & 分歧后评估 ----------
    P("识别分歧并评估分歧后表现", 72)
    b = B.copy()
    b["vol_ma5"] = b["vol"].rolling(5).mean().shift(1)
    b["run10"] = b["close"].shift(1) / b["close"].shift(11) - 1
    b["upper"] = (b["high"] - b["close"]) / b["close"].shift(1)
    upr_s = ((Rt > 0).sum(axis=1) / Rt.notna().sum(axis=1) * 100).reindex(b.index) if Rt.shape[1] else pd.Series(np.nan, index=b.index)
    cond_drop = (b["ret"] <= -0.02) & (b["vol"] > 1.2 * b["vol_ma5"])
    cond_shadow = (b["upper"] >= 0.03) & (b["vol"] > 1.2 * b["vol_ma5"])
    cond_breadth = (upr_s < 45) & (upr_s.shift(1) >= 80)
    divmask = (cond_drop | cond_shadow | cond_breadth) & (b["run10"] > 0.05)
    divs = []
    idx = list(b.index)
    for d in b.index[divmask]:
        if d < dates[0]: continue
        i = idx.index(d)
        typ = "放量下跌" if cond_drop[d] else "放量长上影" if cond_shadow[d] else "同伴普跌"
        prev_close = b["close"].iloc[i - 1]
        post = b.iloc[i + 1:i + 4]
        ev = {"日期": str(d.date()), "类型": typ, "板块涨幅%": f2(b.loc[d, "ret"] * 100),
              "同伴上涨占比%": f2(upr_s.get(d), 0), "成交占两市%": f2(b.loc[d, "share"]),
              "个股涨幅%": f2(stk["ret"].get(d, np.nan) * 100), "收复线": f2(prev_close)}
        if len(post) == 0:
            ev.update({"分歧后天数": 0, "结果": "待观察"})
        else:
            d1 = post.index[0]
            rec = bool((post["close"] >= prev_close).any())
            up1 = upr_s.get(d1)
            sh_keep = bool(post["share"].mean() >= 0.8 * b.loc[d, "share"]) if pd.notna(b.loc[d, "share"]) else None
            ok = rec and (up1 is not None and up1 >= 60)
            ev.update({"分歧后天数": int(len(post)), "次日板块%": f2(post["ret"].iloc[0] * 100),
                       "次日同伴上涨占比%": f2(up1, 0), "3日内收复": "是" if rec else "否",
                       "成交维持": "是" if sh_keep else "否" if sh_keep is not None else None,
                       "结果": "分歧转一致✅" if ok and sh_keep is not False else ("弱修复" if rec else "未修复❌")})
        divs.append(ev)
    s3["divergences"] = divs
    # 图表序列
    ser = pd.DataFrame({"stock": stk["close"], "board": b["close"].reindex(dates),
                        "share": b["share"].reindex(dates), "turnover": stk["turnover"] * 100,
                        "peer_up": upr_s.reindex(dates)}).tail(40)
    s3["series"] = {"dates": [str(d.date()) for d in ser.index],
                    "stock": [f2(v) for v in ser["stock"] / ser["stock"].iloc[0] * 100],
                    "board": [f2(v) for v in ser["board"] / ser["board"].iloc[0] * 100],
                    "share": [f2(v) for v in ser["share"]], "turnover": [f2(v, 1) for v in ser["turnover"]],
                    "peer_up": [f2(v, 0) for v in ser["peer_up"]],
                    "div_dates": [e["日期"] for e in divs]}
    if divs:
        last = divs[-1]
        s3["verdicts"].append(V("yellow" if last["结果"] == "待观察" else "green" if "✅" in last["结果"] else "red",
                                f"最近一次分歧 {last['日期']}（{last['类型']}）", f"结果：{last['结果']}"))
        hist_ok = [e for e in divs[:-1] if "✅" in str(e.get("结果"))]
        if len(divs) > 1:
            s3["verdicts"].append(V("green" if hist_ok else "red", "本轮此前的分歧是否被修复",
                                    f"此前 {len(divs)-1} 次分歧，{len(hist_ok)} 次转一致"))
    else:
        s3["verdicts"].append(V("gray", "近期无符合规则的分歧", "可能尚未启动或仍在一致上涨中"))
    r = next(x for x in btab if x["概念"] == main_t)
    if r.get("涨跌家数"):
        try:
            u, dn_ = map(int, str(r["涨跌家数"]).split("/"))
            s3["verdicts"].append(V("green" if u / (u + dn_) >= 0.6 else "red", "最新日板块共振（同花顺涨跌家数）",
                                    f"{u}/{dn_}，上涨占比 {u/(u+dn_):.0%}（≥60% 算共振）"))
        except Exception: pass
    R["s3"] = s3

    # ============ 5 资金 ============
    P("资金：龙虎榜 / 融资 / 量能", 78)
    s5 = {"verdicts": []}
    if r.get("成交占两市%") and r.get("5日前占比%"):
        up_ = r["成交占两市%"] > r["5日前占比%"]
        s5["verdicts"].append(V("green" if up_ else "red", f"板块资金热度（{main_t} 成交量占两市）",
                                f"5日前 {r['5日前占比%']}% → 最新 {r['成交占两市%']}%"))
    lhbd = ctx.call("东财 龙虎榜上榜日", ak.stock_lhb_stock_detail_date_em, symbol=code)
    seats = {}
    lrows = []
    if lhbd is not None and len(lhbd):
        lhbd["交易日"] = pd.to_datetime(lhbd["交易日"])
        rec = lhbd[(lhbd["交易日"] >= dates[-15]) & (lhbd["交易日"] <= dates[-1])].drop_duplicates("交易日").sort_values("交易日")
        for d in rec["交易日"]:
            ds = d.strftime("%Y%m%d")
            buy = ctx.call(f"龙虎榜买入 {ds}", ak.stock_lhb_stock_detail_em, cache_key=f"lhb|{code}|{ds}|b", symbol=code, date=ds, flag="买入")
            sell = ctx.call(f"龙虎榜卖出 {ds}", ak.stock_lhb_stock_detail_em, cache_key=f"lhb|{code}|{ds}|s", symbol=code, date=ds, flag="卖出")
            if buy is None: continue
            buy = buy.drop_duplicates("交易营业部名称").head(5)
            sell = sell.drop_duplicates("交易营业部名称").head(5) if sell is not None else buy.iloc[0:0]
            seats[d] = (buy, sell)
            kind = lambda s: "机构" if "机构专用" in s else "外资通道" if "股通" in s else "游资"
            lrows.append({"日期": str(d.date()), "买五净额(亿)": f2(buy["净额"].sum() / 1e8),
                          "买方构成": "、".join(f"{k}{v}" for k, v in buy["交易营业部名称"].map(kind).value_counts().items()),
                          "买方席位": " | ".join(buy["交易营业部名称"].str.replace("股份有限公司|有限责任公司|有限公司|证券营业部", "", regex=True)),
                          "卖五净额(亿)": f2(sell["净额"].sum() / 1e8)})
    s5["lhb"] = lrows
    relay = []
    ds_ = sorted(seats)
    skip = {"机构专用", "深股通专用", "沪股通专用"}
    for i in range(1, len(ds_)):
        b0 = set(seats[ds_[i-1]][0]["交易营业部名称"]) - skip
        b1 = set(seats[ds_[i]][0]["交易营业部名称"]) - skip
        s1_ = set(seats[ds_[i]][1]["交易营业部名称"])
        relay.append({"前一上榜日": str(ds_[i-1].date()), "后一上榜日": str(ds_[i].date()),
                      "买方新面孔": len(b1 - b0), "买方重复": len(b1 & b0), "前日买方今日卖出": len(b0 & s1_)})
    s5["relay"] = relay
    if lrows:
        kinds = set()
        for x in lrows:
            for k in ("机构", "外资通道", "游资"):
                if k in x["买方构成"]: kinds.add(k)
        s5["verdicts"].append(V("green" if len(kinds) >= 2 else "yellow", "资金是否多路",
                                f"近15日龙虎榜买方出现：{'、'.join(sorted(kinds))}"))
    if relay:
        new = sum(x["买方新面孔"] for x in relay); rep = sum(x["买方重复"] for x in relay); run = sum(x["前日买方今日卖出"] for x in relay)
        s5["verdicts"].append(V("green" if new > rep and run <= len(relay) else "yellow" if new >= rep else "red",
                                "接力 vs 一日游", f"新面孔 {new} / 重复 {rep} / 前日买方次日卖出 {run}"))
    P("融资余额", 88)
    mrows = []
    if not code.startswith(("92", "8", "4")):
        for d in dates[-10:]:
            ds = d.strftime("%Y%m%d")
            fn = ak.stock_margin_detail_sse if code.startswith("6") else ak.stock_margin_detail_szse
            m = ctx.call(f"两融 {ds}", fn, cache_key=f"margin|{'sh' if code.startswith('6') else 'sz'}|{ds}", date=ds)
            if m is None or len(m) == 0: continue
            col = [c for c in m.columns if "代码" in c][0]
            rr = m[m[col].astype(str).str.zfill(6) == code]
            if len(rr):
                mrows.append({"日期": str(d.date()), "融资余额(亿)": f2(float(rr["融资余额"].iloc[0]) / 1e8),
                              "融资买入额(亿)": f2(float(rr["融资买入额"].iloc[0]) / 1e8)})
    if mrows:
        md = pd.DataFrame(mrows); md["变化(亿)"] = md["融资余额(亿)"].diff().round(2)
        s5["margin"] = rows(md)
        ch5 = md["融资余额(亿)"].iloc[-1] - md["融资余额(亿)"].iloc[max(0, len(md) - 6)]
        s5["verdicts"].append(V("green" if ch5 > 0 else "red", "杠杆资金（融资余额5日变化）",
                                f"{ch5:+.2f} 亿，最新 {md['融资余额(亿)'].iloc[-1]} 亿（T+1披露）"))
    tv = stk1y["turnover"].dropna()
    pct = float((tv < tv.iloc[-1]).mean())
    amr = float(stk1y["amount"].iloc[-1] / stk1y["amount"].iloc[-21:-1].mean())
    s5["turnover"] = {"latest": f2(tv.iloc[-1] * 100, 1), "pct1y": f2(pct), "amt": f2(stk1y["amount"].iloc[-1] / 1e8, 1), "amt_ratio": f2(amr, 1)}
    s5["verdicts"].append(V("yellow" if pct > 0.95 else "green" if pct > 0.6 else "gray", "个股量能位置",
                            f"换手 {tv.iloc[-1]*100:.1f}%（近一年 {pct:.0%} 分位），成交额为20日均值 {amr:.1f} 倍"
                            + ("——极端放量，分歧/换手充分，次日承接是关键" if pct > 0.95 else "")))
    R["s5"] = s5

    # ============ 结论 & 观察清单 ============
    P("生成结论", 95)
    allv = [v for k in ("s1", "s2", "s3", "s4", "s5") for v in R[k]["verdicts"]]
    g = sum(v["status"] == "green" for v in allv); rd = sum(v["status"] == "red" for v in allv)
    lastdiv = divs[-1] if divs else None
    if lastdiv and lastdiv["结果"] == "待观察":
        stage = "分歧中（待验证）"
    elif lastdiv and "✅" in lastdiv["结果"] and lastdiv["分歧后天数"] >= 1:
        stage = "分歧转一致"
    elif lastdiv and "❌" in lastdiv["结果"]:
        stage = "分歧后未修复（退潮风险）"
    elif (B["close"].iloc[-1] / B["close"].iloc[-11] - 1) > 0.05:
        stage = "一致上涨"
    else:
        stage = "无明显主线"
    watch = []
    if lastdiv:
        watch.append({"项": f"{main_t} 指数收复分歧日前收", "阈值": f"≥ {lastdiv['收复线']}", "当前": f2(B['close'].iloc[-1])})
        watch.append({"项": "同伴上涨占比", "阈值": "≥ 60%", "当前": f"{f2(upr_s.iloc[-1],0)}%"})
        if lastdiv.get("成交占两市%"):
            watch.append({"项": "板块成交占两市", "阈值": f"≥ {f2(lastdiv['成交占两市%']*0.8)}%（分歧日的80%）", "当前": f"{f2(B['share'].iloc[-1])}%"})
    watch.append({"项": "个股不破最新日低点", "阈值": f"≥ {f2(stk1y['low'].iloc[-1]) if 'low' in stk1y else '-'}", "当前": f2(stk1y['close'].iloc[-1])})
    watch.append({"项": "龙虎榜买方出现新面孔 / 机构", "阈值": "新面孔 > 重复", "当前": "盘后看"})
    watch.append({"项": "融资余额继续增加", "阈值": "> 0", "当前": f"{s5['margin'][-1]['变化(亿)'] if mrows else '-'} 亿"})
    R["conclusion"] = {"stage": stage, "green": g, "red": rd, "total": len(allv), "main": main_t,
                       "watch": watch, "verdicts": allv}
    P("生成买点决策信号", 97)
    pos = _compute_role_and_pos(stk, stk1y, dates, Rt, At, s2.get("ignition"), code=code, market="A")
    pzt_eff = _compute_prev_zt_effect(Rt, market="A")
    sse_g = get_sse_gate_safe(refresh=refresh)
    run_divs = [d for d in divs if not s2.get("ignition") or d["日期"] >= str((pd.Timestamp(s2["ignition"]) - pd.Timedelta(days=3)).date())]
    div_dt = pd.Timestamp(lastdiv["日期"]) if lastdiv else None
    div_age = int((dates > div_dt).sum()) if div_dt is not None else None
    div_low = f2(float(stk.loc[div_dt, "low"])) if (div_dt is not None and div_dt in stk.index and "low" in stk.columns) else None
    ew_s = Rt.mean(axis=1) if Rt.shape[1] else pd.Series(dtype=float)
    lhb_bad = bool(relay and sum(x["买方新面孔"] for x in relay) <= sum(x["买方重复"] for x in relay) and sum(x["前日买方今日卖出"] for x in relay) >= len(relay))
    sig_ctx = {
        **pos,
        "market": "A",
        "last_date": R["meta"]["last_date"],
        "last_stk_ret": f2(float(stk["ret"].iloc[-1]) * 100, 2) if pd.notna(stk["ret"].iloc[-1]) else None,
        "turnover_pct1y": s5["turnover"]["pct1y"],
        "corr20": (s4.get("stats") or {}).get("corr20"),
        "prev_zt_codes": pzt_eff.get("codes") or [],
        "prev_zt_effect": pzt_eff,
        "sse_gate": sse_g,
        "peer_up_ratio": f2(float(upr_s.iloc[-1]), 1) if Rt.shape[1] and pd.notna(upr_s.iloc[-1]) else None,
        "peer_lt5": int((Rt.iloc[-1] < -0.05).sum()) if Rt.shape[1] else 0,
        "peer_zt": int((Rt.iloc[-1] > 0.05).sum()) if Rt.shape[1] else 0,
        "gap": f2((float(stk["ret"].iloc[-1]) - float(ew_s.iloc[-1])) * 100, 2) if len(ew_s) and pd.notna(ew_s.iloc[-1]) else None,
        "div_count": len(run_divs),
        "last_div_date": lastdiv["日期"] if lastdiv else None,
        "last_div_age": div_age,
        "div_low": div_low,
        "div_recover_px": lastdiv["收复线"] if lastdiv else None,
        "board_last_px": f2(float(B["close"].iloc[-1]), 2),
        "lhb_one_day_dom": lhb_bad,
        "sentiment": market_sentiment_a(R["meta"]["last_date"].replace("-", "")),
        "intraday": intraday_a_metrics(code, pos["pre_close"], pos["prev_day_amt"], R["meta"]["last_date"]),
    }
    R["signal_ctx"] = sig_ctx
    R["decision"] = compute_buy_signals(sig_ctx, sse_gate=sse_g)
    R["replay_frames"] = _build_replay_frames("A", stk, stk1y, dates, B, Rt, At, divs, s2.get("ignition"), lhb_bad)
    R["replay"] = evaluate_replay(R["replay_frames"])
    R["log"] = ctx.log
    P("完成", 100)
    return R


# ---------------------------------------------------------------- 港股主分析
def analyze_hk(code, themes, peers=None, end=None, progress=None, refresh=False, resolved_name=None):
    ctx = Ctx(progress, refresh)
    P = ctx.progress
    end = end or dt.date.today().strftime("%Y%m%d")
    start = (pd.Timestamp(end) - pd.Timedelta(days=100)).strftime("%Y%m%d")
    start_1y = (pd.Timestamp(end) - pd.Timedelta(days=380)).strftime("%Y%m%d")
    R = {"meta": {"code": code, "market": "HK", "currency": "HKD", "themes": themes, "end": end,
                  "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}}

    P("港股日线", 5)
    stk1y = daily_hk(ctx, code, start_1y, end)
    if stk1y is None: raise RuntimeError(f"港股 {code} 日线获取失败")
    q_main = None
    if end >= dt.date.today().strftime("%Y%m%d"):
        q_main = hk_quote(code)
        if q_main and q_main.get("date") and q_main.get("price") and q_main["price"] > 0 and q_main.get("vol") and q_main["vol"] > 0:
            q_dt = pd.Timestamp(q_main["date"])
            if q_dt > stk1y.index[-1]:
                row = {"open": q_main["open"] or q_main["price"], "high": q_main["high"] or q_main["price"],
                       "low": q_main["low"] or q_main["price"], "close": q_main["price"],
                       "volume": float(q_main["vol"]), "amount": float(q_main["amount"]),
                       "ret": (q_main["pct"] or 0.0) / 100.0}
                for col in stk1y.columns:
                    if col not in row: row[col] = np.nan
                stk1y.loc[q_dt] = {col: row[col] for col in stk1y.columns}
                stk1y = stk1y.sort_index()
                R["meta"]["live_intraday"] = True
                R["meta"]["live_time"] = f"{q_main['date']} {q_main['time']}"
                ctx.log.append(f"OK    新浪港股实时融合 {code} {q_main['date']} {q_main['time']}")

    stk = stk1y[stk1y.index >= pd.Timestamp(start)]
    dates = stk.index
    R["meta"]["last_date"] = str(dates[-1].date())

    # ============ 1 概念与业务 ============
    P("核验港股业务 / 港股通资格", 12)
    s1 = {"verdicts": []}
    core = hk_core_info(ctx, code) or {}
    prof = hk_company_profile(ctx, code) or {}
    gszl = core.get("gszl") or prof.get("gszl") or {}
    zqzl = prof.get("zqzl") or core.get("zqzl") or {}
    ind, peer_meta = hk_industry_peers(ctx, code, limit=25)
    name = resolved_name or zqzl.get("zqjc") or (q_main and q_main.get("name")) or code
    R["meta"]["name"] = str(name)
    s1["zygc_date"] = (core.get("ywhg") or {}).get("date") or str(dates[-1].date())
    s1["zygc"] = [
        {"项目": "所属行业", "内容": gszl.get("sshy") or ind or "-"},
        {"项目": "上市板块", "内容": zqzl.get("bk") or zqzl.get("ssbk") or "主板"},
        {"项目": "沪港通标的", "内容": zqzl.get("sfhgtbd") or "-"},
        {"项目": "深港通标的", "内容": zqzl.get("sfsgtbd") or "-"},
        {"项目": "每手股数", "内容": zqzl.get("zxjydw") or zqzl.get("jydw") or "-"},
        {"项目": "公司介绍", "内容": re.sub(r"\s+", " ", str(gszl.get("gsjs") or "")).strip()[:240]},
    ]
    s1["hot"] = [{"概念/基准": t, "关联类型": "港股同业/指数基准"} for t in themes]
    irm_rows = []
    for key, label in (("ywhg", "最新业务回顾"), ("ywzw", "业务展望")):
        blk = core.get(key) or {}
        if blk.get("des"):
            irm_rows.append({"提问时间": str(blk.get("date") or "-"), "问题": label,
                             "回答内容": re.sub(r"\s+", " ", str(blk["des"])).strip()[:400]})
    s1["irm"] = irm_rows
    ggt_ok = (zqzl.get("sfhgtbd") == "是") or (zqzl.get("sfsgtbd") == "是")
    s1["verdicts"].append(V("green" if ind else "gray", "港股行业定位", f"东财行业：{gszl.get('sshy') or ind or '-'}"))
    s1["verdicts"].append(V("green" if ggt_ok else "yellow", "港股通资格（南向资金通道）",
                            f"沪港通：{zqzl.get('sfhgtbd', '-')} / 深港通：{zqzl.get('sfsgtbd', '-')}"))
    s1["verdicts"].append(V("gray", "需你人工确认：核心业务占比与业绩兑现",
                            "查看下方业务回顾/展望，确认本次产业变化是否落在核心收入来源上"))
    R["s1"] = s1

    # ============ 2 产业逻辑 / 事件时间线 ============
    P("事件时间线", 20)
    s2 = {"verdicts": []}
    news_items = []
    news_df = ctx.call(f"东财港股新闻 {code}", ak.stock_news_em, symbol=code)
    if news_df is not None and len(news_df):
        for _, row in news_df.iterrows():
            news_items.append({"发布时间": str(row.get("发布时间") or ""), "新闻标题": str(row.get("新闻标题") or ""),
                               "文章来源": str(row.get("文章来源") or "东财"), "新闻链接": row.get("新闻链接")})
    for blk_key, src_lbl in (("gsxw", "公司新闻"), ("gsgg", "公司公告")):
        items = (((core.get(blk_key) or {}).get("data") or {}).get("items")) or []
        for it in items:
            ts = it.get("showDateTime") or it.get("publishDate")
            tstr = dt.datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
            title = str(it.get("title") or "").strip()
            if not title or not tstr: continue
            link = f"http://finance.eastmoney.com/a/{it['code']}.html" if it.get("code") else None
            news_items.append({"发布时间": tstr, "新闻标题": title, "文章来源": src_lbl, "新闻链接": link})
    if news_items:
        ndf = pd.DataFrame(news_items).drop_duplicates("新闻标题").sort_values("发布时间")
        s2["news"] = rows(ndf.tail(25))
    st = stk.copy()
    st["amt_ma5"] = st["amount"].rolling(5).mean().shift(1)
    ign = st[(st["ret"] >= 0.05) & (st["amount"] > 1.5 * st["amt_ma5"])]
    if len(ign):
        first = ign.index[-1]
        for d in reversed(ign.index[:-1]):
            if (first - d).days <= 7: first = d
            else: break
        s2["ignition"] = str(first.date())
        if news_items:
            nt = pd.to_datetime([x["发布时间"] for x in news_items], errors="coerce")
            before = int((nt < first + pd.Timedelta(hours=9, minutes=30)).sum())
            s2["verdicts"].append(V("yellow" if before == 0 else "green", "事件时间 vs 启动时间",
                                    f"个股本轮启动日 {first.date()}；新闻/公告中有 {before} 条早于启动日开盘。"))
    s2["verdicts"].append(V("gray", "需你人工确认：这次的'产业变化'是什么",
                            "写在右侧笔记里：产品发布/政策/订单变化发生在哪天"))
    R["s2"] = s2

    # ============ 4 先拉同伴日线（用于构建同业指数 & 共振） ============
    P("获取港股同伴日线", 28)
    s4 = {"verdicts": []}
    if peers:
        plist = [p[:5] for p in peers if re.match(r"^\d{5}", p) and p[:5] != code]
        s4["source"] = f"你提供的 {len(plist)} 只港股成分股"
        s4["proxy"] = False
    else:
        plist = [x["代码"] for x in peer_meta]
        s4["peer_table"] = peer_meta
        s4["source"] = f"东财港股同行业（{ind}）市值前 {len(plist)} 只同伴；也可在左侧粘贴自定义成分股。"
        s4["proxy"] = False
    R["meta"]["peers"] = plist

    rets, amts = {}, {}
    def _fetch_peer(c):
        return c, daily_hk(ctx, c, start, end)
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, (c, d) in enumerate(ex.map(_fetch_peer, plist)):
            P(f"港股同伴 {i+1}/{len(plist)}", 30 + int(38 * i / max(len(plist), 1)))
            if d is not None and len(d) > 5:
                rets[c] = d["ret"]; amts[c] = d["amount"]
    Rt = pd.DataFrame(rets).reindex(dates); At = pd.DataFrame(amts).reindex(dates)

    if R["meta"].get("live_intraday") and q_main and plist:
        P("港股实时行情融合同伴", 70)
        q_dt = pd.Timestamp(q_main["date"])
        q_peers = hk_quotes_batch(plist)
        fused = 0
        for c, qp in q_peers.items():
            if qp.get("date") == q_main["date"] and qp.get("price") and qp["price"] > 0:
                if c not in Rt.columns:
                    Rt[c] = np.nan; At[c] = np.nan
                Rt.loc[q_dt, c] = (qp["pct"] or 0.0) / 100.0
                At.loc[q_dt, c] = qp["amount"]
                fused += 1
        ctx.log.append(f"OK    新浪港股实时融合 同伴 {fused}/{len(plist)}")
        s4["source"] += f"（今日盘中已融合实时行情 {fused} 只）"

    ew = Rt.mean(axis=1) if Rt.shape[1] else pd.Series(np.nan, index=dates)
    upr_s = ((Rt > 0).sum(axis=1) / Rt.notna().sum(axis=1) * 100) if Rt.shape[1] else pd.Series(np.nan, index=dates)
    if Rt.shape[1]:
        breadth = pd.DataFrame({
            "日期": dates.date, "个股涨幅%": (stk["ret"] * 100).round(2).values,
            "同伴等权%": (ew * 100).round(2).values, "同伴上涨占比%": upr_s.round(0).values,
            "涨超5%": (Rt > 0.05).sum(axis=1).values, "涨超10%": (Rt >= 0.10).sum(axis=1).values,
            "跌超5%": (Rt < -0.05).sum(axis=1).values, "同伴成交额(亿港元)": (At.sum(axis=1) / 1e8).round(1).values})
        s4["breadth"] = rows(breadth.tail(20))
        x = stk["ret"]
        c20 = x.tail(20).corr(ew.tail(20))
        up = x > 0.03; dn = x < -0.03
        fu = (ew[up] > 0).mean() if up.sum() else np.nan
        fd = (ew[dn] < 0).mean() if dn.sum() else np.nan
        s4["stats"] = {"n": int(Rt.shape[1]), "corr20": f2(c20), "follow_up": f2(fu), "follow_dn": f2(fd),
                       "up_days": int(up.sum()), "dn_days": int(dn.sum())}
        s4["verdicts"].append(V("green" if c20 > 0.5 else "yellow" if c20 > 0.3 else "red",
                                "个股与同业同伴联动强度", f"20日收益相关系数 {c20:.2f}（>0.5 明显联动）"))
        if dn.sum():
            s4["verdicts"].append(V("green" if fd >= 0.6 else "red", "跟涨也跟跌（排除假联动）",
                                    f"个股大涨日同伴同涨 {fu:.0%}，大跌日同伴同跌 {fd:.0%}"))
        gap = x.iloc[-1] - ew.iloc[-1]
        if abs(gap) > 0.04:
            s4["verdicts"].append(V("yellow", "最新日个股与同伴明显背离",
                                    f"个股 {x.iloc[-1]:+.1%} vs 同伴 {ew.iloc[-1]:+.1%}"))
    R["s4"] = s4

    # ============ 3 港股板块/指数与分歧 ============
    P("港股指数与分歧识别", 76)
    s3 = {"verdicts": []}
    def _idx_df(sym):
        df = ctx.call(f"新浪港股指数 {sym}", ak.index_hk_daily_sina, cache_key=f"hkidx|{sym}|{dt.date.today()}", symbol=sym)
        if df is None or len(df) == 0: return None
        df = df.copy(); df["date"] = pd.to_datetime(df["date"]); df = df.set_index("date").sort_index()
        df["ret"] = df["close"].pct_change()
        df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
        return df
    hsi = _idx_df("HSI")
    hstech = _idx_df("HSTECH")
    if R["meta"].get("live_intraday") and q_main:
        q_dt = pd.Timestamp(q_main["date"])
        idx_live = hk_quotes_batch(["HSI", "HSTECH"])
        for sym, df in (("HSI", hsi), ("HSTECH", hstech)):
            qi = idx_live.get(sym)
            if df is not None and qi and qi.get("date") == q_main["date"] and qi.get("price") and q_dt > df.index[-1]:
                df.loc[q_dt] = {"open": qi["open"] or qi["price"], "high": qi["high"] or qi["price"],
                                "low": qi["low"] or qi["price"], "close": qi["price"],
                                "volume": float(qi["vol"] or 0), "amount": float(qi["amount"] or 0),
                                "ret": (qi["pct"] or 0.0) / 100.0}
                df.sort_index(inplace=True)
    hsi_amt = hsi["amount"] if hsi is not None else None

    all_boards = {}
    if Rt.shape[1]:
        ind_name = f"港股同业：{ind}"
        cls = 1000.0 * (1.0 + ew.fillna(0.0)).cumprod()
        ib = pd.DataFrame({"close": cls, "high": cls, "ret": ew, "vol": At.sum(axis=1), "amt": At.sum(axis=1)}, index=dates)
        ib["share"] = (ib["amt"] / hsi_amt.reindex(ib.index) * 100) if hsi_amt is not None else np.nan
        all_boards[ind_name] = ib
    if hstech is not None and len(hstech):
        hstech["vol"] = hstech["volume"]; hstech["amt"] = hstech["amount"]
        hstech["share"] = (hstech["amt"] / hsi_amt.reindex(hstech.index) * 100) if hsi_amt is not None else np.nan
        all_boards["恒生科技"] = hstech
    if hsi is not None and len(hsi):
        hsi["vol"] = hsi["volume"]; hsi["amt"] = hsi["amount"]; hsi["share"] = 100.0
        all_boards["恒生指数"] = hsi

    boards = {t: all_boards[t] for t in themes if t in all_boards} or all_boards
    if not boards: raise RuntimeError("无法构建港股同业或指数基准")
    btab = []
    for t, b in boards.items():
        sh_ = b["share"].dropna()
        is_peer = t.startswith("港股同业")
        u_cnt = int((Rt.iloc[-1] > 0).sum()) if (is_peer and Rt.shape[1]) else None
        d_cnt = int((Rt.iloc[-1] < 0).sum()) if (is_peer and Rt.shape[1]) else None
        btab.append({
            "概念": t,
            "最新涨幅%": f2(b["ret"].iloc[-1] * 100),
            "20日涨幅%": f2((b["close"].iloc[-1] / b["close"].iloc[-21] - 1) * 100, 1) if len(b) > 21 else None,
            "涨跌家数": f"{u_cnt}/{d_cnt}" if u_cnt is not None else "-",
            "成交额(亿港元)": f2(b["amt"].iloc[-1] / 1e8, 1) if "amt" in b else None,
            "成交占恒指%": f2(sh_.iloc[-1]) if len(sh_) else None,
            "5日前占比%": f2(sh_.iloc[-6]) if len(sh_) > 6 else None,
            "与个股20日相关": f2(stk["ret"].tail(20).corr(b["ret"].reindex(stk.index).tail(20))),
        })
    s3["boards"] = btab
    main_t = max(btab, key=lambda r: r["与个股20日相关"] or -1)["概念"]
    s3["main"] = main_t
    B = boards[main_t]
    divs = _build_divergences(B, dates, stk["ret"], upr_s)
    s3["divergences"] = divs
    ser = pd.DataFrame({"stock": stk["close"], "board": B["close"].reindex(dates),
                        "share": B["share"].reindex(dates), "peer_up": upr_s.reindex(dates)}).tail(40)
    s3["series"] = {"dates": [str(d.date()) for d in ser.index],
                    "stock": [f2(v) for v in ser["stock"] / ser["stock"].iloc[0] * 100],
                    "board": [f2(v) for v in ser["board"] / ser["board"].iloc[0] * 100],
                    "share": [f2(v) for v in ser["share"]],
                    "peer_up": [f2(v, 0) for v in ser["peer_up"]],
                    "div_dates": [e["日期"] for e in divs]}
    if divs:
        last = divs[-1]
        s3["verdicts"].append(V("yellow" if last["结果"] == "待观察" else "green" if "✅" in last["结果"] else "red",
                                f"最近一次分歧 {last['日期']}（{last['类型']}）", f"结果：{last['结果']}"))
    else:
        s3["verdicts"].append(V("gray", "近期无符合规则的分歧", "可能尚未启动或仍在趋势中"))
    if Rt.shape[1]:
        u_ = int((Rt.iloc[-1] > 0).sum()); tot_ = int(Rt.iloc[-1].notna().sum())
        if tot_:
            s3["verdicts"].append(V("green" if u_ / tot_ >= 0.6 else "red", "最新日同业同伴共振",
                                    f"{u_}/{tot_ - u_}，上涨占比 {u_ / tot_:.0%}（≥60% 算共振）"))
    R["s3"] = s3

    # ============ 5 资金：南向资金 + 量能 ============
    P("南向资金与量能", 86)
    s5 = {"verdicts": []}
    r_main = next(x for x in btab if x["概念"] == main_t)
    if r_main.get("成交占恒指%") and r_main.get("5日前占比%") and not main_t == "恒生指数":
        up_ = r_main["成交占恒指%"] > r_main["5日前占比%"]
        s5["verdicts"].append(V("green" if up_ else "red", f"板块成交热度（{main_t} 占恒指成交）",
                                f"5日前 {r_main['5日前占比%']}% → 最新 {r_main['成交占恒指%']}%"))
    sb_df = ctx.call(f"东财港股通持股 {code}", ak.stock_hsgt_individual_em, cache_key=f"hkggt|{code}|{end}", symbol=code)
    sb_rows = []
    if sb_df is not None and len(sb_df):
        sb = sb_df.copy()
        sb["持股日期"] = pd.to_datetime(sb["持股日期"])
        sb = sb[sb["持股日期"] <= pd.Timestamp(end)].sort_values("持股日期")
        if len(sb):
            sb["持股变动(万股)"] = (sb["持股数量"].diff() / 1e4).round(1)
            sb["持股市值(亿)"] = (sb["持股市值"] / 1e8).round(2)
            sb["持股(万股)"] = (sb["持股数量"] / 1e4).round(1)
            sb["5日市值变化(亿)"] = (sb["持股市值变化-5日"] / 1e8).round(2)
            sb["日期"] = sb["持股日期"].dt.strftime("%Y-%m-%d")
            tail_sb = sb.tail(15)
            sb_rows = rows(tail_sb[["日期", "当日收盘价", "持股(万股)", "持股变动(万股)", "持股市值(亿)", "持股数量占A股百分比", "5日市值变化(亿)"]].rename(columns={"持股数量占A股百分比": "港股通占比%"}))
            if len(sb) >= 6:
                d5_sh = float(sb["持股数量"].iloc[-1] - sb["持股数量"].iloc[-6]) / 1e4
                d5_mv = float(sb["持股市值变化-5日"].iloc[-1]) / 1e8
                s5["verdicts"].append(V("green" if d5_sh > 0 else "red", "南向资金（近5日持股变化）",
                                        f"持股 {d5_sh:+.1f} 万股（市值变化 {d5_mv:+.2f} 亿港元，T+1披露）"))
    s5["southbound"] = sb_rows
    amt_s = stk1y["amount"].dropna()
    amt_pct = float((amt_s < amt_s.iloc[-1]).mean())
    amr = float(amt_s.iloc[-1] / amt_s.iloc[-21:-1].mean()) if len(amt_s) > 21 else 1.0
    s5["turnover"] = {"latest": None, "pct1y": f2(amt_pct), "amt": f2(amt_s.iloc[-1] / 1e8, 2), "amt_ratio": f2(amr, 1)}
    s5["verdicts"].append(V("yellow" if amt_pct > 0.95 else "green" if amt_pct > 0.6 else "gray", "个股成交额位置",
                            f"成交额 {amt_s.iloc[-1]/1e8:.2f} 亿港元（近一年 {amt_pct:.0%} 分位），为20日均值 {amr:.1f} 倍"))
    R["s5"] = s5

    # ============ 6 结论与观察清单 ============
    P("生成结论", 95)
    allv = [v for k in ("s1", "s2", "s3", "s4", "s5") for v in R[k]["verdicts"]]
    g = sum(v["status"] == "green" for v in allv); rd = sum(v["status"] == "red" for v in allv)
    lastdiv = divs[-1] if divs else None
    if lastdiv and lastdiv["结果"] == "待观察":
        stage = "分歧中（待验证）"
    elif lastdiv and "✅" in lastdiv["结果"] and lastdiv["分歧后天数"] >= 1:
        stage = "分歧转一致"
    elif lastdiv and "❌" in lastdiv["结果"]:
        stage = "分歧后未修复（退潮风险）"
    elif (B["close"].iloc[-1] / B["close"].iloc[-11] - 1) > 0.05:
        stage = "一致上涨"
    else:
        stage = "无明显主线"
    watch = []
    if lastdiv:
        watch.append({"项": f"{main_t} 收复分歧日前收", "阈值": f"≥ {lastdiv['收复线']}", "当前": f2(B['close'].iloc[-1])})
        watch.append({"项": "同伴上涨占比", "阈值": "≥ 60%", "当前": f"{f2(upr_s.iloc[-1], 0)}%"})
    watch.append({"项": "个股不破最新日低点", "阈值": f"≥ {f2(stk1y['low'].iloc[-1])}", "当前": f2(stk1y['close'].iloc[-1])})
    if sb_rows:
        watch.append({"项": "南向资金继续增持", "阈值": "持股变动 > 0", "当前": f"{sb_rows[-1].get('持股变动(万股)')} 万股"})
    R["conclusion"] = {"stage": stage, "green": g, "red": rd, "total": len(allv), "main": main_t,
                       "watch": watch, "verdicts": allv}
    P("生成买点决策信号", 97)
    pos = _compute_role_and_pos(stk, stk1y, dates, Rt, At, s2.get("ignition"), code=code, market="HK")
    pzt_hk = _compute_prev_zt_effect(Rt, market="HK")
    sse_g = get_sse_gate_safe(refresh=refresh)
    run_divs = [d for d in divs if not s2.get("ignition") or d["日期"] >= str((pd.Timestamp(s2["ignition"]) - pd.Timedelta(days=3)).date())]
    div_dt = pd.Timestamp(lastdiv["日期"]) if lastdiv else None
    div_age = int((dates > div_dt).sum()) if div_dt is not None else None
    div_low = f2(float(stk.loc[div_dt, "low"])) if (div_dt is not None and div_dt in stk.index and "low" in stk.columns) else None
    sig_ctx = {
        **pos,
        "market": "HK",
        "last_date": R["meta"]["last_date"],
        "last_stk_ret": f2(float(stk["ret"].iloc[-1]) * 100, 2) if pd.notna(stk["ret"].iloc[-1]) else None,
        "turnover_pct1y": s5["turnover"]["pct1y"],
        "corr20": (s4.get("stats") or {}).get("corr20"),
        "prev_zt_codes": pzt_hk.get("codes") or [],
        "prev_zt_effect": pzt_hk,
        "sse_gate": sse_g,
        "peer_up_ratio": f2(float(upr_s.iloc[-1]), 1) if Rt.shape[1] and pd.notna(upr_s.iloc[-1]) else None,
        "peer_lt5": int((Rt.iloc[-1] < -0.05).sum()) if Rt.shape[1] else 0,
        "peer_zt": int((Rt.iloc[-1] >= 0.08).sum()) if Rt.shape[1] else 0,
        "gap": f2((float(stk["ret"].iloc[-1]) - float(ew.iloc[-1])) * 100, 2) if Rt.shape[1] and pd.notna(ew.iloc[-1]) else None,
        "div_count": len(run_divs),
        "last_div_date": lastdiv["日期"] if lastdiv else None,
        "last_div_age": div_age,
        "div_low": div_low,
        "div_recover_px": lastdiv["收复线"] if lastdiv else None,
        "board_last_px": f2(float(B["close"].iloc[-1]), 2),
        "lhb_one_day_dom": False,
        "sentiment": {
            "hsi_pct": f2(float(hsi["ret"].iloc[-1]) * 100, 2) if hsi is not None and len(hsi) else None,
            "hstech_pct": f2(float(hstech["ret"].iloc[-1]) * 100, 2) if hstech is not None and len(hstech) else None,
        },
        "intraday": None,
    }
    R["signal_ctx"] = sig_ctx
    R["decision"] = compute_buy_signals(sig_ctx, sse_gate=sse_g)
    R["replay_frames"] = _build_replay_frames("HK", stk, stk1y, dates, B, Rt, At, divs, s2.get("ignition"), False)
    R["replay"] = evaluate_replay(R["replay_frames"])
    R["log"] = ctx.log
    P("完成", 100)
    return R


# ==================== 买入决策专用：盘中实时K线 + 主力资金 + 大单与1~1.5分异动 ====================

def _em_secid(code):
    c = str(code or "").strip()[:6]
    return f"1.{c}" if c.startswith(("6", "9")) else f"0.{c}"


def _em_get_json_retry(url, params, timeout=1.5, retries=1):
    """东方财富轻量接口请求（短超时+快速回退，避免代理 RemoteDisconnected 拖慢响应）"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Connection": "close",
    }
    for i in range(max(1, int(retries))):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            if i + 1 < retries:
                time.sleep(0.1)
    return None


def _parse_tx_tick_rows(raw_text):
    """解析腾讯分笔返回文本 v_detail_data_<sym>=[p,"seq/HH:MM:SS/price/chg/lots/amount_yuan/side|..."]"""
    m = re.search(r'"([^"]+)"', str(raw_text or ""))
    if not m:
        return []
    rows = []
    for item in m.group(1).split("|"):
        parts = item.split("/")
        if len(parts) < 7:
            continue
        t_str = parts[1].strip()
        px = _fnum(parts[2]) or 0.0
        lots = _fnum(parts[4]) or 0.0
        amt_yuan = _fnum(parts[5]) or 0.0
        side_raw = parts[6].strip().upper()
        if px <= 0 or lots <= 0:
            continue
        amt_wan = round((amt_yuan if amt_yuan > 0 else px * lots * 100.0) / 1e4, 1)
        side = "buy" if side_raw == "B" else ("sell" if side_raw == "S" else "neutral")
        rows.append({
            "time": t_str,
            "price": round(px, 2),
            "lots": int(lots),
            "amt_wan": amt_wan,
            "side": side,
        })
    return rows


def _fetch_tx_recent_ticks(code, large_wan=50.0, super_wan=100.0):
    """腾讯分笔高速兜底：仅抓末尾2页成交明细，统计 ≥50万大单 / ≥100万超大单"""
    sym = sina_sym(code)
    headers = {"User-Agent": "Mozilla/5.0", "Connection": "close"}
    try:
        rt = requests.get(
            "https://stock.gtimg.cn/data/index.php",
            params={"appn": "detail", "action": "timeline", "c": sym},
            headers=headers,
            timeout=3.0,
        )
        if rt.status_code != 200:
            return {"available": False, "recent_orders": []}
        mt = re.search(r'"([^"]+)"', rt.text or "")
        if not mt:
            return {"available": False, "recent_orders": []}
        segments = [s for s in mt.group(1).split("|") if s.strip()]
        n_pages = len(segments)
        if n_pages <= 0:
            return {"available": False, "recent_orders": []}
    except Exception:
        return {"available": False, "recent_orders": []}

    pages = list(dict.fromkeys([max(0, n_pages - 2), n_pages - 1]))
    def _get_page(p_idx):
        try:
            rp = requests.get(
                "https://stock.gtimg.cn/data/index.php",
                params={"appn": "detail", "action": "data", "c": sym, "p": str(p_idx)},
                headers=headers,
                timeout=3.0,
            )
            return _parse_tx_tick_rows(rp.text) if rp.status_code == 200 else []
        except Exception:
            return []

    raw_rows = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for chunk in ex.map(_get_page, pages):
            raw_rows.extend(chunk)
    if not raw_rows:
        return {"available": False, "recent_orders": []}

    raw_rows = raw_rows[-150:]
    big_buy_cnt = big_sell_cnt = super_buy_cnt = super_sell_cnt = 0
    big_buy_wan = big_sell_wan = 0.0
    orders = []
    for r in raw_rows:
        amt_wan = float(r["amt_wan"])
        if amt_wan < large_wan:
            continue
        side = r["side"]
        if side == "buy":
            big_buy_cnt += 1
            big_buy_wan += amt_wan
            if amt_wan >= super_wan:
                super_buy_cnt += 1
        elif side == "sell":
            big_sell_cnt += 1
            big_sell_wan += amt_wan
            if amt_wan >= super_wan:
                super_sell_cnt += 1
        orders.append({
            "time": r["time"],
            "price": r["price"],
            "lots": r["lots"],
            "amt_wan": amt_wan,
            "side": side,
            "is_super": bool(amt_wan >= super_wan),
        })
    return {
        "available": True,
        "source": "tx_ticks",
        "big_buy_cnt": big_buy_cnt,
        "big_buy_wan": round(big_buy_wan, 1),
        "big_sell_cnt": big_sell_cnt,
        "big_sell_wan": round(big_sell_wan, 1),
        "super_buy_cnt": super_buy_cnt,
        "super_sell_cnt": super_sell_cnt,
        "net_big_wan": round(big_buy_wan - big_sell_wan, 1),
        "recent_orders": orders[-12:][::-1],
    }


def _fetch_tx_pk_ratios(code):
    """抓取腾讯盘口大单/小单成交占比 s_pk<sym>（15秒缓存）"""
    code = str(code or "").strip()[:6]
    if not re.match(r"^\d{6}$", code):
        return None
    ck = f"txpk|{code}"
    cached = _mem_get(ck, 15)
    if cached is not None:
        return cached
    sym = sina_sym(code)
    try:
        r = requests.get(
            f"https://qt.gtimg.cn/q=s_pk{sym}",
            headers={"User-Agent": "Mozilla/5.0", "Connection": "close"},
            timeout=2.5,
        )
        if r.status_code != 200:
            return None
        m = re.search(r'"([^"]+)"', r.text or "")
        if not m:
            return None
        parts = m.group(1).split("~")
        if len(parts) < 4:
            return None
        bb, bs, sb, ss = _fnum(parts[0]), _fnum(parts[1]), _fnum(parts[2]), _fnum(parts[3])
        if None in (bb, bs, sb, ss):
            return None
        res = {"buy_big": bb, "buy_small": bs, "sell_big": sb, "sell_small": ss}
        return _mem_set(ck, res)
    except Exception:
        return None


def _build_active_fflow_from_1m(df_1m, pk_ratios=None, live_quote=None):
    """东财 fflow 不可用时，基于1m K线逐分钟主动量价 + 腾讯 s_pk 大单净占比构建实时资金曲线"""
    empty = {"available": False, "times": [], "main_wan": [], "big_wan": [], "super_wan": []}
    if df_1m is None or len(df_1m) == 0:
        return empty

    d = df_1m.copy().reset_index(drop=True)
    d["dstr"] = d["day"].astype(str).str.slice(0, 10)
    q = live_quote or {}
    q_dt = str(q.get("date") or "")
    td = q_dt if (q_dt and (d["dstr"] == q_dt).any()) else d["dstr"].iloc[-1]
    day_d = d[d["dstr"] == td].copy().reset_index(drop=True)
    if len(day_d) == 0:
        return empty

    times = [str(x)[11:16] for x in day_d["day"]]
    has_amt = ("amount" in day_d.columns) and (pd.to_numeric(day_d["amount"], errors="coerce").fillna(0).sum() > 0)
    pre_c = _fnum(q.get("pre_close")) or float(day_d["open"].iloc[0] or day_d["close"].iloc[0])

    amts = []
    dirs = []
    for idx, row in day_d.iterrows():
        o = float(row["open"] or row["close"])
        h = float(row["high"] or o)
        l = float(row["low"] or o)
        c = float(row["close"] or o)
        v = float(row.get("volume") or 0.0)
        amt_w = (float(row["amount"] or 0.0) / 1e4) if has_amt else (c * v / 1e4)
        rng = h - l
        if rng > 1e-6:
            bd = max(-1.0, min(1.0, (c - o) / rng))
            if abs(bd) < 0.05 and pre_c > 0:
                bd = 0.35 if c > pre_c else (-0.35 if c < pre_c else 0.0)
        else:
            bd = 0.6 if c > pre_c else (-0.6 if c < pre_c else 0.0)
        amts.append(max(0.0, amt_w))
        dirs.append(bd)
        pre_c = c

    cum_raw = []
    cum_amt = []
    r_acc = 0.0
    a_acc = 0.0
    for a, bd in zip(amts, dirs):
        r_acc += a * bd
        a_acc += a
        cum_raw.append(r_acc)
        cum_amt.append(a_acc)

    pk = pk_ratios or {}
    has_pk = all(k in pk for k in ("buy_big", "sell_big"))
    big_share = max(0.05, float(pk.get("buy_big", 0.0)) + float(pk.get("sell_big", 0.0))) if has_pk else 0.55
    raw_main = [v * big_share for v in cum_raw]

    q_amt_wan = (_fnum(q.get("amount")) or 0.0) / 1e4
    if q_amt_wan <= 0:
        q_amt_wan = cum_amt[-1] if cum_amt else 0.0

    if has_pk and q_amt_wan > 0 and len(raw_main) > 0:
        target_end = (float(pk["buy_big"]) - float(pk["sell_big"])) * q_amt_wan
        diff_end = target_end - raw_main[-1]
        tot_amt = cum_amt[-1]
        n = len(raw_main)
        main_wan = [
            round(raw_main[i] + diff_end * ((cum_amt[i] / tot_amt) if tot_amt > 0 else ((i + 1) / float(n))), 1)
            for i in range(n)
        ]
    else:
        main_wan = [round(v, 1) for v in raw_main]

    nz_amts = sorted([a for a in amts if a > 0])
    med_amt = nz_amts[len(nz_amts) // 2] if nz_amts else 0.0
    s_acc = 0.0
    super_wan = []
    for a, bd in zip(amts, dirs):
        if abs(bd) >= 0.5 and a >= med_amt * 1.5:
            s_acc += a * bd * big_share * 0.65
        super_wan.append(round(s_acc, 1))
    big_wan = [round(m - s, 1) for m, s in zip(main_wan, super_wan)]

    return {
        "available": True,
        "source": "tx_active_flow",
        "times": times,
        "main_wan": main_wan,
        "big_wan": big_wan,
        "super_wan": super_wan,
        "latest_main_wan": main_wan[-1],
        "peak_main_wan": max(main_wan),
    }


def _fetch_em_fflow(code):
    """抓取东财当日分钟级主力/大单/超大单资金流曲线（15秒缓存）"""
    code = str(code or "").strip()[:6]
    if not re.match(r"^\d{6}$", code):
        return {"available": False, "times": [], "main_wan": [], "big_wan": [], "super_wan": []}
    ck = f"fflow|{code}"
    cached = _mem_get(ck, 15)
    if cached is not None:
        return cached
    j = _em_get_json_retry(
        "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get",
        {"lmt": "0", "klt": "1", "secid": _em_secid(code), "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56"},
    )
    klines = ((j or {}).get("data") or {}).get("klines") or []
    if not klines:
        return {"available": False, "times": [], "main_wan": [], "big_wan": [], "super_wan": []}
    times, main_wan, big_wan, super_wan = [], [], [], []
    for row in klines:
        parts = str(row).split(",")
        if len(parts) < 6:
            continue
        t_str = parts[0].strip()
        times.append(t_str[11:16] if len(t_str) >= 16 else t_str[-5:])
        main_wan.append(round((_fnum(parts[1]) or 0.0) / 1e4, 1))
        big_wan.append(round((_fnum(parts[4]) or 0.0) / 1e4, 1))
        super_wan.append(round((_fnum(parts[5]) or 0.0) / 1e4, 1))
    if not times:
        return {"available": False, "times": [], "main_wan": [], "big_wan": [], "super_wan": []}
    res = {
        "available": True,
        "times": times,
        "main_wan": main_wan,
        "big_wan": big_wan,
        "super_wan": super_wan,
        "latest_main_wan": main_wan[-1],
        "peak_main_wan": max(main_wan),
    }
    return _mem_set(ck, res)


def _fetch_em_recent_ticks(code, large_wan=50.0, super_wan=100.0):
    """抓取东财最近100笔分笔成交，统计 ≥50万大单 / ≥100万超大单主动买卖方向（10秒缓存）"""
    code = str(code or "").strip()[:6]
    if not re.match(r"^\d{6}$", code):
        return {"available": False, "recent_orders": []}
    ck = f"ticks|{code}"
    cached = _mem_get(ck, 10)
    if cached is not None:
        return cached
    j = _em_get_json_retry(
        "https://push2.eastmoney.com/api/qt/stock/details/get",
        {"fields1": "f1,f2,f3,f4", "fields2": "f51,f52,f53,f54,f55", "pos": "-100", "secid": _em_secid(code)},
    )
    details = ((j or {}).get("data") or {}).get("details") or []
    if not details:
        tx_res = _fetch_tx_recent_ticks(code, large_wan=large_wan, super_wan=super_wan)
        return _mem_set(ck, tx_res) if tx_res.get("available") else tx_res
    big_buy_cnt = big_sell_cnt = super_buy_cnt = super_sell_cnt = 0
    big_buy_wan = big_sell_wan = 0.0
    orders = []
    for row in details:
        parts = str(row).split(",")
        if len(parts) < 5:
            continue
        t_str = parts[0].strip()
        px = _fnum(parts[1]) or 0.0
        lots = _fnum(parts[2]) or 0.0
        bs = parts[4].strip()
        amt_wan = round(px * lots * 100.0 / 1e4, 1)
        if amt_wan < large_wan:
            continue
        side = "buy" if bs == "2" else ("sell" if bs == "1" else "neutral")
        if side == "buy":
            big_buy_cnt += 1
            big_buy_wan += amt_wan
            if amt_wan >= super_wan:
                super_buy_cnt += 1
        elif side == "sell":
            big_sell_cnt += 1
            big_sell_wan += amt_wan
            if amt_wan >= super_wan:
                super_sell_cnt += 1
        orders.append({
            "time": t_str,
            "price": round(px, 2),
            "lots": int(lots),
            "amt_wan": amt_wan,
            "side": side,
            "is_super": bool(amt_wan >= super_wan),
        })
    res = {
        "available": True,
        "big_buy_cnt": big_buy_cnt,
        "big_buy_wan": round(big_buy_wan, 1),
        "big_sell_cnt": big_sell_cnt,
        "big_sell_wan": round(big_sell_wan, 1),
        "super_buy_cnt": super_buy_cnt,
        "super_sell_cnt": super_sell_cnt,
        "net_big_wan": round(big_buy_wan - big_sell_wan, 1),
        "recent_orders": orders[-12:][::-1],
    }
    return _mem_set(ck, res)


def _fetch_sina_min_bars(code, period_min, count=96):
    """获取新浪 1m / 5m 分钟K线（15秒缓存）"""
    sym = sina_sym(code)
    ck = f"sinamin|{sym}|{period_min}"
    cached = _mem_get(ck, 15)
    if cached is not None:
        return cached
    try:
        df = ak.stock_zh_a_hist_min_sina(symbol=sym, period=str(period_min))
    except Exception:
        return None
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in d.columns:
            d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["close"]).tail(count).reset_index(drop=True)
    return _mem_set(ck, d)


def _patch_and_build_kline(period, df_bars, live_quote=None, code=None):
    """将历史/分钟K线与最新实时行情拼接，并计算 MA5/MA10/VWAP 与昨日阳线中位防线"""
    if df_bars is None or len(df_bars) == 0:
        return {"empty": True, "period": period, "dates": [], "ohlc": [], "volumes": [], "prices": [], "vwap": [], "ma5": [], "ma10": []}, {}

    d = df_bars.copy().reset_index(drop=True)
    q = live_quote or {}
    q_px = _fnum(q.get("price"))
    q_dt = str(q.get("date") or "")

    if period == "1m":
        d["dstr"] = d["day"].astype(str).str.slice(0, 10)
        td = q_dt if (q_dt and (d["dstr"] == q_dt).any()) else d["dstr"].iloc[-1]
        day_d = d[d["dstr"] == td].copy().reset_index(drop=True)
        if q_px and q_dt and q_dt > str(td):
            # 若实盘已跨入新交易日但分钟线尚未更新，用开盘+最新价构建当日首根分时点
            o0 = _fnum(q.get("open")) or q_px
            t_cur = str(q.get("time") or "09:31")[:5]
            day_d = pd.DataFrame([
                {"day": f"{q_dt} 09:30:00", "open": o0, "high": o0, "low": o0, "close": o0, "volume": 0.0, "amount": 0.0},
                {"day": f"{q_dt} {t_cur}:00", "open": q_px, "high": _fnum(q.get("high")) or q_px, "low": _fnum(q.get("low")) or q_px, "close": q_px, "volume": float(q.get("vol") or 0), "amount": float(q.get("amount") or 0)},
            ])
        elif q_px and len(day_d) > 0:
            t_cur = str(q.get("time") or "")[:5]
            last_t = str(day_d["day"].iloc[-1])[11:16]
            if t_cur and t_cur > last_t and q_dt == td:
                day_d = pd.concat([day_d, pd.DataFrame([{
                    "day": f"{td} {t_cur}:00", "open": q_px, "high": q_px, "low": q_px,
                    "close": q_px, "volume": 0.0, "amount": 0.0,
                }])], ignore_index=True)
            else:
                day_d.loc[day_d.index[-1], "close"] = q_px
                day_d.loc[day_d.index[-1], "high"] = max(float(day_d["high"].iloc[-1]), q_px)
                day_d.loc[day_d.index[-1], "low"] = min(float(day_d["low"].iloc[-1]), q_px)
        cvol = day_d["volume"].cumsum().replace(0, np.nan)
        camt = (day_d["amount"] if "amount" in day_d.columns else day_d["close"] * day_d["volume"]).cumsum()
        vwap = (camt / cvol).fillna(day_d["close"])
        dates = [str(x)[11:16] for x in day_d["day"]]
        prices = [round(float(x), 2) for x in day_d["close"]]
        vols = [round(float(x or 0.0), 0) for x in day_d["volume"]]
        ref = {"pre_close": _fnum(q.get("pre_close"))}
        return {
            "empty": False, "period": "1m", "dates": dates,
            "prices": prices, "vwap": [round(float(x), 2) for x in vwap],
            "volumes": vols, "ohlc": [], "ma5": [], "ma10": [],
        }, ref

    if period == "5m":
        if q_px and q_dt:
            last_day_full = str(d["day"].iloc[-1])
            last_dstr = last_day_full[:10]
            if q_dt == last_dstr:
                i_last = d.index[-1]
                d.loc[i_last, "close"] = q_px
                d.loc[i_last, "high"] = max(float(d["high"].iloc[-1]), q_px)
                d.loc[i_last, "low"] = min(float(d["low"].iloc[-1]), q_px)
            elif q_dt > last_dstr:
                t_cur = str(q.get("time") or "09:35")[:5]
                o0 = _fnum(q.get("open")) or q_px
                d = pd.concat([d, pd.DataFrame([{
                    "day": f"{q_dt} {t_cur}:00", "open": o0,
                    "high": _fnum(q.get("high")) or max(o0, q_px),
                    "low": _fnum(q.get("low")) or min(o0, q_px),
                    "close": q_px, "volume": float(q.get("vol") or 0),
                }])], ignore_index=True)
        d = d.tail(90).reset_index(drop=True)
        ma5 = d["close"].rolling(5, min_periods=2).mean()
        dates = [str(x)[5:16] for x in d["day"]]
        ohlc = [[round(float(r["open"]), 2), round(float(r["close"]), 2), round(float(r["low"]), 2), round(float(r["high"]), 2)] for _, r in d.iterrows()]
        vols = [round(float(x or 0.0), 0) for x in d["volume"]]
        ref = {"pre_close": _fnum(q.get("pre_close"))}
        return {
            "empty": False, "period": "5m", "dates": dates,
            "ohlc": ohlc, "volumes": vols, "prices": [round(float(x), 2) for x in d["close"]],
            "vwap": [], "ma5": [None if pd.isna(v) else round(float(v), 2) for v in ma5], "ma10": [],
        }, ref

    # 1D 日K
    d = d.copy()
    if "date" not in d.columns and d.index.name == "date":
        d = d.reset_index()
    d["dstr"] = d["date"].astype(str).str.slice(0, 10)
    if q_px and q_dt:
        q_o = _fnum(q.get("open")) or q_px
        q_h = _fnum(q.get("high")) or max(q_o, q_px)
        q_l = _fnum(q.get("low")) or min(q_o, q_px)
        q_v = float(q.get("vol") or 0.0)
        if len(d) and d["dstr"].iloc[-1] == q_dt:
            i_last = d.index[-1]
            d.loc[i_last, "open"] = q_o
            d.loc[i_last, "close"] = q_px
            d.loc[i_last, "high"] = max(float(d["high"].iloc[-1]), q_h)
            d.loc[i_last, "low"] = min(float(d["low"].iloc[-1]), q_l)
            if q_v > 0:
                d.loc[i_last, "volume"] = q_v
        elif q_dt > d["dstr"].iloc[-1]:
            d = pd.concat([d, pd.DataFrame([{
                "dstr": q_dt, "open": q_o, "high": q_h, "low": q_l, "close": q_px, "volume": q_v,
            }])], ignore_index=True)
    d = d.tail(90).reset_index(drop=True)
    ma5 = d["close"].rolling(5, min_periods=2).mean()
    ma10 = d["close"].rolling(10, min_periods=3).mean()
    prev_mid = None
    if len(d) >= 2:
        p_o, p_c = float(d["open"].iloc[-2]), float(d["close"].iloc[-2])
        if p_c >= p_o:
            prev_mid = round((p_o + p_c) / 2.0, 2)
    ref = {
        "pre_close": _fnum(q.get("pre_close")) or (round(float(d["close"].iloc[-2]), 2) if len(d) >= 2 else None),
        "prev_mid": prev_mid,
        "ma5": None if pd.isna(ma5.iloc[-1]) else round(float(ma5.iloc[-1]), 2),
    }
    return {
        "empty": False, "period": "1D", "dates": d["dstr"].tolist(),
        "ohlc": [[round(float(r["open"]), 2), round(float(r["close"]), 2), round(float(r["low"]), 2), round(float(r["high"]), 2)] for _, r in d.iterrows()],
        "volumes": [round(float(x or 0.0), 0) for x in d["volume"]],
        "prices": [round(float(x), 2) for x in d["close"]],
        "vwap": [],
        "ma5": [None if pd.isna(v) else round(float(v), 2) for v in ma5],
        "ma10": [None if pd.isna(v) else round(float(v), 2) for v in ma10],
    }, ref


def detect_rt_anomalies(k1m, fflow, ticks, live_quote=None, ref_levels=None):
    """识别 1~1.5分钟 ±2% 急拉急砸、≥50万大单连续扫货/砸盘、资金顶背离与VWAP承接"""
    anomalies = []
    q = live_quote or {}
    refs = ref_levels or {}
    now_t = str(q.get("time") or dt.datetime.now().strftime("%H:%M:%S"))[:8]
    px = _fnum(q.get("price"))

    # 1. 1~1.5 分钟短时 ±2% 急拉 / 急砸
    prices = (k1m or {}).get("prices") or []
    vwaps = (k1m or {}).get("vwap") or []
    times_1m = (k1m or {}).get("dates") or []
    if len(prices) >= 2:
        cur_p = float(prices[-1])
        m1 = (cur_p / float(prices[-2]) - 1.0) * 100.0 if float(prices[-2]) > 0 else 0.0
        m15 = (cur_p / float(prices[-3]) - 1.0) * 100.0 if len(prices) >= 3 and float(prices[-3]) > 0 else m1
        best_move = m1 if abs(m1) >= abs(m15) else m15
        t_lbl = times_1m[-1] if times_1m else now_t[:5]
        if best_move >= 2.0:
            anomalies.append({
                "level": "buy", "kind": "rapid_surge", "time": t_lbl,
                "title": "⚡ 1~1.5分急拉点火",
                "detail": f"短时快速拉升 {best_move:+.2f}%（现价 {cur_p:.2f}）",
            })
        elif best_move <= -2.0:
            anomalies.append({
                "level": "sell", "kind": "rapid_drop", "time": t_lbl,
                "title": "🚨 1~1.5分放量急砸",
                "detail": f"短时快速下砸 {best_move:+.2f}%（现价 {cur_p:.2f}）",
            })

    # 2. 急跌收回分时 VWAP 均价线
    if len(prices) >= 5 and len(vwaps) == len(prices):
        dipped = any(float(prices[j]) < float(vwaps[j]) * 0.996 for j in range(-5, -1))
        if dipped and float(prices[-1]) >= float(vwaps[-1]) * 1.001:
            anomalies.append({
                "level": "buy", "kind": "vwap_reclaim", "time": times_1m[-1] if times_1m else now_t[:5],
                "title": "🛡 急跌收回分时均线",
                "detail": f"现价 {prices[-1]:.2f} 重新站回 VWAP {vwaps[-1]:.2f} 上方",
            })

    # 3. ≥50万大单 / ≥100万超大单连续扫货或砸盘
    tk = ticks or {}
    if tk.get("available"):
        bb_cnt, bs_cnt = int(tk.get("big_buy_cnt") or 0), int(tk.get("big_sell_cnt") or 0)
        net_w = float(tk.get("net_big_wan") or 0.0)
        if bb_cnt >= 3 and net_w >= 150.0:
            anomalies.append({
                "level": "buy", "kind": "big_sweep", "time": now_t[:5],
                "title": "💰 大单连续主动扫货",
                "detail": f"近100笔现 {bb_cnt} 笔≥50万买单（超大单 {tk.get('super_buy_cnt', 0)} 笔），净扫 +{net_w:.0f} 万",
            })
        elif bs_cnt >= 3 and net_w <= -150.0:
            anomalies.append({
                "level": "sell", "kind": "big_dump", "time": now_t[:5],
                "title": "🔴 大单连续主动砸盘",
                "detail": f"近100笔现 {bs_cnt} 笔≥50万卖单（超大单 {tk.get('super_sell_cnt', 0)} 笔），净流出 {net_w:.0f} 万",
            })

    # 4. 资金顶背离诱多（价格新高附近，主力净流入却从峰值大幅回落）
    ff = fflow or {}
    hi_px = _fnum(q.get("high"))
    q_pct = _fnum(q.get("pct")) or 0.0
    if ff.get("available") and px and hi_px and hi_px > 0:
        peak_m = float(ff.get("peak_main_wan") or 0.0)
        cur_m = float(ff.get("latest_main_wan") or 0.0)
        if px >= hi_px * 0.992 and q_pct >= 2.0 and peak_m >= 300.0 and cur_m < peak_m * 0.55:
            anomalies.append({
                "level": "sell", "kind": "fflow_div", "time": now_t[:5],
                "title": "⚠ 量价资金顶背离",
                "detail": f"股价临近高点({hi_px})但主力净流入自峰值 {peak_m:.0f}万 回落至 {cur_m:.0f}万",
            })

    # 5. 关键防线跌破 & 涨停封单偏薄
    prev_mid = _fnum(refs.get("prev_mid"))
    if prev_mid and px and px < prev_mid * 0.995 and q_pct < 0:
        anomalies.append({
            "level": "sell", "kind": "break_mid", "time": now_t[:5],
            "title": "🔴 跌破昨日阳线中位",
            "detail": f"现价 {px:.2f} 低于昨日阳线中位 {prev_mid:.2f}",
        })
    if q.get("is_zt"):
        bids = (q.get("five") or {}).get("bids") or []
        if bids and int(bids[0].get("vol") or 0) < 1000:
            anomalies.append({
                "level": "warn", "kind": "zt_thin", "time": now_t[:5],
                "title": "⚠ 涨停买一封单偏薄",
                "detail": f"当前买一封单仅 {bids[0].get('vol')} 手，留意炸板分歧",
            })
    return anomalies


def rt_kline_and_flow(code, period="5m", live_quote=None):
    """「买入决策」实时K线(1m分时/5m/日K) + 东财实时资金流 + 大单流水 + 盘中异动"""
    code = str(code or "").strip()
    mkt = detect_market(code)
    if not mkt:
        return {"error": "代码格式应为 6位A股 或 5位港股"}
    if period not in ("1m", "5m", "1D"):
        period = "5m"

    if mkt == "HK":
        bars_df = None
        if period == "1D":
            ck = f"hkday|{code}"
            bars_df = _mem_get(ck, 180)
            if bars_df is None:
                try:
                    raw = ak.stock_hk_hist_sina(symbol=code, period="daily", adjust="qfq")
                    if raw is not None and len(raw):
                        bars_df = raw.tail(100).copy()
                        _mem_set(ck, bars_df)
                except Exception:
                    bars_df = None
        else:
            p_num = "1" if period == "1m" else "5"
            ck = f"hkmin|{code}|{p_num}"
            bars_df = _mem_get(ck, 20)
            if bars_df is None:
                try:
                    raw = ak.stock_hk_hist_min_em(symbol=code, period=p_num, adjust="qfq")
                    if raw is not None and len(raw):
                        bars_df = raw.rename(columns={"时间": "day", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"}).tail(120)
                        _mem_set(ck, bars_df)
                except Exception:
                    bars_df = None
        kline, ref = _patch_and_build_kline(period, bars_df, live_quote=live_quote, code=code)
        anomalies = detect_rt_anomalies(kline if period == "1m" else None, None, None, live_quote=live_quote, ref_levels=ref)
        return {
            "code": code, "market": "HK", "period": period, "kline": kline,
            "fflow": {"available": False, "times": [], "main_wan": []},
            "ticks": {"available": False, "recent_orders": []},
            "ref_levels": ref, "anomalies": anomalies,
            "fetched_at": dt.datetime.now().strftime("%H:%M:%S"),
        }

    def _get_daily_df():
        ck = f"aday_rt|{code}"
        c = _mem_get(ck, 240)
        if c is not None:
            return c
        end_s = dt.date.today().strftime("%Y%m%d")
        start_s = (dt.date.today() - dt.timedelta(days=180)).strftime("%Y%m%d")
        try:
            df = ak.stock_zh_a_hist_sina(symbol=sina_sym(code), start_date=start_s, end_date=end_s, adjust="qfq")
            if df is not None and len(df):
                df = df.tail(100).copy()
                return _mem_set(ck, df)
        except Exception:
            pass
        return None

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_1m = ex.submit(_fetch_sina_min_bars, code, 1, 260)
        f_per = ex.submit(_fetch_sina_min_bars, code, 5, 110) if period == "5m" else (ex.submit(_get_daily_df) if period == "1D" else None)
        f_day = ex.submit(_get_daily_df) if period != "1D" else None
        f_ff = ex.submit(_fetch_em_fflow, code)
        f_tk = ex.submit(_fetch_em_recent_ticks, code)
        f_pk = ex.submit(_fetch_tx_pk_ratios, code)

        df_1m = f_1m.result()
        df_per = df_1m if period == "1m" else f_per.result()
        df_day = df_per if period == "1D" else f_day.result()
        fflow = f_ff.result()
        ticks = f_tk.result()
        pk_ratios = f_pk.result()

    if (not fflow.get("available")) and (df_1m is not None) and (len(df_1m) > 0):
        fflow = _build_active_fflow_from_1m(df_1m, pk_ratios=pk_ratios, live_quote=live_quote)

    kline, ref = _patch_and_build_kline(period, df_per, live_quote=live_quote, code=code)
    k1m, _ = (kline, ref) if period == "1m" else _patch_and_build_kline("1m", df_1m, live_quote=live_quote, code=code)
    if period != "1D" and df_day is not None and len(df_day) >= 2:
        _, ref_d = _patch_and_build_kline("1D", df_day, live_quote=live_quote, code=code)
        ref["prev_mid"] = ref_d.get("prev_mid")
        ref["ma5_1d"] = ref_d.get("ma5")

    anomalies = detect_rt_anomalies(k1m, fflow, ticks, live_quote=live_quote, ref_levels=ref)
    return {
        "code": code,
        "market": "A",
        "period": period,
        "kline": kline,
        "fflow": fflow,
        "ticks": ticks,
        "ref_levels": ref,
        "anomalies": anomalies,
        "fetched_at": dt.datetime.now().strftime("%H:%M:%S"),
    }
