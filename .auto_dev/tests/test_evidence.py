"""Local synthetic repositories only. No model or project commands are invoked."""
from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_harness import _git, _load_source, TEMPLATE_ROOT


evidence = _load_source(TEMPLATE_ROOT / ".auto_dev/evidence.py", "evidence_test_module")


class PhaseExtractionTests(unittest.TestCase):
    def test_nested_headings_numbered_tasks_and_fences(self):
        tasks = """# Milestones
## Phase 1
- [ ] Unrelated phase
## PHASE 02 — Preferences
Nested prose
### Settings
  1. [x] Save changes
     * [ ] Show state
```md
## Phase 3
- [ ] Ignore example
```
~~~
## Phase 4
~~~
- [ ] Continue
## Backlog
- [ ] Ignore backlog
## Phase 3
- [ ] Later phase
"""
        section = evidence.phase_text(tasks, 2)
        self.assertIn("PHASE 02", section)
        self.assertIn("Nested prose\n### Settings", section)
        self.assertIn("1. [x] Save changes", section)
        self.assertIn("* [ ] Show state", section)
        self.assertTrue(section.endswith("Continue"))
        self.assertNotIn("Ignore", section)
        self.assertNotIn("Unrelated", section)
        self.assertNotIn("Later", section)
        self.assertEqual(evidence.phase_text(tasks, 4), "")

    def test_deeper_phase_title_also_switches_phase(self):
        text = "## Phase 1\n- [ ] A\n### Phase 2\n- [x] B\n## Other\n- [ ] C\n"
        self.assertEqual(evidence.phase_text(text, 1), "## Phase 1\n- [ ] A")
        self.assertEqual(evidence.phase_text(text, 2), "### Phase 2\n- [x] B")


class LocalEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.name", "Offline")
        _git(self.repo, "config", "user.email", "offline@example.test")
        for name, contents in (("src/profile.py", "private_source_contents"),
                               ("src/handler.py", "def preference(): pass"),
                               ("tests/current/test_case.py", "private_test_contents"),
                               ("credentials.json", "private_password"),
                               (".env.production", "NONPUBLIC"),
                               ("src/a\nspoof.py", "preference")):
            path = self.repo / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(contents)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "private_commit_message")
        self.base = _git(self.repo, "rev-parse", "HEAD").strip()
        self.phase = {"id": 2, "test_paths": ["tests/current"], "test_cmd": "PRIVATE_COMMAND"}
        self.tasks = "## Phase 2\n- [ ] Preferences: profile, preference PRIVATE_TASK\n"

    def collect(self, **kwargs):
        return evidence.collect(self.repo, self.phase, self.tasks, **kwargs)

    def test_hints_are_metadata_only_and_do_not_touch_index(self):
        (self.repo / "src/profile.py").write_text("edited_file_body")
        (self.repo / "new.py").write_text("private_untracked_contents")
        (self.repo / "production-secret.json").write_text("not for display")
        index = self.repo / ".git/index"
        original = index.read_bytes()
        first = self.collect()
        self.assertEqual(first, self.collect())
        self.assertEqual(index.read_bytes(), original)
        self.assertIn(self.base[:12], first)
        self.assertIn("tests/current/test_case.py", first)
        self.assertIn('Tracked diff from base: "src/profile.py"', first)
        self.assertIn('Untracked paths: "new.py"', first)
        self.assertIn('Keyword matches in indexed source: "src/handler.py"', first)
        self.assertNotIn("Partial evidence", first)
        for hidden in ("PRIVATE", "edited_file_body", "private_", "credentials", "secret",
                       ".env", "NONPUBLIC", "spoof", str(self.repo)):
            self.assertNotIn(hidden, first)

    def test_requested_base_includes_committed_and_unstaged_changes(self):
        (self.repo / "committed.py").write_text("private_content")
        _git(self.repo, "add", "committed.py")
        _git(self.repo, "commit", "-qm", "second")
        (self.repo / "src/profile.py").unlink()
        result = self.collect(git_base=self.base)
        self.assertIn('Tracked diff from base: "committed.py", "src/profile.py"', result)
        self.assertNotIn('Tracked diff from base: "committed.py"', self.collect())

    def test_large_listing_incomplete_git_and_invalid_base(self):
        for i in range(90):
            (self.repo / f"new-{i:02d}-file-with-name.py").touch()
        with patch.object(evidence, "_MAX_BYTES", 300):
            summary = self.collect()
        self.assertIn("Partial evidence", summary)
        self.assertLessEqual(len(summary), 3000)
        self.assertIn("Partial evidence", self.collect(git_base="--output=side-effect"))
        self.assertFalse((self.repo / "side-effect").exists())
        with patch.object(evidence.subprocess, "Popen", side_effect=subprocess.TimeoutExpired("git", 1)):
            self.assertIn("Partial evidence", self.collect())
        self.assertIn("unavailable", evidence.collect(self.repo / "src", self.phase, self.tasks))
