"""Real browser coverage. All model responses come from the fixture below."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
ROOT = Path(__file__).resolve().parents[1]
ANSWER = 'Hello from the simulated local model 👋'

def wait_for_browser_value(page, expression, timeout=15):
    # Playwright's wait_for_function may internally eval its expression during
    # polling, which strict app CSP correctly rejects. Evaluate directly via
    # Playwright instead, while pumping browser events between checks.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if page.evaluate(expression):
            return
        page.wait_for_timeout(25)
    pytest.fail('Browser condition did not become true: ' + expression)



@pytest.fixture
def ollama_control():
    return {'offline': False, 'hold': False, 'started': threading.Event(), 'release': threading.Event(), 'calls': []}


@pytest.fixture
def running_app(tmp_path, ollama_control):
    class Ollama(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if ollama_control['offline']:
                self.send_error(503)
                return
            if self.path == '/api/ps':
                data = json.dumps({'models': [{'name': 'large-test-model', 'context_length': 65536}]}).encode()
            else:
                data = json.dumps({'models': [{'name': 'large-test-model', 'size': 1000}, {'name': 'small-test-model', 'size': 100}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path == '/api/show':
                data = json.dumps({'model_info': {'general.architecture': 'fixture', 'fixture.context_length': 131072}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if body.get('format'):
                schema=body['format'];properties=schema.get('properties',{})
                if 'memories' in properties and ollama_control.get('memory_release') is not None:
                    ollama_control['memory_release'].wait(15)
                result={'summary':'Earlier synthetic conversation summary.'} if 'summary' in properties else {'memories':ollama_control.get('memory_candidates',[])}
                data=(json.dumps({'message':{'content':json.dumps(result)},'done':True,'eval_count':3})+'\n').encode()
                self.send_response(200);self.send_header('Content-Type','application/x-ndjson');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
            ollama_control['calls'].append(body)
            hold = ollama_control['hold']
            chunks = ollama_control.get('chunks', ['Hello from ', 'the simulated local model 👋'])
            events = [{'message': {'content': chunk}, 'done': False} for chunk in chunks]
            if ollama_control.get('reasoning'):
                events.insert(0, {'message': {'thinking': ollama_control['reasoning']}, 'done':False})
            events.append({'done': True, 'eval_count': 8, 'eval_duration': 1000000000, 'done_reason': 'stop'})
            data = [(json.dumps(event, ensure_ascii=False) + '\n').encode() for event in events]
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.send_header('Content-Length', str(sum(map(len, data))))
            self.end_headers()
            try:
                for index, chunk in enumerate(data):
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if index == 0:
                        ollama_control['started'].set()
                        if hold:
                            ollama_control['release'].wait(20)
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Ollama)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {**os.environ, 'CREW_AI_PASSWORD': 'browser-test-password-only',
           'CREW_AI_USER': 'crew', 'CREW_AI_DB': str(tmp_path / 'chat.db'),
           'CREW_AI_REVISION': 'browser-test', 'CREW_AI_ORIGIN': '',
           'OLLAMA_URL': f'http://127.0.0.1:{upstream.server_port}', 'CREW_MEMORY_DEFAULT_MODE':'explicit'}
    log = (tmp_path / 'server.log').open('w+')
    process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
    base = f'http://127.0.0.1:{port}'
    ollama_control['gateway']={'process':process,'env':env,'port':port,'log':log}
    try:
        for _ in range(100):
            if process.poll() is not None:
                log.seek(0)
                pytest.fail('App failed to start: ' + log.read())
            try:
                urllib.request.urlopen(base, timeout=0.2)
            except urllib.error.HTTPError as error:
                if error.code == 401:
                    break
            except OSError:
                pass
            time.sleep(0.05)
        else:
            pytest.fail('App startup timed out')
        yield base
    finally:
        ollama_control['release'].set()
        if ollama_control.get('memory_release') is not None:ollama_control['memory_release'].set()
        process=ollama_control['gateway']['process']
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        upstream.shutdown()
        upstream.server_close()
        log.close()


@pytest.fixture
def browser_page(running_app):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        options = {'headless': True}
        if os.getenv('CREW_AI_TEST_BROWSER'):
            options['executable_path'] = os.environ['CREW_AI_TEST_BROWSER']
        browser = playwright.chromium.launch(**options)
        context = browser.new_context(http_credentials={'username': 'crew', 'password': 'browser-test-password-only'}, viewport={'width': 1440, 'height': 900})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        yield page, running_app
        assert errors == [], errors
        context.close()
        browser.close()


def test_chat_streams_persists_and_shows_build(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.goto(base)
    version = (ROOT / 'VERSION').read_text().strip()
    expect(page.locator('#build')).to_have_text(f'v{version} · browser-test')
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#model')).to_have_value('small-test-model')
    page.get_by_role('textbox', name='Message', exact=True).fill('Browser connection test')
    page.locator('#send').click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('#status')).to_have_text('Saved to history')
    page.reload()
    page.locator('#history button').click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('.turn.user .body')).to_have_text('Browser connection test')


def test_reconnect_preserves_draft_and_mobile_fits(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': 390, 'height': 844})
    page.route('**/api/models', lambda route: route.fulfill(status=503, json={'detail': 'Ollama is unreachable.'}))
    page.goto(base)
    expect(page.locator('#send')).to_be_disabled()
    expect(page.locator('#status')).to_have_text('Ollama is unreachable.')
    page.locator('#prompt').fill('Keep my draft')
    page.unroute('**/api/models')
    page.locator('#health-toggle').click()
    page.get_by_role('button', name='Retry connection').click()
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#prompt')).to_have_value('Keep my draft')
    expect(page.locator('#build')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.locator('#send').click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('#status')).to_have_text('Saved to history')


def test_markdown_stream_and_reload(browser_page, ollama_control):
    """Acceptance: markdown survives split chunks and saved-history roundtrip."""
    from playwright.sync_api import expect
    page, base = browser_page
    ollama_control['chunks'] = [
        '## Res', 'ults\n\n**Strong** and `inline`\n\n',
        '| Model | Score |\n| --- | ---: |\n| Qwen | 42 |\n\n',
        '``', '`python\nprint("hello")\n  # keep indent\n', '```\n\n',
        '- First\n- Second\n',
    ]
    page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
        configurable: true, value: {writeText: async value => { window.__copiedCode = value; }}
    });""")
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    ollama_control['hold'] = True
    page.locator('#prompt').fill('**User text stays literal**')
    page.locator('#send').click()
    try:
        expect(page.locator('.turn.assistant .body').get_by_role('heading', name='Res', exact=True)).to_be_visible()
        expect(page.locator('#status')).to_have_text('Generating…')
    finally:
        ollama_control['release'].set()
    expect(page.locator('#status')).to_have_text('Saved to history')

    def assert_rendered():
        body = page.locator('.turn.assistant .body')
        expect(body.get_by_role('heading', name='Results')).to_be_visible()
        expect(body.locator('strong')).to_have_text('Strong')
        expect(body.locator('p code')).to_have_text('inline')
        expect(body.get_by_role('table')).to_be_visible()
        expect(body.get_by_role('cell', name='42')).to_be_visible()
        code = body.locator('pre code')
        expect(code).to_be_visible()
        expected = 'print("hello")\n  # keep indent'
        assert code.text_content().removesuffix('\n') == expected
        expect(body.get_by_role('listitem')).to_have_count(2)
        copy = body.get_by_role('button', name='Copy', exact=False)
        expect(copy).to_be_visible()
        copy.click()
        wait_for_browser_value(page, 'window.__copiedCode !== undefined')
        copied = page.evaluate('window.__copiedCode')
        assert isinstance(copied, str) and copied.removesuffix('\n') == expected
        expect(page.locator('.turn.user .body')).to_have_text('**User text stays literal**')
        expect(page.locator('.turn.user .body strong')).to_have_count(0)

    assert_rendered()
    page.reload()
    page.locator('#history button').click()
    assert_rendered()


