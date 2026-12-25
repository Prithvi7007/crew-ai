"""Startup migration must run before workers or request handlers can use v1 tables."""
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v1_migrations import MigrationError, install


class StartupMigrationTests(unittest.TestCase):
    def test_startup_migrates_once_before_worker_and_preserves_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"chat.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE legacy(id INTEGER PRIMARY KEY,value TEXT)")
                db.execute("INSERT INTO legacy VALUES(1,'synthetic')")
            application=FastAPI()
            install(application, lambda: sqlite3.connect(path))
            previous=application.router.lifespan_context
            worker_starts=[]
            @asynccontextmanager
            async def worker_lifespan(app):
                async with previous(app):
                    with closing(sqlite3.connect(path)) as db:
                        worker_starts.append(db.execute("SELECT count(*) FROM bai_schema_migrations").fetchone()[0])
                    yield
            application.router.lifespan_context=worker_lifespan
            for _ in range(2):
                with TestClient(application):
                    with closing(sqlite3.connect(path)) as db:
                        self.assertEqual(db.execute("SELECT value FROM legacy").fetchone()[0],"synthetic")
            self.assertEqual(worker_starts,[3,3])

    def test_startup_fails_closed_on_migration_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"chat.db"
            application=FastAPI()
            install(application,lambda: sqlite3.connect(path))
            with TestClient(application):
                pass
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE bai_schema_migrations SET checksum='tampered'")
            with self.assertRaises(MigrationError):
                with TestClient(application):
                    pass

if __name__=="__main__":
    unittest.main()
