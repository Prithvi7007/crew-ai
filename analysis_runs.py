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
import agent_ledger
import mcp_write
import agent_workflow
from engine_v2 import runtime as engine_v2_runtime, approval_store as v2_approvals
import model_backend
import tool_routing
import memory_store
import aiosqlite
import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

TERMINAL = {'completed','failed','cancelled','interrupted'}


class Submit(BaseModel):
    request_key: str = Field(min_length=1,max_length=150)
    chat: dict
    parent_run_id: str | None = None
    chat_view: bool = False


class Runs:
    def __init__(self,gateway):
        self.b=gateway
        self.active={}
        self.tasks={}
        self.claims={}
        self.stopping=False
        self.saver=None

    @property
    def current(self):
        return next(iter(self.tasks),None)

    @property
    def execution(self):
        return self.tasks.get(self.current)

    def row(self,c,identifier,project_id):
        row=c.execute('SELECT * FROM analysis_runs WHERE id=? AND project_id=?',(identifier,store.key(project_id))).fetchone()
        if row is None: raise HTTPException(404,'Run not found in this project')
        return row

    def public(self,row,full=False):
        result={k:row[k] for k in ('id','project_id','state','error','conversation_id','parent_run_id','created','updated','submitted_revision','application_revision')}
        req=json.loads(row['request_json'])
        result.update(model=req['model'],title=req['content'][:100],chat_view=bool(json.loads(row['plan_json']).get('chat_view')))
        if full:
            result.update(request=req,plan=json.loads(row['plan_json']),response=row['response'],
                          evidence=json.loads(row['evidence_json'] or '{}'),metrics=json.loads(row['metrics_json'] or '{}'))
        if full:
            plan=result['plan']
            result['resumable']=row['state']=='interrupted' and row['application_revision']==self.b['REVISION'] and (engine_v2_runtime.v2(plan) or plan.get('workflow_version')==agent_workflow.VERSION)
            result['workflow']='langgraph-v2' if engine_v2_runtime.v2(plan) else 'langgraph' if plan.get('workflow_version') else 'legacy'
        return result

    def get(self,identifier,project_id,after=0,compact=False):
        with closing(self.b['db']()) as c:
            row=self.row(c,identifier,project_id)
            result=self.public(row,True)
            unknown=agent_ledger.unknown(c,identifier)
            result['resumable']=result['resumable'] and not unknown
            if engine_v2_runtime.v2(result['plan']):result['unknown_tool_outcome']=unknown
            if compact:
                result.pop('plan',None)
            else:
                result['events']=[{'seq':r['seq'],**json.loads(r['payload'])} for r in c.execute(
                    'SELECT seq,payload FROM analysis_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 100',(identifier,after))]
            progress=c.execute("SELECT json_extract(payload,'$.step'),seq FROM analysis_events WHERE run_id=? AND json_extract(payload,'$.type')='workflow' ORDER BY seq DESC LIMIT 1",(identifier,)).fetchone()
            # Finalization commits the saved answer and terminal state before
            # the asynchronous workflow event buffer necessarily flushes.
            # Use the authoritative commit for the stable completion milestone;
            # never invent a durable event or move the client's event cursor.
            committed=(row['state']=='completed' and c.execute(
                'SELECT 1 FROM run_commits WHERE run_id=?',(identifier,)).fetchone() is not None)
            result['progress']='Saving response and memory' if committed else progress[0] if progress else None
            # Project-scoped, durable public milestones; no model thought text,
            # arguments, raw provider output or prompt content.
            activity=c.execute("""SELECT seq,json_extract(payload,'$.step') AS step
                FROM analysis_events WHERE run_id=? AND json_extract(payload,'$.type')='workflow'
                ORDER BY seq DESC LIMIT 100""",(identifier,)).fetchall()
            result['activity']=[{'seq':r['seq'],'step':r['step']} for r in reversed(activity)
                                if isinstance(r['step'],str)]
            observed=c.execute("SELECT payload,seq FROM analysis_events WHERE run_id=? AND json_extract(payload,'$.type')='model_progress' ORDER BY seq DESC LIMIT 1",(identifier,)).fetchone()
            result['model_progress']=json.loads(observed[0]) if row['state'] not in TERMINAL and observed and (not progress or observed[1]>progress[1]) else None
            result['last_seq']=c.execute('SELECT COALESCE(MAX(seq),0) FROM analysis_events WHERE run_id=?',(identifier,)).fetchone()[0]
            return result

    async def enqueue(self,request):
        req=self.b['Chat'].model_validate(request.chat)
        canonical=req.model_dump_json()
        fingerprint=hashlib.sha256((canonical+'\n'+str(request.parent_run_id)+('\nchat-view' if request.chat_view else '')).encode()).hexdigest()
        with closing(self.b['db']()) as c:
            prior=c.execute('SELECT * FROM analysis_runs WHERE request_key=?',(request.request_key,)).fetchone()
            if prior:
                if prior['fingerprint']!=fingerprint:raise HTTPException(409,'This request key belongs to different run settings')
                return self.public(self.row(c,prior['id'],req.project_id),True)
        plan=await self.b['validate_chat'](req)
        req=tool_routing.effective(req,plan)
        identifier,now=str(uuid4()),time.time()
        if not engine_v2_runtime.v2(plan):plan['workflow_version']=agent_workflow.VERSION
        if request.chat_view:plan['chat_view']=True
        plan['conversation_id']=req.conversation_id or str(uuid4())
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
            plan['history_through']=c.execute('SELECT COALESCE(max(id),0) FROM messages WHERE conversation_id=?',(req.conversation_id or '',)).fetchone()[0]
            inserted=c.execute('''INSERT OR IGNORE INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated,submitted_revision,parent_run_id)
                VALUES (?,?,?,?,?,?,'queued',?,?,?,?)''',
                (identifier,request.request_key,fingerprint,store.key(req.project_id),canonical,json.dumps(plan,ensure_ascii=False),now,now,self.b['REVISION'],request.parent_run_id))
            prior=c.execute('SELECT * FROM analysis_runs WHERE request_key=?',(request.request_key,)).fetchone()
            if prior['fingerprint']!=fingerprint:raise HTTPException(409,'This request key belongs to different run settings')
            if inserted.rowcount==1 and engine_v2_runtime.v2(plan):
                self.record_v1_acceptance(c,request,req,plan,identifier)
            return self.public(prior,True)

    def record_v1_acceptance(self,c,request,req,plan,identifier):
        # Compatibility ingress keeps analysis_runs as the single execution ledger.
        # This is metadata bound transactionally to its exact ID, not another run.
        from datetime import datetime, timezone
        from crew_core.contracts import ObjectRef, RunEvent, TurnRequest, canonical_digest
        from crew_run_events import SqliteRunEvents
        scope=store.host_v1_scope(c,req.project_id,self.b['USERNAME'])
        selected=tuple(name for name in ('web_search','python','github')
                       if req.tool_mode!='off' and getattr(req,name))
        turn=TurnRequest(
            # Legacy request keys can contain spaces. The host still compares
            # the full original fingerprint; use an opaque stable v1 identity.
            client_request_id=canonical_digest({'legacy_key':request.request_key}),
            conversation_id=req.conversation_id,
            expected_conversation_version=plan['history_through'] if req.conversation_id else None,
            user_text=req.content,
            attachments=tuple(ObjectRef(object_id=fid,version=1,scope=scope)
                              for fid in dict.fromkeys(req.file_ids)),
            mode='smart' if req.think else 'standard',selected_tools=selected)
        events=SqliteRunEvents(c)
        ref=events.accept(scope,turn,identifier)
        events.publish(scope,RunEvent(event_id='accept',run_id=ref.run_id,
            type='run.accepted',stage='accepted',event_time=datetime.now(timezone.utc),
            safe_summary='Request accepted',correlation_id=ref.run_id))

    def flush(self,identifier,events,updates,token=None):
        if not events and not updates:return
        from run_scheduler import assert_claim
        with closing(self.b['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            assert_claim(c,identifier,token,settling=True)
            c.executemany('INSERT INTO analysis_events VALUES (?,?,?)',[(identifier,n,json.dumps(item,ensure_ascii=False)) for n,item in events])
            if not c.execute('SELECT 1 FROM run_commits WHERE run_id=?',(identifier,)).fetchone():
                assignments=','.join(k+'=?' for k in updates)
                c.execute('UPDATE analysis_runs SET '+(assignments+',' if assignments else '')+'updated=? WHERE id=?',(*updates.values(),time.time(),identifier))
        events.clear();updates.clear()

    async def execute(self,identifier):
        from run_scheduler import bind_claim,assert_claim,ClaimLost
        token=None
        with closing(self.b['db']()) as c,c:
            row=c.execute('SELECT * FROM analysis_runs WHERE id=?',(identifier,)).fetchone()
            if row is None or row['state']!='queued':return
            if c.execute("UPDATE analysis_runs SET state='running',application_revision=?,updated=? WHERE id=? AND state='queued'",(self.b['REVISION'],time.time(),identifier)).rowcount!=1:return
            plan=json.loads(row['plan_json'])
            if engine_v2_runtime.v2(plan) and c.execute('SELECT 1 FROM bai_turn_requests WHERE run_id=?',(identifier,)).fetchone():
                token=uuid4().hex
                bind_claim(c,identifier,token)
                self.claims[identifier]=token
        req=self.b['Chat'].model_validate_json(row['request_json'])
        with closing(self.b['db']()) as c:seq=c.execute('SELECT COALESCE(max(seq),0) FROM analysis_events WHERE run_id=?',(identifier,)).fetchone()[0]
        events=[];updates={};last=time.monotonic();response='';evidence={};done=False
        try:
            if plan.get('engine')=='v2' and not engine_v2_runtime.v2(plan):
                raise HTTPException(409,'Unsupported frozen Engine V2 workflow version; retry explicitly with current build.')
            if engine_v2_runtime.v2(plan) or plan.get('workflow_version')==agent_workflow.VERSION:
                if self.saver is None:raise RuntimeError('Workflow persistence is not initialized')
                async def graph_stream():
                    runner=engine_v2_runtime if engine_v2_runtime.v2(plan) else agent_workflow
                    kwargs={'worker_token':token} if engine_v2_runtime.v2(plan) and token is not None else {}
                    async for event in runner.events(self.b,req,plan,identifier,self.saver,**kwargs):yield json.dumps(event,ensure_ascii=False)
                iterator=graph_stream()
            else:
                result=await self.b['chat_response'](req,plan);iterator=result.body_iterator
            async with aclosing(iterator) as stream:
                async for raw in stream:
                    item=json.loads(raw);seq+=1;events.append((seq,item))
                    kind=item['type']
                    first_delta=kind=='delta' and not response
                    if kind=='delta':response+=item['content'];updates['response']=response
                    elif kind=='sources':evidence.update(item['evidence'])
                    elif kind=='tool_result':evidence.setdefault('python',[]).append(item['result'])
                    elif kind=='context':evidence['context']=item['allocation']
                    elif kind=='context_compaction':evidence['context_compaction']=item['report']
                    elif kind=='memory':evidence['memory']=item['memory']
                    elif kind=='approval_wait':
                        done=True;evidence.update(item['evidence']);updates.update(state='awaiting_approval',evidence_json=json.dumps(evidence,ensure_ascii=False))
                    elif kind=='done':
                        done=True;updates.update(state='completed',conversation_id=item['conversation_id'],metrics_json=json.dumps(item['metrics']))
                    elif kind=='error':updates.update(state='failed',error=str(item.get('message','Generation failed')))
                    elif kind=='cancelled':updates.update(state='cancelled',error=item.get('message'))
                    if kind in {'sources','tool_result','context','memory','context_compaction'}:updates['evidence_json']=json.dumps(evidence,ensure_ascii=False)
                    if first_delta or time.monotonic()-last>=.25 or kind in {'workflow','model_progress','tool_start','tool_result','done','error','cancelled','approval_wait'}:
                        self.flush(identifier,events,updates,token);last=time.monotonic()
            if not done and 'state' not in updates:
                with closing(self.b['db']()) as c:
                    state=c.execute('SELECT state FROM analysis_runs WHERE id=?',(identifier,)).fetchone()[0]
                if state not in TERMINAL:updates.update(state='failed',error='Generation ended without a final result')
        except ClaimLost:
            return
        except asyncio.CancelledError:
            updates.update(state='interrupted' if self.stopping else 'cancelled',error='Execution stopped; partial output retained. Retry explicitly to start a new run.')
        except model_backend.ModelFailure as error:
            seq+=1;events.append((seq,{'type':'model_failure','kind':error.kind,'stage':error.stage,'elapsed_s':error.elapsed,'status':error.status,'recoverable':error.recoverable}))
            updates.update(state='interrupted' if error.recoverable else 'failed',error=str(error)+(' Resume saved steps when available.' if error.recoverable else ' Inspect the run before retrying.'))
        except httpx.HTTPError as error:
            updates.update(state='interrupted',error=type(error).__name__+' during workflow HTTP request. Inspect the saved run before retrying.')
        except agent_ledger.UnknownToolOutcome as error:
            updates.update(state='interrupted',error=str(error))
        except HTTPException as error:
            updates.update(state='failed',error=str(error.detail))
        except Exception:
            updates.update(state='failed',error='Analysis failed; partial output retained. Inspect the run and retry explicitly.')
        finally:
            with closing(self.b['db']()) as c:
                try:assert_claim(c,identifier,token,settling=True)
                except ClaimLost:return
                committed=c.execute('SELECT 1 FROM run_commits WHERE run_id=?',(identifier,)).fetchone()
            if engine_v2_runtime.v2(plan):
                with closing(self.b['db']()) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    try:assert_claim(c,identifier,token,settling=True)
                    except ClaimLost:return
                    v2_approvals.mark_unknown(c,identifier)
                    actual=c.execute('SELECT state FROM analysis_runs WHERE id=?',(identifier,)).fetchone()[0]
                    if updates.get('state',actual) in ('failed','cancelled','completed'):v2_approvals.reject_run(c,identifier)
            if committed:updates.clear() # Final commit owns response/evidence/state atomically, even if checkpointing or a send failed.
            try:self.flush(identifier,events,updates,token)
            except ClaimLost:return

    def reap(self):
        for identifier,task in list(self.tasks.items()):
            if not task.done():continue
            self.tasks.pop(identifier)
            self.active.pop(identifier,None)
            token=self.claims.pop(identifier,None)
            if token is not None:
                from run_scheduler import assert_claim,ClaimLost
                with closing(self.b['db']()) as c:
                    try:assert_claim(c,identifier,token,settling=True)
                    except ClaimLost:continue
            if task.cancelled():
                # Cancellation before execute's very first instruction has no
                # run-finally block. Reconcile only still-open rows.
                with closing(self.b['db']()) as c,c:
                    c.execute("UPDATE analysis_runs SET state=?,updated=? WHERE id=? AND state IN ('queued','running')",
                        ('interrupted' if self.stopping else 'cancelled',time.time(),identifier))
            elif task.exception() is not None:
                # Unexpected worker errors must not strand a running row or
                # kill the other conversation. Unknown outcomes are not replayed.
                with closing(self.b['db']()) as c,c:
                    v2_approvals.mark_unknown(c,identifier)
                    c.execute("UPDATE analysis_runs SET state='interrupted',error='Worker failed; inspect saved receipts before resuming.',updated=? WHERE id=? AND state IN ('queued','running')",(time.time(),identifier))

    async def worker(self):
        import run_scheduler
        try:
            while not self.stopping:
                self.reap()
                with closing(self.b['db']()) as c,c:
                    for waiting in c.execute("SELECT id,project_id FROM analysis_runs WHERE state='awaiting_approval' AND application_revision=? AND COALESCE(json_extract(plan_json,'$.engine'),'v1')!='v2' ORDER BY updated",(self.b['REVISION'],)).fetchall():
                        if mcp_write.run_ready(c,waiting['project_id'],waiting['id']):
                            c.execute("UPDATE analysis_runs SET state='queued',response='',updated=? WHERE id=? AND state='awaiting_approval'",(time.time(),waiting['id']))
                    row=run_scheduler.choose(c,self.active,time.time())
                if row:
                    identifier=row['id']
                    self.active[identifier]=(row['engine'],row['project_id'],row['conversation_id'])
                    self.tasks[identifier]=asyncio.create_task(self.execute(identifier))
                    # Let the new task claim its durable row before admitting more.
                    await asyncio.sleep(0)
                    continue
                if self.tasks:
                    await asyncio.wait(tuple(self.tasks.values()),timeout=.2,return_when=asyncio.FIRST_COMPLETED)
                else:await asyncio.sleep(.2)
        finally:
            for task in self.tasks.values():task.cancel()
            if self.tasks:await asyncio.gather(*self.tasks.values(),return_exceptions=True)
            self.reap()

    async def cancel(self,identifier,project_id):
        with closing(self.b['db']()) as c,c:
            row=self.row(c,identifier,project_id)
            if row['state'] in TERMINAL:return self.public(row)
            task=self.tasks.get(identifier)
            if not task:
                mcp_write.reject_run(c,row['project_id'],identifier)
                v2_approvals.reject_run(c,identifier)
                v2_approvals.mark_unknown(c,identifier)
                c.execute("UPDATE analysis_runs SET state='cancelled',updated=? WHERE id=?",(time.time(),identifier))
                return {'id':identifier,'state':'cancelled'}
        task.cancel()
        with suppress(asyncio.CancelledError):await task
        with closing(self.b['db']()) as c,c:
            # Handle cancellation before the task claimed its queue row.
            c.execute("UPDATE analysis_runs SET state='cancelled',updated=? WHERE id=? AND state IN ('queued','running')",(time.time(),identifier))
        return self.get(identifier,project_id)

    async def resume(self,identifier,project_id):
        with closing(self.b['db']()) as c:
            row=self.row(c,identifier,project_id);plan=json.loads(row['plan_json'])
            if row['state']!='interrupted' or not (engine_v2_runtime.v2(plan) or plan.get('workflow_version')==agent_workflow.VERSION):
                raise HTTPException(409,'Only interrupted checkpointed runs can resume. Retry explicitly for other states.')
            if engine_v2_runtime.v2(plan):engine_v2_runtime.require_enabled()
            if row['application_revision']!=self.b['REVISION']:raise HTTPException(409,'Run began on another build. Retry with the current version.')
            if agent_ledger.unknown(c,identifier):raise HTTPException(409,'A tool outcome is unknown. Inspect it before explicitly starting a new run; resume cannot repeat it.')
            req=self.b['Chat'].model_validate_json(row['request_json'])
        checkpoint=await self.saver.aget_tuple(agent_workflow.config(identifier))
        values=checkpoint.checkpoint.get('channel_values',{}) if checkpoint else {}
        if 'memory_revision' not in values:raise HTTPException(409,'No completed context checkpoint exists. Retry as a new run.')
        if engine_v2_runtime.v2(plan):engine_v2_runtime.validate_files(self.b,req,plan)
        else:agent_workflow.validate_files(self.b,req,plan)
        with closing(self.b['db']()) as c,c:
            current=self.row(c,identifier,project_id)
            if current['state']!='interrupted':raise HTTPException(409,'Run state changed. Refresh it.')
            if memory_store.epoch(c,project_id)!=values['memory_revision']:raise HTTPException(409,'Project memory changed. Retry with current memory.')
            c.execute("UPDATE analysis_runs SET state='queued',response='',error=NULL,updated=? WHERE id=?",(time.time(),identifier))
        return self.get(identifier,project_id)

    async def purge(self,identifiers):
        if self.saver:
            for identifier in identifiers:await self.saver.adelete_thread(identifier)


def install(app,gateway):
    manager=Runs(gateway);app.state.analysis_runs=manager
    previous=app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            manager.stopping=False
            with closing(gateway['db']()) as c,c:
                c.execute("UPDATE mcp_write_proposals SET state='unknown',updated=? WHERE state='dispatching'",(time.time(),))
                for row in c.execute("SELECT id FROM analysis_runs WHERE state='running'").fetchall():v2_approvals.mark_unknown(c,row[0])
                c.execute("DELETE FROM bai_run_claims WHERE run_id IN (SELECT id FROM analysis_runs WHERE state='running')")
                c.execute("UPDATE analysis_runs SET state='interrupted',error='Server restarted during execution. Retry explicitly; Python was not replayed.',updated=? WHERE state='running'",(time.time(),))
            async with aiosqlite.connect(str(gateway['DB'].with_suffix('.graph.sqlite3'))) as conn:
                manager.saver=AsyncSqliteSaver(conn,serde=JsonPlusSerializer(allowed_msgpack_modules=[]))
                await manager.saver.setup()
                cursor=await conn.execute('SELECT DISTINCT thread_id FROM checkpoints')
                threads=[row[0] for row in await cursor.fetchall()]
                with closing(gateway['db']()) as c:known={row[0] for row in c.execute('SELECT id FROM analysis_runs')}
                await manager.purge([t for t in threads if t not in known])
                worker=asyncio.create_task(manager.worker())
                try:yield
                finally:
                    manager.stopping=True
                    worker.cancel()
                    with suppress(asyncio.CancelledError):await worker
                    manager.saver=None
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
            result=[]
            for row in c.execute('SELECT * FROM analysis_runs WHERE project_id=? ORDER BY created DESC,id',(store.key(project_id),)):
                item=manager.public(row);plan=json.loads(row['plan_json'])
                item['resumable']=row['state']=='interrupted' and row['application_revision']==gateway['REVISION'] and (engine_v2_runtime.v2(plan) or plan.get('workflow_version')==agent_workflow.VERSION) and not agent_ledger.unknown(c,row['id'])
                if engine_v2_runtime.v2(plan):item['unknown_tool_outcome']=agent_ledger.unknown(c,row['id'])
                result.append(item)
            return result

    @app.get('/api/runs/compare',dependencies=protected)
    async def compare(left:str,right:str,project_id:str|None=None):
        with closing(gateway['db']()) as c:
            rows=[manager.public(manager.row(c,i,project_id),True) for i in (left,right)]
        return {'runs':rows,'note':'Compare recorded settings, code, evidence and outputs. No automatic quality score is assigned.'}

    @app.get('/api/runs/{identifier}',dependencies=protected)
    async def get(identifier:str,project_id:str|None=None,after:int=0,compact:bool=False):
        if after<0:raise HTTPException(422,'Event cursor must be nonnegative')
        return manager.get(identifier,project_id,after,compact)

    @app.post('/api/runs/{identifier}/resume',dependencies=protected)
    async def resume(identifier:str,project_id:str|None=None):return await manager.resume(identifier,project_id)

    @app.post('/api/runs/{identifier}/cancel',dependencies=protected)
    async def cancel(identifier:str,project_id:str|None=None):return await manager.cancel(identifier,project_id)
