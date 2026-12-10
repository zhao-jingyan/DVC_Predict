"""命令行入口。"""

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(description="DVC 轨迹采集与 HDD 布局仿真")
    parser.parse_args()
