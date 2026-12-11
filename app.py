"""Single-user, local-first chat MVP. Bind to loopback behind an HTTPS proxy."""
import asyncio
import json
import os
import secrets
import sqlite3
import time
from contextlib import aclosing, closing
from pathlib import Path
from uuid import uuid4

from connection_health import ConnectionHealth
import research_chat
import research_store

import httpx
import anyio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / 'VERSION').read_text().strip()
RELEASE = json.loads((ROOT / 'release.json').read_text()) if (ROOT / 'release.json').exists() else {}
REVISION = os.getenv('CREW_AI_REVISION', RELEASE.get('revision', 'development'))
DB = Path(os.getenv('CREW_AI_DB', str(ROOT / 'data' / 'chat.db')))
OLLAMA = os.getenv('OLLAMA_URL', 'http://127.0.0.1:11434').rstrip('/')
USERNAME = os.getenv('CREW_AI_USER', 'crew')
PASSWORD = os.getenv('CREW_AI_PASSWORD', '')
ORIGIN = os.getenv('CREW_AI_ORIGIN', '').rstrip('/')
security = HTTPBasic()
lock = asyncio.Lock()
chat_requests = {}
health_probe = ConnectionHealth(OLLAMA)
app = FastAPI(title='CREW AI', version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)


def auth(c: HTTPBasicCredentials = Depends(security)):
    if not PASSWORD or len(PASSWORD) < 16:
        raise HTTPException(503, 'Configure CREW_AI_PASSWORD (16+ characters) before starting.')
    user_ok = secrets.compare_digest(c.username.encode(), USERNAME.encode())
    pass_ok = secrets.compare_digest(c.password.encode(), PASSWORD.encode())
    if not (user_ok and pass_ok):
        raise HTTPException(401, 'Invalid credentials', headers={'WWW-Authenticate': 'Basic'})


def db():
    DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('''CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, model TEXT NOT NULL, updated REAL NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role TEXT NOT NULL, content TEXT NOT NULL)''')
    research_store.schema(c)
    c.create_function('contains_ci', 2,
        lambda hay, needle: needle.casefold() in hay.casefold() if hay and needle else False,
        deterministic=True)
    return c


