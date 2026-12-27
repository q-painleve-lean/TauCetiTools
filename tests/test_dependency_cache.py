"""dependency-cache-get.py: pinned upstream packages' outputs from their own public Lake caches.

The properties that matter:

* each `[[upstreams]]` entry with cache endpoints is asked, through lake-cache-get.sh, for exactly
  the revision lake-manifest.json pins, as that package and repository;
* the offline build needs a nonempty dependency cache with at most 100 missing mappings;
* entries without endpoints, or whose manifest source or revision does not match, are not fetched;
* pr-build runs the step before the offline build, outside the root package's own cache gate.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tauceti_tools.project import parse
from tauceti_tools.scaffold import initial_configuration
from tauceti_tools.templates import materialize

ROOT = Path(__file__).resolve().parents[1]
REV = "0123456789abcdef0123456789abcdef01234567"
UPSTREAM = {"repo": "dep/Upstream", "package": "Upstream", "cache_artifact_url": "https://cache.example/artifacts",
            "cache_revision_url": "https://cache.example/revisions"}

# A stand-in `lake`: records its argv and the service config; `--rev=<sha>` hits only for $FAKE_PUBLISHED.
FAKE_LAKE = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_LAKE_ARGV"
cat "$LAKE_CONFIG" >> "$FAKE_LAKE_CONFIG"
case "${*: -1}" in
  --rev=*)
    rev="${*: -1}"; rev="${rev#--rev=}"
    if [ "$rev" = "${FAKE_PUBLISHED:-}" ]; then
      mkdir -p .lake/cache/outputs/Upstream .lake/cache/artifacts
      echo '{"data":"aaaaaaaaaaaaaaaa.ltar"}' > .lake/cache/outputs/Upstream/aaaaaaaaaaaaaaaa.json
      : > .lake/cache/artifacts/aaaaaaaaaaaaaaaa.ltar
      exit 0
    fi
    echo "error: outputs not found for revision $rev"; exit 1 ;;
  --max-revs=*)
    echo "error: no outputs found in 1 revisions from HEAD"; exit 1 ;;
esac
exit 2
"""


KEPT, DROPPED = "a" * 16, "b" * 16
# A stand-in `lake` whose transfers never complete: it installs KEPT's artifact and both mappings,
# but never DROPPED's artifact.
PARTIAL_LAKE = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_LAKE_ARGV"
mkdir -p .lake/cache/outputs/Upstream .lake/cache/artifacts
for h in """ + KEPT + " " + DROPPED + r"""; do
  printf '{"schemaVersion":"2026-02-25","data":"%s.ltar"}' "$h" > ".lake/cache/outputs/Upstream/$h.json"
