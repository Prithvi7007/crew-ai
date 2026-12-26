"""Operator queue/API integration tests (no external service or SDK needed)."""
import json
import importlib.util
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

try:
    from fastapi import FastAPI, HTTPException, Header
    from fastapi.testclient import TestClient
    import workspace_store
    from engine_v2 import api, approval_store, runtime
except ImportError:
    raise unittest.SkipTest("Application runtime unavailable in SDK-only environment")


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'test.sqlite'
        def db():
            c=sqlite3.connect(self.path)
            c.row_factory=sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            return c
        self.db=db
        with closing(db()) as c,c:
            workspace_store.schema(c)
            runtime.init_schema(c)
            self.other=workspace_store.create(c,'Other')['id']
            c.execute("""INSERT INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                VALUES ('run','req','finger','personal','{}',?,'awaiting_approval',1,1)""",
                (json.dumps({'engine':'v2','workflow_version':runtime.workflow.VERSION}),))
            self.record=approval_store.ensure_pending(c,run_id='run',project_id='personal',operation_id='v2-1-0',
                server_id='direct',tool_name='write',schema_digest='c'*64,grant_revision='grant',
                arguments={'large':9007199254740993,'value':'exact'},connector_revision='connector')
        def auth(x_test_auth:str=Header(default='')):
            if x_test_auth!='operator':raise HTTPException(401,'authentication required')
        app=FastAPI();api.install(app,{'db':db,'auth':auth,'ORIGIN':'http://testserver'})
        self.client=TestClient(app)
        self.headers={'X-Test-Auth':'operator','Origin':'http://testserver'}
        self.url='/api/engine-v2/approvals/run/v2-1-0/decision'
        self.body={'project_id':'personal','digest':self.record['digest'],'approved':True}
        # Exercise real operator routes and SQL even in the Bridge's offline
        # base runtime where the optional connector SDK is not installed.
        self.enable=patch.object(runtime,'available',return_value=True)
        self.enable.start();self.addCleanup(self.enable.stop)
        env=patch.dict(os.environ,{'CREW_ENGINE':'v2'})
        env.start();self.addCleanup(env.stop)

    def test_default_off_and_explicit_operator_auth(self):
        with patch.dict(os.environ,{'CREW_ENGINE':'v1'}):
            self.assertEqual(self.client.get('/api/engine-v2/status',headers=self.headers).json()['available'],False)
            self.assertEqual(self.client.post(self.url,json=self.body,headers=self.headers).status_code,409)
        self.assertEqual(self.client.post(self.url,json=self.body).status_code,401)
        self.assertEqual(self.client.post(self.url,json=self.body,headers={'X-Test-Auth':'operator'}).status_code,403)

    def test_exact_arguments_and_decision_requeue_atomically(self):
        result=self.client.get('/api/engine-v2/approvals?project_id=personal',headers=self.headers).json()['approvals'][0]
        self.assertIn('9007199254740993',result['arguments_json'])
        self.assertEqual(result['run_state'],'awaiting_approval')
        self.assertEqual(self.client.post(self.url,json={**self.body,'digest':'0'*64},headers=self.headers).status_code,409)
        self.assertEqual(self.client.post(self.url,json={**self.body,'project_id':self.other},headers=self.headers).status_code,404)
        self.assertEqual(self.client.post(self.url,json={**self.body,'approved':'true'},headers=self.headers).status_code,422)
        with closing(self.db()) as c:
            self.assertEqual(c.execute("SELECT state FROM analysis_runs WHERE id='run'").fetchone()[0],'awaiting_approval')
        response=self.client.post(self.url,json=self.body,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.post(self.url,json=self.body,headers=self.headers).status_code,409)
        with closing(self.db()) as c:
            self.assertEqual(c.execute("SELECT state FROM analysis_runs WHERE id='run'").fetchone()[0],'queued')
            self.assertEqual(approval_store.get(c,'run','personal','v2-1-0')['state'],'approved')

    def test_project_listing_does_not_disclose_other_approvals(self):
        response=self.client.get('/api/engine-v2/approvals',params={'project_id':self.other},headers=self.headers)
        self.assertEqual(response.json(),{'approvals':[]})


    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('mcp','jsonschema','referencing')),
                         'Optional Engine V2 connector SDK unavailable in this offline runner')
    def test_catalog_projects_exact_reviewed_risk_without_granting_other_tools(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from engine_v2.catalog import normalize_catalog
        from engine_v2.registry import ConnectorCatalog,index_catalogs,available
        from engine_v2 import connectors,grant_store

        catalog=normalize_catalog('direct-test',[
            {'name':'status','inputSchema':{'type':'object'}},
            {'name':'submit','inputSchema':{'type':'object'}},
            {'name':'destructive','inputSchema':{'type':'object'},'annotations':{'destructiveHint':True}},
            {'name':'fresh','inputSchema':{'type':'object'}},
        ])
        snapshot=ConnectorCatalog('direct-test','connection',catalog,{t.name:'a'*64 for t in catalog.tools})
        live,_=index_catalogs([snapshot])
        with closing(self.db()) as c,c:
            for name,risk,override in [('status','read','read'),('submit','approval_required',None),
                                       ('destructive','read','read')]:
                tool,revision=live[('direct-test',name)]
                grant_store.review(c,project_id='personal',server_id=tool.server_id,tool_name=tool.name,
                                   schema_digest=tool.schema_digest,connector_revision=revision,
                                   risk=risk,risk_override=override)
        @asynccontextmanager
        async def manager(ids=None):
            yield SimpleNamespace(snapshots=[snapshot],diagnostics=[],skill_connector_keys={})

        def get(project):
            reply=self.client.get('/api/engine-v2/catalog',params={'project_id':project},headers=self.headers)
            self.assertEqual(reply.status_code,200,reply.text)
            return {r['tool_name']:(r['status'],r['risk']) for r in reply.json()['tools']}

        with patch.object(connectors,'open_catalogs',side_effect=manager):
            self.assertEqual(get('personal'),{'status':('reviewed','read'),
                'submit':('reviewed','approval_required'),'destructive':('review_required','approval_required'),
                'fresh':('unreviewed','approval_required')})
            self.assertTrue(all(row==('unreviewed','approval_required') for row in get(self.other).values()))
        with closing(self.db()) as c:
            self.assertEqual({g.tool.name:g.grant.risk for g in available(c,'personal',[snapshot]).tools},
                             {'status':'read','submit':'approval_required'})
            self.assertEqual(grant_store.list_grants(c,self.other),[])


    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('mcp','jsonschema','referencing')),
                         'Optional Engine V2 connector SDK unavailable in this offline runner')
    def test_explicit_batch_review_atomic_and_project_scoped(self):
        from contextlib import asynccontextmanager
        from engine_v2.catalog import normalize_catalog
        from engine_v2.registry import ConnectorCatalog,index_catalogs
        from engine_v2 import connectors,grant_store
        catalog=normalize_catalog('direct-test',[
            {'name':'read','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}},
            {'name':'write','inputSchema':{'type':'object'}},
            {'name':'new','inputSchema':{'type':'object'}}])
        snapshot=ConnectorCatalog('direct-test','connection',catalog,{t.name:'a'*64 for t in catalog.tools})
        @asynccontextmanager
        async def manager(ids):
            self.assertEqual(ids,{'direct-test'})
            from types import SimpleNamespace
            yield SimpleNamespace(snapshots=[snapshot])
        live,_=index_catalogs([snapshot])
        def request(name):
            tool,revision=live[('direct-test',name)]
            return {'tool_name':name,'schema_digest':tool.schema_digest,'connector_revision':revision,
                    'expected_risk':tool.risk,'expected_revision':None}
        body={'project_id':'personal','server_id':'direct-test','tools':[request('read'),request('write')]}
        path='/api/engine-v2/review-connector'
        with patch.object(connectors,'open_catalogs',side_effect=manager):
            self.assertEqual(self.client.post(path,json=body).status_code,401)
            self.assertEqual(self.client.post(path,json=body,headers={'X-Test-Auth':'operator'}).status_code,403)
            stale={**body,'tools':[request('read'),{**request('write'),'connector_revision':'stale'}]}
            self.assertEqual(self.client.post(path,json=stale,headers=self.headers).status_code,409)
            with closing(self.db()) as c:self.assertEqual(grant_store.list_grants(c,'personal'),[])
            response=self.client.post(path,json=body,headers=self.headers)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(self.client.post(path,json=body,headers=self.headers).status_code,409)
            with closing(self.db()) as c:
                grants=grant_store.list_grants(c,'personal')
                self.assertEqual([(g.review.tool_name,g.review.risk) for g in grants],[('read','read'),('write','approval_required')])
                self.assertEqual(grant_store.list_grants(c,self.other),[])


class ResultContextTests(unittest.TestCase):
    def test_large_mcp_receipt_remains_complete_and_prompt_compacts(self):
        import tool_context
        port=runtime.Ports.__new__(runtime.Ports)
        body='begin '+('x'*50000)+' end'
        receipt={'kind':'mcp','result':{'content':[{'type':'text','text':body}],
                 'structuredContent':None,'isError':False}}
        state={'evidence':{'sources':[],'warnings':[],'mcp':[],'tool_receipts':[],'python':[]}}
        def message(value):
            return {'message':{'role':'tool','tool_name':'mcp_alias','content':json.dumps(value)}}
        with patch.object(runtime,'get_stream_writer',return_value=lambda _:None):
            result=port.record(state,'mcp_alias',receipt,message)
        self.assertEqual(result['evidence']['mcp'][0]['result']['content'][0]['text'],body)
        self.assertEqual(result['evidence']['sources'][0]['label'],'M1')
        messages,report=tool_context.fit([result['message']],[],8192,'begin')
        self.assertTrue(report['fits'])
        self.assertLess(len(messages[0]['content']),len(result['message']['content']))
        self.assertIn('M1',messages[0]['content'])
        self.assertEqual(result['evidence']['tool_receipts'][0]['result'],receipt['result'])

    def test_embedded_text_resource_reaches_model_but_binary_and_links_do_not(self):
        port=runtime.Ports.__new__(runtime.Ports)
        blocks=[
            {'type':'text','text':'File metadata'},
            {'type':'resource','resource':{'uri':'repo://fixture/VERSION','mimeType':'text/plain','text':'acceptance-version\n'}},
            {'type':'resource','resource':{'uri':'repo://fixture/binary','mimeType':'application/octet-stream','blob':'QklOQVJZ'}},
            {'type':'resource_link','uri':'https://example.invalid/file','name':'download'},
            {'type':'image','data':'aW1hZ2U=','mimeType':'image/png'}]
        receipt={'kind':'mcp','result':{'content':blocks,'structuredContent':None,'isError':False}}
        state={'evidence':{'sources':[],'warnings':[],'mcp':[],'tool_receipts':[],'python':[]}}
        def message(value):
            return {'message':{'role':'tool','tool_name':'mcp_alias','content':json.dumps(value)}}
        with patch.object(runtime,'get_stream_writer',return_value=lambda _:None):
            result=port.record(state,'mcp_alias',receipt,message)
        prompt=json.loads(json.loads(result['message']['content'])['result']['text'])
        self.assertEqual(prompt['content'][0],blocks[0])
        self.assertEqual(prompt['content'][1],{'type':'resource','resource':{'text':'acceptance-version\n'}})
        for value in ('QklOQVJZ','aW1hZ2U=','https://example.invalid/file','repo://fixture/VERSION'):
            self.assertNotIn(value,result['message']['content'])
        self.assertEqual(result['evidence']['tool_receipts'][0]['result'],receipt['result'])
        self.assertEqual(result['evidence']['mcp'][0]['result'],receipt['result'])


class GroundedReplyTests(unittest.TestCase):
    def test_web_only_receipt_gets_current_verification_and_checks_citations(self):
        port=runtime.Ports.__new__(runtime.Ports)
        state={'evidence':{'sources':[],'warnings':[],'mcp':[],'tool_receipts':[],'python':[]}}
        item={'name':'Example','text':'The official date is published.','url':'https://example.org','kind':'web'}
        receipt={'kind':'search','sources':[item,{'kind':'web','name':'Empty','text':'  '}],'warnings':[]}
        with patch.object(runtime,'get_stream_writer',return_value=lambda _:None):
            result=port.record(state,'search_web',receipt,lambda value:{'message':{'content':json.dumps(value)}})
        evidence=result['evidence']
        self.assertEqual([s['label'] for s in evidence['sources']],['W1'])
        self.assertEqual(evidence['external_attempts'][0]['status'],'returned')
        self.assertEqual(runtime.ground_answer('The date is published [W1].',evidence),'The date is published [W1].')
        self.assertEqual(evidence['verification']['status'],'returned')
        self.assertEqual(evidence['verification']['source_labels'],['W1'])
        for unsupported in ('Imaginary detail [W2].','Imaginary detail [W1, G2].','Imaginary detail [F1, W2].'):
            answer=runtime.ground_answer(unsupported,evidence)
            self.assertNotIn('Imaginary detail',answer)
            self.assertIn('The official date is published.',answer)

    def test_structured_synthesis_never_dumps_raw_tool_results(self):
        source={'kind':'mcp','label':'M1','name':'get_route',
                'text':'{"content":[{"type":"text","text":"Route fare $42"}],"isError":false}'}
        evidence={'sources':[source],'external_attempts':[{'tool':'get_route','status':'returned'}],
                  'grounding_review':{'method':'structured_source_sections','status':'review_unavailable'}}
        answer=runtime.ground_answer('Tool results were retrieved, but I could not produce a supported synthesis.',evidence)
        self.assertIn('Sources & tool activity',answer)
        self.assertNotIn('Route fare $42',answer)
        self.assertTrue(evidence['verification']['synthesis_fallback'])
        evidence['grounding_review']['status']='partial_source_sections'
        partial='Route fare $42 [M1]\n\nSome requested details could not be supported by the returned sources and were omitted.'
        self.assertEqual(runtime.ground_answer(partial,evidence),partial)
        self.assertFalse(evidence['verification']['synthesis_fallback'])

    def test_failed_web_search_stays_visible_without_source_labels(self):
        port=runtime.Ports.__new__(runtime.Ports)
        state={'evidence':{'sources':[],'warnings':[],'mcp':[],'tool_receipts':[],'python':[]}}
        receipt={'kind':'search','sources':[],'warnings':['Web search returned no usable results.']}
        with patch.object(runtime,'get_stream_writer',return_value=lambda _:None):
            result=port.record(state,'search_web',receipt,lambda value:{'message':{'content':json.dumps(value)}})
        evidence=result['evidence']
        self.assertEqual(evidence['external_attempts'][0]['status'],'no_result')
        self.assertEqual(evidence['tool_receipts'][0]['status'],'no_result')
        self.assertEqual(evidence['sources'],[])
        answer=runtime.ground_answer('Imaginary result [W1].',evidence)
        self.assertNotIn('Imaginary result',answer)
        self.assertEqual(evidence['verification']['status'],'no_result')

    def test_no_connector_call_is_not_verified_live_data(self):
        evidence={'sources':[],'external_attempts':[]}
        self.assertEqual(runtime.ground_answer('General answer.',evidence),'General answer.')
        self.assertEqual(evidence['verification']['status'],'not_used')
        answer=runtime.ground_answer('I verified branch fake [G1].',evidence)
        self.assertNotIn('fake',answer)
        self.assertIn('No successful connector result',answer)

    def test_failed_external_attempt_cannot_be_rendered_as_success(self):
        evidence={'sources':[],'external_attempts':[{'tool':'github_read','status':'blocked'}]}
        answer=runtime.ground_answer('The repository says imaginary data.',evidence)
        self.assertNotIn('imaginary',answer)
        self.assertEqual(evidence['verification']['status'],'no_result')

    def test_successful_current_native_github_receipt_is_distinguished_from_prose(self):
        evidence={'sources':[{'kind':'github','label':'G1','name':'github_read','text':'{"repository":"owner/repo","version":"real-version"}'}],
                  'external_attempts':[{'tool':'github_read','status':'returned','label':'G1'}]}
        self.assertEqual(runtime.ground_answer('Actual version: real-version [G1].',evidence),'Actual version: real-version [G1].')
        self.assertEqual(evidence['verification']['status'],'returned')
        for unsupported in ['Fake version [G2].','Fake version without citation.']:
            answer=runtime.ground_answer(unsupported,evidence)
            self.assertIn('real-version',answer)
            self.assertNotIn('Fake version',answer)
