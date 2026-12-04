"""The installer is tested, not just documented.

Copies the reconstructed pre-fix shape into a temp dir, runs
``patch/apply_sha5790.py --apply`` and asserts the spliced file:

  * still parses and compiles,
  * keeps the live ``_human_hit`` signature,
  * answers every fixture correctly,
  * wrote a backup.

Nothing outside the temp dir is touched.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import fixtures  # noqa: E402

PRE = os.path.join(ROOT, "patch", "pre", "jev_gate.py")
APPLY = os.path.join(ROOT, "patch", "apply_sha5790.py")


class TestApplySplicer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sha5790-splice-")
        self.target = os.path.join(self.tmp, "jev_gate.py")
        shutil.copy2(PRE, self.target)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *extra):
        cmd = [sys.executable, APPLY, "--file", self.target,
               "--keywords-json", os.path.join(ROOT, "live_keywords.json"), *extra]
        return subprocess.run(cmd, capture_output=True, text=True)

    def test_dry_run_writes_nothing(self):
        before = open(self.target, "rb").read()
        r = self._run("--return-convention", "match", "--allow-collisions")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY RUN", r.stdout)
        self.assertEqual(before, open(self.target, "rb").read())

    def test_refuses_without_return_convention(self):
        r = self._run("--allow-collisions")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--return-convention", r.stderr)

    def test_refuses_name_collisions(self):
        # the reconstructed pre-fix file defines _WORD and _NEGATION
        r = self._run("--return-convention", "match")
        self.assertEqual(r.returncode, 2)
        self.assertIn("_WORD", r.stderr)

    def test_refuses_a_file_without_human_hit(self):
        plain = os.path.join(self.tmp, "plain.py")
        with open(plain, "w") as fh:
            fh.write("def other(text):\n    return None\n")
        cmd = [sys.executable, APPLY, "--file", plain, "--return-convention", "match"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no module-level", r.stderr)

    def test_apply_installs_and_keeps_the_signature(self):
        r = self._run("--return-convention", "match", "--allow-collisions", "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("APPLIED", r.stdout)
        backups = [f for f in os.listdir(self.tmp) if ".bak-sha5790-" in f]
        self.assertEqual(len(backups), 1)

        spec = importlib.util.spec_from_file_location("spliced_gate", self.target)
        module = importlib.util.module_from_spec(spec)
        sys.modules["spliced_gate"] = module
        spec.loader.exec_module(module)

        keywords = module.live_keywords()
        for name, (expected, text) in fixtures.all_fixtures().items():
            with self.subTest(fixture=name):
                hit = module._human_hit(text, keywords)
                self.assertEqual("DENY" if hit else "ALLOW", expected, name)
        # the account of the fifteen trip fixtures, through the installed file
        self.assertFalse(module._human_hit(fixtures.T1_SHA5753_LINE, keywords))
        self.assertTrue(module._human_hit("You publish the release.", keywords))

    def test_second_apply_is_refused(self):
        self.assertEqual(self._run("--return-convention", "match", "--allow-collisions",
                                   "--apply").returncode, 0)
        r = self._run("--return-convention", "match", "--allow-collisions", "--apply")
        self.assertEqual(r.returncode, 2)
        self.assertIn("already carries", r.stderr)


if __name__ == "__main__":
    unittest.main()
