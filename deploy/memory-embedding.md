# Private CPU semantic memory

The approved local model is the Apache-2.0 MiniLM-L6-v2 ONNX sentence encoder:
`Qdrant/all-MiniLM-L6-v2-onnx`, immutable revision
`5f1b8cd78bc4fb444dd171e59b18f3a3af89a079`. FastEmbed 0.7.3 runs
the model on CPU, producing normalized 384-dimensional vectors. It is
English-oriented. Qwen's inference provider and residency are unchanged.

The service is shared by the two private profiles but stateless: it receives
a bounded batch and returns only the corresponding embeddings. No note or episodic user excerpt text, vectors, prompts, or account information are logged or stored by the embedding service. The profile-specific application databases retain their
own vector indexes. Native networking restrictions prevent the serving
process from opening any new socket; it accepts connections on its single
loopback listener. Never proxy this port through a reverse proxy.

## Operator preflight and model provisioning

Use an approved, verified release and Python 3.12 on Linux x86_64 with
`libseccomp.so.2` (Debian/Ubuntu package `libseccomp2`). Make sure port
18181 is free, the release's virtual environment is installed, and that the
host has sufficient time, disk and memory for pip and the ~91 MB model.
Use the existing release procedure and root-owned release path. Run these
commands only after installation approval, in the release directory:

```sh
.venv/bin/python -m pip install -r requirements-engine-v2.txt -r requirements-embedding.txt
install -d -m 0755 -o root -g root /opt/crew-ai/embedding-models
.venv/bin/python -m deploy.memory_embedding \
  --model-dir /opt/crew-ai/embedding-models/minilm-l6-v2-5f1b8cd --prepare
.venv/bin/python -m deploy.memory_embedding \
  --model-dir /opt/crew-ai/embedding-models/minilm-l6-v2-5f1b8cd --check
```

The preparation command downloads only the exact pinned public model files.
Each file's size and SHA-256 digest are checked against the repository
manifest in code. The existing directory is never overwritten automatically.
If the VPS cannot reach public PyPI or Hugging Face/CDN, prepare a reviewed
wheelhouse and model directory on an approved connected machine, transfer
both privately, then install using `pip install --no-index --find-links
/path/to/wheelhouse -r requirements-engine-v2.txt -r requirements-embedding.txt`
and run `--check`. Model files must be readable by the service but not writable
by either profile or the embedding user. No automatic download, arbitrary
remote code, or inference fallback to an external embedding API occurs.

For a staged test, start the exact verified revision from its directory:

```sh
.venv/bin/python -m deploy.memory_embedding \
  --model-dir /opt/crew-ai/embedding-models/minilm-l6-v2-5f1b8cd \
  --port 18181 --threads 2
```

In a separate terminal, confirm:

```sh
curl --noproxy '*' --fail http://127.0.0.1:18181/health
```

The health response must report status `ready`, model
`crew-minilm-l6-v2-5f1b8cd-v1`, revision above, CPU, and 384 dimensions.
Readiness includes a real paraphrase-versus-unrelated synthetic embedding
probe. Only one batch is processed at a time, with up to 49 inputs, each
at most 3200 UTF-8 bytes. Inference uses small batches and two CPU threads.

## Enable in the two profiles

Stop the staged test process before installing the reviewed systemd unit:

```sh
install -m 0644 -o root -g root deploy/crew-ai-memory-embedding.service.example \
  /etc/systemd/system/crew-ai-memory-embedding.service
systemctl daemon-reload
systemctl start crew-ai-memory-embedding.service
curl --noproxy '*' --fail http://127.0.0.1:18181/health
```

The two-profile launcher automatically pins these non-secret settings;
there is no need to add them to individual environment files. Standalone
single-profile development runs can set the same values explicitly:

```ini
CREW_MEMORY_EMBED_URL=http://127.0.0.1:18181
CREW_MEMORY_EMBED_MODEL=crew-minilm-l6-v2-5f1b8cd-v1
```

Restart the idle profiles individually. Check each one's memory retrieval
metadata reports semantic recall, with the expected model and indexing
progress, and verify a paraphrase in a new chat recalls the appropriate
approved note but not the other profile's note. The first query may index
existing notes and eligible historical user exchanges in bounded batches. The existing idle memory-maintenance worker also incrementally indexes eligible completed exchanges. See [semantic memory retrieval](../docs/semantic-memory.md) for per-mode eligibility, privacy, and partial-coverage behavior.
Enable the service at boot only after acceptance.

If the endpoint is missing or unhealthy, response evidence reports
semantic retrieval unavailable. Saved notes are not retrieved by a keyword
or alternative method; the available conversation history remains intact.
This is not a semantic acceptance pass. To roll back the two-profile installation, use the
previous verified release and its matching unit/configuration according to
the release rollback procedure. A standalone development run may unset the
two embedding environment settings. Keep prior release and model files
until verification completes; do not delete unrelated profile data.
