"""Offline queue tests using a fake orchestrator or a fake Codex CLI."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


FAKE = r"""
import hashlib, json, os, pathlib, subprocess, sys, time
repo = pathlib.Path.cwd().resolve()
root = pathlib.Path(os.environ["CODEX_HARNESS_STATE_ROOT"])
path = root / hashlib.sha256(os.fsencode(repo)).hexdigest()[:24] / "state.json"
path.parent.mkdir(parents=True, exist_ok=True)
log = root / "calls"
with log.open("a") as out:
    out.write(sys.argv[1] + "\n")
mode = os.environ.get("QUEUE_FAKE", "ok")
if mode == "stale":
    sys.exit(2)
if mode == "slow":
    time.sleep(.25)
state = dict(repo_path=str(repo), branch="feat/test",
             base=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
             phase=1, stage="completed")
exit_code = 0
if mode in ("pause", "retry", "interrupt", "unclear") or (mode == "once" and sys.argv[1] == "run"):
    state.update(stage="verify", pause_reason="simulated pause", retryable=mode != "pause")
    exit_code = {"interrupt": 130, "unclear": 0}.get(mode, 2)
    (repo / "TASKS.md").write_text("## Phase 1\n- [x] Test\n")
if mode == "wrong":
    state["repo_path"] = str(repo.parent)
