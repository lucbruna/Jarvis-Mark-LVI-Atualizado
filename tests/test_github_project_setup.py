"""github_project_setup: clone -> analyse -> confirm-gated setup, on a tiny
local git repo (no network project needed; pip uses the local cache/index)."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import plugins.github_project_setup as gs


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=str(cwd), check=True, capture_output=True, text=True)


class _StubPlayer:
    def __init__(self):
        self.logs = []
        self.said = []

    def write_log(self, msg):
        self.logs.append(str(msg))

    def request_say(self, msg):
        self.said.append(str(msg))


class GithubProjectSetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Under $HOME on purpose: github_project_setup rightly refuses target
        # folders outside the user's home, and CI temp dirs (/tmp) are.
        cls._td = tempfile.TemporaryDirectory(dir=str(Path.home()))
        cls.src = Path(cls._td.name) / "demo-src"
        cls.src.mkdir()
        (cls.src / "app.py").write_text('print("hello from demo")\n', encoding="utf-8")
        (cls.src / "requirements.txt").write_text("idna\n", encoding="utf-8")
        (cls.src / "README.md").write_text("# Demo Repo\n\nTiny fixture.\n", encoding="utf-8")
        _git(cls.src, "init", "-q")
        _git(cls.src, "add", "-A")
        _git(cls.src, "commit", "-qm", "demo")

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def _target(self, name):
        return Path(self._td.name) / name

    def test_clone_and_analyse_detects_python_project(self):
        target = self._target("cloned1")
        a = gs._clone_and_analyse_extract(str(self.src), target, "", lambda m: None)
        self.assertIn("python", a["stacks"])
        self.assertEqual(a.get("entrypoint"), "app.py")
        self.assertEqual(a.get("readme_title"), "Demo Repo")
        self.assertTrue((target / "app.py").exists())

    def test_setup_creates_venv_and_installs(self):
        target = self._target("cloned1")
        if not (target / "app.py").exists():
            gs._clone_and_analyse_extract(str(self.src), target, "", lambda m: None)
        result = gs._do_setup(target, lambda m: None)
        self.assertIn("status=done", result)
        self.assertTrue((target / gs.REPORT_NAME).exists())
        vp = gs._venv_python(target)
        r = subprocess.run([str(vp), "-c", "import idna; print('idna-ok')"],
                           capture_output=True, text=True, timeout=60)
        self.assertIn("idna-ok", r.stdout)

    def test_run_prepare_is_async_and_announces(self):
        target = self._target("cloned2")
        stub = _StubPlayer()
        out = gs.run({"action": "prepare", "url": str(self.src), "folder": str(target)},
                     player=stub)
        self.assertIn("started", out)
        deadline = time.time() + 60
        while time.time() < deadline and not (target / gs.ANALYSIS_NAME).exists():
            time.sleep(0.5)
        self.assertTrue((target / gs.ANALYSIS_NAME).exists(), "analysis file never appeared")
        self.assertTrue(any("baixado" in s.lower() for s in stub.said))

    def test_safety_rejections(self):
        bad_url = gs.run({"action": "prepare", "url": "ftp://example.com/x.git"})
        self.assertIn("failed", bad_url)
        bad_folder = gs.run({"action": "prepare", "url": str(self.src), "folder": "../escape"})
        self.assertIn("failed", bad_folder)
        occupied = self._target("occupied")
        occupied.mkdir(exist_ok=True)
        (occupied / "keep.txt").write_text("mine", encoding="utf-8")
        refused = gs.run({"action": "prepare", "url": str(self.src), "folder": str(occupied)})
        self.assertIn("failed", refused)
        self.assertEqual((occupied / "keep.txt").read_text(encoding="utf-8"), "mine")

    def test_status_without_prepare_fails_honestly(self):
        out = gs.run({"action": "status", "folder": str(self._target("never-cloned"))})
        self.assertIn("failed", out)


if __name__ == "__main__":
    unittest.main()
