"""Zero-dependency Model Context Protocol (MCP) stdio server for AShare Terminal.

Allows ANY subscription AI coding agent (Antigravity, Claude Code, Cursor, Codex,
Windsurf, Cline) to natively invoke live zero-key A-share data, anti-hype backtests,
8-dimension financial audits, and 90-sector constituent lookups using the user's
existing AI subscription — ZERO extra API keys required!
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from typing import Any

import httpx

from . import __version__
from .backtest import run_ashare_backtest
from .data_engine import MarketDataEngine, SymbolNotFoundError
from .fin_audit import audit_financials, build_research_prompt
from .watchlist_digest import build_digest_markdown, scan_watchlist

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "ashare_check_stock",
        "description": (
            "Run a complete 1-shot A-share/HK/US stock inspection: true multiplicative-adjusted "
            "anti-hype backtest (Naive vs A-share realistic T+1/limit/100-share-lot/fee engine + 30% OOS blind test) "
            "AND 8-dimension objective financial red-flag audit (with bank/broker/insurer exemption & interim ROE annualization). "
            "Returns structured factual data ready for deep CPA/quant analysis by the active AI agent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Stock code, Chinese name, Pinyin, HK, or US ticker (e.g. 600519, 贵州茅台, 688981, NVDA)."},
                "strategy": {"type": "string", "enum": ["MOM", "SMA", "RSI", "BOLL"], "default": "MOM"},
                "years": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "ashare_backtest",
        "description": "Run a custom-parameter A-share anti-hype strategy backtest comparing Naive vs Realistic A-share rules vs Buy & Hold.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Stock code or name (e.g. 688981, 茅台, 510300)."},
                "strategy": {"type": "string", "enum": ["MOM", "SMA", "RSI", "BOLL"], "default": "MOM"},
                "params": {"type": "string", "description": "Optional comma-separated params, e.g. '20,60' for SMA or '14,25,75' for RSI.", "default": ""},
                "years": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "ashare_financial_audit",
        "description": "Run the 8-dimension objective financial red-flag audit + 5-period financial abstract on an A-share stock.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "A-share stock code or Chinese name (e.g. 600519, 601988, 000402)."},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "ashare_market_overview",
        "description": "Fetch live zero-key A-share market breadth (up/down counts), major indices, top gaining sectors with live lead stocks, and capital flows.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ashare_sector_stocks",
        "description": "Look up the live top-gaining stock and related A-share ETFs/leaders for any of the 90 THS industry sectors (e.g. 小家电, 半导体, 计算机设备, 电力).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sector_name": {"type": "string", "description": "Chinese industry sector name (e.g. 小家电, 半导体, 电力)."},
            },
            "required": ["sector_name"],
        },
    },
    {
        "name": "ashare_scan_watchlist",
        "description": (
            "Batch-audit and anti-hype backtest up to 20 A-share/HK/US stocks in parallel. "
            "Returns a sortable comparison matrix (8-dimension red/yellow/green flags, health score, "
            "Naive vs Realistic A-share return, illusion gap, 30% OOS verdict) plus a compliance-safe Markdown digest."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "string",
                    "description": "Comma-separated stock codes or Chinese names (up to 20, e.g. '600519,688981,601988,002024'). Omit or pass 'default' for the built-in 8-stock showcase pool.",
                    "default": "default",
                },
                "strategy": {"type": "string", "enum": ["MOM", "SMA", "RSI", "BOLL"], "default": "MOM"},
                "years": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                "include_backtest": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "ashare_publish_memo",
        "description": (
            "Push the active AI agent's own objective research memo directly into the running local "
            "AShare Web workbench (http://127.0.0.1:8765) so the user sees it live in their browser UI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Stock code or name (e.g. 600519)."},
                "memo": {"type": "string", "description": "Objective research summary written by the current AI agent (no buy/sell advice)."},
                "agent_name": {"type": "string", "description": "Display name of the active AI agent (e.g. Antigravity, Cursor, Claude Code).", "default": "当前对话 AI"},
                "port": {"type": "integer", "description": "Local web workbench port (default 8765).", "default": 8765},
            },
            "required": ["symbol", "memo"],
        },
    },
]


def _parse_params_str(raw: str) -> list[float]:
    if not raw or not raw.strip():
        return []
    return [float(x.strip()) for x in raw.replace(" ", ",").split(",") if x.strip()]


def build_stock_brief_bundle(
    eng: MarketDataEngine,
    symbol: str,
    strategy: str = "MOM",
    years: int = 5,
    params_raw: str = "",
) -> dict[str, Any]:
    """Shared deterministic research bundle for both MCP tools and `--brief` CLI."""
    strat = (strategy or "MOM").upper().strip()
    if strat not in {"MOM", "SMA", "RSI", "BOLL"}:
        strat = "MOM"
    yrs = max(1, min(10, int(years)))
    params = _parse_params_str(params_raw)

    q, meta = eng.get_quote(symbol, force=False)
    disp_name = (q.name if q else meta.display_name) or meta.pure_code
    prof = eng.get_company_profile(meta.tx_code, force=False)
    fin_df, fsrc = eng.get_financial_abstract(meta.tx_code, force=False)
    rep = audit_financials(fin_df, meta.pure_code, disp_name, fsrc, industry=prof.industry)

    bt_dict: dict[str, Any] | None = None
    kline_src = ""
    try:
        df, kline_src = eng.get_kline(meta.tx_code, years=yrs, force=False, adjust="hfq_ratio")
        if len(df) >= 80:
            bt_res = run_ashare_backtest(df, meta, disp_name, strategy=strat, params=params)
            bt_dict = asdict(bt_res)
            # Omit huge equity curves from agent text payload to save context tokens
            for k in ("dates",):
                bt_dict.pop(k, None)
            for track in ("naive", "realistic", "buy_hold"):
                if track in bt_dict and isinstance(bt_dict[track], dict):
                    bt_dict[track].pop("equity_curve", None)
            bt_dict["trade_log_sample"] = bt_dict.pop("trade_log", [])[-8:]
    except Exception as exc:
        bt_dict = {"error": str(exc)}

    prompt_md = build_research_prompt(
        rep,
        industry=prof.industry,
        backtest_summary=(bt_dict if bt_dict and "error" not in bt_dict else None),
        compact=False,
    )
    return {
        "symbol": meta.pure_code,
        "tx_code": meta.tx_code,
        "name": disp_name,
        "market": meta.market,
        "industry": prof.industry,
        "quote": asdict(q) if q else None,
        "trading_rules": {
            "t_plus_one": meta.t_plus_one,
            "limit_pct": meta.limit_pct,
            "stamp_tax_rate": meta.stamp_tax_rate,
            "is_etf": meta.is_etf,
            "is_index": meta.is_index,
        },
        "kline_source": kline_src,
        "backtest": bt_dict,
        "financial_audit": asdict(rep),
        "structured_prompt": prompt_md,
    }


def _call_tool(eng: MarketDataEngine, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "ashare_check_stock":
        sym = str(args.get("symbol", "")).strip()
        if not sym:
            raise ValueError("symbol is required")
        return build_stock_brief_bundle(
            eng,
            sym,
            strategy=str(args.get("strategy", "MOM")),
            years=int(args.get("years", 5)),
        )

    if name == "ashare_backtest":
        sym = str(args.get("symbol", "")).strip()
        if not sym:
            raise ValueError("symbol is required")
        q, meta = eng.get_quote(sym, force=False)
        yrs = max(1, min(10, int(args.get("years", 5))))
        strat = str(args.get("strategy", "MOM")).upper().strip()
        params = _parse_params_str(str(args.get("params", "")))
        df, src = eng.get_kline(meta.tx_code, years=yrs, force=False, adjust="hfq_ratio")
        res = run_ashare_backtest(df, meta, (q.name if q else meta.pure_code), strategy=strat, params=params)
        d = asdict(res)
        d.pop("dates", None)
        for track in ("naive", "realistic", "buy_hold"):
            d[track].pop("equity_curve", None)
        d["trade_log"] = d["trade_log"][-12:]
        d["kline_source"] = src
        return d

    if name == "ashare_financial_audit":
        sym = str(args.get("symbol", "")).strip()
        if not sym:
            raise ValueError("symbol is required")
        q, meta = eng.get_quote(sym, force=False)
        prof = eng.get_company_profile(meta.tx_code, force=False)
        fin_df, fsrc = eng.get_financial_abstract(meta.tx_code, force=False)
        rep = audit_financials(fin_df, meta.pure_code, (q.name if q else meta.pure_code), fsrc, industry=prof.industry)
        return {"industry": prof.industry, "report": asdict(rep)}

    if name == "ashare_market_overview":
        snap = eng.get_market_snapshot(force=False)
        return {
            "updated_at": snap.updated_at,
            "source": snap.source,
            "up_total": snap.up_total,
            "down_total": snap.down_total,
            "indices": [asdict(q) for q in snap.indices[:8]],
            "top_sectors": [asdict(s) for s in snap.sectors[:12]],
            "bottom_sectors": [asdict(s) for s in snap.sectors[-6:]],
        }

    if name == "ashare_sector_stocks":
        sec = str(args.get("sector_name", "")).strip()
        if not sec:
            raise ValueError("sector_name is required")
        return eng.get_sector_stocks(sec, limit=8)

    if name == "ashare_scan_watchlist":
        raw_syms = args.get("symbols")
        syms = None if (raw_syms is None or str(raw_syms).strip().lower() in {"", "default"}) else raw_syms
        res = scan_watchlist(
            eng,
            syms,
            strategy=str(args.get("strategy", "MOM")),
            years=int(args.get("years", 5)),
            include_backtest=bool(args.get("include_backtest", True)),
        )
        res["markdown_digest"] = build_digest_markdown(res)
        return res

    if name == "ashare_publish_memo":
        sym = str(args.get("symbol", "")).strip()
        memo = str(args.get("memo", "")).strip()
        agent_name = str(args.get("agent_name", "当前对话 AI")).strip() or "当前对话 AI"
        port = int(args.get("port", 8765))
        if not (1024 <= port <= 65535):
            raise ValueError("port out of range")
        r = httpx.post(
            f"http://127.0.0.1:{port}/api/audit/memo",
            json={"symbol": sym, "memo": memo, "agent_name": agent_name},
            timeout=5.0,
        )
        return {"published": r.status_code == 200, "status_code": r.status_code, "response": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]}

    raise ValueError(f"Unknown tool: {name}")


def _write_jsonrpc(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_mcp_request(eng: MarketDataEngine, req: dict[str, Any]) -> dict[str, Any] | None:
    """Pure function handling a single JSON-RPC 2.0 MCP message (easily unit-testable)."""
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params") or {}

    # Notifications have no id and require no response
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2024-11-05")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ashare-terminal", "version": __version__},
                "instructions": (
                    "AShare Terminal MCP provides live zero-key A-share/HK/US quotes, anti-hype backtesting, "
                    "8-dimension financial red-flag audits, and 90-sector constituent lookup. "
                    "Analyze data objectively from a CPA & quant risk-control perspective; NEVER give buy/sell advice."
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        tname = str(params.get("name", ""))
        targs = params.get("arguments") or {}
        try:
            payload = _call_tool(eng, tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except (SymbolNotFoundError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Internal error ({type(exc).__name__}): {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_mcp_server() -> None:
    """Serve newline-delimited JSON-RPC 2.0 MCP over stdio."""
    eng = MarketDataEngine()
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                _write_jsonrpc({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if not isinstance(req, dict):
                continue
            resp = handle_mcp_request(eng, req)
            if resp is not None:
                _write_jsonrpc(resp)
    finally:
        eng.cache.close()
