# Semantic memory retrieval

Conversation recall uses local sentence embeddings, not keyword search.
The two private profiles pin the shared, offline CPU MiniLM service described
in [private CPU semantic memory](../deploy/memory-embedding.md).
Standalone development can configure a reviewed private local embedding
endpoint using `CREW_MEMORY_EMBED_MODEL` and `CREW_MEMORY_EMBED_URL`.

## Durable project notes

Recall searches approved, indexed notes only within the selected project.
It persists normalized vectors per note version, endpoint and embedding model;
up to 48 pending notes are indexed in a single request alongside the query,
sharing that batch cap with episodic indexing below. Each input is clipped to
3,200 UTF-8 bytes. Cosine similarity determines relevance, including clearly
separated paraphrases with no exact word overlap. Standing preferences can
contribute bounded scoped context independently of query similarity. No keyword
supplement is included during partial backfill. The note inventory remains
available through the Memory panel.

## Episodic recall from other conversations

Automatic memory also searches a separate semantic index of user-authored
messages in completed exchanges in other chats in the same project. Questions,
hypothetical examples and one-off requests can be recalled without becoming user
facts or standing preferences. The model receives a bounded literal user
excerpt with original conversation, user-message and assistant-message IDs.
A paired historical assistant excerpt is included only when the source
conversation prefix has no recorded file/tool results, prior recalled memory,
or excluded user messages; it is explicitly unverified historical text, not
new evidence of facts, permission or execution. Only the user text contributes
to the episode embedding. Tool receipt text, selected file content and
assistant-authored text are never indexed. The current chat still uses its
ordinary dialogue/history policy.

The additive SQLite cache stores vectors, model/endpoint identifiers and
original message IDs, not another transcript. Vectors use the same private
embedding endpoint as notes. Each foreground recall shares a single request of
at most 49 inputs (query + up to 48 notes/exchanges, of which at most 16 are
missing episodes). Exact cosine ranking streams the indexed corpus and
returns at most three historical excerpts in the remaining shared memory
context budget after durable notes. Long source turns over 32 KiB and common
credential syntax or explicit non-retention language are excluded. Credential
detection is conservative and not exhaustive; do not paste credentials into
chat. User excerpts may be shortened and are explicitly marked as such.

The existing idle memory-maintenance worker also backfills up to eight
eligible episodes at a time, with five seconds between idle batches, after
queued automatic capture work. It does not acquire the generation lock,
does not run another language model, and cancels in-flight indexing when
interactive work takes priority (the private CPU service may still finish a
dispatched batch). Both recent saved exchanges and existing historical
transcripts are eligible; a large history takes time to index and a busy
gateway may make slower progress. Before the backfill completes, an
unindexed old turn is not searchable, and the response reports indexed/total
and incomplete coverage instead of a keyword fallback. Relevance is still
thresholded even with complete coverage: no promise of exhaustive or
perfect recall.

Explicit-only and off modes disable episodic recall and indexing. New turns
committed in those modes are marked ineligible, and historical turns with
recorded matching memory-mode evidence are excluded. For older transcripts
without such evidence, original per-turn mode is unknown; switching to
automatic permits their indexing. Source turns and dependencies of saved
durable notes remain governed by the note corpus rather than a parallel
raw-episode copy. Superseding, manually editing or forgetting a note suppresses
its original source turn(s) from future episodic recall. Clearing project
memory suppresses all existing source turns without deleting the original
chats; newly committed automatic-mode turns can subsequently be indexed.
Pre-migration forgotten-note sources cannot be reconstructed if the old
database no longer has their provenance. Deleting a message/conversation
cascades to its episode vectors and exclusions; changing an indexed source invalidates paused memory snapshots. Previously recorded responses and run evidence can retain historical copies of excerpts. Delete those chats separately if those copies must be removed. The profile-specific databases
and project membership rules remain the isolation boundary.

## Failure behavior and provenance

The gateway rechecks the project's memory revision, policy and episodic
source before using results, including after summary generation. Missing or
malfunctioning embeddings produce explicit semantic unavailability in response
evidence, with no retrieved saved notes or episodes and no fallback search.
Original retained conversation dialogue and source-grounded summaries are
separate context and continue to work. The UI displays separate durable-note
and episodic provenance and indexing progress. Memory mode off and insufficient
context budget are reported as disabled.

The serving process never downloads a model, opens a hosted connection, or
stores/logs embedding requests. Source-grounded capture, explicit corrections,
deletion, provenance and project isolation remain independent of semantic
retrieval. Capture's bounded existing-note inventory is reference data for
naming and source disambiguation, not a query-ranked search or a new extraction
source. Hypothetical source statements cannot be clipped into durable patient
facts, although an independently stated durable preference remains eligible.

## Shared answer grounding (v0.18.5)

Current durable notes retain original conversation/message provenance in the
assembled model context. Strong query-relevant current notes raise the semantic
score floor for competing historical exchanges; weaker unrelated exchanges do
not displace useful notes. A semantically relevant automatic note also admits
bounded, indexed current notes originating from the same user statement, including
derived corrections linked by their stored source dependencies. This one-hop
expansion keeps related facts together even when a paraphrase matches only
one property. Without a semantic anchor no group expands. No whole-conversation
or keyword fallback is used. Original transcripts excluded by retention policy
remain excluded.

The final model prompt distinguishes scoped prior-chat recall from full
transcript access. A contradictory blanket denial of memory is reconciled with
the already retrieved data, without retrieving additional material.

