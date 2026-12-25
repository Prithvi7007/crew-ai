"""Scoped conversation versions reject stale context before work or publication."""
import sqlite3
import unittest

from fastapi import HTTPException
import workspace_store
from task_state import assert_conversation_version, conversation_version


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE conversations(id TEXT PRIMARY KEY);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT,
                                  role TEXT,content TEXT);
            CREATE TABLE research_files(id TEXT PRIMARY KEY);
            INSERT INTO conversations VALUES ('chat'),('other');""")
        workspace_store.schema(self.db)
        self.other=workspace_store.create(self.db,'Other')['id']
        workspace_store.attach(self.db,'conversation','chat','personal')
        workspace_store.attach(self.db,'conversation','other',self.other)
        self.db.execute("INSERT INTO messages VALUES(1,'chat','user','First')")
        self.db.execute("INSERT INTO messages VALUES(2,'chat','assistant','Answer')")
        self.db.commit()

    def test_concurrent_turn_expected_version_conflict(self):
        expected=conversation_version(self.db,'personal','chat')
        self.assertEqual(expected,2)
        assert_conversation_version(self.db,'personal','chat',expected)
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Correction')")
        with self.assertRaises(HTTPException) as exc:
            assert_conversation_version(self.db,'personal','chat',expected)
        self.assertEqual(exc.exception.status_code,409)
        assert_conversation_version(self.db,'personal','chat',3)

    def test_other_project_never_read_and_other_chat_does_not_invalidate(self):
        self.db.execute("INSERT INTO messages VALUES(3,'other','user','Other project')")
        assert_conversation_version(self.db,'personal','chat',2)
        with self.assertRaises(HTTPException) as exc:
            conversation_version(self.db,'personal','other')
        self.assertEqual(exc.exception.status_code,404)

    def test_invalid_version_rejected_without_coercion(self):
        for invalid in (-1,True,'2',None):
            with self.subTest(invalid=invalid),self.assertRaises(HTTPException) as exc:
                assert_conversation_version(self.db,'personal','chat',invalid)
            self.assertEqual(exc.exception.status_code,422)
