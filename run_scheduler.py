"""Select work from the existing durable queue, with no new run authority.

Only isolated V2 conversations may share host I/O capacity. The existing
global inference lock still serializes model access across profiles.
"""
MAX_ACTIVE = 2
BACKGROUND_AGE_SECONDS = 60


def choose(c,active,now):
    if len(active)>=MAX_ACTIVE or any(item[0]!='v2' for item in active.values()):
        return None
    for row in c.execute('''SELECT id,project_id,COALESCE(json_extract(plan_json,'$.engine'),'v1') AS engine,
        json_extract(request_json,'$.conversation_id') AS conversation_id
        FROM analysis_runs WHERE state='queued' ORDER BY
        CASE WHEN substr(request_key,1,10)='scheduled:' AND created>? THEN 1 ELSE 0 END,
        created,id''',(now-BACKGROUND_AGE_SECONDS,)):
        if row['id'] in active:continue
        if row['conversation_id'] and any(
            (project,conversation)==(row['project_id'],row['conversation_id'])
            for _,project,conversation in active.values()):
            continue
        # Drain active V2 work rather than indefinitely bypassing older legacy work.
        if active and row['engine']!='v2':return None
        return row
    return None


class ClaimLost(RuntimeError):
    """An obsolete worker may not publish or dispatch."""


def bind_claim(c,run_id,token):
    if not c.execute("SELECT 1 FROM analysis_runs WHERE id=? AND state='running'",(run_id,)).fetchone():
        raise ClaimLost('Run is not claimed.')
    c.execute('INSERT INTO bai_run_claims VALUES (?,?) ON CONFLICT(run_id) DO UPDATE SET token=excluded.token',(run_id,token))


def assert_claim(c,run_id,token,*,settling=False):
    if token is None:return # compatibility only for runs predating canonical acceptance
    row=c.execute('''SELECT l.token,r.state FROM bai_run_claims l JOIN analysis_runs r ON r.id=l.run_id
        WHERE l.run_id=?''',(run_id,)).fetchone()
    if not row or row[0]!=token or (row[1]!='running' and not (
            settling and row[1] in ('completed','failed','cancelled','awaiting_approval','interrupted'))):
        raise ClaimLost('Worker claim is no longer current.')
