---
name: ashare-terminal
description: 开源免费的 A 股机构级投研终端（Textual + AKShare + 腾讯极速行情 + A 股本土防画饼回测 + 8 维财报排雷）。可直接在终端或浏览器中运行，也支持交给 Claude Code / Antigravity / Cursor / Codex 进行二次扩展。
---

# ⚡ AShare Terminal · Agent Skill 使用说明

本仓库是一套开箱即用的 **Python + Textual 开源 A 股投研终端**，零付费 API Key、国内直连可用。

## 1. 快速安装与启动（推荐 `uv`）

```bash
git clone https://github.com/bianhai-111/ashare-terminal.git
cd ashare-terminal
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .

# 启动原生终端版
.venv/bin/ashare-terminal

# 或一键在本地浏览器打开（textual-serve）
.venv/bin/ashare-terminal --web --port 8765
```

## 2. 终端快捷指令

- `MARKET` / `F1`：全市场指数（A 股/港股/美股）+ 涨跌分布 + 同花顺 90 行业热力图
- `510300 GP` / `茅台 GP` / `NVDA GP` / `F2`：日线前复权 K 线 + MA20/MA60 + 成交量
- `510300 BT SMA 20 60` / `300750 BT RSI 14 30 70` / `F3`：A 股本土防画饼回测（强制次日开盘成交 + T+1 + 涨跌停拦截 + 佣金印花税滑点 + 30% 样本外闭卷检验）
- `600519 FA` / `F4`：公开财报 8 维客观排雷体检表（可选接 DeepSeek / 千问 / 本地 Ollama 生成风险摘要）
- `LHB` / `F5`：近期公开龙虎榜 + 财联社 7×24 实时电报

## 3. 二次开发与定制建议（给 AI 编程助手）

- **新增自定义量化策略**：编辑 `src/ashare_terminal/backtest.py` 中的 `generate_signals()`，所有新策略会自动经过「天真 vs A 股铁闸实盘 vs 买入持有」三方同台验证与 30% 样本外闭卷考试。
- **扩展财报排雷指标**：编辑 `src/ashare_terminal/fin_audit.py` 中的 `audit_financials()`。
- **自定义观察池或简称**：编辑 `src/ashare_terminal/data_engine.py` 中的 `FLAGSHIP_WATCHLIST` 与 `SYMBOL_ALIASES`。

## 4. 合规与免责红线

本项目仅用于公开金融数据可视化、量化回测防偏教学与客观会计指标核验，**不提供任何个股推荐、买卖点预测或投资建议**。
