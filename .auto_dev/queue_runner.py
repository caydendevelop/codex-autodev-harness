#!/usr/bin/env python3
"""Opt-in, local queue for explicitly enrolled Harness checkouts."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ORCHESTRATOR = Path(__file__).resolve().with_name("orchestrator.py")
ROOT = Path(os.environ.get("CODEX_HARNESS_STATE_ROOT", Path.home() / ".local/state/codex-autodev-harness")).resolve()
QUEUE = ROOT / "queue"


def read_object(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def pin_tree(digest, repo, path):
    """Pin verifier and hook sources, including untracked files and executable bits."""
    if path.is_symlink():
        raise ValueError(f"Symlink in protected inputs: {path}")
    if path.is_dir():
        for child in sorted(path.iterdir()):
            if child.name != "__pycache__" and child.suffix not in (".pyc", ".pyo"):
                pin_tree(digest, repo, child)
    elif path.is_file():
        digest.update(os.fsencode(path.relative_to(repo)) + b"\0")
        digest.update((path.stat().st_mode & 0o111).to_bytes(2, "big"))
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    else:
        raise ValueError(f"Unexpected protected input: {path}")


def identity(repo):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != repo or ROOT.is_relative_to(repo):
        raise ValueError("Use a Git root and an external state directory")
    branch = git("symbolic-ref", "--short", "HEAD")
    head = git("rev-parse", "--verify", "HEAD^{commit}")
    config_path = (repo / "harness.json").resolve()
    if not config_path.is_relative_to(repo):
        raise ValueError("harness.json must stay inside the project")
    config = read_object(config_path)
    phases = config.get("phases")
    if branch != config.get("branch") or not isinstance(phases, list) or not phases:
        raise ValueError("Expected the configured branch and at least one phase")
    if any(not isinstance(p, dict) or not str(p.get("test_cmd") or "").strip() for p in phases):
        raise ValueError("Each phase must have a test command")
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode())
    for field, default in (("spec_file", "docs/SPEC.md"), ("tasks_file", "TASKS.md")):
        path = (repo / config.get(field, default)).resolve()
        if not path.is_relative_to(repo):
            raise ValueError(f"{field} must stay inside the project")
        body = path.read_text(encoding="utf-8")
        if not body.strip():
            raise ValueError(f"Empty {field}")
        if field == "tasks_file":
            # Auto-checking completed phases must not invalidate a retry.
            body = re.sub(r"(?m)^([ \t]*(?:[-*+]|\d+[.)])[ \t]+\[)[xX]\]", r"\1 ]", body)
        digest.update(hashlib.sha256(body.encode()).digest())
    for protected in (repo / ".auto_dev", repo / ".codex"):
        if protected.exists() or protected.is_symlink():
            pin_tree(digest, repo, protected)
    return dict(repo=str(repo), branch=branch, head=head, inputs=digest.hexdigest())


def state_path(repo):
    key = hashlib.sha256(os.fsencode(repo)).hexdigest()[:24]
    return ROOT / key / "state.json"


def checkpoint(task):
    repo = Path(task["repo"])
    if repo.resolve() != repo or identity(repo) != task:
        raise ValueError("Queued checkout, branch, HEAD or project inputs changed")
    path = state_path(repo)
    if not path.exists():
        return {}, None
    stat = path.stat()
    state = read_object(path)
    if (state.get("repo_path"), state.get("branch"), state.get("base")) != (
        str(repo), task["branch"], task["head"]
    ) or not state.get("stage"):
        raise ValueError("Harness state belongs to another checkout or base")
    return state, (stat.st_ino, stat.st_mtime_ns)


def check_resumable(state):
    stage = state.get("stage", "")
    if stage.endswith("_in_flight") or stage == "advisor_stopped":
        raise ValueError("Interrupted or stopped work needs manual recovery")
    if state.get("pause_reason") and state.get("retryable") is not True:
        raise ValueError("Paused work needs manual inspection")


@contextlib.contextmanager
def lock():
    QUEUE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (QUEUE / "queue.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save(path, item):
    item["updated"] = time.time()
    fd, name = tempfile.mkstemp(dir=QUEUE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(item, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def entries():
    return sorted(QUEUE.glob("*.json"), key=lambda path: read_object(path)["created"])


def enqueue(repo):
    task = identity(repo.resolve())
    state, _ = checkpoint(task)
    if state.get("stage") == "completed":
        raise ValueError("This checkout already completed")
    check_resumable(state)
    job_id = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()[:24]
    path = QUEUE / (job_id + ".json")
    with lock():
        if path.exists():
            if read_object(path)["status"] != "pending":
                raise ValueError(f"Inspect job {job_id} and archive it before enrolling the same checkout again")
        else:
            for other in entries():
                item = read_object(other)
                if item["task"]["repo"] == task["repo"] and item["status"] in ("pending", "running"):
                    raise ValueError("Checkout already has a pending or running job")
            save(path, dict(task=task, status="pending", created=time.time(), attempts=0))
    print(job_id)


def archive(job_id):
    """Retain the receipt without re-dispatching a completed or interrupted job."""
    if not re.fullmatch(r"[0-9a-f]{24}", job_id):
        raise ValueError("Expected the job ID printed by enqueue")
    path = QUEUE / (job_id + ".json")
    with lock():
        item = read_object(path)
        if item["status"] == "running":
            try:
                os.kill(item["worker"], 0)
            except ProcessLookupError:
                pass
            else:
                raise ValueError("Cannot archive a running worker")
        if item["status"] == "pending":
            raise ValueError("Pending jobs are still eligible for dispatch")
        directory = QUEUE / "archive"
        directory.mkdir(exist_ok=True, mode=0o700)
        path.rename(directory / f"{job_id}-{time.time_ns()}.json")


def dispatch(path, retries):
    with lock():
        item = read_object(path)
        if item["status"] != "pending":
            return True
        # Claims survive process death. An uncertain outcome requires inspection.
        item.update(status="running", worker=os.getpid())
        save(path, item)
    task = item["task"]
    try:
        for attempt in range(retries + 1):
            state, before = checkpoint(task)
            if state.get("stage") == "completed":
                item.update(status="completed")
                break
            check_resumable(state)
            if attempt and (state.get("retryable") is not True or before != last):
                raise ValueError("Retry authorization changed")
            item["attempts"] += 1
            save(path, item)
            result = subprocess.run(
                [sys.executable, "-I", str(ORCHESTRATOR), "resume" if state else "run"],
                cwd=task["repo"], env=dict(os.environ, CODEX_HARNESS_STATE_ROOT=str(ROOT)),
            )
            state, last = checkpoint(task)
            item["exit"] = result.returncode
            if result.returncode == 0 and state.get("stage") == "completed":
                item.update(status="completed")
                break
            if (result.returncode != 2 or not state or last == before
                    or state.get("retryable") is not True or attempt == retries):
                item.update(status="attention", reason=state.get("pause_reason") or "Check Harness state")
                break
            time.sleep(2 ** attempt)
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        item.update(status="attention", reason=str(exc))
    except KeyboardInterrupt:
        item.update(status="attention", reason="Interrupted; inspect before resuming")
        raise
    finally:
        save(path, item)
    return item["status"] == "completed"


def watch(once, interval):
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("--interval must be positive")
    while True:
        rows = []
        for path in entries():
            item = read_object(path)
            task = item["task"]
            row = dict(id=path.stem, repo=task["repo"], status=item["status"], attempts=item["attempts"],
                       updated=item["updated"], reason=item.get("reason"))
            state_file = state_path(task["repo"])
            if item["status"] == "running":
                try:
                    os.kill(item["worker"], 0)
                except ProcessLookupError:
                    row.update(status="attention", reason="Worker exited; inspect Harness state")
            try:
                state = read_object(state_file)
            except FileNotFoundError:
                state = {}
            if state.get("base") == task["head"] and state.get("repo_path") == task["repo"]:
                row.update(stage=state.get("stage"), phase=state.get("phase"),
                           phase_cli_calls=state.get("phase_cli_calls"))
            rows.append(row)
        print(json.dumps(rows, ensure_ascii=False), flush=True)
        if once:
            return
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("enqueue", help="Enroll one checkout at its current HEAD and print the job ID")
    add.add_argument("repo", type=Path)
    done = commands.add_parser("archive", help="File a reviewed job receipt without resuming it")
    done.add_argument("job_id")
    run = commands.add_parser("run", help="Dispatch the current pending snapshot once, in order")
    run.add_argument("--retries", type=int, choices=(0, 1, 2), default=1,
                     help="Extra attempts for explicitly retryable pauses only (default 1)")
    view = commands.add_parser("watch", help="Print read-only JSON snapshots without starting work")
    view.add_argument("--once", action="store_true")
    view.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()
    try:
        if args.command == "enqueue":
            enqueue(args.repo)
        elif args.command == "archive":
            archive(args.job_id)
        elif args.command == "watch":
            watch(args.once, args.interval)
        else:
            attention = False
            for path in entries():
                if not dispatch(path, args.retries):
                    attention = True
            return 2 if attention else 0
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"Queue error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
