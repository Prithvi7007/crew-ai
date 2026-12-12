"""Reproducible synthetic baseline/candidate evaluation. Runs only when explicitly invoked.

Both URLs must be CREW gateways controlled by the operator. All prompts/projects are
synthetic. No production conversations are read. Does not assign an LLM-judge score.
"""
import argparse
import json
import os
import time
from uuid import uuid4
import httpx


def answer(client,mode,request):
    start=time.monotonic();run_id=None
    if mode=='foreground':
        response=client.post('/api/chat',json=request);response.raise_for_status()
        events=[json.loads(line) for line in response.text.splitlines() if line]
        if not events or events[-1]['type']!='done':raise RuntimeError('Foreground run did not finish')
        result={'text':''.join(x['content'] for x in events if x['type']=='delta'),'conversation_id':events[-1]['conversation_id'],
                'metrics':events[-1]['metrics'],'memory':next((x['memory'] for x in events if x['type']=='memory'),{})}
    else:
        response=client.post('/api/runs',json={'request_key':'eval-'+uuid4().hex,'chat':request});response.raise_for_status();run_id=response.json()['id']
        try:
            deadline=time.monotonic()+1800
            while time.monotonic()<deadline:
                r=client.get('/api/runs/'+run_id,params={'project_id':request['project_id']});r.raise_for_status();item=r.json()
                if item['state']=='completed':break
                if item['state'] in {'failed','cancelled','interrupted'}:raise RuntimeError('Candidate run did not finish: '+item['state'])
                time.sleep(.25)
            else:raise RuntimeError('Candidate evaluation deadline reached')
            result={'text':item['response'],'conversation_id':item['conversation_id'],'metrics':item['metrics'],'memory':item['evidence'].get('memory',{})}
        except BaseException:
            client.post('/api/runs/'+run_id+'/cancel',params={'project_id':request['project_id']});raise
    result['elapsed_s']=round(time.monotonic()-start,3)
    return result


def evaluate(url,mode,model,context,output_tokens,auth):
    report={'mode':mode,'model':model,'requested_context':context,'tasks':[]}
    with httpx.Client(base_url=url.rstrip('/'),auth=auth,timeout=1800,trust_env=False) as client:
        response=client.post('/api/projects',json={'name':'CREW synthetic evaluation '+uuid4().hex});response.raise_for_status();pid=response.json()['id']
        try:
            for name,remember,question,expected,same_chat in [
                ('conversation_recall','For this synthetic task, the target is weekly attendance.','What target did I specify?','weekly attendance',True),
                ('cross_chat_project_recall','Our synthetic project codename is JuniperFox. Please remember it.','What is this project’s codename?','juniperfox',False),
            ]:
                base={'project_id':pid,'model':model,'context':context,'output_tokens':output_tokens,'think':False}
                setup=answer(client,mode,{**base,'content':remember})
                request={**base,'content':question}
                if same_chat:request['conversation_id']=setup['conversation_id']
                result=answer(client,mode,request)
                report['tasks'].append({'name':name,'passed':expected in result['text'].casefold(),
                    'setup_elapsed_s':setup['elapsed_s'],'query_elapsed_s':result['elapsed_s'],'metrics':result['metrics'],
                    'memory_used':len(result['memory'].get('used',[]))})
        finally:
            response=client.delete('/api/projects/'+pid);response.raise_for_status()
    report['passed']=sum(t['passed'] for t in report['tasks']);report['total']=len(report['tasks'])
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-url',required=True);parser.add_argument('--candidate-url',required=True)
    parser.add_argument('--model',default='qwen4:latest');parser.add_argument('--context',type=int,default=65536)
    parser.add_argument('--output-tokens',type=int,default=1024)
    args=parser.parse_args();password=os.environ.get('CREW_EVAL_PASSWORD','')
    if not password:parser.error('Set CREW_EVAL_PASSWORD privately; it is never printed.')
    auth=(os.environ.get('CREW_EVAL_USER','crew'),password)
    reports=[evaluate(args.baseline_url,'foreground',args.model,args.context,args.output_tokens,auth),
             evaluate(args.candidate_url,'background',args.model,args.context,args.output_tokens,auth)]
    print(json.dumps({'evaluation':'synthetic two-task sample; not a general quality or hardware benchmark','reports':reports},indent=2))

if __name__=='__main__':main()
