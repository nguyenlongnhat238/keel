"""tools/release.py: what stops a release."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import rmtree
from test_hooks import git, init_repo, write

SCRIPT = Path(__file__).resolve().parents[1] / "tools/release.py"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.root, True)
        spec = importlib.util.spec_from_file_location("keel_release", SCRIPT)
        self.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.r)
        hooks = self.r.KEEL / "templates/hooks"
        self.r.ROOT, self.r.KEEL = self.root, self.root / "plugins/keel"
        init_repo(str(self.root))
        shutil.copytree(hooks, self.r.KEEL / "templates/hooks", ignore=shutil.ignore_patterns("__pycache__"))
        write(str(self.r.KEEL / ".claude-plugin/plugin.json"), '{"name": "keel", "version": "1.0.0"}')
        write(str(self.r.KEEL / "templates/manifest.json"), '{"template_version": "1.0.0", "files": []}')
        self.log("## 1.0.0: First\n- a\n")
        self.commit("one")
        git(str(self.root), "tag", "v1.0.0")

    def log(self, text):
        write(str(self.r.KEEL / "CHANGELOG.md"), "# Changelog\n\n" + text)

    def commit(self, msg):
        git(str(self.root), "add", "-A")
        git(str(self.root), "commit", "-q", "-m", msg)

    def next_version(self):
        self.r.set_version("1.1.0")
        self.log("## 1.1.0: Second\n- b\n\n## 1.0.0: First\n- a\n")
        self.commit("two")

    def test_versions_and_changelog(self):
        self.assertIsNone(self.r.version_problem())
        self.r.set_version("1.1.0")
        self.assertIn("1.1.0: headline", self.r.version_problem())
        self.next_version()
        self.assertIsNone(self.r.version_problem())
        self.assertIsNone(self.r.version_problem("v1.1.0"))
        self.assertIn("v1.2.0", self.r.version_problem("v1.2.0"))
        write(str(self.r.KEEL / "templates/manifest.json"), '{"template_version": "1.0.9"}')
        self.assertIn("different versions", self.r.version_problem())

    def test_a_released_number_is_not_used_again(self):
        write(str(self.root / "x"), "1")
        self.commit("more")
        self.assertIn("released already", self.r.version_problem())

    def test_secret_in_a_new_commit_stops_it_even_when_removed_again(self):
        self.next_version()
        self.assertEqual(self.r.check(True, None), 0)
        write(str(self.root / "k.txt"), "AKIA" + "ABCDEFGHIJKLMNOP\n")
        self.commit("oops")
        (self.root / "k.txt").unlink()
        self.commit("remove")
        self.assertIn("k.txt", self.r.secrets_problem())
        self.assertEqual(self.r.check(True, None), 1)
        self.assertIn("unknown revision", self.r.secrets_problem("v9.9.9"))

    def test_uncommitted_changes_stop_it(self):
        self.next_version()
        write(str(self.root / "x"), "1")
        self.assertEqual(self.r.check(True, None), 1)


if __name__ == "__main__":
    unittest.main()
