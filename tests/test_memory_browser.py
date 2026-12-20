"""Real browser memory controls and gateway restart/resume; model output is synthetic."""
from pathlib import Path
import subprocess,sys,time,threading,urllib.request,urllib.error
import pytest
from test_browser import browser_page,running_app,ollama_control,ANSWER,ROOT

pytestmark=pytest.mark.browser

def navigate(page,width,button):
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator(button).click()

@pytest.mark.parametrize('width',[390,1440])
def test_memory_add_correct_forget_and_project_isolation(browser_page,width):
    from playwright.sync_api import expect
    page,base=browser_page;page.set_viewport_size({'width':width,'height':900});page.goto(base)
    expect(page.locator('#send')).to_be_enabled();navigate(page,width,'#memory-open')
    expect(page.locator('#memory-dialog')).to_be_visible()
    page.locator('#memory-key').fill('response style');page.locator('#memory-text').fill('<img src=x onerror=alert(1)> Use concise bullets')
    page.locator('#memory-form button').click();expect(page.locator('#memory-list')).to_contain_text('response style')
    assert page.locator('#memory-list img').count()==0
    field=page.get_by_label('Memory response style',exact=True);field.fill('Use concise paragraphs')
    page.get_by_role('button',name='Save correction',exact=True).click();expect(field).to_have_value('Use concise paragraphs')
    expect(page.locator('#memory-list')).to_contain_text('Saved or corrected by you')
    output=Path('output/ui-review');output.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(output/f'v07-memory-{width}.png'),full_page=True)
    page.locator('[data-close="memory-dialog"]').click()
    other=page.request.post(base+'/api/projects',data={'name':'Other memory scope'}).json()['id']
    page.reload();expect(page.locator('#send')).to_be_enabled()
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#project-select').select_option(other)
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#memory-open').click();expect(page.locator('#memory-error')).to_have_text('No saved memories in this workspace.')
    page.locator('[data-close="memory-dialog"]').click()
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#project-select').select_option('personal')
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#memory-open').click();expect(page.locator('#memory-list')).to_contain_text('response style')
    page.on('dialog',lambda d:d.accept());page.get_by_role('button',name='Forget response style',exact=True).click()
    expect(page.locator('#memory-error')).to_have_text('No saved memories in this workspace.')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_auto_memory_and_summary_mode_are_visible_and_saved(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#send')).to_be_enabled()
    page.locator('#project-settings').click();page.locator('#project-memory-mode').select_option('auto');page.locator('#context-mode').select_option('summary')
    page.locator('#project-form button[type=submit]').click();expect(page.locator('#project-dialog')).not_to_be_visible()
    ollama_control['memory_candidates']=[{'key':'style','quote':'I prefer concise paragraphs.'}]
    ollama_control['memory_release']=threading.Event()
    try:
        page.locator('#prompt').fill('I prefer concise paragraphs.');page.locator('#send').click()
        expect(page.locator('#status')).to_have_text('Saved to history')
        expect(page.locator('.memory-result summary')).to_contain_text('capture pending')
        expect(page.locator('#send')).to_be_enabled()
    finally:ollama_control['memory_release'].set()
    expect(page.locator('.memory-result summary')).to_contain_text('1 saved',timeout=15000)
    page.locator('#memory-open').click();expect(page.get_by_label('Memory style',exact=True)).to_have_value('I prefer concise paragraphs.')
    expect(page.locator('#memory-list')).to_contain_text('From chat')
    page.get_by_role('button',name='Open source chat',exact=True).click()
    expect(page.locator('#memory-dialog')).not_to_be_visible();expect(page.locator('.turn.user .body')).to_have_text('I prefer concise paragraphs.')


def test_background_run_can_resume_after_real_gateway_restart(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page;page.goto(base);expect(page.locator('#send')).to_be_enabled()
    page.locator('#tool-menu>summary').click();page.locator('#background-run').check();page.locator('#tool-menu>summary').click()
    ollama_control['hold']=True;page.locator('#prompt').fill('Resume this synthetic run');page.locator('#send').click()
    assert ollama_control['started'].wait(5)
    gateway=ollama_control['gateway'];gateway['process'].terminate();gateway['process'].wait(timeout=15)
    ollama_control['hold']=False;ollama_control['release'].set()
    gateway['process']=subprocess.Popen([sys.executable,'-m','uvicorn','app:app','--host','127.0.0.1','--port',str(gateway['port'])],cwd=ROOT,env=gateway['env'],stdout=gateway['log'],stderr=gateway['log'])
    for _ in range(150):
        try:urllib.request.urlopen(base,timeout=.2)
        except urllib.error.HTTPError as e:
            if e.code==401:break
        except OSError:pass
        time.sleep(.05)
    else:pytest.fail('Restarted gateway not ready')
    page.reload();expect(page.locator('#send')).to_be_enabled();page.locator('#tasks-open').click();page.locator('#runs-open').click()
    expect(page.get_by_role('button',name='Resume saved steps',exact=True)).to_be_visible()
    page.get_by_role('button',name='Resume saved steps',exact=True).click()
    page.get_by_role('button',name='Resume this synthetic run · completed',exact=True).click()
    expect(page.locator('.turn.assistant .body')).to_have_text(ANSWER)
    expect(page.locator('#status')).to_have_text('completed')
