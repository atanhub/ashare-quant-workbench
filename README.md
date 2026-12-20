# A-Share Quant Workbench（热度验证与上证多周期工作台）

面向 A 股实盘复盘与交易纪律控制的本地量化分析工作台，打通 **「看大盘定仓位 → 选主线筛核心 → 验买点控风险 → 历史回测校准」** 全链路。

> **免责声明**：本项目仅作个人量化研究、指标验证与技术复盘工具使用，所有信号与回测统计结果均不构成任何投资建议。

---

## 核心功能模块

1. **📈 上证多周期裁判台（SSE Multi-Timeframe Analyzer）**
   - 同步计算 `1M / 1W / 1D / 120m / 60m / 30m / 15m / 5m` 8 个周期的双参数 MACD（稳定版 `12,26,9` × 灵敏版 `6,13,5`）、布林带（含斜率与带宽分位）、绿柱单底背离、快慢线双底背离、顶背离与高低肩 M 顶。
   - **顶部大盘裁判卡 & 反转进度**：区分「超跌小反弹」与「周线大反转」，配合全市场 **5 档情绪温度计**（两市成交额增减、涨跌停、炸板率、昨涨停溢价、最高连板）输出 **箱体震荡每日买卖与仓位上限（`min(技术, 情绪)`）**。
   - **每日 16:00 自动盘后解构**：交易日收盘后自动存档 5 板块技术解构报告（支持 OpenAI 兼容大模型接口或零配置本地规则引擎兜底）。

2. **📡 选股雷达（Theme & Regime Radar）**
   - 融合大盘 7 档宏观状态机与「量化电风扇 / 断板 A 杀反馈」，将市场题材按 **「D1 观察池 → D2/D3 分歧承接 → 👑 已确认主线」** 三层漏斗过滤，定位领涨与容量中军。

3. **🔥 买入决策（Entry Verification Cockpit）**
   - 支持 A 股及港股个股全市场查询、实时分时、多概念热度与分歧买点核验，同步显示大盘多周期双门禁约束。

4. **🔬 历史回测与参数校准（Backtest & Calibration）**
   - 直接复用实时规则引擎对 6 项核心技术因子进行独立历史统计检验（含 `<15` 次小样本警示）、3×4 双 MACD 样本内外参数高原网格，以及牛/熊/震荡三工况净值与回撤拆解。

---

## 界面预览

### 1. 上证多周期裁判台（反转预警 + 情绪温度计 + 每日买卖建议）
![上证多周期裁判台](docs/screenshots/01_sse_referee.png)

### 2. 8 周期全景状态与交互 K 线 / 双参数 MACD
![8周期矩阵与K线双MACD](docs/screenshots/02_sse_kline.png)

### 3. 选股雷达（宏观状态机 + 电风扇识别 + 主线漏斗）
![选股雷达](docs/screenshots/03_radar.png)

### 4. 个股买入决策驾驶舱（A/H 全市场检索 + 分歧买点）
![买入决策](docs/screenshots/04_decision.png)

### 5. 历史量化回测与双 MACD 参数高原校准
![历史回测与参数校准](docs/screenshots/05_backtest.png)

---

## 快速启动

### 1. 准备环境

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows（PowerShell）等价操作：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 启动工作台

Linux / macOS：

```bash
./start_workbench.sh
```

Windows（PowerShell）：

```powershell
.\.venv\Scripts\python.exe app.py
```

Windows 也可以直接**双击 `start_workbench.bat`**（或在命令行运行 `start_workbench.bat`）：脚本会自动切到项目目录、检查 `.venv` 是否存在、以 UTF-8 编码启动 `app.py`；缺虚拟环境时会提示先执行哪两条安装命令。

启动后在浏览器访问：`http://127.0.0.1:8765`（只监听本机）。终端看到 `工作台已启动: http://127.0.0.1:8765` 即成功；首次运行会自动创建 `data/` 目录（缓存、运行记录、笔记），已被 `.gitignore` 忽略。

> 大模型 API Key 与 Webhook 推送配置可在页面「⚙ 参数与 API 设置」中填写，配置保存在本地 `data/sse_mtf.db`（默认已被 `.gitignore` 忽略，不会泄露到仓库）。

---

## 5 分钟上手流程

页面顶部有四个标签页，对应一条完整的复盘链路：

