"""Paired, isolated actual Qwen4 observations over a frozen synthetic corpus.

Run once per layer/mode/source root. No live project, connector or credential
is imported. Raw receives the same synthetic data directly; full uses the
authenticated application and real file evidence. This deliberately small
corpus is a diagnostic, not the complete release gate.
"""
import argparse
import asyncio
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from uuid import uuid4

FILENAME='Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'
ROOT=Path(__file__).resolve().parents[1]


def harness_module(name,path):
    # Always use the independent harness revision, including when the app is
    # imported from the older baseline tree supplied in --source-root.
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def write_report(output,report):
    fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as handle:json.dump(report,handle,indent=2)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,default=ROOT)
    parser.add_argument('--revision',required=True)
    parser.add_argument('--mode',choices=('standard','smart'),required=True)
    parser.add_argument('--layer',choices=('raw','full'),required=True)
    parser.add_argument('--suite',choices=('baseline-pair','indexed-knowledge'),default='baseline-pair')
    parser.add_argument('--lock-path',required=True,help='Existing shared inference lock provisioned by operator')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if len(args.revision)!=40 or any(c not in '0123456789abcdef' for c in args.revision):
        parser.error('Exact reviewed source revision is required.')
    if args.output.exists():parser.error('Refuse to overwrite an evidence receipt.')
    output=args.output.resolve()
    corpus=(ROOT/'validation'/('v1_cases.jsonl' if args.suite=='baseline-pair' else 'v1_indexed_cases.jsonl')).read_bytes()
    cases=[json.loads(line) for line in corpus.splitlines()]
    scoring=harness_module('fixture_scoring',ROOT/'crew_core/evaluation.py')
    checks=harness_module('fixture_checks',ROOT/'scripts/v1_evaluation_checks.py')
    observer=harness_module('fixture_observer',ROOT/'scripts/live_model_contract.py')
    report={'revision':args.revision,'mode':args.mode,'layer':args.layer,'suite':args.suite,
            'corpus_sha256':sha256(corpus).hexdigest()}
    sys.path.insert(0,str(args.source_root.resolve()))
    think=args.mode=='smart'
    with tempfile.TemporaryDirectory(prefix='bai-eval-') as folder:
        scratch=Path(folder);trace=scratch/'model.jsonl';password=secrets.token_urlsafe(32)
        base={k:os.environ[k] for k in ('PATH','LANG','LC_ALL','TZ','SSL_CERT_FILE','SSL_CERT_DIR') if k in os.environ}
        os.environ.clear();os.environ.update(base)
        os.environ.update(HOME=folder,CREW_AI_DB=str(scratch/'chat.sqlite'),CREW_AI_USER='acceptance',
            CREW_AI_PASSWORD=password,CREW_AI_ORIGIN='http://testserver',CREW_ENGINE='v2',
            CREW_INFERENCE_PROVIDER='betelgeuse',BETELGEUSE_URL='http://127.0.0.1:18080',
            BETELGEUSE_MODEL_FILENAME=FILENAME,CREW_AI_INFERENCE_LOCK=args.lock_path,
            CREW_MODEL_IDLE_SECONDS='120',CREW_MODEL_TOTAL_SECONDS='600',
            CREW_MEMORY_DEFAULT_MODE='off',LANGSMITH_TRACING='false')
        if checks.requires_embedding(args.layer,cases):
            # Baseline and candidate FULL layers both require semantic memory for
            # baseline-pair; raw cases receive fixture text directly and don't.
            os.environ.update(checks.EMBED_ENV)
            import httpx
            try:
                with httpx.Client(timeout=10,trust_env=False,follow_redirects=False) as probe:
                    report['embedding_preflight']=checks.embedding_preflight(probe)
            except Exception as exc:
                report['embedding_preflight']={'verified':False,'error_type':type(exc).__name__}
                report['cases']=[{'case':case['id'],'status':'failed','reason':'embedding_preflight',
                    'state':'not_started','error_type':type(exc).__name__,'model_evidence':None,
                    'effect_verified':False} for case in cases]
                report['passed']=False
                write_report(output,report)
                print(json.dumps(report['embedding_preflight'],sort_keys=True),flush=True)
                return 1
        else:report['embedding_preflight']=None
        import app as gateway
        import betelgeuse_backend
        import model_backend
        import memory_context
        import answer_grounding
        from fastapi.testclient import TestClient
        if gateway.DB!=scratch/'chat.sqlite':raise RuntimeError('Isolated database required')
        # Use the selected app source's exact schema objects as stage evidence.
        # Other structured schemas stay unclassified rather than being guessed.
        observer.install_observer(betelgeuse_backend,trace,FILENAME,track_modes=True,
            maintenance_schemas=(memory_context.SUMMARY_SCHEMA,memory_context.FACT_SCHEMA),
            answer_review_schemas=tuple(schema for schema in
                (getattr(answer_grounding,'RECALL_SCHEMA',None),getattr(answer_grounding,'SCHEMA',None))
                if isinstance(schema,dict)))
        rows=[]
        def chat(case):
            return {'model':'qwen4:latest','content':case['prompt'],'project_id':'personal',
                'execution_engine':'v2','tool_mode':'auto' if case.get('use_index') else 'manual' if case.get('document') else 'off',
                'context':16384,'output_tokens':2048,'think':think,'generation_mode':'manual',
                'context_mode':'recent'}

        async def raw(case):
            from inference_slot import SharedInferenceSlot
            lock=SharedInferenceSlot(args.lock_path)
            await asyncio.wait_for(lock.acquire(),600)
            try:
                req=gateway.Chat.model_validate(chat(case))
                prompt=case['prompt']
                if case.get('document'):prompt+='\nProvided file:\n'+case['document']
                if case.get('memory'):prompt+='\nCurrent saved memory: '+case['memory']['current']
                async for item in model_backend.stream_turn(gateway.OLLAMA,req,[{'role':'user','content':prompt}]):
                    if item['type']=='model_result':
                        return {'state':'completed','answer':item['text'],'tokens':item.get('model_trace',{}).get('generated_tokens',item['metrics'].get('eval_count') or None),
                            'effect_verified':True}
                return {'state':'failed'}
            finally:lock.release()

        def full(client,case):
            req=chat(case);note=None;fid=None;indexed=None
            prior_listing=None;corrected_listing=None
            if case.get('memory'):
                current=case['memory']
                client.patch('/api/projects/personal',json={'settings':{'memory_mode':'explicit'}}).raise_for_status()
                saved=client.post('/api/memory',json={'key':current['key'],'text':current['prior']})
                saved.raise_for_status();old=saved.json()
                prior=client.get('/api/memory');prior.raise_for_status();prior_listing=prior.json()
                corrected=client.patch('/api/memory/'+str(old['id']),json={'version':old['version'],'text':current['current']})
                corrected.raise_for_status();note=corrected.json()
                current_rows=client.get('/api/memory');current_rows.raise_for_status();corrected_listing=current_rows.json()
            if case.get('document'):
                uploaded=client.post('/api/files',params={'name':'fixture.txt'},content=case['document'].encode())
                uploaded.raise_for_status();fid=uploaded.json()['id']
                if case.get('use_index'):
                    index_reply=client.post('/api/files/'+fid+'/index')
                    index_reply.raise_for_status();indexed=index_reply.json()
                else:req['file_ids']=[fid]
            reply=client.post('/api/runs',json={'request_key':uuid4().hex,'chat':req})
            reply.raise_for_status();rid=reply.json()['id']
            deadline=time.monotonic()+1200
            while time.monotonic()<deadline:
                result=client.get('/api/runs/'+rid)
                result.raise_for_status();run=result.json()
                if run['state'] in ('completed','failed','interrupted','cancelled','awaiting_approval'):break
                time.sleep(.5)
            else:
                client.post('/api/runs/'+rid+'/cancel')
                return {'state':'deadline'}
            evidence=run.get('evidence',{});answer=run.get('response','');proof={}
            if indexed is not None:
                files=client.get('/api/files');files.raise_for_status()
                effect,proof=checks.indexed_proof(case,fid,indexed,files.json(),evidence,answer)
            elif case.get('document'):
                sources=evidence.get('sources',[])
                effect=any(src.get('source_id')==fid and case['answer'] in src.get('text','') for src in sources)
            elif note:
                final_rows=client.get('/api/memory');final_rows.raise_for_status()
                effect,proof=checks.memory_proof(case,old,note,prior_listing,corrected_listing,
                    final_rows.json(),evidence.get('memory',{}),answer)
            else:effect=True
            return {'state':run['state'],'answer':answer,
                'tokens':(run.get('metrics') or {}).get('tokens') or None,'effect_verified':effect,
                'effect_proof':proof}

        def trial(case,client=None):
            offset=observer.cursor(trace);started=time.monotonic()
            try:obs=asyncio.run(raw(case)) if client is None else full(client,case)
            except Exception as exc:obs={'state':'failed','error_type':type(exc).__name__}
            try:
                verified=observer.evidence_since(trace,offset,think)
            except ValueError:verified=None
            try:
                audit=observer.mode_audit_since(trace,offset,think)
            except ValueError:audit=None
            obs.update(layer=args.layer,model_verified=bool(audit and audit['model_verified']),
                mode_verified=bool(audit and audit['mode_verified']),wall_s=round(time.monotonic()-started,3))
            # Record the observed score, not hidden reasoning or any full text.
            observed_answer=obs.get('answer')
            row={'case':case['id'],'model_evidence':verified,'state':obs['state'],
                'answer_digest':sha256(observed_answer.encode()).hexdigest() if isinstance(observed_answer,str) else None,
                'effect_verified':obs.get('effect_verified'),
                'effect_proof':obs.get('effect_proof',{}),'mode_audit':audit,
                'answer_exact':isinstance(obs.get('answer'),str) and obs['answer'].strip()==case['answer'],
                **scoring.score(case,obs)}
            if obs.get('error_type'):row['error_type']=obs['error_type']
            rows.append(row);print(json.dumps(row,sort_keys=True),flush=True)

        if args.layer=='raw':
            for case in cases:trial(case)
        else:
            with TestClient(gateway.app) as client:
                client.auth=('acceptance',password)
                settings=client.patch('/api/projects/personal',json={'settings':{'plugins':['files'],'memory_mode':'off'}})
                settings.raise_for_status()
                for case in cases:trial(case,client)
        report.update(cases=rows,passed=all(row['status']=='passed' for row in rows))
        write_report(output,report)
        return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