def test_markdown_untrusted_html_and_narrow_layout(browser_page, ollama_control):
    """Model content must be inert, even after reopening saved responses."""
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': 390, 'height': 844})
    ollama_control['chunks'] = [
        '<img src=x onerror="window.__markdownXss=1">\n\n',
        '[Unsafe](javascript:alert(1))\n\n',
        '| Key | Value |\n| --- | --- |\n| Wide | ' + 'x' * 260 + ' |\n\n',
        '```text\n' + 'y' * 300 + '\n```',
    ]
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#prompt').fill('Render untrusted output')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history')

    def assert_safe():
        body = page.locator('.turn.assistant .body')
        expect(body.locator('img, script, iframe, object, embed')).to_have_count(0)
        expect(body.locator('a[href^="javascript:" i], [onerror], [onclick]')).to_have_count(0)
        assert page.evaluate('window.__markdownXss === undefined')
        expect(body.get_by_role('table')).to_be_visible()
        expect(body.locator('pre')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')

    assert_safe()
    page.reload()
    page.locator('#sidebar-toggle').click()
    page.locator('#history button').click()
    assert_safe()


def test_normal_chat_survives_reload_and_offline_tab_then_continues(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    ollama_control['hold']=True
    page.locator('#prompt').fill('Keep this ordinary chat running')
    page.locator('#send').click()
    try:
        expect(page.locator('.turn.assistant .body')).to_have_text('Hello from')
        run=next(r for r in page.request.get(base+'/api/runs').json() if r['chat_view'])
        assert run['state']=='running'
        page.reload()
        expect(page.locator('.turn.user .body')).to_have_text('Keep this ordinary chat running')
        expect(page.locator('.turn.assistant .body')).to_have_text('Hello from')
        page.context.set_offline(True)
        page.wait_for_timeout(1600)
        expect(page.locator('#status')).to_contain_text('reconnecting')
    finally:
        ollama_control['hold']=False;ollama_control['release'].set()
        page.context.set_offline(False)
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    assert len(ollama_control['calls'])==1
    saved=page.request.get(base+'/api/runs/'+run['id']).json()
    cid=saved['conversation_id']
    page.locator('#prompt').fill('A follow-up in the same conversation')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
    expect(page.locator('.turn.user .body')).to_have_count(2)
    messages=page.request.get(base+'/api/conversations/'+cid).json()['messages']
    assert [m['role'] for m in messages]==['user','assistant','user','assistant']
    assert messages[-2]['content']=='A follow-up in the same conversation'
    assert len(page.request.get(base+'/api/conversations').json())==1
    assert len(ollama_control['calls'])==2


def test_normal_chat_lost_submit_ack_does_not_duplicate_generation(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    requests=[]
    def lose_first_ack(route):
        if route.request.method!='POST':return route.continue_()
        requests.append(route.request.post_data_json)
        if len(requests)==1:
            response=route.fetch()
            assert response.ok
            return route.abort()
        route.continue_()
    page.route('**/api/runs',lose_first_ack)
    page.locator('#prompt').fill('Only execute this message once')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
    assert len(requests)==2 and requests[0]==requests[1]
    assert len(ollama_control['calls'])==1
    runs=page.request.get(base+'/api/runs').json()
    assert len(runs)==1 and runs[0]['state']=='completed'
    assert page.evaluate("sessionStorage.getItem('crew.pending-chat.v1')") is None


def test_saved_chat_recovers_after_repeated_status_poll_failures(browser_page,ollama_control):
    """An acknowledged run keeps its identity even after prolonged GET failure."""
    from playwright.sync_api import expect
    import re
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    failures=[503,503,404,503,503,503]
    observed=[]
    def interrupt_status(route):
        observed.append(route.request.url)
        if failures:
            return route.fulfill(status=failures.pop(0),json={'detail':'Temporary status failure'})
        if len(observed)==7:
            response=route.fetch()
            assert response.ok
            data=response.json();data['state']='unrecognized-state'
            return route.fulfill(response=response,json=data)
        route.continue_()
    page.route(re.compile(r'/api/runs/[^/?]+\?compact=true(?:&.*)?$'),interrupt_status)
    page.locator('#prompt').fill('Recover the acknowledged request without replay')
    page.locator('#send').click()
    expect(page.locator('#chat-reconnect')).to_be_visible(timeout=15000)
    expect(page.locator('#send')).to_be_disabled()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=60000)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#chat-reconnect')).to_be_hidden()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    assert not failures and len(observed)>=8 and len(set(observed))==1
    assert len(ollama_control['calls'])==1
    runs=page.request.get(base+'/api/runs').json()
    assert len(runs)==1 and runs[0]['state']=='completed'
    assert page.evaluate("sessionStorage.getItem('crew.pending-chat.v1')") is None
    cid=runs[0]['conversation_id']
    page.locator('#prompt').fill('Continue the original conversation')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
    assert len(page.request.get(base+'/api/conversations').json())==1
    assert len(page.request.get(base+'/api/conversations/'+cid).json()['messages'])==4
    assert len(ollama_control['calls'])==2


def test_saved_chat_recovers_after_canonical_view_failures(browser_page,ollama_control):
    """A completed run cannot release its draft before canonical identity is verified."""
    from playwright.sync_api import expect
    import re
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    remaining=[503]*5
    def delay_history(route):
        if remaining:
            return route.fulfill(status=remaining.pop(0),json={'detail':'Temporary history failure'})
        route.continue_()
    page.route(re.compile(r'/api/conversations/[^/?]+(?:\?.*)?$'),delay_history)
    page.locator('#prompt').fill('Recover the saved transcript before unlocking')
    page.locator('#send').click()
    expect(page.locator('#status')).to_contain_text('recovering conversation display',timeout=15000)
    expect(page.locator('#send')).to_be_disabled()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=60000)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    assert not remaining and len(ollama_control['calls'])==1
    assert page.evaluate("sessionStorage.getItem('crew.pending-chat.v1')") is None


def test_terminal_chat_renderer_failure_preserves_text_and_unlocks(browser_page,ollama_control):
    """Canonical completion is independent of Markdown/evidence presentation."""
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    page.evaluate("""() => {
      renderMarkdown=()=>{throw Error('Synthetic Markdown rendering failure');};
      globalThis.CrewResearch.render=()=>{throw Error('Synthetic evidence rendering failure');};
    }""")
    page.locator('#prompt').fill('Preserve a completed response despite display errors')
    page.locator('#send').click()
    expect(page.locator('#status')).to_contain_text('Saved to history',timeout=15000)
    expect(page.locator('#status')).to_contain_text('could not be displayed')
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('.turn.assistant .chat-presentation-warning')).to_be_visible()
    expect(page.locator('#send')).to_be_enabled()
    assert len(ollama_control['calls'])==1
    runs=page.request.get(base+'/api/runs').json()
    assert len(runs)==1 and runs[0]['state']=='completed'
    assert page.evaluate("sessionStorage.getItem('crew.pending-chat.v1')") is None


