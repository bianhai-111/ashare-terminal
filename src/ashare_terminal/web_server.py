"""3D Capital City × Shakuro Quant Web Workbench server for AShare Terminal v0.4.1.

Powered by aiohttp (zero external CDN links — 100% instant load behind mainland China firewalls).
Hardened with security headers middleware, strict query validation, POST-only paid LLM CSRF guard,
sanitized Content-Disposition headers, search TTL cache, and in-memory HTML caching.
"""

from __future__ import annotations

import asyncio
import csv
import io
import math
import re
import time
import urllib.parse
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from aiohttp import web

from . import __version__
from .backtest import run_ashare_backtest
from .data_engine import (
    MarketDataEngine,
    SymbolNotFoundError,
    market_trading_status,
)
from .fin_audit import (
    ALLOWED_SUBSCRIPTION_AGENTS,
    _validate_llm_base_url,
    audit_financials,
    build_research_prompt,
    get_ai_env_status,
    run_ai_financial_brief,
    run_subscription_cli_brief,
)
from .watchlist_digest import (
    DEFAULT_WATCHLIST,
    MAX_WATCHLIST_SIZE,
    WATCHLIST_PRESETS,
    _validate_webhook_url,
    build_digest_markdown,
    build_watchlist_csv,
    parse_watchlist_symbols,
    push_digest_webhook,
    scan_watchlist,
)

UI_PATH = Path(__file__).parent / "web_ui" / "index.html"
ALLOWED_STRATEGIES = {"SMA", "RSI", "BOLL", "MOM"}
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#0b1220"/>'
    '<polygon points="16,4 28,11.5 16,19 4,11.5" fill="none" stroke="#93c5fd" stroke-width="2.2"/>'
    '<polyline points="4,19.5 16,27 28,19.5" fill="none" stroke="#818cf8" stroke-width="2.2"/>'
    "</svg>"
)

_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}


def _parse_int_query(request: web.Request, key: str, default: int, lo: int, hi: int) -> int:
    raw = request.query.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"参数 {key} 必须为整数（收到 {raw!r}）。") from exc
    return max(lo, min(hi, val))


def _parse_params_query(raw: str) -> list[float]:
    if not raw or not raw.strip():
        return []
    out: list[float] = []
    for tok in re.split(r"[,\s]+", raw.strip()):
        if not tok:
            continue
        try:
            v = float(tok)
        except ValueError as exc:
            raise ValueError(f"策略参数包含非法数值: {tok!r}") from exc
        if not math.isfinite(v):
            raise ValueError(f"策略参数不支持 NaN/Inf: {tok!r}")
        out.append(v)
    return out


def _sanitize_strategy(raw: str) -> str:
    s = re.sub(r"[^A-Za-z]", "", (raw or "MOM")).upper()
    return s if s in ALLOWED_STRATEGIES else "MOM"


def _is_same_origin_local(request: web.Request) -> bool:
    """Verify Origin/Referer for state-changing or paid-API POST routes to block cross-site CSRF."""
    origin = request.headers.get("Origin", "").strip()
    referer = request.headers.get("Referer", "").strip()
    host = request.host.lower()
    allowed_hosts = {host, "127.0.0.1", "localhost"}
    for hdr in (origin, referer):
        if not hdr:
            continue
        parsed = urllib.parse.urlparse(hdr)
        netloc = parsed.netloc.lower()
        hostname = (parsed.hostname or "").lower()
        if netloc != host and hostname not in allowed_hosts:
            return False
    return True


