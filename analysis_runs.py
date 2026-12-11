"""Durable, project-scoped analysis queue. Execution reuses the one chat inference slot."""
import asyncio
import hashlib
import json
import time
from contextlib import aclosing, asynccontextmanager, closing, suppress
from uuid import uuid4

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

import workspace_store as store

TERMINAL = {'completed','failed','cancelled','interrupted'}


class Submit(BaseModel):
    request_key: str = Field(min_length=1,max_length=150)
    chat: dict
    parent_run_id: str | None = None


class Runs:
    def __init__(self,gateway):
        self.b=gateway
        self.current=None
        self.execution=None
        self.stopping=False

    def row(self,c,identifier,project_id):
        row=c.execute('SELECT * FROM analysis_runs WHERE id=? AND project_id=?',(identifier,store.key(project_id))).fetchone()
        if row is None: raise HTTPException(404,'Run not found in this project')
        return row

    def public(self,row,full=False):
        result={k:row[k] for k in ('id','project_id','state','error','conversation_id','parent_run_id','created','updated','submitted_revision','application_revision')}
        req=json.loads(row['request_json'])
        result.update(model=req['model'],title=req['content'][:100])
        if full:
            result.update(request=req,plan=json.loads(row['plan_json']),response=row['response'],
                          evidence=json.loads(row['evidence_json'] or '{}'),metrics=json.loads(row['metrics_json'] or '{}'))
        return result

    def get(self,identifier,project_id,after=0):
        with closing(self.b['db']()) as c:
            row=self.row(c,identifier,project_id)
            result=self.public(row,True)
            result['events']=[{'seq':r['seq'],**json.loads(r['payload'])} for r in c.execute(
                'SELECT seq,payload FROM analysis_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 100',(identifier,after))]
            result['last_seq']=c.execute('SELECT COALESCE(MAX(seq),0) FROM analysis_events WHERE run_id=?',(identifier,)).fetchone()[0]
            return result

    async def enqueue(self,request):
        req=self.b['Chat'].model_validate(request.chat)
        canonical=req.model_dump_json()
        fingerprint=hashlib.sha256((canonical+'\n'+str(request.parent_run_id)).encode()).hexdigest()
        with closing(self.b['db']()) as c:
            prior=c.execute('SELECT * FROM analysis_runs WHERE request_key=?',(request.request_key,)).fetchone()
            if prior:
                if prior['fingerprint']!=fingerprint:raise HTTPException(409,'This request key belongs to different run settings')
                return self.public(self.row(c,prior['id'],req.project_id),True)
        plan=await self.b['validate_chat'](req)
        identifier,now=str(uuid4()),time.time()
        with closing(self.b['db']()) as c,c:
            # Recheck membership after the asynchronous model lookup; freeze can precede a concurrent delete.
            store.project(c,req.project_id)
            if request.parent_run_id:
                parent=self.row(c,request.parent_run_id,req.project_id)
                if parent['state'] not in TERMINAL:raise HTTPException(409,'Wait for or cancel the previous run before retrying')
            if req.conversation_id:store.owns(c,'conversation',req.conversation_id,req.project_id)
            for fid in req.file_ids:store.owns(c,'file',fid,req.project_id)
            # Store only the bounded, actually selected history, with explicit omission counts.
            try:plan['history'],plan['history_omitted']=store.history(c,req.conversation_id,req,plan['instructions'])
            except ValueError as error:raise HTTPException(413,str(error)) from None
            c.execute('''INSERT OR IGNORE INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated,submitted_revision,parent_run_id)
                VALUES (?,?,?,?,?,?,'queued',?,?,?,?)''',
                (identifier,request.request_key,fingerprint,store.key(req.project_id),canonical,json.dumps(plan,ensure_ascii=False),now,now,self.b['REVISION'],request.parent_run_id))
            prior=c.execute('SELECT * FROM analysis_runs WHERE request_key=?',(request.request_key,)).fetchone()
            if prior['fingerprint']!=fingerprint:raise HTTPException(409,'This request key belongs to different run settings')
            return self.public(prior,True)

    def flush(self,identifier,events,updates):
        if not events and not updates:return
        with closing(self.b['db']()) as c,c:
            c.executemany('INSERT INTO analysis_events VALUES (?,?,?)',[(identifier,n,json.dumps(item,ensure_ascii=False)) for n,item in events])
            if updates:
                assignments=','.join(k+'=?' for k in updates)
                c.execute('UPDATE analysis_runs SET '+assignments+',updated=? WHERE id=?',(*updates.values(),time.time(),identifier))
        events.clear();updates.clear()

    async def execute(self,identifier):
        with closing(self.b['db']()) as c,c:
            row=c.execute('SELECT * FROM analysis_runs WHERE id=?',(identifier,)).fetchone()
            if row is None or row['state']!='queued':return
            c.execute("UPDATE analysis_runs SET state='running',application_revision=?,updated=? WHERE id=?",(self.b['REVISION'],time.time(),identifier))
        req=self.b['Chat'].model_validate_json(row['request_json'])
        plan=json.loads(row['plan_json'])
        events=[];updates={};seq=0;last=time.monotonic();response='';evidence={};done=False
        try:
            result=await self.b['chat_response'](req,plan)
            async with aclosing(result.body_iterator) as stream:
                async for raw in stream:
                    item=json.loads(raw);seq+=1;events.append((seq,item))
                    kind=item['type']
                    if kind=='delta':response+=item['content'];updates['response']=response
                    elif kind=='sources':evidence.update(item['evidence'])
                    elif kind=='tool_result':evidence.setdefault('python',[]).append(item['result'])
                    elif kind=='context':evidence['context']=item['allocation']
                    elif kind=='done':
                        done=True;updates.update(state='completed',conversation_id=item['conversation_id'],metrics_json=json.dumps(item['metrics']))
                    elif kind=='error':updates.update(state='failed',error=str(item.get('message','Generation failed')))
                    elif kind=='cancelled':updates.update(state='cancelled',error=item.get('message'))
                    if kind in {'sources','tool_result','context'}:updates['evidence_json']=json.dumps(evidence,ensure_ascii=False)
                    if time.monotonic()-last>=.25 or kind in {'done','error','cancelled'}:
                        self.flush(identifier,events,updates);last=time.monotonic()
            if not done and 'state' not in updates:
                with closing(self.b['db']()) as c:
                    state=c.execute('SELECT state FROM analysis_runs WHERE id=?',(identifier,)).fetchone()[0]
                if state not in TERMINAL:updates.update(state='failed',error='Generation ended without a final result')
        except asyncio.CancelledError:
            updates.update(state='interrupted' if self.stopping else 'cancelled',error='Execution stopped; partial output retained. Retry explicitly to start a new run.')
        except Exception:
            updates.update(state='failed',error='Analysis failed; partial output retained. Inspect the run and retry explicitly.')
        finally:
            self.flush(identifier,events,updates)

    async def worker(self):
        while not self.stopping:
            with closing(self.b['db']()) as c:
                row=c.execute("SELECT id FROM analysis_runs WHERE state='queued' ORDER BY created,id LIMIT 1").fetchone()
            if not row:
                await asyncio.sleep(.2);continue
            self.current=row[0]
            self.execution=asyncio.create_task(self.execute(self.current))
            try:await self.execution
            except asyncio.CancelledError:
                if self.stopping:raise
                # An execution can be cancelled before its first step; never kill the queue.
                with closing(self.b['db']()) as c,c:
                    c.execute("UPDATE analysis_runs SET state='cancelled',updated=? WHERE id=? AND state IN ('queued','running')",(time.time(),self.current))
            finally:self.execution=None;self.current=None

    async def cancel(self,identifier,project_id):
        with closing(self.b['db']()) as c,c:
            row=self.row(c,identifier,project_id)
            if row['state'] in TERMINAL:return self.public(row)
            if row['state']=='queued' or identifier!=self.current:
                c.execute("UPDATE analysis_runs SET state='cancelled',updated=? WHERE id=?",(time.time(),identifier))
                return {'id':identifier,'state':'cancelled'}
        task=self.execution
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):await task
        return self.get(identifier,project_id)


