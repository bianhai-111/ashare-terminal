# ⚡ ASHARE QUANT OS (`ashare-terminal v0.4.1`) — 开源未来感 A 股量化投研工作台

> [!CAUTION]
> **重要免责声明（使用前必读）**：本项目仅为**非盈利、开源免费的数据可视化与量化回测教学技术框架**，作者不搭建服务器、不托管数据、不提供任何投资咨询服务；**用户须自行在本地搭建运行并独立承担一切风险**。本工具**绝不预测涨跌，绝不构成任何证券买卖或投资建议**；MIT 开源协议仅覆盖程序代码，所有公开行情与财报数据版权均归原提供方所有。完整条款请阅读 [DISCLAIMER.md](DISCLAIMER.md)。

> **¥0 硬件/软件/API 费 · 国内直连零外部 CDN · 策略照妖镜 + 批量自选排雷 + 每日盘后免费自动推送 + 3D 资金城 Web & 复古黑金 TUI 双模 · MIT 免费开源**
>
> 对标 Hyperliquid / TradingView Pro / Bloomberg NextGen 暗黑未来感工作台，完整实现华尔街彭博 7 大指令（`WEI` / `GP` / `BT` / `FA` / `DES` / `CN` / `ECO`），并针对 A 股真实交易制度深度重构：**策略防画饼照妖镜首页 + 最多 20 只自选股并发批量排雷对比总表 + 每日盘后零服务器自动推送（飞书/企微/钉钉/Telegram + GitHub Actions）+ 5,300+ 全市场中文/拼音模糊搜索 + 3D 资金城交互全景 + 2x Retina 交互矢量 K 线 + 8 维客观财报排雷雷达 + 零依赖标准 MCP Server（订阅制 AI Agent 免 API 费直连）**。

---

## 📸 Web 量化工作台实机预览（`--web` · `v0.4.1` 真实公开数据直出）

| 🛡️ 旗舰首页 · 策略照妖镜 × 8 维财报排雷（一屏拆水分 + 排雷） | 📋 自选股批量排雷 & 策略水分对比总表（并发体检 + CSV + 盘后推送） |
| :---: | :---: |
| ![策略照妖镜首页](docs/web_00_home_mirror.png) | ![自选股批量排雷总表](docs/web_00b_batch_scanner.png) |

| F1 3D 资金城市全景作战室（90 行业实时资金净流 / 成交额 / 点击看领涨股） | F2 Retina 2x 矢量交互 K 线（滚轮缩放 · 十字光标 · 多周期） |
| :---: | :---: |
| ![全景作战室](docs/web_01_market.png) | ![交互K线](docs/web_02_chart_moutai.png) |

| F3 🛡️ 防画饼回测擂台（天真信号 vs A 股真实制度 vs 买入持有） | F4 🔍 财报 8 维客观排雷雷达（含银行/券商/保险豁免 & 季报年化） |
| :---: | :---: |
| ![防画饼回测](docs/web_03_backtest_smic.png) | ![财报排雷雷达](docs/web_04_audit_boc.png) |

| F6 🌍 中国宏观 CPI/PMI/GDP/LPR & 中美 10Y 利差 + 龙虎电报 |
| :---: |
| ![宏观与龙虎电报](docs/web_05_macro_lhb.png) |

---

## ✨ 为什么比老外「复刻彭博终端」更适合中国用户？

1. **双模运行（赛博暗黑 Web 工作台 + 经典黑金 TUI 终端）**：
   - `--web` 启动 **自包含暗黑玻璃拟态 Web 工作台**（零外部 CDN、国内秒开、全站零 `.innerHTML` 防 XSS + 完整 HTTP 安全响应头 + 桌面/平板/移动端自适应，含 3D 资金城市交互视图、60fps Retina Canvas 交互 K 线、3 曲线发光回测擂台、8 维 SVG 雷达图）；
   - 不加参数则直接启动轻量极速的 **Textual 原生黑金命令行终端**（支持 `/` 聚焦命令栏、`Esc` 失焦、`t` 切换红涨绿跌/绿涨红跌、`r` 刷新、`q` 退出）；如需在浏览器托管 TUI 可使用 `--tui-web`。
