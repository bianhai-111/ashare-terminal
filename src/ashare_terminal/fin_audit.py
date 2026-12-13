"""8-Dimension Objective Financial Red-Flag Auditor + Optional OpenAI-Compatible LLM Briefing.

Strictly checks public financial statements for structural accounting risk signals
(cashflow divergence, goodwill overhang, debt leverage, deduction profit gap, receivables).
Pure educational data inspection — never generates investment advice.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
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


def _first_valid_with_period(
    vals: list[float | None],
    periods: list[str],
) -> tuple[float | None, str]:
    for v, p in zip(vals, periods):
        if v is not None:
            return v, p
    return None, ""


def _pick_aligned_pair(
    a: list[float | None],
    b: list[float | None],
    periods: list[str],
) -> tuple[float | None, float | None, str]:
    """Return the most recent (a[i], b[i], period[i]) where BOTH values exist in the SAME reporting period."""
    for va, vb, p in zip(a, b, periods):
        if va is not None and vb is not None:
            return va, vb, p
    return None, None, ""


def _interim_roe_factor(period: str) -> tuple[float, str]:
    """Annualization multiplier for China quarterly/semi-annual cumulative ROE."""
    if len(period) == 8:
        mmdd = period[4:]
        if mmdd == "0331":
            return 4.0, "Q1年化"
        if mmdd == "0630":
            return 2.0, "H1年化"
        if mmdd == "0930":
            return 4.0 / 3.0, "Q3年化"
    return 1.0, ""


MAJOR_FINANCIAL_CODES = {
    # Major state/joint-stock/city/rural commercial banks
    "601988", "601398", "601288", "601939", "601328", "601658", "600036",
    "000001", "601166", "600000", "600016", "601818", "601998", "600015",
    "601169", "601009", "002142", "600919", "600926", "601229", "601916",
    "601128", "601077", "601577", "601838", "601997", "600908", "002839",
    "002958", "002966", "601860", "601528", "601665", "601825", "002948", "601187",
    # Major insurers
    "601318", "601628", "601601", "601336", "601319",
    # Major securities firms / brokers / diversified finance
    "600030", "300059", "601211", "600837", "601995", "601066", "601881",
    "000166", "601688", "601788", "600999", "600958", "002736", "601901",
    "601878", "601377", "600109", "600918", "601108", "601456", "601696",
    "000776", "002673", "002939", "002945", "600369", "601059", "601136",
}

FINANCIAL_INDUSTRY_KEYWORDS = (
    "货币金融服务", "资本市场服务", "保险业", "其他金融业",
    "银行", "保险", "证券", "信托", "期货", "多元金融",
)

NON_FINANCIAL_INDUSTRY_HINTS = (
    "房地产", "软件", "信息技术", "制造", "计算机", "传媒", "通信",
    "医药", "消费", "建筑", "电力", "汽车", "化工", "农林", "采矿",
    "煤炭", "石油", "钢铁", "有色", "零售", "批发", "餐饮", "旅游", "交通运输",
)


def _is_financial_sector(name: str, industry: str, code: str = "") -> bool:
    """Identify banks/insurers/brokers accurately without exempting real estate (e.g. 000402 金融街)."""
    if code in MAJOR_FINANCIAL_CODES:
        return True

    ind = (industry or "").strip()
    if ind and ind not in {"--", "暂未获取", "ETF / 指数 / 海外标的"}:
        if any(k in ind for k in FINANCIAL_INDUSTRY_KEYWORDS):
            return True
        if any(k in ind for k in NON_FINANCIAL_INDUSTRY_HINTS):
            return False

    clean_name = re.sub(r"\s+", "", name or "")
    # Match genuine financial institution names (deliberately exclude bare "金融" which false-positives 金融街!)
    return any(
        k in clean_name
        for k in (
            "银行", "中国银", "农商行", "城商行", "工行", "建行", "农行", "招行",
            "保险", "人寿", "太保", "人保", "证券", "信托", "期货",
            "中金公司", "中信建投", "申万宏源", "中国银河", "东方财富",
        )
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
    np_latest, _ = _first_valid_with_period(np_parent, periods)
    eq_latest, _ = _first_valid_with_period(equity, periods)

    # Rule 1: 现金流含金量 (OCF / Net Profit — strictly same reporting period!)
    ocf_a, np_a, _ = _pick_aligned_pair(ocf, np_parent, periods)
    ratio_v: float | None = None
    if ocf_a is not None and np_a is not None and np_a > 0:
        ratio_v = (ocf_a / np_a) * 100.0
    elif np_latest is None or np_latest > 0:
        raw_ratio, _ = _first_valid_with_period(ocf_np_ratio, periods)
        if raw_ratio is not None:
            # AKShare's ratio field is expressed as a decimal multiple (e.g. 1.30 = 130%, 12.5 = 1250%)
            ratio_v = raw_ratio * 100.0

    if np_latest is not None and np_latest <= 0:
        rules.append(AuditRuleResult("① 现金流含金量", "RED", f"亏损(净利{_fmt_yi(np_latest)})", "最新报告期归母净利润为负，需重点核查主业造血能力。"))
    elif ratio_v is not None:
        if ratio_v < 50.0:
            rules.append(AuditRuleResult("① 现金流含金量", "RED", f"净现比 {ratio_v:.1f}%", "经营现金流远低于账面利润，警惕「纸面富贵」或回款困难。"))
        elif ratio_v < 85.0:
            rules.append(AuditRuleResult("① 现金流含金量", "YELLOW", f"净现比 {ratio_v:.1f}%", "现金流略低于净利润，需结合季节性存货与应收账款观察。"))
        else:
            rules.append(AuditRuleResult("① 现金流含金量", "GREEN", f"净现比 {ratio_v:.1f}%", "经营现金流充分覆盖净利润，盈利含金量扎实。"))
    else:
        rules.append(AuditRuleResult("① 现金流含金量", "NA", "--", "暂缺同报告期经营现金流与净利润数据。"))

    # Rule 2: 扣非净利润背离度 (Non-recurring gains check — strictly same period!)
    ded_a, np_ded_a, _ = _pick_aligned_pair(np_deduct, np_parent, periods)
    ded_latest, _ = _first_valid_with_period(np_deduct, periods)
    if ded_a is not None and np_ded_a is not None and np_ded_a > 0:
        ded_ratio = ded_a / np_ded_a * 100.0
        if ded_ratio < 65.0:
            rules.append(AuditRuleResult("② 扣非利润真实度", "RED", f"扣非占比 {ded_ratio:.1f}%", "大量利润来自政府补助/公允价值/资产处置等非经常性损益。"))
        elif ded_ratio < 85.0:
            rules.append(AuditRuleResult("② 扣非利润真实度", "YELLOW", f"扣非占比 {ded_ratio:.1f}%", "存在一定非经常性损益扰动，关注主营业务持续性。"))
        else:
            rules.append(AuditRuleResult("② 扣非利润真实度", "GREEN", f"扣非占比 {ded_ratio:.1f}%", "利润主要由核心主业贡献，非经常性水分极低。"))
    elif np_latest is not None and np_latest <= 0:
        rules.append(AuditRuleResult("② 扣非利润真实度", "NA", _fmt_yi(ded_latest), "归母净利润为负，不适用正向扣非占比口径（请结合主业亏损核查）。"))
    else:
        rules.append(AuditRuleResult("② 扣非利润真实度", "NA", _fmt_yi(ded_latest), "暂缺同报告期扣非净利润数据。"))

    # Rule 3: 商誉暴雷敞口 (Goodwill / Equity — same period + insolvent equity protection!)
    gw_a, eq_a, _ = _pick_aligned_pair(goodwill, equity, periods)
    gw_latest, _ = _first_valid_with_period(goodwill, periods)
    if eq_latest is not None and eq_latest <= 0:
        if gw_latest is not None and gw_latest > 0:
            rules.append(
                AuditRuleResult(
                    "③ 商誉减值敞口",
                    "RED",
                    f"资不抵债(商誉{_fmt_yi(gw_latest)})",
                    "股东权益已为负值（资不抵债）且账面仍存在商誉资产，存在严重减值与财务危机风险。",
                )
            )
        else:
            rules.append(
                AuditRuleResult(
                    "③ 商誉减值敞口",
                    "RED",
                    f"资不抵债(净资产{_fmt_yi(eq_latest)})",
                    "最新报告期股东权益为负值（资不抵债），资本安全垫已耗尽。",
                )
            )
    elif gw_a is not None and eq_a is not None and eq_a > 0:
        if gw_a < 0:
            rules.append(AuditRuleResult("③ 商誉减值敞口", "NA", "口径异常", "商誉科目出现负值异常，请核对原始报表。"))
        else:
            gw_pct = gw_a / eq_a * 100.0
            if gw_pct >= 30.0:
                rules.append(AuditRuleResult("③ 商誉减值敞口", "RED", f"占净资产 {gw_pct:.1f}%", "历史高溢价并购积累巨额商誉，存在年报突击减值暴雷风险。"))
            elif gw_pct >= 15.0:
                rules.append(AuditRuleResult("③ 商誉减值敞口", "YELLOW", f"占净资产 {gw_pct:.1f}%", "商誉占比偏高，需跟踪被并购子公司业绩承诺完成度。"))
            else:
                rules.append(AuditRuleResult("③ 商誉减值敞口", "GREEN", f"占净资产 {gw_pct:.1f}%", "商誉体量极低，几乎无并购商誉减值雷区。"))
    elif eq_latest is None:
        rules.append(AuditRuleResult("③ 商誉减值敞口", "NA", "--", "暂缺净资产与商誉报表科目。"))
    else:
        rules.append(AuditRuleResult("③ 商誉减值敞口", "GREEN", "无/极低", "最新财报未披露大额商誉科目。"))

    # Rule 4: 资产负债率 (Leverage — exempt banks/insurers/brokers from industrial debt thresholds!)
    debt_v, _ = _first_valid_with_period(debt_ratio, periods)
    if debt_v is not None:
        if is_fin_sector:
            rules.append(
                AuditRuleResult(
                    "④ 杠杆负债压力",
                    "NA",
                    f"金融豁免 ({debt_v:.1f}%)",
                    "银行/保险/券商天生以吸收存款、保费或客户保证金负债经营，不适用非金融企业 75% 杠杆红线（请关注资本充足率/净资本）。",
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
    cr_v, _ = _first_valid_with_period(curr_ratio, periods)
    if cr_v is not None:
        if cr_v < 0:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "NA", "口径异常", "流动比率为负值异常，请核对原始报表。"))
        elif cr_v < 1.0:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "RED", f"流动比率 {cr_v:.2f}", "流动资产不足以覆盖流动负债，短期流动性偏紧。"))
        elif cr_v < 1.5:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "YELLOW", f"流动比率 {cr_v:.2f}", "短期偿债安全垫一般，需关注短期借款到期节奏。"))
        else:
            rules.append(AuditRuleResult("⑤ 短期偿债垫", "GREEN", f"流动比率 {cr_v:.2f}", "流动资产对流动负债覆盖充足，短期流动性健康。"))
    else:
        rules.append(AuditRuleResult("⑤ 短期偿债垫", "NA", "--", "金融类或当前报表未列示流动比率。"))

    # Rule 6: 盈利质量 (Annualized ROE for Q1/H1/Q3 + Double-Negative Insolvency Guard!)
    roe_v, roe_p = _first_valid_with_period(roe, periods)
    gm_v, _ = _first_valid_with_period(gross_margin, periods)
    if eq_latest is not None and eq_latest <= 0:
        rules.append(
            AuditRuleResult(
                "⑥ 盈利护城河",
                "RED",
                f"资不抵债 / 毛利 {_fmt_pct(gm_v)}",
                "股东权益为负值，正值 ROE 属「负负得正」失真指标，实际盈利与资本状况高危。",
            )
        )
    elif roe_v is not None:
        if np_latest is not None and np_latest < 0 and roe_v > 0:
            rules.append(
                AuditRuleResult(
                    "⑥ 盈利护城河",
                    "RED",
                    f"亏损异常ROE / 毛利 {_fmt_pct(gm_v)}",
                    "归母净利润为负但 ROE 为正，属净资产异常导致的伪高 ROE。",
                )
            )
        else:
            factor, tag = _interim_roe_factor(roe_p)
            ann_roe = roe_v * factor
            roe_lbl = f"ROE {roe_v:.1f}%({tag}{ann_roe:.1f}%)" if tag else f"ROE {roe_v:.1f}%"
            if ann_roe >= 12.0:
                rules.append(AuditRuleResult("⑥ 盈利护城河", "GREEN", f"{roe_lbl} / 毛利 {_fmt_pct(gm_v)}", "年化净资产回报率优秀，具备较强资本回报与定价能力。"))
            elif ann_roe >= 5.0:
                rules.append(AuditRuleResult("⑥ 盈利护城河", "YELLOW", f"{roe_lbl} / 毛利 {_fmt_pct(gm_v)}", "年化盈利能力中等，需结合行业周期判断是否为阶段低谷。"))
            else:
                rules.append(AuditRuleResult("⑥ 盈利护城河", "RED", f"{roe_lbl} / 毛利 {_fmt_pct(gm_v)}", "年化资本回报率偏低，盈利能力承压。"))
    else:
        rules.append(AuditRuleResult("⑥ 盈利护城河", "NA", "--", "暂缺 ROE 数据。"))

    # Rule 7: 成长匹配度 (Revenue YoY vs Profit YoY — strictly same period!)
    ry, ny, _ = _pick_aligned_pair(rev_yoy, np_yoy, periods)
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
        rules.append(AuditRuleResult("⑦ 营收利润双核", "NA", "--", "暂缺同报告期同比增速数据。"))

    # Rule 8: 回款效率 (Accounts Receivable Days — reject negative anomalies!)
    ard, _ = _first_valid_with_period(ar_days, periods)
    if ard is not None:
        if ard < 0:
            rules.append(AuditRuleResult("⑧ 应收回款速度", "NA", f"口径异常({ard:.0f}天)", "应收账款周转天数为负值，可能因负营收或科目重分类，需人工核查。"))
        elif ard > 150.0:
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


def _validate_llm_base_url(raw_url: str) -> str:
    """Strict SSRF guard: allow only public HTTPS endpoints or local loopback (Ollama/vLLM)."""
    url = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("AI 接口 Base URL 格式无效。")
    is_loopback = host in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme == "http":
        if not is_loopback:
            raise ValueError("非本机 AI 接口必须使用 https://（仅 localhost / 127.0.0.1 允许 http://）。")
        return url
    if parsed.scheme != "https":
        raise ValueError("AI 接口仅支持 https:// 或本机 http://127.0.0.1。")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global and not is_loopback:
            raise ValueError("禁止向内网/链路本地 IP 发起 AI 请求。")
    except ValueError as exc:
        if "禁止" in str(exc):
            raise
    return url


ALLOWED_SUBSCRIPTION_AGENTS: dict[str, tuple[str, str]] = {
    "codex": ("codex", "ChatGPT / Codex 订阅 CLI (codex exec)"),
    "claude": ("claude", "Claude Code 订阅 CLI (claude -p)"),
    "gemini": ("gemini", "Google Gemini 订阅 CLI (gemini -p)"),
}


def _find_cli_binary(name: str) -> str | None:
    """Resolve official subscription CLI binary strictly from PATH or standard user bin dirs."""
    hit = shutil.which(name)
    if hit:
        return hit
    home = Path.home()
    for base in (home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        cand = base / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def detect_local_ai_agents() -> list[dict[str, Any]]:
    """Detect user-installed official subscription Agent CLIs (zero key / zero bypass)."""
    out: list[dict[str, Any]] = []
    for agent_id, (binary, label) in ALLOWED_SUBSCRIPTION_AGENTS.items():
        path = _find_cli_binary(binary)
        out.append({"id": agent_id, "binary": binary, "label": label, "installed": bool(path)})
    return out


def build_research_prompt(
    report: FinancialAuditReport,
    *,
    industry: str = "",
    backtest_summary: dict[str, Any] | None = None,
    compact: bool = False,
) -> str:
    """Build an institutional-grade structured research prompt usable by ANY subscription AI or API."""
    lines: list[str] = [
        f"标的：{report.name} ({report.code}) ｜ 行业：{industry or '未披露'} ｜ 最新财报期：{report.latest_period or '--'}",
        f"8 维客观财报排雷汇总：红灯预警 {report.red_count} 项 / 重点关注 {report.yellow_count} 项 / 稳健通过 {report.green_count} 项",
        "",
        "【一、8 维会计排雷明细】",
    ]
    for r in report.rules:
        lines.append(f"- [{r.status}] {r.dimension}：{r.metric_text} — {r.detail}")

    if not compact and report.summary_rows and report.periods:
        lines.append("")
        lines.append(f"【二、近 {len(report.periods)} 期核心公开财报科目】（报告期：{' / '.join(report.periods)}）")
        for lbl, vals in report.summary_rows[:10]:
            lines.append(f"- {lbl}：{' | '.join(vals)}")

    if backtest_summary:
        lines.append("")
        lines.append("【三、A 股真实规则防画饼回测快照（次日开盘/T+1/涨跌停/100股整手/费税滑点）】")
        lines.append(
            f"- 策略：{backtest_summary.get('strategy_desc', '--')} ｜ 区间：{backtest_summary.get('date_start', '')} ~ {backtest_summary.get('date_end', '')} ({backtest_summary.get('bars', 0)} 交易日)"
        )
        naive = backtest_summary.get("naive") or {}
        real = backtest_summary.get("realistic") or {}
        bh = backtest_summary.get("buy_hold") or {}
        lines.append(
            f"- 天真理论收益：{naive.get('total_return_pct', '--')}% ｜ A股铁闸实盘收益：{real.get('total_return_pct', '--')}%（水分蒸发 {backtest_summary.get('illusion_gap_pct', '--')}%）｜ 同期躺平持有：{bh.get('total_return_pct', '--')}%"
        )
        lines.append(
            f"- 实盘成交：{real.get('trades', 0)} 笔（胜率 {real.get('win_rate_pct', 0)}%，最大回撤 -{real.get('max_drawdown_pct', 0)}%，夏普 {real.get('sharpe', 0)}）｜ 30% 样本外盲测：{real.get('oos_return_pct', '--')}% [{backtest_summary.get('verdict_level', '--')}]"
        )

    if compact:
        header = (
            "你是一名严谨的注册会计师与机构财报风控分析师。"
            "请仅基于下方公开财报校验数据，用极简中文输出 3 点核心观察："
            "1) 财务健康最大亮点；2) 最值得警惕的会计或经营风险点；3) 下一季财报最该盯住的 1 个关键指标。"
            "严格禁止给出任何买入/卖出/持有建议或目标价，控制在 180 字以内。\n\n"
        )
    else:
        header = (
            "你是一名严谨的注册会计师（CPA）与量化风控分析师。"
            "请基于以下 AShare Terminal 拉取的真实公开财报与 A 股现实规则回测数据，用清晰中文输出 4 部分客观研判：\n"
            "1. 财务基本面最大亮点与护城河验证；\n"
            "2. 最需要警惕的 1–2 项会计/现金流/杠杆风险点（结合行业属性）；\n"
            "3. 量化回测水分来源解析（为什么天真理论与 A 股现实规则存在偏差，样本外表现说明什么）；\n"
            "4. 下一份财报最该紧盯的 2 个关键指标。\n"
            "合规红线：严格基于公开事实做客观分析，严禁给出买入/卖出/持有建议或目标价。\n\n"
        )
    return header + "\n".join(lines)


def get_ai_env_status() -> dict[str, Any]:
    """Return non-sensitive status of environment-level LLM & local subscription Agent CLIs."""
    has_ds = bool(os.getenv("DEEPSEEK_API_KEY"))
    has_oa = bool(os.getenv("OPENAI_API_KEY"))
    base_url = os.getenv("OPENAI_BASE_URL") or (
        "https://api.deepseek.com/v1" if has_ds else "https://api.openai.com/v1"
    )
    model = os.getenv("OPENAI_MODEL") or (
        "deepseek-chat" if "deepseek" in base_url else "gpt-4o-mini"
    )
    is_local = any(h in base_url.lower() for h in ("localhost", "127.0.0.1"))
    local_agents = detect_local_ai_agents()
    installed_agents = [a["id"] for a in local_agents if a["installed"]]
    return {
        "configured_via_env": has_ds or has_oa or is_local,
        "default_base_url": base_url,
        "default_model": model,
        "local_agents": local_agents,
        "default_subscription_agent": installed_agents[0] if installed_agents else "",
    }


def run_subscription_cli_brief(
    report: FinancialAuditReport,
    agent_id: str,
    *,
    industry: str = "",
    backtest_summary: dict[str, Any] | None = None,
) -> str:
    """Invoke a user's already-logged-in official subscription coding Agent CLI (read-only, zero shell=True)."""
    aid = agent_id.strip().lower()
    if aid not in ALLOWED_SUBSCRIPTION_AGENTS:
        raise ValueError(f"不支持的本机订阅 Agent：{agent_id}（仅允许 codex / claude / gemini）。")
    binary_name, label = ALLOWED_SUBSCRIPTION_AGENTS[aid]
    exe = _find_cli_binary(binary_name)
    if not exe:
        return (
            f"未在本机检测到 `{binary_name}` 命令行工具（{label}）。\n"
            "你可以：① 点击「📋 复制给订阅 AI」把结构化数据包直接粘贴进你正在用的 Claude / ChatGPT / Gemini / DeepSeek / Antigravity / Cursor；"
            "或 ② 切换至「API Key / 本地 Ollama」标签页。"
        )

    prompt = build_research_prompt(report, industry=industry, backtest_summary=backtest_summary, compact=True)
    tmp_out: Path | None = None
    try:
        if aid == "codex":
            fd, tmp_name = tempfile.mkstemp(prefix="ashare_codex_", suffix=".txt")
            os.close(fd)
            tmp_out = Path(tmp_name)
            cmd = [
                exe, "exec",
                "--sandbox", "read-only",
                "--skip-git-repo-check",
                "--ephemeral",
                "--color", "never",
                "-o", str(tmp_out),
                "-",
            ]
        elif aid == "claude":
            cmd = [exe, "-p", "--output-format", "text"]
        else:  # gemini
            cmd = [exe, "-p", ""]

        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=55,
            cwd=tempfile.gettempdir(),
            check=False,
        )
        text = ""
        if tmp_out and tmp_out.exists():
            text = tmp_out.read_text(encoding="utf-8", errors="ignore").strip()
        if not text:
            text = (proc.stdout or "").strip()
        if proc.returncode == 0 and text:
            return f"[{label} · 本机订阅额度直出]\n{text}"
        err_hint = (proc.stderr or proc.stdout or "").strip().splitlines()
        short_err = err_hint[-1][:140] if err_hint else f"退出码 {proc.returncode}"
        return (
            f"本机 `{binary_name}` 订阅 CLI 调用未成功（{short_err}）。\n"
            f"请确认你已在终端登录 `{binary_name}` 订阅账号，或直接点击「📋 复制给订阅 AI」粘贴进你的任意 AI 对话框使用。"
        )
    except subprocess.TimeoutExpired:
        return f"本机 `{binary_name}` 响应超时（>55s），建议改用「📋 复制给订阅 AI」粘贴到你的订阅聊天框中直接分析。"
    except Exception as exc:
        return f"本机 `{binary_name}` 调用异常 ({type(exc).__name__})，本地 8 维客观财报排雷不受影响。"
    finally:
        if tmp_out and tmp_out.exists():
            try:
                tmp_out.unlink()
            except Exception:
                pass


