"""Actual Chromium UI checks; all chats and screenshots use the synthetic gateway fixture."""
import os
from pathlib import Path
import subprocess

import pytest
from test_browser import browser_page, running_app, ollama_control

pytestmark=pytest.mark.browser


def ready(page,base):
    from playwright.sync_api import expect
    page.goto(base);expect(page.locator('#send')).to_be_enabled()


@pytest.mark.parametrize('width',[360,390,720,768,1440])
def test_chat_first_layout_reflows_and_keeps_advanced_controls_on_demand(browser_page,width):
    from playwright.sync_api import expect
    page,base=browser_page;page.set_viewport_size({'width':width,'height':900});ready(page,base)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    expect(page.locator('#context')).not_to_be_visible();expect(page.locator('#web-search')).not_to_be_visible()
    expect(page.locator('#files-open')).to_be_visible();expect(page.locator('#prompt')).to_be_visible()
    expect(page.locator('#selected-files-count')).to_be_hidden()
    message=page.locator('#messages').bounding_box();assert message['height']>390
    page.locator('#generation-settings>summary').click();expect(page.locator('#context')).to_be_visible()
    page.locator('#context').select_option('65536');page.locator('#output-tokens').fill('4096')
    page.keyboard.press('Escape');expect(page.locator('#context')).not_to_be_visible()
    expect(page.locator('#generation-settings>summary')).to_be_focused()
    page.locator('#tool-menu>summary').click();expect(page.locator('#background-run')).to_be_visible()
    page.locator('#background-run').check();expect(page.locator('#active-tools-count')).to_have_text('1')
    prompt=page.locator('#prompt');box=prompt.bounding_box();prompt.click(position={'x':box['width']-8,'y':24})
    expect(page.locator('#tool-menu')).not_to_have_attribute('open','')
    expect(page.locator('#prompt')).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_zoom_equivalent_reflow_and_reduced_motion(browser_page):
    page,base=browser_page
    # 1440x900 at 200% browser zoom has a 720x450 CSS viewport.
    page.set_viewport_size({'width':720,'height':450});page.emulate_media(reduced_motion='reduce');ready(page,base)
    page.locator('#generation-settings>summary').click()
    box=page.locator('.generation-panel').bounding_box()
    assert box['x']>=0 and box['x']+box['width']<=720
    assert box['y']>=0 and box['y']+box['height']<=450
    assert page.locator('#send').evaluate("el=>getComputedStyle(el).transitionDuration")=='0s'
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_mobile_drawer_traps_focus_returns_focus_and_navigates_to_plugins(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;page.set_viewport_size({'width':390,'height':844});ready(page,base)
    expect(page.locator('#sidebar')).not_to_be_visible()
    page.locator('#sidebar-toggle').click();expect(page.locator('#navigation-dialog')).to_be_visible()
    assert page.locator('#navigation-dialog').evaluate('(dialog)=>dialog.contains(document.activeElement)')
    for _ in range(14):
        page.keyboard.press('Tab')
        assert page.locator('#navigation-dialog').evaluate('(dialog)=>dialog.contains(document.activeElement)')
    page.keyboard.press('Escape');expect(page.locator('#navigation-dialog')).not_to_be_visible()
    expect(page.locator('#sidebar-toggle')).to_be_focused()
    page.locator('#sidebar-toggle').click();page.locator('#plugins-open').click()
    expect(page.locator('#navigation-dialog')).not_to_be_visible();expect(page.locator('#plugin-dialog')).to_be_visible()
    assert page.locator('#plugin-dialog').evaluate('(dialog)=>dialog.contains(document.activeElement)')
    page.locator('[data-close="plugin-dialog"]').click()
    expect(page.locator('#prompt')).to_be_visible()


def test_desktop_collapse_and_resizing_preserve_draft_and_settings(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;ready(page,base)
    page.locator('#prompt').fill('Keep my draft during navigation changes')
    page.locator('#model').select_option('large-test-model')
    page.locator('#sidebar-toggle').click();expect(page.locator('#sidebar')).not_to_be_visible()
    expect(page.locator('#sidebar-toggle')).to_have_attribute('aria-expanded','false')
    page.set_viewport_size({'width':390,'height':844});page.locator('#sidebar-toggle').click()
    expect(page.locator('#navigation-dialog')).to_be_visible()
    page.set_viewport_size({'width':1440,'height':900});expect(page.locator('#navigation-dialog')).not_to_be_visible()
    page.locator('#sidebar-toggle').click();expect(page.locator('#sidebar')).to_be_visible()
    expect(page.locator('#prompt')).to_have_value('Keep my draft during navigation changes')
    expect(page.locator('#model')).to_have_value('large-test-model')


def test_files_dialog_updates_badge_without_losing_draft(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page;ready(page,base);page.locator('#prompt').fill('Use this draft')
    page.locator('#files-open').click();expect(page.locator('#files-dialog')).to_be_visible()
    page.locator('#file-picker').set_input_files({'name':'synthetic.csv','mimeType':'text/csv','buffer':b'week,revenue\n1,42\n'})
    expect(page.get_by_label('Use synthetic.csv',exact=True)).to_be_checked()
    page.get_by_role('button',name='Close files',exact=True).click()
    expect(page.locator('#selected-files-count')).to_have_text('1');expect(page.locator('#prompt')).to_have_value('Use this draft')
    expect(page.locator('#files-open')).to_be_focused()


def test_tools_refresh_failure_is_visible_and_recovers(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.route('**/api/capabilities',lambda route:route.fulfill(status=503,json={'detail':'Tools temporarily unavailable'}))
    ready(page,base)
    expect(page.locator('#tools-error')).to_be_visible()
    expect(page.locator('#tools-error')).to_contain_text('Tools temporarily unavailable')
    expect(page.locator('#files-dialog')).not_to_be_visible()
    page.locator('#tool-menu>summary').click()
    expect(page.locator('#research-notice')).to_have_text('Tools temporarily unavailable Refresh tools to retry.')
    page.keyboard.press('Escape');page.unroute('**/api/capabilities')
    page.locator('#tools-retry').click()
    expect(page.locator('#tools-error')).to_be_hidden()
    expect(page.locator('#research-notice')).not_to_contain_text('temporarily unavailable')
    # Tasks is the stable entry point; activity is available inside it.
    expect(page.locator('#tasks-open svg use')).to_have_attribute('href','/assets/icons.svg#list')
    expect(page.locator('#runs-open span')).to_have_text('Activity & runs')


def test_rendered_before_after_and_mobile_screenshots(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    output=Path('output/ui-review');output.mkdir(parents=True,exist_ok=True)
    base_ref=os.getenv('CREW_AI_UI_BASE','62acf15721a45ff3d6403bf6bde419b5a4650770')
    for content in ['Plan next week’s launch','Forecast weekly demand','Review a Python pipeline']:
        response=page.request.post(base+'/api/chat',data={'model':'small-test-model','content':content});assert response.ok
    def baseline(path):return subprocess.check_output(['git','show',base_ref+':'+path]).decode()
    page.route(base+'/',lambda route:route.fulfill(content_type='text/html',body=baseline('static/index.html')))
    for name in ['app.js','research.js','workspace.js','style.css']:
        page.route('**/assets/'+name,lambda route,request,n=name:route.fulfill(content_type='text/css' if n.endswith('.css') else 'application/javascript',body=baseline('static/'+n)))
    page.goto(base);expect(page.locator('#send')).to_be_enabled();expect(page.locator('#history button')).to_have_count(3)
    page.screenshot(path=str(output/'01-before-desktop.png'),full_page=True)
    page.unroute_all(behavior='wait');page.reload();expect(page.locator('#send')).to_be_enabled();expect(page.locator('#history button')).to_have_count(3)
    page.screenshot(path=str(output/'02-after-desktop.png'),full_page=True)
    page.locator('#generation-settings>summary').click();page.screenshot(path=str(output/'03-generation-settings.png'),full_page=True)
    page.keyboard.press('Escape');page.locator('#tool-menu>summary').click();page.screenshot(path=str(output/'04-tools.png'),full_page=True)
    page.keyboard.press('Escape');page.set_viewport_size({'width':390,'height':844})
    page.screenshot(path=str(output/'05-after-mobile.png'),full_page=True)
    page.locator('#sidebar-toggle').click();page.screenshot(path=str(output/'06-mobile-navigation.png'),full_page=True)
    page.keyboard.press('Escape');page.locator('#files-open').click();page.screenshot(path=str(output/'07-files.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.get_by_role('button',name='Close files',exact=True).click()
    page.set_viewport_size({'width':1440,'height':900})
    page.locator('#history button').first.click();expect(page.locator('.turn.assistant')).to_be_visible()
    page.screenshot(path=str(output/'08-conversation.png'),full_page=True)
