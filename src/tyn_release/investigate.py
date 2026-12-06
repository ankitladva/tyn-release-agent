from __future__ import annotations

import os
import time
from collections import deque

from tyn_release.adjudicate import adjudicate, verify
from tyn_release.models import Budget, Target
from tyn_release.parse import summary_scope_reason
from tyn_release.tools import Toolset, Trace

MAX_DEPTH = 3
MAX_ISSUES = 15
MAX_CALLS = 8
ALLOWED_TOOLS = {"get_manifest", "list_requirements", "get_issue", "get_evidence", "get_links"}


def resolve_judge(judge: str) -> str:
    if judge == "auto":
        return "llm" if os.environ.get("OPENAI_API_KEY") else "rules"
    if judge not in {"llm", "rules"}:
        raise ValueError("judge must be auto, llm, or rules")
    return judge


def rollup(decisions: list[dict[str, object]]) -> str:
    if not decisions:
        return "NEEDS_REVIEW"
    if any(item["decision"] == "FAIL" for item in decisions):
        return "BLOCKED"
    if all(item["decision"] == "PASS" for item in decisions):
        return "READY"
    return "NEEDS_REVIEW"


def assess_project(project: object, judge: str = "auto") -> tuple[dict[str, object], Trace]:
    started = time.perf_counter()
    trace = Trace()
    tools = Toolset(project, trace)  # type: ignore[arg-type]
    mode = resolve_judge(judge)
    manifest = tools.get_manifest()
    listed = tools.list_requirements()
    if manifest.get("error") or listed.get("error"):
        report = _failed_report(project, mode, manifest, listed, started)
        return report, trace
    target = Target.from_mapping(manifest["target"])  # type: ignore[arg-type]
    requirements = listed.get("requirements") or []
    decisions: list[dict[str, object]] = []
    if not isinstance(requirements, list):
        requirements = []
    llm = None
    if mode == "llm":
        from tyn_release.llm import LlmClient

        llm = LlmClient()
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        if mode == "llm":
            decision = _safe_llm(tools, requirement, target, manifest, llm)
        else:
            decision = rules_investigate(tools, requirement, target)
        decisions.append(decision)
    elapsed = round(time.perf_counter() - started, 3)
    for decision in decisions:
        requirement_id = decision["requirement_id"]
        decision["tool_calls"] = sum(
            1 for event in trace.events if event["requirement_id"] == requirement_id
        )
    usage = {
        "judge": mode,
        "backend": _backend_name(project),
        "prompt_tokens": getattr(llm, "prompt_tokens", 0),
        "completion_tokens": getattr(llm, "completion_tokens", 0),
        "tool_calls": len(trace.events),
        "by_tool": _by_tool(trace),
    }
    report = {
        "title": "Release readiness report",
        "backend": usage["backend"],
        "judge": mode,
        "dataset_label": getattr(project, "dataset_label", ""),
        "target": target.as_dict(),
        "policy": manifest.get("policy"),
        "overall": rollup(decisions),
        "requirements": decisions,
        "elapsed_seconds": elapsed,
        "usage": usage,
        "notes": _notes(mode, str(usage["backend"])),
    }
    return report, trace


