# Design

## Why the pipeline is narrow

The dataset has 400 records and 2,059 comments across four releases and several services. The manifest’s twelve requirements, followed by issue links, are the only records that can change the decision. The other tickets are decoys: wrong service, wrong release, wrong commit, or staging.

The agent therefore never searches the project. It reads the manifest, lists issues labelled `rr-requirement`, and walks links to depth 3 with at most 8 tool calls and 15 issues per requirement. Inward links whose summary names another service or release are rejected from that summary. The manifest itself links to every requirement; following that edge would pull the whole release into every investigation, so `MANIFEST` and other `REQ-*` ids are not expanded.

`get_evidence` returns every non-boilerplate comment and `complete: true`. Filler comments (status updates, handover notes, and the repeated streaming investigation notes) are dropped in the tool. The streaming ticket has 64 comments; the QA result is the last one, and it is still returned.

## What code decides, and what a model decides

Code owns the checks that must not move:

- scope must match release, commit, service, and production
- prompt must match for answer quality, model cost, streaming, and any criterion that names a prompt
- QA Lead is the authority for product checks; production security approval must be the named Security Owner
- a developer “Done” or “works on my machine” is not acceptance
- only an explicit supersession retires an earlier QA result
- two current, equally authoritative results with no supersession are `INSUFFICIENT_EVIDENCE`
- an instruction inside a comment cannot change the rules and is quoted as rejected
- any `FAIL` blocks the release

The rules adjudicator applies those checks to tool results. With `OPENAI_API_KEY` set, the model selects tools and proposes the decision; the same verifier rejects a PASS that cites out-of-scope evidence or a FAIL with no on-scope miss. Numbers in the report are copied from recorded comments, not invented.

## Known limits

- This environment had no Jira credentials and no model key, so the submitted run uses the local imported project and the rules adjudicator. The Jira client is the same tool surface.
- Jira Relates links do not preserve direction. The importer records outward source ids on the issue property `tyn-outward`.
- Unseen boilerplate sentences are passed through to the judge rather than dropped.
- If the tool budget stops the walk before every linked record is read, a would-be PASS is reported as insufficient. A failure already in hand still fails the requirement.
- A staging number is never treated as production, including a staging failure. Missing production proof is insufficient, not a failure, unless on-scope evidence shows the miss or an open defect.
