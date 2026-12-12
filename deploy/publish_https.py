"""Publish the existing private CREW AI service through one new HTTPS hostname."""
import argparse
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ENV = Path('/etc/crew-ai.env')
WEBROOT = Path('/var/lib/crew-ai-acme')
AVAILABLE = Path('/etc/nginx/sites-available/crew-ai-https')
ENABLED = Path('/etc/nginx/sites-enabled/crew-ai-https')
ACCOUNTS = Path('/etc/letsencrypt/accounts/acme-v02.api.letsencrypt.org/directory')
REPORT = Path('/opt/crew-ai/https-report.json')

class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirects())


def validate_domain(domain):
    if not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', domain):
        raise ValueError('Expected a plain lowercase DNS hostname.')
    return domain


def http_config(domain, webroot):
    validate_domain(domain)
    return f'''server {{
    listen 80;
    server_name {domain};
    location ^~ /.well-known/acme-challenge/ {{
        root {webroot};
        try_files $uri =404;
    }}
    location / {{ return 404; }}
}}
'''


def https_config(domain, webroot, cert_dir):
    validate_domain(domain)
    return http_config(domain, webroot).replace('location / { return 404; }',
        f'location / {{ return 308 https://{domain}$request_uri; }}') + f'''
server {{
    listen 443 ssl;
    server_name {domain};
    ssl_certificate {cert_dir}/fullchain.pem;
    ssl_certificate_key {cert_dir}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    location / {{
        proxy_pass http://127.0.0.1:8091;
        proxy_http_version 1.1;
        proxy_set_header Host {domain};
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 650s;
        proxy_send_timeout 650s;
    }}
}}
'''


def reject_existing_site(domain, config, paths):
    for path in paths:
        if path.exists() or path.is_symlink():
            raise FileExistsError('Existing publication path: ' + str(path))
    cleaned = re.sub(r'#.*$', '', config, flags=re.MULTILINE)
    for declaration in re.findall(r'\bserver_name\s+([^;]*);', cleaned):
        if domain in [name.strip('\"\'') for name in declaration.split()]:
            raise FileExistsError('Hostname already belongs to an enabled Nginx site.')


def run(command, capture=False):
    return subprocess.run(command, check=True, text=True, capture_output=capture, timeout=240)


def replace_site(contents, expected):
    candidate = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=AVAILABLE.parent, prefix='.crew-ai-', delete=False) as stream:
            candidate = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
        if AVAILABLE.is_symlink() or AVAILABLE.read_text() != expected:
            raise RuntimeError('Nginx site changed during publication; refusing overwrite.')
        os.replace(candidate, AVAILABLE)
    finally:
        if candidate is not None and candidate.exists():
            candidate.unlink()


def request(base, path, credentials=None, payload=None):
    headers = {}
    if credentials:
        token = base64.b64encode((credentials['CREW_AI_USER'] + ':' + credentials['CREW_AI_PASSWORD']).encode()).decode()
        headers['Authorization'] = 'Basic ' + token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers.update({'Content-Type': 'application/json', 'Origin': base})
    return HTTP.open(urllib.request.Request(base + path, data=data, headers=headers), timeout=610 if data else 15)


def require_login(base):
    try:
        with request(base, '/api/status') as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
    if status != 401:
        raise ValueError('Expected unauthenticated API status 401, received ' + str(status))


def wait_for_public_route(base, timeout=45):
    deadline = time.monotonic() + timeout
    while True:
        try:
            require_login(base)
            return
        except (OSError, urllib.error.URLError, ValueError) as error:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Trusted HTTPS route did not become ready after reload.') from error
            time.sleep(min(1, remaining))


