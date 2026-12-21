"""Independent UI acceptance; all inference uses the local fixture, never Qwen."""
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest

from test_browser import browser_page, ollama_control, running_app, wait_for_browser_value

pytestmark = pytest.mark.browser


def seed(page, base, text):
    result = page.request.post(base + '/api/chat', data={'model': 'small-test-model', 'content': text})
    assert result.ok, result.text()
    return json.loads(result.text().splitlines()[-1])['conversation_id']


def ready(page, base):
    from playwright.sync_api import expect
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    if page.viewport_size['width'] <= 800:page.locator('#sidebar-toggle').click()


def title_input(dialog):
    return dialog.get_by_role('textbox', name=re.compile('title|name', re.I))


def active_dialog(page):
    return page.get_by_role('dialog').or_(page.get_by_role('alertdialog'))


def action(page, name):
    return page.get_by_role('button', name=re.compile('^' + name + '(?: conversation)?$'))


def wait_held(page, pending):
    deadline = time.monotonic() + 5
    while not pending and time.monotonic() < deadline:
        page.wait_for_timeout(10)
    assert pending, 'Expected intercepted request did not reach its handler'


def render_boundary(page):
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')


def test_search_rename_delete_cancel_and_literal_title(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    seed(page, base, 'Travel plan')
    seed(page, base, 'Budget notes')
    ready(page, base)
    page.get_by_role('button', name='Budget notes', exact=True).click()
    page.locator('#prompt').fill('Preserve my unsent draft')
    action(page, 'Rename').click()
    dialog = active_dialog(page)
    title_input(dialog).fill('Cancelled change')
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name='Budget notes', exact=True)).to_be_visible()
    action(page, 'Rename').click()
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
    action(page, 'Delete').click()
    expect(dialog).to_contain_text(title)
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name=title, exact=True)).to_be_visible()
    action(page, 'Delete').click()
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
    page.add_init_script('''(() => {
      const nativeFetch = window.fetch.bind(window);
      window.__olderAborted = false;
      window.fetch = async (...args) => {
        const url = new URL(args[0] instanceof Request ? args[0].url : args[0], location.href);
        const older = url.searchParams.get('q') === 'older';
        try {
          const response = await nativeFetch(...args);
          if (older) window.__olderResponse = response;
          return response;
        } catch (error) {
          if (older) window.__olderAborted = true;
          throw error;
        }
      };
    })()''')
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
    wait_held(page, pending)
    pending['older'].fulfill(json=[{'id': 'older', 'title': 'Stale result', 'model': 'small-test-model', 'updated': 1}])
    wait_for_browser_value(page, 'window.__olderAborted || window.__olderResponse?.bodyUsed')
    render_boundary(page)
    expect(page.locator('#history button')).to_have_text(['Newer result'])


