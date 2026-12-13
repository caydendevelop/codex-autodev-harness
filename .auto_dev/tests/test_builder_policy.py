"""Check write-capable model selection at preflight and dispatch, without real CLI access."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_harness


orch = test_harness._load_source(test_harness.TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "builder_policy")
SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"
LUNA = "gpt-6-luna"
TERRA = "gpt-6-terra"


class BuilderPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.cli, self.root = test_harness._make_repo(Path(tmp.name))
        self.helper = test_harness.HarnessRegressionTests()
        self.path = self.repo / "harness.json"
        self.cfg = json.loads(self.path.read_text())

    def invoke(self, command):
        return self.helper._run_orch(self.repo, self.cli, self.root, command)

    def reject_before_any_call(self, source, model):
        self.cfg["models"][source]["model"] = model
        self.path.write_text(json.dumps(self.cfg))
        for command in ("routes", "run"):
            result = self.invoke(command)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(f"models.{source}.model", result.stderr)
            self.assertIn("Sol or Astra", result.stderr)
        self.assertFalse((self.root / "calls.jsonl").exists())
        self.assertFalse(list(self.root.rglob("state.json")))

    def test_no_dynamic_builder_source_can_grant_writes_to_luna_or_terra(self):
        for source in ("builder", "advisor_plan", "advisor_triage"):
            original = self.cfg["models"][source]["model"]
            for model in (LUNA, TERRA):
                with self.subTest(source=source, model=model):
                    self.reject_before_any_call(source, model)
            self.cfg["models"][source]["model"] = original

    def test_no_bypass_in_legacy_or_disabled_routing(self):
        self.cfg.pop("routing")
        self.reject_before_any_call("builder", TERRA)
        self.cfg["routing"] = {"enabled": False}
        self.reject_before_any_call("builder", LUNA)

    def test_unrecognized_model_aliases_cannot_grant_writes(self):
        for model in (None, "", "luna", "Terra", "gpt-6-luna-sol", "unknown-astra", "sol\n", "default"):
            with self.subTest(model=model), self.assertRaises(orch.OrchestratorError):
                orch.require_builder_model(model, "unit")

    def test_legacy_non_writer_can_still_use_a_read_only_model(self):
        self.cfg.pop("routing")
        self.cfg["phases"] = self.cfg["phases"][:1]
        self.cfg["models"]["advisor_plan"]["model"] = TERRA
        self.cfg["models"]["builder"]["model"] = ASTRA
        self.path.write_text(json.dumps(self.cfg))
        result = self.invoke("run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actual = [self.helper._cli_flags(c) for c in self.helper._calls(self.root)]
        self.assertIn((TERRA, "high", "read-only"), actual)
        self.assertEqual([m for m, _, sandbox in actual if sandbox == "workspace-write"], [ASTRA])

    def test_resume_rechecks_models_before_reusing_saved_work(self):
        result = self.helper._run_orch(self.repo, self.cli, self.root, "run",
                                       extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "3"})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.cfg["models"]["builder"]["model"] = TERRA
        self.path.write_text(json.dumps(self.cfg))
        resumed = self.invoke("resume")
        self.assertEqual(resumed.returncode, 1)
        self.assertIn("Sol or Astra", resumed.stderr)
        self.assertEqual(len(self.helper._calls(self.root)), 3)
        self.assertFalse(any("workspace-write" in c["args"] for c in self.helper._calls(self.root)))

    def test_illegal_second_partition_stops_whole_batch_before_reserving_usage(self):
        h = orch.Harness(self.repo, state_root=self.root)
        h.validate_builder_sources()
        state = h.init_state()
        jobs = [{"id": part, "prompt": "test", "cwd": self.repo} for part in ("a", "b")]
        # Simulate a future routing mistake after a valid configuration passed preflight.
        choices = [{"model": m, "effort": "medium", "reason": "test"} for m in (SOL, LUNA)]
        with patch.object(orch.routing, "choose", side_effect=choices), patch.object(h, "prepare_call") as prepare:
            with self.assertRaisesRegex(orch.OrchestratorError, "Sol or Astra"):
                h.invoke_batch(state, "builder", jobs)
            prepare.assert_not_called()
        self.assertEqual(state["phase_cli_calls"], 0)
        self.assertFalse(state.get("usage"))