def validate_existing_certificate(domain, cert_dir):
    if not all((cert_dir / name).is_file() for name in ('fullchain.pem', 'privkey.pem')):
        raise FileNotFoundError('Recovery requires the existing certificate and private key.')
    openssl = shutil.which('openssl')
    if not openssl:
        raise RuntimeError('OpenSSL is required to validate the existing certificate.')
    metadata = run([openssl, 'x509', '-in', str(cert_dir / 'fullchain.pem'), '-noout',
                    '-ext', 'subjectAltName', '-checkend', '86400'], capture=True).stdout
    if domain not in re.findall(r'DNS:([^,\s]+)', metadata):
        raise ValueError('Existing certificate does not cover the approved hostname.')


def verify_public(domain, revision, credentials):
    base = 'https://' + domain
    wait_for_public_route(base)
    with request(base, '/api/status', credentials) as response:
        identity = json.load(response)
    if identity.get('revision') != revision:
        raise ValueError('Public route points to an unexpected application revision.')
    with request(base, '/', credentials) as response:
        homepage = response.read().decode()
    if 'CREW AI' not in homepage or 'id="form"' not in homepage:
        raise ValueError('Authenticated workspace HTML is unavailable.')
    evidence = {'url': base, 'revision': revision, 'inference_status': 'pending',
                'verified': ['trusted HTTPS', 'login required', 'running build', 'workspace HTML']}
    try:
        with request(base, '/api/models', credentials) as response:
            models = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code != 503:
            raise
        error.close()
        evidence['inference_status'] = 'unavailable'
        return evidence
    if not models:
        evidence['inference_status'] = 'no installed models'
        return evidence
    model = min(models, key=lambda item: item.get('size') or float('inf'))['name']
    done = None
    chunks = []
    try:
        with request(base, '/api/chat', credentials, {'model': model, 'content': 'HTTPS connection test: reply with exactly READY.', 'context': 4096, 'think': False}) as response:
            for line in response:
                event = json.loads(line)
                if event['type'] == 'error':
                    evidence['inference_status'] = 'generation failed'
                    return evidence
                if event['type'] == 'delta':
                    chunks.append(event['content'])
                if event['type'] == 'done':
                    done = event
    except urllib.error.HTTPError as error:
        if error.code not in {409, 503}:
            raise
        evidence['inference_status'] = 'busy' if error.code == 409 else 'unavailable'
        error.close()
        return evidence
    if not done or not ''.join(chunks).strip():
        raise ValueError('Public stream did not produce a complete response.')
    with request(base, '/api/conversations/' + done['conversation_id'], credentials) as response:
        conversation = json.load(response)
    if conversation['messages'][-1]['content'] != ''.join(chunks):
        raise ValueError('Public saved history does not match the streamed response.')
    evidence.update({'model': model, 'metrics': done['metrics'], 'inference_status': 'verified'})
    evidence['verified'].extend(['same-origin POST', 'streaming', 'saved history'])
    return evidence


def wait_for_dns(domain, expected_ip):
    for attempt in range(60):
        try:
            addresses = {item[4][0] for item in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)}
            if addresses == {expected_ip}:
                return
        except OSError:
            pass
        if attempt < 59:
            time.sleep(5)
    raise RuntimeError('DNS has not converged to the approved VPS address.')


