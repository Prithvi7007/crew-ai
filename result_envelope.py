"""Typed, scope-bound view of the existing immutable tool operation ledger.

A provider's response text (even "success") cannot verify its effect. Until
an exact reviewed status/read-back mapping is implemented, acknowledgements,
unknown dispatches and returned data remain distinct from verified effects.
"""
from datetime import datetime,timezone
import json
from crew_core.contracts import (CapabilityRef,ObjectRef,ResultEnvelope,canonical_digest)


def normalize_result(scope,run_id,operation_id,receipt,ledger_state,observed_at):
    if receipt.get('kind')=='python':
        binding=receipt['binding']
        capability=CapabilityRef(connector_id='bai-local',tool_name=binding['name'],
            schema_digest=binding['schema_digest'],connection_revision='offline-python-v1',
            grant_revision=binding['permission_version'])
        result=receipt.get('result')
        status='unknown' if ledger_state!='completed' else ('acknowledged' if isinstance(result,dict)
            and type(result.get('exit_code')) is int and result['exit_code']==0
            and result.get('timed_out') is False else 'error')
        return ResultEnvelope(result_id=canonical_digest([scope.model_dump(mode='json'),run_id,operation_id]),
            run_id=run_id,operation_id=operation_id,capability=capability,
            raw_receipt=ObjectRef(object_id=operation_id,scope=scope,version=1,run_id=run_id),
            raw_hash=canonical_digest(receipt),observed_at=observed_at,status=status,
            freshness='current' if ledger_state=='completed' else 'unknown')
    capability=CapabilityRef(connector_id=receipt['server_id'],tool_name=receipt['tool_name'],
        schema_digest=receipt['schema_digest'],connection_revision=receipt['connector_revision'],
        grant_revision=receipt['grant_revision'])
    result=receipt.get('result')
    if ledger_state!='completed':
        status='unknown'
    elif receipt.get('kind')=='provider_artifact':
        # Local verified-byte acquisition, distinct from the provider's MCP result.
        status='read_returned' if isinstance(result,dict) and result.get('status')=='bytes_verified' else 'error'
    elif not isinstance(result,dict) or type(result.get('isError')) is not bool or not isinstance(result.get('content'),list):
        status='error'
    elif result['isError'] or result.get('error'):
        status='error'
    elif receipt['risk']=='read':
        status='read_returned'
    elif receipt['risk']=='approval_required':
        status='acknowledged'
    else:status='unknown'
    identifier=canonical_digest([scope.model_dump(mode='json'),run_id,operation_id])
    return ResultEnvelope(result_id=identifier,run_id=run_id,operation_id=operation_id,
        capability=capability,raw_receipt=ObjectRef(object_id=operation_id,scope=scope,version=1,run_id=run_id),
        raw_hash=canonical_digest(receipt),observed_at=observed_at,status=status,
        freshness='current' if ledger_state=='completed' else 'unknown')


def ledger_envelopes(conn,scope,run_id):
    """Only the accepted run's existing completed/failed receipts are admitted."""
    from v1_migrations import accepted_ref
    accepted=accepted_ref(conn,scope,run_id)
    if accepted is None:return ()
    records=[]
    for row in conn.execute("""SELECT operation,t.state,result_json,t.updated FROM tool_operations t
        JOIN analysis_runs r ON r.id=t.run_id WHERE t.run_id=? AND r.project_id=?
        AND result_json IS NOT NULL ORDER BY t.created,t.operation""",(run_id,scope.project_id)):
        raw=json.loads(row[2])
        if raw.get('kind') not in ('mcp','mcp_read_failure','python','provider_artifact'):continue
        if raw.get('kind')=='python' and not isinstance(raw.get('binding'),dict):continue
        records.append(normalize_result(accepted.scope,run_id,row[0],raw,row[1],
            datetime.fromtimestamp(row[3],timezone.utc)))
    return tuple(records)
