"""记录真实 DVC 命令的主线程调用位置，不修改 DVC 源码。"""

import hashlib
import json
import os
import sys
from collections import Counter
from functools import wraps
from pathlib import Path


def main() -> None:
    destination = Path(sys.argv[1])
    arguments = sys.argv[2:]
    from dvc.cli import main as dvc_main
    from dvc_objects.fs import system

    counts: Counter = Counter()
    links = []

    def observe(function, operation):
        @wraps(function)
        def wrapped(source, target):
            record = {
                "operation": operation,
                "source": os.path.relpath(source),
                "target": os.path.relpath(target),
            }
            links.append(record)
            try:
                result = function(source, target)
            except OSError as error:
                record.update(success=False, errno=error.errno)
                raise
            else:
                record["success"] = True
                return result

        return wrapped

    originals = {name: getattr(system, name) for name in ("reflink", "hardlink", "symlink")}
    for name, function in originals.items():
        setattr(system, name, observe(function, name))
    names = {
        "add",
        "save",
        "commit",
        "build",
        "transfer",
        "checkout",
        "_checkout_file",
        "_try_links",
        "_link",
        "gc",
        "reflink",
        "hardlink",
        "symlink",
        "copy",
        "copyfile",
        "unprotect",
        "_reflink",
        "_copy",
        "_build_tree",
        "_build_file",
    }

    def profile(frame, event, _argument):
        if event != "call":
            return
        module = frame.f_globals.get("__name__", "")
        code = frame.f_code
        if module.startswith(("dvc.", "dvc_data.", "dvc_objects.")) and code.co_name in names:
            counts[(module, code.co_qualname, code.co_filename, code.co_firstlineno)] += 1

    sys.setprofile(profile)
    try:
        result = dvc_main(arguments)
    finally:
        sys.setprofile(None)
        for name, function in originals.items():
            setattr(system, name, function)
        rows = []
        for (module, function, filename, line), count in sorted(counts.items()):
            rows.append(
                {
                    "module": module,
                    "function": function,
                    "line": line,
                    "calls": count,
                    "source_sha256": hashlib.sha256(Path(filename).read_bytes()).hexdigest(),
                }
            )
        destination.write_text(json.dumps(rows, indent=2) + "\n")
        destination.with_suffix(".links.json").write_text(json.dumps(links, indent=2) + "\n")
    raise SystemExit(result)


if __name__ == "__main__":
    main()
