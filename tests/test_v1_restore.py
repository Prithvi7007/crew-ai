"""Cold snapshots of two profile DB pairs, checksum and non-destructive upgrade."""
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from scripts.v1_migration_check import snapshot,verify,restore_check


class RestoreTests(unittest.TestCase):
    def test_two_profiles_restore_legacy_rows_and_refuse_tampering(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);sources={}
            for profile in ('primary','secondary'):
                pair={}
                for kind in ('chat','graph'):
                    p=root/f'{profile}-{kind}.sqlite'
                    with closing(sqlite3.connect(p)) as db,db:
                        db.execute('CREATE TABLE legacy(value TEXT)')
                        db.execute('INSERT INTO legacy VALUES(?)',(profile,))
                        if kind=='chat':
                            db.executescript('CREATE TABLE projects(id TEXT PRIMARY KEY);CREATE TABLE conversations(id TEXT PRIMARY KEY);CREATE TABLE research_files(id TEXT PRIMARY KEY);')
                    pair[kind]=p
                sources[profile]=pair
            target=root/'snapshot'
            snapshot(sources,target,revision='1'*40)
            self.assertEqual(len(verify(target)['files']),4)
            trial=root/'trial'
            report=restore_check(target,trial)
            self.assertEqual(report['profiles'],2)
            for profile in sources:
                with closing(sqlite3.connect(trial/f'{profile}-chat.sqlite')) as db:
                    self.assertEqual(db.execute('SELECT value FROM legacy').fetchone()[0],profile)
                    self.assertEqual(db.execute('SELECT count(*) FROM bai_schema_migrations').fetchone()[0],6)
                with closing(sqlite3.connect(sources[profile]['chat'])) as db:
                    self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='bai_schema_migrations'").fetchone())
            with (target/'primary-chat.sqlite').open('ab') as stream:stream.write(b'tampered')
            with self.assertRaises(ValueError):verify(target)