def test_terminal_status_recovers_despite_lost_cancel_response(browser_page,ollama_control):
    """A failed Stop acknowledgement must not hide a verified completed run."""
    from playwright.sync_api import expect
    import re
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    cancelled=[]
    def delayed_status(route):
        if not cancelled:
            return route.fulfill(status=503,json={'detail':'Temporary status failure'})
        route.continue_()
    def lose_cancel_ack(route):
        response=route.fetch()
        assert response.ok
        cancelled.append(route.request.url)
        route.abort()
    page.route(re.compile(r'/api/runs/[^/?]+\?compact=true(?:&.*)?$'),delayed_status)
    page.route(re.compile(r'/api/runs/[^/?]+/cancel(?:\?.*)?$'),lose_cancel_ack)
    page.locator('#prompt').fill('Retain the terminal result if Stop acknowledgement is lost')
    page.locator('#send').click()
    expect(page.locator('#chat-reconnect')).to_be_visible(timeout=15000)
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        runs=page.request.get(base+'/api/runs').json()
        if len(runs)==1 and runs[0]['state']=='completed':break
        page.wait_for_timeout(100)
    else:pytest.fail('Fixture run did not reach completion')
    page.locator('#stop').click()
    expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    assert len(cancelled)==1 and len(ollama_control['calls'])==1
    assert page.evaluate("sessionStorage.getItem('crew.pending-chat.v1')") is None


