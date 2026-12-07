"""Install one verified CREW AI release on a new, private VPS service."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from zipfile import ZipFile

BASE = Path('/opt/crew-ai')
ENV = Path('/etc/crew-ai.env')
UNIT = Path('/etc/systemd/system/crew-ai.service')
SERVICE = 'crew-ai.service'
USER = 'crew-ai'
MAX_ARCHIVE = 10_000_000


def verified_files(raw, outer_sha, package_sha, revision):
    """Authenticate both ZIP layers and every file before any installation writes."""
    if len(raw) > MAX_ARCHIVE or hashlib.sha256(raw).hexdigest() != outer_sha:
        raise ValueError('Artifact archive SHA-256 mismatch or archive too large.')
    with ZipFile(io.BytesIO(raw)) as artifact:
        names = artifact.namelist()
        packages = [name for name in names if name.endswith('.zip')]
        if len(names) != 2 or len(set(names)) != 2 or len(packages) != 1:
            raise ValueError('Expected exactly one release ZIP and its checksum.')
        package = packages[0]
        if set(names) != {package, package + '.sha256'}:
            raise ValueError('Unexpected artifact members.')
        if any(item.file_size > MAX_ARCHIVE for item in artifact.infolist()):
            raise ValueError('Artifact member too large.')
        if artifact.read(package + '.sha256').decode().split() != [package_sha, package]:
            raise ValueError('Release checksum file mismatch.')
        data = artifact.read(package)
    if hashlib.sha256(data).hexdigest() != package_sha:
        raise ValueError('Release ZIP SHA-256 mismatch.')
    with ZipFile(io.BytesIO(data)) as release:
        members = release.infolist()
        if len({item.filename for item in members}) != len(members):
            raise ValueError('Duplicate release member.')
        if sum(item.file_size for item in members) > MAX_ARCHIVE:
            raise ValueError('Expanded release too large.')
        for item in members:
            name = item.filename
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name or item.is_dir() or name != str(path):
                raise ValueError('Unsafe archive path: ' + name)
            if (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('Archive symlink refused.')
            if name == '.env' or path.parts[0] in {'data', '.venv', '.git', 'output'}:
                raise ValueError('Runtime/private directory in release.')
        files = {item.filename: release.read(item) for item in members}
    manifest = json.loads(files.pop('release.json'))
    if manifest.get('app') != 'CREW AI' or manifest.get('revision') != revision:
        raise ValueError('Release identity mismatch.')
    if set(files) != set(manifest['files']):
        raise ValueError('Release file set differs from manifest.')
    for name, data in files.items():
        if hashlib.sha256(data).hexdigest() != manifest['files'][name]:
            raise ValueError('Manifest digest mismatch: ' + name)
    if files['VERSION'].decode().strip() != manifest.get('version'):
        raise ValueError('Release version mismatch.')
    files['release.json'] = (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()
    return files, manifest


def require_new_paths(paths):
    for path in paths:
        if path.exists() or path.is_symlink():
            raise FileExistsError('First install refuses an existing path: ' + str(path))


def run(command):
    subprocess.run(command, check=True)


def loopback_open(request, timeout):
    """Local service checks must never send credentials through host proxies."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)


def activate_and_verify(verify, runner=run):
    """Only this newly created service may be stopped on verification failure."""
    try:
        runner(['systemctl', 'daemon-reload'])
        runner(['systemctl', 'enable', '--now', SERVICE])
        return verify()
    except BaseException:
        try:
            runner(['systemctl', 'disable', '--now', SERVICE])
        except Exception:
            print('Could not deactivate the new CREW AI service; inspect its status.', file=sys.stderr)
        raise


def verify_service(revision, password):
    base = 'http://127.0.0.1:8091'
    token = base64.b64encode(('crew:' + password).encode()).decode()
    headers = {'Authorization': 'Basic ' + token}

    def request(path, payload=None, timeout=15):
        data = json.dumps(payload).encode() if payload is not None else None
        return loopback_open(urllib.request.Request(base + path, data=data,
            headers={**headers, 'Content-Type': 'application/json'}), timeout=timeout)

    for attempt in range(30):
        try:
            with request('/api/status') as response:
                identity = json.load(response)
            break
        except OSError:
            if attempt == 29:
                raise
            time.sleep(0.5)
    if identity.get('revision') != revision:
        raise ValueError('Running app revision mismatch.')
    with request('/api/models') as response:
        models = json.load(response)
    if not models:
        raise ValueError('No installed Ollama models available.')
    model = min(models, key=lambda item: item.get('size') or float('inf'))['name']
    print('Testing live Ollama model:', model, flush=True)
    done = None
    visible = []
    with request('/api/chat', {'model': model, 'content': 'Connection test: reply with exactly READY.',
            'context': 4096, 'think': False}, timeout=610) as response:
        for line in response:
            event = json.loads(line)
            if event['type'] == 'error':
                raise ValueError('Live generation failed: ' + event['message'])
            if event['type'] == 'delta':
                visible.append(event['content'])
            if event['type'] == 'done':
                done = event
    if not done or not ''.join(visible).strip():
        raise ValueError('No completed visible response received.')
    with request('/api/conversations/' + done['conversation_id']) as response:
        history = json.load(response)
    if len(history['messages']) != 2 or history['messages'][-1]['content'] != ''.join(visible):
        raise ValueError('Saved chat history did not match the streamed response.')
    return {'revision': revision, 'version': identity['version'], 'model': model,
            'conversation_id': done['conversation_id'], 'metrics': done['metrics'],
            'verified': ['authenticated build', 'live models', 'streaming', 'saved history']}


