---
name: ashare-terminal
description: 开源免费的 A 股机构级投研终端 v0.2.0（Textual + AKShare + 腾讯双通道极速行情 + 5300+全市场模糊搜索 + A 股防画饼回测 + 8 维财报排雷 + 公司档案 DES/CN + 中国宏观 ECO）。支持终端与浏览器双模运行，也可交给 Claude Code / Antigravity / Cursor / Codex 二次扩展。
---

# ⚡ AShare Terminal v0.2.0 · Agent Skill 使用说明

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

## 2. 全套 7 大机构指令（完整覆盖彭博原生命令 + A 股本土能力）

- `WEI` / `MARKET` / `F1`：全市场指数（A 股/港股/美股，60 秒自动刷新）+ 涨跌分布 + 同花顺 90 行业热力图
- `药明康德` / `ymkd` / `510300 GP` / `920002 GP` / `NVDA GP` / `F2`：全市场模糊搜索（5,300+ A 股/北交所 920/港/美）+ 前复权日线 K 线 + 交易所动态校核涨跌停（±5%/±10%/±20%/±30%）
- `510300 BT SMA 20 60 10Y` / `688981 BT MOM 10` / `F3`：A 股本土防画饼回测（支持 5 年/10 年，严格 100 股整手 + T+1 + 涨跌停拦截 + 佣金印花税[ETF免税] + 30% 样本外闭卷 + `EXPORT` 一键导出逐笔交易 CSV）
- `600519 FA` / `601398 FA` / `F4`：公开财报 8 维客观排雷（自动识别银行/保险金融业杠杆豁免；可选接 DeepSeek / 千问 / 本地 Ollama）
- `600519 DES` / `600519 CN` / `F5`：巨潮官方 26 项公司档案 + 个股专属新闻公告
- `ECO` / `F6`：免 Key 中国宏观雷达（CPI / 官方 PMI / GDP / 央行 LPR + 中美 10 年期国债收益率与利差走势）
- `LHB` / `NEWS` / `F7`：公开龙虎榜净买 TOP + 财联社 7×24 实时电报

## 3. 合规与免责红线

本项目严禁伪造离线假 K 线，仅用于公开金融数据可视化、量化回测防偏教学与客观会计指标核验，**不提供任何个股推荐、买卖点预测或投资建议**。
