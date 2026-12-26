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
import workspace_store
import scheduled_tasks
import inference_slot
import workspace_api
from engine_v2 import runtime as engine_v2_runtime
from engine_v2 import api as engine_v2_api
import mcp_write
import tool_routing
import generation_budget
import betelgeuse_backend
import agent_workflow
import agent_ledger
import plugin_registry
import memory_store
import memory_queue
import memory_api
import github_connection
import memory_context
import agent_ledger
from context_window import choose_history

import httpx
import anyio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field, PrivateAttr
from typing import Literal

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
lock = inference_slot.create_lock()
chat_requests = {}
health_probe = ConnectionHealth(OLLAMA)
app = FastAPI(title='CREW AI', version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)


def auth(c: HTTPBasicCredentials = Depends(security)):
    if not PASSWORD or len(PASSWORD) < 8:
        raise HTTPException(503, 'Configure CREW_AI_PASSWORD (8+ characters) before starting.')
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
    workspace_store.schema(c)
    scheduled_tasks.schema(c)
    plugin_registry.schema(c)
    memory_store.schema(c)
    agent_ledger.schema(c)
    mcp_write.schema(c)
    memory_queue.schema(c)
    engine_v2_runtime.init_schema(c)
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
    if name not in {'app.js', 'style.css', 'research.js', 'workspace.js', 'ui-shell.js', 'disclosure.js', 'icons.svg', 'engine-v2.js', 'engine-v2.css', 'tasks.js', 'bai-theme.js', 'bai-tokens.css', 'bai-shell.css', 'bai-product.js'}:
        raise HTTPException(404)
    return FileResponse(ROOT / 'static' / name)


async def models():
    import model_policy
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            if betelgeuse_backend.enabled():
                return model_policy.visible(await betelgeuse_backend.models(client))
            r = await client.get(OLLAMA + '/api/tags')
            r.raise_for_status()
            return model_policy.visible([{'name': m['name'], 'size': m.get('size')} for m in r.json()['models']])
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(503, 'Selected inference provider is unreachable or returned an invalid model list.')


@app.get('/api/models', dependencies=[Depends(auth)])
async def list_models():
    return await models()


@app.get('/api/status', dependencies=[Depends(auth)])
async def build_status():
    return {'app': 'CREW AI', 'version': VERSION, 'revision': REVISION, 'provider': 'betelgeuse' if betelgeuse_backend.enabled() else 'ollama', 'maximum_context': generation_budget.MAX_CONTEXT}


@app.get('/api/health', dependencies=[Depends(auth)])
async def health_status():
    connection = await health_probe.snapshot()
    import model_policy
    connection['models']=model_policy.visible(connection['models'])
    if connection['state']=='ready' and not connection['models']:connection['state']='empty'
    development = app.state.developer_tasks.activity()
    public = lambda entry: {key: entry[key] for key in ('id', 'kind', 'model', 'state', 'created')}
    active = next((public(entry) for entry in chat_requests.values() if entry['owns_slot']), None)
    active = active or development['active']
    queued = [public(entry) for entry in chat_requests.values() if not entry['owns_slot']]
    queued.extend(development['queued'])
    queued.sort(key=lambda entry: (entry['created'], entry['id']))
    return {'gateway': 'online', 'build': {'version': VERSION, 'revision': REVISION},
            'ollama': connection, 'provider': 'betelgeuse' if betelgeuse_backend.enabled() else 'ollama', 'inference': {'state': 'busy' if lock.locked() else 'idle',
                                             'active': active, 'queued': queued}}


