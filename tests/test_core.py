"""Comprehensive unit, adversarial edge-case, web security, and headless TUI tests for AShare Terminal v0.4.1."""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import os
from unittest.mock import patch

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

    # New 2024+ QDII ETF 520xxx MUST be SH T+0 tax-free ETF
    qdii = normalize_symbol("520880")
    assert qdii.tx_code == "sh520880"
    assert qdii.is_etf is True
    assert qdii.stamp_tax_rate == 0.0
    assert qdii.t_plus_one is False

    # Known SH 000xxx indices MUST map to sh000xxx, NOT sz000xxx
    hs300 = normalize_symbol("000300")
    assert hs300.tx_code == "sh000300"
    assert hs300.market == "SH"
    assert hs300.is_index is True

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


def test_parse_tencent_quotes_maps_by_key_not_position(tmp_path) -> None:
    cache = LocalCache(db_path=tmp_path / "q_cache.db")
    try:
        eng = MarketDataEngine(cache=cache, timeout=0.05)
        # First requested code is missing/out-of-order; second and third arrive reversed
        fields_b = ["1", "贵州茅台", "600519", "1500.0", "1490.0", "1495.0", "1000"] + ["0"] * 45
        fields_a = ["1", "中国银行", "601988", "5.00", "4.90", "4.95", "2000"] + ["0"] * 45
        raw_text = (
            f'v_sh600519="{"~".join(fields_b)}";\n'
            f'v_sh601988="{"~".join(fields_a)}";\n'
        )
        quotes = eng._parse_tencent_quotes(raw_text, ["sh999999", "sh601988", "sh600519"])
        by_tx = {q.tx_code: q for q in quotes}
        assert len(quotes) == 2
        assert by_tx["sh600519"].name == "贵州茅台"
        assert by_tx["sh601988"].name == "中国银行"
    finally:
        cache.close()


