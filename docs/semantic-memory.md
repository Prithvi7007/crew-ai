# Semantic memory retrieval

CREW AI can optionally use a local Ollama embedding model to rerank saved project notes by meaning rather than just keyword overlap.

Set CREW_MEMORY_EMBED_MODEL in the gateway environment to an embedding-capable model already installed on the configured private Ollama server. The connector never downloads a model, calls a hosted service, or persists a vector cache. Without this setting, memory uses the existing lexical recall implementation. When enabled, retrieval considers a bounded pool of at most 24 notes from the selected project and clips embedding input to 3,200 UTF-8 bytes per text. It rechecks the project's memory revision before using the ranked notes and falls back to lexical retrieval if the model is unavailable.

Retrieval mode and fallback reason are recorded in response evidence. Embedding inference has not been benchmarked against the production desktop; enabling it can incur additional model load and inference latency. This feature does not index all historical conversations or repository contents, and it does not change source-grounded memory capture, correction, deletion, or project permissions.
