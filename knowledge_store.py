"""Opt-in, scoped project document references over the existing immutable parser store.

The initial retrieval backend is local lexical retrieval, not an embedding
claim. Never query unrelated documents or route document text to a provider.
"""
import json
from hashlib import sha256

from fastapi import HTTPException

import research_store
import research_retrieval
import workspace_store

PARSER = 'research-store-v1'
MAX_FILES = 64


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


def retrieve(c,scope,query,budget,exclude=()):
    if budget<=0:return []
    words=research_retrieval.terms(query)
    if not words:return []
    records=list_indexed(c,scope)
    chunks=[];used=0
    for record in records:
        fid=record['file_id']
        if fid in exclude:continue
        row=c.execute('SELECT length(CAST(chunks AS BLOB)),name FROM research_files WHERE id=?',(fid,)).fetchone()
        if not row or used+row[0]>research_store.MAX_RETRIEVAL:continue
        used+=row[0]
        for chunk in json.loads(c.execute('SELECT chunks FROM research_files WHERE id=?',(fid,)).fetchone()[0]):
            if not words.intersection(research_retrieval.terms(chunk['text'])):continue
            chunks.append({'source_id':fid,'name':row[1],**chunk,'knowledge_ref':{
                'file_id':fid,'version':record['version'],'sha256':record['sha256'],'parser':record['parser']}})
    return research_retrieval.retrieve(chunks,query,budget) if chunks else []


def revalidate(c,scope,refs):
    for ref in refs:
        current=_row(c,scope,ref['file_id'])
        if not allowed(c,scope) or not current or current['status']!='indexed' or any(
                current[k]!=ref[k] for k in ('version','sha256','parser')):
            raise HTTPException(409,'Project knowledge changed during this run. Retry using current documents.')
        workspace_store.owns(c,'file',ref['file_id'],scope.project_id)