For runs with actual external results (web, MCP, or GitHub), the selected local model independently
writes a source-grounded final answer before it is saved. The unverified draft
is deliberately excluded to prevent stale model claims from contaminating the
final synthesis. Recent dialogue is reference context, not current evidence.
MCP text and structured results are decoded into a readable evidence view; transport metadata and binary or link-only blocks do not become text evidence. Full original receipts remain available for inspection. The model selects exact source anchors first; the gateway validates citations,
source title/excerpt quotes (preserving original whitespace), version identifiers
and links against exactly the bounded current-run excerpts supplied to the synthesis model. At most one source-only repair
is permitted after an invalid structured synthesis; no external calls are
repeated. If evidence synthesis remains unavailable or inconsistent, the gateway
presents brief literal returned excerpts rather than the unverified draft.
This is a grounding boundary, not independent proof of every generated claim.

Connected search MCPs such as Exa can serve as the supported search route in Auto mode. Built-in SearXNG remains best-effort: an upstream block or empty result must be shown honestly, not filled with model knowledge.

### v0.18.6: completeness and read progress

Whenever a scoped recall snapshot contains durable notes or prior user exchanges,
the finalization step evaluates every labeled recall item against the current
request, not only when the draft incorrectly denies memory. A recall-only
answer is rendered from the selected original evidence, including identifying
context and current corrections; earlier user questions remain quotations, not
personal facts. Ordinary calculations and new work preserve the original
model response (including selected file contents and summarized earlier context),
adding directly requested recalled facts if missing. A blanket false denial
of supplied memory can instead trigger independent reconciliation.
Selection still depends on the model's relevance judgment; a complete label
inventory is not an independent guarantee that every judgment is correct.
If the structured review cannot be validated, the app states the limitation
rather than publishing the unchecked draft. The live semantic retrieval and
source isolation mechanisms are unchanged.

The engine reuses an identical reviewed MCP read's durable result within one
run (only with matching arguments, connection/schema and live grant). Failed
reads are not blindly repeated. Distinct reads and approval-gated operations
retain their own receipts. Two no-progress selection rounds or 32 total rounds
stop tool selection and synthesize the usable evidence, explicitly indicating
partial or failed external results. In particular, successful tool results are
not invalidated just because another reviewed read failed.

The live release gate requires two independent runs of the original corrected
Atlas cross-chat and Exa search/fetch prompts, including the independent
official-source versions and citations, before the existing browser, DeepWiki,
Microsoft Learn, scheduler/restart and account-isolation checks. No mock model
or mock MCP provider can satisfy this gate.

The live first-pass test confirmed real Qwen4 cross-chat memory and successful
Exa calls, but multi-source synthesis rejected a version not covered by its
model-selected quotes. The checker distinguishes an omitted quote from missing
source evidence: after validating version claims against their cited sources
and existing recency rules, it may append an exact literal version excerpt
from the already supplied cited source. Model-selected substantive feature
quotes, current source linkage and URL checks remain mandatory. Absent,
cross-cited, stale, URL-only and truncated version evidence is still rejected.
A failed version review records bounded version identifiers and matching source
labels, without logging generated prose or raw receipt content.

### Server-assigned evidence IDs

The actual Exa calls and semantic recall succeeded in the live gate, but
Qwen4's second synthesis sometimes failed because the model paraphrased a
requested verbatim quote. Production V2 synthesis no longer asks Qwen4 to
reproduce quotations or maintain a separate anchor list. It receives bounded
current-source passages labeled E1, E2, etc. Only those IDs may appear in its
structured answer. The server resolves the inline IDs to the existing
[M/W/G/F] visible source labels, copies the exact original passage text and
offsets, and checks the existing version, recency, citation, and URL rules.
Unknown IDs, malformed groups, raw source-label citations, missing evidence,
and unsupported version claims fail closed. Prior receipt validation remains
available for historical stored anchors. A receipt records selected IDs,
exact offsets, a bounded-packet manifest and SHA-256; the live gate
independently reconstructs that packet from the actual tool receipts. All
previous official-release, substantive-feature, actual call-count and
clickable-link assertions remain required.

This proves selected passage provenance, not the truth of every arbitrary
generated sentence. The model still chooses which passages support its
claims. Conversational recall and read authorization are unchanged.


### Simplified answer synthesis (v0.18.6 candidate)

The deployed flight comparison demonstrated four successful MCP calls and two
relevant past exchanges, yet the user received raw JSON after a citation
failure. The earlier evidence-ID candidate also rejected an otherwise useful
Exa answer when Qwen4 invented an ID inside a free-text string.

V2 now uses one source-only structured synthesis with short Markdown sections
and a separate array of source IDs constrained to the current packet by JSON
Schema. The server validates each section against its own selected source
records, renders its citation labels, and records exact receipt anchors and a
packet hash. It never asks the model to generate passage IDs or quotes.
Duplicate MCP structured/text JSON forms are collapsed for model presentation;
original durable receipts remain intact. Invalid versions and missing or
unknown source IDs are rejected per section. The model writes prose and
chooses source records only; the backend removes model-generated link
destinations and renders deduplicated public URLs from retained sections'
bounded source records. Links are limited to eight per cited record and
reconstructed during receipt verification; no new URLs are fetched. An
invalid model link no longer discards otherwise supported prose. Other
valid sections survive, with an explicit omission notice. If no section is
usable, one bounded source-only retry is allowed; then show a clear
limitation and leave raw results in the expandable source cards. This proves
source provenance and consistency checks, not independent semantic truth.

No memory retrieval, scheduling, connector authorization, or tool dispatch
policy is changed. Both consecutive Qwen4 release gates additionally compare
the actual non-stop prices and airline returned by FlightMapWorld for MCO-DEN
and TPA-DEN with their respective cited answer sections. Exa official-source
and multi-call tests, Chromium, cross-chat recall, task/restart, account
isolation, and all existing regressions remain mandatory.
