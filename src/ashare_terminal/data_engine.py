"""Multi-source zero-key A-Share / HK / US market data engine with SQLite caching and graceful fallbacks."""

from __future__ import annotations

import datetime as dt
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

# Silence tqdm progress bars inside Textual TUI (prevents stderr crashes in worker threads)
os.environ.setdefault("TQDM_DISABLE", "1")

import httpx
import pandas as pd

from .cache import LocalCache


def _import_akshare() -> Any:
    """Import akshare with tqdm cleanly replaced by a zero-lock no-op wrapper.

    Prevents tqdm from creating multiprocessing.RLock() / writing to stderr
    inside Textual's async TUI or headless test runners.
    """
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

# Common Chinese/English quick aliases so users can type "茅台 GP" or "沪深300 BT"
SYMBOL_ALIASES: dict[str, str] = {
    "上证": "sh000001",
    "上证指数": "sh000001",
    "大盘": "sh000001",
    "深证": "sz399001",
    "创业板": "sz399006",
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
    "腾讯": "r_hk00700",
    "阿里": "r_hk09988",
    "美团": "r_hk03690",
    "小米": "r_hk01810",
    "恒生科技": "r_hkHSTECH",
    "恒指": "r_hkHSI",
    "英伟达": "usNVDA",
    "苹果": "usAAPL",
    "特斯拉": "usTSLA",
    "微软": "usMSFT",
    "纳指": "usIXIC",
    "标普": "usINX",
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
    "sh510300",  # 沪深300ETF
    "sh510500",  # 中证500ETF
    "sz159915",  # 创业板ETF
    "sh588000",  # 科创50ETF
    "sh510880",  # 红利ETF
    "sh600519",  # 贵州茅台
    "sz300750",  # 宁德时代
    "sz002594",  # 比亚迪
    "sh688981",  # 中芯国际
    "sh601318",  # 中国平安
    "r_hk00700",  # 腾讯控股
    "usNVDA",    # 英伟达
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
    tx_code: str          # e.g. sh510300, sz300750, r_hk00700, usNVDA
    pure_code: str        # e.g. 510300, 300750, 00700, NVDA
    market: str           # SH / SZ / BJ / HK / US
    is_etf: bool
    is_index: bool
    limit_pct: float      # 0.10, 0.20, 0.30, or 0.0 (no daily limit)
    stamp_tax_rate: float # 0.0005 for A-share stocks on sell, 0.0 for ETFs/HK/US
    t_plus_one: bool      # True for A-share stocks/most A-share ETFs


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
    amount_wan: float     # 万元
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


def normalize_symbol(raw: str) -> InstrumentMeta:
    """Normalize user input (6-digit A-share, Chinese alias, HK, or US ticker) into Tencent code + A-share rules."""
    cleaned = raw.strip()
    if not cleaned:
        cleaned = "510300"

    if cleaned in SYMBOL_ALIASES:
        cleaned = SYMBOL_ALIASES[cleaned]
    elif cleaned.upper() in SYMBOL_ALIASES:
        cleaned = SYMBOL_ALIASES[cleaned.upper()]

    # Already Tencent prefixed
    low = cleaned.lower()
    if low.startswith(("sh", "sz", "bj")) and len(cleaned) == 8 and cleaned[2:].isdigit():
        market = cleaned[:2].upper()
        code = cleaned[2:]
        return _build_ashare_meta(raw, market, code)

    if low.startswith("r_hk") or low.startswith("hk"):
        pure = cleaned[4:] if low.startswith("r_hk") else cleaned[2:]
        pure = pure.upper()
        tx = f"r_hk{pure}"
        return InstrumentMeta(
            raw_input=raw,
            tx_code=tx,
            pure_code=pure,
            market="HK",
            is_etf=False,
            is_index=not pure.isdigit(),
            limit_pct=0.0,
            stamp_tax_rate=0.001,
            t_plus_one=False,
        )

    if low.startswith("us"):
        pure = cleaned[2:].upper()
        return InstrumentMeta(
            raw_input=raw,
            tx_code=f"us{pure}",
            pure_code=pure,
            market="US",
            is_etf=False,
            is_index=pure in {"IXIC", "DJI", "INX", "NDX"},
            limit_pct=0.0,
            stamp_tax_rate=0.0,
            t_plus_one=False,
        )

    # Pure 6-digit A-share / ETF / Index
    if re.fullmatch(r"\d{6}", cleaned):
        code = cleaned
        if code.startswith(("6", "5", "9")):
            market = "SH"
        elif code.startswith(("0", "1", "2", "3")):
            market = "SZ"
        else:
            market = "BJ"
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

    # Alphabetic ticker -> US stock
    ticker = re.sub(r"[^A-Za-z0-9.\-]", "", cleaned).upper() or "NVDA"
    return InstrumentMeta(
        raw_input=raw,
        tx_code=f"us{ticker}",
        pure_code=ticker,
        market="US",
        is_etf=False,
        is_index=ticker in {"IXIC", "DJI", "INX", "NDX"},
        limit_pct=0.0,
        stamp_tax_rate=0.0,
        t_plus_one=False,
    )


def _build_ashare_meta(raw: str, market: str, code: str) -> InstrumentMeta:
    is_etf = (
        (market == "SH" and code.startswith(("51", "56", "58")))
        or (market == "SZ" and code.startswith(("15", "16")))
    )
    is_index = (
        (market == "SH" and code.startswith("000"))
        or (market == "SZ" and code.startswith("399"))
    )
    if market == "BJ":
        limit_pct = 0.30
    elif code.startswith(("300", "301", "688", "689", "588")):
        limit_pct = 0.20
    else:
        limit_pct = 0.10

    # 2023.08 起 A 股卖出印花税减半为千分之 0.5 (0.0005)；场内 ETF 免征印花税！
    stamp_tax = 0.0 if (is_etf or is_index) else 0.0005
    return InstrumentMeta(
        raw_input=raw,
        tx_code=f"{market.lower()}{code}",
        pure_code=code,
        market=market,
        is_etf=is_etf,
        is_index=is_index,
        limit_pct=limit_pct,
        stamp_tax_rate=stamp_tax,
        t_plus_one=True,
    )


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
    """Return Beijing time A-share trading session status."""
    tz_bj = dt.timezone(dt.timedelta(hours=8))
    now_bj = (now or dt.datetime.now(tz_bj)).astimezone(tz_bj)
    wd = now_bj.weekday()
    hhmm = now_bj.hour * 100 + now_bj.minute
    if wd >= 5:
        return "休市(周末)", False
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
    """Fast, resilient market data facade with SQLite TTL caching and graceful degradation."""

    def __init__(self, cache: LocalCache | None = None, timeout: float = 8.0) -> None:
        self.cache = cache or LocalCache()
        self.timeout = timeout
        self._headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Referer": "https://gu.qq.com/",
        }

    # ── 1. Realtime Quotes (Tencent Finance · ~300ms) ─────────────────────────
    def get_quotes(self, tx_codes: list[str], force: bool = False) -> list[Quote]:
        unique_codes = list(dict.fromkeys(tx_codes))
        cache_key = "quotes:" + ",".join(unique_codes)
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                return [Quote(**item) for item in cached]

        try:
            url = f"https://qt.gtimg.cn/q={','.join(unique_codes)}"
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
        return self._fallback_quotes(unique_codes)

    def get_quote(self, symbol: str, force: bool = False) -> Quote:
        meta = normalize_symbol(symbol)
        quotes = self.get_quotes([meta.tx_code], force=force)
        if quotes:
            return quotes[0]
        return Quote(
            tx_code=meta.tx_code,
            code=meta.pure_code,
            name=meta.pure_code,
            price=0.0,
            prev_close=0.0,
            open_price=0.0,
            high=0.0,
            low=0.0,
            change=0.0,
            pct=0.0,
            volume=0.0,
            amount_wan=0.0,
            turnover=0.0,
            source="离线占位",
        )

    def _parse_tencent_quotes(self, raw_text: str, requested: list[str]) -> list[Quote]:
        quotes: list[Quote] = []
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        for idx, line in enumerate(lines):
            match = re.match(r'^v_([^=]+)="([^"]*)";?$', line)
            if not match:
                continue
            tx_code = match.group(1)
            body = match.group(2)
            parts = body.split("~")
            if len(parts) < 35:
                continue
            name = parts[1].strip()
            code = parts[2].strip()
            price = _safe_float(parts[3])
            prev_close = _safe_float(parts[4])
            open_price = _safe_float(parts[5])
            change = _safe_float(parts[31], price - prev_close)
            pct = _safe_float(parts[32], ((price - prev_close) / prev_close * 100.0) if prev_close else 0.0)
            high = _safe_float(parts[33], price)
            low = _safe_float(parts[34], price)
            vol = _safe_float(parts[36] if len(parts) > 36 else 0.0)
            raw_amt = _safe_float(parts[37] if len(parts) > 37 else 0.0)
            # Use requested tx_code if casing differs
            if idx < len(requested):
                tx_code = requested[idx]
            # Tencent [37] is in 万元 for A-shares, but raw currency (HKD/USD) for HK/US!
            if tx_code.startswith(("r_hk", "hk", "us")):
                amt_wan = raw_amt / 10000.0
            else:
                amt_wan = raw_amt
            turnover = _safe_float(parts[38] if len(parts) > 38 else 0.0)
            pe_ttm = _opt_float(parts[53] if len(parts) > 53 else None) or _opt_float(
                parts[39] if len(parts) > 39 else None
            )
            pb = _opt_float(parts[46] if len(parts) > 46 else None)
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

    # ── 2. Multi-Year Daily K-Lines (Tencent fqkline · ~350-700ms) ───────────
    def get_kline(self, symbol: str, years: int = 5, force: bool = False) -> tuple[pd.DataFrame, str]:
        """Fetch forward-adjusted (qfq) daily OHLCV DataFrame."""
        meta = normalize_symbol(symbol)
        tx = meta.tx_code
        # Tencent fqkline uses hk00700 (without r_) for HK stocks
        kline_code = tx[2:] if tx.startswith("r_hk") else tx
        cache_key = f"kline:{kline_code}:{years}y"

        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                df = pd.DataFrame(cached)
                if not df.empty:
                    return df, "本地缓存"

        all_rows: dict[str, list[Any]] = {}
        try:
            today = dt.date.today()
            windows: list[tuple[str, str]] = []
            # Fetch in ~2.5-year chunks because Tencent caps a single response around 640 bars
            cursor_end = today
            chunks = max(1, math.ceil(years / 2.5))
            for i in range(chunks):
                cursor_start = cursor_end - dt.timedelta(days=920)
                if i == 0:
                    windows.append(("", ""))
                else:
                    windows.append((cursor_start.isoformat(), cursor_end.isoformat()))
                cursor_end = cursor_start - dt.timedelta(days=1)

            for start_s, end_s in reversed(windows):
                if start_s and end_s:
                    param = f"{kline_code},day,{start_s},{end_s},800,qfq"
                else:
                    param = f"{kline_code},day,,,800,qfq"
                url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={param}"
                resp = httpx.get(url, headers=self._headers, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json().get("data", {})
                node = data.get(kline_code) or (next(iter(data.values())) if data else {})
                rows = node.get("qfqday") or node.get("day") or []
                for row in rows:
                    if len(row) >= 6:
                        date_str = str(row[0])
                        all_rows[date_str] = [
                            date_str,
                            _safe_float(row[1]),  # open
                            _safe_float(row[2]),  # close
                            _safe_float(row[3]),  # high
                            _safe_float(row[4]),  # low
                            _safe_float(row[5]),  # volume
                        ]
        except Exception:
            pass

        if all_rows:
            ordered = [all_rows[k] for k in sorted(all_rows.keys())]
            df = pd.DataFrame(ordered, columns=["date", "open", "close", "high", "low", "volume"])
            df = df[df["close"] > 0].reset_index(drop=True)
            self.cache.set(cache_key, df.to_dict(orient="records"), ttl=6 * 3600.0)
            return df, "腾讯前复权"

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return pd.DataFrame(stale), "本地旧缓存"
        return self._fallback_kline(), "离线演示快照"

    # ── 3. Sectors & Market Breadth (THS AKShare + Tencent Sector ETF fallback) ─
    def get_sectors(self, force: bool = False) -> tuple[list[SectorItem], int, int, str]:
        cache_key = "sectors:ths:v1"
        if not force:
            cached, _ = self.cache.get(cache_key)
            if cached:
                items = [SectorItem(**x) for x in cached["items"]]
                return items, cached["up"], cached["down"], cached["source"]

        try:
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

        # Ultra-fast fallback via Tencent 12 flagship sector ETFs (~300ms)
        etf_quotes = self.get_quotes([c for c, _ in SECTOR_ETFS], force=force)
        label_map = dict(SECTOR_ETFS)
        items = [
            SectorItem(
                name=label_map.get(q.tx_code, q.name),
                pct=q.pct,
                net_inflow_yi=round(q.amount_wan / 10000.0, 2),
                amount_yi=round(q.amount_wan / 10000.0, 2),
                code=q.code,
            )
            for q in etf_quotes
        ]
        items.sort(key=lambda x: x.pct, reverse=True)
        return items, 0, 0, "行业ETF快览"

    # ── 4. Market Overview Bundle ─────────────────────────────────────────────
    def get_market_snapshot(self, force: bool = False) -> MarketSnapshot:
        all_codes = [c for c, _ in CORE_INDICES] + FLAGSHIP_WATCHLIST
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
        )

    # ── 5. CLS Live Flash News (AKShare · ~420ms) ─────────────────────────────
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
                        t_str = str(r.get("发布时间", ""))
                        d_str = str(r.get("发布日期", ""))
                        title = str(r.get("标题", "") or "").strip()
                        content = str(r.get("内容", "") or "").strip()
                        rows.append(
                            {
                                "date": d_str,
                                "time": t_str[:8],
                                "title": title,
                                "content": content,
                            }
                        )
                    self.cache.set(cache_key, rows, ttl=120.0)
                    return rows[:limit], "财联社电报"
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return stale[:limit], "本地旧缓存"
        return [
            {
                "date": dt.date.today().isoformat(),
                "time": "--:--",
                "title": "离线模式",
                "content": "未能连接财联社公开快讯接口，请检查网络后按 R 刷新。",
            }
        ], "离线占位"

    # ── 6. Dragon-Tiger Board (AKShare LHB) ───────────────────────────────────
    def get_lhb(self, limit: int = 25, force: bool = False) -> tuple[list[dict[str, Any]], str]:
        cache_key = "lhb:em:v1"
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
                    rows.append(
                        {
                            "date": str(r.get("上榜日", "")),
                            "code": str(r.get("代码", "")),
                            "name": str(r.get("名称", "")),
                            "close": _safe_float(r.get("收盘价", 0.0)),
                            "pct": _safe_float(r.get("涨跌幅", 0.0)),
                            "net_buy_wan": round(_safe_float(r.get("龙虎榜净买额", 0.0)) / 1e4, 1),
                            "reason": str(r.get("解读", "") or r.get("上榜原因", "")),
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

    # ── 7. Financial Abstract (AKShare 80-Indicator Quarterly Data) ───────────
    def get_financial_abstract(self, symbol: str, force: bool = False) -> tuple[pd.DataFrame, str]:
        meta = normalize_symbol(symbol)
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
                # Keep latest 8 reporting periods to keep cache lightweight
                date_cols = [c for c in df.columns if re.fullmatch(r"\d{8}", str(c))][:8]
                keep_cols = [c for c in ["选项", "指标"] if c in df.columns] + date_cols
                slim = df[keep_cols].copy()
                # Convert NaN to None for clean JSON serialization
                records = slim.where(pd.notnull(slim), None).to_dict(orient="records")
                self.cache.set(cache_key, records, ttl=24 * 3600.0)
                return slim, "新浪/公开财报"
        except Exception:
            pass

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale:
            return pd.DataFrame(stale), "本地旧缓存"
        return pd.DataFrame(), "获取失败"

    # ── Fallbacks (only used when offline AND cache is empty) ─────────────────
    def _fallback_quotes(self, tx_codes: list[str]) -> list[Quote]:
        samples = {
            "sh000001": ("000001", "上证指数", 3629.10, -0.65),
            "sz399001": ("399001", "深证成指", 10684.36, -1.03),
            "sz399006": ("399006", "创业板指", 2316.96, -0.96),
            "sh000688": ("000688", "科创50", 1347.97, -2.82),
            "sh000300": ("000300", "沪深300", 3989.75, -0.68),
            "sh510300": ("510300", "沪深300ETF", 4.067, -0.64),
            "sh600519": ("600519", "贵州茅台", 1542.00, 1.08),
        }
        out: list[Quote] = []
        for code in tx_codes:
            if code in samples:
                c, name, price, pct = samples[code]
                prev = round(price / (1 + pct / 100.0), 3)
                out.append(
                    Quote(
                        tx_code=code,
                        code=c,
                        name=name,
                        price=price,
                        prev_close=prev,
                        open_price=prev,
                        high=round(price * 1.01, 3),
                        low=round(price * 0.99, 3),
                        change=round(price - prev, 3),
                        pct=pct,
                        volume=0.0,
                        amount_wan=0.0,
                        turnover=0.0,
                        source="离线快照",
                    )
                )
        return out

    def _fallback_kline(self) -> pd.DataFrame:
        # Deterministic realistic synthetic sample ONLY if offline with cold cache
        dates = pd.bdate_range(end=dt.date.today(), periods=300)
        price = 3.80
        rows = []
        for i, d in enumerate(dates):
            drift = 0.0005 + 0.014 * math.sin(i / 14.0) + 0.008 * math.cos(i / 5.0)
            o = round(price, 3)
            c = round(max(1.0, o * (1 + drift)), 3)
            h = round(max(o, c) * 1.009, 3)
            l = round(min(o, c) * 0.991, 3)
            rows.append([d.strftime("%Y-%m-%d"), o, c, h, l, 1_000_000.0])
            price = c
        return pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
