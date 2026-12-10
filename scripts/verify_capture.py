"""独立核对采集事件、缓存切片与阶段统计，不重新运行 DVC。"""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(run: Path) -> dict:
    summary = json.loads((run / "summary.json").read_text())
    snapshots = json.loads((run / "dvc/snapshots.json").read_text())
    commands = json.loads((run / "dvc/commands.json").read_text())
    for name, path in {
        "events.jsonl": run / "events.jsonl",
        "references.json": run / "references.json",
        "snapshots.json": run / "dvc/snapshots.json",
        "commands.json": run / "dvc/commands.json",
    }.items():
        if checksum(path) != summary["sha256"][name]:
            raise AssertionError(f"原始证据校验和不一致：{name}")
    rows = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    if len(rows) != summary["events"]:
        raise AssertionError("事件数与摘要不一致")
    phase = None
    previous_time = -1
    counts = defaultdict(lambda: {"requests": 0, "bytes": 0})
    transcripts = defaultdict(hashlib.sha256)
    normalized = hashlib.sha256()
    current_version = None
    seen_commands = []
    version_sequence = []
    for number, row in enumerate(rows):
        if row["schema"] != 1 or row["seq"] != number or row["observed_ns"] < previous_time:
            raise AssertionError("schema、序号或观测时间无效")
        previous_time = row["observed_ns"]
        if row["kind"] == "phase.begin":
            if phase is not None:
                raise AssertionError("阶段嵌套或前一阶段未结束")
            phase = row["phase"]
        if row["phase"] != phase:
            raise AssertionError("事件未处于对应阶段")
        if row["kind"] == "phase.end":
            if not row["success"]:
                raise AssertionError("运行包含失败阶段")
            phase = None
        elif row["kind"] == "command.observed":
            index = row["command_index"]
            if row["source"] != "maintenance" or (row["command"], row["returncode"]) != (
                commands[index]["command"],
                commands[index]["returncode"],
            ):
                raise AssertionError("维护命令与原始记录不符")
            seen_commands.append(index)
        elif row["kind"] == "version.observed":
            current_version = row["version"]
            version_sequence.append(current_version)
            if set(row["active_refs"]) != set(row["retained_refs"][current_version]):
                raise AssertionError("活跃引用不属于对应版本")
        elif row["kind"] == "read":
            if row["source"] != "application" or row["version"] != current_version:
                raise AssertionError("应用读取来源或活跃版本不符")
            snapshot = snapshots[row["version"]]
            record = snapshot["files"][row["path"]]
            offset, count = row["offset"], row["returned_bytes"]
            if record["oid"] != row["oid"] or not (
                offset >= 0
                and 0 < count <= row["requested_bytes"]
                and offset + count <= record["size"]
            ):
                raise AssertionError("读取对象或字节范围与版本不符")
            cache = run / "dvc/repo/.dvc/cache/files/md5" / row["oid"][:2] / row["oid"][2:]
            with cache.open("rb") as stream:
                stream.seek(offset)
                payload = stream.read(count)
            if (
                len(payload) != count
                or hashlib.sha256(payload).hexdigest() != row["payload_sha256"]
            ):
                raise AssertionError("真实缓存切片与事件内容摘要不符")
            counts[phase]["requests"] += 1
            counts[phase]["bytes"] += count
            transcripts[phase].update(payload)
            fields = [
                row[key]
                for key in (
                    "phase",
                    "version",
                    "path",
                    "oid",
                    "offset",
                    "requested_bytes",
                    "returned_bytes",
                    "payload_sha256",
                )
            ]
            normalized.update((json.dumps(fields, ensure_ascii=False) + "\n").encode())
    if phase is not None or seen_commands != list(range(len(commands))):
        raise AssertionError("阶段或维护命令记录不完整")
    if version_sequence != ["v1", "v2", "v1", "v2"]:
        raise AssertionError("版本切换顺序不符")
    for stage, name in {
        "scan_v1": "v1",
        "scan_v2": "v2",
        "scan_restored_v1": "restored_v1",
        "random_v2": "random_v2",
    }.items():
        result = {**counts[stage], "transcript_sha256": transcripts[stage].hexdigest()}
        if result != summary["scans"][name]:
            raise AssertionError("逐事件统计与阶段摘要不一致")
    return {
        "verified_read_events": sum(row["requests"] for row in counts.values()),
        "verified_read_bytes": sum(row["bytes"] for row in counts.values()),
        "version_sequence": version_sequence,
        "normalized_reads_sha256": normalized.hexdigest(),
        "scope": "逐请求核对实际缓存切片；去掉宿主时间后比较重现性，不代表设备 I/O",
        "verifier_sha256": checksum(Path(__file__)),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    result = verify(args.run)
    (args.run / "verification.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
