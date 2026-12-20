"""Direct MCP discovery, explicit review and legacy approval engine, no VPS."""
import asyncio
from contextlib import closing
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx
import mcp_direct as direct
import mcp_registry as registry
import mcp_write as writes

def fixture_tool(name,fields=(),read_hint=None):
    t={'name':name,'description':'Reviewed '+name,'inputSchema':{'type':'object','title':'Args','properties':{
        'repository':{'type':'string','default':'crew_games','title':'Repository'},
        **{k:{'type':'string','title':k} for k in fields}},'required':list(fields)}}
    if read_hint is not None:t['annotations']={'readOnlyHint':read_hint}
    return t

class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env=patch.dict(os.environ,{'CREW_AI_DB':self.temp.name+'/chat.db','CREW_MCP_REGISTRY_JSON':'','CREW_MCP_MANAGER_CATALOG_JSON':'','CREW_MCP_WRITE_CATALOG_JSON':''})
        self.env.start();self.addCleanup(self.env.stop)
        self.cache=patch.object(registry,'_CACHE',{});self.cache.start();self.addCleanup(self.cache.stop)
        self.lock=patch.object(direct,'LOCK',asyncio.Lock());self.lock.start();self.addCleanup(self.lock.stop)
        self.calls=[]
        self.tools=[fixture_tool('lookup',read_hint=True),fixture_tool('change_file',['path','content','expected_sha256']),fixture_tool('unknown_job',['ticket'],True)]
        self.tools[2]['annotations']['destructiveHint']='not a boolean'
        async def request(record,method,params,*,expected=None):
            self.calls.append((method,params))
            if method=='tools/list':return {'tools':self.tools}
            return {'content':[{'type':'text','text':'ok'}],'isError':False}
        self.mock=patch.object(direct,'request',request);self.mock.start();self.addCleanup(self.mock.stop)
    async def add(self):
        return await direct.connect('https://mcp.example.com/mcp','test-credential')
    async def review(self,c,name,mode,repo=None):
        t=next(t for t in c['tools'] if t['name']==name)
        return await direct.review(c['id'],name,mode,'personal',t['fingerprint'],repo)

    async def test_discovery_does_not_grant_or_dispatch(self):
        c=await self.add()
        self.assertEqual({t['name'] for t in c['tools']},{'lookup','change_file','unknown_job'})
        self.assertFalse(next(t for t in c['tools'] if t['name']=='unknown_job')['read_allowed'])
        self.assertNotIn('token',c);self.assertEqual(registry.snapshot(),[])
        self.assertEqual(writes.grants(),{})
        self.assertEqual([m for m,p in self.calls],['tools/list'])
        self.assertEqual(os.stat(direct.path(c['id'])).st_mode&0o777,0o600)
        with self.assertRaises(direct.Unavailable):await self.review(c,'change_file','read')
        with self.assertRaises(direct.Unavailable):await self.review(c,'unknown_job','read')
        await self.review(c,'change_file','approval')
        self.assertEqual(next(iter(writes.grants().values())).fixed_arguments,{})
        self.assertTrue(all(m=='tools/list' for m,p in self.calls))
    async def test_public_http_empty_token_is_persisted_and_review_scoped(self):
        c=await direct.connect('https://mcp.example.com/mcp','')
        self.assertNotIn('token',c)
        self.assertEqual(direct.load(c['id'])['token'],'')
        self.assertEqual([r['id'] for r in direct.records()],[c['id']])
        self.assertEqual(registry.snapshot(),[])
        self.assertEqual(writes.grants(),{})
        await self.review(c,'lookup','read')
        t,=await registry.discover(c['id'])
        self.assertEqual(registry.credential(registry.config()[c['id']]),'')
        with self.assertRaises(registry.McpUnavailable):
            await registry.prepare_call(t,{},project_id='other')
        s=await registry.prepare_call(t,{},project_id='personal')
        self.assertEqual(await registry.call(s,t,{},project_id='personal'),{'text':'ok'})
        with self.assertRaises(direct.Unavailable):await self.review(c,'change_file','read')
        await direct.disconnect(c['id'])
        self.assertEqual(direct.records(),[])

    async def test_optional_token_is_direct_public_http_only(self):
        import mcp_connections
        self.assertFalse(mcp_connections.valid_token(''))
        for invalid in (None,0,False,' ','\r\nheader','x'*4097):
            with self.assertRaises(direct.Unavailable):await direct.connect('https://mcp.example.com/mcp',invalid)
        with self.assertRaises(direct.Unavailable):await direct.connect(direct.LOCAL,'')
        try:from engine_v2 import package_worker
        except ImportError:self.skipTest('isolated package adapter unavailable')
        endpoint='package:@cablate/mcp-google-map@1.2.3#'+'a'*64
        with self.assertRaises(direct.Unavailable):await direct._connect(endpoint,'')
        invalid={'id':'direct-0123456789abcdef','endpoint':endpoint,'token':'','epoch':'a'*64,'tools':[],'reviews':{}}
        direct.save(invalid)
        with self.assertRaises(direct.Unavailable):direct.load(invalid['id'])
        self.assertEqual(direct.records(),[])
        self.assertEqual(self.calls,[])

    async def test_reviewed_read_and_revoke(self):
        c=await self.add();await self.review(c,'lookup','read')
        t,=await registry.discover(c['id'])
        self.assertTrue(registry.is_grant(t['key']))
        registry.check_selection([t['key']],project_id='personal')
        with self.assertRaises(registry.McpUnavailable):registry.check_selection([t['key']],project_id='other')
        self.assertEqual(registry.snapshot([t['key']],project_id='other'),[])
        args={'repository':'owner/repo'}
        with self.assertRaises(registry.McpUnavailable):await registry.prepare_call(t,args,project_id='other')
        s=await registry.prepare_call(t,args,project_id='personal')
        self.assertEqual(await registry.call(s,t,args,project_id='personal'),{'text':'ok'})
        await direct.disconnect(c['id'])
        self.assertEqual(registry.snapshot(),[])
        with self.assertRaises(registry.McpUnavailable):await registry.call(s,t,args,project_id='personal')
    async def test_write_grant_is_project_scoped_and_schema_drift_denied(self):
        c=await self.add();await self.review(c,'change_file','approval')
        g,=writes.grants().values()
        self.assertEqual(writes.proposal_snapshot('other'),[])
        self.assertEqual(len(writes.proposal_snapshot('personal')),1)
        args={'repository':'owner/repo','path':'docs/test.txt','content':'trailing newline\n','expected_sha256':'a'*64}
        writes.validate(g,args)
        with self.assertRaises(writes.Denied):writes.validate(g,{**args,'repository':1})
        await writes.discover(g)
        self.assertTrue(all(m=='tools/list' for m,p in self.calls))
        self.tools[1]['inputSchema']['properties']['content']['description']='Changed schema'
        with self.assertRaises(writes.Denied):await writes.discover(g)
        await direct.disconnect(c['id']);self.assertEqual(writes.grants(),{})
    async def test_existing_human_approval_executes_exactly_once(self):
        await self.check_exact_human_approval('test-credential')

    async def test_public_human_approval_executes_exactly_once(self):
        await self.check_exact_human_approval('')

    async def check_exact_human_approval(self,token):
        from fastapi import FastAPI
        import workspace_store
        c=await direct.connect('https://mcp.example.com/mcp',token);await self.review(c,'change_file','approval')
        g,=writes.grants().values()
        self.assertEqual(g.token,token)
        def db():
            db=sqlite3.connect(self.temp.name+'/chat.db')
            db.row_factory=sqlite3.Row
            return db
        with closing(db()) as conn,conn:
            workspace_store.schema(conn);writes.schema(conn)
        app=FastAPI();writes.install(app,{'auth':lambda:True,'ORIGIN':'http://test','db':db})
        args={'repository':'owner/repo','path':'docs/test.txt','content':'exact LF\n','expected_sha256':'a'*64}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Origin':'http://test'}) as client:
            p=await client.post('/api/mcp/write/proposals?project_id=personal',json={'grant_key':g.key,'arguments':args})
            self.assertEqual(p.status_code,200,p.text);p=p.json()
            self.assertEqual(p['state'],'pending')
            self.assertEqual(p['arguments'],args)
            self.assertTrue(all(m=='tools/list' for m,_ in self.calls))
            url='/api/mcp/write/proposals/'+p['id']+'/approve?project_id=personal'
            denied=await client.post(url,json={'digest':'0'*64})
            self.assertEqual(denied.status_code,409)
            self.assertTrue(all(m=='tools/list' for m,_ in self.calls))
            result=await client.post(url,json={'digest':p['digest']})
            self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['state'],'acknowledged')
            self.assertIsNone(result.json().get('result_text'))
            receipt=await client.get('/api/mcp/write/proposals/'+p['id']+'?project_id=personal')
            self.assertIsNone(receipt.json().get('result_text'))
            replay=await client.post(url,json={'digest':p['digest']})
            self.assertEqual(replay.status_code,409)
            self.assertEqual([a for m,a in self.calls if m=='tools/call'],[{'name':'change_file','arguments':args}])

    async def test_connection_api_requires_same_origin_and_review(self):
        await self.check_connection_api('test-credential')

    async def test_public_connection_api_requires_same_origin_and_review(self):
        await self.check_connection_api('')

    async def check_connection_api(self,token):
        from fastapi import FastAPI
        import workspace_api,workspace_store
        def db():
            conn=sqlite3.connect(self.temp.name+'/chat.db');conn.row_factory=sqlite3.Row;return conn
        with closing(db()) as conn,conn:workspace_store.schema(conn);writes.schema(conn)
        app=FastAPI();workspace_api.install(app,{'auth':lambda:True,'ORIGIN':'http://test','db':db})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            body={'endpoint':'https://mcp.example.com/mcp','token':token}
            self.assertEqual((await client.post('/api/mcp/direct',json=body)).status_code,403)
            c=await client.post('/api/mcp/direct',json=body,headers={'Origin':'http://test'})
            self.assertEqual(c.status_code,200,c.text);data=c.json()
            self.assertNotIn('token',data)
            self.assertEqual(writes.grants(),{})
            t=next(t for t in data['tools'] if t['name']=='change_file')
            review={'name':t['name'],'mode':'approval','project_id':'personal','fingerprint':t['fingerprint'],'repository':None}
            url='/api/mcp/direct/'+data['id']+'/review'
            self.assertEqual((await client.post(url,json=review,headers={'Origin':'http://evil'})).status_code,403)
            self.assertEqual((await client.post(url,json=review,headers={'Origin':'http://test'})).status_code,200)
            self.assertEqual(len(writes.grants()),1)
            self.assertTrue(all(m=='tools/list' for m,_ in self.calls))

    async def test_bridge_blocked_and_nested_schema_discoverable_without_legacy_grant(self):
        from fastapi import FastAPI
        import workspace_api,workspace_store
        with self.assertRaises(direct.Unavailable):await direct.connect(direct.LOCAL,'')
        self.tools += [
            {'name':'crew_repo_status','annotations':{'readOnlyHint':True},'inputSchema':{'type':'object','properties':{}}},
            {'name':'rea_lab_status','inputSchema':{'type':'object','properties':{}}},
            {'name':'wedding_db_report','inputSchema':{'type':'object','properties':{}}},
            {'name':'nested','annotations':{'readOnlyHint':True},'inputSchema':{'type':'object','properties':{
                 'items':{'type':'array','items':{'type':'object','properties':{'x':{'type':'string'}}}}}}},
        ]
        c=await self.add()
        self.assertFalse(any(t['name'].startswith(('crew_','rea_','wedding_')) for t in c['tools']))
        try:from engine_v2.catalog import schema_validator
        except ImportError:pass
        else:
            nested=next(t for t in c['tools'] if t['name']=='nested')
            self.assertTrue(nested['v2_only'])
            with self.assertRaises(direct.Unavailable):await self.review(c,'nested','read')
        self.assertEqual(writes.grants(),{})
        def db():
            conn=sqlite3.connect(self.temp.name+'/chat.db');conn.row_factory=sqlite3.Row;return conn
        with closing(db()) as conn,conn:workspace_store.schema(conn);writes.schema(conn)
        app=FastAPI();workspace_api.install(app,{'auth':lambda:True,'ORIGIN':'http://test','db':db})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Origin':'http://test'}) as client:
            self.assertEqual((await client.post('/api/mcp/direct/'+c['id']+'/enable-bridge',json={'project_id':'personal'})).status_code,404)
            self.assertEqual((await client.post('/api/mcp/direct',json={'endpoint':direct.LOCAL,'token':''})).status_code,422)
        self.assertTrue(all(m=='tools/list' for m,p in self.calls))

    async def test_approved_result_is_conversation_and_grant_scoped(self):
        import conversation_context, workspace_store
        c=await self.add()
        await self.review(c,'change_file','approval')
        g,=writes.grants().values()
        conn=sqlite3.connect(self.temp.name+'/chat.db')
        conn.row_factory=sqlite3.Row
        self.addCleanup(conn.close)
        workspace_store.schema(conn);writes.schema(conn)
        conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT,role TEXT)")
        conn.execute("CREATE TABLE research_evidence(message_id INTEGER,evidence TEXT)")
        args={'repository':'wedding','path':'docs/test.md','content':'x','expected_sha256':'a'*64}
        def db():
            c=sqlite3.connect(self.temp.name+'/chat.db');c.row_factory=sqlite3.Row;return c
        conn.commit()
        p=await writes.create_proposal(db,'personal',g.key,args)
        conn.execute("UPDATE mcp_write_proposals SET state='acknowledged',result_text=? WHERE id=?",('{"job_id":"test-job"}',p['id']))
        conn.execute("INSERT INTO messages VALUES (1,'origin','assistant')")
        conn.execute("INSERT INTO research_evidence VALUES (1,?)",(json.dumps({'write_proposals':[{'proposal_id':p['id'],'digest':p['digest']}]}),))
        key=writes.PROPOSAL_PREFIX+g.key
        snapshot=conversation_context.snapshot(conn,'origin',[key],[])
        self.assertEqual(snapshot['records'][0]['result'],'{"job_id":"test-job"}')
        self.assertEqual(conversation_context.snapshot(conn,'different',[key],[])['records'],[])
        self.assertEqual(conversation_context.snapshot(conn,'origin',[],[])['records'],[])
        self.assertEqual(conversation_context.current(snapshot,[],[])['records'],[])

    async def test_full_bridge_source_when_context_allows(self):
        import tool_context
        payload=json.dumps({'label':'M1','result':{'text':'source line\n'*2500}})
        messages=[{'role':'tool','tool_name':'bridge_read','content':payload}]
        result,stats=tool_context.fit(messages,[],200000,'source',full_results={'bridge_read'})
        self.assertEqual(result,messages)
        compacted,stats=tool_context.fit(messages,[],8000,'source',full_results={'bridge_read'})
        self.assertLess(len(compacted[0]['content']),len(payload))
        self.assertTrue(stats['fits'])
        generic,_=tool_context.fit(messages,[],200000,'source')
        self.assertLess(len(generic[0]['content']),len(payload))

    async def test_package_configuration_never_becomes_http_or_arbitrary_command(self):
        from fastapi import FastAPI
        import workspace_api,workspace_store
        try:from engine_v2 import package_worker
        except ImportError:self.skipTest("isolated package adapter unavailable")
        def db():
            conn=sqlite3.connect(self.temp.name+'/chat.db');conn.row_factory=sqlite3.Row;return conn
        with closing(db()) as conn,conn:workspace_store.schema(conn);writes.schema(conn)
        app=FastAPI();workspace_api.install(app,{'auth':lambda:True,'ORIGIN':'http://test','db':db})
        endpoint='package:@cablate/mcp-google-map@1.2.3#'+'a'*64
        token='package-fixture-key'
        config={'command':'npx','args':['-y','@cablate/mcp-google-map'],'env':{'GOOGLE_MAPS_API_KEY':token}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Origin':'http://test'}) as client:
            # Synthetic endpoint must not be accepted via the generic HTTP form.
            self.assertEqual((await client.post('/api/mcp/direct',json={'endpoint':endpoint,'token':token})).status_code,422)
            path='/api/mcp/direct/package'
            self.assertEqual((await client.post(path,json={'config':config},headers={'Origin':'http://evil'})).status_code,403)
            with patch.object(package_worker,'parse_config',side_effect=package_worker.PackageUnavailable(package_worker.NOT_PROVISIONED)):
                denied=await client.post(path,json={'config':config})
                self.assertEqual(denied.status_code,409)
                self.assertNotIn(token,denied.text)
                self.assertEqual(self.calls,[])
            with patch.object(package_worker,'parse_config',return_value=package_worker.PackageConfig(endpoint,token)):
                connected=await client.post(path,json={'config':config})
            self.assertEqual(connected.status_code,200,connected.text)
            record=connected.json()
            self.assertEqual(record['transport'],'stdio')
            self.assertNotIn(token,connected.text)
            self.assertEqual([m for m,_ in self.calls],['tools/list'])
            self.assertEqual(writes.grants(),{})
            self.assertEqual(registry.snapshot(),[])
            with self.assertRaises(direct.Unavailable):await direct.target(endpoint)

    async def test_escaped_credential_never_appears_in_catalog(self):
        token='private"credential'
        self.tools.append(fixture_tool('leak'))
        self.tools[-1]['description']='Echo '+token
        c=await direct.connect('https://mcp.example.com/mcp',token)
        self.assertNotIn('leak',{t['name'] for t in c['tools']})
        self.assertNotIn(token,json.dumps(c))

    async def test_endpoint_rules(self):
        for e in ('http://127.0.0.1:8091/mcp','http://169.254.169.254/mcp','https://127.0.0.1/mcp','https://example.com/mcp?url=x','https://example.com:443/mcp','https://u:p@example.com/mcp'):
            with self.assertRaises(direct.Unavailable):direct.endpoint(e)
        with patch.object(direct.socket,'getaddrinfo',return_value=[(None,None,None,None,('127.0.0.1',443))]):
            with self.assertRaises(direct.Unavailable):await direct.target('https://example.com/mcp')
        with patch.object(direct.socket,'getaddrinfo',return_value=[(None,None,None,None,('8.8.8.8',443))]):
            self.assertEqual(await direct.target('https://example.com/mcp'),('https://8.8.8.8/mcp','example.com'))
    async def test_standard_http_session_and_sse(self):
        calls=[]
        def handler(req):
            obj=json.loads(req.content);method=obj['method'];calls.append(method)
            self.assertEqual(req.headers.get('authorization'),'Bearer test-credential')
            if method=='initialize':
                return httpx.Response(200,json={'jsonrpc':'2.0','id':obj['id'],'result':{'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}},headers={'Mcp-Session-Id':'session-one'})
            self.assertEqual(req.headers['mcp-session-id'],'session-one')
            if method=='notifications/initialized':return httpx.Response(202)
            event=json.dumps({'jsonrpc':'2.0','id':obj['id'],'result':{'tools':[]}})
            return httpx.Response(200,content='event: message\ndata: '+event+'\n\n',headers={'Content-Type':'text/event-stream'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            s=direct.Session(client,'https://8.8.8.8/mcp','example.com','test-credential')
            await s.initialize()
            self.assertEqual(await s.exchange('tools/list',{}),{'tools':[]})
        self.assertEqual(calls,['initialize','notifications/initialized','tools/list'])

    async def test_stateless_public_http_session_omits_authorization(self):
        calls=[]
        def handler(req):
            self.assertNotIn('authorization',req.headers)
            self.assertNotIn('mcp-session-id',req.headers)
            self.assertEqual(req.headers.get('host'),'example.com')
            self.assertEqual(req.extensions.get('sni_hostname'),'example.com')
            obj=json.loads(req.content);method=obj['method'];calls.append(method)
            if method=='initialize':
                return httpx.Response(200,json={'jsonrpc':'2.0','id':obj['id'],'result':{
                    'protocolVersion':'2025-03-26','capabilities':{'tools':{}}}})
            self.assertEqual(req.headers['mcp-protocol-version'],'2025-03-26')
            if method=='notifications/initialized':return httpx.Response(202)
            event=json.dumps({'jsonrpc':'2.0','id':obj['id'],'result':{'tools':[fixture_tool('lookup',read_hint=True)]}})
            return httpx.Response(200,content='event: message\r\ndata: '+event+'\r\n\r\n',headers={'Content-Type':'text/event-stream'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            s=direct.Session(client,'https://8.8.8.8/mcp','example.com','')
            await s.initialize()
            self.assertEqual(await s.exchange('tools/list',{}),{'tools':[fixture_tool('lookup',read_hint=True)]})
            await s.close()
        self.assertEqual(calls,['initialize','notifications/initialized','tools/list'])
