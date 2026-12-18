"""Persistent, authenticated Ollama coding jobs; generated code is data only."""
import asyncio
import hashlib
import json
import re
import time
from contextlib import asynccontextmanager, closing, suppress
from uuid import uuid4

import httpx
import model_policy
import model_backend
import betelgeuse_backend
import generation_budget
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, PrivateAttr, model_validator

MAX_CONTEXT = generation_budget.MAX_CONTEXT


class TaskRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=120)
    model: str = Field(default='qwen4:latest', min_length=1, max_length=150)
    content: str = Field(min_length=1)
    context: int = Field(default_factory=generation_budget.server_cap, ge=2048, le=MAX_CONTEXT, strict=True, validate_default=True)
    output_tokens: int | None = Field(default=None, ge=1, strict=True)
    think: bool = False
    _automatic_output: bool = PrivateAttr(default=False)

    @model_validator(mode='after')
    def validate_content(self):
        if self.output_tokens is None:
            self._automatic_output=True
            estimated_input=(len(self.content.encode())+512+2)//3
            self.output_tokens=min(self.context//2,self.context-estimated_input)
        if not self.content.strip() or not 0<self.output_tokens<self.context:
            raise ValueError('A nonempty task and output_tokens below context are required.')
        return self


class ModelRequest(BaseModel):
    model: str = Field(min_length=1, max_length=150)


class Tasks:
    def __init__(self, backend):
        self.b = backend
        self.worker = self.inference = None
        self.active_id = None
        self.running_id = None
        self.stopping = False

    def initialize(self):
        with closing(self.b['db']()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS developer_tasks (
                id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL, request_json TEXT NOT NULL,
                state TEXT NOT NULL, response TEXT NOT NULL DEFAULT '',
                metrics_json TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL,
                submitted_revision TEXT, application_revision TEXT)''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(developer_tasks)')}
            for name in ('submitted_revision', 'application_revision'):
                if name not in columns:
                    db.execute('ALTER TABLE developer_tasks ADD COLUMN ' + name + ' TEXT')
            db.execute("UPDATE developer_tasks SET state='interrupted',error='Service restarted during generation',updated=? WHERE state='running'", (time.time(),))

    def get(self, task_id):
        with closing(self.b['db']()) as db:
            row = db.execute('SELECT * FROM developer_tasks WHERE id=?', (task_id,)).fetchone()
        if row is None:
            raise HTTPException(404, 'Development task not found')
        request = json.loads(row['request_json'])
        return {'task_id': row['id'], 'request_id': row['request_id'], 'state': row['state'],
                'model': request['model'], 'requested_context': request['context'],
                'output_tokens': request['output_tokens'], 'think': request['think'],
                'prompt_sha256': hashlib.sha256(request['content'].encode()).hexdigest(),
                'response': row['response'], 'metrics': json.loads(row['metrics_json']) if row['metrics_json'] else None,
                'error': row['error'], 'created': row['created'], 'updated': row['updated'],
                'submitted_revision': row['submitted_revision'],
                'application_revision': row['application_revision'], 'code_applied': False, 'code_executed': False}

    def activity(self):
        with closing(self.b['db']()) as db:
            rows = db.execute("SELECT id,request_json,state,created FROM developer_tasks WHERE state IN ('queued','running') OR id=? ORDER BY created,id", (self.running_id,)).fetchall()
        active, queued = None, []
        for row in rows:
            request = json.loads(row['request_json'])
            entry = {'id': row['id'], 'kind': 'development', 'model': request['model'],
                     'state': row['state'], 'created': row['created']}
            if row['id'] == self.running_id:
                entry['state'] = 'cancelling' if row['state'] == 'cancelled' else ('starting' if row['state'] == 'queued' else 'running')
                active = entry
            elif row['state'] == 'queued':
                queued.append(entry)
        return {'active': active, 'queued': queued}

    async def model_info(self, model):
        if model not in {m['name'] for m in await self.b['models']()}:
            raise HTTPException(400, 'Model not installed')
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                if betelgeuse_backend.enabled():
                    limit = await betelgeuse_backend.context(client)
                    return {'model': model, 'architecture': None, 'model_context_limit': limit,
                            'context_limit_source': 'betelgeuse.runtime.n_ctx', 'model_default_context': limit,
                            'details': {}, 'capabilities': []}
                response = await client.post(self.b['OLLAMA'] + '/api/show', json={'model': model})
                response.raise_for_status()
                data = response.json()
            info = data['model_info']
            architecture = info.get('general.architecture')
            key = str(architecture) + '.context_length'
            limit = info.get(key)
            if not isinstance(limit, int) or isinstance(limit, bool):
                values = [(k, v) for k, v in info.items() if k.endswith('.context_length') and type(v) is int]
                key, limit = max(values, key=lambda item: item[1]) if values else (None, None)
            configured = re.search(r'(?m)^\s*num_ctx\s+(\d+)', data.get('parameters', ''))
            return {'model': model, 'architecture': architecture, 'model_context_limit': limit,
                    'context_limit_source': key, 'model_default_context': int(configured[1]) if configured else None,
                    'details': data.get('details', {}), 'capabilities': data.get('capabilities', [])}
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(503, 'Selected provider model metadata is unavailable or invalid.')

    async def enqueue(self, request):
        body = request.model_dump_json()
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        with closing(self.b['db']()) as db:
            prior = db.execute('SELECT id,fingerprint FROM developer_tasks WHERE request_id=?', (request.request_id,)).fetchone()
        if prior:
            if prior['fingerprint'] != fingerprint:
                raise HTTPException(409, 'request_id already belongs to different task settings.')
            return self.get(prior['id'])
        info = await self.model_info(request.model)
        limit=info.get('model_context_limit')
        if type(limit) is not int or limit<2048:
            raise HTTPException(422, 'Requested context exceeds the model limit or its limit could not be verified.')
        if request.context>limit:
            # Omitted context follows actual capacity. Explicit settings are
            # never silently reduced. Keep the original request fingerprint
            # so retries reuse the very same resolved job.
            if 'context' in request.model_fields_set:
                raise HTTPException(422, 'Requested context exceeds the model limit or its limit could not be verified.')
            settings=request.model_dump()
            settings['context']=limit
            if request._automatic_output:settings['output_tokens']=None
            try:
                request=TaskRequest.model_validate(settings)
            except ValueError:
                raise HTTPException(422,'Task input/output exceeds verified context') from None
            body=request.model_dump_json()
        task_id, now = str(uuid4()), time.time()
        with closing(self.b['db']()) as db, db:
            # Another request with this key can finish metadata lookup concurrently.
            db.execute("INSERT OR IGNORE INTO developer_tasks(id,request_id,fingerprint,request_json,state,created,updated,submitted_revision) VALUES(?,?,?,?,'queued',?,?,?)",
                       (task_id, request.request_id, fingerprint, body, now, now, self.b['REVISION']))
            row = db.execute('SELECT id,fingerprint FROM developer_tasks WHERE request_id=?', (request.request_id,)).fetchone()
        if row['fingerprint'] != fingerprint:
            raise HTTPException(409, 'request_id already belongs to different task settings.')
        return self.get(row['id'])

    def update(self, task_id, **changes):
        changes['updated'] = time.time()
        with closing(self.b['db']()) as db, db:
            db.execute('UPDATE developer_tasks SET ' + ','.join(k + '=?' for k in changes) + ' WHERE id=?',
                       (*changes.values(), task_id))

    def cancel(self, task_id):
        current = self.get(task_id)
        if current['state'] in {'queued', 'running'}:
            self.update(task_id, state='cancelled')
            if self.active_id == task_id and self.inference:
                self.inference.cancel()
        return self.get(task_id)

    async def run(self, task_id):
        async with self.b['lock']:
            self.running_id = task_id
            try:
                await self.generate(task_id)
            finally:
                self.running_id = None

    async def generate(self, task_id):
        if self.get(task_id)['state'] != 'queued':
            return
        with closing(self.b['db']()) as db:
            raw = db.execute('SELECT request_json FROM developer_tasks WHERE id=?', (task_id,)).fetchone()[0]
        request = TaskRequest.model_validate_json(raw)
        info = await self.model_info(request.model)
        if not info['model_context_limit'] or request.context > info['model_context_limit']:
            raise ValueError('Model context metadata changed before task execution.')
        self.update(task_id, state='running', application_revision=self.b['REVISION'])
        start, first, flushed = time.monotonic(), None, time.monotonic()
        parts, terminal = [], None
        if betelgeuse_backend.enabled():
            return await self.generate_betelgeuse(task_id,request,info,start)
        payload = {'model': request.model, 'messages': [{'role': 'user', 'content': request.content}],
                   'stream': True, 'think': request.think, 'keep_alive': model_policy.keep_alive('15m'),
                   'options': {'num_ctx': request.context, 'num_predict': request.output_tokens}}
        # Jobs outlive individual MCP requests. Cancellation closes this stream.
        async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=8), trust_env=False) as client:
            async with client.stream('POST', self.b['OLLAMA'] + '/api/chat', json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    if event.get('error'):
                        raise ValueError('Ollama generation failed.')
                    delta = event.get('message', {}).get('content', '')
                    if delta:
                        if not isinstance(delta, str):
                            raise ValueError('Invalid model output.')
                        first = first if first is not None else time.monotonic() - start
                        parts.append(delta)
                        if time.monotonic() - flushed >= 0.5:
                            self.update(task_id, response=''.join(parts))
                            flushed = time.monotonic()
                    if event.get('done'):
                        terminal = event
                        break
            if not terminal or not parts or terminal.get('done_reason') not in {'stop', 'length'}:
                raise ValueError('Generation ended without a complete response.')
            observed = None
            try:
                running = await client.get(self.b['OLLAMA'] + '/api/ps', timeout=8)
                running.raise_for_status()
                observed = next((m.get('context_length') for m in running.json()['models']
                                 if m.get('name') == request.model or m.get('model') == request.model), None)
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                pass
        duration = terminal.get('eval_duration', 0)
        metrics = {'ttft_s': first, 'wall_s': time.monotonic() - start,
                   'tokens': terminal.get('eval_count'), 'prompt_tokens': terminal.get('prompt_eval_count'),
                   'tps': terminal.get('eval_count', 0) * 1e9 / duration if duration else None,
                   'load_s': terminal.get('load_duration', 0) / 1e9,
                   'done_reason': terminal['done_reason'], 'truncated': terminal['done_reason'] == 'length',
                   'requested_context': request.context, 'observed_context': observed,
                   'context_verified': type(observed) is int and observed >= request.context,
                   'model_context_limit': info['model_context_limit']}
        self.update(task_id, response=''.join(parts), metrics_json=json.dumps(metrics))
        if type(observed) is int and observed < request.context:
            raise ValueError('Ollama allocated less context than requested; output is not verified for this context.')
        self.update(task_id, state='completed')

    async def generate_betelgeuse(self,task_id,request,info,start):
        parts=[];first=None;flushed=time.monotonic();terminal=None
        messages=[{'role':'user','content':request.content}]
        async for item in model_backend.stream_turn(self.b['OLLAMA'],request,messages):
            if item['type']=='delta':
                first=first if first is not None else time.monotonic()-start
                parts.append(item['content'])
                if time.monotonic()-flushed>=0.5:
                    self.update(task_id,response=''.join(parts))
                    flushed=time.monotonic()
            elif item['type']=='model_result':
                terminal=item
        if not terminal or not parts or terminal['tool_calls'] or terminal['done_reason'] not in {'stop','length'}:
            raise ValueError('Generation ended without a complete response.')
        async with httpx.AsyncClient(timeout=8,trust_env=False) as client:
            observed=await betelgeuse_backend.context(client)
        raw=terminal['metrics'];duration=raw.get('eval_duration',0)
        metrics={'ttft_s':first,'wall_s':time.monotonic()-start,
                 'tokens':raw.get('eval_count'),'prompt_tokens':raw.get('prompt_eval_count'),
                 'tps':raw.get('eval_count',0)*1e9/duration if duration else None,
                 'load_s':None,'done_reason':terminal['done_reason'],
                 'truncated':terminal['done_reason']=='length',
                 'requested_context':request.context,'observed_context':observed,
                 'context_verified':observed>=request.context,
                 'model_context_limit':info['model_context_limit'],'provider':'betelgeuse'}
        self.update(task_id,response=''.join(parts),metrics_json=json.dumps(metrics))
        if observed<request.context:
            raise ValueError('Betelgeuse runtime context is smaller than requested.')
        self.update(task_id,state='completed')

    async def loop(self):
        while True:
            with closing(self.b['db']()) as db:
                row = db.execute("SELECT id FROM developer_tasks WHERE state='queued' ORDER BY created,id LIMIT 1").fetchone()
            if not row:
                await asyncio.sleep(0.2)
                continue
            self.active_id = row['id']
            self.inference = asyncio.create_task(self.run(self.active_id))
            try:
                await self.inference
            except asyncio.CancelledError:
                if self.get(self.active_id)['state'] == 'running':
                    self.update(self.active_id, state='interrupted' if self.stopping else 'cancelled',
                                error='Service stopped during generation.' if self.stopping else None)
                if self.stopping:
                    raise
            except Exception:
                self.update(self.active_id, state='failed', error='Generation failed. Inspect desktop Ollama, model capacity, and requested settings.')
            finally:
                self.active_id = self.inference = None


def install(app, backend):
    tasks = Tasks(backend)
    app.state.developer_tasks = tasks
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            tasks.stopping = False
            tasks.initialize()
            tasks.worker = asyncio.create_task(tasks.loop())
            try:
                yield
            finally:
                tasks.stopping = True
                tasks.worker.cancel()
                with suppress(asyncio.CancelledError):
                    await tasks.worker
    app.router.lifespan_context = lifespan
    protected = [Depends(backend['auth'])]

    @app.get('/api/dev/capabilities', dependencies=protected)
    async def capabilities():
        default_context=generation_budget.server_cap()
        return {'api_version': 1, 'revision': backend['REVISION'], 'default_model': 'qwen4:latest',
                'default_context': default_context, 'maximum_context': MAX_CONTEXT, 'default_output_tokens': default_context//2,
                'persistent_jobs': True, 'serialized_inference': True, 'code_execution': False}

    @app.post('/api/dev/model-info', dependencies=protected)
    async def model_info(request: ModelRequest):
        return await tasks.model_info(request.model)

    @app.post('/api/dev/tasks', dependencies=protected, status_code=202)
    async def start_task(request: TaskRequest):
        return await tasks.enqueue(request)

    @app.get('/api/dev/tasks/{task_id}', dependencies=protected)
    async def get_task(task_id: str):
        return tasks.get(task_id)

    @app.post('/api/dev/tasks/{task_id}/cancel', dependencies=protected)
    async def cancel_task(task_id: str):
        return tasks.cancel(task_id)
