"""Bounded local embedding recall over user-approved project notes.

Operator-configured private embedding endpoint. Persist normalized vectors per note/version;
search indexed notes and, for automatic memory, a separate transcript episodic index. No model downloads.
"""
import asyncio
import math
import os
import sqlite3
import struct
from contextlib import closing

import httpx
import memory_store
import memory_episodes

MAX_CANDIDATES = 24  # legacy bounded candidate helper
BACKFILL_BATCH = 48
MAX_DIMENSIONS = 4096
MAX_TEXT_BYTES = 3200
MIN_SIMILARITY = 0.45
# MiniLM scores can be modest for a real paraphrase with no literal overlap.
# Admit one clearly separated top candidate, never a group of weak scores.
MIN_RELATIVE_SIMILARITY = 0.33
MIN_RELATIVE_MARGIN = 0.10
NOTE_INPUT_VERSION = "note-key-words-v2"


def model_name():
    return os.getenv('CREW_MEMORY_EMBED_MODEL', '').strip()


def clip(text):
    return text.encode('utf-8')[:MAX_TEXT_BYTES].decode('utf-8', 'ignore')


def note_input(row):
    # Underscore-separated storage keys are metadata, not a separate language.
    return row['key'].replace('_', ' ') + '\n' + row['text']


def candidates(c, project_id, _legacy_unused=()):
    """Compatibility helper for a bounded recent-note inventory, never search."""
    pid=memory_store.scope(c,project_id)
    return [dict(row) for row in c.execute(
        'SELECT * FROM project_memories WHERE project_id=? ORDER BY updated DESC,id DESC LIMIT ?',
        (pid,MAX_CANDIDATES)) if memory_store.recallable(dict(row),c)]


def unit(vector):
    if not isinstance(vector,list) or not 0<len(vector)<=MAX_DIMENSIONS:
        raise ValueError('Invalid embedding dimensions')
    if any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>1e10 for v in vector):
        raise ValueError('Invalid embedding values')
    norm=math.sqrt(sum(v*v for v in vector))
    if not math.isfinite(norm) or norm<=0:raise ValueError('Invalid embedding norm')
    return [v/norm for v in vector]


async def embeddings(ollama,model,texts):
    async with httpx.AsyncClient(timeout=httpx.Timeout(20,connect=5),trust_env=False,follow_redirects=False) as client:
        # Operator-selected private embedding endpoint. Never download models or forward notes elsewhere.
        response=await client.post(ollama+'/api/embed',json={'model':model,'input':[clip(t) for t in texts],'truncate':True,'keep_alive':0})
        response.raise_for_status()
        if len(response.content)>8*1024*1024:raise ValueError('Embedding response too large')
        raw=response.json().get('embeddings')
    if not isinstance(raw,list) or len(raw)!=len(texts):raise ValueError('Invalid embedding count')
    vectors=[unit(v) for v in raw]
    if any(len(v)!=len(vectors[0]) for v in vectors):raise ValueError('Inconsistent embedding dimensions')
    return vectors



def source_ids(row):
    """Original user-statement provenance of a current automatic note.

    No raw transcript is retrieved. Derived current values retain their source
    dependencies, so a correction stays linked to the other facts originally
    supplied together with it. Manual notes have no automatic source group.
    """
    if row.get('origin')!='automatic':return set()
    return {n for n in (row.get('source_message_id'),*row.get('_source_ids',()))
            if type(n) is int and n>0}

