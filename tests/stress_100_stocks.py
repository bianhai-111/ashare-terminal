"""100-Stock Real-World Multi-Mode Adversarial Stress Test for AShare Terminal.

Simulates real users querying 100 diverse securities across 8 categories using
mixed input methods (6-digit codes, Chinese names, Pinyin initials, HK/US tickers,
uppercase/lowercase, spaces) and exercises Quote + Exchange Limit Calibration +
K-line (hfq_ratio) + All 4 Backtest Strategies + 8-Dim Financial Audit + DES/CN sampling.
"""

from __future__ import annotations

import json
import math
import tempfile
import time
from collections import Counter
from pathlib import Path

from ashare_terminal.backtest import run_ashare_backtest
from ashare_terminal.cache import LocalCache
from ashare_terminal.data_engine import MarketDataEngine, SymbolNotFoundError
from ashare_terminal.fin_audit import audit_financials

# 100 distinct real-world securities covering 8 categories + diverse input methods!
UNIVERSE_100: list[tuple[str, str, str]] = [
    # 1. 沪市主板蓝筹与高分红 (15) — mix of Chinese names, Pinyin, and codes
    ("贵州茅台", "SH_MAIN", "cn_name"),
    ("工商银行", "SH_MAIN", "cn_name"),
    ("中国银行", "SH_MAIN", "cn_name"),
    ("601288", "SH_MAIN", "code"),       # 农业银行
    ("601939", "SH_MAIN", "code"),       # 建设银行
    ("招商银行", "SH_MAIN", "cn_name"),
    ("中国平安", "SH_MAIN", "cn_name"),
    ("600900", "SH_MAIN", "code"),       # 长江电力
    ("中国神华", "SH_MAIN", "cn_name"),
    ("601857", "SH_MAIN", "code"),       # 中国石油
    ("600938", "SH_MAIN", "code"),       # 中国海油
    ("600941", "SH_MAIN", "code"),       # 中国移动
    ("紫金矿业", "SH_MAIN", "cn_name"),
    ("600887", "SH_MAIN", "code"),       # 伊利股份
    ("ymkd", "SH_MAIN", "pinyin"),       # 药明康德 603259

    # 2. 深市主板制造/消费/科技 (15)
    ("五粮液", "SZ_MAIN", "cn_name"),
    ("美的集团", "SZ_MAIN", "cn_name"),
    ("000651", "SZ_MAIN", "code"),       # 格力电器
    ("比亚迪", "SZ_MAIN", "cn_name"),
    ("000001", "SZ_MAIN", "code"),       # 平安银行
    ("万科A", "SZ_MAIN", "cn_name"),
    ("002352", "SZ_MAIN", "code"),       # 顺丰控股
    ("立讯精密", "SZ_MAIN", "cn_name"),
    ("002415", "SZ_MAIN", "code"),       # 海康威视
    ("牧原股份", "SZ_MAIN", "cn_name"),
    ("000725", "SZ_MAIN", "code"),       # 京东方A
    ("科大讯飞", "SZ_MAIN", "cn_name"),
    ("000063", "SZ_MAIN", "code"),       # 中兴通讯
    ("000977", "SZ_MAIN", "code"),       # 浪潮信息
    ("002371", "SZ_MAIN", "code"),       # 北方华创

    # 3. 创业板 ±20% (15)
    ("宁德时代", "CHINEXT", "cn_name"),
    ("东方财富", "CHINEXT", "cn_name"),
    ("300760", "CHINEXT", "code"),       # 迈瑞医疗
    ("阳光电源", "CHINEXT", "cn_name"),
    ("300308", "CHINEXT", "code"),       # 中际旭创
    ("300502", "CHINEXT", "code"),       # 新易盛
    ("300124", "CHINEXT", "code"),       # 汇川技术
    ("300498", "CHINEXT", "code"),       # 温氏股份
    ("300015", "CHINEXT", "code"),       # 爱尔眼科
    ("同花顺", "CHINEXT", "cn_name"),
    ("300418", "CHINEXT", "code"),       # 昆仑万维
    ("300014", "CHINEXT", "code"),       # 亿纬锂能
    ("300476", "CHINEXT", "code"),       # 胜宏科技
    ("300433", "CHINEXT", "code"),       # 蓝思科技
    ("300122", "CHINEXT", "code"),       # 智飞生物

    # 4. 科创板 ±20% & 高波动/未盈利科技股 (15)
    ("中芯国际", "STAR", "cn_name"),
    ("寒武纪", "STAR", "cn_name"),
    ("688041", "STAR", "code"),          # 海光信息
    ("金山办公", "STAR", "cn_name"),
    ("688012", "STAR", "code"),          # 中微公司
    ("688008", "STAR", "code"),          # 澜起科技
    ("688036", "STAR", "code"),          # 传音控股
    ("688271", "STAR", "code"),          # 联影医疗
    ("688169", "STAR", "code"),          # 石头科技
    ("688235", "STAR", "code"),          # 百济神州
    ("689009", "STAR", "code"),          # 九号公司(CDR!)
    ("688396", "STAR", "code"),          # 华润微
    ("688223", "STAR", "code"),          # 晶科能源
    ("688599", "STAR", "code"),          # 天合光能
    ("688126", "STAR", "code"),          # 沪硅产业

    # 5. 北交所 920xxx ±30% + 2026新股 (10)
    ("920000", "BSE", "code"),           # 安徽凤凰
    ("920001", "BSE", "code"),           # 纬达光电
    ("920002", "BSE", "code"),           # 万达轴承
    ("920003", "BSE", "code"),           # 中诚咨询
    ("920005", "BSE", "code"),           # 鼎佳精密
    ("920006", "BSE", "code"),           # 晟楠科技
    ("920007", "BSE", "code"),           # 酉立智能
    ("920008", "BSE", "code"),           # 成电光信
    ("920009", "BSE", "code"),           # 丹娜生物
    ("920010", "BSE", "code"),           # 凯添燃气

    # 6. ST / *ST 风险警示与排雷股 (10)
    ("002024", "ST_RISK", "code"),       # ST易购
    ("300027", "ST_RISK", "code"),       # ST华谊 (创业板ST ±20%!)
    ("000078", "ST_RISK", "code"),       # ST海王
    ("600745", "ST_RISK", "code"),       # *ST闻泰
    ("600581", "ST_RISK", "code"),       # *ST八钢
    ("600340", "ST_RISK", "code"),       # *ST华幸
    ("600221", "ST_RISK", "code"),       # 海航控股
    ("002002", "ST_RISK", "code"),       # 鸿达/ST样本
    ("600157", "ST_RISK", "code"),       # 永泰能源(低价股!)
    ("601919", "ST_RISK", "code"),       # 中远海控(周期高分红!)

    # 7. 场内 ETF (10%宽基 + 20%双创 + 黄金/跨境) (10)
    ("510300", "ETF", "code"),           # 沪深300ETF
    ("510500", "ETF", "code"),           # 中证500ETF
    ("159915", "ETF", "code"),           # 创业板ETF (±20%)
    ("588000", "ETF", "code"),           # 科创50ETF (±20%)
    ("510880", "ETF", "code"),           # 红利ETF
    ("512480", "ETF", "code"),           # 半导体ETF
    ("512880", "ETF", "code"),           # 证券ETF
    ("518880", "ETF", "code"),           # 黄金ETF
    ("513100", "ETF", "code"),           # 纳指ETF (跨境T+0!)
    ("159949", "ETF", "code"),           # 创业板50ETF (±20%)

    # 8. 港股 + 美股 (10)
    ("00700", "HK_US", "hk_code"),       # 腾讯
    ("09988", "HK_US", "hk_code"),       # 阿里HK
    ("03690", "HK_US", "hk_code"),       # 美团
    ("01810", "HK_US", "hk_code"),       # 小米
    ("00941", "HK_US", "hk_code"),       # 中国移动HK
    ("nvda", "HK_US", "us_lower"),       # 小写美股!
    ("AAPL", "HK_US", "us_upper"),
    ("tsla", "HK_US", "us_lower"),
    ("MSFT", "HK_US", "us_upper"),
    ("BABA", "HK_US", "us_upper"),
]

