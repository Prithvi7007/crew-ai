import asyncio
import json
import importlib.util
import os
import tempfile
from contextlib import asynccontextmanager
from copy import deepcopy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if any(importlib.util.find_spec(name) is None
       for name in ("mcp", "jsonschema", "referencing", "httpx")):
    raise unittest.SkipTest("isolated SDK and schema dependencies are not installed")

import httpx

from engine_v2 import connectors as c


TOKEN = "private-credential-test"
PUBLIC = "https://mcp.example.com/mcp"
SID = "direct-0123456789abcdef"
OTHER = "direct-abcd1234efab5678"


def binding(sid=SID, token=TOKEN):
    return c._Binding(sid, PUBLIC, "a" * 64, token)


def tool(name="lookup"):
    return {"name": name, "description": "Look up a record.",
            "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
            "outputSchema": {"type": "object"}}


class FakeSession:
    def __init__(self, tools):
        self.tools = tools
        self.calls = []
        self.closed = False
        self.fail = False

    async def discover(self):
        return deepcopy(self.tools)

    async def invoke(self, name, arguments):
        self.calls.append((name, arguments))
        if self.fail:
            raise RuntimeError(TOKEN)
        return {"content": [{"type": "text", "text": "receipt"}], "isError": False}


class ConnectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bindings = {SID: binding()}
        self.sessions = {SID: FakeSession([tool()])}

        @asynccontextmanager
        async def open_session(config):
            session = self.sessions[config.server_id]
            try:
                yield session
            finally:
                session.closed = True

        self.configured = patch.object(c, "_configured", side_effect=lambda: (self.bindings.copy(), []))
        self.opener = patch.object(c, "_open_session", side_effect=open_session)
        self.configured.start()
        self.opener.start()
        self.addCleanup(self.configured.stop)
        self.addCleanup(self.opener.stop)

    async def test_discovery_and_same_session_invocation_cleanup(self):
        async with c.open_catalogs() as manager:
            self.assertEqual(len(manager.snapshots), 1)
            snapshot = manager.snapshots[0]
            self.assertEqual(snapshot.server_id, SID)
            self.assertEqual(snapshot.connection_revision, binding().revision)
            self.assertNotIn(TOKEN, repr(manager.snapshots))
            self.assertEqual([t.name for t in snapshot.catalog.tools], ["lookup"])
            self.assertEqual(self.sessions[SID].calls, [])
            await manager.prepare_invoke(SID, "lookup")
            receipt = await manager.invoke(SID, "lookup", {"id": "a"})
            self.assertFalse(receipt["isError"])
            self.assertEqual(self.sessions[SID].calls, [("lookup", {"id": "a"})])
        self.assertTrue(self.sessions[SID].closed)
        with self.assertRaises(c.ConnectorUnavailable):
            await manager.invoke(SID, "lookup", {})

    async def test_service_identity_aliases_deduplicate_and_preserve_collisions(self):
        self.sessions[SID].server_names = ("Atlas Search", "Atlas Search", TOKEN, "https://bad.example/path")
        self.bindings[OTHER] = binding(OTHER, token="other-secret")
        self.sessions[OTHER] = FakeSession([tool()])
        self.sessions[OTHER].server_names = ("Atlas Search", "other-secret")
        async with c.open_catalogs() as manager:
            self.assertEqual(manager.connector_names, {
                "Atlas Search": [SID, OTHER], "example": [SID, OTHER]})
            self.assertEqual(self.sessions[SID].calls, [])
            self.assertEqual(self.sessions[OTHER].calls, [])
        self.assertEqual(manager.connector_names, {})

    async def test_unknown_tool_and_rotated_credentials_fail_closed(self):
        async with c.open_catalogs() as manager:
            with self.assertRaises(c.ConnectorUnavailable):
                await manager.invoke(SID, "not_discovered", {})
            with self.assertRaises(c.ConnectorUnavailable):
                await manager.invoke("https://attacker.example/", "lookup", {})
            self.bindings[SID] = binding(token="new-private-credential")
            self.assertNotEqual(self.bindings[SID].revision, binding().revision)
            with self.assertRaises(c.ConnectorUnavailable):
                await manager.invoke(SID, "lookup", {})
            self.assertEqual(self.sessions[SID].calls, [])

    async def test_prepare_denies_schema_annotations_and_output_drift(self):
        for field, changed in (("inputSchema", {"type": "object", "required": ["id"]}),
                               ("annotations", {"destructiveHint": True}),
                               ("outputSchema", {"type": "object", "required": ["x"]})):
            self.sessions[SID].tools = [tool()]
            async with c.open_catalogs() as manager:
                self.sessions[SID].tools[0][field] = changed
                with self.assertRaises(c.ConnectorUnavailable):
                    await manager.prepare_invoke(SID, "lookup")
                with self.assertRaises(c.ConnectorUnavailable):
                    await manager.invoke(SID, "lookup", {})
                self.assertEqual(self.sessions[SID].calls, [])

    async def test_discovery_drops_secrets_duplicates_and_isolates_failures(self):
        self.sessions[SID].tools.extend([tool("duplicate"), tool("duplicate"),
                                         {**tool("echo"), "description": TOKEN}])
        self.bindings[OTHER] = binding(OTHER)  # no corresponding session -> failure
        async with c.open_catalogs() as manager:
            self.assertEqual([s.server_id for s in manager.snapshots], [SID])
            self.assertEqual([t.name for t in manager.snapshots[0].catalog.tools], ["lookup"])
            self.assertNotIn(TOKEN, repr(manager.diagnostics))
            self.assertTrue(any(d.server_id == OTHER for d in manager.diagnostics))
            for name in ("duplicate", "echo"):
                with self.assertRaises(c.ConnectorUnavailable):
                    await manager.invoke(SID, name, {})

    async def test_development_bridge_tools_not_exposed_even_if_advertised(self):
        self.sessions[SID].tools.extend([tool("crew_repo_status"),tool("rea_lab_status"),tool("wedding_db_report")])
        async with c.open_catalogs() as manager:
            self.assertEqual([t.name for t in manager.snapshots[0].catalog.tools],["lookup"])
            for name in ("crew_repo_status","rea_lab_status","wedding_db_report"):
                with self.assertRaises(c.ConnectorUnavailable):
                    await manager.invoke(SID,name,{})
        self.assertEqual(self.sessions[SID].calls,[])

    async def test_connector_credentials_are_not_arguments(self):
        self.bindings[OTHER]=binding(OTHER,token="other-secret")
        async with c.open_catalogs() as manager:
            for value in (TOKEN,"other-secret"):
                with self.assertRaises(c.ConnectorUnavailable):
                    manager.validate_arguments(SID,"lookup",{"id":value})
                self.assertEqual(self.sessions[SID].calls,[])

    async def test_failed_dispatch_is_not_retried(self):
        self.sessions[SID].fail = True
        async with c.open_catalogs() as manager:
            for _ in range(2):
                with self.assertRaises(c.ConnectorUnavailable) as failure:
                    await manager.invoke(SID, "lookup", {})
                self.assertNotIn(TOKEN, str(failure.exception))
            self.assertEqual(self.sessions[SID].calls, [("lookup", {})])
            self.assertEqual(manager.snapshots,[])

    async def test_tool_call_deadline_is_bounded_and_other_connectors_remain_active(self):
        self.bindings[OTHER]=binding(OTHER)
        self.sessions[OTHER]=FakeSession([tool()])
        async def delayed(name,args):
            self.sessions[SID].calls.append((name,args))
            await asyncio.sleep(.2)
            return {'content':[],'isError':False}
        self.sessions[SID].invoke=delayed
        async with c.open_catalogs() as manager:
            with patch.object(c,'_tool_timeout_seconds',return_value=.05):
                await manager.prepare_invoke(SID,'lookup')
                with self.assertRaises(c.ConnectorUnavailable):
                    await manager.invoke(SID,'lookup',{})
            self.assertEqual([item.server_id for item in manager.snapshots],[OTHER])
            await manager.prepare_invoke(OTHER,'lookup')
            self.assertFalse((await manager.invoke(OTHER,'lookup',{}))['isError'])
            self.assertEqual(self.sessions[SID].calls,[('lookup',{})])

    async def test_operator_timeout_configuration_is_bounded(self):
        for raw,expected in [('1',1),('300',300),('0',120),('301',120),('bad',120)]:
            with patch.dict(os.environ,{'CREW_MCP_TOOL_TIMEOUT_SECONDS':raw}):
                self.assertEqual(c._tool_timeout_seconds(),expected)


