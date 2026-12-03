"""Environment lint keeps working across Batteries' move to `Batteries.Linter`.

The driver reads linter names by application, not field notation.

Batteries moved its linter framework from `Batteries.Tactic.Lint` to `Batteries.Linter` and left
`NamedLinter` behind as a deprecated abbrev. On a value of that abbrev, `l.name` resolves to the
deprecated alias `Batteries.Tactic.Lint.NamedLinter.name`, whose argument has the new type, so the
driver fails to compile and every PR build of a dependency bump past that Batteries fails before
compiling the project. `NamedLinter.name l` compiles against both Batteries versions.

The same Batteries took `checkType` out of the default linter set. lint-env.sh's freshness guard
approves that set too, and still runs `checkType` there: `#lint only` runs a disabled linter.
"""

import re
import unittest
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "tauceti_tools" / "assets"
LINT_ENV = (ASSETS / "scripts" / "lint-env.sh").read_text()
DRIVERS = (ASSETS / "scripts" / "LintEnvDriver.lean", ASSETS / "project" / "scripts" / "LintEnvDriver.lean")
# Code only: the driver's own comment quotes the rejected form.
FIELD_NAME = re.compile(r"(?:\b(?:linter|original|l)|·)\.name\b")


def code(text):
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


class LintDriverLinterNamespace(unittest.TestCase):
    def test_linter_names_are_read_by_application(self):
        for driver in DRIVERS:
            with self.subTest(driver=driver.relative_to(ASSETS)):
                source = code(driver.read_text())
                self.assertIn("NamedLinter.name", source)
                self.assertIsNone(FIELD_NAME.search(source))

    def test_the_old_field_notation_is_detected(self):
        self.assertIsNotNone(FIELD_NAME.search(code("if linter.name != `checkType then")))
        self.assertIsNotNone(FIELD_NAME.search(code("linters.any (·.name == n.toName)")))


    def test_default_set_without_check_type_is_approved_and_still_runs_it(self):
        def linters(name):
            match = re.search(rf'^{name}="([^"]*)"$', LINT_ENV, re.M)
            self.assertIsNotNone(match, name)
            return match.group(1).split()

        with_alt = linters("LINTERS_TACTIC_ALT")
        self.assertIn("checkType", with_alt)
        self.assertEqual(linters("LINTERS_NO_DEFAULT_CHECK_TYPE"),
                         [name for name in with_alt if name != "checkType"])
        self.assertIn("else if actual == noDefaultCheckType then some \"noDefaultCheckType\"",
                      LINT_ENV)
        self.assertIn('tacticAlt|noDefaultCheckType) LINTERS="$LINTERS_TACTIC_ALT" ;;', LINT_ENV)


if __name__ == "__main__":
    unittest.main()
