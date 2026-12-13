"""Regression tests for the generic Codex CLI AutoDev Harness."""
from __future__ import annotations

import ast
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest

TEMPLATE_ROOT = Path(__file__).resolve().parents[2]


FAKE_CODEX = r"""#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys, time

args = sys.argv[1:]
out_path = None
for i, a in enumerate(args):
    if a == "-o" and i + 1 < len(args):
        out_path = pathlib.Path(args[i + 1])

prompt = sys.stdin.read()
mode = os.environ.get("FAKE_CODEX_MODE", "happy")
log_file = pathlib.Path(os.environ["FAKE_CODEX_LOG"])
with log_file.open("a") as f:
    f.write(json.dumps({
        "args": args,
        "gocache": os.environ.get("GOCACHE"),
        "phase": os.environ.get("AUTO_DEV_PHASE"),
        "hook_env": sorted(k for k in os.environ if k in (
            "AUTO_DEV_RUN_ID", "AUTO_DEV_PHASE", "AUTO_DEV_STATE_DIR", "AUTO_DEV_MAX_HOOK_BLOCKS", "AUTO_DEV_TEST_TIMEOUT")),
        "prompt_head": prompt[:160],
        "prompt_tail": prompt[-300:],
        "markers": [m for m in ("GATE INTEGRITY WARNINGS", "Keep harness.json", "- [ ] Implement core module",
                                "AMEND-MARKER", "FINAL-MARKER", "NOTES: tests live")
                    if m in prompt],
    }) + "\n")

fail_if = os.environ.get("FAKE_CODEX_FAIL_IF")
if fail_if and fail_if in prompt:
    print("simulated transient CLI failure", file=sys.stderr)
    sys.exit(3)

sleep_for = float(os.environ.get("FAKE_CODEX_SLEEP", "0"))
if sleep_for:
    print("fake codex started", flush=True)
    heartbeat = os.environ.get("FAKE_CODEX_HEARTBEAT")
    if heartbeat:
        # A grandchild that outlives this process unless the whole group is killed.
        subprocess.Popen([sys.executable, "-c",
            "import sys, time\nwhile True:\n    open(sys.argv[1], 'a').write('x')\n    time.sleep(0.05)",
            heartbeat])
    time.sleep(sleep_for)

def emit(text):
    # Inject one malformed reply per matching prompt prefix, across CLI processes.
    overrides = json.loads(os.environ.get("FAKE_BAD_ONCE", "{}"))
    for index, (prefix, bad_reply) in enumerate(overrides.items()):
        marker = log_file.parent / f"bad-{index}"
        if prompt.startswith(prefix) and not marker.exists():
            marker.touch()
            text = bad_reply
    if os.environ.get("FAKE_USAGE"):
        print(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 10, "cached_input_tokens": 6, "output_tokens": 5}}))
    if os.environ.get("FAKE_CODEX_STDOUT_ONLY"):
        # Ignores -o: the answer is only on stdout, with noise on stderr.
        sys.stdout.write(text + ("\r\n" if "--output-schema" in args else "\r\nsecond line\r\n"))
        sys.stdout.flush()
        print("STDERR-NOISE: deprecation warning", file=sys.stderr, flush=True)
    elif out_path:
        out_path.write_text(text, encoding="utf-8")
    else:
        print(text)

if prompt.startswith("Investigate the repository"):
    notes = "NOTES: tests live under tests/phase_NN; follow existing style."
    if "--output-schema" in args:
        if os.environ.get("FAKE_CODEX_STDOUT_ONLY"):
            notes += "\nsecond line"
        model = args[args.index("--model") + 1]
        decision = json.loads(os.environ.get("FAKE_INVESTIGATION", "{}")).get(model, "ready")
        emit(json.dumps({"decision": decision, "notes": notes}))
    else:
        emit(notes)
elif prompt.startswith("Summarize failed tests"):
    assert "EXAMPLE-PRIVATE" not in prompt
    emit("The first test failed before cleanup.")
elif prompt.startswith("Write the implementation plan"):
    emit("1. Implement phase cleanly and pass verifier.")
elif prompt.startswith("Gate the implementation plan"):
    if os.environ.get("FAKE_PLAN") == "revise":
        emit(json.dumps({"decision": "revise", "findings": "Plan misses error handling.",
                         "amendments": ["AMEND-MARKER: add the invalid-id error test first."]}))
    else:
        emit(json.dumps({"decision": "approve", "findings": "Plan covers the phase.", "amendments": []}))
elif prompt.startswith("Final review of the whole work"):
    flag = pathlib.Path(os.environ["FAKE_CODEX_LOG"] + ".final-rejected")
    if os.environ.get("FAKE_FINAL") == "reject_once" and not flag.exists():
        flag.write_text("1")
        emit(json.dumps({"decision": "changes_requested", "findings": "FINAL-MARKER: phase 1 regression",
                         "blocked_criteria": ["P1-1"], "backlog": []}))
    elif os.environ.get("FAKE_FINAL") == "reject_always":
        emit(json.dumps({"decision": "changes_requested", "findings": "FINAL-MARKER: still wrong",
                         "blocked_criteria": ["P1-1"], "backlog": []}))
    else:
        emit(json.dumps({"decision": "approve", "findings": "Whole work meets the spec.", "blocked_criteria": [], "backlog": []}))
elif "Plan the next repair" in prompt:
    if os.environ.get("FAKE_TRIAGE") == "stop":
        emit(json.dumps({"decision": "stop", "findings": "Spec is contradictory."}))
    else:
        emit(json.dumps({"decision": "repair", "findings": "Fix the failing phase checklist."}))
elif "Review Phase" in prompt or "Re-review Phase" in prompt:
    if mode == "always_reject":
        emit(json.dumps({"decision": "changes_requested", "findings": "Needs repair", "blocked_criteria": ["P1-1"], "backlog": ["polish"]}))
    elif mode == "reject_once":
        if "Round 2+ review" in prompt:
            emit(json.dumps({"decision": "approve", "findings": "Round-1 blocker verified fixed.", "blocked_criteria": [], "backlog": []}))
        else:
            emit(json.dumps({"decision": "changes_requested", "findings": "Fix R1-ONLY-MARKER", "blocked_criteria": ["P1-1"], "backlog": []}))
    elif mode == "contradictory_approve":
        emit(json.dumps({"decision": "approve", "findings": "Looks ok", "blocked_criteria": ["P1-1"], "backlog": []}))
    else:
        emit(json.dumps({"decision": "approve", "findings": "All criteria met.", "blocked_criteria": [], "backlog": []}))
elif "Implement Phase" in prompt:
    phase = int(os.environ["AUTO_DEV_PHASE"])
    if os.environ.get("FAKE_BUILDER_ACTION") == "hide_red_test" and phase == 1:
        pathlib.Path(".gitattributes").write_text("tests/phase_01/test_red.py export-ignore\n")
    if mode in ("happy", "reject_once"):
        # Check off current phase in TASKS.md
        tp = pathlib.Path("TASKS.md")
        lines = tp.read_text(encoding="utf-8").splitlines(keepends=True)
        in_p = False
        new_lines = []
        for ln in lines:
            if ln.strip().startswith(f"## Phase {phase}"):
                in_p = True
            elif ln.strip().startswith("## Phase "):
                in_p = False
            if in_p and ln.startswith("- [ ] "):
                ln = "- [x] " + ln[6:]
            new_lines.append(ln)
        tp.write_text("".join(new_lines), encoding="utf-8")
    elif mode == "exhaust_hook":
        # Simulate Stop Hook running 3 times on an unchecked phase
        for _ in range(3):
            subprocess.run(
                [sys.executable, "-I", ".codex/stop_gate.py"],
                input=json.dumps({"session_id": "sess-1"}),
                text=True,
                capture_output=True,
            )
    action = os.environ.get("FAKE_BUILDER_ACTION", "")
    if action == "tamper_config":
        cfg = json.loads(pathlib.Path("harness.json").read_text())
        for p in cfg["phases"]:
            p["test_cmd"] = "true"
        pathlib.Path("harness.json").write_text(json.dumps(cfg))
    elif action == "tamper_verifier":
        pathlib.Path(".auto_dev/verify.py").write_text("import sys\nsys.exit(0)\n")
    elif action == "add_hook_file":
        pathlib.Path(".codex/extra.py").write_text("print('x')\n")
    elif action == "write_pyc":
        pathlib.Path(".auto_dev/__pycache__").mkdir(exist_ok=True)
        pathlib.Path(".auto_dev/__pycache__/verify.cpython-399.pyc").write_bytes(b"junk")
    elif action == "edit_old_tests" and phase == 2:
        pathlib.Path("tests/phase_01/test_smoke.py").write_text(
            "import unittest\n\n\nclass Phase1SmokeTest(unittest.TestCase):\n"
            "    def test_placeholder(self):\n        pass  # assertion removed by the Builder\n")
    emit("Builder finished.")
else:
    emit("ok")
"""


