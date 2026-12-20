"""Real gateway/browser connection workflow against a private synthetic MCP server."""
import json
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest
from test_browser import browser_page,running_app,ollama_control

pytestmark=pytest.mark.browser
TOKEN='browser-only-synthetic-token'
SCHEMA={'type':'object','properties':{'sku':{'type':'string'}},'required':['sku'],'additionalProperties':False}


@pytest.fixture
def managed_mcp(monkeypatch):
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            if self.path!='/mcp' or self.headers.get('Authorization')!='Bearer '+TOKEN:
                self.send_error(401);return
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(payload['method'])
            if payload['method']!='tools/list':
                self.send_error(400);return
            body=json.dumps({'jsonrpc':'2.0','id':payload['id'],'result':{'tools':[{'name':'stock','inputSchema':SCHEMA,'annotations':{'readOnlyHint':True}}]}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps({'servers':[{
        'id':'warehouse','endpoint':f'http://127.0.0.1:{server.server_port}/mcp','token_env':'CREW_MCP_WAREHOUSE_TOKEN','tools':[{
            'name':'stock','description':'Reviewed inventory lookup','input_schema':SCHEMA,'read_only':True}]}]}))
    try:yield calls
    finally:server.shutdown();server.server_close();thread.join(timeout=2)


def test_legacy_connector_manager_is_not_exposed(managed_mcp,browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.set_viewport_size({'width':390,'height':844})
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#sidebar-toggle').click();page.locator('#plugins-open').click()
    expect(page.locator('#plugin-dialog')).to_be_visible()
    expect(page.locator('#mcp-manager')).to_have_count(0)
    expect(page.locator('#mcp-connection-list')).to_have_count(0)
    expect(page.locator('#mcp-add')).to_be_visible()
    assert managed_mcp==[], 'Opening Tools must not discover a legacy connector'
    assert TOKEN not in page.locator('#plugin-dialog').inner_text()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
