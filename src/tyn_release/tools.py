from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from tyn_release.models import Budget, Issue
from tyn_release.parse import (
    acceptance_criterion,
    condense_comments,
    parse_target,
    source_id_from_summary,
)
from tyn_release.store import LocalProject


class Trace:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    def add(
        self,
        requirement_id: str | None,
        tool: str,
        arguments: dict[str, object],
        result: dict[str, object],
    ) -> None:
        self.events.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "requirement_id": requirement_id,
                "tool": tool,
                "arguments": arguments,
                "result": result,
            }
        )


class ToolError(dict[str, object]):
    pass


class Toolset:
    """Label-scoped Jira tools. There is no search-all tool and no web fetch."""

    def __init__(self, project: LocalProject, trace: Trace) -> None:
        self.project = project
        self.trace = trace
        self.label = project.dataset_label

    def get_manifest(
        self,
        requirement_id: str | None = None,
        budget: Budget | None = None,
    ) -> dict[str, object]:
        def run() -> dict[str, object]:
            found = self.project.search([self.label, "rr-manifest"])
            if len(found) != 1:
                return {
                    "error": "manifest_not_found",
                    "count": len(found),
                    "complete": False,
                }
            issue = found[0]
            target = parse_target(issue.description)
            return {
                "source_id": issue.source_id,
                "jira_key": issue.jira_key,
                "summary": _title(issue.summary),
                "target": target.as_dict(),
                "policy": issue.description,
            }

        return self._call("get_manifest", requirement_id, {}, budget, run)

    def list_requirements(
        self,
        requirement_id: str | None = None,
        budget: Budget | None = None,
    ) -> dict[str, object]:
        def run() -> dict[str, object]:
            found = self.project.search([self.label, "rr-requirement"])
            rows = []
            for issue in found:
                rows.append(
                    {
                        "requirement_id": issue.source_id,
                        "jira_key": issue.jira_key,
                        "summary": _title(issue.summary),
                        "status": issue.status,
                        "acceptance_criterion": acceptance_criterion(issue.description),
                    }
                )
            return {"requirements": rows, "complete": True}

        return self._call("list_requirements", requirement_id, {}, budget, run)

    def get_issue(
        self,
        source_id: str,
        requirement_id: str | None = None,
        budget: Budget | None = None,
    ) -> dict[str, object]:
        def run() -> dict[str, object]:
            issue = self._scoped_issue(source_id)
            if isinstance(issue, dict):
                return issue
            neighbors = self._scoped_neighbors(source_id)
            return {
                "source_id": issue.source_id,
                "jira_key": issue.jira_key,
                "summary": _title(issue.summary),
                "status": issue.status,
                "labels": list(issue.labels),
                "description": issue.description,
                "links": [
                    {"source_id": row["source_id"], "direction": row["direction"]}
                    for row in neighbors
                ],
            }

        return self._call(
            "get_issue",
            requirement_id,
            {"source_id": source_id},
            budget,
            run,
        )

    def get_evidence(
        self,
        source_id: str,
        requirement_id: str | None = None,
        budget: Budget | None = None,
    ) -> dict[str, object]:
        def run() -> dict[str, object]:
            issue = self._scoped_issue(source_id)
            if isinstance(issue, dict):
                return issue
            condensed = condense_comments(issue.comments)
            return {
                "source_id": issue.source_id,
                "jira_key": issue.jira_key,
                "summary": _title(issue.summary),
                "status": issue.status,
                **condensed,
            }

        return self._call(
            "get_evidence",
            requirement_id,
            {"source_id": source_id},
            budget,
            run,
        )

    def get_links(
        self,
        source_id: str,
        requirement_id: str | None = None,
        budget: Budget | None = None,
    ) -> dict[str, object]:
        def run() -> dict[str, object]:
            issue = self._scoped_issue(source_id)
            if isinstance(issue, dict):
                return issue
            return {
                "source_id": issue.source_id,
                "jira_key": issue.jira_key,
                "links": self._scoped_neighbors(source_id),
                "complete": True,
            }

        return self._call(
            "get_links",
            requirement_id,
            {"source_id": source_id},
            budget,
            run,
        )

    def _scoped_issue(self, source_id: str) -> Issue | dict[str, object]:
        issue = self.project.get(source_id)
        if issue is None:
            return {
                "error": "not_found",
                "source_id": source_id,
                "complete": False,
            }
        if self.label not in issue.labels:
            return {
                "error": "out_of_scope",
                "source_id": source_id,
                "complete": False,
            }
        return issue

    def _scoped_neighbors(self, source_id: str) -> list[dict[str, object]]:
        rows = []
        for neighbor in self.project.neighbors(source_id):
            labels = neighbor.get("labels") or []
            if self.label not in labels:
                continue
            rows.append(
                {
                    "source_id": neighbor["source_id"],
                    "direction": neighbor["direction"],
                    "summary": _title(str(neighbor.get("summary") or "")),
                    "status": neighbor.get("status") or "",
                    "jira_key": neighbor.get("jira_key"),
                }
            )
        return rows

    def _call(
        self,
        name: str,
        requirement_id: str | None,
        arguments: dict[str, object],
        budget: Budget | None,
        function: Callable[[], dict[str, object]],
    ) -> dict[str, object]:
        if budget is not None and not budget.allow():
            result = {"error": "tool_budget_exhausted", "complete": False}
            self.trace.add(requirement_id, name, arguments, result)
            return result
        try:
            result = function()
        except Exception as exc:  # tool failures stay in the trace; they are not invented away
            result = {"error": "tool_failed", "detail": str(exc)[:500], "complete": False}
        self.trace.add(requirement_id, name, arguments, _digest(name, result))
        return result