def install(app,gateway):
    manager=Runs(gateway);app.state.analysis_runs=manager
    previous=app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            manager.stopping=False
            with closing(gateway['db']()) as c,c:
                c.execute("UPDATE analysis_runs SET state='interrupted',error='Server restarted during execution. Retry explicitly; Python was not replayed.',updated=? WHERE state='running'",(time.time(),))
            worker=asyncio.create_task(manager.worker())
            try:yield
            finally:
                manager.stopping=True
                if manager.execution:manager.execution.cancel()
                worker.cancel()
                with suppress(asyncio.CancelledError):await worker
    app.router.lifespan_context=lifespan
    protected=[Depends(gateway['auth'])]

    @app.post('/api/runs',dependencies=protected)
    async def submit(req:Submit):
        from pydantic import ValidationError
        try:return await manager.enqueue(req)
        except ValidationError as error:raise HTTPException(422,json.loads(error.json())) from None

    @app.get('/api/runs',dependencies=protected)
    async def listing(project_id:str|None=None):
        with closing(gateway['db']()) as c:
            store.project(c,project_id)
            return [manager.public(r) for r in c.execute('SELECT * FROM analysis_runs WHERE project_id=? ORDER BY created DESC,id',(store.key(project_id),))]

    @app.get('/api/runs/compare',dependencies=protected)
    async def compare(left:str,right:str,project_id:str|None=None):
        with closing(gateway['db']()) as c:
            rows=[manager.public(manager.row(c,i,project_id),True) for i in (left,right)]
        return {'runs':rows,'note':'Compare recorded settings, code, evidence and outputs. No automatic quality score is assigned.'}

    @app.get('/api/runs/{identifier}',dependencies=protected)
    async def get(identifier:str,project_id:str|None=None,after:int=0):
        if after<0:raise HTTPException(422,'Event cursor must be nonnegative')
        return manager.get(identifier,project_id,after)

    @app.post('/api/runs/{identifier}/cancel',dependencies=protected)
    async def cancel(identifier:str,project_id:str|None=None):return await manager.cancel(identifier,project_id)
