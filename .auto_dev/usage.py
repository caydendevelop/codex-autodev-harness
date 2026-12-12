"""Phase-local Codex CLI usage. The orchestrator owns locking and persistence."""
from __future__ import annotations

import json
from pathlib import Path


def start(state: dict, call_id: str, role: str, model: str, effort: str):
    calls = state.setdefault("usage", {})
    if call_id in calls:
        raise ValueError(f"Duplicate CLI call id: {call_id}")
    calls[call_id] = {
        "phase": state["phase"], "role": role, "model": model, "effort": effort,
        "status": "pending", "complete": False,
    }


def _count(value) -> bool:
    return type(value) is int and value >= 0


def finish(state: dict, call_id: str, stdout_path: Path, success: bool) -> str:
    """Replace one pending record. Return only the fallback answer when -o is absent."""
    try:
        raw = stdout_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    events = False
    answer = ""
    inputs = outputs = cached = 0
    starts = turns = 0
    complete = success
    cache_known = True
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            complete = False
            continue
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            complete = False
            continue
        events = True
        kind = event["type"]
        if kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                answer = item["text"]
        elif kind == "turn.started":
            starts += 1
        elif kind == "turn.failed":
            complete = False
        elif kind == "turn.completed":
            usage = event.get("usage")
            if not isinstance(usage, dict) or not all(_count(usage.get(k)) for k in ("input_tokens", "output_tokens")):
                complete = False
                continue
            turns += 1
            inputs += usage["input_tokens"]
            outputs += usage["output_tokens"]
            hit = usage.get("cached_input_tokens")
            if _count(hit) and hit <= usage["input_tokens"]:
                cached += hit
            else:
                cache_known = False
    # The CLI counts cached input within input_tokens. Cache detail is optional.
    state["usage"][call_id].update(
        status="finished" if success else "failed",
        complete=complete and turns > 0 and (not starts or starts == turns),
        input_tokens=inputs if turns else None, output_tokens=outputs if turns else None,
        cached_input_tokens=cached if turns and cache_known else None,
    )
    return (answer if events else raw).strip()


def _totals(records: list[dict], legacy: int = 0) -> dict:
    unknown = legacy + sum(not row["complete"] for row in records)
    inputs = sum(row.get("input_tokens") or 0 for row in records)
    outputs = sum(row.get("output_tokens") or 0 for row in records)
    hits = [row.get("cached_input_tokens") for row in records]
    return {
        "calls": len(records) + legacy, "unknown_calls": unknown, "complete": not unknown,
        "input_tokens": inputs, "output_tokens": outputs, "total_tokens": inputs + outputs,
        "cached_input_tokens": None if legacy or None in hits else sum(hits),
    }


def summary(state: dict, limit: int) -> dict:
    """Known subtotals for this phase. Old unmetered calls have no role/model."""
    records = [r for r in state.get("usage", {}).values() if r["phase"] == state["phase"]]
    legacy = max(0, int(state.get("phase_cli_calls", 0)) - len(records))
    result = {"phase": state["phase"], "limit": limit, **_totals(records, legacy)}
    for field in ("role", "model"):
        groups = {}
        for record in records:
            groups.setdefault(record[field], []).append(record)
        result["by_" + field] = {name: _totals(rows) for name, rows in groups.items()}
    return result


def guard(state: dict, limit: int):
    """Stop before the next CLI call. A single invocation can overshoot this threshold."""
    if not limit:
        return
    totals = summary(state, limit)
    if totals["unknown_calls"]:
        raise ValueError(f"Phase {state['phase']} token usage is incomplete for "
                         f"{totals['unknown_calls']} CLI call(s). Inspect status before resuming.")
    if totals["total_tokens"] >= limit:
        raise ValueError(f"Reached max phase tokens ({limit}) for Phase {state['phase']}. "
                         "Inspect status before raising AUTO_DEV_MAX_PHASE_TOKENS.")
