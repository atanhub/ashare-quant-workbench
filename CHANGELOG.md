# Changelog

本项目所有值得记录的改动都写在这里。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [未发布] - 2026-12-20

### 新增
- **登录页与全站登录鉴权（Flask 适配）**
  - 新增 `wb_auth.py`、`wb_captcha.py`：账号存 SQLite（`data/auth.db`，PBKDF2-HMAC-SHA256 60 万次迭代）、随机会话 token 哈希落库、CSRF token、账号/IP 失败锁定（5 次 / 15 分钟）、失败 2 次后要求 4 位数字图形验证码（纯标准库生成 PNG，无 Pillow 依赖）、登录审计日志。
  - `app.py` 通过 `before_request` 统一拦截：未登录页面请求 302 跳 `/login.html?next=...`，`/api/*` 返回 401 JSON；所有 POST/PUT/PATCH/DELETE 校验 `X-CSRF-Token`（不匹配 403）；新增 `/api/auth/{config,captcha,me,login,logout,change-password}` 与 `/login.html`、`/auth.js` 路由。
  - 新增 `static/login.html`（深色卡片登录页，支持保持登录 30 天、验证码点击刷新、锁定时倒计时）与 `static/auth.js`（自动给同源写请求带 CSRF、401 自动跳登录、右下角账号浮钮「修改密码 / 退出登录」），`index.html` 引入 `auth.js`。
  - 环境变量：`WB_ADMIN_USER`（默认 `atan`）、`WB_ADMIN_PASSWORD`（仅在库中无任何账号时用于创建首个管理员，之后改密以库为准）、`WB_COOKIE_SECURE`（HTTPS 部署置 1）、`WB_CAPTCHA_MODE`（`always/fail/off`，默认 `fail`）、`WB_AUTH_DB`（自定义账号库路径）。
  - 未配置 `WB_ADMIN_PASSWORD` 且库里没有账号时（本地直接运行）不启用鉴权，保持开箱即用。
- **多用户管理（管理员）**
  - 账号库本身支持多用户（`role`: `admin` / `user`，`status`: `active` / `disabled`），现补齐管理入口：
  - Web：右下角账号菜单新增「用户管理」（仅 `admin` 可见）——查看用户列表、新增用户（用户名/显示名/初始密码/角色）、重置密码（吊销该用户全部会话）、停用/启用、删除；保护规则：不能停用/删除最后一个可用管理员、不能操作当前登录账号。
  - 新接口：`GET/POST /api/auth/users`、`POST /api/auth/users/<id>/reset-password`、`POST /api/auth/users/<id>/status`、`DELETE /api/auth/users/<id>`（均需管理员角色，写请求校验 CSRF；普通用户访问返回 403）。
  - CLI：新增 `manage_users.py`（`list / add / reset / disable / enable / delete`），服务器上不进页面也能加人、改密、停用。
- **多用户个人数据隔离 + 账号 UI 跟随主题**
  - 个人数据按用户隔离存放于 `data/users/<uid>/`：`runs/`（验证历史与回放文件）、`notes/`（个股笔记）、`watchlist.json`（核心观察池）；接口层全部按当前登录用户取目录/文件，互相不可见、不可越权读取（`/api/history/<fn>`、`/api/decision` 的 `file` 只能读自己的；后台任务 `JOBS`/`RADAR_JOBS` 增加 `uid` 归属校验，猜 job id 也取不到别人的结果）。
  - `radar.watchlist_load/save/add/remove` 与 `monitor_watchlist` 增加可选 `watch_file` 参数，未传时仍用原全局文件（兼容本地不开登录模式）。
  - 启用登录后首次启动自动把 `data/` 根下原有的历史验证、笔记、观察池迁移到首个管理员目录（写 `data/.users_migrated` 标记，仅一次）；管理员首次打开观察池也会继承旧 `data/watchlist.json`。
  - 多用户共享的资源保持共享：行情/题材/雷达缓存、`sse_mtf` 的报告与回测数据集、定时任务、账号库本身。
  - 右下角账号浮钮与「用户管理」弹窗改用工作台 CSS 变量（`--panel/--panel2/--line/--txt/--dim/--acc/--hover/--shadow/--mask/--ok-*/--bad-*/--orange-*/--warn-*`），夜间/日间主题自动对应；同时修正提示条、状态列与按钮配色。