@app.get('/api/conversations', dependencies=[Depends(auth)])
async def conversations(q: str = '', project_id: str | None = None):
    q = q.strip()
    if len(q) > 200:
        raise HTTPException(422, 'Search query exceeds 200 characters')
    with closing(db()) as c:
        workspace_store.project(c, project_id)
        condition = workspace_store.scope('conversation','c')
        rows = c.execute(
            f'''SELECT DISTINCT c.* FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
                WHERE {condition} AND (?='' OR contains_ci(c.title,?) OR contains_ci(m.content,?))
                ORDER BY c.updated DESC,c.id ASC LIMIT 200''',
            (workspace_store.key(project_id),q,q,q)).fetchall()
        return [dict(r) for r in rows]


@app.get('/api/conversations/{cid}', dependencies=[Depends(auth)])
async def get_conversation(cid: str, project_id: str | None = None):
    with closing(db()) as c:
        workspace_store.owns(c,'conversation',cid,project_id)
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
    context: int = Field(default=4096, ge=2048, le=generation_budget.MAX_CONTEXT, strict=True)
    output_tokens: int = Field(default=1024, ge=1, strict=True)
    context_mode: Literal['strict','recent','summary'] = 'strict'
    project_id: str | None = None
    _plan: dict | None = PrivateAttr(default=None)
    think: bool = False
    file_ids: list[str] = Field(default_factory=list)
    web_search: bool = False
    python: bool = False
    github: bool = False
    tool_mode: Literal['auto','manual','off'] = 'manual'
    generation_mode: Literal['auto','manual'] = 'manual'
    # Retain the historical serialized default for durable request fingerprints.
    # Omission now dispatches to the graph; explicit legacy is a compatibility opt-out.
    execution_engine: Literal['graph','legacy','v2'] = 'legacy'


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
    if req.execution_engine=='v2':raise HTTPException(409,'Engine V2 requires a durable /api/runs request.')
    return await chat_response(req)


async def validate_chat(req):
    if not req.content.strip():
        raise HTTPException(422, 'Empty message')
    if req.model not in {m['name'] for m in await models()}:
        raise HTTPException(400, 'Model not installed')
    if req.generation_mode == 'manual' and req.output_tokens >= req.context:
        raise HTTPException(422,'Output tokens must be smaller than context')
    if req.generation_mode == 'manual' and req.context > 16384:
        info = await app.state.developer_tasks.model_info(req.model)
        limit = info.get('model_context_limit')
        if not isinstance(limit,int) or req.context > limit:
            raise HTTPException(422,'Requested context exceeds verified model metadata')
    if req.execution_engine!='v2':await workspace_api.refresh_mcp(db,req)
    with closing(db()) as c:
        plan=engine_v2_runtime.freeze(c,req) if req.execution_engine=='v2' else workspace_api.freeze(c,req)
        history_bytes=c.execute('SELECT COALESCE(sum(length(CAST(content AS BLOB))),0) FROM messages WHERE conversation_id=?',(req.conversation_id or '',)).fetchone()[0]
    if req.generation_mode == 'auto':
        try:
            info=await app.state.developer_tasks.model_info(req.model)
            limit=info.get('model_context_limit')
        except HTTPException:
            limit=None
        try:
            plan['generation']=generation_budget.allocate(tool_routing.effective(req,plan),plan,history_bytes=history_bytes,model_limit=limit)
        except ValueError as error:
            raise HTTPException(413,str(error)) from None
    return plan