class TrustedConfigTests(unittest.TestCase):
    def test_all_thirteen_integrations_fit_shared_connection_capacity(self):
        from mcp_connections import MAX_DIRECT_CONNECTORS
        self.assertEqual(c.MAX_CONNECTORS, MAX_DIRECT_CONNECTORS)
        self.assertGreaterEqual(MAX_DIRECT_CONNECTORS, 13)
        records = [
            {"id": f"direct-{i:016x}", "endpoint": PUBLIC, "epoch": "a" * 64, "token": TOKEN}
            for i in range(MAX_DIRECT_CONNECTORS + 1)
        ]
        direct = SimpleNamespace(records=lambda: records[:MAX_DIRECT_CONNECTORS])
        registry = SimpleNamespace(catalogs=lambda: ({}, {}))
        with patch.dict(sys.modules, {"mcp_direct": direct, "mcp_registry": registry}):
            configured, _ = c._configured()
            self.assertEqual(len(configured), MAX_DIRECT_CONNECTORS)
            direct.records = lambda: records
            with self.assertRaises(c.ConnectorUnavailable):
                c._configured()


    def test_legacy_and_managed_are_not_upgraded_and_collisions_denied(self):
        records = [{"id": SID, "endpoint": PUBLIC, "epoch": "a" * 64, "token": TOKEN},
                   {"id": OTHER, "endpoint": PUBLIC, "epoch": "b" * 64, "token": TOKEN}]
        direct = SimpleNamespace(records=lambda: records)
        registry = SimpleNamespace(catalogs=lambda: ({SID: object()}, {"managed": object()}))
        with patch.dict(sys.modules, {"mcp_direct": direct, "mcp_registry": registry}):
            configured, messages = c._configured()
        self.assertEqual(list(configured), [OTHER])
        self.assertEqual({m.server_id for m in messages}, {SID, "managed"})


class RawStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_pinned_url_tls_sni_host_and_trusted_auth(self):
        sent = []

        async def responder(request):
            sent.append(request)
            return httpx.Response(200, stream=RawStream([b"ok"]), headers={"Set-Cookie": "bad=1"})

        transport = c._PinnedTransport("https://8.8.8.8/mcp", "mcp.example.com", TOKEN,
                                       inner=httpx.MockTransport(responder))
        async with httpx.AsyncClient(transport=transport, trust_env=False,
                                     follow_redirects=False) as client:
            result = await client.post("https://8.8.8.8/mcp", content=b"request",
                                       headers={"Host": "attacker", "Authorization": "bad",
                                                "Cookie": "a=b", "Accept-Encoding": "gzip"})
            self.assertEqual(result.text, "ok")
            self.assertNotIn("set-cookie", result.headers)
            request = sent[0]
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.headers["Host"], "mcp.example.com")
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(request.headers["Accept-Encoding"], "identity")
            self.assertNotIn("cookie", request.headers)
            self.assertEqual(request.extensions["sni_hostname"], "mcp.example.com")
            for bad in ("https://mcp.example.com/mcp", "https://8.8.8.8/mcp?foo=1",
                        "https://8.8.8.8/different", "http://127.0.0.1:8777/mcp"):
                with self.assertRaises(c.ConnectorUnavailable):
                    await client.post(bad)
        self.assertEqual(len(sent), 1)

    async def test_reject_redirect_encoding_and_oversized_stream(self):
        for status, headers, chunks in ((302, {"location": PUBLIC}, [b"x"]),
                                        (200, {"content-encoding": "gzip"}, [b"x"]),
                                        (200, {}, [b"x" * (c.PUBLIC_RESPONSE_LIMIT + 1)])):
            raw = RawStream(chunks)
            transport = c._PinnedTransport("https://8.8.8.8/mcp", "mcp.example.com", TOKEN,
                                          inner=httpx.MockTransport(
                                              lambda req: httpx.Response(status, headers=headers, stream=raw)))
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(c.ConnectorUnavailable):
                    await client.post("https://8.8.8.8/mcp")
            self.assertTrue(raw.closed)

    async def test_loopback_bridge_is_not_a_product_transport(self):
        with self.assertRaises(c.ConnectorUnavailable):
            c._PinnedTransport(c.LOCAL,None,"",inner=httpx.MockTransport(lambda _:self.fail("network called")))
        with self.assertRaises(c.ConnectorUnavailable):
            async with c._open_session(c._Binding(SID,c.LOCAL,"a"*64,"")):
                self.fail("bridge connection opened")


