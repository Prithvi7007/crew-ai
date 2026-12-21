"""Checkpointable, count-free progress for the native V2 execution loop.

A new authorized exploration/repair attempt, new distinct usable evidence,
new diagnostic information or a newly acknowledged approved write changes
the run state. Repeating the same action and outcome does not. This is an
observable progress proxy, not a claim of semantic task completion.
"""
import hashlib
import json


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
                                     allow_nan=False,separators=(',',':')).encode()).hexdigest()


def _call_identity(call):
    # Transport call IDs are not new work. Canonicalize JSON argument strings.
    if not isinstance(call,dict) or not isinstance(call.get('function'),dict):
        return _digest(['invalid'])
    f=call['function'];args=f.get('arguments')
    if isinstance(args,str):
        try:args=json.loads(args)
        except ValueError:pass
    try:return _digest([f.get('name'),args])
    except (ValueError,TypeError):return _digest([str(f.get('name')),'invalid arguments'])


def _diagnostic(message):
    try:value=json.loads(message.get('content',''))
    except (ValueError,TypeError):return None
    if not isinstance(value,dict):return None
    # Only diagnostic state, not synthetic labels, raw results or call IDs.
    if not (value.get('error') or value.get('failed') or value.get('acknowledged') is False
            or str(value.get('status','')).startswith('duplicate_read_')):
        return None
    return _digest([message.get('tool_name'),{k:value[k] for k in
        ('error','failed','acknowledged','diagnostic','status','reason') if k in value}])


def observe(state):
    old=state.get('execution_observations')
    prior=old if isinstance(old,dict) else {}
    messages=state.get('messages',[]);evidence=state.get('evidence',{})
    sources=evidence.get('sources',[]);python=evidence.get('python',[])
    receipts=evidence.get('tool_receipts',[])
    # V2 compaction preserves message order and count and receipts are append-only.
    # These cursors avoid repeatedly hashing large already-seen source bodies.
    previous=set(prior.get('identities',[]));seen=set(previous)
    def tail(items,key):
        offset=prior.get(key,0)
        if type(offset) is not int or not 0<=offset<=len(items):offset=0
        return items[offset:]
    assessment=state.get('assessment') or {}
    if assessment.get('continue') and assessment.get('basis'):
        # One checkpointable continuation for this distinct evidence state.
        # The model's changing wording or confidence never mints progress.
        seen.add('coverage:'+assessment['basis'])
    for msg in tail(messages,'messages'):
        if msg.get('role')=='assistant':
            for call in msg.get('tool_calls') or []:
                seen.add('action:'+_call_identity(call))
        elif msg.get('role')=='tool':
            diagnostic=_diagnostic(msg)
            if diagnostic:seen.add('diagnostic:'+diagnostic)
    for source in tail(sources,'sources'):
        # Source labels are regenerated even for repeated results. Use actual
        # location/content instead, retaining distinct source provenance.
        seen.add('source:'+_digest({k:source.get(k) for k in ('kind','name','locator','url','text')}))
    for result in tail(python,'python'):
        if result.get('exit_code')==0 and not result.get('timed_out'):
            seen.add('python:'+_digest([result.get('stdout',''),[
                (a.get('name'),a.get('sha256'),a.get('size')) for a in result.get('artifacts',[])]]))
    # Every separately approved and acknowledged write can be legitimate even
    # if the payload/result is identical. This never authorizes a write.
    acknowledgements=prior.get('write_acks',0)+sum(
        r.get('status')=='provider_acknowledged' for r in tail(receipts,'receipts'))
    changed=bool(seen-previous or acknowledgements>prior.get('write_acks',0))
    observations={'identities':sorted(seen),'messages':len(messages),'sources':len(sources),
                  'python':len(python),'receipts':len(receipts),'write_acks':acknowledgements}
    # A legacy checkpoint has no observations. Establish a baseline without
    # declaring it stalled. No attempt count is used in any decision.
    stop=bool(state.get('generation',0) and old is not None and not changed)
    return {'execution_observations':observations,'stop':stop,
            'reason':'no_new_execution_state' if stop else None}
