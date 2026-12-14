"""CLI entry point for AShare Terminal (native TUI or one-line browser web mode)."""

from __future__ import annotations

import argparse
import shlex
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="ashare-terminal",
        description="开源免费的 A 股机构级投研终端 v0.4.1（3D 资金城 Web 工作台 + Textual TUI + 防画饼量化回测 + 财报排雷）",
    )
    parser.add_argument(
        "--symbol",
        "-s",
        default="510300",
        help="默认标的代码或中文简称（如 510300 / 600519 / 300750 / 茅台 / NVDA）",
    )
    parser.add_argument(
        "--view",
        "-v",
        choices=["market", "gp", "bt", "fa", "des", "eco", "lhb"],
        default="market",
        help="启动默认面板：market(全景) / gp(K线) / bt(防画饼回测) / fa(财报排雷) / des(档案新闻) / eco(中国宏观) / lhb(龙虎电报)",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="启动 策略照妖镜 × 3D 资金城 Web 工作台（零 CDN · 防画饼回测 · 8 维财报排雷 · 交互 K 线）",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="启动标准 MCP (Model Context Protocol) stdio 服务，供当前对话的 AI Agent（Antigravity / Claude Code / Cursor / Codex）直接调用",
    )
    parser.add_argument(
        "--brief",
        metavar="SYMBOL",
        default="",
        help="面向编程 Agent 的一行输出模式：直接打印指定标的的 8 维财报 + 防坑回测结构化研报数据包（加 --json 输出纯 JSON）",
    )
    parser.add_argument(
        "--strategy",
        choices=["MOM", "SMA", "RSI", "BOLL"],
        default="MOM",
        help="配合 --brief 使用的回测策略（默认 MOM）",
    )
    parser.add_argument(
        "--years",
        type=int,
        default=5,
        help="配合 --brief 使用的回测年数 1-10（默认 5）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="配合 --brief / --scan / --digest 输出机器可读 JSON（默认输出结构化中文 Markdown）",
    )
    parser.add_argument(
        "--scan",
        metavar="SYMBOLS",
        default="",
        help="批量排雷 & 策略照妖镜：逗号分隔最多 20 只标的（如 \"600519,688981,601988,002024\"；传入 default 用内置 8 股对照池）",
    )
    parser.add_argument(
        "--digest",
        action="store_true",
        help="生成盘后自选股排雷与策略水分日报，并按配置推送至飞书/企微/钉钉/Telegram/Webhook（适合本机 cron 或 GitHub Actions）",
    )
    parser.add_argument(
        "--watchlist",
        default="",
        help="配合 --digest 使用的自选股列表（逗号分隔，默认读环境变量 ASHARE_WATCHLIST 或内置 8 股对照池）",
    )
    parser.add_argument(
        "--webhook",
        default="",
        help="配合 --digest 使用的飞书/企微/钉钉/通用 HTTPS Webhook URL（也可通过环境变量 ASHARE_WEBHOOK_URL 传入）",
    )
    parser.add_argument(
        "--digest-out",
        default="",
        help="配合 --digest / --scan 将 Markdown 日报保存到指定文件路径（如 daily_digest.md）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="配合 --digest 仅生成并打印日报，不触发任何外部 Webhook 推送",
    )
    parser.add_argument(
        "--tui-web",
        action="store_true",
        help="使用 textual-serve 在浏览器中运行经典复古 ASCII 终端版",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Web 模式监听地址（默认 127.0.0.1）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Web 模式端口（默认 8765）",
    )

    args = parser.parse_args(argv)

    if args.mcp:
        from .mcp_server import run_mcp_server

        run_mcp_server()
        return

    if args.brief:
        import json

        from .data_engine import MarketDataEngine
        from .mcp_server import build_stock_brief_bundle

        eng = MarketDataEngine()
        try:
            bundle = build_stock_brief_bundle(eng, args.brief, strategy=args.strategy, years=args.years)
            if args.json:
                print(json.dumps(bundle, ensure_ascii=False, indent=2))
            else:
                print(bundle["structured_prompt"])
        finally:
            eng.cache.close()
        return

    if args.scan or args.digest:
        import json
        from pathlib import Path

        from .data_engine import MarketDataEngine
        from .watchlist_digest import build_digest_markdown, run_daily_digest, scan_watchlist

        eng = MarketDataEngine()
        try:
            if args.digest:
                wl_arg = args.watchlist.strip() or None
                if wl_arg and wl_arg.lower() == "default":
                    wl_arg = None
                out = run_daily_digest(
                    eng,
                    symbols=wl_arg,
                    strategy=args.strategy,
                    years=args.years,
                    include_market=True,
                    webhook_url=args.webhook,
                    out_md_path=args.digest_out,
                    dry_run=args.dry_run,
                )
                if args.json:
                    print(json.dumps(out, ensure_ascii=False, indent=2))
                else:
                    print(out["markdown"])
                    if out["saved_path"]:
                        print(f"\n[已保存日报] {out['saved_path']}", file=sys.stderr)
                    if out["push_results"]:
                        for pr in out["push_results"]:
                            st = "OK" if pr["ok"] else "FAIL"
                            print(f"[推送 {pr['channel']}] {st} · {pr['detail']}", file=sys.stderr)
                        if not all(pr["ok"] for pr in out["push_results"]):
                            sys.exit(2)
                    elif args.dry_run:
                        print("\n[dry-run] 仅本地预览，未触发外部 Webhook 推送。", file=sys.stderr)
                    else:
                        print("\n[提示] 未检测到 Webhook 环境变量，已完成日报生成（可设 ASHARE_WEBHOOK_URL 启用飞书/企微/钉钉推送）。", file=sys.stderr)
            else:
                raw_syms = None if args.scan.strip().lower() == "default" else args.scan.strip()
                res = scan_watchlist(eng, raw_syms, strategy=args.strategy, years=args.years, include_backtest=True)
                md = build_digest_markdown(res)
                if args.digest_out:
                    p = Path(args.digest_out)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(md, encoding="utf-8")
                if args.json:
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                else:
                    print(md)
        finally:
            eng.cache.close()
        return

    if args.web:
        from .web_server import run_web_server

        run_web_server(host=args.host, port=args.port)
        return

    if args.tui_web:
        from textual_serve.server import Server

        cmd = " ".join(
            shlex.quote(part)
            for part in [
                sys.executable,
                "-m",
                "ashare_terminal",
                "--symbol",
                args.symbol,
                "--view",
                args.view,
            ]
        )
        server = Server(cmd, host=args.host, port=args.port, title="AShare Terminal · 经典终端版")
        print(f"⚡ AShare Terminal 经典 TUI Web 版已启动 -> http://{args.host}:{args.port}")
        server.serve()
        return

    from .app import AShareTerminalApp

    app = AShareTerminalApp(initial_symbol=args.symbol, initial_view=args.view)
    app.run()


if __name__ == "__main__":
    main()
