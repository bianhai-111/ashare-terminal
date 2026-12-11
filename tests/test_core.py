"""Core unit and headless TUI smoke tests for AShare Terminal."""

from __future__ import annotations

import asyncio
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from ashare_terminal.app import AShareTerminalApp, parse_terminal_command
from ashare_terminal.backtest import run_ashare_backtest
from ashare_terminal.cache import LocalCache
from ashare_terminal.data_engine import MarketDataEngine, normalize_symbol
from ashare_terminal.fin_audit import audit_financials


def test_normalize_symbol_rules() -> None:
    etf = normalize_symbol("510300")
    assert etf.tx_code == "sh510300"
    assert etf.is_etf is True
    assert etf.stamp_tax_rate == 0.0
    assert etf.limit_pct == 0.10

    gem = normalize_symbol("300750")
    assert gem.tx_code == "sz300750"
    assert gem.is_etf is False
    assert gem.stamp_tax_rate == 0.0005
    assert gem.limit_pct == 0.20

    star = normalize_symbol("688981")
    assert star.tx_code == "sh688981"
    assert star.limit_pct == 0.20

    moutai = normalize_symbol("茅台")
    assert moutai.tx_code == "sh600519"
    assert moutai.limit_pct == 0.10

    us = normalize_symbol("NVDA")
    assert us.tx_code == "usNVDA"
    assert us.limit_pct == 0.0
    assert us.t_plus_one is False


def test_parse_terminal_command() -> None:
    assert parse_terminal_command("MARKET") == ("MARKET", {})
    assert parse_terminal_command("600519 GP") == ("GP", {"symbol": "600519"})
    assert parse_terminal_command("茅台") == ("GP", {"symbol": "茅台"})
    assert parse_terminal_command("510300 BT SMA 10 30") == (
        "BT",
        {"symbol": "510300", "strategy": "SMA", "params": [10.0, 30.0]},
    )
    assert parse_terminal_command("BT RSI 14 25 75", current_symbol="300750") == (
        "BT",
        {"symbol": "300750", "strategy": "RSI", "params": [14.0, 25.0, 75.0]},
    )
    assert parse_terminal_command("600519 FA") == ("FA", {"symbol": "600519"})
    assert parse_terminal_command("LHB") == ("LHB", {})


def test_backtest_detects_limit_up_and_friction() -> None:
    # Build 160 synthetic bars with a sharp limit-up jump to verify blocking & cost impact
    dates = pd.bdate_range(end=dt.date(2026, 12, 11), periods=160)
    prices = [10.0]
    for i in range(1, 160):
        if i == 70:
            # One-word +10% limit-up day right after a breakout
            prices.append(round(prices[-1] * 1.10, 2))
        else:
            step = 1.0 + (0.012 if (i // 20) % 2 == 1 else -0.008)
            prices.append(round(max(2.0, prices[-1] * step), 2))

    rows = []
    for i, d in enumerate(dates):
        c = prices[i]
        o = c if i == 70 else round(c * 0.998, 2)
        h = c if i == 70 else round(max(o, c) * 1.008, 2)
        l = c if i == 70 else round(min(o, c) * 0.992, 2)
        rows.append([d.strftime("%Y-%m-%d"), o, c, h, l, 500_000.0])

    df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    meta = normalize_symbol("600519")
    res = run_ashare_backtest(df, meta, "测试主板标的", strategy="SMA", params=[5, 15])

    assert res.bars == 160
    assert res.realistic.total_fees_yuan > 0
    assert res.naive.total_fees_yuan == 0
    assert len(res.verdict_lines) >= 3


def test_financial_audit_flags_red_risks() -> None:
    df = pd.DataFrame(
        [
            {"指标": "营业总收入", "20260930": 10e8, "20260630": 8e8},
            {"指标": "营业总收入增长率", "20260930": -12.5, "20260630": -5.0},
            {"指标": "归母净利润", "20260930": 1e8, "20260630": 0.9e8},
            {"指标": "归属母公司净利润增长率", "20260930": -28.0, "20260630": -10.0},
            {"指标": "扣非净利润", "20260930": 0.3e8, "20260630": 0.4e8},
            {"指标": "经营现金流量净额", "20260930": 0.2e8, "20260630": 0.2e8},
            {"指标": "股东权益合计(净资产)", "20260930": 10e8, "20260630": 9.8e8},
            {"指标": "商誉", "20260930": 4.2e8, "20260630": 4.2e8},
            {"指标": "资产负债率", "20260930": 81.2, "20260630": 79.0},
            {"指标": "流动比率", "20260930": 0.78, "20260630": 0.85},
            {"指标": "净资产收益率(ROE)", "20260930": 3.1, "20260630": 3.5},
            {"指标": "应收账款周转天数", "20260930": 185.0, "20260630": 170.0},
        ]
    )
    report = audit_financials(df, "000000", "高危样本股", "单测模拟")
    assert report.red_count >= 6
    assert report.green_count == 0


def test_textual_app_headless_smoke(tmp_path) -> None:
    cache = LocalCache(db_path=tmp_path / "test_cache.db")
    engine = MarketDataEngine(cache=cache, timeout=0.01)  # Fast fallback in offline unit test

    async def _run() -> None:
        app = AShareTerminalApp(initial_symbol="510300", initial_view="market", engine=engine)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.3)
            await pilot.press("f2")
            await pilot.pause(0.2)
            await pilot.press("f3")
            await pilot.pause(0.2)
            assert app.query_one("#main-switcher").current == "view-bt"

    asyncio.run(_run())
