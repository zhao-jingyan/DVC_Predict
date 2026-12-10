"""在固定 Docker 环境中构建并验证上游 DiskSim，保存本次构建与运行证据。"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(command: list[str], log: Path, timeout: int = 900, check: bool = True) -> int:
    with log.open("w") as stream:
        result = subprocess.run(command, cwd=ROOT, stdout=stream, stderr=stream, timeout=timeout)
    if result.returncode and check:
        raise RuntimeError(f"执行失败，退出码 {result.returncode}；详见 {log}")
    return result.returncode


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", default="dvc-predict-disksim:4.0")
    parser.add_argument("--skip-build", action="store_true", help="复用镜像，仍保存实际镜像 ID")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    run(
        ["docker", "info", "--format", "{{.ServerVersion}} {{.OSType}} {{.Architecture}}"],
        output / "docker.log",
        timeout=20,
    )
    context = ROOT / "docker/disksim"
    if not args.skip_build:
        run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                "--progress",
                "plain",
                "-t",
                args.image,
                str(context),
            ],
            output / "build.log",
        )
    metadata = json.loads(
        subprocess.check_output(["docker", "image", "inspect", args.image], text=True)
    )[0]
    if metadata["Architecture"] != "amd64" or metadata["Os"] != "linux":
        raise RuntimeError("验证镜像必须采用 linux/amd64 架构")
    (output / "image.json").write_text(json.dumps(metadata, indent=2) + "\n")
    validation = output / "validation"
    validation.mkdir()
    container_name = f"dvc-predict-validation-{output.name}"
    try:
        validation_code = run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name,
                "--platform",
                "linux/amd64",
                "--network",
                "none",
                "--cpus",
                "2",
                "--memory",
                "1g",
                "--mount",
                f"type=bind,src={validation},dst=/results",
                metadata["Id"],
            ],
            output / "validation.log",
            check=False,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, timeout=20)
        raise
    summary = json.loads((validation / "summary.json").read_text())
    summary["image_id"] = metadata["Id"]
    summary["image_platform"] = "linux/amd64"
    summary["working_recipe_sha256"] = {
        name: hashlib.sha256((context / name).read_bytes()).hexdigest()
        for name in ("Dockerfile", "compat.h", "validate.py")
    }
    summary["packages_sha256"] = hashlib.sha256(
        (validation / "packages.tsv").read_bytes()
    ).hexdigest()
    summary["compiler"] = (validation / "compiler.txt").read_text().splitlines()[0]
    (output / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    print(f"上游验证：通过 {summary['passed']}/{summary['total']}；证据：{output}")
    raise SystemExit(validation_code)


if __name__ == "__main__":
    main()
