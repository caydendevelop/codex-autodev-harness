#!/usr/bin/env python3
"""Finite-budget Stop Hook for Codex CLI builder sessions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile


def atomic_write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".receipt-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(payload, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run_verify(repo: Path, phase: int, timeout: float) -> tuple[int, str]:
    """Run the phase suite in its own process group; kill the group on timeout."""
    with tempfile.TemporaryFile() as sink:
        proc = subprocess.Popen(
            ["bash", str(repo / ".auto_dev" / "verify.sh"), str(phase), "--suite-only"],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if proc.poll() is None:
                # As in the orchestrator: SIGKILL follows even if the leader exited,
                # to reap descendants that ignore SIGTERM (ESRCH ends the loop).
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(proc.pid, sig)
                    except OSError:
                        break
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        continue
        sink.seek(0)
        output = sink.read().decode("utf-8", errors="replace")
    if timed_out:
        return 124, output + f"\nVerification timed out after {timeout:g}s and was terminated."
    return proc.returncode, output


def main() -> int:
    run_id = os.environ.get("AUTO_DEV_RUN_ID", "").strip()
    phase_str = os.environ.get("AUTO_DEV_PHASE", "").strip()
    state_dir = os.environ.get("AUTO_DEV_STATE_DIR", "").strip()
    max_blocks = int(os.environ.get("AUTO_DEV_MAX_HOOK_BLOCKS", "3"))
    try:
        test_timeout = float(os.environ.get("AUTO_DEV_TEST_TIMEOUT", "") or 900)
    except ValueError:
        test_timeout = 900.0

    if not run_id or not phase_str or not state_dir:
        # Not invoked inside an orchestrator-managed builder session.
        return 0

    raw_event = sys.stdin.read().strip()
    try:
        event = json.loads(raw_event) if raw_event else {}
    except ValueError:
        event = {"raw": raw_event}

    session_id = str(event.get("session_id", ""))
    phase = int(phase_str)
    receipts_dir = Path(state_dir) / "hook-receipts"
    receipt_path = receipts_dir / f"stop-{run_id}.json"

    prev_blocks = 0
    if receipt_path.exists():
        try:
            prev_blocks = int(json.loads(receipt_path.read_text()).get("blocks", 0))
        except (ValueError, OSError):
            prev_blocks = 0

    repo = Path.cwd().resolve()
    returncode, output = run_verify(repo, phase, test_timeout)

    if returncode == 0:
        atomic_write_json(
            receipt_path,
            {
                "run_id": run_id,
                "phase": phase,
                "blocks": prev_blocks,
                "session_id": session_id,
                "status": "passed",
            },
        )
        return 0

    blocks = prev_blocks + 1
    if blocks >= max_blocks:
        atomic_write_json(
            receipt_path,
            {
                "run_id": run_id,
                "phase": phase,
                "blocks": blocks,
                "session_id": session_id,
                "status": "exhausted",
                "last_error": output[-500:],
            },
        )
        # Allow session to exit so outer orchestrator can handle handoff/triage.
        return 0

    atomic_write_json(
        receipt_path,
        {
            "run_id": run_id,
            "phase": phase,
            "blocks": blocks,
            "session_id": session_id,
            "status": "blocked",
            "last_error": output[-500:],
        },
    )
    reason = (
        f"Phase {phase} verification failed (hook block {blocks}/{max_blocks}). "
        f"Fix the failing Phase {phase} tests before stopping (TASKS.md checkboxes are managed automatically). Last output: {output[-220:]}"
    )
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
