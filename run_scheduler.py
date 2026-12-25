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
