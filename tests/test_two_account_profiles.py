"""Private single-user profiles and their shared, cancellation-safe inference slot."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import select
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def profile_environment(tmp_path):
    state_root = tmp_path / 'state'
    state_root.mkdir()
    for label in ('primary', 'secondary'):
        (state_root / ('crew-ai-' + label)).mkdir(mode=0o700)
    lock_dir = tmp_path / 'shared'
    lock_dir.mkdir(mode=0o750)
    lock_path = lock_dir / 'model.lock'
    lock_path.touch(mode=0o660)
    return state_root, lock_path


def settings(profile_environment, label, username=None, password=None, **overrides):
    from deploy.run_profile import settings as profile_settings
    state_root, lock_path = profile_environment
    return profile_settings(label, {
        'CREW_AI_USER': username or label + '-fixture',
        'CREW_AI_PASSWORD': password or secrets.token_urlsafe(24),
        **overrides,
    }, state_root=state_root, lock_path=lock_path)


def test_profiles_pin_private_database_home_and_shared_model(profile_environment):
    state_root, lock_path = profile_environment
    a_port, a_env = settings(profile_environment, 'primary', CREW_AI_DB='/wrong/shared',
                             CREW_AI_PROFILE='forged', HOME='/wrong/home',
                             BETELGEUSE_URL='http://127.0.0.1:9000',
                             CREW_MEMORY_EMBED_URL='https://external.invalid',
                             CREW_MEMORY_EMBED_MODEL='wrong-model',
                             CREW_AI_INFERENCE_LOCK='/wrong/lock')
    b_port, b_env = settings(profile_environment, 'secondary')
    assert (a_port, b_port) == (8091, 8092)
    assert a_env['CREW_AI_PROFILE'] == 'primary'
    assert b_env['CREW_AI_PROFILE'] == 'secondary'
    assert a_env['CREW_AI_DB'] == str(state_root / 'crew-ai-primary/chat.db')
    assert b_env['CREW_AI_DB'] == str(state_root / 'crew-ai-secondary/chat.db')
    assert a_env['HOME'] == str(state_root / 'crew-ai-primary')
    assert b_env['HOME'] == str(state_root / 'crew-ai-secondary')
    assert a_env['XDG_CACHE_HOME'] != b_env['XDG_CACHE_HOME']
    assert a_env['CREW_AI_USER'] != b_env['CREW_AI_USER']
    assert a_env['CREW_AI_PASSWORD'] != b_env['CREW_AI_PASSWORD']
    assert a_env['CREW_AI_ORIGIN'] == 'http://127.0.0.1:8091'
    assert b_env['CREW_AI_ORIGIN'] == 'http://127.0.0.1:8092'
    for env in (a_env, b_env):
        assert env['CREW_AI_INFERENCE_LOCK'] == str(lock_path)
        assert env['CREW_ENGINE'] == 'v2'
        assert env['CREW_INFERENCE_PROVIDER'] == 'betelgeuse'
        assert env['BETELGEUSE_URL'] == 'http://127.0.0.1:18080'
        assert env['CREW_ACTIVE_MODEL'] == 'qwen4:latest'
        assert env['CREW_MEMORY_EMBED_URL'] == 'http://127.0.0.1:18181'
        assert env['CREW_MEMORY_EMBED_MODEL'] == 'crew-minilm-l6-v2-5f1b8cd-v1'


@pytest.mark.parametrize('password', ['aBC1-234', 'aBC1-2345678901'])
def test_profile_accepts_eight_to_fifteen_character_password(profile_environment, password):
    for profile in ('primary', 'secondary'):
        _, env = settings(profile_environment, profile, password=password)
        assert env['CREW_AI_PASSWORD'] == password


@pytest.mark.parametrize('profile,override', [
    ('third', {}),
    ('primary', {'CREW_AI_USER': ''}),
    ('primary', {'CREW_AI_USER': 'a:b'}),
    ('primary', {'CREW_AI_PASSWORD': ''}),
    ('primary', {'CREW_AI_PASSWORD': 'short'}),
    ('primary', {'CREW_AI_PASSWORD': 'seven77'}),
    ('primary', {'CREW_AI_ORIGIN': 'http://external.example'}),
    ('primary', {'CREW_AI_ORIGIN': 'https://example.test/path'}),
    ('primary', {'CREW_AI_ORIGIN': 'https://example.test?'}),
    ('primary', {'CREW_AI_ORIGIN': 'https://example.test#'}),
    ('primary', {'CREW_AI_ORIGIN': 'https://user:pass@example.test'}),
    ('primary', {'CREW_AI_ORIGIN': 'http://127.0.0.1:8092'}),
])
def test_invalid_account_configuration_fails_closed(profile_environment, profile, override):
    with pytest.raises(ValueError):
        settings(profile_environment, profile, **override)


def test_profile_refuses_nonprivate_state_or_symlinked_database(profile_environment):
    state_root, _ = profile_environment
    primary = state_root / 'crew-ai-primary'
    primary.chmod(0o755)
    with pytest.raises(ValueError):
        settings(profile_environment, 'primary')
    primary.chmod(0o700)
    secondary_db = state_root / 'crew-ai-secondary/chat.db'
    secondary_db.touch(mode=0o600)
    (primary / 'chat.db').symlink_to(secondary_db)
    with pytest.raises(ValueError):
        settings(profile_environment, 'primary')


def test_shared_inference_slot_serializes_processes_and_releases_cancelled_waiter(
        profile_environment, monkeypatch):
    from inference_slot import create_lock
    _, lock_path = profile_environment
    monkeypatch.setenv('CREW_AI_INFERENCE_LOCK', str(lock_path))
    child_code = """
