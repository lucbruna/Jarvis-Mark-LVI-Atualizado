"""jarvis_updater merge logic on isolated throwaway git repos: a clean
upstream advance merges with a backup branch; a real conflict aborts and
leaves the tree untouched. No network - upstream is a local bare repo."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import plugins.jarvis_updater as up


def _git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr[-400:]}")
    return r


def _cfg(repo):
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")


class UpdaterMergeTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._td.cleanup()

    def _scenario(self, conflict=False):
        root = Path(self._td.name) / ("conflict" if conflict else "clean")
        root.mkdir(parents=True, exist_ok=True)
        bare = root / "remote.git"
        _git(root, "init", "--bare", "-q", "-b", "main", str(bare))
        seed = root / "seed"
        _git(root, "clone", "-q", str(bare), str(seed))
        _cfg(seed)
        (seed / "shared.txt").write_text("base\n", encoding="utf-8")
        (seed / "a.txt").write_text("a1\n", encoding="utf-8")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-qm", "base")
        _git(seed, "push", "-q", "origin", "main")

        work = root / "work"
        _git(root, "clone", "-q", str(bare), str(work))
        _cfg(work)
        _git(work, "remote", "rename", "origin", "upstream")
        (work / "b.txt").write_text("local only\n", encoding="utf-8")
        if conflict:
            (work / "shared.txt").write_text("local\n", encoding="utf-8")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "local work")

        (seed / "a.txt").write_text("a2\n", encoding="utf-8")
        if conflict:
            (seed / "shared.txt").write_text("upstream\n", encoding="utf-8")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-qm", "upstream advance")
        _git(seed, "push", "-q", "origin", "main")
        return work

    def test_check_counts_behind_and_ahead(self):
        work = self._scenario()
        self.assertEqual(up._fetch_upstream(work), "")
        info = up._check(work)
        self.assertGreaterEqual(info["behind"], 1)
        self.assertGreaterEqual(info["ahead"], 1)
        self.assertIn("a.txt", info["changed_files"])

    def test_apply_merges_cleanly_with_backup_branch(self):
        work = self._scenario()
        result = up._apply_merge(work, lambda m: None)
        self.assertIn("status=done", result)
        self.assertEqual((work / "a.txt").read_text(encoding="utf-8"), "a2\n")
        self.assertEqual((work / "b.txt").read_text(encoding="utf-8"), "local only\n")
        branches = _git(work, "branch", "--list", "backup/*").stdout
        self.assertIn("backup/pre-update-", branches)

    def test_apply_conflict_aborts_clean(self):
        work = self._scenario(conflict=True)
        result = up._apply_merge(work, lambda m: None)
        self.assertIn("status=failed", result)
        self.assertIn("shared.txt", result)
        # tree untouched: local version intact, no merge in progress, clean status
        self.assertEqual((work / "shared.txt").read_text(encoding="utf-8"), "local\n")
        self.assertFalse((work / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(_git(work, "status", "--porcelain").stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
