"""Exercise the optional live-search role with a local fake CLI and no network."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import test_harness


APPROVED = {"query": "Python asyncio TaskGroup cancellation", "domains": ["docs.python.org", "peps.python.org"]}
SOURCE = "https://docs.python.org/3/library/asyncio-task.html"
LIVE = 'web_search="live"'

FAKE_WEB = r'''
if "Search official public documentation" in prompt:
    cwd = pathlib.Path.cwd()
    capture = {"cwd": str(cwd), "files": [p.name for p in cwd.iterdir()], "prompt": prompt}
    (log_file.parent / "research-input.json").write_text(json.dumps(capture))
    action = {"type": "search", "query": approved_query}
    if os.environ.get("FAKE_BAD_SEARCH"):
        action = {"type": "open_page", "url": source_url}
    print(json.dumps({"type": "item.completed", "item": {"type": "web_search", "action": action}}))
    print(json.dumps({"type": "turn.completed", "usage": {
        "input_tokens": 10, "cached_input_tokens": 6, "output_tokens": 5}}))
    out_path.write_text(json.dumps({"summary": "Task groups wait for all tasks.", "sources": [source_url]}))
    sys.exit(0)
if source_url in prompt:
    (log_file.parent / "citation-used").touch()
'''


def prepare(repo):
    path = repo / "harness.json"
    config = json.loads(path.read_text())
    config["phases"] = config["phases"][:1]
    config["phases"][0]["web_research"] = APPROVED
    path.write_text(json.dumps(config))
    for name in ("docs/SPEC.md", "TASKS.md"):
        with (repo / name).open("a") as f:
            f.write("\nPRIVATE-PROJECT-MARKER\n")


class WebIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.helpers = test_harness.HarnessRegressionTests()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.fake, self.root = test_harness._make_repo(Path(tmp.name), prepare)
        script = self.fake.read_text()
        marker = "def emit(text):"
        self.assertEqual(script.count(marker), 1)
        constants = f"approved_query = {APPROVED['query']!r}\nsource_url = {SOURCE!r}\n"
        self.fake.write_text(script.replace(marker, constants + FAKE_WEB + "\n" + marker))

    def invoke(self, command="run", expected=0, **env):
        result = self.helpers._run_orch(self.repo, self.fake, self.root, command,
                                        extra_env={"FAKE_USAGE": "1", **env})
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return self.helpers._full_state(self.root), self.helpers._calls(self.root)

    def test_live_role_uses_only_approved_input_in_empty_read_only_directory(self):
        state, calls = self.invoke()
        self.assertEqual(state["stage"], "completed")
        for call in calls[1:]:
            self.assertIn('web_search="disabled"', call["args"])
            self.assertNotIn(LIVE, call["args"])
        args = calls[0]["args"]
        self.assertIn("--ephemeral", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("features.shell_tool=false", args)
        self.assertIn("features.plugins=false", args)
        self.assertIn("--skip-git-repo-check", args)
        self.assertIn("--output-schema", args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertFalse(calls[0]["hook_env"])
        options = [args[i + 1] for i, arg in enumerate(args) if arg == "-c"]
        self.assertIn(LIVE, options)
        self.assertIn("features.apps=false", options)
        self.assertIn("sandbox_workspace_write.network_access=false", options)
        self.assertIn('model_reasoning_effort="medium"', options)
        allowed, = [value for value in options if value.startswith("tools.web_search.allowed_domains=")]
        self.assertEqual(json.loads(allowed.split("=", 1)[1]), APPROVED["domains"])
        capture = json.loads((self.root / "research-input.json").read_text())
        cwd = Path(capture["cwd"])
        self.assertFalse(cwd.is_relative_to(self.repo.resolve()))
        self.assertEqual(capture["files"], [])
        self.assertFalse(cwd.exists())
        prompt = capture["prompt"]
        self.assertEqual(json.loads(prompt.splitlines()[-1]), APPROVED)
        self.assertNotIn("PRIVATE-PROJECT-MARKER", prompt)
        self.assertNotIn(str(self.repo), prompt)
        self.assertTrue((self.root / "citation-used").exists())

    def test_budget_resume_reuses_completed_search_and_usage(self):
        paused, before = self.invoke(expected=2, AUTO_DEV_MAX_PHASE_CLI_CALLS="2")
        self.assertEqual(len(before), 2)
        self.assertIn(SOURCE, paused["web_notes"])
        state, calls = self.invoke("resume", AUTO_DEV_MAX_PHASE_CLI_CALLS="7")
        self.assertEqual(state["stage"], "completed")
        self.assertEqual(state["phase_cli_calls"], len(calls))
        self.assertEqual(sum(LIVE in call["args"] for call in calls), 1)
        usage, = [record for record in state["usage"].values() if record["role"] == "researcher"]
        self.assertTrue(usage["complete"])
        self.assertEqual((usage["input_tokens"], usage["output_tokens"]), (10, 5))

    def test_withdrawn_research_invalidates_the_saved_plan_while_waiting_for_review(self):
        paused, _ = self.invoke(expected=2, AUTO_DEV_MAX_PHASE_CLI_CALLS="5")
        self.assertEqual(paused["stage"], "verify")
        self.assertIn(SOURCE, paused["context"])
        path = self.repo / "harness.json"
        cfg = json.loads(path.read_text())
        del cfg["phases"][0]["web_research"]
        path.write_text(json.dumps(cfg))
        result = self.helpers._run_orch(self.repo, self.fake, self.root, "pin", "Withdraw search")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / "citation-used").unlink()
        state, calls = self.invoke("resume")
        self.assertNotIn("web_notes", state)
        self.assertNotIn(SOURCE, state["context"])
        self.assertFalse((self.root / "citation-used").exists())
        self.assertEqual(sum(LIVE in call["args"] for call in calls), 1)

    def test_plausible_citation_without_a_completed_search_stops_before_planning(self):
        state, calls = self.invoke(expected=2, FAKE_BAD_SEARCH="1")
        self.assertEqual(len(calls), 1)
        self.assertIn(LIVE, calls[0]["args"])
        self.assertFalse(state.get("web_notes"))
        self.assertFalse(state["retryable"])
        self.assertTrue(state["pause_reason"])
