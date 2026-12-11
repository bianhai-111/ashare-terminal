"""AShare Terminal — Textual Institutional A-Share Research & Anti-Hype Backtest TUI."""

from __future__ import annotations

import datetime as dt
import shlex
from typing import Any

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, ContentSwitcher, DataTable, Input, Static

from . import __version__
from .backtest import BacktestComparison, run_ashare_backtest
from .charts import (
    format_pct,
    market_colors,
    render_backtest_chart,
    render_breadth_bar,
    render_candlestick_chart,
    render_sector_heatmap,
)
from .data_engine import (
    MarketDataEngine,
    MarketSnapshot,
    Quote,
    market_trading_status,
    normalize_symbol,
)
from .fin_audit import FinancialAuditReport, audit_financials, run_ai_financial_brief


def parse_terminal_command(raw: str, current_symbol: str = "510300") -> tuple[str, dict[str, Any]]:
    """Parse Bloomberg/Wind-style commands.

    Supported syntax:
      MARKET / MKT               -> Market Overview
      510300 GP / 茅台 GP / 600519 -> Candlestick Chart (GP)
      510300 BT SMA 20 60        -> Anti-Hype A-Share Backtest
      BT RSI 14 30 70            -> Backtest current symbol
      600519 FA / FA             -> 8-Dim Financial Red-Flag Audit
      600519 AI / AI             -> Trigger AI Deep Financial Brief
      LHB / NEWS                 -> Dragon-Tiger List & CLS Flash News
      THEME                      -> Toggle A-share Red-Up vs US Green-Up
      HELP                       -> Show command cheatsheet
    """
    text = raw.strip()
    if not text:
        return "MARKET", {}

    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()

    upper = [t.upper() for t in tokens]
    first = upper[0]

    if first in {"MARKET", "MKT", "WORLD", "HOME", "F1"}:
        return "MARKET", {}
    if first in {"LHB", "NEWS", "CLS", "F5"}:
        return "LHB", {}
    if first in {"THEME", "COLOR"}:
        return "THEME", {}
    if first in {"HELP", "?"}:
        return "HELP", {}
    if first == "GP":
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "GP", {"symbol": sym}
    if first == "FA":
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "FA", {"symbol": sym}
    if first == "AI":
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "AI", {"symbol": sym}
    if first == "BT":
        return _parse_bt_args(tokens[1:], current_symbol)

    # Otherwise first token is a symbol/alias: e.g. "600519 FA", "510300 BT SMA 20 60", "茅台"
    sym = tokens[0]
    if len(tokens) == 1:
        return "GP", {"symbol": sym}

    second = upper[1]
    if second in {"GP", "CHART", "K"}:
        return "GP", {"symbol": sym}
    if second in {"FA", "AUDIT", "FIN"}:
        return "FA", {"symbol": sym}
    if second in {"AI", "LLM"}:
        return "AI", {"symbol": sym}
    if second in {"BT", "BACKTEST"}:
        return _parse_bt_args(tokens[2:], sym)

    return "GP", {"symbol": sym}


def _parse_bt_args(args: list[str], default_symbol: str) -> tuple[str, dict[str, Any]]:
    sym = default_symbol
    rest = list(args)
    strategies = {"SMA", "RSI", "BOLL", "MOM"}
    if rest and rest[0].upper() not in strategies:
        sym = rest.pop(0)
    strategy = rest.pop(0).upper() if rest and rest[0].upper() in strategies else "SMA"
    params: list[float] = []
    for tok in rest:
        try:
            params.append(float(tok))
        except ValueError:
            pass
    return "BT", {"symbol": sym, "strategy": strategy, "params": params}


