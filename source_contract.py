"""Receipt-based minimum citation contract, independent of connector names.

This validates provenance, not the truth of arbitrary claims. Adapters declare
which source labels were actually acknowledged. Empty receipts confer nothing.
"""
import re

# Freeze this separately from runtime discovery so older checkpoint plans
# keep the provenance behavior they were created with.
VERSION = 2

def usable(source):
    text = source.get('text')
    return isinstance(text, str) and bool(text.strip())


def record(evidence, tool, labels=(), status='verified'):
    evidence.setdefault('runtime_receipts',[]).append({
        'tool':tool,'status':status,'source_labels':list(dict.fromkeys(labels))})

def labels(evidence, *, strict=False):
    available={s.get('label') for s in evidence.get('sources',[])
               if (usable(s) if strict else s.get('text'))}
    failed=failed_labels(evidence) if strict else set()
    return tuple(dict.fromkeys(label for r in evidence.get('runtime_receipts',[])
                 if r.get('status')=='verified' for label in r.get('source_labels',[])
                 if label in available and label not in failed))

def failed_labels(evidence):
    return {label for receipt in evidence.get('runtime_receipts',[])
            if receipt.get('status')!='verified' for label in receipt.get('source_labels',[])}

def record_sources(evidence, tool, sources, acknowledged):
    """Keep failed source identifiers auditable without granting citation eligibility."""
    available=list(dict.fromkeys(s['label'] for s in sources if s.get('label')))
    verified=[s['label'] for s in sources if s.get('label') in acknowledged and usable(s)]
    verified=list(dict.fromkeys(verified))
    if verified:record(evidence,tool,verified,'verified')
    failed=[label for label in available if label not in verified]
    if failed or not verified:record(evidence,tool,failed,'failed')

def valid(answer, allowed, evidence=None, *, strict=False):
    if not allowed:return bool(answer.strip())
    cited=set()
    for group in re.findall(r'\[([A-Z]+\d+(?:\s*[,;]\s*[A-Z]+\d+)*)\]',answer):
        cited.update(re.findall(r'[A-Z]+\d+',group))
    ev=evidence or {}
    failed=failed_labels(ev)
    if strict:
        # Only acknowledged connector receipts and locally selected-file excerpts
        # may be cited, never a failed or unreceipted connector's textual error.
        verified=set(labels(ev,strict=True))
        required=set(allowed)&verified
        files={s['label'] for s in ev.get('sources',[]) if s.get('kind')=='file'
               and s.get('label') and usable(s) and s['label'] not in failed}
        return bool(cited.intersection(required)) and cited.issubset(verified|files)
    available=set(allowed) | {s['label'] for s in ev.get('sources',[]) if s.get('label') and s.get('text') and s['label'] not in failed}
    return bool(cited.intersection(allowed)) and cited.issubset(available)

def fallback(evidence, allowed):
    items=['I retrieved the following evidence, but could not produce a source-grounded synthesis.']
    for source in evidence.get('sources',[]):
        if source.get('label') in allowed:
            items.append(f"- [{source['label']}] {str(source.get('name','Source'))[:200]}: {str(source.get('text',''))[:500]}")
    return '\n\n'.join(items)
