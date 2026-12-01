#!/usr/bin/env python3
"""Generic phase verifier driven by harness.json and TASKS.md.

The TASKS.md helpers here are the single source of truth for which checkboxes
belong to a phase: the orchestrator loads this file to auto-check boxes, so the
checker and the auto-checker can never disagree.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*$")
PHASE_TITLE_RE = re.compile(r"^Phase\s+(\d+)\b", re.IGNORECASE)
# Any list marker, any indentation: "- [ ]", "  * [x]", "1. [ ]".
CHECKBOX_RE = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s+\[)([ xX])(\](?:\s|$))")
FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")


def scan_tasks(lines: list[str]):
    """Yield (line_index, phase_id_or_None, checked) for every checkbox line.

    A phase section starts at a "Phase <N>" heading and ends at the next heading
    of the same or a higher level, whatever its title; deeper sub-headings stay
    inside the phase. Checkboxes inside fenced code blocks are ignored.
    """
    phase = None
    level = 0
    fence = None
    for idx, line in enumerate(lines):
        fence_match = FENCE_RE.match(line)
        if fence_match:
            if fence is None:
                fence = fence_match.group(1)
            elif fence == fence_match.group(1):
                fence = None
            continue
        if fence is not None:
            continue
        heading = HEADING_RE.match(line)
        if heading:
            depth = len(heading.group(1))
            title = PHASE_TITLE_RE.match(heading.group(2))
            if title:
                phase, level = int(title.group(1)), depth
            elif phase is not None and depth <= level:
                phase = None
            continue
        box = CHECKBOX_RE.match(line)
        if box:
            yield idx, phase, box.group(2) != " "


def checklist_counts(text: str, phase_id: int) -> tuple[int, int]:
    """Return (checked, unchecked) for the checkboxes that belong to phase_id."""
    checked = unchecked = 0
    for _, phase, done in scan_tasks(text.splitlines()):
        if phase == phase_id:
            if done:
                checked += 1
            else:
                unchecked += 1
    return checked, unchecked


def check_off_phase(text: str, phase_id: int) -> tuple[str, int]:
    """Check every unchecked box of phase_id. Returns (new_text, boxes_changed)."""
    lines = text.splitlines(keepends=True)
    changed = 0
    for idx, phase, done in scan_tasks(lines):
        if phase == phase_id and not done:
            lines[idx] = CHECKBOX_RE.sub(r"\1x\3", lines[idx], count=1)
            changed += 1
    return "".join(lines), changed


def normalize_checkboxes(text: str) -> str:
    """Return text with every checkbox unchecked, to compare task wording only."""
    lines = text.splitlines(keepends=True)
    for idx, _, done in scan_tasks(lines):
        if done:
            lines[idx] = CHECKBOX_RE.sub(r"\1 \3", lines[idx], count=1)
    return "".join(lines)


def load_config(repo: Path) -> dict:
    cfg_path = repo / "harness.json"
    if not cfg_path.is_file():
        raise SystemExit("Verification failed: harness.json not found")
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def check_tasks(tasks_path: Path, phase_id: int) -> None:
    if not tasks_path.is_file():
        raise SystemExit(f"Verification failed: {tasks_path} not found")
    checked, unchecked = checklist_counts(tasks_path.read_text(encoding="utf-8"), phase_id)
    if checked == 0 or unchecked > 0:
        raise SystemExit(
            f"Verification failed: Unchecked or empty checklist in Phase {phase_id} "
            f"(checked={checked}, unchecked={unchecked})"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--suite-only", action="store_true")
    mode.add_argument("--all-suites", action="store_true")
    mode.add_argument("--checklist", action="store_true")
    args = parser.parse_args()

    repo = Path.cwd().resolve()
    cfg = load_config(repo)
    phases = {int(p["id"]): p for p in cfg.get("phases", [])}
    if args.phase not in phases:
        raise SystemExit(f"Verification failed: Phase {args.phase} not defined in harness.json")

    if args.checklist:
        for pid in sorted(p for p in phases if p <= args.phase):
            check_tasks(repo / cfg.get("tasks_file", "TASKS.md"), pid)

    target_phases = [args.phase] if args.suite_only else sorted(p for p in phases if p <= args.phase)
    for pid in target_phases:
        cmd = phases[pid].get("test_cmd", "").strip()
        if not cmd:
            raise SystemExit(f"Verification failed: Phase {pid} has empty test_cmd")
        # Timeouts are enforced by the caller (orchestrator / Stop Hook), which
        # kills this whole process group when test_timeout_seconds is exceeded.
        res = subprocess.run(cmd, shell=True, cwd=str(repo))
        if res.returncode != 0:
            return res.returncode

    if args.checklist:
        print(f"Local gates passed through Phase {args.phase}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
