import hashlib
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import urllib.request

import pytest

from deploy.first_install import activate_and_verify, loopback_open, require_new_paths, verified_files

REVISION = 'a' * 40


def artifact(files=None, revision=REVISION, modify_manifest=None, symlink=None, duplicate=None):
    files = files or {'VERSION': b'0.1.0\n', 'app.py': b'# fixture source\n'}
    manifest = {'app': 'CREW AI', 'version': '0.1.0', 'revision': revision,
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
    if modify_manifest:
        modify_manifest(manifest)
    inner = io.BytesIO()
    with ZipFile(inner, 'w', compression=ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = ZipInfo(name)
            if name == symlink:
                info.create_system = 3
                info.external_attr = 0o120777 << 16
            z.writestr(info, data)
        z.writestr('release.json', json.dumps(manifest))
        if duplicate:
            with pytest.warns(UserWarning):
                z.writestr(duplicate, files[duplicate])
    package = inner.getvalue()
    package_sha = hashlib.sha256(package).hexdigest()
    outer = io.BytesIO()
    with ZipFile(outer, 'w', compression=ZIP_DEFLATED) as z:
        z.writestr('release.zip', package)
        z.writestr('release.zip.sha256', package_sha + '  release.zip\n')
    raw = outer.getvalue()
    return raw, hashlib.sha256(raw).hexdigest(), package_sha


def test_accepts_complete_matching_artifact_and_manifest():
    files, manifest = verified_files(*artifact(), REVISION)
    assert files['app.py'] == b'# fixture source\n'
    assert manifest['revision'] == REVISION
    assert json.loads(files['release.json']) == manifest


def test_refuses_corrupt_artifact_and_wrong_release_identity():
    raw, outer_sha, package_sha = artifact()
    with pytest.raises(ValueError, match='Artifact archive SHA'):
        verified_files(raw + b'changed', outer_sha, package_sha, REVISION)
    with pytest.raises(ValueError, match='checksum file mismatch'):
        verified_files(raw, outer_sha, 'b' * 64, REVISION)
    with pytest.raises(ValueError, match='identity mismatch'):
        verified_files(raw, outer_sha, package_sha, 'b' * 40)


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'static/../../escape', 'static\\escape', 'data/chat.db', '.env', '.git/config'])
def test_refuses_unsafe_or_private_archive_paths(name):
    with pytest.raises(ValueError, match='Unsafe archive path|Runtime/private'):
        verified_files(*artifact(files={'VERSION': b'0.1.0', name: b'unsafe'}), REVISION)


def test_refuses_symlinks_duplicates_and_changed_manifest():
    with pytest.raises(ValueError, match='symlink'):
        verified_files(*artifact(symlink='app.py'), REVISION)
    with pytest.raises(ValueError, match='Duplicate'):
        verified_files(*artifact(duplicate='app.py'), REVISION)
    with pytest.raises(ValueError, match='digest mismatch'):
        verified_files(*artifact(modify_manifest=lambda manifest: manifest['files'].update({'app.py': '0' * 64})), REVISION)


def test_first_install_refuses_existing_and_broken_symlink_paths(tmp_path):
    existing = tmp_path / 'existing'
    existing.mkdir()
    with pytest.raises(FileExistsError):
        require_new_paths([existing])
    link = tmp_path / 'link'
    link.symlink_to(tmp_path / 'missing')
    with pytest.raises(FileExistsError):
        require_new_paths([link])
    require_new_paths([tmp_path / 'new'])
    assert not (tmp_path / 'new').exists()


def test_failed_verification_deactivates_only_the_new_service():
    calls = []

    def failure():
        raise RuntimeError('Simulated live health failure')

    with pytest.raises(RuntimeError, match='Simulated'):
        activate_and_verify(failure, runner=calls.append)
    assert calls == [
        ['systemctl', 'daemon-reload'],
        ['systemctl', 'enable', '--now', 'crew-ai.service'],
        ['systemctl', 'disable', '--now', 'crew-ai.service'],
    ]


def test_verified_service_remains_active():
    calls = []
    evidence = {'status': 'verified'}
    assert activate_and_verify(lambda: evidence, runner=calls.append) is evidence
    assert not any('disable' in command for command in calls)


def test_loopback_requests_ignore_host_proxies_and_keep_auth_local(monkeypatch):
    local_requests = []
    proxy_requests = []

    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            local_requests.append(self.headers.get('Authorization'))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'actual local service')

    class Proxy(Local):
        def do_GET(self):
            proxy_requests.append(self.headers.get('Authorization'))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'proxy impersonating a local service')

    local = ThreadingHTTPServer(('127.0.0.1', 0), Local)
    proxy = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
    for server in (local, proxy):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ('http_proxy', 'HTTP_PROXY', 'https_proxy', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY'):
        monkeypatch.setenv(name, f'http://127.0.0.1:{proxy.server_port}')
    for name in ('no_proxy', 'NO_PROXY'):
        monkeypatch.setenv(name, '')
    try:
        request = urllib.request.Request(f'http://127.0.0.1:{local.server_port}/api/status',
                                         headers={'Authorization': 'Basic test-fixture-only'})
        with loopback_open(request, timeout=5) as response:
            assert response.read() == b'actual local service'
        assert local_requests == ['Basic test-fixture-only']
        assert proxy_requests == []
    finally:
        for server in (local, proxy):
            server.shutdown()
            server.server_close()
