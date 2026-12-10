"""验证采集器不丢短读、不把共享对象误标为历史独占。"""

import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from dvc_predict.workload import Journal, application, labels, read_request, select_versions


def make_case(tmp_path, payload=b"abcdefghijk"):
    oid = hashlib.md5(payload).hexdigest()
    cache = tmp_path / ".dvc/cache/files/md5" / oid[:2] / oid[2:]
    cache.parent.mkdir(parents=True)
    cache.write_bytes(payload)
    work = tmp_path / "data/nested/a.bin"
    work.parent.mkdir(parents=True)
    os.link(cache, work)
    snapshot = {"files": {"nested/a.bin": {"oid": oid, "size": len(payload)}}}
    return SimpleNamespace(repo=tmp_path), snapshot, work


def test_short_reads_are_preserved(tmp_path, monkeypatch):
    run, snapshot, _ = make_case(tmp_path)
    original = os.pread
    monkeypatch.setattr(
        os, "pread", lambda fd, length, offset: original(fd, min(length, 3), offset)
    )
    journal = Journal(tmp_path / "events.jsonl")
    try:
        result = application(run, snapshot, journal, "v1")
    finally:
        journal.stream.close()
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert [e["offset"] for e in events] == [0, 3, 6, 9]
    assert [e["returned_bytes"] for e in events] == [3, 3, 3, 2]
    assert result["bytes"] == 11
    assert result["transcript_sha256"] == hashlib.sha256(b"abcdefghijk").hexdigest()


def test_rejects_workspace_copy(tmp_path):
    run, snapshot, work = make_case(tmp_path)
    work.unlink()
    work.write_bytes(b"abcdefghijk")
    journal = Journal(tmp_path / "events.jsonl")
    try:
        with pytest.raises(AssertionError, match="共享 inode"):
            application(run, snapshot, journal, "v1")
    finally:
        journal.stream.close()
    assert (tmp_path / "events.jsonl").read_text() == ""


def test_truncation_retains_failed_read(tmp_path):
    _, _, work = make_case(tmp_path)
    work.write_bytes(b"")
    # 提前 EOF 不能当作成功读取，失败阶段和零字节事件都必须保留。
    journal = Journal(tmp_path / "events.jsonl")
    try:
        with pytest.raises(OSError, match="提前结束"):
            with journal.stage("scan"), work.open("rb") as stream:
                read_request(
                    stream.fileno(),
                    journal,
                    version="v1",
                    name="nested/a.bin",
                    oid="unused",
                    offset=0,
                    length=11,
                )
    finally:
        journal.stream.close()
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert events[1]["returned_bytes"] == 0
    assert events[-1]["success"] is False


def test_reference_labels_follow_active_version():
    versions = {
        "v1": {
            "metadata": {"outs": [{"md5": "old.dir"}]},
            "files": {"a": {"oid": "old"}, "b": {"oid": "shared"}},
        },
        "v2": {"metadata": {"outs": [{"md5": "new.dir"}]}, "files": {"b": {"oid": "shared"}}},
    }
    result = labels(versions, "v2")
    assert result["old"]["active_refs"] == []
    assert result["old"]["historical_refs"] == ["v1"]
    assert result["shared"] == {"active_refs": ["v2"], "historical_refs": ["v1"], "shared": True}
    assert result["old.dir"]["historical_refs"] == ["v1"]
    assert labels(versions, "v1")["old"]["active_refs"] == ["v1"]
    with pytest.raises(ValueError):
        labels(versions, "v3")


def test_churn_has_disjoint_replacements_and_shared_input():
    files = {f"{number:03}.jpg": {"oid": str(number), "size": number + 1} for number in range(30)}
    versions = select_versions(files, "churn")
    old, new = set(versions["v1"]), set(versions["v2"])
    assert len(old & new) == 24
    assert old - new == {"000.jpg", "010.jpg", "020.jpg"}
    assert new - old == {"001.jpg", "011.jpg", "021.jpg"}
    assert old | new == set(files)
    assert len(files) == 30
    subset = select_versions(files, "subset")
    assert set(subset["v1"]) == set(files)
    assert set(subset["v2"]) < set(subset["v1"])
