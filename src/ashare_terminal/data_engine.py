"""Multi-source zero-key A-Share / BSE / HK / US market data engine (v0.4.1).

Key reliability & authenticity guarantees:
- Universal fuzzy search across 5,300+ A-shares, ETFs, BSE, HK, and US stocks via Tencent Smartbox.
- Exchange-calibrated daily limit rules (±5% ST, ±10% mainboard, ±20% ChiNext/STAR/double-innovation ETF, ±30% BSE 920xxx).
- Zero fabricated fallback K-lines: invalid codes fail honestly with a clear error message.
- Genuine multiplicative dividend/split-reinvested adjustment (`hfq_ratio`) derived from raw + hfq corporate-action deltas (preserves exact daily returns and real limit-up/limit-down triggers with zero negative prices).
- Zero-key China Macro (CPI / PMI / GDP / LPR / CN vs US 10Y Treasury yields), CNInfo DES profiles, and stock-specific CN news.
"""

from __future__ import annotations

import datetime as dt
import math
import os
import re
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

# Guard py_mini_racer (V8) inside AKShare THS calls against concurrent thread init SIGTRAP
_THS_V8_LOCK = threading.Lock()
_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}


def _key_lock(key: str) -> threading.Lock:
    with _INFLIGHT_GUARD:
        if len(_INFLIGHT_LOCKS) > 512:
            _INFLIGHT_LOCKS.clear()
        lk = _INFLIGHT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _INFLIGHT_LOCKS[key] = lk
        return lk

# Silence tqdm progress bars inside Textual TUI
os.environ.setdefault("TQDM_DISABLE", "1")

import httpx
import pandas as pd

from .cache import LocalCache


class SymbolNotFoundError(ValueError):
    """Raised when a user enters an unknown stock name or invalid ticker."""


def _import_akshare() -> Any:
    """Import akshare with tqdm cleanly replaced by a zero-lock no-op wrapper."""
    os.environ["TQDM_DISABLE"] = "1"
    import threading

    import akshare as ak
    import akshare.utils.tqdm as ak_tqdm
    import tqdm

    class _NoOpTqdm:
        def __init__(self, iterable: Any = None, *args: Any, **kwargs: Any) -> None:
            self._it = iterable if iterable is not None else []

        def __iter__(self) -> Any:
            return iter(self._it)

        def __enter__(self) -> "_NoOpTqdm":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def update(self, *args: Any, **kwargs: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def set_description(self, *args: Any, **kwargs: Any) -> None:
            return None

    ak_tqdm.get_tqdm = lambda enable=True: _NoOpTqdm  # type: ignore[assignment]
    try:
        tqdm.tqdm.set_lock(threading.RLock())
    except Exception:
        pass
    return ak


# Fast local aliases (instant offline resolution; everything else hits Tencent Smartbox 5,300+ search)
SYMBOL_ALIASES: dict[str, str] = {
    "上证": "sh000001",
    "上证指数": "sh000001",
    "大盘": "sh000001",
    "深证": "sz399001",
    "深证成指": "sz399001",
    "创业板": "sz399006",
    "创业板指": "sz399006",
    "创业板ETF": "sz159915",
    "科创50": "sh000688",
    "科创ETF": "sh588000",
    "沪深300": "sh510300",
    "300ETF": "sh510300",
    "中证500": "sh510500",
    "中证1000": "sh512100",
    "红利": "sh510880",
    "红利ETF": "sh510880",
    "半导体": "sh512480",
    "证券": "sh512880",
    "券商": "sh512880",
    "AI": "sh515980",
    "人工智能": "sh515980",
    "机器人": "sh562500",
    "黄金": "sh518880",
    "茅台": "sh600519",
    "贵州茅台": "sh600519",
    "宁德": "sz300750",
    "宁德时代": "sz300750",
    "比亚迪": "sz002594",
    "平安": "sh601318",
    "中国平安": "sh601318",
    "平安银行": "sz000001",
    "招行": "sh600036",
    "招商银行": "sh600036",
    "工行": "sh601398",
    "工商银行": "sh601398",
    "中芯": "sh688981",
    "中芯国际": "sh688981",
    "寒武纪": "sh688256",
    "东方财富": "sz300059",
    "五粮液": "sz000858",
    "迈瑞": "sz300760",
    "万达轴承": "bj920002",
    "腾讯": "r_hk00700",
    "阿里": "r_hk09988",
    "美团": "r_hk03690",
    "小米": "r_hk01810",
    "恒生科技": "r_hkHSTECH",
    "恒指": "r_hkHSI",
    "英伟达": "usNVDA.OQ",
    "NVDA": "usNVDA.OQ",
    "苹果": "usAAPL.OQ",
    "AAPL": "usAAPL.OQ",
    "特斯拉": "usTSLA.OQ",
    "TSLA": "usTSLA.OQ",
    "微软": "usMSFT.OQ",
    "MSFT": "usMSFT.OQ",
    "谷歌": "usGOOGL.OQ",
    "GOOGL": "usGOOGL.OQ",
    "亚马逊": "usAMZN.OQ",
    "AMZN": "usAMZN.OQ",
    "META": "usMETA.OQ",
    "纳指": "usIXIC",
    "标普": "usINX",
}

# Known ChiNext / STAR / Double-Innovation 20%-limit ETF codes (also dynamically calibrated from live limit_up)
ETF_20PCT_PREFIXES = ("588", "589")
ETF_20PCT_CODES = {
    "159915", "159949", "159952", "159977", "159781", "159782", "159783",
    "159780", "159682", "159671", "159967", "159971", "159792",
}

CORE_INDICES: list[tuple[str, str]] = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("sh000300", "沪深300"),
    ("sh000852", "中证1000"),
    ("r_hkHSI", "恒生指数"),
    ("r_hkHSTECH", "恒生科技"),
    ("usIXIC", "纳斯达克"),
    ("usINX", "标普500"),
]

FLAGSHIP_WATCHLIST: list[str] = [
    "sh510300",     # 沪深300ETF
    "sh510500",     # 中证500ETF
    "sz159915",     # 创业板ETF (±20%)
    "sh588000",     # 科创50ETF (±20%)
    "sh510880",     # 红利ETF
    "sh600519",     # 贵州茅台
    "sz300750",     # 宁德时代
    "sz002594",     # 比亚迪
    "sh688981",     # 中芯国际
    "bj920002",     # 万达轴承 (北交所 ±30%)
    "r_hk00700",    # 腾讯控股
    "usNVDA.OQ",    # 英伟达
]

# 16 iconic A-share mega-caps & liquidity titans for authentic market-cap / volume 3D Capital City mode
MEGA_CAP_LEADERS: list[tuple[str, str]] = [
    ("sh601398", "大金融"),   # 工商银行
    ("sh601288", "大金融"),   # 农业银行
    ("sh601988", "大金融"),   # 中国银行
    ("sh600036", "大金融"),   # 招商银行
    ("sh601318", "大金融"),   # 中国平安
    ("sz300059", "大金融"),   # 东方财富
    ("sh600519", "大消费"),   # 贵州茅台
    ("sz000858", "大消费"),   # 五粮液
    ("sz000333", "大消费"),   # 美的集团
    ("sz300750", "新能源"),   # 宁德时代
    ("sz002594", "新能源"),   # 比亚迪
    ("sh688981", "硬科技"),   # 中芯国际
    ("sh688256", "硬科技"),   # 寒武纪
    ("sh601138", "硬科技"),   # 工业富联
    ("sh601857", "能源资源"), # 中国石油
    ("sh601899", "能源资源"), # 紫金矿业
]

