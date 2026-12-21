"""Real Chromium and actual V2 durable queue regression, using a simulated model."""
import re
import threading
import time
from urllib.parse import urlparse

import pytest
from test_browser import browser_page, running_app, ollama_control, wait_for_browser_value

pytestmark = pytest.mark.browser

ORION = [
    'I’m planning a project called Project Orion. Its budget is $4,500, its deadline is February 15, and Sarah is the project manager.',
    'Create a brief project summary using the information I just provided.',
    'Actually, increase the budget by 20% and move the deadline to March 1. Who’s managing the project now?',
]


@pytest.fixture
def v2_browser(monkeypatch, request):
    # The app process is started only after this environment is configured.
    monkeypatch.setenv('CREW_ENGINE', 'v2')
    return request.getfixturevalue('browser_page')


def wait_for_route(page, held):
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert held, 'Expected held request'


def test_orion_keeps_v2_dialogue_across_commit_capture_activity_and_reload(v2_browser, ollama_control):
    from playwright.sync_api import expect
    page, base = v2_browser
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    expect(page.locator('#engine-status')).to_have_text('Engine V2')
    page.locator('#project-settings').click()
    page.locator('#project-memory-mode').select_option('auto')
    page.locator('#project-form button[type=submit]').click()
    expect(page.locator('#project-dialog')).not_to_be_visible()
    ollama_control['memory_release'] = threading.Event()
    ollama_control['memory_candidates'] = [{'key': 'Orion manager', 'quote': 'Sarah is the project manager.'}]

    # The server commits the completed run before its next history fetch. Delay
    # the sidebar refresh, which leaves the old foreground polling call alive
    # even after it has applied the committed conversation.
    history_hold = []
    canonical_seen = False
    stale_read_seen = False
    def conversation_route(route):
        nonlocal canonical_seen, stale_read_seen
        path = urlparse(route.request.url).path
        if '/api/conversations/' in path:
            response = route.fetch()
            assert response.ok
            if not stale_read_seen:
                stale_read_seen = True
                stale = response.json()
                stale['messages'] = []
                route.fulfill(json=stale)
                return
            canonical_seen = True
            route.fulfill(response=response)
        elif path == '/api/conversations' and canonical_seen and not history_hold:
            history_hold.append(route)
        else:
            route.continue_()
    conversation_pattern = re.compile(r'/api/conversations(?:/[^?]+)?(?:\?.*)?$')
    page.route(conversation_pattern, conversation_route)

    try:
        page.locator('#prompt').fill(ORION[0])
        page.locator('#send').click()
        expect(page.locator('#status')).to_have_text('Saved to history', timeout=20000)
        expect(page.locator('#send')).to_be_enabled()
        assert stale_read_seen, 'Must see an intentionally stale postcommit transcript'
        wait_for_route(page, history_hold)
        first = page.request.get(base + '/api/runs').json()[0]
        cid = first['conversation_id']
        assert first['chat_view'] and cid
        assert page.evaluate('CrewChatUI.cid()') == cid
        expect(page.locator('.memory-result summary')).to_contain_text('capture pending')
        page.locator('#prompt').fill(ORION[1])
        page.locator('#send').click()
        expect(page.locator('#status')).not_to_have_text('Saved to history')
        expect(page.locator('#send')).to_be_disabled()
        # Let both the old foreground polling invocation and deferred capture
        # finish only after the user has submitted the next draft.
        history_hold[0].continue_()
        ollama_control['memory_release'].set()
        expect(page.locator('#status')).to_have_text('Saved to history', timeout=20000)
        expect(page.locator('.turn.user .body')).to_have_text(ORION[:2])
    finally:
        ollama_control['memory_release'].set()
    page.unroute(conversation_pattern)
    expect(page.locator('#send')).to_be_enabled()

    # Selecting an ordinary run from Activity must load the whole saved chat,
    # not the one-run snapshot that used to reset cid to null.
    page.locator('#tasks-open').click()
    page.locator('#runs-open').click()
    page.get_by_role('button', name=ORION[1] + ' · completed', exact=True).click()
    expect(page.locator('#status')).to_have_text('')
    expect(page.locator('.turn.user .body')).to_have_text(ORION[:2])
    assert page.evaluate('CrewChatUI.cid()') == cid

    # Reload after the pending request key has been removed. The exact saved
    # selection must be restored without the user clicking the history list.
    page.reload()
    expect(page.locator('.turn.user .body')).to_have_text(ORION[:2])
    expect(page.locator('#send')).to_be_enabled()
    assert page.evaluate('CrewChatUI.cid()') == cid

    # Delay an old Activity fetch while submitting a new prompt from the
    # current transcript. Its later reply must not reset the chat identity.
    activity_hold = []
    page.evaluate('''id => {
        const fetchOnce = window.fetch.bind(window);
        window.__oldActivityRead = false;
        window.fetch = async (...args) => {
            const response = await fetchOnce(...args);
            if (new URL(args[0], location.href).pathname === '/api/runs/' + id) {
                const read = response.json.bind(response);
                response.json = async () => { const value = await read(); window.__oldActivityRead = true; return value; };
            }
            return response;
        };
    }''', first['id'])
    page.route('**/api/runs/' + first['id'], lambda route: activity_hold.append(route))
    page.locator('#tasks-open').click()
    page.locator('#runs-open').click()
    page.get_by_role('button', name=first['title'] + ' · completed', exact=True).click()
    wait_for_route(page, activity_hold)
    page.locator('#prompt').fill(ORION[2])
    page.locator('#send').click()
    expect(page.locator('#status')).to_have_text('Saved to history', timeout=20000)
    activity_hold[0].continue_()
    wait_for_browser_value(page, 'window.__oldActivityRead')
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    assert page.evaluate('CrewChatUI.cid()') == cid
    expect(page.locator('.turn.user .body')).to_have_text(ORION)
    expect(page.locator('#send')).to_be_enabled()

    # Verify canonical persisted history and that V2 actually received the
    # entire dialogue, not merely a project-memory fallback.
    runs = list(reversed(page.request.get(base + '/api/runs').json()))
    assert len(runs) == 3
    assert {run['conversation_id'] for run in runs} == {cid}
    for index, run in enumerate(runs):
        details = page.request.get(base + '/api/runs/' + run['id']).json()
        assert details['plan']['engine'] == 'v2'
        assert details['request']['conversation_id'] == (cid if index else None)
        assert len(details['plan']['history']) == index * 2
        assert [m['content'] for m in details['plan']['history'] if m['role']=='user'] == ORION[:index]
    transcript = page.request.get(base + '/api/conversations/' + cid).json()['messages']
    assert [m['role'] for m in transcript] == ['user', 'assistant'] * 3
    assert [m['content'] for m in transcript if m['role']=='user'] == ORION
    assert len(page.request.get(base + '/api/conversations').json()) == 1
    actual = [call for call in ollama_control['calls'] if 'messages' in call]
    assert len(actual) == 3
    assert [[m['content'] for m in call['messages'] if m['role']=='user'] for call in actual] == [ORION[:i+1] for i in range(3)]

    # Explicit New means blank chat, including after reload. A different
    # workspace must not inherit the saved conversation ID either.
    page.locator('#new').click()
    page.reload()
    expect(page.locator('.welcome')).to_be_visible()
    expect(page.locator('#send')).to_be_enabled()
    assert page.evaluate('CrewChatUI.cid()') is None
    pid = page.request.post(base + '/api/projects', data={'name':'Other workspace'}).json()['id']
    page.reload()
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#project-select').select_option(pid)
    expect(page.locator('#send')).to_be_enabled()
    assert page.evaluate('CrewChatUI.cid()') is None
    expect(page.locator('#history button')).to_have_count(0)
