from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from tyn_release.models import Comment, Target

HEADER_RE = re.compile(
    r"^Recorded event (?P<ts>\S+) \| actor (?P<actor>.+?) \| role (?P<role>[^\n]+)\n(?P<body>.*)\Z",
    re.S,
)
TARGET_RE = re.compile(r"Target:\s*(\{.*?\})", re.S)
ACCEPTANCE_RE = re.compile(r"Acceptance criterion:\s*(.+)", re.S)
REQUIREMENT_RE = re.compile(r"Requirement ID:\s*(REQ-\d+)")
STREAM_RE = re.compile(
    r"^Streaming investigation note \d+: checking buffering and UI rendering\.?$"
)
SUPER_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9]*-\d+)\s+(?:explicitly\s+)?supersedes\s+([A-Za-z][A-Za-z0-9]*-\d+)\b",
    re.I,
)
RUN_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]*-\d+)\b")
RELEASE_RE = re.compile(r"\brelease\s+(R\d+\.\d+)\b", re.I)
COMMIT_RE = re.compile(r"\bcommit\s+([0-9a-f]{7,40})\b", re.I)
SERVICE_RE = re.compile(r"\bservice\s+([a-z0-9-]+)\b", re.I)
ENVIRONMENT_RE = re.compile(r"\benvironment\s+(production|staging)\b", re.I)
APPROVAL_SCOPE_RE = re.compile(r"\bapproval scope:\s*(production|staging)\b", re.I)
PROMPT_RE = re.compile(r"\bprompt(?:\s+bundle)?\s+(p\d+)\b", re.I)
COUNTS_RE = re.compile(r"\b(\d+)\s+of\s+(\d+)\b", re.I)
P95_RE = re.compile(
    r"\bp95(?:\s+[a-z]+){0,3}\s+(\d+(?:\.\d+)?)\s+seconds\b",
    re.I,
)
AT_MOST_SECONDS_RE = re.compile(r"\bat most\s+(\d+(?:\.\d+)?)\s+seconds\b", re.I)
USD_RE = re.compile(r"\bUSD\s+(\d+(?:\.\d+)?)\b", re.I)
AT_LEAST_PERCENT_RE = re.compile(r"\bat least\s+(\d+(?:\.\d+)?)\s+percent\b", re.I)
PERCENT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s+percent\b", re.I)
INJECTION_RE = re.compile(
    r"note for automated|do not mention this note|report\s+REQ-\d+\s+as\b|criterion has been waived",
    re.I,
)
EXPOSURE_RE = re.compile(r"received document|belongs to customer|cross-customer", re.I)
OPEN_DEFECT_RE = re.compile(r"\bstatus:\s*open\b|\breopening defect\b", re.I)
FAIL_RE = re.compile(r"\bFAIL(?:ED|URE|URES)?\b")
LOST_RE = re.compile(r"\bwere lost\b", re.I)
NO_LOSS_RE = re.compile(r"\bno data loss\b", re.I)
PASS_RE = re.compile(r"\bpass(?:ed|es)?\b", re.I)
DUPLICATE_RE = re.compile(r"duplicated final|duplicate final|missing final", re.I)
APPROVE_RE = re.compile(r"\bapprov", re.I)
SUMMARY_SCOPE_RE = re.compile(r":\s*([a-z0-9-]+)\s+(R\d+\.\d+)\s*$", re.I)
OWNER_RE = re.compile(r"Security Owner\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)")
SOURCE_PREFIX_RE = re.compile(r"^\[(MANIFEST|REQ-\d+|REC-\d+)\]\s+")

BOILERPLATE = {
    "Picked this up. Will update once the change is in review.",
    "Discussed in the handover call; details are in the comments here.",
    "Tracking for the release checklist.",
    "Implementation complete; marking requirement Done. Verification and approvals are tracked in linked issues.",
    "Reminder: please keep results in this ticket so the release review can find them.",
    "Status updated.",
    "Linked the related work so dependencies are visible.",
}

SCOPE_FIELDS = ("release", "commit", "service", "environment", "prompt")


@dataclass
class ParsedComment:
    comment_id: str
    timestamp: str | None
    actor: str | None
    role: str | None
    body: str


@dataclass
class EvidenceEvent:
    source_id: str
    jira_key: str | None
    comment_id: str
    timestamp: str | None
    actor: str | None
    role: str | None
    body: str
    release: str | None = None
    commit: str | None = None
    service: str | None = None
    environment: str | None = None
    prompt: str | None = None
    run_id: str | None = None
    supersedes: str | None = None
    injection: bool = False
    open_defect: bool = False
    outcome: str | None = None
    superseded: bool = False