class OfficialSdkTests(unittest.IsolatedAsyncioTestCase):
    async def test_sequential_slow_calls_outlive_discovery_deadline(self):
        requests = []
        async def responder(request):
            msg=json.loads(request.content); method=msg['method']; requests.append(method)
            if method=='initialize':
                result={'protocolVersion':msg['params']['protocolVersion'], 'capabilities':{'tools':{}},
                        'serverInfo':{'name':'slow fixture','version':'1'}}
            elif method=='notifications/initialized':
                return httpx.Response(202,stream=RawStream([]))
            elif method=='tools/list':
                result={'tools':[tool('first'),tool('second')]}
            elif method=='tools/call':
                # Exceeds the test's intentionally short discovery deadline.
                await asyncio.sleep(.4)
                self.assertEqual(request.extensions['timeout']['read'],1)
                result={'content':[{'type':'text','text':msg['params']['name']}],
                        'structuredContent':{'ok':True},'isError':False}
            else:raise AssertionError(method)
            return httpx.Response(200,headers={'Content-Type':'application/json'},
                stream=RawStream([json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':result}).encode()]))
        async def target(endpoint):
            return 'https://8.8.8.8/mcp','mcp.example.com'
        with patch.dict(sys.modules,{'mcp_direct':SimpleNamespace(target=target)}), \
             patch.dict(os.environ,{'CREW_MCP_TOOL_TIMEOUT_SECONDS':'1'}), \
             patch.object(c,'MAX_CATALOG_SECONDS',.3), \
             patch.object(c,'DISCOVERY_REQUEST_SECONDS',.2), \
             patch.object(c,'_configured',return_value=({SID:binding()},[])), \
             patch.object(c.httpx,'AsyncHTTPTransport',return_value=httpx.MockTransport(responder)):
            async with c.open_catalogs() as manager:
                for name in ('first','second'):
                    await manager.prepare_invoke(SID,name)
                    result=await manager.invoke(SID,name,{})
                    self.assertEqual(result['content'][0]['text'],name)
        self.assertEqual(requests.count('tools/call'),2)
        self.assertEqual(requests.count('tools/list'),3)
        self.assertEqual(requests.count('initialize'),1)

    async def test_public_connection_setup_and_official_sdk_reuse_persisted_empty_token(self):
        import mcp_direct as direct
        requests=[]
        wire_tool=tool('lookup')
        wire_tool['inputSchema']['required']=['id']

        async def responder(request):
            self.assertEqual(request.url,httpx.URL('https://8.8.8.8/mcp'))
            self.assertEqual(request.headers['host'],'mcp.example.com')
            self.assertEqual(request.extensions['sni_hostname'],'mcp.example.com')
            self.assertNotIn('authorization',request.headers)
            self.assertNotIn('mcp-session-id',request.headers)
            self.assertEqual(request.method,'POST')
            message=json.loads(request.content)
            method=message['method'];requests.append(method)
            if method=='initialize':
                result={'protocolVersion':'2025-03-26','capabilities':{'tools':{}},
                        'serverInfo':{'name':'public fixture','version':'1'}}
            elif method=='notifications/initialized':
                return httpx.Response(202,stream=RawStream([]))
            elif method=='tools/list':
                result={'tools':[wire_tool]}
            elif method=='tools/call':
                self.assertEqual(message['params'],{'name':'lookup','arguments':{'id':'123'}})
                result={'content':[{'type':'text','text':'public receipt'}],
                        'structuredContent':{'value':'ok'},'isError':False}
            else:raise AssertionError(method)
            reply={'jsonrpc':'2.0','id':message['id'],'result':result}
            # Hosted Streamable HTTP may return JSON or SSE with no session ID.
            payload=f'event: message\ndata: {json.dumps(reply)}\n\n'.encode()
            return httpx.Response(200,headers={'Content-Type':'text/event-stream'},stream=RawStream([payload]))

        async def target(endpoint):
            self.assertEqual(endpoint,PUBLIC)
            return 'https://8.8.8.8/mcp','mcp.example.com'

        real_client=httpx.AsyncClient
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ,{'CREW_AI_DB':tmp+'/chat.db','CREW_MCP_REGISTRY_JSON':'','CREW_MCP_MANAGER_CATALOG_JSON':''}), \
             patch.object(direct,'target',side_effect=target), \
             patch.object(direct,'LOCK',asyncio.Lock()):
            with patch.object(direct.httpx,'AsyncClient',side_effect=lambda **kw:real_client(transport=httpx.MockTransport(responder),**kw)):
                connected=await direct.connect(PUBLIC,'')
            sid=connected['id']
            self.assertNotIn('token',connected)
            self.assertEqual(direct.load(sid)['token'],'')
            self.assertEqual(requests,['initialize','notifications/initialized','tools/list'])
            with patch.object(c.httpx,'AsyncHTTPTransport',return_value=httpx.MockTransport(responder)):
                async with c.open_catalogs() as manager:
                    self.assertEqual([s.server_id for s in manager.snapshots],[sid])
                    self.assertEqual([t.name for t in manager.snapshots[0].catalog.tools],['lookup'])
                    self.assertNotIn('tools/call',requests)
                    await manager.prepare_invoke(sid,'lookup')
                    receipt=await manager.invoke(sid,'lookup',{'id':'123'})
                    self.assertEqual(receipt['structuredContent'],{'value':'ok'})
                    self.assertEqual(receipt['content'][0]['text'],'public receipt')
                    self.assertFalse(receipt['isError'])
            self.assertEqual(requests.count('initialize'),2)
            self.assertEqual(requests.count('tools/list'),3)
            self.assertEqual(requests.count('tools/call'),1)

    async def test_official_sdk_initializes_lists_calls_and_terminates_with_no_network(self):
        requests = []

        async def responder(request):
            self.assertEqual(request.url, httpx.URL("https://8.8.8.8/mcp"))
            self.assertEqual(request.extensions["sni_hostname"], "mcp.example.com")
            self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
            if request.method in ("GET", "DELETE"):
                requests.append(request.method)
                return httpx.Response(405 if request.method == "GET" else 204,
                                      stream=RawStream([]))
            msg = json.loads(request.content)
            method = msg["method"]
            requests.append(method)
            if method == "initialize":
                self.assertEqual(msg["params"]["capabilities"], {})
                result = {"protocolVersion": msg["params"]["protocolVersion"],
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "Developer BOX", "version": "1"}}
            elif method == "notifications/initialized":
                return httpx.Response(202, stream=RawStream([]))
            elif method == "tools/list":
                result = {"tools": [tool()]}
            elif method == "tools/call":
                self.assertEqual(msg["params"]["name"], "lookup")
                self.assertEqual(msg["params"]["arguments"], {"id": "123"})
                result = {"content": [{"type": "text", "text": TOKEN}],
                          "structuredContent": {"test": TOKEN}, "isError": False}
            else:
                raise AssertionError(method)
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
            return httpx.Response(200, headers={"Content-Type": "application/json",
                                               "Mcp-Session-Id": "fake-session"},
                                  stream=RawStream([json.dumps(reply).encode()]))

        async def target(endpoint):
            self.assertEqual(endpoint, PUBLIC)
            return "https://8.8.8.8/mcp", "mcp.example.com"

        with patch.dict(sys.modules, {"mcp_direct": SimpleNamespace(target=target)}), \
             patch.object(c, "_configured", side_effect=lambda: ({SID: binding()}, [])), \
             patch.object(c.httpx, "AsyncHTTPTransport", return_value=httpx.MockTransport(responder)):
            async with c.open_catalogs() as manager:
                self.assertEqual([s.server_id for s in manager.snapshots], [SID])
                self.assertEqual(manager.connector_names, {"Developer BOX": [SID], "example": [SID]})
                # The real SDK handshake, not the endpoint or a test-only
                # alias, must route the exact previously failing user intent.
                from engine_v2.operations import catalog_mentions, discovery_needed
                request = ("Use Developer BOX to inspect the current workspace "
                           "b1030948927742f9af00187f473e0026 and verify its GitHub PR CI status "
                           "by starting a fresh CI verification. Return its current terminal result. "
                           "Do not modify files, merge or deploy anything.")
                hints = catalog_mentions(request, [], connector_names=manager.connector_names)
                self.assertTrue(discovery_needed(hints))
                self.assertEqual(hints["servers"], [SID])
                self.assertNotIn("required", hints)
                self.assertNotIn("allows_action", hints)
                await manager.prepare_invoke(SID, "lookup")
                receipt = await manager.invoke(SID, "lookup", {"id": "123"})
                self.assertEqual(receipt["structuredContent"]["test"], "[REDACTED]")
                self.assertEqual(receipt["content"][0]["text"], "[REDACTED]")
        self.assertEqual(requests.count("initialize"), 1)
        self.assertEqual(requests.count("tools/list"), 2)
        self.assertEqual(requests.count("tools/call"), 1)
        self.assertEqual(requests.count("DELETE"), 1)


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_page_limit(self):
        class Endless:
            async def list_tools(self, *, cursor):
                return SimpleNamespace(tools=[], nextCursor="next")
        session = c._BoundedSession(Endless())
        await session.list_tools(cursor=None)
        for _ in range(c.MAX_PAGES - 1):
            await session.list_tools(cursor="next")
        with self.assertRaises(c.ConnectorUnavailable):
            await session.list_tools(cursor="next")


if __name__ == "__main__":
    unittest.main()
