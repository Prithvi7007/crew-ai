"""Receipt-based minimum citation contract, independent of connector names.

This validates provenance, not the truth of arbitrary claims. Adapters declare
which source labels were actually acknowledged. Empty receipts confer nothing.
"""
import re

def record(evidence, tool, labels=(), status='verified'):
    evidence.setdefault('runtime_receipts',[]).append({
        'tool':tool,'status':status,'source_labels':list(dict.fromkeys(labels))})

def labels(evidence):
    available={s.get('label') for s in evidence.get('sources',[]) if s.get('text')}
    return tuple(dict.fromkeys(label for r in evidence.get('runtime_receipts',[])
                 if r.get('status')=='verified' for label in r.get('source_labels',[])
                 if label in available))

def valid(answer, allowed, evidence=None):
    if not allowed:return bool(answer.strip())
    cited=set()
    for group in re.findall(r'\[([A-Z]+\d+(?:\s*[,;]\s*[A-Z]+\d+)*)\]',answer):
        cited.update(re.findall(r'[A-Z]+\d+',group))
    failed={label for receipt in (evidence or {}).get('runtime_receipts',[]) if receipt.get('status')!='verified' for label in receipt.get('source_labels',[])}
    available=set(allowed) | {s['label'] for s in (evidence or {}).get('sources',[]) if s.get('label') and s.get('text') and s['label'] not in failed}
    return bool(cited.intersection(allowed)) and cited.issubset(available)

def fallback(evidence, allowed):
    items=['I retrieved the following evidence, but could not produce a source-grounded synthesis.']
    for source in evidence.get('sources',[]):
        if source.get('label') in allowed:
            items.append(f"- [{source['label']}] {str(source.get('name','Source'))[:200]}: {str(source.get('text',''))[:500]}")
    return '\n\n'.join(items)
