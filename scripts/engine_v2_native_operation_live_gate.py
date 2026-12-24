"""Isolated real-browser/Qwen4 acceptance for the two pinned candidate repos.

Only the private acceptance repo, its loopback gateway and a fresh Crew AI
profile are used. The test-only TLS route trusts the stage certificate for the
one reserved hostname. No response mocks, no production configuration or DB.
"""
import base64, contextvars, json, os, re, shlex, shutil, sqlite3, ssl, subprocess, sys, types
from pathlib import Path
from urllib.parse import urlsplit

STAGE=Path('/var/tmp/crew-consolidated-69d2fb85')
CA=Path(__file__).resolve().parent/'source'
REG=Path('/var/lib/developer-box/consolidated-69d2fb85/registry')
CONF=REG.parent/'config'
CERT=REG/'tls/cert.pem'
ENDPOINT='https://developer-box-stage.invalid/mcp'
URL='https://127.0.0.1:8913/mcp'
HOST='developer-box-stage.invalid'
REPO='Prithvi7007/developer-box-consolidated-acceptance-69d2fb85'
CREWREV=(CA.parent/'candidate.sha').read_text().strip()
BOXREV='bf2eadd2fc94793dd9b1a78dfbc42cdf8166dfb4'
TRACE=CA.parent/'provider-flags.jsonl'
REPORT=CA.parent/'native-live-pass.json'
FAILED='fa58e2ed7490469e8bf30d7ebd34b19f'
sys.path.insert(0,str(CA))
sys.path.insert(0,str(CA/'scripts'))
from live_model_contract import cursor, evidence_since, install_observer


def serve():
    # Override only this reserved stage TLS destination in the ephemeral
    # gateway process. No global DNS/CA changes. Preserve real SDK/protocol,
    # exact pin transport, limits, auth header and hostname validation.
    import httpx, mcp_direct, engine_v2.connectors as conn, betelgeuse_backend as backend
    context=ssl.create_default_context(cafile=str(CERT))
    original_target=mcp_direct.target
    original_request=mcp_direct.request
    stage_request=contextvars.ContextVar('stage_request',default=False)
    async def target(value):
        if value==ENDPOINT:return URL,HOST
        return await original_target(value)
    async def request(record,*args,**kwargs):
        mark=stage_request.set(record.get('endpoint')==ENDPOINT)
        try:return await original_request(record,*args,**kwargs)
        finally:stage_request.reset(mark)
    class DirectHttpx:
        def __getattr__(self,k):return getattr(httpx,k)
        def AsyncClient(self,*a,**kw):
            if stage_request.get():kw['verify']=context
            return httpx.AsyncClient(*a,**kw)
    original_pin=conn._PinnedTransport
    def pin(url,hostname,token,*,inner=None):
        if url==URL and hostname==HOST:
            assert inner is None
            inner=httpx.AsyncHTTPTransport(verify=context,trust_env=False,retries=0,
                limits=httpx.Limits(max_connections=4,max_keepalive_connections=2))
        return original_pin(url,hostname,token,inner=inner)
    mcp_direct.target=target
    mcp_direct.request=request
    mcp_direct.httpx=DirectHttpx()
    conn._PinnedTransport=pin
    # Observe completed real model requests, not merely payload construction.
    install_observer(backend, TRACE, os.environ['BETELGEUSE_MODEL_FILENAME'])
    import uvicorn
    sys.argv=['uvicorn','app:app',*sys.argv[2:]]
    uvicorn.main()

if len(sys.argv)>1 and sys.argv[1]=='--serve':
    serve()
    raise SystemExit

import httpx
sys.path.insert(0,str(CA/'scripts'))
import live_release_acceptance as live
from live_release_acceptance import Profile, MODEL, EMBED_URL, PROJECT, check, poll
from playwright.sync_api import sync_playwright,expect

def env(path):
    return dict(l.split('=',1) for l in path.read_text().splitlines() if '=' in l and not l.startswith('#'))

