"""Offline parallel-builder tests. Each test owns a temporary Git repository."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest

from test_harness import _git, _load_source, _make_repo, TEMPLATE_ROOT


orchestrator = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "parallel_test_harness")
parallel = _load_source(TEMPLATE_ROOT / ".auto_dev/parallel.py", "parallel_test_module")


class ParallelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo, _, state_root = _make_repo(Path(temporary.name))
        self.h = orchestrator.Harness(self.repo, state_root=state_root)
        self.state = self.h.init_state()
        self.builders = [
            {"id": "api", "task": "Create API", "paths": ["api"]},
            {"id": "web", "task": "Create web", "paths": ["web/"]},
        ]

    def build(self, dispatch):
        with self.h.locked():
            return parallel.run(self.h, self.state, self.builders, "Implement Phase 1", dispatch)

    def manifest(self):
        path, = self.h.state_dir.glob("p1-parallel-*/manifest.json")
        return json.loads(path.read_text())

    def assert_worktrees_removed(self):
        listing = _git(self.repo, "worktree", "list", "--porcelain")
        self.assertEqual(listing.count("worktree "), 1, listing)

    def test_parallel_dispatch_preserves_uncommitted_base_and_index(self):
        source = self.repo / "existing"
        source.write_text("staged")
        _git(self.repo, "add", "existing")
        source.write_text("later phase work")
        (self.repo / "untracked").write_text("from earlier phase")
        before_index = _git(self.repo, "write-tree")
        before_head = _git(self.repo, "rev-parse", "HEAD")
        base = self.h.snapshot_tree()
        barrier = threading.Barrier(2, timeout=10)

        def fake(job):
            cwd, name = job["cwd"], job["id"]
            self.assertEqual(_git(cwd, "rev-parse", "--abbrev-ref", "HEAD").strip(), "HEAD")
            self.assertEqual((cwd / "existing").read_text(), "later phase work")
            self.assertEqual((cwd / "untracked").read_text(), "from earlier phase")
            self.assertIn("partition " + name, job["prompt"])
            (cwd / name).mkdir()
            (cwd / name / "item").write_bytes(name.encode() + b"\0\x01")
            barrier.wait()
            self.assertFalse((cwd / ("web" if name == "api" else "api")).exists())
            self.assertFalse((self.repo / name).exists())
            return "done"

        def dispatch(jobs):
            self.assertEqual(len({j["cwd"] for j in jobs}), 2)
            with ThreadPoolExecutor(max_workers=2) as executor:
                return list(executor.map(fake, jobs))

        self.assertIn("Combined 2 builders", self.build(dispatch))
        for name in ("api", "web"):
            self.assertEqual((self.repo / name / "item").read_bytes(), name.encode() + b"\0\x01")
        self.assertEqual(source.read_text(), "later phase work")
        self.assertEqual(_git(self.repo, "write-tree"), before_index)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), before_head)
        manifest = self.manifest()
        self.assertEqual(manifest["base"], base)
        self.assertEqual(manifest["candidate"], self.h.snapshot_tree())
        self.assertEqual(manifest["status"], "applied")
        self.assert_worktrees_removed()

    def test_partition_validation_before_dispatch(self):
        for invalid in ("api", "api/sub", "API", "harness.json", ".auto_dev/verifier",
                        ".codex", ".git/index", "TASKS.md", "docs", "/outside", ".", "../sibling"):
            with self.subTest(invalid=invalid):
                self.builders[1]["paths"] = [invalid]
                with self.assertRaises(ValueError):
                    self.build(lambda jobs: self.fail("invalid configuration reached the dispatcher"))
        self.builders[1]["paths"] = ["tests/phase_01"]
        with self.assertRaises(ValueError):
            parallel.validate(self.h, 2, self.builders)
        self.assert_worktrees_removed()

    def test_out_of_scope_discards_whole_batch_with_evidence(self):
        def dispatch(jobs):
            (jobs[0]["cwd"] / "api").write_text("legitimate change")
            (jobs[1]["cwd"] / "harness.json").unlink()
            return ["one", "two"]

        original = self.h.snapshot_tree()
        with self.assertRaisesRegex(RuntimeError, "out-of-scope"):
            self.build(dispatch)
        self.assertEqual(self.h.snapshot_tree(), original)
        self.assertEqual(set(self.manifest()["trees"]), {"api", "web"})
        self.assert_worktrees_removed()

    def test_concurrent_owner_edit_is_never_overwritten(self):
        def dispatch(jobs):
            (jobs[0]["cwd"] / "api").write_text("builder")
            (self.repo / "api").write_text("owner")
            return ["one", "two"]

        with self.assertRaisesRegex(RuntimeError, "checkout changed"):
            self.build(dispatch)
        self.assertEqual((self.repo / "api").read_text(), "owner")
        self.assertEqual(self.manifest()["status"], "failed")
        self.assert_worktrees_removed()

    def test_failed_dispatch_leaves_main_checkout_alone(self):
        def dispatch(jobs):
            (jobs[0]["cwd"] / "api").write_text("unfinished")
            raise RuntimeError("worker timed out")

        original = self.h.snapshot_tree()
        with self.assertRaisesRegex(RuntimeError, "worker timed out"):
            self.build(dispatch)
        self.assertEqual(self.h.snapshot_tree(), original)
        self.assertEqual(self.manifest()["status"], "failed")
        partial_tree = self.manifest()["trees"]["api"]
        self.assertEqual(_git(self.repo, "show", partial_tree + ":api"), "unfinished")
        self.assert_worktrees_removed()

    def test_owner_branch_switch_pauses_even_with_same_head(self):
        def dispatch(jobs):
            (jobs[0]["cwd"] / "api").write_text("builder")
            _git(self.repo, "checkout", "-b", "new-owner-branch")
            return ["one", "two"]

        with self.assertRaisesRegex(RuntimeError, "checkout changed"):
            self.build(dispatch)
        self.assertFalse((self.repo / "api").exists())
        self.assert_worktrees_removed()

    def test_symlink_is_never_applied(self):
        def dispatch(jobs):
            (jobs[0]["cwd"] / "api").symlink_to("TASKS.md")
            return ["one", "two"]

        with self.assertRaisesRegex(RuntimeError, "unsupported file type"):
            self.build(dispatch)
        self.assertFalse((self.repo / "api").is_symlink())
        self.assert_worktrees_removed()

    def test_worker_commit_or_branch_change_rejects_batch(self):
        for action in (("commit", "--allow-empty", "-m", "unexpected"), ("checkout", "-b", "worker")):
            with self.subTest(action=action):
                def dispatch(jobs):
                    _git(jobs[0]["cwd"], *action)
                    (jobs[1]["cwd"] / "web").write_text("valid")
                    return ["one", "two"]

                with self.assertRaisesRegex(RuntimeError, "committed or switched"):
                    self.build(dispatch)
                self.assertFalse((self.repo / "web").exists())
                self.assert_worktrees_removed()
