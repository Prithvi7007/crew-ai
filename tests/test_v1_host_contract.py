"""Portable contract behavior through two separately instantiated host stores."""
import sqlite3
import unittest
from datetime import datetime,timezone
from crew_core.contracts import RunEvent,Scope,TurnRequest
from crew_run_events import SqliteRunEvents
from v1_migrations import migrate,ScopeDenied


class HostContract(unittest.TestCase):
    def test_two_independent_stores_use_same_port(self):
        stores=[]
        for profile in ('primary','synthetic-dsd'):
            conn=sqlite3.connect(':memory:');self.addCleanup(conn.close)
            conn.executescript('CREATE TABLE projects(id TEXT PRIMARY KEY);INSERT INTO projects VALUES("personal");CREATE TABLE conversations(id TEXT PRIMARY KEY);CREATE TABLE research_files(id TEXT PRIMARY KEY);')
            migrate(conn)
            scope=Scope(profile_id=profile,project_id='personal',actor_id='fixture',permission_version='review')
            store=SqliteRunEvents(conn)
            run=store.accept(scope,TurnRequest(client_request_id='one',mode='standard',user_text='Synthetic'),'run')
            store.publish(scope,RunEvent(event_id='accepted',run_id=run.run_id,type='run.accepted',stage='accepted',
                event_time=datetime.now(timezone.utc),correlation_id=run.run_id))
            self.assertEqual(store.replay(scope,'run')[0].seq,1)
            stores.append((store,scope))
        for i in range(2):
            with self.assertRaises(ScopeDenied):stores[i][0].replay(stores[1-i][1],'run')
