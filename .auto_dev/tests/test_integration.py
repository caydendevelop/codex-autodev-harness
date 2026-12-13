"""Exercise the real orchestration loop with two cooperating fake CLI processes."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import test_harness


FAKE_PARTITIONS = r'''
if "You own only partition " in prompt:
    name = prompt.split("You own only partition ", 1)[1].split(":", 1)[0]
    assert name in ("api", "web")
    peer = "web" if name == "api" else "api"
    barrier = log_file.parent
    (barrier / (name + ".started")).write_text(str(pathlib.Path.cwd()))
    deadline = time.monotonic() + 8
    while not (barrier / (peer + ".started")).exists():
        if time.monotonic() > deadline:
            sys.exit("the other partition never started concurrently")
        time.sleep(0.02)
    pathlib.Path(name + ".txt").write_text(name)
    if name == "web" and os.environ.get("FAKE_PARTITION_ESCAPE"):
        pathlib.Path("unowned.txt").write_text("outside")
    emit("Finished " + name)
    sys.exit(0)

if prompt.startswith("Review Phase"):
    assert (log_file.parent / "verified").exists(), "review preceded isolated tests"
    assert pathlib.Path("api.txt").read_text() == "api"
    assert pathlib.Path("web.txt").read_text() == "web"
    (log_file.parent / "reviewed").touch()
'''


COMBINED_TEST = '''
import os
from pathlib import Path
import unittest


class Combined(unittest.TestCase):
    def test_both_partitions_visible(self):
        self.assertEqual(Path("api.txt").read_text(), "api")
        self.assertEqual(Path("web.txt").read_text(), "web")
        Path(os.environ["FAKE_CODEX_LOG"]).with_name("verified").touch()
'''


def prepare(repo):
    config_path = repo / "harness.json"
    config = json.loads(config_path.read_text())
    config["phases"] = config["phases"][:1]
    config["phases"][0]["builders"] = [
        {"id": "api", "task": "Write api.txt", "paths": ["api.txt"]},
        {"id": "web", "task": "Write web.txt", "paths": ["web.txt"]},
    ]
    config_path.write_text(json.dumps(config))
    (repo / "tests/phase_01/test_both.py").write_text(COMBINED_TEST)


class ParallelIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.helpers = test_harness.HarnessRegressionTests()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo, self.fake, self.state_root = test_harness._make_repo(Path(temporary.name), prepare)
        marker = 'if prompt.startswith("Investigate the repository"):'
        script = self.fake.read_text()
        self.assertEqual(script.count(marker), 1)
        self.fake.write_text(script.replace(marker, FAKE_PARTITIONS + "\n" + marker))

    def invoke(self, command="run", **env):
        return self.helpers._run_orch(self.repo, self.fake, self.state_root, command, extra_env=env)

    def test_parallel_workers_join_before_verification_and_review(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        directories = {(self.state_root / (name + ".started")).read_text() for name in ("api", "web")}
        self.assertEqual(len(directories), 2)
        self.assertNotIn(str(self.repo), directories)
        calls = self.helpers._calls(self.state_root)
        builders = [c for c in calls if "workspace-write" in c["args"]]
        self.assertEqual(len(builders), 2)
        self.assertTrue(all(c["hook_env"] == [] for c in builders))
        self.assertTrue((self.state_root / "reviewed").exists())
        self.assertEqual(sum(c["prompt_head"].startswith("Review Phase") for c in calls), 1)
        self.assertEqual(sum(c["prompt_head"].startswith("Final review") for c in calls), 1)
        state = self.helpers._full_state(self.state_root)
        self.assertEqual(state["stage"], "completed")
        self.assertEqual(state["phase_cli_calls"], len(calls))

    def test_out_of_scope_requires_recovery_before_replay(self):
        result = self.invoke(FAKE_PARTITION_ESCAPE="1")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("out-of-scope", result.stdout + result.stderr)
        self.assertEqual(self.helpers._full_state(self.state_root)["stage"], "build_in_flight")
        for name in ("api.txt", "web.txt", "unowned.txt"):
            self.assertFalse((self.repo / name).exists())
        before = self.helpers._calls(self.state_root)
        result = self.invoke("resume")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.helpers._calls(self.state_root), before)
        self.assertFalse((self.state_root / "reviewed").exists())

    def test_partial_budget_never_launches_one_worker(self):
        # Three planning calls fit, but two concurrent builders cannot share the last slot.
        result = self.invoke(AUTO_DEV_MAX_PHASE_CLI_CALLS="4")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        calls = self.helpers._calls(self.state_root)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any("workspace-write" in c["args"] for c in calls))
        self.assertEqual(self.helpers._full_state(self.state_root)["phase_cli_calls"], 3)
        self.assertFalse(list(self.state_root.glob("*.started")))
