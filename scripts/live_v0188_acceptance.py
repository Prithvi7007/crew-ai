#!/usr/bin/env python3
"""Primary native search gate on actual Qwen4 and a private live SearXNG.

Retains v0.18.6 source/answer quality assertions and non-Exa live regression
stages. The legacy anonymous Exa gate remains separately available unchanged.
No claim is made that a search excerpt is a fetched full page.
"""
import argparse
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import time
from urllib.parse import urlsplit

import httpx
from live_release_acceptance import model_check, evaluation_active
from live_evaluation import run_case
from live_v0186_acceptance import (
    Profile, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, HOSTED, AcceptanceError,
    check, test_atlas, test_flights, test_native_best_effort, test_episodes,
    test_multi_mcp, verify_synthesis, test_orion, test_conversation_summary,
    test_connector, test_schedule_restart, test_persistence, test_isolation, status, grounding,
)
from live_v0185_acceptance import (
    official_latest, postgres_latest, support_version, check_python_features,
    PY_DOMAINS, PG_DOMAINS,
)


def actual_native(profile, run, *, required=False):
    rows=profile.rows('SELECT state,result_json FROM tool_operations WHERE run_id=?',(run['id'],))
    check(all(r['state']=='completed' for r in rows),'Native dispatch has incomplete or unknown durable receipt')
    (check if required else model_check)(rows,'Native dispatch missing acknowledged durable receipt')
    receipts=[json.loads(r['result_json']) for r in rows]
    check(all(r['kind']=='search' for r in receipts),'Unexpected external operation')
    actual=[r for r in receipts if not r.get('search_reused') and r.get('sources')]
    (check if required else model_check)(actual,'No actual SearXNG evidence returned')
    for r in actual:
        attempts=r.get('search_attempts',[])
        returned={a['engine'] for a in attempts if a['status']=='returned'}
        check(returned and None not in returned,'Search did not discover/select a real engine')
        for src in r['sources']:
            check(src.get('search_engines') and returned.intersection(src['search_engines']),
                  'Source missing actual engine provenance')
            check(any(s.get('kind')=='web' and s.get('url')==src['url'] and s.get('text')==src['text']
                      and s.get('label','').startswith('W') for s in run['evidence']['sources']),
                  'Source was not present in actual answer evidence')
    print('NATIVE_REAL_ENGINE_ATTEMPTS',json.dumps([r.get('search_attempts',[]) for r in receipts],ensure_ascii=False),flush=True)
    check(not profile.rows('SELECT 1 FROM mcp_write_proposals'),'Unexpected mutation proposal')
    return actual


def check_coverage_receipt(run):
    evidence=run['evidence'];assessment=evidence.get('coverage_assessment',{})
    history=evidence.get('coverage_history',[])
    model_check(history and assessment.get('complete') is True,
          'Actual research did not finish with complete requirement coverage')
    check(not assessment.get('continue'),'Finalized research still requested continuation')
    check(len({row['basis'] for row in history})==len(history),'Repeated evidence state consumed another assessment')
    model_check(bool(assessment.get('coverage')) and all(r['status']=='supported' for r in assessment['coverage']),
          'Actual research left a requested requirement uncovered')
    if evidence.get('grounding_review',{}).get('status') in ('source_anchors_checked','partial_source_sections'):
        check(evidence['grounding_review'].get('coverage')==assessment.get('coverage'),
              'Coverage and delivered answer receipt diverged')
    print('NATIVE_COVERAGE',json.dumps({'assessments':len(history),'requirements':[
        {'requirement':row['requirement'],'status':row['status']} for row in assessment.get('coverage',[])]},
        ensure_ascii=False),flush=True)