SECTOR_ETFS: list[tuple[str, str]] = [
    ("sh512480", "半导体"),
    ("sh515980", "人工智能"),
    ("sh562500", "机器人"),
    ("sh515880", "通信算力"),
    ("sh512880", "证券"),
    ("sh512800", "银行"),
    ("sh515030", "新能源车"),
    ("sh512660", "军工"),
    ("sh512010", "医药"),
    ("sz159928", "消费"),
    ("sh510880", "红利低波"),
    ("sh518880", "黄金"),
]


@dataclass
class InstrumentMeta:
    raw_input: str
    tx_code: str          # e.g. sh510300, sz300750, bj920002, r_hk00700, usNVDA.OQ
    pure_code: str        # e.g. 510300, 300750, 920002, 00700, NVDA
    market: str           # SH / SZ / BJ / HK / US
    is_etf: bool
    is_index: bool
    limit_pct: float      # 0.05, 0.10, 0.20, 0.30, or 0.0
    stamp_tax_rate: float # 0.0005 for A-share stocks on sell, 0.0 for ETFs/US
    t_plus_one: bool      # True for A-shares
    display_name: str = ""


@dataclass
class Quote:
    tx_code: str
    code: str
    name: str
    price: float
    prev_close: float
    open_price: float
    high: float
    low: float
    change: float
    pct: float
    volume: float         # 手 (A-share) or shares
    amount_wan: float     # 万元 (A-share RMB / HKD / USD scaled to 万)
    turnover: float       # %
    pe_ttm: float | None = None
    pb: float | None = None
    total_mv_yi: float | None = None  # 亿元
    limit_up: float | None = None
    limit_down: float | None = None
    source: str = "腾讯实时"


@dataclass
class SectorItem:
    name: str
    pct: float
    net_inflow_yi: float
    up_count: int = 0
    down_count: int = 0
    amount_yi: float = 0.0
    code: str = ""
    lead_stock: str = ""
    lead_price: float = 0.0
    lead_pct: float = 0.0


@dataclass
class MarketSnapshot:
    indices: list[Quote]
    watchlist: list[Quote]
    sectors: list[SectorItem]
    up_total: int
    down_total: int
    updated_at: str
    source: str
    notes: list[str] = field(default_factory=list)
    megacaps: list[Quote] = field(default_factory=list)
    megacap_groups: dict[str, str] = field(default_factory=dict)


@dataclass
class CompanyProfile:
    code: str
    name: str
    en_name: str
    industry: str
    market: str
    list_date: str
    reg_capital: str
    indices: str
    website: str
    main_business: str
    intro: str
    source: str


@dataclass
class MacroSnapshot:
    cpi_rows: list[dict[str, Any]]
    pmi_rows: list[dict[str, Any]]
    gdp_rows: list[dict[str, Any]]
    lpr_rows: list[dict[str, Any]]
    bond_rows: list[dict[str, Any]]
    updated_at: str
    source: str


def normalize_symbol(raw: str) -> InstrumentMeta:
    """Fast deterministic normalization of codes/prefixes/aliases (offline-safe).

    For arbitrary Chinese stock names (e.g. '药明康德') or unknown US exchange suffixes,
    call MarketDataEngine.resolve_symbol(raw) which queries Tencent Smartbox (5,300+ stocks).
    """
    cleaned = raw.strip()
    if not cleaned:
        cleaned = "510300"

    if cleaned in SYMBOL_ALIASES:
        cleaned = SYMBOL_ALIASES[cleaned]
    elif cleaned.upper() in SYMBOL_ALIASES:
        cleaned = SYMBOL_ALIASES[cleaned.upper()]

    low = cleaned.lower()
    if low.startswith(("sh", "sz", "bj")) and len(cleaned) == 8 and cleaned[2:].isdigit():
        market = cleaned[:2].upper()
        code = cleaned[2:]
        return _build_ashare_meta(raw, market, code)

    if low.startswith("r_hk") or low.startswith("hk"):
        pure = cleaned[4:] if low.startswith("r_hk") else cleaned[2:]
        pure = pure.upper()
        return InstrumentMeta(
            raw_input=raw,
            tx_code=f"r_hk{pure}",
            pure_code=pure,
            market="HK",
            is_etf=False,
            is_index=not pure.isdigit(),
            limit_pct=0.0,
            stamp_tax_rate=0.001,
            t_plus_one=False,
        )

    if low.startswith("us"):
        rest = cleaned[2:].upper()
        pure = rest.split(".")[0]
        return InstrumentMeta(
            raw_input=raw,
            tx_code=f"us{rest}",
            pure_code=pure,
            market="US",
            is_etf=False,
            is_index=pure in {"IXIC", "DJI", "INX", "NDX"},
            limit_pct=0.0,
            stamp_tax_rate=0.0,
            t_plus_one=False,
        )

    # Pure 6-digit A-share / ETF / BSE / Index
    if re.fullmatch(r"\d{6}", cleaned):
        code = cleaned
        # Known Shanghai / CSI 000xxx flagship indices (keep 000001 -> SZ Ping An Bank; SSE index is sh000001 / 上证)
        sh_indices = {"000300", "000905", "000688", "000852", "000016", "000906", "000985", "000010", "000009"}
        # BSE (北交所): 920xxx (2025+ unified code), 8xxxxx, 4xxxxx
        if code in sh_indices:
            market = "SH"
        elif code.startswith(("920", "8", "4")):
            market = "BJ"
        elif code.startswith(("6", "5", "900")):
            market = "SH"
        elif code.startswith(("0", "1", "2", "3")):
            market = "SZ"
        else:
            market = "SH"
        return _build_ashare_meta(raw, market, code)

    # 5-digit HK stock
    if re.fullmatch(r"\d{5}", cleaned):
        return InstrumentMeta(
            raw_input=raw,
            tx_code=f"r_hk{cleaned}",
            pure_code=cleaned,
            market="HK",
            is_etf=False,
            is_index=False,
            limit_pct=0.0,
            stamp_tax_rate=0.001,
            t_plus_one=False,
        )

    # Pure ASCII ticker (e.g. NVDA, BABA, BRK.B) -> US candidate
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9.\-]{0,9}", cleaned):
        rest = cleaned.upper()
        pure = rest.split(".")[0]
        return InstrumentMeta(
            raw_input=raw,
            tx_code=f"us{rest}",
            pure_code=pure,
            market="US",
            is_etf=False,
            is_index=pure in {"IXIC", "DJI", "INX", "NDX"},
            limit_pct=0.0,
            stamp_tax_rate=0.0,
            t_plus_one=False,
        )

    raise SymbolNotFoundError(f"无法识别标的「{raw}」，请输入 6 位 A 股代码、中文股名或美/港股代码。")


def _build_ashare_meta(raw: str, market: str, code: str) -> InstrumentMeta:
    is_etf = (
        (market == "SH" and code.startswith(("51", "520", "56", "58", "589", "501", "502", "505", "506")))
        or (market == "SZ" and code.startswith(("15", "16")))
    )
    is_index = (
        (market == "SH" and code.startswith("000"))
        or (market == "SZ" and code.startswith("399"))
    )
    if is_index:
        limit_pct = 0.0
    elif market == "BJ":
        limit_pct = 0.30
    elif (
        code.startswith(("300", "301", "688", "689"))
        or code.startswith(ETF_20PCT_PREFIXES)
        or code in ETF_20PCT_CODES
    ):
        limit_pct = 0.20
    else:
        limit_pct = 0.10

    stamp_tax = 0.0 if (is_etf or is_index) else 0.0005
    # Cross-border (513xxx/520xxx/159941/159605/159920) & Gold/Commodity (518xxx/159934/159937) ETFs trade T+0 in A-shares!
    is_t0_etf = is_etf and (
        code.startswith(("513", "518", "520"))
        or code in {"159941", "159605", "159920", "159934", "159937", "159812", "159632", "159659", "159509"}
    )
    return InstrumentMeta(
        raw_input=raw,
        tx_code=f"{market.lower()}{code}",
        pure_code=code,
        market=market,
        is_etf=is_etf,
        is_index=is_index,
        limit_pct=limit_pct,
        stamp_tax_rate=stamp_tax,
        t_plus_one=not is_t0_etf,
    )


