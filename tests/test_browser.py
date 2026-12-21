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
