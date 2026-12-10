"""导出可提交的 DVC 调研摘要，保留原始记录的校验和。"""

import argparse
import hashlib
import json
from pathlib import Path


def read_json(path: Path):
    return json.loads(path.read_text())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plain", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    result = read_json(args.run / "summary.json")
    plain = read_json(args.plain / "summary.json")[0]
    observed = next(r for r in result if r["mode"] == plain["mode"])
    # inode 和运行路径随执行变化；比较对象、恢复及清理结果，而不是伪造逐字节一致。
    compared = [
        "v1_objects",
        "v2_objects",
        "shared_data_objects",
        "historical_only_data_objects",
        "gc_workspace_removed",
        "v1_restore_verified",
        "v2_restore_verified",
        "checkout_after_gc_returncode",
        "checkout_after_gc_content_matches",
    ]
    if any(plain[key] != observed[key] for key in compared):
        raise RuntimeError("探针与原版 DVC 的实验结果不一致")
    sources = {}
    for entry in result:
        mode = entry["mode"]
        link = entry["link_observation"]
        for key in ("inode", "device"):
            link.pop(key, None)
        if link["link_target"]:
            link["link_target"] = link["link_target"].split("/repo/")[-1]
        root = args.run / mode
        entry["raw_sha256"] = {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in ("commands.json", "snapshots.json")
        }
        link_calls = []
        for path in sorted((root / "calls").glob("*.json")):
            rows = read_json(path)
            if path.name.endswith(".links.json"):
                link_calls.extend(rows)
                continue
            for row in rows:
                if row["module"].startswith(
                    ("dvc.repo.", "dvc.output", "dvc_data.hashfile.", "dvc_objects.fs.")
                ):
                    key = (row["module"], row["function"], row["line"])
                    sources[key] = {k: v for k, v in row.items() if k != "calls"}
        entry["successful_reflink_calls"] = sum(
            row["operation"] == "reflink" and row["success"] for row in link_calls
        )
        entry["reflink_extent_sharing"] = "未采集物理区段映射；函数调用不等于区段映射"
        entry["final_v2_verified"] = "final_v2" in read_json(root / "snapshots.json")
    env = read_json(args.run / "environment.json")
    selected = ("dvc", "dvc-data", "dvc-objects", "fsspec", "scmrepo", "PyYAML")
    env["packages"] = {key: env["packages"][key] for key in selected}
    summary = {
        "environment": env,
        "modes": result,
        "plain_hardlink_matches_instrumented": True,
        "scope": "机制与文件身份观测；未采集设备 I/O，未测量 HDD 性能",
    }
    for name, value in (
        ("dvc_observations.json", summary),
        ("source_calls.json", [sources[key] for key in sorted(sources)]),
    ):
        (args.output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
