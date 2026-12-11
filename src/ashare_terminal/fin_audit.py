"""8-Dimension Objective Financial Red-Flag Auditor + Optional OpenAI-Compatible LLM Briefing.

Strictly checks public financial statements for structural accounting risk signals
(cashflow divergence, goodwill overhang, debt leverage, deduction profit gap, receivables).
Pure educational data inspection — never generates investment advice.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
import pandas as pd


@dataclass
class AuditRuleResult:
    dimension: str
    status: str         # GREEN / YELLOW / RED / NA
    metric_text: str
    detail: str


@dataclass
class FinancialAuditReport:
    code: str
    name: str
    latest_period: str
    periods: list[str]
    summary_rows: list[tuple[str, list[str]]]
    rules: list[AuditRuleResult]
    red_count: int
    yellow_count: int
    green_count: int
    source: str
    ai_memo: str = ""
    disclaimer: str = "声明：基于公开定期财报数据做客观会计指标校验，不构成任何投资建议。"


def _pick_series(df: pd.DataFrame, exact_names: list[str], periods: list[str]) -> list[float | None]:
    if df is None or df.empty or "指标" not in df.columns:
        return [None] * len(periods)
    for target in exact_names:
        sub = df[df["指标"] == target]
        if not sub.empty:
            row = sub.iloc[0]
            vals: list[float | None] = []
            for p in periods:
                v = row.get(p)
                try:
                    if v is None or pd.isna(v) or str(v).strip() == "":
                        vals.append(None)
                    else:
                        vals.append(float(v))
                except (ValueError, TypeError):
                    vals.append(None)
            if any(x is not None for x in vals):
                return vals
    return [None] * len(periods)


def _fmt_yi(val: float | None) -> str:
    if val is None:
        return "--"
    if abs(val) >= 1e8:
        return f"{val / 1e8:.2f}亿"
    if abs(val) >= 1e4:
        return f"{val / 1e4:.1f}万"
    return f"{val:.2f}"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "--"
    return f"{val:.2f}%"


def _fmt_num(val: float | None, suffix: str = "") -> str:
    if val is None:
        return "--"
    return f"{val:.2f}{suffix}"


def _first_valid(vals: list[float | None]) -> float | None:
    for v in vals:
        if v is not None:
            return v
    return None


MAJOR_FINANCIAL_CODES = {
    "601988", "601398", "601288", "601939", "601328", "601658", "600036",
    "000001", "601166", "600000", "600016", "601818", "601998", "601318",
    "601628", "601601", "601336", "600030", "300059", "601211", "600837",
}


def _is_financial_sector(name: str, industry: str, code: str = "") -> bool:
    if code in MAJOR_FINANCIAL_CODES:
        return True
    combined = f"{name} {industry}"
    return any(
        k in combined
        for k in ("银行", "中国银", "工行", "建行", "农行", "招行", "保险", "人寿", "太保", "证券", "信托", "期货", "多元金融", "金融")
    )


def audit_financials(
    df: pd.DataFrame,
    code: str,
    name: str,
    source: str,
    industry: str = "",
) -> FinancialAuditReport:
    """Run 8 objective institutional accounting checks with financial-sector exemption."""
    is_fin_sector = _is_financial_sector(name, industry, code)
    if df is None or df.empty:
        return FinancialAuditReport(
            code=code,
            name=name,
            latest_period="--",
            periods=[],
            summary_rows=[],
            rules=[
                AuditRuleResult(
                    "数据范围提示",
                    "NA",
                    "非个股财报",
                    "ETF / 指数或当前标的暂无 A 股上市公司定期财务报表，请输入个股代码（如 600519 FA / 300750 FA）。",
                )
            ],
            red_count=0,
            yellow_count=0,
            green_count=0,
            source=source,
        )

    periods = [c for c in df.columns if re.fullmatch(r"\d{8}", str(c))][:5]
    latest = periods[0] if periods else "--"

    rev = _pick_series(df, ["营业总收入"], periods)
    rev_yoy = _pick_series(df, ["营业总收入增长率"], periods)
    np_parent = _pick_series(df, ["归母净利润"], periods)
    np_yoy = _pick_series(df, ["归属母公司净利润增长率"], periods)
    np_deduct = _pick_series(df, ["扣非净利润"], periods)
    ocf = _pick_series(df, ["经营现金流量净额"], periods)
    ocf_np_ratio = _pick_series(df, ["经营活动净现金/归属母公司的净利润"], periods)
    equity = _pick_series(df, ["股东权益合计(净资产)"], periods)
    goodwill = _pick_series(df, ["商誉"], periods)
    roe = _pick_series(df, ["净资产收益率(ROE)"], periods)
    gross_margin = _pick_series(df, ["毛利率"], periods)
    net_margin = _pick_series(df, ["销售净利率"], periods)
    debt_ratio = _pick_series(df, ["资产负债率"], periods)
    curr_ratio = _pick_series(df, ["流动比率"], periods)
    ar_days = _pick_series(df, ["应收账款周转天数"], periods)

    summary_rows = [
        ("营业总收入", [_fmt_yi(x) for x in rev]),
        ("营收同比增速", [_fmt_pct(x) for x in rev_yoy]),
        ("归母净利润", [_fmt_yi(x) for x in np_parent]),
        ("扣非净利润", [_fmt_yi(x) for x in np_deduct]),
        ("经营现金流净额", [_fmt_yi(x) for x in ocf]),
        ("净资产收益率 ROE", [_fmt_pct(x) for x in roe]),
        ("销售毛利率", [_fmt_pct(x) for x in gross_margin]),
        ("资产负债率", [_fmt_pct(x) for x in debt_ratio]),
    ]

    rules: list[AuditRuleResult] = []

    # Rule 1: 现金流含金量 (OCF / Net Profit)
    # Prefer direct OCF / NetProfit computation in identical yuan units;
    # AKShare's ratio field is expressed as a decimal multiple (e.g. 1.30 = 130%).
    ocf_v = _first_valid(ocf)
    np_v = _first_valid(np_parent)
    ratio_v: float | None = None
    if ocf_v is not None and np_v is not None and np_v > 0:
        ratio_v = (ocf_v / np_v) * 100.0
    else:
        raw_ratio = _first_valid(ocf_np_ratio)
        if raw_ratio is not None:
            ratio_v = raw_ratio * 100.0 if abs(raw_ratio) <= 10.0 else raw_ratio
    if ratio_v is not None or (np_v is not None and np_v <= 0):
        if np_v is not None and np_v <= 0:
            rules.append(AuditRuleResult("① 现金流含金量", "RED", f"亏损(净利{_fmt_yi(np_v)})", "最新报告期归母净利润为负，需重点核查主业造血能力。"))
        elif ratio_v is not None and ratio_v < 50.0:
            rules.append(AuditRuleResult("① 现金流含金量", "RED", f"净现比 {ratio_v:.1f}%", "经营现金流远低于账面利润，警惕「纸面富贵」或回款困难。"))
        elif ratio_v is not None and ratio_v < 85.0:
            rules.append(AuditRuleResult("① 现金流含金量", "YELLOW", f"净现比 {ratio_v:.1f}%", "现金流略低于净利润，需结合季节性存货与应收账款观察。"))
        else:
            rules.append(AuditRuleResult("① 现金流含金量", "GREEN", f"净现比 {ratio_v:.1f}%", "经营现金流充分覆盖净利润，盈利含金量扎实。"))
    else:
        rules.append(AuditRuleResult("① 现金流含金量", "NA", "--", "暂缺经营现金流比率数据。"))

    # Rule 2: 扣非净利润背离度 (Non-recurring gains check)
    ded_v = _first_valid(np_deduct)
    if ded_v is not None and np_v is not None and np_v > 0:
        ded_ratio = ded_v / np_v * 100.0
        if ded_ratio < 65.0:
            rules.append(AuditRuleResult("② 扣非利润真实度", "RED", f"扣非占比 {ded_ratio:.1f}%", "大量利润来自政府补助/公允价值/资产处置等非经常性损益。"))
        elif ded_ratio < 85.0:
            rules.append(AuditRuleResult("② 扣非利润真实度", "YELLOW", f"扣非占比 {ded_ratio:.1f}%", "存在一定非经常性损益扰动，关注主营业务持续性。"))
        else:
            rules.append(AuditRuleResult("② 扣非利润真实度", "GREEN", f"扣非占比 {ded_ratio:.1f}%", "利润主要由核心主业贡献，非经常性水分极低。"))
    else:
        rules.append(AuditRuleResult("② 扣非利润真实度", "NA", _fmt_yi(ded_v), "净利润为负或暂缺扣非口径，无法计算正常占比。"))

    # Rule 3: 商誉暴雷敞口 (Goodwill / Equity)
    gw_v = _first_valid(goodwill)
    eq_v = _first_valid(equity)
    if gw_v is not None and eq_v is not None and eq_v > 0:
        gw_pct = gw_v / eq_v * 100.0
        if gw_pct >= 30.0:
            rules.append(AuditRuleResult("③ 商誉减值敞口", "RED", f"占净资产 {gw_pct:.1f}%", "历史高溢价并购积累巨额商誉，存在年报突击减值暴雷风险。"))
        elif gw_pct >= 15.0:
            rules.append(AuditRuleResult("③ 商誉减值敞口", "YELLOW", f"占净资产 {gw_pct:.1f}%", "商誉占比偏高，需跟踪被并购子公司业绩承诺完成度。"))
        else:
            rules.append(AuditRuleResult("③ 商誉减值敞口", "GREEN", f"占净资产 {gw_pct:.1f}%", "商誉体量极低，几乎无并购商誉减值雷区。"))
    else:
        rules.append(AuditRuleResult("③ 商誉减值敞口", "GREEN", "无/极低", "财报未披露大额商誉科目。"))

    # Rule 4: 资产负债率 (Leverage — exempt banks/insurers/brokers from industrial debt thresholds!)
    debt_v = _first_valid(debt_ratio)
    if debt_v is not None:
        if is_fin_sector:
            rules.append(
                AuditRuleResult(
                    "④ 杠杆负债压力",
                    "NA",
                    f"金融豁免 ({debt_v:.1f}%)",
                    "银行/保险/券商天生以吸收存款或保费负债经营，不适用非金融企业 75% 杠杆红线（请关注资本充足率/不良率）。",
                )
            )
        elif debt_v >= 75.0:
            rules.append(AuditRuleResult("④ 杠杆负债压力", "RED", f"负债率 {debt_v:.1f}%", "非金融企业资产负债率偏高，需核查有息负债规模与利息保障倍数。"))
        elif debt_v >= 60.0:
            rules.append(AuditRuleResult("④ 杠杆负债压力", "YELLOW", f"负债率 {debt_v:.1f}%", "负债水平处于中高位，需留意有息负债利率与现金储备匹配度。"))
        else:
            rules.append(AuditRuleResult("④ 杠杆负债压力", "GREEN", f"负债率 {debt_v:.1f}%", "财务杠杆克制，资本结构整体稳健。"))
    else:
        rules.append(AuditRuleResult("④ 杠杆负债压力", "NA", "--", "暂缺资产负债率数据。"))

    # Rule 5: 短期偿债能力 (Current Ratio)
    cr_v = _first_valid(curr_ratio)
    if cr_v is not None:
        if cr_v < 1.0:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "RED", f"流动比率 {cr_v:.2f}", "流动资产不足以覆盖流动负债，短期流动性偏紧。"))
        elif cr_v < 1.5:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "YELLOW", f"流动比率 {cr_v:.2f}", "短期偿债安全垫一般，需关注短期借款到期节奏。"))
        else:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "GREEN", f"流动比率 {cr_v:.2f}", "流动资产对流动负债覆盖充足，短期流动性健康。"))
    else:
        rules.append(AuditRuleResult("⑤ 短期偿债垫", "NA", "--", "金融类或当前报表未列示流动比率。"))

    # Rule 6: 盈利质量 (ROE & Gross Margin)
    roe_v = _first_valid(roe)
    gm_v = _first_valid(gross_margin)
    if roe_v is not None:
        if roe_v >= 12.0:
            rules.append(AuditRuleResult("⑥ 盈利护城河", "GREEN", f"ROE {roe_v:.1f}% / 毛利 {_fmt_pct(gm_v)}", "净资产回报率优秀，具备较强资本回报与定价能力。"))
        elif roe_v >= 5.0:
            rules.append(AuditRuleResult("⑥ 盈利护城河", "YELLOW", f"ROE {roe_v:.1f}% / 毛利 {_fmt_pct(gm_v)}", "盈利能力中等，需结合行业周期判断是否为阶段低谷。"))
        else:
            rules.append(AuditRuleResult("⑥ 盈利护城河", "RED", f"ROE {roe_v:.1f}% / 毛利 {_fmt_pct(gm_v)}", "资本回报率偏低，盈利能力承压。"))
    else:
        rules.append(AuditRuleResult("⑥ 盈利护城河", "NA", "--", "暂缺 ROE 数据。"))

    # Rule 7: 成长匹配度 (Revenue YoY vs Profit YoY)
    ry = _first_valid(rev_yoy)
    ny = _first_valid(np_yoy)
    if ry is not None and ny is not None:
        if ry < 0 and ny < 0:
            rules.append(AuditRuleResult("⑦ 营收利润双核", "RED", f"营收{ry:+.1f}% / 净利{ny:+.1f}%", "营收与归母净利润同比双降，基本面处于收缩通道。"))
        elif ry >= 0 and ny < 0:
            rules.append(AuditRuleResult("⑦ 营收利润双核", "YELLOW", f"营收{ry:+.1f}% / 净利{ny:+.1f}%", "营收维持正增但利润承压（增收不增利），留意毛利与费用变化。"))
        elif ry >= 0 and ny >= 0:
            rules.append(AuditRuleResult("⑦ 营收利润双核", "GREEN", f"营收{ry:+.1f}% / 净利{ny:+.1f}%", "营收与净利保持同比正增长，经营节奏健康。"))
        else:
            rules.append(AuditRuleResult("⑦ 营收利润双核", "YELLOW", f"营收{ry:+.1f}% / 净利{ny:+.1f}%", "营收承压但靠控费维持利润，需关注长期增长引擎。"))
    else:
        rules.append(AuditRuleResult("⑦ 营收利润双核", "NA", "--", "暂缺同比增速数据。"))

    # Rule 8: 回款效率 (Accounts Receivable Days)
    ard = _first_valid(ar_days)
    if ard is not None:
        if ard > 150.0:
            rules.append(AuditRuleResult("⑧ 应收回款速度", "RED", f"周转 {ard:.0f} 天", "应收账款账期超 5 个月，需警惕下游垫资、坏账计提或渠道压货。"))
        elif ard > 90.0:
            rules.append(AuditRuleResult("⑧ 应收回款速度", "YELLOW", f"周转 {ard:.0f} 天", "回款周期在 3–5 个月，建议对比同行业中位数。"))
        elif ard < 1.0:
            rules.append(AuditRuleResult("⑧ 应收回款速度", "GREEN", "周转 <1天", "几乎无赊销应收账款（先款后货现金奶牛特征）。"))
        else:
            rules.append(AuditRuleResult("⑧ 应收回款速度", "GREEN", f"周转 {ard:.0f} 天", "回款周转较快，产业链话语权良好。"))
    else:
        rules.append(AuditRuleResult("⑧ 应收回款速度", "NA", "--", "暂缺应收账款周转天数。"))

    red_c = sum(1 for r in rules if r.status == "RED")
    yellow_c = sum(1 for r in rules if r.status == "YELLOW")
    green_c = sum(1 for r in rules if r.status == "GREEN")

    return FinancialAuditReport(
        code=code,
        name=name,
        latest_period=latest,
        periods=periods,
        summary_rows=summary_rows,
        rules=rules,
        red_count=red_c,
        yellow_count=yellow_c,
        green_count=green_c,
        source=source,
    )


def run_ai_financial_brief(report: FinancialAuditReport) -> str:
    """Optional OpenAI-compatible AI memo (supports DeepSeek / Qwen / Ollama / OpenAI)."""
    api_key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
    base_url = os.getenv("OPENAI_BASE_URL") or (
        "https://api.deepseek.com/v1" if os.getenv("DEEPSEEK_API_KEY") else "https://api.openai.com/v1"
    )
    model = os.getenv("OPENAI_MODEL") or (
        "deepseek-chat" if "deepseek" in base_url else "gpt-4o-mini"
    )

    if not api_key and "localhost" not in base_url and "127.0.0.1" not in base_url:
        return (
            "未检测到 AI Key（本终端 8 维规则排雷已 100% 离线免费完成）。\n"
            "如需开启大模型财报深度解读，请在终端执行：\n"
            "  export DEEPSEEK_API_KEY='你的Key'   # 或配置 OPENAI_BASE_URL=http://localhost:11434/v1 接本地 Ollama"
        )

    lines = [
        f"标的：{report.name} ({report.code})，最新报告期：{report.latest_period}",
        f"规则排雷汇总：红灯 {report.red_count} 项 / 黄灯 {report.yellow_count} 项 / 绿灯 {report.green_count} 项",
    ]
    for r in report.rules:
        lines.append(f"- [{r.status}] {r.dimension}: {r.metric_text} ({r.detail})")

    prompt = (
        "你是一名严谨的注册会计师与机构财报风控分析师。"
        "请基于以下公开财报校验数据，用极简中文输出 3 点核心观察："
        "1) 财务健康最大亮点；2) 最值得警惕的会计或经营风险点；3) 下一季财报最该盯住的 1 个关键指标。"
        "严格禁止给出任何买入/卖出/持有建议或目标价，控制在 180 字以内。\n\n"
        + "\n".join(lines)
    )

    try:
        resp = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key or 'ollama'}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": 350,
            },
            timeout=25.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        return f"AI 接口调用失败 ({type(exc).__name__}: {exc})，本地 8 维规则排雷不受影响。"