def _smartbox_candidates(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Live Tencent Smartbox autocomplete with 60s in-memory cache returning up to 8 A-share / HK / US matches."""
    q = query.strip()[:64]
    if not q:
        return [
            {"tx_code": "sh510300", "code": "510300", "name": "沪深300ETF", "market": "SH"},
            {"tx_code": "sh600519", "code": "600519", "name": "贵州茅台", "market": "SH"},
            {"tx_code": "sh601988", "code": "601988", "name": "中国银行", "market": "SH"},
            {"tx_code": "sh601398", "code": "601398", "name": "工商银行", "market": "SH"},
            {"tx_code": "sz300750", "code": "300750", "name": "宁德时代", "market": "SZ"},
            {"tx_code": "sh688981", "code": "688981", "name": "中芯国际", "market": "SH"},
            {"tx_code": "bj920002", "code": "920002", "name": "万达轴承(北交)", "market": "BJ"},
            {"tx_code": "usNVDA.OQ", "code": "NVDA", "name": "英伟达", "market": "US"},
        ]

    now = time.monotonic()
    cached = _SEARCH_CACHE.get(q.lower())
    if cached and (now - cached[0]) < 60.0:
        return cached[1]

    try:
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(q)}&t=all"
        resp = httpx.get(url, timeout=4.0)
        m = re.search(r'v_hint="([^"]*)"', resp.text)
        hint = m.group(1) if m else ""
        if not hint or hint == "N":
            _SEARCH_CACHE[q.lower()] = (now, [])
            return []
        hits: list[dict[str, str]] = []
        for entry in hint.split("^"):
            parts = entry.split("~")
            if len(parts) < 5:
                continue
            mkt, code, raw_name = parts[0].lower(), parts[1], parts[2]
            if mkt not in {"sh", "sz", "bj", "hk", "us"}:
                continue
            try:
                name = raw_name.encode("utf-8").decode("unicode_escape")
            except Exception:
                name = raw_name
            tx = f"r_hk{code.upper()}" if mkt == "hk" else (f"us{code.upper()}" if mkt == "us" else f"{mkt}{code}")
            hits.append(
                {
                    "tx_code": tx,
                    "code": code.split(".")[0].upper(),
                    "name": name,
                    "market": mkt.upper(),
                }
            )
            if len(hits) >= limit:
                break
        if len(_SEARCH_CACHE) > 256:
            _SEARCH_CACHE.clear()
        _SEARCH_CACHE[q.lower()] = (now, hits)
        return hits
    except Exception:
        return []


def _apply_security_headers(resp: web.StreamResponse) -> None:
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    resp.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
    )


@web.middleware
async def _security_headers_middleware(
    request: web.Request,
    handler: Any,
) -> web.StreamResponse:
    try:
        resp = await handler(request)
    except web.HTTPException as exc:
        _apply_security_headers(exc)
        raise
    except Exception:
        resp = web.json_response({"ok": False, "error": "服务端内部处理异常，请稍后重试。"}, status=500)

    _apply_security_headers(resp)
    return resp


def create_web_app(engine: MarketDataEngine | None = None) -> web.Application:
    eng = engine or MarketDataEngine()
    app = web.Application(middlewares=[_security_headers_middleware])

    html_cache: dict[str, Any] = {"mtime": 0.0, "text": ""}
    # In-memory store for memos pushed by the user's currently active AI agent (MCP / CLI)
    agent_memos: dict[str, dict[str, str]] = {}

    async def handle_index(_request: web.Request) -> web.Response:
        stat = UI_PATH.stat()
        if stat.st_mtime != html_cache["mtime"] or not html_cache["text"]:
            html_cache["text"] = UI_PATH.read_text(encoding="utf-8")
            html_cache["mtime"] = stat.st_mtime
        return web.Response(text=html_cache["text"], content_type="text/html", headers={"Cache-Control": "no-store"})

    async def handle_favicon(_request: web.Request) -> web.Response:
        return web.Response(
            text=FAVICON_SVG,
            content_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    async def handle_health(_request: web.Request) -> web.Response:
        sess, is_open = market_trading_status()
        return web.json_response({"ok": True, "version": __version__, "session": sess, "is_open": is_open})

    async def handle_search(request: web.Request) -> web.Response:
        q = request.query.get("q", "")[:64]
        hits = await asyncio.to_thread(_smartbox_candidates, q, 8)
        return web.json_response({"ok": True, "hits": hits})

    async def handle_market(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        try:
            snap = await asyncio.to_thread(eng.get_market_snapshot, force)
            sess, is_open = market_trading_status()
            return web.json_response(
                {
                    "ok": True,
                    "version": __version__,
                    "session": sess,
                    "is_open": is_open,
                    "updated_at": snap.updated_at,
                    "source": snap.source,
                    "up_total": snap.up_total,
                    "down_total": snap.down_total,
                    "indices": [asdict(q) for q in snap.indices],
                    "watchlist": [asdict(q) for q in snap.watchlist],
                    "megacaps": [asdict(q) for q in snap.megacaps],
                    "megacap_groups": snap.megacap_groups,
                    "sectors": [asdict(s) for s in snap.sectors],
                }
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"市场全景加载失败: {type(exc).__name__}"}, status=500)

    async def handle_kline(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "510300").strip() or "510300"
        adjust = request.query.get("adjust", "qfq").strip() or "qfq"
        if adjust not in {"qfq", "hfq_ratio"}:
            adjust = "qfq"
        force = request.query.get("force", "0") == "1"
        try:
            years = _parse_int_query(request, "years", 3, 1, 10)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, force)
            df, src = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, force, adjust)
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"拉取行情失败: {type(exc).__name__}"}, status=500)

        if q is None and df.empty:
            return web.json_response(
                {"ok": False, "error": f"未找到标的「{symbol}」的实时报价与历史 K 线（严禁伪造假数据）。"},
                status=404,
            )

        bars: list[dict[str, Any]] = []
        if not df.empty:
            work = df.copy()
            work["ma20"] = work["close"].rolling(20).mean()
            work["ma60"] = work["close"].rolling(60).mean()
            # Return the full requested 1Y/3Y/5Y/10Y series (up to 2600 bars) so timeframe buttons genuinely show full history!
            tail = work.tail(2600)
            for _, r in tail.iterrows():
                bars.append(
                    {
                        "date": str(r["date"]),
                        "open": round(float(r["open"]), 4),
                        "close": round(float(r["close"]), 4),
                        "high": round(float(r["high"]), 4),
                        "low": round(float(r["low"]), 4),
                        "volume": float(r["volume"]),
                        "ma20": None if r["ma20"] != r["ma20"] else round(float(r["ma20"]), 4),
                        "ma60": None if r["ma60"] != r["ma60"] else round(float(r["ma60"]), 4),
                    }
                )

        return web.json_response(
            {
                "ok": True,
                "meta": asdict(meta),
                "quote": asdict(q) if q else None,
                "kline_source": src,
                "years": years,
                "total_bars": len(df),
                "bars": bars,
            }
        )

    async def handle_backtest(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "688981").strip() or "688981"
        strategy = _sanitize_strategy(request.query.get("strategy", "MOM"))
        try:
            years = _parse_int_query(request, "years", 5, 1, 10)
            params = _parse_params_query(request.query.get("params", ""))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            df, src = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, False, "hfq_ratio")
            if df.empty:
                return web.json_response(
                    {"ok": False, "error": f"未获取到「{symbol}」真实历史 K 线（{src}），拒绝使用假数据回测。"},
                    status=404,
                )
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            res = await asyncio.to_thread(run_ashare_backtest, df, meta, disp_name, strategy, params)
            payload = asdict(res)
            payload["kline_source"] = src
            # Downsample long curves to <= 360 points while preserving exact peak, trough, and OOS split index
            n = len(res.dates)
            if n > 360:
                step = n / 340.0
                r_curve = res.realistic.equity_curve
                peak_idx = max(range(n), key=lambda k: r_curve[k])
                trough_idx = min(range(n), key=lambda k: r_curve[k])
                idxs = sorted(
                    {min(n - 1, int(round(i * step))) for i in range(340)}
                    | {0, n - 1, int(n * 0.70), peak_idx, trough_idx}
                )
                payload["dates"] = [res.dates[i] for i in idxs]
                payload["naive"]["equity_curve"] = [res.naive.equity_curve[i] for i in idxs]
                payload["realistic"]["equity_curve"] = [res.realistic.equity_curve[i] for i in idxs]
                payload["buy_hold"]["equity_curve"] = [res.buy_hold.equity_curve[i] for i in idxs]
            return web.json_response({"ok": True, "meta": asdict(meta), "result": payload})
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"回测计算失败: {type(exc).__name__}"}, status=500)

    async def handle_backtest_csv(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "688981").strip() or "688981"
        strategy = _sanitize_strategy(request.query.get("strategy", "MOM"))
        try:
            years = _parse_int_query(request, "years", 5, 1, 10)
            params = _parse_params_query(request.query.get("params", ""))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            df, _ = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, False, "hfq_ratio")
            if df.empty:
                return web.json_response({"ok": False, "error": f"未获取到「{symbol}」历史 K 线。"}, status=404)
            res = await asyncio.to_thread(run_ashare_backtest, df, meta, (q.name if q else meta.pure_code), strategy, params)
            buf = io.StringIO()
            fieldnames = ["entry_date", "entry_price", "exit_date", "exit_price", "shares", "fees_yuan", "net_pnl_yuan", "return_pct", "phase"]
            writer = csv.DictWriter(buf, fieldnames=fieldnames)
            writer.writeheader()
            for row in res.trade_log:
                writer.writerow(row)
            csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
            safe_code = re.sub(r"[^A-Za-z0-9_-]", "", meta.pure_code)[:16] or "symbol"
            fname = f"ashare_bt_{safe_code}_{strategy}_{years}y.csv"
            return web.Response(
                body=csv_bytes,
                headers={
                    "Content-Type": "text/csv; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{fname}"',
                },
            )
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"导出失败: {type(exc).__name__}"}, status=500)

    async def handle_audit(request: web.Request) -> web.Response:
        """Strictly read-only offline 8-dim financial audit (NEVER triggers paid LLM on GET!)."""
        symbol = request.query.get("symbol", "600519").strip() or "600519"
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            fin_df, src = await asyncio.to_thread(eng.get_financial_abstract, meta.tx_code, False)
            prof = await asyncio.to_thread(eng.get_company_profile, meta.tx_code, False)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            rep = audit_financials(fin_df, meta.pure_code, disp_name, src, industry=prof.industry)
            memo_rec = agent_memos.get(meta.pure_code.upper())
            return web.json_response(
                {
                    "ok": True,
                    "industry": prof.industry,
                    "report": asdict(rep),
                    "agent_memo": memo_rec,
                }
            )
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"财报拉取失败: {type(exc).__name__}"}, status=500)

    async def handle_audit_memo(request: web.Request) -> web.Response:
        """Accept an objective analysis memo pushed locally by the user's active AI Agent (MCP/CLI)."""
        if not _is_same_origin_local(request):
            return web.json_response({"ok": False, "error": "拒绝跨站写入研报（Same-Origin Guard）。"}, status=403)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Body must be JSON object")
            symbol = str(body.get("symbol", "")).strip()
            memo = str(body.get("memo", "")).strip()[:4000]
            agent_name = str(body.get("agent_name", "当前对话 AI") or "当前对话 AI").strip()[:48]
            if not symbol or not memo:
                raise ValueError("symbol 与 memo 均不能为空。")
            meta = await asyncio.to_thread(eng.resolve_symbol, symbol)
            if len(agent_memos) > 128:
                agent_memos.clear()
            rec = {
                "symbol": meta.pure_code,
                "agent_name": agent_name,
                "memo": memo,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            agent_memos[meta.pure_code.upper()] = rec
            return web.json_response({"ok": True, "saved": rec})
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"写入研报失败: {type(exc).__name__}"}, status=500)

    async def handle_sector(request: web.Request) -> web.Response:
        name = request.query.get("name", "").strip()[:48]
        if not name:
            return web.json_response({"ok": False, "error": "缺少行业名称参数 name。"}, status=400)
        try:
            data = await asyncio.to_thread(eng.get_sector_stocks, name, 8)
            return web.json_response({"ok": True, **data})
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"行业成分股拉取失败: {type(exc).__name__}"}, status=500)

    async def handle_ai_status(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, **get_ai_env_status()})

    async def handle_ai_prompt(request: web.Request) -> web.Response:
        """Build a zero-key structured research prompt bundle (8-dim audit + backtest) for ANY subscription AI."""
        symbol = request.query.get("symbol", "600519").strip() or "600519"
        strategy = _sanitize_strategy(request.query.get("strategy", "MOM"))
        try:
            years = _parse_int_query(request, "years", 5, 1, 10)
            params = _parse_params_query(request.query.get("params", ""))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            fin_df, src = await asyncio.to_thread(eng.get_financial_abstract, meta.tx_code, False)
            prof = await asyncio.to_thread(eng.get_company_profile, meta.tx_code, False)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            rep = audit_financials(fin_df, meta.pure_code, disp_name, src, industry=prof.industry)
            bt_summary: dict[str, Any] | None = None
            try:
                df_k, _ = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, False, "hfq_ratio")
                if len(df_k) >= 80:
                    bt_res = await asyncio.to_thread(run_ashare_backtest, df_k, meta, disp_name, strategy, params)
                    bt_summary = asdict(bt_res)
            except Exception:
                bt_summary = None
            prompt = build_research_prompt(rep, industry=prof.industry, backtest_summary=bt_summary, compact=False)
            safe_code = re.sub(r"[^A-Za-z0-9_-]", "", meta.pure_code)[:16] or "symbol"
            return web.json_response(
                {
                    "ok": True,
                    "title": f"{disp_name} ({meta.pure_code}) 投研数据包",
                    "filename": f"ashare_research_{safe_code}_{strategy}_{years}y.md",
                    "prompt": prompt,
                }
            )
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"投研数据包构建失败: {type(exc).__name__}"}, status=500)

    async def handle_audit_ai(request: web.Request) -> web.Response:
        """POST-only dual-track AI briefing endpoint (local subscription Agent CLI OR OpenAI-compatible API/Ollama)."""
        if not _is_same_origin_local(request):
            return web.json_response({"ok": False, "error": "拒绝跨站调用 AI 接口（Same-Origin Guard）。"}, status=403)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Body must be JSON object")
            symbol = str(body.get("symbol", "600519")).strip() or "600519"
            mode = str(body.get("mode", "api") or "api").strip().lower()
            agent = str(body.get("agent", "") or "").strip().lower()
            api_key = str(body.get("api_key", "") or "").strip()[:256] or None
            base_url = str(body.get("base_url", "") or "").strip()[:256] or None
            model = str(body.get("model", "") or "").strip()[:128] or None
            if mode not in {"api", "subscription_cli"}:
                raise ValueError("无效的 AI 模式（仅支持 subscription_cli 或 api）。")
            if mode == "subscription_cli":
                if agent not in ALLOWED_SUBSCRIPTION_AGENTS:
                    raise ValueError(f"不支持的本机订阅 Agent：{agent}（仅支持 codex / claude / gemini）。")
            elif base_url:
                _validate_llm_base_url(base_url)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"ok": False, "error": "请求体必须为合法 JSON。"}, status=400)
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            fin_df, src = await asyncio.to_thread(eng.get_financial_abstract, meta.tx_code, False)
            prof = await asyncio.to_thread(eng.get_company_profile, meta.tx_code, False)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            rep = audit_financials(fin_df, meta.pure_code, disp_name, src, industry=prof.industry)
            if mode == "subscription_cli":
                rep.ai_memo = await asyncio.to_thread(
                    lambda: run_subscription_cli_brief(rep, agent, industry=prof.industry)
                )
            else:
                rep.ai_memo = await asyncio.to_thread(
                    lambda: run_ai_financial_brief(
                        rep, api_key=api_key, base_url=base_url, model=model, industry=prof.industry
                    )
                )
            return web.json_response({"ok": True, "industry": prof.industry, "report": asdict(rep)})
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"AI 简报生成失败: {type(exc).__name__}"}, status=500)

    async def handle_profile(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "600519").strip() or "600519"
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            prof = await asyncio.to_thread(eng.get_company_profile, meta.tx_code, False)
            news, nsrc = await asyncio.to_thread(eng.get_stock_news, meta.tx_code, 15, False)
            return web.json_response(
                {
                    "ok": True,
                    "quote": asdict(q) if q else None,
                    "profile": asdict(prof),
                    "news_source": nsrc,
                    "news": news,
                }
            )
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"公司档案加载失败: {type(exc).__name__}"}, status=500)

    async def handle_watchlist_presets(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "max_size": MAX_WATCHLIST_SIZE,
                "default_symbols": DEFAULT_WATCHLIST,
                "presets": WATCHLIST_PRESETS,
            }
        )

    async def handle_watchlist_scan(request: web.Request) -> web.Response:
        """Batch-scan up to 20 watchlist symbols into an 8-dim red-flag + anti-hype strategy matrix."""
        if not _is_same_origin_local(request):
            return web.json_response({"ok": False, "error": "拒绝跨站调用批量扫描接口（Same-Origin Guard）。"}, status=403)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Body must be JSON object")
            raw_syms = body.get("symbols")
            syms = parse_watchlist_symbols(raw_syms, max_items=MAX_WATCHLIST_SIZE)
            strategy = _sanitize_strategy(str(body.get("strategy", "MOM")))
            years = max(1, min(10, int(body.get("years", 5))))
            include_bt = bool(body.get("include_backtest", True))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"ok": False, "error": "请求体必须为合法 JSON。"}, status=400)
        try:
            res = await asyncio.to_thread(
                lambda: scan_watchlist(eng, syms, strategy=strategy, years=years, include_backtest=include_bt)
            )
            md = build_digest_markdown(res)
            return web.json_response({"ok": True, "result": res, "markdown": md})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"批量排雷执行失败: {type(exc).__name__}"}, status=500)

    async def handle_watchlist_csv(request: web.Request) -> web.Response:
        raw_syms = request.query.get("symbols", "").strip() or None
        strategy = _sanitize_strategy(request.query.get("strategy", "MOM"))
        try:
            years = _parse_int_query(request, "years", 5, 1, 10)
            syms = parse_watchlist_symbols(raw_syms, max_items=MAX_WATCHLIST_SIZE)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        try:
            res = await asyncio.to_thread(
                lambda: scan_watchlist(eng, syms, strategy=strategy, years=years, include_backtest=True)
            )
            csv_bytes = build_watchlist_csv(res)
            fname = f"ashare_watchlist_{strategy}_{years}y.csv"
            return web.Response(
                body=csv_bytes,
                headers={
                    "Content-Type": "text/csv; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{fname}"',
                },
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"批量 CSV 导出失败: {type(exc).__name__}"}, status=500)

    async def handle_watchlist_push(request: web.Request) -> web.Response:
        """Send an on-demand post-close digest to user's Feishu/WeCom/DingTalk/Telegram (SSRF + CSRF guarded)."""
        if not _is_same_origin_local(request):
            return web.json_response({"ok": False, "error": "拒绝跨站触发 Webhook 推送（Same-Origin Guard）。"}, status=403)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Body must be JSON object")
            syms = parse_watchlist_symbols(body.get("symbols"), max_items=MAX_WATCHLIST_SIZE)
            strategy = _sanitize_strategy(str(body.get("strategy", "MOM")))
            years = max(1, min(10, int(body.get("years", 5))))
            webhook_url = str(body.get("webhook_url", "") or "").strip()[:512]
            tg_token = str(body.get("telegram_bot_token", "") or "").strip()[:128]
            tg_chat = str(body.get("telegram_chat_id", "") or "").strip()[:64]
            if not webhook_url and not (tg_token and tg_chat):
                raise ValueError("请先填写飞书 / 企微 / 钉钉 Webhook URL，或填写 Telegram Bot Token + Chat ID。")
            if webhook_url:
                _validate_webhook_url(webhook_url, allow_loopback=False, check_dns=False)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"ok": False, "error": "请求体必须为合法 JSON。"}, status=400)

        try:
            snap = await asyncio.to_thread(eng.get_market_snapshot, False)
            res = await asyncio.to_thread(
                lambda: scan_watchlist(eng, syms, strategy=strategy, years=years, include_backtest=True)
            )
            md = build_digest_markdown(res, market_snap=snap)
            push_res = await asyncio.to_thread(
                lambda: push_digest_webhook(
                    md,
                    webhook_url=webhook_url,
                    telegram_bot_token=tg_token,
                    telegram_chat_id=tg_chat,
                )
            )
            all_ok = bool(push_res) and all(x.get("ok") for x in push_res)
            return web.json_response(
                {
                    "ok": all_ok,
                    "push_results": push_res,
                    "markdown": md,
                    "error": "" if all_ok else "; ".join(f"{x['channel']}: {x['detail']}" for x in push_res if not x.get("ok")),
                },
                status=200 if all_ok else 502,
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"日报推送失败: {type(exc).__name__}"}, status=500)

    async def handle_macro(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        try:
            snap = await asyncio.to_thread(eng.get_macro_snapshot, force)
            return web.json_response({"ok": True, "macro": asdict(snap)})
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"宏观数据加载失败: {type(exc).__name__}"}, status=500)

    async def handle_lhb_news(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        try:
            lhb, lsrc = await asyncio.to_thread(eng.get_lhb, 30, force)
            news, nsrc = await asyncio.to_thread(eng.get_cls_news, 25, force)
            return web.json_response({"ok": True, "lhb_source": lsrc, "lhb": lhb, "news_source": nsrc, "news": news})
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"龙虎榜与电报加载失败: {type(exc).__name__}"}, status=500)

    app.router.add_get("/", handle_index)
    app.router.add_get("/favicon.ico", handle_favicon)
    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/api/search", handle_search)
    app.router.add_get("/api/sector", handle_sector)
    app.router.add_get("/api/ai/status", handle_ai_status)
    app.router.add_get("/api/ai/prompt", handle_ai_prompt)
    app.router.add_get("/api/market", handle_market)
    app.router.add_get("/api/kline", handle_kline)
    app.router.add_get("/api/backtest", handle_backtest)
    app.router.add_get("/api/backtest/csv", handle_backtest_csv)
    app.router.add_get("/api/audit", handle_audit)
    app.router.add_post("/api/audit/ai", handle_audit_ai)
    app.router.add_post("/api/audit/memo", handle_audit_memo)
    app.router.add_get("/api/profile", handle_profile)
    app.router.add_get("/api/watchlist/presets", handle_watchlist_presets)
    app.router.add_post("/api/watchlist/scan", handle_watchlist_scan)
    app.router.add_get("/api/watchlist/csv", handle_watchlist_csv)
    app.router.add_post("/api/watchlist/push", handle_watchlist_push)
    app.router.add_get("/api/macro", handle_macro)
    app.router.add_get("/api/lhb_news", handle_lhb_news)
    return app


def run_web_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    app = create_web_app()
    print(f"⚡ AShare Quant OS v{__version__} 3D 资金城量化工作台已启动 -> http://{host}:{port}")
    web.run_app(app, host=host, port=port, print=None)
