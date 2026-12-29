"""The opt-in CI build must never succeed with a failed or incomplete replay."""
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


class CIKernel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = self.root / "tauceti.toml"
        text = initial_configuration("one/Project", "human")
        config.write_text(text)
        self.assertEqual(load(str(config)).environment()["TAUCETI_CI_CON_RON"], "")
        config.write_text(text.replace("[features]", "[features]\nci_con_ron = true"))
        opted = config.read_text()
        nightly = opted.replace("security_audit = false", "security_audit = true")
        bundle = opted.replace("[services.cache]", "[services.cache]\nci_bundle = true")
        for partial in (opted, nightly, bundle):
            config.write_text(partial)
            self.assertEqual(load(str(config)).environment()["TAUCETI_CI_CON_RON"], "")
        config.write_text(bundle.replace("security_audit = false", "security_audit = true"))
        project = load(str(config))
        self.assertEqual(project.environment()["TAUCETI_CI_CON_RON"], "1")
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
if [ -n "${MAIN:-}" ]; then test "$#" = 1; else test "$2" = --iofail; fi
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
                   TAUCETI_CI_CON_RON="1", LINT_DRIVER_EXE="/bin/true", WATCHDOG_TOOLCHAIN=str(self.root),
                   LEAN_PATH="first:second", TAUCETI_PROJECT_ROOT=str(self.root),
                   TAUCETI_TRUSTED_SCRIPTS=str(self.scripts), STAGE_LAKE_CACHE="", ATTESTED_BUILD="")
        env.update(overrides)
        command = ["bash", self.scripts / "sandbox-build.sh", "build"]
        if env.get("MAIN"):
            command = ["bash", self.scripts / "ci-build.sh"]
            executable(self.bin / "elan", 'echo "$PWD/bin/lean-real"\n')
            executable(self.scripts / "perf/prepare-watchdog-toolchain.sh",
                       'ln -s "$PWD" "$1"\n')
            for key in ("WATCHDOG_TOOLCHAIN", "LINT_DRIVER_EXE", "TAUCETI_PROJECT_ROOT",
                        "TAUCETI_TRUSTED_SCRIPTS", "IS_BATCH"):
                del env[key]
        return subprocess.run(command, cwd=self.root,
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
        self.assertNotEqual(self.build(CACHED="1", TAUCETI_CI_CON_RON="").returncode, 0)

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

    def test_ordinary_pr_and_main_use_the_same_verifier(self):
        for env in ({"IS_BATCH": ""}, {"MAIN": "1"}):
            result = self.build(**env)
            self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.root / "replay.calls").read_text().splitlines()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])

    def test_main_fails_before_publication_on_rejection(self):
        self.assertEqual(self.build(MAIN="1", REJECT="7", REPAIR="1").returncode, 7)
        self.assertTrue((self.root / ".lake/con-ron.pending").exists())
        self.assertTrue((self.root / "retried").exists())
        pack = subprocess.run(["bash", self.scripts / "lake-cache-bundle.sh", "save", ".", "bundle"],
                              cwd=self.root, text=True, capture_output=True)
        self.assertNotEqual(pack.returncode, 0)
        self.assertIn("pending kernel checks", pack.stdout)
        self.assertFalse((self.root / "bundle").exists())

    def test_no_deferral_on_publication_or_rollback(self):
        for env in ({"STAGE_LAKE_CACHE": "1"}, {"TAUCETI_CI_CON_RON": ""},
                    {"TAUCETI_CACHE_ENABLED": "1"}, {"CI_STANDARD_KERNEL": "true"},
                    {"MAIN": "1", "CI_STANDARD_KERNEL": "true"}):
            result = self.build(**env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("skipKernelTC", (self.root / "lean.calls").read_text())
        self.assertFalse((self.root / "replay.calls").exists())

    def test_workflows_share_the_switch_and_leave_nightly_independent(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/pr-build.yml").read_text())
        job = workflow["jobs"]["sandboxed-build"]
        body = next(s["run"] for s in job["steps"] if s.get("id") == "sandbox_build")
        for key in ("TAUCETI_CI_CON_RON", "CI_STANDARD_KERNEL", "TAUCETI_CACHE_ENABLED"):
            self.assertIn(f"--setenv {key} ", body)
        workflows = ROOT / "tauceti_tools/assets/project/.github/workflows"
        steps = yaml.safe_load((workflows / "ci.yml").read_text())["jobs"]["build"]["steps"]
        build = next(s for s in steps if s.get("name") == "Build")
        self.assertEqual(build["run"], "bash scripts/ci-build.sh")
        self.assertEqual(build["env"]["CI_STANDARD_KERNEL"], job["env"]["CI_STANDARD_KERNEL"])
        self.assertLess(steps.index(build), next(i for i, s in enumerate(steps) if s.get("id") == "lake_bundle"))
        nightly = (workflows / "nightly-verify.yml").read_text()
        self.assertNotIn("ci-build.sh", nightly)
        self.assertIn("lake build", nightly)