async def chat_response(req, plan=None):
    if plan is None:
        plan = await validate_chat(req)
        legacy_requested='execution_engine' in req.model_fields_set and req.execution_engine=='legacy'
        if not legacy_requested or req.tool_mode == 'auto' or req.generation_mode == 'auto' or plan.get('github_repos'):
            return graph_chat_response(req,plan)
    # Compatibility only: explicit legacy calls and pre-LangGraph frozen runs.
    req = tool_routing.effective(req, plan)
    req._plan = plan
    cid = req.conversation_id or str(uuid4())

    async def stream():
        identifier = str(uuid4())
        entry = {'id': identifier, 'kind': 'chat', 'model': req.model, 'state': 'queued',
                 'created': time.time(), 'task': asyncio.current_task(), 'cancelled': False, 'owns_slot': False, 'project_id': workspace_store.key(req.project_id)}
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
                if req.conversation_id: workspace_store.owns(c,'conversation',cid,req.project_id)
                previous = plan.get('history')
                omitted = plan.get('history_omitted',0)
                if previous is None:
                    try:previous,omitted=workspace_store.history(c,cid,req,plan['instructions'])
                    except ValueError as error:raise HTTPException(413,str(error)) from None
            try:
                previous, memory_note, memory_metadata, allocation = await memory_context.assemble(globals(),req,plan,previous)
            except ValueError as error:
                raise HTTPException(413,str(error)) from None
            if memory_note:previous=[{'role':'system','content':memory_note}]+previous
            allocation['omitted_messages'] += omitted
            if req.project_id or plan.get('generation') or {'output_tokens','context_mode'} & req.model_fields_set:
                yield event('context', allocation=allocation)
            started = time.monotonic()
            yield event('starting', request_id=identifier)
            with closing(db()) as c:
                evidence, inputs, messages = await research_chat.prepare(req, c, previous)
            evidence['memory']=memory_metadata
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
                        pending_memory=await memory_context.candidates(globals(),req,memory_metadata['revision'])
                        with closing(db()) as c, c:
                            c.execute('INSERT INTO conversations VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET model=excluded.model,updated=excluded.updated', (cid, req.content.strip()[:65], req.model, time.time()))
                            workspace_store.attach(c,'conversation',cid,req.project_id)
                            user_mid=c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)', (cid,'user',req.content)).lastrowid
                            mid = c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)', (cid,'assistant',''.join(chunks))).lastrowid
                            saved_memory=memory_store.capture(c,req.project_id,cid,user_mid,pending_memory['items'],req.content,pending_memory['revision'])
                            memory_metadata.update(saved=[{'id':m['id'],'key':m['key'],'text':m['text']} for m in saved_memory],capture_s=pending_memory['maintenance_s'],capture_metrics=pending_memory['metrics'])
                            memory_metadata['warnings']+=pending_memory['warnings']
                            evidence['context'] = allocation
                            evidence['plan'] = {k:v for k,v in plan.items() if k!='history'}
                            if req.file_ids or req.web_search or req.python or req.project_id or plan.get('generation') or saved_memory or memory_metadata['used'] or memory_metadata.get('episodes') or memory_metadata['warnings'] or memory_metadata['summary'] or pending_memory['metrics']:
                                c.execute('INSERT INTO research_evidence VALUES (?,?)', (mid, json.dumps(evidence, ensure_ascii=False)))
                        duration = item.get('eval_duration', 0)
                        entry['state'] = 'completed'
                        release_slot()
                        if saved_memory or memory_metadata['used'] or memory_metadata.get('episodes') or memory_metadata['summary'] or memory_metadata['warnings'] or pending_memory['metrics']:
                            yield event('memory',memory=memory_metadata)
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