done
: > .lake/cache/artifacts/""" + KEPT + r""".ltar
echo "error: failed to download some artifacts"
exit 1
"""


class DependencyCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        config = parse(initial_configuration("one/Project", "human").encode())
        materialize(config, self.root / "scripts")
        (self.root / "pr").mkdir()
        self.manifest({"name": "Upstream", "url": "https://github.com/dep/Upstream.git", "rev": REV})
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "lake").write_text(FAKE_LAKE)
        (bin_dir / "lake").chmod(0o755)
        (bin_dir / "sleep").write_text(f"#!/bin/sh\necho \"$1\" >> {self.root / 'sleeps'}\nexit 0\n")
        (bin_dir / "sleep").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", RUNNER_TEMP=str(self.root),
                        FAKE_LAKE_ARGV=str(self.root / "argv"), FAKE_LAKE_CONFIG=str(self.root / "config"),
                        GITHUB_ENV=str(self.root / "env"))
        for name in ("LAKE_CACHE_BASE_REV", "LAKE_CACHE_MAX_REVS", "LAKE_CACHE_PACKAGE", "TAUCETI_CACHE_REPOSITORY"):
            self.env.pop(name, None)

    def tearDown(self):
        self._tmp.cleanup()

    def manifest(self, *packages):
        (self.root / "pr/lake-manifest.json").write_text(json.dumps({"packages": list(packages)}))

    def run_get(self, upstreams, *, success=True, **env):
        result = subprocess.run(["python3", str(self.root / "scripts/dependency-cache-get.py"), "pr"],
                                cwd=self.root, env=dict(self.env, TAUCETI_UPSTREAMS=json.dumps(upstreams), **env),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        read = lambda name: (self.root / name).read_text() if (self.root / name).exists() else ""
        return result.stdout + result.stderr, read("argv").splitlines(), read("env"), read("config")

    def test_hit_fetches_the_pinned_revision_and_enables_the_cache(self):
        out, argv, github_env, config = self.run_get([UPSTREAM], FAKE_PUBLISHED=REV)
        self.assertEqual(argv, [f"cache get --service tauceti-public --repo dep/Upstream --package=Upstream --rev={REV}"])
        self.assertIn('artifactEndpoint = "https://cache.example/artifacts"', config)
        self.assertIn('revisionEndpoint = "https://cache.example/revisions"', config)
        cache = (self.root / "pr/.lake/cache").resolve()
        self.assertEqual(github_env.splitlines(),
                         [f"LAKE_CACHE_DIR={cache}", "LAKE_ARTIFACT_CACHE=true", "LAKE_RESTORE_ARTIFACTS=true"])

    def test_miss_stops_before_build_without_walking_to_a_different_revision(self):
        out, argv, github_env, _ = self.run_get([UPSTREAM], success=False)
        self.assertEqual(len(argv), 1)
        self.assertIn("no cache for pinned revision", out)
        self.assertEqual(github_env, "")

    def test_missing_mapping_limit_after_retries(self):
        (self.root / "bin/lake").write_text(PARTIAL_LAKE)
        outputs = self.root / "pr/.lake/cache/outputs/Upstream"
        outputs.mkdir(parents=True)
        for missing in (100, 101):
            with self.subTest(missing=missing):
                (self.root / "env").unlink(missing_ok=True)
                # The fake Lake writes one more missing mapping on every attempt.
                for i in range(missing - 1):
                    (outputs / f"{i:016x}.json").write_text('{"data":"cccccccccccccccc.ltar"}')
                out, _, github_env, _ = self.run_get([UPSTREAM], success=missing <= 100)
                if missing == 100:
                    self.assertIn("dropped 100", out)
                    self.assertIn("LAKE_ARTIFACT_CACHE=true", github_env)
                else:
                    self.assertIn("missing 101 (limit 100)", out)
                    self.assertEqual(github_env, "")
                self.assertTrue((outputs / f"{KEPT}.json").is_file())

    def test_challenge_exhaustion_above_limit_stops_before_build(self):
        challenge = "error: status code: 403 <title>Just a moment...</title>"
        (self.root / "bin/lake").write_text(PARTIAL_LAKE.replace("error: failed to download some artifacts", challenge))
        outputs = self.root / "pr/.lake/cache/outputs/Upstream"
        outputs.mkdir(parents=True)
        for i in range(100):
            (outputs / f"{i:016x}.json").write_text('{"data":"cccccccccccccccc.ltar"}')
        out, argv, github_env, _ = self.run_get([UPSTREAM], success=False)
        self.assertEqual(len(argv), 4, out)
        self.assertEqual((self.root / "sleeps").read_text().split(), ["60", "120", "240"])
        self.assertIn("missing 101 (limit 100)", out)
        self.assertNotIn("incremental build enabled", out)
        self.assertEqual(github_env, "")
        self.assertTrue((outputs / f"{DROPPED}.json").exists())

    def test_empty_dependency_cache_fails_even_with_a_warm_root_cache(self):
        cache = self.root / "pr/.lake/cache"
        other = cache / "outputs/Project"
        other.mkdir(parents=True)
        (cache / "artifacts").mkdir()
        (other / "root.json").write_text('{"data":"aaaaaaaaaaaaaaaa.ltar"}')
        (cache / "artifacts/aaaaaaaaaaaaaaaa.ltar").touch()
        for code in (0, 1):
            with self.subTest(code=code):
                (self.root / "bin/lake").write_text(f"#!/bin/sh\nexit {code}\n")
                out, _, github_env, _ = self.run_get([UPSTREAM], success=False)
                self.assertIn("kept 0", out)
                self.assertEqual(github_env, "")

    def test_all_missing_fails_even_below_limit(self):
        (self.root / "bin/lake").write_text(PARTIAL_LAKE.replace(": > .lake/cache/artifacts/", "# "))
        out, _, github_env, _ = self.run_get([UPSTREAM], success=False)
        self.assertIn("kept 0, missing 2", out)
        self.assertEqual(github_env, "")

    def test_incomplete_transfer_keeps_verified_artifacts_and_drops_only_missing_mappings(self):
        # Every attempt installs one verified artifact but never the other, as when a CDN keeps
        # refusing some downloads.
        (self.root / "bin/lake").write_text(PARTIAL_LAKE)
        out, argv, github_env, _ = self.run_get([UPSTREAM])
        self.assertEqual(len(argv), 8, out)
        sleeps = (self.root / "sleeps").read_text().split()
        self.assertEqual(sleeps, ["30", "60", "120", "120", "120", "120", "120"])
        self.assertIn("dropped 1 whose artifacts are missing", out)
        outputs = self.root / "pr/.lake/cache/outputs/Upstream"
        self.assertTrue((outputs / f"{KEPT}.json").exists())
        self.assertFalse((outputs / f"{DROPPED}.json").exists())
        self.assertTrue((self.root / f"pr/.lake/cache/artifacts/{KEPT}.ltar").exists())
        self.assertIn("LAKE_ARTIFACT_CACHE=true", github_env)
        self.assertNotIn("LAKE_ARTIFACT_CACHE=false", github_env)

    def test_root_cache_still_discards_an_incomplete_transfer_by_default(self):
        (self.root / "bin/lake").write_text(PARTIAL_LAKE)
        (self.root / "pr/.lake/cache").mkdir(parents=True)
        result = subprocess.run(["bash", str(self.root / "scripts/lake-cache-get.sh"), "pr"], cwd=self.root,
                                env=dict(self.env, LAKE_CACHE_MAX_REVS="1"), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len((self.root / "argv").read_text().splitlines()), 3)
        self.assertIn("LAKE_ARTIFACT_CACHE=false", (self.root / "env").read_text())
        self.assertFalse((self.root / "pr/.lake/cache/outputs").exists())

    def test_upstreams_without_cache_endpoints_are_not_fetched(self):
        out, argv, github_env, _ = self.run_get([{"repo": "dep/Upstream", "package": "Upstream"}])
        self.assertEqual((argv, github_env), ([], ""))

    def test_mismatched_manifest_or_endpoint_is_not_fetched(self):
        for upstream, package in (
            (UPSTREAM, {"name": "Upstream", "url": "https://github.com/other/Upstream", "rev": REV}),
            (UPSTREAM, {"name": "Upstream", "url": "https://github.com/dep/Upstream", "rev": "main"}),
            ({**UPSTREAM, "cache_artifact_url": "http://cache.example/artifacts"},
             {"name": "Upstream", "url": "https://github.com/dep/Upstream", "rev": REV}),
            ({**UPSTREAM, "cache_revision_url": 'https://cache.example/"x'},
             {"name": "Upstream", "url": "https://github.com/dep/Upstream", "rev": REV}),
        ):
            with self.subTest(upstream=upstream, package=package):
                self.manifest(package)
                out, argv, github_env, _ = self.run_get([upstream], FAKE_PUBLISHED=REV, success=False)
                self.assertEqual((argv, github_env), ([], ""))
                self.assertIn("::error::", out)

    def test_pr_build_fetches_dependencies_before_the_offline_build(self):
        steps = yaml.safe_load((ROOT / ".github/workflows/pr-build.yml").read_text())["jobs"]["sandboxed-build"]["steps"]
        runs = [step.get("run", "") for step in steps]
        fetch = next(i for i, run in enumerate(runs) if "dependency-cache-get.py pr" in run)
        build = next(i for i, step in enumerate(steps) if step.get("env", {}).get("SANDBOX_PHASE") == "build")
        self.assertLess(fetch, build)
        condition = steps[fetch]["if"]
        self.assertIn("env.INFRA != '1'", condition)
        self.assertNotIn("TAUCETI_CACHE_ENABLED", condition)


if __name__ == "__main__":
    unittest.main()
