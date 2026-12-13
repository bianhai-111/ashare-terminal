---
name: ashare-terminal
description: 开源免费的 A 股机构级投研终端 v0.4.1（3D 资金城市 Web 工作台 + Textual 黑金 TUI + AKShare/腾讯双通道极速行情 + 5300+ 全市场模糊搜索 + A 股真等比复权防画饼回测 + 8 维客观财报排雷 + 公司档案 DES/CN + 中国宏观 ECO）。支持独立 Web 与原生终端双模运行，也可交给 Claude Code / Antigravity / Cursor / Codex 二次扩展。
---

# ⚡ AShare Terminal v0.4.1 · Agent Skill 使用说明

本仓库是一套开箱即用的 **Python + aiohttp Web 工作台 + Textual TUI 开源 A 股投研终端**，零付费 API Key、零外部 CDN、国内直连可用。

## 1. 快速安装与启动（推荐 `uv`）

```bash
git clone https://github.com/bianhai-111/ashare-terminal.git
cd ashare-terminal
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .

# 1. 启动内置 aiohttp 3D 资金城市 Web 量化工作台（推荐，默认仅监听 127.0.0.1:8765）
.venv/bin/ashare-terminal --web --port 8765
# 或短别名：.venv/bin/ashare --web --port 8765

# 2. 启动原生黑金 Textual 命令行终端
.venv/bin/ashare-terminal

# 3. 可选：通过 textual-serve 在浏览器托管经典 TUI 界面
.venv/bin/ashare-terminal --tui-web --port 8765
```

## 2. 全套 7 大机构指令（完整覆盖彭博原生命令 + A 股本土能力）

- `WEI` / `MARKET` / `F1`：全市场指数（A 股/港股/美股，60 秒自动刷新）+ 涨跌分布 + 3D 资金城市与同花顺 90 行业热力图
- `药明康德` / `ymkd` / `510300 GP` / `920002 GP` / `NVDA GP` / `F2`：全市场模糊搜索（5,300+ A 股/北交所 920/港/美）+ 真等比复权日线 K 线（`1Y/3Y/5Y/10Y`）+ 交易所动态校核涨跌停（主板 `±10%` / 主板 ST `±5%` / 双创 `±20%` / 北交所 `±30%`）
- `510300 BT SMA 20 60 10Y` / `688981 BT MOM 10` / `F3`：A 股本土防画饼回测（支持 1–10 年，真等比复权 + 严格 100 股整手 + T+1/跨境黄金 ETF T+0 + 涨跌停拦截 + 佣金/过户费/印花税 + 30% 样本外闭卷 + `EXPORT` 一键导出逐笔交易 CSV）
- `600519 FA` / `601398 FA` / `F4`：公开财报 8 维客观排雷（同期口径对齐 + 银行/券商/保险金融豁免 + 中报/季报 ROE 年化；可选 `POST /api/audit/ai` 接 DeepSeek / 千问 / 本地 Ollama）
- `600519 DES` / `600519 CN` / `F5`：巨潮官方 26 项公司档案 + 个股专属新闻公告
- `ECO` / `F6`：免 Key 中国宏观雷达（CPI / 官方 PMI / GDP / 央行 LPR + 中美 10 年期国债收益率与利差走势）
- `LHB` / `NEWS` / `F7`：公开龙虎榜净买 TOP + 财联社 7×24 实时电报

## 3. 零 API Key 公开数据源接入地图（供 AI Agent 二次开发与维护）

所有核心数据均在 `src/ashare_terminal/data_engine.py` 中由**用户本机直连公开渠道**、无需任何 API Key，并自动写入 `~/.cache/ashare-terminal/cache.db`（SQLite 单连接线程安全缓存）：

- **实时快照 / 搜索 / 日线复权**：直连腾讯 `qt.gtimg.cn`（30s TTL）、`smartbox.gtimg.cn`（60s/24h）、`proxy.finance.qq.com/.../newfqkline/get`（同步拉 `day`+`hfqday` 本地构造真等比复权，6h TTL，内置单飞锁防冷缓存并发踩踏）。
- **行业 / 财报 / 档案 / 宏观 / 龙虎榜 / 电报**：统一通过 `akshare` 免 Key 接入（同花顺 90 行业 `stock_board_industry_summary_ths` 已加 `_THS_V8_LOCK` 防 `py_mini_racer` V8 并发崩溃；新浪财务摘要与美股复权；巨潮公司档案；东方财富宏观/国债/龙虎榜/个股新闻；财联社 7×24 电报）。
- **二次扩展红线**：如上游网站改版，优先升级 `akshare` 或在 `data_engine.py` 补充免 Key 兜底源；若需新增需要付费 Key 的外部数据源，必须做成**显式可选环境变量 + 独立 `POST` 路由**，不可破坏开箱零 Key 体验。

## 4. 合规与数据版权红线

- 本项目 MIT 开源协议仅覆盖仓库代码，不覆盖第三方公开行情/财报/电报数据版权（归腾讯、新浪、东财、同花顺、巨潮、财联社等原数据提供方所有），仅限本地个人研究，严禁高频爬取或数据转售。
- 本项目严禁伪造离线假 K 线或虚构财务分，仅用于公开金融数据可视化、量化回测防偏教学与客观会计指标核验，**不提供任何个股推荐、买卖点预测或投资建议**。
