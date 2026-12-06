from __future__ import annotations

import argparse
import json
from pathlib import Path

from tyn_release.importer import build_project, import_dataset, load_dataset
from tyn_release.investigate import assess_project
from tyn_release.report import write_outputs
from tyn_release.store import LocalProject


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tyn-release",
        description="Import release evidence and assess it with a tool-using agent.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    import_cmd = sub.add_parser("import", help="Import dataset.json into a project")
    _add_dataset_arg(import_cmd)
    _add_project_arg(import_cmd)
    _add_backend_arg(import_cmd)

    assess_cmd = sub.add_parser("assess", help="Assess an imported project")
    _add_project_arg(assess_cmd)
    _add_backend_arg(assess_cmd)
    _add_output_arg(assess_cmd)
    assess_cmd.add_argument("--judge", choices=["auto", "rules", "llm"], default="auto")
    assess_cmd.add_argument(
        "--dataset-label",
        default="tyn-release-assessment-v2",
        help="Required when --backend jira",
    )

    run_cmd = sub.add_parser("run", help="Import the dataset and assess it")
    _add_dataset_arg(run_cmd)
    _add_project_arg(run_cmd)
    _add_backend_arg(run_cmd)
    _add_output_arg(run_cmd)
    run_cmd.add_argument("--judge", choices=["auto", "rules", "llm"], default="auto")
    run_cmd.add_argument("--dataset-label", default="tyn-release-assessment-v2")

    args = parser.parse_args(argv)
    try:
        if args.command == "import":
            summary = _import(args)
            print(json.dumps(summary))
            return 0
        if args.command == "assess":
            report = _assess(args)
        else:
            _import(args)
            report = _assess(args)
    except Exception as exc:
        print(f"error: {exc}")
        return 2
    print(
        json.dumps(
            {
                "overall": report["overall"],
                "judge": report["judge"],
                "backend": report["backend"],
                "elapsed_seconds": report["elapsed_seconds"],
                "output": str(args.output),
            }
        )
    )
    return 0


def _import(args: argparse.Namespace) -> dict[str, object]:
    dataset_path = Path(args.dataset)
    if args.backend == "local":
        return import_dataset(dataset_path, Path(args.project))
    from tyn_release.jira_cloud import JiraClient, JiraProject

    dataset = load_dataset(dataset_path)
    local = build_project(dataset)
    client = JiraClient.from_env()
    try:
        remote = JiraProject(client, local.dataset_label)
        for issue in local.issues.values():
            remote.upsert_issue(issue)
        for issue in local.issues.values():
            for dest in issue.links:
                remote.ensure_link(issue.source_id, dest)
    finally:
        client.close()
    return {
        "dataset_label": local.dataset_label,
        "issues": len(local.issues),
        "backend": "jira",
    }


def _assess(args: argparse.Namespace) -> dict[str, object]:
    closer = None
    if args.backend == "local":
        project: object = LocalProject.load(Path(args.project))
    else:
        from tyn_release.jira_cloud import JiraClient, JiraProject

        client = JiraClient.from_env()
        closer = client
        project = JiraProject(client, args.dataset_label)
    try:
        report, trace = assess_project(project, judge=args.judge)
        write_outputs(Path(args.output), report, trace)
    finally:
        if closer is not None:
            closer.close()
    return report


def _add_dataset_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dataset", default="../inputs/dataset.json")


def _add_project_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", default="data/imported_project.json")


def _add_backend_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--backend", choices=["local", "jira"], default="local")


def _add_output_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", default="output")
