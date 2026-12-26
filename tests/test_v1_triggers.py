"""Local, opt-in event notifications have durable deduplication and scope."""
import sqlite3
import unittest
from fastapi import HTTPException
from crew_core.contracts import Scope
import workspace_store
import research_store
import trigger_engine
from v1_migrations import migrate


class TriggerTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.row_factory=sqlite3.Row
        self.c.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.c.close)
        self.c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY);CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        research_store.schema(self.c);workspace_store.schema(self.c);migrate(self.c)
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='one',permission_version='review')

    def test_opt_in_replay_and_ack(self):
        with self.c:
            trigger_engine.emit(self.c,self.scope,'file_ready','file','v1')
            self.assertEqual(trigger_engine.inbox(self.c,self.scope),[])
            trigger_engine.register(self.c,self.scope,'file_ready',True)
            trigger_engine.emit(self.c,self.scope,'file_ready','file','v1')
            trigger_engine.emit(self.c,self.scope,'file_ready','file','v1')
        one,=trigger_engine.inbox(self.c,self.scope)
        self.assertFalse(one['acknowledged'])
        with self.c:
            trigger_engine.ack(self.c,self.scope,one['id'])
            trigger_engine.emit(self.c,self.scope,'file_ready','file','v1')
        self.assertTrue(trigger_engine.inbox(self.c,self.scope)[0]['acknowledged'])

    def test_scope_grant_change_and_disable(self):
        with self.c:
            trigger_engine.register(self.c,self.scope,'job_completed',True)
            changed=self.scope.model_copy(update={'permission_version':'changed'})
            trigger_engine.emit(self.c,changed,'job_completed','job','v1')
            trigger_engine.emit(self.c,self.scope,'job_completed','job','v1')
            trigger_engine.register(self.c,self.scope,'job_completed',False)
            trigger_engine.emit(self.c,self.scope,'job_completed','job2','v1')
        one,=trigger_engine.inbox(self.c,self.scope)
        other=self.scope.model_copy(update={'actor_id':'other'})
        self.assertEqual(trigger_engine.inbox(self.c,other),[])
        with self.assertRaises(HTTPException):trigger_engine.ack(self.c,other,one['id'])
        self.assertEqual(self.c.execute('SELECT count(*) FROM analysis_runs').fetchone()[0],0)

    def test_external_url_and_payload_never_in_inbox(self):
        with self.c:trigger_engine.register(self.c,self.scope,'file_ready',True)
        with self.assertRaises(ValueError):
            trigger_engine.emit(self.c,self.scope,'file_ready','http://secret.invalid?token=abc','v1')
        self.assertEqual(trigger_engine.inbox(self.c,self.scope),[])
