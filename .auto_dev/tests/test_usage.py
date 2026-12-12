"""Offline CLI event fixtures. No model or repository checkout is needed."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import types
import unittest


source = Path(__file__).resolve().parents[1] / "usage.py"
usage = types.ModuleType("usage_under_test")
exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), usage.__dict__)


def turn(inputs=100, cached=25, outputs=10):
    return {"type": "turn.completed", "usage": {
        "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs,
    }}


class UsageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.stdout = Path(scratch.name) / "stdout"
        self.state = {"phase": 1, "phase_cli_calls": 0}

    def start(self, call="one", role="builder", model="test-model"):
        self.state["phase_cli_calls"] += 1
        usage.start(self.state, call, role, model, "medium")

    def finish(self, *events, call="one", success=True):
        self.stdout.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
        return usage.finish(self.state, call, self.stdout, success)

    def test_multiple_turns_and_last_agent_message(self):
        self.start()
        result = self.finish(
            {"type": "thread.started"}, {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "draft"}},
            turn(), {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"decision":"approve"}'}},
            {"type": "item.completed", "item": {"type": "command_execution", "text": "noise"}},
            turn(50, 5, 20),
        )
        self.assertEqual(json.loads(result), {"decision": "approve"})
        totals = usage.summary(self.state, 180)
        self.assertEqual(totals["total_tokens"], 180)
        self.assertEqual(totals["cached_input_tokens"], 30)
        self.assertTrue(totals["complete"])
        usage.guard(self.state, 181)
        with self.assertRaisesRegex(ValueError, "180"):
            usage.guard(self.state, 180)

    def test_recovery_recounts_once_and_keeps_phase_history(self):
        self.start()
        self.finish(turn())
        self.state = json.loads(json.dumps(self.state))
        self.finish(turn())
        self.start("two", "reviewer")
        self.finish(turn(20, 5, 4), call="two")
        totals = usage.summary(self.state, 0)
        self.assertEqual(totals["by_model"]["test-model"]["total_tokens"], 134)
        self.assertEqual(totals["by_role"]["reviewer"]["calls"], 1)
        self.assertEqual(totals["by_role"]["builder"]["input_tokens"], 100)
        self.state.update(phase=2, phase_cli_calls=0)
        usage.guard(self.state, 1)
        self.assertEqual(usage.summary(self.state, 1)["total_tokens"], 0)
        self.assertIn("one", self.state["usage"])

    def test_legacy_in_flight_and_failed_calls_block_only_an_enabled_cap(self):
        self.state["phase_cli_calls"] = 1
        self.start()
        self.assertEqual(usage.summary(self.state, 0)["unknown_calls"], 2)
        self.finish(turn(), success=False)
        totals = usage.summary(self.state, 1)
        self.assertEqual((totals["unknown_calls"], totals["total_tokens"]), (2, 110))
        usage.guard(self.state, 0)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            usage.guard(self.state, 1000)

    def test_missing_or_invalid_counts_are_not_free_calls(self):
        self.start()
        for bad in ({"type": "turn.completed"}, turn(-1), turn(True), turn(outputs=1.25)):
            with self.subTest(event=bad):
                self.assertEqual(self.finish(bad), "")
                with self.assertRaises(ValueError):
                    usage.guard(self.state, 1000)
        self.finish(turn(0, 0, 0))
        usage.guard(self.state, 1)
        self.assertEqual(usage.summary(self.state, 1)["cached_input_tokens"], 0)

    def test_missing_cache_detail_keeps_the_known_input_total(self):
        self.start()
        data = turn()
        del data["usage"]["cached_input_tokens"]
        self.finish(data)
        self.assertIsNone(usage.summary(self.state, 0)["cached_input_tokens"])
        with self.assertRaisesRegex(ValueError, "110"):
            usage.guard(self.state, 110)

    def test_fallback_preserves_plain_text_and_schema_without_exporting_events(self):
        self.start()
        self.stdout.write_bytes(b"first\r\nsecond\r\n")
        self.assertEqual(usage.finish(self.state, "one", self.stdout, True), "first\nsecond")
        self.assertEqual(json.loads(self.finish({"decision": "approve"})), {"decision": "approve"})
        self.assertEqual(self.finish({"type": "thread.started"}, turn()), "")
        self.stdout.write_text(json.dumps(turn()) + '\n{"type":', encoding="utf-8")
        self.assertEqual(usage.finish(self.state, "one", self.stdout, True), "")
        self.assertFalse(usage.summary(self.state, 1)["complete"])


if __name__ == "__main__":
    unittest.main()