@app.middleware('http')
async def safety_headers(request: Request, call_next):
    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        origin = request.headers.get('origin')
        expected = ORIGIN or str(request.base_url).rstrip('/')
        if origin and origin != expected:
            from fastapi.responses import JSONResponse
            return JSONResponse({'detail': 'Cross-origin write denied'}, status_code=403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    return response


@app.get('/', dependencies=[Depends(auth)])
async def home():
    return FileResponse(ROOT / 'static' / 'index.html')


@app.get('/assets/{name}', dependencies=[Depends(auth)])
async def asset(name: str):
    if name not in {'app.js', 'style.css', 'research.js'}:
        raise HTTPException(404)
    return FileResponse(ROOT / 'static' / name)


async def models():
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            r = await client.get(OLLAMA + '/api/tags')
            r.raise_for_status()
            return [{'name': m['name'], 'size': m.get('size')} for m in r.json()['models']]
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise HTTPException(503, 'Ollama is unreachable or returned an invalid model list.')


@app.get('/api/models', dependencies=[Depends(auth)])
async def list_models():
    return await models()


@app.get('/api/status', dependencies=[Depends(auth)])
async def build_status():
    return {'app': 'CREW AI', 'version': VERSION, 'revision': REVISION}


@app.get('/api/health', dependencies=[Depends(auth)])
async def health_status():
    connection = await health_probe.snapshot()
    development = app.state.developer_tasks.activity()
    public = lambda entry: {key: entry[key] for key in ('id', 'kind', 'model', 'state', 'created')}
    active = next((public(entry) for entry in chat_requests.values() if entry['owns_slot']), None)
    active = active or development['active']
    queued = [public(entry) for entry in chat_requests.values() if not entry['owns_slot']]
    queued.extend(development['queued'])
    queued.sort(key=lambda entry: (entry['created'], entry['id']))
    return {'gateway': 'online', 'build': {'version': VERSION, 'revision': REVISION},
            'ollama': connection, 'inference': {'state': 'busy' if lock.locked() else 'idle',
                                             'active': active, 'queued': queued}}


@app.get('/api/conversations', dependencies=[Depends(auth)])
async def conversations(q: str = ''):
    q = q.strip()
    if len(q) > 200:
        raise HTTPException(422, 'Search query exceeds 200 characters')
    with closing(db()) as c:
        if q:
            rows = c.execute(
                '''SELECT DISTINCT c.* FROM conversations c
                   LEFT JOIN messages m ON m.conversation_id = c.id
                   WHERE contains_ci(c.title, ?) OR contains_ci(m.content, ?)
                   ORDER BY c.updated DESC, c.id ASC LIMIT 200''',
                (q, q)).fetchall()
        else:
            rows = c.execute('SELECT * FROM conversations ORDER BY updated DESC, id ASC LIMIT 200').fetchall()
        return [dict(r) for r in rows]


@app.get('/api/conversations/{cid}', dependencies=[Depends(auth)])
async def get_conversation(cid: str):
    with closing(db()) as c:
        row = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
        if row is None:
            raise HTTPException(404, 'Conversation not found')
        messages = []
        for r in c.execute('SELECT id,role,content FROM messages WHERE conversation_id=? ORDER BY id', (cid,)):
            message = {'role': r['role'], 'content': r['content']}
            evidence = research_store.evidence(c, r['id'])
            if evidence:
                message['evidence'] = evidence
            messages.append(message)
        return {**dict(row), 'messages': messages}


class Chat(BaseModel):
    conversation_id: str | None = None
    model: str = Field(min_length=1, max_length=150)
    content: str = Field(min_length=1, max_length=20000)
    context: int = Field(default=4096, ge=2048, le=16384)
    think: bool = False
    file_ids: list[str] = Field(default_factory=list)
    web_search: bool = False
    python: bool = False


class ChatStream(StreamingResponse):
    async def stream_response(self, send):
        try:
            await super().stream_response(send)
        finally:
            # Cancellation can arrive in ASGI send while the generator is paused at yield.
            # Close it explicitly so its request/slot cleanup does not depend on garbage collection.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


@app.post('/api/chat', dependencies=[Depends(auth)])
async def chat(req: Chat):
    if not req.content.strip():
        raise HTTPException(422, 'Empty message')
    if req.model not in {m['name'] for m in await models()}:
        raise HTTPException(400, 'Model not installed')
    cid = req.conversation_id or str(uuid4())
    with closing(db()) as c:
        if req.conversation_id and not c.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
            raise HTTPException(404, 'Conversation not found')

    async def stream():
        identifier = str(uuid4())
        entry = {'id': identifier, 'kind': 'chat', 'model': req.model, 'state': 'queued',
                 'created': time.time(), 'task': asyncio.current_task(), 'cancelled': False, 'owns_slot': False}
        chat_requests[identifier] = entry
        started = None
        first = None
        chunks = []
        def event(kind, **payload):
            return json.dumps({'type': kind, **payload}, ensure_ascii=False) + '\n'
        def release_slot():
            chat_requests.pop(identifier, None)
            if entry['owns_slot']:
                entry['owns_slot'] = False
                lock.release()
        try:
            yield event('queued', request_id=identifier)
            await lock.acquire()
            entry['owns_slot'] = True
            entry['state'] = 'starting'
            # Read history only after acquiring the slot; another queued turn may have committed.
            with closing(db()) as c:
                if req.conversation_id and not c.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
                    raise HTTPException(404, 'Conversation no longer exists.')
                previous = [dict(r) for r in c.execute('SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 40', (cid,))][::-1]
            if sum(len(m['content'].encode()) for m in previous) + len(req.content.encode()) > req.context * 3:
                raise HTTPException(413, 'Conversation exceeds the MVP context guard. Start a new chat or increase context.')
            started = time.monotonic()
            yield event('starting', request_id=identifier)
            with closing(db()) as c:
                evidence, inputs, messages = await research_chat.prepare(req, c, previous)
            if evidence['sources'] or evidence['warnings']:
                yield event('sources', evidence=evidence)
            async with aclosing(research_chat.generate(OLLAMA, req, messages, inputs, evidence)) as generation:
                async for item in generation:
                    kind = item['type']
                    if kind == 'delta':
                        entry['state'] = 'generating'
                        if first is None:
                            first = time.monotonic() - started
                        chunks.append(item['content'])
                        yield event('delta', content=item['content'])
                    elif kind == 'model_done':
                        if not chunks:
                            raise ValueError('No visible output returned')
                        with closing(db()) as c, c:
                            c.execute('INSERT INTO conversations VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET model=excluded.model,updated=excluded.updated', (cid, req.content.strip()[:65], req.model, time.time()))
                            c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)', (cid,'user',req.content))
                            mid = c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)', (cid,'assistant',''.join(chunks))).lastrowid
                            if req.file_ids or req.web_search or req.python:
                                c.execute('INSERT INTO research_evidence VALUES (?,?)', (mid, json.dumps(evidence, ensure_ascii=False)))
                        duration = item.get('eval_duration', 0)
                        entry['state'] = 'completed'
                        release_slot()
                        yield event('done', conversation_id=cid, metrics={'ttft_s': round(first, 3), 'wall_s': round(time.monotonic()-started, 3), 'tokens': item.get('eval_count'), 'tps': round(item.get('eval_count',0)*1e9/duration,2) if duration else None, 'load_s': round(item.get('load_duration',0)/1e9,3), 'done_reason': item.get('done_reason')})
                    else:
                        entry['state'] = 'running_python' if kind == 'tool_start' else 'generating'
                        yield json.dumps(item, ensure_ascii=False) + '\n'
        except asyncio.CancelledError:
            if not entry['cancelled']:
                raise
            release_slot()
            yield event('cancelled', message='Request cancelled. Check history if it completed at the same time.')
        except HTTPException as error:
            release_slot()
            yield event('error', message=error.detail)
        except (httpx.HTTPError, ValueError, sqlite3.Error, KeyError, TypeError):
            release_slot()
            yield event('error', message='Generation failed or connection ended. Incomplete turns are not saved.')
        finally:
            release_slot()
    return ChatStream(stream(), media_type='application/x-ndjson', headers={'X-Accel-Buffering':'no'})