def test_slow_history_list_cannot_block_next_saved_chat(browser_page,ollama_control):
    """Sidebar refresh is independent of the foreground request lifecycle."""
    from playwright.sync_api import expect
    from urllib.parse import urlparse
    import re
    page,base=browser_page
    page.goto(base);expect(page.locator('#send')).to_be_enabled()
    held=[];canonical_seen=False
    def slow_history(route):
        nonlocal canonical_seen
        path=urlparse(route.request.url).path
        if '/api/conversations/' in path:
            canonical_seen=True
            route.continue_()
        elif canonical_seen and not held:
            held.append(route)
        else:
            route.continue_()
    pattern=re.compile(r'/api/conversations(?:/[^?]+)?(?:\?.*)?$')
    page.route(pattern,slow_history)
    try:
        page.locator('#prompt').fill('First completed chat with a slow sidebar')
        page.locator('#send').click()
        expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
        deadline=time.monotonic()+10
        while not held and time.monotonic()<deadline:page.wait_for_timeout(25)
        assert held, 'Must hold the old sidebar refresh'
        expect(page.locator('#send')).to_be_enabled()
        page.locator('#prompt').fill('Second chat without waiting for sidebar refresh')
        page.locator('#send').click()
        expect(page.locator('.turn.user .body')).to_have_count(2,timeout=15000)
        expect(page.locator('#status')).to_have_text('Saved to history',timeout=15000)
        expect(page.locator('#send')).to_be_enabled()
        assert len(ollama_control['calls'])==2
        runs=page.request.get(base+'/api/runs').json()
        assert len(runs)==2 and len({run['conversation_id'] for run in runs})==1
    finally:
        if held:held[0].continue_()


