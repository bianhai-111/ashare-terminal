"""A-Share Anti-Hype Quantitative Backtesting Engine (v0.4.1).

Key rigor guarantees:
- Strict 100-share A-share board-lot enforcement (never silently buys odd lots;
  scales initial capital strictly from bar-0 opening price with ZERO future look-ahead).
- Strict parameter validation (rejects NaN / Inf / negative windows cleanly).
- Complete trade-by-trade audit log + unclosed end-of-window mark-to-market visibility + CSV export.
- Exchange-calibrated ±5%/±10%/±20%/±30% limit-up/limit-down lock detection on true multiplicative-return prices.
- Realistic friction: next-day open execution (structurally enforces T+1), commission (万2.5 min ¥5),
  transfer fee (万0.1 both ways on SH/SZ stocks), sell stamp tax (万5 A-share / 0.1% both ways HK / 0 ETF & US),
  and 0.1% slippage.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .data_engine import InstrumentMeta


@dataclass
class BacktestMetrics:
    label: str
    total_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    sharpe: float
    trades: int
    win_rate_pct: float
    total_fees_yuan: float
    blocked_buys: int
    blocked_sells: int
    is_return_pct: float       # First 70% In-Sample return
    oos_return_pct: float      # Last 30% Out-of-Sample blind test return
    oos_max_dd_pct: float
    equity_curve: list[float]  # Normalized to 1.0 at start


@dataclass
class BacktestComparison:
    symbol: str
    name: str
    strategy_desc: str
    date_start: str
    date_end: str
    split_date: str
    bars: int
    dates: list[str]
    limit_pct: float
    stamp_tax_rate: float
    initial_capital: float
    capital_note: str
    naive: BacktestMetrics
    realistic: BacktestMetrics
    buy_hold: BacktestMetrics
    illusion_gap_pct: float    # naive.total_return - realistic.total_return
    verdict_level: str         # PASS / WARN / FAIL
    verdict_lines: list[str]
    trade_log: list[dict[str, Any]] = field(default_factory=list)
    currency_symbol: str = "¥"


def _require_int(val: float, name: str, lo: int, hi: int) -> int:
    if not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"策略参数 {name} 必须为有限数值。")
    iv = int(val)
    if iv < lo or iv > hi:
        raise ValueError(f"策略参数 {name}={iv} 超出合理区间 [{lo}, {hi}]。")
    return iv


def _require_float(val: float, name: str, lo: float, hi: float) -> float:
    if not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"策略参数 {name} 必须为有限数值。")
    fv = float(val)
    if fv < lo or fv > hi:
        raise ValueError(f"策略参数 {name}={fv} 超出合理区间 [{lo}, {hi}]。")
    return fv


def generate_signals(df: pd.DataFrame, strategy: str, params: list[float]) -> tuple[pd.Series, str]:
    """Generate target position series (1 = long, 0 = flat) strictly from bar t close."""
    close = df["close"].astype(float)
    strat = strategy.upper().strip()

    if strat == "SMA":
        fast = _require_int(params[0], "快线周期", 1, 250) if len(params) >= 1 else 20
        slow = _require_int(params[1], "慢线周期", 2, 500) if len(params) >= 2 else 60
        if fast >= slow:
            raise ValueError(f"SMA 快线周期 ({fast}) 必须小于慢线周期 ({slow})。")
        ma_f = close.rolling(fast).mean()
        ma_s = close.rolling(slow).mean()
        sig = (ma_f > ma_s).astype(int)
        sig.iloc[:slow] = 0
        return sig, f"双均线趋势 SMA({fast}/{slow})"

    if strat == "RSI":
        period = _require_int(params[0], "RSI周期", 2, 250) if len(params) >= 1 else 14
        low_th = _require_float(params[1], "超卖阈值", 1.0, 90.0) if len(params) >= 2 else 30.0
        high_th = _require_float(params[2], "超买阈值", 10.0, 99.0) if len(params) >= 3 else 70.0
        if low_th >= high_th:
            raise ValueError(f"RSI 超卖阈值 ({low_th}) 必须小于超买阈值 ({high_th})。")
        delta = close.diff()
        gain = delta.clip(lower=0.0).rolling(period).mean()
        loss = (-delta.clip(upper=0.0)).rolling(period).mean()
        rs = gain / loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        # Handle loss == 0 cleanly: unbroken rally has RSI = 100.0 (NEVER NaN that skips sell signals!)
        rsi = rsi.where(~((loss == 0.0) & (gain > 0.0)), 100.0)
        rsi = rsi.where(~((loss == 0.0) & (gain == 0.0)), 50.0)

        pos = np.zeros(len(close), dtype=int)
        holding = 0
        for i in range(period, len(close)):
            v = rsi.iloc[i]
            if not np.isnan(v):
                if holding == 0 and v < low_th:
                    holding = 1
                elif holding == 1 and v > high_th:
                    holding = 0
            pos[i] = holding
        return pd.Series(pos, index=df.index), f"RSI均值回归({period}, <{low_th:.0f}买/>{high_th:.0f}卖)"

    if strat == "BOLL":
        period = _require_int(params[0], "布林周期", 2, 250) if len(params) >= 1 else 20
        mult = _require_float(params[1], "标准差倍数", 0.1, 10.0) if len(params) >= 2 else 2.0
        mid = close.rolling(period).mean()
        std = close.rolling(period).std()
        lower = mid - mult * std
        upper = mid + mult * std
        pos = np.zeros(len(close), dtype=int)
        holding = 0
        for i in range(period, len(close)):
            c = close.iloc[i]
            lo_v = lower.iloc[i]
            up_v = upper.iloc[i]
            if not (np.isnan(lo_v) or np.isnan(up_v)):
                if holding == 0 and c < lo_v:
                    holding = 1
                elif holding == 1 and c > up_v:
                    holding = 0
            pos[i] = holding
        return pd.Series(pos, index=df.index), f"布林带波段 BOLL({period}, {mult:.1f}σ)"

    if strat == "MOM":
        lb = _require_int(params[0], "动量窗口", 1, 250) if len(params) >= 1 else 20
        ret = close.pct_change(lb)
        sig = (ret > 0).astype(int)
        sig.iloc[:lb] = 0
        return sig, f"动量突破 MOM({lb}日)"

    ma_f = close.rolling(20).mean()
    ma_s = close.rolling(60).mean()
    sig = (ma_f > ma_s).astype(int)
    sig.iloc[:60] = 0
    return sig, "双均线趋势 SMA(20/60)"


def _currency_for_market(market: str) -> str:
    if market == "US":
        return "$"
    if market == "HK":
        return "HK$"
    return "¥"


def _select_capital_for_lot_rule(
    opens: np.ndarray,
    meta: InstrumentMeta,
    requested_capital: float,
) -> tuple[float, float, str, str]:
    """Ensure A-share simulation strictly respects 100-share board lots using ONLY bar-0 price (zero look-ahead)."""
    ccy = _currency_for_market(meta.market)
    if meta.market not in {"SH", "SZ", "BJ"}:
        lot_lbl = "1股起买(港股按1股近似)" if meta.market == "HK" else "1股起买"
        return requested_capital, 1.0, f"模拟本金 {ccy}{requested_capital:,.0f} · {lot_lbl}", ccy

    lot = 100.0
    # Strictly use bar-0 initial open price (NEVER future max(opens)!)
    init_open = float(opens[0]) if len(opens) else 10.0
    needed_2_lots = init_open * lot * 2.1
    if requested_capital >= needed_2_lots:
        return requested_capital, lot, f"模拟本金 {ccy}{requested_capital:,.0f} · 严格100股整手", ccy

    for tier in (200_000.0, 500_000.0, 1_000_000.0, 2_000_000.0):
        if tier >= needed_2_lots:
            return tier, lot, f"高价股期初升档本金 {ccy}{tier:,.0f} · 严格100股整手", ccy
    scaled = math.ceil(needed_2_lots / 500_000.0) * 500_000.0
    return scaled, lot, f"高价股期初升档本金 {ccy}{scaled:,.0f} · 严格100股整手", ccy


def _compute_stats(
    label: str,
    equity: list[float],
    trades: int,
    wins: int,
    fees: float,
    blocked_buys: int,
    blocked_sells: int,
    split_idx: int,
    rf_annual: float = 0.02,
) -> BacktestMetrics:
    arr = np.array(equity, dtype=float)
    norm = arr / arr[0] if arr[0] > 0 else np.ones_like(arr)
    n = len(norm)
    total_ret = (norm[-1] - 1.0) * 100.0
    years = max(n / 242.0, 1.0 / 242.0)
    cagr = ((norm[-1] ** (1.0 / years)) - 1.0) * 100.0 if norm[-1] > 0 else -100.0

    peaks = np.maximum.accumulate(norm)
    dd = (norm - peaks) / np.where(peaks > 0, peaks, 1.0)
    max_dd = abs(float(dd.min())) * 100.0

    daily_ret = np.diff(norm) / np.where(norm[:-1] > 0, norm[:-1], 1.0)
    rf_daily = rf_annual / 242.0
    excess = daily_ret - rf_daily
    std = float(np.std(excess, ddof=1)) if len(excess) > 1 else 0.0
    sharpe = (float(np.mean(excess)) / std * math.sqrt(242.0)) if std > 1e-12 else 0.0

    win_rate = (wins / trades * 100.0) if trades > 0 else 0.0

    split_idx = max(1, min(split_idx, n - 2))
    is_ret = (norm[split_idx] / norm[0] - 1.0) * 100.0
    denom = norm[split_idx] if norm[split_idx] > 1e-12 else 1.0
    oos_slice = norm[split_idx:] / denom
    oos_ret = (oos_slice[-1] - 1.0) * 100.0
    oos_peaks = np.maximum.accumulate(oos_slice)
    oos_dd = abs(float(((oos_slice - oos_peaks) / np.where(oos_peaks > 0, oos_peaks, 1.0)).min())) * 100.0

    return BacktestMetrics(
        label=label,
        total_return_pct=round(total_ret, 2),
        cagr_pct=round(cagr, 2),
        max_drawdown_pct=round(max_dd, 2),
        sharpe=round(sharpe, 2),
        trades=trades,
        win_rate_pct=round(win_rate, 1),
        total_fees_yuan=round(fees, 1),
        blocked_buys=blocked_buys,
        blocked_sells=blocked_sells,
        is_return_pct=round(is_ret, 2),
        oos_return_pct=round(oos_ret, 2),
        oos_max_dd_pct=round(oos_dd, 2),
        equity_curve=[round(float(x), 4) for x in norm],
    )


def run_ashare_backtest(
    df: pd.DataFrame,
    meta: InstrumentMeta,
    name: str,
    strategy: str = "SMA",
    params: list[float] | None = None,
    initial_capital: float = 100_000.0,
    commission_rate: float = 0.00025,
    min_commission: float = 5.0,
    slippage_rate: float = 0.001,
) -> BacktestComparison:
    """Run Naive vs Realistic A-Share vs Buy&Hold comparison with strict board lots."""
    params = params or []
    clean = df.dropna(subset=["open", "close", "high", "low"]).copy()
    clean = clean[(clean["open"] > 0) & (clean["close"] > 0) & (clean["high"] > 0) & (clean["low"] > 0)].reset_index(drop=True)
    if len(clean) < 80:
        raise ValueError(f"有效正价历史 K 线仅 {len(clean)} 根（需 >=80 个交易日）才能执行严谨样本内外回测。")

    signals, strat_desc = generate_signals(clean, strategy, params)
    n = len(clean)
    split_idx = int(n * 0.70)

    opens = clean["open"].to_numpy(dtype=float)
    closes = clean["close"].to_numpy(dtype=float)
    highs = clean["high"].to_numpy(dtype=float)
    lows = clean["low"].to_numpy(dtype=float)
    dates = clean["date"].astype(str).tolist()
    sig_arr = signals.to_numpy(dtype=int)

    cap, lot, cap_note, ccy = _select_capital_for_lot_rule(opens, meta, initial_capital)
    # Market-accurate fees: A-share transfer fee (万0.1 both ways on stocks), HK stamp duty both ways
    transfer_rate = 0.00001 if (meta.market in {"SH", "SZ"} and not meta.is_etf and not meta.is_index) else 0.0
    buy_stamp_tax = meta.stamp_tax_rate if meta.market == "HK" else 0.0
    sell_stamp_tax = meta.stamp_tax_rate
    eff_min_comm = min_commission if meta.market in {"SH", "SZ", "BJ"} else 1.0

    # ── Engine 1: Naive (Same-bar close look-ahead + zero friction + no T+1/limit) ──
    n_cash = cap
    n_shares = 0.0
    n_entry = 0.0
    n_trades = 0
    n_wins = 0
    n_eq: list[float] = []

    for i in range(n):
        c = closes[i]
        target = sig_arr[i]
        if target == 1 and n_shares == 0.0:
            n_shares = n_cash / c
            n_cash = 0.0
            n_entry = c
        elif target == 0 and n_shares > 0.0:
            n_cash = n_shares * c
            n_trades += 1
            if c > n_entry:
                n_wins += 1
            n_shares = 0.0
        n_eq.append(n_cash + n_shares * c)

    naive_m = _compute_stats("天真回测(含偏差)", n_eq, n_trades, n_wins, 0.0, 0, 0, split_idx)

    # ── Engine 2: Realistic A-Share Guardrail Engine ──────────────────────────
    # Daily bar execution (signal at bar t-1 close -> order at bar t open) structurally enforces T+1.
    r_cash = cap
    r_shares = 0.0
    r_entry_cost = 0.0
    r_entry_date = ""
    r_entry_px = 0.0
    r_entry_fee = 0.0
    r_trades = 0
    r_wins = 0
    r_fees = 0.0
    blocked_buys = 0
    blocked_sells = 0
    r_eq: list[float] = []
    trade_log: list[dict[str, Any]] = []
    limit_pct = meta.limit_pct

    for i in range(n):
        prev_close = closes[i - 1] if i > 0 else opens[i]
        o = opens[i]
        c = closes[i]
        h = highs[i]
        l = lows[i]

        desired = sig_arr[i - 1] if i > 0 else 0

        is_limit_up = False
        is_limit_down = False
        if limit_pct > 0.0 and prev_close > 0:
            # 0.002 buffer covers 0.01 RMB tick rounding on China exchanges
            up_px = prev_close * (1.0 + limit_pct - 0.002)
            dn_px = prev_close * (1.0 - limit_pct + 0.002)
            is_limit_up = (o >= up_px) or (l >= up_px)
            is_limit_down = (o <= dn_px) or (h <= dn_px)

        if desired == 1 and r_shares == 0.0:
            if is_limit_up:
                blocked_buys += 1
            else:
                exec_px = o * (1.0 + slippage_rate)
                est_fee = max(eff_min_comm, r_cash * commission_rate) + r_cash * (transfer_rate + buy_stamp_tax)
                usable = max(0.0, r_cash - est_fee)
                # Strict lot sizing (100 shares on A-shares, NEVER odd lots!)
                qty = math.floor(usable / exec_px / lot) * lot
                if qty > 0:
                    gross = qty * exec_px
                    fee = max(eff_min_comm, gross * commission_rate) + gross * (transfer_rate + buy_stamp_tax)
                    if gross + fee <= r_cash:
                        r_cash -= (gross + fee)
                        r_shares = qty
                        r_entry_cost = gross + fee
                        r_entry_date = dates[i]
                        r_entry_px = exec_px
                        r_entry_fee = fee
                        r_fees += fee

        elif desired == 0 and r_shares > 0.0:
            if is_limit_down:
                blocked_sells += 1
            else:
                exec_px = o * (1.0 - slippage_rate)
                gross = r_shares * exec_px
                comm = max(eff_min_comm, gross * commission_rate)
                tax = gross * sell_stamp_tax
                xfer = gross * transfer_rate
                fee = comm + tax + xfer
                net = gross - fee
                pnl = net - r_entry_cost
                ret_pct = (pnl / r_entry_cost * 100.0) if r_entry_cost > 0 else 0.0
                r_cash += net
                r_fees += fee
                r_trades += 1
                if pnl > 0:
                    r_wins += 1
                trade_log.append(
                    {
                        "entry_date": r_entry_date,
                        "entry_price": round(r_entry_px, 4),
                        "exit_date": dates[i],
                        "exit_price": round(exec_px, 4),
                        "shares": int(r_shares),
                        "fees_yuan": round(r_entry_fee + fee, 2),
                        "net_pnl_yuan": round(pnl, 2),
                        "return_pct": round(ret_pct, 2),
                        "phase": "OOS(样本外)" if i >= split_idx else "IS(样本内)",
                    }
                )
                r_shares = 0.0
                r_entry_cost = 0.0

        r_eq.append(r_cash + r_shares * c)

    # Record any unclosed end-of-window position transparently as mark-to-market in trade_log
    has_open_pos = r_shares > 0.0
    if has_open_pos:
        mtm_gross = r_shares * closes[-1]
        mtm_pnl = mtm_gross - r_entry_cost
        mtm_ret = (mtm_pnl / r_entry_cost * 100.0) if r_entry_cost > 0 else 0.0
        trade_log.append(
            {
                "entry_date": r_entry_date,
                "entry_price": round(r_entry_px, 4),
                "exit_date": f"{dates[-1]}(持仓中)",
                "exit_price": round(float(closes[-1]), 4),
                "shares": int(r_shares),
                "fees_yuan": round(r_entry_fee, 2),
                "net_pnl_yuan": round(mtm_pnl, 2),
                "return_pct": round(mtm_ret, 2),
                "phase": "OPEN(未平仓)",
            }
        )

    realistic_m = _compute_stats(
        "A股铁闸实盘回测" if meta.market in {"SH", "SZ", "BJ"} else f"{meta.market}实盘规则回测",
        r_eq, r_trades, r_wins, r_fees, blocked_buys, blocked_sells, split_idx,
    )

    # ── Engine 3: Buy & Hold Benchmark ────────────────────────────────────────
    bh_exec = opens[0] * (1.0 + slippage_rate)
    bh_est_fee = max(eff_min_comm, cap * commission_rate) + cap * (transfer_rate + buy_stamp_tax)
    bh_qty = math.floor(max(0.0, cap - bh_est_fee) / bh_exec / lot) * lot
    bh_actual_fee = (
        max(eff_min_comm, bh_qty * bh_exec * commission_rate) + bh_qty * bh_exec * (transfer_rate + buy_stamp_tax)
        if bh_qty > 0
        else 0.0
    )
    bh_cash_left = cap - bh_qty * bh_exec - bh_actual_fee if bh_qty > 0 else cap
    bh_eq = [bh_cash_left + bh_qty * c for c in closes]
    bh_m = _compute_stats(
        "躺平买入持有", bh_eq, 1 if bh_qty > 0 else 0, 1 if bh_eq[-1] > cap else 0, bh_actual_fee, 0, 0, split_idx
    )

    illusion_gap = round(naive_m.total_return_pct - realistic_m.total_return_pct, 2)
    fee_drag_pct = (realistic_m.total_fees_yuan / cap * 100.0) if cap > 0 else 0.0

    verdict_lines: list[str] = []
    if illusion_gap >= 5.0:
        verdict_lines.append(
            f"💧 水分蒸发 {illusion_gap:+.2f}%：消除收盘未来函数并计入次日开盘/滑点/佣金"
            f"{'/印花税' if sell_stamp_tax > 0 else '(免印花税)'}后，收益大幅缩水（累计费税 {ccy}{realistic_m.total_fees_yuan:,.0f}）。"
        )
    elif realistic_m.trades > 25 or fee_drag_pct >= 2.5:
        verdict_lines.append(
            f"📏 偏差对比 {illusion_gap:+.2f}%：净值差受隔夜跳空部分对冲，但实际换手频繁（{realistic_m.trades} 笔，费税磨损 {ccy}{realistic_m.total_fees_yuan:,.0f}，占本金 {fee_drag_pct:.1f}%），绝非低摩擦策略！"
        )
    else:
        verdict_lines.append(
            f"📏 偏差对比 {illusion_gap:+.2f}%：天真回测与实盘约束差距较小（已平仓 {realistic_m.trades} 笔，费税占本金 {fee_drag_pct:.1f}%）。"
        )

    if blocked_buys + blocked_sells > 0:
        verdict_lines.append(
            f"🚧 制度拦截：触发 {blocked_buys} 次涨停买不进、{blocked_sells} 次跌停锁死卖不出，实盘存在踏空或闷杀风险。"
        )
    else:
        verdict_lines.append(
            f"🚧 制度校核：次日开盘成交已结构性遵守 T+1，并启用 ±{int(limit_pct * 100)}% 涨跌停拦截（{cap_note}，本区间 0 次封板拦截）。"
            if limit_pct > 0
            else f"🚧 制度校核：无涨跌停市场模式（{cap_note}）。"
        )

    if has_open_pos:
        verdict_lines.append(
            f"📌 期末持仓提示：截至 {dates[-1]} 仍有 {int(r_shares):,} 股未平仓（已按收盘价盯市计入净值，并在交易流水末行标为 OPEN）。"
        )

    if realistic_m.oos_return_pct > bh_m.oos_return_pct and realistic_m.oos_return_pct > 0:
        level = "PASS"
        verdict_lines.append(
            f"🧪 样本外闭卷(最后30% · {dates[split_idx]}起)：实盘策略 {realistic_m.oos_return_pct:+.2f}% "
            f"跑赢躺平持有 {bh_m.oos_return_pct:+.2f}%，最大回撤 {realistic_m.oos_max_dd_pct:.1f}%。"
        )
    elif realistic_m.oos_return_pct > 0:
        level = "WARN"
        verdict_lines.append(
            f"🧪 样本外闭卷(最后30% · {dates[split_idx]}起)：策略虽录得 {realistic_m.oos_return_pct:+.2f}%，"
            f"但跑输躺平持有({bh_m.oos_return_pct:+.2f}%)，警惕频繁换手磨损。"
        )
    else:
        level = "FAIL"
        verdict_lines.append(
            f"🧪 样本外闭卷打脸(最后30% · {dates[split_idx]}起)：实盘策略亏损 {realistic_m.oos_return_pct:+.2f}% "
            f"(同期买入持有 {bh_m.oos_return_pct:+.2f}%)，严禁直接照搬历史参数！"
        )

    return BacktestComparison(
        symbol=meta.pure_code,
        name=name,
        strategy_desc=strat_desc,
        date_start=dates[0],
        date_end=dates[-1],
        split_date=dates[split_idx],
        bars=n,
        dates=dates,
        limit_pct=limit_pct,
        stamp_tax_rate=sell_stamp_tax,
        initial_capital=cap,
        capital_note=cap_note,
        naive=naive_m,
        realistic=realistic_m,
        buy_hold=bh_m,
        illusion_gap_pct=illusion_gap,
        verdict_level=level,
        verdict_lines=verdict_lines,
        trade_log=trade_log,
        currency_symbol=ccy,
    )


def export_trades_csv(result: BacktestComparison, out_dir: Path | None = None) -> Path:
    """Export realistic A-share backtest trade log to CSV for external audit."""
    target_dir = out_dir or (Path.home() / ".cache" / "ashare-terminal" / "exports")
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_strat = "".join(ch if ch.isalnum() else "_" for ch in result.strategy_desc)[:24]
    out_path = target_dir / f"bt_{result.symbol}_{safe_strat}.csv"
    fieldnames = [
        "entry_date", "entry_price", "exit_date", "exit_price",
        "shares", "fees_yuan", "net_pnl_yuan", "return_pct", "phase",
    ]
    with out_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in result.trade_log:
            writer.writerow(row)
    return out_path