- **日间（浅色）主题 + 一键切换**
  - 顶栏「🕘 历史记录」旁新增主题按钮 `#btnTheme`（夜间显示「☀️ 日间」，日间显示「🌙 夜间」）；点击切换后写入 `localStorage.heat_theme` 并刷新页面，`<head>` 内联脚本在样式生效前读取并设置 `html[data-theme="light"]`，刷新不闪屏、跨标签页保持。
  - 原 `:root` 单色深色调色板扩充为**语义变量**（`--hover / --line-strong / --link / --ok-* / --bad-* / --warn-* / --orange-* / --info-* / --cyan-* / --purple-* / --shadow* / --mask / --c-grid / --c-axis / --c-tip-*` 等），并新增 `html[data-theme="light"]` 整套浅色覆盖（浅灰底 `#eef1f6`、白卡片、深字 `#1c2733`、加深的涨跌/强调色）。
  - `static/index.html` 内联样式、`radar.css`、`sse_mtf.css` 中约 200 处硬编码深色 hex 全部替换为语义变量（仅保留少量需要固定黑/白的强调文字色）。
  - ECharts 图表改为运行时取色：新增全局 `TC()`（读取 `getComputedStyle` 的 CSS 变量），`index.html` 内联脚本、`sse_mtf.js`、`sse_backtest.js` 中的坐标轴/网格/tooltip/线色全部改为 `TC().*`，切换主题后刷新即以新配色重建图表。
  - 实测：无头 Edge 下夜间默认 → 切日间 → 刷新保持 → 切回夜间全流程通过；日间下完成一次「开始验证」并渲染 3 张 ECharts 图，控制台零报错。

### 修复
- **雷达闭环安检卡片收起后无法再次打开**（买入决策页点「开始验证」后的 `#radarLoopBox`）
  - 原逻辑点「✕ 收起」直接 `activeLoop = null; renderLoopBox()` 清空卡片，且上下文只存内存，唯一入口是回到「选股雷达」重新点「去决策」；在代码框查概念或选中别的股票历史结果时也会被永久清掉，刷新页面即丢失。
  - 收起改为**折叠为细条**：保留「🔗 雷达闭环安检：名称(代码) · 已收起」+「展开安检 ▾ / ← 回选股雷达 / ✕ 移除」。
  - 控制条新增常驻按钮 **「🔗 闭环安检 ▸/▾」**（`#btnLoopToggle`），随时一键展开/收起。
  - 上下文与收起状态写入 `localStorage`（键 `heat_loop_ctx_v1`），刷新页面自动恢复；只有点「✕ 移除」才真正清除。
  - 切股（点「查概念」或渲染其他股票结果）时只自动折叠，不再删除；从雷达跳转「去决策」时重置为展开态。
- **akshare 1.20.46+ 接口更名适配**（旧接口被移除会直接抛错）
  - `stock_zh_a_daily` → `stock_zh_a_hist_sina`
  - `stock_zh_a_hist` → `stock_zh_a_hist_em`
  - `stock_zh_index_daily` / `stock_hk_index_daily_sina` → `index_zh_daily_sina` / `index_hk_daily_sina`
  - `stock_zh_a_minute` → `stock_zh_a_hist_min_sina`
  - `stock_hk_daily` → `stock_hk_hist_sina`（补 `period="daily"` 参数）
  - `bond_zh_us_rate` → `bond_zh_us_yield_em`
  - `tool_trade_date_hist_sina` → `calendar_trade_date_hist_sina`
  - `stock_individual_fund_flow` → `stock_fund_flow_individual_hist_em`（参数 `stock` → `symbol`）
  - 涉及 `engine.py`、`radar.py`、`check_heat.py`、`sse_mtf/data_feed.py`、`sse_mtf/backtest/data_loader.py`。
