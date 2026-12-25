"""Read-only SQLite snapshot verification and isolated upgrade rehearsal.

Operator must quiesce both profiles before capture. This tool does NOT stop,
start, activate, or overwrite any service or live database. SQLite data-version
checks detect concurrent commits during capture; they do not replace quiescence.
"""
import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

NAMES=tuple(f'{profile}-{kind}.sqlite' for profile in ('primary','secondary') for kind in ('chat','graph'))


def digest(path):
    h=sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def readonly(path):
    if path.is_symlink() or not path.is_file():raise ValueError('Expected regular SQLite file.')
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)


def integrity(db):
    if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
        raise ValueError('SQLite integrity check failed.')


def snapshot(sources,target,*,revision):
    if len(revision)!=40 or any(x not in '0123456789abcdef' for x in revision):
        raise ValueError('Pinned source revision required.')
    if set(sources)!= {'primary','secondary'} or any(set(pair)!= {'chat','graph'} for pair in sources.values()):
        raise ValueError('Both isolated profiles and database pairs required.')
    paths={f'{profile}-{kind}.sqlite':Path(path) for profile,pair in sources.items() for kind,path in pair.items()}
    if len({(p.stat().st_dev,p.stat().st_ino) for p in paths.values()})!=4:
        raise ValueError('Profiles must not share database files.')
    target=Path(target);target.mkdir(mode=0o700,exist_ok=False)
    records={}
    with ExitStack() as stack:
        source={name:stack.enter_context(closing(readonly(path))) for name,path in paths.items()}
        versions={name:db.execute('PRAGMA data_version').fetchone()[0] for name,db in source.items()}
        for name,db in source.items():
            dest=target/name
            fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
            with closing(sqlite3.connect(dest)) as copy:
                db.backup(copy);integrity(copy)
            records[name]={'bytes':dest.stat().st_size,'sha256':digest(dest)}
        if any(db.execute('PRAGMA data_version').fetchone()[0]!=versions[name] for name,db in source.items()):
            raise ValueError('Source changed during snapshot; no verified manifest was published.')
    (target/'manifest.json').write_text(json.dumps({'revision':revision,'files':records},sort_keys=True,indent=2))
    (target/'manifest.json').chmod(0o600)
    return verify(target)


def verify(target):
    target=Path(target)
    manifest_path=target/'manifest.json'
    if target.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():raise ValueError('Missing manifest.')
    manifest=json.loads(manifest_path.read_text())
    if set(manifest)!= {'revision','files'} or set(manifest['files'])!=set(NAMES):
        raise ValueError('Incomplete database pair manifest.')
    revision=manifest['revision']
    if not isinstance(revision,str) or len(revision)!=40 or any(x not in '0123456789abcdef' for x in revision):
        raise ValueError('Invalid revision.')
    for name,record in manifest['files'].items():
        path=target/name
        if path.is_symlink() or not path.is_file() or record!={'bytes':path.stat().st_size,'sha256':digest(path)}:
            raise ValueError('Snapshot digest mismatch.')
        with closing(readonly(path)) as db:integrity(db)
    return manifest


def row_digest(db,name):
    # SQLite copies preserve row order through additive migration; do not
    # expose actual row values or schema contents in the report.
    ident='"'+name.replace('"','""')+'"'
    h=sha256()
    for row in db.execute('SELECT * FROM '+ident):
        h.update(b'row')
        for value in row:
            if value is None:kind,raw=b'n',b''
            elif isinstance(value,bytes):kind,raw=b'b',value
            else:kind,raw=type(value).__name__.encode(),str(value).encode()
            h.update(kind+b':'+len(raw).to_bytes(8,'big')+raw)
    return h.hexdigest()


def restore_check(snapshot_dir,target):
    manifest=verify(snapshot_dir)
    target=Path(target);target.mkdir(mode=0o700,exist_ok=False)
    # All work occurs in a newly created disposable directory.
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from v1_migrations import migrate
    for name in NAMES:
        path=target/name
        shutil.copyfile(Path(snapshot_dir)/name,path);path.chmod(0o600)
        if digest(path)!=manifest['files'][name]['sha256']:raise ValueError('Copy mismatch.')
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('PRAGMA foreign_keys=ON')
            if name.endswith('-chat.sqlite'):
                tables={r[0]:r[1] for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='bai_schema_migrations'")}
                before={n:row_digest(db,n) for n in tables}
                migrate(db);migrate(db)
                after={r[0]:r[1] for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'")}
                if any(after.get(n)!=ddl or row_digest(db,n)!=before[n] for n,ddl in tables.items()):
                    raise ValueError('Existing rows or table schema changed during migration.')
                if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('Foreign key integrity failed.')
            integrity(db)
    return {'profiles':2,'database_files':4,'source_revision':manifest['revision'],'migration_rehearsal':'passed'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('--restore-trial',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(restore_check(args.snapshot,args.restore_trial),sort_keys=True))


if __name__=='__main__':main()
