"""Reviewed opaque asset-reference acquisition from exact same-run provider receipts.

No arbitrary URLs, previously discovered grants, or model-supplied bytes are
authoritative. An asset requires a fresh scoped session, exact approved job,
terminal status, job result, and exact approved immutable asset metadata.
Unenrolled providers are not touched. Operator enrollment requires separate
live proof of the authenticated asset route and owner isolation.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit, urlunsplit

import agent_ledger
from crew_core.contracts import canonical_digest
from . import approval_store, provider_exports as shared, provider_text

ADAPTER = "session-job-result-asset-ref-v1"
ROLES = ("session", "submit", "status", "result", "asset")
KINDS = {"csv":"text/csv", "png":"image/png"}
SID = re.compile(r"s-[a-f0-9]{32}\Z")
JID = re.compile(r"j-[a-f0-9]{32}\Z")
AID = re.compile(r"ar-[a-f0-9]{32}\Z")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,119}\Z")
ACTIVE = {"queued","running","cancel_requested"}
TERMINAL = {"succeeded","failed","cancelled","timed_out","lost"}
MAX_ROWS = 1024
MAX_RECEIPTS = 8*1024*1024

def bindings(policy):
    if policy.get('adapter')==provider_text.ADAPTER:return (policy['export'],)
    return tuple(b for role in ROLES for b in (policy[role] if role=="submit" else [policy[role]]))

def validate_policy(p):
    if isinstance(p,dict) and p.get('adapter')==provider_text.ADAPTER:return provider_text.validate_policy(p)
    required={"adapter","scope","review_revision","endpoint","ownership_proof",*ROLES}
    if not isinstance(p,dict) or set(p)!=required or p["adapter"]!=ADAPTER:raise ValueError("Invalid asset contract")
    if not isinstance(p["scope"],dict) or set(p["scope"])!={"profile_id","project_id","actor_id"}:raise ValueError("Invalid scope")
    if not all(isinstance(v,str) and 0<len(v)<=256 for v in (*p["scope"].values(),p["review_revision"])):raise ValueError("Invalid scope")
    if not isinstance(p["endpoint"],str):raise ValueError("Invalid endpoint")
    u=urlsplit(p["endpoint"])
    if u.scheme!="https" or not u.hostname or u.netloc!=u.hostname or u.query or u.fragment or u.path!="/mcp" or not re.fullmatch(r"[a-z0-9.-]+",u.hostname):raise ValueError("Invalid HTTPS asset authority")
    proof=p["ownership_proof"]
    if not isinstance(proof,dict) or set(proof)!={"method","receipt_sha256","service_revision_sha256"} or proof["method"]!="authenticated_asset_ref_and_digest" or not all(isinstance(proof[k],str) and shared.DIGEST.fullmatch(proof[k]) for k in ("receipt_sha256","service_revision_sha256")):raise ValueError("Missing provider owner proof")
    if not isinstance(p["submit"],list) or not 1<=len(p["submit"])<=8:raise ValueError("Invalid submit bindings")
    all_b=bindings(p)
    if not all(shared._binding_valid(b) and b["risk"]=="approval_required" for b in all_b):raise ValueError("Exact approval required for each enrolled asset operation")
    if len({b["server_id"] for b in all_b})!=1 or len({b["tool_name"] for b in all_b})!=len(all_b):raise ValueError("Ambiguous asset bindings")
    return p

def load_contracts(path=None):
    name=path if path is not None else os.getenv("CREW_PROVIDER_ASSET_CONTRACTS")
    if not name:return ()
    p=Path(name)
    if not p.is_absolute():return ()
    try:
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or st.st_size>shared.MAX_CONFIG:return ()
            raw=f.read(shared.MAX_CONFIG+1)
        data=json.loads(raw,object_pairs_hook=shared._unique)
        if len(raw)>shared.MAX_CONFIG or not isinstance(data,dict) or set(data)!={"schema","contracts"} or data["schema"]!=1 or not isinstance(data["contracts"],list) or len(data["contracts"])>64:return ()
        policies=tuple(validate_policy(p) for p in data["contracts"])
        keys=[(tuple(sorted(p["scope"].items())),b["server_id"],b["tool_name"]) for p in policies for b in bindings(p)]
        return policies if len(keys)==len(set(keys)) else ()
    except (OSError,ValueError,TypeError,KeyError,RecursionError,UnicodeError):return ()

def current_contracts(scope,granted,policies=None):
    current=[shared.grant_key(g) for g in granted if g.grant.active and g.grant.project_id==scope.project_id]
    return tuple(p for p in (load_contracts() if policies is None else policies)
                 if p["scope"]==shared.scope_key(scope) and all(current.count(b)==1 for b in bindings(p)))

def marker(policy,binding):
    if policy.get('adapter')==provider_text.ADAPTER:return provider_text.marker(policy,binding)
    role=next((r for r in ROLES if binding in (policy[r] if r=="submit" else [policy[r]])),None)
    return {"adapter":ADAPTER,"policy_sha256":canonical_digest(policy),"role":role} if role else None

def review_for(policies,binding):
    matches=[(p,marker(p,binding)) for p in policies if binding in bindings(p)]
    return matches[0] if len(matches)==1 else (None,None)

def ident(pattern,value):
    return isinstance(value,str) and pattern.fullmatch(value) is not None

def metadata(d):
    from artifact_contract import MAX_BYTES
    if not isinstance(d,dict):return None
    keys=("artifact_ref","session_id","job_id","name","kind","format","size","sha256","validation")
    m={k:d.get(k) for k in keys}
    if not (ident(AID,m["artifact_ref"]) and ident(SID,m["session_id"]) and ident(JID,m["job_id"]) and
            isinstance(m["name"],str) and NAME.fullmatch(m["name"]) and isinstance(m["format"],str) and m["format"] in KINDS and
            m["name"].lower().endswith("."+m["format"]) and m["kind"]=="artifact" and
            type(m["size"]) is int and 0<m["size"]<=MAX_BYTES and ident(shared.DIGEST,m["sha256"]) and
            m["validation"]=="bytes_and_digest_verified"):return None
    return m

def job_identity(d):
    if not isinstance(d,dict) or not ident(JID,d.get("job_id")) or not ident(SID,d.get("session_id")) or type(d.get("generation")) is not int or d["generation"]<1:return None
    return (d["job_id"],d["session_id"],d["generation"])

@dataclass(frozen=True)
class Admission:
    policy:dict
    scope:dict
    run_id:str
    meta:dict
    parents:tuple
    @property
    def path(self):return "/assets/"+self.meta["artifact_ref"]
    def identity(self):
        return {"policy":self.policy,"scope":self.scope,"run_id":self.run_id,"meta":self.meta,
                "parents":[list(p) for p in self.parents]}
    @property
    def op(self):return "provider-asset-"+canonical_digest([self.scope,self.run_id,canonical_digest(self.policy),self.meta["artifact_ref"]])
    @property
    def claim_op(self):return self.op+"-admission"

def admit(conn,scope,run_id,policy):
    from v1_migrations import accepted_ref,ScopeDenied
    try:validate_policy(policy)
    except (ValueError,TypeError,KeyError,UnicodeError):return ()
    if policy["adapter"]!=ADAPTER or policy["scope"]!=shared.scope_key(scope):return ()
    try:accepted=accepted_ref(conn,scope,run_id)
    except ScopeDenied:return ()
    if not accepted or accepted.scope!=scope:return ()
    accepted_row=conn.execute("SELECT created_at FROM bai_turn_requests WHERE run_id=?",(run_id,)).fetchone()
    try:accepted_at=datetime.fromisoformat(accepted_row[0]).timestamp()
    except (TypeError,ValueError,IndexError,AttributeError,OverflowError):return ()
    names=[b["tool_name"] for b in bindings(policy)]
    params=(run_id,policy["asset"]["server_id"],*names)
    predicate="run_id=? AND state='completed' AND json_valid(result_json) AND json_extract(result_json,'$.kind')='mcp' AND json_extract(result_json,'$.server_id')=? AND json_extract(result_json,'$.tool_name') IN ("+",".join("?" for _ in names)+")"
    n,size=conn.execute("SELECT count(*),coalesce(sum(length(result_json)),0) FROM tool_operations WHERE "+predicate,params).fetchone()
    if n>MAX_ROWS or size>MAX_RECEIPTS:return ()
    sessions={};jobs={};statuses={};results={};assets={};blocked=set()
    def put(store,key,value):
        prior=store.get(key)
        if prior is not None and prior[0]!=value[0]:blocked.add(key)
        elif prior is None:store[key]=value
    for row in conn.execute("SELECT operation,state,payload_sha256,result_json,updated FROM tool_operations WHERE "+predicate+" ORDER BY created,operation",params):
        raw=shared._raw(row)
        if not raw:continue
        b=shared.raw_key(raw);m=marker(policy,b)
        if not m or raw.get("asset_review")!=m or not shared._proof(conn,scope,run_id,row,raw,None):continue
        a=approval_store.get(conn,run_id,scope.project_id,row["operation"])
        args=a["arguments"];d=shared.payload(raw.get("result"));parent=(row["operation"],canonical_digest(raw))
        if not isinstance(d,dict) or not isinstance(args,dict):continue
        role=m["role"]
        if role=="session":
            sid=d.get("session_id")
            created=d.get("created_at");key=args.get("request_key")
            # The provider returns the original creation timestamp on replay.
            # Do not adopt a historical session or a checkpoint from another
            # run. If the clocks cannot prove freshness, fail closed.
            if not (ident(SID,sid) and d.get("state")=="ready" and type(d.get("generation")) is int and d["generation"]==1 and isinstance(key,str) and 1<=len(key)<=160 and args.get("checkpoint_ref") is None and d.get("checkpoint_ref") is None and type(created) in (int,float) and accepted_at<=created<=row["updated"]+5):continue
            # A preceding or simultaneous approval for the same provider key
            # in another run cannot confer this run's custody. A later
            # replay cannot revoke the original historical attachment.
            if conn.execute("SELECT 1 FROM engine_v2_approvals WHERE run_id<>? AND server_id=? AND tool_name=? AND state IN ('in_flight','completed','unknown') AND json_extract(arguments,'$.request_key')=? AND created_at<=? LIMIT 1",(run_id,b['server_id'],b['tool_name'],key,a['created_at'])).fetchone():continue
            put(sessions,sid,((sid,d["generation"]),parent))
        elif role=="submit":
            j=job_identity(d)
            if j and j[1] in sessions and sessions[j[1]][0][1]==j[2] and args.get("session_id")==j[1] and args.get("expected_generation")==j[2] and isinstance(d.get("state"),str) and d["state"] in ACTIVE:
                put(jobs,j[0],((j,b["tool_name"]),parent))
        elif role=="status":
            j=job_identity(d)
            if not j or j[0] not in jobs or jobs[j[0]][0]!=(j,d.get("type")) or args.get("job_id")!=j[0] or not set(args)<={"job_id","wait_ms"}:continue
            state=d.get("state")
            if isinstance(state,str) and state in TERMINAL:
                put(statuses,j[0],((j,state),parent))
        elif role=="result":
            j=job_identity(d)
            if not j or j[0] not in statuses or statuses[j[0]][0]!=(j,"succeeded") or jobs[j[0]][0]!=(j,d.get("type")) or args!={"job_id":j[0]} or d.get("state")!="succeeded":continue
            outputs=d.get("outputs")
            if not isinstance(outputs,list) or len(outputs)>20:continue
            output_refs=[o.get("artifact_ref") for o in outputs if isinstance(o,dict)]
            if any(not ident(AID,r) for r in output_refs) or len(output_refs)!=len(outputs) or len(set(output_refs))!=len(outputs):blocked.add(j[0]);continue
            items={}
            for o in outputs:
                meta=metadata(o)
                if meta and meta["session_id"]==j[1] and meta["job_id"]==j[0]:items[meta["artifact_ref"]]=meta
            put(results,j[0],(items,parent))
        else:
            meta=metadata(d)
            if not meta:continue
            ar=meta["artifact_ref"];jid=meta["job_id"];sid=meta["session_id"]
            if jid not in results or args!={"artifact_ref":ar} or d.get("download_path")!="/assets/"+ar:continue
            if results[jid][0].get(ar)!=meta:blocked.add(ar);continue
            parents=(sessions[sid][1],jobs[jid][1],statuses[jid][1],results[jid][1],parent)
            put(assets,ar,(meta,parents))
    return tuple(Admission(policy,scope.model_dump(mode="json"),run_id,meta,parents)
                 for ar,(meta,parents) in assets.items() if not ({ar,meta["session_id"],meta["job_id"]}&blocked))

async def fetch_bytes(a,endpoint,token,*,target=None,client_factory=None):
    import httpx,mcp_direct
    from artifact_store import valid_bytes
    from artifact_contract import validate_provider_bytes
    if endpoint!=a.policy["endpoint"] or not token or not metadata(a.meta):raise ValueError("Unreviewed asset locator")
    pinned,host=await (target or mcp_direct.target)(endpoint)
    if host!=urlsplit(endpoint).hostname:raise ValueError("Unbound asset authority")
    url=urlunsplit(("https",urlsplit(pinned).netloc,a.path,"",""))
    raw=bytearray()
    async with (client_factory or httpx.AsyncClient)(timeout=30,trust_env=False,follow_redirects=False) as client:
        async with client.stream("GET",url,headers={"Host":host,"Authorization":"Bearer "+token,"Accept-Encoding":"identity"},extensions={"sni_hostname":host}) as r:
            if r.status_code!=200 or r.headers.get("content-encoding","identity").lower()!="identity" or r.headers.get("x-content-sha256")!=a.meta["sha256"]:raise ValueError("Asset unavailable or digest header mismatch")
            async for chunk in r.aiter_bytes():
                raw.extend(chunk)
                if len(raw)>a.meta["size"]:raise ValueError("Asset exceeds reviewed bytes")
    data=bytes(raw);secret=token.encode()
    if len(data)!=a.meta["size"] or hashlib.sha256(data).hexdigest()!=a.meta["sha256"] or secret in data or base64.b64encode(secret) in data or not await valid_bytes(a.meta["format"],data):raise ValueError("Asset byte validation failed")
    if a.meta["format"]=="png" and not await validate_provider_bytes("png",data,token):raise ValueError("Provider PNG validation failed")
    return {"name":a.meta["name"],"mime":KINDS[a.meta["format"]],"size":len(data),"sha256":a.meta["sha256"],"data":base64.b64encode(data).decode()}

def claim_receipt(a):return {"kind":"provider_asset_admission","admission":a.identity()}

def make_receipt(a,artifact):
    return {"kind":"provider_artifact",**a.policy["asset"],"risk":"read","admission":a.identity(),
            "result":{"status":"bytes_verified" if artifact else "unavailable","artifacts":[artifact or {"name":a.meta["name"],"mime":KINDS[a.meta["format"]],"unavailable":True}]}}

def record_admission(conn,a):
    prior=agent_ledger.claim(conn,a.run_id,a.claim_op,{"provider_asset_admission":a.identity()})
    if prior is None:agent_ledger.complete(conn,a.run_id,a.claim_op,claim_receipt(a));return True
    if prior!=claim_receipt(a):raise ValueError("Asset admission changed")
    return False

def record_acquisition(conn,a,artifact):
    prior=agent_ledger.claim(conn,a.run_id,a.op,{"provider_asset":a.identity()})
    if prior is None:agent_ledger.complete(conn,a.run_id,a.op,make_receipt(a,artifact))

def verify_parent(conn,scope,run,raw,operation):
    try:
        x=raw["admission"];p=validate_policy(x["policy"])
        if raw.get("kind")!="provider_artifact" or x["scope"]!=scope.model_dump(mode="json") or x["run_id"]!=run or shared.raw_key(raw)!={**p["asset"],"risk":"read"}:return False
        a=next((a for a in admit(conn,scope,run,p) if a.identity()==x and a.op==operation),None)
        if a is None:return False
        payload=raw["result"];items=payload["artifacts"]
        if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict):return False
        item=items[0]
        if item.get("name")!=a.meta["name"] or item.get("mime")!=KINDS[a.meta["format"]]:return False
        if payload.get("status")=="bytes_verified":
            if item.get("size")!=a.meta["size"] or item.get("sha256")!=a.meta["sha256"]:return False
        elif payload.get("status")!="unavailable" or item.get("unavailable") is not True:return False
        rows=[conn.execute("SELECT state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND operation=?",(run,op)).fetchone() for op in (a.claim_op,a.op)]
        claim,result=rows
        if not all(r and r["state"]=="completed" for r in rows):return False
        return (claim["payload_sha256"]==agent_ledger.payload_digest({"provider_asset_admission":a.identity()}) and json.loads(claim["result_json"])==claim_receipt(a) and result["payload_sha256"]==agent_ledger.payload_digest({"provider_asset":a.identity()}) and canonical_digest(json.loads(result["result_json"]))==canonical_digest(raw))
    except (KeyError,TypeError,ValueError,RecursionError,UnicodeError):return False

async def acquire_for_run(ports,validate_scope=None):
    import workspace_store
    from artifact_contract import MAX_BYTES
    if not load_contracts():return
    def current(c):
        scope=workspace_store.host_v1_scope(c,ports.project,ports.b["USERNAME"])
        return scope,current_contracts(scope,ports.view(c).tools)
    with closing(ports.b["db"]()) as c:
        scope,policies=current(c)
        admissions=tuple(a for p in policies if p["adapter"]==ADAPTER for a in admit(c,scope,ports.run_id,p))
    deadline=asyncio.get_running_loop().time()+120;acquired=0
    for a in admissions:
        with closing(ports.b["db"]()) as c:
            if c.execute("SELECT 1 FROM tool_operations WHERE run_id=? AND operation=? AND state='completed'",(ports.run_id,a.op)).fetchone():continue
        try:
            for binding in bindings(a.policy):await ports.manager.prepare_invoke(binding["server_id"],binding["tool_name"])
        except Exception:continue
        with closing(ports.b["db"]()) as c,c:
            c.execute("BEGIN IMMEDIATE");ports.assert_worker(c);scope,active=current(c)
            if a.policy not in active or a not in admit(c,scope,ports.run_id,a.policy):continue
            if validate_scope:validate_scope(c)
            if not record_admission(c,a):record_acquisition(c,a,None);continue
        try:
            if getattr(ports,"lease",None):ports.lease.park()
            remaining=deadline-asyncio.get_running_loop().time()
            if remaining<=0 or acquired+a.meta["size"]>2*MAX_BYTES:raise ValueError("Asset acquisition budget elapsed")
            async with asyncio.timeout(min(45,remaining)):artifact=await ports.manager.fetch_reviewed_asset(a)
            acquired+=artifact["size"]
        except Exception:artifact=None
        with closing(ports.b["db"]()) as c,c:
            c.execute("BEGIN IMMEDIATE");ports.assert_worker(c);scope,active=current(c)
            if a.policy not in active or a not in admit(c,scope,ports.run_id,a.policy):artifact=None
            if validate_scope:
                try:validate_scope(c)
                except Exception:artifact=None
            record_acquisition(c,a,artifact)
