"""Opt-in, scoped project document references over the existing immutable parser store.

Retrieval uses a bounded local CPU semantic shortlist when configured, with
lexical degradation otherwise. Never route indexed text to external embeddings.
"""
import asyncio
import json
import os

import httpx
from hashlib import sha256

from fastapi import HTTPException

import research_store
import research_retrieval
import workspace_store

PARSER = 'research-store-v1'
MAX_FILES = 64
MAX_SEMANTIC_CHUNKS = 24


def identity(scope):
    return scope.profile_id, scope.project_id, scope.actor_id


def allowed(c,scope):
    return 'files' in workspace_store.project(c,scope.project_id)['settings']['plugins']


def _owned(c,scope,file_id):
    workspace_store.owns(c,'file',file_id,scope.project_id)
    if not allowed(c,scope):
        raise HTTPException(403,'File access is disabled in this project.')


def _row(c,scope,file_id):
    return c.execute('''SELECT file_id,version,sha256,parser,status FROM bai_knowledge
        WHERE profile_id=? AND project_id=? AND actor_id=? AND file_id=?''',
        (*identity(scope),file_id)).fetchone()


def index(c,scope,file_id):
    """Caller owns one write transaction from current access through publication."""
    _owned(c,scope,file_id)
    previous=_row(c,scope,file_id)
    if previous and previous['status']=='indexed':
        return dict(previous)
    count=c.execute('''SELECT count(*) FROM bai_knowledge WHERE profile_id=? AND project_id=?
        AND actor_id=? AND status='indexed' ''',identity(scope)).fetchone()[0]
    if count>=MAX_FILES:
        raise HTTPException(409,'Project knowledge limit reached. Remove a document first.')
    data=c.execute('SELECT data FROM research_files WHERE id=?',(file_id,)).fetchone()[0]
    version=previous['version']+1 if previous else 1
    c.execute('''INSERT INTO bai_knowledge VALUES (?,?,?,?,?,?,?,'indexed')
        ON CONFLICT(profile_id,project_id,actor_id,file_id) DO UPDATE SET
        version=excluded.version,sha256=excluded.sha256,parser=excluded.parser,status=excluded.status''',
        (*identity(scope),file_id,version,sha256(data).hexdigest(),PARSER))
    return dict(_row(c,scope,file_id))


def invalidate(c,scope,file_id):
    workspace_store.owns(c,'file',file_id,scope.project_id)
    c.execute('''UPDATE bai_knowledge SET status='removed',version=version+1
        WHERE profile_id=? AND project_id=? AND actor_id=? AND file_id=? AND status='indexed' ''',
        (*identity(scope),file_id))


def list_indexed(c,scope):
    if not allowed(c,scope):return []
    return [dict(r) for r in c.execute('''SELECT k.file_id,k.version,k.sha256,k.parser,k.status
        FROM bai_knowledge k JOIN research_files f ON f.id=k.file_id
        WHERE k.profile_id=? AND k.project_id=? AND k.actor_id=?
          AND k.status='indexed' AND '''+workspace_store.scope('file','f')+
        ' ORDER BY f.created DESC,f.id LIMIT ?',(*identity(scope),scope.project_id,MAX_FILES))]


def _chunks(c,scope,exclude):
    records=list_indexed(c,scope)
    chunks=[];used=0
    for record in records:
        fid=record['file_id']
        if fid in exclude:continue
        row=c.execute('SELECT length(CAST(chunks AS BLOB)),name FROM research_files WHERE id=?',(fid,)).fetchone()
        if not row or used+row[0]>research_store.MAX_RETRIEVAL:continue
        used+=row[0]
        for chunk in json.loads(c.execute('SELECT chunks FROM research_files WHERE id=?',(fid,)).fetchone()[0]):
            chunks.append({'source_id':fid,'name':row[1],**chunk,'knowledge_ref':{
                'file_id':fid,'version':record['version'],'sha256':record['sha256'],'parser':record['parser']}})
    return chunks


def _lexical(chunks,query,budget):
    words=research_retrieval.terms(query)
    relevant=[chunk for chunk in chunks if words.intersection(research_retrieval.terms(chunk['text']))]
    return research_retrieval.retrieve(relevant,query,budget) if relevant and budget>0 else []


def retrieve(c,scope,query,budget,exclude=()):
    if budget<=0:return []
    return _lexical(_chunks(c,scope,exclude),query,budget)


async def retrieve_hybrid(c,scope,query,budget,exclude=(),*,embed=None):
    """Use the configured local CPU embedding endpoint when available.
    No raw query or vectors are persisted; lexical retrieval is a safe fallback.
    Bound the semantic shortlist, include a document only on lexical overlap
    or a sufficiently similar local embedding, revalidate all selected refs.
    """
    from capability_index import local_endpoint
    import memory_semantic
    endpoint=os.getenv('CREW_MEMORY_EMBED_URL','').strip().rstrip('/')
    model=memory_semantic.model_name()
    if budget<=0:return [],'not_requested'
    chunks=_chunks(c,scope,exclude)
    if not chunks:return [],'no_indexed_documents'
    def fallback():
        hits=_lexical(chunks,query,budget)
        revalidate(c,scope,[item['knowledge_ref'] for item in hits])
        return hits,'local_lexical'
    if not model or not local_endpoint(endpoint):return fallback()
    words=research_retrieval.terms(query)
    if not words:return fallback()
    ranked=sorted(enumerate(chunks),key=lambda p:(-len(words & research_retrieval.terms(p[1]['text'])),p[0]))
    shortlist=[x for _,x in ranked[:MAX_SEMANTIC_CHUNKS]]
    try:
        vectors=await asyncio.wait_for((embed or memory_semantic.embeddings)(endpoint,model,
            [query,*[r['name']+'\n'+r['text'] for r in shortlist]]),timeout=5)
        q=memory_semantic.unit(vectors[0])
        docs=[memory_semantic.unit(v) for v in vectors[1:]]
        if len(docs)!=len(shortlist) or any(len(v)!=len(q) for v in docs):raise ValueError('Invalid vectors')
    except (httpx.HTTPError,TimeoutError,ValueError,TypeError,IndexError,OSError):return fallback()
    scores=[]
    for chunk,vector in zip(shortlist,docs):
        cosine=sum(a*b for a,b in zip(q,vector))
        overlap=len(words & research_retrieval.terms(chunk['text']))
        if overlap or cosine>=memory_semantic.MIN_SIMILARITY:
            scores.append((cosine+min(overlap,4)*.15,chunk))
    results=[];seen=set()
    for _,chunk in sorted(scores,key=lambda p:-p[0]):
        key=(chunk['source_id'],chunk['locator'])
        if key in seen:continue
        seen.add(key)
        excerpt=research_retrieval.excerpt(chunk['text'],query,budget)
        if excerpt:
            results.append({**chunk,'text':excerpt});budget-=len(excerpt.encode())
        if budget<=0:break
    revalidate(c,scope,[item['knowledge_ref'] for item in results])
    return results,'local_hybrid_bounded'




def revalidate(c,scope,refs):
    for ref in refs:
        current=_row(c,scope,ref['file_id'])
        if not allowed(c,scope) or not current or current['status']!='indexed' or any(
                current[k]!=ref[k] for k in ('version','sha256','parser')):
            raise HTTPException(409,'Project knowledge changed during this run. Retry using current documents.')
        workspace_store.owns(c,'file',ref['file_id'],scope.project_id)