def calibrate_meta_from_quote(meta: InstrumentMeta, quote: Quote | None) -> InstrumentMeta:
    """Dynamically calibrate A-share daily limit_pct from official exchange limit_up / prev_close.

    Automatically detects ST (±5%), Mainboard (±10%), ChiNext/STAR/Double-Innovation ETF (±20%),
    and BSE (±30%) without fragile hardcoded code lists.
    """
    if not quote or meta.market not in {"SH", "SZ", "BJ"} or meta.is_index:
        return meta
    if quote.limit_up and quote.prev_close and quote.prev_close > 0:
        ratio = (quote.limit_up / quote.prev_close) - 1.0
        for band in (0.05, 0.10, 0.20, 0.30):
            if abs(ratio - band) <= 0.012:
                meta.limit_pct = band
                break
    if quote.name and not meta.display_name:
        meta.display_name = quote.name
    return meta


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (ValueError, TypeError):
        return default


def _opt_float(val: Any) -> float | None:
    try:
        if val is None or val == "":
            return None
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f) or f == 0.0) else f
    except (ValueError, TypeError):
        return None


def market_trading_status(now: dt.datetime | None = None) -> tuple[str, bool]:
    """Return Beijing time A-share trading session status (weekends + fixed statutory holidays)."""
    tz_bj = dt.timezone(dt.timedelta(hours=8))
    now_bj = (now or dt.datetime.now(tz_bj)).astimezone(tz_bj)
    wd = now_bj.weekday()
    mmdd = (now_bj.month, now_bj.day)
    if wd >= 5:
        return "休市(周末)", False
    if mmdd == (1, 1) or (now_bj.month == 5 and 1 <= now_bj.day <= 3) or (now_bj.month == 10 and 1 <= now_bj.day <= 7):
        return "休市(节假日)", False
    hhmm = now_bj.hour * 100 + now_bj.minute
    if 915 <= hhmm < 930:
        return "集合竞价", True
    if 930 <= hhmm <= 1130:
        return "早盘交易中", True
    if 1130 < hhmm < 1300:
        return "午间休市", False
    if 1300 <= hhmm <= 1500:
        return "午盘交易中", True
    return "已收盘", False


