"""Pure routing policy tests with distinct model labels for every role."""
import json
from types import SimpleNamespace
import unittest

from test_harness import _load_source, TEMPLATE_ROOT


routing = _load_source(TEMPLATE_ROOT / ".auto_dev/routing.py", "routing_test_module")


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.phase = {"id": 7}
        efforts = {"coordinator": "low", "planner": "medium", "builder": "medium",
                   "advisor_plan": "high", "advisor_triage": "high", "reviewer": "high"}
        self.h = SimpleNamespace(phases=[self.phase], phase_ids=[7],
                                 role_config=lambda role: {"model": role, "effort": efforts[role]})

    def pick(self, route, role="builder", job_id=None, **flags):
        choice = routing.choose(self.h, {"route": route, "phase": 7, **flags}, role, job_id)
        self.assertTrue(choice["reason"])
        return choice["model"], choice["effort"]

    def test_categories_and_model_floors(self):
        for label, task, kind, investigator, builder in (
            ("auto", "Add a table", "feature", "luna", ("builder", "medium")),
            ("tests", "加入測試", "tests", "luna", ("builder", "medium")),
            ("auto", "修復排序", "bugfix", "luna", ("builder", "high")),
            ("auto", "Dependency graph", "dependencies", "sol", ("builder", "medium")),
            ("feature", "跨模組介面", "architecture", "astra", ("advisor_plan", "high")),
            ("tests", "complex business rules", "business_logic", "astra", ("advisor_plan", "high")),
            ("bugfix", "交易一致性", "data_integrity", "astra", ("advisor_plan", "high")),
            ("feature", "Fix OAuth2 permissions", "high_risk", "astra", ("advisor_triage", "xhigh")),
            ("tests", "併發退款", "high_risk", "astra", ("advisor_triage", "xhigh")),
        ):
            with self.subTest(task=task):
                route = routing.classify({"task_type": label}, task, "", [])
                self.assertEqual((route["task_type"], route["investigator"]), (kind, investigator))
                self.assertEqual(self.pick(route), builder)

    def test_risk_in_spec_partitions_or_paths_overrides_labels(self):
        for phase, spec, changed in (
            ({"task_type": "tests"}, "資料庫遷移", []),
            ({"builders": [{"task": "Update billing", "paths": ["lib"]}]}, "", []),
            ({"builders": [{"task": "Add helpers", "paths": ["src"]}]}, "", []),
            ({"task_type": "docs", "doc_paths": ["src/payroll/README.md"]}, "", []),
            ({}, "", ["SRC/PAYROLL/a.py"]),
        ):
            with self.subTest(phase=phase):
                route = routing.classify(phase, "", spec, ["src/payroll/"], changed)
                self.assertEqual(self.pick(route), ("advisor_triage", "xhigh"))

    def test_path_boundaries_and_bilingual_terms(self):
        roots = ["src/payroll"]
        for text, changed, kind in (("整理src/payroll_v2/notes", [], "feature"),
                                    ("", ["src/payroll_v2/index"], "feature"),
                                    ("更新src/payroll/a.py", [], "high_risk"),
                                    ("調整RBAC介面", [], "high_risk"),
                                    ("修復OAuth2流程", [], "high_risk"),
                                    ("分析dependency graph資料", [], "dependencies")):
            route = routing.classify({"task_type": "feature"}, text, "", roots, changed)
            self.assertEqual(route["task_type"], kind, text)

    def test_investigation_escalates_without_demotion_or_retry_at_top(self):
        route = routing.classify({}, "", "", [])
        for step, source in (("ready", "coordinator"), ("escalate", "planner"),
                             ("escalate", "advisor_plan"), ("ready", "advisor_plan")):
            routing.escalate(route, step)
            self.assertEqual(self.pick(route, "coordinator")[0], source)
        self.assertEqual(self.pick(route, "planner"), ("advisor_plan", "high"))
        self.assertEqual(self.pick(route, "reviewer"), ("reviewer", "high"))
        self.assertEqual(self.pick(route, "researcher"), ("coordinator", "medium"))
        with self.assertRaises(ValueError):
            routing.escalate(route, "escalate")
        route = routing.classify({}, "", "", [])
        routing.escalate(route, "high_risk")
        self.assertEqual(self.pick(route), ("advisor_triage", "xhigh"))

    def test_partition_bugfix_and_repeated_repairs(self):
        route = routing.classify(self.phase, "", "", [])
        self.phase["builders"] = [{"id": "a", "task": "Fix labels", "paths": ["ui"]},
                                  {"id": "b", "task": "Add tests", "paths": ["tests"]}]
        self.assertEqual(self.pick(route, job_id="a"), ("builder", "high"))
        self.assertEqual(self.pick(route, job_id="b"), ("builder", "medium"))
        self.assertEqual(self.pick(route, feedback="Retry"), ("builder", "high"))
        for flags in ({"reviews": 2}, {"verify_failures": 2}, {"stage": "advisor_build_in_flight"}):
            self.assertEqual(self.pick(route, **flags), ("advisor_triage", "xhigh"))

    def test_docs_filename_preserves_explicit_risk_signals(self):
        self.phase.update(task_type="docs", doc_paths=["docs/ARCHITECTURE.md"])
        for topic, expected in [("atomic storage", "docs"), ("architecture", "architecture"),
                                ("transactions", "data_integrity"), ("login", "high_risk")]:
            task = f"Document {topic} in `docs/ARCHITECTURE.md`"
            route = routing.classify(self.phase, task, "", [])
            self.assertEqual(route["task_type"], expected)

    def test_only_declared_markdown_names_are_ignored_as_keywords(self):
        paths = ["docs/ENGINE_ARCHITECTURE.md", "SYSTEM_ARCHITECTURE.MD",
                 "docs/login/transactions.md", "docs/登入 (login).md"]
        self.phase.update(task_type="docs", doc_paths=paths, name="Edit ENGINE_ARCHITECTURE.md")
        task = "Update ./docs/ENGINE_ARCHITECTURE.md and SYSTEM_ARCHITECTURE.md."
        spec = "Revise `docs/login/transactions.md` and docs/登入 (login).md"
        route = routing.classify(self.phase, task, spec, [], paths)
        self.assertEqual((route["task_type"], route["investigator"]), ("docs", "luna"))
        for other in ("login", "other/login.md", "docs/login/transactions.md.bak"):
            with self.subTest(other=other):
                route = routing.classify(self.phase, task, spec + " " + other, [])
                self.assertEqual(route["task_type"], "high_risk")

    def test_docs_builder_cap_survives_escalation_and_repeated_repairs(self):
        self.phase.update(task_type="docs", doc_paths=["docs/guide.md"])
        for route in (routing.classify(self.phase, "See src/ledger/api", "", ["src/ledger"]),
                      routing.classify(self.phase, "Explain architecture", "", [])):
            self.assertEqual(route["investigator"], "astra")
            self.assertEqual(self.pick(route), ("builder", "medium"))
            for flags in ({"reviews": 2}, {"feedback": "repair"}, {"verify_failures": 2},
                          {"stage": "advisor_build"}, {"stage": "advisor_build_in_flight"}):
                with self.subTest(flags=flags):
                    self.assertEqual(self.pick(route, **flags), ("builder", "high"))

    def test_docs_require_isolated_literal_markdown_paths(self):
        self.phase.update(task_type="docs", doc_paths=["docs/README.md"])
        settings = {"enabled": True, "high_risk_paths": ["src/ledger/"]}
        routing.validate({"routing": settings, "phases": [self.phase]})
        self.assertEqual(routing.docs_job(self.phase)["paths"], ["docs/README.md"])
        route = routing.classify(self.phase, "", "", [])
        self.assertEqual(self.pick(route, "coordinator"), ("coordinator", "low"))
        self.assertEqual(self.pick(route), ("builder", "medium"))
        self.assertEqual(self.pick(route, reviews=1), ("builder", "high"))
        routing.escalate(route, "escalate")
        self.assertEqual(self.pick(route), ("builder", "medium"))
        bad = [{"builders": []}, {"task_type": "feature"}, {"doc_paths": []}]
        bad += [{"doc_paths": [p]} for p in ("*.md", "/x.md", "a/../x.md", ".git/x.md", "a.py")]
        for edit in bad:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                routing.validate({"routing": settings, "phases": [{**self.phase, **edit}]})

    def test_routing_settings_reject_ambiguous_values(self):
        for edit in ({"enabled": 1}, {"unknown": True}, {"high_risk_paths": "src"},
                     {"high_risk_paths": ["../x"]}, {"high_risk_paths": ["lib/*"]}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                routing.validate({"routing": {"enabled": True, **edit}, "phases": [self.phase]})

    def test_strict_investigation_schema(self):
        schema = routing.INVESTIGATION_SCHEMA
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), {"decision", "notes"})
        for decision in ("ready", "escalate", "high_risk"):
            raw = json.dumps({"decision": decision, "notes": " result "})
            self.assertEqual(routing.investigation(raw), (decision, "result"))
        for raw in ("invalid", "[]", "{}", '{"decision":"ready"}',
                    '{"decision":"done","notes":"x"}', '{"decision":"ready","notes":"x","role":"a"}',
                    *[json.dumps({"decision": "ready", "notes": v}) for v in (3, " ", "x" * 4001)]):
            with self.assertRaises(ValueError):
                routing.investigation(raw)
