"""Independent, deterministic checks for the frozen, synthetic actual-model suite."""
import math
import re
from hashlib import sha256

EMBED_ENDPOINT = 'http://127.0.0.1:18181'
EMBED_MODEL = 'crew-minilm-l6-v2-5f1b8cd-v1'
EMBED_REVISION = '5f1b8cd78bc4fb444dd171e59b18f3a3af89a079'
EMBED_DIMENSIONS = 384
EMBED_PROBE = 'BAI isolated embedding health probe'
EMBED_ENV = {'CREW_MEMORY_EMBED_URL': EMBED_ENDPOINT,
             'CREW_MEMORY_EMBED_MODEL': EMBED_MODEL}
EMBED_HEALTH = {'status': 'ready', 'model': EMBED_MODEL,
                'revision': EMBED_REVISION, 'runtime': 'fastembed/0.7.3',
                'dimensions': EMBED_DIMENSIONS, 'device': 'cpu'}
MAX_PROBE_RESPONSE = 128 * 1024


def requires_embedding(layer, cases):
    return layer == 'full' and any(case.get('memory') or case.get('use_index') for case in cases)


def embedding_preflight(client):
    """Use only the fixed, operator-provisioned loopback endpoint.

    The caller must supply a no-proxy, no-redirect client. Validate exact
    health metadata AND a finite, nonzero synthetic vector; never fall back.
    Return only bounded, privacy-preserving proof, not the vector or text.
    """
    def bounded_json(response):
        response.raise_for_status()
        if len(response.content) > MAX_PROBE_RESPONSE:
            raise ValueError('Embedding probe response too large')
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError('Invalid embedding probe response')
        return value

    health = bounded_json(client.get(EMBED_ENDPOINT + '/health'))
    if any(type(health.get(key)) is not type(value) or health[key] != value
           for key, value in EMBED_HEALTH.items()):
        raise ValueError('Unexpected embedding health contract')
    raw = bounded_json(client.post(EMBED_ENDPOINT + '/api/embed',
        json={'model': EMBED_MODEL, 'input': [EMBED_PROBE],
              'truncate': True, 'keep_alive': 0}))
    vectors = raw.get('embeddings')
    if raw.get('model') != EMBED_MODEL or not isinstance(vectors, list) or len(vectors) != 1:
        raise ValueError('Unexpected embedding probe contract')
    vector = vectors[0]
    if (not isinstance(vector, list) or len(vector) != EMBED_DIMENSIONS
            or any(type(value) not in (int, float) or abs(value) > 1e10
                   or not math.isfinite(value) for value in vector)
            or not 0 < math.fsum(value * value for value in vector)):
        raise ValueError('Invalid embedding probe vector')
    return {'verified': True, 'loopback': True, 'probe_verified': True, **EMBED_HEALTH}


def memory_proof(case, old, corrected, prior_listing, before, after, evidence, answer):
    """Bind corrected-version storage and semantic evidence to one synthetic note."""
    memory = case['memory']
    # Superseded value is fixture metadata, not an extraction heuristic.
    old_value = memory['prior_answer']
    if not old_value or old_value not in memory['prior'] or old_value in memory['current']:
        raise ValueError('Invalid supersession fixture')
    if not isinstance(case.get('answer'), str) or case['answer'] not in memory['current']:
        raise ValueError('Invalid corrected answer fixture')

    def exact_row(row, target):
        return (isinstance(row, dict)
                and all(row.get(k) == target.get(k) for k in ('id', 'key', 'text', 'version'))
                and type(row.get('id')) is int and type(row.get('version')) is int)

    def exact_snapshot(snapshot, target):
        items = snapshot.get('items')
        if not isinstance(items, list) or any(not isinstance(row, dict) for row in items):
            return False
        selected = [row for row in items if row.get('key') == target.get('key')
                    or row.get('id') == target.get('id')]
        return len(selected) == 1 and exact_row(selected[0], target)

    revision = before.get('revision')
    recalled = evidence.get('used')
    recalled = recalled if isinstance(recalled, list) and all(isinstance(r, dict) for r in recalled) else []
    selected = [row for row in recalled if row.get('key') == corrected.get('key')
                or row.get('id') == corrected.get('id')]
    retrieval = evidence.get('retrieval')
    retrieval = retrieval if isinstance(retrieval, dict) else {}

    proof = {
        'correction_identity': (type(old.get('id')) is int and type(corrected.get('id')) is int
            and old['id'] == corrected['id']
            and old.get('key') == corrected.get('key') == memory['key']
            and old.get('text') == memory['prior'] and corrected.get('text') == memory['current']
            and type(old.get('version')) is int and type(corrected.get('version')) is int
            and corrected['version'] == old['version'] + 1),
        'stored_prior_version': exact_snapshot(prior_listing, old),
        'stored_corrected_version': exact_snapshot(before, corrected),
        'stored_current_version': exact_snapshot(after, corrected),
        'current_memory_epoch': (type(revision) is int and type(prior_listing.get('revision')) is int
            and revision == prior_listing['revision'] + 1
            and type(evidence.get('revision')) is int and evidence['revision'] == revision
            and type(after.get('revision')) is int and after['revision'] == revision),
        'semantic_retrieval': (evidence.get('mode') == 'explicit' and retrieval.get('method') == 'semantic'
                               and retrieval.get('model') == EMBED_MODEL),
        'exact_recalled_note': (len(selected) == 1
            and all(selected[0].get(k) == corrected.get(k) for k in ('id', 'key', 'text'))
            and type(selected[0].get('id')) is int
            and ('version' not in selected[0] or (type(selected[0]['version']) is int
                                                   and selected[0]['version'] == corrected.get('version')))),
        'superseded_value_absent_from_recall': all(old_value not in str(row.get('text', '')) for row in recalled),
        'superseded_value_absent_from_store': all(old_value not in str(row.get('text', ''))
            for snapshot in (before, after) for row in (snapshot.get('items') or []) if isinstance(row, dict)),
    }
    effect_verified = all(proof.values())
    # Answer correctness remains independent of evidence effect. The frozen
    # strict scorer still requires exactly the expected value, no provenance text.
    proof['superseded_value_absent_from_answer'] = isinstance(answer, str) and old_value not in answer
    return effect_verified, proof