def test_failed_rename_recovers_controls_and_prevents_duplicate_requests(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    cid = seed(page, base, 'Edit failure case')
    ready(page, base)
    page.get_by_role('button', name='Edit failure case', exact=True).click()
    pending = []
    page.route('**/api/conversations/' + cid, lambda route: pending.append(route) if route.request.method == 'PATCH' else route.continue_())
    action(page, 'Rename').click()
    dialog = active_dialog(page)
    title_input(dialog).fill('Retry this title')
    with page.expect_request(lambda request: request.method == 'PATCH'):
        dialog.get_by_role('button', name='Save', exact=True).click()
    wait_held(page, pending)
    expect(dialog.get_by_role('button', name='Save', exact=True)).to_be_disabled()
    expect(dialog.get_by_role('button', name='Cancel', exact=True)).to_be_disabled()
    page.keyboard.press('Escape')
    expect(dialog).to_be_visible()
    title_input(dialog).press('Enter')
    render_boundary(page)
    assert len(pending) == 1
    pending[0].fulfill(status=503, json={'detail': 'Temporary rename failure'})
    expect(dialog.get_by_role('button', name='Save', exact=True)).to_be_enabled()
    expect(dialog).to_be_visible()
    expect(page.get_by_text(re.compile('Temporary rename failure')).first).to_be_visible()
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(page.get_by_role('button', name='Edit failure case', exact=True)).to_be_visible()


@pytest.mark.parametrize('width', [390, 412, 640, 720])
def test_mobile_dialog_keyboard_and_generation_guard(browser_page, ollama_control, width):
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': width, 'height': 844})
    title = 'A long conversation title to check mobile wrapping and layout'
    seed(page, base, title)
    ready(page, base)
    page.get_by_role('button', name=title, exact=True).click()
    action(page, 'Rename').click()
    dialog = active_dialog(page)
    title_input(dialog).focus()
    expect(title_input(dialog)).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    box = dialog.bounding_box()
    assert box and box['x'] >= 0 and box['x'] + box['width'] <= width
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(action(page, 'Rename')).to_be_enabled()
    ollama_control['hold']=True
    page.locator('#prompt').fill('Hold generation')
    page.locator('#send').click()
    expect(action(page, 'Rename')).to_be_disabled()
    expect(action(page, 'Delete')).to_be_disabled()
    page.get_by_role('button', name='Stop generation', exact=True).click()
    expect(action(page, 'Rename')).to_be_enabled()
    ollama_control['release'].set()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_query_retained_after_rename_and_chat_refresh(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    seed(page, base, 'Keep keyword')
    seed(page, base, 'Other topic')
    ready(page, base)
    search = page.get_by_label('Search conversations', exact=True)
    search.fill('Keep')
    expect(page.locator('#history button')).to_have_count(1)
    page.get_by_role('button', name='Keep keyword', exact=True).click()
    action(page, 'Rename').click()
    dialog = active_dialog(page)
    title_input(dialog).fill('Keep renamed')
    dialog.get_by_role('button', name='Save', exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(search).to_have_value('Keep')
    expect(page.get_by_role('button', name='Keep renamed', exact=True)).to_be_visible()
    page.locator('#prompt').fill('A follow-up message')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history')
    expect(search).to_have_value('Keep')
    expect(page.locator('#history button')).to_have_count(1)
    expect(page.get_by_role('button', name='Keep renamed', exact=True)).to_be_visible()
    expect(page.locator('#conv-title')).to_have_text('Keep renamed')


def test_filtered_selection_is_named_and_pending_delete_cannot_dismiss(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    cid = seed(page, base, 'Active selection')
    ready(page, base)
    page.get_by_role('button', name='Active selection', exact=True).click()
    page.get_by_label('Search conversations', exact=True).fill('No matches')
    expect(page.locator('#history button')).to_have_count(0)
    action(page, 'Delete').click()
    dialog = active_dialog(page)
    expect(dialog).to_contain_text('Active selection')
    pending = []
    page.route('**/api/conversations/' + cid, lambda route: pending.append(route) if route.request.method == 'DELETE' else route.continue_())
    with page.expect_request(lambda request: request.method == 'DELETE'):
        dialog.get_by_role('button', name='Delete', exact=True).click()
    wait_held(page, pending)
    expect(dialog.get_by_role('button', name='Delete', exact=True)).to_be_disabled()
    expect(dialog.get_by_role('button', name='Cancel', exact=True)).to_be_disabled()
    page.keyboard.press('Escape')
    expect(dialog).to_be_visible()
    pending[0].continue_()
    expect(dialog).not_to_be_visible()
    expect(page.locator('.welcome')).to_be_visible()


@pytest.mark.parametrize('raw_title', ['😀' * 120, ' ' * 120 + 'x' * 120 + ' ' * 120])
def test_rename_ui_counts_trimmed_unicode_characters(browser_page, raw_title):
    from playwright.sync_api import expect
    page, base = browser_page
    cid = seed(page, base, 'Rename unicode')
    ready(page, base)
    page.get_by_role('button', name='Rename unicode', exact=True).click()
    action(page, 'Rename').click()
    dialog = active_dialog(page)
    title_input(dialog).fill(raw_title)
    dialog.get_by_role('button', name='Save', exact=True).click()
    expect(dialog).not_to_be_visible()
    expected = raw_title.strip()
    expect(page.locator('#conv-title')).to_have_text(expected)
    assert page.request.get(base + '/api/conversations/' + cid).json()['title'] == expected


@pytest.mark.parametrize('mutation', ['rename', 'delete'])
def test_committed_mutation_reports_refresh_failure_and_can_retry(browser_page, mutation):
    from playwright.sync_api import expect
    page, base = browser_page
    cid = seed(page, base, 'Refresh recovery')
    ready(page, base)
    search = page.get_by_label('Search conversations', exact=True)
    search.fill('Refresh')
    page.get_by_role('button', name='Refresh recovery', exact=True).click()
    page.locator('#prompt').fill('Keep this draft after recovery')
    failure = {'armed': False}

    def history_response(route):
        if failure['armed']:
            route.fulfill(status=503, json={'detail': 'History offline'})
        else:
            route.continue_()

    method = 'PATCH' if mutation == 'rename' else 'DELETE'

    def mutation_response(route):
        if route.request.method != method:
            route.continue_()
            return
        response = route.fetch()
        assert response.ok
        failure['armed'] = True
        route.fulfill(response=response)

    page.route(re.compile(r'/api/conversations(?:\?.*)?$'), history_response)
    page.route('**/api/conversations/' + cid, mutation_response)
    action(page, 'Rename' if mutation == 'rename' else 'Delete').click()
    dialog = active_dialog(page)
    if mutation == 'rename':
        title_input(dialog).fill('Refresh renamed')
    dialog.get_by_role('button', name='Save' if mutation == 'rename' else 'Delete', exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(page.get_by_role('status')).to_contain_text(re.compile('renamed|deleted', re.I))
    expect(page.get_by_role('status')).to_contain_text('History offline')
    expect(search).to_have_value('Refresh')
    expect(page.locator('#prompt')).to_have_value('Keep this draft after recovery')
    result = page.request.get(base + '/api/conversations/' + cid)
    if mutation == 'rename':
        assert result.json()['title'] == 'Refresh renamed'
        expect(page.get_by_role('button', name='Refresh renamed', exact=True)).to_be_visible()
    else:
        assert result.status == 404
        expect(page.get_by_role('button', name='Refresh recovery', exact=True)).to_have_count(0)
    failure['armed'] = False
    retry = page.get_by_role('button', name=re.compile('retry history', re.I))
    if not retry.count():
        retry = page.get_by_role('button', name='Retry connection', exact=True)
    with page.expect_response(lambda response: urlparse(response.url).path == '/api/conversations' and response.status == 200):
        if not retry.is_visible():page.locator('#health-toggle').click()
        retry.click()
    expect(page.locator('#history button')).to_have_count(1 if mutation == 'rename' else 0)
    expect(page.locator('#prompt')).to_have_value('Keep this draft after recovery')
    expect(search).to_have_value('Refresh')


def test_new_chat_title_uses_sent_unicode_message_and_preserves_new_draft(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    ready(page, base)
    pending = []
    page.route('**/api/runs', lambda route: pending.append((route, route.fetch())) if route.request.method=='POST' else route.continue_())
    content = '😀' * 70 + ' original message'
    page.locator('#prompt').fill(content)
    with page.expect_request(lambda request: request.method == 'POST' and urlparse(request.url).path == '/api/runs'):
        page.locator('#send').click()
    wait_held(page, pending)
    page.locator('#prompt').fill('A different unsent draft')
    route, response = pending[0]
    route.fulfill(response=response)
    expect(page.locator('#status')).to_have_text('Saved to history')
    expect(page.locator('#conv-title')).to_have_text(content[:65])
    expect(page.locator('#prompt')).to_have_value('A different unsent draft')
