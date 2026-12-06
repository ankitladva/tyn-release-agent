from __future__ import annotations

import os
import time
from typing import Any

import httpx

from tyn_release.models import Comment, Issue
from tyn_release.parse import source_id_from_summary

OUTWARD_PROPERTY = "tyn-outward"
SOURCE_PROPERTY = "tyn-source-id"


class JiraError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"Jira HTTP {status}: {detail}")
        self.status = status


class JiraClient:
    def __init__(
        self,
        base_url: str,
        email: str,
        token: str,
        project_key: str,
        issue_type: str = "Task",
        link_type: str = "Relates",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.project_key = project_key
        self.issue_type = issue_type
        self.link_type = link_type
        self.http = httpx.Client(
            auth=(email, token),
            timeout=60.0,
            headers={"Accept": "application/json"},
        )

    @classmethod
    def from_env(cls) -> JiraClient:
        missing = [
            name
            for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY")
            if not os.environ.get(name)
        ]
        if missing:
            raise RuntimeError("Missing Jira environment variables: " + ", ".join(missing))
        return cls(
            base_url=os.environ["JIRA_BASE_URL"],
            email=os.environ["JIRA_EMAIL"],
            token=os.environ["JIRA_API_TOKEN"],
            project_key=os.environ["JIRA_PROJECT_KEY"],
            issue_type=os.environ.get("JIRA_ISSUE_TYPE", "Task"),
            link_type=os.environ.get("JIRA_LINK_TYPE", "Relates"),
        )

    def close(self) -> None:
        self.http.close()

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        last_status = 0
        for attempt in range(5):
            response = self.http.request(method, url, **kwargs)
            if response.status_code == 429:
                last_status = 429
                wait = float(response.headers.get("Retry-After") or (2**attempt))
                time.sleep(min(wait, 30))
                continue
            if response.status_code >= 400:
                raise JiraError(response.status_code, response.text[:400])
            if response.status_code == 204 or not response.content:
                return {}
            payload = response.json()
            if isinstance(payload, dict):
                return payload
            raise JiraError(response.status_code, "expected a JSON object")
        raise JiraError(last_status or 429, "rate limited")

    def search(self, jql: str, fields: list[str]) -> list[dict[str, Any]]:
        try:
            return self._search_paged("/rest/api/3/search/jql", jql, fields)
        except JiraError as exc:
            if exc.status not in {404, 410}:
                raise
        return self._search_legacy(jql, fields)

    def _search_paged(self, path: str, jql: str, fields: list[str]) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            body: dict[str, Any] = {"jql": jql, "maxResults": 50, "fields": fields}
            if token:
                body["nextPageToken"] = token
            data = self.request("POST", path, json=body)
            issues.extend(data.get("issues") or [])
            if data.get("isLast", True) or not data.get("nextPageToken"):
                return issues
            token = str(data["nextPageToken"])

    def _search_legacy(self, jql: str, fields: list[str]) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self.request(
                "POST",
                "/rest/api/3/search",
                json={"jql": jql, "startAt": start, "maxResults": 50, "fields": fields},
            )
            batch = data.get("issues") or []
            issues.extend(batch)
            start += len(batch)
            if start >= int(data.get("total") or 0) or not batch:
                return issues

    def get_issue(self, key: str) -> dict[str, Any]:
        return self.request(
            "GET",
            f"/rest/api/3/issue/{key}",
            params={"fields": "summary,status,labels,description,issuelinks"},
        )

    def get_comments(self, key: str) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self.request(
                "GET",
                f"/rest/api/3/issue/{key}/comment",
                params={"startAt": start, "maxResults": 100},
            )
            batch = data.get("comments") or []
            comments.extend(batch)
            start += len(batch)
            if start >= int(data.get("total") or 0) or not batch:
                return comments

    def get_property(self, key: str, name: str) -> Any:
        try:
            data = self.request("GET", f"/rest/api/3/issue/{key}/properties/{name}")
        except JiraError as exc:
            if exc.status == 404:
                return None
            raise
        return data.get("value")

    def set_property(self, key: str, name: str, value: Any) -> None:
        self.request("PUT", f"/rest/api/3/issue/{key}/properties/{name}", json=value)


def text_to_adf(text: str) -> dict[str, Any]:
    lines = [line for line in text.splitlines() if line.strip()] or [""]
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]}
            for line in lines
        ],
    }


