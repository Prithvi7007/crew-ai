"""Mobile browser review: real API and fixture write relay, no production mutation."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_browser import browser_page, running_app, ollama_control
from test_mcp_write import GRANT, ARGS, REMOTE, TOKEN

pytestmark=pytest.mark.browser

@pytest.fixture
def write_relay(monkeypatch):
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            if self.path!='/mcp' or self.headers.get('Authorization')!='Bearer '+TOKEN:
                self.send_error(401);return
            assert self.headers['X-Crew-Mcp-Relay-Policy']==GRANT['relay_policy']
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(payload['method'])
            if payload['method']=='tools/list':result={'tools':[REMOTE]}
            else:
                assert payload['method']=='tools/call' and payload['params']=={'name':GRANT['tool_name'],'arguments':ARGS}
                result={'isError':False,'content':[{'type':'text','text':'Fixture acknowledged'}]}
            body=json.dumps({'jsonrpc':'2.0','id':payload['id'],'result':result}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.setenv('CREW_MCP_WRITE_CATALOG_JSON',json.dumps({'grants':[{**GRANT,'endpoint':f'http://127.0.0.1:{server.server_port}/mcp'}]}))
    monkeypatch.setenv(GRANT['token_env'],TOKEN)
    try:yield calls
    finally:server.shutdown();server.server_close();thread.join(2)

def test_mobile_exact_review_and_approval(write_relay,browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({'width':390,'height':844});page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    # Simulate the equivalent model-prepared pending record via the same API.
    response=page.request.post(base+'/api/mcp/write/proposals?project_id=personal',headers={'Origin':base.rstrip('/')},data={'grant_key':GRANT['key'],'arguments':ARGS})
    assert response.ok,response.text()
    p=response.json();assert write_relay==['tools/list']
    page.locator('#sidebar-toggle').click();page.locator('#plugins-open').click()
    page.locator('#mcp-writes').click()
    panel=page.locator('#mcp-write-panel')
    expect(panel).to_contain_text('State: pending')
    approve=panel.get_by_role('button',name='Approve exact write once')
    expect(approve).to_be_disabled()
    panel.get_by_text('Review exact arguments and SHA-256').click()
    expect(panel).to_contain_text(p['digest']);expect(panel.locator('pre')).to_contain_text(ARGS['content'])
    expect(approve).to_be_enabled()
    assert TOKEN not in panel.inner_text() and write_relay==['tools/list']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.on('dialog',lambda d:d.accept());approve.click()
    expect(panel).to_contain_text('State: acknowledged');expect(approve).to_have_count(0)
    assert write_relay==['tools/list','tools/list','tools/call']