@pytest.mark.parametrize('width',[320,390,1440])
def test_glass_chrome_opaque_preference_and_verified_operation_display(browser_page,width):
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({'width':width,'height':844})
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    for menu in ('#generation-settings','#tool-menu'):
        page.locator(menu+' > summary').click()
        popover=page.locator(menu+' .popover')
        expect(popover).to_be_visible()
        bounds=popover.bounding_box()
        assert bounds['x']>=-1 and bounds['x']+bounds['width']<=width+1
        assert bounds['y']>=-1 and bounds['y']+bounds['height']<=845
        page.keyboard.press('Escape')
        expect(popover).not_to_be_visible()
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#project-settings').click()
    expect(page.locator('#reduce-transparency')).to_be_visible()
    page.locator('#reduce-transparency').check()
    assert page.locator('html').get_attribute('data-transparency')=='solid'
    assert page.locator('.composer-surface').evaluate("el => getComputedStyle(el,'::before').display")=='none'
    page.locator('[data-close="project-dialog"]').click()
    page.reload()
    expect(page.locator('html')).to_have_attribute('data-transparency','solid')
    # The preference is synchronous; project bootstrap is not. Its reset can
    # clear synthetic DOM appended before loading the workspace.
    expect(page.locator('#send')).to_be_enabled()
    assert page.evaluate('CrewWorkspace.ready === true')
    page.evaluate('''() => {
      const target=document.createElement('div');target.className='turn assistant';
      document.getElementById('messages').append(target);
      CrewResearch.render(target,{adaptive_plan:{state:'complete',complete:true,steps:[
        {id:'g1',goal:'Inspect <b>literal</b>',tool:'inspect',state:'complete',label:'M1'},
        {id:'g2',goal:'Verify',tool:'verify',state:'complete',label:'M2'}
      ]},sources:[],tool_receipts:[]});
    }''')
    expect(page.locator('.operation-overview summary')).to_have_text('Operations verified · 2/2')
    page.locator('.operation-overview summary').click()
    expect(page.locator('.operation-state[data-state="complete"]')).to_have_count(2)
    expect(page.locator('.operation-name').first).to_contain_text('Inspect <b>literal</b>')
    expect(page.locator('.operation-name b')).to_have_count(0)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.emulate_media(reduced_motion='reduce',forced_colors='active')
    assert page.locator('.composer-surface').evaluate("el => getComputedStyle(el,'::before').display")=='none'

