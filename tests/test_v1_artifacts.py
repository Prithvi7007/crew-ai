"""Immutable artifact delivery from actual durable receipt bytes."""
import base64
import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime,timezone
from fastapi import HTTPException
from crew_core.contracts import Scope,TurnRequest
from v1_migrations import migrate,accept_turn
import workspace_store
import agent_ledger
import artifact_store


class Artifacts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.row_factory=sqlite3.Row
        self.c.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.c.close)
        self.c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY,title TEXT NOT NULL,model TEXT NOT NULL,updated REAL NOT NULL);'
            'CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,role TEXT NOT NULL,content TEXT NOT NULL);')
        import research_store
        research_store.schema(self.c)
        workspace_store.schema(self.c);agent_ledger.schema(self.c);migrate(self.c)
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='actor',permission_version='review')
        accept_turn(self.c,self.scope,TurnRequest(client_request_id='request',mode='standard',user_text='Export'),existing_run_id='run')
        self.c.execute("""INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
            VALUES ('run','key','fingerprint','personal','{}','{}','running',1,1)""")
        self.c.commit()

    def save(self,blocks):
        raw={'kind':'mcp','server_id':'provider','tool_name':'export','risk':'read',
             'schema_digest':'1'*64,'connector_revision':'c','grant_revision':'g',
             'result':{'isError':False,'content':blocks}}
        with self.c:
            agent_ledger.claim(self.c,'run','op',{'fixture':True})
            agent_ledger.complete(self.c,'run','op',raw)

    async def materialize(self):
        prepared=await artifact_store.prepare(self.c,self.scope,'run')
        with self.c:artifact_store.commit(self.c,prepared)
        return [a for a,_ in prepared]

    async def test_embedded_bytes_same_hash_and_history_access(self):
        data=b'a,b\n1,2\n'
        self.save([{'type':'resource','resource':{'uri':'resource://local/report.csv','mimeType':'text/csv','blob':base64.b64encode(data).decode()}}])
        one,=await self.materialize()
        self.assertEqual(one.lifecycle,'ready')
        self.assertEqual(one.sha256,hashlib.sha256(data).hexdigest())
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,one.artifact_id)[1],data)
        self.assertEqual((await self.materialize())[0].artifact_id,one.artifact_id)
        for wrong in (self.scope.model_copy(update={'actor_id':'other'}),self.scope.model_copy(update={'profile_id':'secondary'}),self.scope.model_copy(update={'project_id':'other'})):
            with self.assertRaises(HTTPException) as exc:artifact_store.open_ready(self.c,wrong,one.artifact_id)
            self.assertEqual(exc.exception.status_code,404)

    async def test_link_is_unavailable_never_fetch(self):
        self.save([{'type':'resource_link','name':'report.pdf','uri':'http://127.0.0.1/private','mimeType':'application/pdf'}])
        one,=await self.materialize()
        self.assertEqual(one.lifecycle,'unavailable')
        with self.assertRaises(HTTPException):artifact_store.open_ready(self.c,self.scope,one.artifact_id)

    async def test_malformed_bytes_and_filename_quarantined(self):
        self.save([{'type':'resource','resource':{'uri':'resource://local/bad.pdf','mimeType':'application/pdf','blob':base64.b64encode(b'not PDF').decode()}},
            {'type':'resource','resource':{'uri':'resource://local/bad%2Fname.csv','mimeType':'text/csv','blob':'invalid!'}}])
        records=await self.materialize()
        self.assertTrue(all(a.lifecycle=='quarantined' for a in records))

    async def test_changed_receipt_never_served(self):
        self.save([{'type':'resource','resource':{'uri':'resource://local/file.txt','mimeType':'text/plain','blob':'aGVsbG8='}}])
        one,=await self.materialize()
        self.c.execute("UPDATE tool_operations SET result_json='{}'")
        with self.assertRaises(HTTPException):artifact_store.open_ready(self.c,self.scope,one.artifact_id)

    async def test_authenticated_same_origin_download_returns_exact_bytes(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from fastapi import FastAPI,Header
        from fastapi.testclient import TestClient
        import artifact_api
        self.save([{'type':'resource','resource':{'uri':'resource://local/file.txt','mimeType':'text/plain','blob':'aGVsbG8='}}])
        one,=await self.materialize()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'copy.db'
            with closing(sqlite3.connect(path)) as target:self.c.backup(target)
            def db():
                conn=sqlite3.connect(path)
                conn.row_factory=sqlite3.Row
                conn.execute('PRAGMA foreign_keys=ON')
                return conn
            async def auth(authorization:str|None=Header(None)):
                if authorization!='test-only':raise HTTPException(401,'Unauthorized')
            app=FastAPI()
            artifact_api.install(app,{'auth':auth,'db':db,'USERNAME':'fixture'})
            with patch.object(workspace_store,'host_v1_scope',side_effect=lambda c,p,u:self.scope.model_copy(update={'project_id':p})):
                client=TestClient(app)
                url=f'/api/artifacts/{one.artifact_id}/download'
                self.assertEqual(client.get(url).status_code,401)
                reply=client.get(url,headers={'Authorization':'test-only'})
                self.assertEqual(reply.status_code,200)
                self.assertEqual(reply.content,b'hello')
                self.assertEqual(reply.headers['Content-Disposition'],"attachment; filename*=UTF-8''file.txt")
                self.assertEqual(client.get(url+'?project_id=other',headers={'Authorization':'test-only'}).status_code,404)
                reuse=url.replace('/download','/reuse')
                headers={'Authorization':'test-only'}
                self.assertEqual(client.post(reuse).status_code,401)
                self.assertEqual(client.post(reuse+'?project_id=other',headers=headers).status_code,404)
                first=client.post(reuse,headers=headers)
                self.assertEqual(first.status_code,200,first.text)
                fid=first.json()['id']
                self.assertEqual(client.post(reuse,headers=headers).json()['id'],fid)
                with closing(db()) as conn,conn:
                    workspace_store.owns(conn,'file',fid,'personal')
                    self.assertEqual(conn.execute('SELECT data FROM research_files WHERE id=?',(fid,)).fetchone()[0],b'hello')
                    conn.execute('DELETE FROM research_files WHERE id=?',(fid,))
                self.assertEqual(client.post(reuse,headers=headers).status_code,409)

    async def test_python_receipt_is_canonical_verified_output(self):
        data=b'category,value\na,42\n'
        raw={'kind':'python','binding':{'name':'run_python','schema_digest':'2'*64,
            'permission_version':self.scope.permission_version},'result':{'exit_code':0,'timed_out':False,'artifacts':[
            {'name':'analysis.csv','size':len(data),'sha256':hashlib.sha256(data).hexdigest(),'data':base64.b64encode(data).decode()}]}}
        with self.c:
            agent_ledger.claim(self.c,'run','python-op',{'fixture':True})
            agent_ledger.complete(self.c,'run','python-op',raw)
        one,=await self.materialize()
        self.assertEqual(one.origin,'python')
        self.assertEqual(one.lifecycle,'ready')
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,one.artifact_id)[1],data)

    async def test_python_receipt_hash_mismatch_quarantined(self):
        raw={'kind':'python','binding':{'name':'run_python','schema_digest':'2'*64,
            'permission_version':self.scope.permission_version},'result':{'exit_code':0,'timed_out':False,'artifacts':[
            {'name':'analysis.csv','size':5,'sha256':'3'*64,'data':'aGVsbG8='}]}}
        with self.c:
            agent_ledger.claim(self.c,'run','python-op',{'fixture':True})
            agent_ledger.complete(self.c,'run','python-op',raw)
        one,=await self.materialize()
        self.assertEqual(one.lifecycle,'quarantined')
        with self.assertRaises(HTTPException):artifact_store.open_ready(self.c,self.scope,one.artifact_id)

    async def test_active_stream_publishes_artifact_only_after_committed_download(self):
        try:
            from engine_v2 import runtime
        except ImportError:self.skipTest('Pinned LangGraph runtime required')
        from unittest.mock import AsyncMock,patch
        from types import SimpleNamespace
        from pathlib import Path
        import tempfile,copy,time
        import memory_store
        from crew_core.contracts import RunRef
        data=b'category,value\na,42\n'
        self.save([
            {'type':'resource','resource':{'uri':'resource://local/report.csv','mimeType':'text/csv','blob':base64.b64encode(data).decode()}},
            {'type':'resource_link','name':'missing.pdf','mimeType':'application/pdf','uri':'resource://local/missing.pdf'}])
        memory_store.schema(self.c);self.c.commit()
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'test.sqlite'
            with closing(sqlite3.connect(path)) as conn:self.c.backup(conn)
            def db():
                conn=sqlite3.connect(path);conn.row_factory=sqlite3.Row
                conn.execute('PRAGMA foreign_keys=ON')
                return conn
            port=runtime.Ports.__new__(runtime.Ports)
            port.b={'db':db,'USERNAME':'fixture'}
            port.project='personal';port.run_id='run';port.worker_token=None
            port.req=SimpleNamespace(content='Export',model='fixture',conversation_id=None,project_id='personal',file_ids=[])
            port.plan={'conversation_id':'test-conversation','history':[]}
            state={'answer':'Export result.', 'evidence':{'sources':[],'warnings':[],'external_attempts':[],
                'memory':{'mode':'off','warnings':[],'used':[],'episodes':[]}},
                'memory_revision':0,'metrics':{'eval_count':1,'eval_duration':1,'load_duration':1},
                'started':time.time(),'run_ref_v1':RunRef(run_id='run',scope=self.scope).model_dump(mode='json')}
            events=[]
            def writer(event):
                if event['type']=='sources' and event['evidence'].get('artifacts'):
                    with closing(db()) as conn:
                        assert conn.execute('SELECT 1 FROM run_commits WHERE run_id=?',('run',)).fetchone()
                        ready=next(a for a in event['evidence']['artifacts'] if a['lifecycle']=='ready')
                        assert artifact_store.open_ready(conn,self.scope,ready['artifact_id'])[1]==data
                events.append(copy.deepcopy(event))
            with patch.object(runtime,'get_stream_writer',return_value=writer), \
                 patch.object(workspace_store,'host_v1_scope',return_value=self.scope), \
                 patch.object(runtime.memory_context,'candidates',AsyncMock(return_value={
                     'items':[],'revision':0,'maintenance_s':0,'metrics':{},'warnings':[]})):
                await port.finalize(state)
            committed=[(i,event) for i,event in enumerate(events) if event['type']=='sources' and event['evidence'].get('artifacts')]
            self.assertEqual(len(committed),1)
            self.assertLess(committed[0][0],next(i for i,event in enumerate(events) if event['type']=='done'))
            manifest=committed[0][1]['evidence']['artifacts']
            with closing(db()) as conn:
                row=conn.execute('SELECT response,evidence_json FROM analysis_runs WHERE id=?',('run',)).fetchone()
                self.assertEqual(json.loads(row['evidence_json'])['artifacts'],manifest)
                self.assertIn('Downloadable: `report.csv`',row['response'])
                self.assertIn('Unavailable: `missing.pdf`',row['response'])
