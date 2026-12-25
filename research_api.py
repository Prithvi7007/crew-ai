"""Authenticated document endpoints; filenames never select filesystem paths."""
import asyncio
from contextlib import closing
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import python_tools
import github_tools
import mcp_registry
import research_chat
import execution_policy
import research_store
import workspace_store
import knowledge_store
import trigger_engine


def install(app, gateway):
    dependencies = [Depends(gateway['auth'])]

    @app.get('/api/capabilities', dependencies=dependencies)
    async def capabilities(project_id: str | None = None):
        import os
        with closing(gateway['db']()) as c:project=workspace_store.project(c,project_id)
        github_ready='github' in project['settings']['plugins'] and github_tools.configured(project['id'])
        await mcp_registry.refresh_granted(project['settings']['plugins'])
        # Project grants may change during discovery.
        with closing(gateway['db']()) as c:project=workspace_store.project(c,project_id)
        mcp_status=mcp_registry.availability(project['settings']['plugins'])
        runner = await python_tools.policy()
        return {'files': True, 'upload_bytes': research_store.MAX_UPLOAD,
                'extract_bytes': research_store.MAX_TEXT,
                'retrieval_bytes': research_store.MAX_RETRIEVAL,
                'python_input_bytes': int(os.getenv('CREW_PYTHON_INPUT_BYTES', 32 * 1024 * 1024)),
                'search': bool(research_chat.SEARCH_URL), 'python': runner.get('ready') is True,
                'python_calls': research_chat.MAX_CALLS, 'auto_progress': execution_policy.progress_enabled('auto',research_chat.MAX_CALLS), 'runner': runner, 'github':github_ready, 'mcp':mcp_status}

    @app.get('/api/files', dependencies=dependencies)
    async def files(project_id: str | None = None):
        with closing(gateway['db']()) as c:
            workspace_store.project(c,project_id)
            scope=workspace_store.host_v1_scope(c,workspace_store.key(project_id),gateway['USERNAME'])
            indexed={row['file_id']:row for row in knowledge_store.list_indexed(c,scope)}
            return [{**dict(r),'knowledge':indexed.get(r['id'])} for r in c.execute(
                'SELECT id,name,size,created FROM research_files f WHERE '+workspace_store.scope('file','f')+' ORDER BY created DESC',(workspace_store.key(project_id),))]

    @app.post('/api/files/{identifier}/index', dependencies=dependencies)
    async def index(identifier:str,project_id:str|None=None):
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            scope=workspace_store.host_v1_scope(c,workspace_store.key(project_id),gateway['USERNAME'])
            return knowledge_store.index(c,scope,identifier)

    @app.delete('/api/files/{identifier}/index', dependencies=dependencies)
    async def unindex(identifier:str,project_id:str|None=None):
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            scope=workspace_store.host_v1_scope(c,workspace_store.key(project_id),gateway['USERNAME'])
            knowledge_store.invalidate(c,scope,identifier)
        return Response(status_code=204)

    @app.post('/api/files', dependencies=dependencies)
    async def upload(request: Request, name: str, project_id: str | None = None):
        with closing(gateway['db']()) as c: workspace_store.project(c,project_id)
        data = bytearray()
        async for part in request.stream():
            data.extend(part)
            if len(data) > research_store.MAX_UPLOAD:
                raise HTTPException(413, 'File exceeds configured upload size.')
        try:
            chunks = await asyncio.to_thread(research_store.extract, name, bytes(data))
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        with closing(gateway['db']()) as c, c:
            workspace_store.project(c,project_id)
            result=research_store.put(c, name, bytes(data), chunks)
            workspace_store.attach(c,'file',result['id'],project_id)
            scope=workspace_store.host_v1_scope(c,workspace_store.key(project_id),gateway['USERNAME'])
            trigger_engine.emit(c,scope,'file_ready',result['id'],'v1')
            return result

    @app.get('/api/files/{identifier}', dependencies=dependencies)
    async def download(identifier: str, project_id: str | None = None):
        with closing(gateway['db']()) as c:
            workspace_store.owns(c,'file',identifier,project_id)
            row = c.execute('SELECT name,data FROM research_files WHERE id=?', (identifier,)).fetchone()
            if row is None:
                raise HTTPException(404, 'File not found')
            return Response(row['data'], media_type='application/octet-stream',
                            headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['name'], safe='')})

    @app.delete('/api/files/{identifier}', dependencies=dependencies)
    async def delete(identifier: str, project_id: str | None = None):
        if gateway['lock'].locked():
            raise HTTPException(409, 'Finish the active inference request before deleting files.')
        with closing(gateway['db']()) as c, c:
            workspace_store.owns(c,'file',identifier,project_id)
            if workspace_store.file_busy(c,identifier): raise HTTPException(409,'Cancel queued/running analyses using this file first')
            if not c.execute('DELETE FROM research_files WHERE id=?', (identifier,)).rowcount:
                raise HTTPException(404, 'File not found')
        return Response(status_code=204)
