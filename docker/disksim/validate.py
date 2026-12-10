"""逐项执行上游 runvalid 的 23 个用例，检查退出码和预先固定的数值容差。"""

import argparse
import hashlib
import json
import math
import platform
import re
import subprocess
from pathlib import Path

DRIVES = {
    "atlas_III": 0.378,
    "barracuda": 0.349,
    "cheetah4LP": 0.318,
    "cheetah9LP": 0.107,
    "ibm18es": 0.135,
    "atlas10k": 0.268,
    "hp_c2247a": 0.090,
    "hp_c3323a": 0.306,
    "hp_c2490a": 0.254,
    "dec_rz26": 0.340,
}
COMPONENTS = {
    "synthopen": 10.9,
    "synthclosed": 87.6,
    "synthmixed": 22.08,
    "synthraid5": 22.8,
    "syntharrays": 34.3,
    "synthcachemem": 24.6,
    "synthcachedev": 28.9,
    "synthsimpledisk": 13.5,
    "3disks": 10.937,
    "3disks2": 10.937,
    "hplajw": 48.8,
    "ascii": 13.8,
    "syssim": 8.9,
}


def execute(command: list[str], output: Path, name: str, stdin=None) -> dict:
    try:
        result = subprocess.run(
            ["qemu-i386", *command], input=stdin, text=True, capture_output=True, timeout=120
        )
        log = result.stdout + result.stderr
        code = result.returncode
    except subprocess.TimeoutExpired:
        log, code = "用例超过 120 秒，判为失败。\n", 124
    (output / f"{name}.log").write_text(log)
    return {"command": command, "returncode": code, "log": log}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/results"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("输出目录必须为空，避免覆盖已有证据")
    engine = Path("../src/disksim").read_bytes()
    if engine[:5] != b"\x7fELF\x01" or engine[18:20] != b"\x03\x00":
        raise RuntimeError("引擎必须是 ELF32 i386 程序")

    rows = []
    for name, expected in {**DRIVES, **COMPONENTS}.items():
        destination = output / f"{name}.outv"
        command = ["../src/disksim", f"{name}.parv", str(destination)]
        stdin = None
        if name in DRIVES:
            command += ["validate", f"{name}.trace", "0"]
        elif name == "hplajw":
            command += ["hpl", "ajw.1week.srt", "0"]
        elif name == "ascii":
            command += ["ascii", "stdin", "0"]
            stdin = Path("ascii.trace").read_text()
        elif name == "syssim":
            command = ["../src/syssim", "cheetah4LP.parv", str(destination), "2676846"]
        else:
            command += ["ascii", "0", "1"]
        result = execute(command, output, name, stdin)
        metric, actual = None, None
        rms = None
        if result["returncode"] == 0 and destination.exists():
            if name in DRIVES:
                rms = execute(
                    ["../src/rms", str(destination), str(destination), "-1", "-1", "1"],
                    output,
                    f"{name}-rms",
                )
                match = re.search(r"rms = ([\d.eE+-]+)", rms["log"])
                metric = "rms"
            else:
                label = "Overall I/O System" if name == "syntharrays" else "IOdriver"
                match = re.search(
                    re.escape(label) + r" Response time average:\s*([\d.eE+-]+)",
                    destination.read_text(),
                )
                metric = "response_time_ms"
            if match:
                actual = float(match.group(1))
        tolerance = 0.002 if name in DRIVES else max(0.05, expected * 0.01)
        passed = (
            result["returncode"] == 0
            and (rms is None or rms["returncode"] == 0)
            and actual is not None
            and math.isfinite(actual)
            and abs(actual - expected) <= tolerance
        )
        rows.append(
            {
                "name": name,
                "command": command,
                "returncode": result["returncode"],
                "rms_returncode": rms["returncode"] if rms else None,
                "metric": metric,
                "expected": expected,
                "actual": actual,
                "absolute_tolerance": tolerance,
                "passed": passed,
            }
        )
        print(f"{'PASS' if passed else 'FAIL'} {name}: {actual} (约 {expected})", flush=True)

    def checksum(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    summary = {
        "source_sha256": "399938e521f43fb0cdbb289e041ea2fe24641aae7a38806109fbd411fd40ced6",
        "system": platform.platform(),
        "binary_bits": 32,
        "execution": "qemu-i386；只核对仿真数值，不采用宿主运行耗时",
        "engine_sha256": checksum(Path("../src/disksim")),
        "recipe_sha256": {
            name: checksum(Path("/opt/recipe") / name)
            for name in ("Dockerfile", "compat.h", "validate.py")
        },
        "validation_script_sha256": checksum(Path(__file__)),
        "upstream_runvalid_sha256": checksum(Path("runvalid")),
        "tolerance_rule": "RMS 绝对误差 <= 0.002；响应时间 <= max(0.05ms, 期望值的 1%)",
        "cases": rows,
        "passed": sum(row["passed"] for row in rows),
        "total": len(rows),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    for name in ("packages.tsv", "compiler.txt", "build.log"):
        (output / name).write_bytes((Path("/opt") / name).read_bytes())
    raise SystemExit(0 if summary["passed"] == len(rows) else 1)


if __name__ == "__main__":
    main()
