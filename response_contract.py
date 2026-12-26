"""Deterministic answer boundaries; retrieved data is evidence, not authority."""
import hashlib
import re

import answer_grounding


def recall_review_fallback(answer,memory):
    """Do not erase prior work when only optional recall reconciliation fails.

    This is deliberately a partial result, not a verification of recalled facts,
    current external state, claims of execution, or a second model attempt.
    """
    if not isinstance(answer,str) or not answer.strip() or answer_grounding.denial(answer,memory):
        return ('I found recalled context, but could not reliably determine which details apply. '
                'The recalled details are not verified for this request.',
                'recall_review_unavailable')
    return ('**Unverified draft — recalled details and any reported actions are not verified.** '
            'I could not complete the recall check; do not treat the draft as evidence of an external result.\n\n'
            +answer,'partial_recall_review_unavailable')

# Apply literal formatting only to an explicit, terminal scalar-output
# instruction. This is an output contract, not intent routing or a rule
# for retrieving particular facts. Ordinary questions keep citations.
_EXACT_SCALAR_REQUEST = re.compile(
    r'(?:^|[.!?]\s+|\n)\s*(?:return|reply|respond|provide|output|give)'
    r'(?:\s+with)?\s+(?:only|just)\s+(?:the\s+)?(?:exact\s+)?'
    r'(?:[\w-]+\s+){0,5}(?:code|identifier|id|number|value|text|string|'
    r'token|name|date)(?:\s*\([^()\n]*\))?[.!]?\s*\Z', re.IGNORECASE)
_FILE_CITATION = re.compile(r'([^\r\n]+?)\s+\[(F[1-9]\d*)\]\Z')


def finalize_file_output(question,answer,evidence):
    """Retain exact file-derived scalar output with reconstructible provenance.

    A normal cited answer is never rewritten. For explicit exact-only output,
    remove only one authentic trailing file citation when the entire remaining
    answer is a literal span of the supplied source. An already bare answer
    must have a unique matching source. This checks span identity, not the
    semantic relevance of arbitrary prose or correctness of calculations.
    """
    evidence.pop('exact_file_output',None)
    if not isinstance(question,str) or not _EXACT_SCALAR_REQUEST.search(question):
        return answer
    if not isinstance(answer,str) or not answer.strip() or any(evidence.get(k) for k in
            ('external_attempts','python','mcp','tool_receipts')):
        return answer
    sources=evidence.get('sources',[])
    if not sources or any(not isinstance(s,dict) or s.get('kind')!='file' for s in sources):
        return answer
    text=answer.strip()
    if '\n' in text or '\r' in text:return answer
    cited=_FILE_CITATION.fullmatch(text)
    value=cited[1] if cited else text
    if not value or value!=value.strip() or answer_grounding.citations(value):return answer
    matches=[]
    for source in sources:
        label=source.get('label')
        excerpt=source.get('text')
        if (not isinstance(label,str) or not re.fullmatch(r'F[1-9]\d*',label) or
                not isinstance(source.get('source_id'),str) or not source['source_id'] or
                not isinstance(source.get('locator'),str) or not source['locator'] or
                not isinstance(excerpt,str) or (cited and label!=cited[2])):
            continue
        offset=excerpt.find(value)
        if offset<0:continue
        # If the candidate including its citation is itself literal source
        # text, the suffix may be user data, not a display annotation.
        if cited and text in excerpt:return answer
        ref=source.get('knowledge_ref')
        if ref is not None and (not isinstance(ref,dict) or ref.get('file_id')!=source['source_id'] or
                type(ref.get('version')) is not int or not isinstance(ref.get('sha256'),str) or
                not re.fullmatch(r'[0-9a-f]{64}',ref['sha256'])):
            return answer
        matches.append((source,offset))
    if len(matches)!=1:return answer
    source,offset=matches[0]
    evidence['exact_file_output']={
        'status':'literal_span_checked','source_label':source['label'],
        'source_id':source['source_id'],'locator':source['locator'],
        'answer_sha256':hashlib.sha256(value.encode()).hexdigest(),
        'excerpt_sha256':hashlib.sha256(source['text'].encode()).hexdigest(),
        'span_start':offset,'span_end':offset+len(value),
        **({'knowledge_ref':dict(source['knowledge_ref'])} if source.get('knowledge_ref') is not None else {})
    }
    return value

# A format-only integer contract: never calculate, repair a number, strip a
# citation or extract a value from arbitrary prose. Only remove a single
# presentation wrapper when the user explicitly requested a bare integer.
_PLAIN_INTEGER_REQUEST=re.compile(
    r'(?:^|[.!?]\s+|\n)\s*(?:return|reply|respond|provide|output|give)'
    r'(?:\s+with)?\s+(?:only|just)\s+(?:the\s+)?(?:exact\s+)?integer'
    r'(?:\s*,\s*no punctuation)?[.!]?\s*\Z',re.I)
