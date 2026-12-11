"""Additive project ownership and preferences; preserve all v0.5 table shapes."""
import json
from copy import deepcopy
import time
from uuid import uuid4

from fastapi import HTTPException

DEFAULTS = {'model': '', 'context': 4096, 'output_tokens': 1024, 'think': False,
            'context_mode': 'strict', 'file_ids': [], 'plugins': ['files', 'web', 'python']}


def key(identifier):
    return identifier or 'personal'


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,name TEXT NOT NULL,instructions TEXT NOT NULL,
        settings TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)''')
    for table, column, parent in (('project_conversations','conversation_id','conversations'),
                                  ('project_files','file_id','research_files')):
        c.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
            {column} TEXT PRIMARY KEY REFERENCES {parent}(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE)''')
    c.execute('''CREATE TABLE IF NOT EXISTS analysis_runs (
        id TEXT PRIMARY KEY,request_key TEXT UNIQUE NOT NULL,fingerprint TEXT NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        request_json TEXT NOT NULL,plan_json TEXT NOT NULL,state TEXT NOT NULL,
        response TEXT NOT NULL DEFAULT '',evidence_json TEXT,metrics_json TEXT,error TEXT,
        conversation_id TEXT,parent_run_id TEXT,created REAL NOT NULL,updated REAL NOT NULL,
        submitted_revision TEXT,application_revision TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS analysis_events (
        run_id TEXT NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,seq))''')
    if not c.execute("SELECT 1 FROM projects WHERE id='personal'").fetchone():
        now = time.time()
        c.execute('INSERT OR IGNORE INTO projects VALUES (?,?,?,?,?,?)',
                  ('personal','Personal','',json.dumps(DEFAULTS),now,now))
        c.commit()


def project(c, identifier=None):
    row = c.execute('SELECT * FROM projects WHERE id=?',(key(identifier),)).fetchone()
    if row is None:
        raise HTTPException(404,'Project not found')
    return {**dict(row), 'settings': {**deepcopy(DEFAULTS), **json.loads(row['settings'])}}


def owns(c, kind, identifier, project_id=None):
    assert kind in ('conversation','file')
    table,column,parent = ('project_conversations','conversation_id','conversations') if kind=='conversation' else ('project_files','file_id','research_files')
    row = c.execute(f'SELECT p.id,m.project_id FROM {parent} p LEFT JOIN {table} m ON m.{column}=p.id WHERE p.id=?',(identifier,)).fetchone()
    if row is None or key(row['project_id']) != key(project_id):
        raise HTTPException(404,kind.capitalize()+' not found in this project')


def attach(c, kind, identifier, project_id=None):
    project(c, project_id)
    table,column = ('project_conversations','conversation_id') if kind=='conversation' else ('project_files','file_id')
    c.execute(f'INSERT OR IGNORE INTO {table} VALUES (?,?)',(identifier,key(project_id)))


def scope(kind, alias):
    assert kind in ('conversation','file') and alias in ('c','f')
    table,column = ('project_conversations','conversation_id') if kind=='conversation' else ('project_files','file_id')
    return f"COALESCE((SELECT project_id FROM {table} WHERE {column}={alias}.id),'personal')=?"


def conversation_busy(c, identifier):
    return any(json.loads(row[0]).get('conversation_id')==identifier for row in c.execute("SELECT request_json FROM analysis_runs WHERE state IN ('queued','running')"))


def file_busy(c, identifier):
    for row in c.execute("SELECT request_json FROM analysis_runs WHERE state IN ('queued','running')"):
        if identifier in json.loads(row[0]).get('file_ids',[]):
            return True
    return False


def create(c, name):
    identifier,now = str(uuid4()),time.time()
    c.execute('INSERT INTO projects VALUES (?,?,?,?,?,?)',
              (identifier,name,'',json.dumps(DEFAULTS),now,now))
    return project(c,identifier)
