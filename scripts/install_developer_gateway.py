"""Install a reviewed runtime subset; run only through the approved VPS broker.

The self-contained payload pins both source and destination file hashes. No
credentials enter the payload; existing host credentials stay in host memory.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request


def digest(data):
    return hashlib.sha256(data).hexdigest()


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'Redirect refused', headers, fp)


def install(payload):
    if not __debug__:
        raise RuntimeError('Run this reviewed installer without Python optimization.')
    root = Path('/opt/crew-ai')
    current = root / 'current'
    old = root / 'releases' / payload['base_revision']
    new = root / 'releases' / payload['revision']
    envfile = Path('/etc/crew-ai.env')
    stage, switched = 'preflight', False
    previous_env = envfile.read_bytes()
    env = {}
    for line in previous_env.decode().splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            values = shlex.split(value)
            env[key.strip()] = values[0] if values else ''
    auth = base64.b64encode((env.get('CREW_AI_USER', 'crew') + ':' + env['CREW_AI_PASSWORD']).encode()).decode()

    def request(path, data=None, private=True, origin='http://127.0.0.1:8091'):
        headers = {'Authorization': 'Basic ' + auth} if private else {}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(origin + path, headers=headers,
                                     data=json.dumps(data).encode() if data is not None else None)
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirects()).open(req, timeout=18) as response:
            return json.load(response)

    def service():
        subprocess.run(['systemctl', 'restart', 'crew-ai.service'], check=True, capture_output=True)

    def switch(target):
        temporary = root / ('.gateway-switch-' + str(os.getpid()))
        temporary.symlink_to(target)
        temporary.replace(current)

    def status(revision):
        for _ in range(60):
            try:
                if request('/api/status')['revision'] == revision:
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.5)
        raise RuntimeError('Health check failed')

    try:
        assert os.geteuid() == 0 and current.is_symlink() and current.resolve() == old
        assert not new.exists() and (old / '.venv/bin/python').is_file()
        assert env.get('CREW_AI_DB') == str(root / 'data/chat.db')
        assert request('/api/status')['revision'] == payload['base_revision']
        for name, expected in payload['base_files'].items():
            assert digest((old / name).read_bytes()) == expected, name
        model = request('/api/show', {'model': 'qwen4:latest'}, private=False, origin='http://127.0.0.1:11434')
        info = model['model_info']
        limit = info.get(str(info.get('general.architecture')) + '.context_length')
        assert type(limit) is int and limit >= 65536
        stage = 'backup'
        backup = root / 'backups' / ('qwen4-' + str(time.time_ns()))
        backup.mkdir(parents=True, mode=0o700)
        (backup / 'crew-ai.env').write_bytes(previous_env)
        (backup / 'crew-ai.env').chmod(0o600)
        with sqlite3.connect(root / 'data/chat.db') as source, sqlite3.connect(backup / 'chat.db') as target:
            source.backup(target)
        stage = 'stage'
        new.mkdir(mode=0o755)
        new.chmod(0o755)
        files = {name: (old / name).read_bytes() for name in payload['base_files']}
        files['app.py'] += b'\n\n# The developer gateway reuses authentication, SQLite, and the inference lock.\nimport developer_gateway\ndeveloper_gateway.install(app, globals())\n'
        files['VERSION'] = b'0.1.1\n'
        files['developer_gateway.py'] = payload['gateway'].encode()
        assert {name: digest(data) for name, data in files.items()} == payload['files']
        for name, data in files.items():
            destination = new / name
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            destination.parent.chmod(0o755)
            destination.write_bytes(data)
            destination.chmod(0o644)
        (new / '.venv').symlink_to(old / '.venv', target_is_directory=True)
        manifest = {'app': 'CREW AI', 'version': '0.1.1', 'revision': payload['revision'],
                    'runtime_subset': True, 'files': payload['files']}
        (new / 'release.json').write_text(json.dumps(manifest, sort_keys=True) + '\n')
        (new / 'release.json').chmod(0o644)
        # A deployment override, if present, must match the new manifest.
        if 'CREW_AI_REVISION' in env:
            updated = re.sub(r'(?m)^CREW_AI_REVISION=.*$', 'CREW_AI_REVISION=' + payload['revision'], previous_env.decode())
            envfile.write_text(updated)
            envfile.chmod(0o600)
        stage = 'switch'
        switch(new)
        switched = True
        service()
        stage = 'verification'
        status(payload['revision'])
        try:
            request('/api/dev/capabilities', private=False)
        except urllib.error.HTTPError as error:
            assert error.code == 401
        else:
            raise RuntimeError('Authentication check failed')
        capabilities = request('/api/dev/capabilities')
        assert capabilities['default_context'] == 65536 and capabilities['maximum_context'] == 125000
        details = request('/api/dev/model-info', {'model': 'qwen4:latest'})
        assert details['model_context_limit'] >= 65536
        assert request('/api/status', origin='https://ai.cadacrew.fun')['revision'] == payload['revision']
        report = {'revision': payload['revision'], 'previous_revision': payload['base_revision'],
                  'backup': str(backup), 'capabilities': capabilities, 'model': details,
                  'checks': ['authenticated local/public status', 'unauthenticated 401', 'model context metadata'],
                  'live_generation_verified': False}
        (root / 'developer-gateway-report.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report))
    except Exception:
        if switched:
            envfile.write_bytes(previous_env)
            envfile.chmod(0o600)
            switch(old)
            service()
            status(payload['base_revision'])
        elif envfile.read_bytes() != previous_env:
            envfile.write_bytes(previous_env)
            envfile.chmod(0o600)
        raise RuntimeError('Gateway update failed at ' + stage + '; ' + ('previous service restored' if switched else 'current service unchanged')) from None