def graph_chat_response(req,plan):
    """Browser-bound streaming graph; cancellation never creates a background run."""
    req=tool_routing.effective(req,plan)
    plan=dict(plan)
    cid=req.conversation_id or str(uuid4())
    plan['conversation_id']=cid
    req._plan=plan

    async def stream():
        identifier=str(uuid4())
        entry={'id':identifier,'kind':'chat','model':req.model,'state':'queued',
               'created':time.time(),'task':asyncio.current_task(),'cancelled':False,
               'owns_slot':False,'project_id':workspace_store.key(req.project_id)}
        chat_requests[identifier]=entry
        def event(kind,**payload):
            return json.dumps({'type':kind,**payload},ensure_ascii=False)+'\n'
        def release():
            chat_requests.pop(identifier,None)
            if entry['owns_slot']:
                entry['owns_slot']=False
                lock.release()
        try:
            yield event('queued',request_id=identifier)
            await lock.acquire()
            entry['owns_slot']=True;entry['state']='starting'
            with closing(db()) as c:
                workspace_store.project(c,req.project_id)
                if req.conversation_id:workspace_store.owns(c,'conversation',cid,req.project_id)
                try:plan['history'],plan['history_omitted']=workspace_store.history(c,cid,req,plan['instructions'])
                except ValueError as error:raise HTTPException(413,str(error)) from None
                plan['history_through']=c.execute('SELECT COALESCE(max(id),0) FROM messages WHERE conversation_id=?',(cid,)).fetchone()[0]
            yield event('starting',request_id=identifier)
            done=None
            async with aclosing(agent_workflow.foreground_events(globals(),req,plan,identifier)) as generation:
                async for item in generation:
                    kind=item['type']
                    if kind=='done':
                        done=item
                        continue
                    entry['state']='running_python' if kind=='tool_start' else 'generating'
                    yield json.dumps(item,ensure_ascii=False)+'\n'
            if done is None:raise ValueError('Graph ended without a final result')
            entry['state']='completed';release()
            yield json.dumps(done,ensure_ascii=False)+'\n'
        except asyncio.CancelledError:
            if not entry['cancelled']:raise
            release()
            yield event('cancelled',message='Request cancelled. Check history if it completed at the same time.')
        except HTTPException as error:
            release()
            yield event('error',message=error.detail)
        except agent_ledger.UnknownToolOutcome as error:
            release()
            yield event('error',message=str(error))
        except (httpx.HTTPError,ValueError,sqlite3.Error,KeyError,TypeError,RuntimeError):
            release()
            yield event('error',message='Generation failed or connection ended. Check history before retrying.')
        finally:release()
    return ChatStream(stream(),media_type='application/x-ndjson',headers={'X-Accel-Buffering':'no'})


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
async def rename_conversation(cid: str, req: RenameBody, project_id: str | None = None):
    if lock.locked():
        raise HTTPException(409, 'A model is already generating. Finish that request first.')
    title = req.title.strip()
    codepoint_len = len(title)
    if codepoint_len < 1 or codepoint_len > 120:
        raise HTTPException(422, 'Title must be 1\u2013120 characters')
    conn = db()
    try:
        with conn:
            workspace_store.owns(conn,'conversation',cid,project_id)
            if not conn.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
                raise HTTPException(404, 'Conversation not found')
            conn.execute('UPDATE conversations SET title=? WHERE id=?', (title, cid))
            row = conn.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


@app.delete('/api/conversations/{cid}', dependencies=[Depends(auth)])
async def delete_conversation(cid: str, project_id: str | None = None):
    if lock.locked():
        raise HTTPException(409, 'A model is already generating. Finish that request first.')
    conn = db()
    try:
        with conn:
            workspace_store.owns(conn,'conversation',cid,project_id)
            if workspace_store.conversation_busy(conn,cid):raise HTTPException(409,'Cancel queued/running analyses in this conversation first')
            if not conn.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
                raise HTTPException(404, 'Conversation not found')
            conn.execute('DELETE FROM conversations WHERE id=?', (cid,))
    finally:
        conn.close()
    from fastapi.responses import Response
    return Response(status_code=204)


# Apply additive BAI migrations once before the existing background workers start.
import v1_migrations
v1_migrations.install(app, lambda: db())

# The developer gateway reuses authentication, SQLite, and the inference lock.
import developer_gateway
developer_gateway.install(app, globals())
import research_api
research_api.install(app, globals())
import artifact_api
artifact_api.install(app, globals())
import activity_api
activity_api.install(app, globals())

workspace_api.install(app, globals())
mcp_write.install(app, globals())
github_connection.install(app, globals())
import analysis_runs
analysis_runs.install(app, globals())
scheduled_tasks.install(app, globals())
engine_v2_api.install(app, globals())

memory_api.install(app, globals())
memory_queue.install(app, globals())