- **Windows GBK 控制台编码崩溃**
  - 报错 `'gbk' codec can't encode character '\u2713'`：`app.py`、`check_heat.py` 对 `sys.stdout/stderr` 执行 `reconfigure(errors="replace")` 兜底。
  - `app.py`、`engine.py`、`check_heat.py` 中所有 `open()` 读写 JSON / Markdown 统一显式 `encoding="utf-8"`，避免中文报告与缓存文件在 Windows 默认 GBK 下乱码或写入失败。
- **搜索框名称/拼音联想全部失效（只认 6 位代码）**
  - 根因：`engine.search_stocks()` 请求 `https://searchapi.eastmoney.com/api/suggest/get`，该地址 HTTPS 返回 JSONP 包裹（`jQuery...({...})`）且内容是 `passportWeb` 用户结果而非证券码表，`r.json()` 抛错被吞 → `/api/search` 恒返回 `[]`；手输代码能通只是因为 6 位数字被 `detect_market()` 直接放行。
  - 修复：主源改为 `https://search-codetable.eastmoney.com/codetable/search/web`（干净 JSON，支持中文名/代码/拼音首字母/A股/港股/北交所），保留 HTTP 版旧接口作备用并兼容去 JSONP；搜索结果加 10 分钟内存缓存。
  - `resolve_stock()` 增加拼音全匹配（`hwj`→寒武纪）与名称前缀匹配优先级。
  - 前端搜索框：支持 ↑/↓ 方向键选下拉项、Enter 选中、Esc 关闭；下拉项显示拼音；中文输入法选词回车不误触发；输入变化后丢弃过期响应。
  - 雷达页「加入观察池」输入框复用同一 `/api/search`，同步恢复名称联想。

### 文档
- README 补充：Windows 启动步骤、5 分钟上手流程（四个标签页链路）、核心机制速览（数据源 + 买点决策流程图 + 可调参数）、新手读代码顺序、常见问题与排障、完整目录结构、Windows 单元测试命令（4 个测试文件 21 项全部通过）。

### 变更
- `app.py` 末尾监听地址/端口支持通过环境变量 `WORKBENCH_HOST`/`WORKBENCH_PORT` 配置（默认 `127.0.0.1:8765`）。
- `requirements.txt`：`akshare>=1.16.0` → `akshare>=1.20.46`，新增 `beautifulsoup4>=4.12.0`。

### 工程配置
- `.gitignore` 新增 IDE/编辑器忽略项：`.idea/`、`.vscode/`、`*.iml`、`*.swp`、`*~`（并将已误暂存的 `.idea/` 从索引移除，本地文件保留）。
- 新增 `start_workbench.bat`：Windows 一键启动脚本（切到脚本目录、检查 `.venv`、强制 UTF-8 输出后运行 `app.py`；缺虚拟环境时给出安装命令提示）。README 的 Windows 启动说明同步指向该脚本。

### 文件清单
- `app.py`、`engine.py`、`radar.py`、`check_heat.py`
- `sse_mtf/data_feed.py`、`sse_mtf/backtest/data_loader.py`
- `static/radar.js`、`static/index.html`、`static/radar.css`、`static/sse_mtf.css`、`static/sse_mtf.js`、`static/sse_backtest.js`
- `deploy/ashare-workbench.service`、`deploy/nginx-workbench.conf`
- `README.md`、`requirements.txt`、`.gitignore`、`CHANGELOG.md`

## [bdcb434] - 更早
- `feat: upgrade incremental capital radar, resonance attribution, microcap card and decision engine`
- `85fe739` `docs: add workbench UI screenshots to README`
- `46e9b6d` `feat: initial release of A-Share Quant Workbench`