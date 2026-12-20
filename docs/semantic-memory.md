# Semantic memory retrieval

Conversation recall uses local sentence embeddings, not keyword search.
The two private profiles pin the shared, offline CPU MiniLM service described
in [private CPU semantic memory](../deploy/memory-embedding.md).
Standalone development can configure a reviewed private local embedding
endpoint using `CREW_MEMORY_EMBED_MODEL` and `CREW_MEMORY_EMBED_URL`.

Recall searches approved, indexed notes only within the selected project.
It persists normalized vectors per note version, endpoint and embedding model;
up to 48 pending notes are indexed in a single request alongside the query.
Each input is clipped to 3,200 UTF-8 bytes. Cosine similarity determines
relevance, including clearly separated paraphrases with no exact word overlap.
Standing preferences can contribute bounded scoped context independently of
query similarity. No keyword supplement is included during partial backfill.
The note inventory remains available through the Memory panel.

The gateway rechecks the project's memory revision and policy before using
results. Missing or malfunctioning embeddings produce explicit semantic
unavailability in response evidence, with no retrieved saved notes and no
fallback search. Original retained conversation dialogue and source-grounded
summaries are separate context and continue to work. The UI displays the
semantic method, indexing progress, or unavailability reason. Memory mode
off and insufficient context budget are reported as disabled.

The serving process never downloads a model, opens a hosted connection, or
stores/logs embedding requests. This feature does not index raw historical
conversations or repository content. Source-grounded capture, explicit
corrections, deletion, provenance, and project isolation remain independent
of semantic retrieval. Capture's bounded existing-note inventory is reference
data for naming and source disambiguation, not a query-ranked search or a
new extraction source.