def _load_source(path: Path, name: str):
    """Load a harness module from source without touching sys.path or __pycache__."""
    module = types.ModuleType(name)
    module.__file__ = str(path)
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
    return module


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout


# The v1.2.3 template harness.json, kept verbatim to test that a v1.2.3 config and state still resume under v1.3.
V123_HARNESS_JSON = """\
{
  "project_name": "my-project",
  "branch": "feat/auto-dev",
  "spec_file": "docs/SPEC.md",
  "tasks_file": "TASKS.md",
  "auth": {
    "forced_login_method": "chatgpt",
    "strip_env": [
      "OPENAI_API_KEY",
      "CODEX_API_KEY"
    ]
  },
  "models": {
    "coordinator": {
      "model": "gpt-6-luna",
      "effort": "low"
    },
    "builder": {
      "model": "gpt-6.2-sol",
      "effort": "medium"
    },
    "reviewer": {
      "model": "gpt-6.2-sol",
      "effort": "medium"
    },
    "advisor_triage": {
      "model": "gpt-6.2-astra",
      "effort": "high"
    },
    "advisor_reviewer": {
      "model": "gpt-6.2-astra",
      "effort": "medium"
    }
  },
  "budgets": {
    "max_review_rounds": 2,
    "max_advisor_attempts": 5,
    "max_phase_cli_calls": 20,
    "max_hook_blocks": 3,
    "cli_timeout_seconds": 1800,
    "test_timeout_seconds": 900,
    "auto_accept_on_green_cap": false
  },
  "phases": [
    {
      "id": 1,
      "name": "Phase 1 — Core Foundation",
      "test_cmd": "python3 -m unittest discover -s tests/phase_01 -v",
      "test_paths": [
        "tests/phase_01"
      ]
    },
    {
      "id": 2,
      "name": "Phase 2 — Feature Integration",
      "test_cmd": "python3 -m unittest discover -s tests/phase_02 -v",
      "test_paths": [
        "tests/phase_02"
      ]
    }
  ]
}
"""


RED_TEST = "import unittest\nclass Fail(unittest.TestCase):\n    def test_fail(self): self.fail('red')\n"


