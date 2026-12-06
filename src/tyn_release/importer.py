from __future__ import annotations

import json
from pathlib import Path

from tyn_release.models import Comment, Issue
from tyn_release.store import LocalProject


def load_dataset(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def build_project(dataset: dict[str, object]) -> LocalProject:
    label = str(dataset["dataset_label"])
    project = LocalProject(label)
    records = dataset["records"]
    if not isinstance(records, list):
        raise ValueError("dataset records must be a list")
    for record in records:
        if not isinstance(record, dict):
            continue
        project.upsert_issue(_issue_from_record(record, label))
    for record in records:
        if not isinstance(record, dict):
            continue
        source_id = str(record["source_id"])
        for dest in record.get("links", []):
            project.ensure_link(source_id, str(dest))
    return project


def import_dataset(dataset_path: Path, project_path: Path) -> dict[str, object]:
    project = build_project(load_dataset(dataset_path))
    project.save(project_path)
    comment_count = sum(len(issue.comments) for issue in project.issues.values())
    return {
        "dataset_label": project.dataset_label,
        "issues": len(project.issues),
        "comments": comment_count,
        "project": str(project_path),
    }


def _issue_from_record(record: dict[str, object], label: str) -> Issue:
    source_id = str(record["source_id"])
    kind = str(record["kind"])
    labels = [label]
    if kind == "requirement":
        labels.append("rr-requirement")
    elif kind == "manifest":
        labels.append("rr-manifest")
    comments_raw = record.get("comments", [])
    comments: list[Comment] = []
    if isinstance(comments_raw, list):
        for index, body in enumerate(comments_raw):
            comments.append(Comment(comment_id=f"{source_id}#c{index}", body=str(body)))
    links_raw = record.get("links", [])
    links = [str(item) for item in links_raw] if isinstance(links_raw, list) else []
    return Issue(
        source_id=source_id,
        summary=f"[{source_id}] {record['summary']}",
        status=str(record["recorded_status"]),
        labels=labels,
        description=str(record["description"]),
        comments=comments,
        links=links,
        kind=kind,
    )
