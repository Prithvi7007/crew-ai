"""Authenticated, same-origin receipt-backed artifact delivery."""
import asyncio
from contextlib import closing
from urllib.parse import quote
from fastapi import Depends, HTTPException
from fastapi.responses import Response
import artifact_store
import workspace_store
import research_store
import knowledge_store


def install(app,gateway):
    dependencies=[Depends(gateway['auth'])]
    @app.get('/api/artifacts/{identifier}',dependencies=dependencies)
    async def metadata(identifier:str,project_id:str|None=None):
        with closing(gateway['db']()) as conn:
            scope=workspace_store.host_v1_scope(conn,workspace_store.key(project_id),gateway['USERNAME'])
            _,artifact=artifact_store.get(conn,scope,identifier)
            return artifact_store.public(artifact)

    @app.get('/api/artifacts/{identifier}/download',dependencies=dependencies)
    async def download(identifier:str,project_id:str|None=None):
        with closing(gateway['db']()) as conn:
            scope=workspace_store.host_v1_scope(conn,workspace_store.key(project_id),gateway['USERNAME'])
            artifact,data=artifact_store.open_ready(conn,scope,identifier)
        return Response(data,media_type='application/octet-stream',headers={
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote(artifact.filename,safe=''),
            'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

    @app.post('/api/artifacts/{identifier}/reuse',dependencies=dependencies)
    async def reuse(identifier:str,project_id:str|None=None):
        # No external network or inferred provider URL; use verified receipt bytes.
        with closing(gateway['db']()) as conn:
            scope=workspace_store.host_v1_scope(conn,workspace_store.key(project_id),gateway['USERNAME'])
            if not knowledge_store.allowed(conn,scope):
                raise HTTPException(403,'File access is disabled in this project.')
            artifact,data=artifact_store.open_ready(conn,scope,identifier)
        try:
            chunks=await asyncio.to_thread(research_store.extract,artifact.filename,data)
        except ValueError as error:
            raise HTTPException(422,str(error)) from None
        with closing(gateway['db']()) as conn,conn:
            conn.execute('BEGIN IMMEDIATE')
            current=workspace_store.host_v1_scope(conn,workspace_store.key(project_id),gateway['USERNAME'])
            if current!=scope or not knowledge_store.allowed(conn,current):
                raise HTTPException(409,'Workspace permissions changed. Retry.')
            verified,again=artifact_store.open_ready(conn,current,identifier)
            if verified.sha256!=artifact.sha256 or again!=data:
                raise HTTPException(409,'Artifact changed. Retry.')
            existing=conn.execute('SELECT file_id FROM bai_artifact_reuse WHERE artifact_id=?',(identifier,)).fetchone()
            if existing:
                if not existing[0]:
                    raise HTTPException(409,'The reused file was deleted; download the original and explicitly upload it again.')
                workspace_store.owns(conn,'file',existing[0],current.project_id)
                return dict(conn.execute('SELECT id,name,size,created FROM research_files WHERE id=?',(existing[0],)).fetchone())
            result=research_store.put(conn,artifact.filename,data,chunks)
            workspace_store.attach(conn,'file',result['id'],current.project_id)
            conn.execute('INSERT INTO bai_artifact_reuse VALUES (?,?)',(identifier,result['id']))
            return result