def _title(summary: str) -> str:
    source_id = source_id_from_summary(summary)
    if not source_id:
        return summary
    return summary.split("]", 1)[-1].strip()


def _digest(name: str, result: dict[str, object]) -> dict[str, object]:
    if result.get("error"):
        return result
    if name == "get_evidence":
        comments = result.get("comments") or []
        digested = []
        if isinstance(comments, list):
            for comment in comments:
                if not isinstance(comment, dict):
                    continue
                body = str(comment.get("body") or "")
                digested.append(
                    {
                        "comment_id": comment.get("comment_id"),
                        "actor": comment.get("actor"),
                        "role": comment.get("role"),
                        "excerpt": body[:180],
                    }
                )
        return {
            "source_id": result.get("source_id"),
            "jira_key": result.get("jira_key"),
            "complete": result.get("complete"),
            "total_comments": result.get("total_comments"),
            "omitted_boilerplate": result.get("omitted_boilerplate"),
            "comments": digested,
        }
    if name == "get_manifest":
        policy = str(result.get("policy") or "")
        return {
            "source_id": result.get("source_id"),
            "target": result.get("target"),
            "policy_excerpt": policy[:1500],
        }
    if name == "get_links":
        links = result.get("links") or []
        brief = []
        if isinstance(links, list):
            for link in links:
                if isinstance(link, dict):
                    brief.append(
                        {
                            "source_id": link.get("source_id"),
                            "direction": link.get("direction"),
                            "summary": link.get("summary"),
                        }
                    )
        return {"source_id": result.get("source_id"), "links": brief}
    if name == "list_requirements":
        reqs = result.get("requirements") or []
        ids = []
        if isinstance(reqs, list):
            ids = [item.get("requirement_id") for item in reqs if isinstance(item, dict)]
        return {"requirement_ids": ids, "complete": True}
    if name == "get_issue":
        return {
            "source_id": result.get("source_id"),
            "jira_key": result.get("jira_key"),
            "status": result.get("status"),
            "summary": result.get("summary"),
            "links": result.get("links"),
        }
    return {"keys": sorted(result.keys())}
