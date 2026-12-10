"""通过 macOS 的只读映射接口，核对真实 DVC 文件与缓存的设备区段。"""

import fcntl
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import struct
import sys
from pathlib import Path

from .research import write_json

# 来自本机 SDK 的 sys/fcntl.h；log2phys 使用 pack(4)，共 20 字节。
F_GETPATH = 50
F_LOG2PHYS_EXT = 65


def mapping(fd: int, size: int) -> list[dict]:
    spans = []
    offset = 0
    while offset < size:
        reply = fcntl.fcntl(fd, F_LOG2PHYS_EXT, struct.pack("=Iqq", 0, size - offset, offset))
        _, length, device_offset = struct.unpack("=Iqq", reply)
        if length <= 0 or device_offset < 0:
            raise RuntimeError("文件系统未返回有效设备映射，不推断共享关系")
        length = min(length, size - offset)
        spans.append({"file_offset": offset, "length": length, "device_offset": device_offset})
        offset += length
    return spans


def observe(path: Path) -> dict:
    with path.open("rb") as stream:
        metadata = os.fstat(stream.fileno())
        before = mapping(stream.fileno(), metadata.st_size)
        resolved = fcntl.fcntl(stream.fileno(), F_GETPATH, bytes(1024)).split(b"\0", 1)[0]
        checksum = hashlib.md5()
        count = 0
        while chunk := stream.read(65536):
            checksum.update(chunk)
            count += len(chunk)
        after = mapping(stream.fileno(), metadata.st_size)
    if before != after or count != metadata.st_size:
        raise RuntimeError("观测期间映射或长度变化，本次不能用于区段比较")
    return {
        "path": str(path.resolve(strict=True)),
        "opened_path": str(path.absolute()),
        "fd_path": os.fsdecode(resolved),
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
        "size": metadata.st_size,
        "read_bytes": count,
        "md5": checksum.hexdigest(),
        "spans": before,
        "mapping_stable_across_read": True,
    }


def same_ranges(a: dict, b: dict) -> bool:
    return a["device"] == b["device"] and a["spans"] == b["spans"]


def cow_control(output: Path) -> tuple[dict, dict]:
    from dvc_objects.fs.system import reflink

    source = output / "cow-source.bin"
    clone = output / "cow-clone.bin"
    payload = random.Random(20261210).randbytes(131072)
    with source.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    reflink(source, clone)
    source_before, clone_before = observe(source), observe(clone)
    with clone.open("r+b") as stream:
        stream.write(bytes(4096))
        stream.flush()
        os.fsync(stream.fileno())
    source_after, clone_after = observe(source), observe(clone)
    summary = {
        "shared_before_write": same_ranges(source_before, clone_before),
        "same_inode": source_before["inode"] == clone_before["inode"],
        "source_hash_preserved": source_before["md5"] == source_after["md5"],
        "clone_hash_changed": clone_before["md5"] != clone_after["md5"],
        "first_device_offset_changed": (
            clone_before["spans"][0]["device_offset"] != clone_after["spans"][0]["device_offset"]
        ),
        "source_mapping_preserved": source_before["spans"] == source_after["spans"],
    }
    if not (
        summary["shared_before_write"]
        and not summary["same_inode"]
        and all(value for key, value in summary.items() if key not in {"same_inode"})
    ):
        raise AssertionError("写时复制对照没有得到预期证据，保留为失败")
    return summary, {
        "source_before": source_before,
        "clone_before": clone_before,
        "source_after": source_after,
        "clone_after": clone_after,
    }


def probe(run: Path, output: Path) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("该探针仅适用于 macOS 的 F_LOG2PHYS_EXT，不伪造其他系统的映射")
    run, output = run.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    pairs, rows = [], []
    snapshots = {}
    for mode in ("copy", "hardlink", "symlink", "reflink"):
        root = run / mode
        snapshot = root / "snapshots.json"
        snapshots[mode] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        files = json.loads(snapshot.read_text())["final_v2"]["files"]
        for name, expected in sorted(files.items()):
            oid = expected["oid"]
            workspace = observe(root / "repo/data" / name)
            cache = observe(root / "repo/.dvc/cache/files/md5" / oid[:2] / oid[2:])
            if workspace["md5"] != oid or cache["md5"] != oid:
                raise AssertionError("当前文件与已记录的最终 DVC 版本不一致")
            pairs.append({"mode": mode, "file": name, "workspace": workspace, "cache": cache})
            rows.append(
                {
                    "mode": mode,
                    "file": name,
                    "oid": oid,
                    "read_bytes": workspace["read_bytes"],
                    "same_inode_and_device": (workspace["device"], workspace["inode"])
                    == (cache["device"], cache["inode"]),
                    "same_device_ranges": same_ranges(workspace, cache),
                    "fd_path_is_cache_path": workspace["fd_path"] == cache["fd_path"],
                    "workspace_extent_count": len(workspace["spans"]),
                    "cache_extent_count": len(cache["spans"]),
                    "content_matches_recorded_version": True,
                }
            )
    control, raw_control = cow_control(output)
    raw = output / "raw.json"
    write_json(raw, {"pairs": pairs, "cow_control": raw_control})
    write_json(
        output / "summary.json",
        {
            "system": platform.platform(),
            "packages": {
                name: importlib.metadata.version(name)
                for name in ("dvc", "dvc-data", "dvc-objects")
            },
            "probe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "api": "F_LOG2PHYS_EXT / F_GETPATH / fstat / 同一文件描述符读取并校验 MD5",
            "scope": "文件系统报告的设备字节映射，不是 SSD NAND 物理地址或块设备 I/O trace",
            "read_scope": "校验读取；可能命中页缓存，不当作应用热度或设备实际读取",
            "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            "snapshot_sha256": snapshots,
            "files": rows,
            "cow_control": control,
        },
    )
    print(f"完成 {len(rows)} 对真实 DVC 文件映射及写时复制对照；证据：{output}")
