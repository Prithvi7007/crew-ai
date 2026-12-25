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
    spec=importlib.util.spec_from_file_location('fixture_scoring',ROOT/'crew_core/evaluation.py')
    scoring=importlib.util.module_from_spec(spec);spec.loader.exec_module(scoring)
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
        if args.suite=='indexed-knowledge':
            # Exact operator-provisioned local CPU service; no cloud fallback.
            os.environ.update(CREW_MEMORY_EMBED_URL='http://127.0.0.1:18181',
                CREW_MEMORY_EMBED_MODEL='crew-minilm-l6-v2-5f1b8cd-v1')
        import app as gateway
        import betelgeuse_backend
        import model_backend
        from scripts.live_model_contract import install_observer,cursor,evidence_since
        from fastapi.testclient import TestClient
        if gateway.DB!=scratch/'chat.sqlite':raise RuntimeError('Isolated database required')
        install_observer(betelgeuse_backend,trace,FILENAME)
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
            req=chat(case);note=None;fid=None
            if case.get('memory'):
                current=case['memory']
                client.patch('/api/projects/personal',json={'settings':{'memory_mode':'explicit'}}).raise_for_status()
                saved=client.post('/api/memory',json={'key':current['key'],'text':current['prior']})
                saved.raise_for_status();old=saved.json()
                corrected=client.patch('/api/memory/'+str(old['id']),json={'version':old['version'],'text':current['current']})
                corrected.raise_for_status();note=corrected.json()
            if case.get('document'):
                uploaded=client.post('/api/files',params={'name':'fixture.txt'},content=case['document'].encode())
                uploaded.raise_for_status();fid=uploaded.json()['id']
                if case.get('use_index'):
                    client.post('/api/files/'+fid+'/index').raise_for_status()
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
            sources=run.get('evidence',{}).get('sources',[])
            if case.get('document'):
                effect=any(src.get('source_id')==fid and case['answer'] in src.get('text','')
                    and (not case.get('use_index') or bool(src.get('knowledge_ref'))) for src in sources)
                if case.get('use_index'):
                    effect=effect and run.get('evidence',{}).get('knowledge',{}).get('retrieval')=='local_hybrid_bounded'
            elif note:
                used=run.get('evidence',{}).get('memory',{}).get('used',[])
                effect=any(item.get('id')==note['id'] and case['answer'] in item.get('text','') for item in used)
            else:effect=True
            return {'state':run['state'],'answer':run.get('response',''),
                'tokens':(run.get('metrics') or {}).get('tokens') or None,'effect_verified':effect}

        def trial(case,client=None):
            offset=cursor(trace);started=time.monotonic()
            try:obs=asyncio.run(raw(case)) if client is None else full(client,case)
            except Exception as exc:obs={'state':'failed','error_type':type(exc).__name__}
            try:
                verified=evidence_since(trace,offset,think)
            except ValueError:verified=None
            obs.update(layer=args.layer,model_verified=verified is not None,mode_verified=verified is not None,
                wall_s=round(time.monotonic()-started,3))
            # Record the observed score, not hidden reasoning or any full text.
            row={'case':case['id'],'model_evidence':verified,'state':obs['state'],
                'answer_digest':sha256(obs.get('answer','').encode()).hexdigest(),
                'effect_verified':obs.get('effect_verified'),**scoring.score(case,obs)}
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
        report={'revision':args.revision,'mode':args.mode,'layer':args.layer,'suite':args.suite,
            'corpus_sha256':sha256(corpus).hexdigest(),'cases':rows,
            'passed':all(row['status']=='passed' for row in rows)}
        fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as handle:json.dump(report,handle,indent=2)
        return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