| 步骤 | 标签页 | 做什么 |
|---|---|---|
| 1 | 📈 上证多周期 | 先看「大盘裁判卡 + 情绪温度计 + 每日仓位上限」，决定今天能不能买、最多几成仓 |
| 2 | 📡 选股雷达 | 从主线板块漏斗里筛核心标的；把候选加入「核心观察池」，异动会实时打信号 |
| 3 | 🔥 买入决策 | 在搜索框输入**代码 / 中文名 / 拼音首字母**（如 `688981`、`寒武纪`、`hwj`、`腾讯`）→ 选概念 → 「开始验证」→ 看买点决策驾驶舱（四维度、一票否决、三种买点模式、失效位、历史分歧日回放） |
| 4 | 🔬 历史回测 | 复用同一套规则引擎做 6 因子统计检验、双 MACD 参数高原与波段回测，校准参数 |
| 辅助 | 🕘 历史记录 / 我的笔记 | 每次「开始验证」的结果会存档到 `data/runs/`，可回看；右侧可写交易笔记 |

> 没有盘中实时数据时也能用：决策驾驶舱会退回到「验证日」的静态快照；开盘后每 5 秒自动用实时行情重算。

---

## 核心机制速览

**数据来源**：全部是免费公开行情接口——主体是 [akshare](https://github.com/akfamily/akshare) 封装（新浪：日线/分钟线/指数/交易日历；东方财富：涨停池/龙虎榜/融资融券/资金流/人气榜；同花顺：概念板块；巨潮：互动易；上交所：期权风险指标），少量代码直连（腾讯实时快照与分笔、新浪港股实时、东财资金流与搜索）。结果落盘在 `data/` 做缓存。

**买点决策（`engine.compute_buy_signals`）**：

```text
开始验证 → engine.analyze()
   ├─ 日线/概念板块/同行/龙虎榜/融资/分时/涨停池/情绪 → 生成 signal_ctx（静态快照）
   ├─ 历史每个分歧日截断上下文 → replay_frames（无未来函数回放样本）
   └─ compute_buy_signals(signal_ctx, sse_gate) → 首次决策

盘中每 5 秒 /api/realtime/<code> → /api/decision
   └─ compute_buy_signals(signal_ctx, live, params, sse_gate) → 刷新驾驶舱
        ├─ 四维度体检：情绪&上证联动 / 位置与换手 / 板块角色 / 盘中承接
        ├─ 一票否决（命中即 🔴 禁止买入）
        ├─ 三种买点模式：赚钱效应接力·弱转强 / 强庄·核心趋势低吸 / 核心独立反包·确认
        │     每模式 = 核心条件全过 + 加分条件 + 失效位(止损空间 ≤ max_stop_pct)
        └─ 总评：🟢 强买点 / 🔵 轻仓试错 / 🟡 观望 / 🔴 一票否决
```

- 决策是**纯规则引擎**（if-then 阈值），不是机器学习；同一套函数既算实时信号，也算 `evaluate_replay` 的历史回放，所以规则改动能立刻用历史样本自查。
- 可调参数（驾驶舱右上角「⚙ 参数设置」）：`max_stop_pct`（最大止损，默认 10%，20cm/港股 15%）、`high_run_pct`（高位阈值，默认 45%/70%）、`res_pct`（共振阈值，默认 50%）、`dt_red`（跌停红灯家数，默认 20）、`allow_high_div`（是否允许第 3 次以上高位分歧）。

---

## 新手读代码顺序

```text
app.py
  └─ 路由：/api/search、/api/concepts、/api/run → /api/job、/api/decision、/api/realtime、/api/radar/*
static/index.html
  └─ 渲染链：render(R) → renderDecision → recomputeDecision（每 5 秒）/ renderRealtime
static/radar.js
  └─ 选股雷达前端：宏观概览、主线筛选、观察池监控、闭环安检卡
engine.py
  ├─ search_stocks / resolve_stock     代码/名称/拼音搜索
  ├─ analyze()                         数据拉取 → s1~s5 体检 → signal_ctx + replay_frames
  ├─ compute_buy_signals()             买点决策核心（本文件第 ~941 行起）
  ├─ evaluate_replay()                 历史分歧日回放检验
  └─ rt_kline_and_flow / detect_rt_anomalies   实时资金流与异动
radar.py
  └─ 宏观状态机、电风扇识别、主线漏斗、观察池与异动监控
sse_mtf/
  ├─ rules_engine.py                   8 周期指标诊断、反转进度、情绪温度、每日仓位上限
  ├─ blueprint.py                      /api/sse/* 路由
  ├─ report_service.py                 16:00 盘后报告（大模型可选 + 本地规则兜底）
  └─ backtest/                         6 因子统计检验、参数高原网格、波段回测
```

读代码建议路线：**先看 `app.py` 路由找接口 → 再看 `static/index.html` 的 `render()` 看页面吃哪些字段 → 然后读 `engine.analyze()` 看字段是怎么算出来的 → 最后读 `compute_buy_signals()`**。别一上来读 `radar.py`（结构最复杂）。

---

## 常见问题与排障

| 现象 | 原因 / 处理 |
|---|---|
| `AttributeError: module 'akshare' has no attribute 'stock_zh_a_daily'` 之类 | akshare 1.20.46 起批量改名（如 `stock_zh_a_daily→stock_zh_a_hist_sina`、`stock_zh_a_hist→stock_zh_a_hist_em`）。本项目已适配，升级 `pip install -U "akshare>=1.20.46"` 即可 |
| 终端 `'gbk' codec can't encode character '\u2713'` | Windows 控制台默认 GBK 无法输出 ✓/🟢 等字符；`app.py`、`check_heat.py` 已对 stdout/stderr 做 `reconfigure(errors="replace")` 兜底，并统一文件读写为 UTF-8 |
| 搜索框输中文名没反应 | 已修复：`engine.search_stocks()` 改用 `https://search-codetable.eastmoney.com/codetable/search/web`（旧的 `searchapi` HTTPS 会返回 JSONP/错内容）。若仍为空，检查网络能否访问 `search-codetable.eastmoney.com` |
| 改了 `engine.py` / `app.py` 后没生效 | Flask 不是热重载（`debug=False`），重启 `app.py`；静态文件（`static/`）按 `no-cache` 返回，浏览器 F5 即可 |
| 数据看起来是旧缓存 | 删除对应缓存文件，或在「更多选项」勾选「忽略缓存」再运行；缓存位置：`data/cache/`、`data/radar_cache/`、`data/sse_mtf_csv/`、`data/sse_mtf.db` |
| 想清空某次运行记录 | 删除 `data/runs/` 下对应 JSON；历史记录接口最多读取最近 50 条 |
| 端口 8765 被占用 | 查占用：`Get-NetTCPConnection -LocalPort 8765`（Windows）；或设环境变量 `WORKBENCH_PORT` 换端口（`app.py` 同时读取 `WORKBENCH_HOST`） |

---

## 目录结构

```text
.
├── app.py                   # Flask 主服务入口（页面 + /api/* 路由 + 任务线程）
├── engine.py                # 个股行情/概念/买点决策引擎（analyze、compute_buy_signals、回放）
├── radar.py                 # 大盘状态机、电风扇识别与主线筛选雷达、观察池监控
├── check_heat.py            # 个股热度可验证检查 CLI 脚本（输出 Markdown 报告）
├── sse_mtf/                 # 上证多周期裁判台、16:00 调度与历史回测模块
│   ├── rules_engine.py      # 8 周期指标诊断、反转进度、情绪温度与震荡决策
│   ├── blueprint.py         # /api/sse/* 路由层
│   ├── scheduler.py         # 交易日 16:00 自动复盘调度与补跑
│   ├── report_service.py    # 盘后解构报告（OpenAI 兼容接口 / 本地规则兜底）
│   └── backtest/            # 6 因子统计检验、参数高原网格与波段回测
├── static/                  # 前端单页界面（index.html + radar.js + ECharts）
├── docs/screenshots/        # README 界面截图
├── data/                    # 运行时数据（缓存/运行记录/笔记/sqlite，已忽略）
├── requirements.txt         # Python 依赖清单
├── CHANGELOG.md             # 改动记录
├── start_workbench.sh       # 一键启动脚本（Linux/macOS）
└── start_workbench.bat      # 一键启动脚本（Windows，双击即可）
```

---

## 运行单元测试

Linux / macOS：

```bash
.venv/bin/python -m unittest sse_mtf.tests.test_sse_mtf sse_mtf.tests.test_backtest -v
```

Windows（PowerShell）：

```powershell
.\.venv\Scripts\python.exe -m unittest sse_mtf.tests.test_sse_mtf sse_mtf.tests.test_backtest sse_mtf.tests.test_decision_engine sse_mtf.tests.test_rt_kline_flow -v
```
