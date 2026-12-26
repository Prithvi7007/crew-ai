"""Source-contract qualification with synthetic ledger and HTTP fixtures; no external calls."""
import asyncio
import base64
import hashlib
import json
import sqlite3
import time
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import patch
import httpx

import agent_ledger,artifact_store,workspace_store,research_store
from crew_core.contracts import Scope,TurnRequest
from engine_v2 import approval_store,operations,provider_assets as ex,provider_exports as shared
from engine_v2.catalog import model_alias
from v1_migrations import migrate,accept_turn

class Assets(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:');self.c.row_factory=sqlite3.Row;self.c.execute('PRAGMA foreign_keys=ON');self.addCleanup(self.c.close)
        self.c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY,title TEXT NOT NULL,model TEXT NOT NULL,updated REAL NOT NULL);CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,role TEXT NOT NULL,content TEXT NOT NULL);')
        research_store.schema(self.c);workspace_store.schema(self.c);agent_ledger.schema(self.c);approval_store.schema(self.c);migrate(self.c)
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='actor',permission_version='review')
        accept_turn(self.c,self.scope,TurnRequest(client_request_id='req',mode='standard',user_text='Export'),existing_run_id='run')
        self.c.execute("INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated) VALUES ('run','key','fingerprint','personal','{}','{}','running',1,1)");self.c.commit()
        def bind(name,digit):return {'server_id':'fixture','tool_name':name,'schema_digest':digit*64,'connector_revision':'c'*64,'grant_revision':'g-'+name,'risk':'approval_required'}
        self.policy={'adapter':ex.ADAPTER,'scope':shared.scope_key(self.scope),'review_revision':'fixture','endpoint':'https://provider.example/mcp','ownership_proof':{'method':'authenticated_asset_ref_and_digest','receipt_sha256':'a'*64,'service_revision_sha256':'b'*64},'session':bind('create_session','1'),'submit':[bind('execute_code','2')],'status':bind('get_job_status','3'),'result':bind('get_job_result','4'),'asset':bind('get_artifact','5')}
        self.sid='s-'+'1'*32;self.jid='j-'+'2'*32;self.ar='ar-'+'3'*32;self.data=b'fruit,count\napples,10\npears,20\n'
        self.meta={'artifact_ref':self.ar,'session_id':self.sid,'job_id':self.jid,'name':'fruit.csv','format':'csv','kind':'artifact','size':len(self.data),'sha256':hashlib.sha256(self.data).hexdigest(),'validation':'bytes_and_digest_verified'}
        self.job={'job_id':self.jid,'session_id':self.sid,'generation':1,'type':'execute_code','state':'succeeded'}
    def save(self,role,args,d,op=None,approved=True,marker=True):
        b=self.policy[role] if role!='submit' else self.policy[role][0];op=op or role
        bind={k:b[k] for k in shared.KEYS if k!='risk'}
        result={'content':[{'type':'text','text':json.dumps(d)}],'structuredContent':d,'isError':False}
        raw={'kind':'mcp',**b,'fingerprint':operations.call_fingerprint(b['server_id'],b['tool_name'],args),'result':result}
        payload={'name':model_alias(b['server_id'],b['tool_name']),'binding':bind,'arguments':args}
        if marker:raw['asset_review']=payload['asset_review']=ex.marker(self.policy,b)
        with self.c:
            row=approval_store.ensure_pending(self.c,run_id='run',project_id='personal',operation_id=op,arguments=args,**bind)
            if approved:approval_store.decide(self.c,'run','personal',op,row['digest'],True);approval_store.claim(self.c,'run','personal',op,row['digest'])
            agent_ledger.claim(self.c,'run',op,payload);agent_ledger.complete(self.c,'run',op,raw)
            if approved:approval_store.complete(self.c,'run','personal',op,result)
    def seed(self,*,session=True,status=True,result=True,metadata=True,good=True):
        if session:self.save('session',{'request_key':'fixture'},{'session_id':self.sid,'generation':1,'state':'ready','created_at':time.time()})
        self.save('submit',{'session_id':self.sid,'expected_generation':1,'request_key':'job','code':'fixture'},{'job_id':self.jid,'session_id':self.sid,'generation':1,'state':'queued'})
        if status:self.save('status',{'job_id':self.jid},self.job)
        if result:self.save('result',{'job_id':self.jid},{**self.job,'outputs':[self.meta]})
        if metadata:self.save('asset',{'artifact_ref':self.ar},{**self.meta,'download_path':'/assets/'+self.ar if good else 'https://evil.example/take'})
    def admit(self):return ex.admit(self.c,self.scope,'run',self.policy)
    async def test_full_receipt_to_verified_download(self):
        self.seed();a,=self.admit();calls=[]
        async def target(endpoint):return 'https://203.0.113.10/mcp','provider.example'
        def transport(req):
            calls.append(req);self.assertEqual(str(req.url),'https://203.0.113.10/assets/'+self.ar)
            self.assertEqual(req.headers['host'],'provider.example');self.assertEqual(req.headers['authorization'],'Bearer fixture-secret-token')
            return httpx.Response(200,content=self.data,headers={'x-content-sha256':self.meta['sha256']})
        art=await ex.fetch_bytes(a,self.policy['endpoint'],'fixture-secret-token',target=target,client_factory=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(transport),**kw))
        self.assertEqual(len(calls),1)
        with self.c:ex.record_admission(self.c,a);ex.record_acquisition(self.c,a,art)
        raw=ex.make_receipt(a,art)
        self.assertTrue(shared.verify_parent(self.c,self.scope,'run',raw,a.op))
        prepared=await artifact_store.prepare(self.c,self.scope,'run');self.assertEqual(len(prepared),1)
        with self.c:artifact_store.commit(self.c,prepared)
        ar=prepared[0][0]
        self.assertEqual(ar.lifecycle,'ready');self.assertEqual(artifact_store.open_ready(self.c,self.scope,ar.artifact_id)[1],self.data)
    async def test_wrong_hash_or_redirect_never_acquires(self):
        self.seed();a,=self.admit()
        async def target(endpoint):return 'https://203.0.113.10/mcp','provider.example'
        for status,body,h in [(200,b'x'*len(self.data),self.meta['sha256']),(200,self.data,'f'*64),(302,self.data,self.meta['sha256'])]:
            with self.assertRaises(ValueError):
                await ex.fetch_bytes(a,self.policy['endpoint'],'fixture-secret-token',target=target,client_factory=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(status,content=body,headers={'x-content-sha256':h,'location':'https://evil.example'})),**kw))
    def test_missing_session(self):self.seed(session=False);self.assertFalse(self.admit())
    def test_missing_status(self):self.seed(status=False);self.assertFalse(self.admit())
    def test_missing_result(self):self.seed(result=False);self.assertFalse(self.admit())
    def test_missing_metadata(self):self.seed(metadata=False);self.assertFalse(self.admit())
    def test_arbitrary_url_denied(self):self.seed(good=False);self.assertFalse(self.admit())
    def test_conflicting_terminal_blocks(self):
        self.seed();self.save('status',{'job_id':self.jid},{**self.job,'state':'failed'},op='conflict')
        self.assertFalse(self.admit())
    def test_wrong_metadata_digest_blocks(self):
        self.seed(metadata=False);self.save('asset',{'artifact_ref':self.ar},{**self.meta,'sha256':'e'*64,'download_path':'/assets/'+self.ar});self.assertFalse(self.admit())
    def test_unapproved_metadata_denied(self):
        self.seed(metadata=False);self.save('asset',{'artifact_ref':self.ar},{**self.meta,'download_path':'/assets/'+self.ar},approved=False);self.assertFalse(self.admit())
    def test_no_review_marker_denied(self):
        self.seed(metadata=False);self.save('asset',{'artifact_ref':self.ar},{**self.meta,'download_path':'/assets/'+self.ar},marker=False);self.assertFalse(self.admit())
    def test_peer_scope_denied(self):
        self.seed();self.assertFalse(ex.admit(self.c,self.scope.model_copy(update={'project_id':'other'}),'run',self.policy))
    def test_malformed_metadata(self):
        for k,v in [('format',[]),('size',True),('artifact_ref','../x'),('name','../x.csv')]:
            self.assertIsNone(ex.metadata({**self.meta,k:v}))

    async def test_provider_png_enforces_bounded_nonreflecting_stream(self):
        import struct,zlib,artifact_contract
        token='fixture-secret-token'
        def chunk(kind,data):
            return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
        def png(pixels,metadata=b''):
            return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+
                    metadata+chunk(b'IDAT',zlib.compress(pixels))+chunk(b'IEND',b''))
        self.assertTrue(await artifact_contract.validate_provider_bytes('png',png(b'\0\0\0\0'),token))
        self.assertFalse(await artifact_contract.validate_provider_bytes('png',png(token.encode()),token))
        self.assertFalse(await artifact_contract.validate_provider_bytes('png',png(b'\0\0\0\0',chunk(b'zTXt',b'comment\0\0'+zlib.compress(token.encode()))),token))
        self.assertFalse(await artifact_contract.validate_provider_bytes('png',png(b'\0'*(16*1024*1024+1)),token))

    def acquisition_ports(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock, Mock
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);path=Path(tmp.name)/'ledger.db'
        with sqlite3.connect(path) as dst:self.c.backup(dst)
        def db():
            c=sqlite3.connect(path);c.row_factory=sqlite3.Row;return c
        def grant(b):
            return SimpleNamespace(tool=SimpleNamespace(server_id=b['server_id'],name=b['tool_name'],schema_digest=b['schema_digest']),connection_revision=b['connector_revision'],grant=SimpleNamespace(active=True,project_id=self.scope.project_id,revision=b['grant_revision'],risk=b['risk']))
        tools=[grant(b) for b in ex.bindings(self.policy)]
        artifact={'name':self.meta['name'],'mime':'text/csv','size':len(self.data),'sha256':self.meta['sha256'],'data':base64.b64encode(self.data).decode()}
        manager=SimpleNamespace(prepare_invoke=AsyncMock(),fetch_reviewed_asset=AsyncMock(return_value=artifact))
        ports=SimpleNamespace(b={'db':db,'USERNAME':'actor'},project='personal',run_id='run',manager=manager,view=lambda c:SimpleNamespace(tools=tools),assert_worker=Mock())
        return ports,tools,artifact

    async def test_acquisition_is_durable_and_idempotent(self):
        from contextlib import closing
        self.seed();ports,tools,_=self.acquisition_ports();a,=self.admit()
        with patch.object(ex,'load_contracts',return_value=(self.policy,)),patch.object(workspace_store,'host_v1_scope',return_value=self.scope):
            await ex.acquire_for_run(ports);await ex.acquire_for_run(ports)
        self.assertEqual(ports.manager.fetch_reviewed_asset.await_count,1)
        with closing(ports.b['db']()) as c:
            raw=json.loads(c.execute('SELECT result_json FROM tool_operations WHERE operation=?',(a.op,)).fetchone()[0])
            self.assertTrue(ex.verify_parent(c,self.scope,'run',raw,a.op))
            self.assertEqual(raw['result']['status'],'bytes_verified')

    async def test_grant_revoked_during_download_drops_bytes(self):
        from contextlib import closing
        self.seed();ports,tools,art=self.acquisition_ports();a,=self.admit()
        async def revoke(*args):
            tools[0].grant.active=False;return art
        ports.manager.fetch_reviewed_asset.side_effect=revoke
        with patch.object(ex,'load_contracts',return_value=(self.policy,)),patch.object(workspace_store,'host_v1_scope',return_value=self.scope):
            await ex.acquire_for_run(ports);await ex.acquire_for_run(ports)
        self.assertEqual(ports.manager.fetch_reviewed_asset.await_count,1)
        with closing(ports.b['db']()) as c:
            raw=json.loads(c.execute('SELECT result_json FROM tool_operations WHERE operation=?',(a.op,)).fetchone()[0])
            self.assertEqual(raw['result']['status'],'unavailable')
            self.assertNotIn('data',raw['result']['artifacts'][0])

    async def test_recovered_admission_does_not_reissue_download(self):
        from contextlib import closing
        self.seed();a,=self.admit()
        with self.c:ex.record_admission(self.c,a)
        ports,tools,_=self.acquisition_ports()
        with patch.object(ex,'load_contracts',return_value=(self.policy,)),patch.object(workspace_store,'host_v1_scope',return_value=self.scope):
            await ex.acquire_for_run(ports)
        self.assertEqual(ports.manager.fetch_reviewed_asset.await_count,0)
        with closing(ports.b['db']()) as c:
            raw=json.loads(c.execute('SELECT result_json FROM tool_operations WHERE operation=?',(a.op,)).fetchone()[0])
            self.assertEqual(raw['result']['status'],'unavailable')

    def typed_text_receipt(self,args=None,*,payload=None,mark=True):
        from engine_v2 import provider_text as typed
        args={'document_key':'doc-fixture-1'} if args is None else args
        payload={'document_key':'doc-fixture-1','markdown':'# Export\n\n| Fruit | Count |\n| --- | --- |\n| Pears | 20 |\n'} if payload is None else payload
        b={**self.policy['asset'],'tool_name':'export_docling_document_to_markdown','risk':'read'}
        policy={'adapter':typed.ADAPTER,'scope':shared.scope_key(self.scope),'review_revision':'fixture','endpoint':'https://provider.example/mcp','ownership_proof':{'method':'typed_document_read_receipt','receipt_sha256':'a'*64,'service_revision_sha256':'b'*64},'export':b}
        result={'content':[{'type':'text','text':json.dumps(payload)}],'structuredContent':payload,'isError':False}
        raw={'kind':'mcp',**b,'fingerprint':operations.call_fingerprint(b['server_id'],b['tool_name'],args),'result':result}
        request={'name':model_alias(b['server_id'],b['tool_name']),'binding':{k:b[k] for k in shared.KEYS if k!='risk'},'arguments':args}
        if mark:raw['asset_review']=request['asset_review']=ex.marker(policy,b)
        with self.c:agent_ledger.claim(self.c,'run','text',request);agent_ledger.complete(self.c,'run','text',raw)
        return raw,policy

    async def test_typed_markdown_virtual_file_from_exact_read(self):
        raw,policy=self.typed_text_receipt({'document_key':'doc-fixture-1','max_size':None})
        self.assertEqual(ex.bindings(ex.validate_policy(policy)),(policy['export'],))
        prepared=await artifact_store.prepare(self.c,self.scope,'run');self.assertEqual(len(prepared),1)
        with self.c:artifact_store.commit(self.c,prepared)
        a=prepared[0][0];self.assertEqual(a.filename,'returned-markdown.md');self.assertEqual(a.lifecycle,'ready')
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,a.artifact_id)[1],raw['result']['structuredContent']['markdown'].encode())
        with self.assertRaises(Exception):artifact_store.open_ready(self.c,self.scope.model_copy(update={'project_id':'other'}),a.artifact_id)

    async def test_unreviewed_typed_markdown_not_a_file(self):
        self.typed_text_receipt(mark=False);self.assertFalse(await artifact_store.prepare(self.c,self.scope,'run'))

    async def test_typed_markdown_wrong_document_not_a_file(self):
        self.typed_text_receipt({'document_key':'doc-fixture-2'});self.assertFalse(await artifact_store.prepare(self.c,self.scope,'run'))

    async def test_typed_markdown_filtered_export_not_admitted(self):
        self.typed_text_receipt({'document_key':'doc-fixture-1','page_no':2});self.assertFalse(await artifact_store.prepare(self.c,self.scope,'run'))

    def test_historical_session_idempotency_replay_not_admitted(self):
        self.save('session',{'request_key':'fixture'},{'session_id':self.sid,'generation':1,'state':'ready','created_at':1})
        self.seed(session=False);self.assertFalse(self.admit())

    def test_checkpoint_session_not_admitted(self):
        self.save('session',{'request_key':'fixture','checkpoint_ref':'old'},{'session_id':self.sid,'generation':1,'state':'ready','created_at':time.time(),'checkpoint_ref':'old'})
        self.seed(session=False);self.assertFalse(self.admit())

    def test_cross_run_request_key_cannot_adopt_earlier_session(self):
        self.seed();self.assertTrue(self.admit())
        b=self.policy['session'];binding={k:b[k] for k in shared.KEYS if k!='risk'}
        with self.c:
            a=approval_store.ensure_pending(self.c,run_id='other-run',project_id='personal',operation_id='session',arguments={'request_key':'fixture'},**binding)
            approval_store.decide(self.c,'other-run','personal','session',a['digest'],True);approval_store.claim(self.c,'other-run','personal','session',a['digest'])
            self.c.execute("UPDATE engine_v2_approvals SET created_at='9999-01-01T00:00:00Z' WHERE run_id='other-run'")
        self.assertTrue(self.admit()) # a later replay cannot revoke original custody
        with self.c:self.c.execute("UPDATE engine_v2_approvals SET created_at='2000-01-01T00:00:00Z' WHERE run_id='other-run'")
        self.assertFalse(self.admit())
