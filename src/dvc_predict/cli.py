"""命令行入口。"""

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="DVC 轨迹采集与 HDD 布局仿真")
    commands = parser.add_subparsers(dest="command", required=True)
    investigation = commands.add_parser("research", help="验证真实 DVC 版本与链接行为")
    investigation.add_argument("--output", type=Path, required=True)
    investigation.add_argument("--plain", action="store_true", help="使用原版 DVC，不加载调用探针")
    investigation.add_argument(
        "--modes",
        nargs="+",
        choices=["copy", "hardlink", "symlink", "reflink"],
        default=["copy", "hardlink", "symlink", "reflink"],
    )
    args = parser.parse_args()
    if args.command == "research":
        from .research import research

        research(args.output, args.modes, instrument=not args.plain)
