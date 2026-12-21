"""Deterministic, lossy prompt-only tool-result compaction.

Raw acknowledged evidence remains in the run and tool ledger. Preserve message
roles, tool call arguments, user/history/system text, source labels and artifact
metadata. Byte estimates are not tokenizer counts.
"""
import copy
import json

from research_retrieval import excerpt

VERSION = 1
MAX_RESULT_BYTES = 16 * 1024
MIN_FIELD_BYTES = 96
MARK = '\n[... excerpt omitted for context; full recorded result retained ...]\n'


def request_size(messages, schemas):
    return sum(len(m.get('content','').encode())+
               (len(json.dumps(m['tool_calls'],ensure_ascii=False).encode()) if m.get('tool_calls') else 0)
               for m in messages)+len(json.dumps(schemas,ensure_ascii=False).encode())


def encode(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'))


def fields(obj):
    """Yield only known large text payloads, never IDs, statuses or manifests."""
    for key in ('stdout','stderr','code','preview'):
        if isinstance(obj.get(key),str):yield obj,key,key
    repair=obj.get('repair')
    if isinstance(repair,dict) and isinstance(repair.get('exception_tail'),str):
        yield repair,'exception_tail','repair.exception_tail'
    result=obj.get('result')
    if isinstance(result,dict) and isinstance(result.get('text'),str):
        yield result,'text','result.text'
    sources=obj.get('sources')
    if isinstance(sources,list):
        for i,source in enumerate(sources):
            if isinstance(source,dict) and isinstance(source.get('text'),str):
                yield source,'text',f'sources[{i}].text'


def clip(text,limit,query,key):
    raw=text.encode()
    if len(raw)<=limit:return text
    if key=='code':
        return '[Code excerpt omitted; original tool call retained.]'
    if key=='text':
        return excerpt(text,query,max(1,limit-len(MARK.encode())))+MARK.strip()
    payload=max(0,limit-len(MARK.encode()))
    # Keep both ends of outputs; exceptions and printed totals often appear last.
    head=payload//3;tail=payload-head
    return raw[:head].decode('utf-8','ignore')+MARK+(raw[-tail:].decode('utf-8','ignore') if tail else '')


def compact_content(content,target,query):
    """Return a valid JSON excerpt or the original if it cannot be reduced."""
    before=len(content.encode())
    if before<=target:return content
    try:obj=json.loads(content)
    except (ValueError,TypeError):return content
    if not isinstance(obj,dict):return content
    entries=list(fields(obj))
    if not entries:return content
    # Avoid inventing summaries: the only transformations are exact excerpts.
    # Repeated passes retain the first original size and union of omitted paths.
    old=obj.get('context_compaction')
    old=old if isinstance(old,dict) else {}
    original=old.get('original_bytes',before)
    prior=set(old.get('truncated_fields',[]))
    best=content
    def trial(limit):
        value=copy.deepcopy(obj)
        changed=set(prior)
        for parent,key,path in fields(value):
            text=parent[key];short=clip(text,limit,query,key)
            if len(short.encode())<len(text.encode()):
                parent[key]=short;changed.add(path)
        if changed:
            value['context_compaction']={'original_bytes':original,'truncated_fields':sorted(changed),
                'note':'Prompt excerpt only; omitted content is not verified by this excerpt. Full recorded result retained.'}
        return encode(value)
    low=MIN_FIELD_BYTES
    high=max([low]+[len(parent[key].encode()) for parent,key,_ in entries])
    # First retain as much text as fits. If metadata alone exceeds the target,
    # keep the smallest safe representation and let the graph enforce its limit.
    smallest=trial(low)
    if len(smallest.encode())<before:best=smallest
    if len(smallest.encode())>target:return best
    best=smallest
    while low<=high:
        mid=(low+high)//2
        candidate=trial(mid)
        if len(candidate.encode())<=target:
            best=candidate;low=mid+1
        else:high=mid-1
    return best if len(best.encode())<before else content


def fit(messages,schemas,capacity,query,*,full_results=(),adaptive=False):
    """Cap oversized tool results, then shrink oldest results under pressure.

    Preserve all non-tool messages and tool-call ordering even if the remaining
    metadata cannot fit. A non-fitting result is handled by the existing graph
    budget stop, never by dispatching unaccounted tools or dropping user history.
    """
    before=request_size(messages,schemas)
    out=[dict(m) for m in messages]
    indexes=[i for i,m in enumerate(out) if m.get('role')=='tool']
    changed=set()
    size=before
    def shrink(i,target):
        nonlocal size
        old=out[i].get('content','')
        new=compact_content(old,target,query)
        if new!=old:
            out[i]['content']=new
            size+=len(new.encode())-len(old.encode())
            changed.add(i)
    # Legacy callers keep their compatibility cap. V2 preserves full results
    # until the actual request exceeds the available context.
    if not adaptive:
        for i in indexes:
            if out[i].get('tool_name') not in full_results:shrink(i,MAX_RESULT_BYTES)
    reserve=min(1024,max(128,capacity//10))
    target=max(0,capacity-reserve)
    # Prefer older results; preserve latest output where feasible.
    for i in indexes:
        if size<=target:break
        current=len(out[i].get('content','').encode())
        shrink(i,max(512,current-(size-target)))
    # If the soft target could not be met, a hard fit may still be safe.
    return out,{'before_bytes':before,'after_bytes':size,'bytes_removed':before-size,
                'compacted_messages':len(changed),'budget_bytes':capacity,
                'fits':size<=capacity,'estimate_label':'UTF-8 byte estimate; not tokenizer counts'}
