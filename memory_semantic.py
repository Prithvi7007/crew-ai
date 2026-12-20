"""Bounded local embedding recall over user-approved project notes.

Operator-configured private embedding endpoint. Persist normalized vectors per note/version;
search all indexed notes in the current project. No automatic model downloads or raw chat indexing.
"""
import asyncio
import math
import os
import struct
from contextlib import closing

import httpx
import memory_store

MAX_CANDIDATES = 24  # legacy bounded candidate helper
BACKFILL_BATCH = 48
MAX_DIMENSIONS = 4096
MAX_TEXT_BYTES = 3200
MIN_SIMILARITY = 0.45


def model_name():
    return os.getenv('CREW_MEMORY_EMBED_MODEL', '').strip()


def clip(text):
    return text.encode('utf-8')[:MAX_TEXT_BYTES].decode('utf-8', 'ignore')


def candidates(c, project_id, lexical):
    pid=memory_store.scope(c,project_id)
    # Include lexical candidates, then recent notes with no lexical match.
    # No cross-project retrieval and no raw conversation or tool evidence.
    rows=[r for r in lexical if memory_store.recallable(r,c)][:MAX_CANDIDATES//2]
    seen={row['id'] for row in rows}
    for row in c.execute('SELECT * FROM project_memories WHERE project_id=? ORDER BY updated DESC,id DESC LIMIT ?',(pid,MAX_CANDIDATES)):
        row=dict(row)
        if row['id'] not in seen and memory_store.recallable(row,c):
            rows.append(row)
            seen.add(row['id'])
        if len(rows)>=MAX_CANDIDATES:break
    return rows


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


def choose(query_vector, rows, vectors, lexical, budget, query=""):
    scores={r['id']:sum(a*b for a,b in zip(query_vector,v)) for r,v in zip(rows,vectors)}
    vector_by_id={r['id']:v for r,v in zip(rows,vectors)}
    lexical_scores=memory_store.lexical_scores(rows,query) if query else {r['id']:1 for r in lexical}
    max_lex=max(lexical_scores.values(),default=0)
    def lex(r):return lexical_scores.get(r['id'],0)/max_lex if max_lex else 0
    best=max(scores.values(),default=0)
    threshold=max(MIN_SIMILARITY,best-.18)
    def priority(r):return (scores[r['id']]+.10*lex(r),r.get('origin')=='manual',r['updated'],r['id'])
    ranked=sorted(rows,key=priority,reverse=True)
    strong=[r for r in ranked if scores[r['id']]>=threshold]
    # Exact identifiers can survive a weak embedding, but never append every
    # keyword hit. Limit supplementary lexical notes to two.
    exact=sorted([r for r in ranked if r not in strong and lex(r)>=.65],key=lambda r:(lex(r),priority(r)),reverse=True)[:2]
    preferences=[r for r in sorted(ranked,key=lambda r:(r.get('origin')=='manual',r['updated'],r['id']),reverse=True)
                 if r['kind']=='preference' and r not in strong and r not in exact][:memory_store.MAX_GLOBAL_PREFERENCES]
    candidates=sorted(strong+exact,key=priority,reverse=True)
    if memory_store.inventory(query):
        candidates=sorted(rows,key=lambda r:(r.get('origin')=='manual',r['updated'],r['id']),reverse=True);preferences=[]
    def duplicate(a,b):
        if memory_store.canonical(a['text'])==memory_store.canonical(b['text']):return True
        ka,kb=memory_store.terms(a['key']),memory_store.terms(b['key'])
        same_topic=bool(ka and kb and len(ka&kb)/len(ka|kb)>=.6)
        return same_topic and sum(x*y for x,y in zip(vector_by_id[a['id']],vector_by_id[b['id']]))>=.92
    # Merge near-duplicate recall candidates, not the underlying stored facts.
    # Prefer explicit corrections, otherwise the newest note on the same topic.
    distinct=[]
    for r in candidates+preferences:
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
    for raw in c.execute("""SELECT m.*,v.vector AS embedding,v.dimensions AS embedding_dimensions
        FROM project_memories m LEFT JOIN project_memory_vectors v ON v.memory_id=m.id AND v.version=m.version AND v.model=?
        WHERE m.project_id=? ORDER BY m.updated DESC,m.id DESC""",(model,pid)):
        row=dict(raw);blob=row.pop('embedding');dim=row.pop('embedding_dimensions')
        if not memory_store.recallable(row,c):continue
        rows.append(row)
        if blob is not None:
            try:vectors[row['id']]=unpack(blob,dim)
            except (ValueError,TypeError,struct.error):pass
    return rows,vectors


async def recall(gateway, req, budget, lexical, revision, mode):
    model=model_name()
    if not model or mode=='off' or budget<2:
        return lexical,{'method':'lexical','reason':'Local embedding model not enabled' if not model else 'Memory or budget disabled'}
    endpoint=os.getenv('CREW_MEMORY_EMBED_URL','').strip().rstrip('/') or gateway['OLLAMA']
    # Endpoint and model are operator settings, not generated from prompts.
    cache_key=endpoint+'|'+model
    try:
        with closing(gateway['db']()) as c:
            rows,vectors=corpus(c,req.project_id,cache_key)
        if not rows:return lexical,{'method':'lexical','reason':'No saved notes'}
        missing=[r for r in rows if r['id'] not in vectors][:BACKFILL_BATCH]
        embedded=await asyncio.wait_for(embeddings(endpoint,model,[req.content]+[r['key']+'\n'+r['text'] for r in missing]),timeout=25)
        if len(embedded)!=1+len(missing):raise ValueError('Invalid embedding count')
        query=embedded[0]
        with closing(gateway['db']()) as c,c:
            if memory_store.epoch(c,req.project_id)!=revision:
                return [],{'method':'lexical','reason':'Memory changed during semantic retrieval'}
            for row,vector in zip(missing,embedded[1:]):
                if len(vector)!=len(query):raise ValueError('Embedding dimension changed')
                c.execute("""INSERT INTO project_memory_vectors(memory_id,model,version,dimensions,vector)
                   SELECT id,?,?,?,? FROM project_memories WHERE id=? AND project_id=? AND version=?
                   ON CONFLICT(memory_id,model) DO UPDATE SET version=excluded.version,dimensions=excluded.dimensions,vector=excluded.vector""",
                   (cache_key,row['version'],len(vector),pack(vector),row['id'],memory_store.scope(c,req.project_id),row['version']))
                vectors[row['id']]=vector
        compatible=[r for r in rows if r['id'] in vectors and len(vectors[r['id']])==len(query)]
        # Exact cosine over the persisted project corpus; lexical and preferences remain eligible when backfill is incomplete.
        chosen=choose(query,compatible,[vectors[r['id']] for r in compatible],lexical,budget,req.content)
        # Unindexed notes can supplement only available slots on first backfill;
        # indexed low-confidence keyword matches cannot bypass hybrid ranking.
        known={r['id'] for r in compatible}
        if len(chosen)<memory_store.MAX_RECALLED:
            missing_lexical=[r for r in lexical if r['id'] not in known][:2]
            chosen=memory_store.bounded(chosen+missing_lexical,budget)
        return chosen,{'method':'hybrid','model':model,'candidates':len(compatible),'indexed':len(compatible),'total':len(rows),'selected':len(chosen),'backfill_complete':len(compatible)==len(rows),'ranking':'bounded semantic + exact lexical + deduplication'}

    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError,struct.error):
        return lexical,{'method':'lexical','reason':'Local embedding retrieval unavailable'}