def choose(query_vector, rows, vectors, budget):
    """Semantic anchors and bounded source-linked current facts; no keyword search."""
    scores={r['id']:sum(a*b for a,b in zip(query_vector,v)) for r,v in zip(rows,vectors)}
    vector_by_id={r['id']:v for r,v in zip(rows,vectors)}
    best=max(scores.values(),default=0)
    threshold=max(MIN_SIMILARITY,best-.18)
    def priority(r):return (scores[r['id']],r.get('origin')=='manual',r['updated'],r['id'])
    ranked=sorted(rows,key=priority,reverse=True)
    strong=[r for r in ranked if scores[r['id']]>=threshold]
    if not strong and len(scores)>=2:
        ordered=sorted(scores, key=scores.get, reverse=True)
        if (scores[ordered[0]]>=MIN_RELATIVE_SIMILARITY
                and scores[ordered[0]]-scores[ordered[1]]>=MIN_RELATIVE_MARGIN):
            strong=[r for r in ranked if r['id']==ordered[0]]
    # A semantic hit may describe just one property of a larger fact set.
    # Expand only current, indexed sibling notes co-stated in an original user
    # message (including correction dependencies), never every note from a
    # conversation, unindexed notes, the raw old source, or lexical matches.
    # Expansion is one hop from semantic anchors, not transitive across topics.
    seed_sources=set().union(*(source_ids(r) for r in strong if r['kind']!='preference'))
    siblings=[r for r in ranked if r not in strong and source_ids(r)&seed_sources]
    # Explicit standing preferences are scoped project context, not query
    # matches. Never append low-confidence facts merely because words match.
    preferences=[r for r in sorted(ranked,key=lambda r:(r.get('origin')=='manual',r['updated'],r['id']),reverse=True)
                 if r['kind']=='preference' and r not in strong][:memory_store.MAX_GLOBAL_PREFERENCES]
    def duplicate(a,b):
        if memory_store.canonical(a['text'])==memory_store.canonical(b['text']):return True
        # Same-kind, extremely close representations of the same topic.
        # No query token overlap or keyword-score check participates.
        return (a['kind']==b['kind'] and
                sum(x*y for x,y in zip(vector_by_id[a['id']],vector_by_id[b['id']]))>=.98)
    # Deduplicate the recalled context, not the underlying stored notes.
    # Prefer explicit corrections; otherwise keep the newest near duplicate.
    distinct=[]
    for r in strong+preferences+siblings:
        match=next((i for i,p in enumerate(distinct) if duplicate(r,p)),None)
        if match is None:distinct.append(r)
        else:
            old=distinct[match]
            if (r.get('origin')=='manual',r['updated'],r['id'])>(old.get('origin')=='manual',old['updated'],old['id']):
                distinct[match]=r
    return memory_store.bounded(distinct,budget)


def pack(vector):
    return struct.pack('<'+'f'*len(vector),*vector)


def unpack(data,dimensions):
    if not isinstance(dimensions,int) or not 0<dimensions<=MAX_DIMENSIONS or len(data)!=dimensions*4:
        raise ValueError('Invalid cached embedding')
    return unit(list(struct.unpack('<'+'f'*dimensions,data)))


def corpus(c,project_id,model):
    pid=memory_store.scope(c,project_id)
    rows=[];vectors={}
    dependencies={}
    for link in c.execute('''SELECT d.memory_id,d.message_id FROM memory_source_dependencies d
        JOIN project_memories m ON m.id=d.memory_id WHERE m.project_id=?''',(pid,)):
        dependencies.setdefault(link['memory_id'],[]).append(link['message_id'])
    for raw in c.execute("""SELECT m.*,v.vector AS embedding,v.dimensions AS embedding_dimensions
        FROM project_memories m LEFT JOIN project_memory_vectors v ON v.memory_id=m.id AND v.version=m.version AND v.model=?
        WHERE m.project_id=? ORDER BY m.updated DESC,m.id DESC""",(model,pid)):
        row=dict(raw);blob=row.pop('embedding');dim=row.pop('embedding_dimensions')
        if not memory_store.recallable(row,c):continue
        row['_source_ids']=tuple(sorted(source_ids({**row,'_source_ids':dependencies.get(row['id'],[])})))
        rows.append(row)
        if blob is not None:
            try:vectors[row['id']]=unpack(blob,dim)
            except (ValueError,TypeError,struct.error):pass
    return rows,vectors


