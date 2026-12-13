"""Runs only inside the disposable container. All outputs remain untrusted data."""
import base64
import json
import os
from pathlib import Path
import resource
import stat
import subprocess
import sys

ARTIFACT_MAX = int(os.getenv('CREW_ARTIFACT_MAX_BYTES','1048576'))
if not 1048576 <= ARTIFACT_MAX <= 8388608:
    raise ValueError('Invalid artifact policy')

root = Path('/work')
request = json.load(sys.stdin)
inputs = root / 'input'
inputs.mkdir()
# Ordinary model-generated scripts can write directly to the output folder.
# Registered plugins receive the reserved argument file and retain their original
# directory-creation contract for backwards compatibility.
if not any(item['name'] == 'plugin-arguments.json' for item in request['files']):
    (root / 'output').mkdir()
for item in request['files']:
    (inputs / item['name']).write_bytes(base64.b64decode(item['data'], validate=True))
(root / 'main.py').write_text(request['code'])
os.chdir(root)
os.environ.update({'MPLBACKEND': 'Agg', 'MPLCONFIGDIR': '/work/.mpl', 'HOME': '/work'})


def limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (ARTIFACT_MAX, ARTIFACT_MAX))


with (root / '.stdout').open('wb') as out, (root / '.stderr').open('wb') as err:
    child = subprocess.run([sys.executable, '-I', '/work/main.py'], stdin=subprocess.DEVNULL,
                           stdout=out, stderr=err, preexec_fn=limits)
result = {'exit_code': child.returncode, 'timed_out': False,
          'stdout': (root / '.stdout').read_bytes()[:65536].decode('utf-8', errors='replace'),
          'stderr': (root / '.stderr').read_bytes()[:65536].decode('utf-8', errors='replace'),
          'truncated': any((root / n).stat().st_size > 65536 for n in ('.stdout', '.stderr')),
          'artifacts': []}
output = root / 'output'
used = 0
if output.is_dir() and not output.is_symlink():
    for entry in sorted(output.iterdir()):
        if len(result['artifacts']) >= 12:
            result['truncated'] = True
            break
        try:
            fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    continue
                if used + info.st_size > ARTIFACT_MAX:
                    result['truncated'] = True
                    continue
                data = f.read(ARTIFACT_MAX + 1)
            if len(data) != info.st_size:
                continue
            used += len(data)
            result['artifacts'].append({'name': entry.name[:200], 'size': len(data),
                                        'data': base64.b64encode(data).decode()})
        except OSError:
            continue
print(json.dumps(result, ensure_ascii=True))
