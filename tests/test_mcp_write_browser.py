"""Mobile browser review: real API and fixture write relay, no production mutation."""
import pytest
from test_browser import browser_page, running_app, ollama_control
from test_mcp_write import GRANT, ARGS, TOKEN
from test_mcp_write_wire import write_relay

pytestmark=pytest.mark.browser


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
