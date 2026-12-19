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


def test_manage_connection_and_project_grant(managed_mcp,browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.set_viewport_size({'width':390,'height':844})
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#mcp-availability')).to_have_text('MCP: connect the reviewed connector under Plugins.')
    page.locator('#sidebar-toggle').click();page.locator('#plugins-open').click()
    page.locator('#mcp-manage').click()
    expect(page.locator('#mcp-connection-list')).to_contain_text('Not connected')
    field=page.get_by_label('Bearer credential for warehouse')
    expect(field).to_have_attribute('type','password')
    field.fill(TOKEN);page.get_by_role('button',name='Connect',exact=True).click()
    expect(page.locator('#mcp-connection-list')).to_contain_text('Connected')
    expect(page.locator('#plugin-error')).to_contain_text('Inspect and enable')
    expect(field).to_have_value('')
    assert TOKEN not in page.locator('#plugin-dialog').inner_text()
    grant=page.get_by_role('checkbox',name='Enable warehouse: stock',exact=False)
    expect(grant).not_to_be_checked();grant.check()
    expect(page.locator('#plugin-error')).to_contain_text('Grants saved')
    expect(page.locator('#mcp-availability')).to_have_text('MCP: 1 native project tool(s) available to the model.')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.on('dialog',lambda d:d.accept())
    page.get_by_role('button',name='Disconnect',exact=True).click()
    expect(page.locator('#mcp-connection-list')).to_contain_text('Not connected')
    expect(page.locator('#plugin-list')).to_contain_text('Unavailable MCP grant')
    expect(page.locator('#plugin-error')).to_contain_text('Existing tool grants cannot dispatch')
    expect(page.locator('#mcp-availability')).to_have_text('MCP: connect the reviewed connector under Plugins.')
    assert managed_mcp==['tools/list']
    page.locator('[data-close="plugin-dialog"]').click()
    expect(page.locator('#mcp-connection-list')).to_be_empty()
