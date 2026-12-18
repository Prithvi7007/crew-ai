"""Package an immutable, clean Git revision with its version and file digests."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'output' / 'releases')
    args = parser.parse_args()
    if git('status', '--porcelain').strip():
        raise SystemExit('Commit or preserve pending changes before packaging a release.')
    revision = git('rev-parse', 'HEAD').decode().strip()
    version = git('show', f'{revision}:VERSION').decode().strip()
    files = git('ls-tree', '-r', '--name-only', '-z', revision).decode().split('\0')
    manifest = {'app': 'CREW AI', 'version': version, 'revision': revision, 'files': {}}
    for name in filter(None, files):
        if name == '.env' or name.startswith(('.venv/', 'data/', 'output/')) or 'mcp-connections' in Path(name).parts or name.endswith(('.db', '.sqlite', '.sqlite3')):
            raise SystemExit('Private runtime file tracked in Git: ' + name)
    args.output.mkdir(parents=True, exist_ok=True)
    dest = args.output / f'crew-ai-{version}-{revision[:12]}.zip'
    with ZipFile(dest, 'w', compression=ZIP_DEFLATED) as z:
        for name in sorted(filter(None, files)):
            data = git('show', f'{revision}:{name}')
            manifest['files'][name] = hashlib.sha256(data).hexdigest()
            z.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
        z.writestr(ZipInfo('release.json'), json.dumps(manifest, sort_keys=True, indent=2) + '\n', compress_type=ZIP_DEFLATED)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_suffix('.zip.sha256').write_text(f'{digest}  {dest.name}\n')
    print(json.dumps({'file': str(dest.resolve()), 'version': version, 'revision': revision, 'sha256': digest}))


if __name__ == '__main__':
    main()
