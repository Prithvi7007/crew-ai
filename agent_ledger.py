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


def payload_digest(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def prior_read(c,run_id,payload):
    # Lookup for a *new* model operation with identical arguments and grant
    # binding. The caller must independently authorize access as a read.
    row=c.execute("SELECT operation,result_json FROM tool_operations WHERE run_id=? AND payload_sha256=? "
                  "AND state IN ('completed','read_failed') ORDER BY created DESC LIMIT 1",
                  (run_id,payload_digest(payload))).fetchone()
    if not row or not row['result_json']:return None
    receipt=json.loads(row['result_json'])
    return {**receipt,'source_operation_id':row['operation']} if receipt.get('kind') in ('mcp','mcp_read_failure') and receipt.get('risk')=='read' else None


def prior_search(c,run_id,payload):
    """Reuse only an identical authorized builtin search in this run.

    No cross-run cache can make yesterday's search appear to be current.
    Failed or empty receipts are reused rather than re-triggering a blocked
    provider with identical arguments; a distinct research query is allowed.
    """
    if payload.get('builtin')!='search_web':return None
    row=c.execute("SELECT result_json FROM tool_operations WHERE run_id=? AND payload_sha256=? "
                  "AND state='completed' ORDER BY created DESC LIMIT 1",
                  (run_id,payload_digest(payload))).fetchone()
    if not row or not row['result_json']:return None
    receipt=json.loads(row['result_json'])
    return receipt if receipt.get('kind')=='search' else None


def claim(c,run_id,operation,payload):
    digest=payload_digest(payload)
    row=c.execute('SELECT * FROM tool_operations WHERE run_id=? AND operation=?',(run_id,operation)).fetchone()
    if row:
        if row['payload_sha256']!=digest:raise UnknownToolOutcome('Recorded tool inputs differ; start a new run explicitly.')
        if row['state'] not in ('completed','read_failed'):raise UnknownToolOutcome('A tool dispatch has no acknowledged result. Inspect it before starting a new run; resume will not repeat it.')
        return json.loads(row['result_json'])
    now=time.time()
    c.execute("INSERT INTO tool_operations VALUES (?,?,?,'started',NULL,?,?)",(run_id,operation,digest,now,now))
    return None


def complete(c,run_id,operation,result):
    assert c.execute("UPDATE tool_operations SET state='completed',result_json=?,updated=? WHERE run_id=? AND operation=? AND state='started'",
                     (json.dumps(result,ensure_ascii=False,allow_nan=False),time.time(),run_id,operation)).rowcount==1


def fail_read(c,run_id,operation,diagnostic):
    """Persist a local terminal failure, NOT a provider acknowledgement.

    Only the dispatcher that just authorized a reviewed read may call this.
    A checkpoint may replay the diagnostic, never the underlying invocation.
    """
    if (diagnostic['kind']!='mcp_read_failure' or diagnostic['risk']!='read'
            or diagnostic['result']['acknowledged'] is not False):
        raise ValueError('Only an unacknowledged reviewed read may be recorded as a terminal read failure.')
    changed=c.execute("UPDATE tool_operations SET state='read_failed',result_json=?,updated=? WHERE run_id=? AND operation=? AND state='started'",
                      (json.dumps(diagnostic,ensure_ascii=False,allow_nan=False),time.time(),run_id,operation))
    if changed.rowcount!=1:raise UnknownToolOutcome('Read failure has no in-flight claim; inspect this run.')


def unknown(c,run_id):
    return c.execute("SELECT 1 FROM tool_operations WHERE run_id=? AND state NOT IN ('completed','read_failed')",(run_id,)).fetchone() is not None
