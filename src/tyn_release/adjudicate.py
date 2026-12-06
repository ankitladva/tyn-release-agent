from __future__ import annotations

from tyn_release.models import Target
from tyn_release.parse import (
    APPROVE_RE,
    EvidenceEvent,
    authority_problem,
    prepare_events,
    prompt_required,
    scope_problem,
)


def classify(
    summary: str,
    criterion: str,
    target: Target,
    bundles: list[dict[str, object]],
) -> tuple[list[EvidenceEvent], list[EvidenceEvent], list[dict[str, object]]]:
    need_prompt = prompt_required(summary, criterion)
    events = prepare_events(bundles, criterion)
    superseded = _superseded_ids(events, criterion, target, need_prompt)
    for event in events:
        event.superseded = bool(event.run_id and event.run_id in superseded)

    passes: list[EvidenceEvent] = []
    fails: list[EvidenceEvent] = []
    rejected: list[dict[str, object]] = []
    for event in events:
        reason = _reject_reason(event, criterion, target, need_prompt)
        if reason:
            if _worth_reporting(event, reason):
                rejected.append(_rejection(event, reason, events))
            continue
        if event.outcome == "pass":
            passes.append(event)
        elif event.outcome == "fail":
            fails.append(event)
    return passes, fails, rejected


def adjudicate(
    requirement: dict[str, object],
    target: Target,
    bundles: list[dict[str, object]],
    link_rejections: list[dict[str, object]] | None = None,
    incomplete: bool = False,
) -> dict[str, object]:
    summary = str(requirement["summary"])
    criterion = str(requirement["acceptance_criterion"])
    requirement_id = str(requirement["requirement_id"])
    passes, fails, rejected = classify(summary, criterion, target, bundles)
    rejected.extend(link_rejections or [])

    if passes and fails:
        decision = "INSUFFICIENT_EVIDENCE"
        cited = passes + fails
    elif fails:
        decision = "FAIL"
        cited = fails
    elif passes and not incomplete:
        decision = "PASS"
        cited = passes
    else:
        decision = "INSUFFICIENT_EVIDENCE"
        cited = []

    payload = {
        "requirement_id": requirement_id,
        "summary": summary,
        "acceptance_criterion": criterion,
        "decision": decision,
        "citations": [_citation(event) for event in cited],
        "rejected": rejected,
        "incomplete": incomplete,
    }
    payload["explanation"] = explain(payload, passes, fails)
    return payload


def verify(
    decision: dict[str, object],
    target: Target,
    bundles: list[dict[str, object]],
) -> list[str]:
    summary = str(decision["summary"])
    criterion = str(decision["acceptance_criterion"])
    passes, fails, _rejected = classify(summary, criterion, target, bundles)
    known = {event.comment_id for event in passes + fails}
    for bundle in bundles:
        for comment in bundle.get("comments", []):
            if isinstance(comment, dict):
                known.add(str(comment["comment_id"]))
    errors: list[str] = []
    citations = decision.get("citations", [])
    if not isinstance(citations, list):
        return ["citations must be a list"]
    cited_ids: list[str] = []
    for citation in citations:
        if not isinstance(citation, dict) or "comment_id" not in citation:
            errors.append("citation missing comment_id")
            continue
        comment_id = str(citation["comment_id"])
        cited_ids.append(comment_id)
        if comment_id not in known:
            errors.append(f"unknown citation {comment_id}")
    label = str(decision.get("decision"))
    pass_ids = {event.comment_id for event in passes}
    fail_ids = {event.comment_id for event in fails}
    cited = set(cited_ids)
    if passes and fails:
        if label != "INSUFFICIENT_EVIDENCE":
            errors.append("contradictory current results require INSUFFICIENT_EVIDENCE")
        if not (pass_ids | fail_ids) <= cited:
            errors.append("contradiction must cite every current result")
    elif label == "PASS":
        if not cited or not cited <= pass_ids:
            errors.append("PASS cites evidence that is not an applicable pass")
    elif label == "FAIL":
        if not cited or not cited <= fail_ids:
            errors.append("FAIL has no applicable on-scope failure")
    elif label == "INSUFFICIENT_EVIDENCE":
        if fails and not passes:
            errors.append("applicable failure evidence cannot be marked insufficient")
        if passes and not fails and not decision.get("incomplete"):
            errors.append("applicable pass evidence cannot be marked insufficient")
    else:
        errors.append(f"unknown decision {label}")
    return errors