class MarketDataEngine:
    """Fast, resilient market data facade with SQLite TTL caching and honest error reporting."""

    def __init__(self, cache: LocalCache | None = None, timeout: float = 8.0) -> None:
        self.cache = cache or LocalCache()
        self.timeout = timeout
        self._headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Referer": "https://gu.qq.com/",
        }

    # ── 0. Universal Fuzzy Symbol Resolution (5,300+ A-Shares / HK / US) ──────
    def resolve_symbol(self, raw: str) -> InstrumentMeta:
        """Resolve any 6-digit code, Chinese name (e.g. 药明康德), Pinyin (ymkd), HK, or US ticker."""
        cleaned = raw.strip()
        if not cleaned:
            return normalize_symbol("510300")

        # Exact alias / explicit prefixed code / 6-digit A-share / 5-digit HK
        if (
            cleaned in SYMBOL_ALIASES
            or cleaned.upper() in SYMBOL_ALIASES
            or re.fullmatch(r"\d{5,6}", cleaned)
            or re.fullmatch(r"(?i)(sh|sz|bj)\d{6}", cleaned)
            or re.fullmatch(r"(?i)(r_)?hk[A-Za-z0-9]+", cleaned)
            or re.fullmatch(r"(?i)us[A-Za-z0-9]+\.[A-Za-z]+", cleaned)
        ):
            return normalize_symbol(cleaned)

        # Query Tencent Smartbox (caches for 24h) for Chinese names, Pinyin, and US exchange suffixes
        cache_key = f"smartbox:{cleaned.lower()}"
        cached, _ = self.cache.get(cache_key)
        if cached:
            if cached.get("not_found"):
                raise SymbolNotFoundError(f"全市场未找到标的「{raw}」，请检查代码或股票简称。")
            meta = normalize_symbol(cached["tx_code"])
            meta.display_name = cached.get("name", "")
            return meta

        try:
            url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(cleaned)}&t=all"
            resp = httpx.get(url, headers=self._headers, timeout=min(self.timeout, 5.0))
            resp.raise_for_status()
            m = re.search(r'v_hint="([^"]*)"', resp.text)
            hint = m.group(1) if m else ""
            if hint and hint != "N":
                parsed_hits = []
                for entry in hint.split("^"):
                    parts = entry.split("~")
                    if len(parts) < 5:
                        continue
                    mkt, code, raw_name, _py, kind = parts[0], parts[1], parts[2], parts[3], parts[4]
                    try:
                        name = raw_name.encode("utf-8").decode("unicode_escape")
                    except Exception:
                        name = raw_name
                    parsed_hits.append((mkt.lower(), code, name, kind))

                # If user entered a pure ASCII ticker (e.g. BABA, NVDA), prefer exact ticker match first!
                is_ascii_ticker = bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9.\-]{0,9}", cleaned))
                priority = {"sh": 0, "sz": 0, "bj": 0, "hk": 1, "us": 2}
                cleaned_up = cleaned.upper()

                def _hit_sort_key(item: tuple[str, str, str, str]) -> tuple[int, int]:
                    mkt, code, _nm, _kd = item
                    exact = 0 if (is_ascii_ticker and code.split(".")[0].upper() == cleaned_up) else 1
                    return (exact, priority.get(mkt, 9))

                parsed_hits.sort(key=_hit_sort_key)
                for mkt, code, name, _kind in parsed_hits:
                    if mkt in {"sh", "sz", "bj"}:
                        tx = f"{mkt}{code}"
                    elif mkt == "hk":
                        tx = f"r_hk{code.upper()}"
                    elif mkt == "us":
                        tx = f"us{code.upper()}"
                    else:
                        continue
                    self.cache.set(cache_key, {"tx_code": tx, "name": name}, ttl=24 * 3600.0)
                    meta = normalize_symbol(tx)
                    meta.display_name = name
                    return meta

            self.cache.set(cache_key, {"not_found": True}, ttl=3600.0)
            raise SymbolNotFoundError(f"全市场未找到标的「{raw}」，请检查代码或股票简称。")
        except SymbolNotFoundError:
            raise
        except Exception:
            # Offline fallback only if pure ASCII/code
            return normalize_symbol(cleaned)

    # ── 1. Realtime Quotes (Tencent Finance · ~300ms) ─────────────────────────
    def get_quotes(self, tx_codes: list[str], force: bool = False) -> list[Quote]:
        unique_codes = list(dict.fromkeys(tx_codes))
        cache_key = "quotes:" + ",".join(unique_codes)
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return [Quote(**item) for item in cached]

        try:
            # Tencent qt API accepts usNVDA or usNVDA.OQ (strip .OQ/.N if needed? Actually qt accepts both, verify!)
            req_codes = [c.split(".")[0] if c.startswith("us") and "." in c else c for c in unique_codes]
            url = f"https://qt.gtimg.cn/q={','.join(req_codes)}"
            resp = httpx.get(url, headers=self._headers, timeout=self.timeout)
            resp.raise_for_status()
            quotes = self._parse_tencent_quotes(resp.text, unique_codes)
            if quotes:
                self.cache.set(cache_key, [q.__dict__ for q in quotes], ttl=30.0)
                return quotes
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            out = [Quote(**item) for item in stale]
            for q in out:
                q.source = "本地缓存"
            return out
        return []

    def get_quote(self, symbol: str, force: bool = False) -> tuple[Quote | None, InstrumentMeta]:
        meta = self.resolve_symbol(symbol)
        quotes = self.get_quotes([meta.tx_code], force=force)
        if quotes and quotes[0].price > 0:
            q = quotes[0]
            calibrate_meta_from_quote(meta, q)
            return q, meta
        return None, meta

    def _parse_tencent_quotes(self, raw_text: str, requested: list[str]) -> list[Quote]:
        quotes: list[Quote] = []
        # Map returned Tencent key (e.g. usNVDA / sh600519) back to caller's canonical tx_code cleanly — NEVER positional!
        req_lookup: dict[str, str] = {}
        for rc in requested:
            req_lookup[rc] = rc
            req_lookup[rc.lower()] = rc
            if rc.startswith("us") and "." in rc:
                base = rc.split(".")[0]
                req_lookup[base] = rc
                req_lookup[base.lower()] = rc

        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        for line in lines:
            match = re.match(r'^v_([^=]+)="([^"]*)";?$', line)
            if not match:
                continue
            raw_key = match.group(1)
            body = match.group(2)
            parts = body.split("~")
            if len(parts) < 35:
                continue
            name = parts[1].strip()
            code = parts[2].strip()
            price = _safe_float(parts[3])
            if price <= 0:
                continue
            prev_close = _safe_float(parts[4])
            open_price = _safe_float(parts[5])
            change = _safe_float(parts[31], price - prev_close)
            pct = _safe_float(parts[32], ((price - prev_close) / prev_close * 100.0) if prev_close else 0.0)
            high = _safe_float(parts[33], price)
            low = _safe_float(parts[34], price)
            vol = _safe_float(parts[36] if len(parts) > 36 else 0.0)
            raw_amt = _safe_float(parts[37] if len(parts) > 37 else 0.0)
            tx_code = req_lookup.get(raw_key) or req_lookup.get(raw_key.lower()) or raw_key
            if tx_code.startswith(("r_hk", "hk", "us")):
                amt_wan = raw_amt / 10000.0
                pe_ttm = _opt_float(parts[39] if len(parts) > 39 else None)
                pb = None
            else:
                amt_wan = raw_amt
                pe_ttm = _opt_float(parts[53] if len(parts) > 53 else None) or _opt_float(
                    parts[39] if len(parts) > 39 else None
                )
                pb = _opt_float(parts[46] if len(parts) > 46 else None)
            turnover = _safe_float(parts[38] if len(parts) > 38 else 0.0)
            total_mv = _opt_float(parts[45] if len(parts) > 45 else None)
            limit_up = _opt_float(parts[47] if len(parts) > 47 else None)
            limit_down = _opt_float(parts[48] if len(parts) > 48 else None)

            quotes.append(
                Quote(
                    tx_code=tx_code,
                    code=code,
                    name=name,
                    price=price,
                    prev_close=prev_close,
                    open_price=open_price,
                    high=high,
                    low=low,
                    change=change,
                    pct=pct,
                    volume=vol,
                    amount_wan=amt_wan,
                    turnover=turnover,
                    pe_ttm=pe_ttm,
                    pb=pb,
                    total_mv_yi=total_mv,
                    limit_up=limit_up,
                    limit_down=limit_down,
                    source="腾讯实时",
                )
            )
        return quotes

    @staticmethod
    def _build_multiplicative_adjusted(raw_df: pd.DataFrame, hfq_df: pd.DataFrame) -> pd.DataFrame:
        """Reconstruct 100% genuine multiplicative total-return OHLC from unadjusted `day` + Tencent `hfqday`.

        Tencent's `hfq` adds cumulative cash dividends linearly, which compresses daily returns and masks real
        ±10%/±20% limit-ups on high-dividend A-shares (e.g. Banks/Moutai). Here we extract each corporate-action
        ex-right reference price directly from the piecewise-linear (raw, hfq) delta and chain exact daily
        total-return multipliers `cumprod(raw_close[t] / prev_ref[t])` scaled to the latest unadjusted close:
        - Preserves 100.00% exact daily returns & real limit-up/limit-down gaps on non-event days;
        - Reinvests cash dividends & bonus splits multiplicatively with zero negative historical prices!
        """
        import numpy as np

        m = raw_df.merge(hfq_df, on="date", suffixes=("_r", "_h")).sort_values("date").reset_index(drop=True)
        if len(m) < 2:
            return raw_df.copy()

        hl_r = (m["high_r"] - m["low_r"]).to_numpy(dtype=float)
        hl_h = (m["high_h"] - m["low_h"]).to_numpy(dtype=float)
        co_r = np.abs((m["close_r"] - m["open_r"]).to_numpy(dtype=float))
        co_h = np.abs((m["close_h"] - m["open_h"]).to_numpy(dtype=float))

        # Exact same-day split multiplier S_i whenever intraday price spread > 0.02 (never smears across split boundary!)
        s_day = np.where(hl_r > 0.02, hl_h / np.where(hl_r > 0.02, hl_r, 1.0), np.nan)
        s_day = np.where(np.isnan(s_day) & (co_r > 0.02), co_h / np.where(co_r > 0.02, co_r, 1.0), s_day)
        s_series = pd.Series(s_day)
        s_filled = s_series.bfill().ffill().fillna(1.0).to_numpy(dtype=float)

        n = len(m)
        c_r = m["close_r"].to_numpy(dtype=float)
        o_r = m["open_r"].to_numpy(dtype=float)
        h_r = m["high_r"].to_numpy(dtype=float)
        l_r = m["low_r"].to_numpy(dtype=float)
        c_h = m["close_h"].to_numpy(dtype=float)

        mult = np.ones(n, dtype=float)
        for i in range(1, n):
            # Prefer exact same-day split slope s_day[i] to avoid smearing pre/post split regimes
            si = float(s_day[i]) if not math.isnan(s_day[i]) and s_day[i] > 0 else float(s_filled[i])
            if si <= 0:
                si = 1.0
            implied_ref = c_r[i] - (c_h[i] - c_h[i - 1]) / si
            diff_rel = abs(implied_ref - c_r[i - 1]) / max(c_r[i - 1], 1e-6)
            if diff_rel > 0.006 and 0.1 * c_r[i - 1] < implied_ref < 1.5 * c_r[i - 1]:
                prev_ref = implied_ref
            else:
                prev_ref = c_r[i - 1]
            mult[i] = c_r[i] / prev_ref if prev_ref > 0 else 1.0

        cum = np.cumprod(mult)
        scale = c_r[-1] / cum[-1] if cum[-1] > 0 else 1.0
        adj_c = cum * scale
        safe_cr = np.where(c_r > 0, c_r, 1.0)
        adj_o = adj_c * (o_r / safe_cr)
        adj_h = adj_c * (h_r / safe_cr)
        adj_l = adj_c * (l_r / safe_cr)

        return pd.DataFrame(
            {
                "date": m["date"].astype(str),
                "open": np.round(adj_o, 4),
                "close": np.round(adj_c, 4),
                "high": np.round(adj_h, 4),
                "low": np.round(adj_l, 4),
                "volume": m["volume_r"].astype(float),
            }
        )

    # ── 2. Multi-Year Daily K-Lines (Up to 10 Years · Multi-Source · Zero Fake) ─
    def get_kline(
        self,
        symbol: str,
        years: int = 5,
        force: bool = False,
        adjust: str = "qfq",
    ) -> tuple[pd.DataFrame, str]:
        """Fetch genuine daily OHLCV DataFrame trimmed strictly to `years`. Never fabricates fake bars.

        adjust:
          - "qfq": standard forward-adjusted (best for short-term GP chart viewing)
          - "hfq_ratio": genuine multiplicative dividend/split-reinvested forward-adjusted series
                         (preserves exact daily returns & exchange limit-up/down gaps with zero negative prices!).
        """
        years = max(1, min(10, int(years)))
        meta = self.resolve_symbol(symbol)
        tx = meta.tx_code
        kline_code = tx[2:] if tx.startswith("r_hk") else tx
        cutoff = (dt.date.today() - dt.timedelta(days=int(years * 366))).isoformat()
        use_true_mult = adjust == "hfq_ratio" and meta.market in {"SH", "SZ", "BJ"} and not meta.is_index
        cache_key = f"kline:v5:{kline_code}:{years}y:{adjust}"

        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                df = pd.DataFrame(cached)
                if not df.empty:
                    return df, "本地缓存"

        with _key_lock(cache_key):
            if not force:
                cached, _ = self.cache.get(cache_key)
                if cached:
                    df = pd.DataFrame(cached)
                    if not df.empty:
                        return df, "本地缓存"
            return self._fetch_kline_uncached(meta, kline_code, years, adjust, cutoff, use_true_mult, cache_key)

    def _fetch_kline_uncached(
        self,
        meta: InstrumentMeta,
        kline_code: str,
        years: int,
        adjust: str,
        cutoff: str,
        use_true_mult: bool,
        cache_key: str,
    ) -> tuple[pd.DataFrame, str]:
        candidates = [kline_code]
        if meta.market == "US" and "." not in kline_code and not meta.is_index:
            candidates = [f"{kline_code}.OQ", f"{kline_code}.N", kline_code]

        df = pd.DataFrame()
        src = ""

        # For US stocks, Sina stock_us_hist_sina returns genuine split-adjusted (qfq) history
        # (whereas Tencent US kline is unadjusted across 10-for-1 splits like NVDA!).
        if meta.market == "US" and not meta.is_index:
            sina_us = self._fetch_sina_kline(meta, years=years, adjust="qfq")
            if len(sina_us) >= 20:
                df = sina_us
                src = "新浪美股复权"

        if df.empty and use_true_mult:
            for cand in candidates:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_raw = pool.submit(self._fetch_tencent_kline, cand, years, "", True)
                    fut_hfq = pool.submit(self._fetch_tencent_kline, cand, years, "hfq", True)
                    raw_df = fut_raw.result()
                    hfq_df = fut_hfq.result()
                if len(raw_df) >= 20 and len(hfq_df) >= 20:
                    df = self._build_multiplicative_adjusted(raw_df, hfq_df)
                    src = "腾讯真等比复权"
                    break
                if len(raw_df) >= 20:
                    # ETFs / newly listed stocks without corporate actions: unadjusted == multiplicative adjusted
                    qfq_df = self._fetch_tencent_kline(cand, years, "qfq", False)
                    if len(qfq_df) >= 20 and float(qfq_df["low"].min()) > 0:
                        df = qfq_df
                        src = "腾讯前复权"
                    else:
                        df = raw_df
                        src = "腾讯不复权"
                    break

        if df.empty:
            for cand in candidates:
                df = self._fetch_tencent_kline(cand, years=years, adjust="qfq", strict_adjust=False)
                if len(df) >= 20:
                    src = "腾讯前复权"
                    break

        if len(df) < 20 and not meta.is_index:
            sina_adj = "hfq" if use_true_mult else "qfq"
            sina_df = self._fetch_sina_kline(meta, years=years, adjust=sina_adj)
            if len(sina_df) >= 10:
                df = sina_df
                if use_true_mult:
                    quotes = self.get_quotes([meta.tx_code], force=False)
                    if quotes and quotes[0].price > 0 and float(df.iloc[-1]["close"]) > 0:
                        scale = quotes[0].price / float(df.iloc[-1]["close"])
                        for col in ("open", "close", "high", "low"):
                            df[col] = (df[col].astype(float) * scale).round(4)
                    src = "新浪等比复权"
                else:
                    src = "新浪前复权"

        if not df.empty:
            # Strict positive-OHLC hygiene & exact timeframe cutoff!
            df = df[
                (df["open"] > 0)
                & (df["close"] > 0)
                & (df["high"] > 0)
                & (df["low"] > 0)
                & (df["date"].astype(str) >= cutoff)
            ].sort_values("date").reset_index(drop=True)

            if not df.empty:
                self.cache.set(cache_key, df.to_dict(orient="records"), ttl=6 * 3600.0)
                return df, src

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return pd.DataFrame(stale), "本地旧缓存"

        return pd.DataFrame(columns=["date", "open", "close", "high", "low", "volume"]), "未找到历史K线"

    def _fetch_tencent_kline(
        self,
        kline_code: str,
        years: int,
        adjust: str = "qfq",
        strict_adjust: bool = False,
    ) -> pd.DataFrame:
        all_rows: dict[str, list[Any]] = {}
        endpoints = (
            "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        )
        today = dt.date.today()
        cutoff = (today - dt.timedelta(days=int(years * 366))).isoformat()
        windows: list[tuple[str, str]] = []
        cursor_end = today
        chunks = max(1, min(5, math.ceil(years / 2.4)))
        for i in range(chunks):
            cursor_start = cursor_end - dt.timedelta(days=900)
            if i == 0:
                windows.append(("", ""))
            else:
                windows.append((cursor_start.isoformat(), cursor_end.isoformat()))
            cursor_end = cursor_start - dt.timedelta(days=1)

        day_key = f"{adjust}day" if adjust else "day"
        for base_url in endpoints:
            all_rows.clear()
            waf_hit = False
            for start_s, end_s in reversed(windows):
                adj_tok = adjust if adjust else ""
                # Tencent newfqkline strictly requires the 6th field (trailing comma for raw `day`)!
                if start_s and end_s:
                    param = f"{kline_code},day,{start_s},{end_s},800,{adj_tok}"
                else:
                    param = f"{kline_code},day,,,800,{adj_tok}"
                try:
                    resp = httpx.get(
                        f"{base_url}?param={param}",
                        headers={"User-Agent": self._headers["User-Agent"]},
                        timeout=self.timeout,
                    )
                    if resp.status_code != 200 or "waf.tencent.com" in resp.text[:200]:
                        waf_hit = True
                        break
                    data = resp.json().get("data", {})
                    node = data.get(kline_code) or (next(iter(data.values())) if isinstance(data, dict) and data else {})
                    if not isinstance(node, dict):
                        continue
                    if strict_adjust:
                        rows = node.get(day_key) or []
                    else:
                        rows = node.get(day_key) or node.get("qfqday") or node.get("day") or []
                    for row in rows:
                        if len(row) >= 6:
                            date_str = str(row[0])
                            if date_str < cutoff:
                                continue
                            all_rows[date_str] = [
                                date_str,
                                _safe_float(row[1]),
                                _safe_float(row[2]),
                                _safe_float(row[3]),
                                _safe_float(row[4]),
                                _safe_float(row[5]),
                            ]
                except Exception:
                    waf_hit = True
                    break
            if len(all_rows) >= 20 and not waf_hit:
                break

        if not all_rows:
            return pd.DataFrame()
        ordered = [all_rows[k] for k in sorted(all_rows.keys())]
        df = pd.DataFrame(ordered, columns=["date", "open", "close", "high", "low", "volume"])
        return df[(df["open"] > 0) & (df["close"] > 0) & (df["high"] > 0) & (df["low"] > 0)].reset_index(drop=True)

    def _fetch_sina_kline(self, meta: InstrumentMeta, years: int, adjust: str = "qfq") -> pd.DataFrame:
        try:
            ak = _import_akshare()
            cutoff = (dt.date.today() - dt.timedelta(days=int(years * 366))).isoformat()
            raw = None
            if meta.is_etf and hasattr(ak, "fund_etf_hist_sina"):
                raw = ak.fund_etf_hist_sina(symbol=meta.tx_code)
            elif meta.market in {"SH", "SZ", "BJ"}:
                fn = getattr(ak, "stock_zh_a_hist_sina", None) or getattr(ak, "stock_zh_a_daily", None)
                if fn is not None:
                    raw = fn(symbol=meta.tx_code, start_date=cutoff.replace("-", ""), adjust=adjust)
            elif meta.market == "HK":
                fn = getattr(ak, "stock_hk_hist_sina", None) or getattr(ak, "stock_hk_daily", None)
                if fn is not None:
                    raw = fn(symbol=meta.pure_code, adjust=adjust)
            elif meta.market == "US":
                fn = getattr(ak, "stock_us_hist_sina", None) or getattr(ak, "stock_us_daily", None)
                if fn is not None:
                    raw = fn(symbol=meta.pure_code, adjust=adjust)

            if raw is None or raw.empty:
                return pd.DataFrame()
            df = pd.DataFrame(
                {
                    "date": raw["date"].astype(str),
                    "open": raw["open"].astype(float),
                    "close": raw["close"].astype(float),
                    "high": raw["high"].astype(float),
                    "low": raw["low"].astype(float),
                    "volume": raw["volume"].astype(float),
                }
            )
            df = df[(df["open"] > 0) & (df["close"] > 0) & (df["date"] >= cutoff)].sort_values("date").reset_index(drop=True)
            return df
        except Exception:
            return pd.DataFrame()

    # ── 3. Sectors & Market Breadth ───────────────────────────────────────────
    def get_sectors(self, force: bool = False) -> tuple[list[SectorItem], int, int, str]:
        cache_key = "sectors:ths:v2"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                items = [SectorItem(**x) for x in cached["items"]]
                return items, cached["up"], cached["down"], cached["source"]

        try:
            with _THS_V8_LOCK:
                if not force:
                    cached, _ = self.cache.get(cache_key)
                    if cached:
                        items = [SectorItem(**x) for x in cached["items"]]
                        return items, cached["up"], cached["down"], cached["source"]
                ak = _import_akshare()
                df = ak.stock_board_industry_summary_ths()
            if df is not None and not df.empty:
                items: list[SectorItem] = []
                up_sum = 0
                down_sum = 0
                for _, row in df.iterrows():
                    up_c = int(_safe_float(row.get("上涨家数", 0)))
                    dn_c = int(_safe_float(row.get("下跌家数", 0)))
                    up_sum += up_c
                    down_sum += dn_c
                    items.append(
                        SectorItem(
                            name=str(row.get("板块", "")),
                            pct=_safe_float(row.get("涨跌幅", 0.0)),
                            net_inflow_yi=_safe_float(row.get("净流入", 0.0)),
                            up_count=up_c,
                            down_count=dn_c,
                            amount_yi=_safe_float(row.get("总成交额", 0.0)),
                            lead_stock=str(row.get("领涨股", "") or "").strip(),
                            lead_price=_safe_float(row.get("领涨股-最新价", 0.0)),
                            lead_pct=_safe_float(row.get("领涨股-涨跌幅", 0.0)),
                        )
                    )
                items.sort(key=lambda x: x.pct, reverse=True)
                self.cache.set(
                    cache_key,
                    {
                        "items": [x.__dict__ for x in items],
                        "up": up_sum,
                        "down": down_sum,
                        "source": "同花顺90行业",
                    },
                    ttl=180.0,
                )
                return items, up_sum, down_sum, "同花顺90行业"
        except Exception:
            pass

        etf_quotes = self.get_quotes([c for c, _ in SECTOR_ETFS], force=force)
        label_map = dict(SECTOR_ETFS)
        items = [
            SectorItem(
                name=label_map.get(q.tx_code, q.name),
                pct=q.pct,
                net_inflow_yi=0.0,  # Honest N/A: never substitute total turnover for net inflow!
                amount_yi=round(q.amount_wan / 10000.0, 2),
                code=q.code,
            )
            for q in etf_quotes
        ]
        items.sort(key=lambda x: x.pct, reverse=True)
        up_etf = sum(1 for x in items if x.pct > 0)
        dn_etf = sum(1 for x in items if x.pct < 0)
        return items, up_etf, dn_etf, "行业ETF快览(无主力净流入)"

    def get_sector_stocks(self, sector_name: str, limit: int = 8) -> dict[str, Any]:
        """Resolve real clickable A-share leaders & ETFs for any of the 90 THS sectors."""
        sec_name = sector_name.strip()
        if not sec_name:
            return {"sector": "", "summary": None, "stocks": []}
        cache_key = f"sector_stocks:v1:{sec_name}"
        cached, _ = self.cache.get(cache_key)
        if cached:
            return cached

        sectors, _, _, _ = self.get_sectors(force=False)
        matched_sec = next((s for s in sectors if s.name == sec_name), None)
        if matched_sec is None:
            matched_sec = next((s for s in sectors if sec_name in s.name or s.name in sec_name), None)

        candidates: list[tuple[str, str]] = []  # (tx_code, tag)
        seen: set[str] = set()

        def _add_tx(tx_code: str, tag: str) -> None:
            t = tx_code.lower().strip()
            if t and t not in seen:
                seen.add(t)
                candidates.append((t, tag))

        # 1. Authentic live THS top-gaining constituent (`领涨股`)
        if matched_sec and matched_sec.lead_stock:
            try:
                m_lead = self.resolve_symbol(matched_sec.lead_stock)
                _add_tx(m_lead.tx_code, "今日领涨")
            except Exception:
                pass
        if matched_sec and matched_sec.code:
            try:
                _add_tx(normalize_symbol(matched_sec.code).tx_code, "行业ETF")
            except Exception:
                pass

        # 2. Match mega-cap leaders & sector ETFs by overlapping keywords
        tokens = [sec_name]
        for tok in re.split(r"[及与和/、\s]+", sec_name):
            if len(tok) >= 2 and tok not in tokens:
                tokens.append(tok)
        if len(sec_name) >= 3:
            for stem in (sec_name[:2], sec_name[-2:]):
                if len(stem) == 2 and stem not in tokens:
                    tokens.append(stem)

        for tx_code, grp in MEGA_CAP_LEADERS:
            if any(t in grp or grp in t for t in tokens):
                _add_tx(tx_code, "板块权重")
        for tx_code, label in SECTOR_ETFS:
            if any(t in label or label in t for t in tokens):
                _add_tx(tx_code, "行业ETF")

        # 3. Query Tencent Smartbox using sector name & 2-char stems for real A-share ETFs / stocks
        for q_tok in tokens[:3]:
            if len(candidates) >= limit:
                break
            try:
                url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(q_tok)}&t=all"
                resp = httpx.get(url, headers={"User-Agent": self._headers["User-Agent"]}, timeout=min(self.timeout, 4.0))
                m = re.search(r'v_hint="([^"]+)"', resp.text)
                if not m or m.group(1) == "N":
                    continue
                for item in m.group(1).split("^"):
                    parts = item.split("~")
                    if len(parts) < 4:
                        continue
                    mkt, code, name = parts[0].lower(), parts[1], parts[2]
                    if mkt in {"sh", "sz", "bj"} and len(code) == 6 and code.isdigit():
                        tag = "行业ETF" if "ETF" in name.upper() else "相关标的"
                        _add_tx(f"{mkt}{code}", tag)
                    if len(candidates) >= limit:
                        break
            except Exception:
                continue

        req_codes = [tx for tx, _ in candidates[:limit]]
        tag_map = dict(candidates[:limit])
        quotes = self.get_quotes(req_codes, force=False) if req_codes else []
        by_tx = {q.tx_code.lower(): q for q in quotes}

        stocks: list[dict[str, Any]] = []
        for tx in req_codes:
            q = by_tx.get(tx)
            if q and q.price > 0:
                stocks.append(
                    {
                        "code": q.code,
                        "tx_code": q.tx_code,
                        "name": q.name,
                        "price": q.price,
                        "pct": q.pct,
                        "amount_yi": round(q.amount_wan / 10000.0, 2),
                        "tag": tag_map.get(tx, "相关标的"),
                    }
                )

        res = {
            "sector": matched_sec.name if matched_sec else sec_name,
            "summary": matched_sec.__dict__ if matched_sec else None,
            "stocks": stocks,
        }
        self.cache.set(cache_key, res, ttl=180.0)
        return res

    # ── 4. Market Overview Bundle ─────────────────────────────────────────────
    def get_market_snapshot(self, force: bool = False) -> MarketSnapshot:
        mega_codes = [c for c, _ in MEGA_CAP_LEADERS]
        all_codes = list(dict.fromkeys([c for c, _ in CORE_INDICES] + FLAGSHIP_WATCHLIST + mega_codes))
        quotes = self.get_quotes(all_codes, force=force)
        q_map = {q.tx_code: q for q in quotes}

        indices = []
        for code, alias in CORE_INDICES:
            if code in q_map:
                q = q_map[code]
                if not q.name:
                    q.name = alias
                indices.append(q)

        watchlist = [q_map[c] for c in FLAGSHIP_WATCHLIST if c in q_map]
        megacaps = [q_map[c] for c in mega_codes if c in q_map]
        megacap_groups = {c: grp for c, grp in MEGA_CAP_LEADERS}
        sectors, up_total, down_total, sec_src = self.get_sectors(force=force)
        tz_bj = dt.timezone(dt.timedelta(hours=8))
        now_s = dt.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S")
        return MarketSnapshot(
            indices=indices,
            watchlist=watchlist,
            sectors=sectors,
            up_total=up_total,
            down_total=down_total,
            updated_at=now_s,
            source=f"{indices[0].source if indices else '离线'} + {sec_src}",
            megacaps=megacaps,
            megacap_groups=megacap_groups,
        )

    # ── 5. Company Profile (DES · CNInfo Official 26 Fields) ──────────────────
    def get_company_profile(self, symbol: str, force: bool = False) -> CompanyProfile:
        meta = self.resolve_symbol(symbol)
        if meta.market not in {"SH", "SZ", "BJ"} or meta.is_etf or meta.is_index:
            return CompanyProfile(
                code=meta.pure_code,
                name=meta.display_name or meta.pure_code,
                en_name="--",
                industry="ETF / 指数 / 海外标的",
                market=meta.market,
                list_date="--",
                reg_capital="--",
                indices="--",
                website="--",
                main_business="当前标的为 ETF、指数或海外标的，巨潮 A 股上市公司档案仅覆盖沪深京上市公司。",
                intro="请输入任意 A 股代码或中文名（如 `600519 DES` / `药明康德 DES` / `300750 DES`）查看完整公司基本面档案。",
                source="仅支持A股个股",
            )

        cache_key = f"des:{meta.pure_code}"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return CompanyProfile(**cached)

        try:
            ak = _import_akshare()
            df = ak.stock_profile_cninfo(symbol=meta.pure_code)
            if df is not None and not df.empty:
                r = df.iloc[0]
                prof = CompanyProfile(
                    code=meta.pure_code,
                    name=str(r.get("A股简称") or r.get("公司名称") or meta.pure_code),
                    en_name=str(r.get("英文名称") or "--"),
                    industry=str(r.get("所属行业") or "--"),
                    market=str(r.get("所属市场") or meta.market),
                    list_date=str(r.get("上市日期") or "--"),
                    reg_capital=str(r.get("注册资金") or "--"),
                    indices=str(r.get("入选指数") or "--"),
                    website=str(r.get("官方网站") or "--"),
                    main_business=str(r.get("主营业务") or "--"),
                    intro=str(r.get("机构简介") or "--"),
                    source="巨潮官方档案",
                )
                self.cache.set(cache_key, prof.__dict__, ttl=7 * 24 * 3600.0)
                return prof
        except Exception:
            pass

        return CompanyProfile(
            code=meta.pure_code,
            name=meta.display_name or meta.pure_code,
            en_name="--",
            industry="暂未获取",
            market=meta.market,
            list_date="--",
            reg_capital="--",
            indices="--",
            website="--",
            main_business="暂未能从巨潮资讯拉取该公司档案（部分北交所或新股可能滞后）。",
            intro="可切换至 GP K线、BT 回测或 CN 个股新闻面板继续研究。",
            source="暂缺",
        )

    # ── 6. Stock-Specific Breaking News (CN) ──────────────────────────────────
    def get_stock_news(self, symbol: str, limit: int = 12, force: bool = False) -> tuple[list[dict[str, str]], str]:
        meta = self.resolve_symbol(symbol)
        cache_key = f"cn_news:{meta.pure_code}"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return cached[:limit], "本地缓存"

        if meta.market in {"SH", "SZ", "BJ"}:
            try:
                ak = _import_akshare()
                df = ak.stock_news_em(symbol=meta.pure_code)
                if df is not None and not df.empty:
                    rows: list[dict[str, str]] = []
                    for _, r in df.head(max(limit, 15)).iterrows():
                        rows.append(
                            {
                                "time": str(r.get("发布时间", ""))[:16],
                                "source": str(r.get("文章来源", "财经资讯")),
                                "title": str(r.get("新闻标题", "")).strip(),
                                "content": str(r.get("新闻内容", "")).strip()[:220],
                            }
                        )
                    self.cache.set(cache_key, rows, ttl=300.0)
                    return rows[:limit], "个股专属快讯"
            except Exception:
                pass

        # Fallback: show recent CLS flash news tagged appropriately
        cls_rows, _ = self.get_cls_news(limit=limit, force=False)
        out = [
            {
                "time": f"{x['date']} {x['time']}",
                "source": "财联社全市场",
                "title": x["title"],
                "content": x["content"][:220],
            }
            for x in cls_rows
        ]
        return out, "全市场电报(无个股流)"

    # ── 7. China Macro & CN-US Yield Spread (ECO · Zero API Key!) ─────────────
    def get_macro_snapshot(self, force: bool = False) -> MacroSnapshot:
        cache_key = "macro:china:v1"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return MacroSnapshot(**cached)

        ak = _import_akshare()

        def _fetch_cpi() -> list[dict[str, Any]]:
            df = ak.macro_china_cpi()
            rows = []
            for _, r in df.head(8).iterrows():
                rows.append(
                    {
                        "period": str(r.get("月份", "")),
                        "yoy": _safe_float(r.get("全国-同比增长")),
                        "mom": _safe_float(r.get("全国-环比增长")),
                    }
                )
            return rows

        def _fetch_pmi() -> list[dict[str, Any]]:
            df = ak.macro_china_pmi()
            rows = []
            for _, r in df.head(8).iterrows():
                rows.append(
                    {
                        "period": str(r.get("月份", "")),
                        "mfg": _safe_float(r.get("制造业-指数")),
                        "non_mfg": _safe_float(r.get("非制造业-指数")),
                    }
                )
            return rows

        def _fetch_gdp() -> list[dict[str, Any]]:
            df = ak.macro_china_gdp()
            rows = []
            for _, r in df.head(6).iterrows():
                rows.append(
                    {
                        "period": str(r.get("季度", "")),
                        "gdp_yi": _safe_float(r.get("国内生产总值-绝对值")),
                        "yoy": _safe_float(r.get("国内生产总值-同比增长")),
                    }
                )
            return rows

        def _fetch_lpr() -> list[dict[str, Any]]:
            df = ak.interest_rate_lpr_em()
            rows = []
            for _, r in df.tail(6).iloc[::-1].iterrows():
                rows.append(
                    {
                        "date": str(r.get("日期", "")),
                        "lpr1y": _safe_float(r.get("1年期LPR")),
                        "lpr5y": _safe_float(r.get("5年期以上LPR")),
                    }
                )
            return rows

        def _fetch_bond() -> list[dict[str, Any]]:
            start_s = (dt.date.today() - dt.timedelta(days=365)).strftime("%Y%m%d")
            df = ak.bond_zh_us_yield_em(start_date=start_s)
            rows = []
            for _, r in df.iterrows():
                cn10 = _opt_float(r.get("中国国债收益率10年"))
                us10 = _opt_float(r.get("美国国债收益率10年"))
                if cn10 is None or us10 is None:
                    continue
                rows.append(
                    {
                        "date": str(r.get("日期", "")),
                        "cn2": _safe_float(r.get("中国国债收益率2年")),
                        "cn10": cn10,
                        "cn30": _safe_float(r.get("中国国债收益率30年")),
                        "us2": _safe_float(r.get("美国国债收益率2年")),
                        "us10": us10,
                        "us30": _safe_float(r.get("美国国债收益率30年")),
                        "spread_bp": round((cn10 - us10) * 100.0, 1),
                    }
                )
            return rows[-90:]

        results: dict[str, list[dict[str, Any]]] = {
            "cpi": [], "pmi": [], "gdp": [], "lpr": [], "bond": []
        }
        tasks = {
            "cpi": _fetch_cpi,
            "pmi": _fetch_pmi,
            "gdp": _fetch_gdp,
            "lpr": _fetch_lpr,
            "bond": _fetch_bond,
        }
        pool = ThreadPoolExecutor(max_workers=5)
        try:
            futs = {k: pool.submit(fn) for k, fn in tasks.items()}
            for k, fut in futs.items():
                try:
                    results[k] = fut.result(timeout=9.0 if k != "lpr" else 11.0)
                except Exception:
                    results[k] = []
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        tz_bj = dt.timezone(dt.timedelta(hours=8))
        snap = MacroSnapshot(
            cpi_rows=results["cpi"],
            pmi_rows=results["pmi"],
            gdp_rows=results["gdp"],
            lpr_rows=results["lpr"],
            bond_rows=results["bond"],
            updated_at=dt.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M"),
            source="统计局/央行/中美国债公开数据",
        )
        if any(results.values()):
            self.cache.set(cache_key, snap.__dict__, ttl=6 * 3600.0)
        return snap

    # ── 8. CLS Live Flash News ────────────────────────────────────────────────
    def get_cls_news(self, limit: int = 20, force: bool = False) -> tuple[list[dict[str, str]], str]:
        cache_key = "news:cls:v1"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return cached[:limit], "本地缓存"

        try:
            ak = _import_akshare()
            fn = getattr(ak, "stock_news_global_cls", None) or getattr(ak, "stock_info_global_cls", None)
            if fn is not None:
                df = fn()
                if df is not None and not df.empty:
                    rows: list[dict[str, str]] = []
                    for _, r in df.head(max(limit, 25)).iterrows():
                        rows.append(
                            {
                                "date": str(r.get("发布日期", "")),
                                "time": str(r.get("发布时间", ""))[:8],
                                "title": str(r.get("标题", "") or "").strip(),
                                "content": str(r.get("内容", "") or "").strip(),
                            }
                        )
                    self.cache.set(cache_key, rows, ttl=120.0)
                    return rows[:limit], "财联社电报"
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return stale[:limit], "本地旧缓存"
        return [], "暂缺"

    # ── 9. Dragon-Tiger Board (LHB) ───────────────────────────────────────────
    def get_lhb(self, limit: int = 25, force: bool = False) -> tuple[list[dict[str, Any]], str]:
        cache_key = "lhb:em:v2"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return cached[:limit], "本地缓存"

        try:
            ak = _import_akshare()
            end_d = dt.date.today()
            start_d = end_d - dt.timedelta(days=10)
            df = ak.stock_lhb_detail_em(
                start_date=start_d.strftime("%Y%m%d"),
                end_date=end_d.strftime("%Y%m%d"),
            )
            if df is not None and not df.empty:
                df = df.sort_values(by=["上榜日", "龙虎榜净买额"], ascending=[False, False])
                seen: set[tuple[str, str]] = set()
                rows: list[dict[str, Any]] = []
                for _, r in df.iterrows():
                    key = (str(r.get("代码", "")), str(r.get("上榜日", "")))
                    if key in seen:
                        continue
                    seen.add(key)
                    raw_reason = str(r.get("上榜原因", "") or "").strip()
                    if not raw_reason:
                        # Strip any predictive win-rate phrases from Eastmoney 解读 to stay strictly compliant
                        fallback_desc = str(r.get("解读", "") or "").strip()
                        raw_reason = re.sub(r"[，,\s]*成功率[0-9.]+%?", "", fallback_desc).strip() or "交易所龙虎榜异动"
                    rows.append(
                        {
                            "date": str(r.get("上榜日", "")),
                            "code": str(r.get("代码", "")),
                            "name": str(r.get("名称", "")),
                            "close": _safe_float(r.get("收盘价", 0.0)),
                            "pct": _safe_float(r.get("涨跌幅", 0.0)),
                            "net_buy_wan": round(_safe_float(r.get("龙虎榜净买额", 0.0)) / 1e4, 1),
                            "reason": raw_reason,
                        }
                    )
                    if len(rows) >= 40:
                        break
                self.cache.set(cache_key, rows, ttl=1800.0)
                return rows[:limit], "公开龙虎榜"
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return stale[:limit], "本地旧缓存"
        return [], "暂无数据"

    # ── 10. Financial Abstract (80 Quarterly Indicators) ──────────────────────
    def get_financial_abstract(self, symbol: str, force: bool = False) -> tuple[pd.DataFrame, str]:
        meta = self.resolve_symbol(symbol)
        if meta.market not in {"SH", "SZ", "BJ"} or meta.is_etf or meta.is_index:
            return pd.DataFrame(), "仅支持A股上市公司"

        cache_key = f"fin:{meta.pure_code}"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return pd.DataFrame(cached), "本地缓存"

        try:
            ak = _import_akshare()
            df = ak.stock_financial_abstract(symbol=meta.pure_code)
            if df is not None and not df.empty:
                date_cols = [c for c in df.columns if re.fullmatch(r"\d{8}", str(c))][:8]
                keep_cols = [c for c in ["选项", "指标"] if c in df.columns] + date_cols
                slim = df[keep_cols].copy()
                records = slim.where(pd.notnull(slim), None).to_dict(orient="records")
                self.cache.set(cache_key, records, ttl=24 * 3600.0)
                return slim, "新浪/公开财报"
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return pd.DataFrame(stale), "本地旧缓存"
        return pd.DataFrame(), "暂缺公开财报(部分北交所/新股未覆盖)"
