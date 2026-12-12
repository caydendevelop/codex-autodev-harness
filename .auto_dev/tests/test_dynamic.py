"""Real dispatcher, local Git fixtures, fake Codex. Never spend model quota."""
import json
from pathlib import Path
import tempfile
import unittest

import test_harness


LUNA = "gpt-6-luna"
SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"


class DynamicDispatchTests(unittest.TestCase):
    def fixture(self, *, legacy=False, phases=1, roots=(), spec=None, **phase):
        def prepare(repo):
            path = repo / "harness.json"
            cfg = json.loads(path.read_text())
            cfg["phases"] = cfg["phases"][:phases]
            cfg["phases"][0].update(phase)
            if legacy:
                cfg.pop("routing")
            else:
                cfg["routing"]["high_risk_paths"] = list(roots)
            path.write_text(json.dumps(cfg))
            if spec:
                (repo / "docs/SPEC.md").write_text(spec)

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.h = test_harness.HarnessRegressionTests()
        self.repo, self.cli, self.root = test_harness._make_repo(Path(temp.name), prepare)

    def invoke(self, *args, expected=0, **env):
        result = self.h._run_orch(self.repo, self.cli, self.root, *args,
                                  extra_env={"FAKE_USAGE": "1", **env})
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def flags(self, role):
        return [self.h._cli_flags(c) for c in self.h._calls(self.root) if self.h._role_of(c) == role]

    def test_routes_no_model_no_state_and_risk_scoped_to_current_phase(self):
        self.fixture(phases=2, task_type="feature", spec="# Shared\n## Phase 1\n修復OAuth2登入\n## Phase 2\nAdd UI")
        p1, p2 = json.loads(self.invoke("routes"))["phases"]
        self.assertFalse((self.root / "calls.jsonl").exists())
        self.assertFalse(list(self.root.rglob("state.json")))
        self.assertEqual(p1["route"]["task_type"], "high_risk")
        self.assertEqual(p1["roles"]["builder"]["effort"], "xhigh")
        self.assertEqual(p2["route"]["investigator"], "luna")
        self.invoke("run")
        self.assertEqual(self.flags("investigate"), [(ASTRA, "high", "read-only"), (LUNA, "low", "read-only")])
        self.assertEqual(self.flags("plan"), [(ASTRA, "high", "read-only"), (SOL, "medium", "read-only")])
        self.assertEqual(self.flags("build"), [(ASTRA, "xhigh", "workspace-write"), (SOL, "medium", "workspace-write")])
        self.assertEqual(self.flags("review"), [(SOL, "high", "read-only")] * 2)
        self.assertEqual(self.flags("final"), [(ASTRA, "high", "read-only")])
        status = json.loads(self.invoke("status"))
        self.assertEqual(status["last_route"]["role"], "advisor_final")
        self.assertEqual(status["route"]["task_type"], "feature")

    def test_escalation_persists_across_call_and_token_caps(self):
        self.fixture()
        decisions = json.dumps({LUNA: "escalate", SOL: "escalate"})
        self.invoke("run", expected=2, FAKE_INVESTIGATION=decisions, AUTO_DEV_MAX_PHASE_CLI_CALLS="1")
        self.assertEqual(self.h._full_state(self.root)["route"]["investigator"], "sol")
        self.invoke("resume", expected=2, FAKE_INVESTIGATION=decisions, AUTO_DEV_MAX_PHASE_TOKENS="30")
        self.assertEqual(self.h._full_state(self.root)["route"]["investigator"], "astra")
        self.invoke("resume", FAKE_INVESTIGATION=decisions)
        self.assertEqual(self.flags("investigate"), [(LUNA, "low", "read-only"),
                                                   (SOL, "medium", "read-only"), (ASTRA, "high", "read-only")])
        self.assertEqual(self.flags("build"), [(ASTRA, "high", "workspace-write")])
        status = json.loads(self.invoke("status"))
        self.assertEqual(status["usage"]["total_tokens"], 8 * 15)
        self.assertTrue(all(r["reason"] for r in self.h._full_state(self.root)["usage"].values()))

    def test_reported_risk_skips_sol_and_prevents_auto_accept_at_cap(self):
        self.fixture()
        self.invoke("run", expected=2, FAKE_INVESTIGATION=json.dumps({LUNA: "high_risk"}),
                    FAKE_CODEX_MODE="always_reject", AUTO_DEV_MAX_ADVISOR_ATTEMPTS="1",
                    AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP="1")
        self.assertEqual([c[0] for c in self.flags("investigate")], [LUNA, ASTRA])
        self.assertEqual(self.flags("build"), [(ASTRA, "xhigh", "workspace-write")] * 3)
        self.assertEqual(self.h._full_state(self.root)["stage"], "handoff")
        self.assertFalse(self.flags("final"))

    def test_invalid_or_unresolved_investigation_never_starts_a_writer(self):
        for decisions in ({LUNA: "skip"}, {LUNA: "escalate", SOL: "escalate", ASTRA: "escalate"}):
            with self.subTest(decisions=decisions):
                self.fixture()
                self.invoke("run", expected=2, FAKE_INVESTIGATION=json.dumps(decisions))
                self.assertFalse(self.flags("build"))
                self.assertEqual(len(self.h._calls(self.root)), len(decisions))
                self.assertFalse(self.h._full_state(self.root)["retryable"])

    def test_repair_role_model_changes_without_expanding_reviewer_permissions(self):
        self.fixture()
        self.invoke("run", expected=2, FAKE_CODEX_MODE="always_reject", AUTO_DEV_MAX_ADVISOR_ATTEMPTS="1")
        self.assertEqual(self.flags("build"), [(SOL, "medium", "workspace-write"), (SOL, "high", "workspace-write"),
                                             (ASTRA, "xhigh", "workspace-write")])
        self.assertTrue(all(flags[2] == "read-only" for flags in self.flags("review")))

    def test_unexpected_sensitive_diff_forces_triage_before_promotion(self):
        self.fixture(roots=["private/ledger"])
        marker = '    emit("Builder finished.")'
        self.cli.write_text(self.cli.read_text().replace(marker, '''
    pathlib.Path("private/ledger").mkdir(parents=True, exist_ok=True)
    pathlib.Path("private/ledger/info").write_text("fixture")
''' + marker))
        self.invoke("run")
        self.assertEqual(self.flags("build"), [(SOL, "medium", "workspace-write"),
                                             (ASTRA, "xhigh", "workspace-write")])
        self.assertEqual(len(self.flags("triage")), 1)
        self.assertEqual(self.h._full_state(self.root)["route"]["task_type"], "high_risk")

    def test_no_routing_preserves_old_prompts_and_fixed_model_choices(self):
        self.fixture(legacy=True, name="Payment permissions")
        self.assertFalse(json.loads(self.invoke("routes"))["dynamic"])
        self.invoke("run")
        self.assertEqual(self.flags("investigate"), [(LUNA, "low", "read-only")])
        self.assertEqual(self.flags("build"), [(SOL, "medium", "workspace-write")])
        self.assertNotIn("--output-schema", self.h._calls(self.root)[0]["args"])

    def test_plan_can_reveal_a_sensitive_target_before_the_first_write(self):
        self.fixture(roots=["private/ledger"])
        self.cli.write_text(self.cli.read_text().replace("Implement phase cleanly", "Modify ./private/ledger/index"))
        self.invoke("run")
        self.assertEqual(self.flags("build"), [(ASTRA, "xhigh", "workspace-write")])
        self.assertEqual([c[0] for c in self.flags("plan")], [SOL, ASTRA])

    def test_astra_can_raise_risk_in_one_investigation(self):
        self.fixture(task_type="architecture")
        self.invoke("run", FAKE_INVESTIGATION=json.dumps({ASTRA: "high_risk"}))
        self.assertEqual(self.flags("investigate"), [(ASTRA, "high", "read-only")])
        self.assertEqual(self.flags("build"), [(ASTRA, "xhigh", "workspace-write")])

    def test_long_failure_log_summary_is_read_only_and_charged_once(self):
        self.fixture(test_cmd="python3 -c 'print(\"noise\\n\" * 1300); print(\"password=EXAMPLE-PRIVATE\"); exit(1)'")
        self.invoke("run", expected=2, AUTO_DEV_MAX_PHASE_CLI_CALLS="5")
        state = self.h._full_state(self.root)
        self.assertIn("The first test failed", state["feedback"])
        self.assertNotIn("EXAMPLE-PRIVATE", state["feedback"])
        self.invoke("resume", expected=2, AUTO_DEV_MAX_PHASE_CLI_CALLS="6")
        summaries = [c for c in self.h._calls(self.root) if c["prompt_head"].startswith("Summarize failed tests")]
        self.assertEqual([self.h._cli_flags(c) for c in summaries], [(LUNA, "low", "read-only")])
        self.assertEqual(self.h._full_state(self.root)["stage"], "handoff")

    def test_per_partition_preview_and_actual_effort(self):
        self.fixture(builders=[
            {"id": "align", "paths": ["a"], "task": "Fix labels"},
            {"id": "validate", "paths": ["b"], "task": "Add tests"}])
        preview = json.loads(self.invoke("routes"))["phases"][0]["builders"]
        self.assertEqual(preview["align"]["effort"], "high")
        self.assertEqual(preview["validate"]["effort"], "medium")
        self.cli.write_text(self.cli.read_text().replace('phase = int(os.environ["AUTO_DEV_PHASE"])',
                                                        'emit("no changes"); sys.exit(0)'))
        self.invoke("run")
        self.assertEqual(sorted(self.flags("build")), [(SOL, "high", "workspace-write"),
                                                      (SOL, "medium", "workspace-write")])

    def test_protected_router_not_loaded_by_preview_or_resume(self):
        self.fixture()
        self.invoke("run", expected=2, AUTO_DEV_MAX_PHASE_CLI_CALLS="1")
        (self.repo / ".auto_dev/routing.py").write_text("raise RuntimeError('do not load')\n")
        for command in ("routes", "resume"):
            self.assertIn("Protected harness", self.invoke(command, expected=2))
        self.assertEqual(len(self.h._calls(self.root)), 1)
