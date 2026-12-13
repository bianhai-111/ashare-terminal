"""Futuristic Cyber-Quant Web Workbench server for AShare Terminal v0.3.0.

Powered by aiohttp (zero extra dependencies, zero external CDN links — 100% instant
load behind mainland China firewalls). Serves high-frequency REST endpoints backed
by MarketDataEngine, run_ashare_backtest, and audit_financials.
"""

from __future__ import annotations

import asyncio
import csv
import io
import re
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
from .fin_audit import audit_financials, run_ai_financial_brief

UI_PATH = Path(__file__).parent / "web_ui" / "index.html"


def _smartbox_candidates(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Live Tencent Smartbox autocomplete returning up to 8 A-share / HK / US matches."""
    q = query.strip()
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

    try:
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(q)}&t=all"
        resp = httpx.get(url, timeout=4.0)
        m = re.search(r'v_hint="([^"]*)"', resp.text)
        hint = m.group(1) if m else ""
        if not hint or hint == "N":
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
        return hits
    except Exception:
        return []


def create_web_app(engine: MarketDataEngine | None = None) -> web.Application:
    eng = engine or MarketDataEngine()
    app = web.Application()

    async def handle_index(_request: web.Request) -> web.Response:
        html = UI_PATH.read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def handle_health(_request: web.Request) -> web.Response:
        sess, is_open = market_trading_status()
        return web.json_response({"ok": True, "version": __version__, "session": sess, "is_open": is_open})

    async def handle_search(request: web.Request) -> web.Response:
        q = request.query.get("q", "")
        hits = await asyncio.to_thread(_smartbox_candidates, q, 8)
        return web.json_response({"ok": True, "hits": hits})

    async def handle_market(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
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

    async def handle_kline(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "510300").strip() or "510300"
        years = max(1, min(10, int(request.query.get("years", "3"))))
        adjust = request.query.get("adjust", "qfq")
        force = request.query.get("force", "0") == "1"
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, force)
            df, src = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, force, adjust)
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"拉取行情失败: {exc}"}, status=500)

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
            # Send last 360 trading days for ultra-smooth interactive pan/zoom
            tail = work.tail(360)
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
                "total_bars": len(df),
                "bars": bars,
            }
        )

    async def handle_backtest(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "688981").strip() or "688981"
        strategy = request.query.get("strategy", "MOM").upper()
        years = max(1, min(10, int(request.query.get("years", "5"))))
        raw_params = request.query.get("params", "")
        params: list[float] = []
        if raw_params.strip():
            for tok in re.split(r"[,\s]+", raw_params.strip()):
                try:
                    params.append(float(tok))
                except ValueError:
                    pass
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            df, src = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, False, "hfq_ratio")
            if df.empty:
                return web.json_response({"ok": False, "error": f"未获取到「{symbol}」真实历史 K 线（{src}），拒绝使用假数据回测。"}, status=404)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            res = await asyncio.to_thread(run_ashare_backtest, df, meta, disp_name, strategy, params)
            payload = asdict(res)
            payload["kline_source"] = src
            # Downsample long 3000-bar curves cleanly to <= 320 points for instant chart rendering
            n = len(res.dates)
            if n > 320:
                step = n / 320.0
                idxs = sorted({min(n - 1, int(round(i * step))) for i in range(320)} | {n - 1, int(n * 0.70)})
                payload["dates"] = [res.dates[i] for i in idxs]
                payload["naive"]["equity_curve"] = [res.naive.equity_curve[i] for i in idxs]
                payload["realistic"]["equity_curve"] = [res.realistic.equity_curve[i] for i in idxs]
                payload["buy_hold"]["equity_curve"] = [res.buy_hold.equity_curve[i] for i in idxs]
            return web.json_response({"ok": True, "result": payload})
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_backtest_csv(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "688981").strip() or "688981"
        strategy = request.query.get("strategy", "MOM").upper()
        years = max(1, min(10, int(request.query.get("years", "5"))))
        raw_params = request.query.get("params", "")
        params = [float(x) for x in re.split(r"[,\s]+", raw_params.strip()) if x] if raw_params.strip() else []
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            df, _ = await asyncio.to_thread(eng.get_kline, meta.tx_code, years, False, "hfq_ratio")
            res = await asyncio.to_thread(run_ashare_backtest, df, meta, (q.name if q else meta.pure_code), strategy, params)
            buf = io.StringIO()
            fieldnames = ["entry_date", "entry_price", "exit_date", "exit_price", "shares", "fees_yuan", "net_pnl_yuan", "return_pct", "phase"]
            writer = csv.DictWriter(buf, fieldnames=fieldnames)
            writer.writeheader()
            for row in res.trade_log:
                writer.writerow(row)
            csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
            fname = f"ashare_bt_{meta.pure_code}_{strategy}_{years}y.csv"
            return web.Response(
                body=csv_bytes,
                headers={
                    "Content-Type": "text/csv; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{fname}"',
                },
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_audit(request: web.Request) -> web.Response:
        symbol = request.query.get("symbol", "600519").strip() or "600519"
        want_ai = request.query.get("ai", "0") == "1"
        try:
            q, meta = await asyncio.to_thread(eng.get_quote, symbol, False)
            fin_df, src = await asyncio.to_thread(eng.get_financial_abstract, meta.tx_code, False)
            prof = await asyncio.to_thread(eng.get_company_profile, meta.tx_code, False)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            rep = audit_financials(fin_df, meta.pure_code, disp_name, src, industry=prof.industry)
            if want_ai:
                rep.ai_memo = await asyncio.to_thread(run_ai_financial_brief, rep)
            return web.json_response({"ok": True, "industry": prof.industry, "report": asdict(rep)})
        except SymbolNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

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
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_macro(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        snap = await asyncio.to_thread(eng.get_macro_snapshot, force)
        return web.json_response({"ok": True, "macro": asdict(snap)})

    async def handle_lhb_news(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") == "1"
        lhb, lsrc = await asyncio.to_thread(eng.get_lhb, 30, force)
        news, nsrc = await asyncio.to_thread(eng.get_cls_news, 25, force)
        return web.json_response({"ok": True, "lhb_source": lsrc, "lhb": lhb, "news_source": nsrc, "news": news})

    app.router.add_get("/", handle_index)
    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/api/search", handle_search)
    app.router.add_get("/api/market", handle_market)
    app.router.add_get("/api/kline", handle_kline)
    app.router.add_get("/api/backtest", handle_backtest)
    app.router.add_get("/api/backtest/csv", handle_backtest_csv)
    app.router.add_get("/api/audit", handle_audit)
    app.router.add_get("/api/profile", handle_profile)
    app.router.add_get("/api/macro", handle_macro)
    app.router.add_get("/api/lhb_news", handle_lhb_news)
    return app


def run_web_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    app = create_web_app()
    print(f"⚡ AShare Quant OS v{__version__} 赛博量化工作台已启动 -> http://{host}:{port}")
    web.run_app(app, host=host, port=port, print=None)
