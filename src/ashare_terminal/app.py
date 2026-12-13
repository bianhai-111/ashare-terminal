"""AShare Terminal v0.4.1 — Textual Institutional A-Share Research, Anti-Hype Backtest & Macro TUI."""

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
from .backtest import BacktestComparison, export_trades_csv, run_ashare_backtest
from .charts import (
    format_pct,
    market_colors,
    render_backtest_chart,
    render_breadth_bar,
    render_candlestick_chart,
    render_sector_heatmap,
    render_yield_spread_chart,
)
from .data_engine import (
    CompanyProfile,
    InstrumentMeta,
    MacroSnapshot,
    MarketDataEngine,
    MarketSnapshot,
    Quote,
    SymbolNotFoundError,
    market_trading_status,
    normalize_symbol,
)
from .fin_audit import FinancialAuditReport, audit_financials, run_ai_financial_brief


def parse_terminal_command(raw: str, current_symbol: str = "510300") -> tuple[str, dict[str, Any]]:
    """Parse Bloomberg/Wind-style commands (all 7 classic verbs + A-share native verbs)."""
    text = raw.strip()
    if not text:
        return "MARKET", {}

    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()

    upper = [t.upper() for t in tokens]
    first = upper[0]

    if first in {"MARKET", "MKT", "WORLD", "WEI", "HOME", "F1"}:
        return "MARKET", {}
    if first in {"ECO", "MACRO", "F6"}:
        return "ECO", {}
    if first in {"LHB", "NEWS", "CLS", "F7"}:
        return "LHB", {}
    if first in {"THEME", "COLOR"}:
        return "THEME", {}
    if first in {"EXPORT", "CSV"}:
        return "EXPORT", {}
    if first in {"HELP", "?"}:
        return "HELP", {}
    if first in {"GP", "CHART", "K"}:
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "GP", {"symbol": sym}
    if first in {"FA", "AUDIT", "FIN"}:
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "FA", {"symbol": sym}
    if first in {"AI", "LLM"}:
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "AI", {"symbol": sym}
    if first in {"DES", "CN", "PROFILE"}:
        sym = tokens[1] if len(tokens) > 1 else current_symbol
        return "DES", {"symbol": sym}
    if first in {"BT", "BACKTEST"}:
        return _parse_bt_args(tokens[1:], current_symbol)

    # Otherwise first token is a symbol/Chinese stock name/Pinyin:
    # e.g. "药明康德", "600519 DES", "600519 CN", "510300 BT SMA 20 60 10Y"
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
    if second in {"DES", "CN", "PROFILE"}:
        return "DES", {"symbol": sym}
    if second in {"BT", "BACKTEST"}:
        return _parse_bt_args(tokens[2:], sym)

    return "GP", {"symbol": sym}


def _parse_bt_args(args: list[str], default_symbol: str) -> tuple[str, dict[str, Any]]:
    sym = default_symbol
    rest = list(args)
    strategies = {"SMA", "RSI", "BOLL", "MOM"}
    years = 5
    if rest and rest[0].upper() not in strategies and not rest[0].upper().endswith("Y"):
        sym = rest.pop(0)
    strategy = rest.pop(0).upper() if rest and rest[0].upper() in strategies else "SMA"
    params: list[float] = []
    for tok in rest:
        tu = tok.upper()
        if tu.endswith("Y") and tu[:-1].isdigit():
            years = max(1, min(10, int(tu[:-1])))
        else:
            try:
                params.append(float(tok))
            except ValueError:
                pass
    return "BT", {"symbol": sym, "strategy": strategy, "params": params, "years": years}


