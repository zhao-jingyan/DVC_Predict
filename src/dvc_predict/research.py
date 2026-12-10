"""在隔离项目中验证 DVC 对象、链接、版本恢复和清理行为。"""

import hashlib
import importlib.metadata
import json
import os
import platform
import random
import stat
import subprocess
import sys
import time
from pathlib import Path

import yaml


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def digest(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def environment(path: Path) -> dict:
    result = {
        "python": platform.python_version(),
        "system": platform.platform(),
        "machine": platform.machine(),
        "packages": {d.metadata["Name"]: d.version for d in importlib.metadata.distributions()},
        "git": subprocess.check_output(["git", "--version"], text=True).strip(),
    }
    if sys.platform == "darwin":
        import plistlib

        device = (
            subprocess.check_output(["df", "-P", str(path)], text=True).splitlines()[-1].split()[0]
        )
        info = plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist", device]))
        result["storage"] = {
            key: info.get(key)
            for key in (
                "FilesystemType",
                "FilesystemName",
                "SolidState",
                "DeviceInternal",
                "BusProtocol",
                "AllocationBlockSize",
                "DeviceBlockSize",
            )
        }
    else:
        result["storage"] = {"note": "请补充设备类型及文件系统，不自动推断 HDD"}
    return result


class ResearchRun:
    def __init__(self, path: Path, mode: str, instrument: bool = True):
        self.path = path
        self.mode = mode
        self.instrument = instrument
        self.repo = path / "repo"
        self.repo.mkdir(parents=True)
        (path / "calls").mkdir()
        self.commands: list[dict] = []
        self.snapshots: dict = {}

    def run(self, *args: str, fail: bool | None = False) -> subprocess.CompletedProcess:
        command = list(args)
        if args[0] == "dvc":
            if self.instrument:
                profile_path = self.path / "calls" / f"{len(self.commands):02d}.json"
                command = [
                    sys.executable,
                    "-m",
                    "dvc_predict.instrument",
                    str(profile_path),
                    *args[1:],
                ]
            else:
                command = [sys.executable, "-m", "dvc", *args[1:]]
        start = time.perf_counter()
        completed = subprocess.run(
            command,
            cwd=self.repo,
            capture_output=True,
            text=True,
            env={**os.environ, "DVC_NO_ANALYTICS": "1", "DVC_NO_ANALYTICS_ENDPOINT": "1"},
            timeout=60,
        )
        self.commands.append(
            {
                "command": list(args),
                "returncode": completed.returncode,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
                "host_elapsed_s": time.perf_counter() - start,
            }
        )
        write_json(self.path / "commands.json", self.commands)
        if fail is not None and (completed.returncode != 0) != fail:
            raise RuntimeError(f"命令结果不符合预期：{args}\n{completed.stderr}")
        return completed

    def commit(self, name: str) -> None:
        self.run(
            "git", "add", ".dvc/config", ".dvc/.gitignore", ".dvcignore", ".gitignore", "data.dvc"
        )
        self.run("git", "-c", "commit.gpgsign=false", "commit", "-m", f"数据版本 {name}")
        self.run("git", "tag", name)

    def snapshot(self, name: str) -> dict:
        root = self.repo / ".dvc/cache/files/md5"
        objects = {}
        if root.exists():
            for obj in sorted(root.glob("*/*")):
                if not obj.is_file():
                    continue
                oid = obj.parent.name + obj.name
                payload = obj.read_bytes()
                if digest(payload) != oid.removesuffix(".dir"):
                    raise AssertionError(f"缓存对象校验失败：{oid}")
                objects[oid] = {"size": len(payload)}
                if oid.endswith(".dir"):
                    objects[oid]["entries"] = json.loads(payload)
        files = {}
        for file in sorted((self.repo / "data").rglob("*")):
            if not file.is_file():
                continue
            payload = file.read_bytes()
            oid = digest(payload)
            cache = root / oid[:2] / oid[2:]
            file_stat = file.stat()
            files[file.relative_to(self.repo / "data").as_posix()] = {
                "oid": oid,
                "size": len(payload),
                "inode": file_stat.st_ino,
                "device": file_stat.st_dev,
                "nlink": file_stat.st_nlink,
                "symlink": file.is_symlink(),
                "link_target": os.readlink(file) if file.is_symlink() else None,
                "same_inode_as_cache": cache.exists() and os.path.samestat(file_stat, cache.stat()),
                "read_only": not bool(file_stat.st_mode & stat.S_IWUSR),
            }
        metadata = yaml.safe_load((self.repo / "data.dvc").read_text())
        result = {"metadata": metadata, "objects": objects, "files": files}
        self.snapshots[name] = result
        write_json(self.path / "snapshots.json", self.snapshots)
        return result

    def initialize(self) -> None:
        self.run("git", "init", "-b", "main")
        self.run("git", "config", "user.name", "DVC 实验")
        self.run("git", "config", "user.email", "experiment@example.invalid")
        self.run("dvc", "init")
        self.run("dvc", "config", "cache.type", self.mode)
        self.run("dvc", "config", "core.analytics", "false")

    def execute(self) -> dict:
        self.initialize()
        data = self.repo / "data"
        data.mkdir()
        generator = random.Random(20261210)
        initial = {
            name: generator.randbytes(size)
            for name, size in (
                ("alpha.bin", 32768),
                ("beta.bin", 65536),
                ("shared.bin", 8192),
            )
        }
        for name, payload in initial.items():
            (data / name).write_bytes(payload)
        self.run("dvc", "add", "data")
        self.commit("v1")
        v1 = self.snapshot("v1")
        self.run("dvc", "unprotect", "data/alpha.bin")
        (data / "alpha.bin").write_bytes(generator.randbytes(32768))
        self.run("dvc", "add", "data")
        self.commit("v2")
        v2 = self.snapshot("v2")
        # 对照内容哈希，避免仅凭命令成功就宣布恢复正确。
        self.run("git", "checkout", "v1")
        self.run("dvc", "checkout")
        restored_v1 = self.snapshot("restored_v1")
        assert {k: v["oid"] for k, v in restored_v1["files"].items()} == {
            k: v["oid"] for k, v in v1["files"].items()
        }
        self.run("git", "checkout", "main")
        self.run("dvc", "checkout")
        restored_v2 = self.snapshot("restored_v2")
        assert {k: v["oid"] for k, v in restored_v2["files"].items()} == {
            k: v["oid"] for k, v in v2["files"].items()
        }
        self.run("dvc", "status")
        self.run("dvc", "gc", "--all-commits", "--force")
        all_commits = self.snapshot("gc_all_commits")
        assert set(all_commits["objects"]) == set(v2["objects"])
        self.run("dvc", "gc", "--workspace", "--force")
        workspace = self.snapshot("gc_workspace")
        self.run("git", "checkout", "v1")
        attempt = self.run("dvc", "checkout", fail=None)
        restored_after_gc = {
            name: (data / name).exists() and digest((data / name).read_bytes()) == record["oid"]
            for name, record in v1["files"].items()
        }
        assert not all(restored_after_gc.values())
        self.run("git", "checkout", "main")
        self.run("dvc", "checkout")
        final_v2 = self.snapshot("final_v2")
        assert {k: v["oid"] for k, v in final_v2["files"].items()} == {
            k: v["oid"] for k, v in v2["files"].items()
        }
        a = {f["oid"] for f in v1["files"].values()}
        b = {f["oid"] for f in v2["files"].values()}
        return {
            "mode": self.mode,
            "v1_objects": len(v1["objects"]),
            "v2_objects": len(v2["objects"]),
            "shared_data_objects": sorted(a & b),
            "historical_only_data_objects": sorted(a - b),
            "gc_workspace_removed": sorted(set(v2["objects"]) - set(workspace["objects"])),
            "v1_restore_verified": True,
            "v2_restore_verified": True,
            "workspace_gc_breaks_v1_restore": True,
            "checkout_after_gc_returncode": attempt.returncode,
            "checkout_after_gc_content_matches": restored_after_gc,
            "link_observation": v2["files"]["alpha.bin"],
            "reflink_extent_sharing": "未采集物理区段映射；函数调用不等于区段映射",
        }


def research(output: Path, modes: list[str], *, instrument: bool = True) -> dict:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "environment.json", environment(output))
    results = []
    for mode in modes:
        print(f"验证链接模式：{mode}", flush=True)
        results.append(ResearchRun(output / mode, mode, instrument=instrument).execute())
    write_json(output / "summary.json", results)
    print(f"证据已保存：{output}", flush=True)
    return {"modes": results}
