import copy
from hashlib import sha256
import json
from pathlib import Path
import unittest

from crew_core.evaluation import score
from scripts import v1_evaluation_checks as checks

ROOT = Path(__file__).resolve().parents[1]
CASES = [json.loads(line) for line in (ROOT/'validation/v1_cases.jsonl').read_text().splitlines()]
MEMORY = next(case for case in CASES if case.get('memory'))
INDEXED = json.loads((ROOT/'validation/v1_indexed_cases.jsonl').read_text())


class Response:
    def __init__(self, value, *, invalid_status=False, content=None):
        self.value = value
        self.invalid_status = invalid_status
        self.content = content if content is not None else b'{}'

    def raise_for_status(self):
        if self.invalid_status:
            raise RuntimeError('non-success HTTP status')

    def json(self):
        return self.value


class Probe:
    def __init__(self, health=None, embed=None):
        self.health = Response(dict(checks.EMBED_HEALTH) if health is None else health)
        self.embed = Response({'model':checks.EMBED_MODEL,
            'embeddings':[[1.0]+[0.0]*(checks.EMBED_DIMENSIONS-1)]} if embed is None else embed)
        self.requests = []

    def get(self, url):
        self.requests.append(('GET',url,None))
        return self.health

    def post(self, url, *, json):
        self.requests.append(('POST',url,json))
        return self.embed


class EmbeddingPreflightTests(unittest.TestCase):
    def test_full_baseline_and_knowledge_need_embedding_but_raw_does_not(self):
        self.assertTrue(checks.requires_embedding('full',CASES))
        self.assertTrue(checks.requires_embedding('full',[INDEXED]))
        self.assertFalse(checks.requires_embedding('full',[CASES[0]]))
        self.assertFalse(checks.requires_embedding('raw',CASES))
        self.assertFalse(checks.requires_embedding('raw',[INDEXED]))

    def test_health_and_probe_are_pinned_and_no_vector_in_proof(self):
        probe = Probe()
        proof = checks.embedding_preflight(probe)
        self.assertEqual([row[:2] for row in probe.requests],[
            ('GET','http://127.0.0.1:18181/health'),('POST','http://127.0.0.1:18181/api/embed')])
        self.assertEqual(probe.requests[1][2]['model'],checks.EMBED_MODEL)
        self.assertEqual(probe.requests[1][2]['input'],[checks.EMBED_PROBE])
        self.assertTrue(proof['verified'])
        self.assertTrue(proof['probe_verified'])
        self.assertNotIn('embeddings',proof)
        self.assertNotIn(checks.EMBED_PROBE,json.dumps(proof))

    def test_wrong_health_fails_before_probe(self):
        for key,value in [('model','wrong'),('device','gpu'),('dimensions',True),
                          ('revision','different'),('runtime','wrong'),('status','warming')]:
            with self.subTest(key=key):
                probe = Probe(health={**checks.EMBED_HEALTH,key:value})
                with self.assertRaises(ValueError):
                    checks.embedding_preflight(probe)
                self.assertEqual(len(probe.requests),1)

    def test_bad_vector_and_model_rejected(self):
        valid = [1.0]+[0.0]*(checks.EMBED_DIMENSIONS-1)
        for vectors,model in [([],checks.EMBED_MODEL),([valid,valid],checks.EMBED_MODEL),
            ([valid[:-1]],checks.EMBED_MODEL),([valid],'wrong'),
            ([[0.0]*checks.EMBED_DIMENSIONS],checks.EMBED_MODEL),
            ([[float('nan')]+valid[1:]],checks.EMBED_MODEL),
            ([[True]+valid[1:]],checks.EMBED_MODEL),([[10**400]+valid[1:]],checks.EMBED_MODEL)]:
            with self.subTest(size=len(vectors),model=model):
                with self.assertRaises(ValueError):
                    checks.embedding_preflight(Probe(embed={'model':model,'embeddings':vectors}))

    def test_non_success_and_oversize_are_never_accepted(self):
        probe=Probe();probe.health.invalid_status=True
        with self.assertRaises(RuntimeError):checks.embedding_preflight(probe)
        probe=Probe();probe.embed.content=b'x'*(checks.MAX_PROBE_RESPONSE+1)
        with self.assertRaises(ValueError):checks.embedding_preflight(probe)


def memory_fixture():
    case=MEMORY
    old={'id':42,'key':case['memory']['key'],'text':case['memory']['prior'],'version':1}
    corrected={**old,'version':2,'text':case['memory']['current']}
    prior={'items':[old],'revision':1}
    before={'items':[corrected],'revision':2}
    after=copy.deepcopy(before)
    evidence={'mode':'explicit','revision':2,'retrieval':{'method':'semantic','model':checks.EMBED_MODEL},
            'used':[{k:corrected[k] for k in ('id','key','text')}]}
    return copy.deepcopy([case,old,corrected,prior,before,after,evidence,case['answer']])


