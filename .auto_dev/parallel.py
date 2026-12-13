"""Isolate one explicitly partitioned build. Only the coordinator owns state and review."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata


def _overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def _fold(path: str) -> str:
    # Also reject ambiguous ownership on case-insensitive and normalizing filesystems.
    return unicodedata.normalize("NFC", path).casefold()


def validate(h, phase, builders, *, docs_only=False):
    """Validate the optional phase partition before any CLI calls are made."""
    phase_id = int(phase["id"] if isinstance(phase, dict) else phase)
    if docs_only:
        cfg = phase if isinstance(phase, dict) else next(
            (p for p in h.cfg["phases"] if int(p["id"]) == phase_id), {})
        if (cfg.get("task_type") != "docs" or "builders" in cfg
                or not isinstance(builders, list) or len(builders) != 1
                or not isinstance(builders[0], dict) or builders[0].get("id") != "documentation"
                or builders[0].get("paths") != cfg.get("doc_paths")):
            raise ValueError("Documentation requires one isolated builder for the declared doc_paths")
    elif not isinstance(builders, list) or not 2 <= len(builders) <= 4:
        raise ValueError("Parallel builds require two to four builders")
    blocked = [".git", ".auto_dev", ".codex", "harness.json",
               h.cfg.get("spec_file", "docs/SPEC.md"), h.cfg.get("tasks_file", "TASKS.md")]
    for configured in h.cfg["phases"]:
        if docs_only or int(configured["id"]) < phase_id:
            blocked.extend(configured.get("test_paths", []))
    occupied = [_fold(Path(p).as_posix()) for p in blocked]
    names = set()
    for spec in builders:
        if not isinstance(spec, dict) or set(spec) != {"id", "task", "paths"}:
            raise ValueError("Each builder needs exactly id, task and paths")
        name = spec["id"]
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name)
                or name.lower() in names):
            raise ValueError("Builder IDs must be unique short identifiers")
        names.add(name.lower())
        if not isinstance(spec["task"], str) or not spec["task"].strip():
            raise ValueError(f"{name}: missing task")
        if not isinstance(spec["paths"], list) or not spec["paths"]:
            raise ValueError(f"{name}: missing paths")
        for raw in spec["paths"]:
            if not isinstance(raw, str) or not raw or not raw.isprintable():
                raise ValueError(f"{name}: invalid path")
            path = raw.removesuffix("/")
            if (not path or path.startswith("/") or any(c in path for c in "\\*?[]")
                    or any(part.casefold() in ("", ".", "..", ".git") for part in path.split("/"))):
                raise ValueError(f"{name}: paths must be literal repository-relative paths")
            key = _fold(path)
            if docs_only and (not raw.lower().endswith(".md") or ":" in raw
                              or any(part.startswith(".") for part in path.split("/"))
                              or key.split("/")[-1] in {"agents.md", "agents.override.md",
                                                        "claude.md", "gemini.md", "skill.md"}):
                raise ValueError(f"{name}: expected an ordinary Markdown file, got {raw!r}")
            if any(_overlap(key, other) for other in occupied):
                raise ValueError(f"{name}: overlapping or protected path {path!r}")
            occupied.append(key)


def _git(cwd, *args, data=None, index=None, allowed=(0,)):
    env = os.environ.copy()
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(var, None)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                            input=data, capture_output=True, env=env)
    if result.returncode not in allowed:
        detail = result.stderr.decode(errors="replace").strip()[-1000:]
        raise RuntimeError(f"git {args[0]} failed: {detail}")
    return result.stdout


def _branch(cwd):
    # symbolic-ref returns 1 for a detached HEAD.
    return os.fsdecode(_git(cwd, "symbolic-ref", "-q", "HEAD", allowed=(0, 1))).strip()


def _check_docs(cwd, paths):
    # Check parents before descending. Never follow links, even with core.fileMode disabled.
    for path in paths:
        current = cwd
        for part in path.split("/"):
            current = current / part
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if current == cwd / path:
                valid = stat.S_ISREG(mode) and not (mode & 0o111)
            else:
                valid = stat.S_ISDIR(mode)
            if not valid:
                raise ValueError(f"Documentation must be regular non-executable files: {path!r}")


def _patch(repo, base, tree, spec, *, docs_only=False):
    # Disable rename detection so that both ends must be owned by the same job.
    diff = ("diff-tree", "-r", "--no-renames", "--no-ext-diff", "--no-textconv")
    raw = _git(repo, *diff, "--raw", "-z", base, tree, "--")
    records = iter(raw.split(b"\0")[:-1])
    roots = [p.removesuffix("/") for p in spec["paths"]]
    for header in records:
        path = os.fsdecode(next(records))
        owned = (path in roots and path.lower().endswith(".md") if docs_only else
                 any(path == root or path.startswith(root + "/") for root in roots))
        if not owned:
            raise ValueError(f"{spec['id']}: out-of-scope change {path!r}")
        old, new = header.split()[:2]
        if docs_only and (old not in (b":000000", b":100644") or new != b"100644"):
            raise ValueError(f"Documentation only permits adding or editing mode 100644 files: {path!r}")
        if new not in (b"000000", b"100644", b"100755"):
            raise ValueError(f"{spec['id']}: unsupported file type at {path!r}")
    return _git(repo, *diff, "-p", "--full-index", "--binary", "--src-prefix=a/", "--dst-prefix=b/",
                base, tree, "--")


def _record(directory, manifest):
    temporary = directory / "manifest.tmp"
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temporary.replace(directory / "manifest.json")


def _capture(h, directory, manifest, job):
    cwd = job["cwd"]
    _git(cwd, "add", "-A")
    tree = _git(cwd, "write-tree").strip().decode()
    h.save_ref(f"{directory.name}-job-{job['id']}", tree)
    manifest["trees"][job["id"]] = tree
    _record(directory, manifest)


def run(h, state, builders, prompt, dispatch, *, docs_only=False) -> str:
    """Dispatch once under the caller's lock. The caller controls retries and budgets."""
    phase = state["phase"]
    validate(h, phase, builders, docs_only=docs_only)
    if h.state_dir.resolve().is_relative_to(h.repo.resolve()):
        raise ValueError("Parallel build state must be outside the checkout")
    base = h.snapshot_tree()
    h.assert_harness_intact(state, base)
    if docs_only:
        paths = builders[0]["paths"]
        _check_docs(h.repo, paths)
        entries = _git(h.repo, "--literal-pathspecs", "ls-tree", "-z", base, "--", *paths)
        if any(not entry.startswith(b"100644 ") for entry in entries.split(b"\0") if entry):
            raise ValueError("Existing documentation must be mode 100644")
    head = _git(h.repo, "rev-parse", "HEAD").strip().decode()
    branch = _branch(h.repo)
    directory = Path(tempfile.mkdtemp(prefix=f"p{phase}-parallel-", dir=h.state_dir.resolve()))
    manifest = {"base": base, "head": head, "branch": branch, "builders": builders,
                "trees": {}, "status": "preparing"}
    _record(directory, manifest)
    h.save_ref(directory.name + "-base", base)
    jobs = []
    try:
        for spec in builders:
            cwd = directory / ("work-" + spec["id"])
            _git(h.repo, "worktree", "add", "--detach", "--no-checkout", str(cwd), head)
            scope = "exact filenames" if docs_only else "literal paths or their descendants"
            note = "" if docs_only else "Other partitions are built separately. "
            jobs.append({"id": spec["id"], "cwd": cwd, "prompt": (
                f"{prompt}\n\nYou own only partition {spec['id']}: {spec['task']}\n"
                f"Only change these {scope}: {json.dumps(spec['paths'])}. "
                "Do not edit checklists, Git metadata or other partitions. Do not commit, switch branches or push. "
                f"{note}The coordinator tests the combined tree."
            )})
            # Earlier phases may have been promoted without committing their work.
            _git(cwd, "read-tree", "--reset", "-u", base)
        manifest["status"] = "dispatched"
        _record(directory, manifest)
        results = dispatch(jobs)
        if not isinstance(results, list) or len(results) != len(jobs) or not all(
                isinstance(result, str) for result in results):
            raise RuntimeError("Incomplete parallel builder results")
        for job in jobs:
            _capture(h, directory, manifest, job)
            if docs_only:
                _check_docs(job["cwd"], paths)
            if (_branch(job["cwd"]) or _git(job["cwd"], "rev-parse", "HEAD").strip().decode() != head):
                raise RuntimeError(f"{job['id']}: worker committed or switched branches")
        combined = b"".join(_patch(h.repo, base, manifest["trees"][spec["id"]], spec, docs_only=docs_only)
                            for spec in builders)
        index = directory / "merge.index"
        _git(h.repo, "read-tree", base, index=index)
        if combined:
            _git(h.repo, "apply", "--cached", "--whitespace=nowarn", "-", data=combined, index=index)
        candidate = _git(h.repo, "write-tree", index=index).strip().decode()
        index.unlink()
        h.assert_harness_intact(state, candidate)
        h.save_ref(directory.name + "-candidate", candidate)
        manifest.update(status="ready", candidate=candidate)
        _record(directory, manifest)
        if (_git(h.repo, "rev-parse", "HEAD").strip().decode() != head
                or _branch(h.repo) != branch
                or h.snapshot_tree() != base):
            raise RuntimeError("Original checkout changed during parallel build")
        if combined:
            # Plain git apply checks the whole patch and leaves the user's index untouched.
            _git(h.repo, "apply", "--whitespace=nowarn", "-", data=combined)
        if h.snapshot_tree() != candidate:
            raise RuntimeError("Applied tree differs from the combined candidate; inspect before recovery")
        manifest["status"] = "applied"
        _record(directory, manifest)
        label = "Integrated documentation" if docs_only else f"Combined {len(jobs)} builders"
        return f"{label} into {candidate}; evidence: {directory / 'manifest.json'}"
    except BaseException as exc:
        # Dispatch has stopped all workers. Preserve partial trees for inspection,
        # never as proof of success or as input to an automatic retry.
        if manifest["status"] == "dispatched":
            for job in jobs:
                if job["id"] not in manifest["trees"]:
                    try:
                        _capture(h, directory, manifest, job)
                    except Exception as failure:
                        manifest.setdefault("capture_errors", {})[job["id"]] = str(failure)
        manifest.update(status="failed", error=str(exc) or type(exc).__name__)
        _record(directory, manifest)
        if isinstance(exc, (OSError, RuntimeError, ValueError)):
            raise RuntimeError(f"{exc}; inspect {directory / 'manifest.json'}") from exc
        raise
    finally:
        for job in jobs:
            try:
                _git(h.repo, "worktree", "remove", "--force", str(job["cwd"]))
            except (RuntimeError, OSError) as cleanup:
                print(f"Could not clean worktree {job['cwd']}: {cleanup}", file=sys.stderr)