path.write_text(json.dumps(state))
sys.exit(exit_code)
"""


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.repo = self.work / "example project"
        self.repo.mkdir()
        self.runner = self.work / "queue_runner.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / self.runner.name, self.runner)
        (self.work / "orchestrator.py").write_text(FAKE)
        self.root = self.work / "state"
        self.state = self.root / hashlib.sha256(os.fsencode(self.repo)).hexdigest()[:24] / "state.json"
        self.env = dict(os.environ, CODEX_HARNESS_STATE_ROOT=str(self.root), GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-b", "feat/test")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/SPEC.md").write_text("Test project")
        (self.repo / "TASKS.md").write_text("## Phase 1\n- [ ] Test\n")
        config = dict(branch="feat/test", phases=[dict(id=1, test_cmd="true")])
        (self.repo / "harness.json").write_text(json.dumps(config))
        self.git("add", ".")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def commit(self):
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                 "commit", "-m", "fixture", "--allow-empty")

    def cli(self, *args, mode="ok", expected=0):
        result = subprocess.run([sys.executable, "-I", str(self.runner), *args], cwd=self.work,
                                env=dict(self.env, QUEUE_FAKE=mode), text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout.strip()

    def rows(self):
        return json.loads(self.cli("watch", "--once"))

    def calls(self):
        return (self.root / "calls").read_text().splitlines()

    def test_observe_is_read_only_and_pending_job_is_dispatched_once(self):
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.root.exists())
        job = self.cli("enqueue", self.repo)
        self.assertEqual(job, self.cli("enqueue", self.repo / "docs/.."))
        self.assertEqual(self.rows()[0]["status"], "pending")
        self.assertFalse((self.root / "calls").exists())
        self.cli("run")
        self.cli("run")
        self.assertEqual(self.calls(), ["run"])
        self.assertEqual(self.rows()[0]["status"], "completed")

    def test_terminal_job_must_be_reviewed_before_queueing_again(self):
        job = self.cli("enqueue", self.repo)
        self.cli("archive", job, expected=1)
        self.cli("run")
        self.state.unlink()
        self.cli("enqueue", self.repo, expected=1)
        self.cli("archive", job)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.cli("enqueue", self.repo), job)
        self.assertEqual(self.calls(), ["run"])

    def test_duplicate_workers_claim_only_once(self):
        self.cli("enqueue", self.repo)
        cmd = [sys.executable, "-I", str(self.runner), "run"]
        with subprocess.Popen(cmd, cwd=self.work, env=dict(self.env, QUEUE_FAKE="slow")) as worker:
            self.cli("run", mode="slow")
            self.assertEqual(worker.wait(timeout=10), 0)
        self.assertEqual(self.calls(), ["run"])

    def test_changed_branch_head_inputs_and_nonroot_are_rejected(self):
        self.cli("enqueue", self.repo / "docs", expected=1)
        self.git("checkout", "-q", "-b", "other")
        self.cli("enqueue", self.repo, expected=1)
        self.git("checkout", "-q", "feat/test")
        self.cli("enqueue", self.repo)
        self.commit()
        self.cli("run", expected=2)
        self.assertFalse((self.root / "calls").exists())
        self.cli("enqueue", self.repo)
        (self.repo / "docs/SPEC.md").write_text("New task")
        self.cli("run", expected=2)
        self.assertFalse((self.root / "calls").exists())

    def test_retry_can_complete_after_checkbox_changes(self):
        self.cli("enqueue", self.repo)
        self.cli("run", mode="once")
        self.assertEqual(self.calls(), ["run", "resume"])
        self.assertEqual(self.rows()[0]["stage"], "completed")

    def test_changed_verifier_or_hooks_block_dispatch_but_caches_do_not(self):
        for target in (".auto_dev/verify.py", ".codex/hooks.json"):
            path = self.repo / target
            path.parent.mkdir()
            path.write_text("original")
            self.cli("enqueue", self.repo)
            path.write_text("replacement")
            self.cli("run", expected=2)
            self.assertFalse((self.root / "calls").exists())
        self.cli("enqueue", self.repo)
        cache = self.repo / ".auto_dev/__pycache__"
        cache.mkdir()
        (cache / "ignored").touch()
        (self.repo / ".codex/generated.pyc").touch()
        (self.repo / ".auto_dev/generated.pyo").touch()
        self.cli("run")
        self.assertEqual(self.calls(), ["run"])

    def test_real_orchestrator_resumes_one_read_only_timeout_within_budget(self):
        fixture = runpy.run_path(str(Path(__file__).with_name("test_harness.py")))
        repo, fake_codex, root = fixture["_make_repo"](self.work)
        self.runner = repo / ".auto_dev/queue_runner.py"
        log = root / "calls.jsonl"
        fake_codex.write_text(
            "import os, pathlib\n"
            "if not pathlib.Path(os.environ['FAKE_CODEX_LOG']).exists():\n"
            "    os.environ['FAKE_CODEX_SLEEP'] = '5'\n" + fake_codex.read_text()
        )
        self.env.update(CODEX_CLI_BIN=shlex.join([sys.executable, str(fake_codex)]),
                        FAKE_CODEX_LOG=str(log), FAKE_USAGE="1", FAKE_CODEX_SLEEP="0",
                        AUTO_DEV_CLI_TIMEOUT="1", AUTO_DEV_MAX_PHASE_CLI_CALLS="6")
        self.cli("enqueue", repo)
        self.cli("run", "--retries", "1")
        row, = self.rows()
        self.assertEqual((row["attempts"], row["status"], row["stage"]), (2, "completed", "completed"))
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        for call in calls[:2]:
            self.assertIn("read-only", call["args"])
            self.assertTrue(call["prompt_head"].startswith("Investigate the repository"))
        self.assertEqual((len(calls), row["phase_cli_calls"]), (12, 6))
        self.assertEqual([call["phase"] for call in calls if call["phase"]], ["1", "2"])

    def test_retry_cap_survives_rerun(self):
        self.cli("enqueue", self.repo)
        self.cli("run", "--retries", "3", expected=2)
        self.cli("run", "--retries", "2", mode="retry", expected=2)
        self.cli("run", mode="retry")
        self.assertEqual(self.calls(), ["run", "resume", "resume"])
        self.assertEqual(self.rows()[0]["status"], "attention")

    def test_no_retry_on_stale_pause_receipt(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps(dict(repo_path=str(self.repo), branch="feat/test",
                                              base=self.git("rev-parse", "HEAD"), stage="verify", retryable=True)))
        self.cli("enqueue", self.repo)
        self.cli("run", mode="stale", expected=2)
        self.assertEqual(self.calls(), ["resume"])

    def test_existing_pause_or_unknown_builder_requires_manual_recovery(self):
        self.state.parent.mkdir(parents=True)
        state = dict(repo_path=str(self.repo), branch="feat/test", base=self.git("rev-parse", "HEAD"))
        for evidence in (dict(stage="advisor_build_in_flight"), dict(stage="advisor_stopped"),
                         dict(stage="verify", pause_reason="Budget exhausted", retryable=False)):
            self.state.write_text(json.dumps({**state, **evidence}))
            self.cli("enqueue", self.repo, expected=1)
        self.assertEqual(self.rows(), [])
        self.assertFalse((self.root / "calls").exists())

    def test_unclassified_interrupt_incomplete_success_and_wrong_state_need_attention(self):
        for mode in ("pause", "interrupt", "unclear", "wrong"):
            with self.subTest(mode=mode):
                self.state.unlink(missing_ok=True)
                self.commit()
                self.cli("enqueue", self.repo)
                self.cli("run", mode=mode, expected=2)
                self.assertEqual(self.rows()[-1]["status"], "attention")
        self.assertEqual(self.calls(), ["run"] * 4)


if __name__ == "__main__":
    unittest.main()
