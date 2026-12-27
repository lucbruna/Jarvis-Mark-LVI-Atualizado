"""Opt-in full auto-update from GitHub, tested without any network access.

Covers: settings persistence, SHA comparison, complete ZIP mirror with protected
user data, obsolete-file removal, path-traversal rejection, git checkout update
with backup branch, and refusal to overwrite a dirty tracked tree.
"""
import io
import json
import subprocess
import unittest
import zipfile
from pathlib import Path

from core import auto_updater as au
from memory import config_manager

SHA_OLD = "a" * 40
SHA_NEW = "b" * 40


def _fake_urlopen(entries):
    """entries: dict[str, bytes] keyed by URL, returns a context-managed response."""
    class _Resp:
        def __init__(self, body):
            self._io = io.BytesIO(body)

        def read(self):
            return self._io.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._io.close()

    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        return _Resp(entries[url])

    return opener


def _zip_bytes(files, top="jarvis-sha"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, text in files.items():
            zf.writestr(f"{top}/{rel}", text)
    return buf.getvalue()


def _git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr[-300:]}")
    return r


class AutoUpdaterTest(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        self._td = TemporaryDirectory()
        self.root = Path(self._td.name)
        self.cfg_file = self.root / "config" / "api_keys.json"
        self.cfg_file.parent.mkdir(parents=True)
        self.cfg_file.write_text(json.dumps({"gemini_api_key": "keep-me"}), encoding="utf-8")
        self.orig_config = config_manager.CONFIG_FILE
        config_manager.CONFIG_FILE = self.cfg_file

    def tearDown(self):
        config_manager.CONFIG_FILE = self.orig_config
        self._td.cleanup()

    def test_settings_and_enable_preserve_other_keys(self):
        cfg = au.set_enabled(True)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["repo"], au.DEFAULT_REPO)
        self.assertEqual(cfg["branch"], "main")
        self.assertEqual(cfg["interval"], 5)
        config_manager.save_auto_update_config(auto_update_interval=2,
                                               auto_update_branch="main")
        self.assertEqual(au.settings()["interval"], 2)
        self.assertEqual(json.loads(self.cfg_file.read_text(encoding="utf-8"))["gemini_api_key"],
                         "keep-me")
        self.assertFalse(au.set_enabled(False)["enabled"])

    def test_check_compares_remote_sha_without_changing_files(self):
        au.set_enabled(True)
        url = f"https://api.github.com/repos/{au.DEFAULT_REPO}/commits/main"
        opener = _fake_urlopen({url: json.dumps({"sha": SHA_NEW}).encode()})
        info = au.check(self.root, urlopen=opener)
        self.assertTrue(info["update_available"])
        self.assertEqual(info["remote_sha"], SHA_NEW)
        self.assertFalse((self.root / "config" / au.STATUS_FILE).exists())

        au._save_state(self.root, sha=SHA_NEW)
        self.assertFalse(au.check(self.root, urlopen=opener)["update_available"])

    def test_apply_full_zip_updates_code_and_preserves_user_data(self):
        au.set_enabled(True)
        (self.root / "main.py").write_text("v1\n", encoding="utf-8")
        (self.root / "old_module.py").write_text("obsolete\n", encoding="utf-8")
        (self.root / "custom_plugin.py").write_text("mine\n", encoding="utf-8")
        mem = self.root / "memory" / "long_term.json"
        mem.parent.mkdir()
        mem.write_text('{"remember": "yes"}', encoding="utf-8")
        au._save_state(self.root, sha=SHA_OLD,
                       managed_files=["main.py", "old_module.py"])

        zip_url = f"https://codeload.github.com/{au.DEFAULT_REPO}/zip/refs/heads/main"
        opener = _fake_urlopen({zip_url: _zip_bytes({
            "main.py": "v2\n",
            "core/new_module.py": "new\n",
            "../escape.py": "nope\n",
            "config/api_keys.json": '{"gemini_api_key": "STOLEN"}',
        })})
        res = au.apply_full(self.root, expected_sha=SHA_NEW, urlopen=opener)
        self.assertTrue(res["ok"], res)
        self.assertEqual((self.root / "main.py").read_text(encoding="utf-8"), "v2\n")
        self.assertEqual((self.root / "core" / "new_module.py").read_text(encoding="utf-8"), "new\n")
        self.assertFalse((self.root / "old_module.py").exists())
        self.assertEqual((self.root / "custom_plugin.py").read_text(encoding="utf-8"), "mine\n")
        self.assertEqual(json.loads(self.cfg_file.read_text(encoding="utf-8"))["gemini_api_key"],
                         "keep-me")
        self.assertEqual(mem.read_text(encoding="utf-8"), '{"remember": "yes"}')
        self.assertFalse((self.root / "escape.py").exists())
        backups = list((self.root / ".auto_update_backups").glob("update-*/config/api_keys.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(au.local_sha(self.root), SHA_NEW)

    def test_apply_full_git_resets_to_upstream_with_backup_branch(self):
        au.set_enabled(True)
        bare = self.root / "remote.git"
        seed = self.root / "seed"
        work = self.root / "work"
        _git(self.root, "init", "--bare", "-q", "-b", "main", str(bare))
        _git(self.root, "clone", "-q", str(bare), str(seed))
        for repo in (seed,):
            _git(repo, "config", "user.email", "t@t")
            _git(repo, "config", "user.name", "t")
        (seed / "main.py").write_text("v1\n", encoding="utf-8")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-qm", "base")
        _git(seed, "push", "-q", "origin", "main")
        _git(self.root, "clone", "-q", str(bare), str(work))
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (seed / "main.py").write_text("v2\n", encoding="utf-8")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-qm", "upstream change")
        _git(seed, "push", "-q", "origin", "main")
        new_sha = _git(seed, "rev-parse", "HEAD").stdout.strip()

        # config/ inside the work tree is user data (gitignored in the real repo)
        local_cfg = work / "config" / "api_keys.json"
        local_cfg.parent.mkdir()
        local_cfg.write_text('{"gemini_api_key": "keep-me"}', encoding="utf-8")
        res = au.apply_full(work, expected_sha=new_sha, git_url=str(bare))
        self.assertTrue(res["ok"], res)
        self.assertEqual((work / "main.py").read_text(encoding="utf-8"), "v2\n")
        self.assertEqual(local_cfg.read_text(encoding="utf-8"),
                         '{"gemini_api_key": "keep-me"}')
        self.assertIn("backup/auto-update-", _git(work, "branch", "--list", "backup/*").stdout)
        self.assertEqual(au.local_sha(work), new_sha)

        # A locally edited tracked file must block the hard reset.
        (work / "main.py").write_text("local work\n", encoding="utf-8")
        blocked = au.apply_full(work, expected_sha="c" * 40, git_url=str(bare))
        self.assertFalse(blocked["ok"])
        self.assertIn("local edits", blocked["error"])
        self.assertEqual((work / "main.py").read_text(encoding="utf-8"), "local work\n")


if __name__ == "__main__":
    unittest.main()
