"""Deterministic scheduler/storage tests; the shared analysis queue is simulated."""
import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import scheduled_tasks as tasks
import workspace_store


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


class FakeQueue:
    """Commit the same request-key unique row that the real Runs.enqueue owns."""
    def __init__(self,db):
        self.db=db
        self.calls=[]
        self.failure=None
        self.crash_after_commit=False

    async def enqueue(self,request):
        self.calls.append(request)
        if self.failure is not None:
            raise HTTPException(self.failure,'simulated provider error')
        req=request.chat
        assert req['execution_engine']=='v2'
        assert req['tool_mode']=='auto'
        assert req['generation_mode']=='auto'
        assert req['context_mode']=='summary'
        assert 'file_ids' not in req
        with closing(self.db()) as c,c:
            c.execute("""INSERT OR IGNORE INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                VALUES (?,?,?,?,?,?,'queued',?,?)""",
                (str(uuid4()),request.request_key,'test',req['project_id'],json.dumps(req),
                 '{}',time.time(),time.time()))
            row=c.execute('SELECT id FROM analysis_runs WHERE request_key=?',(request.request_key,)).fetchone()
        if self.crash_after_commit:
            raise asyncio.CancelledError()
        return {'id':row['id']}


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'tasks.sqlite'
        self.now=stamp('2026-01-01T09:00:00')
        with closing(self.db()) as c,c:
            # The project schema references these tables in the real gateway.
            c.execute('CREATE TABLE conversations (id TEXT PRIMARY KEY)')
            c.execute('CREATE TABLE research_files (id TEXT PRIMARY KEY)')
            workspace_store.schema(c)
            tasks.schema(c)
            self.other=workspace_store.create(c,'Scoped')['id']
        self.queue=FakeQueue(self.db)
        self.manager=tasks.Tasks({'db':self.db},self.queue,SimpleNamespace)

    def db(self):
        c=sqlite3.connect(self.path)
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        return c

    def create(self,kind='once',project='personal',**kwargs):
        schedule={'kind':kind,'timezone':'UTC','time':'10:00'}
        if kind=='once':schedule['date']='2026-01-01'
        if kind=='weekly':schedule['weekday']=3
        body=dict(title='Daily briefing',prompt='Summarize project developments',model='fixture',project_id=project,
                  schedule=schedule,**kwargs)
        return self.manager.create(tasks.TaskCreate.model_validate(body),self.now)

    def tick(self,now):
        asyncio.run(self.manager.tick(now))

    def current(self,task,project='personal'):
        return self.manager.history(task['id'],project)['runs'][0]

    def test_once_persists_and_restart_never_replays_acknowledgement_gap(self):
        task=self.create()
        self.assertEqual(task['next_run_at'],self.now+3600)
        self.tick(self.now)
        self.assertEqual(self.manager.history(task['id'],'personal')['runs'],[])
        self.queue.crash_after_commit=True
        with self.assertRaises(asyncio.CancelledError):
            self.tick(self.now+3600)
        first=self.current(task)
        self.assertEqual(first['status'],'queued')
        self.assertEqual(first['attempts'],1)
        # Simulate restart after Runs.enqueue committed but before scheduler ack.
        self.manager=tasks.Tasks({'db':self.db},self.queue,SimpleNamespace)
        self.queue.crash_after_commit=False
        self.tick(self.now+4200)
        second=self.current(task)
        self.assertEqual(first['analysis_run_id'],second['analysis_run_id'])
        self.assertEqual(len(self.queue.calls),1)
        self.assertEqual(len(self.manager.history(task['id'],'personal')['runs']),1)
        self.assertIsNone(self.manager.list('personal')['tasks'][0]['next_run_at'])

    def test_offline_retry_persistent_and_overlap_coalesced(self):
        task=self.create('daily')
        self.queue.failure=503
        due=self.now+3600
        self.tick(due)
        first=self.current(task)
        self.assertEqual(first['status'],'waiting_provider')
        self.assertEqual(first['next_attempt_at'],due+60)
        self.assertIsNone(first['analysis_run_id'])
        self.manager=tasks.Tasks({'db':self.db},self.queue,SimpleNamespace)
        self.tick(due+5)
        self.assertEqual(len(self.queue.calls),1)
        self.tick(due+3*86400)
        offline=self.current(task)
        self.assertEqual(offline['id'],first['id'])
        self.assertEqual(offline['skipped_count'],3)
        self.assertEqual(len(self.manager.history(task['id'],'personal')['runs']),1)
        self.queue.failure=None
        self.tick(offline['next_attempt_at'])
        final=self.current(task)
        self.assertEqual(final['status'],'queued')
        self.assertEqual(final['attempts'],3)
        self.assertEqual(len({call.request_key for call in self.queue.calls}),1)
        with closing(self.db()) as c,c:
            c.execute("UPDATE analysis_runs SET state='awaiting_approval' WHERE id=?",(final['analysis_run_id'],))
        self.tick(due+4*86400)
        self.assertEqual(self.current(task)['status'],'awaiting_approval')
        self.assertEqual(self.current(task)['skipped_count'],4)
        self.assertEqual(len(self.queue.calls),3)
        with closing(self.db()) as c,c:
            c.execute("UPDATE analysis_runs SET state='completed' WHERE id=?",(final['analysis_run_id'],))
        self.tick(due+5*86400)
        self.assertEqual(len(self.manager.history(task['id'],'personal')['runs']),2)

    def test_downtime_materializes_only_latest_due_slot(self):
        task=self.create('daily')
        self.tick(self.now+4*86400+3600)
        occurrence=self.current(task)
        self.assertEqual(occurrence['due_at'],self.now+4*86400+3600)
        self.assertEqual(occurrence['skipped_count'],4)
        self.assertEqual(self.manager.list('personal')['tasks'][0]['next_run_at'],self.now+5*86400+3600)
        self.assertEqual(len(self.queue.calls),1)

    def test_pause_prevents_dispatch_then_resume_original_occurrence(self):
        task=self.create()
        self.queue.failure=503
        self.tick(self.now+3600)
        first=self.current(task)
        self.manager.patch(task['id'],'personal',tasks.TaskPatch(enabled=False),self.now+3601)
        self.queue.failure=None
        self.tick(self.now+4000)
        self.assertEqual(len(self.queue.calls),1)
        self.manager.patch(task['id'],'personal',tasks.TaskPatch(enabled=True),self.now+4000)
        self.tick(self.now+4000)
        self.assertEqual(self.current(task)['id'],first['id'])
        self.assertEqual(self.current(task)['status'],'queued')
        self.assertEqual(len(self.queue.calls),2)

    def test_edit_schedule_cancels_undispatched_immutable_occurrence(self):
        task=self.create()
        self.queue.failure=503
        self.tick(self.now+3600)
        old=self.current(task)
        self.manager.patch(task['id'],'personal',tasks.TaskPatch(
            prompt='New prompt',schedule=tasks.Schedule(kind='once',date='2026-01-02',time='10:00',timezone='UTC')),
            self.now+3601)
        self.assertEqual(self.current(task)['status'],'cancelled')
        self.queue.failure=None
        self.tick(self.now+86400+3600)
        new=self.current(task)
        self.assertNotEqual(new['id'],old['id'])
        self.assertEqual(self.queue.calls[-1].chat['content'],'New prompt')

    def test_prompt_and_model_edit_cancels_waiting_occurrence_not_future_schedule(self):
        task=self.create('daily')
        self.queue.failure=503
        self.tick(self.now+3600)
        old=self.current(task)
        revised=self.manager.patch(task['id'],'personal',tasks.TaskPatch(prompt='Updated prompt',model='updated'),
                                   self.now+3601)
        self.assertEqual(revised['last_run']['status'],'cancelled')
        self.assertIn('changed before dispatch',revised['last_run']['error'])
        self.assertEqual(revised['next_run_at'],self.now+86400+3600)
        self.queue.failure=None
        self.tick(self.now+4000)
        self.assertEqual(len(self.queue.calls),1)
        with self.assertRaises(HTTPException):
            self.manager.retry(task['id'],old['id'],'personal',self.now+4000)
        self.tick(self.now+86400+3600)
        self.assertEqual(self.current(task)['status'],'queued')
        self.assertEqual(self.queue.calls[-1].chat['content'],'Updated prompt')
        self.assertEqual(self.queue.calls[-1].chat['model'],'updated')

    def test_edit_due_once_without_new_schedule_requires_explicit_reschedule(self):
        task=self.create()
        self.queue.failure=400
        self.tick(self.now+3600)
        self.assertEqual(self.current(task)['status'],'failed')
        revised=self.manager.patch(task['id'],'personal',tasks.TaskPatch(model='new-model'),self.now+3601)
        self.assertIsNone(revised['next_run_at'])
        self.assertEqual(revised['last_run']['status'],'cancelled')
        self.assertIn('future date and time',revised['last_run']['error'])
        self.queue.failure=None
        self.tick(self.now+2*86400)
        self.assertEqual(len(self.queue.calls),1)

    def test_title_edit_does_not_cancel_waiting_occurrence(self):
        task=self.create()
        self.queue.failure=503
        self.tick(self.now+3600)
        old=self.current(task)
        self.manager.patch(task['id'],'personal',tasks.TaskPatch(title='New title'),self.now+3601)
        self.assertEqual(self.current(task)['id'],old['id'])
        self.assertEqual(self.current(task)['status'],'waiting_provider')

    def test_explicit_retry_does_not_duplicate_already_queued_run(self):
        task=self.create()
        self.queue.failure=400
        self.tick(self.now+3600)
        failure=self.current(task)
        self.assertEqual(failure['status'],'failed')
        self.assertIsNone(failure['next_attempt_at'])
        self.manager.retry(task['id'],failure['id'],'personal',self.now+3601)
        self.queue.failure=None
        self.tick(self.now+3601)
        final=self.current(task)
        self.assertEqual(final['status'],'queued')
        self.assertEqual(final['id'],failure['id'])
        with self.assertRaises(HTTPException) as rejected:
            self.manager.retry(task['id'],failure['id'],'personal',self.now+3602)
        self.assertEqual(rejected.exception.status_code,409)

    def test_project_scope_delete_and_graceful_history(self):
        task=self.create(project=self.other)
        self.assertEqual(self.manager.list(None),{'tasks':[]})
        with self.assertRaises(HTTPException) as rejected:
            self.manager.history(task['id'],'personal')
        self.assertEqual(rejected.exception.status_code,404)
        self.tick(self.now+3600)
        self.manager.delete(task['id'],self.other,self.now+3601)
        self.assertEqual(self.manager.list(self.other),{'tasks':[]})
        self.assertEqual(self.current(task,self.other)['status'],'queued')
        self.tick(self.now+2*86400)
        self.assertEqual(len(self.queue.calls),1)
        with closing(self.db()) as c,c:
            c.execute('DELETE FROM projects WHERE id=?',(self.other,))
            self.assertEqual(c.execute('SELECT count(*) FROM scheduled_tasks').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM scheduled_task_occurrences').fetchone()[0],0)
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_auth_scope_and_draft_routes(self):
        def auth(x_test_auth:str=Header(default='')):
            if x_test_auth!='operator':
                raise HTTPException(401,'authentication required')
        app=FastAPI()
        app.state.analysis_runs=self.queue
        tasks.install(app,{'db':self.db,'auth':auth})
        c=TestClient(app)
        self.assertEqual(c.get('/api/tasks').status_code,401)
        headers={'X-Test-Auth':'operator'}
        draft=c.post('/api/tasks/draft',json={'request':'Review my project every Tuesday at 9am',
                     'timezone':'America/New_York','project_id':self.other,'model':'fixture'},headers=headers)
        self.assertEqual(draft.status_code,200,draft.text)
        body=draft.json()['draft']
        self.assertEqual(body['schedule']['weekday'],1)
        self.assertEqual(c.get('/api/tasks',params={'project_id':self.other},headers=headers).json(),{'tasks':[]})
        created=c.post('/api/tasks',json=body,headers=headers)
        self.assertEqual(created.status_code,201,created.text)
        self.assertEqual(c.get('/api/tasks',headers=headers).json(),{'tasks':[]})
        identifier=created.json()['id']
        url='/api/tasks/'+identifier
        self.assertEqual(c.patch(url,json={'enabled':False},headers=headers).status_code,404)
        scoped={'project_id':self.other}
        self.assertEqual(c.patch(url,json={'enabled':False},params=scoped,headers=headers).json()['enabled'],False)
        self.assertEqual(c.get(url+'/runs',params=scoped,headers=headers).json(),{'runs':[]})
        self.assertEqual(c.delete(url,params=scoped,headers=headers).status_code,200)

    def test_lifespan_scheduler_runs_due_job_without_client_request(self):
        app=FastAPI()
        app.state.analysis_runs=self.queue
        tasks.install(app,{'db':self.db,'auth':lambda:None})
        # Task already persisted from the previous process; no HTTP trigger.
        self.create()
        with TestClient(app):
            for _ in range(100):
                if self.queue.calls:break
                time.sleep(.02)
            self.assertEqual(len(self.queue.calls),1)


class RealQueueIntegration(unittest.TestCase):
    def test_due_task_uses_real_app_queue_and_v2_frozen_plan(self):
        import app as a

        calls=[]
        async def models():
            return [{'name':'fixture'}]
        async def model_info(_model):
            return {'model_context_limit':4096}
        async def simulated_v2_events(gateway,req,plan,run_id,saver,*,worker_token):
            # Keep a real Runs worker, real queue insert and frozen plan;
            # simulate only V2 graph output, never a provider or connector.
            from run_scheduler import assert_claim
            assert worker_token
            with closing(gateway['db']()) as c:
                assert_claim(c,run_id,worker_token)
            calls.append((req,plan,run_id,saver,worker_token))
            async with gateway['lock']:
                yield {'type':'delta','content':'Scheduled synthetic result'}
                yield {'type':'done','conversation_id':plan['conversation_id'],'metrics':{'workflow':'langgraph-v2'}}

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'CREW_ENGINE':'v2'}), \
                patch.object(a,'DB',Path(tmp)/'chat.db'), patch.object(a,'PASSWORD','test-password-long-enough'), \
                patch.object(a,'lock',asyncio.Lock()), patch.object(a,'models',models), \
                patch.object(a.app.state.developer_tasks,'model_info',model_info), \
                patch.object(a.engine_v2_runtime,'available',return_value=True), \
                patch.object(a.engine_v2_runtime,'events',simulated_v2_events):
            due=datetime.now(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=2)
            manager=a.app.state.scheduled_tasks
            task=manager.create(tasks.TaskCreate(
                title='Scheduled synthetic analysis',prompt='Summarize test data',model='fixture',
                schedule=tasks.Schedule(kind='once',timezone='UTC',date=due.date().isoformat(),
                                        time=due.strftime('%H:%M'))),due.timestamp()-60)
            # Scheduler and analysis worker execute from persisted data without
            # an HTTP trigger, browser or a second inference engine.
            with TestClient(a.app) as client:
                for _ in range(200):
                    with closing(a.db()) as c:
                        run=c.execute('SELECT * FROM analysis_runs').fetchone()
                    if run is not None and run['state']=='completed':
                        break
                    time.sleep(.02)
                else:
                    self.fail('Persisted scheduled analysis did not complete in the app lifespan.')
                client.auth=(a.USERNAME,a.PASSWORD)
                history=client.get('/api/tasks/'+task['id']+'/runs').json()['runs']
                self.assertEqual(len(history),1)
                self.assertEqual(history[0]['analysis_run_id'],run['id'])
                self.assertEqual(history[0]['status'],'completed')
                self.assertEqual(run['response'],'Scheduled synthetic result')
                self.assertEqual(json.loads(run['request_json'])['context_mode'],'summary')
                plan=json.loads(run['plan_json'])
                self.assertEqual(plan['engine'],'v2')
                self.assertEqual(plan['generation']['mode'],'auto')
                self.assertEqual(plan['generation']['context_mode'],'summary')
                self.assertEqual(len(calls),1)
                self.assertIsNotNone(calls[0][3])
                self.assertTrue(calls[0][4])


