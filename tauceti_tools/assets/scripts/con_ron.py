"""Replay a merge group's freshly compiled modules and their imports in one kernel process."""
import os
import subprocess
import sys
from pathlib import Path


def main(manifest: Path) -> int:
    modules = sorted(set(manifest.read_text().splitlines()))
    if not modules:
        print("con-ron: no project modules compiled")
        return 0
    lib = Path(".lake/build/lib/lean")
    for module in modules:
        parts = module.split(".")
        if parts[0] != "TauCeti" or not all(part.isidentifier() for part in parts):
            raise ValueError(f"invalid project module {module!r}")
        stem = lib.joinpath(*parts)
        for suffix in (".olean", ".olean.server", ".olean.private"):
            path = Path(str(stem) + suffix)
            if not path.is_file() or path.stat().st_size == 0:
                raise ValueError(f"missing compiler output: {path}")
    checker = Path(os.environ["WATCHDOG_TOOLCHAIN"]) / "bin/con-ron"
    print(f"con-ron: verifying {len(modules)} project modules and their imports", flush=True)
    return subprocess.run([
        "timeout", "--kill-after=30", "3000", checker, "--verified", "--jobs=4",
        "--olean", "--search-path=" + os.environ["LEAN_PATH"], *modules,
    ]).returncode


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