assert len(UNIVERSE_100) == 100, f"Expected 100 securities, got {len(UNIVERSE_100)}"


def main() -> None:
    t_start = time.time()
    tmp_dir = Path(tempfile.gettempdir())
    cache = LocalCache(db_path=tmp_dir / "ashare_stress_100.db")
    cache.clear()
    eng = MarketDataEngine(cache=cache, timeout=8.0)

    strategies = [("SMA", [20, 60]), ("RSI", [14, 30, 70]), ("BOLL", [20, 2.0]), ("MOM", [15])]
    stats = Counter()
    issues: list[dict] = []
    results: list[dict] = []

    for idx, (raw, bucket, mode) in enumerate(UNIVERSE_100):
        strat, params = strategies[idx % len(strategies)]
        rec: dict = {"idx": idx + 1, "raw": raw, "bucket": bucket, "mode": mode, "strat": strat}
        try:
            q, meta = eng.get_quote(raw, force=True)
            rec["tx_code"] = meta.tx_code
            rec["limit_pct"] = meta.limit_pct
            rec["quote_ok"] = bool(q and q.price > 0)
            rec["name"] = q.name if q else meta.display_name
            rec["price"] = q.price if q else 0.0

            if not rec["quote_ok"]:
                issues.append({"raw": raw, "bucket": bucket, "stage": "quote", "msg": f"报价为空或价格为0 (tx={meta.tx_code})"})
                stats["quote_fail"] += 1
            else:
                stats["quote_ok"] += 1

            # Check exchange limit accuracy
            if bucket == "CHINEXT" and meta.limit_pct != 0.20:
                issues.append({"raw": raw, "bucket": bucket, "stage": "limit", "msg": f"创业板涨跌停异常: {meta.limit_pct}"})
            if bucket == "STAR" and meta.limit_pct != 0.20:
                issues.append({"raw": raw, "bucket": bucket, "stage": "limit", "msg": f"科创板涨跌停异常: {meta.limit_pct}"})
            if bucket == "BSE" and meta.limit_pct != 0.30:
                issues.append({"raw": raw, "bucket": bucket, "stage": "limit", "msg": f"北交所涨跌停异常: {meta.limit_pct}"})

            # K-line (5Y hfq_ratio)
            df, ksrc = eng.get_kline(meta.tx_code, years=5, force=True, adjust="hfq_ratio")
            rec["kline_bars"] = len(df)
            rec["kline_src"] = ksrc
            if df.empty:
                issues.append({"raw": raw, "bucket": bucket, "stage": "kline", "msg": f"K线为空 ({ksrc})"})
                stats["kline_fail"] += 1
            else:
                stats["kline_ok"] += 1
                min_px = float(df[["open", "close", "high", "low"]].min().min())
                has_nan = bool(df[["open", "close", "high", "low"]].isna().any().any())
                if min_px <= 0 or has_nan:
                    issues.append({"raw": raw, "bucket": bucket, "stage": "kline_hygiene", "msg": f"发现非正价({min_px})或NaN"})

                # Backtest
                if len(df) >= 80:
                    bt = run_ashare_backtest(df, meta, rec["name"] or meta.pure_code, strategy=strat, params=params)
                    rec["bt_real"] = bt.realistic.total_return_pct
                    rec["bt_bh"] = bt.buy_hold.total_return_pct
                    rec["bt_verdict"] = bt.verdict_level
                    rec["bt_trades"] = bt.realistic.trades
                    bad_num = any(
                        math.isnan(x) or math.isinf(x) or x < -100.1
                        for x in [bt.naive.total_return_pct, bt.realistic.total_return_pct, bt.buy_hold.total_return_pct]
                    )
                    odd_lots = sum(1 for t in bt.trade_log if meta.market in {"SH", "SZ", "BJ"} and t["shares"] % 100 != 0)
                    if bad_num or odd_lots > 0:
                        issues.append({"raw": raw, "bucket": bucket, "stage": "backtest_math", "msg": f"bad_num={bad_num}, odd_lots={odd_lots}, bh={bt.buy_hold.total_return_pct}"})
                        stats["bt_fail"] += 1
                    else:
                        stats["bt_ok"] += 1
                else:
                    rec["bt_verdict"] = "SHORT_IPO"
                    stats["bt_short_ipo"] += 1

            # Financial Audit (for A-shares, sample 40 stocks + ALL ST + ALL Banks + ALL BSE to keep runtime ~90s)
            run_fa = (bucket in {"ST_RISK", "BSE"} or idx % 2 == 0)
            if run_fa:
                fin_df, fsrc = eng.get_financial_abstract(meta.tx_code, force=True)
                rep = audit_financials(fin_df, meta.pure_code, rec["name"] or meta.pure_code, fsrc)
                rec["fa_period"] = rep.latest_period
                rec["fa_counts"] = f"R{rep.red_count}/Y{rep.yellow_count}/G{rep.green_count}"
                if meta.market in {"SH", "SZ", "BJ"} and not meta.is_etf and not meta.is_index:
                    if fin_df.empty:
                        issues.append({"raw": raw, "bucket": bucket, "stage": "fin_audit", "msg": f"A股财报缺失 ({fsrc})"})
                        stats["fa_fail"] += 1
                    else:
                        stats["fa_ok"] += 1
                else:
                    stats["fa_graceful_skip"] += 1

        except SymbolNotFoundError as exc:
            issues.append({"raw": raw, "bucket": bucket, "stage": "resolve", "msg": str(exc)})
            stats["resolve_fail"] += 1
        except Exception as exc:
            issues.append({"raw": raw, "bucket": bucket, "stage": "exception", "msg": f"{type(exc).__name__}: {exc}"})
            stats["crash"] += 1

        results.append(rec)
        if (idx + 1) % 20 == 0:
            print(f"Progress: {idx+1}/100 ({time.time()-t_start:.1f}s) | issues so far: {len(issues)}", flush=True)

    elapsed = time.time() - t_start
    report = {
        "total": len(UNIVERSE_100),
        "elapsed_sec": round(elapsed, 1),
        "stats": dict(stats),
        "issue_count": len(issues),
        "issues": issues,
        "results": results,
    }
    out_path = tmp_dir / "ashare_stress_100_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    cache.close()

    print("\n================ 100-STOCK STRESS TEST SUMMARY ================")
    print(f"Elapsed: {elapsed:.1f}s | Stats: {dict(stats)}")
    print(f"Total Issues Found: {len(issues)}")
    for it in issues:
        print(f"  - [{it['bucket']:8s}] {it['raw']:10s} ({it['stage']}): {it['msg']}")


if __name__ == "__main__":
    main()
