from __future__ import annotations

import json
from pathlib import Path

from tyn_release.tools import Trace


def write_outputs(directory: Path, report: dict[str, object], trace: Trace) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(
        json.dumps(report, indent=2),
        encoding="utf-8",
    )
    (directory / "report.md").write_text(render_markdown(report), encoding="utf-8")
    lines = [json.dumps(event) for event in trace.events]
    (directory / "trace.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    usage = {
        "elapsed_seconds": report.get("elapsed_seconds"),
        "usage": report.get("usage"),
        "overall": report.get("overall"),
        "judge": report.get("judge"),
        "backend": report.get("backend"),
    }
    (directory / "usage.json").write_text(json.dumps(usage, indent=2), encoding="utf-8")


def render_markdown(report: dict[str, object]) -> str:
    target = report.get("target") or {}
    lines = [
        "# Release readiness report",
        "",
        f"**Overall: {report.get('overall')}**",
        "",
        f"Service `{_field(target, 'service')}` release `{_field(target, 'release')}` "
        f"commit `{_field(target, 'commit')}` prompt `{_field(target, 'prompt')}` "
        f"environment `{_field(target, 'environment')}`.",
        "",
        f"Dataset label `{report.get('dataset_label')}`. "
        f"Backend `{report.get('backend')}`. Judge `{report.get('judge')}`. "
        f"Elapsed {report.get('elapsed_seconds')}s.",
        "",
    ]
    failing = [
        str(item["requirement_id"])
        for item in report.get("requirements") or []
        if isinstance(item, dict) and item.get("decision") == "FAIL"
    ]
    if failing:
        lines.append("Blocking requirements: " + ", ".join(failing) + ".")
        lines.append("")
    usage = report.get("usage") or {}
    if isinstance(usage, dict):
        lines.append(
            "Tool calls: "
            f"{usage.get('tool_calls', 0)}. "
            f"Model tokens: prompt {usage.get('prompt_tokens', 0)}, "
            f"completion {usage.get('completion_tokens', 0)}."
        )
        lines.append("")
    for item in report.get("requirements") or []:
        if not isinstance(item, dict):
            continue
        lines.extend(_requirement_section(item))
    notes = report.get("notes") or []
    if isinstance(notes, list) and notes:
        lines.append("## Notes")
        lines.append("")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")
    return "\n".join(lines)


def _requirement_section(item: dict[str, object]) -> list[str]:
    lines = [
        f"## {item.get('requirement_id')} — {item.get('decision')}",
        "",
        str(item.get("summary") or ""),
        "",
        str(item.get("explanation") or ""),
        "",
    ]
    return lines


def _field(target: object, name: str) -> str:
    if isinstance(target, dict):
        return str(target.get(name) or "")
    return ""
