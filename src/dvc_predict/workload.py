"""复用官方数据，采集真实 DVC 版本变化与受控应用的逻辑读取。"""

import hashlib
import json
import os
import random
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import yaml

from .research import ResearchRun, environment, write_json

ROOT = Path(__file__).resolve().parents[2]
SEED = 20261210


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Journal:
    def __init__(self, path: Path):
        self.stream = path.open("x")
        self.sequence = 0
        self.origin = time.monotonic_ns()
        self.phase = "setup"

    def emit(self, kind: str, source: str, **fields) -> None:
        self.stream.write(
            json.dumps(
                {
                    "schema": 1,
                    "seq": self.sequence,
                    "observed_ns": time.monotonic_ns() - self.origin,
                    "phase": self.phase,
                    "kind": kind,
                    "source": source,
                    **fields,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        self.stream.flush()
        self.sequence += 1

    @contextmanager
    def stage(self, name: str):
        self.phase = name
        self.emit("phase.begin", "control")
        try:
            yield
        except BaseException:
            self.emit("phase.end", "control", success=False)
            raise
        else:
            self.emit("phase.end", "control", success=True)


def labels(versions: dict, active: str) -> dict:
    """只根据版本引用标记身份，不从身份推断热度。"""
    if active not in versions:
        raise ValueError("活跃版本必须属于保留版本集合")
    result = {}
    for version, snapshot in versions.items():
        for oid in sorted(referenced(snapshot)):
            row = result.setdefault(oid, {"active_refs": [], "historical_refs": []})
            row["active_refs" if version == active else "historical_refs"].append(version)
    for row in result.values():
        row["shared"] = len(row["active_refs"]) + len(row["historical_refs"]) > 1
    return result


def referenced(snapshot: dict) -> set[str]:
    return {snapshot["metadata"]["outs"][0]["md5"]} | {
        row["oid"] for row in snapshot["files"].values()
    }


def read_request(
    fd: int, journal: Journal, *, version: str, name: str, oid: str, offset: int, length: int
) -> bytes:
    start = time.monotonic_ns()
    payload = os.pread(fd, length, offset)
    elapsed = time.monotonic_ns() - start
    journal.emit(
        "read",
        "application",
        layer="application_syscall_return",
        version=version,
        path=name,
        oid=oid,
        offset=offset,
        requested_bytes=length,
        returned_bytes=len(payload),
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        host_elapsed_ns=elapsed,
    )
    if not payload:
        raise OSError("文件提前结束，保留已观察事件并终止")
    return payload


def application(
    run: ResearchRun, snapshot: dict, journal: Journal, version: str, *, random_reads: int = 0
) -> dict:
    names = sorted(snapshot["files"])
    generator = random.Random(SEED)
    requests = (
        [(name, None) for name in names]
        if not random_reads
        else [(generator.choice(names), generator.random()) for _ in range(random_reads)]
    )
    count = total = 0
    transcript = hashlib.sha256()
    for name, position in requests:
        record = snapshot["files"][name]
        oid, size = record["oid"], record["size"]
        cache = run.repo / ".dvc/cache/files/md5" / oid[:2] / oid[2:]
        with (run.repo / "data" / name).open("rb", buffering=0) as stream:
            # 从同一 fd 读取，避免仅凭配置宣称工作路径已访问缓存对象。
            identity = os.fstat(stream.fileno())
            if identity.st_size != size or not os.path.samestat(identity, cache.stat()):
                raise AssertionError("应用文件未与缓存共享 inode 或长度不一致")
            offset = 0 if position is None else int(position * max(1, size - 4096 + 1))
            end = size if position is None else min(size, offset + 4096)
            checksum = hashlib.md5()
            while offset < end:
                payload = read_request(
                    stream.fileno(),
                    journal,
                    version=version,
                    name=name,
                    oid=oid,
                    offset=offset,
                    length=min(65536, end - offset),
                )
                offset += len(payload)
                count += 1
                total += len(payload)
                checksum.update(payload)
                transcript.update(payload)
            if position is None and checksum.hexdigest() != oid:
                raise AssertionError("应用完整扫描内容与版本对象 ID 不一致")
    return {"requests": count, "bytes": total, "transcript_sha256": transcript.hexdigest()}


def verify_source(bench: Path, spec: dict) -> dict:
    from dvc.repo import Repo

    oid = spec["dataset_oid"]
    # 上游元数据使用旧缓存格式，由 DVC 自己解析，不能套用新实验仓库的缓存路径。
    with Repo(str(bench)) as repo:
        output = repo.find_outs_by_path(str(bench / "data/small/dataset"))[0]
        manifest = Path(output.cache_path)
    payload = manifest.read_bytes()
    if hashlib.md5(payload).hexdigest() != oid.removesuffix(".dir"):
        raise AssertionError("上游目录对象内容与固定 ID 不符")
    files = {}
    for row in json.loads(payload):
        name = row["relpath"]
        path = bench / "data/small/dataset" / name
        content = path.read_bytes()
        if hashlib.md5(content).hexdigest() != row["md5"]:
            raise AssertionError(f"上游工作文件内容与官方目录对象不符：{name}")
        files[name] = {"oid": row["md5"], "size": len(content)}
    if (
        len(files) != spec["dataset_files"]
        or sum(r["size"] for r in files.values()) != spec["dataset_bytes"]
    ):
        raise AssertionError("上游文件数或总字节数不符")
    return files


def select_versions(files: dict, scenario: str) -> dict:
    names = sorted(files)
    if scenario not in {"subset", "churn"}:
        raise ValueError("未知版本场景")
    # churn 从未进入 v1 的输入中换入新对象，让保留历史与新增写入同时存在。
    excluded_v1 = set(names[1::10]) if scenario == "churn" else set()
    excluded_v2 = set(names[::10])
    return {
        "v1": {name: files[name] for name in names if name not in excluded_v1},
        "v2": {name: files[name] for name in names if name not in excluded_v2},
    }


def capture(bench: Path, output: Path, scenario: str = "subset") -> dict:
    bench, output = bench.resolve(), output.resolve()
    lock = json.loads((ROOT / "research/upstream.json").read_text())
    spec = lock["dvc_bench_small"]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=bench, text=True).strip()
    metadata = bench / "data/small/dataset.dvc"
    expected = yaml.safe_load(metadata.read_text())["outs"][0]
    if revision != lock["dvc_bench"]["revision"] or (
        expected["md5"],
        expected["size"],
        expected["nfiles"],
    ) != (spec["dataset_oid"], spec["dataset_bytes"], spec["dataset_files"]):
        raise ValueError("官方仓库或 small 元数据与固定来源不符")
    output.mkdir(parents=True, exist_ok=False)
    journal = Journal(output / "events.jsonl")
    run = ResearchRun(output / "dvc", "hardlink", instrument=False)
    versions, observations, scans = {}, {}, {}

    def observe(name: str, version: str):
        before = set(next(reversed(observations.values()))["objects"]) if observations else set()
        snapshot = run.snapshot(name)
        after = set(snapshot["objects"])
        observations[name] = snapshot
        journal.emit(
            "objects.observed",
            "validation",
            version=version,
            snapshot=name,
            created_since_previous=sorted(after - before),
            removed_since_previous=sorted(before - after),
            referenced=sorted(referenced(snapshot)),
        )
        return snapshot

    def commands_since(index: int):
        for number in range(index, len(run.commands)):
            command = run.commands[number]
            journal.emit(
                "command.observed",
                "maintenance",
                command_index=number,
                command=command["command"],
                returncode=command["returncode"],
            )

    def record_version(version: str):
        commit = run.run("git", "rev-parse", "HEAD").stdout.strip()
        journal.emit(
            "version.observed",
            "validation",
            version=version,
            git_commit=commit,
            retained_refs={name: sorted(referenced(s)) for name, s in versions.items()},
            active_refs=sorted(referenced(versions[version])),
        )

    try:
        write_json(output / "environment.json", environment(output))
        with journal.stage("validate_input"):
            source = verify_source(bench, spec)
            selected = select_versions(source, scenario)
            journal.emit(
                "dataset.observed",
                "validation",
                directory_oid=spec["dataset_oid"],
                files=len(source),
                bytes=sum(r["size"] for r in source.values()),
            )
        with journal.stage("save_v1"):
            run.initialize()
            for name in selected["v1"]:
                target = run.repo / "data" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bench / "data/small/dataset" / name, target)
            run.run("dvc", "add", "data")
            run.commit("v1")
            versions["v1"] = observe("v1", "v1")
            v1 = versions["v1"]
            if {
                name: {k: row[k] for k in ("oid", "size")} for name, row in v1["files"].items()
            } != selected["v1"]:
                raise AssertionError("真实 add 结果与选定的官方文件集合不符")
            if scenario == "subset" and v1["metadata"]["outs"][0]["md5"] != spec["dataset_oid"]:
                raise AssertionError("完整 small 的 add 结果与官方目录 ID 不符")
            record_version("v1")
            commands_since(0)
        with journal.stage("scan_v1"):
            scans["v1"] = application(run, versions["v1"], journal, "v1")
        with journal.stage("save_v2"):
            index = len(run.commands)
            removed = sorted(set(selected["v1"]) - set(selected["v2"]))
            added = sorted(set(selected["v2"]) - set(selected["v1"]))
            for name in removed:
                (run.repo / "data" / name).unlink()
            for name in added:
                target = run.repo / "data" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bench / "data/small/dataset" / name, target)
            run.run("dvc", "add", "data")
            run.commit("v2")
            versions["v2"] = observe("v2", "v2")
            v2 = versions["v2"]
            if {
                name: {k: row[k] for k in ("oid", "size")} for name, row in v2["files"].items()
            } != selected["v2"]:
                raise AssertionError("新版本的实际文件集合不符")
            if not set(v1["objects"]) <= set(v2["objects"]):
                raise AssertionError("新版本丢失保留历史所需对象")
            record_version("v2")
            commands_since(index)
        with journal.stage("scan_v2"):
            scans["v2"] = application(run, versions["v2"], journal, "v2")
        for version, ref in (("v1", "v1"), ("v2", "main")):
            with journal.stage(f"restore_{version}"):
                index = len(run.commands)
                run.run("git", "checkout", ref)
                run.run("dvc", "checkout")
                snapshot = observe(f"restored_{version}", version)
                if snapshot["metadata"] != versions[version]["metadata"] or {
                    k: (v["oid"], v["size"]) for k, v in snapshot["files"].items()
                } != {k: (v["oid"], v["size"]) for k, v in versions[version]["files"].items()}:
                    raise AssertionError("历史恢复的元数据或内容不一致")
                if set(snapshot["objects"]) != set(versions["v2"]["objects"]):
                    raise AssertionError("恢复期间保留对象集合变化")
                record_version(version)
                commands_since(index)
            if version == "v1":
                with journal.stage("scan_restored_v1"):
                    scans["restored_v1"] = application(run, snapshot, journal, version)
                    if scans["restored_v1"] != scans["v1"]:
                        raise AssertionError("历史扫描轨迹与初始版本不一致")
        with journal.stage("random_v2"):
            scans["random_v2"] = application(run, versions["v2"], journal, "v2", random_reads=256)
            final = observe("final_v2", "v2")
            if final != observations["restored_v2"]:
                raise AssertionError("应用读取后工作文件或缓存内容发生变化")
        identities = labels(versions, "v2")
        write_json(output / "references.json", identities)
    finally:
        journal.stream.close()

    created = set(versions["v2"]["objects"]) - set(versions["v1"]["objects"])
    new_data = sorted(oid for oid in created if not oid.endswith(".dir"))
    summary = {
        "scope": "官方 small + 受控扫描和随机窗口 pread；不是生产访问或块设备 trace",
        "cache_scope": "未绕过页缓存，不从宿主耗时推算 HDD 延迟；校验读取单独分类",
        "maintenance_scope": "仅命令和对象快照差分，未采集 DVC 维护字节 I/O",
        "revision": revision,
        "dataset": spec,
        "seed": SEED,
        "scenario": scenario,
        "filter": (
            "v2 排除排序后的 files[::10]；churn 的 v1 预先排除 files[1::10]，"
            "subset 的 v1 使用全部输入"
        ),
        "link_type": "hardlink；每次应用打开时核对同 fd 的 inode、设备和缓存身份",
        "removed_files": len(removed),
        "added_files": len(added),
        "transition": {
            "new_data_objects": len(new_data),
            "new_data_bytes": sum(versions["v2"]["objects"][oid]["size"] for oid in new_data),
            "new_directory_objects": len(created) - len(new_data),
            "v1_objects_preserved": True,
        },
        "versions": {
            name: {
                "files": len(s["files"]),
                "bytes": sum(r["size"] for r in s["files"].values()),
                "referenced_objects": len(referenced(s)),
            }
            for name, s in versions.items()
        },
        "identities": {
            "retained_objects": len(identities),
            "shared_objects": sum(r["shared"] for r in identities.values()),
            "historical_only_objects": sum(not r["active_refs"] for r in identities.values()),
        },
        "scans": scans,
        "events": journal.sequence,
        "restores_verified": ["v1", "v2"],
        "sha256": {
            **{name: sha256(output / name) for name in ("events.jsonl", "references.json")},
            "snapshots.json": sha256(output / "dvc/snapshots.json"),
            "commands.json": sha256(output / "dvc/commands.json"),
            "workload.py": sha256(Path(__file__)),
            "research.py": sha256(Path(__file__).with_name("research.py")),
            "uv.lock": sha256(ROOT / "uv.lock"),
            "upstream_metadata": sha256(metadata),
        },
    }
    write_json(output / "summary.json", summary)
    print(f"真实 DVC 版本与应用逻辑读取已保存：{output}")
    return summary
