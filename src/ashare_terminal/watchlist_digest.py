"""Batch Watchlist Red-Flag Scanner + Post-Close Automated Digest Pusher.

Feature 1: Parallel batch scanning of up to 20 A-share/HK/US stocks into a unified
8-dimension financial red-flag + anti-hype backtest comparison matrix (Web / CLI / MCP / CSV / MD).

Feature 2: Zero-server-cost post-close digest generator & multi-channel webhook pusher
supporting Feishu (飞书), WeCom (企业微信), DingTalk (钉钉), Telegram, and generic HTTPS
webhooks (also runs natively on free GitHub Actions weekday schedules).

Strict compliance: objective public-data auditing only — NEVER outputs buy/sell calls.
Strict security: HTTPS-only public-host SSRF guard + zero secret logging/persistence.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import ipaddress
import math
import os
import re
import socket
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from .backtest import run_ashare_backtest
from .data_engine import MarketDataEngine, MarketSnapshot, SymbolNotFoundError
from .fin_audit import FinancialAuditReport, audit_financials

MAX_WATCHLIST_SIZE = 20
ALLOWED_STRATEGIES = {"MOM", "SMA", "RSI", "BOLL"}

DEFAULT_WATCHLIST: list[str] = [
    "600519",     # 贵州茅台（高价蓝筹·50万自适应起投）
    "688981",     # 中芯国际（科创±20%）
    "300750",     # 宁德时代（创业±20%）
    "601988",     # 中国银行（金融杠杆豁免）
    "000402",     # 金融街（房企不豁免对照）
    "002024",     # ST易购（ST ±5% + 排雷对照）
    "510300",     # 沪深300ETF（免印花税·非个股财报）
    "usNVDA.OQ",  # 英伟达（美股拆股复权·T+0）
]

WATCHLIST_PRESETS: dict[str, dict[str, Any]] = {
    "default": {
        "label": "默认 8 股照妖镜对照池",
        "desc": "覆盖主板高价股 / 科创±20% / 银行金融豁免 / 房企非豁免 / ST±5% / ETF / 美股",
        "symbols": list(DEFAULT_WATCHLIST),
    },
    "dividend": {
        "label": "红利金融电力稳健池",
        "desc": "四大行、险企、水电与煤炭高股息代表，校验金融豁免与现金流含金量",
        "symbols": ["601988", "601398", "600036", "601318", "600900", "601088"],
    },
    "tech": {
        "label": "科创双创高波动池",
        "desc": "±20% 涨跌停半导体/算力/新能源标的，检验动量策略水分蒸发差",
        "symbols": ["688981", "300750", "002594", "688256", "300308", "usNVDA.OQ"],
    },
    "risk": {
        "label": "财报排雷红绿对照组",
        "desc": "把稳健现金奶牛、金融豁免银行与高杠杆/ST 标的同表并排照妖",
        "symbols": ["600519", "601988", "000402", "002024"],
    },
}

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home", ".corp")
_BLOCKED_EXACT_HOSTS = {"localhost", "metadata.google.internal", "metadata", "169.254.169.254"}


def _beijing_now_str() -> str:
    tz_bj = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S")


def parse_watchlist_symbols(
    raw: str | list[str] | tuple[str, ...] | None,
    max_items: int = MAX_WATCHLIST_SIZE,
) -> list[str]:
    """Parse comma/newline/space-separated watchlist tickers, deduping while preserving order."""
    tokens: list[str] = []
    if raw is None:
        tokens = list(DEFAULT_WATCHLIST)
    elif isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,，;；\s\n\r]+", raw) if t.strip()]
    else:
        for item in raw:
            s = str(item or "").strip()
            if s:
                for sub in re.split(r"[,，;；\s\n\r]+", s):
                    if sub.strip():
                        tokens.append(sub.strip())

    seen: set[str] = set()
    cleaned: list[str] = []
    for tok in tokens:
        t = tok[:32]
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(t)

    if not cleaned:
        raise ValueError("自选股列表不能为空，请至少输入 1 个股票代码或中文简称。")
    if len(cleaned) > max_items:
        raise ValueError(f"单次批量扫描最多支持 {max_items} 只标的（当前 {len(cleaned)} 只），请分批体检以免触发公开行情源限流。")
    return cleaned


def _compute_health_score(rep: FinancialAuditReport) -> tuple[bool, int | None]:
    """Return (is_equity_audit, score_0_to_100_or_None) matching Web UI half-up rounding."""
    eff = rep.green_count + rep.yellow_count + rep.red_count
    is_non_stock = len(rep.rules) < 3 or eff == 0
    if is_non_stock:
        return False, None
    raw = (rep.green_count * 100 + rep.yellow_count * 62 + rep.red_count * 14) / max(1, eff)
    score = int(math.floor(raw + 0.5))
    return True, max(0, min(100, score))


def _rule_metric_by_prefix(rep: FinancialAuditReport, prefix: str) -> str:
    for r in rep.rules:
        if r.dimension.startswith(prefix):
            return r.metric_text
    return "--"


def scan_single_symbol(
    eng: MarketDataEngine,
    raw_symbol: str,
    *,
    strategy: str = "MOM",
    years: int = 5,
    include_backtest: bool = True,
) -> dict[str, Any]:
    """Audit + anti-hype backtest a single symbol cleanly without raising on per-symbol errors."""
    try:
        q, meta = eng.get_quote(raw_symbol, force=False)
        disp_name = (q.name if q else meta.display_name) or meta.pure_code
        prof = eng.get_company_profile(meta.tx_code, force=False)
        fin_df, fsrc = eng.get_financial_abstract(meta.tx_code, force=False)
        rep = audit_financials(fin_df, meta.pure_code, disp_name, fsrc, industry=prof.industry)

        is_equity_audit, score = _compute_health_score(rep)
        red_dims = [r.dimension for r in rep.rules if r.status == "RED"]
        yellow_dims = [r.dimension for r in rep.rules if r.status == "YELLOW"]
        exempt_dims = [r.dimension for r in rep.rules if r.status == "NA" and "豁免" in r.metric_text]

        trade_tag = "指数" if meta.is_index else ("T+1" if meta.t_plus_one else "T+0")
        lim_tag = f"±{round(meta.limit_pct * 100)}%" if meta.limit_pct > 0 else "无涨跌停"
        ccy = "$" if meta.market == "US" else ("HK$" if meta.market == "HK" else "¥")

        row: dict[str, Any] = {
            "ok": True,
            "input": raw_symbol,
            "symbol": meta.pure_code,
            "tx_code": meta.tx_code,
            "name": disp_name,
            "market": meta.market,
            "industry": prof.industry or "--",
            "price": round(float(q.price), 4) if q else None,
            "pct": round(float(q.pct), 2) if q else None,
            "currency_symbol": ccy,
            "trading_rule": f"{trade_tag} · {lim_tag}",
            "latest_period": rep.latest_period,
            "is_equity_audit": is_equity_audit,
            "health_score": score,
            "red_count": rep.red_count,
            "yellow_count": rep.yellow_count,
            "green_count": rep.green_count,
            "red_dims": red_dims,
            "yellow_dims": yellow_dims,
            "exempt_dims": exempt_dims,
            "key_metrics": {
                "cashflow": _rule_metric_by_prefix(rep, "①"),
                "debt": _rule_metric_by_prefix(rep, "④"),
                "roe": _rule_metric_by_prefix(rep, "⑥"),
                "growth": _rule_metric_by_prefix(rep, "⑦"),
            },
            "bt_naive_pct": None,
            "bt_real_pct": None,
            "bt_bh_pct": None,
            "bt_gap_pct": None,
            "bt_oos_pct": None,
            "bt_verdict": None,
            "bt_trades": None,
            "bt_fees": None,
            "bt_blocked": None,
            "kline_source": "",
            "error": "",
        }

        if include_backtest:
            try:
                df, ksrc = eng.get_kline(meta.tx_code, years=years, force=False, adjust="hfq_ratio")
                row["kline_source"] = ksrc
                if len(df) >= 80:
                    bt = run_ashare_backtest(df, meta, disp_name, strategy=strategy, params=[])
                    row["bt_naive_pct"] = round(float(bt.naive.total_return_pct), 2)
                    row["bt_real_pct"] = round(float(bt.realistic.total_return_pct), 2)
                    row["bt_bh_pct"] = round(float(bt.buy_hold.total_return_pct), 2)
                    row["bt_gap_pct"] = round(float(bt.illusion_gap_pct), 2)
                    row["bt_oos_pct"] = round(float(bt.realistic.oos_return_pct), 2)
                    row["bt_verdict"] = bt.verdict_level
                    row["bt_trades"] = int(bt.realistic.trades)
                    row["bt_fees"] = round(float(bt.realistic.total_fees_yuan), 2)
                    row["bt_blocked"] = int(bt.realistic.blocked_buys + bt.realistic.blocked_sells)
                else:
                    row["bt_verdict"] = "SHORT"
            except Exception as bt_exc:
                row["bt_verdict"] = "ERR"
                row["error"] = f"回测跳过: {type(bt_exc).__name__}"

        return row
    except SymbolNotFoundError as exc:
        return {
            "ok": False,
            "input": raw_symbol,
            "symbol": raw_symbol,
            "tx_code": "",
            "name": raw_symbol,
            "market": "--",
            "industry": "--",
            "price": None,
            "pct": None,
            "currency_symbol": "¥",
            "trading_rule": "--",
            "latest_period": "--",
            "is_equity_audit": False,
            "health_score": None,
            "red_count": 0,
            "yellow_count": 0,
            "green_count": 0,
            "red_dims": [],
            "yellow_dims": [],
            "exempt_dims": [],
            "key_metrics": {},
            "bt_naive_pct": None,
            "bt_real_pct": None,
            "bt_bh_pct": None,
            "bt_gap_pct": None,
            "bt_oos_pct": None,
            "bt_verdict": None,
            "bt_trades": None,
            "bt_fees": None,
            "bt_blocked": None,
            "kline_source": "",
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "ok": False,
            "input": raw_symbol,
            "symbol": raw_symbol,
            "tx_code": "",
            "name": raw_symbol,
            "market": "--",
            "industry": "--",
            "price": None,
            "pct": None,
            "currency_symbol": "¥",
            "trading_rule": "--",
            "latest_period": "--",
            "is_equity_audit": False,
            "health_score": None,
            "red_count": 0,
            "yellow_count": 0,
            "green_count": 0,
            "red_dims": [],
            "yellow_dims": [],
            "exempt_dims": [],
            "key_metrics": {},
            "bt_naive_pct": None,
            "bt_real_pct": None,
            "bt_bh_pct": None,
            "bt_gap_pct": None,
            "bt_oos_pct": None,
            "bt_verdict": None,
            "bt_trades": None,
            "bt_fees": None,
            "bt_blocked": None,
            "kline_source": "",
            "error": f"拉取异常 ({type(exc).__name__})",
        }


def scan_watchlist(
    eng: MarketDataEngine,
    symbols: str | list[str] | tuple[str, ...] | None = None,
    *,
    strategy: str = "MOM",
    years: int = 5,
    include_backtest: bool = True,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Batch-audit & anti-hype backtest a watchlist concurrently with polite rate pacing."""
    clean_syms = parse_watchlist_symbols(symbols, max_items=MAX_WATCHLIST_SIZE)
    strat = (strategy or "MOM").upper().strip()
    if strat not in ALLOWED_STRATEGIES:
        strat = "MOM"
    yrs = max(1, min(10, int(years)))
    workers = max(1, min(max_workers, len(clean_syms), 4))

    if workers == 1:
        rows = [
            scan_single_symbol(eng, sym, strategy=strat, years=yrs, include_backtest=include_backtest)
            for sym in clean_syms
        ]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                pool.submit(
                    scan_single_symbol,
                    eng,
                    sym,
                    strategy=strat,
                    years=yrs,
                    include_backtest=include_backtest,
                )
                for sym in clean_syms
            ]
            rows = [f.result() for f in futs]

    ok_rows = [r for r in rows if r["ok"]]
    eq_rows = [r for r in ok_rows if r["is_equity_audit"]]
    red_rows = [r for r in eq_rows if r["red_count"] > 0]
    clean_rows = [r for r in eq_rows if r["red_count"] == 0]
    gaps = [r["bt_gap_pct"] for r in ok_rows if r["bt_gap_pct"] is not None]
    avg_gap = round(sum(gaps) / len(gaps), 2) if gaps else None
    fail_bt_count = sum(1 for r in ok_rows if r["bt_verdict"] == "FAIL")

    return {
        "generated_at": _beijing_now_str(),
        "strategy": strat,
        "years": yrs,
        "include_backtest": include_backtest,
        "symbols": clean_syms,
        "summary": {
            "total": len(rows),
            "ok_count": len(ok_rows),
            "error_count": len(rows) - len(ok_rows),
            "equity_audited": len(eq_rows),
            "red_alert_stocks": len(red_rows),
            "clean_stocks": len(clean_rows),
            "non_equity_count": len(ok_rows) - len(eq_rows),
            "avg_illusion_gap_pct": avg_gap,
            "bt_fail_count": fail_bt_count,
        },
        "items": rows,
        "disclaimer": "声明：本表完全基于公开行情与定期财报数据自动核算，仅用于客观财报排雷与回测防偏教学，不构成任何投资建议。",
    }