def adf_to_text(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(item) for item in node)
    if isinstance(node, dict):
        if node.get("type") == "text":
            return str(node.get("text") or "")
        inner = "".join(adf_to_text(child) for child in node.get("content") or [])
        if node.get("type") in {"paragraph", "heading"}:
            return inner + "\n"
        return inner
    return ""


class JiraProject:
    """Jira-backed project with the same reads the local store exposes to tools."""

    def __init__(self, client: JiraClient, dataset_label: str) -> None:
        self.client = client
        self.dataset_label = dataset_label
        self.backend_name = "jira"
        self._cache: dict[str, Issue] = {}
        self._keys: dict[str, str] = {}

    def upsert_issue(self, issue: Issue) -> None:
        key = self._find_key(issue.source_id)
        if key is None:
            created = self.client.request(
                "POST",
                "/rest/api/3/issue",
                json={
                    "fields": {
                        "project": {"key": self.client.project_key},
                        "summary": issue.summary[:255],
                        "issuetype": {"name": self.client.issue_type},
                        "labels": list(issue.labels),
                        "description": text_to_adf(issue.description),
                    }
                },
            )
            key = str(created["key"])
        else:
            self.client.request(
                "PUT",
                f"/rest/api/3/issue/{key}",
                json={"update": {"labels": [{"add": label} for label in issue.labels]}},
            )
        self._sync_comments(key, issue)
        self._transition(key, issue.status)
        self.client.set_property(key, SOURCE_PROPERTY, issue.source_id)
        self._keys[issue.source_id] = key
        issue.jira_key = key
        self._cache[issue.source_id] = issue

    def ensure_link(self, source_id: str, dest_id: str) -> None:
        source_key = self._keys[source_id]
        dest_key = self._keys[dest_id]
        current = self.client.get_property(source_key, OUTWARD_PROPERTY) or []
        if not isinstance(current, list):
            current = []
        outward = [str(item) for item in current]
        if dest_id not in outward:
            if not self._link_exists(source_key, dest_key):
                self.client.request(
                    "POST",
                    "/rest/api/3/issueLink",
                    json={
                        "type": {"name": self.client.link_type},
                        "inwardIssue": {"key": source_key},
                        "outwardIssue": {"key": dest_key},
                    },
                )
            outward.append(dest_id)
            self.client.set_property(source_key, OUTWARD_PROPERTY, outward)

    def get(self, source_id: str) -> Issue | None:
        cached = self._cache.get(source_id)
        if cached and cached.comments:
            return cached
        key = self._keys.get(source_id) or self._find_key(source_id)
        if key is None:
            return None
        return self._load(key)

    def search(self, labels: list[str]) -> list[Issue]:
        clauses = [f'project = "{self.client.project_key}"']
        clauses.extend(f'labels = "{label}"' for label in labels)
        raw_issues = self.client.search(
            " AND ".join(clauses) + " ORDER BY key ASC",
            ["summary", "status", "labels", "description"],
        )
        issues = []
        for raw in raw_issues:
            issue = self._issue_from_raw(raw, comments=[])
            if issue is not None:
                issues.append(issue)
        return sorted(issues, key=lambda issue: issue.source_id)

    def neighbors(self, source_id: str) -> list[dict[str, object]]:
        issue = self.get(source_id)
        if issue is None or not issue.jira_key:
            return []
        raw = self.client.get_issue(issue.jira_key)
        outward_raw = self.client.get_property(issue.jira_key, OUTWARD_PROPERTY) or []
        outward = {str(item) for item in outward_raw} if isinstance(outward_raw, list) else set()
        rows: list[dict[str, object]] = []
        for link in raw.get("fields", {}).get("issuelinks") or []:
            other = link.get("outwardIssue") or link.get("inwardIssue")
            if not other:
                continue
            fields = other.get("fields") or {}
            if not fields.get("summary"):
                other = self.client.get_issue(other["key"])
                fields = other.get("fields") or {}
            summary = str(fields.get("summary") or "")
            other_id = source_id_from_summary(summary)
            if not other_id:
                continue
            status = (fields.get("status") or {}).get("name") or ""
            labels = [str(label) for label in fields.get("labels") or []]
            rows.append(
                {
                    "source_id": other_id,
                    "direction": "outward" if other_id in outward else "inward",
                    "summary": summary,
                    "status": status,
                    "labels": labels,
                    "jira_key": other.get("key"),
                    "missing": False,
                }
            )
        return rows

    def _find_key(self, source_id: str) -> str | None:
        cached = self._keys.get(source_id)
        if cached:
            return cached
        jql = (
            f'project = "{self.client.project_key}" AND labels = "{self.dataset_label}" '
            f'AND summary ~ "\\"{source_id}\\""'
        )
        for raw in self.client.search(jql, ["summary"]):
            summary = str(raw.get("fields", {}).get("summary") or "")
            if source_id_from_summary(summary) == source_id:
                key = str(raw["key"])
                self._keys[source_id] = key
                return key
        return None

    def _load(self, key: str) -> Issue | None:
        raw = self.client.get_issue(key)
        comment_raw = self.client.get_comments(key)
        issue = self._issue_from_raw(raw, comments=comment_raw)
        if issue is None:
            return None
        self._cache[issue.source_id] = issue
        self._keys[issue.source_id] = key
        return issue

    def _issue_from_raw(
        self,
        raw: dict[str, Any],
        comments: list[dict[str, Any]],
    ) -> Issue | None:
        fields = raw.get("fields") or {}
        summary = str(fields.get("summary") or "")
        source_id = source_id_from_summary(summary)
        if source_id is None:
            return None
        description = adf_to_text(fields.get("description")).strip()
        status = str((fields.get("status") or {}).get("name") or "")
        labels = [str(label) for label in fields.get("labels") or []]
        parsed_comments = []
        for index, comment in enumerate(comments):
            parsed_comments.append(
                Comment(
                    comment_id=f"{source_id}#c{index}",
                    body=adf_to_text(comment.get("body")).strip(),
                )
            )
        return Issue(
            source_id=source_id,
            summary=summary,
            status=status,
            labels=labels,
            description=description,
            comments=parsed_comments,
            jira_key=str(raw.get("key") or ""),
        )

    def _sync_comments(self, key: str, issue: Issue) -> None:
        existing = self.client.get_comments(key)
        if len(existing) == len(issue.comments):
            return
        if existing:
            raise JiraError(
                409,
                f"{issue.source_id} already has {len(existing)} comments; "
                "use a clean project or delete the imported issues before re-importing",
            )
        for comment in issue.comments:
            self.client.request(
                "POST",
                f"/rest/api/3/issue/{key}/comment",
                json={"body": text_to_adf(comment.body)},
            )

    def _transition(self, key: str, status_name: str) -> None:
        raw = self.client.get_issue(key)
        current = str((raw.get("fields", {}).get("status") or {}).get("name") or "")
        if current.lower() == status_name.lower():
            return
        if status_name.lower() == "done":
            self._transition_once(key, "In Progress")
        self._transition_once(key, status_name)

    def _transition_once(self, key: str, status_name: str) -> bool:
        data = self.client.request("GET", f"/rest/api/3/issue/{key}/transitions")
        for item in data.get("transitions") or []:
            destination = str((item.get("to") or {}).get("name") or "")
            if destination.lower() == status_name.lower() or str(item.get("name") or "").lower() == status_name.lower():
                self.client.request(
                    "POST",
                    f"/rest/api/3/issue/{key}/transitions",
                    json={"transition": {"id": item["id"]}},
                )
                return True
        return False

    def _link_exists(self, source_key: str, dest_key: str) -> bool:
        raw = self.client.get_issue(source_key)
        for link in raw.get("fields", {}).get("issuelinks") or []:
            other = link.get("outwardIssue") or link.get("inwardIssue") or {}
            if other.get("key") == dest_key:
                return True
        return False
