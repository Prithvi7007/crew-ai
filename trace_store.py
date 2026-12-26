"""Redacted run diagnostics derived from authoritative existing run events."""
import json
import math
from fastapi import HTTPException
from v1_migrations import accepted_ref,ScopeDenied


def measured(value,*,positive=False):
    if type(value) not in (int,float) or value<0 or value>1e18 or not math.isfinite(value) or (positive and value==0):
        return None
    return value


def safe_trace(c,scope,run_id):
    try:accepted=accepted_ref(c,scope,run_id)
    except ScopeDenied:raise HTTPException(404,'Run not available.') from None
    if accepted is None:raise HTTPException(404,'Canonical run not available.')
    row=c.execute('SELECT state,request_json,evidence_json,metrics_json,application_revision FROM analysis_runs WHERE id=? AND project_id=?',
        (run_id,scope.project_id)).fetchone()
    if not row:raise HTTPException(404,'Run not available.')
    request=json.loads(row['request_json']);evidence=json.loads(row['evidence_json'] or '{}')
    metrics=json.loads(row['metrics_json'] or '{}')
    discovery=evidence.get('capability_discovery') or {}
    calls=[]
    for record in c.execute("""SELECT payload FROM analysis_events WHERE run_id=?
        AND json_extract(payload,'$.type')='model_trace' ORDER BY seq DESC LIMIT 100""",(run_id,)):
        event=json.loads(record[0])
        calls.append({k:event.get(k) if type(event.get(k)) is bool else None for k in ('thinking','model_id_validated')} | {
            k:measured(event.get(k)) for k in ('generated_tokens','prompt_tokens','elapsed_s')})
    count=c.execute("SELECT count(*) FROM analysis_events WHERE run_id=? AND json_extract(payload,'$.type')='model_trace'",(run_id,)).fetchone()[0]
    return {'run_id':run_id,'state':row['state'],'revision':row['application_revision'],
        'requested_mode':'smart' if request.get('think') is True else 'standard',
        'run_tokens':measured(metrics.get('tokens'),positive=True),'wall_s':measured(metrics.get('wall_s')),
        'capability_counts':{k:measured(discovery.get(k)) for k in ('eligible_count','offered_count','hidden_count','schema_bytes')},
        'model_calls':list(reversed(calls)),'model_calls_observed':count,
        'model_calls_shown':len(calls),'coverage':'primary_generation_only'}