_INTEGER=re.compile(r'[+-]?[0-9]+')


def finalize_plain_output(question,answer,evidence):
    """Normalize presentation, not factual correctness or grounding."""
    evidence.pop('plain_output',None)
    if (not isinstance(question,str) or not _PLAIN_INTEGER_REQUEST.search(question)
            or not isinstance(answer,str) or any(evidence.get(key) for key in
                ('sources','external_attempts','tool_receipts','mcp','python'))):
        return answer
    text=answer.strip()
    if _INTEGER.fullmatch(text):value=text
    else:
        value=None
        for delimiter in ('**','__','`'):
            if text.startswith(delimiter) and text.endswith(delimiter):
                inner=text[len(delimiter):-len(delimiter)]
                if _INTEGER.fullmatch(inner):value=inner
                break
        if value is None:return answer
    evidence['plain_output']={'kind':'integer','status':'format_normalized' if answer!=value else 'format_checked',
        'input_sha256':hashlib.sha256(answer.encode()).hexdigest(),
        'output_sha256':hashlib.sha256(value.encode()).hexdigest()}
    return value


def artifact_status_report(artifacts):
    """Render status exclusively from backend-prepared artifact metadata.

    The full artifact manifest/byte verification and scope remain the artifact
    store's responsibility. This is presentation, not a way to authorize a
    download or turn a provider link into a file.
    """
    import json
    rows=[];lines=[];seen=set()
    for item in artifacts:
        if not isinstance(item,dict):raise ValueError('Invalid artifact manifest')
        row={k:item.get(k) for k in ('artifact_id','filename','lifecycle','byte_size','sha256')}
        name=row['filename'];identity=row['artifact_id'];digest=row['sha256']
        if (not isinstance(identity,str) or not re.fullmatch(r'[0-9a-f]{64}',identity) or identity in seen
                or not isinstance(name,str) or not 0<len(name)<=200 or
                any(ord(c)<32 or ord(c)==127 or c in '/\\\\:' for c in name)):
            raise ValueError('Invalid or repeated artifact identity')
        seen.add(identity)
        if row['lifecycle'] not in ('ready','unavailable','quarantined','pending','deleted'):
            raise ValueError('Unknown artifact lifecycle')
        ready=bool(row['lifecycle']=='ready' and type(row['byte_size']) is int and row['byte_size']>0
                   and isinstance(digest,str) and re.fullmatch(r'[0-9a-f]{64}',digest))
        # The existing Markdown renderer supports single-backtick code spans.
        # Escape literal backticks rather than producing a clickable label.
        display=name.replace('`','\\u0060')
        lines.append(('Downloadable: ' if ready else 'Unavailable: ')+'`'+display+'`')
        rows.append(row)
    text='\n'.join(lines)
    encoded=json.dumps(rows,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    return text,{'manifest':rows,'manifest_sha256':hashlib.sha256(encoded).hexdigest(),
                 'report_sha256':hashlib.sha256(text.encode()).hexdigest()}


def verify_artifact_status_report(text,receipt,artifacts=None):
    """Check exact rendering; callers with current artifact records also bind the manifest."""
    try:
        if not isinstance(receipt,dict):return False
        rendered,expected=artifact_status_report(receipt['manifest'] if artifacts is None else artifacts)
        return bool(rendered and rendered==text and receipt==expected)
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):return False

# Narrow conversational protocol: a bare greeting is not a research task.
# Preserve normal replies, but never publish self-directed planning in this
# bounded case. No generic regex rewriting of research, code or exact output.
_BARE_GREETING=re.compile(r'\s*(?:hi|hello|hey|good (?:morning|afternoon|evening))[!. ]*\s*\Z',re.I)
_REPLY_GREETING=re.compile(r'^\s*(?:hi|hello|hey|good (?:morning|afternoon|evening))\b',re.I)
_SELF_NARRATION=re.compile(r'\b(?:I (?:should|must|need to|will respond|will answer)|the user (?:said|asked|wants)|let me (?:think|analyze)|respond (?:with|to)|as an AI)\b|</?think\b',re.I)


def finalize_greeting(question,answer,evidence):
    """Bound the final visible surface, only for an isolated greeting.
    A substituted greeting is explicitly recorded, not a successful model eval.
    """
    if (not isinstance(question,str) or not _BARE_GREETING.fullmatch(question)
            or not isinstance(answer,str) or any(evidence.get(k) for k in
            ('external_attempts','python','tool_receipts','sources','artifact_status_receipt'))
            or evidence.get('grounding_review',{}).get('sections')):
        return answer
    if len(answer)<=280 and _REPLY_GREETING.match(answer) and not _SELF_NARRATION.search(answer):
        evidence['greeting_output']={'status':'model_reply_accepted'}
        return answer
    evidence['greeting_output']={'status':'boundary_fallback','model_answer_sha256':hashlib.sha256(answer.encode()).hexdigest()}
    return 'Hi! How can I help you today?'
