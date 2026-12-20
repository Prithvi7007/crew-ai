"""Launcher for exactly two separately authenticated, single-user services.

Run through crew-ai-profile@.service. The operator provisions the system
accounts, their private state directories, and a shared inference lock file.
"""
import argparse
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

PORTS = {'primary': 8091, 'secondary': 8092}
STATE_ROOT = Path('/var/lib')
LOCK_PATH = Path('/run/crew-ai-inference/model.lock')


def _origin(value, port):
    try:
        parsed = urlsplit(value)
        actual_port = parsed.port
    except ValueError:
        raise ValueError('Invalid CREW_AI_ORIGIN.') from None
    if (value != value.strip() or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {'', '/'}
            or parsed.query or parsed.fragment or value.rstrip('/') != f'{parsed.scheme}://{parsed.netloc}'
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in value)):
        raise ValueError('Configure a bare HTTPS origin or the assigned loopback origin.')
    if parsed.scheme == 'https':
        return value.rstrip('/')
    if parsed.scheme == 'http' and parsed.hostname in {'127.0.0.1', 'localhost'} and actual_port == port:
        return value.rstrip('/')
    raise ValueError('Configure a bare HTTPS origin or the assigned loopback origin.')


def _private_state(directory):
    try:
        info = directory.lstat()
    except OSError:
        raise ValueError('The profile state directory must be provisioned by the service.') from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('The profile state directory must be owned by the service and mode 0700.')
    for name in ('chat.db', 'chat.db-journal', 'chat.db-wal', 'chat.db-shm',
                 'chat.graph.sqlite3', 'chat.graph.sqlite3-journal',
                 'chat.graph.sqlite3-wal', 'chat.graph.sqlite3-shm'):
        try:
            info = (directory / name).lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError('The profile database or checkpoint file is not private.')


def settings(profile, environ, *, state_root=STATE_ROOT, lock_path=LOCK_PATH):
    if profile not in PORTS:
        raise ValueError('Only the primary and secondary private profiles are supported.')
    user = environ.get('CREW_AI_USER', '')
    password = environ.get('CREW_AI_PASSWORD', '')
    if not re.fullmatch(r'[\x21-\x7e]{1,128}', user) or ':' in user:
        raise ValueError('Set a private profile username without spaces or a colon.')
    if not re.fullmatch(r'[\x21-\x7e]{8,256}', password):
        raise ValueError('Set a private profile password of 8–256 printable non-space ASCII characters.')
    port = PORTS[profile]
    origin = _origin(environ.get('CREW_AI_ORIGIN') or f'http://127.0.0.1:{port}', port)
    state = state_root / ('crew-ai-' + profile)
    _private_state(state)
    # Values pinned after reading the profile's environment cannot accidentally
    # point to another account's database, shared cache, or different model.
    return port, {
        'CREW_AI_PROFILE': profile,
        'CREW_AI_DB': str(state / 'chat.db'),
        'CREW_AI_USER': user,
        'CREW_AI_PASSWORD': password,
        'CREW_AI_ORIGIN': origin,
        'CREW_AI_INFERENCE_LOCK': str(lock_path),
        'CREW_ENGINE': 'v2',
        'CREW_INFERENCE_PROVIDER': 'betelgeuse',
        'BETELGEUSE_URL': 'http://127.0.0.1:18080',
        'BETELGEUSE_MODEL_FILENAME': 'Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf',
        'CREW_ACTIVE_MODEL': 'qwen4:latest',
        # A separate, fixed, private CPU service. Never send memory notes to
        # the external inference provider, or to profile-specific overrides.
        'CREW_MEMORY_EMBED_URL': 'http://127.0.0.1:18181',
        'CREW_MEMORY_EMBED_MODEL': 'crew-minilm-l6-v2-5f1b8cd-v1',
        'HOME': str(state),
        'XDG_CACHE_HOME': str(state / '.cache'),
        'XDG_CONFIG_HOME': str(state / '.config'),
        'XDG_DATA_HOME': str(state / '.local/share'),
        'XDG_STATE_HOME': str(state / '.local/state'),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=tuple(PORTS))
    args = parser.parse_args()
    try:
        port, config = settings(args.profile, os.environ)
    except ValueError as error:
        parser.error(str(error))
    os.umask(0o077)
    os.environ.update(config)
    try:
        from engine_v2 import runtime
        if not runtime.available():
            raise ImportError('Engine V2 dependencies missing')
    except ImportError:
        parser.error('Engine V2 dependencies unavailable. Install requirements-engine-v2.txt in the release virtual environment.')
    import uvicorn
    uvicorn.run('app:app', host='127.0.0.1', port=port, workers=1, proxy_headers=False, access_log=False)


if __name__ == '__main__':
    main()
