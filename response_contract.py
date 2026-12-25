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