def install(files, manifest, provenance):
    if os.geteuid() != 0:
        raise PermissionError('VPS first installation requires root.')
    if sys.version_info < (3, 12):
        raise RuntimeError('Python 3.12 or later is required.')
    require_new_paths([BASE, ENV, UNIT])
    unit_state = subprocess.run(['systemctl', 'show', SERVICE, '-p', 'LoadState', '--value'],
                                capture_output=True, text=True)
    if unit_state.returncode or unit_state.stdout.strip() != 'not-found':
        raise FileExistsError('CREW AI service already exists or systemd cannot verify its absence.')
    try:
        account = pwd.getpwnam(USER)
        if account.pw_uid == 0 or account.pw_dir != str(BASE):
            raise ValueError('Existing service account does not belong to this installation.')
    except KeyError:
        account = None
    with socket.socket() as port:
        port.bind(('127.0.0.1', 8091))
    with loopback_open('http://127.0.0.1:11434/api/tags', timeout=8) as response:
        if not json.load(response).get('models'):
            raise ValueError('Ollama is unavailable or has no models.')
    os.umask(0o022)
    revision = manifest['revision']
    release = BASE / 'releases' / revision
    release.mkdir(parents=True)
    for name, data in files.items():
        target = release / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o644)
    run([sys.executable, '-m', 'venv', str(release / '.venv')])
    python = str(release / '.venv' / 'bin' / 'python')
    run([python, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', str(release / 'requirements.txt')])
    if account is None:
        run(['useradd', '--system', '--user-group', '--no-create-home', '--home-dir', str(BASE),
             '--shell', '/usr/sbin/nologin', USER])
        account = pwd.getpwnam(USER)
    data_dir = BASE / 'data'
    data_dir.mkdir(mode=0o700)
    os.chown(data_dir, account.pw_uid, account.pw_gid)
    password = secrets.token_urlsafe(32)
    with os.fdopen(os.open(ENV, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as config:
        config.write('CREW_AI_USER=crew\nCREW_AI_PASSWORD=' + password + '\n')
        config.write('OLLAMA_URL=http://127.0.0.1:11434\nCREW_AI_DB=/opt/crew-ai/data/chat.db\n')
    (BASE / 'current').symlink_to(release, target_is_directory=True)
    UNIT.write_text('''[Unit]
Description=CREW AI private local model chat
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=crew-ai
WorkingDirectory=/opt/crew-ai/current
EnvironmentFile=/etc/crew-ai.env
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/crew-ai/current/.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8091 --workers 1
Restart=on-failure
RestartSec=5
MemoryMax=512M
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/opt/crew-ai/data

[Install]
WantedBy=multi-user.target
''')
    UNIT.chmod(0o644)
    report = BASE / 'install-report.json'
    report.write_text(json.dumps({**provenance, 'revision': revision, 'status': 'verification pending'}, indent=2) + '\n')
    try:
        evidence = activate_and_verify(lambda: verify_service(revision, password))
    except BaseException:
        report.write_text(json.dumps({**provenance, 'revision': revision, 'status': 'failed; activation rollback attempted; inspect service status; data preserved'}, indent=2) + '\n')
        raise
    evidence['status'] = 'verified'
    evidence.update(provenance)
    report.write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence), flush=True)
    print('Private endpoint: http://127.0.0.1:8091; login user: crew. Password is in /etc/crew-ai.env and was not printed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--artifact-url')
    source.add_argument('--artifact', type=Path)
    parser.add_argument('--outer-sha', required=True)
    parser.add_argument('--package-sha', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--validate-only', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{40}', args.revision) or not all(re.fullmatch('[0-9a-f]{64}', value) for value in (args.outer_sha, args.package_sha)):
        parser.error('Expected full Git revision and SHA-256 digests.')
    if args.artifact_url:
        if not args.artifact_url.startswith('https://'):
            parser.error('Artifact download must use HTTPS.')
        with urllib.request.urlopen(args.artifact_url, timeout=60) as response:
            raw = response.read(MAX_ARCHIVE + 1)
    else:
        raw = args.artifact.read_bytes()
    files, manifest = verified_files(raw, args.outer_sha, args.package_sha, args.revision)
    print('Verified release:', manifest['version'], manifest['revision'], len(files), 'files', flush=True)
    if not args.validate_only:
        install(files, manifest, {'artifact_sha256': args.outer_sha, 'package_sha256': args.package_sha})


if __name__ == '__main__':
    main()