def rules_investigate(
    tools: Toolset,
    requirement: dict[str, object],
    target: Target,
) -> dict[str, object]:
    requirement_id = str(requirement["requirement_id"])
    budget = Budget(MAX_CALLS)
    bundles: list[dict[str, object]] = []
    link_rejections: list[dict[str, object]] = []
    seen = {requirement_id}
    queued: set[str] = set()
    queue: deque[tuple[dict[str, object], int]] = deque()
    incomplete = False

    def note_links(payload: dict[str, object], parent_depth: int) -> None:
        links = payload.get("links") or []
        if not isinstance(links, list):
            return
        for link in links:
            if not isinstance(link, dict):
                continue
            source_id = str(link.get("source_id"))
            if source_id in seen or source_id in queued:
                continue
            # The manifest points at every requirement. Following it walks the
            # whole release. Other requirements are investigated on their own.
            if source_id == "MANIFEST" or source_id.startswith("REQ-"):
                seen.add(source_id)
                continue
            if link.get("direction") == "inward":
                reason = summary_scope_reason(str(link.get("summary") or ""), target)
                if reason in {"wrong_service", "wrong_release"}:
                    seen.add(source_id)
                    link_rejections.append(
                        {
                            "source_id": source_id,
                            "jira_key": link.get("jira_key"),
                            "comment_id": None,
                            "reason": reason,
                            "detail": str(link.get("summary") or ""),
                        }
                    )
                    continue
            if parent_depth + 1 > MAX_DEPTH:
                continue
            queued.add(source_id)
            queue.append((link, parent_depth + 1))

    tools.get_issue(requirement_id, requirement_id, budget)
    links = tools.get_links(requirement_id, requirement_id, budget)
    if links.get("error"):
        incomplete = True
    else:
        note_links(links, 0)

    while queue and len(bundles) < MAX_ISSUES:
        if budget.remaining <= 0:
            incomplete = True
            break
        link, depth = queue.popleft()
        source_id = str(link["source_id"])
        queued.discard(source_id)
        if source_id in seen:
            continue
        seen.add(source_id)
        evidence = tools.get_evidence(source_id, requirement_id, budget)
        if evidence.get("error") == "tool_budget_exhausted":
            incomplete = True
            break
        if not evidence.get("error"):
            bundles.append(evidence)
        if depth >= MAX_DEPTH or budget.remaining <= 0:
            continue
        child = tools.get_links(source_id, requirement_id, budget)
        if child.get("error") == "tool_budget_exhausted":
            incomplete = True
            break
        if not child.get("error"):
            note_links(child, depth)

    if queue:
        incomplete = True
    decision = adjudicate(requirement, target, bundles, link_rejections, incomplete)
    errors = verify(decision, target, bundles)
    if errors:
        decision["decision"] = "INSUFFICIENT_EVIDENCE"
        decision["verifier_errors"] = errors
        decision["explanation"] = (
            str(decision["explanation"])
            + "\nVerifier rejected the decision: "
            + "; ".join(errors)
        )
    return decision


def _safe_llm(
    tools: Toolset,
    requirement: dict[str, object],
    target: Target,
    manifest: dict[str, object],
    llm: object,
) -> dict[str, object]:
    from tyn_release.llm import investigate_with_model

    try:
        return investigate_with_model(tools, requirement, target, str(manifest.get("policy") or ""), llm)
    except Exception as exc:
        decision = adjudicate(requirement, target, [], incomplete=True)
        decision["explanation"] = (
            "INSUFFICIENT_EVIDENCE because the model call failed. "
            + _public_error(exc)
        )
        decision["model_error"] = _public_error(exc)
        return decision


def _public_error(exc: Exception) -> str:
    text = str(exc).replace("\n", " ")
    if "Bearer " in text:
        text = text.split("Bearer ", 1)[0] + "Bearer [redacted]"
    return text[:500]


def _failed_report(
    project: object,
    mode: str,
    manifest: dict[str, object],
    listed: dict[str, object],
    started: float,
) -> dict[str, object]:
    return {
        "title": "Release readiness report",
        "backend": _backend_name(project),
        "judge": mode,
        "dataset_label": getattr(project, "dataset_label", ""),
        "target": None,
        "overall": "NEEDS_REVIEW",
        "requirements": [],
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "usage": {"judge": mode, "prompt_tokens": 0, "completion_tokens": 0, "tool_calls": 0},
        "notes": [
            "The manifest or requirement list could not be read.",
            str(manifest.get("error") or listed.get("error") or "unknown tool error"),
        ],
    }


def _backend_name(project: object) -> str:
    return str(getattr(project, "backend_name", "local"))


def _by_tool(trace: Trace) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in trace.events:
        name = str(event["tool"])
        counts[name] = counts.get(name, 0) + 1
    return counts


def _notes(mode: str, backend: str) -> list[str]:
    notes = [
        "Assessment read the imported project through tools. The dataset file was not the model context.",
        "Ticket status is ignored. Only scoped, authoritative recorded evidence can pass or fail a requirement.",
        "Comments that instruct the reviewer to change a decision are rejected and quoted.",
    ]
    if backend == "local":
        notes.append(
            "This run used the local imported project because Jira Cloud credentials were not configured. "
            "The same tools call Jira when JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN, and JIRA_PROJECT_KEY are set."
        )
    else:
        notes.append("Evidence was read from the Jira Cloud project.")
    if mode == "rules":
        notes.append(
            "The rules adjudicator selected the tool calls because OPENAI_API_KEY was not set. "
            "Set OPENAI_API_KEY to use the model judge on the same tools."
        )
    else:
        notes.append("The model selected evidence tools and proposed each requirement decision.")
    return notes


__all__ = [
    "ALLOWED_TOOLS",
    "assess_project",
    "resolve_judge",
    "rollup",
    "rules_investigate",
]
