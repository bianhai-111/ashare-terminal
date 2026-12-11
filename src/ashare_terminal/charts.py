"""Razor-sharp Unicode terminal charts (Candlestick + MA + Volume, 3-Curve Backtest, Sector Heatmap)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from rich.text import Text

from .backtest import BacktestComparison
from .data_engine import SectorItem


def market_colors(cn_mode: bool = True) -> tuple[str, str]:
    """Return (up_color, down_color). Default A-share: red up / green down."""
    if cn_mode:
        return ("#FF4D4F", "#00C48C")
    return ("#00C48C", "#FF4D4F")


def format_pct(pct: float, cn_mode: bool = True) -> Text:
    up_c, dn_c = market_colors(cn_mode)
    if pct > 0:
        return Text(f"+{pct:.2f}%", style=f"bold {up_c}")
    if pct < 0:
        return Text(f"{pct:.2f}%", style=f"bold {dn_c}")
    return Text(" 0.00%", style="#94A3B8")


def render_breadth_bar(up_count: int, down_count: int, width: int = 44, cn_mode: bool = True) -> Text:
    up_c, dn_c = market_colors(cn_mode)
    total = up_count + down_count
    if total <= 0:
        return Text("全市场涨跌分布：等待同花顺行业汇总...", style="#94A3B8")
    up_w = max(1, min(width - 1, round(width * up_count / total)))
    dn_w = width - up_w
    up_pct = up_count / total * 100.0
    t = Text()
    t.append(f"涨 {up_count:,} ({up_pct:.0f}%) ", style=f"bold {up_c}")
    t.append("━" * up_w, style=f"bold {up_c}")
    t.append("━" * dn_w, style=f"bold {dn_c}")
    t.append(f" 跌 {down_count:,}", style=f"bold {dn_c}")
    return t


def render_sector_heatmap(sectors: list[SectorItem], top_n: int = 12, cn_mode: bool = True) -> Text:
    """Render side-by-side top gaining and top lagging sectors with visual bars."""
    up_c, dn_c = market_colors(cn_mode)
    if not sectors:
        return Text("暂无板块热力数据", style="#94A3B8")

    # Pick half strongest and half weakest for maximum visual contrast
    half = max(3, top_n // 2)
    gainers = sectors[:half]
    losers = list(reversed(sectors[-half:])) if len(sectors) >= top_n else []
    selected = gainers + [x for x in losers if x not in gainers]
    max_abs = max((abs(s.pct) for s in selected), default=1.0)
    max_abs = max(max_abs, 1.0)

    out = Text()
    out.append("板块        涨跌幅    热力条        资金/成交\n", style="bold #FFB000")
    out.append("─" * 48 + "\n", style="#334155")

    for i, sec in enumerate(selected):
        if i == len(gainers) and losers:
            out.append("┄" * 48 + "\n", style="#253042")
        color = up_c if sec.pct >= 0 else dn_c
        bar_len = max(1, min(12, round(abs(sec.pct) / max_abs * 12)))
        bar = "█" * bar_len + "░" * (12 - bar_len)

        # Pad CJK name cleanly to display width 11
        name = sec.name[:5]
        disp_w = sum(2 if ord(ch) > 127 else 1 for ch in name)
        pad = " " * max(1, 11 - disp_w)
        out.append(f"{name}{pad}", style="#E2E8F0")
        out.append(f"{sec.pct:+6.2f}%  ", style=f"bold {color}")
        out.append(bar, style=color)
        inflow_str = f" {sec.net_inflow_yi:+6.2f}亿" if sec.net_inflow_yi != 0 else "    --"
        inflow_color = up_c if sec.net_inflow_yi > 0 else (dn_c if sec.net_inflow_yi < 0 else "#64748B")
        out.append(inflow_str + "\n", style=inflow_color)
    return out


def render_candlestick_chart(
    df: pd.DataFrame,
    title: str,
    width: int = 76,
    height: int = 18,
    cn_mode: bool = True,
) -> Text:
    """Render a crisp daily candlestick + MA20/MA60 + volume chart as Rich Text."""
    up_c, dn_c = market_colors(cn_mode)
    if df is None or df.empty:
        return Text("暂无 K 线数据", style="#94A3B8")

    work = df.copy()
    work["ma20"] = work["close"].rolling(20).mean()
    work["ma60"] = work["close"].rolling(60).mean()

    n_bars = max(20, min(len(work), width))
    view = work.tail(n_bars).reset_index(drop=True)

    p_min = float(min(view["low"].min(), view["ma20"].min(skipna=True), view["ma60"].min(skipna=True)))
    p_max = float(max(view["high"].max(), view["ma20"].max(skipna=True), view["ma60"].max(skipna=True)))
    if not math.isfinite(p_min) or not math.isfinite(p_max) or p_max <= p_min:
        p_min = float(view["low"].min())
        p_max = float(view["high"].max()) + 0.01

    span = p_max - p_min
    p_min -= span * 0.04
    p_max += span * 0.04
    span = max(p_max - p_min, 1e-6)

    def y_row(val: float) -> int:
        r = int(round((p_max - val) / span * (height - 1)))
        return max(0, min(height - 1, r))

    # Grid of (char, style)
    grid: list[list[tuple[str, str]]] = [
        [("·" if (r % 4 == 0 and c % 6 == 0) else " ", "#1E293B") for c in range(n_bars)]
        for r in range(height)
    ]

    # Plot candlesticks
    for c in range(n_bars):
        o = float(view.loc[c, "open"])
        cl = float(view.loc[c, "close"])
        h = float(view.loc[c, "high"])
        lo = float(view.loc[c, "low"])
        color = up_c if cl >= o else dn_c

        r_high = y_row(h)
        r_low = y_row(lo)
        r_top = y_row(max(o, cl))
        r_bot = y_row(min(o, cl))

        for r in range(r_high, r_low + 1):
            grid[r][c] = ("│", color)
        for r in range(r_top, r_bot + 1):
            grid[r][c] = ("█" if cl >= o else "┃", color)

    # Overlay MA60 then MA20 so moving averages stay legible
    for c in range(n_bars):
        m60 = view.loc[c, "ma60"]
        if pd.notna(m60):
            r60 = y_row(float(m60))
            if grid[r60][c][0] in (" ", "·"):
                grid[r60][c] = ("─", "#38BDF8")
        m20 = view.loc[c, "ma20"]
        if pd.notna(m20):
            r20 = y_row(float(m20))
            if grid[r20][c][0] in (" ", "·", "─"):
                grid[r20][c] = ("•", "#FFB000")

    out = Text()
    # Header legend
    last = view.iloc[-1]
    out.append(f" {title} ", style="bold #0B0D11 on #FFB000")
    out.append(f"  近{n_bars}交易日(前复权)  ", style="#94A3B8")
    out.append("█ 阳线 ", style=up_c)
    out.append("┃ 阴线 ", style=dn_c)
    if pd.notna(last["ma20"]):
        out.append(f"• MA20:{last['ma20']:.2f} ", style="#FFB000")
    if pd.notna(last["ma60"]):
        out.append(f"─ MA60:{last['ma60']:.2f}", style="#38BDF8")
    out.append("\n")

    # Render price rows with right-hand axis
    for r in range(height):
        price_val = p_max - (r / max(1, height - 1)) * span
        for ch, style in grid[r]:
            out.append(ch, style=style)
        axis_label = f" │ {price_val:8.2f}" if (r % 3 == 0 or r == height - 1) else " │"
        out.append(axis_label + "\n", style="#94A3B8")

    # Volume mini-bars (3 rows)
    vol_max = float(view["volume"].max()) if "volume" in view.columns else 1.0
    vol_max = max(vol_max, 1.0)
    vol_blocks = " ▁▂▃▄▅▆▇█"
    out.append("─" * n_bars + "─┴─ 成交量\n", style="#334155")
    for c in range(n_bars):
        v = float(view.loc[c, "volume"])
        idx = max(1, min(8, int(round(v / vol_max * 8))))
        color = up_c if float(view.loc[c, "close"]) >= float(view.loc[c, "open"]) else dn_c
        out.append(vol_blocks[idx], style=color)
    out.append("  VOL\n", style="#64748B")

    # Date ticks
    d_start = str(view.iloc[0]["date"])
    d_mid = str(view.iloc[n_bars // 2]["date"])
    d_end = str(view.iloc[-1]["date"])
    gap1 = max(1, n_bars // 2 - len(d_start) - len(d_mid) // 2)
    gap2 = max(1, n_bars - len(d_start) - gap1 - len(d_mid) - len(d_end))
    out.append(f"{d_start}{' ' * gap1}{d_mid}{' ' * gap2}{d_end}\n", style="#64748B")
    return out


def render_backtest_chart(
    result: BacktestComparison,
    width: int = 76,
    height: int = 15,
) -> Text:
    """Render 3-curve equity comparison with 70%/30% In-Sample / Out-of-Sample vertical fence."""
    n = len(result.dates)
    if n < 2:
        return Text("样本不足，无法绘制净值曲线", style="#94A3B8")

    cols = max(24, min(width, n))
    idxs = np.linspace(0, n - 1, cols).astype(int)

    c_naive = np.array(result.naive.equity_curve)[idxs]
    c_real = np.array(result.realistic.equity_curve)[idxs]
    c_bh = np.array(result.buy_hold.equity_curve)[idxs]

    y_min = float(min(c_naive.min(), c_real.min(), c_bh.min())) * 0.97
    y_max = float(max(c_naive.max(), c_real.max(), c_bh.max())) * 1.03
    span = max(y_max - y_min, 0.05)

    split_col = int(round(cols * 0.70))

    def y_row(v: float) -> int:
        r = int(round((y_max - v) / span * (height - 1)))
        return max(0, min(height - 1, r))

    grid: list[list[tuple[str, str]]] = [
        [("·" if (r % 4 == 0 and c % 6 == 0) else " ", "#1E293B") for c in range(cols)]
        for r in range(height)
    ]

    # 1.0 baseline
    if y_min < 1.0 < y_max:
        r_base = y_row(1.0)
        for c in range(cols):
            grid[r_base][c] = ("┄", "#334155")

    # 70% / 30% OOS vertical fence
    for r in range(height):
        grid[r][min(split_col, cols - 1)] = ("┆", "#F43F5E")

    # Plot curves in priority order: Buy&Hold -> Naive -> Realistic A-Share (on top)
    for c in range(cols):
        grid[y_row(float(c_bh[c]))][c] = ("·", "#94A3B8")
    for c in range(cols):
        grid[y_row(float(c_naive[c]))][c] = ("░", "#C084FC")
    for c in range(cols):
        grid[y_row(float(c_real[c]))][c] = ("●", "#FFB000")

    out = Text()
    out.append(f" 净值擂台: {result.name} ({result.symbol}) · {result.strategy_desc} ", style="bold #0B0D11 on #FFB000")
    out.append("\n")
    out.append("  ░ 天真回测(含未来函数/0费)  ", style="bold #C084FC")
    out.append("● A股铁闸实盘(T+1/涨跌停/含税费)  ", style="bold #FFB000")
    out.append("· 躺平买入持有  ", style="#94A3B8")
    out.append("┆ 30%样本外闭卷线\n", style="bold #F43F5E")

    for r in range(height):
        val = y_max - (r / max(1, height - 1)) * span
        for ch, st in grid[r]:
            out.append(ch, style=st)
        lbl = f" │ {val:6.2f}x" if (r % 3 == 0 or r == height - 1) else " │"
        out.append(lbl + "\n", style="#94A3B8")

    # Bottom axis with OOS split date
    d0 = result.date_start
    ds = f"┆OOS:{result.split_date}"
    d1 = result.date_end
    g1 = max(1, split_col - len(d0) - 2)
    g2 = max(1, cols - len(d0) - g1 - len(ds) - len(d1))
    out.append(f"{d0}{' ' * g1}", style="#64748B")
    out.append(ds, style="bold #F43F5E")
    out.append(f"{' ' * g2}{d1}\n", style="#64748B")
    return out


def render_yield_spread_chart(
    bond_rows: list[dict],
    width: int = 70,
    height: int = 11,
) -> Text:
    """Render China 10Y vs US 10Y Treasury yield curves for the ECO macro panel."""
    if len(bond_rows) < 2:
        return Text("暂缺中美国债 10Y 收益率序列", style="#94A3B8")

    cols = max(24, min(width, len(bond_rows)))
    idxs = np.linspace(0, len(bond_rows) - 1, cols).astype(int)
    cn = np.array([float(bond_rows[i]["cn10"]) for i in idxs])
    us = np.array([float(bond_rows[i]["us10"]) for i in idxs])

    y_min = min(float(cn.min()), float(us.min())) - 0.25
    y_max = max(float(cn.max()), float(us.max())) + 0.25
    span = max(y_max - y_min, 0.5)

    def y_row(v: float) -> int:
        r = int(round((y_max - v) / span * (height - 1)))
        return max(0, min(height - 1, r))

    grid: list[list[tuple[str, str]]] = [
        [("·" if (r % 3 == 0 and c % 6 == 0) else " ", "#1E293B") for c in range(cols)]
        for r in range(height)
    ]

    for c in range(cols):
        grid[y_row(float(us[c]))][c] = ("◆", "#38BDF8")
        grid[y_row(float(cn[c]))][c] = ("●", "#FF4D4F")

    latest = bond_rows[-1]
    out = Text()
    out.append(" 中美 10 年期国债收益率走势 & 利差 ", style="bold #0A0D12 on #FFB000")
    out.append(f"  ● 中国10Y: {latest['cn10']:.2f}%  ", style="bold #FF4D4F")
    out.append(f"◆ 美国10Y: {latest['us10']:.2f}%  ", style="bold #38BDF8")
    out.append(f"中美利差: {latest['spread_bp']:+.0f}bp\n", style="bold #FFB000")

    for r in range(height):
        val = y_max - (r / max(1, height - 1)) * span
        for ch, st in grid[r]:
            out.append(ch, style=st)
        lbl = f" │ {val:5.2f}%" if (r % 3 == 0 or r == height - 1) else " │"
        out.append(lbl + "\n", style="#94A3B8")

    d0 = str(bond_rows[0]["date"])
    d1 = str(bond_rows[-1]["date"])
    gap = max(1, cols - len(d0) - len(d1))
    out.append(f"{d0}{' ' * gap}{d1}\n", style="#64748B")
    return out
