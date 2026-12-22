# V2 evidence sufficiency

## Problem

The v0.18.8 SearXNG stage returned real search excerpts and the adaptive
executor completed a chain of 35 actual tool requests, but the live research
gate stopped at the first valid, incomplete answer. The original finalizer
could verify source labels and version identifiers without verifying coverage
of requested information. A source receipt is not a completed task.

## Architecture

The production graph becomes `prepare -> model -> tools -> model -> assess`.
Assessment runs only for a final-draft turn with current external source
receipts. It reuses the existing structured synthesis call: Qwen identifies
request-specific requirements, synthesizes each supported section and reports
partial, missing or conflicting information. The backend validates each
section against the exact bounded source packet, derives final clickable
links from actual receipt URLs, associates accepted sections with requirements,
and keeps prior requirement names in subsequent reviews. Requirements are
not hardcoded by domain. No fixed number of sources, requirements, tool
execution rounds or reassessments is configured.

A validated incomplete result can return to the *same* native model node.
A context-accounted, ephemeral advisory prompt describes gaps without
inserting fake user/tool messages or accumulating policy messages. Only
currently authorized native search/GitHub reads and reviewed read-only MCP
tools may be exposed during follow-up. Mutation approvals, exact dispatch
checks and durable receipt replay are not bypassed. Local commands are not
automatically rerun on a coverage retry. No network URL or command is executed
from a coverage payload.

Each assessment is bound to a label-independent digest of distinct actual
source content/locations and successful local result metadata. A new
assessment grants one observable continuation for that distinct evidence
state; returning the same evidence may not earn another model review or
coverage retry. The existing native execution policy continues to bound
requests by context and meaningful execution progress. If tools, evidence,
model inference or context are unavailable, finalize the checked partial
answer with an explicit list of unanswered requirements or report that
supported synthesis was unavailable. No changed user input, invented query,
or fixed retry count is used.

Existing source sections and verification formats remain reconstructable;
coverage decisions and attempt history are additive evidence metadata.
Ordinary chat, memory-only and file-only conversations, and no-result
external honesty retain their existing paths. File context and local compute
results can accompany external research; no new public-page fetcher or
unreviewed MCP is introduced. Source availability and semantic entailment
are not guaranteed by the coverage schema; practical quality is verified by
actual model/provider gates.

## Validation

- Pure unit tests cover missing/partial/invalid requirements, stable prior
  requirements, dynamic requirement counts, exact receipts, same-evidence
  termination, context accounting and progress identity.
- Actual LangGraph tests cover routing to a reviewed read, no-evidence stop,
  read-only follow-up permissions and ephemeral prompt integrity.
- Actual Qwen4 fixture with one known and one withheld receipt exercises the
  real review, read selection, continuation, complete and unavailable
  evidence paths. Fixture dispatch is synthetic.
- Both existing live SearXNG research runs retain their independent official
  Python/PostgreSQL evidence/feature assertions, plus final coverage receipts.
  The adaptive tool traversal, real memory, FlightMapWorld, hosted MCP,
  Chromium, scheduling, and account isolation gates remain in effect.
