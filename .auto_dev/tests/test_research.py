"""Offline fixtures for approved public queries and Codex JSONL evidence."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import types
import unittest


source = Path(__file__).resolve().parents[1] / "research.py"
research = types.ModuleType("research_under_test")
exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), research.__dict__)

QUERY = "Python asyncio TaskGroup cancellation"
SETTINGS = {"query": QUERY, "domains": ["docs.python.org"]}
URL = "https://docs.python.org/3/library/asyncio-task.html#task-groups"
ANSWER = {"summary": "Task groups wait for all tasks.", "sources": [URL]}
TURN = {"type": "turn.completed"}


def search(action=None, **fields):
    if action is None:
        action = {"type": "search", "query": QUERY}
    return {"type": "item.completed", "item": {"type": "web_search", "action": action, **fields}}


class ResearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "cli.stdout.log"
        self.events(search(), TURN)

    def events(self, *events):
        self.log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")

    def result(self, **fields):
        return research.result(SETTINGS, json.dumps({**ANSWER, **fields}), self.log)

    def test_exact_settings_and_no_extra_prompt_context(self):
        self.assertEqual(json.loads(research.prompt(SETTINGS).splitlines()[-1]), SETTINGS)
        self.assertFalse(research.SCHEMA["additionalProperties"])
        self.assertEqual(set(research.SCHEMA["required"]), {"summary", "sources"})
        for settings in (None, True, {}, {"query": QUERY}, {**SETTINGS, "repo": "private"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                research.prompt(settings)

    def test_public_query_only(self):
        research.validate({**SETTINGS, "query": "Python 協程如何取消？"})
        for query in (None, [], "", "  ", "q\nr", "q" * 241, "https://docs.python.org", "www.foo.co",
                      "127.0.0.1", "localhost", "::1", "a@b.dev", "*.org", "api_key=fake",
                      "Bearer fake", "sk-fake", "ghp_fake", "password: demo", "read /tmp/file"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                research.validate({**SETTINGS, "query": query})

    def test_public_host_list_only(self):
        for domains in (None, [], "example.com", [None], ["docs.python.org", "DOCS.PYTHON.ORG"],
                        [f"docs{i}.python.org" for i in range(6)]):
            with self.subTest(domains=domains), self.assertRaises(ValueError):
                research.validate({**SETTINGS, "domains": domains})
        for host in ("localhost", "a.localhost", "docs.local", "a.internal", "127.0.0.1", "[::1]",
                     "https://docs.python.org", "*.python.org", "a.b.", "a..org", "a_org", "-a.org",
                     "a-.org", "a" * 64 + ".org", "docs.python.org:443", "user@docs.python.org"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                research.validate({**SETTINGS, "domains": [host]})

    def test_three_query_encodings_and_citations_without_results_field(self):
        sub = "https://API.docs.python.org:443/3"
        for event in (search(), search({"type": "search"}, query=QUERY),
                      search({"type": "search", "queries": [QUERY]})):
            self.events({"type": "turn.started"}, event, TURN)
            result = self.result(sources=[URL, sub, URL])
            self.assertIn(ANSWER["summary"], result)
            self.assertIn(f"[1] {URL}\n[2] {sub}", result)
            self.assertEqual(result.count(URL), 1)

    def test_search_and_subsequent_completed_turn_required(self):
        for events in ((), (TURN,), (search(),), (TURN, search()), (search(), TURN, {"type": "turn.failed"}),
                       (search(), {"type": "error"}, TURN), (search(error="failed"), TURN),
                       (search(status="failed"), TURN), (search(results=[]), TURN),
                       (search({"type": "open_page"}), TURN), (search({"type": "find_in_page"}), TURN),
                       (search({"type": "search"}), TURN), ({"type": "item.completed", "item": {
                           "type": "agent_message", "text": "web_search"}}, TURN),
                       ({**search(), "type": "item.started"}, TURN)):
            self.events(*events)
            with self.subTest(events=events), self.assertRaises(ValueError):
                self.result()

    def test_unapproved_query_anywhere_in_batch_fails(self):
        for event in (search(query="other"), search({"type": "search", "query": "other"}, query=QUERY),
                      search({"type": "search", "queries": [QUERY, "other"]}),
                      search({"type": "search", "queries": QUERY})):
            self.events(search(), event, TURN)
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.result()

    def test_early_start_and_approved_navigation_require_a_real_search(self):
        start = {"type": "item.started", "item": {"type": "web_search", "query": ""}}
        opened = search({"type": "open_page", "url": URL})
        found = search({"type": "find_in_page", "url": "https://api.docs.python.org/3", "pattern": "task"})
        self.events({"type": "thread.started"}, {"type": "turn.started"}, start, search(),
                    {"type": "item.completed", "item": {"type": "reasoning"}},
                    opened, found, {"type": "item.completed", "item": {"type": "agent_message"}}, TURN)
        self.assertIn(URL, self.result())
        self.events(start, opened, found, TURN)
        with self.assertRaises(ValueError):
            self.result()

    def test_other_tools_fail_even_with_valid_evidence(self):
        for tool in ("command_execution", "file_change", "filesystem", "mcp_tool_call",
                     "collab_tool_call", "unknown_tool", None):
            for kind in ("item.started", "item.updated", "item.completed"):
                event = {"type": kind, "item": {"type": tool}}
                self.events(search(), event, TURN)
                with self.subTest(tool=tool, kind=kind), self.assertRaises(ValueError):
                    self.result()

    def test_invalid_web_action_before_or_after_valid_search_fails(self):
        for action in (None, "search", {}, {"type": "unknown"}, {"type": "search", "query": ""},
                       {"type": "open_page"}, {"type": "find_in_page"},
                       {"type": "find_in_page", "url": "http://docs.python.org"},
                       {"type": "open_page", "url": "https://docs.python.org.bad.io"},
                       {"type": "find_in_page", "url": "https://user@docs.python.org"}):
            event = {"type": "item.completed", "item": {"type": "web_search", "action": action}}
            for events in ((event, search(), TURN), (search(), event, TURN)):
                self.events(*events)
                with self.subTest(events=events), self.assertRaises(ValueError):
                    self.result()

    def test_malformed_mixed_events_cannot_be_ignored(self):
        for event in ({"type": "item.completed"}, {"type": "item.completed", "item": []},
                      {"type": "item.completed", "item": {"type": "web_search"}},
                      {"type": "turn.completed", "item": {"type": "command_execution"}},
                      {"type": "tool.started", "item": {"type": "mcp_tool_call"}}):
            self.events(search(), TURN, event, TURN)
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.result()

    def test_missing_or_malformed_log(self):
        self.log.unlink()
        with self.assertRaises(ValueError):
            self.result()
        for malformed in ("null", "[1]", "not json", '{"type":"error","type":"ok"}'):
            self.events(search(), TURN)
            self.log.write_text(self.log.read_text() + "\n" + malformed)
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                self.result()

    def test_flattened_item_ids_are_ignored_but_duplicate_queries_are_rejected(self):
        event = json.dumps(search()).replace('"item": {', '"item": {"id":"thread","id":"search",')
        self.log.write_text(event + "\n" + json.dumps(TURN))
        self.assertIn(URL, self.result())
        self.log.write_text(event.replace('"query":', '"query":"extra","query":') + "\n" + json.dumps(TURN))
        with self.assertRaises(ValueError):
            self.result()

    def test_reject_bad_host_credentials_and_non_https(self):
        for url in ("http://docs.python.org", "https://notdocs.python.org", "https://docs.python.org.bad.io",
                    "https://docs.python.org@bad.io", "https://name@docs.python.org", "https://docs.python.org:81",
                    "https://docs.python.org\n", "https://bad.io\\@docs.python.org", URL + "x" * 512):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.result(sources=[URL, url])

    def test_output_schema_and_size(self):
        for raw in ("", "null", "not JSON", "{}", "[]", " " * 25000,
                    '{"summary":"a","summary":"b","sources":["https://docs.python.org"]}'):
            with self.assertRaises(ValueError):
                research.result(SETTINGS, raw, self.log)
        for changes in ({"summary": 2}, {"summary": "\t"}, {"summary": "x" * 1201}, {"extra": "no"},
                        {"sources": []}, {"sources": URL}, {"sources": [None]}, {"sources": [URL] * 6}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.result(**changes)


if __name__ == "__main__":
    unittest.main()
