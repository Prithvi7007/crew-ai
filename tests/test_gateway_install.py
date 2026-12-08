"""Exercise the root updater against a disposable host; no real host operations."""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import urllib.error

import pytest

from scripts import install_developer_gateway as updater


@pytest.mark.parametrize('failure', [None, 'verification', 'preflight'])
def test_gateway_install_or_restore_previous_service(tmp_path, monkeypatch, failure):
    root = tmp_path / 'opt/crew-ai'
    old = root / 'releases' / ('a' * 40)
    old.mkdir(parents=True)
    files = {'app.py': b'original-app\n', 'VERSION': b'0.1.0\n', 'requirements.txt': b'pinned\n',
             'static/index.html': b'html', 'static/app.js': b'js', 'static/style.css': b'css'}
    for name, data in files.items():
        (old / name).parent.mkdir(parents=True, exist_ok=True)
        (old / name).write_bytes(data)
    (old / '.venv/bin').mkdir(parents=True)
    (old / '.venv/bin/python').touch()
    (old / 'release.json').write_text(json.dumps({'revision': 'a' * 40}))
    (root / 'current').symlink_to(old)
    (root / 'data').mkdir()
    with sqlite3.connect(root / 'data/chat.db') as db:
        db.execute('CREATE TABLE history (message TEXT)')
        db.execute("INSERT INTO history VALUES ('preserve this conversation')")
    envfile = tmp_path / 'etc/crew-ai.env'
    envfile.parent.mkdir()
    envfile.write_text('CREW_AI_USER=crew\nCREW_AI_PASSWORD=private-test-fixture\nCREW_AI_DB=' + str(root / 'data/chat.db') + '\nCREW_AI_REVISION=' + 'a' * 40 + '\n')
    original_env = envfile.read_bytes()
    gateway = 'reviewed-gateway\n'
    target_files = {**files, 'VERSION': b'0.1.1\n', 'developer_gateway.py': gateway.encode()}
    target_files['app.py'] += b'\n\n# The developer gateway reuses authentication, SQLite, and the inference lock.\nimport developer_gateway\ndeveloper_gateway.install(app, globals())\n'
    payload = {'base_revision': 'a' * 40, 'revision': 'b' * 40, 'gateway': gateway,
               'base_files': {n: hashlib.sha256(d).hexdigest() for n, d in files.items()},
               'files': {n: hashlib.sha256(d).hexdigest() for n, d in target_files.items()}}
    if failure == 'preflight':
        (old / 'app.py').write_text('unexpected host edit')
    monkeypatch.setattr(updater, 'Path', lambda p: tmp_path / str(p).lstrip('/'))
    monkeypatch.setattr(updater.os, 'geteuid', lambda: 0)
    restarts = []
    monkeypatch.setattr(updater.subprocess, 'run', lambda *args, **kwargs: restarts.append(args))
    # SQLite paths and environment both point at the disposable host.
    real_connect = sqlite3.connect

    def connect(path, *args, **kwargs):
        assert str(path).startswith(str(tmp_path))
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(updater.sqlite3, 'connect', connect)

    class Opener:
        def open(self, request, timeout):
            revision = json.loads((root / 'current/release.json').read_text())['revision']
            path = request.full_url.split(':8091')[-1]
            if path == '/api/status':
                data = {'revision': revision}
            elif request.full_url.endswith('/api/show'):
                data = {'model_info': {'general.architecture': 'qwen4', 'qwen4.context_length': 262144}}
            elif request.full_url.endswith('/api/dev/capabilities'):
                if not request.has_header('Authorization'):
                    raise urllib.error.HTTPError(request.full_url, 401, 'Unauthorized', {}, None)
                if failure == 'verification':
                    raise ValueError('simulated verification failure')
                data = {'default_context': 65536, 'maximum_context': 125000}
            elif request.full_url.endswith('/api/dev/model-info'):
                data = {'model_context_limit': 262144}
            elif request.full_url == 'https://ai.cadacrew.fun/api/status':
                data = {'revision': revision}
            else:
                raise AssertionError(request.full_url)
            return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(updater.urllib.request, 'build_opener', lambda *args: Opener())
    if failure:
        with pytest.raises(RuntimeError, match='Gateway update failed at ' + failure):
            updater.install(payload)
        assert (root / 'current').resolve() == old
        assert envfile.read_bytes() == original_env
        assert len(restarts) == (2 if failure == 'verification' else 0)
    else:
        updater.install(payload)
        assert (root / 'current').resolve().name == 'b' * 40
        assert (root / 'current/.venv').resolve() == old / '.venv'
        assert len(restarts) == 1
        assert 'CREW_AI_REVISION=' + 'b' * 40 in envfile.read_text()
        for name, expected in target_files.items():
            assert (root / 'current' / name).read_bytes() == expected
    with real_connect(root / 'data/chat.db') as db:
        assert db.execute('SELECT message FROM history').fetchone()[0] == 'preserve this conversation'
    if failure != 'preflight':
        backup = next((root / 'backups').iterdir())
        assert backup.stat().st_mode & 0o777 == 0o700
        with real_connect(backup / 'chat.db') as db:
            assert db.execute('SELECT count(*) FROM history').fetchone()[0] == 1


def test_gateway_probes_never_forward_credentials_to_redirect_destinations():
    request = updater.urllib.request.Request('https://ai.cadacrew.fun/api/status',
                                             headers={'Authorization': 'Basic private-fixture'})
    for destination in ['https://other.example/status', 'http://ai.cadacrew.fun/status', '/elsewhere']:
        with pytest.raises(urllib.error.HTTPError, match='Redirect refused'):
            updater.RejectRedirects().redirect_request(request, None, 302, 'Found', {}, destination)
