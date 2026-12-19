"""Write proposal and exact approval over the real loopback JSON-RPC transport."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import app as a
import mcp_transport
from test_mcp_write import GRANT, ARGS, REMOTE, TOKEN, propose, approval


@pytest.fixture
def write_relay(monkeypatch):
    """Shared strict wire-level fixture for backend and real-browser tests."""
    calls=[]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass

        def do_POST(self):
            if self.path!='/mcp' or self.headers.get('Authorization')!='Bearer '+TOKEN:
                self.send_error(401);return
            assert self.headers['X-Crew-Mcp-Relay-Policy']==GRANT['relay_policy']
            assert self.headers['Mcp-Protocol-Version']==mcp_transport.PROTOCOL
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert set(payload)=={'jsonrpc','id','method','params'}
            assert payload['jsonrpc']=='2.0' and re.fullmatch(r'[0-9a-f]{32}',payload['id'])
            method=payload['method']
            assert self.headers['Mcp-Method']==method
            params=dict(payload['params'])
            meta=params.pop('_meta')
            assert meta['io.modelcontextprotocol/protocolVersion']==mcp_transport.PROTOCOL
            assert meta['io.modelcontextprotocol/clientInfo']['name']=='CREW AI'
            if method=='tools/list':
                assert not params and self.headers.get('Mcp-Name') is None
                result={'tools':[REMOTE]}
            else:
                assert method=='tools/call'
                assert self.headers['Mcp-Name']==GRANT['tool_name']
                assert params=={'name':GRANT['tool_name'],'arguments':ARGS}
                result={'isError':False,'content':[{'type':'text','text':'Fixture acknowledged'}]}
            calls.append(method)
            body=json.dumps({'jsonrpc':'2.0','id':payload['id'],'result':result}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON',raising=False)
    monkeypatch.delenv('CREW_MCP_MANAGER_CATALOG_JSON',raising=False)
    monkeypatch.setenv('CREW_MCP_WRITE_CATALOG_JSON',json.dumps({'grants':[{**GRANT,'endpoint':f'http://127.0.0.1:{server.server_port}/mcp'}]}))
    monkeypatch.setenv(GRANT['token_env'],TOKEN)
    try:yield calls
    finally:server.shutdown();server.server_close();thread.join(2)


def test_real_wire_exact_approval(write_relay,tmp_path,monkeypatch):
    """Do not mock httpx or rpc: exercise the same transport as the browser test."""
    monkeypatch.setattr(a,'DB',tmp_path/'chat.db')
    monkeypatch.setattr(a,'PASSWORD','wire-test-password-long-enough')
    monkeypatch.setattr(a,'ORIGIN','')
    with TestClient(a.app) as client:
        client.auth=(a.USERNAME,a.PASSWORD)
        response=propose(client)
        assert response.status_code==200,response.text
        proposal=response.json()
        assert proposal['state']=='pending' and proposal['arguments']==ARGS
        assert write_relay==['tools/list']
        assert approval(client,proposal,'0'*64).status_code==409
        assert write_relay==['tools/list']
        response=approval(client,proposal)
        assert response.status_code==200,response.text
        assert response.json()['state']=='acknowledged'
        assert write_relay==['tools/list','tools/list','tools/call']
        assert approval(client,proposal).status_code==409
        assert write_relay==['tools/list','tools/list','tools/call']
        listed=client.get('/api/mcp/write/proposals?project_id=personal').json()
        assert len(listed)==1 and listed[0]['state']=='acknowledged'
        assert TOKEN not in json.dumps(listed)
