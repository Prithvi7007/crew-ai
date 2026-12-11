"""Real Chromium behavior, with controlled Ollama outages and long-running inference."""
import re

import pytest

from test_browser import ANSWER, browser_page, ollama_control, running_app

pytestmark = pytest.mark.browser


@pytest.mark.parametrize('width', [390, 720, 1440])
def test_health_auto_recovers_without_losing_draft_or_model(browser_page, ollama_control, width):
    from playwright.sync_api import expect
    page, base = browser_page
    page.set_viewport_size({'width': width, 'height': 1000})
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#model').select_option('large-test-model')
    page.locator('#prompt').fill('Keep this unsent draft')
    if width<=800:page.locator('#sidebar-toggle').click()
    page.locator('#history-search').fill('Keep this query')
    if width<=800:page.locator('#sidebar-close').click()
    ollama_control['offline'] = True
    expect(page.locator('#health-summary')).to_contain_text('Desktop connection unavailable', timeout=15000)
    expect(page.locator('#send')).to_be_disabled()
    expect(page.locator('#health-summary')).to_contain_text('Gateway online')
    ollama_control['offline'] = False
    expect(page.locator('#health-summary')).to_contain_text('Ollama connected', timeout=15000)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#prompt')).to_have_value('Keep this unsent draft')
    expect(page.locator('#history-search')).to_have_value('Keep this query')
    expect(page.locator('#model')).to_have_value('large-test-model')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_real_development_queue_cancel_and_waiting_chat_stop(browser_page, ollama_control):
    from playwright.sync_api import expect
    page, base = browser_page
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    ollama_control['hold'] = True
    job = page.request.post(base + '/api/dev/tasks', data={'request_id': 'browser-held',
        'model': 'large-test-model', 'content': 'Hold this development task'}).json()['task_id']
    assert ollama_control['started'].wait(3)
    queued = page.request.post(base + '/api/dev/tasks', data={'request_id': 'browser-queued',
        'model': 'large-test-model', 'content': 'Cancel before running'}).json()['task_id']
    page.locator('#health-toggle').click()
    expect(page.locator('#activity-list button')).to_have_count(2, timeout=10000)
    page.locator('#prompt').fill('Preserve this draft during cancellation')
    page.get_by_role('button', name='Cancel development request ' + queued[:8], exact=True).click()
    expect(page.locator('#activity-list button')).to_have_count(1)
    expect(page.locator('#prompt')).to_have_value('Preserve this draft during cancellation')
    assert page.request.get(base + '/api/dev/tasks/' + queued).json()['state'] == 'cancelled'
    assert page.request.get(base + '/api/dev/tasks/' + job).json()['state'] == 'running'
    page.locator('#prompt').fill('This waiting chat must not run')
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Waiting for inference slot…')
    page.locator('#stop').click()
    expect(page.locator('#prompt')).to_have_value('This waiting chat must not run')
    expect(page.locator('#stop')).to_be_hidden()
    assert len(ollama_control['calls']) == 1
    assert page.request.get(base + '/api/conversations').json() == []
    page.locator('#health-toggle').click()
    page.get_by_role('button', name='Cancel development request ' + job[:8], exact=True).click()
    expect(page.locator('#activity-list button')).to_have_count(0, timeout=10000)
    ollama_control['hold'] = False
    ollama_control['release'].set()
    page.locator('#prompt').fill('The next chat can run')
    page.locator('#send').click()
    expect(page.locator('.turn.assistant .body').last).to_have_text(ANSWER)
    expect(page.locator('#status')).to_have_text('Saved to history')


def test_empty_model_list_has_a_different_status_from_disconnection(browser_page):
    from playwright.sync_api import expect
    page, base = browser_page
    page.route('**/api/health', lambda route: route.fulfill(json={'gateway': 'online',
        'build': {'version': '0.3.0', 'revision': 'browser-test'},
        'ollama': {'state': 'empty', 'models': [], 'last_success_at': 100},
        'inference': {'state': 'idle', 'active': None, 'queued': []}}))
    page.goto(base)
    expect(page.locator('#health-summary')).to_contain_text('No models installed', timeout=10000)
    expect(page.locator('#send')).to_be_disabled()
    page.locator('#health-toggle').click()
    expect(page.locator('#health-detail')).to_contain_text('Ollama is reachable')
