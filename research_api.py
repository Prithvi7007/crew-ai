"""Authenticated document endpoints; filenames never select filesystem paths."""
import asyncio
from contextlib import closing
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import python_tools
import research_chat
import research_store


def install(app, gateway):
    dependencies = [Depends(gateway['auth'])]

    @app.get('/api/capabilities', dependencies=dependencies)
    async def capabilities():
        import os
        runner = await python_tools.policy()
        return {'files': True, 'upload_bytes': research_store.MAX_UPLOAD,
                'extract_bytes': research_store.MAX_TEXT,
                'retrieval_bytes': research_store.MAX_RETRIEVAL,
                'python_input_bytes': int(os.getenv('CREW_PYTHON_INPUT_BYTES', 32 * 1024 * 1024)),
                'search': bool(research_chat.SEARCH_URL), 'python': runner.get('ready') is True,
                'python_calls': research_chat.MAX_CALLS, 'runner': runner}

    @app.get('/api/files', dependencies=dependencies)
    async def files():
        with closing(gateway['db']()) as c:
            return [dict(r) for r in c.execute('SELECT id,name,size,created FROM research_files ORDER BY created DESC')]

    @app.post('/api/files', dependencies=dependencies)
    async def upload(request: Request, name: str):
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
            return research_store.put(c, name, bytes(data), chunks)

    @app.get('/api/files/{identifier}', dependencies=dependencies)
    async def download(identifier: str):
        with closing(gateway['db']()) as c:
            row = c.execute('SELECT name,data FROM research_files WHERE id=?', (identifier,)).fetchone()
            if row is None:
                raise HTTPException(404, 'File not found')
            return Response(row['data'], media_type='application/octet-stream',
                            headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['name'], safe='')})

    @app.delete('/api/files/{identifier}', dependencies=dependencies)
    async def delete(identifier: str):
        if gateway['lock'].locked():
            raise HTTPException(409, 'Finish the active inference request before deleting files.')
        with closing(gateway['db']()) as c, c:
            if not c.execute('DELETE FROM research_files WHERE id=?', (identifier,)).rowcount:
                raise HTTPException(404, 'File not found')
        return Response(status_code=204)