class AShareTerminalApp(App[None]):
    """Open-source A-Share institutional terminal built with Textual + AKShare (v0.4.1)."""

    CSS_PATH = "styles.tcss"
    TITLE = "ASHARE TERMINAL"
    AUTO_FOCUS = None

    BINDINGS = [
        Binding("f1", "switch_view('market')", "全景", show=False),
        Binding("f2", "switch_view('gp')", "K线", show=False),
        Binding("f3", "switch_view('bt')", "防画饼回测", show=False),
        Binding("f4", "switch_view('fa')", "财报排雷", show=False),
        Binding("f5", "switch_view('des')", "档案新闻", show=False),
        Binding("f6", "switch_view('eco')", "中国宏观", show=False),
        Binding("f7", "switch_view('lhb')", "龙虎电报", show=False),
        Binding("slash", "focus_cmd", "命令", show=False),
        Binding("escape", "blur_cmd", "退出输入", show=False),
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
        self.cn_color_mode = True
        self.market_auto_refresh = True
        self.last_bt_strategy = "SMA"
        self.last_bt_params: list[float] = [20, 60]
        self.last_bt_years = 5
        self._watchlist_codes: list[str] = []
        self._lhb_codes: list[str] = []
        self._last_fa_report: FinancialAuditReport | None = None
        self._last_bt_result: BacktestComparison | None = None
        self._status_msg = "就绪 · 支持全A股中文名/代码/港美股 · 敲 HELP 查看 7 大机构指令"

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Static(f" ⚡ ASHARE TERMINAL v{__version__} ", id="brand-tag")
            yield Input(
                placeholder="搜全市场/敲指令: 药明康德 | 510300 BT SMA 20 60 10Y | 600519 FA | 600519 DES | ECO | LHB",
                id="cmd-input",
            )

        with Horizontal(id="nav-bar"):
            yield Button("F1 全景 WEI", id="btn-market", classes="nav-btn active")
            yield Button("F2 K线 GP", id="btn-gp", classes="nav-btn")
            yield Button("F3 回测 BT", id="btn-bt", classes="nav-btn")
            yield Button("F4 排雷 FA", id="btn-fa", classes="nav-btn")
            yield Button("F5 档案 DES", id="btn-des", classes="nav-btn")
            yield Button("F6 宏观 ECO", id="btn-eco", classes="nav-btn")
            yield Button("F7 龙虎 LHB", id="btn-lhb", classes="nav-btn")
            yield Button("↻ 刷新(R)", id="btn-refresh", classes="nav-btn")
            yield Button("🎨 红涨(T)", id="btn-theme", classes="nav-btn")

        with ContentSwitcher(initial="view-market", id="main-switcher"):
            # ── F1: Market Overview (WEI / MARKET) ──
            with Container(id="view-market"):
                with Horizontal(id="market-grid"):
                    with Vertical(id="market-left"):
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 全球核心指数 · 60秒自动刷新（A股 / 港股 / 美股）", classes="panel-title")
                            yield DataTable(id="indices-table", cursor_type="row")
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 核心观察池（含北交所±30% / 创业板ETF±20% · 点击秒切K线）", classes="panel-title")
                            yield DataTable(id="watchlist-table", cursor_type="row")
                    with Vertical(id="market-right"):
                        yield Static("加载全市场涨跌分布...", id="breadth-widget")
                        with Vertical(classes="panel-box"):
                            yield Static("▶ 同花顺 90 行业热力雷达（领涨 / 领跌 + 主力净流入）", classes="panel-title")
                            yield Static("正在拉取行业热力图...", id="sector-heatmap")

            # ── F2: Candlestick Chart (GP) ──
            with Container(id="view-gp"):
                yield Static("正在加载行情...", id="gp-top")
                with Horizontal(id="gp-quick-bar"):
                    yield Button("沪深300(510300)", id="q-510300", classes="nav-btn")
                    yield Button("茅台(600519)", id="q-600519", classes="nav-btn")
                    yield Button("宁德(300750)", id="q-300750", classes="nav-btn")
                    yield Button("中芯(688981)", id="q-688981", classes="nav-btn")
                    yield Button("北交(920002)", id="q-920002", classes="nav-btn")
                    yield Button("英伟达(NVDA)", id="q-NVDA", classes="nav-btn")
                    yield Button("▶ 跑防画饼回测", id="q-goto-bt", classes="nav-btn active")
                    yield Button("▶ 看档案新闻", id="q-goto-des", classes="nav-btn")
                with VerticalScroll(id="gp-chart-box"):
                    yield Static("正在加载日线前复权 K 线...", id="gp-chart")

            # ── F3: Anti-Hype A-Share Backtest (BT) ──
            with VerticalScroll(id="view-bt"):
                with Horizontal(id="bt-quick-bar"):
                    yield Button("SMA(20/60)", id="bt-sma", classes="nav-btn active")
                    yield Button("RSI(14)", id="bt-rsi", classes="nav-btn")
                    yield Button("BOLL(20)", id="bt-boll", classes="nav-btn")
                    yield Button("MOM(10)", id="bt-mom", classes="nav-btn")
                    yield Button("5年样本", id="bt-5y", classes="nav-btn active")
                    yield Button("10年样本", id="bt-10y", classes="nav-btn")
                    yield Button("测688981", id="bt-sym-688981", classes="nav-btn")
                    yield Button("测510300", id="bt-sym-510300", classes="nav-btn")
                    yield Button("💾 导出CSV", id="bt-export", classes="nav-btn")
                with Container(id="bt-chart-box"):
                    yield Static("正在运行 A 股防画饼回测引擎...", id="bt-chart")
                yield DataTable(id="bt-metrics-table", cursor_type="row")
                yield Static("等待回测体检结论...", id="bt-verdict-box")

            # ── F4: 8-Dim Financial Red-Flag Audit (FA) ──
            with VerticalScroll(id="view-fa"):
                with Horizontal(id="fa-quick-bar"):
                    yield Button("茅台(600519)", id="fa-600519", classes="nav-btn")
                    yield Button("宁德(300750)", id="fa-300750", classes="nav-btn")
                    yield Button("寒武纪(688256)", id="fa-688256", classes="nav-btn")
                    yield Button("工行(601398金融)", id="fa-601398", classes="nav-btn")
                    yield Button("🤖 AI 深度尽调", id="fa-run-ai", classes="nav-btn active")
                yield Static("正在加载公开财报体检...", id="fa-summary-bar")
                yield DataTable(id="fa-rules-table", cursor_type="row")
                yield DataTable(id="fa-fin-table", cursor_type="row")
                yield Static(
                    "💡 提示：上方 8 维会计排雷 100% 免费本地运行（已内置银行/保险金融业杠杆豁免）；点击「AI 深度尽调」可接 DeepSeek / 千问 / 本地 Ollama。",
                    id="fa-ai-box",
                )

            # ── F5: Company Profile (DES) & Stock-Specific News (CN) ──
            with Container(id="view-des"):
                with Horizontal(id="des-quick-bar"):
                    yield Button("贵州茅台(600519)", id="des-600519", classes="nav-btn")
                    yield Button("宁德时代(300750)", id="des-300750", classes="nav-btn")
                    yield Button("药明康德(603259)", id="des-603259", classes="nav-btn")
                    yield Button("中芯国际(688981)", id="des-688981", classes="nav-btn")
                    yield Button("工商银行(601398)", id="des-601398", classes="nav-btn")
                with Horizontal(id="des-grid"):
                    with VerticalScroll(id="des-left", classes="panel-box"):
                        yield Static("▶ 公司官方档案 DES（巨潮资讯）", classes="panel-title")
                        yield Static("正在加载公司档案...", id="des-body")
                    with VerticalScroll(id="des-right", classes="panel-box"):
                        yield Static("▶ 个股专属新闻 & 公告快讯 CN", classes="panel-title")
                        yield Static("正在加载个股快讯...", id="cn-news-body")

            # ── F6: China Macro Economy & CN-US 10Y Spread (ECO · Zero API Key!) ──
            with VerticalScroll(id="view-eco"):
                yield Static("正在同步中国 CPI / PMI / GDP / LPR 与中美 10Y 国债收益率...", id="eco-kpi-bar")
                with Container(id="eco-bond-box"):
                    yield Static("正在绘制中美国债收益率曲线...", id="eco-bond-chart")
                with Horizontal(id="eco-bottom-grid"):
                    with Vertical(id="eco-left", classes="panel-box"):
                        yield Static("▶ 中国月度 CPI & 官方 PMI 走势", classes="panel-title")
                        yield DataTable(id="eco-cpi-table", cursor_type="row")
                    with Vertical(id="eco-right", classes="panel-box"):
                        yield Static("▶ 中国季度 GDP & 央行 LPR 利率", classes="panel-title")
                        yield DataTable(id="eco-gdp-table", cursor_type="row")

            # ── F7: Dragon-Tiger Board (LHB) & Live CLS Telegraph ──
            with Container(id="view-lhb"):
                with Horizontal(id="lhb-grid"):
                    with Vertical(id="lhb-left", classes="panel-box"):
                        yield Static("▶ 近期公开龙虎榜净买 TOP（点击行秒切 K 线）", classes="panel-title")
                        yield DataTable(id="lhb-table", cursor_type="row")
                    with Vertical(id="lhb-right", classes="panel-box"):
                        yield Static("▶ 财联社 7×24 实时电报快讯", classes="panel-title")
                        with VerticalScroll(id="news-log"):
                            yield Static("正在拉取财联社快讯...", id="news-content")

        yield Static("", id="status-bar")

    def on_mount(self) -> None:
        self._init_tables()
        self.set_interval(1.0, self._update_clock_bar)
        self.set_interval(60.0, self._auto_refresh_tick)
        self._update_clock_bar()
        self.action_switch_view(self.initial_view, auto_load=True)
        # Keep initial focus off #cmd-input so single-key shortcuts (q/t/r/slash) work immediately!
        self.set_focus(None)

    def _init_tables(self) -> None:
        self.query_one("#indices-table", DataTable).add_columns("代码", "指数名称", "最新点位", "涨跌幅", "涨跌额")
        self.query_one("#watchlist-table", DataTable).add_columns("代码", "名称", "最新价", "涨跌幅", "成交额(亿)", "换手%")
        self.query_one("#bt-metrics-table", DataTable).add_columns(
            "回测口径", "区间总收益", "年化CAGR", "最大回撤", "夏普", "交易/胜率", "交易费税", "30%样本外", "涨跌停拦截"
        )
        self.query_one("#fa-rules-table", DataTable).add_columns("排雷维度", "灯号", "核心量化指标", "客观财报体检说明")
        self.query_one("#fa-fin-table", DataTable).add_columns("财务指标", "最新期", "前1期", "前2期", "前3期", "前4期")
        self.query_one("#eco-cpi-table", DataTable).add_columns("月份", "CPI同比", "CPI环比", "制造业PMI", "非制造业PMI")
        self.query_one("#eco-gdp-table", DataTable).add_columns("日期/季度", "指标类型", "数值", "同比/5Y利率")
        self.query_one("#lhb-table", DataTable).add_columns("上榜日", "代码", "名称", "涨跌幅", "净买(万)", "公开解读")

    def _auto_refresh_tick(self) -> None:
        if not self.market_auto_refresh:
            return
        cur = self.query_one("#main-switcher", ContentSwitcher).current
        if cur == "view-market":
            self._load_market(force=True)
        elif cur == "view-lhb":
            self._load_lhb_news(force=True)

    def _update_clock_bar(self) -> None:
        tz_bj = dt.timezone(dt.timedelta(hours=8))
        now_s = dt.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S")
        sess, is_open = market_trading_status()
        color_tag = "红涨绿跌" if self.cn_color_mode else "绿涨红跌"
        bar = Text()
        bar.append(" ● ", style="bold #00C48C" if is_open else "bold #FFB000")
        bar.append(f"A股:{sess} ", style="bold #E2E8F0")
        bar.append(f"│ 北京 {now_s} ", style="#94A3B8")
        bar.append(f"│ [{color_tag}|60s自刷] ", style="#FFB000")
        bar.append(f"│ {self._status_msg} ", style="#CBD5E1")
        bar.append("│ MIT开源·非投资建议", style="#64748B")
        self.query_one("#status-bar", Static).update(bar)

    def _set_status(self, msg: str) -> None:
        self._status_msg = msg
        self._update_clock_bar()

    def action_focus_cmd(self) -> None:
        self.query_one("#cmd-input", Input).focus()

    def action_blur_cmd(self) -> None:
        self.set_focus(None)

    def action_toggle_colors(self) -> None:
        self.cn_color_mode = not self.cn_color_mode
        self.query_one("#btn-theme", Button).label = "🎨 红涨(T)" if self.cn_color_mode else "🎨 绿涨(T)"
        self._set_status(f"配色已切为: {'A股红涨绿跌' if self.cn_color_mode else '美股绿涨红跌'}")
        self.action_refresh_current(force=False)

    def action_switch_view(self, view_name: str, auto_load: bool = True) -> None:
        target = f"view-{view_name}"
        self.query_one("#main-switcher", ContentSwitcher).current = target
        for v in ("market", "gp", "bt", "fa", "des", "eco", "lhb"):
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
                self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years)
            elif view_name == "fa":
                self._load_fa(self._prefer_stock_symbol(self.current_symbol))
            elif view_name == "des":
                self._load_des_cn(self._prefer_stock_symbol(self.current_symbol))
            elif view_name == "eco":
                self._load_eco()
            elif view_name == "lhb":
                self._load_lhb_news()

    def _prefer_stock_symbol(self, sym: str) -> str:
        # If user is currently viewing an ETF or Index and clicks F4/F5, default cleanly to 600519
        try:
            meta = normalize_symbol(sym)
            if meta.is_etf or meta.is_index or meta.market not in {"SH", "SZ", "BJ"}:
                return "600519"
        except Exception:
            pass
        return sym

    def action_refresh_current(self, force: bool = True) -> None:
        cur = self.query_one("#main-switcher", ContentSwitcher).current
        if cur == "view-market":
            self._load_market(force=force)
        elif cur == "view-gp":
            self._load_gp(self.current_symbol, force=force)
        elif cur == "view-bt":
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years, force=force)
        elif cur == "view-fa":
            self._load_fa(self.current_symbol, force=force)
        elif cur == "view-des":
            self._load_des_cn(self.current_symbol, force=force)
        elif cur == "view-eco":
            self._load_eco(force=force)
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
            self.last_bt_years = payload.get("years", self.last_bt_years)
            self.action_switch_view("bt", auto_load=False)
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years)
        elif cmd == "FA":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("fa", auto_load=False)
            self._load_fa(self.current_symbol)
        elif cmd == "AI":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("fa", auto_load=False)
            self._load_fa(self.current_symbol, trigger_ai=True)
        elif cmd == "DES":
            self.current_symbol = payload["symbol"]
            self.action_switch_view("des", auto_load=False)
            self._load_des_cn(self.current_symbol)
        elif cmd == "ECO":
            self.action_switch_view("eco", auto_load=True)
        elif cmd == "LHB":
            self.action_switch_view("lhb", auto_load=True)
        elif cmd == "EXPORT":
            self._do_export_bt_csv()
        elif cmd == "THEME":
            self.action_toggle_colors()
        elif cmd == "HELP":
            self._set_status(
                "7大指令: WEI/MARKET | 药明康德 GP | 510300 BT SMA 20 60 10Y | 600519 FA | 600519 DES/CN | ECO | LHB | EXPORT"
            )

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("btn-"):
            v = bid[4:]
            if v in {"market", "gp", "bt", "fa", "des", "eco", "lhb"}:
                self.action_switch_view(v, auto_load=True)
            elif v == "refresh":
                self.action_refresh_current(force=True)
            elif v == "theme":
                self.action_toggle_colors()
        elif bid.startswith("q-"):
            if bid == "q-goto-bt":
                self.action_switch_view("bt", auto_load=True)
            elif bid == "q-goto-des":
                self.action_switch_view("des", auto_load=False)
                self._load_des_cn(self.current_symbol)
            else:
                self.current_symbol = bid[2:]
                self._load_gp(self.current_symbol)
        elif bid in {"bt-sma", "bt-rsi", "bt-boll", "bt-mom"}:
            strat_map = {
                "bt-sma": ("SMA", [20.0, 60.0]),
                "bt-rsi": ("RSI", [14.0, 30.0, 70.0]),
                "bt-boll": ("BOLL", [20.0, 2.0]),
                "bt-mom": ("MOM", [10.0]),
            }
            self.last_bt_strategy, self.last_bt_params = strat_map[bid]
            for b in strat_map:
                btn = self.query_one(f"#{b}", Button)
                btn.set_class(b == bid, "active")
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years)
        elif bid in {"bt-5y", "bt-10y"}:
            self.last_bt_years = 10 if bid == "bt-10y" else 5
            self.query_one("#bt-5y", Button).set_class(bid == "bt-5y", "active")
            self.query_one("#bt-10y", Button).set_class(bid == "bt-10y", "active")
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years)
        elif bid.startswith("bt-sym-"):
            self.current_symbol = bid.replace("bt-sym-", "")
            self._load_bt(self.current_symbol, self.last_bt_strategy, self.last_bt_params, self.last_bt_years)
        elif bid == "bt-export":
            self._do_export_bt_csv()
        elif bid == "fa-run-ai":
            if self._last_fa_report is not None:
                self._run_ai_memo(self._last_fa_report)
            else:
                self._load_fa("600519", trigger_ai=True)
        elif bid.startswith("fa-"):
            self.current_symbol = bid[3:]
            self._load_fa(self.current_symbol)
        elif bid.startswith("des-"):
            self.current_symbol = bid[4:]
            self._load_des_cn(self.current_symbol)

    def _do_export_bt_csv(self) -> None:
        if self._last_bt_result is None:
            self._set_status("暂无可导出的回测记录，请先在 F3 运行一次回测。")
            return
        out_path = export_trades_csv(self._last_bt_result)
        self._set_status(f"已导出 {len(self._last_bt_result.trade_log)} 笔交易明细 -> {out_path}")

    @on(DataTable.RowSelected, "#watchlist-table")
    def on_watchlist_row_selected(self, event: DataTable.RowSelected) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._watchlist_codes):
            self.current_symbol = self._watchlist_codes[idx]
            self.action_switch_view("gp", auto_load=False)
            self._load_gp(self.current_symbol)

    @on(DataTable.RowSelected, "#lhb-table")
    def on_lhb_row_selected(self, event: DataTable.RowSelected) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._lhb_codes):
            self.current_symbol = self._lhb_codes[idx]
            self.action_switch_view("gp", auto_load=False)
            self._load_gp(self.current_symbol)

    # ── Background Workers ────────────────────────────────────────────────────
    @work(thread=True, exclusive=True, group="market")
    def _load_market(self, force: bool = False) -> None:
        self.call_from_thread(self._set_status, "正在同步 A股/港股/美股 与同花顺90行业数据...")
        snap = self.engine.get_market_snapshot(force=force)
        self.call_from_thread(self._render_market, snap)

    def _render_market(self, snap: MarketSnapshot) -> None:
        idx_tbl = self.query_one("#indices-table", DataTable)
        idx_tbl.clear()
        up_c, dn_c = market_colors(self.cn_color_mode)
        for q in snap.indices:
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
        self.call_from_thread(self._set_status, f"正在检索并加载 {symbol} 实时报价与前复权 K 线...")
        try:
            q, meta = self.engine.get_quote(symbol, force=force)
            df, k_src = self.engine.get_kline(meta.tx_code, years=3, force=force)
            self.call_from_thread(self._render_gp, q, meta, df, k_src)
        except SymbolNotFoundError as exc:
            self.call_from_thread(self._render_gp_error, str(exc))
        except Exception as exc:
            self.call_from_thread(self._render_gp_error, f"数据拉取异常: {exc}")

    def _render_gp_error(self, msg: str) -> None:
        self.query_one("#gp-top", Static).update(Text(f" ⚠️ {msg}", style="bold #FF4D4F"))
        self.query_one("#gp-chart", Static).update(
            Text(
                f"\n  {msg}\n\n  本终端严禁伪造离线假 K 线。请核对输入：\n"
                "  • A 股 6 位代码：如 600519 / 510300 / 300750 / 920002\n"
                "  • 任意 A 股中文名称或拼音首字母：如 药明康德 / ymkd / 寒武纪\n"
                "  • 港/美股代码：如 00700 / NVDA / AAPL / BABA",
                style="#CBD5E1",
            )
        )
        self._set_status(f"检索失败: {msg}")

    def _render_gp(self, q: Quote | None, meta: InstrumentMeta, df: Any, k_src: str) -> None:
        if q is None and df.empty:
            self._render_gp_error(f"未找到标的「{meta.raw_input}」的实时报价与历史 K 线。")
            return

        up_c, dn_c = market_colors(self.cn_color_mode)
        hdr = Text()
        name = (q.name if q else meta.display_name) or meta.pure_code
        if q:
            c_style = up_c if q.pct >= 0 else dn_c
            px_fmt = f"{q.price:.3f}" if q.price < 20 else f"{q.price:.2f}"
            hdr.append(f" {name} ({q.code} · {meta.market}) ", style="bold #0A0D12 on #FFB000")
            hdr.append(f"  {px_fmt} ", style=f"bold {c_style}")
            hdr.append(f"({q.change:+.3f} / {q.pct:+.2f}%)  ", style=f"bold {c_style}")
        else:
            hdr.append(f" {name} ({meta.pure_code} · {meta.market}) ", style="bold #0A0D12 on #FFB000")
            hdr.append("  实时报价暂缺  ", style="#94A3B8")

        limit_str = (
            f"±{int(meta.limit_pct * 100)}%{' · ETF免印花税' if meta.is_etf else ' · T+1'}"
            if meta.limit_pct > 0
            else "T+0 无涨跌停"
        )
        hdr.append(f"[{limit_str}]\n", style="#38BDF8")

        if q:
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

        if df.empty:
            self.query_one("#gp-chart", Static).update(Text(f"未获取到 {name}({meta.pure_code}) 的历史 K 线数据（{k_src}）。", style="bold #FF4D4F"))
            self._set_status(f"报价已加载但 K 线缺失: {name}({meta.pure_code})")
            return

        chart_w = max(56, min(105, self.size.width - 22))
        chart = render_candlestick_chart(df, title=f"{name} {meta.pure_code} 日线", width=chart_w, height=18, cn_mode=self.cn_color_mode)
        self.query_one("#gp-chart", Static).update(chart)
        self._set_status(f"K线已就绪: {name}({meta.pure_code}) · {len(df)}日 ({k_src})")

    @work(thread=True, exclusive=True, group="bt")
    def _load_bt(self, symbol: str, strategy: str, params: list[float], years: int = 5, force: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在执行 {symbol} [{strategy} · {years}年] A 股防画饼量化回测...")
        try:
            q, meta = self.engine.get_quote(symbol, force=force)
            # Use multiplicative backward-adjusted (等比前复权) for backtesting to eliminate negative qfq prices!
            df, k_src = self.engine.get_kline(meta.tx_code, years=years, force=force, adjust="hfq_ratio")
            if df.empty:
                raise ValueError(f"未获取到标的「{symbol}」的真实历史 K 线（{k_src}），拒绝使用假数据回测。")
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            res = run_ashare_backtest(df, meta, disp_name, strategy=strategy, params=params)
            self.call_from_thread(self._render_bt, res, k_src)
        except Exception as exc:
            self.call_from_thread(self._render_bt_error, str(exc))

    def _render_bt_error(self, msg: str) -> None:
        self._last_bt_result = None
        self.query_one("#bt-chart", Static).update(Text(f"⚠️ 回测中断: {msg}", style="bold #FF4D4F"))
        self.query_one("#bt-verdict-box", Static).update(Text(msg, style="#FCA5A5"))
        self._set_status(f"回测中断: {msg}")

    def _render_bt(self, res: BacktestComparison, k_src: str) -> None:
        self._last_bt_result = res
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
                f"{res.currency_symbol}{m.total_fees_yuan:,.0f}",
                format_pct(m.oos_return_pct, self.cn_color_mode),
                f"买{m.blocked_buys}/卖{m.blocked_sells}",
            )

        verdict_color = {"PASS": "#00C48C", "WARN": "#FFB000", "FAIL": "#FF4D4F"}.get(res.verdict_level, "#FFB000")
        vt = Text()
        vt.append(
            f" 🛡️ A 股防画饼结论 [{res.verdict_level}] · {res.bars}交易日({res.date_start}~{res.date_end}) · {res.capital_note} \n",
            style=f"bold #0A0D12 on {verdict_color}",
        )
        for line in res.verdict_lines:
            vt.append(f"\n  {line}", style="#F1F5F9")
        vt.append(
            "\n\n  * 按顶部「💾 导出CSV」或敲 EXPORT 可导出逐笔实盘成交审计明细；纯量化教学工具，非投资建议。",
            style="#64748B",
        )
        self.query_one("#bt-verdict-box", Static).update(vt)
        self._set_status(f"回测完成: {res.name} {res.strategy_desc} · 水分差 {res.illusion_gap_pct:+.2f}% ({k_src})")

    @work(thread=True, exclusive=True, group="fa")
    def _load_fa(self, symbol: str, force: bool = False, trigger_ai: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在拉取 {symbol} 公开定期财报与行业属性...")
        try:
            q, meta = self.engine.get_quote(symbol, force=force)
            df, src = self.engine.get_financial_abstract(meta.tx_code, force=force)
            prof = self.engine.get_company_profile(meta.tx_code, force=False)
            disp_name = (q.name if q else meta.display_name) or meta.pure_code
            report = audit_financials(df, meta.pure_code, disp_name, src, industry=prof.industry)
            self.call_from_thread(self._render_fa, report)
            if trigger_ai:
                self._run_ai_memo(report)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"财报加载失败: {exc}")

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
            "NA": Text("⚪ 行业豁免/暂缺", style="#94A3B8"),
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
        txt.append(" 🤖 AI 财报风控尽调摘要（支持 DeepSeek / 通义千问 / 本地 Ollama）\n\n", style="bold #38BDF8")
        txt.append(memo + "\n\n", style="#E2E8F0")
        txt.append(report.disclaimer, style="#64748B")
        self.call_from_thread(self.query_one("#fa-ai-box", Static).update, txt)

    @work(thread=True, exclusive=True, group="des")
    def _load_des_cn(self, symbol: str, force: bool = False) -> None:
        self.call_from_thread(self._set_status, f"正在拉取 {symbol} 巨潮官方档案(DES)与个股新闻(CN)...")
        try:
            prof = self.engine.get_company_profile(symbol, force=force)
            news_rows, n_src = self.engine.get_stock_news(symbol, limit=12, force=force)
            self.call_from_thread(self._render_des_cn, prof, news_rows, n_src)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"档案加载失败: {exc}")

    def _render_des_cn(self, prof: CompanyProfile, news_rows: list[dict[str, str]], n_src: str) -> None:
        dt_txt = Text()
        dt_txt.append(f"\n {prof.name} ({prof.code}) ", style="bold #0A0D12 on #FFB000")
        dt_txt.append(f"  {prof.en_name}\n\n", style="#94A3B8")
        for k, v in [
            ("所属市场", prof.market),
            ("所属行业", prof.industry),
            ("上市日期", prof.list_date),
            ("注册资金", f"{prof.reg_capital} 万元" if prof.reg_capital not in {"--", ""} else "--"),
            ("入选指数", prof.indices[:60]),
            ("官方网站", prof.website),
        ]:
            dt_txt.append(f"  {k}: ", style="bold #FFB000")
            dt_txt.append(f"{v}\n", style="#E2E8F0")

        dt_txt.append("\n  【主营业务】\n", style="bold #38BDF8")
        dt_txt.append(f"  {prof.main_business[:360]}\n", style="#CBD5E1")
        dt_txt.append("\n  【机构简介】\n", style="bold #38BDF8")
        dt_txt.append(f"  {prof.intro[:460]}\n", style="#94A3B8")
        self.query_one("#des-body", Static).update(dt_txt)

        nt = Text()
        nt.append(f"\n  数据源: {n_src}\n\n", style="#64748B")
        for item in news_rows:
            nt.append(f"  [{item['time']}] ", style="bold #FFB000")
            nt.append(f"({item['source']})\n", style="#38BDF8")
            if item["title"]:
                nt.append(f"  {item['title']}\n", style="bold #F8FAFC")
            if item["content"] and item["content"] != item["title"]:
                nt.append(f"  {item['content']}\n", style="#94A3B8")
            nt.append("\n")
        self.query_one("#cn-news-body", Static).update(nt)
        self._set_status(f"档案与个股新闻已就绪: {prof.name}({prof.code}) ({prof.source} + {n_src})")

    @work(thread=True, exclusive=True, group="eco")
    def _load_eco(self, force: bool = False) -> None:
        self.call_from_thread(self._set_status, "正在同步中国宏观 CPI / PMI / GDP / LPR 与中美10Y国债...")
        snap = self.engine.get_macro_snapshot(force=force)
        self.call_from_thread(self._render_eco, snap)

    def _render_eco(self, snap: MacroSnapshot) -> None:
        cpi = snap.cpi_rows[0] if snap.cpi_rows else None
        pmi = snap.pmi_rows[0] if snap.pmi_rows else None
        gdp = snap.gdp_rows[0] if snap.gdp_rows else None
        lpr = snap.lpr_rows[0] if snap.lpr_rows else None
        bond = snap.bond_rows[-1] if snap.bond_rows else None

        kpi = Text()
        kpi.append(" 中国宏观经济雷达 ECO (免 Key 公开官方数据) ", style="bold #0A0D12 on #FFB000")
        kpi.append(f"  更新: {snap.updated_at}\n", style="#94A3B8")
        if cpi:
            kpi.append(f"  CPI({cpi['period'].replace('份', '')}): ", style="#94A3B8")
            kpi.append(f"{cpi['yoy']:+.1f}%  ", style="bold #FFB000")
        if pmi:
            pmi_c = "#FF4D4F" if pmi["mfg"] >= 50.0 else "#00C48C"
            kpi.append("制造业PMI: ", style="#94A3B8")
            kpi.append(f"{pmi['mfg']:.1f}  ", style=f"bold {pmi_c}")
        if gdp:
            kpi.append(f"GDP({gdp['period'].replace('年第', 'Q')}): ", style="#94A3B8")
            kpi.append(f"{gdp['yoy']:+.1f}%  ", style="bold #38BDF8")
        if lpr:
            kpi.append("LPR(1Y/5Y): ", style="#94A3B8")
            kpi.append(f"{lpr['lpr1y']:.2f}%/{lpr['lpr5y']:.2f}%  ", style="bold #E2E8F0")
        if bond:
            kpi.append("中美10Y利差: ", style="#94A3B8")
            kpi.append(f"{bond['spread_bp']:+.0f}bp", style="bold #FF4D4F")
        self.query_one("#eco-kpi-bar", Static).update(kpi)

        chart_w = max(54, min(98, self.size.width - 22))
        self.query_one("#eco-bond-chart", Static).update(render_yield_spread_chart(snap.bond_rows, width=chart_w, height=10))

        t1 = self.query_one("#eco-cpi-table", DataTable)
        t1.clear()
        cpi_map = {r["period"]: r for r in snap.cpi_rows}
        pmi_map = {r["period"]: r for r in snap.pmi_rows}
        periods = list(dict.fromkeys([r["period"] for r in snap.cpi_rows[:6]] + [r["period"] for r in snap.pmi_rows[:6]]))
        for per in periods[:6]:
            c = cpi_map.get(per)
            p = pmi_map.get(per)
            t1.add_row(
                per,
                f"{c['yoy']:+.1f}%" if c else "--",
                f"{c['mom']:+.1f}%" if c else "--",
                f"{p['mfg']:.1f}" if p else "--",
                f"{p['non_mfg']:.1f}" if p else "--",
            )

        t2 = self.query_one("#eco-gdp-table", DataTable)
        t2.clear()
        for r in snap.gdp_rows[:3]:
            t2.add_row(r["period"], "中国GDP", f"{r['gdp_yi']/10000.0:.2f}万亿", f"同比 {r['yoy']:+.1f}%")
        for r in snap.lpr_rows[:3]:
            t2.add_row(r["date"], "央行LPR", f"1Y {r['lpr1y']:.2f}%", f"5Y {r['lpr5y']:.2f}%")

        self._set_status(f"宏观面板已同步 ({snap.source})")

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
