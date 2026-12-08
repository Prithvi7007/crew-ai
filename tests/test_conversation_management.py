"""Independent acceptance checks for Qwen's real conversation-management slice."""
import asyncio
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import app as a


@pytest.fixture
def conversations_client(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path / 'conversations.db')
    monkeypatch.setattr(a, 'PASSWORD', 'acceptance-test-password')
    monkeypatch.setattr(a, 'ORIGIN', '')
    monkeypatch.setattr(a, 'lock', asyncio.Lock())
    with TestClient(a.app) as client:
        client.auth = (a.USERNAME, a.PASSWORD)
        with closing(a.db()) as db, db:
            for identifier, title, updated, message in [
                ('a', 'Marketing plan', 10, 'Need better retention'),
                ('b', 'Python build', 20, 'Discuss MARKETING mix models'),
                ('c', '100% coverage', 30, 'Literal_under_score path\\docs'),
                ('d', 'Ordinary chat', 30, 'Nothing else'),
            ]:
                db.execute('INSERT INTO conversations VALUES (?,?,?,?)', (identifier, title, 'qwen4:latest', updated))
                db.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',
                           (identifier, 'user', message))
        yield client


def test_search_finds_titles_or_messages_without_duplicates(conversations_client):
    client = conversations_client
    with closing(a.db()) as db, db:
        db.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',
                   ('b', 'assistant', 'Marketing appears in another turn too'))
    assert [r['id'] for r in client.get('/api/conversations', params={'q': ' marketing '}).json()] == ['b', 'a']
    assert [r['id'] for r in client.get('/api/conversations', params={'q': 'retention'}).json()] == ['a']
    assert client.get('/api/conversations', params={'q': 'absent'}).json() == []


@pytest.mark.parametrize('query', ['%', '_', '100%', 'Literal_under', '\\'])
def test_search_treats_sql_wildcards_as_literal_text(conversations_client, query):
    client = conversations_client
    assert [r['id'] for r in client.get('/api/conversations', params={'q': query}).json()] == ['c']
    assert client.get('/api/conversations', params={'q': "' OR 1=1 --"}).json() == []


def test_search_keeps_limit_and_stable_order(conversations_client):
    client = conversations_client
    assert [r['id'] for r in client.get('/api/conversations', params={'q': ''}).json()] == ['c', 'd', 'b', 'a']
    assert client.get('/api/conversations', params={'q': 'x' * 201}).status_code == 422
    with closing(a.db()) as db, db:
        for n in range(250):
            db.execute('INSERT INTO conversations VALUES (?,?,?,?)', (f'extra-{n:03}', 'Common title', 'qwen4:latest', 40))
    rows = client.get('/api/conversations', params={'q': 'Common'}).json()
    assert len(rows) == 200
    assert rows[0]['id'] == 'extra-000' and rows[-1]['id'] == 'extra-199'
    assert [r['id'] for r in client.get('/api/conversations', params={'q': 'marketing'}).json()] == ['b', 'a']
    assert [r['id'] for r in client.get('/api/conversations', params={'q': 'retention'}).json()] == ['a']


def test_unfiltered_history_orders_equal_timestamps_by_id(conversations_client):
    client = conversations_client
    with closing(a.db()) as db, db:
        db.execute('INSERT INTO conversations VALUES (?,?,?,?)', ('z', 'Inserted first', 'qwen4:latest', 50))
        db.execute('INSERT INTO conversations VALUES (?,?,?,?)', ('e', 'Inserted later', 'qwen4:latest', 50))
    assert [r['id'] for r in client.get('/api/conversations').json()][:2] == ['e', 'z']


def test_rename_persists_trimmed_literal_title_and_preserves_messages(conversations_client):
    client = conversations_client
    before = client.get('/api/conversations/a').json()
    title = '<img src=x onerror=alert(1)>'
    result = client.patch('/api/conversations/a', json={'title': '  ' + title + '  '})
    assert result.status_code == 200
    assert result.json()['title'] == title and result.json()['id'] == 'a'
    assert result.json()['model'] == before['model']
    after = client.get('/api/conversations/a').json()
    assert after['title'] == title and after['messages'] == before['messages']
    assert after['id'] == before['id'] and after['model'] == before['model']
    assert [r['id'] for r in client.get('/api/conversations', params={'q': title}).json()] == ['a']


def test_trim_precedes_rename_length_validation(conversations_client):
    client = conversations_client
    title = 'x' * 120
    result = client.patch('/api/conversations/a', json={'title': ' ' * 120 + title + ' ' * 120})
    assert result.status_code == 200
    assert result.json()['title'] == title
    assert client.get('/api/conversations/a').json()['title'] == title


def test_unicode_casefold_search_matches_titles_and_messages(conversations_client):
    client = conversations_client
    with closing(a.db()) as db, db:
        db.execute('UPDATE conversations SET title=? WHERE id=?', ('CAFÉ', 'a'))
        db.execute('UPDATE messages SET content=? WHERE conversation_id=?', ('Straße ÄPFEL', 'b'))
    assert [r['id'] for r in client.get('/api/conversations', params={'q': 'café'}).json()] == ['a']
    assert [r['id'] for r in client.get('/api/conversations', params={'q': 'STRASSE äpfel'}).json()] == ['b']


def test_rename_validates_unicode_code_points(conversations_client):
    client = conversations_client
    title = '😀' * 120
    result = client.patch('/api/conversations/a', json={'title': title})
    assert result.status_code == 200
    assert result.json()['title'] == title
    assert client.get('/api/conversations/a').json()['title'] == title


@pytest.mark.parametrize('title', ['', '   ', 'a' * 121])
def test_invalid_rename_does_not_change_saved_chat(conversations_client, title):
    client = conversations_client
    assert client.patch('/api/conversations/a', json={'title': title}).status_code == 422
    assert client.get('/api/conversations/a').json()['title'] == 'Marketing plan'


def test_delete_removes_selected_chat_and_cascades_its_messages(conversations_client):
    client = conversations_client
    assert client.delete('/api/conversations/a').status_code == 204
    assert client.get('/api/conversations/a').status_code == 404
    assert client.get('/api/conversations/b').status_code == 200
    assert client.delete('/api/conversations/a').status_code == 404
    with closing(a.db()) as db:
        assert db.execute('SELECT count(*) FROM messages WHERE conversation_id=?', ('a',)).fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM messages WHERE conversation_id=?', ('b',)).fetchone()[0] == 1


def test_missing_id_authentication_and_same_origin_writes(conversations_client):
    client = conversations_client
    assert client.patch('/api/conversations/missing', json={'title': 'New name'}).status_code == 404
    assert client.delete('/api/conversations/missing').status_code == 404
    assert client.get('/api/conversations', params={'q': 'plan'}, auth=None).status_code == 401
    assert client.patch('/api/conversations/a', json={'title': 'New name'}, auth=None).status_code == 401
    assert client.delete('/api/conversations/a', auth=None).status_code == 401
    for method, options in [('patch', {'json': {'title': 'New name'}}), ('delete', {})]:
        response = getattr(client, method)('/api/conversations/a', headers={'Origin': 'https://other.example'}, **options)
        assert response.status_code == 403


def test_rename_delete_refuse_mutation_during_inference(conversations_client):
    client = conversations_client
    client.portal.call(a.lock.acquire)
    try:
        assert client.patch('/api/conversations/a', json={'title': 'New name'}).status_code == 409
        assert client.delete('/api/conversations/a').status_code == 409
    finally:
        client.portal.call(a.lock.release)
    assert client.get('/api/conversations/a').json()['title'] == 'Marketing plan'