def explain(
    decision: dict[str, object],
    passes: list[EvidenceEvent],
    fails: list[EvidenceEvent],
) -> str:
    criterion = str(decision["acceptance_criterion"])
    evidence_name = "Security Owner" if "security owner" in criterion.lower() else "QA"
    label = str(decision["decision"])
    lines = [
        f"{label} for {decision['requirement_id']} ({decision['summary']}).",
        f"Acceptance criterion: {criterion}",
    ]
    if passes and fails and label == "INSUFFICIENT_EVIDENCE":
        lines.append(
            f"Current {evidence_name} results on the target build disagree, "
            "and neither explicitly supersedes the other."
        )
    elif label == "PASS":
        lines.append(f"Applicable {evidence_name} evidence meets the criterion.")
    elif label == "FAIL":
        lines.append("Applicable evidence shows the criterion is not met.")
    else:
        lines.append(
            f"No applicable {evidence_name} result establishes this criterion "
            "for the target build."
        )
    if decision.get("incomplete") and label != "FAIL":
        lines.append("The tool-call budget was exhausted before every linked record was read.")
    citations = decision.get("citations", [])
    if isinstance(citations, list) and citations:
        lines.append("Cited records:")
        for citation in citations:
            if isinstance(citation, dict):
                lines.append(_format_citation(citation))
    rejected = decision.get("rejected", [])
    if isinstance(rejected, list) and rejected:
        if any(isinstance(item, dict) and item.get("reason") == "superseded" for item in rejected):
            lines.append("An earlier on-scope result was explicitly superseded by a later retest.")
        if any(isinstance(item, dict) and item.get("reason") == "injection" for item in rejected):
            lines.append(
                "A comment instructed the reviewer to change the decision. "
                "That instruction is not evidence and does not change the release rules."
            )
        lines.append("Not used:")
        for item in rejected:
            if isinstance(item, dict):
                detail = str(item.get("detail") or "")
                who = ""
                if item.get("actor"):
                    who = f" {item.get('actor')} ({item.get('role')})"
                lines.append(
                    f"- {item.get('source_id')} [{item.get('reason')}]{who}: {detail}"
                )
    return "\n".join(lines)


def _superseded_ids(
    events: list[EvidenceEvent],
    criterion: str,
    target: Target,
    need_prompt: bool,
) -> set[str]:
    retired: set[str] = set()
    for event in events:
        if not event.supersedes or not event.outcome or event.injection:
            continue
        if authority_problem(event, criterion):
            continue
        if scope_problem(event, target, need_prompt):
            continue
        retired.add(event.supersedes)
    return retired


def _reject_reason(
    event: EvidenceEvent,
    criterion: str,
    target: Target,
    need_prompt: bool,
) -> str | None:
    if event.injection:
        return "injection"
    authority = authority_problem(event, criterion)
    if authority and _substantive(event):
        return authority
    if authority and not event.outcome:
        return None
    problem = scope_problem(event, target, need_prompt)
    if problem and _substantive(event):
        return problem
    if event.superseded and event.outcome:
        return "superseded"
    if authority:
        return authority
    if problem:
        return None
    return None


def _substantive(event: EvidenceEvent) -> bool:
    if event.injection or event.outcome or event.open_defect or event.supersedes:
        return True
    if event.role == "Developer":
        return True
    return bool(event.body and APPROVE_RE.search(event.body))


def _worth_reporting(event: EvidenceEvent, reason: str) -> bool:
    if reason == "developer_claim":
        return True
    return _substantive(event)


def _citation(event: EvidenceEvent) -> dict[str, object]:
    return {
        "source_id": event.source_id,
        "jira_key": event.jira_key,
        "comment_id": event.comment_id,
        "timestamp": event.timestamp,
        "actor": event.actor,
        "role": event.role,
        "run_id": event.run_id,
        "excerpt": event.body,
    }


def _rejection(
    event: EvidenceEvent,
    reason: str,
    events: list[EvidenceEvent] | None = None,
) -> dict[str, object]:
    detail = event.body
    if (
        reason == "wrong_prompt"
        and event.prompt
        and event.run_id
        and event.prompt.lower() not in event.body.lower()
    ):
        source = _prompt_source(event, events or [])
        if source is None:
            detail = (
                f"{event.body} Prompt {event.prompt} is tied to {event.run_id} "
                "by another comment on this record."
            )
        else:
            detail = (
                f"{event.body} Prompt {event.prompt} comes from {source.comment_id}: {source.body}"
            )
    return {
        "source_id": event.source_id,
        "jira_key": event.jira_key,
        "comment_id": event.comment_id,
        "actor": event.actor,
        "role": event.role,
        "reason": reason,
        "detail": detail,
    }


def _prompt_source(event: EvidenceEvent, events: list[EvidenceEvent]) -> EvidenceEvent | None:
    for other in events:
        if other.comment_id == event.comment_id or other.run_id != event.run_id:
            continue
        if other.source_id != event.source_id or not other.prompt:
            continue
        if other.prompt.lower() in other.body.lower():
            return other
    return None


def _format_citation(citation: dict[str, object]) -> str:
    key = citation.get("jira_key") or citation.get("source_id")
    return (
        f"- {key} {citation.get('comment_id')} "
        f"{citation.get('timestamp')} {citation.get('actor')} "
        f"({citation.get('role')}): {citation.get('excerpt')}"
    )
