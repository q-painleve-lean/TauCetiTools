"""The opt-in merge-group build must never succeed with a failed or incomplete replay."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from tauceti_tools.project import load
from tauceti_tools.scaffold import initial_configuration
from tauceti_tools.templates import materialize

ROOT = Path(__file__).resolve().parents[1]


def executable(path, body):
    path.write_text("#!/bin/bash\nset -eu\n" + body)
    path.chmod(0o755)


class MergeGroupKernel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = self.root / "tauceti.toml"
        text = initial_configuration("one/Project", "human")
        config.write_text(text)
        self.assertEqual(load(str(config)).environment()["TAUCETI_MERGE_GROUP_CON_RON"], "")
        config.write_text(text.replace("[features]", "[features]\nmerge_group_con_ron = true"))
        project = load(str(config))
        self.assertEqual(project.environment()["TAUCETI_MERGE_GROUP_CON_RON"], "1")
        self.scripts = self.root / "trusted"
        materialize(project, self.scripts)
        (self.root / ".lake/tmp").mkdir(parents=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "lean").write_bytes((self.scripts / "perf/lean-watchdog.sh").read_bytes())
        (self.bin / "lean").chmod(0o755)
        executable(self.bin / "lean-real", 'echo "$*" >> lean.calls\n')
        executable(self.bin / "con-ron", 'echo "$*" >> replay.calls\nexit "${REJECT:-0}"\n')
        # Simulate one cached dependency and a cold root build or repair. Use the actual watchdog,
        # thread-exhaustion filter, phase loop, module collection and con-ron invocation.
        executable(self.bin / "lake", r'''
if [ "$1" = env ]; then shift; exec "$@"; fi
test "$1" = build
test "$2" = --iofail
[ -z "${CACHED:-}" ] || exit 0
lean "$PWD/.lake/packages/Dep/Dep/Lib.lean" -o dependency.olean
lean --version
for name in Z A; do
  out=".lake/build/lib/lean/Project/$name.olean"
  mkdir -p "$(dirname "$out")"
  lean "$PWD/Project/$name.lean" -o "$PWD/$out"
  echo "✔ [3/9] Built Project.$name (1s)"
  for ext in '' .server .private; do echo body > "$out$ext"; done
done
if [ -n "${TRUNCATE:-}" ]; then : > "$TAUCETI_REPLAY_LIST"; fi
if [ -n "${MISSING:-}" ]; then : > "$out.private"; fi
exit "${FAIL_BUILD:-0}"
''')
        (self.scripts / "lake_output_check.py").write_text("""
import os
from pathlib import Path
if os.getenv('REPAIR') and not Path('retried').exists():
    Path('retried').touch()
    raise SystemExit(3)
""")

    def build(self, **overrides):
        env = dict(os.environ, PATH=str(self.bin)+":"+os.environ["PATH"], IS_BATCH="true",
                   MERGE_GROUP_CON_RON="1", LINT_DRIVER_EXE="/bin/true", WATCHDOG_TOOLCHAIN=str(self.root),
                   LEAN_PATH="first:second", TAUCETI_PROJECT_ROOT=str(self.root),
                   TAUCETI_TRUSTED_SCRIPTS=str(self.scripts), STAGE_LAKE_CACHE="", ATTESTED_BUILD="")
        env.update(overrides)
        return subprocess.run(["bash", self.scripts / "sandbox-build.sh", "build"], cwd=self.root,
                              env=env, text=True, capture_output=True)

    def test_one_verified_invocation_including_retries(self):
        result = self.build(REPAIR="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "replay.calls").read_text().splitlines(),
                         ["--verified --jobs=4 --olean --search-path=first:second Project.A Project.Z"])
        calls = (self.root / "lean.calls").read_text().splitlines()
        self.assertEqual(len(calls), 8)
        for call in calls:
            self.assertEqual("-Ddebug.skipKernelTC=true" in call, "/Project/" in call)
        self.assertFalse((self.root / ".lake/con-ron.pending").exists())

    def test_rejection_remains_pending_on_warm_retry(self):
        self.assertEqual(self.build(REJECT="1").returncode, 1)
        self.assertTrue((self.root / ".lake/con-ron.pending").exists())
        self.assertEqual(self.build(CACHED="1", REJECT="1").returncode, 1)
        self.assertEqual(len((self.root / "replay.calls").read_text().splitlines()), 2)
        self.assertNotEqual(self.build(CACHED="1", MERGE_GROUP_CON_RON="").returncode, 0)

    def test_cache_hit_and_failed_build_do_not_invoke_checker(self):
        self.assertEqual(self.build(CACHED="1").returncode, 0)
        self.assertEqual(self.build(FAIL_BUILD="5").returncode, 5)
        self.assertFalse((self.root / "replay.calls").exists())

    def test_missing_manifest_entries_block_a_successful_build(self):
        result = self.build(TRUNCATE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kernel replay is missing compiled modules", result.stdout)
        self.assertFalse((self.root / "replay.calls").exists())

    def test_missing_private_proof_is_fatal(self):
        result = self.build(MISSING="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing compiler output", result.stderr)
        self.assertFalse((self.root / "replay.calls").exists())

    def test_no_deferral_on_pr_or_publication(self):
        for env in ({"IS_BATCH": ""}, {"STAGE_LAKE_CACHE": "1"}, {"MERGE_GROUP_CON_RON": ""}):
            result = self.build(**env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("skipKernelTC", (self.root / "lean.calls").read_text())
        self.assertFalse((self.root / "replay.calls").exists())

    def test_workflow_requires_queue_nightly_and_nonpublication(self):
        steps = yaml.safe_load((ROOT / ".github/workflows/pr-build.yml").read_text())["jobs"]["sandboxed-build"]["steps"]
        body = next(s["run"] for s in steps if s.get("id") == "sandbox_build")
        gate = body[body.index("replay="):body.index("export TAUCETI_PROJECT_ROOT")]
        for term in ("GITHUB_EVENT_NAME", "merge_group", "TAUCETI_MERGE_GROUP_CON_RON",
                     "TAUCETI_NIGHTLY_VERIFY", "STAGE_LAKE_CACHE", "CI_STANDARD_KERNEL"):
            self.assertIn(term, gate)
        self.assertIn('--setenv MERGE_GROUP_CON_RON "$replay"', body)
