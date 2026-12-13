"""Comprehensive unit, adversarial edge-case, and headless TUI tests for AShare Terminal v0.2.0."""

from __future__ import annotations

import asyncio
import datetime as dt

import pandas as pd
import pytest

from ashare_terminal.app import AShareTerminalApp, parse_terminal_command
from ashare_terminal.backtest import export_trades_csv, run_ashare_backtest
from ashare_terminal.cache import LocalCache
from ashare_terminal.data_engine import (
    MarketDataEngine,
    Quote,
    SymbolNotFoundError,
    calibrate_meta_from_quote,
    normalize_symbol,
)
from ashare_terminal.fin_audit import audit_financials


def test_normalize_symbol_and_exchange_calibration() -> None:
    etf300 = normalize_symbol("510300")
    assert etf300.tx_code == "sh510300"
    assert etf300.is_etf is True
    assert etf300.stamp_tax_rate == 0.0
    assert etf300.limit_pct == 0.10

    # ChiNext ETF 159915 MUST be ±20%
    etf_cyb = normalize_symbol("159915")
    assert etf_cyb.tx_code == "sz159915"
    assert etf_cyb.is_etf is True
    assert etf_cyb.limit_pct == 0.20

    # BSE new unified 920xxx range MUST be BJ ±30%
    bse = normalize_symbol("920002")
    assert bse.tx_code == "bj920002"
    assert bse.market == "BJ"
    assert bse.limit_pct == 0.30

    # Dynamic ST ±5% calibration from exchange limit_up / prev_close
    st_meta = normalize_symbol("600001")
    st_quote = Quote(
        tx_code="sh600001", code="600001", name="*ST样本",
        price=5.0, prev_close=5.0, open_price=5.0, high=5.1, low=4.9,
        change=0.0, pct=0.0, volume=1000.0, amount_wan=50.0, turnover=1.0,
        limit_up=5.25, limit_down=4.75,
    )
    calibrate_meta_from_quote(st_meta, st_quote)
    assert st_meta.limit_pct == 0.05

    # Invalid gibberish must raise SymbolNotFoundError (never fabricate US code)
    with pytest.raises(SymbolNotFoundError):
        normalize_symbol("不存在999")


def test_parse_all_seven_bloomberg_commands() -> None:
    assert parse_terminal_command("WEI") == ("MARKET", {})
    assert parse_terminal_command("药明康德") == ("GP", {"symbol": "药明康德"})
    assert parse_terminal_command("510300 BT SMA 20 60 10Y") == (
        "BT",
        {"symbol": "510300", "strategy": "SMA", "params": [20.0, 60.0], "years": 10},
    )
    assert parse_terminal_command("600519 FA") == ("FA", {"symbol": "600519"})
    assert parse_terminal_command("600519 DES") == ("DES", {"symbol": "600519"})
    assert parse_terminal_command("600519 CN") == ("DES", {"symbol": "600519"})
    assert parse_terminal_command("ECO") == ("ECO", {})
    assert parse_terminal_command("LHB") == ("LHB", {})
    assert parse_terminal_command("EXPORT") == ("EXPORT", {})


def test_backtest_strict_100_share_lots_and_csv_export(tmp_path) -> None:
    # Ultra-high-priced stock (like Moutai ~1500 yuan/share) must auto-scale capital & trade strict 100-share multiples
    dates = pd.bdate_range(end=dt.date(2026, 12, 11), periods=160)
    prices = [1500.0]
    for i in range(1, 160):
        step = 1.0 + (0.012 if (i // 20) % 2 == 1 else -0.008)
        prices.append(round(prices[-1] * step, 2))

    rows = [[d.strftime("%Y-%m-%d"), round(c * 0.998, 2), c, round(c * 1.01, 2), round(c * 0.99, 2), 100000.0] for d, c in zip(dates, prices)]
    df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    meta = normalize_symbol("600519")
    res = run_ashare_backtest(df, meta, "贵州茅台模拟", strategy="SMA", params=[5, 15], initial_capital=100_000.0)

    assert res.initial_capital >= 500_000.0
    assert "严格100股整手" in res.capital_note
    assert len(res.trade_log) >= 1
    for t in res.trade_log:
        assert t["shares"] % 100 == 0
    csv_path = export_trades_csv(res, out_dir=tmp_path)
    assert csv_path.exists() and csv_path.stat().st_size > 50


def test_financial_audit_exempts_banks_and_flags_non_financials() -> None:
    bank_df = pd.DataFrame(
        [
            {"指标": "归母净利润", "20260930": 2000e8},
            {"指标": "扣非净利润", "20260930": 1990e8},
            {"指标": "经营现金流量净额", "20260930": 3500e8},
            {"指标": "资产负债率", "20260930": 92.4},
            {"指标": "净资产收益率(ROE)", "20260930": 10.2},
            {"指标": "营业总收入增长率", "20260930": 1.2},
            {"指标": "归属母公司净利润增长率", "20260930": 0.8},
        ]
    )
    bank_rep = audit_financials(bank_df, "601398", "工商银行", "单测", industry="货币金融服务")
    assert bank_rep.red_count == 0
    debt_rule = [r for r in bank_rep.rules if "杠杆负债" in r.dimension][0]
    assert debt_rule.status == "NA"
    assert "金融豁免" in debt_rule.metric_text


def test_web_workbench_api_smoke(tmp_path) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    from ashare_terminal.web_server import create_web_app

    cache = LocalCache(db_path=tmp_path / "web_cache.db")
    engine = MarketDataEngine(cache=cache, timeout=0.05)

    async def _run() -> None:
        app = create_web_app(engine=engine)
        async with TestClient(TestServer(app)) as client:
            r_home = await client.get("/")
            assert r_home.status == 200
            body = await r_home.text()
            assert "ASHARE // OS" in body
            assert "city-canvas" in body

            r_health = await client.get("/api/health")
            assert r_health.status == 200
            j = await r_health.json()
            assert j["ok"] is True

            r_search = await client.get("/api/search?q=")
            assert r_search.status == 200
            sj = await r_search.json()
            assert len(sj["hits"]) >= 5

    asyncio.run(_run())


def test_textual_app_all_seven_views_smoke(tmp_path) -> None:
    cache = LocalCache(db_path=tmp_path / "test_cache.db")
    engine = MarketDataEngine(cache=cache, timeout=0.01)

    async def _run() -> None:
        app = AShareTerminalApp(initial_symbol="510300", initial_view="market", engine=engine)
        async with app.run_test(size=(136, 40)) as pilot:
            await pilot.pause(0.2)
            for key, expected in [
                ("f2", "view-gp"),
                ("f3", "view-bt"),
                ("f4", "view-fa"),
                ("f5", "view-des"),
                ("f6", "view-eco"),
                ("f7", "view-lhb"),
                ("f1", "view-market"),
            ]:
                await pilot.press(key)
                await pilot.pause(0.1)
                assert app.query_one("#main-switcher").current == expected

    asyncio.run(_run())