import asyncio, sys
from inference_slot import create_lock
async def run():
    async with create_lock():
        print('held', flush=True)
        await asyncio.to_thread(sys.stdin.read, 1)
asyncio.run(run())
"""
    with subprocess.Popen([sys.executable, '-c', child_code], cwd=ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        try:
            assert select.select([child.stdout], [], [], 5)[0], 'child never acquired lock'
            assert child.stdout.readline() == 'held\n'

            async def contend():
                slot = create_lock()
                assert not slot.locked()  # No cross-account activity details.
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(slot.acquire(), .2)
                assert not slot.locked()  # Cancelled acquisition cannot poison local queue.
                child.stdin.write('x')
                child.stdin.flush()
                await asyncio.wait_for(slot.acquire(), 5)
                assert slot.locked()
                slot.release()
                assert not slot.locked()
                async with slot:
                    assert slot.locked()

            asyncio.run(contend())
            assert child.wait(timeout=5) == 0
        finally:
            if child.poll() is None:
                child.kill()


def test_shared_lock_cannot_silently_fall_back(profile_environment, monkeypatch):
    from inference_slot import create_lock
    _, lock_path = profile_environment
    monkeypatch.setenv('CREW_AI_INFERENCE_LOCK', str(lock_path.with_name('missing')))
    with pytest.raises((ValueError, OSError)):
        create_lock()
    link = lock_path.with_name('symlink')
    link.symlink_to(lock_path)
    monkeypatch.setenv('CREW_AI_INFERENCE_LOCK', str(link))
    with pytest.raises((ValueError, OSError)):
        create_lock()
    monkeypatch.delenv('CREW_AI_INFERENCE_LOCK')
    assert isinstance(create_lock(), asyncio.Lock)


# This subprocess runs the actual application using its own module globals,
# database, ASGI authentication dependency and credential stores. No provider
# call or real credential is used to prove the isolation boundary.
APP_PROBE = r"""
import json, os, sys, time
from contextlib import closing
from fastapi.testclient import TestClient
os.umask(0o077)
import app as a
import github_connection as gh
import mcp_connections as mcp
import workspace_store
from engine_v2 import approval_store

