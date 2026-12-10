"""复查公开轨迹入口并运行 DVC 官方基准，不复制上游测试实现。"""

import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args: list[str], cwd: Path, log: Path, timeout: int = 180) -> None:
    completed = subprocess.run(
        args,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=timeout,
        env={**os.environ, "DVC_NO_ANALYTICS": "1"},
    )
    log.write_text(completed.stdout + completed.stderr)
    if completed.returncode:
        raise RuntimeError(f"上游验证失败，退出码 {completed.returncode}，详见 {log}")


def checkout(spec: dict, destination: Path, output: Path) -> None:
    if not destination.exists():
        destination.mkdir(parents=True)
        run(["git", "init"], destination, output / "git-init.log")
        run(
            ["git", "fetch", "--depth", "1", spec["url"], spec["revision"]],
            destination,
            output / "git-fetch.log",
        )
        run(["git", "checkout", "--detach", "FETCH_HEAD"], destination, output / "git-checkout.log")
    actual = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=destination, text=True
    ).strip()
    if actual != spec["revision"]:
        raise RuntimeError(f"上游版本不符：{destination}，期望 {spec['revision']}，实际 {actual}")


def msr_probe(spec: dict, output: Path) -> dict:
    length = spec["prefix_bytes"]
    request = urllib.request.Request(spec["url"], headers={"Range": f"bytes=0-{length - 1}"})
    with urllib.request.urlopen(request, timeout=45) as response:
        if response.status != 206:
            raise RuntimeError("服务器未支持 Range，不自动下载数 GB 完整归档")
        payload = response.read(length)
        content_range = response.headers.get("Content-Range")
    checksum = hashlib.sha256(payload).hexdigest()
    if len(payload) != length or checksum != spec["prefix_sha256"]:
        raise RuntimeError("MSR 前缀与固定校验和不符，需人工核对来源是否变化")
    (output / "msr-prefix.tar.part").write_bytes(payload)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r|") as archive:
        for member in archive:
            if not member.name.endswith(".csv.gz"):
                continue
            stream = archive.extractfile(member)
            assert stream is not None
            # gzip 未完整下载，只解出已有前缀；不宣称通过完整性校验。
            compressed = stream.read(min(member.size, 100000))
            decoded = zlib.decompressobj(31).decompress(compressed, 16 * 1024 * 1024)
            lines = decoded.decode("ascii").splitlines()[:-1]
            rows = list(csv.reader(lines))
            if not rows or any(len(row) != 7 or row[3] not in {"Read", "Write"} for row in rows):
                raise RuntimeError("MSR CSV 格式与预期不符")
            for row in rows:
                if int(row[4]) < 0 or int(row[5]) <= 0:
                    raise RuntimeError("MSR 偏移或长度无效")
            return {
                "source": spec["url"],
                "range": content_range,
                "prefix_sha256": checksum,
                "member": member.name,
                "member_compressed_bytes": member.size,
                "decoded_complete_rows": len(rows),
                "columns": [
                    "Timestamp",
                    "Hostname",
                    "DiskNumber",
                    "Type",
                    "Offset",
                    "Size",
                    "ResponseTime",
                ],
                "read_rows": sum(row[3] == "Read" for row in rows),
                "write_rows": sum(row[3] == "Write" for row in rows),
                "complete_trace_verified": False,
                "dvc_version_labels": False,
            }
    raise RuntimeError("前缀中没有发现 MSR CSV 成员")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--upstream-root", type=Path, default=ROOT / "artifacts/upstream")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    lock = json.loads((ROOT / "research/upstream.json").read_text())
    spec = lock["dvc_bench"]
    bench = args.upstream_root.resolve() / "dvc-bench"
    checkout(spec, bench, output)
    print("拉取上游 tiny 数据集并运行原版 add/checkout 基准", flush=True)
    run([sys.executable, "-m", "dvc", "pull", "data/tiny/dataset.dvc"], bench, output / "pull.log")
    run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(ROOT / "pyproject.toml"),
            "-p",
            "dvc.testing.plugin",
            "--pyargs",
            "dvc.testing.benchmarks.cli.commands.test_add",
            "dvc.testing.benchmarks.cli.commands.test_checkout",
            f"--dvc-bench-repo={bench}",
            "--benchmark-disable",
            f"--basetemp={output / 'pytest-tmp'}",
            f"--junitxml={output / 'upstream.xml'}",
            "-q",
        ],
        ROOT,
        output / "upstream-tests.log",
    )
    suites = ET.parse(output / "upstream.xml").getroot().findall("testsuite")
    summary = {
        "dvc_bench_revision": spec["revision"],
        "dataset": spec["dataset"],
        "tests": sum(int(s.get("tests", 0)) for s in suites),
        "failures": sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites),
        "skipped": sum(int(s.get("skipped", 0)) for s in suites),
        "timing_scope": "SSD 上的流程验证；关闭 benchmark，不作为 HDD 性能证据",
        "msr": msr_probe(lock["msr_cambridge"], output),
    }
    if (summary["tests"], summary["failures"], summary["skipped"]) != (6, 0, 0):
        raise RuntimeError("官方基准未完整通过预期的 6 项测试，请检查上游输出")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