def stage_rows(sql,args=()):
    with sqlite3.connect((REG/'registry.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=10) as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON')
        return [dict(r) for r in db.execute(sql,args)]

class Stage:
    def __init__(self):
        stage=env(CONF/'worker.env')
        assert set(json.loads(stage['DEVELOPER_BOX_POLICIES']))=={REPO}
        self.token=env(CONF/'acceptance.env')['LEGACY_TOKEN']
        self.h=httpx.Client(base_url='https://127.0.0.1:8913',verify=str(CERT),trust_env=False,
                  headers={'Host':HOST,'Authorization':'Bearer '+self.token,'Accept':'application/json, text/event-stream'},timeout=40)
        self.gh=httpx.Client(base_url='https://api.github.com',trust_env=False,
                  headers={'Authorization':'Bearer '+stage['DEVELOPER_BOX_GITHUB_TOKEN'],'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28'},timeout=30)
        self.seq=0
        self.rpc('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'isolated-browser-fixture','version':'1'}})
        assert self.h.post('/mcp',json={'jsonrpc':'2.0','method':'notifications/initialized'}).status_code==202
    def github(self,path):
        r=self.gh.get('/repos/'+REPO+path);check(r.status_code==200,'Fixture GitHub read failed');return r.json()
    def rpc(self,method,params):
        self.seq+=1
        r=self.h.post('/mcp',json={'jsonrpc':'2.0','id':self.seq,'method':method,'params':params})
        check(r.status_code==200,'Stage MCP HTTP failure')
        x=r.json();check('result' in x,'Stage MCP RPC failure');return x['result']
    def call(self,name,**args):
        x=self.rpc('tools/call',{'name':name,'arguments':args})
        check(not x.get('isError'),'Stage tool unsuccessful: '+name)
        return unpack(x)
    def wait(self,jid,expected='succeeded',seconds=600):
        j=poll(lambda:self.call('job_status',job_id=jid),lambda j:j['state'] not in ('queued','running'),seconds,'Stage job')
        check(j['state']==expected,'Unexpected stage '+j['kind']+' state '+j['state'])
        return j
    def action(self,name,w,**args):
        return self.wait(self.call(name,workspace_id=w,**args)['id'])
    def close(self):
        self.h.close();self.gh.close()

def unpack(x):
    check(not x.get('isError'),'MCP result marked error')
    d=x.get('structuredContent')
    return d if isinstance(d,dict) else json.loads(x['content'][0]['text'])

def launcher(args,**kwargs):
    check(args[:4]==[sys.executable,'-m','uvicorn','app:app'],'Unexpected browser profile launch')
    return subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--serve',*args[4:]],**kwargs)

def browser_executable(playwright):
    default=Path(playwright.chromium.executable_path)
    if default.is_file() and os.access(default,os.X_OK):return str(default)
    for name in ('chromium','chromium-browser','google-chrome'):
        if shutil.which(name):return shutil.which(name)
    for root in (Path('/opt/crew-ai'),Path('/root/.cache/ms-playwright'),Path('/var/cache/ms-playwright')):
        if root.is_dir():
            for name in ('chrome','chrome-headless-shell','chromium'):
                for path in sorted(root.rglob(name)):
                    if path.is_file() and os.access(path,os.X_OK):return str(path)
    raise RuntimeError('Installed Chromium unavailable')


BASE=os.environ.get('CREW_ACCEPTANCE_FIXTURE_BASE','')
SOURCE_VERSION=os.environ.get('CREW_ACCEPTANCE_FIXTURE_SOURCE_VERSION','')
VERSION=os.environ.get('CREW_ACCEPTANCE_FIXTURE_CANDIDATE_VERSION','')
CHECK='PYTHONDONTWRITEBYTECODE=1 python -m unittest -v'

def review(profile,row,action='review'):
    return profile.call('POST','/api/engine-v2/review',{'project_id':PROJECT,'server_id':row['server_id'],'tool_name':row['tool_name'],
            'schema_digest':row['schema_digest'],'connector_revision':row['connector_revision'],
            'expected_risk':row['risk'],'expected_revision':row['grant_revision'],'action':action})

def grants(profile,stage):
    sid=profile.call('POST','/api/mcp/direct',{'endpoint':ENDPOINT,'token':stage.token})['id']
    tools=profile.call('GET','/api/engine-v2/catalog?project_id=personal')['tools']
    names={'repository_open','workspace_create','workspace_status','execute_command','workspace_check','publish_changes','verify_pull_request_ci','merge_pull_request','release_execute','release_rollback','job_status'}
    selected={r['tool_name']:r for r in tools if r['server_id']==sid and r['tool_name'] in names}
    check(set(selected)==names,'Required fixture tools missing')
    # Leave workspace_check unreviewed for fail-closed live regression.
    for name,row in selected.items():
        if name!='workspace_check':review(profile,row)
    return sid,selected['workspace_check']

def run_browser(profile,stage,port,previous,sid,check_row):
    result={}
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,executable_path=browser_executable(playwright))
        try:
            ctx=browser.new_context(viewport={'width':1280,'height':900},
                http_credentials={'username':profile.user,'password':profile.password,'origin':profile.origin},service_workers='block')
            def local_only(route):
                url=urlsplit(route.request.url)
                if url.scheme+'://'+url.netloc==profile.origin:route.continue_()
                else:route.abort()
            ctx.route('**/*',local_only)
            page=ctx.new_page();page.set_default_timeout(30000)
            errors=[];page.on('pageerror',lambda e:errors.append(type(e).__name__))
            page.goto(profile.origin+'/',wait_until='domcontentloaded')
            expect(page.locator('#engine-status')).to_have_text('Engine V2')
            page.locator('#model').select_option(MODEL)
            tools=page.locator('#tool-menu > summary');tools.click()
            page.locator('#tool-mode').select_option('auto');tools.click()

            def submit(prompt,thinking):
                expect(page.locator('#send')).to_be_enabled(timeout=90000)
                settings=page.locator('#generation-settings > summary');settings.click()
                page.locator('#generation-mode').select_option('manual')
                page.locator('#context').select_option('16384')
                page.locator('#output-tokens').fill('2048')
                page.locator('#think').set_checked(thinking);settings.click()
                page.locator('#prompt').fill(prompt)
                with page.expect_response(lambda r:r.url==profile.origin+'/api/runs' and r.request.method=='POST',timeout=90000) as event:
                    page.locator('#send').click()
                response=event.value
                check(response.ok,'Browser run submission failed')
                chat=response.request.post_data_json['chat']
                check(chat['content']==prompt and chat['think'] is thinking and chat['tool_mode']=='auto' and chat['model']==MODEL and chat['execution_engine']=='v2','Browser run settings mismatch')
                return response.json()['id']

            def wait(rid,pending=False):
                path=f'/api/runs/{rid}?project_id=personal&compact=true'
                run=poll(lambda:profile.call('GET',path),
                    lambda r:r['state'] in ('completed','failed','interrupted','cancelled','awaiting_approval'),600,'Native run')
                check(run['state']==('awaiting_approval' if pending else 'completed'),'Unexpected run state: '+run['state'])
                if not pending:check(run.get('workflow')=='langgraph-v2' and run.get('model')==MODEL,'Wrong engine/provider')
                check(not run.get('unknown_tool_outcome'),'Unknown tool outcome')
                if not pending:check(run.get('response','').strip(),'Missing terminal answer')
                return run

            def rows(rid):
                return profile.call('GET',f'/api/engine-v2/approvals?project_id=personal&run_id={rid}')['approvals']

            def receipts(run,name):
                return [r for r in run['evidence'].get('tool_receipts',[]) if r.get('server_id')==sid and r.get('tool_name')==name and r.get('status') in ('returned','provider_acknowledged')]

            def exact(name,args,think=False):
                return submit('Invoke the native '+name+' tool now with exactly these arguments: '+json.dumps(args,separators=(',',':')),think)

            def approve(rid,name,args,allow=True,keep=False):
                wait(rid,True)
                rr=rows(rid);check(len(rr)==1,'Expected exactly one approval')
                row=rr[0];check(row['tool_name']==name and row['arguments']==args and row['state']=='pending','Approval arguments changed')
                check(not profile.rows('SELECT 1 FROM tool_operations WHERE run_id=? AND operation=?',(rid,row['operation_id'])),'Dispatch before approval')
                expect(page.locator('#engine-v2-notice')).to_be_visible(timeout=30000)
                page.locator('#engine-v2-notice').click()
                card=page.locator('#engine-v2-dialog .engine-v2-card').filter(has_text=row['digest'])
                expect(card).to_be_visible(timeout=30000)
                confirms=[]
                def confirm(dialog):
                    good=all(x in dialog.message for x in (row['digest'],row['operation_id'],rid,name,sid))
                    confirms.append(good)
                    if good:dialog.accept()
                    else:dialog.dismiss()
                page.on('dialog',confirm)
                path=profile.origin+'/api/engine-v2/approvals/'+rid+'/'+row['operation_id']+'/decision'
                try:
                    with page.expect_response(lambda r:r.url==path and r.request.method=='POST',timeout=30000) as decided:
                        card.get_by_role('button',name='Approve exact operation' if allow else 'Reject operation').click()
                    response=decided.value
                    check(response.ok and response.request.post_data_json=={'project_id':PROJECT,'digest':row['digest'],'approved':allow} and confirms==[True],'Exact browser approval decision mismatch')
                finally:page.remove_listener('dialog',confirm)
                if not keep:page.locator('#engine-v2-dialog').get_by_role('button',name='Close',exact=True).click()
                run=wait(rid)
                check(len(rows(rid))==1,'Unexpected further approval')
                return run,row

            def mutation(name,args,kind=None,thinking=False):
                rid=exact(name,args,thinking);run,row=approve(rid,name,args)
                rr=receipts(run,name);check(len(rr)==1,'Missing or duplicate provider acknowledgement: '+name)
                initial=unpack(rr[0]['result'])
                check(rows(rid)[0]['state']=='completed','Approval record not completed')
                if kind:
                    jid=initial.get('job_id') or initial.get('id')
                    actual=stage.wait(jid)
                    check(actual['kind']==kind,'Unexpected stage job kind '+name)
                    check(any(unpack(r['result']).get('id')==jid and unpack(r['result']).get('state')=='succeeded' for r in receipts(run,'job_status')),'No verified terminal job receipt: '+name)
                    check(jid in run['response'] and '**succeeded**' in run['response'],'Missing terminal result in response')
                    result[name]={'run':rid,'job':jid,'approval':row['digest']}
                    print('PASS exact browser operation '+name+' job '+jid,flush=True)
                    return initial,actual
                result[name]={'run':rid,'approval':row['digest']}
                print('PASS exact browser operation '+name,flush=True)
                return initial

            project=mutation('repository_open',{'repository':REPO,'runtime':'python'})['id']
            start,job=mutation('workspace_create',{'project_id':project},'import');w=start['id']
            ws=stage.call('workspace_status',workspace_id=w)
            check(ws['state']=='active' and ws['repo']['base_sha']==BASE,'Fixture workspace not pinned')
            result['workspace']=w
            print('PASS imported fixture workspace '+w,flush=True)

            # Actual Qwen4 non-exact reads: both modes must use the real provider.
            for thinking in (True,False):
                offset=cursor(TRACE)
                rid=submit('Call the native Developer BOX MCP tool workspace_status for workspace_id '+w+'. Report its current state. Do not modify anything.',thinking)
                run=wait(rid)
                check(run.get('metrics',{}).get('tokens',0)>0,'Expected real Qwen completion')
                check(len(receipts(run,'workspace_status'))==1 and unpack(receipts(run,'workspace_status')[0]['result']).get('id')==w,'Missing or duplicate actual workspace_status receipt for the fixture')
                plan=run['evidence'].get('adaptive_plan')
                check(plan and plan.get('complete') is True,'Named natural status must complete the unified adaptive plan')
                check(not rows(rid),'Read unexpectedly requested approval')
                result['qwen_thinking_'+str(thinking).lower()]={'run':rid,'model_contract':evidence_since(TRACE,offset,thinking)}
                print('PASS actual Qwen4 workspace_status thinking='+str(thinking),flush=True)

            # Mixed natural plan: read, exact approval-bound command and terminal
            # job. Only an isolated workspace's working directory is read.
            for thinking in (False,True):
                offset=cursor(TRACE)
                args={'workspace_id':w,'command':'pwd'}
                rid=submit('Use Developer BOX to inspect workspace '+w+
                     ' with workspace_status, then invoke execute_command with exactly '+json.dumps(args)+
                     '. Wait for its terminal completion. Do not modify any files, publish, merge or deploy.',thinking)
                run,row=approve(rid,'execute_command',args)
                check(any(unpack(r['result']).get('id')==w for r in receipts(run,'workspace_status')),'Mixed plan missing workspace inspection')
                rr=receipts(run,'execute_command')
                check(len(rr)==1,'Mixed plan lost exact command receipt')
                identity=unpack(rr[0]['result'])['id']
                check(any(unpack(r['result']).get('id')==identity and unpack(r['result']).get('state')=='succeeded' for r in receipts(run,'job_status')),'Mixed plan missing terminal receipt')
                check(run['evidence'].get('adaptive_plan',{}).get('complete') is True,'Mixed approval plan incomplete')
                result['mixed_plan_'+str(thinking).lower()]={'run':rid,'job':identity,'approval':row['digest'],
                    'model_contract':evidence_since(TRACE,offset,thinking,require_catalog=True)}
                print('PASS actual Qwen4 mixed read/approval/terminal plan thinking='+str(thinking),flush=True)
                offset=cursor(TRACE)
                rid=submit('Inspect the current Developer BOX workspace '+w+
                     ' with workspace_status, then invoke execute_command with exactly '+json.dumps(args)+
                     '. Do not modify any files, publish, merge or deploy.',thinking)
                run,row=approve(rid,'execute_command',args,False)
                check(any(unpack(r['result']).get('id')==w for r in receipts(run,'workspace_status')),'Denied plan omitted workspace inspection')
                check(not receipts(run,'execute_command'),'Denied plan executed a mutation')
                check(run['evidence']['operation_verification']['state']=='denied' and not run['evidence']['operation_verification']['complete'],'Denied plan was not reported as denied')
                result['denied_plan_'+str(thinking).lower()]={'run':rid,'approval':row['digest'],
                    'model_contract':evidence_since(TRACE,offset,thinking,require_catalog=True)}
                print('PASS actual Qwen4 denied mixed plan thinking='+str(thinking),flush=True)


            # Unreviewed native validation should not call or request approval.
            rid=exact('workspace_check',{'workspace_id':w,'command':CHECK})
            run=wait(rid)
            check('review' in run['response'].lower() and not rows(rid) and not receipts(run,'workspace_check'),'Unavailable validation not blocked')
            review(profile,check_row)
            result['unreviewed_blocked']=rid
            print('PASS unreviewed operation blocked',flush=True)

            # An approved provider error must appear as an error, never success.
            publish_args={'workspace_id':w,'message':'Native operation reliability acceptance'}
            rid=exact('publish_changes',publish_args);run,_=approve(rid,'publish_changes',publish_args,keep=True)
            check('trusted project checks before publishing' in run['response'].lower(),'Provider prerequisite error not surfaced')
            row=rows(rid)[0]
            check(row['execution_status']=='provider_error' and 'trusted project checks' in row['provider_error'],'Provider error missing from approval state')
            check(not receipts(run,'publish_changes'),'Failed provider mutation was reported as acknowledged')
            result['provider_error']=rid
            print('PASS provider prerequisite error receipt',flush=True)
            # Verify the rendered approval card as text, not a synthetic approval.
            page.locator('#engine-v2-dialog').get_by_role('button',name='Refresh',exact=True).click()
            error_card=page.locator('#engine-v2-dialog .engine-v2-card').filter(has_text=row['digest'])
            expect(error_card).to_contain_text('provider error',timeout=30000)
            expect(error_card).to_contain_text('trusted project checks')
            page.locator('#engine-v2-dialog').get_by_role('button',name='Close',exact=True).click()

            app=base64.b64decode(stage.github('/contents/app.py?ref='+BASE)['content']).decode()
            check(app.count('"'+SOURCE_VERSION+'"')==1,'Unexpected pinned fixture app')
            args={'workspace_id':w,'command':'set -eu; printf %s '+shlex.quote(app.replace('"'+SOURCE_VERSION+'"','"'+VERSION+'"'))+' > app.py'}
            rid=exact('execute_command',args);run,_=approve(rid,'execute_command',args,False)
            check('rejected' in run['response'].lower() and not receipts(run,'execute_command'),'Rejection did not block exact native call')
            result['rejected']=rid
            print('PASS exact browser rejection',flush=True)
            mutation('execute_command',args,'command')
            _,job=mutation('workspace_check',{'workspace_id':w,'command':CHECK},'check')
            checked=json.loads(job['output'])
            check(checked['build']['offline_build_verified'] and checked['build']['source_digest']==checked['digest'],'Checked offline build proof missing')
            _,job=mutation('publish_changes',publish_args,'publish')
            pub=json.loads(job['output'])
            check(pub['source_digest']==checked['digest'],'Publish differs from checked source')
            runs=poll(lambda:stage.github('/actions/runs?head_sha='+pub['head_sha']+'&event=pull_request')['workflow_runs'],
                      lambda rs:rs and all(r['status']=='completed' for r in rs),450,'Fixture GitHub CI')
            check(all(r['conclusion']=='success' for r in runs),'Fixture CI failed')
            rid=exact('verify_pull_request_ci',{'workspace_id':w})
            run=wait(rid)
            check(not rows(rid),'Reviewed CI verifier asked for mutation approval')
            rr=receipts(run,'verify_pull_request_ci')
            check(len(rr)==1,'Missing CI provider receipt')
            initial=unpack(rr[0]['result'])
            jid=initial.get('job_id') or initial['id']
            check(any(unpack(r['result']).get('id')==jid and unpack(r['result']).get('state')=='succeeded' for r in receipts(run,'job_status')),'No exact CI terminal receipt')
            proof=json.loads(stage.wait(jid)['output'])
            check(proof['head_sha']==pub['head_sha'] and proof['base_sha']==BASE and proof['tree_sha']==pub['tree_sha'],'Exact CI proof absent')
            result['ci_run']=rid
            print('PASS actual fixture CI evidence',flush=True)
            # Reproduce the reported failure with an already published workspace
            # and a long conversation. A prior CI receipt is not fresh verification.
            for thinking in (True,False):
                offset=cursor(TRACE)
                prompt=('Use Developer BOX to inspect the current workspace '+w+
                        ' and verify its GitHub PR CI status by starting a fresh CI verification. '
                        'Return its current terminal result. Do not modify files, merge or deploy anything.')
                rid=submit(prompt,thinking)
                run=wait(rid)
                check(run.get('metrics',{}).get('tokens',0)>0,'Expected actual Qwen4 orchestration')
                check(not rows(rid),'Autonomous read unexpectedly requested mutation approval')
                check(any(unpack(r['result']).get('id')==w for r in receipts(run,'workspace_status')),'Missing autonomous workspace read')
                rr=receipts(run,'verify_pull_request_ci')
                check(len(rr)==1,'Missing fresh or duplicate reviewed CI job')
                identity=unpack(rr[0]['result'])['id']
                check(any(unpack(r['result']).get('id')==identity and unpack(r['result']).get('state')=='succeeded' for r in receipts(run,'job_status')),'Autonomous read job polling failed')
                actual=stage.wait(identity)
                check(json.loads(actual['output'])['head_sha']==pub['head_sha'],'Autonomous CI proof not pinned')
                check(not run['evidence'].get('execution_limit'),'Autonomous run incorrectly stalled')
                planned=run['evidence'].get('adaptive_plan',{})
                check(planned.get('complete') is True and len(planned.get('steps',[]))>=2,'No complete independently verified adaptive plan')
                check(all(step['state']=='complete' and step.get('label') for step in planned['steps']),'Adaptive plan completed without actual step receipts')
                result['autonomous_thinking_'+str(thinking).lower()]={'run':rid,'job':identity,
                    'model_contract':evidence_since(TRACE,offset,thinking,require_catalog=True)}
                print('PASS actual Qwen4 autonomous status + CI + terminal polling thinking='+str(thinking),flush=True)
                offset=cursor(TRACE)
                status_rid=submit('Call the native Developer BOX job_status tool for job ID '+identity+
                                  '. Return the current provider receipt and terminal state. Do not initiate another CI job.',thinking)
                status_run=wait(status_rid)
                check(any(unpack(r['result']).get('id')==identity and unpack(r['result']).get('state')=='succeeded' for r in receipts(status_run,'job_status')),'Natural named status request failed')
                check(not receipts(status_run,'verify_pull_request_ci') and not rows(status_rid),'Status request initiated new work')
                check(status_run['evidence'].get('adaptive_plan',{}).get('complete') is True,'Natural job status bypassed unified planning')
                status_receipts=receipts(status_run,'job_status')
                check(len(status_receipts)==1,'Natural status missing or duplicate read receipt')
                status_data=unpack(status_receipts[0]['result'])
                status_output=json.loads(status_data['output'])
                check(status_output==json.loads(stage.wait(identity)['output']) and
                      status_output['head_sha']==pub['head_sha'],'Natural status provider revision mismatch')
                import re
                outcome=re.compile(r'\b(succeeded|success|successful|passing|passed)\b',re.I)
                response=status_run['response']
                check(identity in response and pub['head_sha'] in response and outcome.search(response),'Natural answer omitted verified job, outcome or revision')
                expect(page.locator('#send')).to_be_enabled(timeout=90000)
                natural_body=page.locator('.turn.assistant .body').last
                expect(natural_body).to_contain_text(identity,timeout=30000)
                expect(natural_body).to_contain_text(pub['head_sha'],timeout=30000)
                expect(natural_body).to_contain_text(outcome,timeout=30000)
                result['natural_status_'+str(thinking).lower()]={'run':status_rid,'model_contract':evidence_since(TRACE,offset,thinking,require_catalog=True)}
                exact_rid=exact('job_status',{'job_id':identity},thinking)
                exact_run=wait(exact_rid)
                exact_receipts=receipts(exact_run,'job_status')
                check(len(exact_receipts)==1,'Missing or duplicate exact status receipt')
                exact_data=unpack(exact_receipts[0]['result'])
                check(exact_data.get('id')==identity and exact_data.get('state')=='succeeded','Exact status terminal outcome mismatch')
                check(not rows(exact_rid) and all(r.get('tool_name')=='job_status' and r.get('server_id')==sid for r in exact_run['evidence'].get('tool_receipts',[]) if r.get('status') in ('returned','provider_acknowledged')),'Exact status initiated unexpected operation')
                exact_output=json.loads(exact_data['output'])
                check(exact_output==status_output,'Exact receipt output changed from provider')
                expect(page.locator('#send')).to_be_enabled(timeout=90000)
                exact_body=page.locator('.turn.assistant .body').last
                expect(exact_body).to_contain_text(identity,timeout=30000)
                literal=exact_body.locator('pre code').filter(has_text=pub['head_sha'])
                expect(literal).to_have_count(1,timeout=30000)
                check(json.loads(literal.inner_text())==exact_output,'Literal UI JSON differs from exact provider output')
                result['exact_status_'+str(thinking).lower()]={'run':exact_rid,'provider_job':identity,'head_sha':pub['head_sha'],'literal_provider_json_verified':True}
                print('PASS natural status and exact literal provider JSON thinking='+str(thinking),flush=True)
            # Provider lifecycle safeguards remain intact. A published source is
            # immutable; a new trusted check is not a way to bypass that state.
            rid=exact('workspace_check',{'workspace_id':w,'command':CHECK})
            run,_=approve(rid,'workspace_check',{'workspace_id':w,'command':CHECK})
            check('lifecycle state' in run['response'].lower() and not receipts(run,'workspace_check'),'Published lifecycle restriction not surfaced')
            print('PASS published lifecycle error, no false receipt',flush=True)

            _,job=mutation('merge_pull_request',{'workspace_id':w},'merge')
            sha=json.loads(job['output'])['merged_sha']
            check(stage.github('/commits/main')['sha']==sha and stage.github('/pulls/'+str(pub['pr']))['merged'] is True,'Fixture exact merge missing')
            _,job=mutation('release_execute',{'workspace_id':w},'release')
            rel=json.loads(job['output'])
            check(rel['revision']==sha and rel['healthy'] and rel['stage_verified'] and rel['port']==port,'Fixture exact release proof missing')
            check(httpx.get(f'http://127.0.0.1:{port}/health',timeout=5,trust_env=False).json()['version']==VERSION,'Fixture did not serve new exact revision')
            poll(lambda:stage.call('workspace_status',workspace_id=w),lambda x:x['state']=='decommissioned',100,'Workspace retirement')
            _,job=mutation('release_rollback',{'workspace_id':w},'rollback')
            back=json.loads(job['output'])
            check(back['healthy'] and httpx.get(f'http://127.0.0.1:{port}/health',timeout=5,trust_env=False).json()['version']==previous,'Fixture rollback did not restore prior version')
            check(not errors,'Browser JavaScript errors')
            result.update(checked_digest=checked['digest'],pr=pub['pr'],released_sha=sha,rollback=back)
            print('PASS exact native check / publish / CI / merge / release / rollback browser workflow',flush=True)
        finally:browser.close()
    return result

def main():
    os.umask(0o077)
    check(CA.parent.name.startswith('crew-native-validation-'),'Reserved isolated run path required')
    check(not TRACE.exists() and not REPORT.exists() and not (CA.parent/'profile').exists(),'Do not replay fixture')
    check((CA/'VERSION').read_text().strip()=='0.22.0','Wrong Crew AI candidate')
    check(re.fullmatch(r'[0-9a-f]{40}',BASE) and
          all(re.fullmatch(r'native-op-[A-Za-z0-9.-]+',v) for v in (SOURCE_VERSION,VERSION))
          and SOURCE_VERSION!=VERSION,'Explicit pinned fixture base and distinct test version required')
    with httpx.Client(timeout=10,trust_env=False) as client:
        models=client.get(live.PROVIDER+'/v1/models').json()['data']
        check(len(models)==1 and Path(models[0]['id'].replace('\\','/')).name==live.MODEL_FILENAME,'Unexpected actual Qwen4 provider')
    with TRACE.open('x'):pass
    live.subprocess=types.SimpleNamespace(Popen=launcher,DEVNULL=subprocess.DEVNULL,TimeoutExpired=subprocess.TimeoutExpired)
    stage=Stage()
    try:
        check(stage.github('')['private'] is True and stage.github('/commits/main')['sha']==BASE,'Fixture repository changed')
        targets=stage_rows('SELECT production_port FROM dynamic_targets WHERE repo=?',(REPO.lower(),))
        check(len(targets)==1 and 19340<=targets[0]['production_port']<=19359,'Fixture-owned target is not isolated')
        port=targets[0]['production_port']
        previous=httpx.get(f'http://127.0.0.1:{port}/health',timeout=5,trust_env=False).json()['version']
        check(previous=='first','Prior fixture release unexpected')
        print('PASS pinned private fixture and retained isolated target',flush=True)
        with sync_playwright() as playwright:
            b=playwright.chromium.launch(headless=True,executable_path=browser_executable(playwright));b.close()
        profile=Profile(CA.parent/'profile','native-0220')
        try:
            profile.start(EMBED_URL);profile.settings(memory='off')
            sid,check_row=grants(profile,stage)
            print('PASS actual isolated CREW AI profile and reviewed native catalog',flush=True)
            result=run_browser(profile,stage,port,previous,sid,check_row)
        finally:profile.stop()
        for thinking in (False,True):
            for kind in ('mixed_plan_', 'autonomous_thinking_'):
                proof=result[kind+str(thinking).lower()]['model_contract']
                check(proof['thinking'] is thinking and proof['reviewed_catalog_plans']>0,
                      'Missing run-scoped actual Qwen4 reviewed catalog plan')
        print('PASS actual completed Qwen4 reviewed-catalog planning in both modes',flush=True)
        with REPORT.open('x') as out:json.dump({'crew_revision':CREWREV,'developer_box_revision':BOXREV,'fixture_repo':REPO,'actual_provider':MODEL,**result},out,indent=2)
        print('CREW_AI_V0220_ADAPTIVE_OPERATOR_LIVE_E2E_PASSED',flush=True)
    finally:stage.close()
if __name__=='__main__':main()
