"""Durable same-origin artifact references to immutable, verified MCP bytes.

Materialize standard MCP embedded resources and offline Python outputs.
A provider link is unavailable until a reviewed resolver supplies bytes; never
fetch an arbitrary URL. Immutable operation receipts are the byte store,
avoiding a duplicate potentially large blob on the application host.
"""
import base64
from datetime import datetime,timezone
from hashlib import sha256
import json
from pathlib import PurePosixPath
from urllib.parse import urlsplit,unquote

from fastapi import HTTPException
from crew_core.contracts import Artifact,ObjectRef,canonical_digest
from artifact_contract import MAX_BYTES,validate_bytes
from v1_migrations import accepted_ref
import result_envelope

MIME={
    'text/plain':'txt','text/csv':'csv','text/markdown':'md','application/json':'json',
    'application/pdf':'pdf','image/png':'png',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document':'docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet':'xlsx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation':'pptx',
}


def candidate(block,index):
    if not isinstance(block,dict):return None
    if block.get('type')=='resource' and isinstance(block.get('resource'),dict):
        resource=block['resource']
        if 'blob' in resource:encoded=resource['blob']
        elif isinstance(resource.get('text'),str):
            text=resource['text']
            encoded=None
            if len(text)<=MAX_BYTES:
                data=text.encode()
                if len(data)<=MAX_BYTES:encoded=base64.b64encode(data).decode()
        else:return None
        try:name=unquote(urlsplit(resource.get('uri','')).path.rsplit('/',1)[-1])
        except (TypeError,ValueError,AttributeError):name=''
        return name,resource.get('mimeType'),encoded,False
    if block.get('type')=='resource_link':
        return block.get('name'),block.get('mimeType'),None,True
    if block.get('type')=='image':
        mime=block.get('mimeType')
        return f"image-{index+1}."+(MIME.get(mime,'bin') if isinstance(mime,str) else 'bin'),mime,block.get('data'),False
    return None


def blocks(raw):
    result=raw.get('result')
    if not isinstance(result,dict):return []
    value=result.get('artifacts') if raw.get('kind') in ('python','provider_artifact') else result.get('content')
    return value if isinstance(value,list) else []


def reviewed_blocks(conn,scope,run_id,op,raw):
    content=blocks(raw)
    mark=raw.get('asset_review')
    if raw.get('kind')=='mcp' and isinstance(mark,dict):
        from engine_v2 import provider_text
        if mark.get('adapter')==provider_text.ADAPTER:
            derived=provider_text.verified_block(conn,scope,run_id,op,raw)
            if derived:return [*content,derived]
    return content


def receipt_candidate(raw,block,index):
    if raw.get('kind')=='provider_artifact':
        if not isinstance(block,dict):return None
        return block.get('name'),block.get('mime'),block.get('data'),block.get('unavailable') is True
    if raw.get('kind')!='python':return candidate(block,index)
    if not isinstance(block,dict):return None
    name=block.get('name')
    suffix=PurePosixPath(name).suffix.lower() if isinstance(name,str) else ''
    mime=next((m for m,k in MIME.items() if '.'+k==suffix),'application/octet-stream')
    return name,mime,block.get('data'),False


def valid_name(name):
    return isinstance(name,str) and 0<len(name)<=200 and name not in ('.','..') and not any(
        ch in "/\\:" or ord(ch)<32 or ord(ch)==127 for ch in name)


