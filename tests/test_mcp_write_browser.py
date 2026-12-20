"""Mobile browser review: real API and fixture write relay, no production mutation."""
import pytest
from test_browser import browser_page, running_app, ollama_control
from test_mcp_write import GRANT, ARGS, TOKEN
from test_mcp_write_wire import write_relay

pytestmark=pytest.mark.browser


def test_mobile_legacy_write_proposals_are_not_executable_from_tools(write_relay,browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({'width':390,'height':844});page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    # A pre-existing V1 proposal has no dispatch control in the new Tools UI.
    # V2 exact operation review is covered by the browser acceptance driver.
    response=page.request.post(base+'/api/mcp/write/proposals?project_id=personal',headers={'Origin':base.rstrip('/')},data={'grant_key':GRANT['key'],'arguments':ARGS})
    assert response.ok,response.text()
    assert write_relay==['tools/list']
    page.locator('#sidebar-toggle').click();page.locator('#plugins-open').click()
    expect(page.locator('#plugin-dialog')).to_be_visible()
    expect(page.locator('#mcp-write-panel')).to_have_count(0)
    expect(page.get_by_role('button',name='Approve exact write once')).to_have_count(0)
    assert TOKEN not in page.locator('#plugin-dialog').inner_text()
    assert write_relay==['tools/list']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