class CalendarTests(unittest.TestCase):
    def test_dst_spring_forward_skips_nonexistent_recurring_slot(self):
        schedule=tasks.Schedule(kind='daily',timezone='America/New_York',time='02:30')
        after=stamp('2026-03-07T07:30:00')
        self.assertEqual(tasks.next_due(schedule,after),stamp('2026-03-09T06:30:00'))
        with self.assertRaises(ValidationError):
            tasks.Schedule(kind='once',timezone='America/New_York',time='02:30',date='2026-03-08')

    def test_dst_fall_back_first_fold_only(self):
        schedule=tasks.Schedule(kind='daily',timezone='America/New_York',time='01:30')
        first=tasks.next_due(schedule,stamp('2026-11-01T00:00:00'))
        self.assertEqual(first,stamp('2026-11-01T05:30:00'))
        self.assertEqual(tasks.next_due(schedule,first),stamp('2026-11-02T06:30:00'))

    def test_weekly_and_once_validation(self):
        schedule=tasks.Schedule(kind='weekly',timezone='Asia/Kolkata',time='09:00',weekday=0)
        self.assertEqual(tasks.next_due(schedule,stamp('2026-01-01T00:00:00')),stamp('2026-01-05T03:30:00'))
        with self.assertRaises(ValidationError):
            tasks.Schedule(kind='weekly',timezone='Not/AZone',time='09:00',weekday=0)
        with self.assertRaises(ValidationError):
            tasks.Schedule(kind='weekly',timezone='UTC',time='09:00')
        with self.assertRaises(ValidationError):
            tasks.Schedule(kind='daily',timezone='UTC',time='24:00')

    def test_draft_examples_and_ambiguous_rejection(self):
        now=stamp('2026-01-01T09:00:00')
        cases=[
            ('Summarize the news every day at 9am','daily','09:00'),
            ('Every Monday at 08:00, review the project','weekly','08:00'),
            ('Tomorrow at 10am, summarize my project','once','10:00'),
            ('On 2026-12-25 at 14:00, summarize news','once','14:00'),
            ('Summarize the news in 5 minutes','once','09:05'),
        ]
        for request,kind,clock in cases:
            with self.subTest(request=request):
                draft=tasks.draft_task(tasks.DraftRequest(request=request,timezone='UTC',model='fixture'),now)
                self.assertEqual(draft['schedule']['kind'],kind)
                self.assertEqual(draft['schedule']['time'],clock)
                self.assertEqual(draft['project_id'],'personal')
        for request in ('Summarize sometime this week','Review today at 8am','Review every day at 9am in 5 minutes'):
            with self.assertRaises(HTTPException):
                tasks.draft_task(tasks.DraftRequest(request=request,timezone='UTC',model='fixture'),now)


if __name__=='__main__':
    unittest.main()
