"""Real Chromium project/plugin/run journeys against a real gateway with simulated Ollama."""
import json
from pathlib import Path

import pytest
from test_browser import browser_page, running_app, ollama_control, ANSWER

pytestmark=pytest.mark.browser


def create_project(page,name):
    from playwright.sync_api import expect
    page.locator('#project-new').click();page.locator('#project-name').fill(name)
    page.locator('#project-instructions').fill('Use synthetic data only')
    page.locator('#project-form button[type=submit]').click()
    expect(page.locator('#project-dialog')).not_to_be_visible()
    expect(page.locator('#project-select option:checked')).to_have_text(name)
    expect(page.locator('#send')).to_be_enabled()
    return page.locator('#project-select').input_value()


def test_project_settings_file_restore_plugin_install_and_uninstall(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#project-new')).to_be_enabled()
    pid=create_project(page,'Synthetic forecasting')
    page.locator('#generation-settings>summary').click()
    page.locator('#context').select_option('65536');page.locator('#output-tokens').fill('4096')
    page.locator('#generation-settings>summary').click()
    page.locator('#files-open').click()
    page.locator('#file-picker').set_input_files({'name':'weekly.csv','mimeType':'text/csv','buffer':b'week,attendance\n1,42'})
    expect(page.locator('#file-summary')).to_have_text('Files · 1 selected')
    page.get_by_role('button',name='Close files',exact=True).click()
    page.locator('#project-settings').click();page.locator('#context-mode').select_option('recent')
    page.locator('#project-form button[type=submit]').click();expect(page.locator('#project-dialog')).not_to_be_visible()
    page.locator('#plugins-open').click();page.get_by_text('Built-in tools and custom manifests',exact=True).click();page.locator('#plugin-example').click()
    expect(page.locator('#plugin-error')).to_contain_text('Forecast baseline installed')
    grant=page.get_by_role('checkbox',name='Enable Forecast baseline 1.0.0');expect(grant).not_to_be_checked();grant.check()
    expect(page.locator('#plugin-error')).to_have_text('Grants saved for future runs.')
    page.get_by_text('Inspect code, schema and SHA-256',exact=True).click()
    expect(page.locator('#plugin-list')).to_contain_text('/work/input/plugin-arguments.json')
    page.locator('[data-close="plugin-dialog"]').click()
    page.locator('#project-select').select_option('personal');expect(page.locator('#file-summary')).to_have_text('Files · 0 selected')
    page.locator('#project-select').select_option(pid)
    expect(page.locator('#context')).to_have_value('65536');expect(page.locator('#output-tokens')).to_have_value('4096')
    expect(page.locator('#file-summary')).to_have_text('Files · 1 selected')
    page.locator('#plugins-open').click()
    restored_grant=page.get_by_role('checkbox',name='Enable Forecast baseline 1.0.0')
    # The list is loaded asynchronously and may be absent while the native
    # disclosure is already open. Inspect the disclosure state directly,
    # then wait for the actual grant rather than toggling a loading panel.
    summary=page.get_by_text('Built-in tools and custom manifests',exact=True)
    if not summary.evaluate('(el) => el.parentElement.open'):summary.click()
    expect(restored_grant).to_be_visible()
    expect(restored_grant).to_be_checked()
    page.on('dialog',lambda d:d.accept());page.get_by_role('button',name='Uninstall version').click()
    expect(page.get_by_role('checkbox',name='Enable Forecast baseline 1.0.0')).to_have_count(0)


def test_background_refresh_switch_drafts_and_compare(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#project-new')).to_be_enabled()
    pid=create_project(page,'Durable analysis')
    page.locator('#tool-menu>summary').click();page.locator('#background-run').check();page.locator('#tool-menu>summary').click()
    page.locator('#prompt').fill('Synthetic forecast first');page.locator('#send').click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('#status')).to_have_text('completed',timeout=12000)
    page.locator('#prompt').fill('Keep project draft')
    page.locator('#project-select').select_option('personal');page.locator('#prompt').fill('Personal draft')
    page.locator('#project-select').select_option(pid);expect(page.locator('#prompt')).to_have_value('Keep project draft')
    page.reload();expect(page.locator('#project-select')).to_have_value('personal')
    page.locator('#project-select').select_option(pid);page.locator('#tasks-open').click();page.locator('#runs-open').click()
    page.get_by_role('button',name='Synthetic forecast first · completed',exact=True).click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    page.locator('#new').click();page.locator('#tool-menu>summary').click();page.locator('#background-run').check();page.locator('#tool-menu>summary').click();page.locator('#prompt').fill('Synthetic forecast second');page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('completed',timeout=12000)
    page.locator('#tasks-open').click();page.locator('#runs-open').click()
    page.get_by_role('checkbox',name='Compare Synthetic forecast first').check();page.get_by_role('checkbox',name='Compare Synthetic forecast second').check()
    page.locator('#runs-compare').click();expect(page.locator('#compare-dialog')).to_be_visible()
    expect(page.locator('#comparison h3')).to_have_count(2)
    expect(page.locator('#comparison')).to_contain_text('Use synthetic data only')


def test_background_can_cancel_after_browser_refresh(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#project-new')).to_be_enabled()
    pid=create_project(page,'Cancellation')
    page.locator('#tool-menu>summary').click();page.locator('#background-run').check();page.locator('#tool-menu>summary').click()
    ollama_control['hold']=True
    page.locator('#prompt').fill('Hold background model');page.locator('#send').click()
    assert ollama_control['started'].wait(5)
    page.reload();expect(page.locator('#project-select')).to_be_enabled();page.locator('#project-select').select_option(pid)
    page.locator('#tasks-open').click();page.locator('#runs-open').click();page.get_by_role('button',name='Cancel run',exact=True).click()
    expect(page.get_by_role('button',name='Hold background model · cancelled',exact=True)).to_be_visible(timeout=12000)
    ollama_control['release'].set()


def test_plugins_render_untrusted_manifest_as_text(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#plugins-open')).to_be_enabled();page.locator('#plugins-open').click();page.get_by_text('Built-in tools and custom manifests',exact=True).click()
    manifest=json.loads((Path(__file__).resolve().parents[1]/'examples/forecast-baseline.json').read_text())
    manifest['name']='<img src=x onerror=alert(1)>'
    page.locator('#plugin-file').set_input_files({'name':'tool.json','mimeType':'application/json','buffer':json.dumps(manifest).encode()})
    expect(page.locator('#plugin-list')).to_contain_text(manifest['name'])
    assert page.locator('#plugin-list img').count()==0
    assert page.locator('#plugin-list script').count()==0


def test_delayed_background_submission_preserves_newer_draft(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#project-new')).to_be_enabled()
    create_project(page,'Draft safety')
    page.locator('#tool-menu>summary').click();page.locator('#background-run').check();page.locator('#tool-menu>summary').click()
    held=[]
    page.route('**/api/runs',lambda route:held.append(route) if route.request.method=='POST' else route.continue_())
    page.locator('#prompt').fill('Submit this first');page.locator('#send').click()
    expect(page.locator('#send')).to_be_disabled()
    # Send is now disabled during the engine readiness check, before the
    # background request is posted. Wait for the intercepted POST itself.
    from time import monotonic
    deadline=monotonic()+10
    while not held and monotonic()<deadline:
        page.wait_for_timeout(25)
    assert len(held)==1, 'Background request was not intercepted'
    assert held[0].request.post_data_json['chat']['content']=='Submit this first'
    page.locator('#prompt').fill('A newer unsent draft')
    held[0].continue_()
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#prompt')).to_have_value('A newer unsent draft')


@pytest.mark.parametrize('width',[390,1440])
@pytest.mark.parametrize('result,reason,message',[
    ('connected',None,'GitHub connected'),
    ('error','install_required','No authorized repositories were found'),
])
def test_github_return_preserves_browser_history_and_opens_connection_feedback(browser_page,width,result,reason,message):
    from urllib.parse import urlencode
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({'width':width,'height':900})
    page.add_init_script('globalThis.__nativeHistory = window.history;')
    response=page.request.post(base+'/api/projects',data={'name':'GitHub return workspace'})
    assert response.ok,response.text()
    pid=response.json()['id']
    page.route('**/api/github/status*',lambda route:route.fulfill(json={
        'configured':True,'connected':result=='connected','account':'synthetic-owner' if result=='connected' else None,
        'repository_count':1 if result=='connected' else 0,
        'install_url':'https://github.com/apps/synthetic/installations/new'}))
    params={'github':result,'project_id':pid}
    if reason:params['github_reason']=reason
    page.goto(base+'/?'+urlencode(params))
    assert page.evaluate('window.history === globalThis.__nativeHistory'), 'Chat history replaced the native browser History object'
    assert page.evaluate('typeof window.history.replaceState')=='function'
    expect(page.locator('#project-select')).to_have_value(pid)
    expect(page.locator('#plugin-dialog')).to_be_visible()
    expect(page.locator('#plugin-error')).to_contain_text(message)
    expect(page).to_have_url(base+'/')
    expect(page.locator('#status')).not_to_contain_text('replaceState')