primary=os.environ['CREW_AI_PROFILE']=='primary'
ids=json.loads(sys.stdin.read() or '{}')
auth=(os.environ['CREW_AI_USER'],os.environ['CREW_AI_PASSWORD'])
with TestClient(a.app,base_url=os.environ['CREW_AI_ORIGIN']) as client:
    client.auth=auth
    assert client.get('/api/status', auth=('invalid','not-a-credential')).status_code==401
    assert client.get('/api/status', auth=None).status_code==401
    assert client.get('/api/status').status_code==200
    assert client.get('/api/status').json()['provider']=='betelgeuse'
    if primary:
        assert client.get('/api/status',auth=tuple(ids['secondary_auth'])).status_code==401
        with closing(a.db()) as db, db:
            db.execute('INSERT INTO conversations VALUES (?,?,?,?)',
                       ('a-private-conversation','Primary private chat','qwen4:latest',time.time()))
            workspace_store.attach(db,'conversation','a-private-conversation')
            db.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',
                       ('a-private-conversation','user','Primary private message'))
            db.execute('''INSERT INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                VALUES (?,?,?,?,?,?,'awaiting_approval',?,?)''',
                ('a-private-run','a-key','a-fp','personal',
                 json.dumps({'model':'qwen4:latest','content':'Primary private task'}),
                 json.dumps({'engine':'v2'}),time.time(),time.time()))
            approval=approval_store.ensure_pending(db,run_id='a-private-run',project_id='personal',
                operation_id='a-private-operation', server_id='fixture',tool_name='write',
                schema_digest='a'*64,grant_revision='a-grant',connector_revision='a-connector',
                arguments={'private':'primary'})
        project=client.post('/api/projects',json={'name':'Primary private project'})
        assert project.status_code < 300, project.text
        uploaded=client.post('/api/files',params={'name':'primary.txt'},content=b'Primary private file')
        assert uploaded.status_code < 300, uploaded.text
        memory=client.post('/api/memory',json={'key':'primary','text':'Primary private memory'})
        assert memory.status_code < 300, memory.text
        task=client.post('/api/tasks',json={'title':'Primary private scheduled task',
            'prompt':'Primary private scheduled prompt','model':'qwen4:latest','project_id':'personal',
            'schedule':{'kind':'once','timezone':'UTC','date':'2099-01-01','time':'09:00'}})
        assert task.status_code==201, task.text
        assert client.get('/api/tasks').json()['tasks'][0]['id']==task.json()['id']
        gh.save('personal',{'fixture':'primary private credential'})
        mcp.save('fixture',{'token':'primary-private-fixture-token','catalog_digest':'a'*64,'epoch':'b'*64})
        assert client.get('/api/conversations/a-private-conversation').status_code==200
        assert client.get('/api/runs/a-private-run').status_code==200
        print(json.dumps({'project':project.json()['id'],'file':uploaded.json()['id'],
                          'memory':memory.json()['id'],'digest':approval['digest'],'task':task.json()['id']}))
    else:
        assert client.get('/api/status',auth=tuple(ids['primary_auth'])).status_code==401
        for path in ('/api/conversations','/api/files','/api/runs'):
            assert client.get(path).json()==[],path
        assert 'Primary private' not in client.get('/api/projects').text
        assert 'Primary private' not in client.get('/api/memory').text
        assert gh.load('personal') is None
        assert mcp.load('fixture') is None
        assert client.get('/api/conversations/a-private-conversation').status_code==404
        assert client.patch('/api/conversations/a-private-conversation',json={'title':'guess'}).status_code==404
        assert client.delete('/api/conversations/a-private-conversation').status_code==404
        assert client.get('/api/conversations',params={'project_id':ids['project']}).status_code==404
        assert client.get('/api/files/'+ids['file']).status_code==404
        assert client.patch('/api/memory/'+str(ids['memory']),json={'version':1,'text':'guess'}).status_code==404
        assert client.delete('/api/files/'+ids['file']).status_code==404
        assert client.get('/api/tasks').json()['tasks']==[]
        assert client.get('/api/tasks/'+ids['task']+'/runs').status_code==404
        assert client.patch('/api/tasks/'+ids['task'],json={'enabled':False}).status_code==404
        assert client.delete('/api/tasks/'+ids['task']).status_code==404
        assert client.get('/api/runs/a-private-run').status_code==404
        assert client.post('/api/runs/a-private-run/cancel').status_code==404
        # The bridge's base offline image may omit the optional V2 connector
        # SDK. In that case approval APIs fail closed before looking up any
        # operation. The full V2 test environment must deny the foreign run
        # with 404 and return an empty account-scoped approval list.
        ready=client.get('/api/engine-v2/status').json()['available']
        decision=client.post('/api/engine-v2/approvals/a-private-run/a-private-operation/decision',
            json={'project_id':'personal','digest':ids['digest'],'approved':True},
            headers={'Origin':os.environ['CREW_AI_ORIGIN']})
        approvals=client.get('/api/engine-v2/approvals')
        if ready:
            assert decision.status_code==404
            assert approvals.status_code==200 and approvals.json()['approvals']==[]
        else:
            assert decision.status_code==409
            assert approvals.status_code==409 and 'approvals' not in approvals.json()
"""


def test_two_application_profiles_deny_cross_account_data_and_credentials(profile_environment):
    # Clean app configuration, not machine/user credentials inherited from CI.
    base_env = {k:v for k,v in os.environ.items()
                if not k.startswith(('CREW_', 'BETELGEUSE_', 'OLLAMA_', 'LANGSMITH_', 'LANGCHAIN_'))}
    _, a = settings(profile_environment, 'primary')
    _, b = settings(profile_environment, 'secondary')
    def probe(env, supplied):
        result = subprocess.run([sys.executable, '-c', APP_PROBE], cwd=ROOT,
                                env={**base_env, **env}, input=json.dumps(supplied),
                                text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stderr
        return result.stdout
    ids = json.loads(probe(a, {'secondary_auth':[b['CREW_AI_USER'],b['CREW_AI_PASSWORD']]}))
    ids['primary_auth'] = [a['CREW_AI_USER'], a['CREW_AI_PASSWORD']]
    probe(b, ids)
    # Replayed approval cannot affect the actual owner ledger.
    import sqlite3
    with sqlite3.connect(a['CREW_AI_DB']) as c:
        assert c.execute('SELECT state FROM engine_v2_approvals WHERE run_id=?',
                         ('a-private-run',)).fetchone()==('pending',)
        assert c.execute('SELECT enabled,deleted FROM scheduled_tasks WHERE id=?',
                         (ids['task'],)).fetchone()==(1,0)
    # The LangGraph checkpointer is also derived from each database path.
    state_root, _ = profile_environment
    for label in ('primary','secondary'):
        assert (state_root / ('crew-ai-'+label) / 'chat.graph.sqlite3').is_file()
