import json
import io
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import app
import deploy.publish_https as https

HOST = 'ai.cadacrew.fun'


@pytest.mark.parametrize('host', ['bad;reload', 'a.example\nserver', '../example.com', '-bad.example.com', 'a..example.com'])
def test_hostnames_cannot_inject_nginx_config(host):
    with pytest.raises(ValueError):
        https.http_config(host, '/var/lib/crew-ai-acme')


def test_plain_http_phase_serves_only_acme_and_tls_preserves_streaming():
    temporary = https.http_config(HOST, '/var/lib/crew-ai-acme')
    assert 'listen 80;' in temporary
    assert 'proxy_pass' not in temporary
    assert 'location / { return 404; }' in temporary
    secure = https.https_config(HOST, '/var/lib/crew-ai-acme', '/etc/letsencrypt/live/' + HOST)
    assert 'listen 443 ssl;' in secure
    assert 'return 308 https://ai.cadacrew.fun$request_uri;' in secure
    assert 'proxy_pass http://127.0.0.1:8091;' in secure
    assert 'proxy_buffering off;' in secure
    assert 'proxy_set_header X-Forwarded-Proto https;' in secure


def test_existing_and_multiline_quoted_hosts_are_refused(tmp_path):
    path = tmp_path / 'site'
    path.symlink_to(tmp_path / 'missing')
    with pytest.raises(FileExistsError):
        https.reject_existing_site(HOST, '', [path])
    with pytest.raises(FileExistsError):
        https.reject_existing_site(HOST, 'server_name\n "ai.cadacrew.fun"; # existing host', [])
    https.reject_existing_site(HOST, 'server_name llm.cadacrew.fun;', [])


def test_https_forwarding_reaches_auth_and_keeps_origin_protection(monkeypatch):
    monkeypatch.setattr(app, 'PASSWORD', 'fixture-password-long-enough')
    monkeypatch.setattr(app, 'ORIGIN', '')
    wrapped = ProxyHeadersMiddleware(app.app, trusted_hosts=['127.0.0.1'])
    with TestClient(wrapped, client=('127.0.0.1', 1234)) as client:
        headers = {'Host': HOST, 'Origin': 'https://' + HOST, 'X-Forwarded-Proto': 'https'}
        body = {'model': 'unused', 'content': ' '}
        assert client.post('/api/chat', headers=headers, json=body).status_code == 401
        auth = (app.USERNAME, app.PASSWORD)
        assert client.post('/api/chat', auth=auth, headers=headers, json=body).status_code == 422
        assert client.post('/api/chat', auth=auth, headers={**headers, 'Origin': 'https://unrelated.example'}, json=body).status_code == 403