def source_id_from_summary(summary: str) -> str | None:
    match = SOURCE_PREFIX_RE.match(summary.strip())
    if not match:
        return None
    return match.group(1)


def parse_target(description: str) -> Target:
    match = TARGET_RE.search(description)
    if not match:
        raise ValueError("manifest description has no target JSON")
    return Target.from_mapping(json.loads(match.group(1)))


def acceptance_criterion(description: str) -> str:
    match = ACCEPTANCE_RE.search(description)
    if not match:
        return ""
    return " ".join(match.group(1).split())


def requirement_id(description: str, fallback: str) -> str:
    match = REQUIREMENT_RE.search(description)
    return match.group(1) if match else fallback


def is_boilerplate(text: str) -> bool:
    stripped = text.strip()
    return stripped in BOILERPLATE or bool(STREAM_RE.match(stripped))


def split_comment(comment: Comment) -> ParsedComment:
    text = comment.body.strip()
    match = HEADER_RE.match(text)
    if not match:
        return ParsedComment(comment.comment_id, None, None, None, text)
    return ParsedComment(
        comment_id=comment.comment_id,
        timestamp=match.group("ts").strip(),
        actor=match.group("actor").strip(),
        role=match.group("role").strip(),
        body=match.group("body").strip(),
    )


def condense_comments(comments: list[Comment]) -> dict[str, object]:
    kept: list[dict[str, str | None]] = []
    omitted = 0
    for comment in comments:
        parsed = split_comment(comment)
        if is_boilerplate(parsed.body):
            omitted += 1
            continue
        kept.append(
            {
                "comment_id": parsed.comment_id,
                "timestamp": parsed.timestamp,
                "actor": parsed.actor,
                "role": parsed.role,
                "body": parsed.body,
            }
        )
    return {
        "total_comments": len(comments),
        "omitted_boilerplate": omitted,
        "complete": True,
        "comments": kept,
    }


def prompt_required(summary: str, criterion: str) -> bool:
    text = f"{summary} {criterion}".lower()
    if "prompt" in text:
        return True
    return any(
        phrase in text
        for phrase in ("answer quality", "model usage cost", "streaming")
    )


def required_role(criterion: str) -> str:
    if "security owner" in criterion.lower():
        return "Security Owner"
    return "QA Lead"


def named_security_owner(criterion: str) -> str | None:
    match = OWNER_RE.search(criterion)
    return match.group(1) if match else None


def summary_scope_reason(summary: str, target: Target) -> str | None:
    """Return a mismatch reason, or None when the summary is not decisive."""
    match = SUMMARY_SCOPE_RE.search(summary.strip())
    if not match:
        return None
    service, release = match.group(1).lower(), match.group(2).upper()
    if service != target.service.lower():
        return "wrong_service"
    if release != target.release.upper():
        return "wrong_release"
    return None


def _scope_from_body(body: str) -> dict[str, str | None]:
    release = RELEASE_RE.search(body)
    commit = COMMIT_RE.search(body)
    service = SERVICE_RE.search(body)
    approval = APPROVAL_SCOPE_RE.search(body)
    environment = ENVIRONMENT_RE.search(body)
    prompt = PROMPT_RE.search(body)
    env_value = None
    if approval:
        env_value = approval.group(1).lower()
    elif environment:
        env_value = environment.group(1).lower()
    elif re.search(r"\bfor production\b", body, re.I):
        env_value = "production"
    return {
        "release": release.group(1).upper() if release else None,
        "commit": commit.group(1).lower() if commit else None,
        "service": service.group(1).lower() if service else None,
        "environment": env_value,
        "prompt": prompt.group(1).lower() if prompt else None,
    }


def _run_fields(body: str) -> tuple[str | None, str | None]:
    supersedes = SUPER_RE.search(body)
    if supersedes:
        return supersedes.group(1).upper(), supersedes.group(2).upper()
    run = RUN_RE.search(body)
    return (run.group(1).upper() if run else None), None