2. **A 股真实制度铁闸（含自动化单元 + 属性模糊 + 100 股实盘压测）**：
   - **真等比复权回测（`hfq_ratio`）**：由腾讯原始 `day` 与 `hfqday` 反推每日精确除权参考价并累乘构造真正等比复权序列，彻底解决普通前复权（`qfq`）负股价和腾讯 `hfq` 线性加权扭曲日涨跌幅/夏普比率的量化大坑；
   - **交易所动态校准涨跌停**：实时读取交易所涨跌停价，自动识别主板 `±10%`、主板 ST/`*ST` **`±5%`**、创业板/科创板（含双创 ST 与双创 ETF）`±20%`、北交所新 `920xxx` `±30%`，港/美股与宽基指数标注无涨跌停；
   - **真实交易摩擦**：强制次日开盘成交（0 未来函数）+ 严格 100 股整手（按首日开盘价无未来函数自动升档本金并明示）+ T+1（跨境 `513xxx`/`520xxx` / 黄金 `518xxx` ETF 自动识别 **T+0**）+ 万 2.5 佣金 + 沪深过户费 + 卖出千 0.5 印花税（ETF 自动免税，港股自动计入双向印花税）+ 30% 样本外闭卷考试 + 期末未平仓浮动盈亏明细 + 一键导出逐笔交易 CSV；
   - **诚实原则**：查无此股或海外标的缺乏 A 股财报时诚实提示 `N/A` 或报错，**绝不伪造离线假 K 线或虚构财务分**。
3. **8 维财报客观排雷（同期口径对齐 + 金融业豁免 + 中报/季报 ROE 年化）**：
   - 100% 本地免费核验 8 项会计风险指标（净现比、扣非占比、商誉敞口、负债率、流动比率、ROE/毛利、营收利润双核、应收周转天数），所有分子分母强制同一报告期对齐；自动按证监会行业口径识别银行/证券/保险金融豁免（且绝不误豁免名为「金融街」的房企），自动年化 Q1/H1/Q3 ROE 并识别资不抵债负负得正假象；支持 **订阅制 AI Agent（MCP / 一键复制数据包，¥0 额外费）** 与 **API Key / 本地 Ollama** 双轨研判。
4. **自选股并发批量排雷总表 & 每日盘后零服务器自动推送（飞书 / 企微 / 钉钉 / Telegram）**：
   - **批量排雷总表**：在 Web 顶栏「**批量排雷**」、命令行 `ashare --scan "..."` 或 MCP 工具 `ashare_scan_watchlist` 中一次体检最多 20 只自选股（支持浏览器本地持久化保存 + 4 套对比预设池），按红灯风险/健康分/水分蒸发差/30% 样本外排序同屏对照，支持一键导出 CSV 与复制完整日报给当前对话 AI；
   - **每日 16:30 无人值守盘后推送（¥0 服务器费）**：内置 `.github/workflows/daily_digest.yml` 与 `ashare --digest` 命令，Fork 仓库后仅需配置 `ASHARE_WATCHLIST` 与 `ASHARE_WEBHOOK_URL`（自动识别飞书交互卡片 / 企业微信 Markdown / 钉钉 Markdown / Telegram Bot / 通用 HTTPS Webhook，严格拦截内网 SSRF 且绝不落盘密钥），每个交易日盘后自动把客观排雷与策略水分日报推送到你的群聊。

---

## 🚀 10 秒快速启动（支持「订阅制 AI Agent 直接接管」与「API Key / Ollama」双模式）

### 方式 1（推荐 · 订阅制 AI 编程助手用户 · ¥0 额外 API 费！）

如果你正在使用 **Antigravity / Claude Code / Cursor / Codex / Windsurf** 等订阅制 AI 编程 Agent，**不需要买任何额外 API Key**——直接把本仓库地址发给正在和你对话的 AI，说一句：

