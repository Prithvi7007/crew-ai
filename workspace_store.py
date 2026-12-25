"""Additive project ownership and preferences; preserve all v0.5 table shapes."""
import json
import os
from copy import deepcopy
import time
from uuid import uuid4

from fastapi import HTTPException

DEFAULTS = {'model': '', 'context': 4096, 'output_tokens': 1024, 'think': False,
            'context_mode': 'strict', 'memory_mode': 'auto', 'file_ids': [], 'plugins': ['files', 'web', 'python']}


def initial_settings():
    # Old databases and API request fingerprints retain their recorded defaults.
    # New Engine V2 workspaces prefer bounded, summary-aware continuity.
    settings = deepcopy(DEFAULTS)
    settings['memory_mode'] = os.getenv('CREW_MEMORY_DEFAULT_MODE', 'auto')
    if os.getenv('CREW_ENGINE', 'v1') == 'v2':
        settings['context_mode'] = 'summary'
    return settings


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
                  ('personal','Personal','',json.dumps(initial_settings()),now,now))
        c.commit()


def project(c, identifier=None):
    row = c.execute('SELECT * FROM projects WHERE id=?',(key(identifier),)).fetchone()
    if row is None:
        raise HTTPException(404,'Project not found')
    return {**dict(row), 'settings': {**deepcopy(DEFAULTS), 'memory_mode':os.getenv('CREW_MEMORY_DEFAULT_MODE','auto'), **json.loads(row['settings'])}}



def resolve_v1_scope(c, project_id, *, profile_id, actor_id):
    """Resolve a canonical scope using server-owned identity and project reviews.

    This snapshot is not a permission grant or a live tool availability check.
    Dispatch must still use the existing connector/schema/review authorization.
    The caller owns any existing transaction; otherwise use a read snapshot.
    """
    from dataclasses import asdict
    from crew_core.contracts import Scope, canonical_digest
    from engine_v2.grant_store import list_grants

    own_snapshot = not c.in_transaction
    if own_snapshot:
        c.execute("BEGIN")
    try:
        selected = project(c, project_id)
        version = canonical_digest({
            "plugins": sorted(set(selected["settings"]["plugins"])),
            "reviews": [asdict(record) for record in list_grants(c, selected["id"])],
        })
        return Scope(profile_id=profile_id, actor_id=actor_id,
                     project_id=selected["id"], permission_version=version)
    finally:
        if own_snapshot:
            c.rollback()


def host_v1_scope(c, project_id, username):
    """Only call after authentication or from the trusted host worker."""
    from crew_core.contracts import canonical_digest
    return resolve_v1_scope(c, project_id,
        profile_id=os.environ.get("CREW_AI_PROFILE", "primary"),
        actor_id=canonical_digest({"actor": username}))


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
    return any(json.loads(row[0]).get('conversation_id')==identifier for row in c.execute("SELECT request_json FROM analysis_runs WHERE state IN ('queued','running','awaiting_approval')"))


def file_busy(c, identifier):
    for row in c.execute("SELECT request_json FROM analysis_runs WHERE state IN ('queued','running','awaiting_approval')"):
        if identifier in json.loads(row[0]).get('file_ids',[]):
            return True
    return False


def create(c, name):
    identifier,now = str(uuid4()),time.time()
    c.execute('INSERT INTO projects VALUES (?,?,?,?,?,?)',
              (identifier,name,'',json.dumps(initial_settings()),now,now))
    return project(c,identifier)


def history(c, conversation_id, req, instructions):
    """Preflight content bytes, then load only the selected history, never an unbounded transcript."""
    from context_window import choose_history
    cid=conversation_id or ''
    total,size=c.execute('SELECT count(*),COALESCE(sum(length(CAST(content AS BLOB))),0) FROM messages WHERE conversation_id=?',(cid,)).fetchone()
    resource_bytes=int(os.getenv('CREW_HISTORY_BYTES',32*1024*1024))
    budget=(req.context-req.output_tokens)*3-len(req.content.encode())-len(instructions.encode())
    if budget<0:raise ValueError('Message and instructions exceed input budget')
    if req.context_mode=='strict':
        if size>budget:raise ValueError('Conversation exceeds input budget. Increase context or choose recent complete turns.')
        if size+total*64>resource_bytes:raise ValueError('History exceeds server memory resources. Choose recent complete turns or start a new chat.')
        messages=[dict(r) for r in c.execute('SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id',(cid,))]
    else:
        selected=[];used=0;pending=None
        # Metadata cursor streams backwards; content is fetched only after a complete pair fits.
        for row in c.execute('SELECT id,role,length(CAST(content AS BLOB)) AS bytes FROM messages WHERE conversation_id=? ORDER BY id DESC',(cid,)):
            if row['role']=='assistant':pending=row
            elif row['role']=='user' and pending is not None:
                amount=row['bytes']+pending['bytes']
                if used+amount>budget:break
                if used+amount+(len(selected)+2)*64>resource_bytes:
                    raise ValueError('Selected history exceeds server memory resources. Lower context or start a new chat.')
                used+=amount;selected.extend([row['id'],pending['id']]);pending=None
            else:pending=None
        records=[]
        for offset in range(0,len(selected),500):
            ids=selected[offset:offset+500]
            records.extend(c.execute('SELECT id,role,content FROM messages WHERE id IN ('+','.join('?' for _ in ids)+')',ids))
        messages=[{'role':r['role'],'content':r['content']} for r in sorted(records,key=lambda r:r['id'])]
    retained,allocation=choose_history(messages,req.content,req.context,req.output_tokens,instructions,req.context_mode)
    return retained,total-len(retained)
