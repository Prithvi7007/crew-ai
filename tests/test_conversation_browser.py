"""Independent UI acceptance; all inference uses the local fixture, never Qwen."""
import json
import re
from urllib.parse import parse_qs, urlparse

import pytest

from test_browser import browser_page, running_app

pytestmark = pytest.mark.browser


def seed(page, base, text):
    result = page.request.post(base + '/api/chat', data={'model': 'small-test-model', 'content': text})
    assert result.ok, result.text()
    return json.loads(result.text().splitlines()[-1])['conversation_id']


def ready(page, base):
    from playwright.sync_api import expect
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()


def title_input(dialog):
    return dialog.get_by_role('textbox', name=re.compile('title|name', re.I))


def test_search_rename_delete_cancel_and_literal_title(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    seed(page, base, 'Travel plan')
    seed(page, base, 'Budget notes')
    ready(page, base)
    page.get_by_role('button', name='Budget notes', exact=True).click()
    page.locator('#prompt').fill('Preserve my unsent draft')
    page.get_by_role('button', name='Rename', exact=True).click()
    dialog = page.get_by_role('dialog')
    title_input(dialog).fill('Cancelled change')
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name='Budget notes', exact=True)).to_be_visible()
    page.get_by_role('button', name='Rename', exact=True).click()
    title = '<img src=x onerror=alert(1)>'
    title_input(dialog).fill(title)
    dialog.get_by_role('button', name='Save', exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(page.get_by_role('button', name=title, exact=True)).to_be_visible()
    expect(page.locator('#messages .turn.user .body')).to_have_text('Budget notes')
    expect(page.locator('#prompt')).to_have_value('Preserve my unsent draft')
    assert page.locator('img').count() == 0
    page.get_by_label('Search conversations', exact=True).fill('img src')
    expect(page.locator('#history button')).to_have_count(1)
    page.get_by_role('button', name='Delete', exact=True).click()
    expect(dialog).to_contain_text(title)
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name=title, exact=True)).to_be_visible()
    page.get_by_role('button', name='Delete', exact=True).click()
    dialog.get_by_role('button', name='Delete', exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(page.locator('.welcome')).to_be_visible()
    expect(page.locator('#history button')).to_have_count(0)
    expect(page.get_by_label('Search conversations', exact=True)).to_have_value('img src')
    expect(page.locator('#prompt')).to_have_value('Preserve my unsent draft')
    page.get_by_label('Search conversations', exact=True).fill('')
    expect(page.get_by_role('button', name='Travel plan', exact=True)).to_be_visible()
    page.reload()
    expect(page.locator('#history button')).to_have_count(1)
    expect(page.get_by_role('button', name='Travel plan', exact=True)).to_be_visible()


def test_old_search_response_cannot_replace_newer_results(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    ready(page, base)
    pending = {}

    def history_response(route):
        query = parse_qs(urlparse(route.request.url).query).get('q', [''])[0]
        if query == 'older':
            pending['older'] = route
        elif query == 'newer':
            route.fulfill(json=[{'id': 'newer', 'title': 'Newer result', 'model': 'small-test-model', 'updated': 2}])
        else:
            route.continue_()

    page.route('**/api/conversations?*', history_response)
    with page.expect_request(lambda req: parse_qs(urlparse(req.url).query).get('q') == ['older']):
        page.get_by_label('Search conversations', exact=True).fill('older')
    page.get_by_label('Search conversations', exact=True).fill('newer')
    expect(page.get_by_role('button', name='Newer result', exact=True)).to_be_visible()
    assert 'older' in pending
    pending['older'].fulfill(json=[{'id': 'older', 'title': 'Stale result', 'model': 'small-test-model', 'updated': 1}])
    page.wait_for_timeout(100)
    expect(page.locator('#history button')).to_have_text(['Newer result'])


def test_failed_rename_recovers_controls_and_prevents_duplicate_requests(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    cid = seed(page, base, 'Edit failure case')
    ready(page, base)
    page.get_by_role('button', name='Edit failure case', exact=True).click()
    pending = []
    page.route('**/api/conversations/' + cid, lambda route: pending.append(route) if route.request.method == 'PATCH' else route.continue_())
    page.get_by_role('button', name='Rename', exact=True).click()
    dialog = page.get_by_role('dialog')
    title_input(dialog).fill('Retry this title')
    dialog.get_by_role('button', name='Save', exact=True).click()
    expect(dialog.get_by_role('button', name='Save', exact=True)).to_be_disabled()
    assert len(pending) == 1
    pending[0].fulfill(status=503, json={'detail': 'Temporary rename failure'})
    expect(dialog.get_by_role('button', name='Save', exact=True)).to_be_enabled()
    expect(dialog).to_be_visible()
    expect(page.get_by_text('Temporary rename failure', exact=True).first).to_be_visible()
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name='Edit failure case', exact=True)).to_be_visible()


def test_mobile_dialog_keyboard_and_generation_guard(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': 390, 'height': 844})
    title = 'A long conversation title to check mobile wrapping and layout'
    seed(page, base, title)
    ready(page, base)
    page.get_by_role('button', name=title, exact=True).click()
    page.get_by_role('button', name='Rename', exact=True).click()
    dialog = page.get_by_role('dialog')
    expect(title_input(dialog)).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    box = dialog.bounding_box()
    assert box and box['x'] >= 0 and box['x'] + box['width'] <= 390
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(page.get_by_role('button', name='Rename', exact=True)).to_be_focused()
    pending = []
    page.route('**/api/chat', lambda route: pending.append(route))
    page.locator('#prompt').fill('Hold generation')
    page.locator('#send').click()
    expect(page.get_by_role('button', name='Rename', exact=True)).to_be_disabled()
    expect(page.get_by_role('button', name='Delete', exact=True)).to_be_disabled()
    page.get_by_role('button', name='Stop', exact=True).click()
    expect(page.get_by_role('button', name='Rename', exact=True)).to_be_enabled()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
