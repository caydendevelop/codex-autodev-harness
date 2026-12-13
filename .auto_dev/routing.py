"""Pure phase policy. Model selection never grants filesystem or network privileges."""
from __future__ import annotations

import json
import re
import unicodedata

TYPES = ("auto", "feature", "tests", "dependencies", "docs", "bugfix",
         "architecture", "business_logic", "data_integrity", "high_risk")
EXPERT = ("architecture", "business_logic", "data_integrity", "high_risk")
TIERS = ("luna", "sol", "astra")
INVESTIGATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"decision": {"type": "string", "enum": ["ready", "escalate", "high_risk"]},
                   "notes": {"type": "string"}},
    "required": ["decision", "notes"],
}

# Match risk before applying any lower-cost label. Project owners can supply literal roots too.
RULES = (
    ("high_risk", r"\b(?:auth(?:n|z|entication|orization)?|oauth2?|rbac|acl|permissions?|"
                  r"passwords?|log[ -]?in|sign[ -]?in|session tokens?|credentials?|secrets?|cryptography|encryption|payments?|billing|refunds?|"
                  r"migrations?|destructive|high[- ]risk|drop table|data loss)\b|"
                  r"登入|登录|密碼|密码|權限|权限|認證|认证|身[分份]驗證|鉴权|金鑰|密鑰|密钥|支付|付款|退款|加密|高風險|高风险|資料庫遷移|数据库迁移"),
    ("data_integrity", r"\b(?:transactions?|idempotenc[ey]|idempotent|concurrency|deadlocks?|"
                       r"(?:database|data|transactional) (?:consistency|integrity)|race condition)\b|"
                       r"一致性|交易完整性|併發|并发|冪等|幂等|死鎖|死锁"),
    ("architecture", r"\b(?:architecture|architectural|cross[- ](?:module|service)|distributed systems?)\b|"
                     r"跨模[組组塊块]|跨服務|跨服务|系統架構|系统架构|架構設計|架构设计"),
    ("business_logic", r"\b(?:complex (?:business |domain )?(?:logic|rules)|business rules engine)\b|"
                       r"複雜業務|复杂业务|核心業務|核心业务"),
    ("bugfix", r"\b(?:bugfix|fix(?:ing)?|regression|debug|repair)\b|修復|修正|修复|除錯|调试"),
    ("dependencies", r"\b(?:dependenc(?:y|ies)|dependency graph|call graph)\b|依賴|依赖|相依"),
)


def _literal(path):
    return (isinstance(path, str) and path.isprintable() and not path.startswith("/")
            and not any(c in path for c in "\\*?[]")
            and all(x not in ("", ".", "..", ".git") for x in path.removesuffix("/").split("/")))


def validate(cfg):
    settings = cfg["routing"]
    if (not isinstance(settings, dict) or type(settings.get("enabled")) is not bool
            or set(settings) - {"enabled", "high_risk_paths"}):
        raise ValueError("routing requires a boolean enabled and optional high_risk_paths")
    roots = settings.get("high_risk_paths", [])
    if not isinstance(roots, list) or any(not _literal(root) for root in roots):
        raise ValueError("high_risk_paths must be literal repository-relative paths")
    for ph in cfg["phases"]:
        if not isinstance(ph.get("name", ""), str):
            raise ValueError("Phase name must be a string")
        kind = ph.get("task_type", "auto")
        if kind not in TYPES:
            raise ValueError(f"Phase {ph['id']}: unknown task_type {kind!r}")
        if "doc_paths" in ph or kind == "docs":
            paths = ph.get("doc_paths")
            if (kind != "docs" or not isinstance(paths, list) or not paths or "builders" in ph
                    or any(not _literal(p) or not p.lower().endswith(".md") for p in paths)):
                raise ValueError("docs requires explicit .md doc_paths and no parallel builders")


def docs_job(phase):
    return {"id": "documentation", "paths": phase["doc_paths"],
            "task": "Only add or edit the named Markdown files. Do not delete files or change modes."}


def detect(text):
    text = unicodedata.normalize("NFKC", text).replace("_", " ")
    for kind, pattern in RULES:
        if re.search(pattern, text, re.I | re.ASCII):
            return kind
    return None


def matching_root(paths, roots):
    def norm(p):
        return unicodedata.normalize("NFC", p).casefold().rstrip("/")
    for root in roots:
        r = norm(root)
        for path in paths:
            p = norm(path)
            if p == r or p.startswith(r + "/") or r.startswith(p + "/"):
                return root
    return None