async def recall(gateway, req, budget, revision, mode, *, episode_budget=None):
    model=model_name()
    episodes=[];episodic={'method':'disabled','reason':'Episodic recall requires automatic memory and context budget'}
    episodic_enabled=episode_budget is not None and mode=='auto' and episode_budget>len(memory_episodes.HEADER.encode())
    def result(notes,meta):
        if episode_budget is not None:
            meta={**meta,'episodes':episodes,'episodic_retrieval':episodic}
        return notes,meta
    def unavailable(reason):
        nonlocal episodic
        if episodic_enabled:episodic={'method':'unavailable','reason':reason}
        return result([],{'method':'unavailable','reason':reason})
    if mode=='off' or (budget<2 and not episodic_enabled):
        return result([],{'method':'disabled','reason':'Project memory or context budget disabled'})
    if not model:
        return unavailable('Local semantic embedding model not enabled')
    endpoint=os.getenv('CREW_MEMORY_EMBED_URL','').strip().rstrip('/') or gateway['OLLAMA']
    # Endpoint and model are operator settings, not generated from prompts.
    cache_key=endpoint+'|'+model+'|'+NOTE_INPUT_VERSION
    episode_key=endpoint+'|'+model+'|'+memory_episodes.INPUT_VERSION
    try:
        with closing(gateway['db']()) as c,c:
            rows,vectors=corpus(c,req.project_id,cache_key)
            if episodic_enabled and memory_episodes.available(c):
                pending=memory_episodes.pending(c,req,episode_key,memory_episodes.BACKFILL_BATCH)
                episode_total=memory_episodes.total(c,req)
            else:episode_total=0;pending=[];episodic_enabled=False
        if not rows and not episode_total:
            if episodic_enabled:episodic={'method':'semantic','indexed':0,'total':0,'selected':0,'backfill_complete':True}
            return result([],{'method':'semantic','model':model,'candidates':0,'indexed':0,'total':0,'selected':0,'backfill_complete':True,'reason':'No saved notes'})
        # Share one bounded batch and one query embedding, preserving the
        # private CPU endpoint's 49-input request contract.
        missing=[r for r in rows if r['id'] not in vectors][:BACKFILL_BATCH-len(pending)]
        embedded=await asyncio.wait_for(embeddings(endpoint,model,[req.content]+[note_input(r) for r in missing]+[r['user_text'] for r in pending]),timeout=25)
        if len(embedded)!=1+len(missing)+len(pending):raise ValueError('Invalid embedding count')
        query=embedded[0]
        with closing(gateway['db']()) as c,c:
            if memory_store.epoch(c,req.project_id)!=revision:
                return unavailable('Memory changed during semantic retrieval')
            for row,vector in zip(missing,embedded[1:]):
                if len(vector)!=len(query):raise ValueError('Embedding dimension changed')
                c.execute("""INSERT INTO project_memory_vectors(memory_id,model,version,dimensions,vector)
                   SELECT id,?,?,?,? FROM project_memories WHERE id=? AND project_id=? AND version=?
                   ON CONFLICT(memory_id,model) DO UPDATE SET version=excluded.version,dimensions=excluded.dimensions,vector=excluded.vector""",
                   (cache_key,row['version'],len(vector),pack(vector),row['id'],memory_store.scope(c,req.project_id),row['version']))
                vectors[row['id']]=vector
            compatible=[r for r in rows if r['id'] in vectors and len(vectors[r['id']])==len(query)]
            # Exact cosine over the indexed project corpus. Not-yet-indexed
            # facts remain pending; no keyword substitution on partial backfill.
            chosen=choose(query,compatible,[vectors[r['id']] for r in compatible],budget)
            if episodic_enabled:
                memory_episodes.cache(c,req,episode_key,pending,embedded[1+len(missing):],len(query))
                # Current durable facts retain priority. Use only the remaining
                # shared context budget for episodic source excerpts.
                note_cost=(episode_budget-budget+len(memory_store.context(chosen).encode())+1) if chosen else 0
                # Compare evidence strength across the two semantic corpora.
                # Strong current facts/decisions should not be accompanied by
                # weak generic historical questions merely because each corpus
                # ranked them independently. Standing preferences do not set this floor.
                strongest=max((sum(a*b for a,b in zip(query,vectors[r['id']]))
                               for r in chosen if r.get('kind')!='preference'),default=0.)
                note_floor=max(0.,strongest-.18) if strongest>=MIN_SIMILARITY else 0.
                episodes,episodic=memory_episodes.choose(c,req,episode_key,query,max(0,episode_budget-note_cost),note_floor=note_floor)
        return result(chosen,{'method':'semantic','model':model,'candidates':len(compatible),
                       'indexed':len(compatible),'total':len(rows),'selected':len(chosen),
                       'backfill_complete':len(compatible)==len(rows),
                       'ranking':'bounded cosine similarity + source-linked current facts + semantic deduplication'})

    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError,struct.error,sqlite3.Error):
        return unavailable('Local semantic embedding retrieval unavailable')
