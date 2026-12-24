"""Real browser, real gateway; synthetic tool events where explicitly routed."""
import json

import pytest

from test_browser import browser_page, ollama_control, running_app

pytestmark = pytest.mark.browser


def test_upload_select_answer_sources_history_and_delete(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.goto(base)
    page.locator('#files-open').click()
    page.locator('#file-picker').set_input_files({'name': 'revenue.csv', 'mimeType': 'text/csv', 'buffer': b'amount\n42\n'})
    expect(page.get_by_label('Use revenue.csv', exact=True)).to_be_checked()
    page.get_by_role('button',name='Close files',exact=True).click()
    page.get_by_role('textbox', name='Message', exact=True).fill('What is the amount?')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history')
    page.locator('.research-sources summary').click()
    expect(page.locator('.source-card')).to_contain_text('[F1] revenue.csv · lines 1-2')
    expect(page.locator('.source-card pre')).to_have_text('amount\n42')
    page.reload(); page.locator('#history button').first.click()
    page.locator('.research-sources summary').click()
    expect(page.locator('.source-card pre')).to_have_text('amount\n42')
    page.locator('#files-open').click()
    page.on('dialog', lambda dialog: dialog.accept())
    page.get_by_role('button', name='Delete file revenue.csv', exact=True).click()
    expect(page.get_by_label('Use revenue.csv', exact=True)).to_have_count(0)
    expect(page.locator('.source-card pre')).to_have_text('amount\n42')


@pytest.mark.parametrize('width', [390, 720, 1440])
def test_web_python_render_safe_code_stdout_download_and_mobile(browser_page, width):
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': width, 'height': 1000})
    page.route('**/api/capabilities', lambda route: route.fulfill(json={'files': True, 'upload_bytes': 20971520, 'search': True, 'python': True, 'python_calls': 3}))
    captured = []
    evidence={'sources':[{'kind':'web','label':'W1','name':'<script>source</script>',
        'locator':'search excerpt','url':'https://example.org/report','text':'A measured 42','retrieved':'2026-12-11'}],
        'warnings':[], 'python':[{'code':'print(6 * 7)','stdout':'42\n','stderr':'<img src=x onerror=alert(1)>',
        'exit_code':0,'timed_out':False,'truncated':False,'artifacts':[{'name':'result.txt','size':2,'data':'NDI='}]}]}
    answer='The result is **42** [W1].'
    def chat(route):
        if route.request.method!='POST':
            return route.continue_()
        captured.append(route.request.post_data_json['chat'])
        assert captured[-1]['project_id'] == 'personal'
        route.fulfill(json={'id':'fixture-run','project_id':captured[-1]['project_id']})
    page.route('**/api/runs',chat)
    page.route('**/api/runs/fixture-run?*',lambda route:route.fulfill(json={
        'id':'fixture-run','project_id':captured[0]['project_id'],'state':'completed',
        'conversation_id':'fixture','request':captured[0],
        'response':answer,'evidence':evidence,'metrics':{'tps':1,'ttft_s':1,'wall_s':1,'load_s':0}}))
    page.route('**/api/conversations/fixture',lambda route:route.fulfill(json={
        'id':'fixture','title':'Research and calculate','model':'small-test-model',
        'messages':[{'role':'user','content':'Research and calculate'},{'role':'assistant','content':answer,'evidence':evidence}]}))
    page.goto(base)
    page.locator('#tool-menu>summary').click()
    page.locator('#web-search').check(); page.locator('#allow-python').check()
    page.locator('#tool-menu>summary').click()
    page.get_by_role('textbox', name='Message', exact=True).fill('Research and calculate')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history')
    assert captured[0]['web_search'] and captured[0]['python']
    expect(page.locator('.python-running')).to_have_count(0)
    expect(page.locator('.python-result')).to_contain_text('42')
    expect(page.locator('.python-result img')).to_have_count(0)
    page.locator('.research-sources summary').click()
    expect(page.locator('.source-card')).to_contain_text('<script>source</script>')
    expect(page.locator('.source-card script')).to_have_count(0)
    with page.expect_download() as download:
        page.get_by_role('button', name='Download result.txt (2 bytes)').click()
    assert download.value.suggested_filename == 'result.txt'
    assert open(download.value.path(), 'rb').read() == b'42'
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_bad_file_visible_error_retry_and_draft_preserved(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.goto(base)
    page.get_by_role('textbox', name='Message', exact=True).fill('Keep this draft')
    page.locator('#files-open').click()
    page.locator('#file-picker').set_input_files({'name': 'bad.pdf', 'mimeType': 'application/pdf', 'buffer': b'not-a-pdf'})
    expect(page.locator('#file-feedback')).to_contain_text('not a PDF')
    expect(page.locator('#file-picker')).to_be_enabled()
    page.get_by_role('button',name='Close files',exact=True).click()
    expect(page.get_by_role('textbox', name='Message', exact=True)).to_have_value('Keep this draft')
    page.locator('#files-open').click()
    page.locator('#file-picker').set_input_files({'name': 'ok.txt', 'mimeType': 'text/plain', 'buffer': b'usable'})
    expect(page.get_by_label('Use ok.txt', exact=True)).to_be_checked()


def test_missing_services_are_visible_and_not_silently_enabled(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.goto(base)
    expect(page.locator('#web-search')).to_be_disabled()
    expect(page.locator('#allow-python')).to_be_disabled()
    expect(page.locator('#research-notice')).to_contain_text('not connected')
    expect(page.locator('#research-notice')).to_contain_text('not ready')