def run_ai_financial_brief(
    report: FinancialAuditReport,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    industry: str = "",
) -> str:
    """Optional OpenAI-compatible AI memo (supports DeepSeek / Qwen / Ollama / OpenAI)."""
    eff_key = (api_key or "").strip() or os.getenv("DEEPSEEK_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
    raw_base = (base_url or "").strip() or os.getenv("OPENAI_BASE_URL") or (
        "https://api.deepseek.com/v1" if (os.getenv("DEEPSEEK_API_KEY") or "deepseek" in (model or "").lower()) else "https://api.openai.com/v1"
    )
    eff_base = _validate_llm_base_url(raw_base)
    eff_model = (model or "").strip() or os.getenv("OPENAI_MODEL") or (
        "deepseek-chat" if "deepseek" in eff_base else "gpt-4o-mini"
    )

    is_local = any(h in eff_base.lower() for h in ("localhost", "127.0.0.1"))
    if not eff_key and not is_local:
        return (
            "尚未配置大模型 API Key（本地 8 维客观财报排雷已 100% 免费离线完成）。\n"
            "点击「⚙ 配置 AI 模式」：① 订阅用户可直接调用本机已登录的 Codex/Claude/Gemini CLI 或「📋 一键复制完整投研 Prompt」粘贴给任意订阅 AI（¥0 额外费）；② API 用户可填 DeepSeek/千问 Key 或本地 Ollama。"
        )

    prompt = build_research_prompt(report, industry=industry, compact=True)

    try:
        resp = httpx.post(
            f"{eff_base}/chat/completions",
            headers={
                "Authorization": f"Bearer {eff_key or 'ollama'}",
                "Content-Type": "application/json",
            },
            json={
                "model": eff_model,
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
        return f"AI 接口调用失败 ({type(exc).__name__})，请检查 API Key、Base URL 或模型名称（本地 8 维规则排雷不受影响）。"