def classify(phase, tasks, spec, roots, changed=()):
    """The caller scopes TASKS and SPEC to this phase before classifying."""
    declared = phase.get("task_type", "auto")
    paths = list(phase.get("doc_paths", [])) + list(changed)
    text = [phase.get("name", ""), tasks, spec]
    phase_hint = detect("\n".join(text))
    for job in phase.get("builders", []):
        paths.extend(job["paths"])
        text.append(job["task"])
    # A path mentioned in prose may be followed by a slash, not by a filename suffix.
    prose = unicodedata.normalize("NFC", "\n".join(text)).casefold()
    hit = matching_root(paths, roots) or next(
        (root for root in roots if re.search(
            r"(?<![\w./-])(?:\./)?" + re.escape(unicodedata.normalize("NFC", root).casefold().rstrip("/"))
            + r"(?=/|[^\w.-]|$|\.(?:\s|$))", prose, re.ASCII)), None)
    if declared == "docs":
        # Ignore listed filenames in prose and the diff, but keep protected roots and
        # independent risk signals (including unlisted paths) visible.
        docs = {unicodedata.normalize("NFC", p).casefold() for p in phase["doc_paths"]}
        paths = [p for p in paths if unicodedata.normalize("NFC", p).casefold() not in docs]
        names = docs | {p.rsplit("/", 1)[-1] for p in docs}
        pattern = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
        prose = re.sub(r"(?<![\w./-])(?:\./)?(?:" + pattern + r")(?![\w/-]|\.[\w.-])",
                       " ", prose, flags=re.ASCII)
    inferred = detect("\n".join([prose, *paths]))
    if phase.get("builders") and inferred == "bugfix" and phase_hint != "bugfix":
        # A local fix raises only the owning partition. Expert or high-risk work raises all.
        inferred = phase_hint
    if hit or declared == "high_risk" or inferred == "high_risk":
        kind, reason = "high_risk", "protected risk path" if hit else "high-risk rule"
    elif declared in EXPERT or inferred in EXPERT:
        kind = declared if declared in EXPERT else inferred
        reason = "expert task"
    elif declared in ("feature", "tests") and inferred in ("bugfix", "dependencies"):
        kind, reason = inferred, "task evidence"
    elif declared != "auto":
        kind, reason = declared, "configured task"
    else:
        kind, reason = inferred or "feature", "task evidence" if inferred else "default"
    tier = "astra" if kind in EXPERT else "sol" if kind == "dependencies" else "luna"
    return {"task_type": kind, "investigator": tier, "reason": reason}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def investigation(raw):
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as err:
        raise ValueError("Investigation did not return JSON") from err
    if (not isinstance(data, dict) or set(data) != {"decision", "notes"}
            or data["decision"] not in ("ready", "escalate", "high_risk")
            or not isinstance(data["notes"], str) or not data["notes"].strip()
            or len(data["notes"]) > 4000):
        raise ValueError("Invalid investigation decision or notes")
    return data["decision"], data["notes"].strip()


def escalate(route, decision):
    """Never demote a route. No automatic retries at the top tier."""
    if decision == "ready":
        return
    tier = route["investigator"]
    if decision == "high_risk" and route["task_type"] != "high_risk":
        route.update(task_type="high_risk", investigator="astra", reason="reported risk")
    elif tier == "astra":
        raise ValueError("Astra cannot resolve the investigation. Inspect the notes and clarify the task.")
    else:
        route.update(investigator=TIERS[TIERS.index(tier) + 1], reason=f"{tier} requested more analysis")


def choose(h, state, role, job_id=None):
    """Return actual CLI parameters and a short audit reason, never authorizations."""
    route = state["route"]
    kind, tier = route["task_type"], route["investigator"]

    def use(source, effort=None, reason=None):
        cfg = h.role_config(source)
        return {"model": cfg["model"], "effort": effort or cfg["effort"],
                "reason": reason or route["reason"]}

    if role == "log_summary":
        return use("coordinator", "low", "long verification failure")
    if role == "researcher":
        return use("coordinator", "medium", "explicit public query")
    if role == "coordinator":
        if tier == "astra":
            return use("advisor_plan", "high")
        return use("planner") if tier == "sol" else use("coordinator")
    if role == "planner" and tier == "astra":
        return use("advisor_plan", "high")
    if role != "builder":
        return use(role, reason="independent gate" if role != "planner" else "phase plan")
    phase = h.phases[h.phase_ids.index(state["phase"])]
    advisor_build = state.get("stage") in ("advisor_build", "advisor_build_in_flight")
    repair = state.get("feedback") or state.get("verify_failures") or state.get("reviews")
    # The isolated Markdown boundary follows the configured phase even after risk escalation.
    if phase.get("task_type") == "docs":
        if advisor_build or repair or state.get("build_sessions"):
            return use("builder", "high", "isolated Markdown repair")
        return use("builder", "medium", "isolated Markdown edit")
    if advisor_build or state.get("reviews", 0) >= 2 or state.get("verify_failures", 0) >= 2:
        return use("advisor_triage", "xhigh", "escalated repair")
    if kind == "high_risk":
        return use("advisor_triage", "xhigh")
    if tier == "astra":
        return use("advisor_plan", "high")
    if repair:
        return use("builder", "high", "repair after feedback")
    for job in phase.get("builders", []):
        if job["id"] == job_id and detect(job["task"]) == "bugfix":
            return use("builder", "high", "partition bugfix")
    return use("builder", "high" if kind == "bugfix" else None)