def activate_route(domain, revision, credentials, nginx, certbot, account, cert_dir, reuse_certificate=False):
    WEBROOT.mkdir(parents=True, exist_ok=True)
    temporary = http_config(domain, WEBROOT)
    final = https_config(domain, WEBROOT, cert_dir)
    linked = False
    created = False
    try:
        with AVAILABLE.open('x') as site:
            site.write(final if reuse_certificate else temporary)
        created = True
        AVAILABLE.chmod(0o644)
        ENABLED.symlink_to(AVAILABLE)
        linked = True
        run([nginx, '-t'])
        run(['systemctl', 'reload', 'nginx'])
        if not reuse_certificate:
            run([certbot, 'certonly', '--config', '/dev/null', '--webroot', '-w', str(WEBROOT),
                 '--cert-name', domain, '-d', domain, '--non-interactive', '--account', account,
                 '--server', 'https://acme-v02.api.letsencrypt.org/directory',
                 '--deploy-hook', shlex.quote(nginx) + ' -t && systemctl reload nginx'])
            if AVAILABLE.read_text() != temporary:
                raise RuntimeError('Nginx site changed during certificate issuance; refusing overwrite.')
            replace_site(final, temporary)
            run([nginx, '-t'])
            run(['systemctl', 'reload', 'nginx'])
        evidence = verify_public(domain, revision, credentials)
        evidence['certificate_reused'] = reuse_certificate
        evidence['status'] = 'verified' if evidence.get('inference_status') == 'verified' else 'published; inference check pending'
        REPORT.write_text(json.dumps(evidence, indent=2) + '\n')
        print(json.dumps(evidence), flush=True)
    except BaseException:
        rolled_back = False
        try:
            if linked and ENABLED.is_symlink() and ENABLED.readlink() == AVAILABLE:
                ENABLED.unlink()
            if created and AVAILABLE.exists() and AVAILABLE.read_text() in {temporary, final}:
                AVAILABLE.unlink()
            run([nginx, '-t'])
            run(['systemctl', 'reload', 'nginx'])
            rolled_back = not ENABLED.exists() and not ENABLED.is_symlink()
        except Exception:
            print('HTTPS activation failed and Nginx rollback needs inspection.', flush=True)
        try:
            REPORT.write_text(json.dumps({'domain': domain, 'status': 'failed', 'route_rollback_verified': rolled_back, 'private_app_changed': False}, indent=2) + '\n')
        except OSError:
            print('Could not save the HTTPS failure report.', flush=True)
        raise


def publish(domain, expected_ip, revision, reuse_certificate=False):
    validate_domain(domain)
    ipaddress.IPv4Address(expected_ip)
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('A full expected application commit is required.')
    if os.geteuid() != 0:
        raise PermissionError('HTTPS publication requires root.')
    nginx, certbot = shutil.which('nginx'), shutil.which('certbot')
    if not nginx or not certbot:
        raise RuntimeError('Existing Nginx and Certbot installations are required.')
    config = run([nginx, '-T'], capture=True).stdout
    cert_dir = Path('/etc/letsencrypt/live') / domain
    reject_existing_site(domain, config, [AVAILABLE, ENABLED] + ([] if reuse_certificate else [cert_dir]))
    if reuse_certificate:
        validate_existing_certificate(domain, cert_dir)
    if str(ENABLED.parent) not in config:
        raise RuntimeError('Nginx does not include the expected sites-enabled directory.')
    accounts = sorted(path.name for path in ACCOUNTS.iterdir() if path.is_dir() and (path / 'regr.json').is_file()) if ACCOUNTS.exists() else []
    if len(accounts) != 1:
        raise RuntimeError('Expected one existing production ACME account; inspect certificate setup first.')
    if WEBROOT.is_symlink():
        raise FileExistsError('ACME webroot may not be a symlink.')
    if ENV.stat().st_uid != 0 or ENV.stat().st_mode & 0o077:
        raise PermissionError('App environment file must remain root-readable only.')
    credentials = dict(line.split('=', 1) for line in ENV.read_text().splitlines() if '=' in line and not line.startswith('#'))
    require_login('http://127.0.0.1:8091')
    with request('http://127.0.0.1:8091', '/api/status', credentials) as response:
        if json.load(response).get('revision') != revision:
            raise ValueError('Private app revision mismatch.')
    wait_for_dns(domain, expected_ip)
    os.umask(0o022)
    activate_route(domain, revision, credentials, nginx, certbot, accounts[0], cert_dir, reuse_certificate)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--domain', required=True)
    parser.add_argument('--expected-ip', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--reuse-existing-certificate', action='store_true', help='Recover a rolled-back route without requesting another certificate.')
    args = parser.parse_args()
    publish(args.domain, args.expected_ip, args.revision, args.reuse_existing_certificate)