> **“帮我按 `SKILL.md` 安装并接入 `ashare-terminal`，以后直接在对话框里帮我用它做 A 股策略打假和 8 维财报排雷。”**

你的当前对话 AI 会自动安装依赖、接入内置零依赖标准 **MCP Server（`ashare --mcp`）** 或使用一行数据命令 **`ashare --brief <股票>`**，直接用你**正在对话的订阅模型**为你出深度研判，并可通过 `ashare_publish_memo` 把研报同步推送到本机网页工作台！

### 方式 2（命令行一键启动 Web 界面 / TUI / MCP）

```bash
git clone https://github.com/bianhai-111/ashare-terminal.git
cd ashare-terminal

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .

# 1. 启动「策略照妖镜 + 8 维排雷 + 3D 资金城」Web 工作台（默认 127.0.0.1:8765）
.venv/bin/ashare --web --port 8765

# 2. 启动标准 MCP Server（供 Antigravity / Cursor / Claude Code / Codex 原生调用）
.venv/bin/ashare --mcp

# 3. 一行输出完整结构化投研数据包（8 维财报 + 防坑回测，可加 --json）
.venv/bin/ashare --brief 600519 --strategy MOM --years 5

# 4. 批量排雷最多 20 只自选股 / 生成并推送盘后日报（飞书·企微·钉钉·Telegram）
.venv/bin/ashare --scan "600519,688981,601988,000402,002024" --strategy MOM --years 5
.venv/bin/ashare --digest --watchlist "600519,688981,601988,002024" --dry-run
# 推送至飞书/企微/钉钉（也可写入环境变量 ASHARE_WEBHOOK_URL 或 GitHub Actions Secrets）
# .venv/bin/ashare --digest --watchlist "600519,688981" --webhook "https://open.feishu.cn/open-apis/bot/v2/hook/你的Token"

# 5. 启动经典黑金命令行终端模式
.venv/bin/ashare
```

### 方式 3（可选 · GitHub Actions 每日 16:30 零服务器自动推送）

1. Fork 本仓库，进入 GitHub 仓库 `Settings → Secrets and variables → Actions`；
2. 新建 Repository Secrets：
   - `ASHARE_WATCHLIST`：你的自选股列表（如 `600519,688981,300750,601988,002024`）
   - `ASHARE_WEBHOOK_URL`：飞书 / 企业微信 / 钉钉群机器人 `https://` Webhook（或改为配置 `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`）
3. 工作流 [daily_digest.yml](.github/workflows/daily_digest.yml) 将在每个工作日北京时间 **16:30** 自动扫描并推送客观排雷与策略水分日报（也可在 Actions 页面点 **Run workflow** 随时试跑，并下载 `ashare-daily-digest` Markdown 归档）。

### 方式 4（可选 · API Key / 本地免费 Ollama 网页内自动直出）

网页内点击右上角 **`⚙ AI 接入：当前对话 Agent / API`** 即可在两种模式间自由切换（Key 仅存浏览器当前会话内存、绝不写盘），也可通过环境变量配置：

```bash
export DEEPSEEK_API_KEY="sk-你的key"
# 或本地免费 Ollama：
# export OPENAI_BASE_URL="http://127.0.0.1:11434/v1"
# export OPENAI_MODEL="qwen2.5:14b"
```

---

## ⌨️ 顶部 `⌘K` 全能命令栏速查

| 输入什么回车 | 效果 |
| :--- | :--- |
| `中国银行` / `药明康德` / `ymkd` | 全市场 5,300+ 股模糊搜索，直达矢量交互 K 线 |
| `688981 BT MOM 10 5Y` | 跑中芯国际 5 年动量突破防画饼回测 |
| `茅台 BT SMA 20 60 10Y` | 跑贵州茅台 10 年真等比复权双均线回测 |
| `中国银行 FA` / `002024 FA` | 打开 8 维财务健康雷达与排雷矩阵 |
| `茅台 DES` / `600519 CN` | 巨潮 26 项官方档案 + 最新个股分红/公告快讯 |
| `ECO` / `LHB` | 中国宏观 CPI/PMI/GDP/LPR + 中美 10Y 利差 + 龙虎榜与财联社电报 |

