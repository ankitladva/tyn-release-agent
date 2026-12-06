from __future__ import annotations

import json
from pathlib import Path

from tyn_release.models import Comment, Issue


class LocalProject:
    """Imported-project store. Assessment reads this file, not dataset.json."""

    def __init__(self, dataset_label: str, issues: dict[str, Issue] | None = None) -> None:
        self.dataset_label = dataset_label
        self.backend_name = "local"
        self.issues: dict[str, Issue] = issues or {}

    def upsert_issue(self, issue: Issue) -> None:
        self.issues[issue.source_id] = issue

    def ensure_link(self, source_id: str, dest_id: str) -> None:
        issue = self.issues[source_id]
        if dest_id not in issue.links:
            issue.links.append(dest_id)

    def get(self, source_id: str) -> Issue | None:
        return self.issues.get(source_id)

    def search(self, labels: list[str]) -> list[Issue]:
        found = [issue for issue in self.issues.values() if issue.has_labels(labels)]
        return sorted(found, key=lambda issue: issue.source_id)

    def neighbors(self, source_id: str) -> list[dict[str, object]]:
        issue = self.issues.get(source_id)
        if issue is None:
            return []
        rows: list[dict[str, object]] = []
        for dest_id in issue.links:
            other = self.issues.get(dest_id)
            rows.append(_neighbor(dest_id, "outward", other))
        for other in self.issues.values():
            if source_id in other.links and other.source_id != source_id:
                rows.append(_neighbor(other.source_id, "inward", other))
        return rows

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "dataset_label": self.dataset_label,
            "issues": [_issue_to_dict(issue) for issue in self.issues.values()],
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> LocalProject:
        raw = json.loads(path.read_text(encoding="utf-8"))
        issues = {item["source_id"]: _issue_from_dict(item) for item in raw["issues"]}
        return cls(raw["dataset_label"], issues)


def _neighbor(source_id: str, direction: str, issue: Issue | None) -> dict[str, object]:
    if issue is None:
        return {
            "source_id": source_id,
            "direction": direction,
            "summary": "",
            "status": "",
            "labels": [],
            "jira_key": None,
            "missing": True,
        }
    return {
        "source_id": issue.source_id,
        "direction": direction,
        "summary": issue.summary,
        "status": issue.status,
        "labels": list(issue.labels),
        "jira_key": issue.jira_key,
        "missing": False,
    }


def _issue_to_dict(issue: Issue) -> dict[str, object]:
    return {
        "source_id": issue.source_id,
        "summary": issue.summary,
        "status": issue.status,
        "labels": list(issue.labels),
        "description": issue.description,
        "comments": [
            {"comment_id": comment.comment_id, "body": comment.body}
            for comment in issue.comments
        ],
        "links": list(issue.links),
        "jira_key": issue.jira_key,
        "kind": issue.kind,
    }


def _issue_from_dict(raw: dict[str, object]) -> Issue:
    comments = [
        Comment(comment_id=str(item["comment_id"]), body=str(item["body"]))
        for item in raw.get("comments", [])  # type: ignore[union-attr]
    ]
    links = [str(item) for item in raw.get("links", [])]  # type: ignore[union-attr]
    jira_key = raw.get("jira_key")
    return Issue(
        source_id=str(raw["source_id"]),
        summary=str(raw["summary"]),
        status=str(raw["status"]),
        labels=[str(label) for label in raw.get("labels", [])],  # type: ignore[union-attr]
        description=str(raw["description"]),
        comments=comments,
        links=links,
        jira_key=str(jira_key) if jira_key else None,
        kind=str(raw.get("kind") or ""),
    )
