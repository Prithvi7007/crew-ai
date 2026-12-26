"""Reviewed typed Markdown handoff, without URLs or copied provider blobs.

The provider result is the byte store. The virtual attachment is reconstructed
only from the exact same-run read receipt and the archived operator policy.
No arbitrary JSON field, model text, or inferred file link becomes an artifact.
"""
from __future__ import annotations
import base64
from itertools import product
import re
from urllib.parse import urlsplit
from crew_core.contracts import canonical_digest
from . import provider_exports as shared

ADAPTER='document-markdown-receipt-v1'
KEY=re.compile(r'[A-Za-z0-9_.:-]{8,256}\Z')


def validate_policy(p):
    required={'adapter','scope','review_revision','endpoint','ownership_proof','export'}
    if not isinstance(p,dict) or set(p)!=required or p['adapter']!=ADAPTER:raise ValueError('Invalid typed text contract')
    if not isinstance(p['scope'],dict) or set(p['scope'])!={'profile_id','project_id','actor_id'} or not all(isinstance(v,str) and 0<len(v)<=256 for v in (*p['scope'].values(),p['review_revision'])):raise ValueError('Invalid scope')
    if not isinstance(p['endpoint'],str):raise ValueError('Invalid endpoint')
    u=urlsplit(p['endpoint'])
    if u.scheme!='https' or not u.hostname or u.netloc!=u.hostname or u.query or u.fragment or u.path!='/mcp' or not re.fullmatch(r'[a-z0-9.-]+',u.hostname):raise ValueError('Invalid HTTPS authority')
    proof=p['ownership_proof']
    if not isinstance(proof,dict) or set(proof)!={'method','receipt_sha256','service_revision_sha256'} or proof['method']!='typed_document_read_receipt' or not all(isinstance(proof[k],str) and shared.DIGEST.fullmatch(proof[k]) for k in ('receipt_sha256','service_revision_sha256')):raise ValueError('Missing typed receipt review')
    if not shared._binding_valid(p['export']) or p['export']['risk']!='read':raise ValueError('Reviewed read is required')
    return p


def marker(policy,binding):
    if binding!=policy['export']:return None
    return {'adapter':ADAPTER,'policy_sha256':canonical_digest(policy),'role':'text','policy':policy}


def verified_block(conn,scope,run_id,operation,raw):
    """Derive one exact returned Markdown attachment (not original source file)."""
    from v1_migrations import accepted_ref,ScopeDenied
    try:
        mark=raw.get('asset_review');policy=validate_policy(mark['policy'])
        if raw.get('kind')!='mcp' or mark!=marker(policy,shared.raw_key(raw)) or policy['scope']!=shared.scope_key(scope):return None
        accepted=accepted_ref(conn,scope,run_id)
        if not accepted or accepted.scope!=scope:return None
        d=shared.payload(raw.get('result'))
        if not isinstance(d,dict) or not isinstance(d.get('document_key'),str) or not KEY.fullmatch(d['document_key']) or not isinstance(d.get('markdown'),str):return None
        md=d['markdown'];data=md.encode('utf-8')
        if not md.strip() or '\x00' in md or not 0<len(data)<=shared.MAX_RECEIPT:return None
        row=conn.execute("SELECT state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND operation=?",(run_id,operation)).fetchone()
        if not row or row['state']!='completed' or canonical_digest(shared._raw(row))!=canonical_digest(raw):return None
        # The queried identity and exact arguments must match. Only the default
        # non-page-specific export is supported; never infer truncation/fullness.
        possible=[{'document_key':d['document_key'],**{k:None for k,include in zip(('max_size','page_no'),flags) if include}} for flags in product((False,True),repeat=2)]
        if sum(shared._proof(conn,scope,run_id,row,raw,args) for args in possible)!=1:return None
        return {'type':'resource','resource':{'uri':'file:///returned-markdown.md','mimeType':'text/markdown','blob':base64.b64encode(data).decode()}}
    except (KeyError,TypeError,ValueError,AttributeError,RecursionError,UnicodeError,ScopeDenied):return None
