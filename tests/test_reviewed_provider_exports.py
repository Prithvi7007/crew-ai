"""Actual ledger/artifact integration with synthetic provider responses and HTTP."""
import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from fastapi import HTTPException

import agent_ledger,artifact_store,workspace_store,research_store,result_envelope
from crew_core.contracts import Scope,TurnRequest,canonical_digest
from engine_v2 import approval_store,operations,provider_exports as ex
from engine_v2.catalog import model_alias
from v1_migrations import migrate,accept_turn


def pptx():
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/></Types>')
        z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/></Relationships>')
        z.writestr('ppt/presentation.xml','<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>')
    return b.getvalue()


class ProviderExports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:');self.c.row_factory=sqlite3.Row;self.c.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.c.close)
        self.c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY,title TEXT NOT NULL,model TEXT NOT NULL,updated REAL NOT NULL);'
            'CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,role TEXT NOT NULL,content TEXT NOT NULL);')
        research_store.schema(self.c);workspace_store.schema(self.c);agent_ledger.schema(self.c);approval_store.schema(self.c);migrate(self.c)
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='actor',permission_version='review')
        accept_turn(self.c,self.scope,TurnRequest(client_request_id='req',mode='standard',user_text='Export'),existing_run_id='run')
        self.c.execute("INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated) VALUES ('run','key','fingerprint','personal','{}','{}','running',1,1)")
        self.c.commit()
        self.submit=self.bind('submit','1','approval_required')
        self.status=self.bind('status','2','approval_required')
        self.policy={'adapter':ex.ADAPTER,'scope':ex.scope_key(self.scope),'review_revision':'operator-v1',
                     'endpoint':'https://provider.example/mcp','path_prefix':'/exports/users/synthetic/','identity_rule':'presentation_id_segment','submit':[self.submit],'status':self.status}
        self.job='task-fixture'
        self.path='/exports/users/synthetic/p-fixture/deck.pptx'

    def bind(self,name,digit,risk):
        return {'server_id':'provider','tool_name':name,'schema_digest':digit*64,'connector_revision':'c'*64,'grant_revision':'g-'+name,'risk':risk}

    def save(self,op,b,args,d,*,structured=True,approved=True):
        bindings={k:b[k] for k in ex.KEYS if k!='risk'}
        result={'isError':False,'content':[{'type':'text','text':json.dumps(d)}]}
        if structured:result['structuredContent']=d
        raw={'kind':'mcp',**b,'fingerprint':operations.call_fingerprint(b['server_id'],b['tool_name'],args),'result':result}
        raw['provider_review']=ex.review_marker(self.policy,b)
        m=ex.project_observation((self.policy,),raw,args)
        if m:raw['provider_job']=m
        with self.c:
            if b['risk']=='approval_required':
                a=approval_store.ensure_pending(self.c,run_id='run',project_id='personal',operation_id=op,arguments=args,**bindings)
                if approved:
                    approval_store.decide(self.c,'run','personal',op,a['digest'],True)
                    approval_store.claim(self.c,'run','personal',op,a['digest'])
            agent_ledger.claim(self.c,'run',op,{'name':model_alias(b['server_id'],b['tool_name']),'binding':bindings,'arguments':args,'provider_review':raw['provider_review']})
            agent_ledger.complete(self.c,'run',op,raw)
            if b['risk']=='approval_required' and approved:approval_store.complete(self.c,'run','personal',op,result)
        return raw

    def start(self):
        return self.save('submit-op',self.submit,{'brief':'synthetic'},{'id':self.job,'status':'completed'})

    def complete(self,op='status-op',path=None,args=None,state='completed',approved=True):
        return self.save(op,self.status,args if args is not None else {'id':self.job},
                         {'id':self.job,'status':state,'data':{'path':path or self.path,'presentation_id':'p-fixture'}},approved=approved)

    def admit(self):
        return ex.admit(self.c,self.scope,'run',self.policy)

    def save_export(self,a,artifact):
        receipt=ex.make_receipt(a,artifact)
        with self.c:
            ex.record_admission(self.c,a)
            ex.record_acquisition(self.c,a,artifact)
        return receipt

    async def test_real_ledger_to_authenticated_artifact_custody(self):
        submit=self.start()
        self.assertEqual(operations.receipt_job(submit)['state'],'pending')
        self.assertFalse(self.admit())
        terminal=self.complete()
        self.assertEqual(operations.receipt_job(terminal)['state'],'completed')
        a,=self.admit();self.assertEqual(a.path,self.path)
        data=pptx();requests=[]
        async def target(endpoint):
            self.assertEqual(endpoint,self.policy['endpoint']);return 'https://203.0.113.10/mcp','provider.example'
        def transport(req):
            requests.append(req);self.assertEqual(req.method,'GET')
            self.assertEqual(str(req.url),'https://203.0.113.10'+self.path)
            self.assertEqual(req.headers['Host'],'provider.example')
            self.assertEqual(req.headers['Authorization'],'Bearer fixture-secret')
            self.assertEqual(req.extensions['sni_hostname'],'provider.example')
            return httpx.Response(200,content=data)
        result=await ex.fetch_bytes(a,self.policy['endpoint'],'fixture-secret',target=target,
            client_factory=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(transport),**kw))
        self.assertEqual(len(requests),1);self.assertEqual(result['sha256'],hashlib.sha256(data).hexdigest())
        raw=self.save_export(a,result)
        self.assertTrue(ex.verify_parent(self.c,self.scope,'run',raw,a.op))
        p=await artifact_store.prepare(self.c,self.scope,'run')
        with self.c:artifact_store.commit(self.c,p)
        item,=p;artifact=item[0]
        self.assertEqual(artifact.lifecycle,'ready')
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,artifact.artifact_id)[1],data)
        self.assertEqual(len(result_envelope.ledger_envelopes(self.c,self.scope,'run')),3)
        # Repeated matching status does not relocate the original receipt.
        self.complete('status-repeat')
        self.assertEqual(self.admit()[0].op,a.op)
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,artifact.artifact_id)[1],data)
        with self.assertRaises(HTTPException):
            artifact_store.open_ready(self.c,self.scope.model_copy(update={'actor_id':'another'}),artifact.artifact_id)
        self.c.execute("UPDATE tool_operations SET result_json='{}' WHERE operation='submit-op'")
        with self.assertRaises(HTTPException):artifact_store.open_ready(self.c,self.scope,artifact.artifact_id)

    async def test_actual_acquisition_orchestration_is_idempotent_and_rechecks_grants(self):
        self.start();self.complete();a,=self.admit()
        from contextlib import closing
        def granted(b):
            return SimpleNamespace(tool=SimpleNamespace(server_id=b['server_id'],name=b['tool_name'],schema_digest=b['schema_digest']),
                connection_revision=b['connector_revision'],grant=SimpleNamespace(active=True,risk=b['risk'],revision=b['grant_revision'],project_id='personal'))
        for revoke in (False,True):
            with self.subTest(revoke=revoke), tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'db.sqlite'
                with closing(sqlite3.connect(path)) as copied:self.c.backup(copied)
                def db():
                    c=sqlite3.connect(path);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
                grants=[granted(self.submit),granted(self.status)]
                called=[]
                async def fetch(a):
                    called.append(a)
                    if revoke:grants[1].grant.revision='rotated'
                    data=pptx()
                    return {'name':'presentation.pptx','mime':ex.MIME,'size':len(data),'sha256':hashlib.sha256(data).hexdigest(),
                            'data':base64.b64encode(data).decode()}
                async def prepare(*args):pass
                ports=SimpleNamespace(project='personal',run_id='run',b={'db':db,'USERNAME':'fixture'},
                    view=lambda c:SimpleNamespace(tools=grants),assert_worker=lambda c:None,
                    manager=SimpleNamespace(fetch_reviewed_export=fetch,prepare_invoke=prepare))
                with patch.object(ex,'load_contracts',return_value=(self.policy,)),patch.object(workspace_store,'host_v1_scope',return_value=self.scope):
                    await ex.acquire_for_run(ports)
                    await ex.acquire_for_run(ports)
                self.assertEqual(len(called),1)
                with closing(db()) as c:
                    raw=json.loads(c.execute('SELECT result_json FROM tool_operations WHERE operation=?',(a.op,)).fetchone()[0])
                    self.assertEqual(raw['result']['status'],'unavailable' if revoke else 'bytes_verified')
                    p=await artifact_store.prepare(c,self.scope,'run')
                    self.assertEqual(p[0][0].lifecycle,'unavailable' if revoke else 'ready')

    async def test_review_rotation_does_not_adopt_prior_receipts(self):
        self.start();self.complete();self.assertTrue(self.admit())
        altered={**self.policy,'review_revision':'operator-v2'}
        self.assertEqual(ex.admit(self.c,self.scope,'run',altered),())

    async def test_interrupted_read_claim_is_not_an_unknown_mutation(self):
        self.start();self.complete();a,=self.admit()
        with self.c:self.assertTrue(ex.record_admission(self.c,a))
        self.assertFalse(agent_ledger.unknown(self.c,'run'))
        with self.c:
            self.assertFalse(ex.record_admission(self.c,a))
            ex.record_acquisition(self.c,a,None)
        p=await artifact_store.prepare(self.c,self.scope,'run')
        self.assertEqual(p[0][0].lifecycle,'unavailable')

    async def test_compressed_credential_reflection_is_rejected(self):
        from artifact_contract import validate_provider_bytes
        data=pptx();b=io.BytesIO(data)
        with zipfile.ZipFile(b,'a',compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr('ppt/slides/slide1.xml','<secret>long-fixture-credential</secret>')
        self.assertNotIn(b'long-fixture-credential',b.getvalue())
        self.assertFalse(await validate_provider_bytes('pptx',b.getvalue(),'long-fixture-credential'))

    def test_approved_status_updates_same_job_without_read_override(self):
        from engine_v2 import operation_projection
        sub=self.start();status=self.complete()
        rows=operation_projection.collect(self.c,'run','personal',{'tool_receipts':[],'sources':[]})
        row=next(x for x in rows if x['operation_id']=='submit-op')
        self.assertEqual(row['status'],'acknowledged')
        self.assertEqual(row['job']['state'],'completed')
        self.assertEqual(self.status['risk'],'approval_required')
        malformed={**status,'provider_job':None,'operation_id':'status-op','status':'provider_acknowledged','label':'M2'}
        operation={'operation_id':'status-op','fingerprint':status['fingerprint'],'server':'provider','name':'status',
                   'arguments':{'id':self.job},'expects_job_snapshot':True}
        self.assertFalse(operations.exact_outcome(operation,{'tool_receipts':[malformed]})[0])

    async def test_no_status_only_or_unapproved_or_mismatched_job(self):
        self.complete('early')
        self.assertFalse(self.admit())
        self.start();self.complete('mismatch',args={'id':'task-other'});self.assertFalse(self.admit())
        self.complete('not-approved',approved=False);self.assertFalse(self.admit())

    async def test_two_submissions_and_conflicting_terminal_block_acquisition(self):
        self.start();self.complete();self.assertTrue(self.admit())
        self.complete('conflict',state='failed');self.assertFalse(self.admit())

    async def test_missing_bytes_are_unavailable_not_a_download(self):
        self.start();self.complete();a,=self.admit()
        self.save_export(a,None)
        p=await artifact_store.prepare(self.c,self.scope,'run')
        with self.c:artifact_store.commit(self.c,p)
        self.assertEqual(p[0][0].lifecycle,'unavailable')
        with self.assertRaises(HTTPException):artifact_store.open_ready(self.c,self.scope,p[0][0].artifact_id)

    async def test_tampered_export_parent_fails_materialization(self):
        self.start();self.complete();a,=self.admit()
        b=pptx();raw=self.save_export(a,{'name':'presentation.pptx','mime':ex.MIME,'data':base64.b64encode(b).decode(),'size':len(b),'sha256':hashlib.sha256(b).hexdigest()})
        raw['admission']['status_hash']='f'*64
        self.c.execute('UPDATE tool_operations SET result_json=? WHERE operation=?',(json.dumps(raw),a.op))
        self.assertEqual(await artifact_store.prepare(self.c,self.scope,'run'),[])

    async def test_redirect_and_wrong_origin_fail(self):
        self.start();self.complete();a,=self.admit()
        async def target(_):return 'https://203.0.113.10/mcp','provider.example'
        seen=[]
        def handler(req):
            seen.append(req);return httpx.Response(302,headers={'location':'https://untrusted.example/secret'})
        with self.assertRaises(ValueError):
            await ex.fetch_bytes(a,self.policy['endpoint'],'fixture-secret',target=target,
                client_factory=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw))
        self.assertEqual(len(seen),1)
        with self.assertRaises(ValueError):
            await ex.fetch_bytes(a,'https://untrusted.example/mcp','fixture-secret',target=target)
        for path in ('https://evil.example/exports/users/deck.pptx','//evil.example/exports/users/deck.pptx',
                     '/exports/users/../secret.pptx','/exports/users/%2e%2e/secret.pptx','/exports/users/%2fsecret.pptx',
                     '/exports/users/deck.pptx?token=x','/other/secret.pptx','/exports/users/another/p-fixture/deck.pptx','/exports/users/synthetic/another/deck.pptx'):
            self.assertIsNone(ex.reviewed_path(self.policy,{'data':{'path':path,'presentation_id':'p'}}))

    def test_private_enrollment_and_current_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'review.json';f.write_text(json.dumps({'schema':1,'contracts':[self.policy]}));f.chmod(0o600)
            self.assertEqual(len(ex.load_contracts(f)),1)
            f.chmod(0o644);self.assertEqual(ex.load_contracts(f),())
        def granted(b):
            return SimpleNamespace(tool=SimpleNamespace(server_id=b['server_id'],name=b['tool_name'],schema_digest=b['schema_digest']),
                connection_revision=b['connector_revision'],grant=SimpleNamespace(active=True,risk=b['risk'],revision=b['grant_revision'],project_id='personal'))
        g=[granted(self.submit),granted(self.status)]
        self.assertEqual(ex.current_contracts(self.scope,g,(self.policy,)),(self.policy,))
        g[1].grant.revision='changed';self.assertEqual(ex.current_contracts(self.scope,g,(self.policy,)),())
        self.assertEqual(ex.current_contracts(self.scope.model_copy(update={'actor_id':'other'}),g,(self.policy,)),())

    def monitor_fixture(self):
        def granted(b):
            schema={'type':'object','properties':{'id':{'type':'string'}},'required':['id']} if b==self.status else {'type':'object'}
            return SimpleNamespace(tool=SimpleNamespace(server_id=b['server_id'],name=b['tool_name'],schema_digest=b['schema_digest'],input_schema=schema),
                connection_revision=b['connector_revision'],grant=SimpleNamespace(active=True,risk=b['risk'],revision=b['grant_revision'],project_id='personal'))
        g=[granted(self.submit),granted(self.status)]
        raw=self.start()
        evidence={'tool_receipts':[{**raw,'operation_id':'submit-op','status':'provider_acknowledged','label':'M1'}]}
        job=operations.jobs(evidence)[('provider',self.job)]
        return g,job

    def monitor(self,g,job,scope=None,run='run',policies=None):
        fn=getattr(ex,'approval_status_monitor',None)
        self.assertTrue(callable(fn),'The reviewed approval-preserving monitor selector is missing')
        return fn(self.c,scope or self.scope,run,g,'provider',job,policies=(self.policy,) if policies is None else policies)

    def test_approval_status_monitor_preserves_exact_grant_and_job(self):
        g,job=self.monitor_fixture()
        self.assertIs(self.monitor(g,job),g[1])
        self.assertEqual(g[1].grant.risk,'approval_required')
        pending=self.complete('status-pending',state='pending')
        sub=self.c.execute("SELECT result_json FROM tool_operations WHERE run_id='run' AND operation='submit-op'").fetchone()[0]
        evidence={'tool_receipts':[{**json.loads(sub),'operation_id':'submit-op','status':'provider_acknowledged','label':'M1'},
                {**pending,'operation_id':'status-pending','status':'provider_acknowledged','label':'M2'}]}
        self.assertIs(self.monitor(g,operations.jobs(evidence)[('provider',self.job)]),g[1])

    def test_reviewed_read_status_must_prove_same_run_submission(self):
        self.status['risk']='read'
        g,job=self.monitor_fixture()
        self.assertIs(ex.same_run_status_monitor(self.c,self.scope,'run',g,'provider',job,policies=(self.policy,)),g[1])
        self.assertIsNone(ex.same_run_status_monitor(self.c,self.scope,'run',g,'provider',{**job,'provider_submit_op':None},policies=(self.policy,)))
        self.assertIsNone(self.monitor(g,job))  # compatibility selector remains approval-only
        self.assertEqual(g[1].grant.risk,'read')

    def test_active_reviewed_submission_blocks_second_submission_only_while_active(self):
        raw=self.start()
        evidence={'tool_receipts':[{**raw,'operation_id':'submit-op','status':'provider_acknowledged','label':'M1'}]}
        digest=raw['provider_review']['policy_sha256']
        self.assertEqual(ex.active_submission(evidence,'provider',digest)['id'],self.job)
        self.assertIsNone(ex.active_submission(evidence,'other',digest))
        self.assertIsNone(ex.active_submission(evidence,'provider','0'*64))
        final=self.complete()
        evidence['tool_receipts'].append({**final,'operation_id':'status-op','status':'provider_acknowledged','label':'M2'})
        self.assertIsNone(ex.active_submission(evidence,'provider',digest))

    def test_approval_status_monitor_refuses_no_submit_or_wrong_job(self):
        g,job=self.monitor_fixture()
        for altered in ({**job,'provider_submit_op':None},{**job,'id':'task-other'},{**job,'state':'completed'},{**job,'provider_submit_op':'other'},
                        {**job,'provider_policy':'f'*64},{**job,'provider_conflict':True}):
            self.assertIsNone(self.monitor(g,altered))
        self.assertIsNone(self.monitor(g,job,run='other-run'))

    def test_approval_status_monitor_refuses_changed_scope_grant_and_policy(self):
        g,job=self.monitor_fixture()
        self.assertIsNone(self.monitor(g,job,scope=self.scope.model_copy(update={'permission_version':'changed'})))
        self.assertIsNone(self.monitor(g,job,scope=self.scope.model_copy(update={'actor_id':'different-owner'})))
        self.assertIsNone(self.monitor(g,job,policies=()))
        self.assertIsNone(self.monitor(g+[g[1]],job))
        self.assertIsNone(self.monitor(g,job,policies=({**self.policy,'review_revision':'changed'},)))
        g[1].grant.revision='changed'
        self.assertIsNone(self.monitor(g,job))

    def test_approval_status_monitor_refuses_unproven_submit_and_bad_schema(self):
        g,job=self.monitor_fixture()
        g[1].tool.input_schema={'type':'object','properties':{'wrong':{'type':'string'}},'required':['wrong']}
        self.assertIsNone(self.monitor(g,job))
        g[1].tool.input_schema={'type':'object','properties':{'id':{'type':'string'}},'required':['id']}
        # The same in-memory state is insufficient after durable evidence disappears.
        with self.c:self.c.execute("DELETE FROM tool_operations WHERE run_id='run' AND operation='submit-op'")
        self.assertIsNone(self.monitor(g,job))

    async def test_authenticated_opaque_export_requires_review_and_exact_job_receipts(self):
        self.path='/exports/users/synthetic/Quarterly%20review-81.pptx'
        self.policy['identity_rule']='authenticated_status_path'
        proof={'method':'owner_scoped_job_and_export',
               'receipt_sha256':'a'*64,'service_revision_sha256':'b'*64,
               'owner_namespace_sha256':hashlib.sha256(self.policy['path_prefix'].encode()).hexdigest()}
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'review.json'
            def load(policy):
                f.write_text(json.dumps({'schema':1,'contracts':[policy]}));f.chmod(0o600)
                return ex.load_contracts(f)
            self.assertEqual(load(self.policy),())
            self.policy['ownership_proof']=proof
            self.assertEqual(load(self.policy),(self.policy,))
            for altered in ({**proof,'owner_namespace_sha256':'f'*64},
                            {**proof,'receipt_sha256':'not-reviewed'}):
                self.assertEqual(load({**self.policy,'ownership_proof':altered}),())
        self.complete('pre-submit')
        self.assertEqual(self.admit(),())
        self.start()
        self.complete('wrong-job',args={'id':'task-another'})
        self.assertEqual(self.admit(),())
        self.complete()
        admission,=self.admit()
        self.assertEqual(admission.path,self.path)
        data=pptx()
        async def target(_):return 'https://203.0.113.10/mcp','provider.example'
        def transport(request):
            self.assertEqual(request.url.raw_path,b'/exports/users/synthetic/Quarterly%20review-81.pptx')
            self.assertEqual(request.headers['Authorization'],'Bearer fixture-owner')
            return httpx.Response(200,content=data)
        result=await ex.fetch_bytes(admission,self.policy['endpoint'],'fixture-owner',target=target,
            client_factory=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(transport),**kw))
        self.assertEqual(result['sha256'],hashlib.sha256(data).hexdigest())
        self.save_export(admission,result)
        prepared=await artifact_store.prepare(self.c,self.scope,'run')
        with self.c:artifact_store.commit(self.c,prepared)
        artifact=prepared[0][0]
        self.assertEqual(artifact.lifecycle,'ready')
        self.assertEqual(artifact_store.open_ready(self.c,self.scope,artifact.artifact_id)[1],data)
        with self.assertRaises(HTTPException):
            artifact_store.open_ready(self.c,self.scope.model_copy(update={'actor_id':'peer'}),artifact.artifact_id)
        for path in ('/exports/users/another/Quarterly%20review-81.pptx',
                     'https://evil.example'+self.path, self.path+'?key=abc',
                     '/exports/users/synthetic/%2e%2e/secret.pptx'):
            self.assertIsNone(ex.reviewed_path(self.policy,{'id':self.job,'data':{
                'path':path,'presentation_id':'p-fixture'}}))
        self.complete('changed-path',path='/exports/users/synthetic/other.pptx')
        self.assertEqual(self.admit(),())
        with self.assertRaises(HTTPException):
            artifact_store.open_ready(self.c,self.scope,artifact.artifact_id)

    def test_two_opaque_provider_jobs_cannot_claim_one_export(self):
        self.policy['identity_rule']='authenticated_status_path'
        self.policy['ownership_proof']={'method':'owner_scoped_job_and_export',
            'receipt_sha256':'a'*64,'service_revision_sha256':'b'*64,
            'owner_namespace_sha256':hashlib.sha256(self.policy['path_prefix'].encode()).hexdigest()}
        self.path='/exports/users/synthetic/Quarterly%20review.pptx'
        self.start();self.complete()
        self.assertEqual(len(self.admit()),1)
        second='task-another'
        self.save('second-submit',self.submit,{'brief':'other synthetic'},{'id':second,'status':'pending'})
        self.save('second-status',self.status,{'id':second},{'id':second,'status':'completed',
            'data':{'path':'/exports/users/synthetic/%51uarterly%20review.pptx','presentation_id':'p-other'}})
        self.assertEqual(self.admit(),())

    def test_malformed_payload_does_not_throw_or_promote(self):
        for value in ([],{},False,0,None):
            raw={'kind':'mcp',**self.status,'result':{'isError':False,'content':[],
                 'structuredContent':{'id':self.job,'status':value}}}
            self.assertIsNone(ex.project_observation((self.policy,),raw,{'id':self.job}))
        raw={'kind':'mcp',**self.status,'result':{'isError':False,'content':[{'type':'text','text':json.dumps({'id':self.job,'status':'failed'})}],
              'structuredContent':{'id':self.job,'status':'completed'}}}
        self.assertIsNone(ex.project_observation((self.policy,),raw,{'id':self.job}))
