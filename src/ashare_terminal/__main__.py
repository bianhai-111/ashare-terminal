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
        help="启动 3D 资金城 × Shakuro 暗黑量化 Web 工作台（零 CDN · 交互 K 线 · 防画饼回测擂台 · 8 维财报雷达）",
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