def decode(encoded):
    if not isinstance(encoded,str) or not 0<len(encoded)<=((MAX_BYTES+2)//3)*4:
        raise ValueError('Invalid artifact size')
    raw=base64.b64decode(encoded,validate=True)
    if not 0<len(raw)<=MAX_BYTES:raise ValueError('Invalid artifact size')
    return raw


async def valid_bytes(kind,raw):
    if kind=='binary':return True # opaque offline-runner bytes; never opened inline
    if kind in ('pdf','png','docx','xlsx','pptx'):return await validate_bytes(kind,raw)
    try:
        text=raw.decode('utf-8-sig')
        if '\x00' in text or not text.strip():return False
        if kind=='json':json.loads(text)
        return True
    except (UnicodeError,ValueError,RecursionError):return False


def rows(conn,scope,run_id):
    return conn.execute("""SELECT t.operation,t.result_json,t.updated FROM tool_operations t
        JOIN analysis_runs r ON r.id=t.run_id WHERE t.run_id=? AND r.project_id=?
        AND t.state='completed' AND t.result_json IS NOT NULL ORDER BY t.created,t.operation""",
        (run_id,scope.project_id)).fetchall()


async def prepare(conn,scope,run_id):
    accepted=accepted_ref(conn,scope,run_id)
    if not accepted:return []
    scope=accepted.scope
    prepared=[];total=0
    for op,serialized,when in rows(conn,scope,run_id):
        raw=json.loads(serialized)
        if raw.get('kind') not in ('mcp','python','provider_artifact'):continue
        if raw.get('kind')=='provider_artifact':
            from engine_v2.provider_exports import verify_parent
            if not verify_parent(conn,scope,run_id,raw,op):continue
        if raw.get('kind')=='python' and not isinstance(raw.get('binding'),dict):continue
        observed=datetime.fromtimestamp(when,timezone.utc)
        envelope=result_envelope.normalize_result(scope,run_id,op,raw,'completed',observed)
        if envelope.status not in ('read_returned','acknowledged') and not (raw.get('kind')=='provider_artifact' and raw.get('result',{}).get('status')=='unavailable'):continue
        for index,block in enumerate(reviewed_blocks(conn,scope,run_id,op,raw)):
            item=receipt_candidate(raw,block,index)
            if item is None:continue
            name,mime,encoded,link=item
            identifier=canonical_digest([scope.model_dump(mode='json'),run_id,op,index])
            # Idempotent replay, including unavailable or quarantined outputs.
            existing=conn.execute("SELECT artifact_json,raw_hash FROM bai_artifacts WHERE artifact_id=?",(identifier,)).fetchone()
            if existing:
                if existing[1]!=envelope.raw_hash:raise ValueError('Artifact receipt changed.')
                prepared.append((Artifact.model_validate_json(existing[0]),(run_id,op,index,envelope.raw_hash)));continue
            kind=MIME.get(mime) if isinstance(mime,str) else None
            if raw.get('kind')=='python' and mime=='application/octet-stream':kind='binary'
            reason=None;data=None
            if not valid_name(name):name=f"file-{index+1}";reason='Invalid filename.'
            elif link:reason='Reviewed provider export unavailable.' if raw.get('kind')=='provider_artifact' else 'Provider returned a resource link without verified bytes.'
            elif not kind or (kind!='binary' and PurePosixPath(name).suffix.lower()!=('.'+kind)):reason='Unsupported or mismatched media type.'
            else:
                try:
                    data=decode(encoded);total+=len(data)
                    if raw.get('kind') in ('python','provider_artifact') and (block.get('sha256')!=sha256(data).hexdigest() or
                            type(block.get('size')) is not int or block['size']!=len(data)):
                        reason='Output receipt byte identity mismatch.'
                    elif total>MAX_BYTES*2 or not await valid_bytes(kind,data):
                        reason='Artifact validation or run byte budget failed.'
                except (ValueError,TypeError,OSError):reason='Invalid artifact bytes.'
            lifecycle=('unavailable' if link else 'quarantined') if reason else 'ready'
            if reason:data=None
            art=Artifact(artifact_id=identifier,scope=scope,logical_file_id=identifier,version=1,
                filename=name,media_type=mime if kind else None,
                byte_size=len(data) if data is not None else None,
                sha256=sha256(data).hexdigest() if data is not None else None,
                store_key=identifier if data is not None else None,
                source_result=ObjectRef(object_id=envelope.result_id,scope=scope,version=1,run_id=run_id),
                origin='python' if raw.get('kind')=='python' else 'mcp',created_at=observed,verified_at=datetime.now(timezone.utc) if data is not None else None,
                lifecycle=lifecycle,availability_reason=reason)
            prepared.append((art,(run_id,op,index,envelope.raw_hash)))
    return prepared


def commit(conn,prepared):
    for artifact,(run,op,index,raw_hash) in prepared:
        row=conn.execute("SELECT result_json FROM tool_operations WHERE run_id=? AND operation=? AND state='completed'",(run,op)).fetchone()
        if not row or canonical_digest(json.loads(row[0]))!=raw_hash:raise ValueError('Artifact receipt changed before publication.')
        raw=json.loads(row[0])
        if raw.get('kind')=='provider_artifact':
            from engine_v2.provider_exports import verify_parent
            if not verify_parent(conn,artifact.scope,run,raw,op):raise ValueError('Provider export source proof changed before publication.')
        if index>=len(reviewed_blocks(conn,artifact.scope,run,op,raw)):raise ValueError('Typed artifact source proof changed before publication.')
        conn.execute("""INSERT OR IGNORE INTO bai_artifacts VALUES (?,?,?,?,?,?,?,?,?)""",
            (artifact.artifact_id,run,op,index,artifact.scope.profile_id,artifact.scope.project_id,
             artifact.scope.actor_id,raw_hash,artifact.model_dump_json()))
        # Replays cannot overwrite the original manifest.
        stored=conn.execute("SELECT raw_hash,artifact_json FROM bai_artifacts WHERE artifact_id=?",(artifact.artifact_id,)).fetchone()
        if not stored or stored[0]!=raw_hash:raise ValueError('Artifact identity conflict.')
        if Artifact.model_validate_json(stored[1]).sha256!=artifact.sha256:raise ValueError('Artifact byte identity conflict.')


def get(conn,scope,identifier):
    row=conn.execute("""SELECT a.* FROM bai_artifacts a JOIN analysis_runs r ON r.id=a.run_id
        WHERE a.artifact_id=? AND a.profile_id=? AND a.project_id=? AND a.actor_id=? AND r.project_id=?""",
        (identifier,scope.profile_id,scope.project_id,scope.actor_id,scope.project_id)).fetchone()
    if not row:raise HTTPException(404,'Artifact unavailable.')
    return row,Artifact.model_validate_json(row['artifact_json'])


def open_ready(conn,scope,identifier):
    row,artifact=get(conn,scope,identifier)
    if artifact.lifecycle!='ready':raise HTTPException(404,'Verified file bytes unavailable.')
    receipt=conn.execute("SELECT result_json FROM tool_operations WHERE run_id=? AND operation=? AND state='completed'",
                         (row['run_id'],row['operation_id'])).fetchone()
    try:
        raw=json.loads(receipt[0])
        if canonical_digest(raw)!=row['raw_hash']:raise ValueError()
        if raw.get('kind')=='provider_artifact':
            from engine_v2.provider_exports import verify_parent
            if not verify_parent(conn,artifact.scope,row['run_id'],raw,row['operation_id']):raise ValueError()
        item=receipt_candidate(raw,reviewed_blocks(conn,artifact.scope,row['run_id'],row['operation_id'],raw)[row['block_index']],row['block_index'])
        data=decode(item[2])
        if len(data)!=artifact.byte_size or sha256(data).hexdigest()!=artifact.sha256:raise ValueError()
    except (ValueError,TypeError,KeyError,IndexError):
        raise HTTPException(404,'Verified file bytes unavailable.') from None
    return artifact,data


def public(artifact):
    return {k:getattr(artifact,k) for k in ('artifact_id','filename','media_type','byte_size','sha256','lifecycle','availability_reason','origin','version')}
