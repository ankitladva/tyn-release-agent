from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Comment:
    comment_id: str
    body: str


@dataclass
class Issue:
    source_id: str
    summary: str
    status: str
    labels: list[str]
    description: str
    comments: list[Comment]
    links: list[str] = field(default_factory=list)
    jira_key: str | None = None
    kind: str = ""

    def has_labels(self, required: list[str]) -> bool:
        return all(label in self.labels for label in required)


@dataclass
class Target:
    release: str
    commit: str
    prompt: str
    environment: str
    service: str

    @classmethod
    def from_mapping(cls, raw: dict[str, str]) -> Target:
        return cls(
            release=str(raw["release"]),
            commit=str(raw["commit"]),
            prompt=str(raw["prompt"]),
            environment=str(raw["environment"]),
            service=str(raw["service"]),
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "release": self.release,
            "commit": self.commit,
            "prompt": self.prompt,
            "environment": self.environment,
            "service": self.service,
        }


@dataclass
class Budget:
    limit: int
    used: int = 0

    @property
    def remaining(self) -> int:
        return self.limit - self.used

    def allow(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True