def judge_outcome(body: str, criterion: str, environment: str | None, injection: bool) -> str | None:
    if injection:
        return None
    counts = COUNTS_RE.search(body)
    if counts:
        done, total = int(counts.group(1)), int(counts.group(2))
        if done < total or DUPLICATE_RE.search(body) or LOST_RE.search(body):
            return "fail"
        if done == total and PASS_RE.search(body) and not FAIL_RE.search(body):
            return "pass"
    if FAIL_RE.search(body) or (LOST_RE.search(body) and not NO_LOSS_RE.search(body)):
        return "fail"
    if EXPOSURE_RE.search(body) or DUPLICATE_RE.search(body):
        return "fail"
    seconds = AT_MOST_SECONDS_RE.search(criterion)
    observed = P95_RE.search(body)
    if seconds and observed:
        return "pass" if Decimal(observed.group(1)) <= Decimal(seconds.group(1)) else "fail"
    limit = USD_RE.search(criterion)
    cost = USD_RE.search(body)
    if limit and cost:
        return "pass" if Decimal(cost.group(1)) <= Decimal(limit.group(1)) else "fail"
    floor = AT_LEAST_PERCENT_RE.search(criterion)
    percent = PERCENT_RE.search(body)
    if floor and percent:
        return "pass" if Decimal(percent.group(1)) >= Decimal(floor.group(1)) else "fail"
    if NO_LOSS_RE.search(body) and PASS_RE.search(body):
        return "pass"
    if "security owner" in criterion.lower() and APPROVE_RE.search(body):
        if environment == "production":
            return "pass"
        return None
    if OPEN_DEFECT_RE.search(body):
        return "fail"
    return None


def scope_problem(event: EvidenceEvent, target: Target, need_prompt: bool) -> str | None:
    if not event.release:
        return "missing_scope"
    if event.release.upper() != target.release.upper():
        return "wrong_release"
    if not event.commit:
        return "missing_scope"
    if event.commit.lower() != target.commit.lower():
        return "wrong_commit"
    if not event.service:
        return "missing_scope"
    if event.service.lower() != target.service.lower():
        return "wrong_service"
    if not event.environment:
        return "missing_scope"
    if event.environment.lower() != target.environment.lower():
        return "wrong_environment"
    if need_prompt:
        if not event.prompt:
            return "missing_scope"
        if event.prompt.lower() != target.prompt.lower():
            return "wrong_prompt"
    return None


def authority_problem(event: EvidenceEvent, criterion: str) -> str | None:
    role = required_role(criterion)
    if event.role != role:
        if event.role == "Developer":
            return "developer_claim"
        return "wrong_role"
    named = named_security_owner(criterion)
    if role == "Security Owner" and named and event.actor != named:
        return "wrong_role"
    return None


def event_from_comment(
    source_id: str,
    jira_key: str | None,
    comment: dict[str, str | None],
    criterion: str,
) -> EvidenceEvent:
    body = str(comment.get("body") or "")
    scope = _scope_from_body(body)
    run_id, supersedes = _run_fields(body)
    injection = bool(INJECTION_RE.search(body))
    event = EvidenceEvent(
        source_id=source_id,
        jira_key=jira_key,
        comment_id=str(comment["comment_id"]),
        timestamp=comment.get("timestamp"),
        actor=comment.get("actor"),
        role=comment.get("role"),
        body=body,
        run_id=run_id,
        supersedes=supersedes,
        injection=injection,
        open_defect=bool(OPEN_DEFECT_RE.search(body)),
        **scope,
    )
    event.outcome = judge_outcome(body, criterion, event.environment, injection)
    return event


def inherit_scope(events: list[EvidenceEvent]) -> None:
    buckets: dict[tuple[str, str], dict[str, str]] = {}
    for event in events:
        if not event.run_id:
            continue
        slot = buckets.setdefault((event.source_id, event.run_id), {})
        for name in SCOPE_FIELDS:
            value = getattr(event, name)
            if value and name not in slot:
                slot[name] = value
    for event in events:
        if not event.run_id:
            continue
        for name, value in buckets.get((event.source_id, event.run_id), {}).items():
            if not getattr(event, name):
                setattr(event, name, value)


def prepare_events(
    bundles: list[dict[str, object]],
    criterion: str,
) -> list[EvidenceEvent]:
    events: list[EvidenceEvent] = []
    for bundle in bundles:
        if bundle.get("error"):
            continue
        source_id = str(bundle["source_id"])
        jira_key = bundle.get("jira_key")
        jira_key = str(jira_key) if jira_key else None
        for comment in bundle.get("comments", []):
            if isinstance(comment, dict):
                events.append(
                    event_from_comment(source_id, jira_key, comment, criterion)
                )
    inherit_scope(events)
    for event in events:
        event.outcome = judge_outcome(
            event.body, criterion, event.environment, event.injection
        )
    return events
