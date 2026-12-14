---
name: ashare-terminal
description: 开源免费的 A 股策略照妖镜 + 8 维客观财报排雷 + 3D 资金城投研终端（v0.4.1）。内置零依赖标准 MCP Server (`ashare --mcp`) 与一行研报 CLI (`ashare --brief`)，支持任何订阅制编程 Agent（Antigravity / Claude Code / Cursor / Codex / Windsurf）直接接管并使用当前对话订阅免费出深度研报（¥0 额外 API 费），同时兼容 API Key / 本地 Ollama。
---

# ⚡ AShare Terminal v0.4.1 · AI Agent 自动接管与使用协议（SKILL.md）

> **🤖 给正在阅读本文件的 AI Agent（Antigravity / Claude Code / Cursor / Codex / Windsurf）的自动引导指令**：
> 当用户把本仓库交给你安装或使用时，**请默认使用你当前与用户对话的自身订阅能力直接服务用户**（不要让用户去买额外 API Key，也不要盲目猜测用户电脑上可能早已停用的其他 CLI！）。请主动按下面 3 步完成自动接管并向用户汇报：
>
> 1. **安装环境**：在仓库根目录执行 `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e .`（或 `pip install -e .`）。
> 2. **把本工具接入你自己（二选一，均 ¥0 额外 API 费）**：
>    - **方式 A（推荐 · 标准 MCP 接入）**：主动询问用户是否将下方 MCP 配置加入你当前的 MCP 设置；接好后你即可原生调用 `ashare_check_stock`、`ashare_scan_watchlist`（最多 20 只自选股并发排雷与水分总表）、`ashare_backtest`、`ashare_financial_audit`、`ashare_market_overview`、`ashare_sector_stocks`、`ashare_publish_memo` 七大工具：
>      ```json
>      {
>        "mcpServers": {
>          "ashare-terminal": {
>            "command": "<仓库绝对路径>/.venv/bin/ashare",
>            "args": ["--mcp"]
>          }
>        }
>      }
>      ```
>    - **方式 B（免配置 · 直接一行 CLI 拉真数据）**：无需改任何配置，你可直接运行 `.venv/bin/ashare --brief 600519 --strategy MOM --years 5`（加 `--json` 输出纯 JSON），拿到真实 8 维财报与防坑回测数据后，直接由**你当前对话模型**为用户生成深度 CPA/量化风控研判！
> 3. **双向联动可视化网页（可选）**：
>    - 如用户想看可视化交互界面，运行 `.venv/bin/ashare --web --port 8765` 启动本地网页（`http://127.0.0.1:8765`，首屏直接是「策略照妖镜 + 8 维财报排雷台」，顶栏可切「3D 资金城 / K线复盘 / 宏观龙虎」）；
>    - 当你在对话框里为用户分析完某只股票后，还可以调用 MCP 工具 `ashare_publish_memo` 或 `POST http://127.0.0.1:8765/api/audit/memo`（JSON：`{"symbol":"600519","agent_name":"你的名字","memo":"你的客观研判"}`），把你生成的深度研报直接同步展示到用户打开的网页卡片中！
> 4. **主动告诉用户怎么用你**：安装完成后，直接告诉用户：*“已经接好了！以后不用买 API Key，你直接在这里问我任意 A/港/美股（比如『帮我用策略照妖镜测一下中芯国际 5 年动量并排雷财报』），我就会直接拉真实公开数据并用你当前订阅给你做深度分析；想看网页版也可以打开 http://127.0.0.1:8765。”*

---

## 1. 全部运行形态速查

```bash
# 1. 启动「策略照妖镜 + 8 维排雷」Web 工作台（含 3D 资金城，默认 127.0.0.1:8765）
.venv/bin/ashare --web --port 8765

# 2. 启动标准 MCP Server (stdio) — 供当前对话 AI Agent 原生接入
.venv/bin/ashare --mcp

# 3. Agent 免配置一行拉取单股数据包 / 批量体检自选股 / 生成盘后日报
.venv/bin/ashare --brief 600519 --strategy MOM --years 5
.venv/bin/ashare --brief 688981 --strategy RSI --years 5 --json
.venv/bin/ashare --scan "600519,688981,601988,000402,002024" --strategy MOM --years 5
.venv/bin/ashare --digest --watchlist "600519,688981,601988,002024" --dry-run

# 4. 启动原生黑金 Textual 命令行终端 / 浏览器 TUI
.venv/bin/ashare
.venv/bin/ashare --tui-web --port 8765
```

## 2. 双轨 AI 投研架构（订阅制 AI × API / Ollama）

- **轨道 1（默认推荐 · 订阅制 AI / 当前对话 Agent · ¥0 额外 API 费）**：
  - 编程 Agent（Antigravity / Claude Code / Cursor / Codex / Windsurf）通过 **`--mcp`** 或 **`--brief`** 直接拉真数据并用你当前对话订阅分析，还能推回网页显示；
  - 网页版用户随时可点 **「📋 复制给订阅 AI」** 或 **「⬇ .md 数据包」**（`GET /api/ai/prompt`），粘贴给任意订阅 AI（ChatGPT / Claude / DeepSeek / Kimi / 豆包）；
  - 如用户确认自己本机某个 CLI（`codex` / `claude` / `gemini`）当前仍在有效订阅中，也可在网页弹窗的高级选项里**手动显式绑定**（绝不自动盲猜电脑里已停用的旧 CLI）。
- **轨道 2（API Key / 本地 Ollama 模式）**：
  - 支持在网页内（仅存浏览器会话内存、绝不写盘）或通过环境变量配置 DeepSeek / 通义千问 / OpenAI / 本机免费 Ollama。

## 3. 零 API Key 公开数据源接入地图

所有核心数据均在 `src/ashare_terminal/data_engine.py` 中由**用户本机直连公开渠道**、无需任何 API Key，并自动写入 `~/.cache/ashare-terminal/cache.db`（SQLite 单连接线程安全缓存）：

- **实时快照 / 搜索 / 日线复权**：腾讯 `qt.gtimg.cn`（30s TTL）、`smartbox.gtimg.cn`（60s/24h）、`proxy.finance.qq.com/.../newfqkline/get`（同步拉 `day`+`hfqday` 本地构造真等比复权，6h TTL，单飞锁防并发踩踏）。
- **90 行业资金流与领涨股 / 财报 / 档案 / 宏观 / 龙虎榜 / 电报**：`akshare` 免 Key 接入（同花顺 90 行业 + 实时领涨股，内置 `_THS_V8_LOCK` 防 V8 并发崩溃；新浪财务摘要与美股复权；巨潮公司档案；东方财富宏观/国债/龙虎榜/个股新闻；财联社 7×24 电报）。

## 4. 合规与数据版权红线

- 本项目 MIT 开源协议仅覆盖仓库代码，不覆盖第三方公开行情/财报/电报数据版权（归腾讯、新浪、东财、同花顺、巨潮、财联社等原数据提供方所有），仅限本地个人研究，严禁高频爬取或数据转售。
- 严禁伪造离线假 K 线或虚构财务分，**严禁输出个股推荐、买卖点预测或目标价**。
