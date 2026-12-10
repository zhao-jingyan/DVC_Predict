"""从真实 DVC 对象计算空间必要条件；只做逻辑算术，不实现 HDD 模型。"""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def probe(run: Path, unit: int) -> dict:
    if unit <= 0 or unit % 512:
        raise ValueError("逻辑分配单元必须为正且按 512 字节对齐")
    summary = json.loads((run / "summary.json").read_text())
    snapshots_path = run / "dvc/snapshots.json"
    payload = snapshots_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != summary["sha256"]["snapshots.json"]:
        raise AssertionError("对象快照校验和不一致")
    snapshots = json.loads(payload)
    objects = snapshots["v2"]["objects"]

    def references(version):
        snapshot = snapshots[version]
        return {row["oid"] for row in snapshot["files"].values()} | {
            snapshot["metadata"]["outs"][0]["md5"]
        }

    def blocks(oid):
        return (objects[oid]["size"] + unit - 1) // unit

    old, current = references("v1"), references("v2")
    retained, incoming = old | current, current - old
    new_data = {oid for oid in incoming if not oid.endswith(".dir")}
    if not retained <= set(objects):
        raise AssertionError("快照缺少保留版本需要的对象")
    used_old = sum(blocks(oid) for oid in old)
    used_current = sum(blocks(oid) for oid in current)
    used_retained = sum(blocks(oid) for oid in retained)
    incoming_blocks = sum(blocks(oid) for oid in incoming)
    assert used_old + incoming_blocks == used_retained
    # 两个构造只证明容量相同不保证连续性；不把片数换算成毫秒或寻道次数。
    headroom = max(1, (used_retained + 9) // 10)
    free_before = incoming_blocks + headroom
    can_separate_holes = used_old >= free_before - 1
    reads = defaultdict(lambda: {"requests": 0, "bytes": 0})
    events = (run / "events.jsonl").read_bytes()
    if hashlib.sha256(events).hexdigest() != summary["sha256"]["events.jsonl"]:
        raise AssertionError("读取事件校验和不一致")
    for line in events.splitlines():
        row = json.loads(line)
        if row["kind"] == "read" and row["oid"] in new_data:
            reads[row["phase"]]["requests"] += 1
            reads[row["phase"]]["bytes"] += row["returned_bytes"]
    return {
        "scope": "逻辑对象池的容量必要条件和构造边界；未分配实际区段、未运行 HDD 模型",
        "allocation_unit_bytes": unit,
        "accounting": "文件与 .dir 对象分别向上取整；不含文件系统、Git、映射表和 inode 开销",
        "scenario": summary.get("scenario", "subset"),
        "objects": {
            "retained": len(retained),
            "new_data": len(new_data),
            "new_directory": len(incoming - new_data),
            "historical_only": len(old - current),
        },
        "charged_bytes": {
            "v1": used_old * unit,
            "v2_only": used_current * unit,
            "retain_both": used_retained * unit,
            "incoming": incoming_blocks * unit,
            "historical_only": (used_retained - used_current) * unit,
        },
        "impossible_case": {
            "capacity_bytes": (used_retained - 1) * unit,
            "fits_each_version_alone": max(used_old, used_current) < used_retained,
            "cannot_retain_both": True,
            "meaning": "总量不足；重排不能解决，不能通过删历史冒充同保留条件下的策略收益",
        },
        "feasible_shape_witness": {
            "capacity_bytes": (used_retained + headroom) * unit,
            "free_before_new_objects_bytes": free_before * unit,
            "free_after_new_objects_bytes": headroom * unit,
            "same_free_total": True,
            "contiguous_largest_free_bytes": free_before * unit,
            "isolated_holes_largest_free_bytes": unit,
            "enough_occupied_units_to_separate_holes": can_separate_holes,
            "new_data_extents_if_contiguous_per_object": sum(blocks(o) > 0 for o in new_data),
            "new_data_extents_if_all_holes_one_unit": sum(blocks(o) for o in new_data),
            "meaning": "两种空闲形状的算术构造，尚非实际分配器或同初态策略对照",
        },
        "observed_reads_of_new_data": dict(reads),
        "sha256": {
            "snapshots": hashlib.sha256(payload).hexdigest(),
            "events": hashlib.sha256(events).hexdigest(),
            "script": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--unit", type=int, default=4096)
    args = parser.parse_args()
    result = probe(args.run, args.unit)
    (args.run / "capacity.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
