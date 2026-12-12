"""Bounded local embedding recall over user-approved project notes.

Opt-in through CREW_MEMORY_EMBED_MODEL. No automatic model downloads, hosted
embedding endpoint, persistent vector cache, or conversation-wide indexing.
"""
import asyncio
import math
import os
from contextlib import closing

import httpx
import memory_store

MAX_CANDIDATES = 24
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
    rows=list(lexical[:MAX_CANDIDATES//2])
    seen={row['id'] for row in rows}
    for row in c.execute('SELECT * FROM project_memories WHERE project_id=? ORDER BY updated DESC,id DESC LIMIT ?',(pid,MAX_CANDIDATES)):
        if row['id'] not in seen:
            rows.append(dict(row))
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
        # The same configured private Ollama gateway used by chat. Do not pull
        # models, send to another provider, or retain a second model in VRAM.
        response=await client.post(ollama+'/api/embed',json={'model':model,'input':[clip(t) for t in texts],'truncate':True,'keep_alive':0})
        response.raise_for_status()
        if len(response.content)>8*1024*1024:raise ValueError('Embedding response too large')
        raw=response.json().get('embeddings')
    if not isinstance(raw,list) or len(raw)!=len(texts):raise ValueError('Invalid embedding count')
    vectors=[unit(v) for v in raw]
    if any(len(v)!=len(vectors[0]) for v in vectors):raise ValueError('Inconsistent embedding dimensions')
    return vectors


def choose(query_vector, rows, vectors, lexical, budget):
    scores={r['id']:sum(a*b for a,b in zip(query_vector,v)) for r,v in zip(rows,vectors)}
    lexical_ids={r['id'] for r in lexical}
    eligible=[r for r in rows if scores[r['id']]>=MIN_SIMILARITY or r['id'] in lexical_ids or r['kind']=='preference']
    # Keep lexical/manual preference fallback; use semantic relevance to
    # retrieve paraphrased facts that keyword matching alone misses.
    eligible.sort(key=lambda r:(scores[r['id']]+(0.12 if r['id'] in lexical_ids else 0.0),r['kind']=='preference',r['updated'],r['id']),reverse=True)
    selected=[]
    for r in eligible:
        if len(memory_store.context(selected+[r]).encode())<=budget:selected.append(r)
    return selected


async def recall(gateway, req, budget, lexical, revision, mode):
    model=model_name()
    if not model or mode=='off' or budget<2:
        return lexical,{'method':'lexical','reason':'Local embedding model not enabled' if not model else 'Memory or budget disabled'}
    with closing(gateway['db']()) as c:
        rows=candidates(c,req.project_id,lexical)
    if not rows:return lexical,{'method':'lexical','reason':'No saved notes'}
    try:
        vectors=await asyncio.wait_for(embeddings(gateway['OLLAMA'],model,[req.content]+[r['key']+'\n'+r['text'] for r in rows]),timeout=25)
        with closing(gateway['db']()) as c:
            current=memory_store.epoch(c,req.project_id)
            if current!=revision:
                # The caller rechecks current settings and notes before use.
                return [],{'method':'lexical','reason':'Memory changed during semantic retrieval'}
        selected=choose(vectors[0],rows,vectors[1:],lexical,budget)
        return selected,{'method':'hybrid','model':model,'candidates':len(rows)}
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError):
        return lexical,{'method':'lexical','reason':'Local embedding retrieval unavailable'}