def _fmt_pct_cell(val: float | None) -> str:
    if val is None:
        return "--"
    return f"{val:+.2f}%"


def build_watchlist_csv(scan_result: dict[str, Any]) -> bytes:
    """Export batch watchlist scan result to UTF-8 BOM CSV (Excel/Numbers native)."""
    buf = io.StringIO()
    fieldnames = [
        "代码", "名称", "市场", "行业", "现价", "涨跌幅%", "交易规则", "最新财报期",
        "财报健康分", "红灯数", "黄灯数", "绿灯数", "触雷维度", "现金流/负债/ROE",
        "天真收益%", "A股现实收益%", "水分蒸发差%", "30%样本外%", "策略结论", "同期持有%", "备注",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for it in scan_result.get("items", []):
        km = it.get("key_metrics") or {}
        metrics_txt = " / ".join(x for x in (km.get("cashflow"), km.get("debt"), km.get("roe")) if x and x != "--") or "--"
        writer.writerow(
            {
                "代码": it.get("symbol", ""),
                "名称": it.get("name", ""),
                "市场": it.get("market", ""),
                "行业": it.get("industry", ""),
                "现价": it.get("price") if it.get("price") is not None else "--",
                "涨跌幅%": it.get("pct") if it.get("pct") is not None else "--",
                "交易规则": it.get("trading_rule", "--"),
                "最新财报期": it.get("latest_period", "--"),
                "财报健康分": it.get("health_score") if it.get("health_score") is not None else "N/A",
                "红灯数": it.get("red_count", 0),
                "黄灯数": it.get("yellow_count", 0),
                "绿灯数": it.get("green_count", 0),
                "触雷维度": "、".join(it.get("red_dims") or []) or ("无" if it.get("is_equity_audit") else "非A股个股"),
                "现金流/负债/ROE": metrics_txt,
                "天真收益%": it.get("bt_naive_pct") if it.get("bt_naive_pct") is not None else "--",
                "A股现实收益%": it.get("bt_real_pct") if it.get("bt_real_pct") is not None else "--",
                "水分蒸发差%": it.get("bt_gap_pct") if it.get("bt_gap_pct") is not None else "--",
                "30%样本外%": it.get("bt_oos_pct") if it.get("bt_oos_pct") is not None else "--",
                "策略结论": it.get("bt_verdict") or "--",
                "同期持有%": it.get("bt_bh_pct") if it.get("bt_bh_pct") is not None else "--",
                "备注": it.get("error") or ("金融豁免" if it.get("exempt_dims") else "正常"),
            }
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def build_digest_markdown(
    scan_result: dict[str, Any],
    market_snap: MarketSnapshot | dict[str, Any] | None = None,
) -> str:
    """Build a crisp, compliance-safe post-close Markdown digest for Feishu/WeCom/DingTalk/TG/CLI."""
    ts = scan_result.get("generated_at") or _beijing_now_str()
    strat = scan_result.get("strategy", "MOM")
    yrs = scan_result.get("years", 5)
    summary = scan_result.get("summary") or {}
    items = list(scan_result.get("items") or [])

    lines: list[str] = [
        f"# 🛡️ AShare 盘后自选股排雷 & 策略照妖镜日报",
        f"> 时间：{ts} (北京时间) ｜ 策略口径：`{strat} · {yrs}Y`（次日开盘/T+1/涨跌停/100股整手/费税）｜ 数据源：零 Key 公开渠道",
        "",
    ]

    # Optional Market Breadth Overview
    if market_snap is not None:
        m = asdict(market_snap) if hasattr(market_snap, "__dataclass_fields__") else dict(market_snap)
        up_t = m.get("up_total", 0)
        dn_t = m.get("down_total", 0)
        idx_bits: list[str] = []
        for idx in (m.get("indices") or [])[:5]:
            idx_bits.append(f"{idx.get('name', '')} {float(idx.get('pct', 0)):+.2f}%")
        sec_bits: list[str] = []
        for sec in (m.get("sectors") or [])[:3]:
            lead = f"({sec.get('lead_stock')})" if sec.get("lead_stock") else ""
            sec_bits.append(f"{sec.get('name', '')} {float(sec.get('pct', 0)):+.2f}%{lead}")
        lines.append("## 1. 大盘与行业脉搏")
        lines.append(f"- **全市场涨跌**：上涨 `{up_t}` 家 / 下跌 `{dn_t}` 家")
        if idx_bits:
            lines.append(f"- **核心指数**：{' ｜ '.join(idx_bits)}")
        if sec_bits:
            lines.append(f"- **领涨前三行业**：{' ｜ '.join(sec_bits)}")
        lines.append("")

    # Watchlist Summary KPIs
    avg_gap_val = summary.get("avg_illusion_gap_pct")
    if avg_gap_val is None:
        avg_gap_txt = "--"
    elif avg_gap_val >= 0:
        avg_gap_txt = f"-{abs(avg_gap_val):.2f}%"
    else:
        avg_gap_txt = f"+{abs(avg_gap_val):.2f}%"
    lines.append("## 2. 自选股批量排雷 & 策略水分总表")
    lines.append(
        f"- 共体检 **{summary.get('ok_count', 0)}/{summary.get('total', 0)}** 只标的："
        f"🔴 触发财报红灯 **{summary.get('red_alert_stocks', 0)}** 只 ｜ "
        f"🟢 0 红灯稳健 **{summary.get('clean_stocks', 0)}** 只 ｜ "
        f"平均回测水分蒸发 **{avg_gap_txt}** ｜ 样本外不及格(FAIL) **{summary.get('bt_fail_count', 0)}** 只"
    )
    lines.append("")
    lines.append("| 标的 | 现价/涨跌 | 财报健康分 | 红/黄/绿 | 天真收益 | A股现实 | 水分蒸发 | 30%样本外 | 结论 |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")

    # Sort table: red_count desc, then error last, then health_score asc
    sorted_items = sorted(
        items,
        key=lambda r: (
            0 if r.get("ok") else 1,
            -int(r.get("red_count", 0)),
            999 if r.get("health_score") is None else int(r["health_score"]),
        ),
    )

    for it in sorted_items:
        name_code = f"{it.get('name', '')} `{it.get('symbol', '')}`"
        if not it.get("ok"):
            lines.append(f"| {name_code} | -- | -- | -- | -- | -- | -- | -- | ⚠ {it.get('error', '失败')} |")
            continue
        px = f"{it['currency_symbol']}{it['price']:.2f} ({_fmt_pct_cell(it['pct'])})" if it.get("price") is not None else "--"
        score_txt = f"**{it['health_score']}**" if it.get("health_score") is not None else "N/A"
        ryg = f"🔴{it['red_count']} 🟡{it['yellow_count']} 🟢{it['green_count']}" if it.get("is_equity_audit") else "非A股个股"
        gap_txt = f"-{abs(it['bt_gap_pct']):.2f}%" if (it.get("bt_gap_pct") is not None and it["bt_gap_pct"] >= 0) else (
            f"+{abs(it['bt_gap_pct']):.2f}%" if it.get("bt_gap_pct") is not None else "--"
        )
        verdict = it.get("bt_verdict") or "--"
        lines.append(
            f"| {name_code} | {px} | {score_txt} | {ryg} | {_fmt_pct_cell(it.get('bt_naive_pct'))} | "
            f"{_fmt_pct_cell(it.get('bt_real_pct'))} | {gap_txt} | {_fmt_pct_cell(it.get('bt_oos_pct'))} | `{verdict}` |"
        )

    lines.append("")
    lines.append("## 3. 重点风险提示（客观会计与回测口径）")
    red_alerts = [it for it in sorted_items if it.get("ok") and it.get("red_count", 0) > 0]
    if red_alerts:
        for it in red_alerts:
            dims = "、".join(it.get("red_dims") or [])
            lines.append(
                f"- 🔴 **{it['name']} ({it['symbol']})**（报告期 {it['latest_period']}，健康分 {it['health_score']}）：触发 {it['red_count']} 项红灯 → {dims}"
            )
    else:
        lines.append("- 🟢 本次体检自选池中，所有 A 股个股均未触发 8 维财务红灯预警。")

    high_gap = [
        it for it in sorted_items
        if it.get("ok") and it.get("bt_gap_pct") is not None and (it["bt_gap_pct"] >= 10.0 or it.get("bt_verdict") == "FAIL")
    ]
    if high_gap:
        for it in high_gap[:6]:
            lines.append(
                f"- ⚠ **{it['name']} ({it['symbol']})** `{strat}` 策略水分提示：天真 {_fmt_pct_cell(it['bt_naive_pct'])} → A股现实 {_fmt_pct_cell(it['bt_real_pct'])}（30%样本外 {_fmt_pct_cell(it['bt_oos_pct'])} · `{it.get('bt_verdict')}`）"
            )

    lines.append("")
    lines.append(f"> {scan_result.get('disclaimer', '声明：仅作客观财报排雷与回测防偏教学，不构成任何投资建议。')}")
    return "\n".join(lines)


def _is_forbidden_ip(ip_str: str, *, allow_loopback: bool = False) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if allow_loopback and ip.is_loopback:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _validate_webhook_url(raw_url: str, *, allow_loopback: bool = False, check_dns: bool = False) -> str:
    """Strict SSRF guard for outbound webhook pushes (public HTTPS only)."""
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("Webhook URL 不能为空。")
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Webhook URL 缺少合法域名。")

    is_loopback_host = host in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme == "http":
        if not (allow_loopback and is_loopback_host):
            raise ValueError("Webhook 推送必须使用 https:// 公网地址，禁止明文 http:// 或内网地址。")
    elif parsed.scheme != "https":
        raise ValueError("Webhook 推送仅支持 https:// 协议。")

    if not (allow_loopback and is_loopback_host):
        if host in _BLOCKED_EXACT_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
            raise ValueError("禁止向本机、内网域名或云元数据地址发起 Webhook 推送。")

    try:
        if _is_forbidden_ip(host, allow_loopback=allow_loopback):
            raise ValueError("禁止向内网、回环或链路本地 IP 发起 Webhook 推送。")
    except ValueError as exc:
        if "禁止" in str(exc):
            raise

    if check_dns and not (allow_loopback and is_loopback_host):
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            for info in infos:
                addr = info[4][0]
                if _is_forbidden_ip(addr, allow_loopback=False):
                    raise ValueError("Webhook 域名解析至受限内网 IP，已触发 SSRF 拦截。")
        except socket.gaierror:
            # Let httpx report the clean network resolution failure without leaking internals
            pass

    return url


def detect_webhook_channel(url: str) -> str:
    """Auto-detect Feishu / WeCom / DingTalk / Telegram / Generic webhook from hostname."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "qyapi.weixin.qq.com" in host:
        return "wecom"
    if "oapi.dingtalk.com" in host:
        return "dingtalk"
    if "api.telegram.org" in host:
        return "telegram"
    return "generic"


def _trim_utf8_bytes(text: str, max_bytes: int) -> str:
    enc = text.encode("utf-8")
    if len(enc) <= max_bytes:
        return text
    suffix = "\n\n...(内容较长已自动精简)"
    limit = max(64, max_bytes - len(suffix.encode("utf-8")))
    cut = enc[:limit].decode("utf-8", errors="ignore")
    return cut.rstrip() + suffix


def _build_feishu_card_payload(title: str, markdown_text: str) -> dict[str, Any]:
    # Feishu card lark_md prefers compact bold/bullet syntax over raw pipe tables
    body_lines = []
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            body_lines.append(f"**{line[3:].strip()}**")
        else:
            body_lines.append(line)
    body = _trim_utf8_bytes("\n".join(body_lines).strip(), 12000)
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "indigo",
            },
            "elements": [
                {"tag": "markdown", "content": body},
            ],
        },
    }


def _build_webhook_payload(channel: str, title: str, markdown_text: str) -> dict[str, Any]:
    if channel == "feishu":
        return _build_feishu_card_payload(title, markdown_text)
    if channel == "wecom":
        return {
            "msgtype": "markdown",
            "markdown": {"content": _trim_utf8_bytes(markdown_text, 4050)},
        }
    if channel == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": _trim_utf8_bytes(markdown_text, 16000)},
        }
    return {
        "title": title,
        "markdown": markdown_text,
        "source": "ashare-terminal",
        "generated_at": _beijing_now_str(),
    }


def push_digest_webhook(
    markdown_text: str,
    *,
    webhook_url: str = "",
    channel: str = "auto",
    telegram_bot_token: str = "",
    telegram_chat_id: str = "",
    title: str = "AShare 盘后自选股排雷与策略体检",
    allow_loopback: bool = False,
) -> list[dict[str, Any]]:
    """Push Markdown digest to Feishu / WeCom / DingTalk / Telegram / Generic HTTPS webhook.

    Never echoes secrets or raw webhook URLs in returned dicts or raised errors.
    """
    results: list[dict[str, Any]] = []
    clean_url = (webhook_url or "").strip()
    tg_token = (telegram_bot_token or "").strip()
    tg_chat = (telegram_chat_id or "").strip()

    if not clean_url and not (tg_token and tg_chat):
        raise ValueError("未配置推送目标：请提供 Webhook URL（飞书/企微/钉钉）或 Telegram Bot Token + Chat ID。")

    if clean_url:
        validated = _validate_webhook_url(clean_url, allow_loopback=allow_loopback, check_dns=True)
        eff_ch = detect_webhook_channel(validated) if channel == "auto" else channel.lower().strip()
        payload = _build_webhook_payload(eff_ch, title, markdown_text)
        try:
            resp = httpx.post(validated, json=payload, timeout=15.0)
            ok = 200 <= resp.status_code < 300
            detail = f"HTTP {resp.status_code}"
            try:
                j = resp.json()
                if isinstance(j, dict):
                    if eff_ch == "feishu" and j.get("code", 0) not in (0, None):
                        ok = False
                        detail = f"飞书返回错误 code={j.get('code')} ({str(j.get('msg', ''))[:60]})"
                    elif eff_ch in {"wecom", "dingtalk"} and j.get("errcode", 0) not in (0, None):
                        ok = False
                        detail = f"{eff_ch} 返回错误 errcode={j.get('errcode')} ({str(j.get('errmsg', ''))[:60]})"
            except Exception:
                pass
            results.append({"channel": eff_ch, "ok": ok, "detail": detail})
        except Exception as exc:
            results.append({"channel": eff_ch, "ok": False, "detail": f"网络推送异常 ({type(exc).__name__})"})

    if tg_token and tg_chat:
        if not re.fullmatch(r"[0-9A-Za-z:_-]{16,128}", tg_token):
            raise ValueError("Telegram Bot Token 格式无效。")
        if not re.fullmatch(r"[-@0-9A-Za-z_]{2,64}", tg_chat):
            raise ValueError("Telegram Chat ID 格式无效。")
        tg_url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
        tg_text = markdown_text[:3950] + ("\n...(已精简)" if len(markdown_text) > 3950 else "")
        try:
            resp = httpx.post(
                tg_url,
                json={"chat_id": tg_chat, "text": tg_text, "disable_web_page_preview": True},
                timeout=15.0,
            )
            ok = 200 <= resp.status_code < 300
            detail = f"HTTP {resp.status_code}"
            try:
                j = resp.json()
                if isinstance(j, dict) and j.get("ok") is False:
                    ok = False
                    detail = f"Telegram 错误: {str(j.get('description', ''))[:80]}"
            except Exception:
                pass
            results.append({"channel": "telegram", "ok": ok, "detail": detail})
        except Exception as exc:
            results.append({"channel": "telegram", "ok": False, "detail": f"Telegram 推送异常 ({type(exc).__name__})"})

    return results


def resolve_env_webhooks() -> tuple[list[str], str, str]:
    """Read optional webhook URLs and Telegram creds from standard environment variables."""
    urls: list[str] = []
    for env_key in ("ASHARE_WEBHOOK_URL", "FEISHU_WEBHOOK_URL", "WECOM_WEBHOOK_URL", "DINGTALK_WEBHOOK_URL"):
        v = os.getenv(env_key, "").strip()
        if v and v not in urls:
            urls.append(v)
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    return urls, tg_token, tg_chat


def run_daily_digest(
    eng: MarketDataEngine,
    symbols: str | list[str] | None = None,
    *,
    strategy: str = "MOM",
    years: int = 5,
    include_market: bool = True,
    webhook_url: str = "",
    telegram_bot_token: str = "",
    telegram_chat_id: str = "",
    out_md_path: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """End-to-end daily post-close digest runner (used by `--digest` CLI, Web push, & GitHub Actions)."""
    raw_syms = symbols if symbols is not None else (os.getenv("ASHARE_WATCHLIST", "").strip() or DEFAULT_WATCHLIST)
    market_snap: MarketSnapshot | None = None
    if include_market:
        try:
            market_snap = eng.get_market_snapshot(force=False)
        except Exception:
            market_snap = None

    scan_res = scan_watchlist(eng, raw_syms, strategy=strategy, years=years, include_backtest=True)
    md = build_digest_markdown(scan_res, market_snap=market_snap)

    saved_path = ""
    if out_md_path:
        p = Path(out_md_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
        saved_path = str(p)

    push_results: list[dict[str, Any]] = []
    if not dry_run:
        env_urls, env_tg_token, env_tg_chat = resolve_env_webhooks()
        urls = [webhook_url.strip()] if webhook_url.strip() else env_urls
        eff_tg_token = telegram_bot_token.strip() or env_tg_token
        eff_tg_chat = telegram_chat_id.strip() or env_tg_chat

        for u in urls:
            push_results.extend(push_digest_webhook(md, webhook_url=u))
        if eff_tg_token and eff_tg_chat:
            push_results.extend(
                push_digest_webhook(md, telegram_bot_token=eff_tg_token, telegram_chat_id=eff_tg_chat)
            )

    return {
        "scan": scan_res,
        "markdown": md,
        "saved_path": saved_path,
        "dry_run": dry_run,
        "push_results": push_results,
    }
