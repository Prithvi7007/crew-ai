"""Opt-in local notification inbox; never dispatches external or write tools."""
import re
import time
from fastapi import HTTPException
from crew_core.contracts import canonical_digest
import workspace_store

KINDS=('file_ready','job_completed')
IDENTIFIER=re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def identity(scope):
    return scope.profile_id,scope.project_id,scope.actor_id


def register(c,scope,kind,enabled):
    if kind not in KINDS or type(enabled) is not bool:
        raise HTTPException(422,'Unsupported subscription.')
    if enabled and kind=='file_ready' and 'files' not in workspace_store.project(c,scope.project_id)['settings']['plugins']:
        raise HTTPException(403,'File access is disabled.')
    c.execute('''INSERT INTO bai_subscriptions VALUES (?,?,?,?,?,?)
        ON CONFLICT(profile_id,project_id,actor_id,kind) DO UPDATE SET
        enabled=excluded.enabled,permission_version=excluded.permission_version''',
        (*identity(scope),kind,scope.permission_version,int(enabled)))


def subscriptions(c,scope):
    rows={r['kind']:r for r in c.execute('''SELECT kind,enabled,permission_version FROM bai_subscriptions
        WHERE profile_id=? AND project_id=? AND actor_id=?''',identity(scope))}
    return [{'kind':kind,'enabled':bool(rows.get(kind) and rows[kind]['enabled']),
        'paused':bool(rows.get(kind) and rows[kind]['enabled'] and rows[kind]['permission_version']!=scope.permission_version)}
        for kind in KINDS]


def emit(c,scope,kind,source_id,version):
    """Trusted server event only. Store an opaque dedupe key, no provider payload."""
    if kind not in KINDS or any(not isinstance(x,str) or not IDENTIFIER.fullmatch(x) for x in (source_id,version)):
        raise ValueError('Invalid local event identity.')
    if not any(s['kind']==kind and s['enabled'] and not s['paused'] for s in subscriptions(c,scope)):
        return
    if kind=='file_ready' and 'files' not in workspace_store.project(c,scope.project_id)['settings']['plugins']:
        return
    identifier=canonical_digest([*identity(scope),kind,source_id,version])
    c.execute('INSERT OR IGNORE INTO bai_inbox VALUES (?,?,?,?,?,?,0)',
        (identifier,*identity(scope),kind,time.time()))


def inbox(c,scope):
    return [{**dict(r),'acknowledged':bool(r['acknowledged'])} for r in c.execute('''SELECT id,kind,created,acknowledged
        FROM bai_inbox WHERE profile_id=? AND project_id=? AND actor_id=?
        ORDER BY acknowledged,created DESC,id LIMIT 50''',identity(scope))]


def ack(c,scope,identifier):
    if not c.execute('''UPDATE bai_inbox SET acknowledged=1 WHERE id=? AND profile_id=? AND project_id=? AND actor_id=?''',
        (identifier,*identity(scope))).rowcount:
        raise HTTPException(404,'Notification not found.')