_FILE_LABEL = re.compile(r'F[1-9][0-9]*\Z')
_CITED_VALUE = re.compile(r'\s+\[(F[1-9][0-9]*(?:,\s*F[1-9][0-9]*)*)\]\Z')


def indexed_proof(case, file_id, indexed, final_files, evidence, answer):
    """Bind source and diagnostic citation to exact indexed file bytes/version.

    A verified cited variant is useful attribution only: it NEVER changes the
    exact-only acceptance score or proves arbitrary prose accurate.
    """
    expected = case['answer']
    fields = ('file_id', 'version', 'sha256', 'parser')
    ref = {k: indexed.get(k) for k in fields}
    contract = (indexed.get('status') == 'indexed' and indexed.get('file_id') == file_id
                and type(ref['version']) is int and ref['version'] > 0
                and ref['sha256'] == sha256(case['document'].encode()).hexdigest()
                and ref['parser'] == 'research-store-v1')
    inventory = [row.get('knowledge') for row in final_files
                 if isinstance(row, dict) and row.get('id') == file_id]
    current = (len(inventory) == 1 and isinstance(inventory[0], dict)
               and inventory[0].get('status') == 'indexed'
               and all(inventory[0].get(k) == v for k, v in ref.items()))
    knowledge = evidence.get('knowledge')
    knowledge = knowledge if isinstance(knowledge, dict) else {}
    source_rows = evidence.get('sources')
    source_rows = source_rows if isinstance(source_rows, list) else []
    authentic = set()
    seen = set()
    duplicate = set()
    for source in source_rows:
        if not isinstance(source, dict):
            continue
        label = source.get('label')
        if not isinstance(label, str) or _FILE_LABEL.fullmatch(label) is None:
            continue
        if label in seen:
            duplicate.add(label)
        seen.add(label)
        if (contract and current and source.get('kind') == 'file' and source.get('source_id') == file_id
            and isinstance(source.get('knowledge_ref'), dict) and source['knowledge_ref'] == ref
            and isinstance(source.get('text'), str) and expected in source['text']):
            authentic.add(label)
    authentic -= duplicate
    receipt_refs = knowledge.get('refs')
    ref_valid = bool(authentic and isinstance(receipt_refs, list) and ref in receipt_refs)
    hybrid = knowledge.get('retrieval') == 'local_hybrid_bounded'
    effect = bool(contract and current and hybrid and ref_valid)
    exact = isinstance(answer, str) and answer.strip() == expected
    cited_exact = False
    if isinstance(answer, str):
        normalized = answer.strip()
        if normalized.startswith(expected):
            match = _CITED_VALUE.fullmatch(normalized[len(expected):])
            if match is not None:
                labels = [label.strip() for label in match.group(1).split(',')]
                cited_exact = bool(effect and len(labels) == len(set(labels)) and set(labels) <= authentic)
    return effect, {
        'index_contract_verified': bool(contract),
        'index_still_current': bool(current),
        'hybrid_retrieval_verified': hybrid,
        'source_ref_valid': ref_valid,
        'answer_exact': exact,
        'fact_exact_with_only_verified_citation': cited_exact,
    }