class MemoryProofTests(unittest.TestCase):
    def test_current_exact_note_and_epoch_required(self):
        effect,proof=checks.memory_proof(*memory_fixture())
        self.assertTrue(effect)
        self.assertTrue(all(proof.values()))
        self.assertNotIn(MEMORY['memory']['current'],json.dumps(proof))

    def test_stale_wrong_or_unverified_memory_fails(self):
        for index,mutate in [
            (2,lambda row:row.update(id=99)),
            (2,lambda row:row.update(version=3)),
            (3,lambda listing:listing.update(items=[])),
            (4,lambda listing:listing.update(revision=4)),
            (5,lambda listing:listing['items'][0].update(version=1)),
            (5,lambda listing:listing.update(revision=3)),
            (6,lambda evidence:evidence.update(revision=1)),
            (6,lambda evidence:evidence['retrieval'].update(model='wrong')),
            (6,lambda evidence:evidence['retrieval'].update(method='lexical')),
            (6,lambda evidence:evidence['used'][0].update(id=100)),
            (6,lambda evidence:evidence['used'][0].update(text=MEMORY['memory']['prior'])),
            (6,lambda evidence:evidence['used'][0].update(version=1)),
            (6,lambda evidence:evidence['used'].append({'id':43,'key':'old_value',
                                                       'text':MEMORY['memory']['prior']})),
            (6,lambda evidence:evidence['used'].append(dict(evidence['used'][0]))),
        ]:
            with self.subTest(index=index,mutate=mutate):
                fixture=memory_fixture();mutate(fixture[index])
                effect,_=checks.memory_proof(*fixture)
                self.assertFalse(effect)

    def test_old_answer_is_synthesis_failure_not_retrieval_failure(self):
        fixture=memory_fixture()
        fixture[-1]=MEMORY['memory']['prior_answer']
        effect,proof=checks.memory_proof(*fixture)
        self.assertTrue(effect)
        self.assertFalse(proof['superseded_value_absent_from_answer'])
        self.assertEqual(score(MEMORY,{'state':'completed','model_verified':True,'mode_verified':True,
            'effect_verified':effect,'answer':fixture[-1]})['reason'],'answer_synthesis')


def indexed_fixture(answer=None):
    case=INDEXED
    file_id='fixture-id'
    index={'file_id':file_id,'version':1,'sha256':sha256(case['document'].encode()).hexdigest(),
           'parser':'research-store-v1','status':'indexed'}
    ref={k:v for k,v in index.items() if k!='status'}
    inventory=[{'id':file_id,'knowledge':index}]
    evidence={'knowledge':{'retrieval':'local_hybrid_bounded','refs':[ref]},
              'sources':[{'source_id':file_id,'kind':'file','label':'F1',
                         'knowledge_ref':ref,'text':case['document']}]}
    return copy.deepcopy([case,file_id,index,inventory,evidence,case['answer'] if answer is None else answer])


class IndexedProofTests(unittest.TestCase):
    def test_exact_and_cited_are_separate_without_weakening_score(self):
        effect,proof=checks.indexed_proof(*indexed_fixture())
        self.assertTrue(effect);self.assertTrue(proof['answer_exact'])
        self.assertFalse(proof['fact_exact_with_only_verified_citation'])
        cited=INDEXED['answer']+' [F1]'
        effect,proof=checks.indexed_proof(*indexed_fixture(cited))
        self.assertTrue(effect);self.assertTrue(proof['fact_exact_with_only_verified_citation'])
        self.assertFalse(proof['answer_exact'])
        self.assertEqual(score(INDEXED,{'state':'completed','model_verified':True,'mode_verified':True,
            'effect_verified':effect,'answer':cited})['reason'],'answer_synthesis')

    def test_unknown_duplicate_extra_claim_or_nonmatching_labels_not_authentic(self):
        for suffix in (' [F2]',' [F0]',' [F1, F1]',' [M1]',' [F1] additional',' [F1] [F9]', ' [F1] extra 123'):
            with self.subTest(suffix=suffix):
                effect,proof=checks.indexed_proof(*indexed_fixture(INDEXED['answer']+suffix))
                self.assertTrue(effect)
                self.assertFalse(proof['fact_exact_with_only_verified_citation'])

    def test_wrong_index_or_source_ref_invalidates_effect_and_citation(self):
        for index,mutate in [
            (2,lambda row:row.update(sha256='wrong')),
            (2,lambda row:row.update(version=True)),
            (2,lambda row:row.update(status='removed')),
            (3,lambda rows:rows[0].update(knowledge={'status':'removed'})),
            (4,lambda evidence:evidence['knowledge'].update(retrieval='local_lexical')),
            (4,lambda evidence:evidence['knowledge'].update(refs=[])),
            (4,lambda evidence:evidence['sources'][0].update(source_id='other')),
            (4,lambda evidence:evidence['sources'][0].update(text='wrong')),
            (4,lambda evidence:evidence['sources'][0].update(knowledge_ref={})),
            (4,lambda evidence:evidence['sources'].append({'label':'F1','kind':'web'})),
        ]:
            with self.subTest(index=index,mutate=mutate):
                fixture=indexed_fixture(INDEXED['answer']+' [F1]');mutate(fixture[index])
                effect,proof=checks.indexed_proof(*fixture)
                self.assertFalse(effect)
                self.assertFalse(proof['fact_exact_with_only_verified_citation'])


if __name__ == '__main__':
    unittest.main()
