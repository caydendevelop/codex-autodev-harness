"""Exercise a single Markdown builder in disposable Git repositories with a fake CLI."""
import json
from pathlib import Path
import tempfile
import unittest

import test_harness
from test_harness import _git, _load_source, _make_repo, TEMPLATE_ROOT


parallel = _load_source(TEMPLATE_ROOT / ".auto_dev/parallel.py", "docs_parallel")
routing = _load_source(TEMPLATE_ROOT / ".auto_dev/routing.py", "docs_routing")
orchestrator = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "docs_orchestrator")


def prepare(repo):
    path = repo / "harness.json"
    cfg = json.loads(path.read_text())
    cfg["routing"] = {"enabled": True}
    cfg["phases"] = cfg["phases"][:1]
    cfg["phases"][0].update(task_type="docs", doc_paths=["docs/guide.md", "docs/new.md"])
    path.write_text(json.dumps(cfg))
    (repo / "docs/guide.md").write_text("Original")
    (repo / "docs/SPEC.md").write_text("## Phase 1\nAdd examples to the user guide.\n")
    (repo / "TASKS.md").write_text("## Phase 1\n- [ ] Update the guide.\n")


FAKE_DOCUMENTATION = r'''
if "You own only partition documentation:" in prompt:
    assert "exact filenames" in prompt and "or their descendants" not in prompt
    (log_file.parent / "builder-cwd").write_text(str(pathlib.Path.cwd()))
    guide = pathlib.Path("docs/guide.md")
    guide.write_text("Revised" if guide.read_text() == "Updated" else "Updated")
    pathlib.Path("docs/new.md").write_text("Added")
    if os.environ.get("FAKE_DOC_ESCAPE"):
        pathlib.Path("docs/other.md").write_text("Outside scope")
    emit("Finished guide")
    sys.exit(0)
'''


class DocumentationBuilderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.fake, self.state_root = _make_repo(Path(tmp.name), prepare)
        self.h = orchestrator.Harness(self.repo, state_root=self.state_root)
        self.phase = self.h.phases[0]
        self.helpers = test_harness.HarnessRegressionTests()
        marker = 'if prompt.startswith("Investigate the repository"):'
        script = self.fake.read_text()
        self.assertEqual(script.count(marker), 1)
        self.fake.write_text(script.replace(marker, FAKE_DOCUMENTATION + "\n" + marker))

    def test_only_one_named_documentation_partition(self):
        spec = routing.docs_job(self.phase)
        parallel.validate(self.h, self.phase, [spec], docs_only=True)
        with self.assertRaises(ValueError):
            parallel.validate(self.h, self.phase, [spec])
        for jobs in ([], [spec, spec], [dict(spec, id="other")], [dict(spec, paths=["a.md"])]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                parallel.validate(self.h, 1, jobs, docs_only=True)
        for path in ("../a.md", "/x.md", "docs/*.md", ".GitHub/a.md", "src/.git/a.md",
                     ".auto_dev/a.md", ".codex/a.md", "docs/AGENTS.md", "SKILL.md", "TASKS.md",
                     "docs/SPEC.md", "tests/phase_01/a.md", "file.md/", "src/run.py"):
            phase = dict(self.phase, doc_paths=[path])
            with self.subTest(path=path), self.assertRaises(ValueError):
                parallel.validate(self.h, phase, [routing.docs_job(phase)], docs_only=True)

    def build(self, state, dispatch):
        with self.h.locked():
            return parallel.run(self.h, state, [routing.docs_job(self.phase)], "Edit docs", dispatch,
                                docs_only=True)

    def test_unsafe_base_is_rejected_before_dispatch(self):
        state = self.h.init_state()
        (self.repo / "docs/alias").symlink_to("../docs")
        (self.repo / "docs/link.md").symlink_to("guide.md")
        (self.repo / "docs/guide.md").chmod(0o755)
        for path in ("docs/alias/guide.md", "docs/link.md", "docs/guide.md"):
            self.phase["doc_paths"] = [path]
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.build(state, lambda jobs: self.fail("invalid base reached dispatcher"))

    def test_delete_executable_link_and_descendant_discard_all_edits(self):
        state = self.h.init_state()
        before = self.h.snapshot_tree()
        for action in ("delete", "mode", "link", "descendant"):
            def dispatch(jobs):
                cwd = jobs[0]["cwd"]
                guide, new = cwd / "docs/guide.md", cwd / "docs/new.md"
                guide.write_text("Updated")
                if action == "delete":
                    guide.unlink()
                elif action == "mode":
                    guide.chmod(0o755)
                elif action == "link":
                    new.symlink_to("guide.md")
                else:
                    new.mkdir()
                    (new / "child.md").write_text("Outside")
                return ["finished"]

            with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, "Documentation"):
                self.build(state, dispatch)
            self.assertEqual(self.h.snapshot_tree(), before)

    def test_docs_preview_and_dispatch_keep_luna_read_only_and_sol_writing(self):
        preview = self.helpers._run_orch(self.repo, self.fake, self.state_root, "routes")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertFalse((self.state_root / "calls.jsonl").exists())
        phase, = json.loads(preview.stdout)["phases"]
        self.assertEqual(phase["route"]["task_type"], "docs")
        result = self.helpers._run_orch(self.repo, self.fake, self.state_root, "run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.helpers._calls(self.state_root)
        for role, step, flags in (
            ("coordinator", "investigate", ("gpt-6-luna", "low", "read-only")),
            ("builder", "build", ("gpt-6.2-sol", "medium", "workspace-write")),
        ):
            with self.subTest(role=role):
                choice = phase["roles"][role]
                self.assertEqual((choice["model"], choice["effort"]), flags[:2])
                actual = [self.helpers._cli_flags(c) for c in calls if self.helpers._role_of(c) == step]
                self.assertEqual(actual, [flags])

    def test_sol_worktree_integrates_named_files_then_review_runs(self):
        result = self.helpers._run_orch(self.repo, self.fake, self.state_root, "run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.helpers._calls(self.state_root)
        builder, = [c for c in calls if "workspace-write" in c["args"]]
        self.assertEqual(self.helpers._cli_flags(builder), ("gpt-6.2-sol", "medium", "workspace-write"))
        self.assertEqual(builder["hook_env"], [])
        self.assertNotEqual((self.state_root / "builder-cwd").read_text(), str(self.repo))
        self.assertEqual((self.repo / "docs/guide.md").read_text(), "Updated")
        self.assertEqual((self.repo / "docs/new.md").read_text(), "Added")
        self.assertEqual([self.helpers._role_of(c) for c in calls][-2:], ["review", "final"])
        self.assertEqual(self.helpers._full_state(self.state_root)["stage"], "completed")

    def test_scope_failure_leaves_clean_checkout_and_recovery_evidence(self):
        result = self.helpers._run_orch(self.repo, self.fake, self.state_root, "run",
                                        extra_env={"FAKE_DOC_ESCAPE": "1"})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("out-of-scope", result.stdout + result.stderr)
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.helpers._full_state(self.state_root)["stage"], "build_in_flight")
        manifest, = self.h.state_dir.glob("p1-parallel-*/manifest.json")
        tree = json.loads(manifest.read_text())["trees"]["documentation"]
        self.assertEqual(_git(self.repo, "show", tree + ":docs/other.md"), "Outside scope")

    def test_repair_raises_sol_effort_and_stays_isolated(self):
        result = self.helpers._run_orch(self.repo, self.fake, self.state_root, "run",
                                        extra_env={"FAKE_CODEX_MODE": "reject_once"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.helpers._calls(self.state_root)
        builders = [c for c in calls if "workspace-write" in c["args"]]
        self.assertEqual([self.helpers._cli_flags(c)[:2] for c in builders],
                         [("gpt-6.2-sol", "medium"), ("gpt-6.2-sol", "high")])
        self.assertTrue(all(c["hook_env"] == [] for c in builders))
        self.assertEqual(len(list(self.h.state_dir.glob("p1-parallel-*/manifest.json"))), 2)
        self.assertEqual((self.repo / "docs/guide.md").read_text(), "Revised")

    def test_protected_path_in_plan_keeps_docs_on_sol_through_advisor_repair(self):
        path = self.repo / "harness.json"
        cfg = json.loads(path.read_text())
        cfg["routing"]["high_risk_paths"] = ["private/ledger"]
        path.write_text(json.dumps(cfg))
        self.fake.write_text(self.fake.read_text().replace(
            "add the invalid-id error test first.", "Consult private/ledger/index."))
        result = self.helpers._run_orch(self.repo, self.fake, self.state_root, "run", extra_env={
            "FAKE_PLAN": "revise", "FAKE_CODEX_MODE": "reject_once", "AUTO_DEV_MAX_REVIEW_ROUNDS": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.helpers._full_state(self.state_root)
        self.assertEqual((state["route"]["task_type"], state["advisor_attempt"]), ("high_risk", 1))
        calls = self.helpers._calls(self.state_root)
        builders = [self.helpers._cli_flags(c) for c in calls if "workspace-write" in c["args"]]
        self.assertEqual(builders, [("gpt-6.2-sol", "medium", "workspace-write"),
                                    ("gpt-6.2-sol", "high", "workspace-write")])
        self.assertEqual((self.repo / "docs/guide.md").read_text(), "Revised")

    def test_explicit_astra_builder_cannot_bypass_docs_cap(self):
        path = self.repo / "harness.json"
        cfg = json.loads(path.read_text())
        cfg["models"]["builder"]["model"] = "gpt-6.3-astra"
        path.write_text(json.dumps(cfg))
        for command in ("routes", "run"):
            result = self.helpers._run_orch(self.repo, self.fake, self.state_root, command)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("task_type=docs requires a Sol model", result.stderr)
        self.assertFalse((self.state_root / "calls.jsonl").exists())
