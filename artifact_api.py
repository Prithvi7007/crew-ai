"""Authenticated, same-origin receipt-backed artifact delivery."""
from contextlib import closing
from urllib.parse import quote
from fastapi import Depends
from fastapi.responses import Response
import artifact_store
import workspace_store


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
