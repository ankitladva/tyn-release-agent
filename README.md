# Release evidence agent

A tool-using investigator for the Yellow Network release-evidence assessment. It imports fictional Jira records, then decides whether **atlas-assistant R2.4** (`b7a91f2`, prompt `p7`, production) meets twelve mandatory requirements.

`inputs/dataset.json` is only the import file. The assessment reads the imported project through five tools: `get_manifest`, `list_requirements`, `get_issue`, `get_links`, and `get_evidence`. There is no “search every ticket” tool and no web fetch. Ticket status is not proof.

## Setup

```bash
cd agent
uv sync
```

Python 3.10 or newer. Dependencies are pinned in `pyproject.toml` and `uv.lock`.

Copy `.env.example` if you are using Jira Cloud or a model API. Do not commit tokens.

## Run locally

This writes an imported project, then assesses it. The default judge is `auto`: a model if `OPENAI_API_KEY` is set, otherwise the rules adjudicator that calls the same tools.

```bash
uv run tyn-release run \
  --dataset ../inputs/dataset.json \
  --project data/imported_project.json \
  --output output
```

Outputs:

- `output/report.md` and `output/report.json` — one decision per requirement, with recorded actor, timestamp, and comment id
- `output/trace.jsonl` — every tool call and a digest of what came back
- `output/usage.json` — wall time, tool-call count, and token counts

Import and assess can be run separately:

```bash
uv run tyn-release import --dataset ../inputs/dataset.json --project data/imported_project.json
uv run tyn-release assess --project data/imported_project.json --output output --judge rules
```

A completed report exits 0 even when the release is `BLOCKED`. Exit 2 means import or assessment could not run.

## Jira Cloud

Set `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, and `JIRA_PROJECT_KEY`. Optional: `JIRA_ISSUE_TYPE` (default `Task`), `JIRA_LINK_TYPE` (default `Relates`).

```bash
uv run tyn-release run --backend jira --dataset ../inputs/dataset.json --output output
```

The importer is idempotent. Every issue is labelled `tyn-release-assessment-v2`. Requirements also get `rr-requirement`, and the manifest gets `rr-manifest`. The summary is prefixed with the source id (`[REQ-01]`, `[REC-5957]`, `[MANIFEST]`). Comment bodies are the recorded event lines, so the report cites the fictional actor rather than the importer account. Outward link direction is stored in the Jira issue property `tyn-outward` because the Relates link type is symmetric.

Re-import onto issues that already have a different comment count stops with an error. Delete those issues or use a clean project before importing again.

## Model judge

```bash
export OPENAI_API_KEY=...
# optional: OPENAI_BASE_URL, OPENAI_MODEL (default gpt-4.1-mini)
uv run tyn-release assess --project data/imported_project.json --output output --judge llm
```

The model chooses the tool calls. A code verifier checks that every citation was returned by a tool and that a PASS or FAIL is supported by on-scope evidence. One repair turn is allowed. If that still fails, the requirement stays `INSUFFICIENT_EVIDENCE` and the trace says why. The model does not pick the overall status. Code rolls up:

- any `FAIL` → `BLOCKED`
- else any non-pass → `NEEDS_REVIEW`
- else `READY`

## Tests

```bash
uv run python -m unittest discover -s tests -v
```

## Design

See [DESIGN.md](DESIGN.md). This implementation was written with AI assistance in Cursor. The assessment logic and tests are in this repository; the dataset was not pasted into a model prompt.
