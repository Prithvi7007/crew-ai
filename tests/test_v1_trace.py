"""Trace summaries never expose prompt text, arguments, responses or secrets."""
import json
import sqlite3
import unittest
from fastapi import HTTPException
from crew_core.contracts import Scope,TurnRequest
from v1_migrations import migrate,accept_turn
from trace_store import safe_trace


class TraceTests(unittest.TestCase):
    def test_scope_and_redaction(self):
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        c.executescript('''CREATE TABLE projects(id TEXT PRIMARY KEY);INSERT INTO projects VALUES('personal');
            CREATE TABLE conversations(id TEXT PRIMARY KEY);CREATE TABLE research_files(id TEXT PRIMARY KEY);
            CREATE TABLE analysis_runs(id TEXT PRIMARY KEY,project_id TEXT,state TEXT,request_json TEXT,
                evidence_json TEXT,metrics_json TEXT,application_revision TEXT);
            CREATE TABLE analysis_events(run_id TEXT,seq INTEGER,payload TEXT);''')
        migrate(c)
        scope=Scope(profile_id='primary',project_id='personal',actor_id='one',permission_version='review')
        accept_turn(c,scope,TurnRequest(client_request_id='one',mode='smart',user_text='private secret'),existing_run_id='run')
        c.execute('INSERT INTO analysis_runs VALUES (?,?,?,?,?,?,?)',('run','personal','completed',
            json.dumps({'think':True,'content':'private secret'}),json.dumps({'sources':[{'text':'private secret'}],
            'capability_discovery':{'eligible_count':184,'offered_count':6,'schema_bytes':4000}}),
            json.dumps({'tokens':0,'wall_s':3.5}),'rev'))
        c.execute('INSERT INTO analysis_events VALUES (?,?,?)',('run',1,json.dumps({'type':'model_trace',
            'model_id_validated':True,'thinking':True,'generated_tokens':0,'prompt_tokens':12,'secret':'private secret'})))
        trace=safe_trace(c,scope,'run')
        self.assertNotIn('private secret',json.dumps(trace))
        self.assertEqual(trace['model_calls'][0]['generated_tokens'],0)
        self.assertEqual(trace['requested_mode'],'smart')
        self.assertIsNone(trace['run_tokens']) # historical metric lacks observed-zero provenance
        with self.assertRaises(HTTPException):safe_trace(c,scope.model_copy(update={'actor_id':'other'}),'run')
