"""Durable tool dispatch receipts. Unknown outcomes are never automatically replayed."""
import hashlib
import json
import time
from fastapi import HTTPException

class UnknownToolOutcome(RuntimeError):pass


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS tool_operations (
        run_id TEXT NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
        operation TEXT NOT NULL,payload_sha256 TEXT NOT NULL,state TEXT NOT NULL,result_json TEXT,
        created REAL NOT NULL,updated REAL NOT NULL,PRIMARY KEY(run_id,operation))''')
    c.execute('''CREATE TABLE IF NOT EXISTS run_commits (
        run_id TEXT PRIMARY KEY REFERENCES analysis_runs(id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,metrics_json TEXT NOT NULL)''')


def claim(c,run_id,operation,payload):
    digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()
    row=c.execute('SELECT * FROM tool_operations WHERE run_id=? AND operation=?',(run_id,operation)).fetchone()
    if row:
        if row['payload_sha256']!=digest:raise UnknownToolOutcome('Recorded tool inputs differ; start a new run explicitly.')
        if row['state']!='completed':raise UnknownToolOutcome('A tool dispatch has no acknowledged result. Inspect it before starting a new run; resume will not repeat it.')
        return json.loads(row['result_json'])
    now=time.time()
    c.execute("INSERT INTO tool_operations VALUES (?,?,?,'started',NULL,?,?)",(run_id,operation,digest,now,now))
    return None


def complete(c,run_id,operation,result):
    assert c.execute("UPDATE tool_operations SET state='completed',result_json=?,updated=? WHERE run_id=? AND operation=? AND state='started'",
                     (json.dumps(result,ensure_ascii=False,allow_nan=False),time.time(),run_id,operation)).rowcount==1


def unknown(c,run_id):
    return c.execute("SELECT 1 FROM tool_operations WHERE run_id=? AND state!='completed'",(run_id,)).fetchone() is not None
