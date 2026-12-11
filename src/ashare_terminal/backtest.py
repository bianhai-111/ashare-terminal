"""A-Share Anti-Hype Quantitative Backtesting Engine.

Compares three side-by-side realities on identical historical bars:
1. Naive Backtest (common AI-generated toy curve): close-bar execution (look-ahead),
   zero commission/tax/slippage, ignores T+1 and daily limit-up/limit-down locks.
2. A-Share Realistic Guardrail Backtest: next-bar open execution (zero look-ahead),
   T+1 lock, 10%/20%/30% limit-up/limit-down order rejection, 0.025% commission
   (min ¥5), 0.05% sell stamp tax (0% for ETFs!), 0.10% slippage, and strict
   70% In-Sample / 30% Out-of-Sample blind audit.
3. Buy & Hold Benchmark: realistic initial purchase and passive holding.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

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
    naive: BacktestMetrics
    realistic: BacktestMetrics
    buy_hold: BacktestMetrics
    illusion_gap_pct: float    # naive.total_return - realistic.total_return
    verdict_level: str         # PASS / WARN / FAIL
    verdict_lines: list[str]


def generate_signals(df: pd.DataFrame, strategy: str, params: list[float]) -> tuple[pd.Series, str]:
    """Generate target position series (1 = long, 0 = flat) strictly from bar t close."""
    close = df["close"].astype(float)
    strat = strategy.upper().strip()

    if strat == "SMA":
        fast = int(params[0]) if len(params) >= 1 else 20
        slow = int(params[1]) if len(params) >= 2 else 60
        if fast >= slow:
            fast, slow = 10, 30
        ma_f = close.rolling(fast).mean()
        ma_s = close.rolling(slow).mean()
        sig = (ma_f > ma_s).astype(int)
        sig.iloc[:slow] = 0
        return sig, f"双均线趋势 SMA({fast}/{slow})"

    if strat == "RSI":
        period = int(params[0]) if len(params) >= 1 else 14
        low_th = float(params[1]) if len(params) >= 2 else 30.0
        high_th = float(params[2]) if len(params) >= 3 else 70.0
        delta = close.diff()
        gain = delta.clip(lower=0.0).rolling(period).mean()
        loss = (-delta.clip(upper=0.0)).rolling(period).mean()
        rs = gain / loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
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
        period = int(params[0]) if len(params) >= 1 else 20
        mult = float(params[1]) if len(params) >= 2 else 2.0
        mid = close.rolling(period).mean()
        std = close.rolling(period).std()
        lower = mid - mult * std
        upper = mid + mult * std
        pos = np.zeros(len(close), dtype=int)
        holding = 0
        for i in range(period, len(close)):
            c = close.iloc[i]
            if holding == 0 and c < lower.iloc[i]:
                holding = 1
            elif holding == 1 and c > upper.iloc[i]:
                holding = 0
            pos[i] = holding
        return pd.Series(pos, index=df.index), f"布林带波段 BOLL({period}, {mult:.1f}σ)"

    if strat == "MOM":
        lb = int(params[0]) if len(params) >= 1 else 20
        ret = close.pct_change(lb)
        sig = (ret > 0).astype(int)
        sig.iloc[:lb] = 0
        return sig, f"动量突破 MOM({lb}日)"

    # Default fallback: SMA 20/60
    ma_f = close.rolling(20).mean()
    ma_s = close.rolling(60).mean()
    sig = (ma_f > ma_s).astype(int)
    sig.iloc[:60] = 0
    return sig, "双均线趋势 SMA(20/60)"


def _compute_stats(
    label: str,
    equity: list[float],
    trades: int,
    wins: int,
    fees: float,
    blocked_buys: int,
    blocked_sells: int,
    split_idx: int,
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
    std = float(np.std(daily_ret))
    sharpe = (float(np.mean(daily_ret)) / std * math.sqrt(242.0)) if std > 1e-12 else 0.0

    win_rate = (wins / trades * 100.0) if trades > 0 else 0.0

    # 70% In-Sample vs 30% Out-of-Sample
    split_idx = max(1, min(split_idx, n - 2))
    is_ret = (norm[split_idx] / norm[0] - 1.0) * 100.0
    oos_slice = norm[split_idx:] / norm[split_idx]
    oos_ret = (oos_slice[-1] - 1.0) * 100.0
    oos_peaks = np.maximum.accumulate(oos_slice)
    oos_dd = abs(float(((oos_slice - oos_peaks) / oos_peaks).min())) * 100.0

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
    """Run Naive vs Realistic A-Share vs Buy&Hold comparison."""
    params = params or []
    clean = df.dropna(subset=["open", "close", "high", "low"]).reset_index(drop=True)
    if len(clean) < 80:
        raise ValueError("历史 K 线不足 80 个交易日，无法进行严谨的样本内外回测。")

    signals, strat_desc = generate_signals(clean, strategy, params)
    n = len(clean)
    split_idx = int(n * 0.70)

    opens = clean["open"].to_numpy(dtype=float)
    closes = clean["close"].to_numpy(dtype=float)
    highs = clean["high"].to_numpy(dtype=float)
    lows = clean["low"].to_numpy(dtype=float)
    dates = clean["date"].astype(str).tolist()
    sig_arr = signals.to_numpy(dtype=int)

    # ── Engine 1: Naive (Same-bar close look-ahead + zero friction + no T+1/limit) ──
    n_cash = initial_capital
    n_shares = 0.0
    n_entry = 0.0
    n_trades = 0
    n_wins = 0
    n_eq: list[float] = []

    for i in range(n):
        c = closes[i]
        # Look-ahead cheat: acts at same-bar close using signal formed by same-bar close,
        # plus even stronger common AI flaw: trades on bar i using signal[i] at open/close with 0 cost.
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

    naive_m = _compute_stats(
        "天真回测(含偏差)",
        n_eq,
        n_trades,
        n_wins,
        0.0,
        0,
        0,
        split_idx,
    )

    # ── Engine 2: Realistic A-Share Guardrail Engine ──────────────────────────
    r_cash = initial_capital
    r_shares = 0.0
    r_entry_cost = 0.0
    r_buy_idx = -999
    r_trades = 0
    r_wins = 0
    r_fees = 0.0
    blocked_buys = 0
    blocked_sells = 0
    r_eq: list[float] = []
    limit_pct = meta.limit_pct
    stamp_tax = meta.stamp_tax_rate

    for i in range(n):
        prev_close = closes[i - 1] if i > 0 else opens[i]
        o = opens[i]
        c = closes[i]
        h = highs[i]
        l = lows[i]

        # Decision comes strictly from bar i-1 (zero look-ahead!)
        desired = sig_arr[i - 1] if i > 0 else 0

        # Detect A-share limit-up / limit-down lock at open or one-word board
        is_limit_up = False
        is_limit_down = False
        if limit_pct > 0.0 and prev_close > 0:
            up_px = prev_close * (1.0 + limit_pct - 0.002)
            dn_px = prev_close * (1.0 - limit_pct + 0.002)
            is_limit_up = (o >= up_px) or (l >= up_px)
            is_limit_down = (o <= dn_px) or (h <= dn_px)

        if desired == 1 and r_shares == 0.0:
            if is_limit_up:
                blocked_buys += 1
            else:
                exec_px = o * (1.0 + slippage_rate)
                # Lot sizing (100 shares per lot in A-share; fractional for US/high-priced fallback)
                lot = 100.0 if meta.market in {"SH", "SZ", "BJ"} else 1.0
                est_fee = max(min_commission, r_cash * commission_rate)
                usable = max(0.0, r_cash - est_fee)
                qty = math.floor(usable / exec_px / lot) * lot
                if qty <= 0 and r_cash > exec_px * 1.01:
                    # Handle ultra-high-priced stocks like Moutai (>1500 yuan/share -> 1 lot > 15万)
                    qty = math.floor(usable / exec_px)
                if qty > 0:
                    gross = qty * exec_px
                    fee = max(min_commission, gross * commission_rate)
                    if gross + fee <= r_cash:
                        r_cash -= (gross + fee)
                        r_shares = qty
                        r_entry_cost = gross + fee
                        r_buy_idx = i
                        r_fees += fee

        elif desired == 0 and r_shares > 0.0:
            # Enforce T+1 lock
            can_sell_t1 = (not meta.t_plus_one) or (i > r_buy_idx)
            if not can_sell_t1 or is_limit_down:
                blocked_sells += 1
            else:
                exec_px = o * (1.0 - slippage_rate)
                gross = r_shares * exec_px
                comm = max(min_commission, gross * commission_rate)
                tax = gross * stamp_tax
                fee = comm + tax
                net = gross - fee
                r_cash += net
                r_fees += fee
                r_trades += 1
                if net > r_entry_cost:
                    r_wins += 1
                r_shares = 0.0
                r_entry_cost = 0.0

        r_eq.append(r_cash + r_shares * c)

    realistic_m = _compute_stats(
        "A股铁闸实盘回测",
        r_eq,
        r_trades,
        r_wins,
        r_fees,
        blocked_buys,
        blocked_sells,
        split_idx,
    )

    # ── Engine 3: Buy & Hold Benchmark ────────────────────────────────────────
    bh_exec = opens[0] * (1.0 + slippage_rate)
    bh_fee = max(min_commission, initial_capital * commission_rate)
    bh_shares = (initial_capital - bh_fee) / bh_exec
    bh_eq = [bh_shares * c for c in closes]
    bh_m = _compute_stats(
        "躺平买入持有",
        bh_eq,
        1,
        1 if bh_eq[-1] > initial_capital else 0,
        bh_fee,
        0,
        0,
        split_idx,
    )

    illusion_gap = round(naive_m.total_return_pct - realistic_m.total_return_pct, 2)

    # Brutally honest diagnostic verdict (anti-hype & educational)
    verdict_lines: list[str] = []
    if illusion_gap >= 5.0:
        verdict_lines.append(
            f"💧 水分蒸发 {illusion_gap:+.2f}%：消除收盘未来函数并计入次日开盘/滑点/佣金"
            f"{'/卖出千0.5印花税' if stamp_tax > 0 else '(ETF免印花税)'}后，收益大幅缩水。"
        )
    else:
        verdict_lines.append(
            f"📏 偏差对比 {illusion_gap:+.2f}%：天真回测与 A 股实盘约束差距较小（交易频率较低，摩擦可控）。"
        )

    if blocked_buys + blocked_sells > 0:
        verdict_lines.append(
            f"🚧 制度拦截：历史共有 {blocked_buys} 次涨停买不进、{blocked_sells} 次跌停/T+1 卖不出，真实资金会被迫踏空或深套。"
        )
    else:
        verdict_lines.append(
            f"🚧 制度校核：已开启 T+1 与 ±{int(limit_pct * 100)}% 涨跌停拦截（本区间触发 0 次一字封板拦截）。"
            if limit_pct > 0
            else "🚧 制度校核：当前为无涨跌停市场（T+0 约束已自动切换）。"
        )

    if realistic_m.oos_return_pct > bh_m.oos_return_pct and realistic_m.oos_return_pct > 0:
        level = "PASS"
        verdict_lines.append(
            f"🧪 样本外闭卷(最后30% · {dates[split_idx]}起)：实盘策略 {realistic_m.oos_return_pct:+.2f}% "
            f"跑赢躺平持有 {bh_m.oos_return_pct:+.2f}%，且最大回撤 {realistic_m.oos_max_dd_pct:.1f}%。"
        )
    elif realistic_m.oos_return_pct > 0:
        level = "WARN"
        verdict_lines.append(
            f"🧪 样本外闭卷(最后30% · {dates[split_idx]}起)：策略虽录得正收益 {realistic_m.oos_return_pct:+.2f}%，"
            f"但未跑赢躺平买入持有({bh_m.oos_return_pct:+.2f}%)，需警惕震荡磨损。"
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
        stamp_tax_rate=stamp_tax,
        naive=naive_m,
        realistic=realistic_m,
        buy_hold=bh_m,
        illusion_gap_pct=illusion_gap,
        verdict_level=level,
        verdict_lines=verdict_lines,
    )