---

## 📡 零 API Key 公开数据源与本地直连架构

> **开箱即用、零中转服务器、零遥测上传**：所有行情、K 线、财报与宏观数据均由**用户本机直接向公开财经渠道按需拉取**，并缓存在本机 SQLite（`~/.cache/ashare-terminal/cache.db`）中按 TTL 自动更新；用户或 AI 编程助手（Claude Code / Antigravity / Cursor / Codex）可直接复用或扩展 [data_engine.py](src/ashare_terminal/data_engine.py) 中的全部免 Key 通道：

| 数据维度 | 公开免 Key 源头（用户本机直连） | 时效 / 本地缓存 TTL |
| :--- | :--- | :--- |
| **实时行情快照 & 涨跌停价** | 腾讯财经 `qt.gtimg.cn`（A 股 / 北交所 / 港股 / 美股 / 指数） | A 股准实时快照（30s TTL，页面 60s 轮询）；港美股免费源约 15 分钟延迟 |
| **5,300+ 全市场模糊搜索** | 腾讯财经 Smartbox `smartbox.gtimg.cn` | 搜索联想 60s / 代码映射 24h |
| **1–10 年日线复权 K 线** | 腾讯 `newfqkline`（同步拉 `day` + `hfqday` 本地算真等比复权）；美股走 AKShare 新浪复权 | 6 小时（交易日收盘/次日自动拉取最新日线） |
| **90 行业资金流 / 涨幅** | AKShare → 同花顺行业资金汇总（异常降级腾讯行业 ETF） | 3 分钟（180s） |
| **8 维财报 / 公司档案 / 个股新闻** | AKShare → 新浪财经财务摘要 / 巨潮资讯网 / 东方财富个股新闻 | 财报 24h / 档案 7 天 / 新闻 5 分钟 |
| **中国宏观 / 龙虎榜 / 7×24 电报** | AKShare → 东方财富宏观与国债 / 龙虎榜 / 财联社全球电报 | 宏观 6h / 龙虎榜 30m / 电报 2m |

> **唯一可选配 Key 模块**：仅财报页额外按钮「调用 AI 财报风控简报」（`POST /api/audit/ai`）需要自备 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 或指向本地免费 Ollama；不配置 Key 不影响任何核心模块。若个别上游财经网站改版，运行 `uv pip install -U akshare` 跟随社区升级即可。

---

## ⚠️ 边界说明、数据版权与合规免责声明

1. **代码开源协议与第三方数据版权边界**：本项目 [MIT License](LICENSE) **仅涵盖仓库内的开源程序代码**，不代表作者对任何第三方行情、财报或新闻数据拥有再分发授权。本工具仅作为本地客户端按需访问公开接口，**作者不托管、不存储、不转售任何金融数据**；所有行情、财报与资讯数据版权归原提供方（腾讯财经、新浪财经、东方财富、同花顺、巨潮资讯、财联社等）所有，仅供个人学习与研究使用，请遵守原站点访问规范，切勿高频爬取或用于商业行情转售。
2. **数据精度边界**：公开免费渠道适合个人复盘、财报排雷、宏观跟踪与日线级策略防偏教学，**无法替代机构级微秒 Level-2 逐笔盘口或实盘下单通道**。
3. **合规红线**：本项目仅作为开源金融数据可视化与量化回测教学工具使用，**绝不伪造离线假行情，不构成任何证券买入、卖出或持有建议，市场有风险，决策须独立审慎。**

---

## 📄 License, Security & Credits

- **License**: [MIT License](LICENSE)（开源代码允许学习、二开与免费商用；第三方公开数据须遵守原渠道使用条款）
- **Contributing & Security**: 详见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)
- **Tests**: 附带 `tests/test_core.py` 自动化回归测试套件与 `tests/stress_100_stocks.py` 100 股跨板块全自动压测脚本。