class AShareTerminalApp(App[None]):
    """Open-source A-Share institutional terminal built with Textual + AKShare."""

    CSS_PATH = "styles.tcss"
    TITLE = "ASHARE TERMINAL"

    BINDINGS = [
        Binding("f1", "switch_view('market')", "全景", show=False),
        Binding("f2", "switch_view('gp')", "K线", show=False),
        Binding("f3", "switch_view('bt')", "防画饼回测", show=False),
        Binding("f4", "switch_view('fa')", "财报排雷", show=False),
        Binding("f5", "switch_view('lhb')", "资金快讯", show=False),
        Binding("slash", "focus_cmd", "命令", show=False),
        Binding("r", "refresh_current", "刷新", show=False),
        Binding("t", "toggle_colors", "切换红涨/绿涨", show=False),
        Binding("q", "quit", "退出", show=False),
    ]

    def __init__(
        self,
        initial_symbol: str = "510300",
        initial_view: str = "market",
        engine: MarketDataEngine | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine or MarketDataEngine()
        self.current_symbol = initial_symbol
        self.initial_view = initial_view
        self.cn_color_mode = True  # True = A股红涨绿跌; False = 美股绿涨红跌
        self.last_bt_strategy = "SMA"
        self.last_bt_params: list[float] = [20, 60]
        self._watchlist_codes: list[str] = []
        self._lhb_codes: list[str] = []
        self._last_fa_report: FinancialAuditReport | None = None
        self._status_msg = "就绪 · 输入如 600519 GP / 510300 BT SMA 20 60 / 600519 FA"

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Static(f" ⚡ ASHARE TERMINAL v{__version__} ", id="brand-tag")
            yield Input(
                placeholder="敲指令回车: 510300 GP | 510300 BT SMA 20 60 | 600519 FA | 茅台 | MARKET | LHB | HELP",
                id="cmd-input",
            )

        with Horizontal(id="nav-bar"):
            yield Button("F1 全景 MARKET", id="btn-market", classes="nav-btn active")
            yield Button("F2 K线 GP", id="btn-gp", classes="nav-btn")
            yield Button("F3 防画饼回测 BT", id="btn-bt", classes="nav-btn")
            yield Button("F4 财报排雷 FA", id="btn-fa", classes="nav-btn")
            yield Button("F5 龙虎快讯 LHB", id="btn-lhb", classes="nav-btn")
            yield Button("↻ 刷新(R)", id="btn-refresh", classes="nav-btn")
            yield Button("🎨 红涨绿跌(T)", id="btn-theme", classes="nav-btn")

        with ContentSwitcher(initial="view-market", id="main-switcher"):
            # ── View 1: Market Overview ──
            with Container(id="view-market"):
                with Horizontal(id="market-grid"):
                    with Vertical(id="market-left"):
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 全球核心指数 · 实时联动（A股 / 港股 / 美股）", classes="panel-title")
                            yield DataTable(id="indices-table", cursor_type="row")
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 核心观察池（点击行秒切 K 线）", classes="panel-title")
                            yield DataTable(id="watchlist-table", cursor_type="row")
                    with Vertical(id="market-right"):
                        yield Static("加载全市场涨跌分布...", id="breadth-widget")
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 行业板块热力雷达（领涨 / 领跌 + 主力净流入）", classes="panel-title")
                            yield Static("正在拉取行业热力图...", id="sector-heatmap")

            # ── View 2: Candlestick Chart (GP) ──
            with Container(id="view-gp"):
                yield Static("正在加载行情...", id="gp-top")
                with Horizontal(id="gp-quick-bar"):
                    yield Button("沪深300ETF(510300)", id="q-510300", classes="nav-btn")
                    yield Button("贵州茅台(600519)", id="q-600519", classes="nav-btn")
                    yield Button("宁德时代(300750)", id="q-300750", classes="nav-btn")
                    yield Button("中芯国际(688981)", id="q-688981", classes="nav-btn")
                    yield Button("腾讯(00700)", id="q-00700", classes="nav-btn")
                    yield Button("英伟达(NVDA)", id="q-NVDA", classes="nav-btn")
                    yield Button("▶ 去跑防画饼回测", id="q-goto-bt", classes="nav-btn active")
                with VerticalScroll(id="gp-chart-box"):
                    yield Static("正在加载日线前复权 K 线...", id="gp-chart")

            # ── View 3: Anti-Hype A-Share Backtest (BT) ──
            with VerticalScroll(id="view-bt"):
                with Horizontal(id="bt-quick-bar"):
                    yield Button("SMA(20/60)双均线", id="bt-sma", classes="nav-btn active")
                    yield Button("RSI(14)均值回归", id="bt-rsi", classes="nav-btn")
                    yield Button("BOLL(20)布林波段", id="bt-boll", classes="nav-btn")
                    yield Button("MOM(20)动量突破", id="bt-mom", classes="nav-btn")
                    yield Button("测 510300(ETF免税)", id="bt-sym-510300", classes="nav-btn")
                    yield Button("测 300750(20%涨跌停)", id="bt-sym-300750", classes="nav-btn")
                    yield Button("测 600519(10%主板)", id="bt-sym-600519", classes="nav-btn")
                with Container(id="bt-chart-box"):
                    yield Static("正在运行 A 股防画饼回测引擎...", id="bt-chart")
                yield DataTable(id="bt-metrics-table", cursor_type="row")
                yield Static("等待回测体检结论...", id="bt-verdict-box")

            # ── View 4: 8-Dim Financial Red-Flag Audit (FA) ──
            with VerticalScroll(id="view-fa"):
                with Horizontal(id="fa-quick-bar"):
                    yield Button("排雷: 贵州茅台(600519)", id="fa-600519", classes="nav-btn")
                    yield Button("排雷: 宁德时代(300750)", id="fa-300750", classes="nav-btn")
                    yield Button("排雷: 比亚迪(002594)", id="fa-002594", classes="nav-btn")
                    yield Button("排雷: 中芯国际(688981)", id="fa-688981", classes="nav-btn")
                    yield Button("🤖 运行 AI 深度尽调", id="fa-run-ai", classes="nav-btn active")
                yield Static("正在加载公开财报体检...", id="fa-summary-bar")
                yield DataTable(id="fa-rules-table", cursor_type="row")
                yield DataTable(id="fa-fin-table", cursor_type="row")
                yield Static(
                    "💡 提示：上方 8 维会计排雷 100% 免费本地运行；点击「运行 AI 深度尽调」或敲 `AI` 可接 DeepSeek / 千问 / 本地 Ollama。",
                    id="fa-ai-box",
                )

            # ── View 5: LHB & Live CLS News ──
            with Container(id="view-lhb"):
                with Horizontal(id="lhb-grid"):
                    with Vertical(id="lhb-left", classes="panel-box"):
                        yield Static("▶ 近期公开龙虎榜净买 TOP（点击行切 K 线）", classes="panel-title")
                        yield DataTable(id="lhb-table", cursor_type="row")
                    with Vertical(id="lhb-right", classes="panel-box"):
                        yield Static("▶ 财联社 7×24 实时电报快讯", classes="panel-title")
                        with VerticalScroll(id="news-log"):
                            yield Static("正在拉取财联社快讯...", id="news-content")

        yield Static("", id="status-bar")

    def on_mount(self) -> None:
        self._init_tables()
        self.set_interval(1.0, self._update_clock_bar)
        self._update_clock_bar()
        self.action_switch_view(self.initial_view, auto_load=True)

    def _init_tables(self) -> None:
        idx_tbl = self.query_one("#indices-table", DataTable)
        idx_tbl.add_columns("代码", "指数名称", "最新点位", "涨跌幅", "涨跌额")

        wl_tbl = self.query_one("#watchlist-table", DataTable)
        wl_tbl.add_columns("代码", "名称", "最新价", "涨跌幅", "成交额(亿)", "换手%")

        bt_tbl = self.query_one("#bt-metrics-table", DataTable)
        bt_tbl.add_columns(
            "回测口径", "区间总收益", "年化CAGR", "最大回撤", "夏普", "交易/胜率", "交易费税", "30%样本外", "涨跌停拦截"
        )

        fa_rules = self.query_one("#fa-rules-table", DataTable)
        fa_rules.add_columns("排雷维度", "灯号", "核心量化指标", "客观财报体检说明")

        fa_fin = self.query_one("#fa-fin-table", DataTable)
        fa_fin.add_columns("财务指标", "最新期", "前1期", "前2期", "前3期", "前4期")

        lhb_tbl = self.query_one("#lhb-table", DataTable)
        lhb_tbl.add_columns("上榜日", "代码", "名称", "涨跌幅", "净买(万)", "公开解读")

    def _update_clock_bar(self) -> None:
        tz_bj = dt.timezone(dt.timedelta(hours=8))
        now_s = dt.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S")
        sess, is_open = market_trading_status()
        color_tag = "红涨绿跌" if self.cn_color_mode else "绿涨红跌"
        bar = Text()
        bar.append(" ● ", style="bold #00C48C" if is_open else "bold #FFB000")
        bar.append(f"A股:{sess} ", style="bold #E2E8F0")
        bar.append(f"│ 北京 {now_s} ", style="#94A3B8")
        bar.append(f"│ [{color_tag}] ", style="#FFB000")
        bar.append(f"│ {self._status_msg} ", style="#CBD5E1")
        bar.append("│ MIT开源·非投资建议", style="#64748B")
        self.query_one("#status-bar", Static).update(bar)

    def _set_status(self, msg: str) -> None:
        self._status_msg = msg
        self._update_clock_bar()

    def action_focus_cmd(self) -> None:
        self.query_one("#cmd-input", Input).focus()

    def action_toggle_colors(self) -> None:
        self.cn_color_mode = not self.cn_color_mode
        lbl = "🎨 红涨绿跌(T)" if self.cn_color_mode else "🎨 绿涨红跌(T)"
        self.query_one("#btn-theme", Button).label = lbl
        self._set_status(f"已切换配色模式: {'A股红涨绿跌' if self.cn_color_mode else '美股绿涨红跌'}")
        self.action_refresh_current(force=False)

    def action_switch_view(self, view_name: str, auto_load: bool = True) -> None:
        target = f"view-{view_name}"
        self.query_one("#main-switcher", ContentSwitcher).current = target
        for v in ("market", "gp", "bt", "fa", "lhb"):
            btn = self.query_one(f"#btn-{v}", Button)
            if v == view_name:
                btn.add_class("active")
            else:
                btn.remove_class("active")
        if auto_load:
            if view_name == "market":
                self._load_market()
            elif view_name == "gp":
                self._load_gp(self.current_symbol)
            elif view_name == "bt":
                self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params)
            elif view_name == "fa":
                sym = "600519" if normalize_symbol(self.current_symbol).is_etf else self.current_symbol
                self._load_fa(sym)
            elif view_name == "lhb":
                self._load_lhb_news()

    def action_refresh_current(self, force: bool = True) -> None:
        cur = self.query_one("#main-switcher", ContentSwitcher).current
        if cur == "view-market":
            self._load_market(force=force)
        elif cur == "view-gp":
            self._load_gp(self.current_symbol, force=force)
        elif cur == "view-bt":
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, force=force)
        elif cur == "view-fa":
            self._load_fa(self.current_symbol, force=force)
        elif cur == "view-lhb":
            self._load_lhb_news(force=force)

    # ── Command Handling ──────────────────────────────────────────────────────
    @on(Input.Submitted, "#cmd-input")
    def on_command_submitted(self, event: Input.Submitted) -> None:
        raw = event.value.strip()
        event.input.value = ""
        if not raw:
            return
        cmd, payload = parse_terminal_command(raw, self.current_symbol)
        if cmd == "MARKET":
            self.action_switch_view("market", auto_load=True)
        elif cmd == "GP":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("gp", auto_load=False)
            self._load_gp(self.current_symbol)
        elif cmd == "BT":
            self.current_symbol = payload["symbol"]
            self.last_bt_strategy = payload["strategy"]
            self.last_bt_params = payload["params"]
            self.action_switch_view("bt", auto_load=False)
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params)
        elif cmd == "FA":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("fa", auto_load=False)
            self._load_fa(self.current_symbol)
        elif cmd == "AI":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("fa", auto_load=False)
            self._load_fa(self.current_symbol, trigger_ai=True)
        elif cmd == "LHB":
            self.action_switch_view("lhb", auto_load=True)
        elif cmd == "THEME":
            self.action_toggle_colors()
        elif cmd == "HELP":
            self._set_status(
                "指令: MARKET | 600519 GP | 510300 BT SMA 20 60 | 300750 BT RSI | 600519 FA | LHB | THEME"
            )

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-market":
            self.action_switch_view("market", auto_load=True)
        elif bid == "btn-gp":
            self.action_switch_view("gp", auto_load=True)
        elif bid == "btn-bt":
            self.action_switch_view("bt", auto_load=True)
        elif bid == "btn-fa":
            self.action_switch_view("fa", auto_load=True)
        elif bid == "btn-lhb":
            self.action_switch_view("lhb", auto_load=True)
        elif bid == "btn-refresh":
            self.action_refresh_current(force=True)
        elif bid == "btn-theme":
            self.action_toggle_colors()
        elif bid.startswith("q-"):
            if bid == "q-goto-bt":
                self.action_switch_view("bt")
                self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params)
            else:
                self.current_symbol = bid[2:]
                self._load_gp(self.current_symbol)
        elif bid in {"bt-sma", "bt-rsi", "bt-boll", "bt-mom"}:
            strat_map = {
                "bt-sma": ("SMA", [20.0, 60.0]),
                "bt-rsi": ("RSI", [14.0, 30.0, 70.0]),
                "bt-boll": ("BOLL", [20.0, 2.0]),
                "bt-mom": ("MOM", [20.0]),
            }
            self.last_bt_strategy, self.last_bt_params = strat_map[bid]
            for b in strat_map:
                btn = self.query_one(f"#{b}", Button)
                if b == bid:
                    btn.add_class("active")
                else:
                    btn.remove_class("active")
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params)
        elif bid.startswith("bt-sym-"):
            self.current_symbol = bid.replace("bt-sym-", "")
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params)
        elif bid == "fa-run-ai":
            if self._last_fa_report is not None:
                self._run_ai_memo(self._last_fa_report)
            else:
                self._load_fa("600519", trigger_ai=True)
        elif bid.startswith("fa-"):
            self.current_symbol = bid[3:]
            self._load_fa(self.current_symbol)

    @on(DataTable.RowSelected, "#watchlist-table")
    def on_watchlist_row_selected(self, event: DataTable.RowSelected) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._watchlist_codes):
            self.current_symbol = self._watchlist_codes[idx]
            self.action_switch_view("gp")
            self._load_gp(self.current_symbol)

    @on(DataTable.RowSelected, "#lhb-table")
    def on_lhb_row_selected(self, event: DataTable.RowSelected) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._lhb_codes):
            self.current_symbol = self._lhb_codes[idx]
            self.action_switch_view("gp")
            self._load_gp(self.current_symbol)

    # ── Background Data Workers ───────────────────────────────────────────────
    @work(thread=True, exclusive=True, group="market")
    def _load_market(self, force: bool = False) -> None:
        self.call_from_thread(self._set_status, "正在同步 A股/港股/美股 与行业板块数据...")
        snap = self.engine.get_market_snapshot(force=force)
        self.call_from_thread(self._render_market, snap)

    def _render_market(self, snap: MarketSnapshot) -> None:
        idx_tbl = self.query_one("#indices-table", DataTable)
        idx_tbl.clear()
        for q in snap.indices:
            up_c, dn_c = market_colors(self.cn_color_mode)
            c_style = up_c if q.pct >= 0 else dn_c
            idx_tbl.add_row(
                q.code,
                q.name,
                Text(f"{q.price:,.2f}", style=f"bold {c_style}"),
                format_pct(q.pct, self.cn_color_mode),
                Text(f"{q.change:+.2f}", style=c_style),
            )

        wl_tbl = self.query_one("#watchlist-table", DataTable)
        wl_tbl.clear()
        self._watchlist_codes = []
        for q in snap.watchlist:
            self._watchlist_codes.append(q.tx_code)
            up_c, dn_c = market_colors(self.cn_color_mode)
            c_style = up_c if q.pct >= 0 else dn_c
            amt_yi = f"{q.amount_wan / 10000.0:.2f}" if q.amount_wan > 0 else "--"
            to_s = f"{q.turnover:.2f}%" if q.turnover > 0 else "--"
            wl_tbl.add_row(
                q.code,
                q.name[:10],
                Text(f"{q.price:.3f}" if q.price < 20 else f"{q.price:.2f}", style=f"bold {c_style}"),
                format_pct(q.pct, self.cn_color_mode),
                amt_yi,
                to_s,
            )

        self.query_one("#breadth-widget", Static).update(
            render_breadth_bar(snap.up_total, snap.down_total, width=20, cn_mode=self.cn_color_mode)
        )
        self.query_one("#sector-heatmap", Static).update(
            render_sector_heatmap(snap.sectors, top_n=14, cn_mode=self.cn_color_mode)
        )
        self._set_status(f"全景已同步 ({snap.source} · {snap.updated_at[-8:]})")

    @work(thread=True, exclusive=True, group="gp")
    def _load_gp(self, symbol: str, force: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在加载 {symbol} 实时报价与日线 K 线...")
        q = self.engine.get_quote(symbol, force=force)
        df, k_src = self.engine.get_kline(symbol, years=3, force=force)
        self.call_from_thread(self._render_gp, q, df, k_src)

    def _render_gp(self, q: Quote, df: Any, k_src: str) -> None:
        meta = normalize_symbol(q.tx_code)
        up_c, dn_c = market_colors(self.cn_color_mode)
        c_style = up_c if q.pct >= 0 else dn_c
        px_fmt = f"{q.price:.3f}" if q.price < 20 else f"{q.price:.2f}"

        hdr = Text()
        hdr.append(f" {q.name} ({q.code} · {meta.market}) ", style="bold #0A0D12 on #FFB000")
        hdr.append(f"  {px_fmt} ", style=f"bold {c_style}")
        hdr.append(f"({q.change:+.3f} / {q.pct:+.2f}%)  ", style=f"bold {c_style}")
        limit_str = f"±{int(meta.limit_pct * 100)}%{' · ETF免印花税' if meta.is_etf else ' · T+1'}" if meta.limit_pct > 0 else "T+0 无涨跌停"
        hdr.append(f"[{limit_str}]\n", style="#38BDF8")

        pe_s = f"{q.pe_ttm:.1f}" if q.pe_ttm else "--"
        pb_s = f"{q.pb:.2f}" if q.pb else "--"
        mv_s = f"{q.total_mv_yi:,.1f}亿" if q.total_mv_yi else "--"
        amt_s = f"{q.amount_wan / 10000.0:.2f}亿" if q.amount_wan else "--"
        hdr.append(
            f"今开: {q.open_price:.2f}  最高: {q.high:.2f}  最低: {q.low:.2f}  "
            f"成交额: {amt_s}  换手: {q.turnover:.2f}%  PE(TTM): {pe_s}  PB: {pb_s}  总市值: {mv_s}",
            style="#CBD5E1",
        )
        self.query_one("#gp-top", Static).update(hdr)

        chart_w = max(56, min(105, self.size.width - 22))
        chart = render_candlestick_chart(
            df,
            title=f"{q.name} {q.code} 日线",
            width=chart_w,
            height=18,
            cn_mode=self.cn_color_mode,
        )
        self.query_one("#gp-chart", Static).update(chart)
        self._set_status(f"K线已就绪: {q.name}({q.code}) · {len(df)}日 ({k_src})")

    @work(thread=True, exclusive=True, group="bt")
    def _load_bt(self, symbol: str, strategy: str, params: list[float], force: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在执行 {symbol} [{strategy}] A 股防画饼量化回测...")
        meta = normalize_symbol(symbol)
        q = self.engine.get_quote(symbol, force=force)
        df, k_src = self.engine.get_kline(symbol, years=5, force=force)
        try:
            res = run_ashare_backtest(df, meta, q.name or meta.pure_code, strategy=strategy, params=params)
            self.call_from_thread(self._render_bt, res, k_src)
        except Exception as exc:
            self.call_from_thread(self._render_bt_error, str(exc))

    def _render_bt_error(self, msg: str) -> None:
        self.query_one("#bt-chart", Static).update(Text(f"回测失败: {msg}", style="bold #FF4D4F"))
        self._set_status(f"回测失败: {msg}")

    def _render_bt(self, res: BacktestComparison, k_src: str) -> None:
        chart_w = max(56, min(102, self.size.width - 22))
        self.query_one("#bt-chart", Static).update(render_backtest_chart(res, width=chart_w, height=11))

        tbl = self.query_one("#bt-metrics-table", DataTable)
        tbl.clear()
        for m, tag_style in [
            (res.naive, "bold #C084FC"),
            (res.realistic, "bold #FFB000"),
            (res.buy_hold, "#94A3B8"),
        ]:
            tbl.add_row(
                Text(m.label, style=tag_style),
                format_pct(m.total_return_pct, self.cn_color_mode),
                format_pct(m.cagr_pct, self.cn_color_mode),
                Text(f"-{m.max_drawdown_pct:.1f}%", style="#38BDF8"),
                f"{m.sharpe:.2f}",
                f"{m.trades}笔/{m.win_rate_pct:.0f}%",
                f"¥{m.total_fees_yuan:,.0f}",
                format_pct(m.oos_return_pct, self.cn_color_mode),
                f"买{m.blocked_buys}/卖{m.blocked_sells}",
            )

        verdict_color = {"PASS": "#00C48C", "WARN": "#FFB000", "FAIL": "#FF4D4F"}.get(res.verdict_level, "#FFB000")
        vt = Text()
        vt.append(
            f" 🛡️ A 股防画饼打假结论 [{res.verdict_level}] · 样本 {res.bars} 交易日 ({res.date_start} ~ {res.date_end}) \n",
            style=f"bold #0A0D12 on {verdict_color}",
        )
        for line in res.verdict_lines:
            vt.append(f"\n  {line}", style="#F1F5F9")
        vt.append(
            "\n\n  * 规则说明：实盘口径强制次日开盘成交(0未来函数)+T+1+涨跌停拦截+万2.5佣金+千0.5卖出印花税(ETF免税)+0.1%滑点；纯量化教学工具，非投资建议。",
            style="#64748B",
        )
        self.query_one("#bt-verdict-box", Static).update(vt)
        self._set_status(
            f"回测完成: {res.name} {res.strategy_desc} · 水分差 {res.illusion_gap_pct:+.2f}% ({k_src})"
        )

    @work(thread=True, exclusive=True, group="fa")
    def _load_fa(self, symbol: str, force: bool = False, trigger_ai: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在拉取 {symbol} 公开定期财报并运行 8 维自动排雷...")
        meta = normalize_symbol(symbol)
        q = self.engine.get_quote(symbol, force=force)
        df, src = self.engine.get_financial_abstract(symbol, force=force)
        report = audit_financials(df, meta.pure_code, q.name or meta.pure_code, src)
        self.call_from_thread(self._render_fa, report)
        if trigger_ai:
            self._run_ai_memo(report)

    def _render_fa(self, report: FinancialAuditReport) -> None:
        self._last_fa_report = report
        bar = Text()
        bar.append(f" 财报 8 维自动排雷: {report.name} ({report.code}) ", style="bold #0A0D12 on #FFB000")
        bar.append(f"  最新报告期: {report.latest_period}  ", style="#E2E8F0")
        bar.append(f"🔴 预警 {report.red_count}  ", style="bold #FF4D4F")
        bar.append(f"🟡 关注 {report.yellow_count}  ", style="bold #FFB000")
        bar.append(f"🟢 稳健 {report.green_count}  ", style="bold #00C48C")
        bar.append(f"({report.source})", style="#64748B")
        self.query_one("#fa-summary-bar", Static).update(bar)

        r_tbl = self.query_one("#fa-rules-table", DataTable)
        r_tbl.clear()
        badge_map = {
            "RED": Text("🔴 高危预警", style="bold #FF4D4F"),
            "YELLOW": Text("🟡 需重点核查", style="bold #FFB000"),
            "GREEN": Text("🟢 指标稳健", style="bold #00C48C"),
            "NA": Text("⚪ 暂缺/不适用", style="#64748B"),
        }
        for item in report.rules:
            r_tbl.add_row(
                item.dimension,
                badge_map.get(item.status, Text(item.status)),
                Text(item.metric_text, style="bold #E2E8F0"),
                item.detail,
            )

        f_tbl = self.query_one("#fa-fin-table", DataTable)
        f_tbl.clear(columns=True)
        cols = ["核心财务科目"] + (report.periods if report.periods else ["最新期"])
        f_tbl.add_columns(*cols)
        for label, vals in report.summary_rows:
            row = [label] + vals[: len(cols) - 1]
            while len(row) < len(cols):
                row.append("--")
            f_tbl.add_row(*row)

        self._set_status(
            f"财报排雷完成: {report.name}({report.code}) · 红{report.red_count}/黄{report.yellow_count}/绿{report.green_count}"
        )

    @work(thread=True, exclusive=True, group="ai")
    def _run_ai_memo(self, report: FinancialAuditReport) -> None:
        self.call_from_thread(
            self.query_one("#fa-ai-box", Static).update,
            Text("🤖 正在调用大模型生成客观财报风险尽调摘要...", style="bold #38BDF8"),
        )
        memo = run_ai_financial_brief(report)
        txt = Text()
        txt.append(" 🤖 AI 财报风控尽调摘要（可接 DeepSeek / 通义千问 / 本地 Ollama）\n\n", style="bold #38BDF8")
        txt.append(memo + "\n\n", style="#E2E8F0")
        txt.append(report.disclaimer, style="#64748B")
        self.call_from_thread(self.query_one("#fa-ai-box", Static).update, txt)

    @work(thread=True, exclusive=True, group="lhb")
    def _load_lhb_news(self, force: bool = False) -> None:
        self.call_from_thread(self._set_status, "正在拉取公开龙虎榜与财联社实时电报...")
        lhb_rows, lhb_src = self.engine.get_lhb(limit=25, force=force)
        news_rows, news_src = self.engine.get_cls_news(limit=20, force=force)
        self.call_from_thread(self._render_lhb_news, lhb_rows, lhb_src, news_rows, news_src)

    def _render_lhb_news(
        self,
        lhb_rows: list[dict[str, Any]],
        lhb_src: str,
        news_rows: list[dict[str, str]],
        news_src: str,
    ) -> None:
        tbl = self.query_one("#lhb-table", DataTable)
        tbl.clear()
        self._lhb_codes = []
        up_c, dn_c = market_colors(self.cn_color_mode)
        for r in lhb_rows:
            self._lhb_codes.append(r["code"])
            nb = r["net_buy_wan"]
            nb_style = up_c if nb > 0 else dn_c
            tbl.add_row(
                r["date"][5:],
                r["code"],
                r["name"][:6],
                format_pct(r["pct"], self.cn_color_mode),
                Text(f"{nb:+,.0f}", style=f"bold {nb_style}"),
                r["reason"][:22],
            )

        nt = Text()
        for item in news_rows:
            nt.append(f"[{item['time']}] ", style="bold #FFB000")
            title = item["title"]
            content = item["content"]
            if title and not content.startswith(f"【{title}") and title not in content[: len(title) + 4]:
                nt.append(title + " — ", style="bold #F8FAFC")
            nt.append(content + "\n\n", style="#CBD5E1")
        self.query_one("#news-content", Static).update(nt)
        self._set_status(f"资金与电报已刷新 ({lhb_src} + {news_src})")