def test_adaptive_search(profile,embed):
    start=time.monotonic()
    profile.start(embed)
    profile.call('PATCH','/api/projects/personal',{'settings':{'memory_mode':'off','plugins':['web']}})
    if evaluation_active():
        manual=profile.chat('Find official Python documentation; cite actual returned results.',
            mode='manual',web_search=True,context=16384,output_tokens=512)
        actual_native(profile,manual,required=True)
        verify_synthesis(manual)
        check_coverage_receipt(manual)
    py=official_latest();pg=postgres_latest()
    first=profile.chat(
        'Use web search for the latest stable Python release. Search official Python sources, '
        'then search for the major improvements in the current release series if needed. '
        'Explain at least two major improvements with clickable official source links and cite actual search excerpts. '
        'Do not claim to have fetched a full page.',
        mode='auto',web_search=True,context=32768,output_tokens=1536)
    actual_native(profile,first)
    sources,anchors=verify_synthesis(first)
    support_version(first,sources,anchors,py,PY_DOMAINS)
    check_python_features(first,sources,anchors,py)
    check_coverage_receipt(first)
    model_check(not re.search(r'\b3\.14\.1\b',first['response']),'Superseded version leaked')
    status('actual Qwen4 native latest Python, official features and clickable evidence',start)
    start=time.monotonic()
    multi=profile.chat(
        'Use web search to research the latest stable releases of Python and PostgreSQL separately. '
        'Search each official site separately, and find substantive PostgreSQL improvements from an official '
        'release announcement or release notes. Make independent query calls, cite actual excerpts and give '
        'clickable official links; never say you fetched a page when you only have snippets.',
        mode='auto',web_search=True,context=32768,output_tokens=1536)
    check(multi['conversation_id']!=first['conversation_id'],'Multi-search reused prior conversation')
    real=actual_native(profile,multi)
    domains=[{urlsplit(s['url']).hostname for s in r['sources']} for r in real]
    model_check(any(i!=j and a.intersection(PY_DOMAINS) and b.intersection(PG_DOMAINS)
              for i,a in enumerate(domains) for j,b in enumerate(domains)),
          'Separate actual search operations did not return both official sources')
    sources,anchors=verify_synthesis(multi)
    support_version(multi,sources,anchors,py,PY_DOMAINS)
    support_version(multi,sources,anchors,pg,PG_DOMAINS)
    cited=grounding.citations(multi['response'])
    release_labels={s['label'] for s in sources if s['label'] in cited and any(
        urlsplit(u).hostname in PG_DOMAINS and ('/about/news/' in urlsplit(u).path or
        '/release-' in urlsplit(u).path or '/release/' in urlsplit(u).path)
        for u in grounding.source_urls([s]))}
    model_check(release_labels and any(a['label'] in release_labels and len(a['quote'])>=35 for a in anchors),
          'No substantive cited official PostgreSQL release evidence')
    check_coverage_receipt(multi)
    profile.stop()
    status('actual Qwen4 independent native multi-search and source-grounded comparison',start)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--search-url',required=True)
    p.add_argument('--embed-port',type=int,default=18181)
    p.add_argument('--browser-executable',required=True)
    p.add_argument('--stage',choices=('consecutive-1','consecutive-2','new','regression'),required=True)
    args=p.parse_args()
    search=args.search_url.rstrip('/')
    check(urlsplit(search).scheme=='http' and urlsplit(search).hostname=='127.0.0.1' and
          urlsplit(search).port is not None,'Search endpoint must be private loopback')
    embed=f'http://127.0.0.1:{args.embed_port}'
    os.umask(0o077)
    with httpx.Client(timeout=10,trust_env=False) as c:
        models=c.get(PROVIDER+'/v1/models').json()['data']
        check(len(models)==1 and models[0]['id'].replace('\\','/').rsplit('/',1)[-1]==MODEL_FILENAME,'Wrong actual Qwen4')
        check(c.get(embed+'/health').json().get('model')==EMBED_MODEL,'Wrong actual embedding model')
        cfg=c.get(search+'/config');cfg.raise_for_status()
        check(any(e.get('enabled') is True for e in cfg.json()['engines']),'No actual enabled SearXNG engines')
    check(Path(LOCK).is_file(),'Global inference lock missing')
    with tempfile.TemporaryDirectory(prefix='crew-v0188-live-') as d:
        root=Path(d);a=Profile(root/'alpha','alpha');b=Profile(root/'beta','beta')
        web=Profile(root/'web','web',search_url=search);flights=Profile(root/'flights','flights')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));unused=sock.getsockname()[1]
        unavailable=Profile(root/'unavailable','unavailable',search_url=f'http://127.0.0.1:{unused}')
        state={};allowed={}
        try:
            if args.stage in ('consecutive-1','consecutive-2'):
                run_case("Atlas continuity and memory",test_atlas,a,embed,require_complete_review=True)
                run_case("native search, Python and PostgreSQL",test_adaptive_search,web,embed)
                run_case("FlightMapWorld",test_flights,flights,embed)
                run_case("unavailable native search",test_native_best_effort,unavailable,embed)
            else:
                a.start(embed);a.settings()
                if args.stage=='new':
                    run_case("episodic recall and mobile provenance",test_episodes,a,b,embed,args.browser_executable)
                    run_case("DeepWiki multi-read",test_multi_mcp,a,state,allowed)
                    for rid in state.get('connector_runs',[]):run_case('connector source integrity',verify_synthesis,a.wait_run(rid))
                else:
                    run_case("Orion browser and semantic memory",test_orion,a,state,args.browser_executable)
                    run_case("conversation summary",test_conversation_summary,a)
                    name,endpoint,tool,prompt=HOSTED[1]
                    run_case("Microsoft Learn",test_connector,a,name,endpoint,tool,prompt,state,allowed)
                    for rid in state.get('connector_runs',[]):run_case('connector source integrity',verify_synthesis,a.wait_run(rid))
                    run_case("scheduled task and restart",test_schedule_restart,a,state,embed,allowed)
                    scheduled=a.wait_run(state['task_run'],state['task_project'])
                    if not evaluation_active() or scheduled['evidence'].get('sources'):
                        run_case('scheduled source integrity',verify_synthesis,scheduled)
                    run_case("persistence",test_persistence,a,state);a.verify_read_only(allowed)
                    run_case("profile isolation",test_isolation,a,b,state,embed)
        finally:
            for profile in (a,b,web,flights,unavailable):profile.stop()
    print('LIVE_V0188_'+args.stage.upper()+('_APPLICATION_PASS' if evaluation_active() else '_PASS'),flush=True)


if __name__=='__main__':
    try:main()
    except AcceptanceError as exc:
        print('LIVE_V0188_FAIL',str(exc),flush=True);raise SystemExit(1) from None
