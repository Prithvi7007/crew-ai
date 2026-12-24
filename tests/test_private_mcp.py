"""Private connector regression suite: operator allowlist, real SDK and grant isolation."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import mcp_direct as direct
from engine_v2.connectors import _PinnedTransport, ConnectorUnavailable, open_catalogs

ENV='CREW_MCP_PRIVATE_ENDPOINTS_JSON'
FIXTURE=Path(__file__).parent/'fixtures'/'engine_v2_fastmcp.py'
TOKEN='x'*40

class PrivateEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.env=patch.dict(os.environ,{'CREW_AI_DB':str(self.root/'chat.db'),ENV:'','CREW_MCP_REGISTRY_JSON':'','CREW_MCP_MANAGER_CATALOG_JSON':''})
        self.env.start();self.addCleanup(self.env.stop)
        self.lock=patch.object(direct,'LOCK',asyncio.Lock());self.lock.start();self.addCleanup(self.lock.stop)
    async def test_explicit_exact_endpoint_only(self):
        endpoint='http://127.0.0.1:18942/mcp'
        with self.assertRaises(direct.Unavailable):await direct.target(endpoint)
        os.environ[ENV]=json.dumps([endpoint])
        self.assertEqual(await direct.target(endpoint),(endpoint,None))
        for bad in ('http://localhost:18942/mcp','http://127.0.0.1:18943/mcp','http://127.0.0.1:18942/admin',
                    'http://127.0.0.1:18942/mcp?x=1','http://10.0.0.1:18942/mcp','http://127.0.0.1:8777/mcp',
                    'http://127.0.0.1:18942/mcp#x'):
            with self.assertRaises(direct.Unavailable):await direct.target(bad)
        for token in ('','short'):
            with self.assertRaises(direct.Unavailable):await direct.connect(endpoint,token)
    async def test_malformed_or_reserved_allowlist_fails_closed(self):
        endpoint='http://127.0.0.1:18942/mcp'
        for invalid in ('{',json.dumps([endpoint,endpoint]),json.dumps([endpoint,direct.LOCAL]),json.dumps([endpoint,'http://127.0.0.1:18080/mcp'])):
            os.environ[ENV]=invalid
            with self.assertRaises(direct.Unavailable):await direct.target(endpoint)
    async def test_real_sdk_connection_is_profile_and_policy_scoped(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        proc=subprocess.Popen([sys.executable,str(FIXTURE),'streamable-http',str(port)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        def cleanup():
            proc.terminate()
            try:proc.wait(5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        self.addCleanup(cleanup)
        for _ in range(100):
            try:
                _,writer=await asyncio.open_connection('127.0.0.1',port);writer.close();await writer.wait_closed();break
            except OSError:await asyncio.sleep(.05)
        else:self.fail('fixture listener unavailable')
        endpoint=f'http://127.0.0.1:{port}/mcp'
        os.environ[ENV]=json.dumps([endpoint])
        c=await direct.connect(endpoint,TOKEN)
        self.assertEqual(c['endpoint'],endpoint)
        self.assertNotIn(TOKEN,json.dumps(c))
        scalar=next(t for t in c['tools'] if t['name']=='scalar')
        with self.assertRaises(direct.Unavailable):await direct.review(c['id'],'scalar','read','personal',scalar['fingerprint'])
        async with open_catalogs({c['id']}) as manager:
            self.assertEqual(len(manager.snapshots),1)
            await manager.prepare_invoke(c['id'],'scalar')
            result=await manager.invoke(c['id'],'scalar',{'value':'private fixture'})
            self.assertFalse(result['isError'])
            self.assertIn('private fixture',json.dumps(result))
            other=self.root/'secondary';other.mkdir()
            with patch.dict(os.environ,{'CREW_AI_DB':str(other/'chat.db'),ENV:''}):
                self.assertEqual(direct.records(),[])
                with self.assertRaises(ConnectorUnavailable):await manager.prepare_invoke(c['id'],'scalar')
        os.environ[ENV]=''
        self.assertEqual(direct.records(),[])
    async def test_transport_rejects_redirect_and_policy_removal(self):
        endpoint='http://127.0.0.1:18942/mcp';os.environ[ENV]=json.dumps([endpoint])
        seen=[]
        async def handle(req):
            seen.append((str(req.url),req.headers.get('Authorization')))
            return httpx.Response(302,headers={'Location':'http://127.0.0.1:8091/'})
        async with httpx.AsyncClient(transport=_PinnedTransport(endpoint,None,TOKEN,inner=httpx.MockTransport(handle)),follow_redirects=True) as client:
            with self.assertRaises(ConnectorUnavailable):await client.post(endpoint,json={})
            os.environ[ENV]=''
            with self.assertRaises(ConnectorUnavailable):await client.post(endpoint,json={})
        self.assertEqual(seen,[(endpoint,'Bearer '+TOKEN)])
