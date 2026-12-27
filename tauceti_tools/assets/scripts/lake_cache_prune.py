#!/usr/bin/env python3
"""Drop Lake cache mappings whose artifacts never arrived, keeping every verified artifact.

Usage: python3 scripts/lake_cache_prune.py <project>/.lake/cache [dependency]

lake-cache-get.sh checks the pinned dependency after the last attempt. The root CI bundle
uses the unrestricted form. Lake installs an artifact only after verifying its hash, so every artifact
file present is sound; a mapping record (outputs/<scope>/<input hash>.json) that names an absent
artifact would be unresolvable and fail the offline build under `--iofail`. Removing exactly those
records makes Lake treat the affected modules as cache misses and build them from source, while
the rest of the package still restores from the cache. A record this cannot read is removed too.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys

ARTIFACT = re.compile(r"[0-9a-f]{16}(?:\.[A-Za-z0-9.]+)?")
MAX_MISSING = 100


def references(value):
    """Artifact names a mapping record refers to: its archive, or the hashes in its descriptors."""
    if isinstance(value, str):
        return [value] if ARTIFACT.fullmatch(value) else []
    if isinstance(value, dict):
        return [name for item in value.values() for name in references(item)]
    if isinstance(value, list):
        return [name for item in value for name in references(item)]
    return []


def present(artifacts: Path, name: str) -> bool:
    if (artifacts / name).is_file():
        return True
    return "." not in name and any(path.is_file() for path in artifacts.glob(name + ".*"))


def prune(cache: Path, dependency: str | None = None) -> tuple[int, int]:
    """Count usable and missing mappings. Only prune caches eligible for a build."""
    artifacts = cache / "artifacts"
    kept = 0
    missing = []
    outputs = cache / "outputs"
    if dependency is None:
        records = outputs.glob("*/*.json")
    else:
        if not dependency or dependency in (".", "..") or Path(dependency).name != dependency:
            raise ValueError("invalid dependency cache scope")
        records = (outputs / dependency).glob("*.json")
    for record in sorted(records):
        try:
            names = references(json.loads(record.read_text()).get("data"))
        except (OSError, ValueError, AttributeError):
            names = []
        if names and all(present(artifacts, name) for name in names):
            kept += 1
        else:
            missing.append(record)
    if dependency is None or (kept and len(missing) <= MAX_MISSING):
        for record in missing:
            record.unlink(missing_ok=True)
    return kept, len(missing)


def main(cache: Path, dependency: str | None = None) -> int:
    kept, removed = prune(cache, dependency)
    if dependency is not None and (not kept or removed > MAX_MISSING):
        print(f"::error::{dependency} cache unavailable or incomplete: kept {kept}, missing {removed} "
              f"(limit {MAX_MISSING}). Stopping before the offline build.", flush=True)
        return 1
    print(f"Lake cache: kept {kept} mappings with verified artifacts; dropped {removed} whose artifacts "
          "are missing", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), *sys.argv[2:]))
