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
    extents = commands.add_parser("extents", help="在 macOS 上核对已有 DVC 实验的设备区段")
    extents.add_argument("--run", type=Path, required=True)
    extents.add_argument("--output", type=Path, required=True)
    workload = commands.add_parser("capture", help="使用官方 small 采集 DVC 版本和应用逻辑读取")
    workload.add_argument("--bench", type=Path, default=Path("artifacts/upstream/dvc-bench"))
    workload.add_argument("--output", type=Path, required=True)
    workload.add_argument("--scenario", choices=["subset", "churn"], default="subset")
    args = parser.parse_args()
    if args.command == "research":
        from .research import research

        research(args.output, args.modes, instrument=not args.plain)
    elif args.command == "extents":
        from .extents import probe

        probe(args.run, args.output)
    elif args.command == "capture":
        from .workload import capture

        capture(args.bench, args.output, args.scenario)