@app.post('/api/chat/{request_id}/cancel', dependencies=[Depends(auth)])
async def cancel_chat(request_id: str):
    entry = chat_requests.get(request_id)
    if entry is None:
        raise HTTPException(404, 'Chat request is no longer active. Check saved history.')
    if entry['state'] != 'completed':
        entry['cancelled'] = True
        entry['state'] = 'cancelling'
        entry['task'].cancel()
    return {'request_id': request_id, 'state': entry['state']}


class RenameBody(BaseModel):
    title: str = Field(min_length=1)


@app.patch('/api/conversations/{cid}', dependencies=[Depends(auth)])
async def rename_conversation(cid: str, req: RenameBody):
    if lock.locked():
        raise HTTPException(409, 'A model is already generating. Finish that request first.')
    title = req.title.strip()
    codepoint_len = len(title)
    if codepoint_len < 1 or codepoint_len > 120:
        raise HTTPException(422, 'Title must be 1\u2013120 characters')
    conn = db()
    try:
        with conn:
            if not conn.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
                raise HTTPException(404, 'Conversation not found')
            conn.execute('UPDATE conversations SET title=? WHERE id=?', (title, cid))
            row = conn.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


@app.delete('/api/conversations/{cid}', dependencies=[Depends(auth)])
async def delete_conversation(cid: str):
    if lock.locked():
        raise HTTPException(409, 'A model is already generating. Finish that request first.')
    conn = db()
    try:
        with conn:
            if not conn.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
                raise HTTPException(404, 'Conversation not found')
            conn.execute('DELETE FROM conversations WHERE id=?', (cid,))
    finally:
        conn.close()
    from fastapi.responses import Response
    return Response(status_code=204)


# The developer gateway reuses authentication, SQLite, and the inference lock.
import developer_gateway
developer_gateway.install(app, globals())
import research_api
research_api.install(app, globals())