def test_publication_checks_do_not_send_credentials_to_environment_proxy(monkeypatch):
    proxy_requests = []
    local_requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            local_requests.append(self.headers.get('Authorization'))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"local":true}')

    class Proxy(Handler):
        def do_GET(self):
            proxy_requests.append(self.headers.get('Authorization'))
            self.send_response(200)
            self.end_headers()

    local = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    proxy = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
    for server in (local, proxy):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ('http_proxy', 'HTTP_PROXY', 'https_proxy', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY'):
        monkeypatch.setenv(name, f'http://127.0.0.1:{proxy.server_port}')
    for name in ('no_proxy', 'NO_PROXY'):
        monkeypatch.setenv(name, '')
    try:
        with https.request(f'http://127.0.0.1:{local.server_port}', '/api/status',
                           {'CREW_AI_USER': 'crew', 'CREW_AI_PASSWORD': 'fixture-only'}) as response:
            assert json.load(response) == {'local': True}
        assert local_requests[0].startswith('Basic ')
        assert proxy_requests == []
    finally:
        for server in (local, proxy):
            server.shutdown()
            server.server_close()


def test_failed_publication_removes_only_its_new_route(tmp_path, monkeypatch):
    for name, value in {'AVAILABLE': tmp_path / 'available', 'ENABLED': tmp_path / 'enabled',
                        'WEBROOT': tmp_path / 'acme', 'REPORT': tmp_path / 'report.json'}.items():
        monkeypatch.setattr(https, name, value)
    commands = []
    monkeypatch.setattr(https, 'run', lambda command, **kwargs: commands.append(command))

    def fail(*args):
        raise RuntimeError('Simulated HTTPS health failure')

    monkeypatch.setattr(https, 'verify_public', fail)
    with pytest.raises(RuntimeError, match='Simulated HTTPS'):
        https.activate_route(HOST, 'a' * 40, {}, '/usr/sbin/nginx', '/usr/bin/certbot', 'fixture-account', tmp_path / 'cert')
    assert not https.AVAILABLE.exists()
    assert not https.ENABLED.is_symlink()
    assert json.loads(https.REPORT.read_text())['route_rollback_verified'] is True
    assert all('stop' not in command and 'restart' not in command for command in commands)
    certbot = next(command for command in commands if command[0] == '/usr/bin/certbot')
    assert certbot[certbot.index('--deploy-hook') + 1] == '/usr/sbin/nginx -t && systemctl reload nginx'


def test_healthy_web_access_is_retained_while_desktop_model_is_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(https, 'require_login', lambda base: None)

    def responses(base, path, credentials=None, payload=None):
        if path == '/api/status':
            return io.BytesIO(json.dumps({'revision': 'a' * 40}).encode())
        if path == '/':
            return io.BytesIO(b'<title>CREW AI</title><form id="form"></form>')
        if path == '/api/models':
            raise urllib.error.HTTPError(base + path, 503, 'Model offline', {}, None)
        raise AssertionError('Unexpected request: ' + path)

    monkeypatch.setattr(https, 'request', responses)
    evidence = https.verify_public(HOST, 'a' * 40, {})
    assert evidence['inference_status'] == 'unavailable'
    assert 'workspace HTML' in evidence['verified']
    assert 'streaming' not in evidence['verified']
    for name, value in {'AVAILABLE': tmp_path / 'available', 'ENABLED': tmp_path / 'enabled',
                        'WEBROOT': tmp_path / 'acme', 'REPORT': tmp_path / 'report.json'}.items():
        monkeypatch.setattr(https, name, value)
    monkeypatch.setattr(https, 'run', lambda command, **kwargs: None)
    monkeypatch.setattr(https, 'verify_public', lambda *args: evidence)
    https.activate_route(HOST, 'a' * 40, {}, '/usr/sbin/nginx', '/usr/bin/certbot', 'fixture-account', tmp_path / 'cert')
    assert https.ENABLED.is_symlink()
    assert json.loads(https.REPORT.read_text())['status'] == 'published; inference check pending'


def test_reload_readiness_precedes_every_authenticated_public_request(monkeypatch):
    probes = []
    authenticated = []
    monkeypatch.setattr(https.time, 'sleep', lambda seconds: None)

    def responses(base, path, credentials=None, payload=None):
        if credentials is None:
            probes.append(path)
            if len(probes) < 3:
                raise urllib.error.URLError(ssl.SSLCertVerificationError(1, 'Hostname mismatch while old worker exits'))
            raise urllib.error.HTTPError(base + path, 401, 'Login required', {}, None)
        authenticated.append((path, len(probes)))
        if path == '/api/status':
            return io.BytesIO(json.dumps({'revision': 'a' * 40}).encode())
        if path == '/':
            return io.BytesIO(b'<title>CREW AI</title><form id="form"></form>')
        raise urllib.error.HTTPError(base + path, 503, 'Model offline', {}, None)

    monkeypatch.setattr(https, 'request', responses)
    evidence = https.verify_public(HOST, 'a' * 40, {'CREW_AI_USER': 'fixture'})
    assert evidence['inference_status'] == 'unavailable'
    assert authenticated and all(count == 3 for path, count in authenticated)


def test_reload_readiness_has_a_deadline_without_disabling_tls(monkeypatch):
    clock = [0]
    monkeypatch.setattr(https.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(https.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def untrusted(base):
        raise urllib.error.URLError(ssl.SSLCertVerificationError(1, 'Wrong certificate'))

    monkeypatch.setattr(https, 'require_login', untrusted)
    with pytest.raises(RuntimeError, match='did not become ready') as caught:
        https.wait_for_public_route('https://' + HOST, timeout=2)
    assert isinstance(caught.value.__cause__, urllib.error.URLError)
    assert clock[0] == 2


@pytest.mark.parametrize('certificate_host', [HOST, 'unrelated.example'])
def test_certificate_recovery_requires_matching_valid_san(tmp_path, certificate_host):
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
                    '-subj', '/CN=' + certificate_host, '-addext', 'subjectAltName=DNS:' + certificate_host,
                    '-keyout', str(tmp_path / 'privkey.pem'), '-out', str(tmp_path / 'fullchain.pem')],
                   check=True, capture_output=True)
    if certificate_host == HOST:
        https.validate_existing_certificate(HOST, tmp_path)
    else:
        with pytest.raises(ValueError, match='hostname'):
            https.validate_existing_certificate(HOST, tmp_path)


def test_recovery_keeps_existing_certificate_and_only_reactivates_new_route(tmp_path, monkeypatch):
    for name, value in {'AVAILABLE': tmp_path / 'available', 'ENABLED': tmp_path / 'enabled',
                        'WEBROOT': tmp_path / 'acme', 'REPORT': tmp_path / 'report.json'}.items():
        monkeypatch.setattr(https, name, value)
    commands = []
    monkeypatch.setattr(https, 'run', lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(https, 'verify_public', lambda *args: {'inference_status': 'unavailable'})
    https.activate_route(HOST, 'a' * 40, {}, '/usr/sbin/nginx', '/usr/bin/certbot', 'fixture', tmp_path / 'cert', reuse_certificate=True)
    assert https.ENABLED.is_symlink()
    assert 'listen 443 ssl;' in https.AVAILABLE.read_text()
    assert commands == [['/usr/sbin/nginx', '-t'], ['systemctl', 'reload', 'nginx']]
    assert json.loads(https.REPORT.read_text())['certificate_reused'] is True


@pytest.mark.parametrize('code', [301, 302, 303, 307, 308])
def test_verification_redirects_never_forward_credentials(code):
    destination_requests = []

    class Destination(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            destination_requests.append(self.headers.get('Authorization'))
            self.send_response(200)
            self.end_headers()

    destination = ThreadingHTTPServer(('127.0.0.1', 0), Destination)

    class Redirect(Destination):
        def do_GET(self):
            self.send_response(code)
            self.send_header('Location', f'http://127.0.0.1:{destination.server_port}/api/status')
            self.end_headers()

    original = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
    for server in (original, destination):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as caught:
            https.request(f'http://127.0.0.1:{original.server_port}', '/api/status',
                          {'CREW_AI_USER': 'crew', 'CREW_AI_PASSWORD': 'fixture-only'})
        assert caught.value.code == code
        caught.value.close()
        assert destination_requests == []
    finally:
        for server in (original, destination):
            server.shutdown()
            server.server_close()


def test_https_downgrade_and_cross_origin_redirects_are_rejected():
    handler = https.RejectRedirects()
    request = urllib.request.Request('https://ai.cadacrew.fun/api/status',
                                     headers={'Authorization': 'Basic fixture-only'})
    for target in ('http://ai.cadacrew.fun/api/status', 'http://another.example/api/status', 'https://another.example/api/status'):
        assert handler.redirect_request(request, None, 302, 'Found', {}, target) is None


def test_atomic_site_replacement_preserves_concurrent_changes(tmp_path, monkeypatch):
    site = tmp_path / 'site'
    monkeypatch.setattr(https, 'AVAILABLE', site)
    site.write_text('operator changed this')
    with pytest.raises(RuntimeError, match='refusing overwrite'):
        https.replace_site('new content', 'expected previous content')
    assert site.read_text() == 'operator changed this'
    assert sorted(path.name for path in tmp_path.iterdir()) == ['site']
    https.replace_site('new content', 'operator changed this')
    assert site.read_text() == 'new content'
    assert sorted(path.name for path in tmp_path.iterdir()) == ['site']


@pytest.mark.skipif(not shutil.which('nginx'), reason='Nginx parser installed by hosted CI')
def test_rendered_http_and_https_configs_pass_real_nginx_parser(tmp_path):
    cert = tmp_path / 'cert'
    cert.mkdir()
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=' + HOST, '-keyout', str(cert / 'privkey.pem'),
                    '-out', str(cert / 'fullchain.pem')], check=True, capture_output=True)
    for rendered in (https.http_config(HOST, tmp_path / 'acme'), https.https_config(HOST, tmp_path / 'acme', cert)):
        # Nginx -t opens listeners; use unprivileged fixture ports on CI.
        rendered = rendered.replace('listen 80;', 'listen 127.0.0.1:18080;').replace('listen 443 ssl;', 'listen 127.0.0.1:18443 ssl;')
        conf = tmp_path / 'nginx.conf'
        conf.write_text(f'pid {tmp_path}/nginx.pid;\nerror_log stderr;\nevents {{}}\nhttp {{\naccess_log off;\nclient_body_temp_path {tmp_path}/body;\nproxy_temp_path {tmp_path}/proxy;\nfastcgi_temp_path {tmp_path}/fastcgi;\nuwsgi_temp_path {tmp_path}/uwsgi;\nscgi_temp_path {tmp_path}/scgi;\n' + rendered + '\n}\n')
        result = subprocess.run([shutil.which('nginx'), '-t', '-e', 'stderr', '-c', str(conf), '-p', str(tmp_path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
