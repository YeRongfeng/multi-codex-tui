"""mcx 命令行入口：默认启动 TUI，同时支持 `mcx update` 与 `mcx check-update`。"""

from __future__ import annotations

import argparse
from typing import Sequence

from . import __version__
from .updater import check_for_updates, perform_update


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcx",
        description="Codex 特供版跨平台多账号与 API 渠道切换器（支持鼠标与键盘交互）",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"mcx {__version__}",
    )
    sub = parser.add_subparsers(dest="subcommand")

    p_check = sub.add_parser("check-update", help="检查 GitHub 是否有新版本")
    p_check.add_argument("--branch", default="main", help="检查的目标分支（默认 main）")

    p_upd = sub.add_parser("update", help="从 GitHub 更新 mcx 到最新版本")
    p_upd.add_argument("--branch", default="main", help="更新的目标分支（默认 main）")
    p_upd.add_argument(
        "--with-multi-codex",
        action="store_true",
        help="一并升级底层依赖 multi-codex",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.subcommand == "check-update":
        info = check_for_updates(branch=args.branch)
        if not info.ok:
            print(f"[mcx] {info.error}")
            return 1
        print(f"当前版本 : v{info.current_version}" + (f" ({info.local_commit})" if info.local_commit else ""))
        print(f"远端版本 : v{info.remote_version or '?'}" + (f" ({info.remote_commit})" if info.remote_commit else ""))
        if info.remote_commit_message:
            print(f"最新提交 : {info.remote_commit_message}")
        print(f"状态     : {info.reason}")
        return 0

    if args.subcommand == "update":
        print("[mcx] 正在检查并执行更新...")
        res = perform_update(
            branch=args.branch,
            with_multi_codex=bool(args.with_multi_codex),
            from_tui=False,
        )
        if res.output:
            print(res.output)
        print(f"[mcx] {'✓' if res.ok else '✗'} {res.message}")
        return 0 if res.ok else 1

    from .app import MultiCodexApp

    app = MultiCodexApp()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
