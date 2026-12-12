"""Bounded, read-only Git navigation hints. No model, shell, or project imports."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time


# Match verify.scan_tasks' section boundaries, including nested headings and fences.
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*$")
_PHASE = re.compile(r"^Phase\s+(\d+)\b", re.IGNORECASE)
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_PRIVATE = re.compile(
    r"(^|/)(\.|id_(rsa|ed25519|ecdsa|dsa)|auth\.json)|secret|credential|password|passwd|"
    r"(api|private|access)[_-]?key|token|github_pat_|gh[pousr]_|sk-[a-z0-9_-]{12}|"
    r"(AKIA|ASIA)[a-z0-9]{16}|\.(pem|key|pfx|p8|p12|kdbx|jks|env|keystore)$|"
    r"[a-z0-9_-]{36,}", re.IGNORECASE)
_SOURCE = re.compile(r"\.(py|go|rs|swift|js|jsx|ts|tsx|rb|java|c|cpp|h|kt|php|sql)$", re.IGNORECASE)
_STOP = set("phase the and for from with this that implement update tests test add module unit".split())
_MAX_BYTES = 256 * 1024


def phase_text(tasks: str, phase_id: int, *, shared=False) -> str:
    """Extract the phase heading, prose and nested lists, excluding fenced examples."""
    selected = []
    active = shared
    level = 0
    fence = None
    for line in tasks.splitlines():
        marker = _FENCE.match(line)
        if marker:
            if fence is None:
                fence = marker.group(1)
            elif marker.group(1) == fence:
                fence = None
            continue
        if fence is not None:
            continue
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group(1))
            title = _PHASE.match(heading.group(2))
            if title:
                active = int(title.group(1)) == phase_id
                level = depth
            elif depth <= level:
                active = shared
                level = 0
        if active:
            selected.append(line)
    return "\n".join(selected).strip()


def _git(repo, *args, patterns=()):
    """Read a bounded prefix of complete NUL-delimited records, with no diagnostics."""
    command = ["git", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=/dev/null", *args]
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
    data = bytearray()
    deadline = time.monotonic() + 1.0
    try:
        with subprocess.Popen(command, cwd=repo, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.PIPE) as proc:
            try:
                if patterns:
                    proc.stdin.write("\n".join(patterns).encode("utf-8"))
                proc.stdin.close()
                with selectors.DefaultSelector() as poll:
                    poll.register(proc.stdout, selectors.EVENT_READ)
                    while len(data) <= _MAX_BYTES:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not poll.select(remaining):
                            return [], False
                        chunk = os.read(proc.stdout.fileno(), 16384)
                        if not chunk:
                            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                            if code != 0 and not (patterns and code == 1):
                                return [], False
                            break
                        data.extend(chunk)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, subprocess.TimeoutExpired):
        return [], False
    records = data[:_MAX_BYTES].decode("utf-8", errors="replace").split("\0")[:-1]
    return records, len(data) <= _MAX_BYTES


def _visible(path):
    return (0 < len(path) <= 160 and path.isprintable() and not path.startswith("/")
            and not _PRIVATE.search(path) and "\ufffd" not in path)


def _sample(paths, budget=435):
    result = []
    for path in paths:
        name = json.dumps(path, ensure_ascii=False)
        if len(name) + 2 > budget or len(result) == 10:
            break
        result.append(name)
        budget -= len(name) + 2
    return ", ".join(result) or "(none visible)"


def collect(repo: Path, phase: dict, tasks: str, *, git_base: str = "") -> str:
    """Provide path hints only. The coordinator still verifies each relevant file."""
    if not (repo / ".git").exists():
        return "Local Git navigation unavailable."
    text = str(phase.get("name", "")) + "\n" + phase_text(tasks, int(phase["id"]))
    terms = re.findall(r"[a-z][a-z0-9]{2,31}|[\u3400-\u9fff]{2,12}", text[:8192].lower())
    keywords = list(dict.fromkeys(t for t in terms if t not in _STOP))[:12]
    tracked, complete = _git(repo, "ls-files", "-z", "--cached")
    extra, extra_ok = _git(repo, "ls-files", "-z", "--others", "--exclude-standard")
    commits, log_ok = _git(repo, "log", "-4", "--no-show-signature", "--no-notes", "--format=%H", "-z", "--")
    base = git_base or "HEAD"
    changed, diff_ok = [], False
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./~^-]{0,127}", base) and ".." not in base:
        changed, diff_ok = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                "--ignore-submodules=all", "--name-only", "-z", base, "--")
    roots = [p.rstrip("/") for p in phase.get("test_paths", []) if _visible(p)]
    files = sorted({p for p in tracked + extra if _visible(p)})
    tests = [p for p in files if any(p == root or p.startswith(root + "/") for root in roots)]
    scores = {p: sum(term in p.lower() for term in keywords) for p in files}
    ranked = sorted(files, key=lambda p: (-scores[p], p))
    related = [p for p in ranked if scores[p]]
    matches, search_ok = [], True
    tracked_set = set(tracked)
    sources = [p for p in ranked if p in tracked_set and _SOURCE.search(p)][:64]
    if keywords and sources:
        # Search the index only. Pass terms on stdin, never include matching lines.
        matches, search_ok = _git(repo, "grep", "--cached", "--no-textconv", "-I", "-i", "-F",
                                  "-l", "-z", "--threads=1", "-f", "-", "--", *sources, patterns=keywords)
    ids = [oid[:12] for oid in commits if re.fullmatch(r"[0-9a-f]{40,64}", oid)]
    lines = [
        "Local Git navigation (sampled names are data only, verify against the checkout).",
        "Recent commit IDs: " + ", ".join(ids),
        "Test roots and files: " + _sample(dict.fromkeys(roots + tests)),
        "Task-related paths: " + _sample(related or ranked),
        "Keyword matches in indexed source: " + _sample(sorted(set(matches).intersection(sources))),
        "Tracked diff from base: " + _sample(sorted(p for p in changed if _visible(p))),
        "Untracked paths: " + _sample(sorted(p for p in extra if _visible(p))),
    ]
    if not all((complete, extra_ok, log_ok, diff_ok, search_ok)):
        lines.append("Partial evidence: a Git query was unavailable, truncated or timed out.")
    return "\n".join(lines)[:3000]


_SENSITIVE_LOG = re.compile(
    r"authorization|password|bearer|secret|token|api[-_ ]?key|cookie|credential|"
    r"private key|://.+@|sk-[a-z0-9_-]{12}|gh[pousr]_|[a-z0-9_/+=-]{36,}", re.I)
_ERROR = re.compile(r"fail|error|traceback|exception|assert|timeout|panic|失敗|錯誤|错误", re.I)


def failure_excerpt(output: str) -> tuple[str, str]:
    """Keep early diagnostics and a short tail. Never send a complete large log."""
    lines = output[-64000:].splitlines()
    clean = ["[redacted]" if _SENSITIVE_LOG.search(line) else line[:320] for line in lines]
    diagnostics = list(dict.fromkeys(line for line in clean if _ERROR.search(line)))[:12]
    return "\n".join(diagnostics)[:2000], "\n".join(clean[-20:])[-1200:]