def test_multiplicative_adjustment_preserves_exact_daily_return_and_splits() -> None:
    # Simulate Tencent additive hfqday across both a cash dividend (day 2) and a 10-for-10 split (day 3)
    # Day 0: raw=10.0, S=1.0, D=0 -> hfq=10.0
    # Day 1: +10% raw=11.0, S=1.0, D=0 -> hfq=11.0 (true ret = +10%)
    # Day 2: 1.0 cash dividend ex-right ref=10.0, actual raw=10.5 (+5% on ex-right) -> hfq = 1.0*10.5 + 1.0 = 11.5
    # Day 3: 2-for-1 split ex-right ref=5.25, actual raw=5.775 (+10% on ex-right) -> hfq = 2.0*5.775 + 1.0 = 12.55
    raw_df = pd.DataFrame(
        [
            {"date": "2024-01-01", "open": 9.9, "close": 10.0, "high": 10.2, "low": 9.8, "volume": 100.0},
            {"date": "2024-01-02", "open": 10.1, "close": 11.0, "high": 11.1, "low": 10.0, "volume": 100.0},
            {"date": "2024-01-03", "open": 10.0, "close": 10.5, "high": 10.8, "low": 9.9, "volume": 100.0},
            {"date": "2024-01-04", "open": 5.30, "close": 5.775, "high": 5.90, "low": 5.20, "volume": 200.0},
        ]
    )
    hfq_df = pd.DataFrame(
        [
            {"date": "2024-01-01", "open": 9.9, "close": 10.0, "high": 10.2, "low": 9.8, "volume": 100.0},
            {"date": "2024-01-02", "open": 10.1, "close": 11.0, "high": 11.1, "low": 10.0, "volume": 100.0},
            {"date": "2024-01-03", "open": 11.0, "close": 11.5, "high": 11.8, "low": 10.9, "volume": 100.0},
            {"date": "2024-01-04", "open": 11.6, "close": 12.55, "high": 12.8, "low": 11.4, "volume": 200.0},
        ]
    )
    adj = MarketDataEngine._build_multiplicative_adjusted(raw_df, hfq_df)
    rets = adj["close"].pct_change().dropna().tolist()
    assert math.isclose(rets[0], 0.10, abs_tol=1e-4)
    assert math.isclose(rets[1], 0.05, abs_tol=1e-4)
    assert math.isclose(rets[2], 0.10, abs_tol=1e-4)
    # Final bar matches real market price
    assert math.isclose(float(adj["close"].iloc[-1]), 5.775, abs_tol=1e-4)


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
    dates = pd.bdate_range(end=dt.date(2026, 12, 11), periods=160)
    prices = [1500.0]
    for i in range(1, 160):
        step = 1.0 + (0.012 if (i // 20) % 2 == 1 else -0.008)
        prices.append(round(prices[-1] * step, 2))

    rows = [
        [d.strftime("%Y-%m-%d"), round(c * 0.998, 2), c, round(c * 1.01, 2), round(c * 0.99, 2), 100000.0]
        for d, c in zip(dates, prices)
    ]
    df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    meta = normalize_symbol("600519")
    res = run_ashare_backtest(df, meta, "贵州茅台模拟", strategy="SMA", params=[5, 15], initial_capital=100_000.0)

    assert res.initial_capital >= 500_000.0
    assert res.currency_symbol == "¥"
    assert "严格100股整手" in res.capital_note
    assert len(res.trade_log) >= 1
    for t in res.trade_log:
        assert t["shares"] % 100 == 0
    # Buy & Hold reported fee must reflect real commission + transfer fee (> 0)
    assert res.buy_hold.total_fees_yuan > 0
    csv_path = export_trades_csv(res, out_dir=tmp_path)
    assert csv_path.exists() and csv_path.stat().st_size > 50


def test_backtest_param_validation_rsi_monotonic_and_open_position_logging() -> None:
    dates = pd.bdate_range(end=dt.date(2026, 12, 11), periods=120)
    # Strictly monotonic rising series -> RSI loss == 0 -> RSI must equal 100.0 (never NaN)
    rows = [
        [d.strftime("%Y-%m-%d"), 10.0 + i * 0.2, 10.05 + i * 0.2, 10.1 + i * 0.2, 9.95 + i * 0.2, 50000.0]
        for i, d in enumerate(dates)
    ]
    df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    meta = normalize_symbol("510300")

    # Malformed / negative / NaN params must raise ValueError cleanly
    for strat, bad_params in [
        ("MOM", [-5]),
        ("MOM", [0]),
        ("SMA", [float("nan"), 60]),
        ("SMA", [float("inf"), 60]),
        ("BOLL", [20, -1.0]),
        ("RSI", [14, 70, 30]),
    ]:
        with pytest.raises(ValueError):
            run_ashare_backtest(df, meta, "沪深300ETF", strategy=strat, params=bad_params)

    # Monotonic rising series with MOM must enter and log OPEN(未平仓) at end of window
    res_mom = run_ashare_backtest(df, meta, "沪深300ETF", strategy="MOM", params=[5])
    assert any(t["phase"] == "OPEN(未平仓)" and "(持仓中)" in t["exit_date"] for t in res_mom.trade_log)
    assert res_mom.realistic.trades == 0  # Only closed round-trips count as completed trades
    assert res_mom.realistic.total_return_pct > 0

    # US stock currency symbol must be "$"
    nvda_meta = normalize_symbol("NVDA")
    res_us = run_ashare_backtest(df, nvda_meta, "英伟达", strategy="RSI", params=[14, 30, 70])
    assert res_us.currency_symbol == "$"
    assert not math.isnan(res_us.realistic.total_return_pct)


def test_financial_audit_exemptions_insolvency_and_period_alignment() -> None:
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
    # Interim Q3 ROE (10.2% * 4/3 = 13.6%) must annualize to GREEN
    roe_rule = [r for r in bank_rep.rules if "盈利" in r.dimension][0]
    assert roe_rule.status == "GREEN"
    assert "Q3年化" in roe_rule.metric_text

    # Broker 601995 (中金公司, 资本市场服务) MUST be exempted
    cicc_rep = audit_financials(bank_df, "601995", "中金公司", "单测", industry="资本市场服务")
    assert [r for r in cicc_rep.rules if "杠杆负债" in r.dimension][0].status == "NA"

    # Real estate company "金融街" (000402, 房地产业) MUST NEVER be exempted!
    jrj_rep = audit_financials(bank_df, "000402", "金融街", "单测", industry="房地产业")
    assert [r for r in jrj_rep.rules if "杠杆负债" in r.dimension][0].status == "RED"

    # Insolvent company (negative equity, negative net profit, positive goodwill, negative AR days)
    insolvent_df = pd.DataFrame(
        [
            {"指标": "归母净利润", "20251231": -5e8},
            {"指标": "扣非净利润", "20251231": -6e8},
            {"指标": "经营现金流量净额", "20251231": -2e8},
            {"指标": "商誉", "20251231": 3e8},
            {"指标": "股东权益合计(净资产)", "20251231": -10e8},
            {"指标": "资产负债率", "20251231": 115.0},
            {"指标": "净资产收益率(ROE)", "20251231": 50.0},  # Double-negative distortion!
            {"指标": "应收账款周转天数", "20251231": -12.0},
        ]
    )
    ins_rep = audit_financials(insolvent_df, "000999", "资不抵债样本", "单测", industry="制造业")
    gw_rule = [r for r in ins_rep.rules if "商誉" in r.dimension][0]
    roe_rule2 = [r for r in ins_rep.rules if "盈利" in r.dimension][0]
    ar_rule = [r for r in ins_rep.rules if "应收" in r.dimension][0]
    assert gw_rule.status == "RED"
    assert roe_rule2.status == "RED"
    assert ar_rule.status == "NA"


def test_local_cache_zero_fd_leak(tmp_path) -> None:
    cache = LocalCache(db_path=tmp_path / "fd_test.db")
    try:
        before_fds = len(os.listdir("/dev/fd")) if os.path.exists("/dev/fd") else 0
        for i in range(120):
            cache.set(f"k:{i}", {"v": i}, 60.0)
            val, stale = cache.get(f"k:{i}")
            assert val == {"v": i} and not stale
        after_fds = len(os.listdir("/dev/fd")) if os.path.exists("/dev/fd") else 0
        if before_fds > 0:
            assert (after_fds - before_fds) <= 4
    finally:
        cache.close()


def test_web_workbench_security_and_api_hardening(tmp_path) -> None:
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
            # Security headers must be enforced
            assert "Content-Security-Policy" in r_home.headers
            assert r_home.headers.get("X-Content-Type-Options") == "nosniff"
            assert r_home.headers.get("X-Frame-Options") == "DENY"

            # Favicon must return 200 SVG (zero 404 console noise)
            r_fav = await client.get("/favicon.ico")
            assert r_fav.status == 200

            r_health = await client.get("/api/health")
            assert r_health.status == 200
            assert (await r_health.json())["ok"] is True

            r_search = await client.get("/api/search?q=")
            assert r_search.status == 200
            assert len((await r_search.json())["hits"]) >= 5

            # Malformed query inputs must return structured 400, NEVER 500
            r_bad_years = await client.get("/api/kline?symbol=600519&years=abc")
            assert r_bad_years.status == 400
            r_bad_params = await client.get("/api/backtest?symbol=600519&strategy=SMA&params=foo,bar")
            assert r_bad_params.status == 400

            # GET /api/audit must NEVER trigger paid AI briefing even if ?ai=1 is passed
            with patch("ashare_terminal.web_server.run_ai_financial_brief") as mock_ai:
                await client.get("/api/audit?symbol=NVDA&ai=1")
                assert mock_ai.call_count == 0

            # POST /api/audit/ai must reject cross-origin CSRF attempts with 403
            r_csrf = await client.post(
                "/api/audit/ai",
                json={"symbol": "600519"},
                headers={"Origin": "https://evil.example"},
            )
            assert r_csrf.status == 403

            # POST /api/audit/ai must reject SSRF / internal metadata base_url with 400
            r_ssrf = await client.post(
                "/api/audit/ai",
                json={"symbol": "600519", "mode": "api", "base_url": "http://169.254.169.254/latest", "api_key": "x"},
            )
            assert r_ssrf.status == 400

            # POST /api/audit/ai must reject non-allowlisted subscription CLI agent names with 400
            r_bad_agent = await client.post(
                "/api/audit/ai",
                json={"symbol": "600519", "mode": "subscription_cli", "agent": "sh;evil"},
            )
            assert r_bad_agent.status == 400

            # /api/ai/status must return structured status + local_agents without exposing secrets
            r_ai_st = await client.get("/api/ai/status")
            assert r_ai_st.status == 200
            ai_j = await r_ai_st.json()
            assert ai_j["ok"] is True and "api_key" not in ai_j and isinstance(ai_j["local_agents"], list)

            # /api/sector missing name must return clean 400
            r_sec_bad = await client.get("/api/sector")
            assert r_sec_bad.status == 400

            # Export CSV must strip malicious characters in symbol/strategy (no header injection)
            r_bad_csv = await client.get(
                "/api/backtest/csv?symbol=600519&strategy=SMA%22;evil=1&params=20,60&years=abc"
            )
            assert r_bad_csv.status == 400

            # /api/audit/memo: cross-origin rejected with 403; local Agent push succeeds & shows up in GET /api/audit
            r_memo_csrf = await client.post(
                "/api/audit/memo",
                json={"symbol": "600519", "memo": "客观分析测试", "agent_name": "Antigravity"},
                headers={"Origin": "https://evil.example"},
            )
            assert r_memo_csrf.status == 403
            r_memo_ok = await client.post(
                "/api/audit/memo",
                json={"symbol": "600519", "memo": "核心亮点：现金流扎实。", "agent_name": "Antigravity"},
            )
            assert r_memo_ok.status == 200
            r_audit_after = await client.get("/api/audit?symbol=600519")
            aj = await r_audit_after.json()
            assert aj.get("agent_memo", {}).get("agent_name") == "Antigravity"
            assert "现金流扎实" in aj.get("agent_memo", {}).get("memo", "")

            # Batch watchlist presets, CSRF guard, size cap, and Webhook SSRF blocking
            r_pre = await client.get("/api/watchlist/presets")
            assert r_pre.status == 200
            pj = await r_pre.json()
            assert pj["ok"] is True and pj["max_size"] == 20 and "default" in pj["presets"]

            r_scan_csrf = await client.post(
                "/api/watchlist/scan",
                json={"symbols": "600519"},
                headers={"Origin": "https://evil.example"},
            )
            assert r_scan_csrf.status == 403

            r_scan_too_many = await client.post(
                "/api/watchlist/scan",
                json={"symbols": [f"6000{i:02d}" for i in range(25)]},
            )
            assert r_scan_too_many.status == 400

            r_push_csrf = await client.post(
                "/api/watchlist/push",
                json={"symbols": "600519", "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/x"},
                headers={"Origin": "https://evil.example"},
            )
            assert r_push_csrf.status == 403

            r_push_ssrf = await client.post(
                "/api/watchlist/push",
                json={"symbols": "600519", "webhook_url": "http://169.254.169.254/latest/meta-data"},
            )
            assert r_push_ssrf.status == 400

            r_push_empty = await client.post(
                "/api/watchlist/push",
                json={"symbols": "600519"},
            )
            assert r_push_empty.status == 400

    try:
        asyncio.run(_run())
    finally:
        cache.close()


def test_watchlist_digest_parser_ssrf_and_push_formatting() -> None:
    from unittest.mock import MagicMock

    from ashare_terminal.watchlist_digest import (
        _build_webhook_payload,
        _validate_webhook_url,
        build_digest_markdown,
        build_watchlist_csv,
        detect_webhook_channel,
        parse_watchlist_symbols,
        push_digest_webhook,
    )

    syms = parse_watchlist_symbols("600519，688981\n600519  usNVDA.OQ;601988")
    assert syms == ["600519", "688981", "usNVDA.OQ", "601988"]

    with pytest.raises(ValueError):
        parse_watchlist_symbols("   ")
    with pytest.raises(ValueError):
        parse_watchlist_symbols([f"6000{i:02d}" for i in range(21)])

    # SSRF guard MUST reject http://, private IPs, link-local metadata, and internal domains
    for bad_url in [
        "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
        "https://169.254.169.254/latest/meta-data",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://192.168.1.1/hook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://printer.local/hook",
        "ftp://open.feishu.cn/x",
    ]:
        with pytest.raises(ValueError):
            _validate_webhook_url(bad_url)

    assert detect_webhook_channel(_validate_webhook_url("https://open.feishu.cn/open-apis/bot/v2/hook/demo")) == "feishu"
    assert detect_webhook_channel(_validate_webhook_url("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo")) == "wecom"
    assert detect_webhook_channel(_validate_webhook_url("https://oapi.dingtalk.com/robot/send?access_token=demo")) == "dingtalk"

    mock_scan = {
        "generated_at": "2026-12-14 16:30:00",
        "strategy": "MOM",
        "years": 5,
        "summary": {
            "total": 2,
            "ok_count": 2,
            "error_count": 0,
            "equity_audited": 2,
            "red_alert_stocks": 1,
            "clean_stocks": 1,
            "non_equity_count": 0,
            "avg_illusion_gap_pct": 14.5,
            "bt_fail_count": 1,
        },
        "items": [
            {
                "ok": True,
                "symbol": "600519",
                "name": "贵州茅台",
                "market": "SH",
                "industry": "酒、饮料和精制茶制造业",
                "price": 1500.0,
                "pct": 1.2,
                "currency_symbol": "¥",
                "trading_rule": "T+1 · ±10%",
                "latest_period": "20260930",
                "is_equity_audit": True,
                "health_score": 95,
                "red_count": 0,
                "yellow_count": 1,
                "green_count": 7,
                "red_dims": [],
                "exempt_dims": [],
                "key_metrics": {"cashflow": "净现比 102%", "debt": "负债率 19%", "roe": "ROE 24%"},
                "bt_naive_pct": 42.0,
                "bt_real_pct": 30.0,
                "bt_bh_pct": 25.0,
                "bt_gap_pct": 12.0,
                "bt_oos_pct": 8.5,
                "bt_verdict": "PASS",
                "error": "",
            },
            {
                "ok": True,
                "symbol": "002024",
                "name": "ST易购",
                "market": "SZ",
                "industry": "零售业",
                "price": 1.85,
                "pct": -2.1,
                "currency_symbol": "¥",
                "trading_rule": "T+1 · ±5%",
                "latest_period": "20260930",
                "is_equity_audit": True,
                "health_score": 32,
                "red_count": 4,
                "yellow_count": 1,
                "green_count": 2,
                "red_dims": ["④ 杠杆负债压力", "⑤ 短期偿债垫"],
                "exempt_dims": [],
                "key_metrics": {"cashflow": "亏损", "debt": "负债率 91%", "roe": "ROE -12%"},
                "bt_naive_pct": 18.0,
                "bt_real_pct": 1.0,
                "bt_bh_pct": -15.0,
                "bt_gap_pct": 17.0,
                "bt_oos_pct": -9.2,
                "bt_verdict": "FAIL",
                "error": "",
            },
        ],
        "disclaimer": "声明：仅作客观财报排雷与回测防偏教学，不构成任何投资建议。",
    }
    md = build_digest_markdown(mock_scan)
    assert "贵州茅台" in md and "ST易购" in md and "不构成任何投资建议" in md
    assert "杠杆负债压力" in md

    csv_bytes = build_watchlist_csv(mock_scan)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert "贵州茅台" in csv_bytes.decode("utf-8")

    # Verify platform payloads use exact required schemas
    feishu_p = _build_webhook_payload("feishu", "测试标题", md)
    assert feishu_p["msg_type"] == "interactive"
    wecom_p = _build_webhook_payload("wecom", "测试标题", md)
    assert wecom_p["msgtype"] == "markdown"
    ding_p = _build_webhook_payload("dingtalk", "测试标题", md)
    assert ding_p["msgtype"] == "markdown"

    # Mocked Feishu webhook call returning non-zero platform error code must report ok=False without leaking token
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"code": 19024, "msg": "Key Words Not Found"}
    with patch("ashare_terminal.watchlist_digest.httpx.post", return_value=fake_resp):
        with patch("ashare_terminal.watchlist_digest.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("110.242.68.66", 443))]):
            res_push = push_digest_webhook(md, webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/SUPER_SECRET_TOKEN")
    assert len(res_push) == 1 and res_push[0]["ok"] is False
    assert "SUPER_SECRET_TOKEN" not in res_push[0]["detail"]


def test_mcp_stdio_protocol_handshake_and_tools(tmp_path) -> None:
    from ashare_terminal.mcp_server import handle_mcp_request

    cache = LocalCache(db_path=tmp_path / "mcp_cache.db")
    eng = MarketDataEngine(cache=cache, timeout=0.05)
    try:
        r_init = handle_mcp_request(
            eng,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        )
        assert r_init and r_init["result"]["serverInfo"]["name"] == "ashare-terminal"

        r_list = handle_mcp_request(eng, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in r_list["result"]["tools"]}
        assert {
            "ashare_check_stock",
            "ashare_backtest",
            "ashare_financial_audit",
            "ashare_sector_stocks",
            "ashare_scan_watchlist",
            "ashare_publish_memo",
        } <= tool_names

        # Invalid symbol returns structured MCP isError=True (never crashes!)
        r_err = handle_mcp_request(
            eng,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "ashare_financial_audit", "arguments": {"symbol": "不存在999"}},
            },
        )
        assert r_err["result"]["isError"] is True
    finally:
        cache.close()


def test_textual_app_all_seven_views_and_initial_hotkey_focus(tmp_path) -> None:
    cache = LocalCache(db_path=tmp_path / "test_cache.db")
    engine = MarketDataEngine(cache=cache, timeout=0.01)

    async def _run() -> None:
        app = AShareTerminalApp(initial_symbol="510300", initial_view="market", engine=engine)
        async with app.run_test(size=(136, 40)) as pilot:
            await pilot.pause(0.2)
            # Initial focus must be None so hotkeys like `t` work immediately without typing into #cmd-input
            assert app.focused is None
            initial_mode = app.cn_color_mode
            await pilot.press("t")
            await pilot.pause(0.1)
            assert app.cn_color_mode is (not initial_mode)

            # Pressing / focuses #cmd-input and Escape blurs it cleanly
            await pilot.press("/")
            await pilot.pause(0.05)
            assert app.focused is not None and app.focused.id == "cmd-input"
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert app.focused is None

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
            app.workers.cancel_all()

    asyncio.run(_run())