@pytest.mark.parametrize('width',[390,1440])
def test_skills_tools_inventory_project_catalog(browser_page,width):
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({'width':width,'height':844})
    # Fixture catalog uses the same API shape as the project-scoped live catalog.
    # No provider calls or actual access grants are made.
    flight_tool={'name':'get_route','status':'reviewed','risk':'read'}
    flight={'name':'flightmapworld','version':'1.0.0','description':'Find flight routes',
            'kind':'mcp','status':'reviewed','connections':[{'server_id':'fixture-flight',
            'live':True,'tools':[flight_tool]}]}
    docling={'name':'docling','version':'1.0.0','description':'Parse documents',
             'kind':'mcp','status':'not_connected','connections':[],
             'expected_tools':21,'setup_endpoint':'https://docling.cadacrew.fun/mcp',
             'setup_hint':'Use the existing Docling bearer credential.'}
    page.route('**/api/engine-v2/status',lambda route:route.fulfill(json={
        'enabled':True,'available':True,'default':'v2','workflow_version':'fixture'}))
    page.route('**/api/engine-v2/catalog?*',lambda route:route.fulfill(json={
        'tools':[{'server_id':'fixture-flight','tool_name':'get_route','status':'reviewed',
                  'live':True,'risk':'read','description':'Find routes'}],
        'skills':[flight,docling],'skill_inventory_error':False,'migration':[],'diagnostics':[]}))
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#plugins-open').click()
    panel=page.locator('#plugin-dialog')
    expect(panel).to_be_visible()
    expect(panel.locator('#plugin-heading')).to_have_text('Skills & Tools')
    expect(panel.locator('#skill-inventory .skill-card')).to_have_count(2)
    expect(panel.locator('#skill-metrics .skill-metric strong')).to_have_text(['2','1','1'])
    search=panel.locator('#skill-filter')
    search.fill('get_route')
    expect(panel.locator('.skill-card')).to_have_count(1)
    panel.locator('.skill-card summary').click()
    expect(panel.locator('.skill-body')).to_contain_text('1 of 1 available tools reviewed')
    search.fill('docling')
    expect(panel.locator('.skill-card')).to_have_count(1)
    panel.locator('.skill-card summary').click()
    expect(panel.locator('.skill-status')).to_have_text('Not connected')
    panel.get_by_role('button',name='Connect a tool',exact=True).click()
    expect(panel.locator('#mcp-add')).to_have_attribute('open','')
    expect(panel.locator('#mcp-endpoint')).to_be_visible()
    expect(panel.locator('#mcp-endpoint')).to_have_value('https://docling.cadacrew.fun/mcp')
    expect(panel.locator('.skill-body')).to_contain_text('21 catalogued tools · no current tool access')
    assert panel.evaluate('el=>el.scrollWidth <= el.clientWidth + 1')
    panel.locator('[data-close="plugin-dialog"]').click()
    expect(panel).not_to_be_visible()
