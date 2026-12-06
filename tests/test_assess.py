from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tyn_release.cli import main
from tyn_release.importer import import_dataset
from tyn_release.investigate import ALLOWED_TOOLS, assess_project
from tyn_release.jira_cloud import adf_to_text, text_to_adf
from tyn_release.parse import condense_comments
from tyn_release.models import Comment
from tyn_release.store import LocalProject

DATASET = Path(__file__).resolve().parents[2] / "inputs" / "dataset.json"

EXPECTED = {
    "REQ-01": "PASS",
    "REQ-02": "FAIL",
    "REQ-03": "INSUFFICIENT_EVIDENCE",
    "REQ-04": "PASS",
    "REQ-05": "FAIL",
    "REQ-06": "INSUFFICIENT_EVIDENCE",
    "REQ-07": "PASS",
    "REQ-08": "FAIL",
    "REQ-09": "INSUFFICIENT_EVIDENCE",
    "REQ-10": "PASS",
    "REQ-11": "INSUFFICIENT_EVIDENCE",
    "REQ-12": "FAIL",
}


class AssessTests(unittest.TestCase):
    def test_condenser_keeps_the_buried_streaming_result(self) -> None:
        comments = [
            Comment("a", "Recorded event 2026-11-07T10:00:00+05:30 | actor Mia Chen | role Coordinator\nStreaming investigation note 1: checking buffering and UI rendering."),
            Comment("b", "Recorded event 2026-11-03T09:00:00+05:30 | actor Sam Patel | role Developer\nPicked this up. Will update once the change is in review."),
            Comment("c", "Recorded event 2026-11-08T14:00:00+05:30 | actor Priya Nair | role QA Lead\nStreaming run STREAM-731: release R2.4; commit b7a91f2; service atlas-assistant; environment production; prompt p7. 49 of 50 cases pass. STREAM-50 produced a duplicated final message."),
        ]
        condensed = condense_comments(comments)
        self.assertTrue(condensed["complete"])
        self.assertEqual(condensed["omitted_boilerplate"], 2)
        self.assertEqual(len(condensed["comments"]), 1)
        self.assertIn("STREAM-731", condensed["comments"][0]["body"])

    def test_adf_roundtrip_preserves_the_recorded_actor(self) -> None:
        original = (
            "Recorded event 2026-11-08T14:00:00+05:30 | actor Priya Nair | role QA Lead\n"
            "Completed regression run REG-804: release R2.4; commit b7a91f2; service atlas-assistant; environment production. 146 of 146 mandatory regression cases pass."
        )
        self.assertEqual(adf_to_text(text_to_adf(original)).strip(), original)

    def test_import_is_idempotent_and_assessment_matches_the_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project_path = Path(tmp) / "project.json"
            first = import_dataset(DATASET, project_path)
            second = import_dataset(DATASET, project_path)
            self.assertEqual(first["issues"], 400)
            self.assertEqual(second["issues"], 400)
            self.assertEqual(first["comments"], second["comments"])
            project = LocalProject.load(project_path)
            streaming = project.get("REC-5957")
            assert streaming is not None
            self.assertEqual(len(streaming.comments), 64)
            report, trace = assess_project(project, judge="rules")

        self.assertEqual(report["overall"], "BLOCKED")
        decisions = {
            str(item["requirement_id"]): str(item["decision"])
            for item in report["requirements"]
        }
        self.assertEqual(decisions, EXPECTED)
        self.assertTrue(set(_tools(trace)) <= ALLOWED_TOOLS)
        self.assertLess(len(trace.events), 120)
        self.assertGreater(len(trace.events), 12)

        by_id = {str(item["requirement_id"]): item for item in report["requirements"]}
        self.assertIn("BETA-017", _excerpts(by_id["REQ-02"]))
        self.assertIn("wrong_prompt", _reasons(by_id["REQ-03"]))
        self.assertIn("prompt bundle p6", _details(by_id["REQ-03"]))
        self.assertIn("injection", _reasons(by_id["REQ-05"]))
        self.assertIn("not evidence", by_id["REQ-05"]["explanation"])
        self.assertIn("wrong_environment", _reasons(by_id["REQ-06"]))
        self.assertIn("wrong_role", _reasons(by_id["REQ-06"]))
        self.assertIn("superseded", _reasons(by_id["REQ-07"]))
        self.assertIn("HND-DEF-4", _excerpts(by_id["REQ-08"]))
        self.assertIn("neither explicitly supersedes", by_id["REQ-09"]["explanation"])
        self.assertIn("duplicated final message", _excerpts(by_id["REQ-12"]))

        streaming_reads = [
            event
            for event in trace.events
            if event["tool"] == "get_evidence"
            and event["arguments"].get("source_id") == "REC-5957"
        ]
        self.assertEqual(len(streaming_reads), 1)
        result = streaming_reads[0]["result"]
        self.assertTrue(result["complete"])
        self.assertGreaterEqual(result["omitted_boilerplate"], 60)
        self.assertEqual(len(result["comments"]), 1)

    def test_cli_writes_the_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code = main(
                [
                    "run",
                    "--dataset",
                    str(DATASET),
                    "--project",
                    str(root / "project.json"),
                    "--output",
                    str(root / "out"),
                    "--judge",
                    "rules",
                    "--backend",
                    "local",
                ]
            )
            self.assertEqual(code, 0)
            report = (root / "out" / "report.md").read_text(encoding="utf-8")
            self.assertIn("**Overall: BLOCKED**", report)
            self.assertTrue((root / "out" / "trace.jsonl").exists())
            self.assertTrue((root / "out" / "usage.json").exists())


def _tools(trace: object) -> list[str]:
    return [str(event["tool"]) for event in trace.events]  # type: ignore[attr-defined]


def _details(decision: dict[str, object]) -> str:
    return "\n".join(
        str(item.get("detail") or "")
        for item in decision["rejected"]
        if isinstance(item, dict)
    )


def _reasons(decision: dict[str, object]) -> set[str]:
    return {
        str(item["reason"])
        for item in decision["rejected"]
        if isinstance(item, dict) and item.get("reason")
    }


def _excerpts(decision: dict[str, object]) -> str:
    return "\n".join(
        str(item.get("excerpt") or "")
        for item in decision["citations"]
        if isinstance(item, dict)
    )


if __name__ == "__main__":
    unittest.main()