def _make_repo(tmp: Path, prepare=None) -> tuple[Path, Path, Path]:
    """Create a committed repo from the template; `prepare(repo)` edits it before the commit."""
    repo = tmp / "repo"
    shutil.copytree(TEMPLATE_ROOT, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
    # The exported template fails until the user supplies project acceptance tests.
    for phase in (1, 2):
        smoke = repo / f"tests/phase_{phase:02d}/test_smoke.py"
        smoke.write_text(
            "import unittest\nfrom pathlib import Path\n\n"
            "class FixtureSmoke(unittest.TestCase):\n"
            "    def test_phase_exists(self):\n"
            f"        self.assertIn('## Phase {phase}', Path('TASKS.md').read_text())\n",
            encoding="utf-8",
        )
    if prepare:
        prepare(repo)
    subprocess.run(["git", "init", "-b", "feat/auto-dev"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    fake_codex = tmp / "fake-codex"
    fake_codex.write_text(FAKE_CODEX, encoding="utf-8")
    fake_codex.chmod(0o755)
    state_root = tmp / "state"
    return repo, fake_codex, state_root


class HarnessRegressionTests(unittest.TestCase):
    def _run_orch(self, repo, fake_codex, state_root, *args, extra_env=None):
        env = dict(
            os.environ,
            CODEX_CLI_BIN=f"{sys.executable} {fake_codex}",
            CODEX_HARNESS_STATE_ROOT=str(state_root),
            FAKE_CODEX_LOG=str(state_root / "calls.jsonl"),
        )
        state_root.mkdir(parents=True, exist_ok=True)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, "-I", str(repo / ".auto_dev/orchestrator.py"), *args],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _status(self, repo, fake_codex, state_root) -> dict:
        return json.loads(self._run_orch(repo, fake_codex, state_root, "status").stdout)

    def _full_state(self, state_root) -> dict:
        return json.loads(next(state_root.rglob("state.json")).read_text())

    def _calls(self, state_root) -> list:
        return [json.loads(ln) for ln in (state_root / "calls.jsonl").read_text().splitlines()]

    def test_full_two_phase_promotion(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("All configured phases completed", res.stdout)
            st = json.loads(self._run_orch(repo, fake_codex, state_root, "status").stdout)
            self.assertEqual(st["stage"], "completed")
            self.assertEqual(st["phase"], 2)

    def test_advisor_attempt_circuit_breaker_on_failing_tests(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            (repo / "tests/phase_01/test_smoke.py").write_text(
                "import unittest\nclass Fail(unittest.TestCase):\n    def test_fail(self): self.fail('red')\n"
            )
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={"FAKE_CODEX_MODE": "exhaust_hook", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "2"},
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max advisor attempts (2)", res.stdout)

    def test_auto_checks_tasks_when_builder_leaves_boxes_unchecked(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={"FAKE_CODEX_MODE": "no_tasks_edit"},
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("All configured phases completed", res.stdout)
            tasks_text = (repo / "TASKS.md").read_text(encoding="utf-8")
            self.assertNotIn("- [ ] ", tasks_text)

    def test_green_cap_auto_promotes_when_tests_pass(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={
                    "FAKE_CODEX_MODE": "always_reject",
                    "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1",
                    "AUTO_DEV_MAX_PHASE_CLI_CALLS": "20",
                    "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1",
                },
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("auto-accepting and promoting", res.stdout)
            self.assertIn("All configured phases completed", res.stdout)

    def test_total_cli_call_hard_budget(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={"FAKE_CODEX_MODE": "always_reject", "AUTO_DEV_MAX_PHASE_CLI_CALLS": "4"},
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max CLI calls (4)", res.stdout)

    def test_stop_hook_finite_inner_budget(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _, state_root = _make_repo(Path(td))
            (repo / "tests/phase_01/test_smoke.py").write_text(
                "import unittest\nclass Fail(unittest.TestCase):\n    def test_fail(self): self.fail('red')\n"
            )
            env = dict(
                os.environ,
                AUTO_DEV_RUN_ID="run123",
                AUTO_DEV_PHASE="1",
                AUTO_DEV_STATE_DIR=str(state_root),
                AUTO_DEV_MAX_HOOK_BLOCKS="3",
            )
            outputs = []
            for _ in range(3):
                r = subprocess.run(
                    [sys.executable, "-I", ".codex/stop_gate.py"],
                    cwd=str(repo),
                    input=json.dumps({"session_id": "s1"}),
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0)
                outputs.append(r.stdout.strip())
            self.assertIn("block", outputs[0])
            self.assertIn("block", outputs[1])
            self.assertEqual(outputs[2], "")
            rec = json.loads((state_root / "hook-receipts" / "stop-run123.json").read_text())
            self.assertEqual(rec["status"], "exhausted")
            self.assertEqual(rec["blocks"], 3)

    def test_manual_promote_records_audit_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            # Run until CLI budget pauses during Phase 1 after Phase 1 checklist is checked
            tp = repo / "TASKS.md"
            tp.write_text(tp.read_text().replace("- [ ] Implement core module", "- [x] Implement core module"))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            prom = self._run_orch(repo, fake_codex, state_root, "promote", "--manual", "owner-verified-p1")
            self.assertEqual(prom.returncode, 0, prom.stdout + prom.stderr)
            st = json.loads(self._run_orch(repo, fake_codex, state_root, "status").stdout)
            self.assertEqual(st["phase"], 2)
            self.assertEqual(st["stage"], "build")

    def test_r2_delta_only_rereview_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={"FAKE_CODEX_MODE": "reject_once"},
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            calls = [json.loads(ln) for ln in (state_root / "calls.jsonl").read_text().splitlines()]
            rereviews = [c for c in calls if "Round 2+ review" in c.get("prompt_head", "")]
            self.assertGreaterEqual(len(rereviews), 1, calls)
            receipts = list(state_root.rglob("p1-r1-*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertEqual(json.loads(receipts[0].read_text())["blocked_criteria"], ["P1-1"])

    def test_green_cap_pauses_by_default_when_auto_accept_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={
                    "FAKE_CODEX_MODE": "always_reject",
                    "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1",
                    "AUTO_DEV_MAX_PHASE_CLI_CALLS": "20",
                },
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max advisor attempts (1)", res.stdout)

    def test_contradictory_approve_with_blocked_criteria_pauses_without_promotion(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={"FAKE_CODEX_MODE": "contradictory_approve"},
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("contradicts non-empty blocked_criteria", res.stdout)
            st = json.loads(self._run_orch(repo, fake_codex, state_root, "status").stdout)
            self.assertEqual(st["phase"], 1)
            state_file = next(state_root.rglob("state.json"))
            full_state = json.loads(state_file.read_text())
            self.assertFalse(any(h.get("decision") == "approve" for h in full_state.get("history", [])))
            receipts = list(state_root.rglob("p1-r1-*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertEqual(json.loads(receipts[0].read_text())["blocked_criteria"], ["P1-1"])

    # ------------------------------------------------------------------
    # v1.2.3 — 1. Gate integrity
    # ------------------------------------------------------------------

    def test_builder_changes_to_protected_files_pause_and_never_promote(self):
        for action, expected in (
            ("tamper_config", "M\tharness.json"),
            ("tamper_verifier", "M\t.auto_dev/verify.py"),
            ("add_hook_file", "A\t.codex/extra.py"),
        ):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as td:
                repo, fake_codex, state_root = _make_repo(Path(td))
                env = {
                    "FAKE_BUILDER_ACTION": action,
                    "FAKE_CODEX_MODE": "always_reject",
                    "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1",
                    "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1",
                }
                res = self._run_orch(repo, fake_codex, state_root, "run", extra_env=env)
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("Protected harness files differ", res.stdout)
                self.assertIn(expected, res.stdout)
                state = self._full_state(state_root)
                self.assertEqual(state["phase"], 1)
                self.assertFalse(any(h.get("decision") == "approve" for h in state["history"]))
                self.assertNotIn("- [x] ", (repo / "TASKS.md").read_text())

                # Resuming without restoring the files stops again, before any model call.
                calls_before = len(self._calls(state_root))
                again = self._run_orch(repo, fake_codex, state_root, "resume", extra_env=env)
                self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
                self.assertIn("Protected harness files differ", again.stdout)
                self.assertEqual(len(self._calls(state_root)), calls_before)

                # Restoring from the pinned baseline (as the message instructs) unblocks the run.
                if action == "add_hook_file":
                    (repo / ".codex/extra.py").unlink()
                else:
                    _git(repo, "restore", f"--source={state['harness_baseline']}", "--worktree", "--",
                         ".auto_dev", ".codex", "harness.json")
                done = self._run_orch(repo, fake_codex, state_root, "resume")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("All configured phases completed", done.stdout)

    def test_orchestrator_can_run_from_a_trusted_copy_outside_the_workspace(self):
        # The copy inside the repository is Builder-writable; the owner may run an
        # identical copy kept elsewhere against the repository as the working directory.
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            trusted = Path(td) / "trusted" / ".auto_dev"
            shutil.copytree(repo / ".auto_dev", trusted, ignore=shutil.ignore_patterns("__pycache__", "tests"))
            env = dict(
                os.environ,
                CODEX_CLI_BIN=f"{sys.executable} {fake_codex}",
                CODEX_HARNESS_STATE_ROOT=str(state_root),
                FAKE_CODEX_LOG=str(state_root / "calls.jsonl"),
                FAKE_BUILDER_ACTION="tamper_verifier",
            )
            state_root.mkdir(parents=True, exist_ok=True)
            runs = [
                subprocess.run([sys.executable, "-I", str(trusted / "orchestrator.py"), cmd],
                               cwd=str(repo), env=env, capture_output=True, text=True, timeout=60)
                for cmd in ("run", "resume")
            ]
            for res in runs:
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("M\t.auto_dev/verify.py", res.stdout)

    def test_owner_change_to_harness_config_requires_pin(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            cfg = json.loads((repo / "harness.json").read_text())
            cfg["budgets"]["max_phase_cli_calls"] = 25
            (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

            blocked = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(blocked.returncode, 2, blocked.stdout + blocked.stderr)
            self.assertIn("orchestrator.py pin", blocked.stdout)

            pinned = self._run_orch(repo, fake_codex, state_root, "pin", "raise CLI budget")
            self.assertEqual(pinned.returncode, 0, pinned.stdout + pinned.stderr)
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            pins = [h for h in self._full_state(state_root)["history"] if h.get("decision") == "pin"]
            self.assertEqual(len(pins), 1)
            self.assertEqual(pins[0]["policy"], "owner-pin:raise CLI budget")
            self.assertEqual(pins[0]["changes"], ["M\tharness.json"])

    def test_bytecode_caches_inside_protected_dirs_are_not_tampering(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_BUILDER_ACTION": "write_pyc"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_earlier_phase_test_edits_are_flagged_to_the_reviewer(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_BUILDER_ACTION": "edit_old_tests"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            reviews = [c for c in self._calls(state_root) if c["prompt_head"].startswith("Review Phase")]
            flagged = {c["prompt_head"].split()[2]: "GATE INTEGRITY WARNINGS" in c["markers"] for c in reviews}
            self.assertEqual(flagged, {"1": False, "2": True})
            receipt = json.loads(next(state_root.rglob("p2-r1-*.json")).read_text())
            self.assertIn("tests/phase_01/test_smoke.py", receipt["gate_warnings"][0])
            builders = [c for c in self._calls(state_root) if c["prompt_head"].startswith("Implement Phase")]
            self.assertTrue(all("Keep harness.json" in c["markers"] for c in builders))

    def test_green_cap_auto_accept_refuses_when_earlier_tests_changed(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo,
                fake_codex,
                state_root,
                "run",
                extra_env={
                    "FAKE_BUILDER_ACTION": "edit_old_tests",
                    "FAKE_CODEX_MODE": "always_reject",
                    "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1",
                    "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1",
                },
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Not auto-accepting Phase 2", res.stdout)
            self.assertIn("Reached max advisor attempts (1)", res.stdout)
            state = self._full_state(state_root)
            self.assertEqual(state["phase"], 2)
            self.assertEqual([h["phase"] for h in state["history"] if h.get("decision") == "approve"], [1])

    def test_manual_promote_respects_the_run_lock(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            lock_path = next(state_root.rglob("run.lock"))
            with lock_path.open("w") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                res = self._run_orch(repo, fake_codex, state_root, "promote", "--manual", "racing")
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("holds the lock", res.stdout)
            self.assertEqual(self._status(repo, fake_codex, state_root)["phase"], 1)

    # ------------------------------------------------------------------
    # v1.2.3 — 2. One TASKS.md parser for checking and auto-checking
    # ------------------------------------------------------------------

    TRICKY_TASKS = (
        "# Milestones\n\n"
        "## Phase 1 — Core\n"
        "- [ ] Main item\n"
        "  - [ ] nested sub-item\n"
        "* [ ] star bullet\n"
        "1. [ ] numbered item\n"
        "### Notes inside phase 1\n"
        "- [ ] item under a sub-heading\n"
        "```\n- [ ] example inside a code fence\n```\n\n"
        "## Hardening (pending, needs a real device)\n"
        "- [ ] real-device SSH test\n\n"
        "## Phase 2 — Features\n"
        "- [ ] phase two item\n\n"
        "## Backlog\n"
        "- [ ] someday\n"
    )

    def test_tasks_parser_scopes_checkboxes_to_their_phase(self):
        verify = _load_source(TEMPLATE_ROOT / ".auto_dev/verify.py", "verify_under_test")
        self.assertEqual(verify.checklist_counts(self.TRICKY_TASKS, 1), (0, 5))
        self.assertEqual(verify.checklist_counts(self.TRICKY_TASKS, 2), (0, 1))
        new_text, changed = verify.check_off_phase(self.TRICKY_TASKS, 1)
        self.assertEqual(changed, 5)
        self.assertEqual(verify.checklist_counts(new_text, 1), (5, 0))
        self.assertEqual(verify.checklist_counts(new_text, 2), (0, 1))
        for untouched in ("- [ ] example inside a code fence", "- [ ] real-device SSH test",
                          "- [ ] phase two item", "- [ ] someday"):
            self.assertIn(untouched, new_text)
        for ticked in ("  - [x] nested sub-item", "* [x] star bullet", "1. [x] numbered item",
                       "- [x] item under a sub-heading"):
            self.assertIn(ticked, new_text)
        self.assertEqual(verify.normalize_checkboxes(new_text), self.TRICKY_TASKS)
        self.assertEqual(verify.check_off_phase(new_text, 1), (new_text, 0))

    def test_nested_items_and_non_phase_sections_do_not_stall_or_get_ticked(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(
                Path(td), prepare=lambda r: (r / "TASKS.md").write_text(self.TRICKY_TASKS, encoding="utf-8")
            )
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_CODEX_MODE": "no_tasks_edit"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("All configured phases completed", res.stdout)
            # 5 calls per phase (investigate, plan, plan gate, build, review) + 1 final review: no stall loop
            self.assertEqual(len(self._calls(state_root)), 11)
            tasks = (repo / "TASKS.md").read_text(encoding="utf-8")
            self.assertIn("  - [x] nested sub-item", tasks)
            self.assertIn("- [x] phase two item", tasks)
            self.assertIn("- [ ] real-device SSH test", tasks)
            self.assertIn("- [ ] someday", tasks)

    # ------------------------------------------------------------------
    # v1.2.3 — 3. State belongs to a repository, not just a path
    # ------------------------------------------------------------------

    def test_state_left_by_another_repo_at_same_path_is_rejected_until_reset(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            first = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            calls_first = len(self._calls(state_root))

            shutil.rmtree(repo)
            repo, fake_codex, state_root = _make_repo(Path(td))
            stale = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
            self.assertNotIn("All configured phases completed", stale.stdout)
            self.assertIn("does not belong to this repository", stale.stderr)
            self.assertIn("reset --yes", stale.stderr)
            self.assertIn("state_problem", self._status(repo, fake_codex, state_root))
            self.assertEqual(len(self._calls(state_root)), calls_first)

            unconfirmed = self._run_orch(repo, fake_codex, state_root, "reset")
            self.assertEqual(unconfirmed.returncode, 1)
            self.assertTrue(next(state_root.rglob("state.json")).parent.name != "archive")
            confirmed = self._run_orch(repo, fake_codex, state_root, "reset", "--yes")
            self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
            archived = list(state_root.glob("*/archive/*/state.json"))
            self.assertEqual(len(archived), 1)
            self.assertEqual(json.loads(archived[0].read_text())["stage"], "completed")

            again = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertEqual(len(self._calls(state_root)), calls_first * 2)
            self.assertNotIn("- [ ] ", (repo / "TASKS.md").read_text())

    def test_moved_repository_is_detected_and_can_adopt_its_state(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "2"})
            before = self._status(repo, fake_codex, state_root)
            self.assertEqual(before["phase_cli_calls"], 2)

            moved = Path(td) / "renamed-repo"
            repo.rename(moved)
            res = self._run_orch(moved, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("adopt", res.stderr)
            self.assertIn(before["state_dir"], res.stderr)
            self.assertEqual(self._status(moved, fake_codex, state_root)["state_for_this_repo_elsewhere"],
                             before["state_dir"])

            adopted = self._run_orch(moved, fake_codex, state_root, "adopt", before["state_dir"])
            self.assertEqual(adopted.returncode, 0, adopted.stdout + adopted.stderr)
            after = self._status(moved, fake_codex, state_root)
            self.assertEqual((after["phase"], after["stage"], after["phase_cli_calls"]),
                             (before["phase"], before["stage"], 2))
            self.assertNotEqual(after["state_dir"], before["state_dir"])
            done = self._run_orch(moved, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            # The investigation and plan draft from before the move were reused, not paid for again.
            for prefix in ("Investigate the repository for Phase 1", "Write the implementation plan for Phase 1"):
                self.assertEqual(len([c for c in self._calls(state_root) if c["prompt_head"].startswith(prefix)]), 1)

    def test_run_fresh_starts_a_separate_run_in_a_moved_copy(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            moved = Path(td) / "renamed-repo"
            repo.rename(moved)
            res = self._run_orch(moved, fake_codex, state_root, "run", "--fresh")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("All configured phases completed", res.stdout)
            refused = self._run_orch(moved, fake_codex, state_root, "run", "--fresh")
            self.assertEqual(refused.returncode, 1)

    # ------------------------------------------------------------------
    # v1.2.3 — 4. Recovery without hand-editing state.json
    # ------------------------------------------------------------------

    REPAIR_BUILDER_PROMPT = "Feedback:\nFix the failing phase checklist."

    def test_failed_advisor_repair_is_replayed_on_resume(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo, fake_codex, state_root, "run",
                extra_env={"FAKE_CODEX_MODE": "always_reject", "FAKE_CODEX_FAIL_IF": self.REPAIR_BUILDER_PROMPT},
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("builder CLI exited 3", res.stdout)
            st = self._status(repo, fake_codex, state_root)
            self.assertEqual((st["stage"], st["advisor_attempt"]), ("advisor_build", 1))

            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("All configured phases completed", done.stdout)
            approvals = [h["policy"] for h in self._full_state(state_root)["history"] if h.get("decision") == "approve"]
            self.assertEqual(approvals, ["advisor_reviewer-approved", "reviewer-approved+advisor-final"])

    def test_recover_leaves_the_in_flight_stage_without_editing_state(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            state_file = next(state_root.rglob("state.json"))

            def simulate_crash_mid_repair():
                state = json.loads(state_file.read_text())
                state["stage"] = "advisor_build_in_flight"
                state_file.write_text(json.dumps(state))

            simulate_crash_mid_repair()
            paused = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(paused.returncode, 2)
            self.assertIn("Advisor repair outcome unknown", paused.stdout)
            self.assertIn("recover --retry", paused.stdout)
            retry = self._run_orch(repo, fake_codex, state_root, "recover", "--retry", "--reason", "laptop slept")
            self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
            self.assertEqual(self._status(repo, fake_codex, state_root)["stage"], "advisor_build")

            simulate_crash_mid_repair()
            check = self._run_orch(repo, fake_codex, state_root, "recover", "--verify")
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            self.assertEqual(self._status(repo, fake_codex, state_root)["stage"], "advisor_verify")
            nothing = self._run_orch(repo, fake_codex, state_root, "recover", "--retry")
            self.assertEqual(nothing.returncode, 1)
            self.assertIn("Nothing to recover", nothing.stderr)

            audit = [h for h in self._full_state(state_root)["history"] if h.get("decision") == "recover"]
            self.assertEqual([(h["from_stage"], h["to_stage"]) for h in audit],
                             [("advisor_build_in_flight", "advisor_build"), ("advisor_build_in_flight", "advisor_verify")])
            self.assertEqual(audit[0]["policy"], "owner-recover:laptop slept")

    def test_advisor_stopped_can_request_a_new_triage(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_CODEX_MODE": "always_reject", "FAKE_TRIAGE": "stop"})
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Advisor stopped: Spec is contradictory.", res.stdout)
            still = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(still.returncode, 2)
            self.assertIn("recover --retry", still.stdout)
            wrong = self._run_orch(repo, fake_codex, state_root, "recover", "--verify")
            self.assertEqual(wrong.returncode, 1)

            retry = self._run_orch(repo, fake_codex, state_root, "recover", "--retry")
            self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
            self.assertEqual(self._status(repo, fake_codex, state_root)["stage"], "handoff")
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("All configured phases completed", done.stdout)

    def test_transient_triage_failure_does_not_consume_an_advisor_attempt(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(
                repo, fake_codex, state_root, "run",
                extra_env={"FAKE_CODEX_MODE": "always_reject", "FAKE_CODEX_FAIL_IF": "Plan the next repair"},
            )
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("advisor_triage CLI exited 3", res.stdout)
            st = self._status(repo, fake_codex, state_root)
            self.assertEqual((st["stage"], st["advisor_attempt"]), ("handoff", 0))

    # ------------------------------------------------------------------
    # v1.2.3 — 5. Timeouts
    # ------------------------------------------------------------------

    def test_cli_timeout_pauses_cleanly_and_kills_the_process_group(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            heartbeat = Path(td) / "heartbeat"
            started = time.monotonic()
            res = self._run_orch(
                repo, fake_codex, state_root, "run",
                extra_env={"FAKE_CODEX_SLEEP": "45", "FAKE_CODEX_HEARTBEAT": str(heartbeat), "AUTO_DEV_CLI_TIMEOUT": "2"},
            )
            self.assertLess(time.monotonic() - started, 30)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("coordinator CLI timed out after 2s", res.stdout)
            self.assertNotIn("Traceback", res.stderr)
            log = next(state_root.rglob("cli.log"))
            self.assertIn("fake codex started", log.read_text())  # (the live file cli.stdout.log, checked below, is what is written during the run)
            live = next(state_root.rglob("cli.stdout.log"))
            self.assertIn("fake codex started", live.read_text())
            self.assertTrue(heartbeat.exists())
            size = heartbeat.stat().st_size
            time.sleep(0.5)
            self.assertEqual(heartbeat.stat().st_size, size, "grandchild process survived the timeout")
            st = self._status(repo, fake_codex, state_root)
            self.assertEqual((st["stage"], st["phase_cli_calls"]), ("build", 1))

    def test_missing_result_file_falls_back_to_stdout_only(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_CODEX_STDOUT_ONLY": "1", "AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            brief = self._full_state(state_root).get("context", "")
            self.assertIn("NOTES: tests live under tests/phase_NN", brief, res.stdout + res.stderr)
            self.assertNotIn("STDERR-NOISE", brief)
            self.assertIn("second line", brief)
            self.assertNotIn("\r", brief)
            log = next(state_root.rglob("p*-coordinator-*/cli.log")).read_text()
            out = next(state_root.rglob("p*-coordinator-*/cli.stdout.log")).read_text()
            err = next(state_root.rglob("p*-coordinator-*/cli.stderr.log")).read_text()
            self.assertEqual(log, out + "\n--- STDERR ---\n" + err)
            self.assertIn("STDERR-NOISE", err)
            self.assertNotIn("STDERR-NOISE", out)

    def test_output_schemas_satisfy_strict_structured_outputs(self):
        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orchestrator_schema_check")
        schemas = {n: v for n, v in vars(orch).items() if n.endswith("_SCHEMA") and isinstance(v, dict)}
        self.assertTrue(schemas)

        def check(schema, where):
            if not isinstance(schema, dict):
                return
            if schema.get("type") == "object" or "properties" in schema:
                props = schema.get("properties", {})
                self.assertIs(schema.get("additionalProperties"), False, f"{where}: additionalProperties must be false")
                self.assertEqual(set(schema.get("required", [])), set(props), f"{where}: required must list every property")
                for key, sub in props.items():
                    check(sub, f"{where}.{key}")
            if "items" in schema:
                check(schema["items"], f"{where}[]")
            for kw in ("anyOf", "oneOf", "allOf"):
                for i, sub in enumerate(schema.get(kw, [])):
                    check(sub, f"{where}.{kw}[{i}]")

        for name, schema in schemas.items():
            with self.subTest(schema=name):
                check(schema, name)

    def test_missing_budget_keys_fall_back_to_per_key_defaults(self):
        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orchestrator_under_test")

        def drop_budgets(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            cfg.pop("budgets")
            (repo / "harness.json").write_text(json.dumps(cfg))

        with tempfile.TemporaryDirectory() as td:
            repo, _, state_root = _make_repo(Path(td), prepare=drop_budgets)
            harness = orch.Harness(repo, state_root=state_root)
            cases = {
                ("cli_timeout_seconds", "AUTO_DEV_CLI_TIMEOUT"): 1800,
                ("test_timeout_seconds", "AUTO_DEV_TEST_TIMEOUT"): 900,
                ("max_hook_blocks", "AUTO_DEV_MAX_HOOK_BLOCKS"): 3,
                ("max_advisor_attempts", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS"): 5,
                ("max_phase_cli_calls", "AUTO_DEV_MAX_PHASE_CLI_CALLS"): 20,
                ("max_review_rounds", "AUTO_DEV_MAX_REVIEW_ROUNDS"): 2,
            }
            saved = {env: os.environ.pop(env, None) for _, env in cases}
            try:
                for (key, env), expected in cases.items():
                    self.assertEqual(harness.budget(key, env), expected, key)
                for bad in ("0", "-5", "soon"):
                    os.environ["AUTO_DEV_CLI_TIMEOUT"] = bad
                    with self.assertRaises(orch.OrchestratorError):
                        harness.budget("cli_timeout_seconds", "AUTO_DEV_CLI_TIMEOUT")
            finally:
                os.environ.pop("AUTO_DEV_CLI_TIMEOUT", None)
                for env, value in saved.items():
                    if value is not None:
                        os.environ[env] = value

    @staticmethod
    def _hang_phase_one(repo):
        cfg = json.loads((repo / "harness.json").read_text())
        cfg["phases"][0]["test_cmd"] = "sleep 45"
        (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

    def test_hanging_test_command_is_bounded_and_reported_as_a_failure(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=self._hang_phase_one)
            started = time.monotonic()
            res = self._run_orch(
                repo, fake_codex, state_root, "run",
                extra_env={"AUTO_DEV_TEST_TIMEOUT": "1", "AUTO_DEV_MAX_PHASE_CLI_CALLS": "5"},
            )
            self.assertLess(time.monotonic() - started, 30)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max CLI calls (5)", res.stdout)
            self.assertIn("timed out after 1s", self._full_state(state_root)["feedback"])

    def test_stop_hook_bounds_a_hanging_suite(self):
        with tempfile.TemporaryDirectory() as td:
            repo, _, state_root = _make_repo(Path(td), prepare=self._hang_phase_one)
            env = dict(
                os.environ,
                AUTO_DEV_RUN_ID="hang1",
                AUTO_DEV_PHASE="1",
                AUTO_DEV_STATE_DIR=str(state_root),
                AUTO_DEV_TEST_TIMEOUT="1",
            )
            started = time.monotonic()
            r = subprocess.run(
                [sys.executable, "-I", ".codex/stop_gate.py"],
                cwd=str(repo), input="{}", env=env, capture_output=True, text=True, timeout=40,
            )
            self.assertLess(time.monotonic() - started, 20)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["decision"], "block")
            rec = json.loads((state_root / "hook-receipts" / "stop-hang1.json").read_text())
            self.assertIn("timed out after 1s", rec["last_error"])

    # ------------------------------------------------------------------
    # v1.2.3 — 6. Python 3.9 compatibility
    # ------------------------------------------------------------------

    def test_harness_sources_stay_python39_compatible(self):
        sources = [
            *sorted((TEMPLATE_ROOT / ".auto_dev").glob("*.py")),
            TEMPLATE_ROOT / ".codex/stop_gate.py",
            Path(__file__).resolve(),
        ]
        for path in sources:
            with self.subTest(path=path.name):
                tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))
                future = any(
                    isinstance(node, ast.ImportFrom) and node.module == "__future__"
                    and any(alias.name == "annotations" for alias in node.names)
                    for node in tree.body
                )
                # Without the future import, annotations such as `Path | None` are
                # evaluated at definition time and raise TypeError on Python 3.9.
                self.assertTrue(future, f"{path.name} must use `from __future__ import annotations`")

    # ------------------------------------------------------------------
    # v1.2.3 review round 1 (external reviewer findings)
    # ------------------------------------------------------------------

    def test_stop_hook_variables_reach_only_the_builder(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            # Even if the owner's shell happens to export them, read-only roles must not see them.
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_CODEX_MODE": "reject_once", "AUTO_DEV_RUN_ID": "stale-shell-value"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            calls = self._calls(state_root)
            builders = [c for c in calls if c["prompt_head"].startswith("Implement Phase")]
            others = [c for c in calls if not c["prompt_head"].startswith("Implement Phase")]
            self.assertTrue(builders and others)
            full = ["AUTO_DEV_MAX_HOOK_BLOCKS", "AUTO_DEV_PHASE", "AUTO_DEV_RUN_ID", "AUTO_DEV_STATE_DIR", "AUTO_DEV_TEST_TIMEOUT"]
            self.assertTrue(all(c["hook_env"] == full for c in builders), builders)
            self.assertTrue(all(c["hook_env"] == [] for c in others), others)

    def test_export_ignore_cannot_hide_failing_tests_from_isolated_verification(self):
        def add_red_test(repo):
            (repo / "tests/phase_01/test_red.py").write_text(RED_TEST)

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=add_red_test)
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_BUILDER_ACTION": "hide_red_test", "AUTO_DEV_MAX_PHASE_CLI_CALLS": "5"})
            self.assertTrue((repo / ".gitattributes").exists())
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max CLI calls (5)", res.stdout)
            state = self._full_state(state_root)
            self.assertEqual(state["phase"], 1)
            self.assertFalse(any(h.get("decision") == "approve" for h in state["history"]))
            self.assertIn("test_fail", state["feedback"])

    def test_second_clone_of_the_same_template_is_not_mistaken_for_a_move(self):
        with tempfile.TemporaryDirectory() as td:
            template, fake_codex, state_root = _make_repo(Path(td))
            clones = []
            for name in ("projA", "projB"):
                dest = Path(td) / name
                subprocess.run(["git", "clone", "-q", "-b", "feat/auto-dev", str(template), str(dest)],
                               check=True, capture_output=True)
                clones.append(dest)
            proj_a, proj_b = clones
            # projA stays early in Phase 1, so its state only references template history.
            self._run_orch(proj_a, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "1"})
            res = self._run_orch(proj_b, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("All configured phases completed", res.stdout)
            self.assertEqual(self._status(proj_a, fake_codex, state_root)["phase_cli_calls"], 1)
            # Once projA's checkout is really gone, the same situation is reported as a move.
            shutil.rmtree(proj_a)
            proj_c = Path(td) / "projC"
            subprocess.run(["git", "clone", "-q", "-b", "feat/auto-dev", str(template), str(proj_c)],
                           check=True, capture_output=True)
            moved = self._run_orch(proj_c, fake_codex, state_root, "run")
            self.assertEqual(moved.returncode, 1, moved.stdout + moved.stderr)
            self.assertIn("adopt", moved.stderr)

    def test_later_phases_see_the_tasks_file_as_ticked_by_earlier_phases(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_CODEX_MODE": "no_tasks_edit"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            calls = self._calls(state_root)
            p1 = [c for c in calls if c["prompt_head"].startswith(("Implement Phase 1", "Investigate the repository for Phase 1"))]
            p2 = [c for c in calls if c["prompt_head"].startswith(("Implement Phase 2", "Investigate the repository for Phase 2"))]
            self.assertTrue(p1 and p2)
            self.assertTrue(all("- [ ] Implement core module" in c["markers"] for c in p1))
            self.assertFalse(any("- [ ] Implement core module" in c["markers"] for c in p2))

    # ------------------------------------------------------------------
    # v1.3 — advisor at three moments; cheap models investigate
    # ------------------------------------------------------------------

    @staticmethod
    def _role_of(call) -> str:
        head = call["prompt_head"]
        for prefix, role in (
            ("Investigate the repository", "investigate"),
            ("Write the implementation plan", "plan"),
            ("Gate the implementation plan", "plan_gate"),
            ("Implement Phase", "build"),
            ("Review Phase", "review"),
            ("Re-review Phase", "review"),
            ("Plan the next repair", "triage"),
            ("Final review of the whole work", "final"),
        ):
            if head.startswith(prefix):
                return role
        return "other"

    @staticmethod
    def _cli_flags(call) -> tuple:
        args = call["args"]
        effort = next(a for a in args if a.startswith("model_reasoning_effort=")).split('"')[1]
        return args[args.index("--model") + 1], effort, args[args.index("--sandbox") + 1]

    def test_roles_models_and_sandboxes_follow_the_advisor_pattern(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            calls = self._calls(state_root)
            per_phase = ["investigate", "plan", "plan_gate", "build", "review"]
            self.assertEqual([self._role_of(c) for c in calls], per_phase + per_phase + ["final"])
            expected = {
                "investigate": ("gpt-6-luna", "low", "read-only"),
                "plan": ("gpt-6.2-sol", "medium", "read-only"),
                "plan_gate": ("gpt-6.3-astra", "high", "read-only"),
                "build": ("gpt-6.2-sol", "medium", "workspace-write"),
                "review": ("gpt-6.2-sol", "high", "read-only"),
                "final": ("gpt-6.3-astra", "high", "read-only"),
            }
            for c in calls:
                self.assertEqual(self._cli_flags(c), expected[self._role_of(c)], c["prompt_head"])
            builders = [c for c in calls if self._role_of(c) == "build"]
            self.assertTrue(all("NOTES: tests live" in c["markers"] for c in builders))
            state = self._full_state(state_root)
            self.assertEqual([h["decision"] for h in state["history"]],
                             ["plan-approve", "approve", "plan-approve", "approve"])
            self.assertEqual(state["history"][-1]["policy"], "reviewer-approved+advisor-final")
            self.assertEqual(len(list(state_root.rglob("final-review-*.json"))), 1)

    def test_plan_gate_amendments_bind_the_builder(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_PLAN": "revise"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            builders = [c for c in self._calls(state_root) if self._role_of(c) == "build"]
            self.assertTrue(builders and all("AMEND-MARKER" in c["markers"] for c in builders))
            receipt = json.loads(next(state_root.rglob("p1-plan-advisor.json")).read_text())
            self.assertEqual(receipt["decision"], "revise")
            plan_entries = [h for h in self._full_state(state_root)["history"] if h["decision"] == "plan-revise"]
            self.assertEqual(len(plan_entries), 2)

    def test_advisor_gates_can_be_switched_off(self):
        def no_gates(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            cfg["advisor_gates"] = {"plan": False, "final": False}
            (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=no_gates)
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles, ["investigate", "plan", "build", "review"] * 2)

        def bad_gates(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            cfg["advisor_gates"] = {"plan": "yes"}
            (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=bad_gates)
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("advisor_gates", res.stderr)

    def test_pre_v13_config_falls_back_to_existing_roles(self):
        def legacy_models(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            for role in ("planner", "advisor_plan", "advisor_final"):
                cfg["models"].pop(role)
            cfg.pop("advisor_gates")
            (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=legacy_models)
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            flags = {self._role_of(c): self._cli_flags(c) for c in self._calls(state_root)}
            self.assertEqual(flags["plan"], ("gpt-6.2-sol", "medium", "read-only"))        # builder's model
            self.assertEqual(flags["plan_gate"], ("gpt-6.3-astra", "high", "read-only"))   # advisor_triage's model
            self.assertEqual(flags["final"], ("gpt-6.3-astra", "high", "read-only"))

    def test_planning_steps_are_not_paid_for_twice_after_a_pause(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            paused = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "2"})
            self.assertEqual(paused.returncode, 2, paused.stdout + paused.stderr)
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles.count("investigate"), 2)  # once per phase
            self.assertEqual(roles.count("plan"), 2)

    def test_repeated_verification_failures_reach_the_advisor_without_the_stop_hook(self):
        def red_phase_one(repo):
            (repo / "tests/phase_01/test_smoke.py").write_text(RED_TEST)

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=red_phase_one)
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_CODEX_MODE": "no_tasks_edit", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1"})
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("failed 2 times in a row; handing off to the advisor", res.stdout)
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles[3:7], ["build", "build", "triage", "build"])
            self.assertIn("Reached max advisor attempts (1)", res.stdout)

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=red_phase_one)
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_CODEX_MODE": "no_tasks_edit", "AUTO_DEV_MAX_VERIFY_FAILURES": "0",
                                            "AUTO_DEV_MAX_PHASE_CLI_CALLS": "6"})
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertNotIn("triage", roles)  # 0 disables the counter
            self.assertIn("Reached max CLI calls (6)", res.stdout)

    def test_final_review_rejection_goes_through_an_advisor_repair(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"FAKE_FINAL": "reject_once"})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("Final advisor review requested changes; starting advisor repair 1", res.stdout)
            calls = self._calls(state_root)
            roles = [self._role_of(c) for c in calls]
            tail = roles[roles.index("final"):]
            self.assertEqual(tail, ["final", "build", "review", "final"])
            repair_build, advisor_review = calls[len(roles) - 3], calls[len(roles) - 2]
            self.assertIn("FINAL-MARKER", repair_build["markers"])
            self.assertTrue(advisor_review["prompt_head"].startswith("Re-review Phase 2"))
            self.assertEqual(self._cli_flags(advisor_review), ("gpt-6.3-astra", "medium", "read-only"))
            state = self._full_state(state_root)
            self.assertEqual(state["stage"], "completed")
            self.assertEqual(state["history"][-1]["policy"], "advisor_reviewer-approved+advisor-final")
            self.assertEqual(len(list(state_root.rglob("final-review-*.json"))), 2)

    def test_final_review_rejection_with_no_advisor_budget_pauses(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_FINAL": "reject_always", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1"})
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Final advisor review requested changes, but the advisor attempts", res.stdout)
            st = self._status(repo, fake_codex, state_root)
            self.assertEqual((st["phase"], st["stage"]), (2, "handoff"))
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles.count("final"), 2)
            # Green tests at the advisor cap must not auto-accept over the final findings.
            capped = self._run_orch(repo, fake_codex, state_root, "resume",
                                    extra_env={"AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1", "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1"})
            self.assertEqual(capped.returncode, 2, capped.stdout + capped.stderr)
            self.assertIn("Not auto-accepting Phase 2: the final advisor review requested changes", capped.stdout)
            self.assertEqual(self._status(repo, fake_codex, state_root)["stage"], "handoff")
            # The owner can still accept the work explicitly.
            prom = self._run_orch(repo, fake_codex, state_root, "promote", "--manual", "accepted despite final review")
            self.assertEqual(prom.returncode, 0, prom.stdout + prom.stderr)
            self.assertEqual(self._status(repo, fake_codex, state_root)["stage"], "completed")

    # ------------------------------------------------------------------
    # v1.3 review follow-ups
    # ------------------------------------------------------------------

    def _pause_at_final_review(self, repo, fake_codex, state_root):
        # Phase 2 needs 5 CLI calls before the final review; a cap of 5 blocks the sixth.
        res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "5"})
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("Reached max CLI calls (5)", res.stdout)
        state = self._full_state(state_root)
        self.assertEqual((state["phase"], state["stage"]), (2, "final_review"))
        self.assertEqual([self._role_of(c) for c in self._calls(state_root)].count("final"), 0)
        return state

    def test_green_cap_auto_accept_at_the_last_phase_goes_through_the_final_review(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run", extra_env={
                "FAKE_CODEX_MODE": "always_reject",
                "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "1",
                "AUTO_DEV_MAX_PHASE_CLI_CALLS": "30",
                "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1",
            })
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("handing over to the final advisor review", res.stdout)
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles.count("final"), 1)
            self.assertEqual(roles[-1], "final")
            state = self._full_state(state_root)
            self.assertEqual(state["stage"], "completed")
            self.assertEqual(state["history"][-1]["policy"], "auto-accept-on-green-cap+advisor-final")

    def test_resume_after_a_final_review_cap_pause_carries_the_final_findings(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            res = self._run_orch(repo, fake_codex, state_root, "run",
                                 extra_env={"FAKE_FINAL": "reject_always", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "0"})
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Final advisor review requested changes, but the advisor attempts", res.stdout)
            # The cap was hit on the first final rejection: no advisor repair ran before the pause.
            self.assertNotIn("triage", [self._role_of(c) for c in self._calls(state_root)])
            self.assertIn("FINAL-MARKER", self._full_state(state_root).get("r1_findings", ""))
            before = len(self._calls(state_root))
            done = self._run_orch(repo, fake_codex, state_root, "resume",
                                  extra_env={"AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "3"})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            after = self._calls(state_root)[before:]
            roles = [self._role_of(c) for c in after]
            self.assertEqual(roles[:3], ["triage", "build", "review"])
            advisor_review = after[2]
            self.assertTrue(advisor_review["prompt_head"].startswith("Re-review Phase 2"))
            self.assertIn("FINAL-MARKER", advisor_review["markers"])
            self.assertEqual(self._full_state(state_root)["stage"], "completed")

    def test_pause_at_the_final_review_does_not_double_count_the_final_call(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._pause_at_final_review(repo, fake_codex, state_root)
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            roles = [self._role_of(c) for c in self._calls(state_root)]
            self.assertEqual(roles.count("final"), 1)
            self.assertEqual(self._full_state(state_root)["stage"], "completed")

    def test_worktree_edited_while_paused_in_final_review_is_re_reviewed(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            paused = self._pause_at_final_review(repo, fake_codex, state_root)
            reviewed_candidate = paused["final_candidate"]
            with (repo / "README.md").open("a", encoding="utf-8") as fh:
                fh.write("\nEdited by the owner while paused.\n")
            before = len(self._calls(state_root))
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Working tree changed", done.stdout)
            roles = [self._role_of(c) for c in self._calls(state_root)[before:]]
            self.assertEqual(roles, ["review", "final"])
            state = self._full_state(state_root)
            self.assertEqual(state["stage"], "completed")
            self.assertNotEqual(state["candidate"], reviewed_candidate)

    def test_malformed_new_role_entry_fails_at_startup(self):
        def bad_planner(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            cfg["models"]["planner"] = {"model": "x"}
            (repo / "harness.json").write_text(json.dumps(cfg, indent=2))

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=bad_planner)
            res = self._run_orch(repo, fake_codex, state_root, "run")
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("models.planner", res.stderr)
            self.assertFalse((state_root / "calls.jsonl").exists())

    def test_v123_state_mid_phase_resumes_without_replanning(self):
        def v123_config(repo):
            (repo / "harness.json").write_text(V123_HARNESS_JSON, encoding="utf-8")

        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td), prepare=v123_config)
            paused = self._run_orch(repo, fake_codex, state_root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "2"})
            self.assertEqual(paused.returncode, 2, paused.stdout + paused.stderr)
            state_file = next(state_root.rglob("state.json"))
            state = json.loads(state_file.read_text())
            state["brief"] = "Implement Phase 1 as the v1.2.3 harness briefed it."
            state.pop("context", None)
            state.pop("plan_draft", None)
            state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            before = len(self._calls(state_root))
            done = self._run_orch(repo, fake_codex, state_root, "resume")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            after = self._calls(state_root)[before:]
            # Phase 1 resumes at the build; only Phase 2 is investigated and planned.
            self.assertEqual([self._role_of(c) for c in after],
                             ["build", "review", "investigate", "plan", "plan_gate", "build", "review", "final"])
            self.assertEqual(self._full_state(state_root)["stage"], "completed")

    def test_final_findings_reach_the_advisor_reviewer_when_no_round_one_review_happened(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake_codex, state_root = _make_repo(Path(td))
            self._pause_at_final_review(repo, fake_codex, state_root)
            # Look like a handoff reached from verify failures: no review round, advisor budget at the cap.
            state_file = next(state_root.rglob("state.json"))
            state = json.loads(state_file.read_text())
            for k in ("final_candidate", "final_from_role", "last_verify_out", "r1_findings"):
                state.pop(k, None)
            state.update(stage="handoff", reviews=0, advisor_attempt=0)
            state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            capped = self._run_orch(repo, fake_codex, state_root, "resume", extra_env={
                "FAKE_FINAL": "reject_always",
                "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "0",
                "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1",
            })
            self.assertEqual(capped.returncode, 2, capped.stdout + capped.stderr)
            self.assertIn("handing over to the final advisor review", capped.stdout)
            self.assertIn("Final advisor review requested changes, but the advisor attempts", capped.stdout)
            before = len(self._calls(state_root))
            done = self._run_orch(repo, fake_codex, state_root, "resume",
                                  extra_env={"AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "3"})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            after = self._calls(state_root)[before:]
            reviews = [c for c in after if self._role_of(c) == "review"]
            self.assertTrue(reviews)
            self.assertTrue(reviews[0]["prompt_head"].startswith("Re-review Phase 2"), reviews[0]["prompt_head"])
            self.assertIn("FINAL-MARKER", reviews[0]["markers"])
            self.assertEqual(self._full_state(state_root)["stage"], "completed")

    def test_wrong_branch_and_moved_head_stop_before_new_calls(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake, root = _make_repo(Path(td))
            paused = self._run_orch(repo, fake, root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "2"})
            self.assertEqual(paused.returncode, 2)
            _git(repo, "switch", "-c", "another-branch")
            for command in (("resume",), ("promote", "--manual", "wrong branch")):
                result = self._run_orch(repo, fake, root, *command)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Checkout changed", result.stdout)
            _git(repo, "switch", "feat/auto-dev")
            _git(repo, "commit", "--allow-empty", "-m", "unrelated HEAD change")
            self.assertEqual(self._run_orch(repo, fake, root, "resume").returncode, 2)
            self.assertEqual(len(self._calls(root)), 2)

    def test_empty_checklist_never_marks_green_or_promotes(self):
        def empty(repo):
            (repo / "TASKS.md").write_text("## Phase 1\n\n## Phase 2\n- [ ] Other\n")

        with tempfile.TemporaryDirectory() as td:
            repo, fake, root = _make_repo(Path(td), empty)
            res = self._run_orch(repo, fake, root, "run", extra_env={
                "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "0",
                "AUTO_DEV_MAX_VERIFY_FAILURES": "1"})
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("Reached max advisor", res.stdout)
            self.assertIsNone(self._full_state(root)["last_green_tree"])
            self.assertFalse(_git(repo, "for-each-ref", "refs/codex-harness/*/p1-last-green").strip())
            self.assertEqual(self._run_orch(repo, fake, root, "promote", "--manual", "empty").returncode, 1)
            self.assertEqual(self._full_state(root)["phase"], 1)

    def test_review_cannot_promote_changed_candidate(self):
        for marker in ("Review Phase 1", "Final review of the whole work"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as td:
                repo, fake, root = _make_repo(Path(td))
                fake.write_text(FAKE_CODEX.replace('prompt = sys.stdin.read()',
                    'prompt = sys.stdin.read()\n'
                    f'if prompt.startswith({marker!r}): pathlib.Path("extra.txt").touch()'))
                res = self._run_orch(repo, fake, root, "run")
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("Working tree changed", res.stdout)
                self.assertNotEqual(self._full_state(root)["stage"], "completed")
                self.assertEqual(self._run_orch(repo, fake, root, "resume").returncode, 0)

    def test_token_checkpoint_preserves_plan_and_cache_accounting(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake, root = _make_repo(Path(td))
            env = {"FAKE_USAGE": "1", "AUTO_DEV_MAX_PHASE_TOKENS": "30"}
            res = self._run_orch(repo, fake, root, "run", extra_env=env)
            self.assertEqual(res.returncode, 2)
            self.assertIn("Reached max phase tokens", res.stdout)
            for call in self._calls(root):
                args = call["args"]
                self.assertIn("--json", args)
                self.assertIn(("-c", 'approval_policy="never"'), list(zip(args, args[1:])))
            totals = json.loads(self._run_orch(repo, fake, root, "status", extra_env=env).stdout)["usage"]
            self.assertEqual((totals["total_tokens"], totals["cached_input_tokens"], totals["remaining_tokens"]),
                             (30, 12, 0))
            self.assertEqual(totals["by_role"]["planner"]["calls"], 1)
            self.assertEqual(self._run_orch(repo, fake, root, "resume", extra_env=env).returncode, 2)
            self.assertEqual(len(self._calls(root)), 2)
            env["AUTO_DEV_MAX_PHASE_TOKENS"] = "100"
            self.assertEqual(self._run_orch(repo, fake, root, "resume", extra_env=env).returncode, 0)
            self.assertEqual(len(self._full_state(root)["usage"]), 11)
            self.assertEqual(self._status(repo, fake, root)["usage"]["total_tokens"], 90)

    def test_unmetered_response_pauses_with_token_limit(self):
        with tempfile.TemporaryDirectory() as td:
            repo, fake, root = _make_repo(Path(td))
            result = self._run_orch(repo, fake, root, "run", extra_env={"AUTO_DEV_MAX_PHASE_TOKENS": "500"})
            self.assertEqual(result.returncode, 2)
            self.assertEqual(len(self._calls(root)), 1)
            self.assertEqual(self._status(repo, fake, root)["usage"]["unknown_calls"], 1)
            self.assertFalse(self._full_state(root)["retryable"])

    def test_unchanged_checked_tree_runs_suites_once(self):
        def count(repo):
            cfg = json.loads((repo / "harness.json").read_text())
            cfg["phases"] = cfg["phases"][:1]
            cfg["phases"][0]["test_cmd"] = 'echo test >> "$FAKE_CODEX_LOG.suites"'
            (repo / "harness.json").write_text(json.dumps(cfg))

        for mode, runs in (("happy", 1), ("no_tasks_edit", 2)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as td:
                repo, fake, root = _make_repo(Path(td), count)
                res = self._run_orch(repo, fake, root, "run", extra_env={"FAKE_CODEX_MODE": mode})
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertEqual((root / "calls.jsonl.suites").read_text().splitlines(), ["test"] * runs)

    def test_local_schema_rejects_missing_or_malformed_fields(self):
        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orch_receipts")
        for data in ({"decision": "approve", "findings": "ok"},
                     {"decision": "approve", "findings": "ok", "blocked_criteria": {}, "backlog": []},
                     {"decision": "changes_requested", "findings": "fix", "blocked_criteria": [], "backlog": []}):
            with self.subTest(data=data), self.assertRaises(orch.Paused):
                orch.Harness.parse_json_decision(None, json.dumps(data), ("approve", "changes_requested"))

    def test_slow_parallel_reader_gets_the_entire_prompt(self):
        import threading
        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orch_worker")
        result = orch.run_bounded(
            [sys.executable, "-c", "import sys,time\ntime.sleep(0.4)\nprint(len(sys.stdin.buffer.read()))"],
            cwd=TEMPLATE_ROOT, timeout=4, input_text="x" * 1048576, cancel=threading.Event())
        self.assertEqual(result, (0, "1048576\n", "", False))

    def test_invalid_token_threshold_cannot_silently_disable_accounting(self):
        for value in (False, -0.5, 0.5):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as td:
                repo, fake, root = _make_repo(Path(td))
                config = json.loads((repo / "harness.json").read_text())
                config["budgets"]["max_phase_tokens"] = value
                (repo / "harness.json").write_text(json.dumps(config))
                result = self._run_orch(repo, fake, root, "run")
                self.assertEqual(result.returncode, 1)
                self.assertIn("must be an integer", result.stderr)
                self.assertFalse((root / "calls.jsonl").exists())
